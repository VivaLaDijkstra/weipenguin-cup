"""P4-B tests: standings read model, tracks, period filter, entrants, provisional.

Covers FR-9, FR-13.4, TC-24, TC-33, TC-34, TC-39: combined total = captain +
pokemon tracks, titles aggregation (incl. 0-point titles), competition ranks
with nickname tie-order, period filtering including period_id IS NULL one-off
rows, read-time once_mixed track attribution, entrant rules (substitutes,
withdrawn/acting captains, 临阵脱逃, non-entrant once-only preserved), track
filters, provisional increments without ledger writes, correction/void
recomputation and settlement transition.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text

from app import clock, db
from tests.p4_helpers import (
    FIXED_NOW_MS,
    add_relation,
    insert_ledger,
    iso,
    ledger_rows,
    ops_login,
    post_result,
    rows,
    scalar,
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


def _get_standings(client, query: str = "") -> dict[str, Any]:
    url = "/api/standings" + (f"?{query}" if query else "")
    resp = client.get(url)
    assert resp.status_code == 200, f"{resp.status_code} {resp.text}"
    return resp.json()


def _row_by_pid(body: dict[str, Any], pid: int) -> dict[str, Any] | None:
    return next((r for r in body["rows"] if r["player_id"] == int(pid)), None)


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


def _insert_period_row(
    season_id: int, period_no: int, status: str = "settled"
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO periods "
                    "  (season_id, period_no, status, drafted_at, settled_at, created_at) "
                    "VALUES (:sid, :no, :status, :at, :at, :at) RETURNING id"
                ),
                {
                    "sid": int(season_id),
                    "no": int(period_no),
                    "status": status,
                    "at": iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


# ---------------------------------------------------------------------------
# Empty / validation
# ---------------------------------------------------------------------------


def test_standings_empty_and_query_validation(app_client, db_path):
    body = _get_standings(app_client)
    assert body["season"] is None
    assert body["rows"] == []
    assert body["status"] == "official"
    assert body["has_provisional"] is False
    assert body["track"] is None
    assert body["signup_count"] == 0

    for bad in ("period=foo", "period=0", "period=-1", "track=foo"):
        resp = app_client.get(f"/api/standings?{bad}")
        assert resp.status_code == 400, bad
        assert resp.json()["code"] == "validation_error"
    resp = app_client.get("/api/standings?period=2")
    assert resp.status_code == 404


def test_standings_reports_signup_count_when_signup_board_empty(app_client, db_path):
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO seasons (name, status, periods_total) "
                "VALUES ('S1 报名期', 'signup', 4)"
            )
        )
        for nick in ("报名甲", "报名乙"):
            conn.execute(
                text(
                    "INSERT INTO players (nickname, status) VALUES (:nick, 'registered')"
                ),
                {"nick": nick},
            )
        conn.execute(
            text(
                "INSERT INTO players (nickname, status) VALUES ('已退出', 'withdrawn')"
            )
        )
    body = _get_standings(app_client)
    assert body["rows"] == []
    assert body["settled_periods"] == 0
    assert body["signup_count"] == 2


# ---------------------------------------------------------------------------
# Aggregation / tracks / tie ranking / titles
# ---------------------------------------------------------------------------


def test_standings_aggregation_tracks_titles_ties_and_nickname_order(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        captain_sp=(10, 20, 30, 40),
        finalize=False,
        period_status="drafted",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0, c1 = scene["captains"][0], scene["captains"][1]
    p0, p1, p2 = scene["pokemon"][0], scene["pokemon"][1], scene["pokemon"][2]

    # p0 and p2 tie at 11; c0 and c1 tie at 4; p1 is negative.
    insert_ledger(sid, pid, p0, "daozhen", 1, board="pokemon")
    insert_ledger(sid, pid, p0, "pozhen", 3, board="pokemon")
    insert_ledger(sid, pid, p0, "fenyoushenme", 7, board="pokemon")
    insert_ledger(sid, pid, p2, "daozhen", 1, board="pokemon")
    insert_ledger(sid, pid, p2, "pozhen", 3, board="pokemon")
    insert_ledger(sid, pid, p2, "fenyoushenme", 7, board="pokemon")
    insert_ledger(sid, pid, c0, "daozhen", 1, board="captain")
    insert_ledger(sid, pid, c0, "pozhen", 3, board="captain")
    insert_ledger(sid, pid, c0, "meiyingguo", 0, board="captain")
    insert_ledger(sid, pid, c1, "daozhen", 1, board="captain")
    insert_ledger(sid, pid, c1, "pozhen", 3, board="captain")
    insert_ledger(sid, pid, p1, "daozhen", 1, board="pokemon")
    insert_ledger(sid, pid, p1, "yongqi", -5, board="pokemon")

    body = _get_standings(app_client)
    assert body["status"] == "official"
    assert body["has_provisional"] is False
    assert body["scope"] == "all"
    assert body["settled_periods"] == 0
    assert body["season"]["id"] == sid
    # All 20 entrants are listed, including zero-score draft picks/captains.
    assert len(body["rows"]) == 20

    # Competition ranking: 1, 1, 3, 3, then 5 ... 5, and -4 last at rank 20.
    by_pid = {row["player_id"]: row for row in body["rows"]}
    assert by_pid[p0]["rank"] == 1
    assert by_pid[p2]["rank"] == 1
    assert by_pid[p0]["total"] == 11 == by_pid[p0]["track_pokemon"]
    assert by_pid[p0]["track_captain"] == 0
    assert by_pid[c0]["rank"] == 3
    assert by_pid[c1]["rank"] == 3
    assert by_pid[c0]["total"] == 4 == by_pid[c0]["track_captain"]
    assert by_pid[c0]["track_pokemon"] == 0
    assert by_pid[p1]["total"] == -4
    assert by_pid[p1]["track_pokemon"] == -4
    assert by_pid[p1]["rank"] == 20
    zero_pids = [
        pid_
        for pid_, row in by_pid.items()
        if row["total"] == 0
    ]
    assert len(zero_pids) == 15
    assert all(by_pid[pid_]["rank"] == 5 for pid_ in zero_pids)

    # Tie order: nickname ascending.
    rank1_names = [row["nickname"] for row in body["rows"] if row["rank"] == 1]
    assert rank1_names == ["宝可梦01", "宝可梦03"]
    ordered = [(row["rank"], row["nickname"]) for row in body["rows"][:6]]
    assert ordered == [
        (1, "宝可梦01"),
        (1, "宝可梦03"),
        (3, "话事人01"),
        (3, "话事人02"),
        (5, "宝可梦04"),
        (5, "宝可梦05"),
    ]

    # Titles: code/name/count/delta, canonical order, 0-point titles included.
    p0_titles = [(t["code"], t["name"], t["count"], t["delta"]) for t in by_pid[p0]["titles"]]
    assert p0_titles == [
        ("daozhen", "到阵", 1, 1),
        ("pozhen", "破阵", 1, 3),
        ("fenyoushenme", "分有什么用？", 1, 7),
    ]
    c0_titles = [(t["code"], t["name"], t["count"], t["delta"]) for t in by_pid[c0]["titles"]]
    assert c0_titles == [
        ("daozhen", "到阵", 1, 1),
        ("pozhen", "破阵", 1, 3),
        ("meiyingguo", "没赢过？", 1, 0),
    ]
    p1_titles = [(t["code"], t["count"], t["delta"]) for t in by_pid[p1]["titles"]]
    assert p1_titles == [("daozhen", 1, 1), ("yongqi", 1, -5)]
    assert all(row["honors"] == [] for row in body["rows"])


def test_standings_period_filter_includes_null_one_off_rows(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        finalize=False,
        period_status="drafted",
        with_draft_state=False,
    )
    sid, p1_id = scene["season_id"], scene["period_id"]
    p2_id = _insert_period_row(sid, 2, "settled")
    c0 = scene["captains"][0]
    p0 = scene["pokemon"][0]
    insert_ledger(sid, p1_id, c0, "daozhen", 1, board="captain", event_key="k:p1:c0")
    insert_ledger(sid, p2_id, c0, "pozhen", 3, board="captain", event_key="k:p2:c0")
    insert_ledger(sid, p2_id, p0, "daozhen", 1, board="pokemon", event_key="k:p2:p0")
    # One-offs (period_id NULL) must be included in every period filter.
    insert_ledger(sid, None, c0, "laoliu", 5, board=None, event_key="k:once:c0")
    insert_ledger(sid, None, p0, "cuofu", -5, board=None, event_key="k:once:p0")

    all_body = _get_standings(app_client)
    assert _row_by_pid(all_body, c0)["total"] == 9
    assert _row_by_pid(all_body, c0)["track_captain"] == 9
    assert _row_by_pid(all_body, p0)["total"] == -4
    assert _row_by_pid(all_body, p0)["track_pokemon"] == -4

    period1 = _get_standings(app_client, "period=1")
    assert period1["scope"] == 1
    assert period1["period"]["period_no"] == 1
    assert period1["status"] == "official"
    assert _row_by_pid(period1, c0)["total"] == 6  # 1 + NULL 5
    assert _row_by_pid(period1, c0)["track_captain"] == 6
    assert _row_by_pid(period1, p0)["total"] == -5  # NULL -5 only
    assert _row_by_pid(period1, p0)["track_pokemon"] == -5
    # Titles show the included NULL one-off.
    c0_codes = {t["code"]: t for t in _row_by_pid(period1, c0)["titles"]}
    assert c0_codes["daozhen"]["count"] == 1
    assert c0_codes["laoliu"]["delta"] == 5
    assert "pozhen" not in c0_codes

    period2 = _get_standings(app_client, "period=2")
    assert _row_by_pid(period2, c0)["total"] == 8  # 3 + 5
    assert _row_by_pid(period2, p0)["total"] == -4  # 1 - 5
    assert _row_by_pid(period2, p0)["track_pokemon"] == -4

    # Unknown period
    assert app_client.get("/api/standings?period=99").status_code == 404


def test_standings_once_mixed_track_attribution_is_read_time(
    app_client, fixed_clock, db_path
):
    """TC-33: once_mixed board IS NULL attributed by season_captains at read time."""
    scene = seed_scene(
        finalize=False,
        period_status="drafted",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0 = scene["captains"][0]
    p5 = scene["pokemon"][5]
    insert_ledger(
        sid, None, c0, "laoliu", 5, board=None,
        counterpart_id=p5, event_key="once:c0",
    )
    insert_ledger(
        sid, None, p5, "cuofu", -5, board=None,
        counterpart_id=c0, event_key="once:p5",
    )

    body = _get_standings(app_client)
    c0_row = _row_by_pid(body, c0)
    p5_row = _row_by_pid(body, p5)
    assert c0_row["total"] == 5
    assert c0_row["track_captain"] == 5
    assert c0_row["track_pokemon"] == 0
    assert p5_row["total"] == -5
    assert p5_row["track_captain"] == 0
    assert p5_row["track_pokemon"] == -5
    assert p5_row["tracks_open"] == ["pokemon"]

    # Period filter still includes the period NULL row.
    period_body = _get_standings(app_client, "period=1")
    assert _row_by_pid(period_body, c0)["total"] == 5
    assert _row_by_pid(period_body, p5)["total"] == -5

    # Promote p5 into season_captains history (e.g. substitute captain who
    # later withdrew): read-time attribution flips to captain, total unchanged.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO season_captains "
                "  (season_id, player_id, seed_no, elected_via, status, elected_at, withdrawn_at) "
                "VALUES (:sid, :pid, 1, 'substitute', 'withdrawn', :at, :at)"
            ),
            {"sid": sid, "pid": p5, "at": iso(FIXED_NOW_MS)},
        )
    after = _get_standings(app_client)
    p5_after = _row_by_pid(after, p5)
    assert p5_after["total"] == -5
    assert p5_after["track_captain"] == -5
    assert p5_after["track_pokemon"] == 0
    assert p5_after["tracks_open"] == ["captain", "pokemon"]
    # Total did not change; captain's row unaffected.
    assert _row_by_pid(after, c0)["total"] == 5


# ---------------------------------------------------------------------------
# Entrants / privacy
# ---------------------------------------------------------------------------


def test_standings_entrants_rules_privacy_and_anonymized(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        finalize=False,
        period_status="drafted",
        with_draft_state=False,
        extra_count=5,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0 = scene["captains"][0]
    p0, p15 = scene["pokemon"][0], scene["pokemon"][15]
    e0, e1, e2, e3 = scene["extras"][:4]
    team1 = scene["teams"][1]

    # e0: only once_mixed points, never played / captain -> NOT in rows.
    insert_ledger(
        sid, None, e0, "laoliu", 5, board=None,
        counterpart_id=e1, event_key="once:only:e0",
    )
    # e1: 临阵脱逃 pokemon, never played -> MUST be listed.
    insert_ledger(
        sid, None, e1, "linzhentaotao", -7, board="pokemon",
        event_key=f"s{sid}:linzhentaotao:{e1}",
    )
    # e2: substitute (in_player) -> MUST be listed during draft.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO roster_changes "
                "  (period_id, team_id, kind, seq, out_player_id, in_player_id, "
                "   note, decided_by, created_at) "
                "VALUES (:pid, :tid, 'substitute', 1, :out_id, :in_id, '替补', 'ops', :at)"
            ),
            {
                "pid": pid,
                "tid": team1,
                "out_id": p15,
                "in_id": e2,
                "at": iso(FIXED_NOW_MS),
            },
        )
        # e3: a withdrawn substitute captain (season_captains history) -> listed.
        conn.execute(
            text(
                "INSERT INTO season_captains "
                "  (season_id, player_id, seed_no, elected_via, status, elected_at, withdrawn_at) "
                "VALUES (:sid, :pid, 1, 'substitute', 'withdrawn', :at, :at)"
            ),
            {"sid": sid, "pid": e3, "at": iso(FIXED_NOW_MS)},
        )
        # Anonymize p0 (still a drafter -> stays on the board with new nickname).
        conn.execute(
            text(
                "UPDATE players SET nickname = :nick, status = 'withdrawn', "
                "       anonymized_at = :at, steam_friend_code = NULL, "
                "       wechat_nick = NULL, password_hash = NULL "
                " WHERE id = :id"
            ),
            {"nick": f"已删除-{p0}", "at": iso(FIXED_NOW_MS), "id": p0},
        )

    body = _get_standings(app_client)
    pids = {row["player_id"] for row in body["rows"]}
    # Only the once-only non-entrant is excluded.
    assert e0 not in pids
    assert e1 in pids
    assert e2 in pids
    assert e3 in pids
    assert set(scene["captains"]) <= pids
    assert set(scene["pokemon"]) <= pids
    assert scene["extras"][4] not in pids
    # Ledger row for excluded non-entrant is preserved.
    assert scalar(
        "SELECT COUNT(*) FROM points_ledger WHERE season_id = :s AND player_id = :p",
        {"s": sid, "p": e0},
    ) == 1

    by_pid = {row["player_id"]: row for row in body["rows"]}
    e1_row = by_pid[e1]
    assert e1_row["total"] == -7
    assert e1_row["track_pokemon"] == -7
    assert e1_row["tracks_open"] == ["pokemon"]
    assert e1_row["titles"] == [
        {"code": "linzhentaotao", "name": "临阵脱逃", "count": 1, "delta": -7}
    ]
    assert by_pid[e2]["total"] == 0
    assert by_pid[e2]["tracks_open"] == ["pokemon"]
    assert by_pid[e3]["total"] == 0
    assert by_pid[e3]["tracks_open"] == ["captain"]
    assert by_pid[p0]["nickname"] == f"已删除-{p0}"

    # Privacy: no private fields / raw values exposed.
    keys: set[str] = set()
    strings: list[str] = []
    _collect(body, keys, strings)
    assert not (keys & FORBIDDEN_KEYS)
    joined = "\n".join(strings)
    assert "wx_" not in joined
    assert "98765" not in joined
    assert "scrypt$" not in joined
    assert "宝可梦01" not in joined  # anonymized original nickname gone
    assert f"已删除-{p0}" in joined


# ---------------------------------------------------------------------------
# Track filters and dual-role (候补话事人)
# ---------------------------------------------------------------------------


def test_standings_track_filters_and_dual_role_candidate(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        captain_sp=(10, 10, 10, 10),
        finalize=False,
        period_status="drafted",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0 = scene["captains"][0]
    p0, p5 = scene["pokemon"][0], scene["pokemon"][5]
    insert_ledger(sid, pid, c0, "daozhen", 1, board="captain")
    insert_ledger(sid, pid, c0, "pozhen", 3, board="captain")
    insert_ledger(sid, pid, p0, "daozhen", 1, board="pokemon")
    insert_ledger(sid, pid, p0, "fenyoushenme", 7, board="pokemon")
    # p5 is ranked 5th (候补话事人) and also drafted as a pokemon + acted captain:
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO captain_vote_rounds "
                "  (season_id, round_no, status, slots, result, opened_at, closed_at) "
                "VALUES (:sid, 1, 'closed', 4, :result, :at, :at)"
            ),
            {
                "sid": sid,
                "result": json.dumps(
                    {
                        "substitutes": [
                            {"rank": 5, "player_id": p5, "nickname": "宝可梦06"}
                        ],
                        "ranking": [
                            {
                                "rank": 5,
                                "player_id": p5,
                                "elected": False,
                                "substitute": True,
                            }
                        ],
                    },
                    ensure_ascii=False,
                ),
                "at": iso(FIXED_NOW_MS),
            },
        )
    insert_ledger(sid, pid, p5, "pozhen", 3, board="pokemon")
    insert_ledger(sid, pid, p5, "nuofu", -3, board="captain")

    capt_body = _get_standings(app_client, "track=captain")
    assert capt_body["track"] == "captain"
    assert capt_body["status"] == "official"
    capt_by_pid = {row["player_id"]: row for row in capt_body["rows"]}
    assert c0 in capt_by_pid
    assert p5 in capt_by_pid
    assert p0 not in capt_by_pid
    # All 4 season captains + 候补 p5 have the captain track open.
    assert len(capt_body["rows"]) == 5
    assert capt_by_pid[c0]["rank"] == 1
    assert capt_by_pid[c0]["rank_score"] == 4
    assert capt_by_pid[c0]["total"] == 4
    assert capt_by_pid[c0]["tracks_open"] == ["captain"]
    assert capt_by_pid[p5]["rank_score"] == -3
    assert capt_by_pid[p5]["total"] == 0  # -3 captain + 3 pokemon
    assert capt_by_pid[p5]["track_captain"] == -3
    assert capt_by_pid[p5]["track_pokemon"] == 3
    assert capt_by_pid[p5]["tracks_open"] == ["captain", "pokemon"]
    assert capt_by_pid[p5]["rank"] == 5  # c0 4; c1-c3 0 (rank 2); p5 -3

    poke_body = _get_standings(app_client, "track=pokemon")
    poke_by_pid = {row["player_id"]: row for row in poke_body["rows"]}
    assert c0 not in poke_by_pid
    assert p0 in poke_by_pid
    assert p5 in poke_by_pid
    assert len(poke_body["rows"]) == 16
    assert poke_by_pid[p0]["rank"] == 1
    assert poke_by_pid[p0]["rank_score"] == 8
    assert poke_by_pid[p0]["track_pokemon"] == 8
    assert poke_by_pid[p0]["tracks_open"] == ["pokemon"]
    assert poke_by_pid[p5]["rank"] == 2
    assert poke_by_pid[p5]["rank_score"] == 3
    assert poke_by_pid[p5]["tracks_open"] == ["captain", "pokemon"]

    # Default combined view still includes all 20 entrants and ranks by total.
    all_body = _get_standings(app_client)
    assert len(all_body["rows"]) == 20
    assert all_body["track"] is None
    all_by_pid = {row["player_id"]: row for row in all_body["rows"]}
    assert all_by_pid[p0]["rank"] == 1  # 8
    assert all_by_pid[c0]["rank"] == 2  # 4
    assert all_by_pid[p5]["rank"] == 3  # 0 (tie with other zeros; nickname order)


# ---------------------------------------------------------------------------
# Provisional standings (TC-39) + correction / void
# ---------------------------------------------------------------------------


def _tc39_scene():
    """Scheme-1 scene: T2 (p1...) is strongest (SP 203) vs T1 39 / T3 83 / T4 51.

    Pairings forced to ((1,2),(3,4)) via cross-team grudge pairs that do not
    involve the target player p1 (pick 2, team 2).  All team SP differences
    exceed 5 so no 旗鼓相当/分有什么用 noise; head/tail are on team 1 (p0/p15)
    so team 2's p1 only gets 到阵/破阵/夺冠.
    """
    pokemon_sp = [0] * 16
    # T1 picks indices 0,7,8,15; T2 1,6,9,14; T3 2,5,10,13; T4 3,4,11,12.
    for idx in (0, 7, 8, 15):
        pokemon_sp[idx] = 9
    for idx in (1, 6, 9, 14):
        pokemon_sp[idx] = 50
    for idx in (2, 5, 10, 13):
        pokemon_sp[idx] = 20
    for idx in (3, 4, 11, 12):
        pokemon_sp[idx] = 12
    scene = seed_scene(
        captain_sp=(3, 3, 3, 3),
        pokemon_sp=pokemon_sp,
        relation_specs=[
            (("p", 7), ("p", 6), "grudge"),  # T1 vs T2 (target not involved)
            (("p", 2), ("p", 3), "grudge"),  # T3 vs T4
        ],
        finalize=True,
        completed_ms=FIXED_NOW_MS,
    )
    scene["target"] = scene["pokemon"][1]
    return scene


def _expect_ledger_unchanged(sid: int, before: list[dict[str, Any]]) -> None:
    after = ledger_rows(season_id=sid)
    assert [(r["id"], r["event_key"]) for r in after] == [
        (r["id"], r["event_key"]) for r in before
    ]


def test_standings_provisional_tc39_no_ledger_writes_and_settlement_transition(
    app_client, fixed_clock, db_path
):
    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t1, t2, t3, t4 = (scene["teams"][i] for i in (1, 2, 3, 4))
    semi_a, semi_b, final_id = (
        scene["matches"][("semi", 1)],
        scene["matches"][("semi", 2)],
        scene["matches"][("final", 1)],
    )
    rows_by_id = {m["id"]: m for m in scene["match_rows"]}
    assert (rows_by_id[semi_a]["team_a"], rows_by_id[semi_a]["team_b"]) == (t1, t2)
    assert (rows_by_id[semi_b]["team_a"], rows_by_id[semi_b]["team_b"]) == (t3, t4)
    target = scene["target"]
    ops_login(app_client)
    ledger_before = ledger_rows(season_id=sid)
    # Only the 0-point 没赢过？ draft title exists (T2's pokemon SP sum is high).
    assert [(r["title_code"], r["delta"], r["match_id"]) for r in ledger_before] == [
        ("meiyingguo", 0, None)
    ]

    post_result(app_client, semi_a, t2)
    _expect_ledger_unchanged(sid, ledger_before)

    body1 = _get_standings(app_client)
    assert body1["status"] == "provisional"
    assert body1["has_provisional"] is True
    assert body1["provisional_period_no"] == 1
    assert body1["provisional_match_ids"] == [semi_a]
    assert body1["settled_periods"] == 0
    target_row = _row_by_pid(body1, target)
    assert target_row["total"] == 4  # 到阵 +1, 破阵 +3
    assert target_row["track_pokemon"] == 4
    assert target_row["track_captain"] == 0
    assert [(t["code"], t["count"], t["delta"]) for t in target_row["titles"]] == [
        ("daozhen", 1, 1),
        ("pozhen", 1, 3),
    ]
    # Repeated GET is read-only and stable.
    body1_again = _get_standings(app_client)
    assert _row_by_pid(body1_again, target)["total"] == 4
    _expect_ledger_unchanged(sid, ledger_before)
    # Period filter on the current provisional period also shows the increment.
    p1_body = _get_standings(app_client, "period=1")
    assert p1_body["status"] == "provisional"
    assert _row_by_pid(p1_body, target)["total"] == 4

    # Semi B: T3 beats T4; target unaffected.
    post_result(app_client, semi_b, t3)
    body2 = _get_standings(app_client)
    assert body2["provisional_match_ids"] == [semi_a, semi_b]
    assert _row_by_pid(body2, target)["total"] == 4
    _expect_ledger_unchanged(sid, ledger_before)

    # Final: T2 beats T3 (+3 破阵 +5 夺冠 = +8 -> cumulative +12).
    post_result(app_client, final_id, t2)
    body3 = _get_standings(app_client)
    assert body3["provisional_match_ids"] == [semi_a, semi_b, final_id]
    target_row3 = _row_by_pid(body3, target)
    assert target_row3["total"] == 12
    assert target_row3["track_pokemon"] == 12
    assert [(t["code"], t["count"], t["delta"]) for t in target_row3["titles"]] == [
        ("daozhen", 1, 1),
        ("pozhen", 2, 6),
        ("duoguan", 1, 5),
    ]
    _expect_ledger_unchanged(sid, ledger_before)
    # Track filter uses the same provisional source.
    p_track = _get_standings(app_client, "track=pokemon")
    assert p_track["status"] == "provisional"
    assert _row_by_pid(p_track, target)["rank_score"] == 12

    # Confirm settlement: provisional increment becomes formal, no double count.
    settled = settle(app_client, pid, confirm=True)
    assert settled["confirmed"] is True
    official = _get_standings(app_client)
    assert official["status"] == "official"
    assert official["has_provisional"] is False
    assert official["provisional_match_ids"] == []
    assert official["settled_periods"] == 1
    target_official = _row_by_pid(official, target)
    assert target_official["total"] == 12
    assert [(t["code"], t["count"], t["delta"]) for t in target_official["titles"]] == [
        ("daozhen", 1, 1),
        ("pozhen", 2, 6),
        ("duoguan", 1, 5),
    ]
    # Repeating confirm / GET never adds points again.
    again = settle(app_client, pid, confirm=True)
    assert again["already_settled"] is True
    assert _row_by_pid(_get_standings(app_client), target)["total"] == 12


def test_standings_provisional_correction_void_and_re_record(
    app_client, fixed_clock, db_path
):
    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t1, t2 = scene["teams"][1], scene["teams"][2]
    semi_a, semi_b, final_id = (
        scene["matches"][("semi", 1)],
        scene["matches"][("semi", 2)],
        scene["matches"][("final", 1)],
    )
    target = scene["target"]
    ops_login(app_client)
    ledger_before = ledger_rows(season_id=sid)

    post_result(app_client, semi_a, t2)
    assert _row_by_pid(_get_standings(app_client), target)["total"] == 4

    # Correct semi A winner to team 1: target now loses -> 到阵 only (+1).
    post_result(app_client, semi_a, t1)
    corrected = _get_standings(app_client)
    assert corrected["status"] == "provisional"
    target_corr = _row_by_pid(corrected, target)
    assert target_corr["total"] == 1
    assert [(t["code"], t["count"]) for t in target_corr["titles"]] == [
        ("daozhen", 1)
    ]
    _expect_ledger_unchanged(sid, ledger_before)

    # Void the semi -> no counted results left -> provisional increment gone.
    post_result(app_client, semi_a, None, status="void")
    voided = _get_standings(app_client)
    assert voided["status"] == "official"
    assert voided["has_provisional"] is False
    assert voided["provisional_match_ids"] == []
    assert _row_by_pid(voided, target)["total"] == 0
    assert _row_by_pid(voided, target)["titles"] == []
    _expect_ledger_unchanged(sid, ledger_before)

    # Re-record -> provisional increment returns.
    post_result(app_client, semi_a, t2)
    restored = _get_standings(app_client)
    assert restored["status"] == "provisional"
    assert _row_by_pid(restored, target)["total"] == 4
    _expect_ledger_unchanged(sid, ledger_before)


def test_standings_old_period_filter_excludes_current_provisional(
    app_client, fixed_clock, db_path
):
    from tests.p4_helpers import DAY_MS, add_period

    scene = seed_scene(captain_sp=(10, 10, 10, 10), finalize=True)
    sid, p1_id = scene["season_id"], scene["period_id"]
    ops_login(app_client)
    # Settle period 1 normally (all team_a winners).
    match_rows = rows(
        "SELECT * FROM period_matches WHERE period_id = :p ORDER BY id",
        {"p": p1_id},
    )
    semis = [m for m in match_rows if m["stage"] == "semi"]
    for m in sorted(semis, key=lambda m: m["slot"]):
        post_result(app_client, m["id"], m["team_a"])
    final_row = rows(
        "SELECT * FROM period_matches WHERE period_id = :p AND stage = 'final'",
        {"p": p1_id},
    )[0]
    post_result(app_client, final_row["id"], final_row["team_a"])
    settle(app_client, p1_id, confirm=True)
    p1_official = _get_standings(app_client, "period=1")
    assert p1_official["status"] == "official"
    official_totals = {
        row["player_id"]: row["total"] for row in p1_official["rows"]
    }

    # Period 2 drafted, only semi A recorded (team_a wins).
    fixed_clock.advance(DAY_MS)
    p2_completed = clock.now_ms()
    p2 = add_period(scene, period_no=2, completed_ms=p2_completed, finalize=True)
    p2_id = p2["period_id"]
    ops_login(app_client)  # refresh 12h ops session
    semi_a_row = rows(
        "SELECT * FROM period_matches WHERE period_id = :p AND stage = 'semi' AND slot = 1",
        {"p": p2_id},
    )[0]
    semi_a_team = semi_a_row["team_a"]
    seed = next(seed for seed, tid in p2["teams"].items() if tid == semi_a_team)
    team_captain = scene["captains"][seed - 1]
    post_result(app_client, semi_a_row["id"], semi_a_team)

    # Old period filter stays official and does not pick up period-2 provisional.
    p1_after = _get_standings(app_client, "period=1")
    assert p1_after["status"] == "official"
    assert p1_after["has_provisional"] is False
    assert p1_after["provisional_match_ids"] == []
    assert {
        row["player_id"]: row["total"] for row in p1_after["rows"]
    } == official_totals

    # Period-2 filter and combined view both show the provisional increment.
    p2_body = _get_standings(app_client, "period=2")
    assert p2_body["status"] == "provisional"
    assert p2_body["provisional_match_ids"] == [semi_a_row["id"]]
    assert _row_by_pid(p2_body, team_captain)["total"] == 4  # 到阵 +1, 破阵 +3
    all_body = _get_standings(app_client)
    assert all_body["status"] == "provisional"
    assert _row_by_pid(all_body, team_captain)["total"] == (
        official_totals[team_captain] + 4
    )
    assert all_body["settled_periods"] == 1


def test_standings_settled_period_snapshot_ignores_later_period_entrants(
    app_client, fixed_clock, db_path
):
    """A settled period=1 snapshot keeps its 20 entrants after period 2 starts."""
    from tests.p4_helpers import DAY_MS, add_period

    scene = _tc39_scene()
    sid, pid = scene["season_id"], scene["period_id"]
    t2, t3 = scene["teams"][2], scene["teams"][3]
    semi_a, semi_b, final_id = (
        scene["matches"][("semi", 1)],
        scene["matches"][("semi", 2)],
        scene["matches"][("final", 1)],
    )
    ops_login(app_client)
    post_result(app_client, semi_a, t2)
    post_result(app_client, semi_b, t3)
    post_result(app_client, final_id, t2)
    settle(app_client, pid, confirm=True)

    p1_before = _get_standings(app_client, "period=1")
    assert len(p1_before["rows"]) == 20
    assert p1_before["status"] == "official"
    p1_captain_before = _get_standings(app_client, "period=1&track=captain")
    assert len(p1_captain_before["rows"]) == 4

    # Period 2 starts: one substitute (real roster-change API) and one acting
    # captain seat (period_captains) join period 2 after period 1 settled.
    fixed_clock.advance(DAY_MS)
    p2 = add_period(
        scene, period_no=2, completed_ms=clock.now_ms(), finalize=True
    )
    p2_id = p2["period_id"]
    ops_login(app_client)  # refresh 12h ops session
    extra_sub, extra_acting = scene["extras"][0], scene["extras"][1]
    rc = app_client.post(
        f"/api/ops/periods/{p2_id}/roster-change",
        json={
            "team_id": p2["teams"][1],
            "kind": "substitute",
            "out_player_id": scene["pokemon"][0],
            "in_player_id": extra_sub,
            "note": "第二期替补",
        },
    )
    assert rc.status_code == 200, rc.text
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE period_captains SET player_id = :acting, source = 'acting', "
                "       replaced_player_id = :replaced, created_at = :at "
                " WHERE period_id = :pid AND seed_no = 4"
            ),
            {
                "acting": extra_acting,
                "replaced": scene["captains"][3],
                "at": clock.db_now(),
                "pid": p2_id,
            },
        )

    # Settled period-1 snapshot: same 20 rows, ranks and captain track.
    p1_after = _get_standings(app_client, "period=1")
    assert p1_after["rows"] == p1_before["rows"]
    assert len(p1_after["rows"]) == 20
    p1_captain_after = _get_standings(app_client, "period=1&track=captain")
    assert p1_captain_after["rows"] == p1_captain_before["rows"]

    # The live all view is realtime: both new period-2 entrants appear.
    live = _get_standings(app_client)
    live_pids = {row["player_id"] for row in live["rows"]}
    assert len(live["rows"]) == 22
    assert extra_sub in live_pids
    assert extra_acting in live_pids
    assert _row_by_pid(live, extra_sub)["tracks_open"] == ["pokemon"]
    assert _row_by_pid(live, extra_acting)["tracks_open"] == ["captain"]
    live_captain_pids = {
        row["player_id"] for row in _get_standings(app_client, "track=captain")["rows"]
    }
    assert extra_acting in live_captain_pids
    assert extra_sub not in live_captain_pids


def test_standings_once_mixed_withdrawn_captain_consistent_live_and_period(
    app_client, fixed_clock, db_path
):
    """A captain who withdrew before settlement keeps captain attribution."""
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0 = scene["captains"][0]
    # Elected at FIXED_NOW_MS but withdrawn before settled_at (FIXED_NOW_MS+1000).
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE season_captains SET status = 'withdrawn', withdrawn_at = :at "
                " WHERE season_id = :sid AND player_id = :pid"
            ),
            {"sid": sid, "pid": c0, "at": iso(FIXED_NOW_MS + 500)},
        )
    insert_ledger(sid, pid, c0, "yongqi", -2, board="captain", event_key="wd:c0:cap")
    insert_ledger(sid, pid, c0, "yongqi", -7, board="pokemon", event_key="wd:c0:poke")
    insert_ledger(sid, None, c0, "laoliu", 5, board=None, event_key="wd:c0:once")

    live = _get_standings(app_client)
    period1 = _get_standings(app_client, "period=1")
    for body in (live, period1):
        row = _row_by_pid(body, c0)
        assert row["total"] == -4
        # -2 explicit captain board + 5 老六 (ever-captain attribution).
        assert row["track_captain"] == 3
        assert row["track_pokemon"] == -7
        assert row["tracks_open"] == ["captain", "pokemon"]
    assert _row_by_pid(live, c0)["rank"] == _row_by_pid(period1, c0)["rank"]
