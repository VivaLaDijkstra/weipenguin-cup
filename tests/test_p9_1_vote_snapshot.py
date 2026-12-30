"""P9.1 vote snapshot regressions.

Voting must consistently use the initial roster snapshot ∩ current valid
identities for open thresholds, candidate/exclusion pool, GET/PUT voter
eligibility, and tallying. Late registrants stay able to sign up and board a
period, but never enter the initial captain vote snapshot.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from app import clock, db, session
from app.services import audit, season as season_service

FIXED_NOW_MS = 1_767_225_600_000
DAY_MS = 24 * 60 * 60 * 1000
PASSWORD = "pw-123456"


def _iso(ms: int) -> str:
    return season_service._iso_from_ms(ms)


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _create_season(
    *,
    status: str = "signup",
    name: str = "S1",
    registration_closed_at: str | None = None,
    score_lock_at: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons "
                    "  (name, status, periods_total, registration_closed_at, score_lock_at) "
                    "VALUES (:name, :status, 4, :closed_at, :lock_at) RETURNING id"
                ),
                {
                    "name": name,
                    "status": status,
                    "closed_at": registration_closed_at,
                    "lock_at": score_lock_at,
                },
            ).scalar_one()
        )


_ADD_COUNTER = {"n": 0}


def _add_player(
    nickname: str,
    *,
    mmr: int,
    willing_captain: int = 0,
    created_at: str | None = None,
) -> int:
    _ADD_COUNTER["n"] += 1
    steam = f"98765{_ADD_COUNTER['n']:06d}"
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO players "
                    "  (nickname, password_hash, mmr, steam_friend_code, positions, "
                    "   intro, willing_captain, status, created_at) "
                    "VALUES (:nickname, 'scrypt$aa$bb', :mmr, :steam, '1,3', '', "
                    "        :willing, 'registered', :created_at) RETURNING id"
                ),
                {
                    "nickname": nickname,
                    "mmr": mmr,
                    "steam": steam,
                    "willing": willing_captain,
                    "created_at": created_at,
                },
            ).scalar_one()
        )


def _seed_players(
    count: int, *, willing_first: int, created_at: str | None = None
) -> list[int]:
    return [
        _add_player(
            f"快照选手{i + 1:02d}",
            mmr=4000 + i * 50,
            willing_captain=1 if i < willing_first else 0,
            created_at=created_at,
        )
        for i in range(count)
    ]


def _signup(client, nickname: str, *, steam: str, willing: bool) -> int:
    resp = client.post(
        "/api/signup",
        json={
            "nickname": nickname,
            "password": PASSWORD,
            "password_confirm": PASSWORD,
            "mmr": 4800,
            "steam_friend_code": steam,
            "positions": [1, 2],
            "allies": [],
            "rivals": [],
            "intro": "后报",
            "willing_captain": willing,
        },
    )
    assert resp.status_code == 200, resp.text
    return int(
        _scalar("SELECT id FROM players WHERE nickname = :n", {"n": nickname})
    )


def _login(client, player_id: int) -> str:
    with db.write_connect() as conn:
        token = session.issue_player_session(conn, player_id, now_ms=clock.now_ms())
    client.cookies.set(session.PLAYER_SESSION_COOKIE, token, path="/")
    return token


def test_late_signup_excluded_from_vote_flow_but_can_still_signup(
    app_client, fixed_clock, db_path
):
    db.init_db()
    now = fixed_clock.now_ms
    sid = _create_season()
    original = _seed_players(20, willing_first=4, created_at=_iso(now - 1000))
    c1, c2 = original[0], original[1]
    with db.write_connect() as conn:
        season_service.close_registration(conn, now_ms=now)
    locked_audit = _rows(
        "SELECT payload FROM audit_logs "
        " WHERE action = 'season.close_registration' ORDER BY id DESC LIMIT 1"
    )[0]
    snapshot = json.loads(locked_audit["payload"])
    assert snapshot["registered_player_ids"] == original
    assert snapshot["candidate_player_ids"] == original[:4]

    fixed_clock.advance(60_000)
    late = _signup(app_client, "后报21", steam="12345678901", willing=True)
    # Public scoreboard still shows the initial 20; late signup absent.
    board = app_client.get("/api/scoreboard").json()
    listed_ids = [int(p["player_id"]) for p in board["players"]]
    assert listed_ids == original
    assert late not in listed_ids
    assert board["signup_count"] == 20

    with db.write_connect() as conn:
        season_service.lock_score(conn, now_ms=fixed_clock.now_ms)
    with db.write_connect() as conn:
        opened = season_service.open_vote(conn, now_ms=fixed_clock.now_ms)
    assert opened["candidate_ids"] == original[:4]
    assert opened["candidate_count"] == 4
    assert opened["registered_count"] == 20
    round_row = _rows(
        "SELECT * FROM captain_vote_rounds WHERE season_id = :s", {"s": sid}
    )[0]
    assert json.loads(round_row["candidate_ids"]) == original[:4]

    # GET /api/vote: late signup cannot vote and is not shown as a candidate.
    _login(app_client, late)
    view = app_client.get("/api/vote").json()
    assert view["can_vote"] is False
    assert view["my_votes"] == []
    assert {int(c["player_id"]) for c in view["candidates"]} == set(original[:4])
    assert late not in {int(c["player_id"]) for c in view["candidates"]}

    # PUT /api/vote: late signup rejected with 403; no ballot/event rows land.
    for ballot in ([late], [c1], []):
        resp = app_client.put("/api/vote", json={"candidate_ids": ballot})
        assert resp.status_code == 403, (ballot, resp.text)
        assert resp.json()["code"] == "forbidden"
    assert _scalar("SELECT COUNT(*) FROM captain_votes") == 0
    assert _scalar("SELECT COUNT(*) FROM captain_vote_events") == 0

    # Initial snapshot voter can still vote normally.
    _login(app_client, original[9])
    assert app_client.get("/api/vote").json()["can_vote"] is True
    ok = app_client.put("/api/vote", json={"candidate_ids": [c1, c2]})
    assert ok.status_code == 200, ok.text
    live = app_client.get("/api/vote").json()
    by_id = {int(c["player_id"]): c for c in live["candidates"]}
    assert by_id[c1]["votes"] == 1 and by_id[c2]["votes"] == 1
    assert late not in by_id


def test_missing_initial_registrant_and_late_signup_cannot_fill_thresholds(
    app_client, fixed_clock, db_path
):
    db.init_db()
    now = fixed_clock.now_ms
    _create_season()
    original = _seed_players(20, willing_first=4, created_at=_iso(now - 1000))
    with db.write_connect() as conn:
        season_service.close_registration(conn, now_ms=now)
    fixed_clock.advance(60_000)
    late = _signup(app_client, "补门槛21", steam="12345678902", willing=True)
    # Withdraw one original candidate: current eligible registrants are still
    # 20 (19 original + late) and current willing candidates are 4, but the
    # initial snapshot intersection is 19 / 3.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE players SET status = 'withdrawn' WHERE id = :id"),
            {"id": original[0]},
        )
        season_service.lock_score(conn, now_ms=fixed_clock.now_ms)
    with db.write_connect() as conn:
        try:
            season_service.open_vote(conn, now_ms=fixed_clock.now_ms)
            raise AssertionError("open_vote should reject snapshot shortfall")
        except Exception as exc:
            detail = exc.detail if hasattr(exc, "detail") else {}
            assert getattr(exc, "status_code", None) == 409
            assert detail["code"] == "eligibility"
            assert detail["need_players"] == 1
            assert detail["need_candidates"] == 1

    # Late signup remains a valid registrant for non-vote participation
    # (profile editing still allowed after initial roster lock).
    _login(app_client, late)
    me = app_client.get("/api/me")
    assert me.status_code == 200
    assert me.json()["can_edit"] is True
    assert _scalar(
        "SELECT status FROM players WHERE id = :id", {"id": late}
    ) == "registered"


def test_late_candidate_and_late_signup_cannot_refill_candidate_threshold(
    app_client, fixed_clock, db_path
):
    db.init_db()
    now = fixed_clock.now_ms
    _create_season()
    # 21 initial roster players (4 candidates + 17 regular) so withdrawing one
    # candidate leaves 20 valid initial registrants but only 3 candidates.
    original = _seed_players(21, willing_first=4, created_at=_iso(now - 1000))
    with db.write_connect() as conn:
        season_service.close_registration(conn, now_ms=now)
    fixed_clock.advance(60_000)
    late = _signup(app_client, "晚候选22", steam="12345678903", willing=True)
    # Late willing signup is not a candidate: exclude must reject it.
    with db.write_connect() as conn:
        try:
            season_service.exclude_candidate(conn, late, "晚候选")
            raise AssertionError("late signup must not be excludable as candidate")
        except Exception as exc:
            detail = exc.detail if hasattr(exc, "detail") else {}
            assert getattr(exc, "status_code", None) == 409
            assert detail["code"] == "state_conflict"
    # Withdraw one original candidate: current eligible registrants are 21
    # (20 original + late), current willing candidates 4 (3 original + late),
    # but snapshot ∩ current valid is 20 registered / 3 candidates.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE players SET status = 'withdrawn' WHERE id = :id"),
            {"id": original[3]},
        )
        season_service.lock_score(conn, now_ms=fixed_clock.now_ms)
    with db.write_connect() as conn:
        try:
            season_service.open_vote(conn, now_ms=fixed_clock.now_ms)
            raise AssertionError("late willing signup must not restore candidates")
        except Exception as exc:
            detail = exc.detail if hasattr(exc, "detail") else {}
            assert getattr(exc, "status_code", None) == 409
            assert detail["code"] == "eligibility"
            assert detail["need_players"] == 0
            assert detail["need_candidates"] == 1


def test_new_signup_during_vote_cannot_vote_and_rogue_votes_ignored(
    app_client, fixed_clock, db_path
):
    db.init_db()
    now = fixed_clock.now_ms
    sid = _create_season()
    original = _seed_players(20, willing_first=4, created_at=_iso(now - 1000))
    c1, c2 = original[0], original[1]
    with db.write_connect() as conn:
        season_service.close_registration(conn, now_ms=now)
    with db.write_connect() as conn:
        season_service.lock_score(conn, now_ms=now)
    with db.write_connect() as conn:
        season_service.open_vote(conn, now_ms=now)

    fixed_clock.advance(60_000)
    late = _signup(app_client, "投票中新报名", steam="12345678904", willing=True)
    _login(app_client, late)
    assert app_client.get("/api/vote").json()["can_vote"] is False
    denied = app_client.put("/api/vote", json={"candidate_ids": [late]})
    assert denied.status_code == 403

    # Simulate a legacy/rogue ballot row from the late signup (e.g. created by
    # pre-fix code) plus one valid ballot from the initial snapshot.
    _login(app_client, original[9])
    assert app_client.put("/api/vote", json={"candidate_ids": [c2]}).status_code == 200
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO captain_votes "
                "  (season_id, round_no, voter_id, candidate_id, created_at) "
                "VALUES (:sid, 1, :voter, :cid, :at)"
            ),
            {"sid": sid, "voter": late, "cid": c1, "at": _iso(clock.now_ms())},
        )
    live = app_client.get("/api/vote").json()
    by_id = {int(c["player_id"]): c for c in live["candidates"]}
    assert by_id[c1]["votes"] == 0, "late voter ballot must not enter live tally"
    assert by_id[c2]["votes"] == 1

    with db.write_connect() as conn:
        closed = season_service.close_vote(conn, now_ms=clock.now_ms())
    votes = {int(r["player_id"]): r["votes"] for r in closed["ranking"]}
    assert votes[c1] == 0 and votes[c2] == 1
    assert closed["total_votes"] == 1
    assert closed["voter_count"] == 1


def test_legacy_round_with_late_candidate_and_no_snapshot_audit(
    app_client, fixed_clock, db_path
):
    db.init_db()
    now = fixed_clock.now_ms
    # Old deployment shape: no initial-lock audit IDs, only the closed-at
    # timestamp and a count-only legacy audit payload.
    sid = _create_season(
        status="score_public",
        registration_closed_at=_iso(now),
        score_lock_at=_iso(now + DAY_MS),
    )
    original = _seed_players(20, willing_first=4, created_at=_iso(now - 1000))
    with db.write_connect() as conn:
        audit.write_audit(
            conn,
            "ops",
            None,
            "season.close_registration",
            "season",
            sid,
            payload={"registered_count": 20, "candidate_count": 4},
            created_at=_iso(now),
        )
    fixed_clock.advance(60_000)
    late = _signup(app_client, "旧库晚报名", steam="12345678905", willing=True)
    with db.write_connect() as conn:
        season_service.lock_score(conn, now_ms=fixed_clock.now_ms)
    # Simulate an old buggy open round that included the late candidate.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO captain_vote_rounds "
                "  (season_id, round_no, status, candidate_ids, slots, opened_at) "
                "VALUES (:sid, 1, 'open', :cands, 4, :at)"
            ),
            {
                "sid": sid,
                "cands": json.dumps([*original[:4], late]),
                "at": _iso(fixed_clock.now_ms),
            },
        )
        conn.execute(
            text("UPDATE seasons SET status = 'captain_vote' WHERE id = :sid"),
            {"sid": sid},
        )
    view = app_client.get("/api/vote").json()
    assert {int(c["player_id"]) for c in view["candidates"]} == set(original[:4])
    assert late not in {int(c["player_id"]) for c in view["candidates"]}
    _login(app_client, late)
    assert app_client.get("/api/vote").json()["can_vote"] is False
    assert app_client.put("/api/vote", json={"candidate_ids": [late]}).status_code == 403
    _login(app_client, original[10])
    assert app_client.get("/api/vote").json()["can_vote"] is True
    with db.write_connect() as conn:
        closed = season_service.close_vote(conn, now_ms=fixed_clock.now_ms)
    assert {int(r["player_id"]) for r in closed["ranking"]} == set(original[:4])


def test_legacy_no_snapshot_no_lock_at_keeps_old_compatibility(db_path):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    _create_season(status="score_locked")
    original = _seed_players(20, willing_first=4, created_at=_iso(FIXED_NOW_MS))
    with db.write_connect() as conn:
        opened = season_service.open_vote(conn)
    assert opened["candidate_ids"] == original[:4]
    assert opened["registered_count"] == 20
