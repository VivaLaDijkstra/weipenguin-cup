"""Shared synthetic fixtures for P4 settlement / standings / reporting tests.

All names, ids and scores are synthetic; every test runs on the isolated temp
SQLite DB and frozen clock from ``tests/conftest.py``.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from app import clock, db, session
from app.services import bracket as bracket_service
from app.services import draft as draft_service

FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z
DAY_MS = 24 * 60 * 60 * 1000
SNAKE = [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]
_LEDGER_SEQ = 0


def iso(ms: int) -> str:
    return bracket_service._iso_from_ms(int(ms))


def rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def add_player(
    nickname: str,
    *,
    mmr: int = 5000,
    willing: int = 0,
    status: str = "registered",
    positions: str = "1,2,3,4,5",
    steam: str | None = None,
    wechat: str | None = None,
    intro: str = "",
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
                    "VALUES (:nick, 'scrypt$aa$bb', :mmr, :steam, :wechat, :positions, "
                    "        :intro, :willing, :status, :anon, :at, :at) RETURNING id"
                ),
                {
                    "nick": nickname,
                    "mmr": int(mmr),
                    "steam": steam or "98765000001",
                    "wechat": wechat,
                    "positions": positions,
                    "intro": intro,
                    "willing": willing,
                    "status": status,
                    "anon": anonymized_at,
                    "at": iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def create_season(
    status: str = "ongoing",
    *,
    name: str = "P4赛季",
    periods_total: int = 4,
    league_url: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons "
                    "  (name, status, periods_total, league_url, created_at) "
                    "VALUES (:name, :status, :total, :url, :at) RETURNING id"
                ),
                {
                    "name": name,
                    "status": status,
                    "total": int(periods_total),
                    "url": league_url,
                    "at": iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def add_relation(
    season_id: int,
    a: int,
    b: int,
    *,
    kind: str = "grudge",
    origin: str | None = None,
    a_fill: str | None = None,
    b_fill: str | None = None,
) -> int:
    """Insert an established ``season_relations`` row (ordered player_a < player_b)."""
    if kind == "bond":
        if a_fill is None and b_fill is None:
            a_fill, b_fill = "ally", "ally"
            origin = origin or "mutual_ally"
    else:
        if a_fill is None and b_fill is None:
            a_fill, b_fill = "rival", "rival"
            origin = origin or "mutual_rival"
    a_fill = a_fill or ("ally" if kind == "bond" else "rival")
    b_fill = b_fill or ("ally" if kind == "bond" else "rival")
    if origin is None:
        origin = "mixed" if a_fill != b_fill else (
            "mutual_ally" if kind == "bond" else "mutual_rival"
        )
    if a > b:
        a, b = b, a
        a_fill, b_fill = b_fill, a_fill
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO season_relations "
                    "  (season_id, player_a, player_b, kind, origin, a_fill, b_fill, resolved_at) "
                    "VALUES (:sid, :a, :b, :kind, :origin, :af, :bf, :at) RETURNING id"
                ),
                {
                    "sid": int(season_id),
                    "a": int(a),
                    "b": int(b),
                    "kind": kind,
                    "origin": origin,
                    "af": a_fill,
                    "bf": b_fill,
                    "at": iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def _resolve_ref(scene: dict[str, Any], ref: Any) -> int:
    if isinstance(ref, int):
        return int(ref)
    kind, index = ref
    index = int(index)
    if kind == "c":
        return int(scene["captains"][index])
    if kind == "p":
        return int(scene["pokemon"][index])
    if kind == "e":
        return int(scene["extras"][index])
    raise ValueError(f"unknown ref {ref!r}")


def seed_scene(
    *,
    season_status: str = "ongoing",
    periods_total: int = 4,
    period_no: int = 1,
    period_status: str = "drafting",
    captain_sp: tuple[int, ...] = (10, 10, 10, 10),
    pokemon_sp: list[int] | None = None,
    team_sp: tuple[int, ...] | None = None,
    pick_players: list[int] | None = None,
    relation_specs: list[tuple[Any, Any, str]] | None = None,
    extra_count: int = 6,
    finalize: bool = True,
    create_matches: bool = False,
    completed_ms: int = FIXED_NOW_MS,
    season_name: str = "P4赛季",
    with_draft_state: bool = True,
) -> dict[str, Any]:
    """Seed season/captains/roster/teams/draft picks (optionally finalize draft).

    Default team assignment follows the snake draft over ``pick_players``.
    Relation specs reference ``("c", cap_idx)``, ``("p", poke_idx)``,
    ``("e", extra_idx)`` or raw player ids.
    """
    assert len(captain_sp) == 4
    pokemon_sp = list(pokemon_sp) if pokemon_sp is not None else [10] * 16
    assert len(pokemon_sp) == 16
    pick_players = list(pick_players) if pick_players is not None else list(range(16))
    assert len(pick_players) == 16
    season_id = create_season(
        season_status, name=season_name, periods_total=periods_total
    )
    captains = [
        add_player(
            f"话事人{i + 1:02d}",
            mmr=int(captain_sp[i]) * 100,
            willing=1,
            positions="1,2,3",
            steam=f"98765100{i + 1:02d}",
            wechat=f"wx_cap_{i + 1}",
            intro=f"话事人介绍{i + 1}",
        )
        for i in range(4)
    ]
    pokemon = [
        add_player(
            f"宝可梦{i + 1:02d}",
            mmr=int(pokemon_sp[i]) * 100,
            positions="1,2,3,4,5",
            steam=f"98765200{i + 1:02d}",
            wechat=f"wx_poke_{i + 1}",
            intro=f"宝可梦介绍{i + 1}",
        )
        for i in range(16)
    ]
    extras = [
        add_player(
            f"路人{i + 1:02d}",
            mmr=4500,
            steam=f"98765300{i + 1:02d}",
            wechat=f"wx_extra_{i + 1}",
            intro="池外玩家",
        )
        for i in range(extra_count)
    ]
    scene: dict[str, Any] = {
        "season_id": season_id,
        "captains": captains,
        "pokemon": pokemon,
        "extras": extras,
        "captain_sp": list(captain_sp),
        "pokemon_sp": pokemon_sp,
        "pick_players": pick_players,
        "completed_ms": int(completed_ms),
    }
    picks = []
    for idx, seed in enumerate(SNAKE):
        pick_no = idx + 1
        poke_idx = pick_players[idx]
        picks.append(
            {
                "pick_no": pick_no,
                "team_seed": seed,
                "team_id": None,
                "captain_id": captains[seed - 1],
                "player_id": pokemon[poke_idx],
                "sp": int(pokemon_sp[poke_idx]),
            }
        )
    computed_team_sp: dict[int, int] = {}
    for seed in range(1, 5):
        total = int(captain_sp[seed - 1]) + sum(
            pick["sp"] for pick in picks if pick["team_seed"] == seed
        )
        computed_team_sp[seed] = total
    if team_sp is not None:
        assert len(team_sp) == 4
        computed_team_sp = {
            seed: int(team_sp[seed - 1]) for seed in range(1, 5)
        }
    initial_status = "drafting" if finalize else period_status
    drafted_at = None
    settled_at = None
    if not finalize:
        if period_status in ("drafted", "settled"):
            drafted_at = iso(completed_ms)
        if period_status == "settled":
            settled_at = iso(completed_ms + 1000)
    with db.write_connect() as conn:
        for idx, cid in enumerate(captains, start=1):
            conn.execute(
                text(
                    "INSERT INTO season_captains "
                    "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
                    "VALUES (:sid, :pid, :seed, 'main', 'active', :at)"
                ),
                {"sid": season_id, "pid": cid, "seed": idx, "at": iso(FIXED_NOW_MS)},
            )
        period_id = int(
            conn.execute(
                text(
                    "INSERT INTO periods "
                    "  (season_id, period_no, status, draft_started_at, drafted_at, "
                    "   settled_at, created_at) "
                    "VALUES (:sid, :no, :status, :started, :drafted, :settled, :at) "
                    "RETURNING id"
                ),
                {
                    "sid": season_id,
                    "no": int(period_no),
                    "status": initial_status,
                    "started": iso(completed_ms)
                    if initial_status in ("drafting", "drafted", "settled")
                    else None,
                    "drafted": drafted_at,
                    "settled": settled_at,
                    "at": iso(FIXED_NOW_MS),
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
                {"pid": period_id, "cid": cid, "seed": idx, "at": iso(FIXED_NOW_MS)},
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
        for seed in range(1, 5):
            teams[seed] = int(
                conn.execute(
                    text(
                        "INSERT INTO period_teams "
                        "  (period_id, seed_no, captain_id, team_sp) "
                        "VALUES (:pid, :seed, :cid, :sp) RETURNING id"
                    ),
                    {
                        "pid": period_id,
                        "seed": seed,
                        "cid": captains[seed - 1],
                        "sp": computed_team_sp[seed],
                    },
                ).scalar_one()
            )
        for pick in picks:
            pick["team_id"] = teams[pick["team_seed"]]
            conn.execute(
                text(
                    "INSERT INTO draft_picks "
                    "  (period_id, pick_no, round_no, team_id, captain_id, actor_id, "
                    "   player_id, selection_mode, sp, started_at_ms, ended_at_ms) "
                    "VALUES (:pid, :pick_no, :round_no, :team_id, :captain_id, "
                    "        :captain_id, :player_id, 'manual', :sp, :started, :ended)"
                ),
                {
                    "pid": period_id,
                    "pick_no": pick["pick_no"],
                    "round_no": (pick["pick_no"] - 1) // 4 + 1,
                    "team_id": pick["team_id"],
                    "captain_id": pick["captain_id"],
                    "player_id": pick["player_id"],
                    "sp": pick["sp"],
                    "started": int(completed_ms),
                    "ended": int(completed_ms),
                },
            )
        if with_draft_state:
            conn.execute(
                text(
                    "INSERT INTO draft_state "
                    "  (period_id, status, pick_order, current_pick_no, "
                    "   turn_started_at_ms, turn_void_at_ms, version, updated_at) "
                    "VALUES (:pid, 'running', :order, 1, :started, :void_at, 0, :at)"
                ),
                {
                    "pid": period_id,
                    "order": json.dumps(SNAKE),
                    "started": int(completed_ms),
                    "void_at": int(completed_ms) + 61_500,
                    "at": iso(completed_ms),
                },
            )
    scene.update(
        {
            "period_id": period_id,
            "period_no": int(period_no),
            "teams": teams,
            "picks": picks,
        }
    )
    for spec in relation_specs or ():
        a_ref, b_ref, kind = spec
        add_relation(
            season_id,
            _resolve_ref(scene, a_ref),
            _resolve_ref(scene, b_ref),
            kind=kind,
        )
    if finalize:
        with db.write_connect() as conn:
            ctx = draft_service.load_context(conn, lock=True)
            draft_service.start_turn(conn, ctx, 17, int(completed_ms))
    elif create_matches and period_status in ("drafted", "settled"):
        with db.write_connect() as conn:
            bracket_service.create_pairings_and_matches(
                conn, period_id, computed_at=iso(completed_ms)
            )
    matches = rows(
        "SELECT * FROM period_matches WHERE period_id = :pid "
        " ORDER BY CASE stage WHEN 'semi' THEN 0 ELSE 1 END, slot, id",
        {"pid": period_id},
    )
    scene["matches"] = {
        (m["stage"], int(m["slot"])): int(m["id"]) for m in matches
    }
    scene["match_ids"] = [int(m["id"]) for m in matches]
    scene["match_rows"] = matches
    return scene


def add_period(
    scene: dict[str, Any],
    *,
    period_no: int = 2,
    completed_ms: int | None = None,
    pick_players: list[int] | None = None,
    finalize: bool = True,
    period_status: str = "drafting",
    with_draft_state: bool = True,
) -> dict[str, Any]:
    """Add another period for the same season/players (reuses captains/pokemon)."""
    completed = int(scene["completed_ms"] if completed_ms is None else completed_ms)
    pokemon = scene["pokemon"]
    captains = scene["captains"]
    pokemon_sp = scene["pokemon_sp"]
    pick_players = (
        list(scene["pick_players"]) if pick_players is None else list(pick_players)
    )
    picks = []
    for idx, seed in enumerate(SNAKE):
        pick_no = idx + 1
        poke_idx = pick_players[idx]
        picks.append(
            {
                "pick_no": pick_no,
                "team_seed": seed,
                "captain_id": captains[seed - 1],
                "player_id": pokemon[poke_idx],
                "sp": int(pokemon_sp[poke_idx]),
            }
        )
    initial_status = period_status if not finalize else "drafting"
    drafted_at = iso(completed) if (not finalize and period_status in ("drafted", "settled")) else None
    with db.write_connect() as conn:
        period_id = int(
            conn.execute(
                text(
                    "INSERT INTO periods "
                    "  (season_id, period_no, status, draft_started_at, drafted_at, "
                    "   created_at) "
                    "VALUES (:sid, :no, :status, :started, :drafted, :at) RETURNING id"
                ),
                {
                    "sid": int(scene["season_id"]),
                    "no": int(period_no),
                    "status": initial_status,
                    "started": iso(completed),
                    "drafted": drafted_at,
                    "at": iso(completed),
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
                {"pid": period_id, "cid": cid, "seed": idx, "at": iso(completed)},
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
                    "mmr": int(scene["captain_sp"][idx - 1]) * 100,
                    "sp": int(scene["captain_sp"][idx - 1]),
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
                    "mmr": int(scene["pokemon_sp"][idx - 1]) * 100,
                    "sp": int(scene["pokemon_sp"][idx - 1]),
                },
            )
        teams: dict[int, int] = {}
        for seed in range(1, 5):
            total = int(scene["captain_sp"][seed - 1]) + sum(
                pick["sp"] for pick in picks if pick["team_seed"] == seed
            )
            teams[seed] = int(
                conn.execute(
                    text(
                        "INSERT INTO period_teams "
                        "  (period_id, seed_no, captain_id, team_sp) "
                        "VALUES (:pid, :seed, :cid, :sp) RETURNING id"
                    ),
                    {
                        "pid": period_id,
                        "seed": seed,
                        "cid": captains[seed - 1],
                        "sp": total,
                    },
                ).scalar_one()
            )
        for pick in picks:
            pick["team_id"] = teams[pick["team_seed"]]
            conn.execute(
                text(
                    "INSERT INTO draft_picks "
                    "  (period_id, pick_no, round_no, team_id, captain_id, actor_id, "
                    "   player_id, selection_mode, sp, started_at_ms, ended_at_ms) "
                    "VALUES (:pid, :pick_no, :round_no, :team_id, :captain_id, "
                    "        :captain_id, :player_id, 'manual', :sp, :started, :ended)"
                ),
                {
                    "pid": period_id,
                    "pick_no": pick["pick_no"],
                    "round_no": (pick["pick_no"] - 1) // 4 + 1,
                    "team_id": pick["team_id"],
                    "captain_id": pick["captain_id"],
                    "player_id": pick["player_id"],
                    "sp": pick["sp"],
                    "started": completed,
                    "ended": completed,
                },
            )
        if with_draft_state:
            conn.execute(
                text(
                    "INSERT INTO draft_state "
                    "  (period_id, status, pick_order, current_pick_no, "
                    "   turn_started_at_ms, turn_void_at_ms, version, updated_at) "
                    "VALUES (:pid, 'running', :order, 1, :started, :void_at, 0, :at)"
                ),
                {
                    "pid": period_id,
                    "order": json.dumps(SNAKE),
                    "started": completed,
                    "void_at": completed + 61_500,
                    "at": iso(completed),
                },
            )
    if finalize:
        with db.write_connect() as conn:
            ctx = draft_service.load_context(conn, lock=True)
            draft_service.start_turn(conn, ctx, 17, completed)
    matches = rows(
        "SELECT * FROM period_matches WHERE period_id = :pid "
        " ORDER BY CASE stage WHEN 'semi' THEN 0 ELSE 1 END, slot, id",
        {"pid": period_id},
    )
    return {
        "period_id": period_id,
        "period_no": int(period_no),
        "teams": teams,
        "picks": picks,
        "completed_ms": completed,
        "matches": {(m["stage"], int(m["slot"])): int(m["id"]) for m in matches},
        "match_ids": [int(m["id"]) for m in matches],
        "match_rows": matches,
    }


def ops_login(client) -> str:
    with db.write_connect() as conn:
        token = session.issue_ops_session(conn, now_ms=clock.now_ms())
    client.cookies.clear()
    client.cookies.set(session.OPS_SESSION_COOKIE, token, path="/")
    return token


def post_result(
    client,
    match_id: int,
    winner_team: int | None,
    *,
    status: str = "done",
    played_at: Any = None,
    score_a: int | None = None,
    score_b: int | None = None,
    note: str | None = None,
    expect: int = 200,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {"status": status}
    if status in ("done", "forfeit"):
        body["winner_team"] = int(winner_team) if winner_team is not None else None
    if played_at is not None:
        body["played_at"] = played_at
    if score_a is not None:
        body["score_a"] = score_a
    if score_b is not None:
        body["score_b"] = score_b
    if note is not None:
        body["note"] = note
    resp = client.post(
        f"/api/ops/matches/{match_id}/result",
        json=body,
        headers=headers or {},
    )
    assert resp.status_code == expect, f"{resp.status_code} {resp.text}"
    return resp.json()


def settle(
    client,
    period_id: int,
    *,
    confirm: bool | None = None,
    expect: int = 200,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    if confirm is None:
        resp = client.post(
            f"/api/ops/periods/{period_id}/settle", headers=headers or {}
        )
    else:
        resp = client.post(
            f"/api/ops/periods/{period_id}/settle",
            json={"confirm": bool(confirm)},
            headers=headers or {},
        )
    assert resp.status_code == expect, f"{resp.status_code} {resp.text}"
    return resp.json()


def insert_ledger(
    season_id: int,
    period_id: int | None,
    player_id: int,
    title_code: str,
    delta: int,
    *,
    board: str | None = "captain",
    counterpart_id: int | None = None,
    match_id: int | None = None,
    pick_no: int | None = None,
    event_key: str | None = None,
    note: str | None = None,
    created_at: str | None = None,
) -> int:
    global _LEDGER_SEQ
    _LEDGER_SEQ += 1
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO points_ledger "
                    "  (season_id, period_id, player_id, title_code, delta, board, "
                    "   counterpart_id, match_id, pick_no, event_key, note, created_at) "
                    "VALUES (:sid, :pid, :player_id, :title, :delta, :board, "
                    "        :counterpart, :match_id, :pick_no, :key, :note, :at) "
                    "RETURNING id"
                ),
                {
                    "sid": int(season_id),
                    "pid": int(period_id) if period_id is not None else None,
                    "player_id": int(player_id),
                    "title": title_code,
                    "delta": int(delta),
                    "board": board,
                    "counterpart": counterpart_id,
                    "match_id": match_id,
                    "pick_no": pick_no,
                    "key": event_key or f"test:{season_id}:{player_id}:{title_code}:{delta}:{_LEDGER_SEQ}",
                    "note": note,
                    "at": created_at or clock.db_now(),
                },
            ).scalar_one()
        )


def ledger_rows(*, season_id: int | None = None, period_id: int | None = None) -> list[dict[str, Any]]:
    clauses = []
    params: dict[str, Any] = {}
    if season_id is not None:
        clauses.append("season_id = :sid")
        params["sid"] = int(season_id)
    if period_id is not None:
        clauses.append("period_id = :pid")
        params["pid"] = int(period_id)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    return rows(f"SELECT * FROM points_ledger{where} ORDER BY id", params)
