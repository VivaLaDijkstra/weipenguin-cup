"""P3-A / P3-B tests: BT pairings, bracket read model, match result recording.

Covers FR-6.1/6.2/6.3, FR-7.2, TC-20, TC-29, TC-30, TC-36: exact Fraction BT
expectations, verifiable random tie-breaks, draft-completion auto-creation
(idempotent), GET /api/bracket (including empty states and privacy),
result validation, semi → final backfill/clearing, played_at parsing/range/
re-record rules, settled/terminal guards, audit and ops auth/same-origin.

All data is synthetic; every test uses the isolated temp SQLite DB, frozen
clock and fixed RNG from tests/conftest.py.
"""
from __future__ import annotations

import json
from fractions import Fraction
from typing import Any

import pytest
from sqlalchemy import text

from app import clock, db, rng, session
from app.services import bracket as bracket_service
from app.services import draft as draft_service
from app.services import scoring

FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z (matches conftest)
DAY_MS = 24 * 60 * 60 * 1000
SNAKE = [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]


# ---------------------------------------------------------------------------
# DB / HTTP helpers
# ---------------------------------------------------------------------------


def _iso(ms: int) -> str:
    return bracket_service._iso_from_ms(ms)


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
    willing: int = 0,
    status: str = "registered",
    positions: str = "1,2,3,4,5",
    intro: str = "",
    steam: str | None = None,
    wechat: str | None = None,
    password_hash: str = "scrypt$aa$bb",
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO players "
                    "  (nickname, password_hash, mmr, steam_friend_code, wechat_nick, "
                    "   positions, intro, willing_captain, status, created_at, updated_at) "
                    "VALUES (:nick, :pw, :mmr, :steam, :wechat, :positions, :intro, "
                    "        :willing, :status, :at, :at) RETURNING id"
                ),
                {
                    "nick": nickname,
                    "pw": password_hash,
                    "mmr": mmr,
                    "steam": steam or "98765000001",
                    "wechat": wechat,
                    "positions": positions,
                    "intro": intro,
                    "willing": willing,
                    "status": status,
                    "at": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def _create_season(
    status: str = "ongoing",
    name: str = "S1",
    league_url: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons (name, status, periods_total, league_url, created_at) "
                    "VALUES (:name, :status, 4, :league_url, :created_at) RETURNING id"
                ),
                {
                    "name": name,
                    "status": status,
                    "league_url": league_url,
                    "created_at": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def _seed_draft_setup(
    *,
    season_status: str = "ongoing",
    period_status: str = "drafting",
    captain_sp: tuple[int, ...] = (10, 20, 30, 40),
    pokemon_sp: list[int] | None = None,
    extra_players: int = 0,
    with_draft_state: bool = True,
    draft_status: str = "running",
    period_no: int = 1,
    start_ms: int = FIXED_NOW_MS,
    drafted_at: str | None = None,
    team_sp: tuple[int, ...] | None = None,
    league_url: str | None = None,
    nickname_suffix: str = "",
) -> dict[str, Any]:
    """Seed season + 4 captains + 16 pokemon (+ extras), period, teams, roster."""
    assert len(captain_sp) == 4
    if pokemon_sp is None:
        pokemon_sp = [10] * 16
    assert len(pokemon_sp) == 16
    season_id = _create_season(
        status=season_status, name=f"P3-{period_no}{nickname_suffix}", league_url=league_url
    )
    captains = [
        _add_player(
            f"话事人{i + 1:02d}{nickname_suffix}",
            mmr=int(captain_sp[i]) * 100,
            willing=1,
            positions="1,2,3",
            intro=f"话事人介绍{i + 1}",
            steam=f"98765100{i + 1:02d}",
            wechat=f"wx_cap_{i + 1}",
        )
        for i in range(4)
    ]
    pokemon = [
        _add_player(
            f"宝可梦{i + 1:02d}{nickname_suffix}",
            mmr=int(pokemon_sp[i]) * 100,
            positions="1,2,3,4,5",
            intro=f"宝可梦介绍{i + 1}",
            steam=f"98765200{i + 1:02d}",
            wechat=f"wx_poke_{i + 1}",
        )
        for i in range(16)
    ]
    extras = [
        _add_player(
            f"路人{i + 1:02d}{nickname_suffix}",
            mmr=4500,
            intro="池外玩家",
            steam=f"98765300{i + 1:02d}",
            wechat=f"wx_extra_{i + 1}",
        )
        for i in range(extra_players)
    ]
    drafted_at_value = drafted_at
    if drafted_at_value is None and period_status in ("drafted", "settled"):
        drafted_at_value = _iso(start_ms)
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
                    "  (season_id, period_no, status, draft_started_at, drafted_at, "
                    "   settled_at, created_at) "
                    "VALUES (:sid, :no, :status, :started_at, :drafted_at, "
                    "        :settled_at, :created_at) RETURNING id"
                ),
                {
                    "sid": season_id,
                    "no": period_no,
                    "status": period_status,
                    "started_at": (
                        _iso(start_ms)
                        if period_status in ("drafting", "drafted", "settled")
                        else None
                    ),
                    "drafted_at": drafted_at_value,
                    "settled_at": (
                        _iso(start_ms) if period_status == "settled" else None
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
            sp_value = None
            if team_sp is not None:
                sp_value = int(team_sp[idx - 1])
            teams[idx] = int(
                conn.execute(
                    text(
                        "INSERT INTO period_teams "
                        "  (period_id, seed_no, captain_id, team_sp) "
                        "VALUES (:pid, :seed, :cid, :sp) RETURNING id"
                    ),
                    {"pid": period_id, "seed": idx, "cid": cid, "sp": sp_value},
                ).scalar_one()
            )
        if with_draft_state:
            conn.execute(
                text(
                    "INSERT INTO draft_state "
                    "  (period_id, status, pick_order, current_pick_no, "
                    "   turn_started_at_ms, turn_void_at_ms, version, updated_at) "
                    "VALUES (:pid, :status, :order, 1, :started, :void_at, 0, :updated_at)"
                ),
                {
                    "pid": period_id,
                    "status": draft_status,
                    "order": json.dumps(SNAKE),
                    "started": start_ms,
                    "void_at": start_ms + 61_500,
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
    season_id: int,
    a: int,
    b: int,
    *,
    kind: str = "grudge",
    origin: str | None = None,
) -> None:
    lo, hi = (a, b) if a < b else (b, a)
    if kind == "bond":
        default_origin, a_fill, b_fill = "mutual_ally", "ally", "ally"
    elif origin == "mixed":
        default_origin, a_fill, b_fill = "mixed", "rival", "ally"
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


def _insert_snake_picks(setup: dict[str, Any]) -> None:
    """Insert the 16 snake picks for the seeded pokemon (pick k -> SNAKE[k-1])."""
    pokemon_sp = setup["pokemon_sp"]
    with db.write_connect() as conn:
        for idx, seed in enumerate(SNAKE):
            pick_no = idx + 1
            team_id = setup["teams"][seed]
            captain_id = setup["captains"][seed - 1]
            player_id = setup["pokemon"][idx]
            conn.execute(
                text(
                    "INSERT INTO draft_picks "
                    "  (period_id, pick_no, round_no, team_id, captain_id, actor_id, "
                    "   player_id, selection_mode, sp, started_at_ms, ended_at_ms) "
                    "VALUES (:pid, :pick_no, :round_no, :team_id, :captain_id, "
                    "        :actor_id, :player_id, 'manual', :sp, :started, :ended)"
                ),
                {
                    "pid": setup["period_id"],
                    "pick_no": pick_no,
                    "round_no": scoring.round_no(pick_no),
                    "team_id": team_id,
                    "captain_id": captain_id,
                    "actor_id": captain_id,
                    "player_id": player_id,
                    "sp": int(pokemon_sp[idx]),
                    "started": setup["start_ms"],
                    "ended": setup["start_ms"],
                },
            )


def _finalize(setup: dict[str, Any], completed_ms: int = FIXED_NOW_MS) -> None:
    with db.write_connect() as conn:
        ctx = draft_service.load_context(conn, lock=True)
        draft_service.start_turn(conn, ctx, 17, completed_ms)


def _finalize_scene(
    *,
    captain_sp: tuple[int, ...] = (10, 5, 5, 10),
    pokemon_sp: list[int] | None = None,
    relations: list[tuple[int, int, str]] | None = None,
    completed_ms: int = FIXED_NOW_MS,
    league_url: str | None = None,
) -> dict[str, Any]:
    """Full draft → finalize scene with team SP [100,50,50,100] by default."""
    if pokemon_sp is None:
        pokemon_sp = [
            25, 15, 15, 25, 25, 10, 10, 25,
            20, 10, 10, 20, 20, 10, 10, 20,
        ]
    setup = _seed_draft_setup(
        captain_sp=captain_sp,
        pokemon_sp=pokemon_sp,
        extra_players=2,
        league_url=league_url,
    )
    _insert_snake_picks(setup)
    for a, b, kind in relations or []:
        _add_relation(setup["season_id"], a, b, kind=kind)
    _finalize(setup, completed_ms)
    return setup


def _seed_result_scene(
    *,
    team_sp: tuple[int, ...] = (100, 90, 80, 70),
    drafted_at_ms: int = FIXED_NOW_MS - 3_600_000,
    season_status: str = "ongoing",
    period_status: str = "drafted",
    extra_players: int = 6,
    create_matches: bool = True,
) -> dict[str, Any]:
    """Minimal drafted scene with pairings/matches created (no draft picks)."""
    setup = _seed_draft_setup(
        season_status=season_status,
        period_status=period_status,
        team_sp=team_sp if period_status in ("drafted", "settled") else None,
        drafted_at=_iso(drafted_at_ms),
        with_draft_state=False,
        extra_players=extra_players,
    )
    setup["drafted_at_ms"] = drafted_at_ms
    if create_matches and period_status == "drafted":
        with db.write_connect() as conn:
            bracket_service.create_pairings_and_matches(
                conn, setup["period_id"], computed_at=_iso(drafted_at_ms)
            )
    setup["matches"] = _match_rows(setup["period_id"])
    return setup


def _match_rows(period_id: int) -> list[dict[str, Any]]:
    return _rows(
        "SELECT * FROM period_matches WHERE period_id = :p "
        " ORDER BY CASE stage WHEN 'semi' THEN 0 ELSE 1 END, slot, id",
        {"p": period_id},
    )


def _ops_login(client) -> str:
    with db.write_connect() as conn:
        token = session.issue_ops_session(conn, now_ms=clock.now_ms())
    client.cookies.clear()
    client.cookies.set(session.OPS_SESSION_COOKIE, token, path="/")
    return token


def _post_result(
    client,
    match_id: int,
    body: dict[str, Any],
    *,
    expect: int = 200,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    resp = client.post(
        f"/api/ops/matches/{match_id}/result", json=body, headers=headers or {}
    )
    assert resp.status_code == expect, f"{resp.status_code} {resp.text}"
    return resp.json()


def _get_bracket(client) -> dict[str, Any]:
    resp = client.get("/api/bracket")
    assert resp.status_code == 200, resp.text
    return resp.json()


def _collect_keys(value: Any, out: set[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            out.add(str(key))
            _collect_keys(item, out)
    elif isinstance(value, list):
        for item in value:
            _collect_keys(item, out)


def _audit_rows(action: str) -> list[dict[str, Any]]:
    rows = _rows(
        "SELECT * FROM audit_logs WHERE action = :action ORDER BY id",
        {"action": action},
    )
    for row in rows:
        row["payload"] = json.loads(row["payload"]) if row["payload"] else None
    return rows


# ---------------------------------------------------------------------------
# Pure BT pairing logic (TC-20)
# ---------------------------------------------------------------------------


def test_compute_pairings_exact_expected_and_unique_max():
    calls: list[int] = []

    def lot_fn() -> int:
        calls.append(1)
        return 0

    result = bracket_service.compute_pairings(
        {1: 100, 2: 50, 3: 50, 4: 100}, [(1, 3)], lot_fn=lot_fn
    )
    schemes = result["schemes"]
    assert [s["scheme_no"] for s in schemes] == [1, 2, 3]
    assert [s["pairs"] for s in schemes] == [
        [[1, 2], [3, 4]],
        [[1, 3], [2, 4]],
        [[1, 4], [2, 3]],
    ]
    # Scheme 1: 1 & 3 in different semis: 2/3 * 1/3 = 2/9.
    # Scheme 2: 1 vs 3 directly -> 1.
    # Scheme 3: 1/2 * 1/2 = 1/4.
    assert [s["expected"] for s in schemes] == ["2/9", "1/1", "1/4"]
    assert [s["expected_fraction"] for s in schemes] == [
        Fraction(2, 9),
        Fraction(1, 1),
        Fraction(1, 4),
    ]
    assert result["chosen_scheme_no"] == 2
    assert result["random_lot"] is None
    assert [s["chosen"] for s in schemes] == [False, True, False]
    assert all(s["random_lot"] is None for s in schemes)
    assert calls == []  # unique max must not consume RNG


def test_compute_pairings_all_zero_no_grudge_random_tie_reviewable():
    drawn: list[int] = []
    seq = [11, 3, 7]

    def lot_fn() -> int:
        value = seq[len(drawn)]
        drawn.append(value)
        return value

    result = bracket_service.compute_pairings(
        {1: 100, 2: 50, 3: 50, 4: 100}, [], lot_fn=lot_fn
    )
    assert [s["expected"] for s in result["schemes"]] == ["0/1", "0/1", "0/1"]
    assert drawn == [11, 3, 7]  # one lot per tied scheme, ascending scheme_no
    assert result["chosen_scheme_no"] == 2  # smallest lot (3) wins
    lot_record = result["random_lot"]
    assert lot_record == {
        "method": "lot",
        "rule": "min_lot",
        "tied_schemes": [1, 2, 3],
        "lots": {"1": 11, "2": 3, "3": 7},
        "chosen_scheme_no": 2,
    }
    assert [s["chosen"] for s in result["schemes"]] == [False, True, False]
    chosen_entry = result["schemes"][1]
    assert chosen_entry["random_lot"] == lot_record
    assert result["schemes"][0]["random_lot"] is None
    assert result["schemes"][2]["random_lot"] is None


def test_compute_pairings_same_team_ignored_and_zero_sp_degenerate():
    # Same-team grudge pair contributes 0 to every scheme -> all tied at 0.
    tied = bracket_service.compute_pairings([100, 50, 50, 100], [(2, 2)])
    assert [s["expected"] for s in tied["schemes"]] == ["0/1", "0/1", "0/1"]
    assert tied["random_lot"] is not None

    # All-zero SP degenerates to p_win = 1/2; same-semi pair still gives 1.
    degenerate = bracket_service.compute_pairings([0, 0, 0, 0], [(1, 2)])
    assert [s["expected"] for s in degenerate["schemes"]] == [
        "1/1",
        "1/4",
        "1/4",
    ]
    assert degenerate["chosen_scheme_no"] == 1
    assert degenerate["random_lot"] is None


def test_compute_pairings_multiple_grudges_sum_and_exact_comparison():
    team_sp = [100, 50, 50, 100]
    pairs = [(1, 3), (2, 4)]
    expected = scoring.bt_expected(team_sp, pairs)
    result = bracket_service.compute_pairings(team_sp, pairs)
    assert [s["expected_fraction"] for s in result["schemes"]] == expected
    # (1,3) and (2,4): in each scheme one pair meets directly and one is split:
    # S1: (1,3) split = 2/3*1/3 = 2/9, (2,4) split = 1/3*2/3 = 2/9 -> 4/9
    # S2: (1,3) direct = 1, (2,4) direct = 1 -> 2/1
    # S3: (1,3) split = 1/2*1/2 = 1/4, (2,4) split = 1/2*1/2 = 1/4 -> 1/2
    assert [s["expected"] for s in result["schemes"]] == [
        "4/9",
        "2/1",
        "1/2",
    ]
    assert result["chosen_scheme_no"] == 2
    # Duplicate input pairs count independently (matches bt_expected).
    dup = bracket_service.compute_pairings(team_sp, [(1, 3), (3, 1)])
    assert [s["expected"] for s in dup["schemes"]] == [
        "4/9",
        "2/1",
        "1/2",
    ]


def test_grudge_seed_pairs_maps_players_and_includes_mixed():
    relations = [
        {"player_a": 1, "player_b": 2, "kind": "grudge", "origin": "mixed"},
        {"player_a": 3, "player_b": 4, "kind": "bond", "origin": "mutual_ally"},
        {"player_a": 5, "player_b": 6, "kind": "grudge", "origin": "mutual_rival"},
        {"player_a": 7, "player_b": 8, "kind": "grudge", "origin": "mutual_rival"},
    ]
    player_team_seed = {1: 1, 2: 3, 3: 1, 4: 2, 5: 2, 6: 4}
    pairs = bracket_service.grudge_seed_pairs(relations, player_team_seed)
    # mixed grudge maps (1,3); bond ignored; unresolved/unmapped (7,8) skipped.
    assert pairs == [(1, 3), (2, 4)]


# ---------------------------------------------------------------------------
# Draft completion → pairings + match tree (TC-18/TC-20)
# ---------------------------------------------------------------------------


def test_finalize_creates_pairings_and_matches_idempotently(
    app_client, fixed_clock, fixed_rng, db_path
):
    # Team SP = [100, 50, 50, 100]; grudge between seed 1 (captain 0) and
    # seed 3 (captain 2) -> scheme 2 (1v3, 2v4) wins with expectation 1.
    pokemon_sp = [
        25, 15, 15, 25, 25, 10, 10, 25,
        20, 10, 10, 20, 20, 10, 10, 20,
    ]
    setup = _seed_draft_setup(
        captain_sp=(10, 5, 5, 10),
        pokemon_sp=pokemon_sp,
        extra_players=2,
        league_url="https://league.example.invalid/s1",
    )
    period_id = setup["period_id"]
    season_id = setup["season_id"]
    captains = setup["captains"]
    teams = setup["teams"]
    _insert_snake_picks(setup)
    _add_relation(season_id, captains[0], captains[2], kind="grudge")
    completed_ms = FIXED_NOW_MS + 30_000
    _finalize(setup, completed_ms)

    team_sp_rows = _rows(
        "SELECT seed_no, team_sp FROM period_teams WHERE period_id = :p ORDER BY seed_no",
        {"p": period_id},
    )
    assert [r["team_sp"] for r in team_sp_rows] == [100, 50, 50, 100]

    pairings = _rows(
        "SELECT * FROM period_pairings WHERE period_id = :p ORDER BY scheme_no",
        {"p": period_id},
    )
    assert len(pairings) == 3
    assert [r["scheme_no"] for r in pairings] == [1, 2, 3]
    assert [r["expected"] for r in pairings] == ["2/9", "1/1", "1/4"]
    assert [r["chosen"] for r in pairings] == [0, 1, 0]
    assert [json.loads(r["pairs"]) for r in pairings] == [
        [[1, 2], [3, 4]],
        [[1, 3], [2, 4]],
        [[1, 4], [2, 3]],
    ]
    assert all(r["random_lot"] is None for r in pairings)
    assert all(r["computed_at"] == _iso(completed_ms) for r in pairings)

    matches = _match_rows(period_id)
    assert [(m["stage"], m["slot"]) for m in matches] == [
        ("semi", 1),
        ("semi", 2),
        ("final", 1),
    ]
    # Chosen scheme 2 = ((1,3),(2,4)).
    assert matches[0]["team_a"] == teams[1]
    assert matches[0]["team_b"] == teams[3]
    assert matches[1]["team_a"] == teams[2]
    assert matches[1]["team_b"] == teams[4]
    assert matches[2]["team_a"] is None and matches[2]["team_b"] is None
    assert all(m["status"] == "pending" for m in matches)
    assert all(m["winner_team"] is None for m in matches)

    audits = _audit_rows("bracket.pairings")
    assert len(audits) == 1
    payload = audits[0]["payload"]
    assert payload["chosen_scheme_no"] == 2
    assert payload["random_lot"] is None
    assert [s["expected"] for s in payload["schemes"]] == ["2/9", "1/1", "1/4"]
    assert payload["grudge_seed_pairs"] == [[1, 3]]
    assert audits[0]["actor_type"] == "system"
    assert audits[0]["target_type"] == "period"
    assert audits[0]["target_id"] == period_id

    # Replay finalize + direct creation must not duplicate or overwrite.
    rng.set_seed_for_tests(999)  # different RNG seed cannot change existing rows
    _finalize(setup, completed_ms + 5_000)
    with db.write_connect() as conn:
        again = bracket_service.create_pairings_and_matches(
            conn, period_id, computed_at=_iso(completed_ms + 9_000)
        )
    assert again["created_pairings"] is False
    assert again["created_matches"] is False
    assert len(_rows("SELECT * FROM period_pairings WHERE period_id = :p", {"p": period_id})) == 3
    assert len(_match_rows(period_id)) == 3
    assert _rows(
        "SELECT expected, chosen, computed_at FROM period_pairings "
        " WHERE period_id = :p ORDER BY scheme_no",
        {"p": period_id},
    ) == [
        {"expected": "2/9", "chosen": 0, "computed_at": _iso(completed_ms)},
        {"expected": "1/1", "chosen": 1, "computed_at": _iso(completed_ms)},
        {"expected": "1/4", "chosen": 0, "computed_at": _iso(completed_ms)},
    ]
    assert len(_audit_rows("bracket.pairings")) == 1
    assert _scalar(
        "SELECT COUNT(*) FROM audit_logs WHERE action = 'draft.complete'"
    ) == 1


def test_finalize_no_grudge_random_choice_is_recorded_and_replayable(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _finalize_scene(relations=[])
    period_id = setup["period_id"]
    pairings = _rows(
        "SELECT * FROM period_pairings WHERE period_id = :p ORDER BY scheme_no",
        {"p": period_id},
    )
    assert len(pairings) == 3
    assert [r["expected"] for r in pairings] == ["0/1", "0/1", "0/1"]
    assert sum(int(r["chosen"]) for r in pairings) == 1
    chosen = next(r for r in pairings if int(r["chosen"]) == 1)
    own_lot = json.loads(chosen["random_lot"])
    assert own_lot["tied_schemes"] == [1, 2, 3]
    assert set(own_lot["lots"]) == {"1", "2", "3"}
    assert own_lot["chosen_scheme_no"] == chosen["scheme_no"]
    # Verifiable: re-seed the same RNG and redraw the three lots.
    rng.set_seed_for_tests(20260101)  # FIXED_RNG_SEED in conftest
    expected_lots = [rng.lot(), rng.lot(), rng.lot()]
    assert [own_lot["lots"][str(i)] for i in (1, 2, 3)] == expected_lots
    expected_chosen = min((1, 2, 3), key=lambda no: (expected_lots[no - 1], no))
    assert chosen["scheme_no"] == expected_chosen
    # Non-chosen rows never carry the random_lot payload.
    for row in pairings:
        if int(row["chosen"]) == 0:
            assert row["random_lot"] is None
    # Audit records the same draw.
    audit_payload = _audit_rows("bracket.pairings")[0]["payload"]
    assert audit_payload["random_lot"] == own_lot

    # Matches follow the chosen pair order.
    chosen_pairs = json.loads(chosen["pairs"])
    matches = _match_rows(period_id)
    assert matches[0]["team_a"] == setup["teams"][chosen_pairs[0][0]]
    assert matches[0]["team_b"] == setup["teams"][chosen_pairs[0][1]]
    assert matches[1]["team_a"] == setup["teams"][chosen_pairs[1][0]]
    assert matches[1]["team_b"] == setup["teams"][chosen_pairs[1][1]]


def test_create_matches_repair_and_closed_period_skips(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _finalize_scene(relations=[])
    period_id = setup["period_id"]
    pairings_before = _rows(
        "SELECT * FROM period_pairings WHERE period_id = :p ORDER BY scheme_no",
        {"p": period_id},
    )
    # Drop matches only; a replay recreates them from the existing chosen scheme.
    with db.write_connect() as conn:
        conn.execute(
            text("DELETE FROM period_matches WHERE period_id = :p"),
            {"p": period_id},
        )
    rng.set_seed_for_tests(424242)
    with db.write_connect() as conn:
        repaired = bracket_service.create_pairings_and_matches(conn, period_id)
    assert repaired["created_pairings"] is False
    assert repaired["created_matches"] is True
    matches = _match_rows(period_id)
    assert len(matches) == 3
    chosen_pairs = json.loads(
        next(r for r in pairings_before if int(r["chosen"]) == 1)["pairs"]
    )
    assert matches[0]["team_a"] == setup["teams"][chosen_pairs[0][0]]
    assert matches[0]["team_b"] == setup["teams"][chosen_pairs[0][1]]

    # Periods outside drafting/drafted are skipped without writing anything.
    closed = _seed_draft_setup(
        period_status="boarding",
        period_no=2,
        team_sp=(1, 2, 3, 4),
        with_draft_state=False,
        nickname_suffix="B",
    )
    with db.write_connect() as conn:
        skipped = bracket_service.create_pairings_and_matches(
            conn, closed["period_id"]
        )
    assert skipped["skipped"] is True
    assert _rows(
        "SELECT * FROM period_pairings WHERE period_id = :p",
        {"p": closed["period_id"]},
    ) == []
    assert _match_rows(closed["period_id"]) == []


# ---------------------------------------------------------------------------
# GET /api/bracket
# ---------------------------------------------------------------------------


def test_get_bracket_empty_states(app_client, fixed_clock, db_path):
    body = _get_bracket(app_client)
    assert body == {
        "season": None,
        "league_url": None,
        "period": None,
        "periods": [],
        "is_current": False,
        "archived": False,
        "teams": [],
        "schemes": [],
        "chosen_scheme_no": None,
        "matches": [],
        "final": None,
        "next_match": None,
    }

    season_id = _create_season(
        status="ongoing", name="EmptySeason", league_url="https://x.example.invalid/l"
    )
    body = _get_bracket(app_client)
    assert body["season"]["id"] == season_id
    assert body["league_url"] == "https://x.example.invalid/l"
    assert body["period"] is None
    assert body["periods"] == []
    assert body["is_current"] is False
    assert body["archived"] is False
    assert body["teams"] == [] and body["schemes"] == [] and body["matches"] == []

    # Period present but drafting not complete -> stable empty state.
    _seed_draft_setup(
        period_status="drafting",
        with_draft_state=True,
    )
    # Latest season is the newly seeded one; add league_url to it? The helper
    # created a fresh season without a URL, so just verify structure.
    body = _get_bracket(app_client)
    assert body["period"]["status"] == "drafting"
    assert body["teams"] == []
    assert body["schemes"] == []
    assert body["chosen_scheme_no"] is None
    assert body["matches"] == []
    assert body["final"] is None
    assert body["next_match"] is None


def test_get_bracket_read_model_and_privacy(
    app_client, fixed_clock, fixed_rng, db_path
):
    pokemon_sp = [
        25, 15, 15, 25, 25, 10, 10, 25,
        20, 10, 10, 20, 20, 10, 10, 20,
    ]
    setup = _seed_draft_setup(
        captain_sp=(10, 5, 5, 10),
        pokemon_sp=pokemon_sp,
        extra_players=2,
        league_url="https://league.example.invalid/s1",
    )
    period_id = setup["period_id"]
    season_id = setup["season_id"]
    _insert_snake_picks(setup)
    _add_relation(season_id, setup["captains"][0], setup["captains"][2], kind="grudge")
    _finalize(setup)

    body = _get_bracket(app_client)
    assert body["league_url"] == "https://league.example.invalid/s1"
    assert body["season"]["id"] == season_id
    assert body["season"]["name"] == "P3-1"
    assert body["period"]["id"] == period_id
    assert body["period"]["period_no"] == 1
    assert body["period"]["status"] == "drafted"
    assert body["period"]["drafted_at"] == _iso(FIXED_NOW_MS)

    teams = body["teams"]
    assert len(teams) == 4
    assert [t["seed_no"] for t in teams] == [1, 2, 3, 4]
    assert [t["team_sp"] for t in teams] == [100, 50, 50, 100]
    for idx, team in enumerate(teams):
        assert team["team_id"] == setup["teams"][idx + 1]
        captain_id = setup["captains"][idx]
        assert team["captain"]["player_id"] == captain_id
        assert team["captain"]["nickname"] == f"话事人{idx + 1:02d}"
        assert team["captain"]["sp"] == [10, 5, 5, 10][idx]
        assert isinstance(team["captain"]["mmr"], int)
        assert len(team["members"]) == 5
        first = team["members"][0]
        assert first["player_id"] == captain_id
        assert first["role"] == "captain"
        assert first["is_captain"] is True
        assert first["nickname"] == f"话事人{idx + 1:02d}"
        assert first["sp"] == [10, 5, 5, 10][idx]
        assert isinstance(first["mmr"], int)
        assert first["positions"] == [1, 2, 3]
        pokemon_members = team["members"][1:]
        assert all(m["role"] == "pokemon" and m["is_captain"] is False for m in pokemon_members)
        assert all(m["sp"] is not None for m in pokemon_members)
        assert all(isinstance(m["mmr"], int) for m in pokemon_members)
        assert all(m["positions"] == [1, 2, 3, 4, 5] for m in pokemon_members)
    # Seed 1 (snake picks 1,8,9,16) gets pokemon indices 0,7,8,15.
    seed1_pokemon = [m["player_id"] for m in teams[0]["members"][1:]]
    assert seed1_pokemon == [setup["pokemon"][i] for i in (0, 7, 8, 15)]

    schemes = body["schemes"]
    assert len(schemes) == 3
    assert [s["expected"] for s in schemes] == ["2/9", "1/1", "1/4"]
    assert [s["chosen"] for s in schemes] == [False, True, False]
    assert body["chosen_scheme_no"] == 2
    assert schemes[1]["pairs"] == [[1, 3], [2, 4]]
    assert all(s["random_lot"] is None for s in schemes)

    matches = body["matches"]
    assert [(m["stage"], m["slot"]) for m in matches] == [
        ("semi", 1),
        ("semi", 2),
        ("final", 1),
    ]
    assert matches[0]["team_a"] == setup["teams"][1]
    assert matches[0]["team_b"] == setup["teams"][3]
    assert matches[0]["team_a_info"]["seed_no"] == 1
    assert matches[0]["team_a_info"]["captain"]["player_id"] == setup["captains"][0]
    assert matches[0]["team_a_info"]["team_sp"] == 100
    assert matches[1]["team_a_info"]["seed_no"] == 2
    assert matches[2]["team_a"] is None and matches[2]["team_a_info"] is None
    assert all(m["status"] == "pending" for m in matches)
    assert body["final"]["id"] == matches[2]["id"]
    assert body["next_match"]["id"] == matches[0]["id"]

    # Public payload contains no private player fields or values.
    keys: set[str] = set()
    _collect_keys(body, keys)
    forbidden_keys = {
        "steam_friend_code",
        "wechat_nick",
        "password_hash",
        "signup_ip_hash",
        "intro",
        "session",
        "token_hash",
    }
    assert not (keys & forbidden_keys)
    dumped = json.dumps(body, ensure_ascii=False)
    for secret in ("98765100", "98765200", "98765300", "wx_cap_", "wx_extra_", "scrypt$"):
        assert secret not in dumped

    # After the period is settled the read model stays available.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE periods SET status = 'settled' WHERE id = :p"),
            {"p": period_id},
        )
    settled_body = _get_bracket(app_client)
    assert settled_body["period"]["status"] == "settled"
    assert len(settled_body["teams"]) == 4
    assert len(settled_body["schemes"]) == 3


def test_get_bracket_shows_results_and_random_lot(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _finalize_scene(relations=[])
    period_id = setup["period_id"]
    matches = _match_rows(period_id)
    semi1 = matches[0]
    winner = int(semi1["team_a"])
    _ops_login(app_client)
    _post_result(
        app_client,
        semi1["id"],
        {
            "status": "done",
            "winner_team": winner,
            "score_a": 2,
            "score_b": 1,
            "dota_match_id": 778899,
            "note": "  半决赛 A  ",
        },
    )
    body = _get_bracket(app_client)
    assert body["chosen_scheme_no"] is not None
    chosen_row = _rows(
        "SELECT random_lot FROM period_pairings WHERE period_id = :p AND chosen = 1",
        {"p": period_id},
    )[0]
    chosen_scheme = next(
        s for s in body["schemes"] if s["scheme_no"] == body["chosen_scheme_no"]
    )
    assert chosen_scheme["random_lot"] == json.loads(chosen_row["random_lot"])
    assert chosen_scheme["random_lot"]["tied_schemes"] == [1, 2, 3]

    m1 = next(m for m in body["matches"] if m["id"] == semi1["id"])
    assert m1["status"] == "done"
    assert m1["winner_team"] == winner
    assert m1["score_a"] == 2 and m1["score_b"] == 1
    assert m1["dota_match_id"] == "778899"
    assert m1["note"] == "半决赛 A"
    assert m1["recorded_by"] == "ops"
    assert m1["played_at"] == _iso(FIXED_NOW_MS)
    assert body["final"]["team_a"] == winner
    assert body["final"]["team_a_info"]["team_id"] == winner
    assert body["next_match"]["id"] == matches[1]["id"]


# ---------------------------------------------------------------------------
# Match result recording (P3-B)
# ---------------------------------------------------------------------------


def test_match_result_semi_backfill_final_and_state_machine(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_result_scene()
    _ops_login(app_client)
    semi1, semi2, final = setup["matches"]
    t1a, t1b = int(semi1["team_a"]), int(semi1["team_b"])
    t2a, t2b = int(semi2["team_a"]), int(semi2["team_b"])

    # Final cannot be recorded until both teams are backfilled.
    bad_final = _post_result(
        app_client,
        final["id"],
        {"status": "done", "winner_team": t1a},
        expect=400,
    )
    assert bad_final["code"] == "validation_error"

    # Semi 1 done -> winner fills final.team_a (slot 1).
    body = _post_result(
        app_client,
        semi1["id"],
        {
            "status": "done",
            "winner_team": t1a,
            "score_a": 2,
            "score_b": 0,
            "dota_match_id": 123456789,
            "note": "  第一场  ",
        },
    )
    assert body["ok"] is True
    assert body["changed"] is True
    assert body["match"]["status"] == "done"
    assert body["match"]["winner_team"] == t1a
    assert body["match"]["score_a"] == 2 and body["match"]["score_b"] == 0
    assert body["match"]["dota_match_id"] == "123456789"
    assert body["match"]["note"] == "第一场"
    assert body["match"]["recorded_by"] == "ops"
    assert body["match"]["recorded_at"] == _iso(FIXED_NOW_MS)
    assert body["match"]["played_at"] == _iso(FIXED_NOW_MS)
    assert body["final_slot_changed"] is True
    assert body["final"]["status"] == "pending"
    assert body["final"]["team_a"] == t1a
    assert body["final"]["team_b"] is None

    # Final still cannot be recorded (only one team backfilled).
    _post_result(
        app_client,
        final["id"],
        {"status": "forfeit", "winner_team": t1a},
        expect=400,
    )

    # Idempotent repeat: changed=False and no extra audit row.
    audit_count = len(_audit_rows("ops.match_result"))
    again = _post_result(
        app_client,
        semi1["id"],
        {
            "status": "done",
            "winner_team": t1a,
            "score_a": 2,
            "score_b": 0,
            "dota_match_id": "123456789",
            "note": "第一场",
        },
    )
    assert again["changed"] is False
    assert again["final_slot_changed"] is False
    assert len(_audit_rows("ops.match_result")) == audit_count

    # Semi 2 forfeit -> final.team_b backfilled; slot-2 semi requires winner.
    _post_result(
        app_client,
        semi2["id"],
        {"status": "forfeit", "winner_team": t2b},
        expect=200,
    )
    final_row = _match_rows(setup["period_id"])[2]
    assert final_row["team_a"] == t1a and final_row["team_b"] == t2b

    # Final done: winner must be one of the two backfilled teams.
    _post_result(
        app_client,
        final["id"],
        {"status": "done", "winner_team": t2a},
        expect=400,
    )
    final_body = _post_result(
        app_client,
        final["id"],
        {
            "status": "done",
            "winner_team": t2b,
            "score_a": 1,
            "score_b": 2,
            "note": "决赛",
        },
    )
    assert final_body["match"]["status"] == "done"
    assert final_body["match"]["winner_team"] == t2b
    assert final_body["final"]["id"] == final["id"]

    # Final non-pending blocks any semi change (409 state_conflict).
    blocked = _post_result(
        app_client,
        semi1["id"],
        {"status": "pending"},
        expect=409,
    )
    assert blocked["code"] == "state_conflict"
    blocked = _post_result(
        app_client,
        semi2["id"],
        {"status": "done", "winner_team": t2a},
        expect=409,
    )
    assert blocked["code"] == "state_conflict"
    # Identical semi replay is still idempotent even when final is done.
    same = _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "score_a": 2, "score_b": 0,
         "dota_match_id": "123456789", "note": "第一场"},
    )
    assert same["changed"] is False

    # Final -> pending clears played_at/winner but keeps backfilled teams;
    # then semi1 -> pending clears only final.team_a.
    pending_final = _post_result(app_client, final["id"], {"status": "pending"})
    assert pending_final["match"]["status"] == "pending"
    assert pending_final["match"]["winner_team"] is None
    assert pending_final["match"]["played_at"] is None
    assert pending_final["match"]["team_a"] == t1a
    assert pending_final["match"]["team_b"] == t2b

    pending_semi = _post_result(app_client, semi1["id"], {"status": "pending"})
    assert pending_semi["match"]["status"] == "pending"
    assert pending_semi["match"]["played_at"] is None
    assert pending_semi["match"]["winner_team"] is None
    assert pending_semi["final"]["team_a"] is None
    assert pending_semi["final"]["team_b"] == t2b

    # Re-record semi1 with the other team -> final.team_a updates.
    re_done = _post_result(
        app_client,
        semi1["id"],
        {"status": "forfeit", "winner_team": t1b},
    )
    assert re_done["match"]["status"] == "forfeit"
    assert re_done["final"]["team_a"] == t1b

    # Changing winner on a done semi also updates final while final pending.
    switched = _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a},
    )
    assert switched["changed"] is True
    assert switched["final"]["team_a"] == t1a

    # semi1 -> void clears final.team_a; final cannot be recorded; void stays.
    voided = _post_result(app_client, semi1["id"], {"status": "void"})
    assert voided["match"]["status"] == "void"
    assert voided["match"]["winner_team"] is None
    assert voided["match"]["played_at"] is None
    assert voided["final"]["team_a"] is None
    _post_result(
        app_client,
        final["id"],
        {"status": "done", "winner_team": t1a},
        expect=400,
    )

    # Re-done semi restores slot; final done; final void then blocks semis until
    # the final is moved back to pending.
    _post_result(app_client, semi1["id"], {"status": "done", "winner_team": t1a})
    _post_result(
        app_client,
        final["id"],
        {"status": "done", "winner_team": t1a},
    )
    void_final = _post_result(app_client, final["id"], {"status": "void"})
    assert void_final["match"]["status"] == "void"
    assert void_final["match"]["winner_team"] is None
    assert void_final["match"]["played_at"] is None
    _post_result(
        app_client,
        semi1["id"],
        {"status": "void"},
        expect=409,
    )
    _post_result(app_client, final["id"], {"status": "pending"})
    ok_semi = _post_result(app_client, semi1["id"], {"status": "void"})
    assert ok_semi["match"]["status"] == "void"

    # Audit rows carry old/new values and ops actor.
    audits = _audit_rows("ops.match_result")
    assert len(audits) >= 6
    first = audits[0]
    assert first["actor_type"] == "ops"
    assert first["target_type"] == "period_match"
    assert first["target_id"] == semi1["id"]
    assert first["payload"]["old"]["status"] == "pending"
    assert first["payload"]["new"]["status"] == "done"
    assert first["payload"]["new"]["winner_team"] == t1a
    assert first["payload"]["final_backfill"]["team_a"] == t1a
    assert first["payload"]["note"] == "第一场"
    assert first["created_at"] == _iso(FIXED_NOW_MS)


def test_match_result_validation_errors_and_guards(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_result_scene()
    _ops_login(app_client)
    semi1, semi2, final = setup["matches"]
    t1a, t1b = int(semi1["team_a"]), int(semi1["team_b"])

    # Unknown match -> 404.
    _post_result(
        app_client, 999999, {"status": "pending"}, expect=404
    )

    # status / winner validation.
    _post_result(app_client, semi1["id"], {"status": "weird", "winner_team": t1a}, expect=400)
    _post_result(app_client, semi1["id"], {}, expect=400)
    _post_result(app_client, semi1["id"], {"status": "done"}, expect=400)
    _post_result(app_client, semi1["id"], {"status": "forfeit", "winner_team": 999999}, expect=400)
    _post_result(
        app_client, semi1["id"], {"status": "pending", "winner_team": t1a}, expect=400
    )
    _post_result(
        app_client, semi1["id"], {"status": "void", "winner_team": t1a}, expect=400
    )

    # score / dota_match_id / note validation.
    _post_result(
        app_client, semi1["id"], {"status": "done", "winner_team": t1a, "score_a": -1}, expect=400
    )
    _post_result(
        app_client, semi1["id"], {"status": "done", "winner_team": t1a, "score_a": True}, expect=400
    )
    _post_result(
        app_client, semi1["id"], {"status": "done", "winner_team": t1a, "score_b": 1.5}, expect=400
    )
    _post_result(
        app_client, semi1["id"], {"status": "done", "winner_team": t1a, "score_b": "2"}, expect=400
    )
    _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "dota_match_id": "x" * 65},
        expect=400,
    )
    _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "note": "长" * 501},
        expect=400,
    )
    _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "note": 123},
        expect=400,
    )
    # Empty optional values normalize to None.
    ok = _post_result(
        app_client,
        semi1["id"],
        {
            "status": "done",
            "winner_team": t1a,
            "score_a": 0,
            "score_b": 0,
            "dota_match_id": "   ",
            "note": "   ",
        },
    )
    assert ok["match"]["score_a"] == 0 and ok["match"]["score_b"] == 0
    assert ok["match"]["dota_match_id"] is None
    assert ok["match"]["note"] is None

    # Period state guards: settled -> already_settled; terminal season and
    # non-drafted periods -> state_conflict.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE periods SET status = 'settled' WHERE id = :p"),
            {"p": setup["period_id"]},
        )
    settled = _post_result(
        app_client, semi1["id"], {"status": "pending"}, expect=409
    )
    assert settled["code"] == "already_settled"
    settled_void = _post_result(
        app_client, semi1["id"], {"status": "void"}, expect=409
    )
    assert settled_void["code"] == "already_settled"

    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE periods SET status = 'drafted' WHERE id = :p"),
            {"p": setup["period_id"]},
        )
        conn.execute(
            text("UPDATE seasons SET status = 'ended_early' WHERE id = :s"),
            {"s": setup["season_id"]},
        )
    terminal = _post_result(
        app_client, semi1["id"], {"status": "pending"}, expect=409
    )
    assert terminal["code"] == "state_conflict"

    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET status = 'finished' WHERE id = :s"),
            {"s": setup["season_id"]},
        )
        conn.execute(
            text("UPDATE periods SET status = 'drafting' WHERE id = :p"),
            {"p": setup["period_id"]},
        )
    drafting = _post_result(
        app_client, semi1["id"], {"status": "pending"}, expect=409
    )
    assert drafting["code"] == "state_conflict"

    # Drafted period without drafted_at -> state_conflict (range cannot be checked).
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET status = 'ongoing' WHERE id = :s"),
            {"s": setup["season_id"]},
        )
        conn.execute(
            text(
                "UPDATE periods SET status = 'drafted', drafted_at = NULL "
                " WHERE id = :p"
            ),
            {"p": setup["period_id"]},
        )
    missing_drafted_at = _post_result(
        app_client, semi1["id"], {"status": "pending"}, expect=409
    )
    assert missing_drafted_at["code"] == "state_conflict"

    # Non-dict / malformed body -> 400 (valid auth).
    _post_result(app_client, semi1["id"], ["not", "object"], expect=400)


