"""P2-A period attendance state machine tests.

Covers TC-08–11, TC-41, TC-44, TC-45 and the epoch/action-count/permission/
rate-limit/privacy contract for ``/api/period*``.

All data is synthetic (选手01…/正式01…/候补01…); every test uses the
isolated temporary SQLite DB, frozen clock and fixed RNG from
``tests/conftest.py``.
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

FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z (matches conftest)
EPOCH_KEYS = (
    "depart_epoch",
    "close_epoch",
    "reopen_epoch",
    "clear_epoch",
    "draft_epoch",
)
ACTION_KEYS = ("depart", "close", "reopen", "clear", "start_draft")
SNAKE = [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]


# ---------------------------------------------------------------------------
# DB / HTTP helpers
# ---------------------------------------------------------------------------


def _iso(ms: int) -> str:
    return period_service._iso_from_ms(ms)


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _create_season(
    *,
    status: str = "ongoing",
    name: str = "S1",
    periods_total: int = 4,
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
                    "steam": steam if steam is not None else "98765000001",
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
    season_id: int,
    formal: list[int],
    substitutes: list[int],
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
        result = {"ranking": ranking}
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
                "result": json.dumps(result),
                "at": _iso(FIXED_NOW_MS),
            },
        )


def _seed_setup(
    *,
    period_status: str = "idle",
    season_status: str = "ongoing",
    formal_mmrs: tuple[int, ...] = (3000, 3200, 3400, 3600),
    sub_mmrs: tuple[int, ...] = (3100, 3700),
    pokemon_count: int = 20,
) -> dict[str, Any]:
    season_id = _create_season(status=season_status)
    captains = [
        _add_player(
            f"正式{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1,
            positions="1,3",
            intro=f"正式介绍{idx + 1}",
        )
        for idx, mmr in enumerate(formal_mmrs)
    ]
    subs = [
        _add_player(
            f"候补{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1,
            positions="2,4",
            intro=f"候补介绍{idx + 1}",
        )
        for idx, mmr in enumerate(sub_mmrs)
    ]
    pokemon = [
        _add_player(
            f"选手{idx + 1:02d}",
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


def _post(client, player_id: int, path: str, *, expect: int = 200) -> dict[str, Any]:
    _login(client, player_id)
    resp = client.post(path)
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


def _close(client, captain_ids: list[int]) -> dict[str, Any]:
    body: dict[str, Any] = {}
    for cid in captain_ids:
        body = _post(client, cid, "/api/period/close")
    return body


def _close_with_16(client, setup: dict[str, Any]) -> dict[str, Any]:
    _start_boarding(client, setup)
    _board(client, setup["pokemon"][:16])
    return _close(client, setup["captains"])


def _epochs(state: dict[str, Any]) -> list[int]:
    return [state["period"][key] for key in EPOCH_KEYS]


# ---------------------------------------------------------------------------
# Empty state / basic payload
# ---------------------------------------------------------------------------


def test_get_period_empty_state_is_stable(app_client, fixed_clock, db_path):
    resp = app_client.get("/api/period")
    assert resp.status_code == 200
    body = resp.json()
    assert body["period"] is None
    assert body["status"] is None
    assert body["season"] is None
    assert body["action_counts"] == {key: 0 for key in ACTION_KEYS}
    assert body["my_actions"] == {key: False for key in ACTION_KEYS}
    assert body["last_action"] is None
    assert body["my"] is None
    assert body["my_role"] is None

    season_id = _create_season()
    body = _get_state(app_client)
    assert body["period"] is None
    assert body["status"] is None
    assert body["season"]["id"] == season_id
    assert body["season"]["status"] == "ongoing"
    assert body["action_counts"] == {key: 0 for key in ACTION_KEYS}

    # A logged-in player still gets a stable empty payload.
    pid = _add_player("选手01", mmr=4000)
    _login(app_client, pid)
    body = _get_state(app_client)
    assert body["period"] is None
    assert body["my_role"] == "player"
    assert body["my"]["player_id"] == pid
    assert body["my"]["seated"] is False


# ---------------------------------------------------------------------------
# TC-08: depart 3/4 -> 4/4, epochs, idempotency, permissions
# ---------------------------------------------------------------------------


def test_depart_3_of_4_then_4_of_4_and_epoch(app_client, fixed_clock, fixed_rng, db_path):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5, s6 = setup["subs"]
    period_id = setup["period_id"]

    initial = _get_state(app_client)
    p = initial["period"]
    assert p["status"] == "idle"
    assert p["captains"] == []
    assert _epochs(initial) == [0, 0, 0, 0, 0]
    assert [f["player_id"] for f in p["formal_captains"]] == [c1, c2, c3, c4]
    assert [s["player_id"] for s in p["substitutes"]] == [s5, s6]
    assert [s["rank"] for s in p["substitutes"]] == [5, 6]
    assert initial["action_counts"]["depart"] == 0
    assert initial["period"]["actions"]["depart"]["required"] == 4
    assert initial["period"]["actions"]["depart"]["allowed"] is True
    assert initial["period"]["actions"]["close"]["allowed"] is False

    # 1st, 2nd, 3rd depart keep status idle.
    for expected_count, cid in ((1, c1), (2, c2), (3, c3)):
        body = _post(app_client, cid, "/api/period/depart")
        assert body["ok"] is True
        assert body["action"] == "depart"
        assert body["changed"] is True
        assert body["status"] == "idle"
        assert body["action_counts"]["depart"] == expected_count
        assert body["period"]["actions"]["depart"]["count"] == expected_count
        assert body["period"]["actions"]["depart"]["completed"] is False
        assert body["my_role"] == "captain"
        assert body["my"]["present"] is True
        assert body["my"]["seated"] is True
        assert body["my_actions"]["depart"] is True
        assert len(body["period"]["captains"]) == expected_count

    # Repeat click by an already-present captain is idempotent.
    repeat = _post(app_client, c3, "/api/period/depart")
    assert repeat["changed"] is False
    assert repeat["action_counts"]["depart"] == 3
    assert _epochs(repeat) == [0, 0, 0, 0, 0]
    assert (
        _scalar(
            "SELECT COUNT(*) FROM period_actions WHERE period_id = :p AND action = 'depart'",
            {"p": period_id},
        )
        == 3
    )

    # 4th depart launches -> boarding, all five epochs +1.
    body = _post(app_client, c4, "/api/period/depart")
    assert body["status"] == "boarding"
    assert body["changed"] is True
    p = body["period"]
    assert _epochs(body) == [1, 1, 1, 1, 1]
    assert p["departed_at"] is not None
    assert p["actions"]["depart"]["completed"] is True
    assert p["actions"]["depart"]["count"] == 4
    assert p["actions"]["depart"]["epoch"] == 0
    assert sorted(p["actions"]["depart"]["clicked_player_ids"]) == [c1, c2, c3, c4]
    assert body["action_counts"] == {
        "depart": 4,
        "close": 0,
        "reopen": 0,
        "clear": 0,
        "start_draft": 0,
    }
    assert body["last_action"]["action"] == "depart"
    assert body["last_action"]["epoch"] == 0
    assert body["last_action"]["count"] == 4
    assert body["last_action"]["required"] == 4
    assert sorted(body["last_action"]["captain_ids"]) == [c1, c2, c3, c4]
    assert body["last_action"]["status_after"] == "boarding"
    # Seeds are MMR ascending (3000,3200,3400,3600).
    assert [(x["player_id"], x["seed_no"]) for x in p["captains"]] == [
        (c1, 1),
        (c2, 2),
        (c3, 3),
        (c4, 4),
    ]
    assert all(x["source"] == "captain" for x in p["captains"])
    assert all(x["replaced_player_id"] is None for x in p["captains"])

    # Public GET as guest shows state but no viewer-specific data.
    _logout(app_client)
    guest = _get_state(app_client)
    assert guest["status"] == "boarding"
    assert guest["my"] is None
    assert guest["my_role"] is None
    assert guest["my_actions"] == {key: False for key in ACTION_KEYS}
    assert guest["action_counts"]["depart"] == 4

    # Logged-in captain sees my_actions from the completed epoch.
    _login(app_client, c1)
    mine = _get_state(app_client)
    assert mine["my_actions"]["depart"] is True
    assert mine["my_actions"]["close"] is False
    assert mine["my"]["is_seated_captain"] is True
    assert mine["my"]["seed_no"] == 1

    # Non-captain cannot click depart (403); guest gets 401.
    body = _post(app_client, setup["pokemon"][0], "/api/period/depart", expect=403)
    assert body["code"] == "forbidden"
    _logout(app_client)
    resp = app_client.post("/api/period/depart")
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthorized"


# ---------------------------------------------------------------------------
# TC-09: boarding order / queue / leave / re-board / seq monotonic
# ---------------------------------------------------------------------------


def test_board_leave_queue_order_and_seq(app_client, fixed_clock, fixed_rng, db_path):
    setup = _seed_setup()
    capts = setup["captains"]
    pokemon = setup["pokemon"]
    period_id = setup["period_id"]
    _start_boarding(app_client, setup)

    _board(app_client, pokemon)  # 20 regular players
    body = _get_state(app_client)
    boarding = body["period"]["boarding"]
    assert boarding["limit"] == 16
    assert boarding["on_board_count"] == 16
    assert boarding["total_on_count"] == 20
    assert [x["player_id"] for x in boarding["on_board"]] == pokemon[:16]
    assert [x["slot_no"] for x in boarding["on_board"]] == list(range(1, 17))
    assert [x["seq"] for x in boarding["on_board"]] == list(range(1, 17))
    assert [x["player_id"] for x in boarding["queue"]] == pokemon[16:]
    assert [x["seq"] for x in boarding["queue"]] == [17, 18, 19, 20]
    assert boarding["frozen"] == []

    # Repeat board by someone already on the bus is idempotent (no new seq).
    repeat = _post(app_client, pokemon[0], "/api/period/board")
    assert repeat["changed"] is False
    assert repeat["my"]["on_board"] is True
    assert repeat["my"]["board_seq"] == 1

    # 5th on-board leaves: 17th moves up, queue shrinks.
    leaver = pokemon[4]
    left = _post(app_client, leaver, "/api/period/leave")
    assert left["changed"] is True
    boarding = left["period"]["boarding"]
    assert [x["player_id"] for x in boarding["on_board"]] == (
        pokemon[:4] + pokemon[5:17]
    )
    assert [x["player_id"] for x in boarding["queue"]] == pokemon[17:]
    assert left["my"]["on_board"] is False
    assert left["my"]["queued"] is False
    assert left["my"]["board_seq"] is None

    # Repeat leave is idempotent.
    again = _post(app_client, leaver, "/api/period/leave")
    assert again["changed"] is False

    # Re-board goes to the tail with a fresh monotonic seq (21).
    back = _post(app_client, leaver, "/api/period/board")
    boarding = back["period"]["boarding"]
    assert boarding["on_board_count"] == 16
    assert boarding["queue"][-1]["player_id"] == leaver
    assert boarding["queue"][-1]["seq"] == 21
    assert back["period"]["boarding_seq"] == 21

    events = _rows(
        "SELECT action, seq FROM boarding_events "
        " WHERE period_id = :p AND player_id = :u ORDER BY id",
        {"p": period_id, "u": leaver},
    )
    assert events == [
        {"action": "board", "seq": 5},
        {"action": "leave", "seq": 5},
        {"action": "board", "seq": 21},
    ]

    # Formal captains never board/leave (403); substitutes board as pokemon.
    assert _post(app_client, capts[0], "/api/period/board", expect=403)["code"] == "forbidden"
    assert _post(app_client, capts[0], "/api/period/leave", expect=403)["code"] == "forbidden"
    sub_body = _post(app_client, setup["subs"][0], "/api/period/board")
    assert sub_body["my_role"] == "substitute"
    assert sub_body["my"]["queued"] is True
    assert sub_body["my"]["board_seq"] == 22

    # GET is read-only and stable.
    _logout(app_client)
    stable = _get_state(app_client)
    assert stable["period"]["boarding"]["on_board_count"] == 16


def test_board_and_leave_rejected_outside_boarding(app_client, fixed_clock, db_path):
    setup = _seed_setup()
    pid = setup["pokemon"][0]

    # idle -> 409 (not launched yet)
    body = _post(app_client, pid, "/api/period/board", expect=409)
    assert body["code"] == "state_conflict"
    body = _post(app_client, pid, "/api/period/leave", expect=409)
    assert body["code"] == "state_conflict"

    # closed -> 409
    _close_with_16(app_client, setup)
    _post(app_client, setup["pokemon"][0], "/api/period/board", expect=409)
    _post(app_client, setup["pokemon"][0], "/api/period/leave", expect=409)


# ---------------------------------------------------------------------------
# TC-10: close requires >=16 pokemon, writes frozen 20-person snapshot
# ---------------------------------------------------------------------------


def test_close_requires_16_and_freezes_roster_snapshot(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    capts = setup["captains"]
    pokemon = setup["pokemon"]
    period_id = setup["period_id"]
    _start_boarding(app_client, setup)
    _board(app_client, pokemon[:15])

    # 15 pokemon on board: close is rejected for a seated captain.
    body = _post(app_client, capts[0], "/api/period/close", expect=409)
    assert body["code"] == "state_conflict"
    assert (
        _scalar(
            "SELECT COUNT(*) FROM period_actions "
            " WHERE period_id = :p AND action = 'close'",
            {"p": period_id},
        )
        == 0
    )
    # start-draft is also rejected while boarding.
    _post(app_client, capts[0], "/api/period/start-draft", expect=409)

    # 16th pokemon boards -> 3/4 close stays boarding, repeat is idempotent.
    _post(app_client, pokemon[15], "/api/period/board")
    for cid in capts[:3]:
        body = _post(app_client, cid, "/api/period/close")
        assert body["status"] == "boarding"
        assert body["period"]["actions"]["close"]["completed"] is False
    assert body["action_counts"]["close"] == 3
    assert body["period"]["actions"]["close"]["required"] == 4
    repeated = _post(app_client, capts[2], "/api/period/close")
    assert repeated["changed"] is False
    assert repeated["action_counts"]["close"] == 3

    # Non-captain cannot close (403).
    assert _post(app_client, pokemon[16], "/api/period/close", expect=403)["code"] == "forbidden"

    # 4th close freezes the roster snapshot.
    body = _post(app_client, capts[3], "/api/period/close")
    assert body["status"] == "closed"
    p = body["period"]
    assert _epochs(body) == [2, 2, 2, 2, 2]
    assert p["closed_at"] is not None
    assert p["actions"]["close"]["completed"] is True
    assert p["actions"]["close"]["count"] == 4
    assert p["actions"]["close"]["epoch"] == 1
    assert body["action_counts"]["close"] == 4
    assert body["last_action"]["action"] == "close"
    assert body["last_action"]["count"] == 4

    roster = p["roster"]
    assert len(roster) == 20
    cap_rows = [r for r in roster if r["role"] == "captain"]
    pk_rows = [r for r in roster if r["role"] == "pokemon"]
    assert [r["player_id"] for r in cap_rows] == [x["player_id"] for x in p["captains"]]
    assert [r["slot_no"] for r in cap_rows] == [1, 2, 3, 4]
    assert [r["player_id"] for r in pk_rows] == pokemon[:16]
    assert [r["slot_no"] for r in pk_rows] == list(range(1, 17))
    c1_row = next(r for r in cap_rows if r["player_id"] == capts[0])
    assert c1_row["mmr"] == 3000 and c1_row["sp"] == 30
    assert pk_rows[0]["player_id"] == pokemon[0]
    assert pk_rows[0]["mmr"] == 4000 and pk_rows[0]["sp"] == 40

    # Roster is frozen: later player MMR change does not alter it.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE players SET mmr = 9999 WHERE id = :p"),
            {"p": capts[0]},
        )
    _logout(app_client)
    after = _get_state(app_client)
    cap_after = next(
        r for r in after["period"]["roster"] if r["player_id"] == capts[0]
    )
    assert cap_after["mmr"] == 3000 and cap_after["sp"] == 30

    # closed undepart only changes presence: snapshots stay byte-identical.
    fixed_clock.advance(2500)
    old_caps = _rows(
        "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
        " WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    old_roster = _rows(
        "SELECT player_id, role, slot_no, mmr, sp FROM period_roster "
        " WHERE period_id = :p ORDER BY role, slot_no",
        {"p": period_id},
    )
    body = _post(app_client, capts[0], "/api/period/undepart")
    assert body["status"] == "closed"
    assert body["changed"] is True
    assert body["my"]["present"] is False
    assert body["my"]["seated"] is True
    assert (
        _scalar(
            "SELECT present FROM period_captain_presence "
            " WHERE period_id = :p AND player_id = :u",
            {"p": period_id, "u": capts[0]},
        )
        == 0
    )
    assert (
        _rows(
            "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
            " WHERE period_id = :p ORDER BY seed_no",
            {"p": period_id},
        )
        == old_caps
    )
    assert (
        _rows(
            "SELECT player_id, role, slot_no, mmr, sp FROM period_roster "
            " WHERE period_id = :p ORDER BY role, slot_no",
            {"p": period_id},
        )
        == old_roster
    )

    # Re-depart during closed also leaves both snapshots untouched.
    fixed_clock.advance(2500)
    body = _post(app_client, capts[0], "/api/period/depart")
    assert body["status"] == "closed"
    assert body["my"]["present"] is True
    assert (
        _rows(
            "SELECT player_id, role, slot_no, mmr, sp FROM period_roster "
            " WHERE period_id = :p ORDER BY role, slot_no",
            {"p": period_id},
        )
        == old_roster
    )
    assert (
        _rows(
            "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
            " WHERE period_id = :p ORDER BY seed_no",
            {"p": period_id},
        )
        == old_caps
    )


# ---------------------------------------------------------------------------
# FR-4.5 / TC-44: reopen 3/4, snapshot deleted, re-close needs fresh 4/4
# ---------------------------------------------------------------------------


def test_reopen_threshold_deletes_snapshot_and_reclose_resets_epochs(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    capts = setup["captains"]
    pokemon = setup["pokemon"]
    period_id = setup["period_id"]
    _close_with_16(app_client, setup)

    # reopen 2/3
    for cid in capts[:2]:
        body = _post(app_client, cid, "/api/period/reopen")
        assert body["status"] == "closed"
        assert body["period"]["actions"]["reopen"]["completed"] is False
    assert body["action_counts"]["reopen"] == 2
    assert body["period"]["actions"]["reopen"]["required"] == 3
    repeated = _post(app_client, capts[1], "/api/period/reopen")
    assert repeated["changed"] is False
    assert repeated["action_counts"]["reopen"] == 2
    # non-captain / guest rejected
    assert _post(app_client, pokemon[0], "/api/period/reopen", expect=403)["code"] == "forbidden"
    _logout(app_client)
    assert app_client.post("/api/period/reopen").status_code == 401

    # 3rd reopen -> boarding, old snapshot removed, all epochs +1.
    body = _post(app_client, capts[2], "/api/period/reopen")
    assert body["status"] == "boarding"
    p = body["period"]
    assert _epochs(body) == [3, 3, 3, 3, 3]
    assert p["roster"] == []
    assert p["closed_at"] is None
    assert p["departed_at"] is not None
    assert p["actions"]["reopen"]["completed"] is True
    assert p["actions"]["reopen"]["count"] == 3
    assert p["actions"]["reopen"]["epoch"] == 2
    assert body["action_counts"]["reopen"] == 3
    assert body["last_action"]["action"] == "reopen"
    assert body["action_counts"]["close"] == 0
    assert body["action_counts"]["start_draft"] == 0
    assert (
        _scalar(
            "SELECT COUNT(*) FROM period_roster WHERE period_id = :p",
            {"p": period_id},
        )
        == 0
    )

    # Reopen is a closed-only action.
    _post(app_client, capts[0], "/api/period/reopen", expect=409)

    # Boarding is live again: leaving one drops pokemon below 16 -> close 409.
    _post(app_client, pokemon[0], "/api/period/leave")
    fixed_clock.advance(2500)
    _post(app_client, capts[0], "/api/period/close", expect=409)
    _post(app_client, pokemon[0], "/api/period/board")
    fixed_clock.advance(2500)

    # Fresh 4/4 close in the new epoch writes a new snapshot.
    body = _close(app_client, capts)
    assert body["status"] == "closed"
    assert _epochs(body) == [4, 4, 4, 4, 4]
    assert len(body["period"]["roster"]) == 20
    assert [r["player_id"] for r in body["period"]["roster"] if r["role"] == "pokemon"] == (
        pokemon[1:16] + [pokemon[0]]
    )


# ---------------------------------------------------------------------------
# TC-11: clear 1/2 and 2/2, epoch bumps, seq not reset, re-depart
# ---------------------------------------------------------------------------


def test_clear_thresholds_epoch_seq_not_reset_and_re_depart(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    capts = setup["captains"]
    pokemon = setup["pokemon"]
    period_id = setup["period_id"]
    _start_boarding(app_client, setup)
    _board(app_client, pokemon[:16])
    assert (
        _scalar("SELECT boarding_seq FROM periods WHERE id = :p", {"p": period_id}) == 16
    )

    # clear 1/2 leaves boarding unchanged.
    body = _post(app_client, capts[0], "/api/period/clear")
    assert body["status"] == "boarding"
    assert body["action_counts"]["clear"] == 1
    assert body["period"]["actions"]["clear"]["required"] == 2
    assert body["period"]["actions"]["clear"]["completed"] is False
    assert len(body["period"]["boarding"]["on_board"]) == 16
    repeated = _post(app_client, capts[0], "/api/period/clear")
    assert repeated["changed"] is False
    assert repeated["action_counts"]["clear"] == 1
    assert _post(app_client, pokemon[0], "/api/period/clear", expect=403)["code"] == "forbidden"

    # clear 2/2 -> idle, everything cleared, epoch bumped, seq preserved.
    body = _post(app_client, capts[1], "/api/period/clear")
    assert body["status"] == "idle"
    p = body["period"]
    assert _epochs(body) == [2, 2, 2, 2, 2]
    assert p["roster"] == []
    assert p["captains"] == []
    assert p["boarding"]["on_board"] == []
    assert p["boarding"]["queue"] == []
    assert p["departed_at"] is None
    assert p["closed_at"] is None
    assert p["boarding_seq"] == 16
    assert p["actions"]["clear"]["completed"] is True
    assert p["actions"]["clear"]["count"] == 2
    assert body["action_counts"]["clear"] == 2
    assert body["last_action"]["action"] == "clear"
    assert _scalar("SELECT COUNT(*) FROM boardings WHERE period_id = :p", {"p": period_id}) == 0
    assert (
        _scalar(
            "SELECT COUNT(*) FROM period_captain_presence WHERE period_id = :p",
            {"p": period_id},
        )
        == 0
    )
    assert (
        _scalar("SELECT COUNT(*) FROM period_captains WHERE period_id = :p", {"p": period_id})
        == 0
    )
    # period_actions is append-only (never cleared).
    assert (
        _scalar(
            "SELECT COUNT(*) FROM period_actions WHERE period_id = :p",
            {"p": period_id},
        )
        >= 6
    )

    # clear in idle -> 409 (state precondition for captain).
    _post(app_client, capts[0], "/api/period/clear", expect=409)

    # 4/4 depart again works (epoch only grows); new board gets seq 17.
    fixed_clock.advance(2500)
    body = _depart(app_client, capts)
    assert body["status"] == "boarding"
    assert _epochs(body) == [3, 3, 3, 3, 3]
    assert body["period"]["actions"]["depart"]["completed"] is True
    assert body["period"]["actions"]["depart"]["count"] == 4
    body = _post(app_client, pokemon[0], "/api/period/board")
    on_board = body["period"]["boarding"]["on_board"]
    assert on_board[0]["player_id"] == pokemon[0]
    assert on_board[0]["seq"] == 17

    # close then clear from closed also works.
    _board(app_client, pokemon[1:16])
    fixed_clock.advance(2500)
    body = _close(app_client, capts)
    assert body["status"] == "closed"
    close_epoch = body["period"]["close_epoch"]
    fixed_clock.advance(2500)
    body = _post(app_client, capts[0], "/api/period/clear")
    assert body["status"] == "closed"
    assert body["action_counts"]["clear"] == 1
    fixed_clock.advance(2500)
    body = _post(app_client, capts[1], "/api/period/clear")
    assert body["status"] == "idle"
    assert body["period"]["roster"] == []
    assert body["period"]["close_epoch"] == close_epoch + 1
    assert _scalar("SELECT COUNT(*) FROM period_roster WHERE period_id = :p", {"p": period_id}) == 0


# ---------------------------------------------------------------------------
# TC-41 / TC-45: substitute fill order, formal priority, eviction, seeds
# ---------------------------------------------------------------------------


def test_substitute_fills_seat_formal_returns_evicts_and_reseeds(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup(
        formal_mmrs=(3000, 3200, 3400, 3600), sub_mmrs=(3100, 3700)
    )
    c1, c2, c3, c4 = setup["captains"]
    s5, s6 = setup["subs"]
    period_id = setup["period_id"]

    # 3 formals present -> idle 3/4.
    body = _depart(app_client, [c1, c2, c3])
    assert body["status"] == "idle"
    assert body["action_counts"]["depart"] == 3

    # Substitute rank 5 fills the open seat -> 4/4 boarding (acting).
    body = _post(app_client, s5, "/api/period/depart")
    assert body["status"] == "boarding"
    p = body["period"]
    assert _epochs(body) == [1, 1, 1, 1, 1]
    caps = p["captains"]
    assert [(x["player_id"], x["seed_no"], x["source"]) for x in caps] == [
        (c1, 1, "captain"),
        (s5, 2, "acting"),
        (c2, 3, "captain"),
        (c3, 4, "captain"),
    ]
    acting = next(x for x in caps if x["source"] == "acting")
    assert acting["player_id"] == s5
    assert acting["replaced_player_id"] == c4
    assert acting["is_acting"] is True
    assert body["my_role"] == "substitute"
    assert body["my"]["period_role"] == "acting_captain"
    assert body["my"]["seated"] is True
    assert body["my"]["is_substitute"] is True
    # Base season seeds are untouched.
    base = _rows(
        "SELECT player_id, seed_no FROM season_captains "
        " WHERE season_id = :s ORDER BY seed_no",
        {"s": setup["season_id"]},
    )
    assert [(r["player_id"], r["seed_no"]) for r in base] == [
        (c1, 1),
        (c2, 2),
        (c3, 3),
        (c4, 4),
    ]
    events = _rows(
        "SELECT player_id, for_player_id, action FROM period_acting_captains "
        " WHERE period_id = :p ORDER BY id",
        {"p": period_id},
    )
    assert events == [{"player_id": s5, "for_player_id": c4, "action": "fill"}]

    # Rank 6 present when seats are full stays unseated (present kept).
    body = _post(app_client, s6, "/api/period/depart")
    assert body["changed"] is True
    assert body["status"] == "boarding"
    sub6 = next(x for x in body["period"]["substitutes"] if x["player_id"] == s6)
    assert sub6["present"] is True and sub6["seated"] is False
    assert [x["player_id"] for x in body["period"]["captains"]] == [c1, s5, c2, c3]
    assert _epochs(body) == [1, 1, 1, 1, 1]

    # Absent formal returns -> takes his seat back, evicts acting substitute.
    fixed_clock.advance(2500)
    body = _post(app_client, c4, "/api/period/depart")
    assert body["status"] == "boarding"
    p = body["period"]
    assert _epochs(body) == [1, 1, 1, 1, 1]  # boarding recalc never resets epochs
    assert [(x["player_id"], x["seed_no"], x["source"]) for x in p["captains"]] == [
        (c1, 1, "captain"),
        (c2, 2, "captain"),
        (c3, 3, "captain"),
        (c4, 4, "captain"),
    ]
    assert all(x["replaced_player_id"] is None for x in p["captains"])
    sub5 = next(x for x in p["substitutes"] if x["player_id"] == s5)
    assert sub5["present"] is True and sub5["seated"] is False
    events = _rows(
        "SELECT player_id, for_player_id, action FROM period_acting_captains "
        " WHERE period_id = :p ORDER BY id",
        {"p": period_id},
    )
    assert events == [
        {"player_id": s5, "for_player_id": c4, "action": "fill"},
        {"player_id": s5, "for_player_id": c4, "action": "evict"},
    ]


def test_two_substitutes_fill_in_rank_order_and_lowest_evicted_first(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup(
        formal_mmrs=(3000, 3200, 3400, 3600), sub_mmrs=(3100, 3700)
    )
    c1, c2, c3, c4 = setup["captains"]
    s5, s6 = setup["subs"]
    period_id = setup["period_id"]

    body = _depart(app_client, [c1, c2])
    assert body["status"] == "idle"
    _post(app_client, s5, "/api/period/depart")
    body = _get_state(app_client)
    assert body["status"] == "idle"
    assert body["action_counts"]["depart"] == 3
    body = _post(app_client, s6, "/api/period/depart")
    assert body["status"] == "boarding"
    caps = {x["player_id"]: x for x in body["period"]["captains"]}
    assert [x["player_id"] for x in body["period"]["captains"]] == [c1, s5, c2, s6]
    assert caps[s5]["replaced_player_id"] == c3
    assert caps[s6]["replaced_player_id"] == c4
    assert caps[s5]["source"] == "acting" and caps[s6]["source"] == "acting"

    # 3rd formal returns -> lowest-ranked acting substitute (rank 6) evicted.
    body = _post(app_client, c3, "/api/period/depart")
    p = body["period"]
    assert [x["player_id"] for x in p["captains"]] == [c1, s5, c2, c3]
    seats_acting = [x for x in p["captains"] if x["source"] == "acting"]
    assert [x["player_id"] for x in seats_acting] == [s5]
    assert seats_acting[0]["replaced_player_id"] == c4
    events = _rows(
        "SELECT player_id, for_player_id, action FROM period_acting_captains "
        " WHERE period_id = :p ORDER BY id",
        {"p": period_id},
    )
    evicts = [e for e in events if e["action"] == "evict"]
    assert evicts == [{"player_id": s6, "for_player_id": c4, "action": "evict"}]

    # 4th formal returns -> remaining substitute evicted.
    body = _post(app_client, c4, "/api/period/depart")
    p = body["period"]
    assert [x["player_id"] for x in p["captains"]] == [c1, c2, c3, c4]
    evicts = [
        e
        for e in _rows(
            "SELECT player_id, for_player_id, action FROM period_acting_captains "
            " WHERE period_id = :p ORDER BY id",
            {"p": period_id},
        )
        if e["action"] == "evict"
    ]
    assert evicts[-1] == {"player_id": s5, "for_player_id": c4, "action": "evict"}


def test_all_formals_present_means_substitutes_do_not_seat(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    capts = setup["captains"]
    s5 = setup["subs"][0]
    period_id = setup["period_id"]
    _depart(app_client, capts)
    body = _post(app_client, s5, "/api/period/depart")
    p = body["period"]
    assert body["status"] == "boarding"
    assert [x["player_id"] for x in p["captains"]] == capts
    assert all(x["source"] == "captain" for x in p["captains"])
    sub5 = next(x for x in p["substitutes"] if x["player_id"] == s5)
    assert sub5["present"] is True and sub5["seated"] is False
    assert (
        _rows(
            "SELECT 1 FROM period_acting_captains WHERE period_id = :p",
            {"p": period_id},
        )
        == []
    )


# ---------------------------------------------------------------------------
# FR-4.3 / TC-45: candidate boarding-slot freeze / restore / void at close
# ---------------------------------------------------------------------------


def test_candidate_slot_freeze_and_restore_in_top16(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    pokes = setup["pokemon"]
    period_id = setup["period_id"]
    _start_boarding(app_client, setup)

    # Board order: P1..P4, S5, P5..P15 (16 rows with S5 at seq 5), then P16..P20.
    order = pokes[:4] + [s5] + pokes[4:15] + pokes[15:]
    _board(app_client, order)
    body = _get_state(app_client)
    boarding = body["period"]["boarding"]
    assert boarding["on_board_count"] == 16
    assert [x["player_id"] for x in boarding["on_board"]] == (
        pokes[:4] + [s5] + pokes[4:15]
    )
    assert [x["player_id"] for x in boarding["queue"]] == pokes[15:]

    # C4 undeparts, then S5 clicks depart -> S5 acts and his row freezes.
    _post(app_client, c4, "/api/period/undepart")
    body = _post(app_client, s5, "/api/period/depart")
    p = body["period"]
    assert [x["player_id"] for x in p["captains"]] == [c1, s5, c2, c3]
    boarding = p["boarding"]
    assert boarding["on_board_count"] == 16
    # S5 (seq 5) is frozen: skipped, later players shift up into 16.
    assert [x["player_id"] for x in boarding["on_board"]] == pokes[:16]
    assert [x["seq"] for x in boarding["on_board"]] == (
        [1, 2, 3, 4] + list(range(6, 18))
    )
    assert [x["player_id"] for x in boarding["queue"]] == pokes[16:]
    assert [x["seq"] for x in boarding["queue"]] == [18, 19, 20, 21]
    assert boarding["frozen"] == [
        {
            "player_id": s5,
            "nickname": "候补01",
            "seq": 5,
            "mmr": 3100,
            "sp": 31,
            "positions": [2, 4],
            "is_me": True,
            "frozen": True,
        }
    ]
    assert boarding["total_on_count"] == 21
    assert body["my"]["on_board"] is False and body["my"]["frozen"] is True
    # Seated candidate cannot board/leave (403).
    assert _post(app_client, s5, "/api/period/leave", expect=403)["code"] == "forbidden"
    assert _post(app_client, s5, "/api/period/board", expect=403)["code"] == "forbidden"

    # Formal C4 returns -> S5 evicted; S5 restores original slot 5 and the
    # temporary fill-in (P16) drops back to its original queue position.
    fixed_clock.advance(2500)
    body = _post(app_client, c4, "/api/period/depart")
    boarding = body["period"]["boarding"]
    assert [x["player_id"] for x in boarding["on_board"]] == (
        pokes[:4] + [s5] + pokes[4:15]
    )
    assert boarding["on_board"][4]["slot_no"] == 5
    assert boarding["on_board"][4]["seq"] == 5
    assert [x["player_id"] for x in boarding["queue"]] == pokes[15:]
    assert boarding["frozen"] == []
    assert body["my"]["seated"] is True
    # Now unseated S5 can leave normally again.
    _post(app_client, s5, "/api/period/leave")
    body = _get_state(app_client)
    assert [x["player_id"] for x in body["period"]["boarding"]["on_board"]] == pokes[:16]


def test_candidate_not_in_16_returns_to_original_queue_after_eviction(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s6 = setup["subs"][1]
    pokes = setup["pokemon"]
    _start_boarding(app_client, setup)
    _board(app_client, pokes)
    # S6 boards at the queue tail (seq 21).
    body = _post(app_client, s6, "/api/period/board")
    assert body["my"]["board_seq"] == 21
    assert body["period"]["boarding"]["queue"][-1]["player_id"] == s6

    # C4 leaves -> S6 acts; frozen row disappears from queue too.
    _post(app_client, c4, "/api/period/undepart")
    body = _post(app_client, s6, "/api/period/depart")
    boarding = body["period"]["boarding"]
    assert [x["player_id"] for x in boarding["on_board"]] == pokes[:16]
    assert [x["player_id"] for x in boarding["queue"]] == pokes[16:]
    assert [x["player_id"] for x in boarding["frozen"]] == [s6]

    # C4 returns -> S6 evicted and returns to its original tail position.
    fixed_clock.advance(2500)
    body = _post(app_client, c4, "/api/period/depart")
    boarding = body["period"]["boarding"]
    assert [x["player_id"] for x in boarding["on_board"]] == pokes[:16]
    assert [x["player_id"] for x in boarding["queue"]] == pokes[16:] + [s6]
    assert boarding["frozen"] == []
    assert boarding["queue"][-1]["seq"] == 21


def test_candidate_slot_freeze_voided_at_close(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    pokes = setup["pokemon"]
    period_id = setup["period_id"]
    _start_boarding(app_client, setup)
    order = pokes[:4] + [s5] + pokes[4:15] + pokes[15:]
    _board(app_client, order)

    # C4 undeparts, S5 acts -> frozen in the top 16; P16 fills temporarily.
    _post(app_client, c4, "/api/period/undepart")
    body = _post(app_client, s5, "/api/period/depart")
    boarding = body["period"]["boarding"]
    assert boarding["on_board_count"] == 16
    assert [x["player_id"] for x in boarding["on_board"]] == pokes[:16]
    # Seats are c1, s5, c2, c3; the seated substitute can close too.
    fixed_clock.advance(2500)
    body = _close(app_client, [c1, s5, c2, c3])
    assert body["status"] == "closed"
    p = body["period"]
    roster = p["roster"]
    cap_rows = [r for r in roster if r["role"] == "captain"]
    pk_rows = [r for r in roster if r["role"] == "pokemon"]
    assert [r["player_id"] for r in cap_rows] == [c1, s5, c2, c3]
    assert [r["slot_no"] for r in cap_rows] == [1, 2, 3, 4]
    # Freeze void: S5 is a captain, P16 (temporary fill) stays in the 16.
    assert [r["player_id"] for r in pk_rows] == pokes[:16]
    assert c4 not in [r["player_id"] for r in cap_rows]
    assert (
        _scalar(
            "SELECT COUNT(*) FROM boardings WHERE period_id = :p AND player_id = :u",
            {"p": period_id, "u": s5},
        )
        == 0
    )
    assert (
        _scalar(
            "SELECT COUNT(*) FROM boardings WHERE period_id = :p AND player_id = :u",
            {"p": period_id, "u": pokes[15]},
        )
        == 1
    )


# ---------------------------------------------------------------------------
# TC-44: closed seat change only via reopen -> recalc -> close
# ---------------------------------------------------------------------------


def test_closed_change_reopen_recalc_reclose_never_mutates_old_snapshot(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup(
        formal_mmrs=(3000, 3200, 3400, 3600), sub_mmrs=(3100, 3700)
    )
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    pokes = setup["pokemon"]
    period_id = setup["period_id"]
    _close_with_16(app_client, setup)

    old_roster = _rows(
        "SELECT player_id, role, slot_no, mmr, sp FROM period_roster "
        " WHERE period_id = :p ORDER BY role, slot_no",
        {"p": period_id},
    )
    old_caps = _rows(
        "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
        " WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    assert len(old_roster) == 20
    assert [r["player_id"] for r in old_caps] == [c1, c2, c3, c4]

    # C4 cancels during closed: presence only, snapshots frozen.
    body = _post(app_client, c4, "/api/period/undepart")
    assert body["status"] == "closed"
    assert body["my"]["present"] is False
    assert (
        _rows(
            "SELECT player_id, role, slot_no, mmr, sp FROM period_roster "
            " WHERE period_id = :p ORDER BY role, slot_no",
            {"p": period_id},
        )
        == old_roster
    )
    assert (
        _rows(
            "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
            " WHERE period_id = :p ORDER BY seed_no",
            {"p": period_id},
        )
        == old_caps
    )

    # S5 says "来" during closed: still not seated in the frozen snapshot.
    body = _post(app_client, s5, "/api/period/depart")
    assert body["status"] == "closed"
    assert body["my"]["present"] is True
    assert body["my"]["seated"] is False
    assert (
        _rows(
            "SELECT player_id, role, slot_no, mmr, sp FROM period_roster "
            " WHERE period_id = :p ORDER BY role, slot_no",
            {"p": period_id},
        )
        == old_roster
    )
    assert (
        _rows(
            "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
            " WHERE period_id = :p ORDER BY seed_no",
            {"p": period_id},
        )
        == old_caps
    )

    # Reopen 3/4 -> boarding; recalc applies presence changes collected closed.
    for cid in (c1, c2, c3):
        body = _post(app_client, cid, "/api/period/reopen")
    assert body["status"] == "boarding"
    p = body["period"]
    assert p["roster"] == []
    assert [x["player_id"] for x in p["captains"]] == [c1, s5, c2, c3]
    acting = next(x for x in p["captains"] if x["source"] == "acting")
    assert acting["player_id"] == s5 and acting["replaced_player_id"] == c4
    events = [
        e
        for e in _rows(
            "SELECT player_id, for_player_id, action FROM period_acting_captains "
            " WHERE period_id = :p ORDER BY id",
            {"p": period_id},
        )
        if e["action"] == "fill"
    ]
    assert {"player_id": s5, "for_player_id": c4, "action": "fill"} in events

    # Re-close requires fresh 4/4 from the new seats (epoch was bumped).
    fixed_clock.advance(2500)
    body = _close(app_client, [c1, c2, c3, s5])
    assert body["status"] == "closed"
    p = body["period"]
    assert len(p["roster"]) == 20
    new_caps = [r for r in p["roster"] if r["role"] == "captain"]
    assert [r["player_id"] for r in new_caps] == [c1, s5, c2, c3]
    assert [r["slot_no"] for r in new_caps] == [1, 2, 3, 4]
    assert c4 not in [r["player_id"] for r in new_caps]
    stored_caps = _rows(
        "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
        " WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    assert [r["player_id"] for r in stored_caps] == [c1, s5, c2, c3]
    assert [r["source"] for r in stored_caps] == ["captain", "acting", "captain", "captain"]
    assert [r["seed_no"] for r in stored_caps] == [1, 2, 3, 4]


def test_closed_acting_candidate_frozen_until_reopen_then_formal_evicts(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup(
        formal_mmrs=(3000, 3200, 3400, 3600), sub_mmrs=(3100, 3700)
    )
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    pokes = setup["pokemon"]
    period_id = setup["period_id"]

    # 3 formals + acting substitute S5 board and close.
    body = _depart(app_client, [c1, c2, c3])
    assert body["status"] == "idle"
    body = _post(app_client, s5, "/api/period/depart")
    assert body["status"] == "boarding"
    assert [x["player_id"] for x in body["period"]["captains"]] == [c1, s5, c2, c3]
    _board(app_client, pokes[:16])
    body = _close(app_client, [c1, s5, c2, c3])
    assert body["status"] == "closed"
    old_roster = _rows(
        "SELECT player_id, role, slot_no, mmr, sp FROM period_roster "
        " WHERE period_id = :p ORDER BY role, slot_no",
        {"p": period_id},
    )
    old_caps = _rows(
        "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
        " WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    assert [r["player_id"] for r in old_caps] == [c1, s5, c2, c3]
    assert s5 in [r["player_id"] for r in old_roster if r["role"] == "captain"]

    # C4 says "来" during closed: snapshot frozen, S5 still seated.
    body = _post(app_client, c4, "/api/period/depart")
    assert body["status"] == "closed"
    assert body["my"]["present"] is True
    assert body["my"]["seated"] is False
    assert (
        _rows(
            "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
            " WHERE period_id = :p ORDER BY seed_no",
            {"p": period_id},
        )
        == old_caps
    )
    assert (
        _rows(
            "SELECT player_id, role, slot_no, mmr, sp FROM period_roster "
            " WHERE period_id = :p ORDER BY role, slot_no",
            {"p": period_id},
        )
        == old_roster
    )

    # Reopen 3/4 -> recalc replaces acting S5 with the returning formal C4.
    for cid in (c1, c2, c3):
        body = _post(app_client, cid, "/api/period/reopen")
    assert body["status"] == "boarding"
    p = body["period"]
    assert p["roster"] == []
    assert [x["player_id"] for x in p["captains"]] == [c1, c2, c3, c4]
    assert all(x["source"] == "captain" for x in p["captains"])
    sub5 = next(x for x in p["substitutes"] if x["player_id"] == s5)
    assert sub5["present"] is True and sub5["seated"] is False
    events = _rows(
        "SELECT player_id, for_player_id, action FROM period_acting_captains "
        " WHERE period_id = :p ORDER BY id",
        {"p": period_id},
    )
    assert events == [
        {"player_id": s5, "for_player_id": c4, "action": "fill"},
        {"player_id": s5, "for_player_id": c4, "action": "evict"},
    ]

    # Re-close with the 4 formal captains writes a fresh snapshot.
    body = _close(app_client, [c1, c2, c3, c4])
    assert body["status"] == "closed"
    new_caps = [r for r in body["period"]["roster"] if r["role"] == "captain"]
    assert [r["player_id"] for r in new_caps] == [c1, c2, c3, c4]
    assert len(body["period"]["roster"]) == 20


# ---------------------------------------------------------------------------
# FR-4.2: undepart rules (idle / boarding / candidate refill)
# ---------------------------------------------------------------------------


def test_undepart_idle_boarding_and_candidate_refill(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    period_id = setup["period_id"]

    # idle: 3 depart -> 3/4; undepart one -> 2/4 (ballot withdrawn).
    _depart(app_client, [c1, c2, c3])
    body = _post(app_client, c3, "/api/period/undepart")
    assert body["status"] == "idle"
    assert body["changed"] is True
    assert body["action_counts"]["depart"] == 2
    assert body["period"]["actions"]["depart"]["count"] == 2
    assert len(body["period"]["captains"]) == 2
    assert body["my"]["present"] is False
    assert body["my"]["seated"] is False
    assert body["my_actions"]["depart"] is False
    # Repeat undepart is idempotent.
    again = _post(app_client, c3, "/api/period/undepart")
    assert again["changed"] is False
    assert again["action_counts"]["depart"] == 2
    # Re-depart restores the ballot.
    body = _post(app_client, c3, "/api/period/depart")
    assert body["action_counts"]["depart"] == 3
    assert len(body["period"]["captains"]) == 3

    # Non-captain cannot undepart (403); guest 401.
    assert _post(app_client, setup["pokemon"][0], "/api/period/undepart", expect=403)["code"] == "forbidden"
    _logout(app_client)
    assert app_client.post("/api/period/undepart").status_code == 401

    # 4/4 -> boarding; undepart leaves status boarding with 3 seats, no epoch bump.
    fixed_clock.advance(2500)
    body = _depart(app_client, [c4])
    assert body["status"] == "boarding"
    assert _epochs(body) == [1, 1, 1, 1, 1]
    fixed_clock.advance(2500)
    body = _post(app_client, c4, "/api/period/undepart")
    assert body["status"] == "boarding"
    assert _epochs(body) == [1, 1, 1, 1, 1]
    assert [x["player_id"] for x in body["period"]["captains"]] == [c1, c2, c3]
    assert body["action_counts"]["depart"] == 3
    # C4 re-departs -> 4 seats again, still no epoch bump.
    body = _post(app_client, c4, "/api/period/depart")
    assert body["status"] == "boarding"
    assert _epochs(body) == [1, 1, 1, 1, 1]
    assert len(body["period"]["captains"]) == 4

    # Candidate S5 present, then C4 undeparts -> S5 fills; S5 undeparts -> back to 3.
    fixed_clock.advance(2500)
    _post(app_client, s5, "/api/period/depart")
    body = _post(app_client, c4, "/api/period/undepart")
    assert body["status"] == "boarding"
    assert [x["player_id"] for x in body["period"]["captains"]] == [c1, s5, c2, c3]
    body = _post(app_client, s5, "/api/period/undepart")
    assert body["status"] == "boarding"
    assert [x["player_id"] for x in body["period"]["captains"]] == [c1, c2, c3]
    assert _epochs(body) == [1, 1, 1, 1, 1]
    # C4 returns -> 4 formal seats.
    body = _post(app_client, c4, "/api/period/depart")
    assert [x["player_id"] for x in body["period"]["captains"]] == [c1, c2, c3, c4]


# ---------------------------------------------------------------------------
# FR-4.7 / TC-26: start-draft 4/4 -> drafting + teams + draft_state
# ---------------------------------------------------------------------------


def test_start_draft_4_of_4_creates_teams_and_freezes_period(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    pokes = setup["pokemon"]
    period_id = setup["period_id"]
    _close_with_16(app_client, setup)

    for cid in (c1, c2, c3):
        body = _post(app_client, cid, "/api/period/start-draft")
        assert body["status"] == "closed"
        assert body["period"]["actions"]["start_draft"]["completed"] is False
    assert body["action_counts"]["start_draft"] == 3
    assert body["period"]["actions"]["start_draft"]["required"] == 4
    assert _scalar("SELECT COUNT(*) FROM period_teams WHERE period_id = :p", {"p": period_id}) == 0
    assert _scalar("SELECT COUNT(*) FROM draft_state WHERE period_id = :p", {"p": period_id}) == 0
    repeated = _post(app_client, c3, "/api/period/start-draft")
    assert repeated["changed"] is False
    assert repeated["action_counts"]["start_draft"] == 3
    assert _post(app_client, pokes[0], "/api/period/start-draft", expect=403)["code"] == "forbidden"

    body = _post(app_client, c4, "/api/period/start-draft")
    assert body["status"] == "drafting"
    p = body["period"]
    assert _epochs(body) == [3, 3, 3, 3, 3]
    assert p["draft_started_at"] is not None
    assert p["actions"]["start_draft"]["completed"] is True
    assert p["actions"]["start_draft"]["count"] == 4
    assert body["action_counts"]["start_draft"] == 4
    assert body["last_action"]["action"] == "start_draft"

    teams = _rows(
        "SELECT seed_no, captain_id, team_sp FROM period_teams "
        " WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    caps = _rows(
        "SELECT player_id, seed_no FROM period_captains "
        " WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    assert teams == [
        {"seed_no": c["seed_no"], "captain_id": c["player_id"], "team_sp": None}
        for c in caps
    ]
    assert [t["seed_no"] for t in teams] == [1, 2, 3, 4]

    ds = _rows("SELECT * FROM draft_state WHERE period_id = :p", {"p": period_id})[0]
    assert ds["status"] == "running"
    assert json.loads(ds["pick_order"]) == SNAKE
    assert ds["current_pick_no"] == 1
    assert ds["turn_started_at_ms"] == FIXED_NOW_MS
    assert ds["turn_void_at_ms"] == FIXED_NOW_MS + 60_000 + 1_500
    assert ds["version"] == 0

    # drafting and later freeze every write action.
    fixed_clock.advance(2500)
    _post(app_client, c1, "/api/period/undepart", expect=409)
    _post(app_client, c2, "/api/period/close", expect=409)
    _post(app_client, c3, "/api/period/reopen", expect=409)
    _post(app_client, c4, "/api/period/clear", expect=409)
    _post(app_client, c1, "/api/period/start-draft", expect=409)
    fixed_clock.advance(2500)
    _post(app_client, c2, "/api/period/depart", expect=409)
    _post(app_client, c3, "/api/period/undepart", expect=409)
    _post(app_client, pokes[16], "/api/period/board", expect=409)
    _post(app_client, pokes[16], "/api/period/leave", expect=409)
    # GET reports drafting state unchanged.
    _logout(app_client)
    state = _get_state(app_client)
    assert state["status"] == "drafting"
    assert _epochs(state) == [3, 3, 3, 3, 3]
    assert len(state["period"]["roster"]) == 20


# ---------------------------------------------------------------------------
# Permissions / same-origin / rate limit / terminal guards
# ---------------------------------------------------------------------------


def test_permissions_seated_only_and_same_origin(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5, s6 = setup["subs"]
    pokes = setup["pokemon"]
    _start_boarding(app_client, setup)
    _board(app_client, pokes[:16])
    # Make S5 acting by swapping out C4, then lock in a close snapshot state.
    _post(app_client, c4, "/api/period/undepart")
    _post(app_client, s5, "/api/period/depart")
    body = _get_state(app_client)
    assert [x["player_id"] for x in body["period"]["captains"]] == [c1, s5, c2, c3]

    # Absent formal C4 and unseated candidate S6 are NOT in任 -> 403.
    for cid, path in ((c4, "/api/period/close"), (c4, "/api/period/clear"),
                      (s6, "/api/period/close"), (s6, "/api/period/clear")):
        resp_body = _post(app_client, cid, path, expect=403)
        assert resp_body["code"] == "forbidden"
    # Regular player -> 403 for every captain action.
    for path in (
        "/api/period/depart",
        "/api/period/undepart",
        "/api/period/close",
        "/api/period/reopen",
        "/api/period/clear",
        "/api/period/start-draft",
    ):
        fixed_clock.advance(2100)
        assert _post(app_client, pokes[16], path, expect=403)["code"] == "forbidden"

    # Same-origin guard rejects cross-site writes (even with a valid session).
    _login(app_client, s5)
    resp = app_client.post(
        "/api/period/close", headers={"Origin": "https://evil.example"}
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "forbidden"
    # Sec-Fetch-Site cross-site also rejected.
    resp = app_client.post(
        "/api/period/close", headers={"Sec-Fetch-Site": "cross-site"}
    )
    assert resp.status_code == 403
    # Same-origin Origin header is accepted.
    resp = app_client.post(
        "/api/period/close",
        headers={"Origin": "http://localhost", "Host": "localhost"},
    )
    assert resp.status_code == 200

    # Close and enter closed; then non-seated/non-captain reopen/start-draft 403.
    fixed_clock.advance(2500)
    _close(app_client, [c1, s5, c2, c3])
    for cid in (c4, s6, pokes[16]):
        for path in ("/api/period/reopen", "/api/period/start-draft"):
            assert _post(app_client, cid, path, expect=403)["code"] == "forbidden"


def test_write_rate_limit_5_per_2s_per_player(app_client, fixed_clock, db_path):
    setup = _seed_setup()
    pid = setup["pokemon"][0]
    _start_boarding(app_client, setup)
    _login(app_client, pid)

    # 5 writes within 2 seconds are accepted (alternating board/leave).
    for index in range(5):
        path = "/api/period/board" if index % 2 == 0 else "/api/period/leave"
        resp = app_client.post(path)
        assert resp.status_code == 200, resp.text
    blocked = app_client.post("/api/period/board")
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "rate_limited"

    # GET polling is never rate limited.
    for _ in range(10):
        assert app_client.get("/api/period").status_code == 200

    # Other players have independent budgets.
    other = setup["pokemon"][1]
    _login(app_client, other)
    assert app_client.post("/api/period/board").status_code == 200

    # Once the 2s window passes the same player can write again.
    fixed_clock.advance(2100)
    _login(app_client, pid)
    assert app_client.post("/api/period/leave").status_code == 200


def test_terminal_season_and_settled_period_guards(app_client, fixed_clock, db_path):
    setup = _seed_setup()
    c1 = setup["captains"][0]
    pid = setup["pokemon"][0]
    _start_boarding(app_client, setup)

    # settled period -> 409 already_settled
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE periods SET status = 'settled' WHERE id = :p"),
            {"p": setup["period_id"]},
        )
    body = _post(app_client, pid, "/api/period/board", expect=409)
    assert body["code"] == "already_settled"
    body = _post(app_client, c1, "/api/period/depart", expect=409)
    assert body["code"] == "already_settled"

    # ended_early season -> 409 state_conflict on every write action type
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE periods SET status = 'boarding' WHERE id = :p"),
            {"p": setup["period_id"]},
        )
        conn.execute(
            text("UPDATE seasons SET status = 'ended_early' WHERE id = :s"),
            {"s": setup["season_id"]},
        )
    for who, path in (
        (pid, "/api/period/board"),
        (pid, "/api/period/leave"),
        (c1, "/api/period/depart"),
        (c1, "/api/period/undepart"),
        (c1, "/api/period/close"),
        (c1, "/api/period/reopen"),
        (c1, "/api/period/clear"),
        (c1, "/api/period/start-draft"),
    ):
        fixed_clock.advance(2100)
        body = _post(app_client, who, path, expect=409)
        assert body["code"] == "state_conflict"


# ---------------------------------------------------------------------------
# GET payload: my_actions / my_role / privacy
# ---------------------------------------------------------------------------


def test_get_payload_my_actions_my_role_and_no_private_fields(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    pokes = setup["pokemon"]
    period_id = setup["period_id"]

    # Plant unique sentinels in private columns of a boarding player & captain.
    sentinel_steam = "99887766554433"
    sentinel_wechat = "私密微信昵称测试"
    sentinel_pw = "scrypt$sentinel$hashvalue"
    sentinel_ip = "ip-hash-sentinel"
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE players SET steam_friend_code = :steam, wechat_nick = :wechat, "
                "       password_hash = :pw, signup_ip_hash = :ip "
                " WHERE id IN (:a, :b)"
            ),
            {
                "steam": sentinel_steam,
                "wechat": sentinel_wechat,
                "pw": sentinel_pw,
                "ip": sentinel_ip,
                "a": c1,
                "b": pokes[0],
            },
        )

    _start_boarding(app_client, setup)
    _board(app_client, pokes[:16])

    # Guest payload: public only, my null.
    _logout(app_client)
    resp = app_client.get("/api/period")
    assert resp.status_code == 200
    raw = resp.text
    for secret in (sentinel_steam, sentinel_wechat, sentinel_pw, sentinel_ip):
        assert secret not in raw
    for key in (
        "steam_friend_code",
        "wechat_nick",
        "password_hash",
        "signup_ip_hash",
        "token_hash",
    ):
        assert key not in raw
    guest = resp.json()
    assert guest["my"] is None and guest["my_role"] is None
    assert guest["my_actions"] == {key: False for key in ACTION_KEYS}

    # Captain who already departed: depart shows true; after close click, close is true.
    _login(app_client, c1)
    mine = _get_state(app_client)
    assert mine["my_role"] == "captain"
    assert mine["my"]["is_formal_captain"] is True
    assert mine["my"]["is_seated_captain"] is True
    assert mine["my"]["period_role"] == "captain"
    assert mine["my_actions"]["depart"] is True
    assert mine["my_actions"]["close"] is False
    _post(app_client, c1, "/api/period/close")
    mine = _get_state(app_client)
    assert mine["my_actions"]["close"] is True
    assert mine["my_actions"]["depart"] is True
    assert mine["action_counts"]["close"] == 1

    # Candidate substitute: role substitute, seated only when acting.
    _login(app_client, s5)
    sub_state = _get_state(app_client)
    assert sub_state["my_role"] == "substitute"
    assert sub_state["my"]["is_substitute"] is True
    assert sub_state["my"]["seated"] is False
    assert sub_state["my"]["period_role"] == "substitute"

    # Regular pokemon on the bus.
    _login(app_client, pokes[0])
    pokemon_state = _get_state(app_client)
    assert pokemon_state["my_role"] == "player"
    assert pokemon_state["my"]["on_board"] is True
    assert pokemon_state["my"]["board_seq"] == 1
    assert pokemon_state["my"]["can_leave"] is True
    assert pokemon_state["my"]["can_click_actions"] is False
    assert pokemon_state["my_actions"] == {key: False for key in ACTION_KEYS}
    raw_poke = app_client.get("/api/period").text
    assert sentinel_steam not in raw_poke and sentinel_wechat not in raw_poke


# ---------------------------------------------------------------------------
# Full epoch progression & last_action/action_counts bookkeeping
# ---------------------------------------------------------------------------


def test_full_epoch_progression_and_action_counts(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    capts = setup["captains"]
    pokes = setup["pokemon"]
    period_id = setup["period_id"]

    # depart -> boarding (epoch 1)
    body = _depart(app_client, capts)
    assert body["status"] == "boarding"
    assert _epochs(body) == [1, 1, 1, 1, 1]
    assert body["last_action"]["action"] == "depart"

    _board(app_client, pokes[:16])
    fixed_clock.advance(2500)
    # close -> closed (epoch 2)
    body = _close(app_client, capts)
    assert body["status"] == "closed"
    assert _epochs(body) == [2, 2, 2, 2, 2]
    assert body["last_action"]["action"] == "close"
    assert body["action_counts"] == {
        "depart": 4,
        "close": 4,
        "reopen": 0,
        "clear": 0,
        "start_draft": 0,
    }

    fixed_clock.advance(2500)
    # reopen -> boarding (epoch 3)
    for cid in capts[:3]:
        body = _post(app_client, cid, "/api/period/reopen")
    assert body["status"] == "boarding"
    assert _epochs(body) == [3, 3, 3, 3, 3]
    assert body["last_action"]["action"] == "reopen"
    assert body["action_counts"]["close"] == 0
    assert body["action_counts"]["reopen"] == 3
    assert body["action_counts"]["depart"] == 4  # presence still "来"

    fixed_clock.advance(2500)
    body = _close(app_client, capts)
    assert body["status"] == "closed"
    assert _epochs(body) == [4, 4, 4, 4, 4]
    assert body["last_action"]["action"] == "close"

    fixed_clock.advance(2500)
    body = _post(app_client, capts[0], "/api/period/clear")
    assert body["status"] == "closed"
    assert body["action_counts"]["clear"] == 1
    fixed_clock.advance(2500)
    body = _post(app_client, capts[1], "/api/period/clear")
    assert body["status"] == "idle"
    assert _epochs(body) == [5, 5, 5, 5, 5]
    assert body["last_action"]["action"] == "clear"
    assert body["action_counts"] == {
        "depart": 0,
        "close": 0,
        "reopen": 0,
        "clear": 2,
        "start_draft": 0,
    }

    fixed_clock.advance(2500)
    body = _depart(app_client, capts)
    assert body["status"] == "boarding"
    assert _epochs(body) == [6, 6, 6, 6, 6]
    _board(app_client, pokes[:16])
    fixed_clock.advance(2500)
    body = _close(app_client, capts)
    assert _epochs(body) == [7, 7, 7, 7, 7]
    fixed_clock.advance(2500)
    for cid in capts:
        body = _post(app_client, cid, "/api/period/start-draft")
    assert body["status"] == "drafting"
    assert _epochs(body) == [8, 8, 8, 8, 8]
    assert body["last_action"]["action"] == "start_draft"
    assert body["action_counts"]["start_draft"] == 4

    # period_actions accumulated for every transition and was never deleted.
    rows = _rows(
        "SELECT action, epoch, captain_id FROM period_actions "
        " WHERE period_id = :p ORDER BY id",
        {"p": period_id},
    )
    by_action: dict[str, set[int]] = {}
    for row in rows:
        by_action.setdefault(row["action"], set()).add(row["epoch"])
    assert by_action["depart"] == {0, 5}
    assert by_action["close"] == {1, 3, 6}
    assert by_action["reopen"] == {2}
    assert by_action["clear"] == {4}
    assert by_action["start_draft"] == {7}


# ---------------------------------------------------------------------------
# Concurrency / idempotency
# ---------------------------------------------------------------------------


def _direct_action(fn, player_id: int) -> dict[str, Any] | str:
    try:
        with db.write_connect() as conn:
            return fn(conn, player_id, FIXED_NOW_MS)
    except HTTPException as exc:
        return f"http-{exc.status_code}"


def test_concurrent_depart_and_close_are_idempotent(app_client, fixed_clock, fixed_rng, db_path):
    setup = _seed_setup()
    capts = setup["captains"]
    pokes = setup["pokemon"]
    period_id = setup["period_id"]

    # 4 captains click depart concurrently.
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(lambda cid: _direct_action(period_service.depart, cid), capts)
        )
    assert all(isinstance(r, dict) for r in results), results
    state = _get_state(app_client)
    assert state["status"] == "boarding"
    assert _epochs(state) == [1, 1, 1, 1, 1]  # transition happened exactly once
    assert (
        _scalar(
            "SELECT COUNT(*) FROM period_actions "
            " WHERE period_id = :p AND action = 'depart' AND epoch = 0",
            {"p": period_id},
        )
        == 4
    )

    # Board 16, then 4 captains click close concurrently.
    _board(app_client, pokes[:16])
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(
            pool.map(lambda cid: _direct_action(period_service.close_period, cid), capts)
        )
    # Every call either succeeded or observed the state conflict; state is closed once.
    assert all(isinstance(r, dict) for r in results), results
    state = _get_state(app_client)
    assert state["status"] == "closed"
    assert _epochs(state) == [2, 2, 2, 2, 2]
    assert len(state["period"]["roster"]) == 20
    assert (
        _scalar(
            "SELECT COUNT(*) FROM period_actions "
            " WHERE period_id = :p AND action = 'close' AND epoch = 1",
            {"p": period_id},
        )
        == 4
    )


# ---------------------------------------------------------------------------
# Astra P2-A review regressions
# ---------------------------------------------------------------------------


def test_start_draft_blocks_when_effective_seats_differ_from_snapshot(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    pokes = setup["pokemon"]
    period_id = setup["period_id"]

    # Path 1: A starts drafting, then cancels; BCD cannot finish start-draft.
    _close_with_16(app_client, setup)
    _post(app_client, c1, "/api/period/start-draft")
    _post(app_client, c1, "/api/period/undepart")
    for cid in (c2, c3, c4):
        blocked = _post(app_client, cid, "/api/period/start-draft", expect=409)
        assert blocked["code"] == "state_conflict"
        assert "重新开门" in blocked["detail"]
    state = _get_state(app_client)
    assert state["action_counts"]["start_draft"] == 1
    assert state["period"]["actions"]["start_draft"]["clicked_player_ids"] == [c1]
    assert _scalar("SELECT COUNT(*) FROM period_teams WHERE period_id = :p", {"p": period_id}) == 0
    assert _scalar("SELECT COUNT(*) FROM draft_state WHERE period_id = :p", {"p": period_id}) == 0
    assert _scalar("SELECT status FROM periods WHERE id = :p", {"p": period_id}) == "closed"
    # Reopen still works from the preserved snapshot.
    _post(app_client, c2, "/api/period/reopen")
    _post(app_client, c3, "/api/period/reopen")
    body = _post(app_client, c4, "/api/period/reopen")
    assert body["status"] == "boarding"


def test_start_draft_blocks_formal_return_after_acting_close(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    pokes = setup["pokemon"]
    period_id = setup["period_id"]

    # ABC + substitute 5 close; formal D then returns during closed.
    _depart(app_client, [c1, c2, c3, s5])
    _board(app_client, pokes[:16])
    _close(app_client, [c1, c2, c3, s5])
    _post(app_client, c4, "/api/period/depart")
    old_roster = _rows(
        "SELECT player_id, role, slot_no, mmr, sp FROM period_roster "
        " WHERE period_id = :p ORDER BY role, slot_no",
        {"p": period_id},
    )
    for cid in (c1, c2, c3, s5):
        _post(app_client, cid, "/api/period/start-draft", expect=409)
    assert _scalar("SELECT COUNT(*) FROM period_teams WHERE period_id = :p", {"p": period_id}) == 0
    assert _rows(
        "SELECT player_id, role, slot_no, mmr, sp FROM period_roster "
        " WHERE period_id = :p ORDER BY role, slot_no",
        {"p": period_id},
    ) == old_roster


def test_start_draft_allows_extra_substitute_when_four_seats_unchanged(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    pokes = setup["pokemon"]
    _close_with_16(app_client, setup)
    # Extra substitute reports present while the four formal seats stay intact.
    _post(app_client, s5, "/api/period/depart")
    for cid in (c1, c2, c3):
        _post(app_client, cid, "/api/period/start-draft")
    body = _post(app_client, c4, "/api/period/start-draft")
    assert body["status"] == "drafting"


def test_queued_player_can_leave_and_cannot_board_again(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    pokes = setup["pokemon"]
    _start_boarding(app_client, setup)
    _board(app_client, pokes[:17])
    queued = pokes[16]
    _login(app_client, queued)
    state = _get_state(app_client)
    my = state["my"]
    assert my["queued"] is True and my["on_board"] is False
    assert my["can_board"] is False
    assert my["can_leave"] is True
    left = app_client.post("/api/period/leave")
    assert left.status_code == 200, left.text
    assert left.json()["my"]["queued"] is False
    assert left.json()["my"]["can_board"] is True
    # Re-board goes to the tail with a fresh seq.
    back = app_client.post("/api/period/board")
    assert back.status_code == 200, back.text
    assert back.json()["my"]["queued"] is True
    assert back.json()["my"]["can_leave"] is True
    assert back.json()["period"]["boarding"]["queue"][-1]["player_id"] == queued


def test_closed_get_uses_frozen_roster_after_anonymize(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    pokes = setup["pokemon"]
    period_id = setup["period_id"]
    _start_boarding(app_client, setup)
    _board(app_client, pokes[:20])
    _close(app_client, setup["captains"])
    gone = pokes[0]
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE players SET status = 'withdrawn', anonymized_at = :now, "
                "       nickname = :new, mmr = 9999 WHERE id = :pid"
            ),
            {"now": _iso(FIXED_NOW_MS), "new": f"已删除-{gone}", "pid": gone},
        )
        conn.execute(
            text("DELETE FROM boardings WHERE player_id = :pid"), {"pid": gone}
        )
    _logout(app_client)
    state = _get_state(app_client)
    boarding = state["period"]["boarding"]
    roster_pk = [
        r for r in state["period"]["roster"] if r["role"] == "pokemon"
    ]
    assert len(boarding["on_board"]) == 16
    assert [x["player_id"] for x in boarding["on_board"]] == [
        r["player_id"] for r in roster_pk
    ]
    assert boarding["on_board"][0]["nickname"] == f"已删除-{gone}"
    assert boarding["on_board"][0]["mmr"] == roster_pk[0]["mmr"] == 4000
    assert boarding["on_board"][0]["sp"] == roster_pk[0]["sp"]
    assert [x["player_id"] for x in boarding["queue"]] == pokes[16:]
    # A logged-in roster pokemon still sees itself on_board, not shifted out.
    _login(app_client, pokes[1])
    mine = _get_state(app_client)["my"]
    assert mine["on_board"] is True and mine["queued"] is False
    assert mine["board_seq"] == 2
    # Queued player stays queued during closed.
    _login(app_client, pokes[16])
    q_my = _get_state(app_client)["my"]
    assert q_my["queued"] is True and q_my["can_leave"] is False


def test_close_completed_action_reports_only_valid_clickers(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    pokes = setup["pokemon"]
    _depart(app_client, [c1, c2, c3, s5])
    _board(app_client, pokes[:16])
    _close(app_client, [c1, c2, c3, s5])
    # D returns, reopen, seats become A B C D, close again.
    _post(app_client, c4, "/api/period/depart")
    _post(app_client, c1, "/api/period/reopen")
    _post(app_client, c2, "/api/period/reopen")
    _post(app_client, c3, "/api/period/reopen")
    body = _close(app_client, [c1, c2, c3, c4])
    assert body["status"] == "closed"
    assert body["action_counts"]["close"] == 4
    assert body["last_action"]["action"] == "close"
    assert body["last_action"]["count"] == 4
    assert sorted(body["last_action"]["captain_ids"]) == sorted([c1, c2, c3, c4])
    close_action = body["period"]["actions"]["close"]
    assert close_action["count"] == 4
    assert sorted(close_action["clicked_player_ids"]) == sorted([c1, c2, c3, c4])
    clicked = {c["player_id"]: c["clicked"] for c in close_action["captains"]}
    assert set(clicked) == {c1, c2, c3, c4}
    assert all(clicked.values())
    assert s5 not in close_action["clicked_player_ids"]
    _login(app_client, s5)
    assert _get_state(app_client)["my_actions"]["close"] is False


def test_depart_last_action_excludes_cancelled_substitute_click(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    _post(app_client, s5, "/api/period/depart")
    _post(app_client, s5, "/api/period/undepart")
    body = _depart(app_client, [c1, c2, c3, c4])
    assert body["status"] == "boarding"
    assert body["action_counts"]["depart"] == 4
    last = body["last_action"]
    assert last["action"] == "depart"
    assert last["count"] == 4
    assert last["captain_id"] == c4
    assert sorted(last["captain_ids"]) == sorted([c1, c2, c3, c4])
    assert s5 not in last["captain_ids"]


def test_depart_last_action_uses_triggering_reclick_time_and_actor(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    _post(app_client, c1, "/api/period/depart")
    _post(app_client, c1, "/api/period/undepart")
    for cid in (c2, c3, c4):
        _post(app_client, cid, "/api/period/depart")
    fixed_clock.advance(3000)
    expected_at = _iso(FIXED_NOW_MS + 3000)
    body = _post(app_client, c1, "/api/period/depart")
    assert body["status"] == "boarding"
    assert body["action_counts"]["depart"] == 4
    last = body["last_action"]
    assert last["count"] == 4
    assert last["captain_id"] == c1
    assert last["at"] == expected_at
    assert sorted(last["captain_ids"]) == sorted([c1, c2, c3, c4])


def test_depart_last_action_does_not_drift_after_many_boarding_clicks(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_setup()
    c1, c2, c3, c4 = setup["captains"]
    s5 = setup["subs"][0]
    _post(app_client, s5, "/api/period/depart")
    _post(app_client, s5, "/api/period/undepart")
    _depart(app_client, [c1, c2, c3, c4])
    for _ in range(6):
        fixed_clock.advance(2500)
        for cid in (c1, c2, c3, c4):
            body = _post(app_client, cid, "/api/period/depart")
            assert body["changed"] is False
            assert body["action_counts"]["depart"] == 4
            assert body["last_action"]["count"] == 4
            assert s5 not in body["last_action"]["captain_ids"]
