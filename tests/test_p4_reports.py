"""P4-C tests: single-match reports, provisional/official states and rank changes.

Covers FR-13.4, TC-39, honors.md §每局看什么: 404 for pending/void/unknown,
provisional events without ledger writes, fixed bracket order (半决赛 A → B →
决赛), 到阵 first-appearance and 夺冠 final triggers, next-match backfill,
result/roster corrections and void withdrawal, rank-change 新上榜/反超登顶
rules (incl. tie-before-top negative), forfeit flag, official/provisional
consistency after settlement, and privacy.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text

from app import db
from tests.p4_helpers import (
    FIXED_NOW_MS,
    insert_ledger,
    iso,
    ledger_rows,
    ops_login,
    post_result,
    rows,
    seed_scene,
    settle,
)

FORBIDDEN_KEYS = {
    "steam_friend_code",
    "wechat_nick",
    "password_hash",
    "signup_ip_hash",
    "password",
    "token_hash",
}


def _get_report(client, match_id: Any, *, expect: int = 200):
    resp = client.get(f"/api/reports/{match_id}")
    assert resp.status_code == expect, f"{resp.status_code} {resp.text}"
    return resp.json()


def _collect(value: Any, keys: set[str], strings: list[str]) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            keys.add(str(k))
            _collect(v, keys, strings)
    elif isinstance(value, list):
        for item in value:
            _collect(item, keys, strings)
    elif isinstance(value, str):
        strings.append(value)


def _event_tuples(events: list[dict[str, Any]]) -> list[tuple]:
    return [
        (
            e["title_code"],
            e["player_id"],
            e["delta"],
            e["counterpart_id"],
            e["match_id"],
            e["board"],
            e["event_key"],
        )
        for e in events
    ]


def _rank_tuples(changes: list[dict[str, Any]]) -> list[tuple]:
    return [
        (
            c["player_id"],
            c["delta"],
            c["total_before"],
            c["total_after"],
            c["rank_before"],
            c["rank_after"],
            c["badge"],
        )
        for c in changes
    ]


def _tc39_scene():
    """Scheme-1 scene: T2 (target p1) strongest; T1/T2 in semi A, T3/T4 in semi B."""
    pokemon_sp = [0] * 16
    for idx in (0, 7, 8, 15):  # team 1
        pokemon_sp[idx] = 9
    for idx in (1, 6, 9, 14):  # team 2
        pokemon_sp[idx] = 50
    for idx in (2, 5, 10, 13):  # team 3
        pokemon_sp[idx] = 20
    for idx in (3, 4, 11, 12):  # team 4
        pokemon_sp[idx] = 12
    scene = seed_scene(
        captain_sp=(3, 3, 3, 3),
        pokemon_sp=pokemon_sp,
        relation_specs=[
            (("p", 7), ("p", 6), "grudge"),  # T1 vs T2
            (("p", 2), ("p", 3), "grudge"),  # T3 vs T4
        ],
        finalize=True,
        completed_ms=FIXED_NOW_MS,
    )
    scene["target"] = scene["pokemon"][1]
    return scene


def _tc39_teams(scene):
    t1, t2, t3, t4 = (scene["teams"][i] for i in (1, 2, 3, 4))
    semi_a, semi_b, final_id = (
        scene["matches"][("semi", 1)],
        scene["matches"][("semi", 2)],
        scene["matches"][("final", 1)],
    )
    return t1, t2, t3, t4, semi_a, semi_b, final_id


def _expect_ledger_unchanged(sid: int, before: list[dict[str, Any]]) -> None:
    after = ledger_rows(season_id=sid)
    assert [(r["id"], r["event_key"]) for r in after] == [
        (r["id"], r["event_key"]) for r in before
    ]


# ---------------------------------------------------------------------------
# 404 / pending / void / validation
# ---------------------------------------------------------------------------


def test_report_404_pending_unknown_and_void(app_client, fixed_clock, db_path):
    scene = seed_scene(captain_sp=(10, 10, 10, 10), finalize=True)
    semi_a, semi_b, final_id = (
        scene["matches"][("semi", 1)],
        scene["matches"][("semi", 2)],
        scene["matches"][("final", 1)],
    )
    # Unknown match.
    resp = app_client.get("/api/reports/99999")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
    resp_zero = app_client.get("/api/reports/0")
    assert resp_zero.status_code == 404
    resp_bad = app_client.get("/api/reports/not-a-number")
    assert resp_bad.status_code == 400

    # Pending match -> 404 with pending wording.
    body = _get_report(app_client, semi_a, expect=404)
    assert body["code"] == "not_found"
    assert "尚未录入" in body["detail"]
    assert body["match_status"] == "pending"

    # Void placeholder -> 404 with void wording; old report withdrawn.
    ops_login(app_client)
    team_a = scene["match_rows"][0]["team_a"]
    post_result(app_client, semi_a, team_a)
    assert _get_report(app_client, semi_a)["status"] == "provisional"
    post_result(app_client, semi_a, None, status="void")
    void_body = _get_report(app_client, semi_a, expect=404)
    assert "作废" in void_body["detail"] and "不计分" in void_body["detail"]
    assert void_body["match_status"] == "void"


# ---------------------------------------------------------------------------
# Provisional report through the bracket + official consistency (TC-39)
# ---------------------------------------------------------------------------


def test_report_provisional_semi_a_semi_b_final_and_official_consistency(
    app_client, fixed_clock, db_path
):
    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t1, t2, t3, t4, semi_a, semi_b, final_id = _tc39_teams(scene)
    target = scene["target"]
    p0, p15 = scene["pokemon"][0], scene["pokemon"][15]
    p6, p7 = scene["pokemon"][6], scene["pokemon"][7]
    ops_login(app_client)
    ledger_before = ledger_rows(season_id=sid)

    # Only semi A recorded: report is provisional; final not determined yet.
    post_result(app_client, semi_a, t2)
    _expect_ledger_unchanged(sid, ledger_before)
    rep_a = _get_report(app_client, semi_a)
    assert rep_a["match_id"] == semi_a
    assert rep_a["status"] == "provisional"
    assert rep_a["official"] is False
    assert rep_a["provisional"] is True
    assert rep_a["season"]["id"] == sid
    assert rep_a["period"]["id"] == pid
    assert rep_a["period"]["period_no"] == 1
    assert rep_a["stage_label"] == "半决赛 A"
    assert rep_a["winner_team"] == t2
    assert rep_a["loser_team"] == t1
    assert rep_a["winner"]["team_id"] == t2
    assert rep_a["loser"]["team_id"] == t1
    assert rep_a["is_forfeit"] is False
    assert rep_a["match"]["status"] == "done"
    # Next pending match with both teams determined is semi B (pairing known).
    assert rep_a["next_match"]["id"] == semi_b
    assert rep_a["next_match"]["stage_label"] == "半决赛 B"
    assert rep_a["next_match"]["team_a"] is not None
    assert rep_a["next_match"]["team_b"] is not None
    assert rep_a["as_of"]["included_match_ids"] == [semi_a]
    assert rep_a["as_of"]["provisional_match_ids"] == [semi_a]

    events_a = rep_a["events"]
    by_title_a: dict[str, list[dict[str, Any]]] = {}
    for event in events_a:
        by_title_a.setdefault(event["title_code"], []).append(event)
    assert len(by_title_a["daozhen"]) == 10  # all semi A players first appear
    assert {e["player_id"] for e in by_title_a["daozhen"]} == (
        {scene["captains"][0], scene["captains"][1]}
        | {scene["pokemon"][i] for i in (0, 7, 8, 15)}  # T1
        | {scene["pokemon"][i] for i in (1, 6, 9, 14)}  # T2
    )
    assert len(by_title_a["pozhen"]) == 5  # T2 members
    assert all(e["delta"] == 3 for e in by_title_a["pozhen"])
    assert [(e["player_id"], e["counterpart_id"], e["delta"]) for e in by_title_a["shouren"]] == [
        (p6, p7, 7)
    ]
    assert [(e["player_id"], e["counterpart_id"], e["delta"]) for e in by_title_a["fuzhu"]] == [
        (p7, p6, -7)
    ]
    assert [(e["player_id"], e["delta"]) for e in by_title_a["mashiqianti"]] == [
        (p0, -3)
    ]
    assert [(e["player_id"], e["delta"]) for e in by_title_a["xiaciyiding"]] == [
        (p15, -3)
    ]
    assert "duoguan" not in by_title_a
    assert "jizhang" not in by_title_a
    # No events for teams 3/4 (semi B not recorded).
    t34_players = {
        scene["captains"][2],
        scene["captains"][3],
        *[scene["pokemon"][i] for i in (2, 5, 10, 13, 3, 4, 11, 12)],
    }
    assert not (t34_players & {e["player_id"] for e in events_a})
    # title_summary aggregates the match events.
    summary_by_code = {item["title_code"]: item for item in rep_a["title_summary"]}
    assert summary_by_code["daozhen"] == {
        "title_code": "daozhen",
        "name": "到阵",
        "count": 10,
        "delta": 10,
    }
    assert summary_by_code["pozhen"]["count"] == 5
    assert summary_by_code["pozhen"]["delta"] == 15

    # Rank changes: target gets +4 and is newly listed.
    changes_a = {c["player_id"]: c for c in rep_a["rank_changes"]}
    assert set(changes_a) == {e["player_id"] for e in events_a}
    target_change = changes_a[target]
    assert target_change["delta"] == 4
    assert target_change["total_before"] == 0
    assert target_change["total_after"] == 4
    assert target_change["rank_after"] == 2
    assert target_change["is_new"] is True
    assert target_change["is_comeback_top"] is False
    assert target_change["badge"] == "新上榜"
    # p6 is top after semi A (1+3+7=11) but was not behind someone before
    # (everyone was at 0), so it is 新上榜 rather than 反超登顶.
    p6_change = changes_a[p6]
    assert p6_change["delta"] == 11
    assert p6_change["rank_after"] == 1
    assert p6_change["badge"] == "新上榜"
    assert p6_change["is_comeback_top"] is False

    # Semi B: T3 beats T4; next_match for semi B is now the determined final.
    post_result(app_client, semi_b, t3)
    _expect_ledger_unchanged(sid, ledger_before)
    rep_b = _get_report(app_client, semi_b)
    assert rep_b["status"] == "provisional"
    assert rep_b["stage_label"] == "半决赛 B"
    assert rep_b["winner_team"] == t3
    assert rep_b["next_match"] is not None
    assert rep_b["next_match"]["id"] == final_id
    assert rep_b["next_match"]["stage_label"] == "决赛"
    assert rep_b["next_match"]["team_a"] == t2
    assert rep_b["next_match"]["team_b"] == t3
    assert rep_b["next_match"]["team_a_info"]["team_id"] == t2
    assert rep_b["next_match"]["team_b_info"]["team_id"] == t3
    by_title_b: dict[str, list[dict[str, Any]]] = {}
    for event in rep_b["events"]:
        by_title_b.setdefault(event["title_code"], []).append(event)
    assert len(by_title_b["daozhen"]) == 10  # T3/T4 first appearance here
    assert {e["player_id"] for e in by_title_b["pozhen"]} == {
        scene["captains"][2],
        *{scene["pokemon"][i] for i in (2, 5, 10, 13)},
    }
    # T1/T2 到阵 already triggered in semi A -> not repeated in semi B report.
    assert not (by_title_b["daozhen"][0]["player_id"] in {scene["captains"][0], scene["captains"][1]})
    assert [(e["player_id"], e["counterpart_id"]) for e in by_title_b["shouren"]] == [
        (scene["pokemon"][2], scene["pokemon"][3])
    ]
    # Rank before/after include semi A provisional events: p2 ties p6 at 11,
    # so p2 is rank 1 but NOT "反超登顶" (not sole top).
    changes_b = {c["player_id"]: c for c in rep_b["rank_changes"]}
    p2 = scene["pokemon"][2]
    assert changes_b[p2]["delta"] == 11
    assert changes_b[p2]["total_before"] == 0
    assert changes_b[p2]["total_after"] == 11
    assert changes_b[p2]["rank_after"] == 1
    assert changes_b[p2]["is_comeback_top"] is False
    assert changes_b[p2]["badge"] == "新上榜"
    # Semi A report now sees next_match final as well (bracket backfilled).
    rep_a_again = _get_report(app_client, semi_a)
    assert rep_a_again["next_match"]["id"] == final_id
    assert rep_a_again["next_match"]["team_b"] == t3

    # Final: T2 beats T3; T2 members gain 破阵 +3 and 夺冠 +5 (+8).
    post_result(app_client, final_id, t2)
    _expect_ledger_unchanged(sid, ledger_before)
    rep_final = _get_report(app_client, final_id)
    assert rep_final["status"] == "provisional"
    assert rep_final["stage_label"] == "决赛"
    assert rep_final["next_match"] is None
    by_title_f: dict[str, list[dict[str, Any]]] = {}
    for event in rep_final["events"]:
        by_title_f.setdefault(event["title_code"], []).append(event)
    assert set(by_title_f) == {"pozhen", "duoguan"}
    t2_members = {scene["captains"][1]} | {
        scene["pokemon"][i] for i in (1, 6, 9, 14)
    }
    assert {e["player_id"] for e in by_title_f["pozhen"]} == t2_members
    assert {e["player_id"] for e in by_title_f["duoguan"]} == t2_members
    assert all(e["delta"] == 5 for e in by_title_f["duoguan"])
    target_final = {c["player_id"]: c for c in rep_final["rank_changes"]}[target]
    assert target_final["delta"] == 8
    assert target_final["total_before"] == 4
    assert target_final["total_after"] == 12
    assert target_final["rank_before"] == 3
    assert target_final["rank_after"] == 2
    assert target_final["rank_change"] == 1
    # p6 was already tied top before the final -> not 反超登顶.
    p6_final = {c["player_id"]: c for c in rep_final["rank_changes"]}[p6]
    assert p6_final["rank_before"] == 1
    assert p6_final["rank_after"] == 1
    assert p6_final["is_comeback_top"] is False
    assert p6_final["badge"] is None

    # Save provisional snapshots for all three matches, then settle.
    provisional_reports = {
        semi_a: _get_report(app_client, semi_a),
        semi_b: _get_report(app_client, semi_b),
        final_id: _get_report(app_client, final_id),
    }
    settle(app_client, pid, confirm=True)

    for mid, prov in provisional_reports.items():
        official = _get_report(app_client, mid)
        assert official["status"] == "official"
        assert official["official"] is True
        assert official["provisional"] is False
        assert official["as_of"]["provisional_match_ids"] == []
        assert _event_tuples(official["events"]) == _event_tuples(prov["events"])
        assert _rank_tuples(official["rank_changes"]) == _rank_tuples(
            prov["rank_changes"]
        )
        assert official["as_of"]["included_match_ids"] == prov["as_of"]["included_match_ids"]
        assert official["winner_team"] == prov["winner_team"]
        assert official["next_match"] == prov["next_match"]
    # Final report target total is +12 as expected (TC-39).
    semi_a_official = _get_report(app_client, semi_a)
    assert semi_a_official["next_match"] is not None
    assert semi_a_official["next_match"]["id"] == final_id
    assert semi_a_official["next_match"]["status"] in ("done", "forfeit")
    final_official = _get_report(app_client, final_id)
    target_official = {c["player_id"]: c for c in final_official["rank_changes"]}[target]
    assert target_official["total_after"] == 12
    assert final_official["events"] == [
        e for e in final_official["events"] if e["match_id"] == final_id
    ]


def test_report_snapshot_excludes_later_promotion_and_no_show_penalty(
    app_client, fixed_clock, db_path
):
    """A later withdraw/promotion must not rewrite an earlier report or period view."""
    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t1, t2, t3, t4, semi_a, semi_b, final_id = _tc39_teams(scene)
    c3 = scene["captains"][3]
    extra0, extra1 = scene["extras"][0], scene["extras"][1]

    # Closed vote result: extra0 is ranking substitute #5 (next promoted),
    # extra1 #6.  Neither has been on the leaderboard yet.
    vote_result = json.dumps(
        {
            "ranking": [
                {"rank": 5, "player_id": extra0, "nickname": "路人01"},
                {"rank": 6, "player_id": extra1, "nickname": "路人02"},
            ],
            "substitutes": [
                {"rank": 5, "player_id": extra0, "nickname": "路人01"},
                {"rank": 6, "player_id": extra1, "nickname": "路人02"},
            ],
        },
        ensure_ascii=False,
    )
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO captain_vote_rounds "
                "  (season_id, round_no, status, slots, result, opened_at, closed_at) "
                "VALUES (:sid, 1, 'closed', 4, :result, :at, :at)"
            ),
            {"sid": sid, "result": vote_result, "at": iso(FIXED_NOW_MS)},
        )

    ops_login(app_client)
    post_result(app_client, semi_a, t2)
    post_result(app_client, semi_b, t3)
    post_result(app_client, final_id, t2)
    settle(app_client, pid, confirm=True)

    before_report = _get_report(app_client, semi_a)
    assert before_report["status"] == "official"
    before_standings_p1 = app_client.get("/api/standings?period=1").json()
    before_entrants = {row["player_id"] for row in before_standings_p1["rows"]}
    assert extra0 not in before_entrants
    assert extra1 not in before_entrants
    before_changes = {c["player_id"]: c for c in before_report["rank_changes"]}
    # Affected players tied below zero would shift rank if a zero-point bench
    # candidate joined the entrant set.
    low_ranked = [c for c in before_report["rank_changes"] if c["total_after"] <= 0]
    assert low_ranked
    low_rank_after = {c["player_id"]: c["rank_after"] for c in low_ranked}

    # Later: real withdraw promotes extra0 (elected_at > settled_at) and books
    # 临阵脱逃 −7 for c3; a later no-show row for extra1 also gets created.
    fixed_clock.advance(60_000)
    ops_login(app_client)
    resp = app_client.post(
        f"/api/ops/season/captains/{c3}/withdraw",
        json={"reason": "回归测试"},
    )
    assert resp.status_code == 200, resp.text
    wd = resp.json()
    assert wd["substitute"]["player_id"] == extra0
    assert wd["penalty"]["inserted"] is True
    insert_ledger(
        sid,
        None,
        extra1,
        "linzhentaotao",
        -7,
        board="pokemon",
        event_key="late:linzhen:extra1",
        created_at="2099-01-01T00:00:00.000000+00:00",
    )

    after_report = _get_report(app_client, semi_a)
    assert after_report["events"] == before_report["events"]
    assert after_report["rank_changes"] == before_report["rank_changes"]
    after_changes = {c["player_id"]: c for c in after_report["rank_changes"]}
    for pid_, rank_after in low_rank_after.items():
        assert after_changes[pid_]["rank_after"] == rank_after

    # Period-1 standings are also a snapshot as of its settled_at.
    after_standings_p1 = app_client.get("/api/standings?period=1").json()
    assert after_standings_p1["rows"] == before_standings_p1["rows"]
    after_entrants = {row["player_id"] for row in after_standings_p1["rows"]}
    assert extra0 not in after_entrants
    assert extra1 not in after_entrants

    # Full/live standings use current data: promoted extra0 appears and c3's
    # later no-show penalty is visible (FR-9.1 read-time/live view).
    live = app_client.get("/api/standings").json()
    live_by_pid = {row["player_id"]: row for row in live["rows"]}
    assert extra0 in live_by_pid
    assert extra1 in live_by_pid
    before_c3_p1 = next(
        row for row in before_standings_p1["rows"] if row["player_id"] == c3
    )
    assert live_by_pid[c3]["total"] == before_c3_p1["total"] - 7


def test_report_provisional_unchanged_by_later_promotion(
    app_client, fixed_clock, db_path
):
    """Provisional reports use match played_at as the same historical cutoff."""
    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t1, t2, t3, t4, semi_a, semi_b, final_id = _tc39_teams(scene)
    c3 = scene["captains"][3]
    extra0 = scene["extras"][0]
    vote_result = json.dumps(
        {
            "ranking": [
                {"rank": 5, "player_id": extra0, "nickname": "路人01"},
            ],
            "substitutes": [
                {"rank": 5, "player_id": extra0, "nickname": "路人01"},
            ],
        },
        ensure_ascii=False,
    )
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO captain_vote_rounds "
                "  (season_id, round_no, status, slots, result, opened_at, closed_at) "
                "VALUES (:sid, 1, 'closed', 4, :result, :at, :at)"
            ),
            {"sid": sid, "result": vote_result, "at": iso(FIXED_NOW_MS)},
        )

    ops_login(app_client)
    post_result(app_client, semi_a, t2)
    before = _get_report(app_client, semi_a)
    assert before["status"] == "provisional"
    played_at = before["match"]["played_at"]
    assert played_at

    fixed_clock.advance(60_000)
    ops_login(app_client)
    resp = app_client.post(
        f"/api/ops/season/captains/{c3}/withdraw",
        json={"reason": "回归测试"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["substitute"]["player_id"] == extra0

    after = _get_report(app_client, semi_a)
    assert after["events"] == before["events"]
    assert after["rank_changes"] == before["rank_changes"]


# ---------------------------------------------------------------------------
# 新上榜 / 反超登顶 rules
# ---------------------------------------------------------------------------


def test_report_rank_change_comeback_top_badge(app_client, fixed_clock, db_path):
    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t2, semi_a = scene["teams"][2], scene["matches"][("semi", 1)]
    target = scene["target"]
    p5 = scene["pokemon"][5]  # team 3, not in semi A
    # Prior formal points: p5 leads with 10; target is behind with 8.
    insert_ledger(sid, pid, p5, "fenyoushenme", 7, board="pokemon", event_key="pre:p5:a")
    insert_ledger(sid, pid, p5, "pozhen", 3, board="pokemon", event_key="pre:p5:b")
    insert_ledger(sid, pid, target, "laoliu", 5, board=None, event_key="pre:target:a")
    insert_ledger(sid, pid, target, "pozhen", 3, board="pokemon", event_key="pre:target:b")
    ops_login(app_client)
    post_result(app_client, semi_a, t2)

    rep = _get_report(app_client, semi_a)
    changes = {c["player_id"]: c for c in rep["rank_changes"]}
    target_change = changes[target]
    assert target_change["total_before"] == 8
    assert target_change["total_after"] == 12
    assert target_change["delta"] == 4
    assert target_change["rank_before"] == 2  # behind p5 (10)
    assert target_change["rank_after"] == 1  # sole first
    assert target_change["is_new"] is False
    assert target_change["is_comeback_top"] is True
    assert target_change["badge"] == "反超登顶"
    # p6 is behind and reaches 11 but is not first -> no comeback badge.
    p6_change = changes[scene["pokemon"][6]]
    assert p6_change["total_after"] == 11
    assert p6_change["rank_after"] == 2
    assert p6_change["is_comeback_top"] is False
    assert p6_change["badge"] == "新上榜"


def test_report_rank_change_tied_before_top_is_not_comeback(
    app_client, fixed_clock, db_path
):
    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t2, semi_a = scene["teams"][2], scene["matches"][("semi", 1)]
    target = scene["target"]
    p5 = scene["pokemon"][5]
    # Prior formal points: p5 and target are tied at 8 (both rank 1).
    insert_ledger(sid, pid, p5, "fenyoushenme", 7, board="pokemon", event_key="pre:p5:a")
    insert_ledger(sid, pid, p5, "qiguxiangdang", 1, board="pokemon", event_key="pre:p5:b")
    insert_ledger(sid, pid, target, "laoliu", 5, board=None, event_key="pre:target:a")
    insert_ledger(sid, pid, target, "pozhen", 3, board="pokemon", event_key="pre:target:b")
    ops_login(app_client)
    post_result(app_client, semi_a, t2)

    rep = _get_report(app_client, semi_a)
    target_change = {c["player_id"]: c for c in rep["rank_changes"]}[target]
    assert target_change["total_before"] == 8
    assert target_change["total_after"] == 12
    assert target_change["rank_before"] == 1  # tied first, not behind
    assert target_change["rank_after"] == 1  # now sole first
    assert target_change["is_new"] is False
    assert target_change["is_comeback_top"] is False
    assert target_change["badge"] is None


# ---------------------------------------------------------------------------
# Roster change / result correction / void and privacy
# ---------------------------------------------------------------------------


def test_report_roster_change_result_correction_void_and_privacy(
    app_client, fixed_clock, db_path
):
    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t1, t2, t3, t4, semi_a, semi_b, final_id = _tc39_teams(scene)
    target = scene["target"]
    p6, p7 = scene["pokemon"][6], scene["pokemon"][7]
    extra0 = scene["extras"][0]
    ops_login(app_client)
    ledger_before = ledger_rows(season_id=sid)

    # t+10min: semi A played at t+5min (before roster change); T2 wins.
    fixed_clock.advance(10 * 60_000)
    played_a = iso(FIXED_NOW_MS + 5 * 60_000)
    post_result(app_client, semi_a, t2, played_at=played_a)

    # t+20min: T2 substitutes p6 -> extra0 for later matches.
    fixed_clock.set(FIXED_NOW_MS + 20 * 60_000)
    rc = app_client.post(
        f"/api/ops/periods/{pid}/roster-change",
        json={
            "team_id": t2,
            "kind": "substitute",
            "out_player_id": p6,
            "in_player_id": extra0,
            "note": "p6 后半程有事，extra0 顶替",
        },
    )
    assert rc.status_code == 200, rc.text
    assert rc.json()["seq"] == 1

    # t+30min: semi B (T3 wins) + final (T2 wins) played at t+25min.
    fixed_clock.set(FIXED_NOW_MS + 30 * 60_000)
    played_b = iso(FIXED_NOW_MS + 25 * 60_000)
    post_result(app_client, semi_b, t3, played_at=played_b)
    post_result(app_client, final_id, t2, played_at=played_b)
    _expect_ledger_unchanged(sid, ledger_before)

    # Semi A report keeps old membership (p6 played; extra0 did not).
    rep_a = _get_report(app_client, semi_a)
    a_players = {e["player_id"] for e in rep_a["events"]}
    assert p6 in a_players
    assert extra0 not in a_players
    assert rep_a["match"]["members"]["team_b"]["member_ids"] == sorted(
        {scene["captains"][1], scene["pokemon"][1], p6, scene["pokemon"][9], scene["pokemon"][14]}
    )

    # Final report uses new membership: extra0 appears first time (到阵 +1),
    # gets 破阵 +3 + 夺冠 +5 = +9; p6 gets nothing from the final.
    rep_f = _get_report(app_client, final_id)
    f_events = rep_f["events"]
    extra_events = [e for e in f_events if e["player_id"] == extra0]
    assert [(e["title_code"], e["delta"]) for e in extra_events] == [
        ("daozhen", 1),
        ("pozhen", 3),
        ("duoguan", 5),
    ]
    assert not [e for e in f_events if e["player_id"] == p6]
    assert extra0 in rep_f["match"]["members"]["team_a"]["member_ids"]
    assert p6 not in rep_f["match"]["members"]["team_a"]["member_ids"]
    changes_f = {c["player_id"]: c for c in rep_f["rank_changes"]}
    assert changes_f[extra0]["delta"] == 9
    assert changes_f[extra0]["is_new"] is True
    assert changes_f[extra0]["badge"] == "新上榜"

    # Change final winner to T3 -> report recomputed (T3 破阵+夺冠; extra0 到阵 only).
    post_result(app_client, final_id, t3, played_at=played_b)
    rep_f2 = _get_report(app_client, final_id)
    assert rep_f2["winner_team"] == t3
    assert rep_f2["status"] == "provisional"
    by_title_f2: dict[str, list[dict[str, Any]]] = {}
    for event in rep_f2["events"]:
        by_title_f2.setdefault(event["title_code"], []).append(event)
    assert {e["player_id"] for e in by_title_f2["duoguan"]} == {
        scene["captains"][2],
        *{scene["pokemon"][i] for i in (2, 5, 10, 13)},
    }
    assert [(e["title_code"], e["delta"]) for e in by_title_f2["daozhen"]] == [
        ("daozhen", 1)
    ]
    assert by_title_f2["daozhen"][0]["player_id"] == extra0
    assert "pozhen" not in {
        e["title_code"] for e in rep_f2["events"] if e["player_id"] == extra0
    }
    _expect_ledger_unchanged(sid, ledger_before)

    # Void the final -> report withdrawn (404); other reports unaffected.
    post_result(app_client, final_id, None, status="void")
    void_body = _get_report(app_client, final_id, expect=404)
    assert "作废" in void_body["detail"] and "不计分" in void_body["detail"]
    assert _get_report(app_client, semi_a)["status"] == "provisional"
    assert _get_report(app_client, semi_b)["status"] == "provisional"
    _expect_ledger_unchanged(sid, ledger_before)

    # Re-record final with T2 -> report restored.
    post_result(app_client, final_id, t2, played_at=played_b)
    rep_restored = _get_report(app_client, final_id)
    assert rep_restored["winner_team"] == t2
    assert rep_restored["status"] == "provisional"
    assert {e["player_id"] for e in rep_restored["events"] if e["title_code"] == "duoguan"} == {
        scene["captains"][1],
        scene["pokemon"][1],
        scene["pokemon"][9],
        scene["pokemon"][14],
        extra0,
    }
    _expect_ledger_unchanged(sid, ledger_before)

    # Privacy: public report contains no private fields or raw values.
    keys: set[str] = set()
    strings: list[str] = []
    _collect(rep_restored, keys, strings)
    assert not (keys & FORBIDDEN_KEYS)
    joined = "\n".join(strings)
    assert "wx_" not in joined
    assert "98765" not in joined
    assert "scrypt$" not in joined


def test_report_forfeit_flag_and_champion_events(app_client, fixed_clock, db_path):
    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t2, t3, semi_a, semi_b, final_id = (
        scene["teams"][2],
        scene["teams"][3],
        scene["matches"][("semi", 1)],
        scene["matches"][("semi", 2)],
        scene["matches"][("final", 1)],
    )
    ops_login(app_client)
    post_result(app_client, semi_a, t2, status="forfeit")
    rep_a = _get_report(app_client, semi_a)
    assert rep_a["is_forfeit"] is True
    assert rep_a["forfeit"] is True
    assert rep_a["match"]["status"] == "forfeit"
    assert rep_a["match"]["is_forfeit"] is True
    assert rep_a["match"]["forfeit"] is True
    codes = {e["title_code"] for e in rep_a["events"]}
    # Forfeit settles like a normal win: 到阵 / 破阵 etc still apply.
    assert {"daozhen", "pozhen", "shouren", "fuzhu"} <= codes

    post_result(app_client, semi_b, t3)
    post_result(app_client, final_id, t2, status="forfeit")
    rep_f = _get_report(app_client, final_id)
    assert rep_f["is_forfeit"] is True
    assert rep_f["match"]["status"] == "forfeit"
    duoguan = [e for e in rep_f["events"] if e["title_code"] == "duoguan"]
    assert len(duoguan) == 5
    assert all(e["delta"] == 5 for e in duoguan)
    assert all(e["match_id"] == final_id for e in duoguan)
    # No ledger writes before settlement.
    assert all(
        r["match_id"] is None for r in ledger_rows(season_id=sid)
    )
    # Settlement still books the forfeit champion.
    settled = settle(app_client, pid, confirm=True)
    assert settled["summary"]["final"]["is_forfeit"] is True
    official = _get_report(app_client, final_id)
    assert official["status"] == "official"
    assert official["is_forfeit"] is True
    assert len([e for e in official["events"] if e["title_code"] == "duoguan"]) == 5


def test_report_official_excludes_future_null_period_ledger_rows(
    app_client, fixed_clock, db_path
):
    from sqlalchemy import text

    from app import db

    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t1, t2, t3, t4, semi_a, semi_b, final_id = _tc39_teams(scene)
    ops_login(app_client)
    post_result(app_client, semi_a, t2)
    post_result(app_client, semi_b, t3)
    post_result(app_client, final_id, t2)
    settle(app_client, pid, confirm=True)

    before = _get_report(app_client, semi_a)
    assert before["status"] == "official"
    assert "recorded_by" not in before["match"]
    if before["next_match"] is not None:
        assert "recorded_by" not in before["next_match"]
    assert "recorded_at" in before["match"]

    # Period 2 exists and a later NULL-period ledger row appears (no-show
    # 临阵脱逃 + once_mixed 老六/错付), with created_at after period 1 settle.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO periods (season_id, period_no, status, created_at) "
                "VALUES (:sid, 2, 'drafted', :at)"
            ),
            {"sid": sid, "at": iso(FIXED_NOW_MS + 2 * 86400000)},
        )
    late = "2099-01-01T00:00:00.000000+00:00"
    insert_ledger(
        sid,
        None,
        scene["pokemon"][0],
        "linzhentaotao",
        -7,
        board="captain",
        event_key="future:linzhen:p0",
        created_at=late,
    )
    insert_ledger(
        sid,
        None,
        scene["pokemon"][1],
        "laoliu",
        5,
        board=None,
        event_key="future:laoliu:p1",
        created_at=late,
    )

    after = _get_report(app_client, semi_a)
    assert after["rank_changes"] == before["rank_changes"]
    assert after["events"] == before["events"]


def test_report_snapshot_ignores_roster_change_registered_after_played_at(
    app_client, fixed_clock, db_path
):
    """A later substitute for semi B must not rewrite semi A's rank changes."""
    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t1, t2, t3, t4, semi_a, semi_b, final_id = _tc39_teams(scene)
    extra0 = scene["extras"][0]
    p2 = scene["pokemon"][2]  # team 3 (semi B) member, later substituted out
    p7 = scene["pokemon"][7]  # team 1 negative scorer in semi A

    ops_login(app_client)
    # t+10min: semi A played at t+5min (before the roster change); T2 wins.
    fixed_clock.advance(10 * 60_000)
    played_a = iso(FIXED_NOW_MS + 5 * 60_000)
    post_result(app_client, semi_a, t2, played_at=played_a)

    before = _get_report(app_client, semi_a)
    assert before["status"] == "provisional"
    before_changes = {c["player_id"]: c for c in before["rank_changes"]}
    # 10 zero-point bench players outrank p0/p15 (-2) and p7 (-6); a new
    # zero-point entrant would push their ranks 18 -> 19 and 20 -> 21.
    assert len(before["rank_changes"]) == 10
    assert before_changes[scene["pokemon"][0]]["total_after"] == -2
    assert before_changes[scene["pokemon"][0]]["rank_after"] == 18
    assert before_changes[p7]["total_after"] == -6
    assert before_changes[p7]["rank_after"] == 20

    # t+20min: register a real substitute for semi B's team (p2 -> extra0).
    fixed_clock.set(FIXED_NOW_MS + 20 * 60_000)
    rc = app_client.post(
        f"/api/ops/periods/{pid}/roster-change",
        json={
            "team_id": t3,
            "kind": "substitute",
            "out_player_id": p2,
            "in_player_id": extra0,
            "note": "半决赛 B 前替补",
        },
    )
    assert rc.status_code == 200, rc.text

    # Semi A provisional report is unchanged by the later roster change.
    after_rc = _get_report(app_client, semi_a)
    assert _event_tuples(after_rc["events"]) == _event_tuples(before["events"])
    assert _rank_tuples(after_rc["rank_changes"]) == _rank_tuples(
        before["rank_changes"]
    )

    # t+30min: semi B (T3 wins) and final (T2 wins) played at t+25min.
    fixed_clock.set(FIXED_NOW_MS + 30 * 60_000)
    played_b = iso(FIXED_NOW_MS + 25 * 60_000)
    post_result(app_client, semi_b, t3, played_at=played_b)
    post_result(app_client, final_id, t2, played_at=played_b)

    # Match B and the live current view see the substitute.
    rep_b = _get_report(app_client, semi_b)
    assert rep_b["status"] == "provisional"
    extra_events_b = [e for e in rep_b["events"] if e["player_id"] == extra0]
    assert [(e["title_code"], e["delta"]) for e in extra_events_b] == [
        ("daozhen", 1),
        ("pozhen", 3),
    ]
    live = app_client.get("/api/standings").json()
    assert live["status"] == "provisional"
    live_extra = next(
        (row for row in live["rows"] if row["player_id"] == extra0), None
    )
    assert live_extra is not None
    assert live_extra["total"] == 4
    p1_live = app_client.get("/api/standings?period=1").json()
    p1_extra = next(
        (row for row in p1_live["rows"] if row["player_id"] == extra0), None
    )
    assert p1_extra is not None
    assert p1_extra["total"] == 4

    # Settling the period keeps semi A's official report identical to its
    # provisional snapshot while semi B still reflects the substitute.
    settle(app_client, pid, confirm=True)
    official_a = _get_report(app_client, semi_a)
    assert official_a["status"] == "official"
    assert _event_tuples(official_a["events"]) == _event_tuples(before["events"])
    assert _rank_tuples(official_a["rank_changes"]) == _rank_tuples(
        before["rank_changes"]
    )
    official_b = _get_report(app_client, semi_b)
    assert official_b["status"] == "official"
    extra_events_official = [
        e for e in official_b["events"] if e["player_id"] == extra0
    ]
    assert [(e["title_code"], e["delta"]) for e in extra_events_official] == [
        ("daozhen", 1),
        ("pozhen", 3),
    ]
