"""P5-A tests: honors and hall-of-fame read model (``GET /api/honors``).

Covers FR-13.1–13.3, ``docs/honors.md`` and TC-39:

- first period empty / unsettled (provisional) periods never produce formal
  honors; settled periods do;
- tie sharing and rank skipping (1, 1, 3), empty-board vacancy, negative-score
  winners, "至少发生一次" for count-based honors;
- 卫冕冠军, 当期 MVP (draft/captain scores included, once_mixed 老六/错付
  excluded from the period board but counted in cumulative), 复仇者;
- per-period history retained when a later period breaks a tie;
- season hall of fame: finished + settled gate, all six entries, 最强羁绊
  pair/match dedupe, 伯乐 distinct pokemon across periods incl. substitutes,
  unsettled-period rows excluded, tie sharing; ended_early keeps history and
  leaves season awards vacant; ongoing/finished-without-settlement states;
- privacy whitelist, anonymization reflection, read-only GETs.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from app import db
from tests.p4_helpers import (
    FIXED_NOW_MS,
    add_period,
    add_relation,
    create_season,
    insert_ledger,
    iso,
    ledger_rows as fetch_ledger_rows,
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

HONOR_CODES = [
    "leader_goose",
    "captain_king",
    "strongest_pokemon",
    "defending_champion",
    "period_mvp",
    "avenger",
]

HONOR_NAMES = ["领头鹅", "话事之王", "最强宝可梦", "卫冕冠军", "当期 MVP", "复仇者"]

HALL_CODES = [
    "legend_captain",
    "pokemon_master",
    "champion_harvester",
    "nemesis_finisher",
    "best_bond",
    "talent_scout",
]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get_honors(client, query: str = "") -> dict[str, Any]:
    url = "/api/honors" + (f"?{query}" if query else "")
    resp = client.get(url)
    assert resp.status_code == 200, f"{resp.status_code} {resp.text}"
    return resp.json()


def _honor(body: dict[str, Any], code: str) -> dict[str, Any]:
    return next(item for item in body["honors"] if item["code"] == code)


def _hall_entry(hall: dict[str, Any], code: str) -> dict[str, Any]:
    return next(item for item in hall["entries"] if item["code"] == code)


def _collect(value: Any, keys: set[str], strings: list[str]) -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            keys.add(str(key))
            _collect(nested, keys, strings)
    elif isinstance(value, list):
        for item in value:
            _collect(item, keys, strings)
    elif isinstance(value, str):
        strings.append(value)


def _assert_no_private(value: Any) -> None:
    keys: set[str] = set()
    strings: list[str] = []
    _collect(value, keys, strings)
    assert not (keys & FORBIDDEN_KEYS), keys & FORBIDDEN_KEYS
    joined = "\n".join(strings)
    assert "wx_" not in joined
    assert "98765" not in joined
    assert "scrypt$" not in joined


def _insert_period_row(season_id: int, period_no: int, status: str = "settled") -> int:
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


def _insert_match(
    period_id: int,
    stage: str,
    slot: int,
    team_a: int | None,
    team_b: int | None,
    winner_team: int | None,
    *,
    status: str = "done",
    played_at: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO period_matches "
                    "  (period_id, stage, slot, team_a, team_b, status, winner_team, "
                    "   played_at, created_at) "
                    "VALUES (:pid, :stage, :slot, :ta, :tb, :status, :winner, "
                    "        :played_at, :at) RETURNING id"
                ),
                {
                    "pid": int(period_id),
                    "stage": stage,
                    "slot": int(slot),
                    "ta": team_a,
                    "tb": team_b,
                    "status": status,
                    "winner": winner_team,
                    "played_at": played_at,
                    "at": iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def _insert_substitute(
    period_id: int,
    team_id: int,
    out_player_id: int,
    in_player_id: int,
    created_at: str,
) -> None:
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO roster_changes "
                "  (period_id, team_id, kind, seq, out_player_id, in_player_id, "
                "   note, decided_by, created_at) "
                "VALUES (:pid, :tid, 'substitute', 1, :out_id, :in_id, '替补', 'ops', :at)"
            ),
            {
                "pid": int(period_id),
                "tid": int(team_id),
                "out_id": int(out_player_id),
                "in_id": int(in_player_id),
                "at": created_at,
            },
        )


def _ledger_snapshot(season_id: int) -> list[tuple[int, str]]:
    return [(int(r["id"]), str(r["event_key"])) for r in fetch_ledger_rows(season_id=season_id)]


def _ranking_ranks(entry: dict[str, Any]) -> list[int]:
    return [int(item["rank"]) for item in entry["ranking"]]


# ---------------------------------------------------------------------------
# Empty / validation / read-only
# ---------------------------------------------------------------------------


def test_honors_empty_no_season_validation_and_readonly(app_client, db_path):
    body = _get_honors(app_client)
    assert body["season"] is None
    assert body["status"] == "empty"
    assert body["period_filter"] == "all"
    assert body["scope"] == "all"
    assert body["settled_periods"] == 0
    assert body["has_settled"] is False
    assert body["history"] == []
    assert [h["code"] for h in body["honors"]] == HONOR_CODES
    assert [h["name"] for h in body["honors"]] == HONOR_NAMES
    for honor in body["honors"]:
        assert honor["players"] == []
        assert honor["ranking"] == []
        assert honor["vacant"] is True
        assert honor["tied"] is False
        assert honor["shared_rank"] is None
        assert honor["period_no"] is None
        assert honor["note"]
    hall = body["hall_of_fame"]
    assert hall["available"] is False
    assert hall["ended_early"] is False
    assert hall["entries"] == []
    assert body["generated_at"]
    _assert_no_private(body)

    resp = app_client.get("/api/honors?period=2")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
    for bad in ("period=foo", "period=0", "period=-1"):
        resp_bad = app_client.get(f"/api/honors?{bad}")
        assert resp_bad.status_code == 400, bad
        assert resp_bad.json()["code"] == "validation_error"
    # Public read-only: no write route.
    assert app_client.post("/api/honors", json={}).status_code in (404, 405)


# ---------------------------------------------------------------------------
# Full settle flow: draft titles alone never produce honors; provisional ignored
# ---------------------------------------------------------------------------


def test_honors_first_period_empty_until_settled_and_provisional_ignored(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        periods_total=2,
        finalize=True,
        relation_specs=[(("c", 0), ("p", 0), "grudge")],
    )
    sid, pid = scene["season_id"], scene["period_id"]
    # Draft completion already booked a draft title (懦夫 −3) into the ledger.
    draft_rows = fetch_ledger_rows(season_id=sid, period_id=pid)
    assert any(r["title_code"] == "nuofu" for r in draft_rows)

    body = _get_honors(app_client)
    assert body["status"] == "pending"
    assert body["settled_periods"] == 0
    assert body["history"] == []
    assert all(h["vacant"] is True and h["players"] == [] for h in body["honors"])

    p1 = _get_honors(app_client, "period=1")
    assert p1["status"] == "pending"
    assert p1["period_filter"] == 1
    assert p1["period"]["period_no"] == 1
    assert p1["period"]["status"] == "drafted"
    assert all(h["vacant"] is True and h["players"] == [] for h in p1["honors"])
    assert p1["honors"][0]["period_no"] == 1
    assert app_client.get("/api/honors?period=2").status_code == 404

    ops_login(app_client)
    semi_a = scene["matches"][("semi", 1)]
    semi_b = scene["matches"][("semi", 2)]
    rows_by_id = {int(m["id"]): m for m in scene["match_rows"]}
    post_result(app_client, semi_a, rows_by_id[semi_a]["team_a"])
    post_result(app_client, semi_b, rows_by_id[semi_b]["team_a"])
    final_row = rows(
        "SELECT * FROM period_matches WHERE period_id = :pid AND stage = 'final'",
        {"pid": pid},
    )[0]
    assert final_row["team_a"] is not None and final_row["team_b"] is not None
    final_winner = int(final_row["team_a"])
    post_result(app_client, int(final_row["id"]), final_winner)

    # Provisional results exist on /api/standings but honors stay formal-only.
    provisional = _get_honors(app_client)
    assert provisional["status"] == "pending"
    assert provisional["history"] == []
    assert all(h["players"] == [] for h in provisional["honors"])

    settled = settle(app_client, pid, confirm=True)
    assert settled["confirmed"] is True
    ledger_after_settle = _ledger_snapshot(sid)

    official = _get_honors(app_client)
    assert official["status"] == "official"
    assert official["settled_periods"] == 1
    assert len(official["history"]) == 1
    assert official["history"][0]["period_no"] == 1
    assert official["history"][0]["period_id"] == pid
    assert official["history"][0]["honors"] == official["honors"]
    assert _get_honors(app_client, "period=1")["honors"] == official["honors"]

    honors = {item["code"]: item for item in official["honors"]}
    duoguan_pids = {
        int(r["player_id"])
        for r in fetch_ledger_rows(season_id=sid, period_id=pid)
        if r["title_code"] == "duoguan"
    }
    assert duoguan_pids
    assert {p["player_id"] for p in honors["defending_champion"]["players"]} == duoguan_pids
    for code in (
        "leader_goose",
        "captain_king",
        "strongest_pokemon",
        "defending_champion",
        "period_mvp",
    ):
        assert honors[code]["vacant"] is False, code
        assert honors[code]["players"], code
        assert honors[code]["period_no"] == 1, code
        assert honors[code]["shared_rank"] == 1, code
        assert honors[code]["ranking"], code
    for honor in official["honors"]:
        for player in honor["players"]:
            assert set(player) >= {"player_id", "nickname", "rank", "value", "value_label"}

    # Season still ongoing (1 of 2 periods): hall stays empty.
    hall = official["hall_of_fame"]
    assert hall["available"] is False
    assert hall["ended_early"] is False
    assert hall["entries"] == []
    assert "尚未结束" in hall["message"]

    # Read-only GETs never mutate the ledger.
    _get_honors(app_client)
    _get_honors(app_client, "period=1")
    assert _ledger_snapshot(sid) == ledger_after_settle
    _assert_no_private(official)


# ---------------------------------------------------------------------------
# Ties / rank skipping / negative scores / empty board / anonymization
# ---------------------------------------------------------------------------


def test_honors_ties_rank_skip_negative_empty_board_and_anonymized(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0, c1, c2, c3 = scene["captains"]
    p0, p1, p2, p3 = scene["pokemon"][0], scene["pokemon"][1], scene["pokemon"][2], scene["pokemon"][3]

    # Settled period, no recorded ledger rows: settled board is genuinely empty.
    empty = _get_honors(app_client)
    assert empty["status"] == "official"
    assert empty["settled_periods"] == 1
    assert len(empty["history"]) == 1
    for honor in empty["honors"]:
        assert honor["vacant"] is True
        assert honor["players"] == []
        assert honor["ranking"] == []
        assert honor["note"]
    assert empty["hall_of_fame"]["available"] is False

    # Captain track: c0/c1 tie at 11; c2/c3 tie at 1 (includes 懦夫 −3 draft).
    for cap in (c0, c1):
        insert_ledger(sid, pid, cap, "daozhen", 1, board="captain", event_key=f"t:dz:{cap}")
        insert_ledger(sid, pid, cap, "pozhen", 3, board="captain", event_key=f"t:pz:{cap}")
        insert_ledger(sid, pid, cap, "shouren", 7, board="captain", event_key=f"t:sr:{cap}")
    insert_ledger(sid, pid, c2, "daozhen", 1, board="captain", event_key="t:dz:c2")
    insert_ledger(sid, pid, c2, "pozhen", 3, board="captain", event_key="t:pz:c2")
    insert_ledger(sid, pid, c2, "nuofu", -3, board="captain", event_key="t:nf:c2")
    insert_ledger(sid, pid, c3, "daozhen", 1, board="captain", event_key="t:dz:c3")

    # Pokemon track: p0/p2 tie at 8; p3 7; p1 negative (-4).
    for poke in (p0, p2):
        insert_ledger(sid, pid, poke, "daozhen", 1, board="pokemon", event_key=f"t:dz:{poke}")
        insert_ledger(sid, pid, poke, "pozhen", 3, board="pokemon", event_key=f"t:pz:{poke}")
        insert_ledger(sid, pid, poke, "heima", 3, board="pokemon", event_key=f"t:hm:{poke}")
        insert_ledger(sid, pid, poke, "qiguxiangdang", 1, board="pokemon", event_key=f"t:qg:{poke}")
    insert_ledger(sid, pid, p3, "daozhen", 1, board="pokemon", event_key="t:dz:p3")
    insert_ledger(sid, pid, p3, "pozhen", 3, board="pokemon", event_key="t:pz:p3")
    insert_ledger(sid, pid, p3, "heima", 3, board="pokemon", event_key="t:hm:p3")
    insert_ledger(sid, pid, p1, "daozhen", 1, board="pokemon", event_key="t:dz:p1")
    insert_ledger(sid, pid, p1, "yongqi", -5, board="pokemon", event_key="t:yq:p1")

    # 夺冠 for the final winning team (c0 + p0,p1,p2,p3) plus c1 (shared
    # 卫冕冠军 / balanced captain-track tie with c0).
    for winner in (c0, c1, p0, p1, p2, p3):
        insert_ledger(
            sid, pid, winner, "duoguan", 5,
            board="captain" if winner in (c0, c1) else "pokemon",
            event_key=f"t:dg:{winner}",
        )

    body = _get_honors(app_client)
    honors = {item["code"]: item for item in body["honors"]}

    # 领头鹅: c0/c1 tie at 16 -> rank 1 shared; p0/p2 13 rank 3; p3 rank 5.
    leader = honors["leader_goose"]
    assert {p["player_id"] for p in leader["players"]} == {c0, c1}
    assert leader["players"][0]["value"] == 16
    assert leader["tied"] is True
    assert _ranking_ranks(leader) == [1, 1, 3, 3, 5, 6, 6, 6]
    assert leader["ranking"][0]["value"] == 16
    assert {leader["ranking"][2]["player_id"], leader["ranking"][3]["player_id"]} == {p0, p2}
    assert leader["ranking"][2]["value"] == 13
    assert leader["ranking"][4]["player_id"] == p3
    assert leader["ranking"][4]["value"] == 12
    assert leader["ranking"][-1]["value"] == 1
    # tie flags: shared rank 3 marked tied, rank 5 not.
    assert leader["ranking"][2]["tied"] is True
    assert leader["ranking"][4]["tied"] is False

    # 话事之王: c0/c1 tie at 16 -> next rank 3 (1, 1, 3, 3).
    captain_king = honors["captain_king"]
    assert {p["player_id"] for p in captain_king["players"]} == {c0, c1}
    assert captain_king["tied"] is True
    assert _ranking_ranks(captain_king) == [1, 1, 3, 3]
    assert all(p["value"] == 16 for p in captain_king["players"])
    by_pid = {p["player_id"]: p for p in captain_king["ranking"]}
    assert by_pid[c2]["value"] == 1  # 1 + 3 − 3 (draft 懦夫 included)
    assert by_pid[c2]["rank"] == 3
    assert by_pid[c3]["rank"] == 3

    # 最强宝可梦: p0/p2 tie at 13 -> p3 rank 3; p1 negative in ranking.
    strongest = honors["strongest_pokemon"]
    assert {p["player_id"] for p in strongest["players"]} == {p0, p2}
    assert strongest["tied"] is True
    assert _ranking_ranks(strongest) == [1, 1, 3, 4]
    poke_by_pid = {p["player_id"]: p for p in strongest["ranking"]}
    assert poke_by_pid[p3]["value"] == 12
    assert poke_by_pid[p1]["value"] == 1  # -4 + 5 夺冠
    assert poke_by_pid[p1]["track_pokemon"] == 1
    assert poke_by_pid[p1]["track_captain"] == 0

    # 卫冕冠军: all 夺冠 members share rank 1.
    champion = honors["defending_champion"]
    assert {p["player_id"] for p in champion["players"]} == {c0, c1, p0, p1, p2, p3}
    assert champion["tied"] is True
    assert len(champion["ranking"]) == 6
    assert all(item["rank"] == 1 and item["value"] == 1 for item in champion["ranking"])

    # 当期 MVP: c0/c1 tie at 16; p0/p2 13 share rank 3; draft scores included (c2 = 1).
    mvp = honors["period_mvp"]
    assert {p["player_id"] for p in mvp["players"]} == {c0, c1}
    assert mvp["tied"] is True
    assert _ranking_ranks(mvp) == [1, 1, 3, 3, 5, 6, 6, 6]
    mvp_by_pid = {p["player_id"]: p for p in mvp["ranking"]}
    assert mvp_by_pid[c2]["value"] == 1

    # 复仇者: c0/c1 tie with 1 手刃 each; players with 0 are not listed.
    avenger = honors["avenger"]
    assert {p["player_id"] for p in avenger["players"]} == {c0, c1}
    assert avenger["tied"] is True
    assert len(avenger["ranking"]) == 2
    assert all(p["value"] == 1 for p in avenger["players"])

    # History record matches the current view for period 1.
    assert body["history"][0]["honors"] == body["honors"]
    assert _get_honors(app_client, "period=1")["honors"] == body["honors"]
    _assert_no_private(body)

    # Anonymized winners keep their (anonymized) public nickname only.
    original_nick = rows("SELECT nickname FROM players WHERE id = :pid", {"pid": c0})[0]["nickname"]
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE players SET nickname = :nick, status = 'withdrawn', "
                "       anonymized_at = :at, steam_friend_code = NULL, "
                "       wechat_nick = NULL, password_hash = NULL "
                " WHERE id = :id"
            ),
            {"nick": f"已删除-{c0}", "at": iso(FIXED_NOW_MS), "id": c0},
        )
    after = _get_honors(app_client)
    censored = json.dumps(after, ensure_ascii=False)
    assert original_nick not in censored
    assert f"已删除-{c0}" in censored
    leader_after = _honor(after, "leader_goose")
    assert c0 in {p["player_id"] for p in leader_after["players"]}
    assert any(
        p["player_id"] == c0 and p["nickname"] == f"已删除-{c0}"
        for p in leader_after["players"]
    )
    _assert_no_private(after)


def test_honors_negative_scores_can_still_top_flowing_honors(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0 = scene["captains"][0]
    p0 = scene["pokemon"][0]
    insert_ledger(sid, pid, c0, "yongqi", -5, board="captain", event_key="neg:c0")
    insert_ledger(sid, pid, p0, "fuzhu", -7, board="pokemon", event_key="neg:p0")

    body = _get_honors(app_client)
    leader = _honor(body, "leader_goose")
    assert [p["player_id"] for p in leader["players"]] == [c0]
    assert leader["players"][0]["value"] == -5
    assert leader["players"][0]["value_label"] == "总分 -5 分"
    assert _ranking_ranks(leader) == [1, 2]
    assert leader["ranking"][1]["value"] == -7

    captain = _honor(body, "captain_king")
    assert [p["player_id"] for p in captain["players"]] == [c0]
    assert captain["players"][0]["value"] == -5

    pokemon = _honor(body, "strongest_pokemon")
    assert [p["player_id"] for p in pokemon["players"]] == [p0]
    assert pokemon["players"][0]["value"] == -7

    mvp = _honor(body, "period_mvp")
    assert [p["player_id"] for p in mvp["players"]] == [c0]
    assert mvp["players"][0]["value"] == -5
    assert _ranking_ranks(mvp) == [1, 2]

    assert _honor(body, "avenger")["vacant"] is True
    assert _honor(body, "defending_champion")["vacant"] is True
    assert body["status"] == "official"
    _assert_no_private(body)


# ---------------------------------------------------------------------------
# Per-period history retention across periods
# ---------------------------------------------------------------------------


def test_honors_history_retains_tie_after_next_period_breaks_it(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, p1_id = scene["season_id"], scene["period_id"]
    c0, c1 = scene["captains"][0], scene["captains"][1]
    p0 = scene["pokemon"][0]

    # Period 1: c0 and c1 tie at 10 on captain track (and total).
    insert_ledger(sid, p1_id, c0, "shouren", 7, board="captain", event_key="h:p1:c0:sr")
    insert_ledger(sid, p1_id, c0, "pozhen", 3, board="captain", event_key="h:p1:c0:pz")
    insert_ledger(sid, p1_id, c1, "shouren", 7, board="captain", event_key="h:p1:c1:sr")
    insert_ledger(sid, p1_id, c1, "pozhen", 3, board="captain", event_key="h:p1:c1:pz")
    insert_ledger(sid, p1_id, p0, "pozhen", 3, board="pokemon", event_key="h:p1:p0:pz")

    body1 = _get_honors(app_client)
    assert body1["settled_periods"] == 1
    assert len(body1["history"]) == 1
    leader1 = _honor(body1, "leader_goose")
    assert {p["player_id"] for p in leader1["players"]} == {c0, c1}
    assert leader1["tied"] is True
    assert leader1["period_no"] == 1
    assert _ranking_ranks(leader1) == [1, 1, 3]
    assert {p["player_id"] for p in _honor(body1, "captain_king")["players"]} == {c0, c1}
    assert _honor(body1, "strongest_pokemon")["players"][0]["player_id"] == p0
    assert _honor(body1, "defending_champion")["vacant"] is True
    assert _honor(body1, "avenger")["tied"] is True

    # Period 2: c1 pulls ahead alone (+11 captain track).
    p2_id = _insert_period_row(sid, 2, "settled")
    insert_ledger(sid, p2_id, c1, "shouren", 7, board="captain", event_key="h:p2:c1:sr")
    insert_ledger(sid, p2_id, c1, "pozhen", 3, board="captain", event_key="h:p2:c1:pz")
    insert_ledger(sid, p2_id, c1, "daozhen", 1, board="captain", event_key="h:p2:c1:dz")

    latest = _get_honors(app_client)
    assert latest["settled_periods"] == 2
    assert len(latest["history"]) == 2
    assert [rec["period_no"] for rec in latest["history"]] == [1, 2]
    assert latest["latest_settled_period"]["period_no"] == 2

    latest_leader = _honor(latest, "leader_goose")
    assert [p["player_id"] for p in latest_leader["players"]] == [c1]
    assert latest_leader["players"][0]["value"] == 21
    assert latest_leader["tied"] is False
    assert latest_leader["period_no"] == 2
    latest_cap = _honor(latest, "captain_king")
    assert [p["player_id"] for p in latest_cap["players"]] == [c1]
    # c0 still on the cumulative board at rank 2.
    cap_by_pid = {p["player_id"]: p for p in latest_cap["ranking"]}
    assert cap_by_pid[c0]["value"] == 10
    assert cap_by_pid[c0]["rank"] == 2
    # Period-scoped honors do not carry over: no 夺冠 in period 2.
    assert _honor(latest, "defending_champion")["vacant"] is True
    assert _honor(latest, "defending_champion")["note"]
    assert [p["player_id"] for p in _honor(latest, "avenger")["players"]] == [c1]
    assert _honor(latest, "avenger")["players"][0]["value"] == 1

    # History is immutable: period 1 still shows the shared title.
    history1 = latest["history"][0]
    h1_leader = next(h for h in history1["honors"] if h["code"] == "leader_goose")
    assert {p["player_id"] for p in h1_leader["players"]} == {c0, c1}
    assert h1_leader["tied"] is True

    p1_only = _get_honors(app_client, "period=1")
    assert p1_only["honors"] == history1["honors"]
    assert p1_only["status"] == "official"
    assert _honor(p1_only, "leader_goose")["tied"] is True

    p2_only = _get_honors(app_client, "period=2")
    assert p2_only["honors"] == latest["history"][1]["honors"]
    assert [p["player_id"] for p in _honor(p2_only, "leader_goose")["players"]] == [c1]
    assert _get_honors(app_client)["honors"] == latest["history"][1]["honors"]
    assert app_client.get("/api/honors?period=3").status_code == 404

    # An unsettled future period: 200 pending with vacant templates.
    p3_id = _insert_period_row(sid, 3, "drafting")
    pending = _get_honors(app_client, "period=3")
    assert pending["status"] == "pending"
    assert pending["period"]["period_no"] == 3
    assert pending["settled_periods"] == 2
    assert all(h["vacant"] is True for h in pending["honors"])
    assert pending["honors"][0]["period_no"] == 3
    assert "尚未结算" in pending["honors"][0]["note"]
    # All-period view still points at the latest settled period.
    assert _get_honors(app_client)["honors"] == latest["history"][1]["honors"]
    assert p3_id  # silence linters


# ---------------------------------------------------------------------------
# 当期 MVP exclusions: once_mixed only enters cumulative
# ---------------------------------------------------------------------------


def test_honors_period_mvp_excludes_once_mixed_but_cumulative_includes_it(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0, c1 = scene["captains"][0], scene["captains"][1]
    p5 = scene["pokemon"][5]

    # Period rows (draft score included for c0): c0 = -3 + 3 = 0; c1 = 4; p5 = 4.
    insert_ledger(sid, pid, c0, "nuofu", -3, board="captain", event_key="m:p1:c0:nf")
    insert_ledger(sid, pid, c0, "pozhen", 3, board="captain", event_key="m:p1:c0:pz")
    insert_ledger(sid, pid, c1, "daozhen", 1, board="captain", event_key="m:p1:c1:dz")
    insert_ledger(sid, pid, c1, "pozhen", 3, board="captain", event_key="m:p1:c1:pz")
    insert_ledger(sid, pid, p5, "daozhen", 1, board="pokemon", event_key="m:p1:p5:dz")
    insert_ledger(sid, pid, p5, "pozhen", 3, board="pokemon", event_key="m:p1:p5:pz")

    # One-off mixed-fill rows (period_id NULL, board NULL): p5 老六 +5, c0 错付 -5.
    insert_ledger(
        sid, None, p5, "laoliu", 5, board=None,
        counterpart_id=c0, event_key="once:s1:laoliu:p5:c0",
    )
    insert_ledger(
        sid, None, c0, "cuofu", -5, board=None,
        counterpart_id=p5, event_key="once:s1:cuofu:c0:p5",
    )

    body = _get_honors(app_client)
    mvp = _honor(body, "period_mvp")
    # Period board: c1 and p5 tie at 4; p5's 老六 +5 must NOT count for the period.
    assert {p["player_id"] for p in mvp["players"]} == {c1, p5}
    assert mvp["tied"] is True
    mvp_by_pid = {p["player_id"]: p for p in mvp["ranking"]}
    assert mvp_by_pid[p5]["value"] == 4
    assert mvp_by_pid[c1]["value"] == 4
    assert mvp_by_pid[c0]["value"] == 0  # -3 懦夫 + 3 破阵 (选人得分 included)

    # Cumulative honors DO include the one-off 老六/错付 rows (read-time track):
    # p5: 4 + 5 = 9 (pokemon); c1: 4; c0: 0 - 5 = -5 (captain via season_captains).
    leader = _honor(body, "leader_goose")
    assert [p["player_id"] for p in leader["players"]] == [p5]
    assert leader["players"][0]["value"] == 9
    leader_by_pid = {p["player_id"]: p for p in leader["ranking"]}
    assert leader_by_pid[c0]["value"] == -5
    assert leader_by_pid[c0]["rank"] == 3
    assert [1, 2, 3] == _ranking_ranks(leader)

    captain_king = _honor(body, "captain_king")
    assert [p["player_id"] for p in captain_king["players"]] == [c1]
    assert captain_king["players"][0]["value"] == 4
    cap_by_pid = {p["player_id"]: p for p in captain_king["ranking"]}
    assert cap_by_pid[c0]["value"] == -5  # 错付 attributed to captain track
    assert cap_by_pid[c0]["rank"] == 2

    strongest = _honor(body, "strongest_pokemon")
    assert [p["player_id"] for p in strongest["players"]] == [p5]
    assert strongest["players"][0]["value"] == 9  # 4 + 老六 5

    # Count-based honor with no 手刃 rows is vacant.
    avenger = _honor(body, "avenger")
    assert avenger["vacant"] is True
    assert avenger["players"] == []
    assert "至少发生一次" in avenger["note"]

    # Period 1 record = all-period view.
    assert body["history"][0]["honors"] == body["honors"]
    _assert_no_private(body)


# ---------------------------------------------------------------------------
# ended_early
# ---------------------------------------------------------------------------


def test_honors_ended_early_keeps_history_and_leaves_hall_vacant(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        season_status="ended_early",
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0 = scene["captains"][0]
    p0 = scene["pokemon"][0]
    insert_ledger(sid, pid, c0, "pozhen", 3, board="captain", event_key="e:p1:c0:pz")
    insert_ledger(sid, pid, p0, "pozhen", 3, board="pokemon", event_key="e:p1:p0:pz")

    body = _get_honors(app_client)
    assert body["season"]["status"] == "ended_early"
    assert body["settled_periods"] == 1
    assert body["status"] == "official"
    assert len(body["history"]) == 1
    leader = _honor(body, "leader_goose")
    assert {p["player_id"] for p in leader["players"]} == {c0, p0}
    assert leader["tied"] is True
    assert len(body["history"][0]["honors"]) == 6

    hall = body["hall_of_fame"]
    assert hall["available"] is False
    assert hall["ended_early"] is True
    assert hall["entries"] == []
    assert "提前结束" in hall["message"]
    assert "空缺" in hall["message"]
    assert _get_honors(app_client, "period=1")["honors"] == body["honors"]


def test_honors_ended_early_without_settled_periods(
    app_client, fixed_clock, db_path
):
    seed_scene(
        season_status="ended_early",
        finalize=False,
        period_status="drafting",
        with_draft_state=False,
    )
    body = _get_honors(app_client)
    assert body["season"]["status"] == "ended_early"
    assert body["settled_periods"] == 0
    assert body["status"] == "pending"
    assert body["history"] == []
    assert all(h["vacant"] is True and h["players"] == [] for h in body["honors"])
    hall = body["hall_of_fame"]
    assert hall["available"] is False
    assert hall["ended_early"] is True
    assert hall["entries"] == []
    assert "提前结束" in hall["message"]


# ---------------------------------------------------------------------------
# Season hall of fame: finished + all six entries + dedupe
# ---------------------------------------------------------------------------


def test_honors_hall_of_fame_finished_all_entries_and_dedupe(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        season_status="finished",
        periods_total=2,
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, p1_id = scene["season_id"], scene["period_id"]
    c0, c1, c2, c3 = scene["captains"]
    p0, p1, p7, p8, p15 = (
        scene["pokemon"][0],
        scene["pokemon"][1],
        scene["pokemon"][7],
        scene["pokemon"][8],
        scene["pokemon"][15],
    )
    e0 = scene["extras"][0]
    p2 = add_period(
        scene,
        period_no=2,
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    p2_id = p2["period_id"]
    # Unsettled period 3 rows must never leak into formal honors/hall.
    p3_id = _insert_period_row(sid, 3, "drafted")

    # ---- Matches for 伯乐 / 羁绊 dedupe (settled periods only) ----
    # Period 1: team 1 (c0) wins; team 3 (c2) wins -> 4 distinct pokemon each.
    m_p1_c0 = _insert_match(
        p1_id, "semi", 1, scene["teams"][1], scene["teams"][2], scene["teams"][1],
        played_at=iso(FIXED_NOW_MS + 1000),
    )
    _insert_match(
        p1_id, "semi", 2, scene["teams"][3], scene["teams"][4], scene["teams"][3],
        played_at=iso(FIXED_NOW_MS + 1000),
    )
    # Period 2: team 1 wins again with a substitute p15 -> e0; union across
    # periods = {p0, p7, p8, p15, e0} = 5 distinct pokemon (deduped across periods).
    _insert_substitute(
        p2_id, p2["teams"][1], p15, e0, iso(FIXED_NOW_MS + 500)
    )
    m_p2_c0 = _insert_match(
        p2_id, "semi", 1, p2["teams"][1], p2["teams"][2], p2["teams"][1],
        played_at=iso(FIXED_NOW_MS + 1000),
    )
    # Pending matches provide valid ids for extra jizhang rows without
    # affecting 伯乐 (pending never counts as a win).
    m_p2_pending = _insert_match(
        p2_id, "semi", 2, p2["teams"][3], p2["teams"][4], None, status="pending"
    )
    m_p3_pending = _insert_match(p3_id, "final", 1, None, None, None, status="pending")

    # ---- Ledger for period 1 ----
    insert_ledger(sid, p1_id, c0, "duoguan", 5, board="captain", event_key="hall:p1:c0:dg")
    insert_ledger(sid, p1_id, c0, "pozhen", 3, board="captain", event_key="hall:p1:c0:pz")
    insert_ledger(sid, p1_id, c1, "duoguan", 5, board="captain", event_key="hall:p1:c1:dg")
    insert_ledger(sid, p1_id, p0, "jizhang", 5, board="pokemon", counterpart_id=p7, match_id=m_p1_c0, event_key="hall:p1:p0:jz")
    insert_ledger(sid, p1_id, p7, "jizhang", 5, board="pokemon", counterpart_id=p0, match_id=m_p1_c0, event_key="hall:p1:p7:jz")
    insert_ledger(sid, p1_id, p15, "shouren", 7, board="pokemon", counterpart_id=p1, event_key="hall:p1:p15:sr")
    insert_ledger(sid, p1_id, p1, "fuzhu", -7, board="pokemon", counterpart_id=p15, event_key="hall:p1:p1:fz")

    # ---- Ledger for period 2 ----
    insert_ledger(sid, p2_id, c0, "duoguan", 5, board="captain", event_key="hall:p2:c0:dg")
    insert_ledger(sid, p2_id, c1, "pozhen", 3, board="captain", event_key="hall:p2:c1:pz")
    insert_ledger(sid, p2_id, p0, "jizhang", 5, board="pokemon", counterpart_id=p7, match_id=m_p2_c0, event_key="hall:p2:p0:jz1")
    insert_ledger(sid, p2_id, p7, "jizhang", 5, board="pokemon", counterpart_id=p0, match_id=m_p2_c0, event_key="hall:p2:p7:jz1")
    insert_ledger(sid, p2_id, p0, "jizhang", 5, board="pokemon", counterpart_id=p8, match_id=m_p2_pending, event_key="hall:p2:p0:jz2")
    insert_ledger(sid, p2_id, p8, "jizhang", 5, board="pokemon", counterpart_id=p0, match_id=m_p2_pending, event_key="hall:p2:p8:jz2")
    insert_ledger(sid, p2_id, p15, "shouren", 7, board="pokemon", counterpart_id=p1, event_key="hall:p2:p15:sr")
    insert_ledger(sid, p2_id, p1, "fuzhu", -7, board="pokemon", counterpart_id=p15, event_key="hall:p2:p1:fz")

    # ---- Unsettled period 3 rows (excluded) ----
    insert_ledger(sid, p3_id, c1, "duoguan", 5, board="captain", event_key="hall:p3:c1:dg")
    insert_ledger(sid, p3_id, p0, "jizhang", 5, board="pokemon", counterpart_id=p8, match_id=m_p3_pending, event_key="hall:p3:p0:jz")
    insert_ledger(sid, p3_id, p8, "jizhang", 5, board="pokemon", counterpart_id=p0, match_id=m_p3_pending, event_key="hall:p3:p8:jz")

    body = _get_honors(app_client)
    assert body["season"]["status"] == "finished"
    assert body["settled_periods"] == 2
    assert body["latest_period"]["period_no"] == 3
    assert len(body["history"]) == 2
    assert [rec["period_no"] for rec in body["history"]] == [1, 2]
    assert body["honors"] == body["history"][1]["honors"]
    # Flowing honors period 2 (latest settled): duoguan c0 only.
    assert {p["player_id"] for p in _honor(body, "defending_champion")["players"]} == {c0}
    assert _honor(body, "defending_champion")["period_no"] == 2
    # Period 1 record keeps its own 夺冠 members (c0, c1) and excludes period 3.
    p1_honor = next(h for h in body["history"][0]["honors"] if h["code"] == "defending_champion")
    assert {p["player_id"] for p in p1_honor["players"]} == {c0, c1}

    hall = body["hall_of_fame"]
    assert hall["available"] is True
    assert hall["ended_early"] is False
    assert hall["message"] is None
    assert [entry["code"] for entry in hall["entries"]] == HALL_CODES
    assert [entry["name"] for entry in hall["entries"]] == [
        "传奇话事人",
        "宝可梦大师",
        "冠军收割机",
        "宿敌终结者",
        "最强羁绊",
        "伯乐",
    ]

    legend = _hall_entry(hall, "legend_captain")
    assert [p["player_id"] for p in legend["players"]] == [c0]
    assert legend["players"][0]["value"] == 13  # 5 + 3 + 5
    assert legend["tied"] is False
    assert _ranking_ranks(legend) == [1, 2]
    assert legend["ranking"][1]["player_id"] == c1
    assert legend["ranking"][1]["value"] == 8  # p3 duoguan excluded

    master = _hall_entry(hall, "pokemon_master")
    assert [p["player_id"] for p in master["players"]] == [p0]
    assert master["players"][0]["value"] == 15  # 5 + 5 + 5
    master_by_pid = {p["player_id"]: p for p in master["ranking"]}
    assert master_by_pid[p15]["value"] == 14
    assert master_by_pid[p15]["rank"] == 2
    assert master_by_pid[p7]["value"] == 10
    assert master_by_pid[p8]["value"] == 5  # p3 jizhang excluded
    assert master_by_pid[p1]["value"] == -14  # negative reported as-is
    assert master_by_pid[p1]["rank"] == 5

    harvester = _hall_entry(hall, "champion_harvester")
    assert [p["player_id"] for p in harvester["players"]] == [c0]
    assert harvester["players"][0]["value"] == 2
    harv_by_pid = {p["player_id"]: p for p in harvester["ranking"]}
    assert harv_by_pid[c1]["value"] == 1  # p3 duoguan excluded
    assert harv_by_pid[c1]["rank"] == 2

    finisher = _hall_entry(hall, "nemesis_finisher")
    assert [p["player_id"] for p in finisher["players"]] == [p15]
    assert finisher["players"][0]["value"] == 2
    assert len(finisher["ranking"]) == 1

    bond = _hall_entry(hall, "best_bond")
    assert bond["tied"] is False
    assert bond["vacant"] is False
    assert len(bond["pairs"]) == 1
    top_pair = bond["pairs"][0]
    assert top_pair["pair"] == sorted([p0, p7])
    assert top_pair["value"] == 2  # two matches, each side's row deduped
    assert {p["player_id"] for p in bond["players"]} == {p0, p7}
    assert bond["players"][0]["value"] == 2
    assert all(p["value_label"].startswith("共同获胜 2 局") for p in bond["players"])
    bond_ranking = bond["ranking"]
    assert len(bond_ranking) == 2
    assert bond_ranking[0]["pair"] == sorted([p0, p7])
    assert bond_ranking[0]["value"] == 2
    assert bond_ranking[1]["pair"] == sorted([p0, p8])
    assert bond_ranking[1]["value"] == 1  # p3 jizhang excluded
    assert bond_ranking[1]["rank"] == 2

    scout = _hall_entry(hall, "talent_scout")
    assert [p["player_id"] for p in scout["players"]] == [c0]
    assert scout["players"][0]["value"] == 5
    assert scout["players"][0]["pokemon_count"] == 5
    assert {p["player_id"] for p in scout["players"][0]["pokemon"]} == {
        p0, p7, p8, p15, e0,
    }
    assert _ranking_ranks(scout) == [1, 2]
    scout_by_pid = {p["player_id"]: p for p in scout["ranking"]}
    assert scout_by_pid[c2]["value"] == 4
    assert scout_by_pid[c2]["rank"] == 2
    assert c3 not in scout_by_pid and c1 not in scout_by_pid  # never won

    _assert_no_private(body)


# ---------------------------------------------------------------------------
# Hall-of-fame ties + status gating
# ---------------------------------------------------------------------------


def test_honors_hall_of_fame_ties_share_across_all_entries(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        season_status="finished",
        periods_total=2,
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0, c1, c2, c3 = scene["captains"]
    p0, p2, p3, p4 = (
        scene["pokemon"][0],
        scene["pokemon"][2],
        scene["pokemon"][3],
        scene["pokemon"][4],
    )

    # 伯乐: c0's team and c2's team each win once with 4 distinct pokemon.
    m1 = _insert_match(
        pid, "semi", 1, scene["teams"][1], scene["teams"][2], scene["teams"][1]
    )
    m2 = _insert_match(
        pid, "semi", 2, scene["teams"][3], scene["teams"][4], scene["teams"][3]
    )

    # 传奇话事人 / 冠军收割机 / 宿敌终结者: c0 and c1 tie everywhere.
    for cap in (c0, c1):
        insert_ledger(sid, pid, cap, "daozhen", 1, board="captain", event_key=f"ht:{cap}:dz")
        insert_ledger(sid, pid, cap, "pozhen", 3, board="captain", event_key=f"ht:{cap}:pz")
        insert_ledger(sid, pid, cap, "shouren", 7, board="captain", event_key=f"ht:{cap}:sr")
        insert_ledger(sid, pid, cap, "duoguan", 5, board="captain", event_key=f"ht:{cap}:dg")

    # 宝可梦大师: p0/p2 tie; p3/p4 rank 3 (skip) — one bond win each pair.
    for poke in (p0, p2):
        insert_ledger(sid, pid, poke, "daozhen", 1, board="pokemon", event_key=f"ht:{poke}:dz")
        insert_ledger(sid, pid, poke, "pozhen", 3, board="pokemon", event_key=f"ht:{poke}:pz")
        insert_ledger(sid, pid, poke, "heima", 3, board="pokemon", event_key=f"ht:{poke}:hm")
        insert_ledger(sid, pid, poke, "qiguxiangdang", 1, board="pokemon", event_key=f"ht:{poke}:qg")
        insert_ledger(
            sid, pid, poke, "jizhang", 5, board="pokemon",
            counterpart_id=(p2 if poke == p0 else p0), match_id=m1,
            event_key=f"ht:{poke}:jz",
        )
    for poke in (p3, p4):
        insert_ledger(
            sid, pid, poke, "jizhang", 5, board="pokemon",
            counterpart_id=(p4 if poke == p3 else p3), match_id=m2,
            event_key=f"ht:{poke}:jz",
        )

    body = _get_honors(app_client)
    hall = body["hall_of_fame"]
    assert hall["available"] is True

    legend = _hall_entry(hall, "legend_captain")
    assert {p["player_id"] for p in legend["players"]} == {c0, c1}
    assert legend["tied"] is True
    assert _ranking_ranks(legend) == [1, 1]
    assert all(p["value"] == 16 for p in legend["players"])

    master = _hall_entry(hall, "pokemon_master")
    assert {p["player_id"] for p in master["players"]} == {p0, p2}
    assert master["tied"] is True
    assert _ranking_ranks(master) == [1, 1, 3, 3]
    assert all(p["value"] == 13 for p in master["players"])
    assert {p["player_id"] for p in master["ranking"][2:]} == {p3, p4}
    assert all(p["value"] == 5 for p in master["ranking"][2:])

    harvester = _hall_entry(hall, "champion_harvester")
    assert {p["player_id"] for p in harvester["players"]} == {c0, c1}
    assert harvester["tied"] is True
    assert all(p["value"] == 1 for p in harvester["players"])

    finisher = _hall_entry(hall, "nemesis_finisher")
    assert {p["player_id"] for p in finisher["players"]} == {c0, c1}
    assert finisher["tied"] is True
    assert all(p["value"] == 1 for p in finisher["players"])

    bond = _hall_entry(hall, "best_bond")
    assert bond["tied"] is True
    assert len(bond["pairs"]) == 2
    assert all(pair["rank"] == 1 and pair["value"] == 1 for pair in bond["pairs"])
    assert _ranking_ranks({"ranking": bond["ranking"]}) == [1, 1]
    pair_sets = {frozenset(pair["pair"]) for pair in bond["pairs"]}
    assert pair_sets == {frozenset((p0, p2)), frozenset((p3, p4))}
    assert {p["player_id"] for p in bond["players"]} == {p0, p2, p3, p4}

    scout = _hall_entry(hall, "talent_scout")
    assert {p["player_id"] for p in scout["players"]} == {c0, c2}
    assert scout["tied"] is True
    assert _ranking_ranks(scout) == [1, 1]
    assert all(p["value"] == 4 for p in scout["players"])
    _assert_no_private(body)


def test_honors_hall_best_bond_fallback_from_winning_matches(
    app_client, fixed_clock, db_path
):
    """Without 击掌 ledger rows, 最强羁绊 derives from bonded winners per match."""
    scene = seed_scene(
        season_status="finished",
        periods_total=2,
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    p0, p7 = scene["pokemon"][0], scene["pokemon"][7]
    add_relation(sid, p0, p7, kind="bond")
    # Team 1 (seed 1) contains p0 and p7; it wins two matches.
    _insert_match(
        pid, "semi", 1, scene["teams"][1], scene["teams"][2], scene["teams"][1]
    )
    _insert_match(
        pid, "semi", 2, scene["teams"][1], scene["teams"][3], scene["teams"][1]
    )
    assert fetch_ledger_rows(season_id=sid) == []

    body = _get_honors(app_client)
    hall = body["hall_of_fame"]
    assert hall["available"] is True
    bond = _hall_entry(hall, "best_bond")
    assert bond["vacant"] is False
    assert bond["tied"] is False
    assert bond["pairs"][0]["pair"] == sorted([p0, p7])
    assert bond["pairs"][0]["value"] == 2
    assert {p["player_id"] for p in bond["players"]} == {p0, p7}


def test_honors_hall_of_fame_status_gating(app_client, fixed_clock, db_path):
    # Ongoing season with settled data: hall still pending.
    seed_scene(
        season_status="ongoing",
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    ongoing = _get_honors(app_client)
    hall = ongoing["hall_of_fame"]
    assert hall["available"] is False
    assert hall["ended_early"] is False
    assert hall["entries"] == []
    assert "尚未结束" in hall["message"]


def test_honors_hall_finished_without_settlement_is_unavailable(
    app_client, fixed_clock, db_path
):
    create_season(status="finished", name="空赛季", periods_total=4)
    body = _get_honors(app_client)
    assert body["season"]["status"] == "finished"
    assert body["settled_periods"] == 0
    assert body["history"] == []
    assert all(h["vacant"] is True and h["players"] == [] for h in body["honors"])
    hall = body["hall_of_fame"]
    assert hall["available"] is False
    assert hall["ended_early"] is False
    assert hall["entries"] == []
    assert "尚无已结算" in hall["message"]


def test_honors_history_ignores_future_null_period_ledger_rows(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, p1_id = scene["season_id"], scene["period_id"]
    c0, c1 = scene["captains"][0], scene["captains"][1]
    insert_ledger(
        sid, p1_id, c0, "pozhen", 3, board="captain", event_key="h:future:p1:c0"
    )
    baseline = _get_honors(app_client)
    assert len(baseline["history"]) == 1
    assert [p["player_id"] for p in _honor(baseline, "leader_goose")["players"]] == [c0]

    # A later period's NULL-period one-off rows (临阵脱逃/once_mixed) with
    # created_at after period 1 settled must not rewrite period 1 history.
    late = "2099-01-01T00:00:00.000000+00:00"
    insert_ledger(
        sid,
        None,
        c1,
        "linzhentaotao",
        -7,
        board="captain",
        event_key="h:future:linzhen:c1",
        created_at=late,
    )
    insert_ledger(
        sid,
        None,
        c1,
        "laoliu",
        50,
        board=None,
        event_key="h:future:laoliu:c1",
        created_at=late,
    )
    after = _get_honors(app_client)
    assert after["history"][0] == baseline["history"][0]
    assert _get_honors(app_client, "period=1")["honors"] == baseline["honors"]
    assert [p["player_id"] for p in _honor(after, "leader_goose")["players"]] == [c0]


def test_honors_history_and_standings_snapshot_at_period_settled_at(
    app_client, fixed_clock, db_path
):
    """Later captain promotion must not rewrite a settled period's honors."""
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c3 = scene["captains"][3]
    p5, p10, p0 = (
        scene["pokemon"][5],
        scene["pokemon"][10],
        scene["pokemon"][0],
    )
    # Period board: p5 and p10 tie at 4 pokemon points; p0 also has 4 before
    # paying 错付.  p5's once_mixed 老六 +5 makes p5 the sole strongest
    # pokemon (9) as long as attribution uses the captain identity at period
    # settlement (p5 was a pokemon then), not today's season_captains rows.
    insert_ledger(sid, pid, p5, "daozhen", 1, board="pokemon", event_key="snap:p1:p5:dz")
    insert_ledger(sid, pid, p5, "pozhen", 3, board="pokemon", event_key="snap:p1:p5:pz")
    insert_ledger(sid, pid, p10, "daozhen", 1, board="pokemon", event_key="snap:p1:p10:dz")
    insert_ledger(sid, pid, p10, "pozhen", 3, board="pokemon", event_key="snap:p1:p10:pz")
    insert_ledger(sid, pid, p0, "daozhen", 1, board="pokemon", event_key="snap:p1:p0:dz")
    insert_ledger(sid, pid, p0, "pozhen", 3, board="pokemon", event_key="snap:p1:p0:pz")
    insert_ledger(
        sid, None, p5, "laoliu", 5, board=None,
        counterpart_id=p0, event_key="snap:once:p5:laoliu",
    )
    insert_ledger(
        sid, None, p0, "cuofu", -5, board=None,
        counterpart_id=p5, event_key="snap:once:p0:cuofu",
    )
    # Closed vote result: p5 is ranking substitute #5, so a real withdraw
    # promotes them into season_captains with a later elected_at.
    vote_result = json.dumps(
        {
            "ranking": [
                {"rank": 5, "player_id": p5, "nickname": "宝可梦06"},
                {"rank": 6, "player_id": p10, "nickname": "宝可梦11"},
            ],
            "substitutes": [
                {"rank": 5, "player_id": p5, "nickname": "宝可梦06"},
                {"rank": 6, "player_id": p10, "nickname": "宝可梦11"},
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

    before_all = _get_honors(app_client)
    before_p1 = _get_honors(app_client, "period=1")
    strongest_before = _honor(before_all, "strongest_pokemon")
    assert {p["player_id"] for p in strongest_before["players"]} == {p5}
    assert strongest_before["players"][0]["value"] == 9
    leader_before = _honor(before_all, "leader_goose")
    assert [p["player_id"] for p in leader_before["players"]] == [p5]
    assert before_all["history"][0]["honors"] == before_all["honors"]
    assert before_p1["honors"] == before_all["honors"]

    standings_before = app_client.get("/api/standings").json()
    p5_live_before = next(
        row for row in standings_before["rows"] if row["player_id"] == p5
    )
    assert p5_live_before["total"] == 9
    assert p5_live_before["track_pokemon"] == 9
    assert p5_live_before["track_captain"] == 0
    p1_standings_before = app_client.get("/api/standings?period=1").json()

    settled_at = rows(
        "SELECT settled_at FROM periods WHERE id = :pid", {"pid": pid}
    )[0]["settled_at"]
    assert settled_at

    # Later: a real captain withdraw books 临阵脱逃 and promotes p5.
    fixed_clock.advance(60_000)
    ops_login(app_client)
    resp = app_client.post(
        f"/api/ops/season/captains/{c3}/withdraw",
        json={"reason": "回归测试递补"},
    )
    assert resp.status_code == 200, resp.text
    wd = resp.json()
    assert wd["withdrawn"] is True
    assert wd["substitute"]["player_id"] == p5
    assert wd["substitute"]["elected_via"] == "substitute"
    assert wd["penalty"]["title_code"] == "linzhentaotao"
    assert wd["penalty"]["inserted"] is True
    assert wd["penalty"]["delta"] == -7
    cap_rows = {
        int(r["player_id"]): r
        for r in rows(
            "SELECT player_id, status, elected_at, withdrawn_at "
            "  FROM season_captains WHERE season_id = :sid",
            {"sid": sid},
        )
    }
    assert cap_rows[p5]["status"] == "active"
    assert cap_rows[p5]["elected_at"] > settled_at
    assert cap_rows[c3]["status"] == "withdrawn"
    assert cap_rows[c3]["withdrawn_at"] > settled_at

    # Settled period-1 honors/history are immutable snapshots: p5's 老六 +5
    # stays on the pokemon track because p5 was not a captain at settled_at.
    after_all = _get_honors(app_client)
    after_p1 = _get_honors(app_client, "period=1")
    assert after_all["history"] == before_all["history"]
    assert after_p1["honors"] == before_p1["honors"]
    assert _honor(after_all, "strongest_pokemon") == strongest_before
    assert _honor(after_all, "leader_goose") == leader_before

    # Live standings keep FR-9.1 read-time attribution (current captains rows):
    # p5's total is unchanged but 老六 now attributes to the captain track.
    standings_after = app_client.get("/api/standings").json()
    p5_live_after = next(
        row for row in standings_after["rows"] if row["player_id"] == p5
    )
    assert p5_live_after["total"] == 9
    assert p5_live_after["track_captain"] == 5
    assert p5_live_after["track_pokemon"] == 4

    # Period-filtered standings use the period's settled_at cutoff, so the
    # historical period-1 view matches its pre-withdraw snapshot.
    p1_standings_after = app_client.get("/api/standings?period=1").json()
    assert p1_standings_after["rows"] == p1_standings_before["rows"]


def test_standings_rows_carry_current_honor_markers(
    app_client, fixed_clock, db_path
):
    """Leaderboard row ``honors`` mirrors formal honors (not provisional)."""
    scene = seed_scene(
        periods_total=2,
        finalize=True,
        relation_specs=[(("c", 0), ("p", 0), "grudge")],
    )
    sid, pid = scene["season_id"], scene["period_id"]

    # No settled period yet: rows exist (formal draft ledger) but no markers.
    before = app_client.get("/api/standings").json()
    assert before["rows"]
    assert all(row["honors"] == [] for row in before["rows"])

    ops_login(app_client)
    semi_a = scene["matches"][("semi", 1)]
    semi_b = scene["matches"][("semi", 2)]
    rows_by_id = {int(m["id"]): m for m in scene["match_rows"]}
    post_result(app_client, semi_a, rows_by_id[semi_a]["team_a"])
    post_result(app_client, semi_b, rows_by_id[semi_b]["team_a"])
    final_row = rows(
        "SELECT * FROM period_matches WHERE period_id = :pid AND stage = 'final'",
        {"pid": pid},
    )[0]
    post_result(app_client, int(final_row["id"]), int(final_row["team_a"]))

    # Provisional current period on standings still carries no provisional honors.
    provisional = app_client.get("/api/standings").json()
    assert provisional["status"] == "provisional"
    assert all(row["honors"] == [] for row in provisional["rows"])

    settle(app_client, pid, confirm=True)
    honors_payload = _get_honors(app_client)
    expected: dict[int, set[str]] = {}
    for honor in honors_payload["honors"]:
        if honor["vacant"]:
            continue
        for player in honor["players"]:
            expected.setdefault(int(player["player_id"]), set()).add(honor["name"])
    assert expected

    for query in ("", "?period=1"):
        body = app_client.get("/api/standings" + query).json()
        assert body["status"] == "official"
        by_pid = {int(row["player_id"]): row for row in body["rows"]}
        for row in body["rows"]:
            pid_ = int(row["player_id"])
            want = expected.get(pid_, set())
            got = row["honors"]
            assert {item["name"] for item in got} == want
            assert len(got) == len({item["code"] for item in got})
            for item in got:
                assert set(item) == {"code", "name"}
        # Leader gets at least 领头鹅.
        assert "领头鹅" in {i["name"] for i in by_pid[int(scene["captains"][0])]["honors"]} or any(
            "领头鹅" in {i["name"] for i in row["honors"]} for row in body["rows"]
        )
        _assert_no_private(body)

    # Track filter keeps the same formal markers on each row.
    filtered = app_client.get("/api/standings?track=captain").json()
    for row in filtered["rows"]:
        pid_ = int(row["player_id"])
        assert {i["name"] for i in row["honors"]} == expected.get(pid_, set())


def test_honors_history_once_mixed_withdrawn_captain_keeps_captain_track(
    app_client, fixed_clock, db_path
):
    """Withdrawal before settlement must not flip a captain's 老六 track."""
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, pid = scene["season_id"], scene["period_id"]
    c0 = scene["captains"][0]
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE season_captains SET status = 'withdrawn', withdrawn_at = :at "
                " WHERE season_id = :sid AND player_id = :pid"
            ),
            {"sid": sid, "pid": c0, "at": iso(FIXED_NOW_MS + 500)},
        )
    insert_ledger(sid, pid, c0, "yongqi", -2, board="captain", event_key="hw:c0:cap")
    insert_ledger(sid, pid, c0, "yongqi", -7, board="pokemon", event_key="hw:c0:poke")
    insert_ledger(sid, None, c0, "laoliu", 5, board=None, event_key="hw:c0:once")

    body = _get_honors(app_client)
    assert body["history"][0]["honors"] == body["honors"]
    captain_king = _honor(body, "captain_king")
    assert [p["player_id"] for p in captain_king["players"]] == [c0]
    assert captain_king["players"][0]["value"] == 3
    assert captain_king["players"][0]["track_captain"] == 3
    assert captain_king["players"][0]["track_pokemon"] == -7
    strongest = _honor(body, "strongest_pokemon")
    assert [p["player_id"] for p in strongest["players"]] == [c0]
    assert strongest["players"][0]["value"] == -7
    assert _get_honors(app_client, "period=1")["honors"] == body["honors"]
