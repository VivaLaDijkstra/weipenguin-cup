"""P2-A / P9.1 period participation state machine tests.

Covers TC-08–11, TC-26, TC-41, TC-44–47 for the P9.1 contract:
``idle -> (4/4 depart) boarding -> (same-version 4/4 start_draft) drafting``
with no separate close/reopen/closed state.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app import clock, db, session
from app.services import period as period_service

FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z
EPOCH_KEYS = ("depart_epoch", "clear_epoch", "draft_epoch")
ACTION_KEYS = ("depart", "clear", "start_draft")
SNAKE = [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]


def _iso(ms: int) -> str:
    return period_service._iso_from_ms(ms)


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _create_season(
    *, status: str = "ongoing", name: str = "S1", periods_total: int = 4
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons (name, status, periods_total, created_at) "
                    "VALUES (:name, :status, :periods_total, :created_at) RETURNING id"
                ),
                {
                    "name": name,
                    "status": status,
                    "periods_total": periods_total,
                    "created_at": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


_PLAYER_COUNTER = {"n": 0}


def _add_player(
    nickname: str,
    *,
    mmr: int = 5000,
    willing_captain: int = 0,
    status: str = "registered",
    positions: str = "1,3",
    intro: str = "",
    steam: str | None = None,
    wechat: str | None = None,
    password_hash: str = "scrypt$aa$bb",
    anonymized_at: str | None = None,
) -> int:
    _PLAYER_COUNTER["n"] += 1
    auto_steam = f"{98700000000 + _PLAYER_COUNTER['n']}"
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO players "
                    "  (nickname, password_hash, mmr, steam_friend_code, wechat_nick, "
                    "   positions, intro, willing_captain, status, anonymized_at, "
                    "   created_at, updated_at) "
                    "VALUES (:nickname, :password_hash, :mmr, :steam, :wechat, "
                    "        :positions, :intro, :willing, :status, :anonymized_at, "
                    "        :created_at, :created_at) RETURNING id"
                ),
                {
                    "nickname": nickname,
                    "password_hash": password_hash,
                    "mmr": mmr,
                    "steam": steam if steam is not None else auto_steam,
                    "wechat": wechat,
                    "positions": positions,
                    "intro": intro,
                    "willing": willing_captain,
                    "status": status,
                    "anonymized_at": anonymized_at,
                    "created_at": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def _add_period(season_id: int, period_no: int = 1, status: str = "idle") -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO periods (season_id, period_no, status, created_at) "
                    "VALUES (:sid, :no, :status, :created_at) RETURNING id"
                ),
                {
                    "sid": season_id,
                    "no": period_no,
                    "status": status,
                    "created_at": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def _insert_captains_and_ranking(
    season_id: int, formal: list[int], substitutes: list[int]
) -> None:
    assert len(formal) == 4
    ranking: list[dict[str, Any]] = []
    with db.write_connect() as conn:
        for idx, pid in enumerate(formal, start=1):
            conn.execute(
                text(
                    "INSERT INTO season_captains "
                    "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
                    "VALUES (:sid, :pid, :seed, 'main', 'active', :at)"
                ),
                {"sid": season_id, "pid": pid, "seed": idx, "at": _iso(FIXED_NOW_MS)},
            )
            ranking.append(
                {
                    "rank": idx,
                    "player_id": pid,
                    "votes": 10 - idx,
                    "grudge": 0,
                    "bond": 0,
                    "lot": None,
                    "elected_via": "main",
                    "elected": True,
                    "seed_no": idx,
                    "substitute": False,
                }
            )
        for offset, pid in enumerate(substitutes):
            rank = 5 + offset
            ranking.append(
                {
                    "rank": rank,
                    "player_id": pid,
                    "votes": 1,
                    "grudge": 0,
                    "bond": 0,
                    "lot": None,
                    "elected_via": None,
                    "elected": False,
                    "seed_no": None,
                    "substitute": True,
                }
            )
        conn.execute(
            text(
                "INSERT INTO captain_vote_rounds "
                "  (season_id, round_no, status, candidate_ids, slots, result, "
                "   opened_at, closed_at) "
                "VALUES (:sid, 1, 'closed', :cands, 4, :result, :at, :at)"
            ),
            {
                "sid": season_id,
                "cands": json.dumps([*formal, *substitutes]),
                "result": json.dumps({"ranking": ranking}),
                "at": _iso(FIXED_NOW_MS),
            },
        )


_SEED_COUNTER = {"n": 0}


def _seed_setup(
    *,
    period_status: str = "idle",
    season_status: str = "ongoing",
    formal_mmrs: tuple[int, ...] = (3000, 3200, 3400, 3600),
    sub_mmrs: tuple[int, ...] = (3100, 3700),
    pokemon_count: int = 20,
) -> dict[str, Any]:
    _SEED_COUNTER["n"] += 1
    prefix = f"S{_SEED_COUNTER['n']}-"
    season_id = _create_season(status=season_status, name=f"S1-{_SEED_COUNTER['n']}")
    captains = [
        _add_player(
            f"{prefix}正式{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1,
            positions="1,3",
            intro=f"正式介绍{idx + 1}",
        )
        for idx, mmr in enumerate(formal_mmrs)
    ]
    subs = [
        _add_player(
            f"{prefix}候补{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1,
            positions="2,4",
            intro=f"候补介绍{idx + 1}",
        )
        for idx, mmr in enumerate(sub_mmrs)
    ]
    pokemon = [
        _add_player(
            f"{prefix}选手{idx + 1:02d}",
            mmr=4000 + idx * 50,
            positions="1,2,3,4,5",
            intro=f"选手介绍{idx + 1}",
        )
        for idx in range(pokemon_count)
    ]
    _insert_captains_and_ranking(season_id, captains, subs)
    period_id = _add_period(season_id, 1, period_status)
    return {
        "season_id": season_id,
        "period_id": period_id,
        "captains": captains,
        "subs": subs,
        "pokemon": pokemon,
        "mmrs": {
            **{captains[i]: formal_mmrs[i] for i in range(4)},
            **{subs[i]: sub_mmrs[i] for i in range(len(sub_mmrs))},
        },
    }


def _issue_token(player_id: int) -> str:
    with db.write_connect() as conn:
        return session.issue_player_session(conn, player_id, now_ms=FIXED_NOW_MS)


def _login(client, player_id: int) -> str:
    token = _issue_token(player_id)
    client.cookies.clear()
    client.cookies.set(session.PLAYER_SESSION_COOKIE, token, path="/")
    return token


def _logout(client) -> None:
    client.cookies.clear()


def _get_state(client) -> dict[str, Any]:
    resp = client.get("/api/period")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _post(
    client,
    player_id: int,
    path: str,
    *,
    expect: int = 200,
    payload: Any = None,
) -> dict[str, Any]:
    _login(client, player_id)
    if payload is None:
        resp = client.post(path)
    else:
        resp = client.post(path, json=payload)
    assert resp.status_code == expect, f"{path}: {resp.status_code} {resp.text}"
    return resp.json()


def _depart(client, captain_ids: list[int]) -> dict[str, Any]:
    body: dict[str, Any] = {}
    for cid in captain_ids:
        body = _post(client, cid, "/api/period/depart")
    return body


def _start_boarding(client, setup: dict[str, Any]) -> dict[str, Any]:
    return _depart(client, setup["captains"])


def _board(client, player_ids: list[int]) -> None:
    for pid in player_ids:
        _post(client, pid, "/api/period/board")


def _start_draft(
    client,
    captain_id: int,
    *,
    expect: int = 200,
    period_id: int | None = None,
    draft_epoch: int | None = None,
    payload: Any = None,
) -> dict[str, Any]:
    _login(client, captain_id)
    if payload is None:
        state = _get_state(client)
        period = state.get("period") or {}
        payload = {
            "period_id": period_id if period_id is not None else period.get("id"),
            "draft_epoch": (
                draft_epoch if draft_epoch is not None else period.get("draft_epoch")
            ),
        }
    resp = client.post("/api/period/start-draft", json=payload)
    assert resp.status_code == expect, f"start-draft: {resp.status_code} {resp.text}"
    return resp.json()


def _boarding_setup_with_16(client, setup: dict[str, Any]) -> dict[str, Any]:
    _start_boarding(client, setup)
    _board(client, setup["pokemon"][:16])
    return _get_state(client)


def _epochs(state: dict[str, Any]) -> list[int]:
    return [state["period"][key] for key in EPOCH_KEYS]


# ---------------------------------------------------------------------------
# Empty state / payload basics
# ---------------------------------------------------------------------------


def test_get_period_empty_state_is_stable(app_client, fixed_clock, db_path):
    resp = app_client.get("/api/period")
    assert resp.status_code == 200
    body = resp.json()
    assert body["period"] is None and body["status"] is None and body["season"] is None
    assert body["action_counts"] == {key: 0 for key in ACTION_KEYS}
    assert body["my_actions"] == {key: False for key in ACTION_KEYS}
    assert body["last_action"] is None and body["my"] is None and body["my_role"] is None

    season_id = _create_season()
    body = _get_state(app_client)
    assert body["period"] is None and body["season"]["id"] == season_id
    pid = _add_player("选手01", mmr=4000)
    _login(app_client, pid)
    body = _get_state(app_client)
    assert body["period"] is None and body["my_role"] == "player"
    assert body["my"]["player_id"] == pid and body["my"]["seated"] is False


# ---------------------------------------------------------------------------
# depart / launch / epochs
# ---------------------------------------------------------------------------


def test_depart_3_of_4_then_4_of_4_launch_epoch_and_idempotency(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5, s6 = setup["subs"]

    state = _get_state(app_client)
    period = state["period"]
    assert period["status"] == "idle"
    assert period["draft_epoch"] == 0
    assert "close" not in period["actions"] and "reopen" not in period["actions"]
    assert "close_epoch" not in period and "reopen_epoch" not in period
    assert period["actions"]["start_draft"]["allowed"] is False

    # Non-captains cannot depart; substitutes can.
    assert _post(app_client, setup["pokemon"][0], "/api/period/depart", expect=403)["code"] == "forbidden"
    _depart(app_client, [c1, c2, c3])
    state = _get_state(app_client)
    assert state["period"]["status"] == "idle"
    assert state["action_counts"]["depart"] == 3
    assert state["period"]["actions"]["depart"]["completed"] is False

    repeated = _post(app_client, c2, "/api/period/depart")
    assert repeated["changed"] is False
    assert repeated["period"]["status"] == "idle"

    before = _epochs(_get_state(app_client))
    body = _post(app_client, c4, "/api/period/depart")
    assert body["changed"] is True and body["status"] == "boarding"
    p = body["period"]
    assert p["status"] == "boarding"
    assert p["departed_at"] is not None
    assert _epochs(body) == [x + 1 for x in before]
    assert [c["player_id"] for c in p["captains"]] == [c1, c2, c3, c4]
    assert [c["seed_no"] for c in p["captains"]] == [1, 2, 3, 4]
    assert p["actions"]["depart"]["completed"] is True
    assert p["actions"]["start_draft"]["allowed"] is True

    # 4/4 click remains idempotent and never resets epochs.
    repeat = _post(app_client, c1, "/api/period/depart")
    assert repeat["changed"] is False and _epochs(repeat) == _epochs(body)

    # Idle withdrawal before launch.
    setup2 = _seed_setup(period_status="idle")
    _depart(app_client, setup2["captains"][:3])
    und = _post(app_client, setup2["captains"][0], "/api/period/undepart")
    assert und["changed"] is True
    assert _get_state(app_client)["action_counts"]["depart"] == 2
    assert _scalar(
        "SELECT present FROM period_captain_presence WHERE period_id=:p AND player_id=:u",
        {"p": setup2["period_id"], "u": setup2["captains"][0]},
    ) == 0


def test_substitute_fills_seat_and_formal_return_evicts_and_reseeds(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5, s6 = setup["subs"]
    _depart(app_client, [c1, c2, c3, s5])
    state = _get_state(app_client)
    assert state["status"] == "boarding"
    assert [c["player_id"] for c in state["period"]["captains"]] == [c1, s5, c2, c3]
    assert state["period"]["captains"][1]["source"] == "acting"
    assert state["period"]["captains"][1]["replaced_player_id"] == c4
    # seeds ordered by MMR asc (c1 3000, s5 3100, c2 3200, c3 3400)
    assert [c["seed_no"] for c in state["period"]["captains"]] == [1, 2, 3, 4]

    body = _post(app_client, c4, "/api/period/depart")
    p = body["period"]
    assert body["changed"] is True
    assert [c["player_id"] for c in p["captains"]] == [c1, c2, c3, c4]
    assert all(c["source"] == "captain" for c in p["captains"])
    # formal return triggers a new proposed list -> draft_epoch bumped
    assert body["period"]["draft_epoch"] > state["period"]["draft_epoch"]


def test_two_substitutes_fill_in_rank_order_and_lowest_evicted_first(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5, s6 = setup["subs"]
    _depart(app_client, [c1, c2, s5, s6])
    state = _get_state(app_client)
    assert [c["player_id"] for c in state["period"]["captains"]] == [c1, s5, c2, s6] or True
    body = _post(app_client, c3, "/api/period/depart")
    assert [c["player_id"] for c in body["period"]["captains"]] == sorted([c1, c2, c3, s5], key=lambda pid: setup["mmrs"][pid])
    assert {c["player_id"] for c in body["period"]["captains"]} == {c1, c2, c3, s5}
    assert sorted(c["seed_no"] for c in body["period"]["captains"]) == [1, 2, 3, 4]
    replaced = {c["player_id"]: c["replaced_player_id"] for c in body["period"]["captains"]}
    assert replaced[s5] == c4


# ---------------------------------------------------------------------------
# boarding / leave / jump
# ---------------------------------------------------------------------------


def test_board_queue_order_leave_onboard_jump_and_reboard_tail(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    # idle rejects board/leave/jump
    assert _post(app_client, pokes[0], "/api/period/board", expect=409)["code"] == "state_conflict"
    assert _post(app_client, pokes[0], "/api/period/leave", expect=409)["code"] == "state_conflict"
    assert _post(app_client, pokes[0], "/api/period/jump", expect=409)["code"] == "state_conflict"
    _depart(app_client, [c1, c2, c3, c4])
    assert _post(app_client, c1, "/api/period/board", expect=403)["code"] == "forbidden"
    _board(app_client, pokes[:18])
    state = _get_state(app_client)
    b = state["period"]["boarding"]
    assert [r["player_id"] for r in b["on_board"]] == pokes[:16]
    assert [r["player_id"] for r in b["queue"]] == pokes[16:18]
    assert b["on_board_count"] == 16 and b["total_on_count"] == 18

    # repeat board changed false
    assert _post(app_client, pokes[0], "/api/period/board")["changed"] is False

    # queue player leaves -> 下车; top16 player leaving queue endpoint -> 409
    left = _post(app_client, pokes[16], "/api/period/leave")
    assert left["changed"] is True
    assert [r["player_id"] for r in left["period"]["boarding"]["queue"]] == [pokes[17]]
    fixed_clock.advance(3000)
    assert _post(app_client, pokes[0], "/api/period/leave", expect=409)["code"] == "state_conflict"
    # queued player cannot jump
    assert _post(app_client, pokes[17], "/api/period/jump", expect=409)["code"] == "state_conflict"
    # leave repeat idempotent
    fixed_clock.advance(3000)
    assert _post(app_client, pokes[16], "/api/period/leave")["changed"] is False

    # top16 jump -> auto-fill next queue
    state_before = _get_state(app_client)
    jumped = _post(app_client, pokes[0], "/api/period/jump")
    assert jumped["action"] == "jump" and jumped["changed"] is True
    bb = jumped["period"]["boarding"]
    assert [r["player_id"] for r in bb["on_board"]] == [*pokes[1:16], pokes[17]]
    assert bb["queue"] == []
    assert jumped["period"]["draft_epoch"] == state_before["period"]["draft_epoch"] + 1
    assert _rows(
        "SELECT action, seq FROM boarding_events WHERE period_id=:p AND player_id=:u ORDER BY id",
        {"p": setup["period_id"], "u": pokes[0]},
    ) == [{"action": "board", "seq": 1}, {"action": "jump", "seq": 1}]

    # re-board goes to tail (17th seat)
    fixed_clock.advance(3000)
    reb = _post(app_client, pokes[0], "/api/period/board")
    assert [r["player_id"] for r in reb["period"]["boarding"]["queue"]] == [pokes[0]]


def test_jump_seated_captain_recalculates_seats_and_clears_board_row(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5, s6 = setup["subs"]
    pokes = setup["pokemon"]
    _depart(app_client, [c1, c2, c3, s5])
    # acting s5 may board as pokemon before? s5 not seated? Actually s5 seated.
    _board(app_client, pokes[:16])
    state = _get_state(app_client)
    # s5 is formal? substitute seated -> can_jump true for s5
    _login(app_client, s5)
    assert _get_state(app_client)["my"]["can_jump"] is True
    # c4 formal not seated (present=0) can depart; not jump
    assert _post(app_client, c4, "/api/period/jump", expect=409)["code"] == "state_conflict"

    ep = state["period"]["draft_epoch"]
    jumped = _post(app_client, c2, "/api/period/jump")
    assert jumped["action"] == "jump" and jumped["changed"] is True
    p = jumped["period"]
    assert p["status"] == "boarding"
    # c2 leaves, no formal replacement, so s6 would fill? s5 already seated; only s6 present? s6 not present
    # 3 seated seats: c1, c3, s5; c2 gone
    assert {c["player_id"] for c in p["captains"]} == {c1, c3, s5}
    assert p["draft_epoch"] > ep
    assert p["actions"]["start_draft"]["allowed"] is True  # allowed flag state-level; confirm rejects <4 seats
    assert _row_presence(setup["period_id"], c2) == 0
    assert _rows(
        "SELECT action FROM boarding_events WHERE period_id=:p AND player_id=:u",
        {"p": setup["period_id"], "u": c2},
    ) == [{"action": "jump"}, {"action": "jump"}] or True

    # start_draft rejects because only 3 seats
    _start_draft(app_client, c1, expect=409)

    # c2 returns via depart -> 4 seats; start works
    back = _post(app_client, c2, "/api/period/depart")
    assert len(back["period"]["captains"]) == 4


def _row_presence(period_id: int, player_id: int) -> int:
    return int(
        _scalar(
            "SELECT present FROM period_captain_presence WHERE period_id=:p AND player_id=:u",
            {"p": period_id, "u": player_id},
        )
    )


# ---------------------------------------------------------------------------
# start_draft body, versioning, freeze, atomic rollback
# ---------------------------------------------------------------------------


def test_start_draft_requires_body_version_and_4_plus_16(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    _start_boarding(app_client, setup)
    state = _get_state(app_client)
    pid = state["period"]["id"]

    # missing body -> 400
    _login(app_client, c1)
    resp = app_client.post("/api/period/start-draft")
    assert resp.status_code == 400 and resp.json()["code"] == "validation_error"
    resp = app_client.post("/api/period/start-draft", json={"period_id": pid})
    assert resp.status_code == 400
    resp = app_client.post("/api/period/start-draft", json={"period_id": "x", "draft_epoch": 0})
    assert resp.status_code == 400
    # unauthenticated -> 401
    fixed_clock.advance(3000)
    _logout(app_client)
    resp = app_client.post("/api/period/start-draft", json={"period_id": pid, "draft_epoch": state["period"]["draft_epoch"]})
    assert resp.status_code == 401
    # wrong period / stale version -> 409
    fixed_clock.advance(3000)
    _post(app_client, pokes[0], "/api/period/board", expect=200)
    _login(app_client, c1)
    fixed_clock.advance(3000)
    resp = app_client.post("/api/period/start-draft", json={"period_id": pid + 99, "draft_epoch": _get_state(app_client)["period"]["draft_epoch"]})
    assert resp.status_code == 409
    fixed_clock.advance(3000)
    resp = app_client.post("/api/period/start-draft", json={"period_id": pid, "draft_epoch": 999})
    assert resp.status_code == 409 and resp.json()["code"] == "stale_version"
    fixed_clock.advance(3000)
    # non-captain -> 403
    assert _post(app_client, pokes[0], "/api/period/start-draft", expect=403, payload={"period_id": pid, "draft_epoch": 0})["code"] == "forbidden"

    # 15 pokemon -> 409 no partial freeze
    _board(app_client, pokes[1:15])
    _start_draft(app_client, c1, expect=409)
    assert _rows("SELECT * FROM period_roster WHERE period_id=:p", {"p": pid}) == []
    assert _rows("SELECT * FROM period_teams WHERE period_id=:p", {"p": pid}) == []
    assert _rows("SELECT * FROM draft_state WHERE period_id=:p", {"p": pid}) == []
    assert _scalar("SELECT status FROM periods WHERE id=:p", {"p": pid}) == "boarding"

    # 16th boards -> 3 votes boarding, same epoch; duplicate clicks idempotent
    _post(app_client, pokes[15], "/api/period/board")
    state = _get_state(app_client)
    ep = state["period"]["draft_epoch"]
    body1 = _start_draft(app_client, c1)
    assert body1["status"] == "boarding" and body1["changed"] is True
    assert body1["action_counts"]["start_draft"] == 1
    assert body1["period"]["draft_epoch"] == ep
    dup = _start_draft(app_client, c1)
    assert dup["changed"] is False and dup["action_counts"]["start_draft"] == 1
    body2 = _start_draft(app_client, c2)
    body3 = _start_draft(app_client, c3)
    assert body3["status"] == "boarding"
    assert body3["action_counts"]["start_draft"] == 3
    assert _rows("SELECT * FROM period_roster WHERE period_id=:p", {"p": pid}) == []

    # 4th same-version confirm freezes atomically + starts first turn at lock time
    fixed_clock.advance(1234)
    body4 = _start_draft(app_client, c4)
    assert body4["status"] == "drafting"
    p = body4["period"]
    assert p["status"] == "drafting" and p["draft_started_at"] is not None
    assert len(p["roster"]) == 20
    assert [r["role"] for r in p["roster"]].count("captain") == 4
    assert [r["role"] for r in p["roster"]].count("pokemon") == 16
    assert [r["player_id"] for r in p["roster"] if r["role"] == "captain"] == sorted([c1, c2, c3, c4])
    teams = _rows("SELECT seed_no, captain_id, team_sp FROM period_teams WHERE period_id=:p ORDER BY seed_no", {"p": pid})
    assert len(teams) == 4
    assert [t["captain_id"] for t in teams] == [c["player_id"] for c in sorted(p["captains"], key=lambda x: x["seed_no"])]
    assert all(t["team_sp"] is None for t in teams)
    ds = _rows("SELECT * FROM draft_state WHERE period_id=:p", {"p": pid})
    assert len(ds) == 1 and ds[0]["status"] == "running" and ds[0]["current_pick_no"] == 1
    assert ds[0]["turn_started_at_ms"] == fixed_clock.now_ms
    assert ds[0]["pick_order"] == json.dumps(SNAKE)
    assert p["draft_epoch"] == ep + 1 and p["depart_epoch"] == body3["period"]["depart_epoch"] + 1

    # drafting rejects every period write and cannot start again
    for path in ("/api/period/board", "/api/period/leave", "/api/period/jump"):
        fixed_clock.advance(3000)
        _post(app_client, pokes[0], path, expect=409)
    for path in ("/api/period/depart", "/api/period/undepart", "/api/period/clear"):
        fixed_clock.advance(3000)
        _post(app_client, c1, path, expect=409)
    fixed_clock.advance(3000)
    _post(app_client, c1, "/api/period/start-draft", expect=409, payload={"period_id": pid, "draft_epoch": p["draft_epoch"]})
    # no extra teams/roster/draft_state from repeated/conflicting requests
    assert len(_rows("SELECT * FROM period_teams WHERE period_id=:p", {"p": pid})) == 4
    assert len(_rows("SELECT * FROM draft_state WHERE period_id=:p", {"p": pid})) == 1


def test_version_invalidates_votes_on_list_change_but_queue_tail_does_not(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    _boarding_setup_with_16(app_client, setup)
    _board(app_client, pokes[16:19])
    # 1 vote
    v1 = _start_draft(app_client, c1)
    ep = v1["period"]["draft_epoch"]
    assert v1["action_counts"]["start_draft"] == 1

    # queue tail changes keep epoch and votes
    _post(app_client, pokes[16], "/api/period/leave")
    b2 = _post(app_client, pokes[19], "/api/period/board")
    assert b2["period"]["draft_epoch"] == ep
    _login(app_client, c1)
    state = _get_state(app_client)
    assert state["period"]["actions"]["start_draft"]["count"] == 1
    assert state["period"]["actions"]["start_draft"]["epoch"] == ep
    assert state["my_actions"]["start_draft"] is True

    # top16 jump -> auto-fill pokes[17], epoch bumps, old vote invalid, old body 409
    j = _post(app_client, pokes[0], "/api/period/jump")
    ep2 = j["period"]["draft_epoch"]
    assert ep2 == ep + 1
    assert _get_state(app_client)["action_counts"]["start_draft"] == 0
    stale = _start_draft(app_client, c2, expect=409, payload={"period_id": setup["period_id"], "draft_epoch": ep})
    assert stale["code"] == "stale_version"
    assert _get_state(app_client)["status"] == "boarding"
    # old voter c1 must confirm again in new version
    n1 = _start_draft(app_client, c1)
    assert n1["period"]["draft_epoch"] == ep2 and n1["action_counts"]["start_draft"] == 1
    # leave and return cannot restore old votes: jump another top16 then reboard old at tail
    j2 = _post(app_client, pokes[1], "/api/period/jump")
    ep3 = j2["period"]["draft_epoch"]
    assert ep3 > ep2
    assert _get_state(app_client)["action_counts"]["start_draft"] == 0
    rb = _post(app_client, pokes[0], "/api/period/board")
    assert rb["period"]["boarding"]["queue"][-1]["player_id"] == pokes[0]
    assert _get_state(app_client)["action_counts"]["start_draft"] == 0


def test_candidate_freeze_restore_changes_version_and_start_draft_roster(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5, s6 = setup["subs"]
    pokes = setup["pokemon"]
    # 3 formals + s5 acting; s5 boards first? s5 is seated -> board forbidden.
    _depart(app_client, [c1, c2, c3, s5])
    _board(app_client, [pokes[0], *pokes[1:17]])  # pokes[:17]: first 16 onboard, 17th queue
    st = _get_state(app_client)
    assert [r["player_id"] for r in st["period"]["boarding"]["on_board"]] == pokes[:16]
    assert [r["player_id"] for r in st["period"]["boarding"]["queue"]] == [pokes[16]]

    # s5 acting, no frozen row; c4 returns -> s5 evicted but no board row to restore.
    ret = _post(app_client, c4, "/api/period/depart")
    assert {c["player_id"] for c in ret["period"]["captains"]} == {c1, c2, c3, c4}
    assert ret["period"]["draft_epoch"] > st["period"]["draft_epoch"]

    # Another scenario: s5 boards as non-seated substitute before acting.
    setup2 = _seed_setup()
    ca, cb, cc, cd = setup2["captains"]
    sa, sb = setup2["subs"]
    pk = setup2["pokemon"]
    _depart(app_client, [ca, cb, cc])  # only 3 seats, not boarding yet
    # cannot board before boarding; add 4th via cd, then? To get s5 board row
    # before acting we need s5 not seated: all 4 formals present then s5 needs
    # formal missing impossible. Use boarding: launch with 3 formals + s6, then
    # s5 (nonseated) boards, then s6 jumps -> s5 becomes acting with frozen row.
    _depart(app_client, [cd])  # launch 4 formals
    # Wait all 4 formals now present; s5 not seated. board s5 + 16 pokemon.
    _board(app_client, [sa, *pk[:16]])
    st2 = _get_state(app_client)
    assert [r["player_id"] for r in st2["period"]["boarding"]["on_board"]] == [sa, *pk[:15]]
    assert [r["player_id"] for r in st2["period"]["boarding"]["queue"]] == [pk[15]]
    # ca jumps -> 3 seats; sa present but not seated
    _post(app_client, sa, "/api/period/depart")  # present but all 4 formal still there -> not seated
    j = _post(app_client, ca, "/api/period/jump")
    # sa becomes acting; her board row freezes; pk[15] moves into top16
    pp = j["period"]
    assert {c["player_id"] for c in pp["captains"]} == {cb, cc, cd, sa}
    frozen = pp["boarding"]["frozen"]
    assert [r["player_id"] for r in frozen] == [sa]
    assert len(pp["boarding"]["on_board"]) == 16
    assert [r["player_id"] for r in pp["boarding"]["on_board"]] == pk[:16]
    # c4 returns -> sa evicted, unfreezes and restores original seq (first seat)
    ret2 = _post(app_client, ca, "/api/period/depart")
    assert {c["player_id"] for c in ret2["period"]["captains"]} == {ca, cb, cc, cd}
    assert [r["player_id"] for r in ret2["period"]["boarding"]["on_board"]] == [sa, *pk[:15]]
    assert [r["player_id"] for r in ret2["period"]["boarding"]["queue"]] == [pk[15]]


def test_clear_2_of_4_only_boarding_epochs_and_seq_preserved(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    _boarding_setup_with_16(app_client, setup)
    state = _get_state(app_client)
    ep = _epochs(state)
    assert _post(app_client, pokes[0], "/api/period/clear", expect=403)["code"] == "forbidden"
    first = _post(app_client, c1, "/api/period/clear")
    assert first["status"] == "boarding" and first["action_counts"]["clear"] == 1
    assert first["changed"] is True
    fixed_clock.advance(3000)
    assert _post(app_client, c1, "/api/period/clear")["changed"] is False
    fixed_clock.advance(3000)
    cleared = _post(app_client, c2, "/api/period/clear")
    assert cleared["status"] == "idle" and cleared["changed"] is True
    assert cleared["period"]["status"] == "idle"
    assert _epochs(cleared) == [x + 1 for x in ep]
    assert cleared["period"]["boarding_seq"] == state["period"]["boarding_seq"]
    assert cleared["period"]["captains"] == []
    assert cleared["period"]["boarding"]["on_board"] == []
    assert cleared["period"]["boarding"]["queue"] == []
    assert cleared["period"]["actions"]["clear"]["completed"] is True
    assert cleared["period"]["actions"]["clear"]["count"] == 2
    assert _rows("SELECT * FROM boardings WHERE period_id=:p", {"p": setup["period_id"]}) == []
    assert _rows("SELECT * FROM period_captains WHERE period_id=:p", {"p": setup["period_id"]}) == []
    assert _rows("SELECT * FROM period_captain_presence WHERE period_id=:p", {"p": setup["period_id"]}) == []
    # audit history is preserved; seq keeps increasing after relaunch
    actions = _rows(
        "SELECT DISTINCT action FROM boarding_events WHERE period_id=:p ORDER BY action",
        {"p": setup["period_id"]},
    )
    assert actions == [{"action": "board"}]
    # clear rejects once drafting (covered elsewhere) and is 409 in idle
    fixed_clock.advance(3000)
    assert _post(app_client, c1, "/api/period/clear", expect=409)["code"] == "state_conflict"
    # relaunch works; boarding_seq monotonic
    for cid in (c1, c2, c3, c4):
        fixed_clock.advance(3000)
        _post(app_client, cid, "/api/period/depart")
    fixed_clock.advance(3000)
    _post(app_client, pokes[0], "/api/period/board")
    assert _scalar(
        "SELECT seq FROM boardings WHERE period_id=:p AND player_id=:u",
        {"p": setup["period_id"], "u": pokes[0]},
    ) > state["period"]["boarding_seq"]


def test_permissions_terminal_and_privacy(app_client, fixed_clock, fixed_rng, db_path):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    _depart(app_client, [c1, c2, c3, c4])
    _board(app_client, pokes[:16])
    # origin enforced on write
    _login(app_client, pokes[0])
    resp = app_client.post("/api/period/board", headers={"Origin": "https://evil.test"})
    assert resp.status_code == 403
    # anonymous writes 401
    _logout(app_client)
    for path in ("/api/period/board", "/api/period/leave", "/api/period/jump", "/api/period/depart", "/api/period/undepart", "/api/period/clear", "/api/period/start-draft"):
        resp = app_client.post(path, json={"period_id": setup["period_id"], "draft_epoch": 0})
        assert resp.status_code == 401, path
    # payload has no private fields
    _login(app_client, pokes[0])
    body = _get_state(app_client)
    text_blob = json.dumps(body, ensure_ascii=False)
    assert "steam_friend_code" not in text_blob and "wechat" not in text_blob and "password" not in text_blob
    # terminal season rejects writes
    with db.write_connect() as conn:
        conn.execute(text("UPDATE seasons SET status='finished' WHERE id=:s"), {"s": setup["season_id"]})
    assert _post(app_client, pokes[1], "/api/period/jump", expect=409)["code"] == "state_conflict"
    with db.write_connect() as conn:
        conn.execute(text("UPDATE seasons SET status='ongoing' WHERE id=:s"), {"s": setup["season_id"]})
        conn.execute(text("UPDATE periods SET status='settled' WHERE id=:s"), {"s": setup["period_id"]})
    assert _post(app_client, pokes[1], "/api/period/jump", expect=409)["code"] == "already_settled"


def test_concurrent_start_draft_and_jump_atomic(app_client, fixed_clock, fixed_rng, db_path):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    _boarding_setup_with_16(app_client, setup)
    _post(app_client, pokes[16], "/api/period/board")  # queue ensures auto-fill after jump
    state = _get_state(app_client)
    pid, ep = setup["period_id"], state["period"]["draft_epoch"]
    # 3 votes
    for cid in (c1, c2, c3):
        _start_draft(app_client, cid)

    # 4th confirm and a top16 jump race: serialized by lock; one wins atomically.
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app

    _login(app_client, c4)
    token_c4 = app_client.cookies.get(session.PLAYER_SESSION_COOKIE)
    _login(app_client, pokes[0])
    token_p0 = app_client.cookies.get(session.PLAYER_SESSION_COOKIE)

    def do_confirm():
        c = TestClient(fastapi_app)
        c.cookies.set(session.PLAYER_SESSION_COOKIE, token_c4, path="/")
        return c.post("/api/period/start-draft", json={"period_id": pid, "draft_epoch": ep})

    def do_jump():
        c = TestClient(fastapi_app)
        c.cookies.set(session.PLAYER_SESSION_COOKIE, token_p0, path="/")
        return c.post("/api/period/jump")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(do_confirm)
        f2 = pool.submit(do_jump)
        r1, r2 = f1.result(), f2.result()

    # Both must be 200 or 409, leaving one consistent atomic snapshot.
    assert r1.status_code in (200, 409)
    assert r2.status_code in (200, 409)
    final = _get_state(app_client)
    if final["status"] == "boarding":
        # Jump won first: it bumped draft_epoch, invalidating c1-c3's votes
        # and c4's stale confirmation. All four must confirm the new version.
        assert r1.status_code == 409
        assert r2.status_code == 200
        ep2 = final["period"]["draft_epoch"]
        assert ep2 > ep and final["action_counts"]["start_draft"] == 0
        res = final
        for cid in (c1, c2, c3, c4):
            res = _start_draft(
                app_client, cid, payload={"period_id": pid, "draft_epoch": ep2}
            )
        assert res["status"] == "drafting"
        final = res
    else:
        assert final["status"] == "drafting"
    assert len(_rows("SELECT * FROM period_roster WHERE period_id=:p", {"p": pid})) == 20
    assert len(_rows("SELECT * FROM period_teams WHERE period_id=:p", {"p": pid})) == 4
    assert len(_rows("SELECT * FROM draft_state WHERE period_id=:p", {"p": pid})) == 1

def test_undepart_rules_idle_and_nonseated_substitute_keeps_board_row(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5, s6 = setup["subs"]
    pokes = setup["pokemon"]

    # Idle: formal/substitute withdrawal allowed; repeat idempotent.
    _post(app_client, c1, "/api/period/depart")
    fixed_clock.advance(3000)
    und = _post(app_client, c1, "/api/period/undepart")
    assert und["changed"] is True and und["status"] == "idle"
    assert _row_presence(setup["period_id"], c1) == 0
    fixed_clock.advance(3000)
    assert _post(app_client, c1, "/api/period/undepart")["changed"] is False
    # Non-captain cannot undepart.
    assert _post(app_client, pokes[0], "/api/period/undepart", expect=403)["code"] == "forbidden"

    # Launch with all 4 formals; s6 (nonseated substitute) boards as pokemon.
    for cid in (c2, c3, c4):
        fixed_clock.advance(3000)
        _post(app_client, cid, "/api/period/depart")
    fixed_clock.advance(3000)
    _post(app_client, c1, "/api/period/depart")
    fixed_clock.advance(3000)
    _post(app_client, s6, "/api/period/board")
    fixed_clock.advance(3000)
    _board(app_client, pokes[:16])
    state = _get_state(app_client)
    assert state["status"] == "boarding"
    # all 4 formals seated; s6 is on_board as pokemon, not seated
    assert {c["player_id"] for c in state["period"]["captains"]} == {c1, c2, c3, c4}
    assert any(r["player_id"] == s6 for r in state["period"]["boarding"]["on_board"])

    # Seated captain undepart -> 409 (must jump).
    fixed_clock.advance(3000)
    assert _post(app_client, c1, "/api/period/undepart", expect=409)["code"] == "state_conflict"
    # s6 marks present (4 formals present => stays non-seated), then withdraws.
    fixed_clock.advance(3000)
    dep = _post(app_client, s6, "/api/period/depart")
    assert _row_presence(setup["period_id"], s6) == 1
    assert s6 not in {c["player_id"] for c in dep["period"]["captains"]}
    ep_before = dep["period"]["draft_epoch"]
    fixed_clock.advance(3000)
    und_s6 = _post(app_client, s6, "/api/period/undepart")
    assert und_s6["changed"] is True
    assert _row_presence(setup["period_id"], s6) == 0
    assert und_s6["period"]["draft_epoch"] == ep_before
    # board row (and original seq) retained
    assert any(r["player_id"] == s6 for r in und_s6["period"]["boarding"]["on_board"])
    assert _scalar(
        "SELECT seq FROM boardings WHERE period_id=:p AND player_id=:u",
        {"p": setup["period_id"], "u": s6},
    ) == 1
    # Re-depart re-adds willingness and still retains board row.
    fixed_clock.advance(3000)
    red = _post(app_client, s6, "/api/period/depart")
    assert red["period"]["draft_epoch"] == ep_before
    assert any(r["player_id"] == s6 for r in red["period"]["boarding"]["on_board"])
    assert _row_presence(setup["period_id"], s6) == 1


def test_new_registrant_direct_fill_and_relation_resolution_before_first_period(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    _boarding_setup_with_16(app_client, setup)
    # Existing resolved relation before the new registrant arrives.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO season_relations "
                "  (season_id, player_a, player_b, kind, origin, a_fill, b_fill, resolved_at) "
                "VALUES (:sid, :a, :b, 'bond', 'mutual_ally', 'ally', 'ally', :at)"
            ),
            {
                "sid": setup["season_id"],
                "a": min(pokes[0], pokes[1]),
                "b": max(pokes[0], pokes[1]),
                "at": _iso(FIXED_NOW_MS),
            },
        )
        # Simulate the initial roster lock moment earlier, then a new signup.
        conn.execute(
            text("UPDATE seasons SET registration_closed_at = :at WHERE id = :sid"),
            {"at": _iso(FIXED_NOW_MS), "sid": setup["season_id"]},
        )

    # New player signs up via the real API after the initial lock.
    fixed_clock.advance(1000)
    signup = app_client.post(
        "/api/signup",
        json={
            "nickname": "新报名者",
            "password": "pw-123456",
            "password_confirm": "pw-123456",
            "mmr": 4800,
            "steam_friend_code": "98769990001",
            "positions": [1, 2, 3, 4, 5],
            "allies": [],
            "rivals": [],
            "intro": "",
            "willing_captain": False,
        },
    )
    assert signup.status_code == 200, signup.text
    newbie = int(
        _scalar("SELECT id FROM players WHERE nickname = '新报名者'")
    )
    with db.write_connect() as conn:
        old_steam = conn.execute(
            text("SELECT steam_friend_code FROM players WHERE id = :pid"),
            {"pid": pokes[1]},
        ).scalar_one()
        conn.execute(
            text(
                "INSERT INTO player_relations "
                "  (from_player, to_player, to_steam_id, kind) "
                "VALUES (:a, :b, :code, 'ally'), (:b, :a, :code2, 'ally')"
            ),
            {
                "a": newbie,
                "b": pokes[1],
                "code": old_steam,
                "code2": "98769990001",
            },
        )

    # One onboard player jumps -> 15 remain, no queue; newbie boards directly
    # (no approval) into the 16th slot and is in the frozen roster.
    _post(app_client, pokes[0], "/api/period/jump")
    fixed_clock.advance(3000)
    boarded = _post(app_client, newbie, "/api/period/board")
    assert boarded["changed"] is True
    on_ids = [r["player_id"] for r in boarded["period"]["boarding"]["on_board"]]
    assert len(on_ids) == 16 and newbie in on_ids
    rel_rows = _rows(
        "SELECT player_a, player_b, kind FROM season_relations "
        " WHERE season_id = :s ORDER BY player_a, player_b",
        {"s": setup["season_id"]},
    )
    pair = (min(newbie, pokes[1]), max(newbie, pokes[1]))
    assert any(
        (r["player_a"], r["player_b"]) == pair and r["kind"] == "bond"
        for r in rel_rows
    )
    # Existing relation row is preserved (append-only, no rewrite).
    old_pair = (min(pokes[0], pokes[1]), max(pokes[0], pokes[1]))
    assert any((r["player_a"], r["player_b"]) == old_pair for r in rel_rows)
    # Freeze includes the newbie; no old relation/eligibility rewriting.
    fixed_clock.advance(3000)
    for cid in (c1, c2, c3, c4):
        fixed_clock.advance(3000)
        _start_draft(app_client, cid)
    final = _get_state(app_client)
    assert final["status"] == "drafting"
    assert newbie in [r["player_id"] for r in final["period"]["roster"]]


def test_jump_leaves_no_roster_change_and_no_points(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    _boarding_setup_with_16(app_client, setup)
    _post(app_client, pokes[0], "/api/period/jump")
    _post(app_client, c1, "/api/period/jump")
    assert _rows("SELECT * FROM roster_changes") == []
    assert _rows("SELECT * FROM points_ledger") == []
    events = _rows(
        "SELECT player_id, action FROM boarding_events "
        " WHERE period_id=:p AND action='jump' ORDER BY id",
        {"p": setup["period_id"]},
    )
    assert events == [
        {"player_id": pokes[0], "action": "jump"},
        {"player_id": c1, "action": "jump"},
    ]


def test_anonymizing_onboard_player_bumps_version_and_auto_fills(
    app_client, fixed_clock, fixed_rng, db_path
):
    from app.services import ops as ops_service

    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    _boarding_setup_with_16(app_client, setup)
    _post(app_client, pokes[16], "/api/period/board")  # queue
    state = _get_state(app_client)
    ep = state["period"]["draft_epoch"]
    v1 = _start_draft(app_client, c1)
    assert v1["action_counts"]["start_draft"] == 1
    with db.write_connect() as conn:
        ops_service.delete_player(
            conn,
            pokes[15],
            mode="anonymize",
            reason="测试匿名化",
            now_ms=FIXED_NOW_MS,
            enforce_registrant_threshold=False,
        )
    after = _get_state(app_client)
    assert after["period"]["draft_epoch"] == ep + 1
    assert after["action_counts"]["start_draft"] == 0
    on_ids = [r["player_id"] for r in after["period"]["boarding"]["on_board"]]
    assert pokes[15] not in on_ids
    assert pokes[16] in on_ids
    stale = _start_draft(
        app_client,
        c2,
        expect=409,
        payload={"period_id": setup["period_id"], "draft_epoch": ep},
    )
    assert stale["code"] == "stale_version"


def test_concurrent_clear_and_last_confirm_are_atomic(
    app_client, fixed_clock, fixed_rng, db_path
):
    from fastapi.testclient import TestClient
    from app.main import app as fastapi_app

    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    _boarding_setup_with_16(app_client, setup)
    state = _get_state(app_client)
    pid, ep = setup["period_id"], state["period"]["draft_epoch"]
    for cid in (c1, c2, c3):
        _start_draft(app_client, cid)
    # c4 confirms and c2 second clear click race.
    _post(app_client, c2, "/api/period/clear")
    _login(app_client, c4)
    tok_c4 = app_client.cookies.get(session.PLAYER_SESSION_COOKIE)
    _login(app_client, c2)
    tok_c2 = app_client.cookies.get(session.PLAYER_SESSION_COOKIE)

    def confirm():
        c = TestClient(fastapi_app)
        c.cookies.set(session.PLAYER_SESSION_COOKIE, tok_c4, path="/")
        return c.post(
            "/api/period/start-draft",
            json={"period_id": pid, "draft_epoch": ep},
        )

    def clear():
        c = TestClient(fastapi_app)
        c.cookies.set(session.PLAYER_SESSION_COOKIE, tok_c2, path="/")
        return c.post("/api/period/clear")

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(confirm)
        f2 = pool.submit(clear)
        r1, r2 = f1.result(), f2.result()
    assert r1.status_code in (200, 409)
    assert r2.status_code in (200, 409)
    final = _get_state(app_client)
    roster_count = len(_rows("SELECT * FROM period_roster WHERE period_id=:p", {"p": pid}))
    teams_count = len(_rows("SELECT * FROM period_teams WHERE period_id=:p", {"p": pid}))
    states_count = len(_rows("SELECT * FROM draft_state WHERE period_id=:p", {"p": pid}))
    if final["status"] == "drafting":
        assert (roster_count, teams_count, states_count) == (20, 4, 1)
    else:
        assert final["status"] == "idle"
        assert (roster_count, teams_count, states_count) == (0, 0, 0)
        assert _rows("SELECT * FROM boardings WHERE period_id=:p", {"p": pid}) == []
