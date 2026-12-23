"""P3-C tests: roster changes (缺人/替补/少打), members replay and no-show.

Covers FR-7.5/FR-7.6, contract §1/§4, TC-27, TC-28, TC-34, TC-43: pure
membership replay, current vs match-scoped member sets, registration
validation/state machine/seq/audit, no-show orthogonal semantics + 临阵脱逃 −7
for seated captains after drafting started (idempotent), and ops auth/guards.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text

from app import clock, db, session
from app.services import bracket as bracket_service
from app.services import queries, scoring
from app.services import roster_changes as rc

FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z
DAY_MS = 24 * 60 * 60 * 1000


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
    steam: str | None = None,
    anonymized_at: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO players "
                    "  (nickname, password_hash, mmr, steam_friend_code, positions, "
                    "   intro, willing_captain, status, anonymized_at, created_at, updated_at) "
                    "VALUES (:nick, 'scrypt$aa$bb', :mmr, :steam, :positions, '', "
                    "        :willing, :status, :anon, :at, :at) RETURNING id"
                ),
                {
                    "nick": nickname,
                    "mmr": mmr,
                    "steam": steam or "98765400001",
                    "positions": positions,
                    "willing": willing,
                    "status": status,
                    "anon": anonymized_at,
                    "at": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def _create_season(status: str = "ongoing", name: str = "RosterSeason") -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons (name, status, periods_total, created_at) "
                    "VALUES (:name, :status, 4, :at) RETURNING id"
                ),
                {"name": name, "status": status, "at": _iso(FIXED_NOW_MS)},
            ).scalar_one()
        )


def _seed_roster_scene(
    *,
    season_status: str = "ongoing",
    period_status: str = "drafted",
    drafted_at_ms: int = FIXED_NOW_MS - 3_600_000,
    with_matches: bool = True,
    nickname_suffix: str = "",
) -> dict[str, Any]:
    """Seed 4 teams (captain + 4 pokemon each), extras + 3 matches.

    Team seed ``s`` (1..4) owns ``pokemon[(s-1)*4 : s*4]``.
    """
    season_id = _create_season(
        status=season_status, name=f"R-{period_status}{nickname_suffix}"
    )
    captains = [
        _add_player(
            f"话事人{i + 1:02d}{nickname_suffix}",
            mmr=(10 + i * 10) * 100,
            willing=1,
            positions="1,2,3",
            steam=f"98765401{i + 1:02d}",
        )
        for i in range(4)
    ]
    pokemon = [
        _add_player(
            f"宝可梦{i + 1:02d}{nickname_suffix}",
            mmr=1000,
            positions="1,2,3,4,5",
            steam=f"98765402{i + 1:02d}",
        )
        for i in range(16)
    ]
    extras = [
        _add_player(
            f"路人{i + 1:02d}{nickname_suffix}",
            mmr=4500,
            steam=f"98765403{i + 1:02d}",
        )
        for i in range(6)
    ]
    withdrawn = _add_player(
        f"退赛选手{nickname_suffix}",
        mmr=4500,
        status="withdrawn",
        steam=f"98765404{nickname_suffix or '1'}",
    )
    anonymized = _add_player(
        f"匿名选手{nickname_suffix}",
        mmr=4500,
        steam=f"98765405{nickname_suffix or '1'}",
        anonymized_at=_iso(FIXED_NOW_MS),
    )
    drafted_at = _iso(drafted_at_ms) if period_status in ("drafted", "settled") else None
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
                    "VALUES (:sid, 1, :status, :started, :drafted, :settled, :at) "
                    "RETURNING id"
                ),
                {
                    "sid": season_id,
                    "status": period_status,
                    "started": (
                        _iso(drafted_at_ms)
                        if period_status in ("drafting", "drafted", "settled")
                        else None
                    ),
                    "drafted": drafted_at,
                    "settled": (
                        _iso(drafted_at_ms + 1000)
                        if period_status == "settled"
                        else None
                    ),
                    "at": _iso(FIXED_NOW_MS),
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
                    "mmr": (10 + idx * 10) * 100,
                    "sp": 10 + (idx - 1) * 10,
                },
            )
        for idx, pid in enumerate(pokemon, start=1):
            conn.execute(
                text(
                    "INSERT INTO period_roster "
                    "  (period_id, player_id, role, slot_no, mmr, sp) "
                    "VALUES (:pid, :pid_player, 'pokemon', :slot, 1000, 10)"
                ),
                {"pid": period_id, "pid_player": pid, "slot": idx},
            )
        teams: dict[int, int] = {}
        team_sp = (100, 90, 80, 70)
        for idx, cid in enumerate(captains, start=1):
            teams[idx] = int(
                conn.execute(
                    text(
                        "INSERT INTO period_teams "
                        "  (period_id, seed_no, captain_id, team_sp) "
                        "VALUES (:pid, :seed, :cid, :sp) RETURNING id"
                    ),
                    {"pid": period_id, "seed": idx, "cid": cid, "sp": team_sp[idx - 1]},
                ).scalar_one()
            )
        for idx, player_id in enumerate(pokemon):
            seed = idx // 4 + 1
            pick_no = idx + 1
            conn.execute(
                text(
                    "INSERT INTO draft_picks "
                    "  (period_id, pick_no, round_no, team_id, captain_id, actor_id, "
                    "   player_id, selection_mode, sp, started_at_ms, ended_at_ms) "
                    "VALUES (:pid, :pick_no, :round_no, :team_id, :captain_id, "
                    "        :actor_id, :player_id, 'manual', 10, :started, :started)"
                ),
                {
                    "pid": period_id,
                    "pick_no": pick_no,
                    "round_no": scoring.round_no(pick_no),
                    "team_id": teams[seed],
                    "captain_id": captains[seed - 1],
                    "actor_id": captains[seed - 1],
                    "player_id": player_id,
                    "started": FIXED_NOW_MS,
                },
            )
        match_ids: dict[str, int] = {}
        if with_matches:
            match_ids["semi1"] = int(
                conn.execute(
                    text(
                        "INSERT INTO period_matches "
                        "  (period_id, stage, slot, team_a, team_b, status, created_at) "
                        "VALUES (:pid, 'semi', 1, :a, :b, 'pending', :at) RETURNING id"
                    ),
                    {"pid": period_id, "a": teams[1], "b": teams[2], "at": _iso(FIXED_NOW_MS)},
                ).scalar_one()
            )
            match_ids["semi2"] = int(
                conn.execute(
                    text(
                        "INSERT INTO period_matches "
                        "  (period_id, stage, slot, team_a, team_b, status, created_at) "
                        "VALUES (:pid, 'semi', 2, :a, :b, 'pending', :at) RETURNING id"
                    ),
                    {"pid": period_id, "a": teams[3], "b": teams[4], "at": _iso(FIXED_NOW_MS)},
                ).scalar_one()
            )
            match_ids["final"] = int(
                conn.execute(
                    text(
                        "INSERT INTO period_matches "
                        "  (period_id, stage, slot, team_a, team_b, status, created_at) "
                        "VALUES (:pid, 'final', 1, NULL, NULL, 'pending', :at) RETURNING id"
                    ),
                    {"pid": period_id, "at": _iso(FIXED_NOW_MS)},
                ).scalar_one()
            )
    return {
        "season_id": season_id,
        "period_id": period_id,
        "captains": captains,
        "pokemon": pokemon,
        "extras": extras,
        "withdrawn": withdrawn,
        "anonymized": anonymized,
        "teams": teams,
        "matches": match_ids,
        "drafted_at_ms": drafted_at_ms,
    }


def _base_members(setup: dict[str, Any], seed: int) -> set[int]:
    return {setup["captains"][seed - 1]} | set(
        setup["pokemon"][(seed - 1) * 4 : seed * 4]
    )


def _ops_login(client) -> str:
    with db.write_connect() as conn:
        token = session.issue_ops_session(conn, now_ms=clock.now_ms())
    client.cookies.clear()
    client.cookies.set(session.OPS_SESSION_COOKIE, token, path="/")
    return token


def _post_roster(
    client,
    period_id: int,
    body: Any,
    *,
    expect: int = 200,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    resp = client.post(
        f"/api/ops/periods/{period_id}/roster-change",
        json=body,
        headers=headers or {},
    )
    assert resp.status_code == expect, f"{resp.status_code} {resp.text}"
    return resp.json()


def _post_no_show(
    client,
    period_id: int,
    body: Any,
    *,
    expect: int = 200,
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    resp = client.post(
        f"/api/ops/periods/{period_id}/no-show",
        json=body,
        headers=headers or {},
    )
    assert resp.status_code == expect, f"{resp.status_code} {resp.text}"
    return resp.json()


def _set_period_status(period_id: int, status: str) -> None:
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE periods SET status = :s WHERE id = :p"),
            {"s": status, "p": period_id},
        )


def _set_season_status(season_id: int, status: str) -> None:
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET status = :s WHERE id = :p"),
            {"s": status, "p": season_id},
        )


def _set_match_played_at(match_id: int, value: str | None) -> None:
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE period_matches SET played_at = :v WHERE id = :m"),
            {"v": value, "m": match_id},
        )


def _roster_rows(period_id: int) -> list[dict[str, Any]]:
    return _rows(
        "SELECT * FROM roster_changes WHERE period_id = :p ORDER BY seq, id",
        {"p": period_id},
    )


def _audit_rows(action: str) -> list[dict[str, Any]]:
    rows = _rows(
        "SELECT * FROM audit_logs WHERE action = :a ORDER BY id", {"a": action}
    )
    for row in rows:
        row["payload"] = json.loads(row["payload"]) if row["payload"] else None
    return rows


# ---------------------------------------------------------------------------
# Pure replay + membership queries
# ---------------------------------------------------------------------------


def test_replay_members_pure_seq_and_played_at_boundaries():
    base = {1, 2, 3, 4, 5}
    changes = [
        {
            "id": 1,
            "seq": 1,
            "kind": "no_show",
            "out_player_id": 4,
            "in_player_id": None,
            "created_at": "2026-01-01T10:00:00.000000+00:00",
        },
        {
            "id": 2,
            "seq": 2,
            "kind": "substitute",
            "out_player_id": 2,
            "in_player_id": 10,
            "created_at": "2026-01-01T11:00:00.000000+00:00",
        },
        {
            "id": 3,
            "seq": 3,
            "kind": "less_one",
            "out_player_id": 3,
            "in_player_id": None,
            "created_at": "2026-01-01T12:00:00.000000+00:00",
        },
        {
            "id": 4,
            "seq": 4,
            "kind": "substitute",
            "out_player_id": 10,
            "in_player_id": 11,
            "created_at": "2026-01-01T13:00:00.000000+00:00",
        },
    ]
    # Pending / now: no_show ignored; 2→10 then 10→11; 3 less_one.
    assert rc.replay_members(base, changes) == {1, 4, 5, 11}
    assert rc.replay_members(base, changes, played_at=None) == {1, 4, 5, 11}
    # Before any change.
    assert rc.replay_members(
        base, changes, played_at="2026-01-01T10:30:00.000000+00:00"
    ) == {1, 2, 3, 4, 5}
    # no_show at 10:00 never alters membership.
    assert rc.replay_members(
        base, changes, played_at="2026-01-01T10:00:00.000000+00:00"
    ) == {1, 2, 3, 4, 5}
    # After substitute 2→10.
    assert rc.replay_members(
        base, changes, played_at="2026-01-01T11:30:00.000000+00:00"
    ) == {1, 3, 4, 5, 10}
    # created_at == played_at counts as applied (less_one 3 at 12:00).
    assert rc.replay_members(
        base, changes, played_at="2026-01-01T12:00:00.000000+00:00"
    ) == {1, 4, 5, 10}
    # After substitute 10→11 at 13:00.
    assert rc.replay_members(
        base, changes, played_at="2026-01-01T13:00:00.000000+00:00"
    ) == {1, 4, 5, 11}
    # Unordered input replays in seq order.
    shuffled = [changes[2], changes[0], changes[3], changes[1]]
    assert rc.replay_members(base, shuffled) == {1, 4, 5, 11}
    # A no_show-only history never changes membership.
    assert rc.replay_members(base, [changes[0]]) == base
    # Unknown kinds are ignored defensively.
    assert rc.replay_members(base, [{"kind": "unknown", "out_player_id": 1}]) == base


def test_members_and_team_members_now_effective_time(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_roster_scene()
    period_id = setup["period_id"]
    team1 = setup["teams"][1]
    base = _base_members(setup, 1)
    pokemon0, pokemon1 = setup["pokemon"][0], setup["pokemon"][1]
    extra0, extra1 = setup["extras"][0], setup["extras"][1]
    semi1, semi2, final_id = (
        setup["matches"]["semi1"],
        setup["matches"]["semi2"],
        setup["matches"]["final"],
    )
    # semi1 already played before any registration; semi2 is "played" after
    # the registration; final stays pending (NULL played_at).
    _set_match_played_at(semi1, _iso(FIXED_NOW_MS - 60_000))
    _set_match_played_at(semi2, _iso(FIXED_NOW_MS + 60_000))

    with db.connect() as conn:
        assert rc.members(conn, team1, semi1) == base
        assert rc.members(conn, team1, semi2) == base
        assert rc.members(conn, team1, final_id) == base
        assert rc.team_members_now(conn, team1) == base

    _ops_login(app_client)
    fixed_clock.set(FIXED_NOW_MS)
    r1 = _post_roster(
        app_client,
        period_id,
        {
            "team_id": team1,
            "kind": "substitute",
            "out_player_id": pokemon0,
            "in_player_id": extra0,
            "note": "第一人缺阵",
        },
    )
    assert r1["seq"] == 1
    after_sub = (base - {pokemon0}) | {extra0}
    with db.connect() as conn:
        # Already-played semi1 is not rewritten (registration later than played_at).
        assert rc.members(conn, team1, semi1) == base
        # semi2 played_at is after the registration -> change applies.
        assert rc.members(conn, team1, semi2) == after_sub
        # Unplayed match sees all registered changes.
        assert rc.members(conn, team1, final_id) == after_sub
        assert rc.team_members_now(conn, team1) == after_sub

    fixed_clock.advance(30_000)
    r2 = _post_roster(
        app_client,
        period_id,
        {"team_id": team1, "kind": "less_one", "out_player_id": pokemon1},
    )
    assert r2["seq"] == 2
    after_less = (after_sub - {pokemon1})
    with db.connect() as conn:
        assert rc.members(conn, team1, semi1) == base
        assert rc.members(conn, team1, semi2) == after_less
        assert rc.members(conn, team1, final_id) == after_less
        assert rc.team_members_now(conn, team1) == after_less

    # A match played before both registrations keeps the historical roster.
    _set_match_played_at(final_id, _iso(FIXED_NOW_MS - 120_000))
    with db.connect() as conn:
        assert rc.members(conn, team1, final_id) == base

    # Wrapper errors mirror queries.members contract.
    with db.connect() as conn:
        with pytest.raises(LookupError):
            rc.members(conn, 999999, semi1)
        with pytest.raises(LookupError):
            rc.members(conn, team1, 999999)


# ---------------------------------------------------------------------------
# Registration rules (FR-7.5 / contract §4)
# ---------------------------------------------------------------------------


def test_register_roster_change_validation_seq_and_audit(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_roster_scene()
    period_id = setup["period_id"]
    t1, t2, t3 = setup["teams"][1], setup["teams"][2], setup["teams"][3]
    c1, c2 = setup["captains"][0], setup["captains"][1]
    p = setup["pokemon"]
    extras = setup["extras"]
    _ops_login(app_client)

    # Substitute on team 1: p[0] -> extras[0].
    before1 = _base_members(setup, 1)
    res1 = _post_roster(
        app_client,
        period_id,
        {
            "team_id": t1,
            "kind": "substitute",
            "out_player_id": p[0],
            "in_player_id": extras[0],
            "note": "  临时换人  ",
        },
    )
    assert res1["ok"] is True
    assert res1["seq"] == 1
    assert res1["kind"] == "substitute"
    assert res1["out_player_id"] == p[0]
    assert res1["in_player_id"] == extras[0]
    assert res1["note"] == "临时换人"
    assert res1["decided_by"] == "ops"
    assert res1["created_at"] == _iso(FIXED_NOW_MS)
    assert res1["members"] == sorted((before1 - {p[0]}) | {extras[0]})
    row1 = _roster_rows(period_id)[0]
    assert row1["id"] == res1["id"]
    assert row1["period_id"] == period_id
    assert row1["team_id"] == t1
    assert row1["kind"] == "substitute"
    assert row1["seq"] == 1
    assert row1["out_player_id"] == p[0]
    assert row1["in_player_id"] == extras[0]
    assert row1["note"] == "临时换人"
    assert row1["decided_by"] == "ops"
    assert row1["created_at"] == _iso(FIXED_NOW_MS)

    audits = _audit_rows("ops.roster_change")
    assert len(audits) == 1
    audit = audits[0]
    assert audit["actor_type"] == "ops"
    assert audit["target_type"] == "roster_change"
    assert audit["target_id"] == res1["id"]
    assert audit["created_at"] == _iso(FIXED_NOW_MS)
    payload = audit["payload"]
    assert payload["kind"] == "substitute"
    assert payload["seq"] == 1
    assert payload["out_player_id"] == p[0]
    assert payload["in_player_id"] == extras[0]
    assert payload["before_members"] == sorted(before1)
    assert payload["after_members"] == sorted((before1 - {p[0]}) | {extras[0]})
    assert payload["old"] == {"members": sorted(before1)}
    assert payload["new"] == {"members": sorted((before1 - {p[0]}) | {extras[0]})}
    assert payload["reason"] == "临时换人"

    # Less_one on the same team: p[1] out, no in_player.
    res2 = _post_roster(
        app_client,
        period_id,
        {"team_id": t1, "kind": "less_one", "out_player_id": p[1]},
    )
    assert res2["seq"] == 2
    assert res2["in_player_id"] is None
    assert res2["members"] == sorted((before1 - {p[0], p[1]}) | {extras[0]})
    # Substitute-in can later be registered as less_one (substitute_in→out once).
    res3 = _post_roster(
        app_client,
        period_id,
        {"team_id": t1, "kind": "less_one", "out_player_id": extras[0]},
    )
    assert res3["seq"] == 3
    assert res3["members"] == sorted(before1 - {p[0], p[1]})

    # Duplicate out registrations are rejected.
    for body in (
        {"team_id": t1, "kind": "less_one", "out_player_id": p[0]},
        {"team_id": t1, "kind": "substitute", "out_player_id": p[0], "in_player_id": extras[4]},
        {"team_id": t1, "kind": "less_one", "out_player_id": p[1]},
        {"team_id": t1, "kind": "less_one", "out_player_id": extras[0]},
    ):
        _post_roster(app_client, period_id, body, expect=400)

    # Substitute out the captain (FR-7.5 captain absence path) on team 2.
    res4 = _post_roster(
        app_client,
        period_id,
        {
            "team_id": t2,
            "kind": "substitute",
            "out_player_id": c2,
            "in_player_id": extras[1],
        },
    )
    assert res4["seq"] == 4
    assert c2 not in res4["members"] and extras[1] in res4["members"]

    # Validation failures on team 3 (untouched base: c3 + p[8..11]).
    def bad(body: dict[str, Any]) -> dict[str, Any]:
        return _post_roster(app_client, period_id, body, expect=400)

    # less_one / substitute argument shape.
    bad({"team_id": t3, "kind": "less_one", "out_player_id": p[8], "in_player_id": extras[2]})
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8]})
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": None})
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": p[8]})
    bad({"team_id": t3, "kind": "no_show", "out_player_id": p[8]})
    bad({"team_id": t3, "kind": "swap", "out_player_id": p[8], "in_player_id": extras[2]})
    # out_player must be in the team's current members.
    bad({"team_id": t3, "kind": "less_one", "out_player_id": extras[5]})
    bad({"team_id": t3, "kind": "less_one", "out_player_id": p[0]})
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": p[9]})
    # in_player eligibility: registrant, not captain, not in another/any team,
    # not previously substituted/out, not an out player re-entering.
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": setup["withdrawn"]})
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": setup["anonymized"]})
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": 999999})
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": c1})
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": setup["captains"][2]})
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": p[5]})  # other team
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": p[4]})  # other team
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": extras[0]})  # already sub-in
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": p[1]})  # less_one out
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[8], "in_player_id": extras[1]})  # already sub-in
    # A player who was on team 3 base and was less_one cannot return as sub.
    res_less3 = _post_roster(
        app_client,
        period_id,
        {"team_id": t3, "kind": "less_one", "out_player_id": p[8]},
    )
    assert res_less3["seq"] == 5
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[9], "in_player_id": p[8]})

    # ID / note validation.
    bad({"team_id": "abc", "kind": "less_one", "out_player_id": p[10]})
    bad({"team_id": 999999, "kind": "less_one", "out_player_id": p[10]})
    bad({"team_id": t3, "kind": "less_one", "out_player_id": "abc"})
    bad({"team_id": t3, "kind": "substitute", "out_player_id": p[9], "in_player_id": "abc"})
    bad({"team_id": t3, "kind": "less_one", "out_player_id": p[9], "note": "长" * 501})
    bad({"team_id": t3, "kind": "less_one", "out_player_id": p[9], "note": 123})
    bad({})

    # seq is strictly monotonic per period (including all change kinds).
    seqs = [r["seq"] for r in _roster_rows(period_id)]
    assert seqs == sorted(seqs)
    assert len(seqs) == len(set(seqs)) == 5
    # All failed requests wrote nothing.
    assert len(_roster_rows(period_id)) == 5
    assert len(_audit_rows("ops.roster_change")) == 5


def test_roster_change_cross_period_state_guards_and_auth(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_roster_scene()
    period_id = setup["period_id"]
    t1 = setup["teams"][1]
    p = setup["pokemon"]
    extra = setup["extras"][0]

    # Period not found -> 404.
    _ops_login(app_client)
    _post_roster(
        app_client,
        999999,
        {"team_id": t1, "kind": "less_one", "out_player_id": p[0]},
        expect=404,
    )
    # Team belonging to another period -> 400.
    with db.write_connect() as conn:
        other_period = int(
            conn.execute(
                text(
                    "INSERT INTO periods (season_id, period_no, status, created_at) "
                    "VALUES (:sid, 2, 'drafted', :at) RETURNING id"
                ),
                {"sid": setup["season_id"], "at": _iso(FIXED_NOW_MS)},
            ).scalar_one()
        )
        other_team = int(
            conn.execute(
                text(
                    "INSERT INTO period_teams "
                    "  (period_id, seed_no, captain_id, team_sp) "
                    "VALUES (:pid, 1, :cid, 100) RETURNING id"
                ),
                {"pid": other_period, "cid": setup["captains"][0]},
            ).scalar_one()
        )
    _post_roster(
        app_client,
        period_id,
        {"team_id": other_team, "kind": "less_one", "out_player_id": p[0]},
        expect=400,
    )

    body = {"team_id": t1, "kind": "substitute", "out_player_id": p[0], "in_player_id": extra}
    # Period state guards.
    for bad_status in ("drafting", "closed", "boarding", "idle"):
        _set_period_status(period_id, bad_status)
        res = _post_roster(app_client, period_id, body, expect=409)
        assert res["code"] == "state_conflict", bad_status
    _set_period_status(period_id, "settled")
    res = _post_roster(app_client, period_id, body, expect=409)
    assert res["code"] == "already_settled"
    _set_period_status(period_id, "drafted")

    # Terminal season guards.
    for season_status in ("ended_early", "finished"):
        _set_season_status(setup["season_id"], season_status)
        res = _post_roster(app_client, period_id, body, expect=409)
        assert res["code"] == "state_conflict"
    _set_season_status(setup["season_id"], "ongoing")

    # Auth: missing cookie -> 401, invalid cookie -> 403, cross-site -> 403.
    app_client.cookies.clear()
    resp = app_client.post(
        f"/api/ops/periods/{period_id}/roster-change", json=body
    )
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthorized"
    app_client.cookies.set(session.OPS_SESSION_COOKIE, "bad-token", path="/")
    resp = app_client.post(
        f"/api/ops/periods/{period_id}/roster-change", json=body
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "forbidden"
    _ops_login(app_client)
    resp = app_client.post(
        f"/api/ops/periods/{period_id}/roster-change",
        json=body,
        headers={"origin": "https://evil.invalid"},
    )
    assert resp.status_code == 403
    resp = app_client.post(
        f"/api/ops/periods/{period_id}/roster-change",
        json=body,
        headers={"sec-fetch-site": "cross-site"},
    )
    assert resp.status_code == 403
    # Missing / non-object body with valid auth -> 400.
    resp = app_client.post(f"/api/ops/periods/{period_id}/roster-change")
    assert resp.status_code == 400
    resp = app_client.post(
        f"/api/ops/periods/{period_id}/roster-change", json=["x"]
    )
    assert resp.status_code == 400
    assert _roster_rows(period_id) == []


def test_multi_missing_substitute_less_one_and_forfeit_tc43(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_roster_scene()
    period_id = setup["period_id"]
    t1, t2 = setup["teams"][1], setup["teams"][2]
    p = setup["pokemon"]
    extras = setup["extras"]
    semi1 = setup["matches"]["semi1"]
    _ops_login(app_client)

    # Team 1 missing 2 -> fill both with substitutes (缺 N 补 N).
    _post_roster(
        app_client,
        period_id,
        {"team_id": t1, "kind": "substitute", "out_player_id": p[0], "in_player_id": extras[0]},
    )
    _post_roster(
        app_client,
        period_id,
        {"team_id": t1, "kind": "substitute", "out_player_id": p[1], "in_player_id": extras[1]},
    )
    expected_t1 = (_base_members(setup, 1) - {p[0], p[1]}) | {extras[0], extras[1]}
    with db.connect() as conn:
        assert rc.team_members_now(conn, t1) == expected_t1
        assert rc.members(conn, t1, semi1) == expected_t1

    # Team 2 can only fill one -> one substitute + one less_one.
    _post_roster(
        app_client,
        period_id,
        {"team_id": t2, "kind": "substitute", "out_player_id": p[4], "in_player_id": extras[2]},
    )
    _post_roster(
        app_client,
        period_id,
        {"team_id": t2, "kind": "less_one", "out_player_id": p[5]},
    )
    expected_t2 = (_base_members(setup, 2) - {p[4], p[5]}) | {extras[2]}
    with db.connect() as conn:
        assert rc.members(conn, t2, semi1) == expected_t2

    # Forfeit: team 1 concedes -> opponent team 2 wins and advances to final.
    # Because roster_changes exist, first result recording needs played_at.
    _post_result(
        app_client,
        semi1,
        {"status": "forfeit", "winner_team": t2},
        expect=400,
    )
    res = _post_result(
        app_client,
        semi1,
        {
            "status": "forfeit",
            "winner_team": t2,
            "played_at": _iso(FIXED_NOW_MS),
            "note": "补不满弃权",
        },
    )
    assert res["match"]["status"] == "forfeit"
    assert res["match"]["winner_team"] == t2
    assert res["final"]["team_a"] == t2
    # Recorded played_at at/after registrations -> changed members apply.
    with db.connect() as conn:
        assert rc.members(conn, t1, semi1) == expected_t1
        assert rc.members(conn, t2, semi1) == expected_t2


def _post_result(client, match_id: int, body: dict[str, Any], *, expect: int = 200):
    resp = client.post(f"/api/ops/matches/{match_id}/result", json=body)
    assert resp.status_code == expect, f"{resp.status_code} {resp.text}"
    return resp.json()


def test_result_played_at_update_recomputes_match_members(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_roster_scene()
    period_id = setup["period_id"]
    t1, t2 = setup["teams"][1], setup["teams"][2]
    p0 = setup["pokemon"][0]
    extra0 = setup["extras"][0]
    semi1 = setup["matches"]["semi1"]
    base = _base_members(setup, 1)
    _ops_login(app_client)
    _post_roster(
        app_client,
        period_id,
        {"team_id": t1, "kind": "substitute", "out_player_id": p0, "in_player_id": extra0},
    )
    changed = (base - {p0}) | {extra0}
    # Recorded played_at == registration time -> change applies (<=).
    res = _post_result(
        app_client,
        semi1,
        {
            "status": "done",
            "winner_team": t1,
            "played_at": _iso(FIXED_NOW_MS),
        },
    )
    assert res["match"]["played_at"] == _iso(FIXED_NOW_MS)
    with db.connect() as conn:
        assert rc.members(conn, t1, semi1) == changed
    # Re-record with an earlier played_at -> registration no longer applies.
    res = _post_result(
        app_client,
        semi1,
        {
            "status": "done",
            "winner_team": t1,
            "played_at": _iso(FIXED_NOW_MS - 60_000),
        },
    )
    assert res["match"]["played_at"] == _iso(FIXED_NOW_MS - 60_000)
    with db.connect() as conn:
        assert rc.members(conn, t1, semi1) == base


# ---------------------------------------------------------------------------
# No-show (FR-7.6) + 临阵脱逃 penalty
# ---------------------------------------------------------------------------

def test_no_show_captain_penalty_members_unchanged_and_idempotent(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_roster_scene()
    season_id = setup["season_id"]
    period_id = setup["period_id"]
    t1, t2 = setup["teams"][1], setup["teams"][2]
    c1, c2 = setup["captains"][0], setup["captains"][1]
    p = setup["pokemon"]
    base1 = _base_members(setup, 1)
    semi1 = setup["matches"]["semi1"]
    _ops_login(app_client)

    res = _post_no_show(
        app_client,
        period_id,
        {"team_id": t1, "player_id": c1, "note": "  选人后失联  "},
    )
    assert res["ok"] is True
    assert res["changed"] is True
    assert res["kind"] == "no_show"
    assert res["out_player_id"] == c1
    assert res["in_player_id"] is None
    assert res["player_id"] == c1
    assert res["seq"] == 1
    assert res["note"] == "选人后失联"
    assert res["decided_by"] == "ops"
    assert res["created_at"] == _iso(FIXED_NOW_MS)
    assert res["captain"] is True
    assert res["members"] == sorted(base1)
    # Membership is orthogonal: no_show never removes anyone.
    with db.connect() as conn:
        assert rc.team_members_now(conn, t1) == base1
        assert rc.members(conn, t1, semi1) == base1

    penalty = res["linzhentaotao"]
    event_key = f"s{season_id}:linzhentaotao:{c1}"
    assert penalty["applied"] is True
    assert penalty["inserted"] is True
    assert penalty["already_exists"] is False
    assert penalty["event_key"] == event_key
    assert penalty["delta"] == -7
    assert penalty["board"] == "captain"
    assert penalty["title_code"] == "linzhentaotao"
    assert penalty["period_id"] is None
    assert penalty["player_id"] == c1
    assert penalty["ledger_id"] is not None

    ledger = _rows(
        "SELECT * FROM points_ledger WHERE event_key = :k", {"k": event_key}
    )
    assert len(ledger) == 1
    row = ledger[0]
    assert row["season_id"] == season_id
    assert row["period_id"] is None
    assert row["player_id"] == c1
    assert row["title_code"] == "linzhentaotao"
    assert row["delta"] == -7
    assert row["board"] == "captain"
    assert row["counterpart_id"] is None
    assert row["match_id"] is None
    assert row["pick_no"] is None
    assert row["note"] == "选人后失联"
    assert row["created_at"] == _iso(FIXED_NOW_MS)

    changes = _roster_rows(period_id)
    assert len(changes) == 1
    assert changes[0]["kind"] == "no_show"
    assert changes[0]["out_player_id"] == c1
    assert changes[0]["in_player_id"] is None
    assert changes[0]["seq"] == 1
    assert changes[0]["decided_by"] == "ops"

    audits = _audit_rows("ops.no_show")
    assert len(audits) == 1
    audit = audits[0]
    assert audit["actor_type"] == "ops"
    assert audit["target_type"] == "roster_change"
    assert audit["target_id"] == res["id"]
    assert audit["created_at"] == _iso(FIXED_NOW_MS)
    payload = audit["payload"]
    assert payload["kind"] == "no_show"
    assert payload["player_id"] == c1
    assert payload["captain"] is True
    assert payload["members_unchanged"] is True
    assert payload["members"] == sorted(base1)
    assert payload["linzhentaotao"]["event_key"] == event_key
    assert payload["linzhentaotao"]["inserted"] is True

    # Repeat marking: idempotent, no duplicate row/audit/ledger.
    fixed_clock.advance(10_000)
    again = _post_no_show(
        app_client,
        period_id,
        {"team_id": t1, "player_id": c1, "note": "再次标记"},
    )
    assert again["changed"] is False
    assert again["id"] == res["id"]
    assert again["seq"] == 1
    assert again["note"] == "选人后失联"
    assert again["linzhentaotao"]["applied"] is True
    assert again["linzhentaotao"]["inserted"] is False
    assert again["linzhentaotao"]["already_exists"] is True
    assert len(_roster_rows(period_id)) == 1
    assert len(_audit_rows("ops.no_show")) == 1
    assert len(_rows("SELECT * FROM points_ledger WHERE event_key = :k", {"k": event_key})) == 1

    # Ordinary pokemon no-show: no penalty, no membership change, no ledger.
    res_poke = _post_no_show(
        app_client,
        period_id,
        {"team_id": t2, "player_id": p[4]},
    )
    assert res_poke["changed"] is True
    assert res_poke["seq"] == 2
    assert res_poke["captain"] is False
    assert res_poke["linzhentaotao"] is None
    assert res_poke["members"] == sorted(_base_members(setup, 2))
    assert len(_rows("SELECT * FROM points_ledger")) == 1
    assert _audit_rows("ops.no_show")[-1]["payload"]["captain"] is False

    # A second captain gets their own penalty; seq keeps increasing.
    res_c2 = _post_no_show(
        app_client, period_id, {"team_id": t2, "player_id": c2}
    )
    assert res_c2["seq"] == 3
    assert res_c2["captain"] is True
    assert res_c2["linzhentaotao"]["inserted"] is True
    assert res_c2["linzhentaotao"]["event_key"] == f"s{season_id}:linzhentaotao:{c2}"
    assert len(_rows("SELECT * FROM points_ledger")) == 2

    # Validation: player must belong to the team / exist.
    _post_no_show(
        app_client, period_id, {"team_id": t1, "player_id": setup["extras"][5]}, expect=400
    )
    _post_no_show(
        app_client, period_id, {"team_id": t1, "player_id": 999999}, expect=400
    )
    _post_no_show(
        app_client, period_id, {"team_id": t2, "player_id": p[0]}, expect=400
    )
    _post_no_show(
        app_client, period_id, {"team_id": 999999, "player_id": c1}, expect=400
    )
    _post_no_show(
        app_client,
        period_id,
        {"team_id": t1, "player_id": p[2], "note": "长" * 501},
        expect=400,
    )
    _post_no_show(app_client, period_id, {}, expect=400)

    # no_show is orthogonal to less_one/substitute registration: the same
    # player can still be swapped out afterwards.
    res_orth = _post_roster(
        app_client,
        period_id,
        {
            "team_id": t1,
            "kind": "substitute",
            "out_player_id": p[0],
            "in_player_id": setup["extras"][0],
        },
    )
    assert res_orth["seq"] == 4
    assert p[0] not in res_orth["members"]


def test_no_show_while_drafting_penalty_and_existing_event_key(
    app_client, fixed_clock, fixed_rng, db_path
):
    # Period still in ``drafting`` (选人已开始) also triggers 临阵脱逃.
    setup = _seed_roster_scene(period_status="drafting", with_matches=False)
    season_id = setup["season_id"]
    period_id = setup["period_id"]
    c1 = setup["captains"][0]
    t1 = setup["teams"][1]
    _ops_login(app_client)
    res = _post_no_show(
        app_client, period_id, {"team_id": t1, "player_id": c1}
    )
    assert res["captain"] is True
    assert res["linzhentaotao"]["inserted"] is True
    assert res["linzhentaotao"]["event_key"] == f"s{season_id}:linzhentaotao:{c1}"
    row = _rows(
        "SELECT * FROM points_ledger WHERE event_key = :k",
        {"k": f"s{season_id}:linzhentaotao:{c1}"},
    )[0]
    assert row["delta"] == -7 and row["board"] == "captain" and row["period_id"] is None
    assert row["note"] == "选人开始后放鸽子"

    # If the season-level penalty was already recorded (e.g. withdraw/decline),
    # marking no-show does not double-book.
    setup2 = _seed_roster_scene(
        season_status="ongoing",
        period_status="drafted",
        with_matches=False,
        nickname_suffix="B",
    )
    season2 = setup2["season_id"]
    period2 = setup2["period_id"]
    c3 = setup2["captains"][2]
    t3 = setup2["teams"][3]
    key = f"s{season2}:linzhentaotao:{c3}"
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO points_ledger "
                "  (season_id, period_id, player_id, title_code, delta, board, "
                "   event_key, note, created_at) "
                "VALUES (:sid, NULL, :pid, 'linzhentaotao', -7, 'captain', :k, '既有流水', :at)"
            ),
            {"sid": season2, "pid": c3, "k": key, "at": _iso(FIXED_NOW_MS)},
        )
    res2 = _post_no_show(
        app_client, period2, {"team_id": t3, "player_id": c3}
    )
    assert res2["linzhentaotao"]["applied"] is True
    assert res2["linzhentaotao"]["inserted"] is False
    assert res2["linzhentaotao"]["already_exists"] is True
    ledger = _rows("SELECT * FROM points_ledger WHERE event_key = :k", {"k": key})
    assert len(ledger) == 1
    assert ledger[0]["note"] == "既有流水"


def test_no_show_state_guards_auth_and_same_origin(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_roster_scene()
    season_id = setup["season_id"]
    period_id = setup["period_id"]
    t1 = setup["teams"][1]
    c1 = setup["captains"][0]
    body = {"team_id": t1, "player_id": c1}

    _ops_login(app_client)
    _post_no_show(app_client, 999999, body, expect=404)
    # Team from another period -> 400.
    with db.write_connect() as conn:
        other_period = int(
            conn.execute(
                text(
                    "INSERT INTO periods (season_id, period_no, status, created_at) "
                    "VALUES (:sid, 2, 'drafted', :at) RETURNING id"
                ),
                {"sid": season_id, "at": _iso(FIXED_NOW_MS)},
            ).scalar_one()
        )
        other_team = int(
            conn.execute(
                text(
                    "INSERT INTO period_teams "
                    "  (period_id, seed_no, captain_id, team_sp) "
                    "VALUES (:pid, 1, :cid, 100) RETURNING id"
                ),
                {"pid": other_period, "cid": c1},
            ).scalar_one()
        )
    _post_no_show(app_client, period_id, {"team_id": other_team, "player_id": c1}, expect=400)

    # Period state: settled -> already_settled; pre-draft states -> conflict.
    _set_period_status(period_id, "settled")
    res = _post_no_show(app_client, period_id, body, expect=409)
    assert res["code"] == "already_settled"
    for bad_status in ("boarding", "idle"):
        _set_period_status(period_id, bad_status)
        res = _post_no_show(app_client, period_id, body, expect=409)
        assert res["code"] == "state_conflict"
    _set_period_status(period_id, "drafted")
    for season_status in ("ended_early", "finished"):
        _set_season_status(season_id, season_status)
        res = _post_no_show(app_client, period_id, body, expect=409)
        assert res["code"] == "state_conflict"
    _set_season_status(season_id, "ongoing")
    assert _roster_rows(period_id) == []

    # Auth / same-origin.
    app_client.cookies.clear()
    resp = app_client.post(f"/api/ops/periods/{period_id}/no-show", json=body)
    assert resp.status_code == 401
    app_client.cookies.set(session.OPS_SESSION_COOKIE, "bad", path="/")
    resp = app_client.post(f"/api/ops/periods/{period_id}/no-show", json=body)
    assert resp.status_code == 403
    _ops_login(app_client)
    resp = app_client.post(
        f"/api/ops/periods/{period_id}/no-show",
        json=body,
        headers={"origin": "https://evil.invalid"},
    )
    assert resp.status_code == 403
    resp = app_client.post(
        f"/api/ops/periods/{period_id}/no-show",
        json=body,
        headers={"sec-fetch-site": "cross-site"},
    )
    assert resp.status_code == 403
    resp = app_client.post(f"/api/ops/periods/{period_id}/no-show")
    assert resp.status_code == 400
    assert _roster_rows(period_id) == []
    assert _rows("SELECT * FROM points_ledger") == []


def test_no_show_closed_rejected_and_drafting_non_captain_no_penalty(
    app_client, fixed_clock, fixed_rng, db_path
):
    setup = _seed_roster_scene(
        season_status="ongoing",
        period_status="closed",
        with_matches=False,
        nickname_suffix="C",
    )
    season_id = setup["season_id"]
    period_id = setup["period_id"]
    team_id = setup["teams"][1]
    captain = setup["captains"][0]
    _ops_login(app_client)
    with db.connect() as conn:
        before_members = rc.team_members_now(conn, team_id)
    # ``closed`` has no period_teams in real flows (teams are created by
    # start-draft), so no-show is no longer accepted there.
    res = _post_no_show(
        app_client,
        period_id,
        {"team_id": team_id, "player_id": captain, "note": "关车门后到点未到"},
        expect=409,
    )
    assert res["code"] == "state_conflict"
    assert "当前期次状态不能登记放鸽子" in res["detail"]
    assert _roster_rows(period_id) == []
    assert _rows("SELECT * FROM points_ledger WHERE season_id = :s", {"s": season_id}) == []

    # Once drafting starts, an ordinary pokemon no-show is allowed without
    # any captain penalty or membership change.
    _set_period_status(period_id, "drafting")
    pokemon_player = setup["pokemon"][0]
    res = _post_no_show(
        app_client,
        period_id,
        {
            "team_id": team_id,
            "player_id": pokemon_player,
            "note": "选人开始后普通选手未到",
        },
    )
    assert res["ok"] is True and res["kind"] == "no_show"
    assert res["captain"] is False
    assert res["linzhentaotao"] is None
    with db.connect() as conn:
        assert rc.team_members_now(conn, team_id) == before_members
    rows = _rows(
        "SELECT kind, out_player_id FROM roster_changes "
        " WHERE period_id = :p AND kind = 'no_show'",
        {"p": period_id},
    )
    assert rows == [{"kind": "no_show", "out_player_id": pokemon_player}]
    assert (
        _rows(
            "SELECT * FROM points_ledger WHERE season_id = :s",
            {"s": season_id},
        )
        == []
    )