def test_match_result_ops_auth_and_same_origin(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_result_scene()
    semi1 = setup["matches"][0]
    body = {"status": "pending"}

    # No cookie -> 401 (even with no body / invalid body).
    app_client.cookies.clear()
    resp = app_client.post(f"/api/ops/matches/{semi1['id']}/result")
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthorized"

    # Invalid session -> 403.
    app_client.cookies.set(session.OPS_SESSION_COOKIE, "bad-token", path="/")
    resp = app_client.post(f"/api/ops/matches/{semi1['id']}/result", json=body)
    assert resp.status_code == 403
    assert resp.json()["code"] == "forbidden"

    # Valid session but cross-site Origin / Sec-Fetch-Site -> 403.
    _ops_login(app_client)
    resp = app_client.post(
        f"/api/ops/matches/{semi1['id']}/result",
        json=body,
        headers={"origin": "https://evil.invalid"},
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "forbidden"
    resp = app_client.post(
        f"/api/ops/matches/{semi1['id']}/result",
        json=body,
        headers={"sec-fetch-site": "cross-site"},
    )
    assert resp.status_code == 403
    assert _match_rows(setup["period_id"])[0]["status"] == "pending"


def test_match_result_played_at_parsing_range_and_rerecord_rules(
    app_client, fixed_clock, fixed_rng, db_path
):
    drafted_at_ms = FIXED_NOW_MS - 10 * DAY_MS
    setup = _seed_result_scene(drafted_at_ms=drafted_at_ms, extra_players=4)
    _ops_login(app_client)
    semi1, semi2, final = setup["matches"]
    t1a, t1b = int(semi1["team_a"]), int(semi1["team_b"])

    # 1) First recording without roster_changes and without played_at -> now.
    first = _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a},
    )
    assert first["match"]["played_at"] == _iso(FIXED_NOW_MS)

    # 2) Update without played_at preserves the stored value (no bump to now).
    fixed_clock.advance(60_000)
    kept = _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1b, "score_a": 1, "score_b": 2},
    )
    assert kept["match"]["played_at"] == _iso(FIXED_NOW_MS)
    fixed_clock.set(FIXED_NOW_MS)

    # 3) Explicit timezone-aware ISO8601 (e.g. +08:00) normalizes to UTC.
    iso_played = "2025-12-31T07:50:00+08:00"  # 2025-12-30T23:50:00Z
    res = _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "played_at": iso_played},
    )
    assert res["match"]["played_at"] == "2025-12-30T23:50:00.000000+00:00"
    # Z suffix accepted too.
    res = _post_result(
        app_client,
        semi1["id"],
        {
            "status": "done",
            "winner_team": t1a,
            "played_at": "2025-12-31T23:50:00Z",
        },
    )
    assert res["match"]["played_at"] == "2025-12-31T23:50:00.000000+00:00"
    # Epoch milliseconds accepted.
    epoch_ms = drafted_at_ms + DAY_MS
    res = _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "played_at": epoch_ms},
    )
    assert res["match"]["played_at"] == _iso(epoch_ms)

    # 4) Invalid formats / types -> 400.
    for bad in (
        "2025-12-31T23:50:00",  # naive ISO (no timezone)
        "2025-12-31",
        "not-a-date",
        "",
        True,
        1.5,
        [1],
    ):
        _post_result(
            app_client,
            semi1["id"],
            {"status": "done", "winner_team": t1a, "played_at": bad},
            expect=400,
        )
    # 10-digit second epoch lands in 1970 -> below drafted_at - 7d.
    _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "played_at": 1_767_225_600},
        expect=400,
    )

    # 5) Range [drafted_at - 7d, now + 5min].
    lower = drafted_at_ms - 7 * DAY_MS
    upper = FIXED_NOW_MS + 5 * 60 * 1000
    _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "played_at": lower - 1},
        expect=400,
    )
    res = _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "played_at": lower},
    )
    assert res["match"]["played_at"] == _iso(lower)
    _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "played_at": upper + 1},
        expect=400,
    )
    res = _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "played_at": upper},
    )
    assert res["match"]["played_at"] == _iso(upper)

    # 6) pending/void clear played_at; switching to done again without
    #    played_at defaults to now when no roster_changes exist.
    fixed_clock.advance(120_000)
    voided = _post_result(app_client, semi1["id"], {"status": "void"})
    assert voided["match"]["played_at"] is None
    pending = _post_result(app_client, semi1["id"], {"status": "pending"})
    assert pending["match"]["played_at"] is None
    redone = _post_result(
        app_client, semi1["id"], {"status": "done", "winner_team": t1a}
    )
    assert redone["match"]["played_at"] == _iso(FIXED_NOW_MS + 120_000)

    # 7) Once the period has any roster_changes, first recording without
    #    played_at is required (400); providing it succeeds.
    fixed_clock.set(FIXED_NOW_MS)
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO roster_changes "
                "  (period_id, team_id, kind, seq, out_player_id, in_player_id, "
                "   note, decided_by, created_at) "
                "VALUES (:p, :t, 'less_one', 1, :out, NULL, '缺人', 'ops', :at)"
            ),
            {
                "p": setup["period_id"],
                "t": int(semi2["team_a"]),
                "out": setup["captains"][1],
                "at": _iso(FIXED_NOW_MS - 1000),
            },
        )
    # semi2 was never recorded: played_at NULL -> re-record rule applies.
    missing = _post_result(
        app_client,
        semi2["id"],
        {"status": "done", "winner_team": int(semi2["team_b"])},
        expect=400,
    )
    assert missing["code"] == "validation_error"
    with_time = _post_result(
        app_client,
        semi2["id"],
        {
            "status": "done",
            "winner_team": int(semi2["team_b"]),
            "played_at": "2025-12-31T12:00:00+08:00",
        },
    )
    assert with_time["match"]["played_at"] == "2025-12-31T04:00:00.000000+00:00"
    # Existing played_at (semi1) still preserves when omitted.
    preserved = _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1b},
    )
    assert preserved["match"]["played_at"] == _iso(FIXED_NOW_MS + 120_000)
    # Back to pending clears it; re-recording without played_at now fails (400).
    _post_result(app_client, semi1["id"], {"status": "pending"})
    _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a},
        expect=400,
    )
    recovered = _post_result(
        app_client,
        semi1["id"],
        {"status": "done", "winner_team": t1a, "played_at": FIXED_NOW_MS - 5000},
    )
    assert recovered["match"]["played_at"] == _iso(FIXED_NOW_MS - 5000)
