"""P2-B draft state machine + P2-C draft-title pre-settlement tests.

Covers TC-12–19, TC-22, TC-26, TC-27 backend logic plus the GET fast path,
permissions/rate limit/validation, freeze behavior, hints, privacy and the
six draft-title ledger rules.

All data is synthetic (话事人01…/宝可梦01…); every test uses the isolated temp
SQLite DB, frozen clock and fixed RNG from ``tests/conftest.py``.
"""
from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app import clock, db, session
from app.services import draft as draft_service
from app.services import scoring

FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z (matches conftest)
TURN_MS = 60_000
GRACE_MS = 1_500
VOID_AFTER_MS = TURN_MS + GRACE_MS
SNAKE = [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]


# ---------------------------------------------------------------------------
# DB / HTTP helpers
# ---------------------------------------------------------------------------


def _iso(ms: int) -> str:
    return draft_service._iso_from_ms(ms)


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _add_player(
    nickname: str,
    *,
    mmr: int = 5000,
    willing_captain: int = 0,
    status: str = "registered",
    positions: str = "1,2,3",
    intro: str = "",
    steam: str | None = None,
    wechat: str | None = None,
    password_hash: str = "scrypt$aa$bb",
    signup_ip_hash: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO players "
                    "  (nickname, password_hash, mmr, steam_friend_code, wechat_nick, "
                    "   positions, intro, willing_captain, status, signup_ip_hash, "
                    "   created_at, updated_at) "
                    "VALUES (:nickname, :password_hash, :mmr, :steam, :wechat, "
                    "        :positions, :intro, :willing, :status, :ip, "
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
                    "ip": signup_ip_hash,
                    "created_at": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def _create_season(status: str = "ongoing", name: str = "S1") -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons (name, status, periods_total, created_at) "
                    "VALUES (:name, :status, 4, :created_at) RETURNING id"
                ),
                {"name": name, "status": status, "created_at": _iso(FIXED_NOW_MS)},
            ).scalar_one()
        )


def _insert_pick_row(
    *,
    period_id: int,
    pick_no: int,
    team_id: int,
    captain_id: int,
    player_id: int,
    sp: int,
    actor_id: int | None = None,
    selection_mode: str = "manual",
    started_at_ms: int = FIXED_NOW_MS,
    ended_at_ms: int = FIXED_NOW_MS,
) -> None:
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO draft_picks "
                "  (period_id, pick_no, round_no, team_id, captain_id, actor_id, "
                "   player_id, selection_mode, sp, started_at_ms, ended_at_ms) "
                "VALUES (:pid, :pick_no, :round_no, :team_id, :captain_id, "
                "        :actor_id, :player_id, :mode, :sp, :started, :ended)"
            ),
            {
                "pid": period_id,
                "pick_no": pick_no,
                "round_no": scoring.round_no(pick_no),
                "team_id": team_id,
                "captain_id": captain_id,
                "actor_id": actor_id,
                "player_id": player_id,
                "mode": selection_mode,
                "sp": sp,
                "started": started_at_ms,
                "ended": ended_at_ms,
            },
        )


def _seed_draft(
    *,
    season_status: str = "ongoing",
    period_status: str = "drafting",
    captain_sp: tuple[int, ...] = (30, 32, 34, 36),
    pokemon_sp: list[int] | None = None,
    pokemon_names: list[str] | None = None,
    extra_players: int = 0,
    with_draft_state: bool = True,
    draft_status: str = "running",
    pick_order: list[int] | None = None,
    current_pick_no: int = 1,
    start_ms: int = FIXED_NOW_MS,
    void_at_ms: int | None = None,
    version: int = 0,
    period_no: int = 1,
) -> dict[str, Any]:
    """Seed a period already frozen in ``drafting`` with teams and draft_state."""
    assert len(captain_sp) == 4
    if pokemon_sp is None:
        pokemon_sp = [50] * 16
    assert len(pokemon_sp) == 16
    if pokemon_names is None:
        pokemon_names = [f"宝可梦{i + 1:02d}" for i in range(16)]

    season_id = _create_season(status=season_status)
    captains = [
        _add_player(
            f"话事人{i + 1:02d}",
            mmr=int(captain_sp[i]) * 100,
            willing_captain=1,
            intro=f"话事人介绍{i + 1}",
        )
        for i in range(4)
    ]
    pokemon = [
        _add_player(
            pokemon_names[i],
            mmr=int(pokemon_sp[i]) * 100,
            positions="1,2,3,4,5",
            intro=f"宝可梦介绍{i + 1}",
        )
        for i in range(16)
    ]
    extras = [
        _add_player(f"路人{i + 1:02d}", mmr=4500, intro="池外玩家")
        for i in range(extra_players)
    ]

    with db.write_connect() as conn:
        for idx, cid in enumerate(captains, start=1):
            conn.execute(
                text(
                    "INSERT INTO season_captains "
                    "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
                    "VALUES (:sid, :pid, :seed, 'main', 'active', :at)"
                ),
                {"sid": season_id, "pid": cid, "seed": idx, "at": _iso(FIXED_NOW_MS)},
            )
        period_id = int(
            conn.execute(
                text(
                    "INSERT INTO periods "
                    "  (season_id, period_no, status, draft_started_at, created_at) "
                    "VALUES (:sid, :no, :status, :started_at, :created_at) "
                    "RETURNING id"
                ),
                {
                    "sid": season_id,
                    "no": period_no,
                    "status": period_status,
                    "started_at": (
                        _iso(start_ms) if period_status in ("drafting", "drafted") else None
                    ),
                    "created_at": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )
        for idx, cid in enumerate(captains, start=1):
            conn.execute(
                text(
                    "INSERT INTO period_captains "
                    "  (period_id, player_id, seed_no, source, replaced_player_id, created_at) "
                    "VALUES (:pid, :cid, :seed, 'captain', NULL, :at)"
                ),
                {"pid": period_id, "cid": cid, "seed": idx, "at": _iso(FIXED_NOW_MS)},
            )
            conn.execute(
                text(
                    "INSERT INTO period_roster "
                    "  (period_id, player_id, role, slot_no, mmr, sp) "
                    "VALUES (:pid, :cid, 'captain', :seed, :mmr, :sp)"
                ),
                {
                    "pid": period_id,
                    "cid": cid,
                    "seed": idx,
                    "mmr": int(captain_sp[idx - 1]) * 100,
                    "sp": int(captain_sp[idx - 1]),
                },
            )
        for idx, pid in enumerate(pokemon, start=1):
            conn.execute(
                text(
                    "INSERT INTO period_roster "
                    "  (period_id, player_id, role, slot_no, mmr, sp) "
                    "VALUES (:pid, :pid_player, 'pokemon', :slot, :mmr, :sp)"
                ),
                {
                    "pid": period_id,
                    "pid_player": pid,
                    "slot": idx,
                    "mmr": int(pokemon_sp[idx - 1]) * 100,
                    "sp": int(pokemon_sp[idx - 1]),
                },
            )
        teams: dict[int, int] = {}
        for idx, cid in enumerate(captains, start=1):
            teams[idx] = int(
                conn.execute(
                    text(
                        "INSERT INTO period_teams (period_id, seed_no, captain_id, team_sp) "
                        "VALUES (:pid, :seed, :cid, NULL) RETURNING id"
                    ),
                    {"pid": period_id, "seed": idx, "cid": cid},
                ).scalar_one()
            )
        if with_draft_state:
            conn.execute(
                text(
                    "INSERT INTO draft_state "
                    "  (period_id, status, pick_order, current_pick_no, "
                    "   turn_started_at_ms, turn_void_at_ms, version, updated_at) "
                    "VALUES (:pid, :status, :order, :pick_no, :started, :void_at, :version, :updated_at)"
                ),
                {
                    "pid": period_id,
                    "status": draft_status,
                    "order": json.dumps(pick_order if pick_order is not None else SNAKE),
                    "pick_no": current_pick_no,
                    "started": start_ms,
                    "void_at": (
                        void_at_ms if void_at_ms is not None else start_ms + VOID_AFTER_MS
                    ),
                    "version": version,
                    "updated_at": _iso(start_ms),
                },
            )

    return {
        "season_id": season_id,
        "period_id": period_id,
        "captains": captains,
        "pokemon": pokemon,
        "extras": extras,
        "teams": teams,
        "captain_sp": list(captain_sp),
        "pokemon_sp": list(pokemon_sp),
        "start_ms": start_ms,
    }


def _add_relation(
    season_id: int, a: int, b: int, kind: str, origin: str | None = None
) -> None:
    lo, hi = (a, b) if a < b else (b, a)
    if kind == "bond":
        default_origin, a_fill, b_fill = "mutual_ally", "ally", "ally"
    else:
        default_origin, a_fill, b_fill = "mutual_rival", "rival", "rival"
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO season_relations "
                "  (season_id, player_a, player_b, kind, origin, a_fill, b_fill, resolved_at) "
                "VALUES (:sid, :a, :b, :kind, :origin, :af, :bf, :at)"
            ),
            {
                "sid": season_id,
                "a": lo,
                "b": hi,
                "kind": kind,
                "origin": origin or default_origin,
                "af": a_fill,
                "bf": b_fill,
                "at": _iso(FIXED_NOW_MS),
            },
        )


def _issue_token(player_id: int) -> str:
    with db.write_connect() as conn:
        return session.issue_player_session(conn, player_id, now_ms=clock.now_ms())


def _login(client, player_id: int) -> str:
    token = _issue_token(player_id)
    client.cookies.clear()
    client.cookies.set(session.PLAYER_SESSION_COOKIE, token, path="/")
    return token


def _logout(client) -> None:
    client.cookies.clear()


def _post(client, player_id: int, path: str, *, json_body: Any = None, expect: int = 200,
          headers: dict[str, str] | None = None) -> dict[str, Any]:
    _login(client, player_id)
    if json_body is None:
        resp = client.post(path, headers=headers or {})
    else:
        resp = client.post(path, json=json_body, headers=headers or {})
    assert resp.status_code == expect, f"{path}: {resp.status_code} {resp.text}"
    return resp.json()


def _get_draft(client) -> dict[str, Any]:
    resp = client.get("/api/draft")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _pick(
    client,
    actor_id: int,
    pick_no: int,
    player_id: int,
    version: int,
    *,
    expect: int = 200,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    body = {"pick_no": pick_no, "player_id": player_id, "version": version}
    return _post(
        client,
        actor_id,
        "/api/draft/pick",
        json_body=body,
        expect=expect,
        headers=headers,
    )


def _state_row(period_id: int) -> dict[str, Any]:
    return _rows("SELECT * FROM draft_state WHERE period_id = :p", {"p": period_id})[0]


def _pick_rows(period_id: int) -> list[dict[str, Any]]:
    return _rows(
        "SELECT * FROM draft_picks WHERE period_id = :p ORDER BY pick_no",
        {"p": period_id},
    )


def _event_rows(period_id: int) -> list[dict[str, Any]]:
    return _rows(
        "SELECT * FROM draft_events WHERE period_id = :p ORDER BY seq",
        {"p": period_id},
    )


def _ledger_rows(period_id: int) -> list[dict[str, Any]]:
    return _rows(
        "SELECT * FROM points_ledger WHERE period_id = :p ORDER BY id",
        {"p": period_id},
    )


def _direct_pick(actor_id: int, payload: dict[str, Any], now_ms: int = FIXED_NOW_MS) -> Any:
    try:
        with db.write_connect() as conn:
            return draft_service.pick(conn, actor_id, payload, now_ms=now_ms)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, dict) else {}
        return {"http": exc.status_code, "code": detail.get("code")}


# ---------------------------------------------------------------------------
# Empty / idle state
# ---------------------------------------------------------------------------


def test_get_draft_idle_empty_state(app_client, fixed_clock, db_path):
    body = _get_draft(app_client)
    assert body["status"] == "idle"
    assert body["pick_no"] is None
    assert body["round_no"] is None
    assert body["current_captain_id"] is None
    assert body["teams"] == []
    assert body["pool"] == []
    assert body["can_pick"] is False
    assert body["my_team_seed"] is None
    assert body["server_now_ms"] == FIXED_NOW_MS
    assert body["grace_ms"] == GRACE_MS
    assert body["version"] is None
    assert body["turn_started_at_ms"] is None
    assert body["turn_void_at_ms"] is None

    # Season + period exist but start-draft has not run -> still idle empty state.
    setup = _seed_draft(with_draft_state=False, period_status="boarding")
    _login(app_client, setup["captains"][0])
    body = _get_draft(app_client)
    assert body["status"] == "idle"
    assert body["pick_no"] is None
    assert body["teams"] == []
    assert body["pool"] == []
    assert body["can_pick"] is False
    assert body["my_team_seed"] is None
    assert body["period_id"] == setup["period_id"]


# ---------------------------------------------------------------------------
# P2-A -> P2-B handoff (full period flow) + config-driven timers
# ---------------------------------------------------------------------------


def test_handoff_from_period_start_draft(app_client, fixed_clock, fixed_rng, db_path):
    # Build a boarding period through the public P2-A endpoints.
    season_id = _create_season("ongoing")
    captains = [
        _add_player(f"正式{i + 1:02d}", mmr=3000 + i * 200, willing_captain=1)
        for i in range(4)
    ]
    pokemon = [_add_player(f"选手{i + 1:02d}", mmr=4000 + i * 20) for i in range(16)]
    with db.write_connect() as conn:
        for idx, cid in enumerate(captains, start=1):
            conn.execute(
                text(
                    "INSERT INTO season_captains "
                    "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
                    "VALUES (:sid, :pid, :seed, 'main', 'active', :at)"
                ),
                {"sid": season_id, "pid": cid, "seed": idx, "at": _iso(FIXED_NOW_MS)},
            )
        period_id = int(
            conn.execute(
                text(
                    "INSERT INTO periods (season_id, period_no, status, created_at) "
                    "VALUES (:sid, 1, 'idle', :at) RETURNING id"
                ),
                {"sid": season_id, "at": _iso(FIXED_NOW_MS)},
            ).scalar_one()
        )

    for cid in captains:
        _post(app_client, cid, "/api/period/depart")
    for pid in pokemon:
        _post(app_client, pid, "/api/period/board")
    period_state = app_client.get("/api/period").json()["period"]
    start_ms = clock.now_ms()
    for cid in captains:
        _post(
            app_client,
            cid,
            "/api/period/start-draft",
            json_body={
                "period_id": period_state["id"],
                "draft_epoch": period_state["draft_epoch"],
            },
        )

    _logout(app_client)
    body = _get_draft(app_client)
    assert body["status"] == "running"
    assert body["pick_no"] == 1
    assert body["round_no"] == 1
    assert body["version"] == 0
    assert body["current_captain_id"] == captains[0]
    assert body["turn_started_at_ms"] == start_ms
    assert body["turn_void_at_ms"] == start_ms + TURN_MS + GRACE_MS
    assert body["grace_ms"] == GRACE_MS
    assert body["pick_order"] == SNAKE
    assert [t["seed_no"] for t in body["teams"]] == [1, 2, 3, 4]
    assert [t["captain_id"] for t in body["teams"]] == captains
    assert len(body["pool"]) == 16
    assert all(p["picked"] is False for p in body["pool"])
    assert body["can_pick"] is False

    # Current captain sees can_pick + my_team_seed; other captain does not.
    _login(app_client, captains[0])
    body = _get_draft(app_client)
    assert body["can_pick"] is True
    assert body["my_team_seed"] == 1
    _login(app_client, captains[1])
    body = _get_draft(app_client)
    assert body["can_pick"] is False
    assert body["my_team_seed"] == 2

    # Pick 1 works against the P2-A-created draft_state row.
    resp = _pick(app_client, captains[0], 1, pokemon[0], 0)
    assert resp["ok"] is True
    assert resp["action"] == "pick"
    assert resp["pick_no"] == 2
    assert resp["current_captain_id"] == captains[1]
    assert resp["version"] == 1


# ---------------------------------------------------------------------------
# TC-12 / TC-18: normal 16-hand snake draft
# ---------------------------------------------------------------------------


def test_normal_16_manual_picks_snake_and_completion(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft(captain_sp=(10, 20, 30, 40))
    captains = setup["captains"]
    teams = setup["teams"]
    pokemon = setup["pokemon"]
    pokemon_sp = setup["pokemon_sp"]
    period_id = setup["period_id"]
    season_id = setup["season_id"]

    t = FIXED_NOW_MS
    turn_started = FIXED_NOW_MS
    version = 0
    for k in range(1, 17):
        seed = SNAKE[k - 1]
        actor = captains[seed - 1]
        picked_player = pokemon[k - 1]
        fixed_clock.set(t)
        body = _pick(app_client, actor, k, picked_player, version)
        version += 1

        assert body["ok"] is True and body["action"] == "pick"
        assert body["version"] == version
        # Snake ownership driven by period_teams / pick_order.
        latest_pick = next(
            p
            for team in body["teams"]
            for p in team["picks"]
            if p["pick_no"] == k
        )
        assert latest_pick["captain_id"] == actor
        assert latest_pick["actor_id"] == actor
        assert latest_pick["team_id"] == teams[seed]
        assert latest_pick["round_no"] == (k - 1) // 4 + 1
        assert latest_pick["selection_mode"] == "manual"
        assert latest_pick["sp"] == pokemon_sp[k - 1]
        assert latest_pick["started_at_ms"] == turn_started
        assert latest_pick["ended_at_ms"] == t
        assert latest_pick["player_id"] == picked_player

        if k < 16:
            next_seed = SNAKE[k]
            next_captain = captains[next_seed - 1]
            assert body["status"] == "running"
            assert body["pick_no"] == k + 1
            assert body["round_no"] == (k) // 4 + 1
            assert body["current_captain_id"] == next_captain
            assert body["turn_started_at_ms"] == t
            assert body["turn_void_at_ms"] == t + TURN_MS + GRACE_MS
            assert body["can_pick"] is (next_captain == actor)
            pool_entry = next(p for p in body["pool"] if p["player_id"] == picked_player)
            assert pool_entry["picked"] is True
            assert pool_entry["picked_by"] == actor
            assert pool_entry["picked_by_seed"] == seed
            assert pool_entry["picked_at_pick_no"] == k
            assert pool_entry["hints"] == []
        else:
            assert body["status"] == "done"
            assert body["pick_no"] == 17
            assert body["round_no"] is None
            assert body["current_captain_id"] is None
            assert body["turn_started_at_ms"] is None
            assert body["turn_void_at_ms"] is None
            assert body["can_pick"] is False
            assert body["action"] == "pick"
        turn_started = t
        t += 2100  # 2.1s between picks: clears rate limit, stays inside each turn

    # DB final state.
    ds = _state_row(period_id)
    assert ds["status"] == "done"
    assert ds["current_pick_no"] == 17
    assert ds["version"] == 16
    assert json.loads(ds["pick_order"]) == SNAKE
    assert ds["turn_started_at_ms"] is None
    assert ds["turn_void_at_ms"] is None

    period = _rows("SELECT * FROM periods WHERE id = :p", {"p": period_id})[0]
    assert period["status"] == "drafted"
    assert period["drafted_at"] == _iso(FIXED_NOW_MS + 15 * 2100)

    picks = _pick_rows(period_id)
    assert len(picks) == 16
    assert [p["pick_no"] for p in picks] == list(range(1, 17))
    assert sorted(p["player_id"] for p in picks) == sorted(pokemon)
    for k, row in enumerate(picks, start=1):
        seed = SNAKE[k - 1]
        assert row["captain_id"] == captains[seed - 1]
        assert row["actor_id"] == captains[seed - 1]
        assert row["team_id"] == teams[seed]
        assert row["selection_mode"] == "manual"
        assert row["sp"] == pokemon_sp[k - 1]
        expected_started = FIXED_NOW_MS + max(0, k - 2) * 2100
        expected_ended = FIXED_NOW_MS + (k - 1) * 2100
        assert row["started_at_ms"] == expected_started
        assert row["ended_at_ms"] == expected_ended
        assert row["round_no"] == (k - 1) // 4 + 1

    # 4 picks per team (snake gives each seed 4 hands).
    per_captain = {
        cid: [p for p in picks if p["captain_id"] == cid] for cid in captains
    }
    assert all(len(v) == 4 for v in per_captain.values())

    # team_sp = captain SP + the 4 picked pokemon SP.
    team_rows = _rows(
        "SELECT seed_no, team_sp FROM period_teams WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    expected_team_sp = []
    for seed in range(1, 5):
        picked_sum = sum(
            row["sp"]
            for k, row in enumerate(picks, start=1)
            if SNAKE[k - 1] == seed
        )
        expected_team_sp.append(setup["captain_sp"][seed - 1] + picked_sum)
    assert [r["team_sp"] for r in team_rows] == expected_team_sp
    # All pokemon SP equal -> no 没赢过？ and no relations -> no ledger rows.
    assert _ledger_rows(period_id) == []

    # GET after done is stable and read-only.
    updated_before = ds["updated_at"]
    _logout(app_client)
    fixed_clock.set(t)
    body = _get_draft(app_client)
    assert body["status"] == "done"
    assert body["pick_no"] == 17
    assert body["version"] == 16
    assert body["current_captain_id"] is None
    assert all(p["picked"] for p in body["pool"])
    assert body["can_pick"] is False
    assert _state_row(period_id)["updated_at"] == updated_before

    # Any further pick after completion -> 409 voided (no new row).
    fixed_clock.set(t + 2100)
    late = _pick(app_client, captains[0], 16, pokemon[15], 16, expect=409)
    assert late["code"] == "voided"
    assert len(_pick_rows(period_id)) == 16


# ---------------------------------------------------------------------------
# Hints (FR-5.4 / FR-8.6)
# ---------------------------------------------------------------------------


def test_hints_follow_current_captain_and_relations(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft(captain_sp=(30, 32, 34, 36))
    season_id = setup["season_id"]
    captains = setup["captains"]
    c1, c2, c3, c4 = captains
    p = setup["pokemon"]
    period_id = setup["period_id"]

    # c1 own grudge / bond; pair grudge between p[2],p[3]; pair bond p[4],p[5];
    # mixed grudge c1-p[15]; unrelated c2 grudge p[8].
    _add_relation(season_id, c1, p[0], "grudge")
    _add_relation(season_id, c1, p[1], "bond")
    _add_relation(season_id, p[2], p[3], "grudge")
    _add_relation(season_id, p[4], p[5], "bond")
    _add_relation(season_id, c1, p[15], "grudge", origin="mixed")
    _add_relation(season_id, c2, p[8], "grudge")

    # Guests/non-current viewers never receive hints/preview (D6).
    _logout(app_client)
    anon = _get_draft(app_client)
    assert anon["current_captain_id"] == c1
    anon_pool = {row["player_id"]: row for row in anon["pool"]}
    assert anon_pool[p[0]]["hints"] == []
    assert anon_pool[p[0]]["preview"] == []

    # Current captain sees codes and structured preview; pair is only a
    # waiting possibility until the teammate is already picked.
    _login(app_client, c1)
    body = _get_draft(app_client)
    assert body["can_pick"] is True
    pool = {row["player_id"]: row for row in body["pool"]}
    assert pool[p[0]]["hints"] == ["nuofu"]
    assert pool[p[0]]["preview"] == [
        {"other_player_id": c1, "kind": "grudge", "state": "ready", "title_code": "nuofu", "delta": -3}
    ]
    assert pool[p[1]]["hints"] == ["tuojiadaikou"]
    assert pool[p[1]]["preview"] == [
        {"other_player_id": c1, "kind": "bond", "state": "ready", "title_code": "tuojiadaikou", "delta": 1}
    ]
    assert pool[p[15]]["hints"] == ["nuofu"]  # mixed counts as grudge
    assert pool[p[2]]["hints"] == []
    assert pool[p[2]]["preview"] == [
        {"other_player_id": p[3], "kind": "grudge", "state": "waiting", "title_code": None, "delta": None}
    ]
    assert pool[p[3]]["preview"] == [
        {"other_player_id": p[2], "kind": "grudge", "state": "waiting", "title_code": None, "delta": None}
    ]
    assert pool[p[8]]["hints"] == []  # c2's relation is not c1's
    assert pool[p[9]]["hints"] == []

    # Logged-in non-current captain gets no predictions, can_pick False.
    _login(app_client, c2)
    body = _get_draft(app_client)
    pool_view = {row["player_id"]: row for row in body["pool"]}
    assert pool_view[p[0]]["hints"] == []
    assert pool_view[p[0]]["preview"] == []
    assert body["can_pick"] is False
    assert body["my_team_seed"] == 2

    # Drive picks up to c1's second turn (pick 8), then c1 picks p[4] at hand 8.
    # hand 1 (c1) takes p[3] so the grudge pair p[2]-p[3] can later complete.
    t = FIXED_NOW_MS
    version = 0
    choices = {
        1: p[3],
        2: p[9],
        3: p[10],
        4: p[11],
        5: p[12],
        6: p[13],
        7: p[14],
    }
    for k in range(1, 8):
        seed = SNAKE[k - 1]
        fixed_clock.set(t)
        body = _pick(app_client, captains[seed - 1], k, choices[k], version)
        version += 1
        t += 2100
    # After pick 7, current is hand 8 owned by seed 1 = c1.
    assert body["pick_no"] == 8
    assert body["current_captain_id"] == c1
    # Response is viewer-specific for the actor (seed 4); c1 must re-read.
    _login(app_client, c1)
    body = _get_draft(app_client)
    pool = {row["player_id"]: row for row in body["pool"]}
    # c1 already owns p[3] -> selecting p[2] completes a grudge pair.
    assert pool[p[2]]["hints"] == ["mianzi"]
    assert pool[p[2]]["preview"] == [
        {"other_player_id": p[3], "kind": "grudge", "state": "ready", "title_code": "mianzi", "delta": -3}
    ]
    assert pool[p[0]]["hints"] == ["nuofu"]
    assert pool[p[1]]["hints"] == ["tuojiadaikou"]
    assert pool[p[3]]["picked"] is True
    assert pool[p[3]]["hints"] == []
    assert pool[p[3]]["preview"] == []

    # c1 picks p[4] at hand 8; hand 9 is also seed 1 (snake double turn).
    fixed_clock.set(t)
    body = _pick(app_client, c1, 8, p[4], version)
    version += 1
    t += 2100
    assert body["pick_no"] == 9
    assert body["current_captain_id"] == c1
    pool = {row["player_id"]: row for row in body["pool"]}
    assert pool[p[5]]["hints"] == ["baobanhunyin"]
    assert pool[p[2]]["hints"] == ["mianzi"]
    assert body["can_pick"] is True  # c1 still logged in and current
    assert _pick_rows(period_id)[0]["player_id"] == p[3]


def test_hints_last_card_grudge_gives_dajiehe_not_nuofu(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft(current_pick_no=16)
    season_id = setup["season_id"]
    captains = setup["captains"]
    teams = setup["teams"]
    p = setup["pokemon"]
    period_id = setup["period_id"]
    # Pre-fill picks 1..15 with pokemon p[0..14]; leave p[15] as last card.
    for k in range(1, 16):
        seed = SNAKE[k - 1]
        _insert_pick_row(
            period_id=period_id,
            pick_no=k,
            team_id=teams[seed],
            captain_id=captains[seed - 1],
            player_id=p[k - 1],
            sp=setup["pokemon_sp"][k - 1],
            actor_id=captains[seed - 1],
        )
    # Hand 16 belongs to seed 1 = c1; make the last card c1's own grudge.
    assert SNAKE[15] == 1
    _add_relation(season_id, captains[0], p[15], "grudge")

    _logout(app_client)
    body = _get_draft(app_client)
    assert body["pick_no"] == 16
    assert body["current_captain_id"] == captains[0]
    pool = {row["player_id"]: row for row in body["pool"]}
    assert pool[p[15]]["picked"] is False
    assert pool[p[15]]["hints"] == []
    assert pool[p[15]]["preview"] == []

    _login(app_client, captains[0])
    body = _get_draft(app_client)
    pool = {row["player_id"]: row for row in body["pool"]}
    assert pool[p[15]]["hints"] == ["dajiehe"]
    assert "nuofu" not in pool[p[15]]["hints"]
    assert pool[p[15]]["preview"] == [
        {"other_player_id": captains[0], "kind": "grudge", "state": "ready", "title_code": "dajiehe", "delta": 0}
    ]
    for k in range(15):
        assert pool[p[k]]["picked"] is True
        assert pool[p[k]]["hints"] == []

    # Same last card, but not a grudge of the owner -> no dajiehe/nuofu.
    with db.write_connect() as conn:
        conn.execute(
            text("DELETE FROM season_relations WHERE season_id = :sid"),
            {"sid": season_id},
        )
    body = _get_draft(app_client)
    pool = {row["player_id"]: row for row in body["pool"]}
    assert pool[p[15]]["hints"] == []
    assert pool[p[15]]["preview"] == []


def test_preview_pairs_visibility_and_completed_draft_parity(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft(current_pick_no=8)
    season_id = setup["season_id"]
    setup["captains"]  # ensure seeded
    captains = setup["captains"]
    c1, c2, c3, c4 = captains
    p = setup["pokemon"]
    teams = setup["teams"]
    period_id = setup["period_id"]

    # c1 picked p[2] at pick 1; picks 2..7 are arbitrary other pokemon.
    _insert_pick_row(
        period_id=period_id,
        pick_no=1,
        team_id=teams[1],
        captain_id=c1,
        player_id=p[2],
        sp=setup["pokemon_sp"][2],
        actor_id=c1,
    )
    used = [p[2], p[8], p[9], p[10], p[11], p[12], p[13]]
    for k in range(2, 8):
        seed = SNAKE[k - 1]
        pid = used[k - 1]
        _insert_pick_row(
            period_id=period_id,
            pick_no=k,
            team_id=teams[seed],
            captain_id=captains[seed - 1],
            player_id=pid,
            sp=setup["pokemon_sp"][p.index(pid)],
            actor_id=captains[seed - 1],
        )

    _add_relation(season_id, c1, p[0], "grudge")
    _add_relation(season_id, c1, p[1], "bond")
    _add_relation(season_id, p[2], p[0], "grudge")
    _add_relation(season_id, p[2], p[1], "bond")
    _add_relation(season_id, p[0], p[3], "bond")

    _login(app_client, c1)
    body = _get_draft(app_client)
    assert body["pick_no"] == 8 and body["current_captain_id"] == c1
    assert body["can_pick"] is True
    pool = {row["player_id"]: row for row in body["pool"]}
    assert pool[p[0]]["hints"] == ["nuofu", "mianzi"]
    assert pool[p[0]]["preview"] == [
        {"other_player_id": c1, "kind": "grudge", "state": "ready", "title_code": "nuofu", "delta": -3},
        {"other_player_id": p[2], "kind": "grudge", "state": "ready", "title_code": "mianzi", "delta": -3},
        {"other_player_id": p[3], "kind": "bond", "state": "waiting", "title_code": None, "delta": None},
    ]
    assert pool[p[1]]["hints"] == ["tuojiadaikou", "baobanhunyin"]
    assert pool[p[1]]["preview"] == [
        {"other_player_id": c1, "kind": "bond", "state": "ready", "title_code": "tuojiadaikou", "delta": 1},
        {"other_player_id": p[2], "kind": "bond", "state": "ready", "title_code": "baobanhunyin", "delta": 3},
    ]
    # Public pairs are visible to guest/other viewers; predictions are not.
    _logout(app_client)
    guest = _get_draft(app_client)
    assert guest["teams"][0]["pairs"] == []
    guest_pool = {row["player_id"]: row for row in guest["pool"]}
    assert guest_pool[p[0]]["preview"] == [] and guest_pool[p[0]]["hints"] == []

    # c1 picks p[0] at hand 8 -> pairs appear publicly on c1's team.
    fixed_clock.set(FIXED_NOW_MS)
    body = _pick(app_client, c1, 8, p[0], 0)
    assert body["pick_no"] == 9 and body["current_captain_id"] == c1
    c1_team = next(t for t in body["teams"] if t["captain_id"] == c1)
    assert c1_team["pairs"] == [
        {"player_a": c1, "player_b": p[0], "kind": "grudge", "formed_pick_no": 8, "title_code": "nuofu", "delta": -3},
        {"player_a": p[2], "player_b": p[0], "kind": "grudge", "formed_pick_no": 8, "title_code": "mianzi", "delta": -3},
    ]
    # After p[0] is picked, p[3]'s waiting bond to p[0] becomes a ready pair.
    pool = {row["player_id"]: row for row in body["pool"]}
    assert pool[p[3]]["hints"] == ["baobanhunyin"]
    assert pool[p[3]]["preview"] == [
        {"other_player_id": p[0], "kind": "bond", "state": "ready", "title_code": "baobanhunyin", "delta": 3}
    ]
    _logout(app_client)
    guest = _get_draft(app_client)
    g1 = next(t for t in guest["teams"] if t["captain_id"] == c1)
    assert g1["pairs"] == c1_team["pairs"]
    # No ledger rows written while draft is still running.
    assert _ledger_rows(period_id) == []


# ---------------------------------------------------------------------------
# TC-16: 60s window, grace window, equality boundary, GET read-only fast path
# ---------------------------------------------------------------------------


def test_grace_window_pick_boundaries(app_client, fixed_clock, fixed_rng, db_path):
    setup = _seed_draft()
    captains = setup["captains"]
    p = setup["pokemon"]

    # Hand 1 at +60.0s (inside the 1.5s grace window) -> accepted.
    fixed_clock.set(FIXED_NOW_MS + 60_000)
    body = _pick(app_client, captains[0], 1, p[0], 0)
    assert body["pick_no"] == 2
    assert body["turn_started_at_ms"] == FIXED_NOW_MS + 60_000
    assert body["turn_void_at_ms"] == FIXED_NOW_MS + 60_000 + VOID_AFTER_MS

    # Hand 2 at void_at - 1ms -> accepted (grace boundary).
    hand2_void = FIXED_NOW_MS + 60_000 + VOID_AFTER_MS
    fixed_clock.set(hand2_void - 1)
    body = _pick(app_client, captains[1], 2, p[1], 1)
    assert body["pick_no"] == 3
    hand3_void = hand2_void - 1 + VOID_AFTER_MS
    assert body["turn_started_at_ms"] == hand2_void - 1
    assert body["turn_void_at_ms"] == hand3_void

    # Hand 3 at exactly turn_void_at_ms -> still on time (strict > triggers timeout).
    fixed_clock.set(hand3_void)
    body = _pick(app_client, captains[2], 3, p[2], 2)
    assert body["pick_no"] == 4
    assert body["status"] == "running"
    assert _state_row(setup["period_id"])["version"] == 3
    assert len(_event_rows(setup["period_id"])) == 0


def test_get_readonly_fast_path_updated_at_unchanged(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft()
    period_id = setup["period_id"]
    captains = setup["captains"]
    p = setup["pokemon"]
    initial = _state_row(period_id)

    # Before void_at: GET must not write anything.
    for offset in (0, 30_000, VOID_AFTER_MS - 1):
        fixed_clock.set(FIXED_NOW_MS + offset)
        body = _get_draft(app_client)
        assert body["pick_no"] == 1
        assert body["current_captain_id"] == captains[0]
        assert body["version"] == 0
        assert _state_row(period_id)["updated_at"] == initial["updated_at"]
        assert _event_rows(period_id) == []

    # --- At exactly void_at: strict '>' means still read-only. ---
    fixed_clock.set(FIXED_NOW_MS + VOID_AFTER_MS)
    body = _get_draft(app_client)
    assert body["current_captain_id"] == captains[0]
    assert _state_row(period_id)["updated_at"] == initial["updated_at"]
    assert _event_rows(period_id) == []

    # --- 1ms past void_at: the late pick itself triggers advance, then fails
    # with 409 voided (dev-plan §5.2 note ③). ---
    trigger = FIXED_NOW_MS + VOID_AFTER_MS + 1
    fixed_clock.set(trigger)
    late = _pick(app_client, captains[0], 1, p[0], 0, expect=409)
    assert late["code"] == "voided"
    assert len(_pick_rows(period_id)) == 0
    row = _state_row(period_id)
    assert row["updated_at"] == _iso(trigger)
    assert row["version"] == 1
    assert row["current_pick_no"] == 1
    events = _event_rows(period_id)
    assert len(events) == 1
    assert events[0]["kind"] == "timeout_swap"
    assert events[0]["pick_no"] == 1
    assert events[0]["from_captain_id"] == captains[0]
    assert events[0]["to_captain_id"] == captains[1]
    assert events[0]["occurred_at_ms"] == FIXED_NOW_MS + VOID_AFTER_MS

    # GET afterwards is read-only and shows the swapped hand.
    after = row["updated_at"]
    _logout(app_client)
    body = _get_draft(app_client)
    assert body["pick_no"] == 1
    assert body["current_captain_id"] == captains[1]
    assert body["version"] == 1
    assert body["turn_started_at_ms"] == FIXED_NOW_MS + VOID_AFTER_MS
    assert body["turn_void_at_ms"] == FIXED_NOW_MS + 2 * VOID_AFTER_MS
    assert _state_row(period_id)["updated_at"] == after

    # New owner (seed 2) can pick the same hand with the fresh version before
    # the restarted timer expires.
    good_time = FIXED_NOW_MS + VOID_AFTER_MS + 1000
    fixed_clock.set(good_time)
    body = _pick(app_client, captains[1], 1, p[0], 1)
    assert body["pick_no"] == 2
    assert body["version"] == 2
    row = _pick_rows(period_id)[0]
    assert row["pick_no"] == 1
    assert row["captain_id"] == captains[1]
    assert row["actor_id"] == captains[1]
    assert row["started_at_ms"] == FIXED_NOW_MS + VOID_AFTER_MS
    assert row["ended_at_ms"] == good_time


# ---------------------------------------------------------------------------
# TC-17: timeout swap (hand 4 example), same-hand consecutive swap, seed 1 -> 13
# ---------------------------------------------------------------------------


def _drive_first_three(app_client, fixed_clock, setup):
    captains = setup["captains"]
    p = setup["pokemon"]
    t = FIXED_NOW_MS
    version = 0
    for k in (1, 2, 3):
        fixed_clock.set(t)
        body = _pick(app_client, captains[SNAKE[k - 1] - 1], k, p[k - 1], version)
        assert body["pick_no"] == k + 1
        version += 1
        t += 2100
    return t, version


def test_timeout_swap_hand4_example_and_resume(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft()
    captains = setup["captains"]
    p = setup["pokemon"]
    period_id = setup["period_id"]
    last_pick_time, version = _drive_first_three(app_client, fixed_clock, setup)
    # Hand 4 belongs to seed 4 (captain index 3); started at last_pick_time.
    hand4_start = last_pick_time - 2100
    hand4_void = hand4_start + VOID_AFTER_MS
    assert _state_row(period_id)["turn_void_at_ms"] == hand4_void

    trigger = hand4_void + 1
    fixed_clock.set(trigger)
    _logout(app_client)
    body = _get_draft(app_client)
    expected_order = [1, 2, 3, 3, 4, 4, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]
    assert body["pick_order"] == expected_order
    assert body["status"] == "running"
    assert body["pick_no"] == 4  # same hand restarts for the new owner
    assert body["round_no"] == 1
    assert body["current_captain_id"] == captains[2]  # seed 3
    assert body["version"] == version + 1
    assert body["turn_started_at_ms"] == hand4_void
    assert body["turn_void_at_ms"] == hand4_void + VOID_AFTER_MS
    assert len(_pick_rows(period_id)) == 3  # timeout swap does not consume a pick
    assert json.loads(_state_row(period_id)["pick_order"]) == expected_order

    events = _event_rows(period_id)
    assert len(events) == 1
    assert events[0]["seq"] == 1
    assert events[0]["kind"] == "timeout_swap"
    assert events[0]["pick_no"] == 4
    assert events[0]["from_captain_id"] == captains[3]
    assert events[0]["to_captain_id"] == captains[2]
    assert events[0]["occurred_at_ms"] == hand4_void
    detail = json.loads(events[0]["detail"])
    assert detail["from_seed"] == 4 and detail["to_seed"] == 3
    assert detail["swap_with_pick_no"] == 6
    assert detail["pick_order"] == expected_order
    audit_rows = _rows(
        "SELECT * FROM audit_logs WHERE action = 'draft.timeout_swap' ORDER BY id"
    )
    assert len(audit_rows) == 1
    assert audit_rows[0]["actor_type"] == "system"
    assert json.loads(audit_rows[0]["payload"])["pick_no"] == 4

    # New owner (seed 3) picks the same hand before the restarted timer expires.
    version += 1
    t = hand4_void + 1000
    fixed_clock.set(t)
    body = _pick(app_client, captains[2], 4, p[3], version)
    version += 1
    assert body["ok"] is True
    assert body["pick_no"] == 5
    assert body["current_captain_id"] == captains[3]  # seed 4 owns hand 5
    assert body["turn_started_at_ms"] == t
    assert body["turn_void_at_ms"] == t + VOID_AFTER_MS
    pick4 = _pick_rows(period_id)[3]
    assert pick4["pick_no"] == 4
    assert pick4["captain_id"] == captains[2]
    assert pick4["actor_id"] == captains[2]
    assert pick4["team_id"] == setup["teams"][3]
    assert pick4["player_id"] == p[3]
    assert pick4["started_at_ms"] == hand4_void
    assert pick4["ended_at_ms"] == t

    # Finish all remaining hands following the swapped order.
    remaining_players = p[4:]
    t += 2100
    for k in range(5, 17):
        seed = expected_order[k - 1]
        actor = captains[seed - 1]
        player = remaining_players[k - 5]
        fixed_clock.set(t)
        body = _pick(app_client, actor, k, player, version)
        version += 1
        t += 2100
    assert body["status"] == "done"
    assert body["pick_no"] == 17
    assert body["version"] == version
    assert json.loads(_state_row(period_id)["pick_order"]) == expected_order
    picks = _pick_rows(period_id)
    assert len(picks) == 16
    assert sorted(row["player_id"] for row in picks) == sorted(p)
    per_captain = {
        cid: [row for row in picks if row["captain_id"] == cid] for cid in captains
    }
    assert all(len(rows) == 4 for rows in per_captain.values())
    assert all(row["selection_mode"] == "manual" for row in picks)
    # Only the single hand-4 swap event; swaps are not draft_picks.
    assert [e["kind"] for e in _event_rows(period_id)] == ["timeout_swap"]


def test_consecutive_timeout_same_hand_does_not_pingpong(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft()
    captains = setup["captains"]
    p = setup["pokemon"]
    period_id = setup["period_id"]
    last_pick_time, version = _drive_first_three(app_client, fixed_clock, setup)
    hand4_void = last_pick_time - 2100 + VOID_AFTER_MS

    # First timeout: seed 4 -> seed 3 (hand 4).
    fixed_clock.set(hand4_void + 1)
    _logout(app_client)
    body = _get_draft(app_client)
    assert body["current_captain_id"] == captains[2]
    assert body["pick_order"] == [1, 2, 3, 3, 4, 4, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]
    assert body["version"] == version + 1

    # Seed 3 also times out on hand 4.  It must not bounce back to seed 4;
    # the next untried owner after hand 4 is seed 2 at hand 7.
    second_void = hand4_void + VOID_AFTER_MS
    fixed_clock.set(second_void + 1)
    body = _get_draft(app_client)
    assert body["pick_no"] == 4
    assert body["current_captain_id"] == captains[1]  # seed 2
    assert body["pick_order"] == [1, 2, 3, 2, 4, 4, 3, 1, 1, 2, 3, 4, 4, 3, 2, 1]
    assert body["version"] == version + 2
    assert body["turn_started_at_ms"] == second_void
    assert body["turn_void_at_ms"] == second_void + VOID_AFTER_MS
    events = _event_rows(period_id)
    assert [e["kind"] for e in events] == ["timeout_swap", "timeout_swap"]
    assert [e["seq"] for e in events] == [1, 2]
    assert events[1]["pick_no"] == 4
    assert events[1]["from_captain_id"] == captains[2]
    assert events[1]["to_captain_id"] == captains[1]
    assert events[1]["occurred_at_ms"] == second_void
    assert json.loads(events[1]["detail"])["swap_with_pick_no"] == 7

    # Seed 2 now picks hand 4; everyone still ends up with 4 hands.
    fixed_clock.set(second_void + 500)
    body = _pick(app_client, captains[1], 4, p[3], version + 2)
    assert body["pick_no"] == 5
    assert body["current_captain_id"] == captains[3]  # hand 5 belongs to seed 4
    version += 3
    assert _pick_rows(period_id)[3]["captain_id"] == captains[1]
    # Remaining order keeps four hands per seed.
    order = body["pick_order"]
    assert [order.count(seed) for seed in (1, 2, 3, 4)] == [4, 4, 4, 4]


def test_seed1_timeouts_move_to_hand13_then_auto_assign(
    app_client, fixed_clock, fixed_rng, db_path
):
    # Distinct SP for the last four cards exercises SP-desc + nickname-asc order.
    pokemon_sp = [50] * 12 + [60, 70, 70, 80]
    setup = _seed_draft(pokemon_sp=pokemon_sp)
    captains = setup["captains"]
    c1 = captains[0]
    p = setup["pokemon"]
    period_id = setup["period_id"]
    teams = setup["teams"]

    order = list(SNAKE)
    started_at = FIXED_NOW_MS
    version = 0
    auto_void_ms: int | None = None
    manual_players = iter(p[:12])

    hand = 1
    while hand <= 16:
        owner_seed = order[hand - 1]
        if owner_seed == 1:
            # 1号 never responds: expire the current hand and let advance swap it.
            void_at = started_at + VOID_AFTER_MS
            fixed_clock.set(void_at + 1)
            _logout(app_client)
            body = _get_draft(app_client)
            if body["status"] == "done":
                auto_void_ms = void_at
                break
            assert body["pick_no"] == hand
            assert body["current_captain_id"] != c1
            assert (
                body["current_captain_id"]
                == captains[body["pick_order"][hand - 1] - 1]
            )
            order = body["pick_order"]
            version = body["version"]
            # New turn restarts at the previous deadline; arrive 1s later.
            started_at = void_at
            owner_seed = order[hand - 1]

        pick_time = started_at + 1000
        fixed_clock.set(pick_time)
        actor = captains[owner_seed - 1]
        player = next(manual_players)
        body = _pick(app_client, actor, hand, player, version)
        version += 1
        started_at = pick_time
        hand += 1

    # The seed-1 draft ends with auto-assignment from hand 13 (snake tail).
    assert auto_void_ms is not None
    assert body["status"] == "done"
    assert hand == 13
    assert body["version"] == 25  # 12 manual + 12 swaps + 1 auto advance
    events = _event_rows(period_id)
    swaps = [e for e in events if e["kind"] == "timeout_swap"]
    autos = [e for e in events if e["kind"] == "timeout_auto"]
    assert len(swaps) == 12  # hands 1..12 each timed out once for seed 1
    assert [e["pick_no"] for e in swaps] == list(range(1, 13))
    assert all(e["from_captain_id"] == c1 for e in swaps)
    assert len(autos) == 4
    assert [e["pick_no"] for e in autos] == [13, 14, 15, 16]
    assert all(e["from_captain_id"] == c1 and e["to_captain_id"] == c1 for e in autos)
    assert all(e["occurred_at_ms"] == auto_void_ms for e in autos)
    assert [e["seq"] for e in events] == list(range(1, 17))
    final_order = json.loads(_state_row(period_id)["pick_order"])
    assert final_order[12:] == [1, 1, 1, 1]
    assert final_order.count(1) == 4
    assert [final_order.count(s) for s in (1, 2, 3, 4)] == [4, 4, 4, 4]

    picks = _pick_rows(period_id)
    assert len(picks) == 16
    assert sorted(row["player_id"] for row in picks) == sorted(p)
    manual_rows = [row for row in picks if row["pick_no"] <= 12]
    auto_rows = [row for row in picks if row["pick_no"] >= 13]
    assert all(row["selection_mode"] == "manual" for row in manual_rows)
    assert all(row["selection_mode"] == "auto_timeout" for row in auto_rows)
    assert all(row["actor_id"] is None for row in auto_rows)
    assert all(row["captain_id"] == c1 for row in auto_rows)
    assert all(row["team_id"] == teams[1] for row in auto_rows)
    assert all(row["started_at_ms"] == auto_void_ms for row in auto_rows)
    assert all(row["ended_at_ms"] == auto_void_ms for row in auto_rows)

    # Remaining cards at hand 13 are the last four; auto order is SP desc,
    # ties by nickname asc: 宝可梦16(80), 宝可梦14(70), 宝可梦15(70), 宝可梦13(60).
    expected_auto_players = [p[15], p[13], p[14], p[12]]
    assert [row["player_id"] for row in auto_rows] == expected_auto_players
    assert [row["sp"] for row in auto_rows] == [80, 70, 70, 60]
    expected_auto_details = [
        json.loads(e["detail"])["player_id"] for e in autos
    ]
    assert expected_auto_details == expected_auto_players

    per_captain = {
        cid: [row for row in picks if row["captain_id"] == cid] for cid in captains
    }
    assert all(len(rows) == 4 for rows in per_captain.values())
    # Each captain still has exactly 4 hands in the final order.
    period = _rows("SELECT * FROM periods WHERE id = :p", {"p": period_id})[0]
    assert period["status"] == "drafted"
    assert period["drafted_at"] == _iso(auto_void_ms)
    status = _state_row(period_id)
    assert status["status"] == "done"
    assert status["current_pick_no"] == 17


# ---------------------------------------------------------------------------
# TC-19: lazy catch-up after long inactivity (polling-frequency independent)
# ---------------------------------------------------------------------------


def _assert_all_timeout_late_final(setup: dict[str, Any]) -> None:
    period_id = setup["period_id"]
    captains = setup["captains"]
    p = setup["pokemon"]
    events = _event_rows(period_id)
    swaps = [e for e in events if e["kind"] == "timeout_swap"]
    autos = [e for e in events if e["kind"] == "timeout_auto"]
    assert swaps and autos
    assert all(e["pick_no"] == 1 for e in swaps[:3])
    picks = _pick_rows(period_id)
    assert len(picks) == 16
    assert all(row["selection_mode"] == "auto_timeout" and row["actor_id"] is None for row in picks)
    assert sorted(row["player_id"] for row in picks) == sorted(p)
    assert all(row["captain_id"] in captains for row in picks)
    for cid in captains:
        assert sum(1 for row in picks if row["captain_id"] == cid) == 4
    order = json.loads(_state_row(period_id)["pick_order"])
    assert sorted(order) == sorted(SNAKE)
    assert [order.count(seed) for seed in (1, 2, 3, 4)] == [4, 4, 4, 4]
    status = _state_row(period_id)
    assert status["status"] == "done"
    assert status["current_pick_no"] == 17
    period = _rows("SELECT * FROM periods WHERE id = :p", {"p": period_id})[0]
    assert period["status"] == "drafted"


def test_lazy_advance_single_late_request(app_client, fixed_clock, fixed_rng, db_path):
    setup = _seed_draft()
    period_id = setup["period_id"]
    fixed_clock.set(FIXED_NOW_MS + 10_000_000)
    body = _get_draft(app_client)
    assert body["status"] == "done"
    assert body["pick_no"] == 17
    assert body["version"] == 1
    assert _state_row(period_id)["version"] == 1
    _assert_all_timeout_late_final(setup)


def test_all_four_timeout_same_hand_auto_only_current_hand(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft()
    period_id = setup["period_id"]
    captains = setup["captains"]
    p = setup["pokemon"]
    t0 = FIXED_NOW_MS + VOID_AFTER_MS
    for step in range(4):
        fixed_clock.set(t0 + step * VOID_AFTER_MS + 1)
        body = _get_draft(app_client)
        assert body["version"] == step + 1  # each polling GET advances once

    # After all four captains timed out on hand 1, only hand 1 is auto-assigned
    # to its current owner (seed 4 / captains[3]); hand 2 continues with seed 1.
    assert body["status"] == "running"
    assert body["pick_no"] == 2
    assert body["current_captain_id"] == captains[0]
    assert body["pick_order"] == [4, 1, 2, 3, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]
    picks = _pick_rows(period_id)
    assert len(picks) == 1
    auto = picks[0]
    assert auto["pick_no"] == 1
    assert auto["captain_id"] == captains[3]
    assert auto["actor_id"] is None
    assert auto["selection_mode"] == "auto_timeout"
    assert auto["player_id"] == p[0]  # equal SP -> nickname ascending
    events = _event_rows(period_id)
    assert [e["kind"] for e in events] == [
        "timeout_swap",
        "timeout_swap",
        "timeout_swap",
        "timeout_auto",
    ]
    assert json.loads(events[-1]["detail"])["reason"] == "all_captains_timeout"
    # Next hand starts fresh timing at the previous void_at.
    t3 = t0 + 3 * VOID_AFTER_MS
    assert body["turn_started_at_ms"] == t3
    assert body["turn_void_at_ms"] == t3 + VOID_AFTER_MS
    assert _state_row(period_id)["version"] == 4

    # Hand 2 timeout resumes normal swap behavior (seed 1 -> seed 2 at hand 3).
    fixed_clock.set(t3 + VOID_AFTER_MS + 1)
    body = _get_draft(app_client)
    assert body["status"] == "running"
    assert body["pick_no"] == 2
    assert body["current_captain_id"] == captains[1]
    assert body["pick_order"][:4] == [4, 2, 1, 3]
    assert len(_pick_rows(period_id)) == 1


def test_pick_uses_arrival_time_across_lock_wait(
    app_client, fixed_clock, fixed_rng, db_path, monkeypatch
):
    void_at = FIXED_NOW_MS + VOID_AFTER_MS
    setup = _seed_draft(void_at_ms=void_at)
    captains = setup["captains"]
    p = setup["pokemon"]
    period_id = setup["period_id"]
    _login(app_client, captains[0])
    fixed_clock.set(void_at)
    calls = {"n": 0}

    def fake_now_ms():
        calls["n"] += 1
        return void_at if calls["n"] == 1 else void_at + 10

    monkeypatch.setattr("app.routers.draft.clock.now_ms", fake_now_ms)
    resp = app_client.post(
        "/api/draft/pick",
        json={"pick_no": 1, "player_id": p[0], "version": 0},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["pick_no"] == 2
    assert len(_event_rows(period_id)) == 0
    assert _pick_rows(period_id)[0]["selection_mode"] == "manual"


# ---------------------------------------------------------------------------
# Validation / permissions / rate limit / same-origin / concurrency
# ---------------------------------------------------------------------------


def test_pick_auth_permissions_and_validation(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft(extra_players=1)
    captains = setup["captains"]
    c1, c2 = captains[0], captains[1]
    p = setup["pokemon"]
    outsider = setup["extras"][0]
    period_id = setup["period_id"]

    valid = {"pick_no": 1, "player_id": p[0], "version": 0}

    # Guest -> 401.
    _logout(app_client)
    resp = app_client.post("/api/draft/pick", json=valid)
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthorized"

    # Non-captain and non-current captain -> 403.
    _logout(app_client)
    body = _pick(app_client, p[1], 1, p[0], 0, expect=403)
    assert body["code"] == "forbidden"
    fixed_clock.advance(2100)
    body = _pick(app_client, c2, 1, p[0], 0, expect=403)
    assert body["code"] == "forbidden"

    # Malformed payloads -> 400 validation_error.
    fixed_clock.advance(2100)
    _login(app_client, c1)
    bad_payloads = [
        None,
        [],
        {"player_id": p[0], "version": 0},
        {"pick_no": 1, "version": 0},
        {"pick_no": 1, "player_id": p[0]},
        {"pick_no": 0, "player_id": p[0], "version": 0},
        {"pick_no": 17, "player_id": p[0], "version": 0},
        {"pick_no": "1", "player_id": p[0], "version": 0},
        {"pick_no": True, "player_id": p[0], "version": 0},
        {"pick_no": 1, "player_id": "x", "version": 0},
        {"pick_no": 1, "player_id": 0, "version": 0},
        {"pick_no": 1, "player_id": p[0], "version": "0"},
        {"pick_no": 1, "player_id": p[0], "version": -1},
    ]
    for payload in bad_payloads:
        fixed_clock.advance(2100)
        if payload is None:
            resp = app_client.post("/api/draft/pick")
        else:
            resp = app_client.post("/api/draft/pick", json=payload)
        assert resp.status_code == 400, (payload, resp.text)
        assert resp.json()["code"] == "validation_error"
        assert "detail" in resp.json()

    # Missing body is also 400.
    fixed_clock.advance(2100)
    resp = app_client.post("/api/draft/pick")
    assert resp.status_code == 400 and resp.json()["code"] == "validation_error"

    # State errors on the current hand (still hand 1, version 0).
    fixed_clock.advance(2100)
    assert _pick(app_client, c1, 2, p[0], 0, expect=409)["code"] == "state_conflict"
    fixed_clock.advance(2100)
    assert _pick(app_client, c1, 1, p[0], 99, expect=409)["code"] == "stale_version"
    fixed_clock.advance(2100)
    assert _pick(app_client, c1, 1, c1, 0, expect=400)["code"] == "cannot_pick_self"
    fixed_clock.advance(2100)
    assert _pick(app_client, c1, 1, outsider, 0, expect=400)["code"] == "not_in_pool"

    # Valid pick by current captain.
    fixed_clock.advance(2100)
    body = _pick(app_client, c1, 1, p[0], 0)
    assert body["pick_no"] == 2
    assert body["current_captain_id"] == c2
    assert len(_pick_rows(period_id)) == 1

    # Hand 2 (c2): already picked -> 400; wrong/old page -> voided/state_conflict/stale.
    fixed_clock.advance(2100)
    assert _pick(app_client, c2, 2, p[0], 1, expect=400)["code"] == "already_picked"
    fixed_clock.advance(2100)
    assert _pick(app_client, c2, 1, p[1], 1, expect=409)["code"] == "voided"
    fixed_clock.advance(2100)
    assert _pick(app_client, c2, 3, p[1], 1, expect=409)["code"] == "state_conflict"
    fixed_clock.advance(2100)
    assert _pick(app_client, c2, 2, p[1], 0, expect=409)["code"] == "stale_version"
    fixed_clock.advance(2100)
    assert _pick(app_client, c1, 2, p[1], 1, expect=403)["code"] == "forbidden"
    fixed_clock.advance(2100)
    body = _pick(app_client, c2, 2, p[1], 1)
    assert body["pick_no"] == 3
    assert body["current_captain_id"] == captains[2]
    assert len(_pick_rows(period_id)) == 2


def test_pick_rate_limit_and_same_origin(app_client, fixed_clock, fixed_rng, db_path):
    setup = _seed_draft()
    captains = setup["captains"]
    c1 = captains[0]
    p = setup["pokemon"]
    period_id = setup["period_id"]

    # Cross-site writes rejected before touching state.
    _login(app_client, c1)
    resp = app_client.post(
        "/api/draft/pick",
        json={"pick_no": 1, "player_id": p[0], "version": 0},
        headers={"Origin": "https://evil.example"},
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "forbidden"
    resp = app_client.post(
        "/api/draft/pick",
        json={"pick_no": 1, "player_id": p[0], "version": 0},
        headers={"Sec-Fetch-Site": "cross-site"},
    )
    assert resp.status_code == 403
    # Same-origin headers are accepted; a stale version avoids mutating state.
    resp = app_client.post(
        "/api/draft/pick",
        json={"pick_no": 1, "player_id": p[0], "version": 9},
        headers={"Origin": "http://localhost", "Host": "localhost"},
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "stale_version"
    assert len(_pick_rows(period_id)) == 0

    # Rate limit: 5 requests / 2s per player (the stale request above counts).
    fixed_clock.advance(2100)
    _login(app_client, c1)
    for _ in range(5):
        resp = app_client.post(
            "/api/draft/pick",
            json={"pick_no": 1, "player_id": p[0], "version": 9},
        )
        assert resp.status_code == 409, resp.text
    resp = app_client.post(
        "/api/draft/pick",
        json={"pick_no": 1, "player_id": p[0], "version": 9},
    )
    assert resp.status_code == 429
    assert resp.json()["code"] == "rate_limited"
    # After the 2s window the player can try again.
    fixed_clock.advance(2001)
    resp = app_client.post(
        "/api/draft/pick",
        json={"pick_no": 1, "player_id": p[0], "version": 9},
    )
    assert resp.status_code == 409
    # A different player has an independent bucket.
    _login(app_client, captains[1])
    resp = app_client.post(
        "/api/draft/pick",
        json={"pick_no": 1, "player_id": p[0], "version": 0},
    )
    assert resp.status_code == 403
    assert len(_pick_rows(period_id)) == 0


def test_duplicate_pick_http_only_applies_once(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft()
    captains = setup["captains"]
    p = setup["pokemon"]
    period_id = setup["period_id"]

    body = _pick(app_client, captains[0], 1, p[0], 0)
    assert body["pick_no"] == 2 and body["version"] == 1
    # Same request replayed (double click / retry) -> 409 and no extra row.
    fixed_clock.advance(2100)
    replay = _pick(app_client, captains[0], 1, p[0], 0, expect=409)
    assert replay["code"] in ("voided", "stale_version")
    assert replay["code"] == "voided"
    assert len(_pick_rows(period_id)) == 1
    assert _state_row(period_id)["version"] == 1
    assert _state_row(period_id)["current_pick_no"] == 2


def test_concurrent_picks_only_one_winner(app_client, fixed_clock, fixed_rng, db_path):
    setup = _seed_draft()
    captains = setup["captains"]
    c1, c2 = captains[0], captains[1]
    p = setup["pokemon"]
    period_id = setup["period_id"]

    # Two concurrent valid picks for hand 1 (same captain, same version).
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda pid: _direct_pick(
                    c1, {"pick_no": 1, "player_id": pid, "version": 0}
                ),
                [p[0], p[1]],
            )
        )
    successes = [r for r in results if isinstance(r, dict) and r.get("ok")]
    errors = [r for r in results if isinstance(r, dict) and "http" in r]
    assert len(successes) == 1, results
    assert len(errors) == 1 and errors[0]["http"] == 409, results
    assert len(_pick_rows(period_id)) == 1
    assert _state_row(period_id)["current_pick_no"] == 2
    assert _state_row(period_id)["version"] == 1

    # Hand 2 (c2): race current captain c2 vs stale c1.
    picked_ids = {row["player_id"] for row in _pick_rows(period_id)}
    hand2_player = next(pid for pid in p if pid not in picked_ids)
    hand2_player_b = next(pid for pid in p if pid not in picked_ids and pid != hand2_player)

    def call_c2():
        return _direct_pick(c2, {"pick_no": 2, "player_id": hand2_player, "version": 1})

    def call_c1():
        return _direct_pick(c1, {"pick_no": 2, "player_id": hand2_player_b, "version": 1})

    with ThreadPoolExecutor(max_workers=2) as pool:
        c2_fut = pool.submit(call_c2)
        c1_fut = pool.submit(call_c1)
        c2_result = c2_fut.result()
        c1_result = c1_fut.result()
    assert isinstance(c2_result, dict) and c2_result.get("ok"), c2_result
    assert "http" in c1_result and c1_result["http"] in (403, 409), c1_result
    picks = _pick_rows(period_id)
    assert len(picks) == 2
    assert picks[1]["pick_no"] == 2 and picks[1]["actor_id"] == c2


# ---------------------------------------------------------------------------
# Freeze: ended_early / finished / settled / done
# ---------------------------------------------------------------------------


def test_frozen_season_and_settled_period_do_not_advance_or_write(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft()
    captains = setup["captains"]
    p = setup["pokemon"]
    period_id = setup["period_id"]
    season_id = setup["season_id"]

    # --- ended_early ---
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET status = 'ended_early' WHERE id = :s"),
            {"s": season_id},
        )
    initial = _state_row(period_id)
    fixed_clock.set(FIXED_NOW_MS + VOID_AFTER_MS + 5000)
    _logout(app_client)
    body = _get_draft(app_client)
    assert body["status"] == "running"  # frozen snapshot, not advanced
    assert body["pick_no"] == 1
    assert body["version"] == 0
    assert body["can_pick"] is False
    assert _state_row(period_id)["updated_at"] == initial["updated_at"]
    assert _event_rows(period_id) == []
    assert _pick_rows(period_id) == []

    _login(app_client, captains[0])
    body = _get_draft(app_client)
    assert body["can_pick"] is False
    resp = _pick(app_client, captains[0], 1, p[0], 0, expect=409)
    assert resp["code"] == "state_conflict"

    # --- finished ---
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET status = 'finished' WHERE id = :s"),
            {"s": season_id},
        )
    fixed_clock.advance(2100)
    resp = _pick(app_client, captains[0], 1, p[0], 0, expect=409)
    assert resp["code"] == "state_conflict"
    body = _get_draft(app_client)
    assert body["version"] == 0
    assert _event_rows(period_id) == []

    # --- settled period ---
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET status = 'ongoing' WHERE id = :s"),
            {"s": season_id},
        )
        conn.execute(
            text("UPDATE periods SET status = 'settled' WHERE id = :p"),
            {"p": period_id},
        )
    fixed_clock.advance(2100)
    body = _get_draft(app_client)
    assert body["version"] == 0
    assert _state_row(period_id)["updated_at"] == initial["updated_at"]
    assert _event_rows(period_id) == []
    resp = _pick(app_client, captains[0], 1, p[0], 0, expect=409)
    assert resp["code"] == "already_settled"
    assert _pick_rows(period_id) == []


# ---------------------------------------------------------------------------
# Privacy
# ---------------------------------------------------------------------------


def test_get_draft_does_not_leak_private_fields(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_draft()
    captains = setup["captains"]
    p = setup["pokemon"]
    period_id = setup["period_id"]

    s_steam = "99887766554433"
    s_wechat = "私密微信昵称测试"
    s_pw = "scrypt$sentinel$hashvalue"
    s_ip = "ip-hash-sentinel"
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE players SET steam_friend_code = :steam, wechat_nick = :wechat, "
                "       password_hash = :pw, signup_ip_hash = :ip "
                " WHERE id IN (:a, :b)"
            ),
            {
                "steam": s_steam,
                "wechat": s_wechat,
                "pw": s_pw,
                "ip": s_ip,
                "a": captains[0],
                "b": p[0],
            },
        )
    # Make one pick so team picks are included in the payload too.
    _pick(app_client, captains[0], 1, p[0], 0)

    for login_id in (None, captains[0], p[1]):
        _logout(app_client)
        if login_id is not None:
            _login(app_client, login_id)
        resp = app_client.get("/api/draft")
        assert resp.status_code == 200
        raw = resp.text
        for secret in (s_steam, s_wechat, s_pw, s_ip):
            assert secret not in raw
        for key in (
            "steam_friend_code",
            "wechat_nick",
            "password_hash",
            "signup_ip_hash",
            "token_hash",
        ):
            assert key not in raw

    body = _get_draft(app_client)
    team = body["teams"][0]
    assert set(team["captain"]) >= {"player_id", "nickname", "sp", "positions"}
    assert "steam_friend_code" not in team["captain"]
    assert "hints" in body["pool"][0]
    assert all(isinstance(item.get("mmr"), int) for item in body["pool"])


# ---------------------------------------------------------------------------
# P2-C: pure scoring helpers (draft titles + hints)
# ---------------------------------------------------------------------------


CAP_IDS = [10, 20, 30, 40]
POKE_IDS = list(range(101, 117))


def _base_pure_picks(
    sp: list[int] | None = None,
    overrides: dict[int, tuple[int, int]] | None = None,
) -> list[dict[str, Any]]:
    """16 picks in snake order for captains 10/20/30/40 and pokemon 101..116."""
    if sp is None:
        sp = [50] * 16
    overrides = overrides or {}
    picks = []
    for k in range(1, 17):
        seed = SNAKE[k - 1]
        captain = CAP_IDS[seed - 1]
        player = POKE_IDS[k - 1]
        if k in overrides:
            captain, player = overrides[k]
        picks.append(
            {
                "pick_no": k,
                "captain_id": captain,
                "player_id": player,
                "sp": sp[k - 1],
            }
        )
    return picks


def _quad_pure_picks() -> list[dict[str, Any]]:
    """Captain 10 (seed 1) owns hands 1/8/9/16 with pokemon 101/102/103/104."""
    picks = _base_pure_picks()
    quad = {1: 101, 8: 102, 9: 103, 16: 104}
    rest = iter(range(105, 117))
    for pick in picks:
        pick["player_id"] = quad.get(pick["pick_no"]) or next(rest)
    return picks


def _ev_by_key(events: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    return {e["event_key"]: e for e in events}


def test_draft_title_events_nuofu_tuojiadaikou_dajiehe():
    picks = _base_pure_picks()
    # Captain 10 (seed 1) owns hands 1, 8, 9, 16.
    relations = [
        {"player_a": 10, "player_b": 101, "kind": "grudge"},  # hand 1 -> nuofu
        {"player_a": 10, "player_b": 108, "kind": "bond"},  # hand 8 -> tuojiadaikou
        {"player_a": 10, "player_b": 116, "kind": "grudge"},  # hand 16 -> dajiehe
        {"player_a": 20, "player_b": 102, "kind": "grudge"},  # hand 2 -> nuofu
    ]
    events = scoring.draft_title_events(1, picks, relations)
    by_key = _ev_by_key(events)
    assert set(by_key) == {
        "p1:nuofu:10:1",
        "p1:nuofu:20:2",
        "p1:tuojiadaikou:10:8",
        "p1:dajiehe:10",
    }
    assert "p1:nuofu:10:16" not in by_key  # last-hand grudge is 大和解, not 懦夫
    assert by_key["p1:nuofu:10:1"]["delta"] == -3
    assert by_key["p1:nuofu:10:1"]["player_id"] == 10
    assert by_key["p1:nuofu:10:1"]["pick_no"] == 1
    assert by_key["p1:nuofu:10:1"]["board"] == "captain"
    assert by_key["p1:nuofu:10:1"]["counterpart_id"] == 101
    assert by_key["p1:nuofu:20:2"]["delta"] == -3
    assert by_key["p1:tuojiadaikou:10:8"]["delta"] == 1
    assert by_key["p1:tuojiadaikou:10:8"]["pick_no"] == 8
    assert by_key["p1:tuojiadaikou:10:8"]["counterpart_id"] == 108
    assert by_key["p1:dajiehe:10"]["delta"] == 0
    assert by_key["p1:dajiehe:10"]["pick_no"] == 16
    assert by_key["p1:dajiehe:10"]["counterpart_id"] == 116
    # All picks SP 50 -> no 没赢过？, no pair titles.
    assert len(events) == 4

    # Last hand grudge for a different captain than the last-hand owner is not 大和解.
    rel2 = [{"player_a": 20, "player_b": 116, "kind": "grudge"}]
    events2 = scoring.draft_title_events(2, picks, rel2)
    events2_keys = set(_ev_by_key(events2))
    assert events2_keys == set()
    # ... while an earlier hand grudge for captain 20 still yields nuofu.
    rel3 = [{"player_a": 20, "player_b": 115, "kind": "grudge"}]  # hand 15 owner seed 2
    events3 = scoring.draft_title_events(
        3,
        [dict(p, selection_mode="auto_timeout") for p in picks],
        rel3,
    )
    by_key3 = _ev_by_key(events3)
    assert "p3:nuofu:20:15" in by_key3  # auto_timeout picks count too
    assert by_key3["p3:nuofu:20:15"]["delta"] == -3


def test_draft_title_events_pairs_non_adjacent_and_triangle():
    picks = _quad_pure_picks()
    # Captain 10 owns hands 1, 8, 9, 16 with pokemon 101, 102, 103, 104.
    triangle = [
        {"player_a": 101, "player_b": 102, "kind": "grudge"},
        {"player_a": 101, "player_b": 103, "kind": "grudge"},
        {"player_a": 102, "player_b": 103, "kind": "grudge"},
    ]
    events = scoring.draft_title_events(1, picks, triangle)
    mianzi = [e for e in events if e["title_code"] == "mianzi"]
    assert len(mianzi) == 3  # 3-person pairwise -> 3 events (FR-8.6 / TC-22)
    keys = [e["event_key"] for e in mianzi]
    assert len(set(keys)) == 3
    assert set(keys) == {
        "p1:mianzi:10:8",  # 101(hand1)+102(hand8) -> later hand 8
        "p1:mianzi:10:9",  # 101(hand1)+103(hand9) -> later hand 9
        "p1:mianzi:10:9:102",  # 102(hand8)+103(hand9) -> later hand 9 (collision suffix)
    }
    by_key = _ev_by_key(mianzi)
    assert by_key["p1:mianzi:10:8"]["pick_no"] == 8
    assert by_key["p1:mianzi:10:8"]["counterpart_id"] == 101
    assert by_key["p1:mianzi:10:9"]["counterpart_id"] == 101
    assert by_key["p1:mianzi:10:9:102"]["pick_no"] == 9
    assert by_key["p1:mianzi:10:9:102"]["counterpart_id"] == 102
    assert all(e["delta"] == -3 and e["player_id"] == 10 for e in mianzi)
    assert all(e["board"] == "captain" for e in mianzi)
    assert not any(e["title_code"] == "nuofu" for e in events)

    # 4-person bond ring -> 4 events, still unique keys.
    ring = [
        {"player_a": 101, "player_b": 102, "kind": "bond"},
        {"player_a": 102, "player_b": 103, "kind": "bond"},
        {"player_a": 103, "player_b": 104, "kind": "bond"},
        {"player_a": 101, "player_b": 104, "kind": "bond"},
    ]
    events = scoring.draft_title_events(1, picks, ring)
    bao = [e for e in events if e["title_code"] == "baobanhunyin"]
    assert len(bao) == 4
    assert len({e["event_key"] for e in bao}) == 4
    assert set(e["event_key"] for e in bao) == {
        "p1:baobanhunyin:10:8",  # 101+102
        "p1:baobanhunyin:10:9",  # 102+103
        "p1:baobanhunyin:10:16",  # 101+104 (earlier pick 1)
        "p1:baobanhunyin:10:16:103",  # 103+104 (earlier pick 9)
    }
    assert all(e["delta"] == 3 for e in bao)
    assert sorted(e["pick_no"] for e in bao) == [8, 9, 16, 16]

    # Non-adjacent pair (hands 1 and 16) counts once.
    pair = [{"player_a": 101, "player_b": 104, "kind": "grudge"}]
    events = scoring.draft_title_events(1, picks, pair)
    assert [(e["title_code"], e["event_key"], e["pick_no"]) for e in events] == [
        ("mianzi", "p1:mianzi:10:16", 16)
    ]


def test_draft_title_events_meiyingguo_threshold_boundary():
    # Team sums: seed1=65, seed2=60, seed3=55, seed4=40 -> total 220, avg 55.
    # 65 > 55+5 triggers; 60 == 55+5 does not (strict >).
    sp = [0] * 16
    hands_by_seed = {1: [1, 8, 9, 16], 2: [2, 7, 10, 15], 3: [3, 6, 11, 14], 4: [4, 5, 12, 13]}
    values = {
        1: [20, 15, 15, 15],  # 65
        2: [15, 15, 15, 15],  # 60 == avg + 5
        3: [15, 15, 15, 10],  # 55
        4: [10, 10, 10, 10],  # 40
    }
    for seed, hands in hands_by_seed.items():
        for hand, value in zip(hands, values[seed]):
            sp[hand - 1] = value
    picks = _base_pure_picks(sp=sp)
    events = scoring.draft_title_events(1, picks, [])
    mei = [e for e in events if e["title_code"] == "meiyingguo"]
    assert [(e["event_key"], e["player_id"], e["delta"], e["pick_no"]) for e in mei] == [
        ("p1:meiyingguo:10", 10, 0, None)
    ]

    # Equal team sums (50 each) -> nobody triggers (boundary: avg + 5 = 55).
    events = scoring.draft_title_events(1, _base_pure_picks(), [])
    assert [e for e in events if e["title_code"] == "meiyingguo"] == []

    # Just above the threshold for team 20 (sum 66 vs total 226, avg 56.5, +5=61.5).
    sp2 = list(sp)
    sp2[1] = 21  # team2 66
    events = scoring.draft_title_events(1, _base_pure_picks(sp=sp2), [])
    mei2 = {e["player_id"] for e in events if e["title_code"] == "meiyingguo"}
    assert mei2 == {10, 20}


def test_draft_pick_hints_pure():
    relations = [
        {"player_a": 10, "player_b": 101, "kind": "grudge"},
        {"player_a": 10, "player_b": 102, "kind": "bond"},
        {"player_a": 103, "player_b": 104, "kind": "grudge"},
        {"player_a": 105, "player_b": 106, "kind": "bond"},
        {"player_a": 10, "player_b": 107, "kind": "grudge", "origin": "mixed"},
        {"player_a": 101, "player_b": 110, "kind": "grudge"},
        {"player_a": 101, "player_b": 111, "kind": "bond"},
    ]
    hints = scoring.draft_pick_hints
    assert hints(10, 101, [], relations, remaining_count=5) == ["nuofu"]
    assert hints(10, 101, [], relations, remaining_count=1) == ["dajiehe"]
    assert hints(10, 102, [], relations, remaining_count=5) == ["tuojiadaikou"]
    assert hints(10, 107, [], relations, remaining_count=5) == ["nuofu"]
    assert hints(10, 103, [104], relations, remaining_count=5) == ["mianzi"]
    assert hints(10, 104, [103], relations, remaining_count=5) == ["mianzi"]
    assert hints(10, 105, [106], relations, remaining_count=5) == ["baobanhunyin"]
    assert hints(10, 106, [105], relations, remaining_count=5) == ["baobanhunyin"]
    assert hints(10, 108, [], relations, remaining_count=5) == []
    assert hints(10, 10, [], relations, remaining_count=5) == []
    assert hints(None, 101, [], relations, remaining_count=5) == []
    # Combined own + pair hints follow canonical order; last one replaces nuofu.
    combined = [
        *relations,
        {"player_a": 101, "player_b": 112, "kind": "grudge"},
    ]
    assert hints(10, 101, [112], combined, remaining_count=5) == ["nuofu", "mianzi"]
    assert hints(10, 101, [112], combined, remaining_count=1) == [
        "mianzi",
        "dajiehe",
    ]
    assert hints(10, 101, [110], relations, remaining_count=5) == ["nuofu", "mianzi"]
    assert hints(10, 101, [111], relations, remaining_count=5) == [
        "nuofu",
        "baobanhunyin",
    ]
    assert hints(10, 101, [101, 10], relations, remaining_count=5) == ["nuofu"]


# ---------------------------------------------------------------------------
# P2-C: DB integration — titles, team_sp, completion idempotency
# ---------------------------------------------------------------------------


def test_completion_titles_team_sp_and_idempotent_replay(
    app_client, fixed_clock, fixed_rng, db_path
):
    # Pokemon SP by slot p[0..15]; team sums: A=70, B=60, C=55, D=35.
    pokemon_sp = [20, 20, 15, 15, 15, 15, 10, 10, 10, 5, 15, 15, 10, 15, 15, 15]
    setup = _seed_draft(captain_sp=(10, 20, 30, 40), pokemon_sp=pokemon_sp)
    season_id = setup["season_id"]
    period_id = setup["period_id"]
    captains = setup["captains"]
    cA, cB, cC, cD = captains
    p = setup["pokemon"]

    _add_relation(season_id, cA, p[0], "grudge")  # A picks p0 at hand 1 -> nuofu
    _add_relation(season_id, cA, p[1], "bond")  # A picks p1 at hand 8 -> tuojiadaikou
    _add_relation(season_id, p[2], p[3], "grudge")  # B picks p2(2), p3(7) -> mianzi
    _add_relation(season_id, p[4], p[5], "bond")  # C picks p4(3), p5(6) -> baobanhunyin
    _add_relation(season_id, cA, p[15], "grudge")  # last hand 16 by A -> dajiehe

    plan = {
        1: (cA, p[0]),
        2: (cB, p[2]),
        3: (cC, p[4]),
        4: (cD, p[6]),
        5: (cD, p[7]),
        6: (cC, p[5]),
        7: (cB, p[3]),
        8: (cA, p[1]),
        9: (cA, p[10]),
        10: (cB, p[13]),
        11: (cC, p[11]),
        12: (cD, p[8]),
        13: (cD, p[9]),
        14: (cC, p[12]),
        15: (cB, p[14]),
        16: (cA, p[15]),
    }
    t = FIXED_NOW_MS
    version = 0
    for k in range(1, 17):
        actor, player = plan[k]
        fixed_clock.set(t)
        body = _pick(app_client, actor, k, player, version)
        version += 1
        t += 2100
    assert body["status"] == "done"
    last_pick_time = t - 2100

    # team_sp = captain SP + picked pokemon SP (captain SP included).
    team_rows = _rows(
        "SELECT seed_no, team_sp FROM period_teams WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    # A: 10 + 70; B: 20 + 60; C: 30 + 55; D: 40 + 35.
    assert [r["team_sp"] for r in team_rows] == [80, 80, 85, 75]

    ledger = _ledger_rows(period_id)
    assert len(ledger) == 6
    rows = {
        row["event_key"]: row
        for row in ledger
    }
    expected_keys = {
        "p1:nuofu:%d:1" % cA,
        "p1:baobanhunyin:%d:6" % cC,
        "p1:mianzi:%d:7" % cB,
        "p1:tuojiadaikou:%d:8" % cA,
        "p1:meiyingguo:%d" % cA,
        "p1:dajiehe:%d" % cA,
    }
    assert set(rows) == expected_keys
    assert "p1:nuofu:%d:16" % cA not in rows

    def check_row(key, *, player_id, title, delta, pick_no, counterpart=None):
        row = rows[key]
        assert row["season_id"] == season_id
        assert row["period_id"] == period_id
        assert row["player_id"] == player_id
        assert row["title_code"] == title
        assert row["delta"] == delta
        assert row["board"] == "captain"
        assert row["pick_no"] == pick_no
        assert row["counterpart_id"] == counterpart
        assert row["match_id"] is None
        assert row["created_at"] == _iso(last_pick_time)

    check_row(
        "p1:nuofu:%d:1" % cA,
        player_id=cA, title="nuofu", delta=-3, pick_no=1, counterpart=p[0],
    )
    check_row(
        "p1:baobanhunyin:%d:6" % cC,
        player_id=cC, title="baobanhunyin", delta=3, pick_no=6, counterpart=p[4],
    )
    check_row(
        "p1:mianzi:%d:7" % cB,
        player_id=cB, title="mianzi", delta=-3, pick_no=7, counterpart=p[2],
    )
    check_row(
        "p1:tuojiadaikou:%d:8" % cA,
        player_id=cA, title="tuojiadaikou", delta=1, pick_no=8, counterpart=p[1],
    )
    check_row(
        "p1:meiyingguo:%d" % cA,
        player_id=cA, title="meiyingguo", delta=0, pick_no=None, counterpart=None,
    )
    check_row(
        "p1:dajiehe:%d" % cA,
        player_id=cA, title="dajiehe", delta=0, pick_no=16, counterpart=p[15],
    )
    # B's pokemon sum is exactly avg+5 (60 == 55+5): no meiyingguo for B.
    # C has the highest team_sp (85) but its pokemon sum is only 55: no meiyingguo.
    assert "p1:meiyingguo:%d" % cB not in rows
    assert "p1:meiyingguo:%d" % cC not in rows
    assert "p1:meiyingguo:%d" % cD not in rows

    # Replay a duplicate HTTP pick for the completed draft -> 409, no new rows.
    fixed_clock.set(last_pick_time + 2100)
    late = _pick(app_client, cA, 16, p[15], version - 1, expect=409)
    assert late["code"] in ("voided", "state_conflict")
    assert len(_pick_rows(period_id)) == 16
    assert len(_ledger_rows(period_id)) == 6

    # Direct idempotent re-finalization (as a settlement replay would do):
    # ledger and team_sp stay identical, no duplicate audit.
    audit_before = _scalar(
        "SELECT COUNT(*) FROM audit_logs WHERE action = 'draft.complete'"
    )
    for _ in range(2):
        with db.write_connect() as conn:
            ctx = draft_service.load_context(conn, lock=True)
            draft_service.start_turn(conn, ctx, 17, last_pick_time)
    assert len(_ledger_rows(period_id)) == 6
    assert len(_pick_rows(period_id)) == 16
    team_rows_again = _rows(
        "SELECT seed_no, team_sp FROM period_teams WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    assert [r["team_sp"] for r in team_rows_again] == [80, 80, 85, 75]
    assert (
        _scalar("SELECT COUNT(*) FROM audit_logs WHERE action = 'draft.complete'")
        == audit_before
    )
    period = _rows("SELECT * FROM periods WHERE id = :p", {"p": period_id})[0]
    assert period["status"] == "drafted"
    assert period["drafted_at"] == _iso(last_pick_time)


def test_auto_timeout_titles_events_and_team_sp(
    app_client, fixed_clock, fixed_rng, db_path
):
    # Hands 13..16 all belong to seed 1; 12 manual picks already done.
    order = [2, 3, 4, 4, 3, 2, 2, 3, 4, 4, 3, 2, 1, 1, 1, 1]
    pokemon_sp = [50] * 12 + [90, 80, 60, 60]
    setup = _seed_draft(
        captain_sp=(30, 32, 34, 36),
        pokemon_sp=pokemon_sp,
        pick_order=order,
        current_pick_no=13,
        start_ms=FIXED_NOW_MS,
        version=12,
    )
    season_id = setup["season_id"]
    period_id = setup["period_id"]
    captains = setup["captains"]
    c1 = captains[0]
    p = setup["pokemon"]
    teams = setup["teams"]

    for k in range(1, 13):
        seed = order[k - 1]
        _insert_pick_row(
            period_id=period_id,
            pick_no=k,
            team_id=teams[seed],
            captain_id=captains[seed - 1],
            player_id=p[k - 1],
            sp=pokemon_sp[k - 1],
            actor_id=captains[seed - 1],
            started_at_ms=FIXED_NOW_MS,
            ended_at_ms=FIXED_NOW_MS,
        )

    # Remaining order: p12(sp90) -> p13(sp80) -> p14/p15 tie (name asc).
    _add_relation(season_id, c1, p[12], "grudge")  # hand 13 -> nuofu
    _add_relation(season_id, c1, p[13], "bond")  # hand 14 -> tuojiadaikou
    _add_relation(season_id, p[13], p[14], "grudge")  # pair picked 14 & 15 -> mianzi
    _add_relation(season_id, c1, p[15], "grudge")  # hand 16 last -> dajiehe

    void_at = FIXED_NOW_MS + VOID_AFTER_MS
    trigger = void_at + 5000
    fixed_clock.set(trigger)
    _logout(app_client)
    body = _get_draft(app_client)
    assert body["status"] == "done"
    assert body["pick_no"] == 17
    assert body["version"] == 13  # seeded 12 + one advance
    assert body["current_captain_id"] is None

    picks = _pick_rows(period_id)
    assert len(picks) == 16
    auto_rows = [row for row in picks if row["pick_no"] >= 13]
    assert [row["player_id"] for row in auto_rows] == [p[12], p[13], p[14], p[15]]
    assert [row["sp"] for row in auto_rows] == [90, 80, 60, 60]
    assert all(row["selection_mode"] == "auto_timeout" for row in auto_rows)
    assert all(row["actor_id"] is None for row in auto_rows)
    assert all(row["captain_id"] == c1 for row in auto_rows)
    assert all(row["team_id"] == teams[1] for row in auto_rows)
    assert all(row["started_at_ms"] == void_at for row in auto_rows)
    assert all(row["ended_at_ms"] == void_at for row in auto_rows)

    events = _event_rows(period_id)
    assert [e["kind"] for e in events] == ["timeout_auto"] * 4
    assert [e["seq"] for e in events] == [1, 2, 3, 4]
    assert [e["pick_no"] for e in events] == [13, 14, 15, 16]
    assert all(e["from_captain_id"] == c1 and e["to_captain_id"] == c1 for e in events)
    assert all(e["occurred_at_ms"] == void_at for e in events)
    for event, expected_pid, expected_sp in zip(events, [p[12], p[13], p[14], p[15]], [90, 80, 60, 60]):
        detail = json.loads(event["detail"])
        assert detail["player_id"] == expected_pid
        assert detail["sp"] == expected_sp
        assert detail["seed_no"] == 1
        assert detail["reason"] == "remaining_all_owner"

    period = _rows("SELECT * FROM periods WHERE id = :p", {"p": period_id})[0]
    assert period["status"] == "drafted"
    assert period["drafted_at"] == _iso(void_at)
    status = _state_row(period_id)
    assert status["status"] == "done"
    assert status["current_pick_no"] == 17
    assert json.loads(status["pick_order"]) == order

    # team_sp: c1 = 30 + 290; others = captain_sp + 4*50.
    team_rows = _rows(
        "SELECT seed_no, team_sp FROM period_teams WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    assert [r["team_sp"] for r in team_rows] == [320, 232, 234, 236]

    # 5 title rows: nuofu(13), tuojiadaikou(14), mianzi(15), dajiehe(16), meiyingguo.
    ledger = _ledger_rows(period_id)
    rows = {row["event_key"]: row for row in ledger}
    assert set(rows) == {
        "p1:nuofu:%d:13" % c1,
        "p1:tuojiadaikou:%d:14" % c1,
        "p1:mianzi:%d:15" % c1,
        "p1:dajiehe:%d" % c1,
        "p1:meiyingguo:%d" % c1,
    }
    assert rows["p1:nuofu:%d:13" % c1]["delta"] == -3
    assert rows["p1:nuofu:%d:13" % c1]["pick_no"] == 13
    assert rows["p1:nuofu:%d:13" % c1]["counterpart_id"] == p[12]
    assert rows["p1:tuojiadaikou:%d:14" % c1]["delta"] == 1
    assert rows["p1:mianzi:%d:15" % c1]["delta"] == -3
    assert rows["p1:mianzi:%d:15" % c1]["counterpart_id"] == p[13]
    assert rows["p1:dajiehe:%d" % c1]["delta"] == 0
    assert rows["p1:dajiehe:%d" % c1]["pick_no"] == 16
    assert "p1:nuofu:%d:16" % c1 not in rows
    assert rows["p1:meiyingguo:%d" % c1]["delta"] == 0
    assert rows["p1:meiyingguo:%d" % c1]["pick_no"] is None
    assert all(row["player_id"] == c1 for row in ledger)
    assert all(row["board"] == "captain" for row in ledger)

    # Re-running completion (e.g. duplicate GET/poll) changes nothing.
    fixed_clock.set(trigger + 1000)
    before_updated = _state_row(period_id)["updated_at"]
    body = _get_draft(app_client)
    assert body["status"] == "done"
    assert _state_row(period_id)["updated_at"] == before_updated
    assert len(_ledger_rows(period_id)) == 5
    assert len(_event_rows(period_id)) == 4


def test_get_draft_ended_early_keeps_already_booked_titles(
    app_client, fixed_clock, fixed_rng, db_path
):
    # Titles booked at draft completion survive a later ended_early season.
    setup = _seed_draft()
    captains = setup["captains"]
    p = setup["pokemon"]
    period_id = setup["period_id"]
    season_id = setup["season_id"]
    _add_relation(season_id, captains[0], p[0], "grudge")
    t = FIXED_NOW_MS
    version = 0
    for k in range(1, 17):
        seed = SNAKE[k - 1]
        fixed_clock.set(t)
        body = _pick(app_client, captains[seed - 1], k, p[k - 1], version)
        version += 1
        t += 2100
    assert body["status"] == "done"
    assert len(_ledger_rows(period_id)) == 1  # nuofu for c1 pick 1

    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET status = 'ended_early' WHERE id = :s"),
            {"s": season_id},
        )
    _logout(app_client)
    body = _get_draft(app_client)
    assert body["status"] == "done"
    assert len(_ledger_rows(period_id)) == 1
    assert _ledger_rows(period_id)[0]["event_key"] == "p1:nuofu:%d:1" % captains[0]
