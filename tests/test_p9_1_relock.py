"""P9.1 unified initial roster sets and pre-vote re-lock recovery regressions."""
from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text

from app import clock, db, session
from app.services import audit, players, season as season_service

OPS_PASSWORD = "ops-test-password-1234567890"
PLAYER_PASSWORD = "pw-123456"
DAY_MS = 24 * 60 * 60 * 1000


@pytest.fixture
def ops_env(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("OPS_PASSWORD", OPS_PASSWORD)
    return OPS_PASSWORD


def _iso(ms: int) -> str:
    return season_service._iso_from_ms(ms)


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _create_season() -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons (name, status, periods_total, created_at) "
                    "VALUES ('S1', 'signup', 4, :at) RETURNING id"
                ),
                {"at": _iso(clock.now_ms())},
            ).scalar_one()
        )


def _add_player(
    nickname: str,
    *,
    mmr: int,
    willing_captain: int = 0,
    created_at: str | None = None,
    steam: str | None = None,
) -> int:
    n = len(_rows("SELECT id FROM players")) + 1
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
                    "steam": steam or f"98765{n:06d}",
                    "willing": willing_captain,
                    "created_at": created_at or _iso(clock.now_ms()),
                },
            ).scalar_one()
        )


def _seed_players(count: int, *, willing_first: int, created_at: str) -> list[int]:
    return [
        _add_player(
            f"选手{i + 1:02d}",
            mmr=4000 + i * 50,
            willing_captain=1 if i < willing_first else 0,
            created_at=created_at,
            steam=f"8888{i + 1:06d}",
        )
        for i in range(count)
    ]


def _login_player(client, player_id: int) -> None:
    with db.write_connect() as conn:
        token = session.issue_player_session(conn, player_id, now_ms=clock.now_ms())
    client.cookies.set(session.PLAYER_SESSION_COOKIE, token, path="/")


def _login_ops(client) -> None:
    resp = client.post("/api/ops/login", json={"password": OPS_PASSWORD})
    assert resp.status_code == 200, resp.text


def _signup(client, nickname: str, *, steam: str, willing: bool = True) -> int:
    resp = client.post(
        "/api/signup",
        json={
            "nickname": nickname,
            "password": PLAYER_PASSWORD,
            "password_confirm": PLAYER_PASSWORD,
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
    return int(_scalar("SELECT id FROM players WHERE nickname = :n", {"n": nickname}))


def _insert_report(season_id: int, target_id: int, submitter_id: int, kind: str) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO player_reports "
                    "  (season_id, target_player_id, submitted_by, kind, note, status, created_at) "
                    "VALUES (:sid, :target, :submitter, :kind, '举报说明', 'pending_manual', :at) "
                    "RETURNING id"
                ),
                {
                    "sid": season_id,
                    "target": target_id,
                    "submitter": submitter_id,
                    "kind": kind,
                    "at": _iso(clock.now_ms()),
                },
            ).scalar_one()
        )


def _resolve_report(client, report_id: int, *, action: str) -> dict[str, Any]:
    resp = client.post(
        f"/api/ops/player-reports/{report_id}/resolve",
        json={"decision": "uphold", "action": action, "reason": "冒名举报成立"},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _setup_locked_with_late(app_client, fixed_clock):
    db.init_db()
    sid = _create_season()
    now = fixed_clock.now_ms
    original = _seed_players(20, willing_first=4, created_at=_iso(now - 1000))
    with db.write_connect() as conn:
        season_service.close_registration(conn, now_ms=now)
    fixed_clock.advance(60_000)
    late = _signup(app_client, "后报21", steam="12345678911", willing=True)
    return sid, original, late


def test_home_ops_and_delete_protection_use_initial_valid_set(
    app_client, fixed_clock, ops_env, db_path
):
    sid, original, late = _setup_locked_with_late(app_client, fixed_clock)
    # Home: total signup includes late player; candidate count/mark excludes them.
    home = app_client.get("/api/home").json()
    assert home["signup_count"] == 21
    assert home["season_signup_count"] == 21
    assert home["initial_registered_count"] == 20
    assert home["late_signup_count"] == 1
    assert home["willing_captain_count"] == 4
    by_nick = {p["nickname"]: p for p in home["signup_players"]}
    assert by_nick["后报21"]["willing_captain"] is False
    for i in range(4):
        assert by_nick[f"选手{i + 1:02d}"]["willing_captain"] is True
    _login_player(app_client, late)
    me = app_client.get("/api/me").json()
    assert me["in_initial_roster"] is False
    assert me["can_edit"] is True
    assert app_client.get("/api/home").json()["my"]["in_initial_roster"] is False

    # Ops state: initial effective thresholds and season total are distinct.
    _login_ops(app_client)
    state = app_client.get("/api/ops/state").json()
    assert state["signup_count"] == 21
    assert state["season_signup_count"] == 21
    assert state["registered_count"] == 20
    assert state["candidate_count"] == 4
    assert state["thresholds"]["met"] is True
    assert state["counts"]["registered_players"] == 21
    assert state["counts"]["candidate_players"] == 4
    late_row = next(p for p in state["players"] if p["player_id"] == late)
    assert late_row["willing_captain"] is True
    assert late_row["candidate"] is False
    assert late_row["in_initial_roster"] is False
    orig_row = next(p for p in state["players"] if p["player_id"] == original[0])
    assert orig_row["candidate"] is True
    assert orig_row["in_initial_roster"] is True
    assert state["relock"]["allowed_stage"] is True
    assert state["relock"]["met"] is True

    # Normal delete protection rejects removing an original candidate/registrant
    # even though late signup keeps the current total at 20/21.
    resp = app_client.post(
        f"/api/ops/players/{original[0]}/delete",
        json={"mode": "anonymize", "reason": "测试保护"},
    )
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == "eligibility"
    assert body["need_candidates"] == 1
    assert body["need_players"] == 0
    assert _scalar("SELECT status FROM players WHERE id = :id", {"id": original[0]}) == "registered"

    resp = app_client.post(
        f"/api/ops/players/{original[10]}/delete",
        json={"mode": "anonymize", "reason": "测试保护"},
    )
    assert resp.status_code == 409, resp.text
    body = resp.json()
    assert body["code"] == "eligibility"
    assert body["need_players"] == 1
    assert _scalar("SELECT status FROM players WHERE id = :id", {"id": original[10]}) == "registered"


def test_report_anomaly_removal_then_relock_and_vote_recovery(
    app_client, fixed_clock, ops_env, db_path
):
    sid, original, late = _setup_locked_with_late(app_client, fixed_clock)
    _login_player(app_client, original[5])
    # Raw relation preserved across lock/relock/recovery.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO player_relations (from_player, to_player, to_steam_id, kind) "
                "VALUES (:f, NULL, :s, :k)"
            ),
            {"f": original[5], "s": "99999999999", "k": "ally"},
        )
    # A legacy/prior audit row that must survive.
    with db.write_connect() as conn:
        audit.write_audit(
            conn,
            "ops",
            None,
            "test.legacy_review",
            "season",
            sid,
            payload={"legacy": True},
            created_at=_iso(fixed_clock.now_ms),
        )
    audit_count_before = int(_scalar("SELECT COUNT(*) FROM audit_logs"))

    # An impersonation report can still remove the fraudulent original
    # candidate even though it breaches the initial candidate threshold.
    _login_ops(app_client)
    report_id = _insert_report(sid, original[0], original[5], "impersonation")
    resolved = _resolve_report(app_client, report_id, action="anonymize")
    assert resolved["action"] == "anonymize"
    assert _scalar("SELECT status FROM players WHERE id = :id", {"id": original[0]}) == "withdrawn"
    assert _scalar(
        "SELECT status FROM player_reports WHERE id = :id", {"id": report_id}
    ) == "resolved_upheld"

    # State now reflects the broken initial set (19/3) while current valid
    # signups/candidates are 20/4 and allow a re-lock recovery.
    state = app_client.get("/api/ops/state").json()
    assert state["signup_count"] == 20  # 19 initial + late21
    assert state["registered_count"] == 19
    assert state["candidate_count"] == 3
    assert state["thresholds"]["met"] is False
    assert state["thresholds"]["need_players"] == 1
    assert state["thresholds"]["need_candidates"] == 1
    assert state["relock"]["met"] is True
    assert state["relock"]["registered_count"] == 20
    assert state["relock"]["candidate_count"] == 4
    assert any(t["key"] == "relock_initial_roster" and not t["blocked"] for t in state["todos"])

    # lock-score then open-vote still fails cleanly on the initial snapshot.
    assert app_client.post("/api/ops/season/lock-score").status_code == 200
    denied = app_client.post("/api/ops/season/vote/open")
    assert denied.status_code == 409
    assert denied.json()["code"] == "eligibility"

    # Old reopen-registration remains retired with no data mutation.
    timestamps_before = _rows(
        "SELECT status, registration_closed_at, score_lock_at FROM seasons WHERE id = :sid",
        {"sid": sid},
    )
    old_reopen = app_client.post("/api/ops/season/reopen-registration")
    assert old_reopen.status_code == 409
    assert _rows(
        "SELECT status, registration_closed_at, score_lock_at FROM seasons WHERE id = :sid",
        {"sid": sid},
    ) == timestamps_before

    # Explicit confirm=false is rejected without changing anything.
    bad_confirm = app_client.post(
        "/api/ops/season/lock-initial-roster", json={"confirm": False}
    )
    assert bad_confirm.status_code == 400
    assert bad_confirm.json()["code"] == "validation_error"
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "score_locked"

    # Re-lock using the existing lock-initial-roster endpoint + explicit confirm.
    fixed_clock.advance(5_000)
    relock_at = fixed_clock.now_ms
    relocked = app_client.post(
        "/api/ops/season/lock-initial-roster", json={"confirm": True}
    )
    assert relocked.status_code == 200, relocked.text
    body = relocked.json()
    assert body["relocked"] is True
    assert body["status"] == "score_public"
    assert body["previous_status"] == "score_locked"
    assert body["registered_count"] == 20
    assert body["candidate_count"] == 4
    assert body["score_lock_at"] == _iso(relock_at + DAY_MS)
    assert body["registration_closed_at"] == _iso(relock_at)
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "score_public"

    # History/audit/raw relations/reports are preserved; new audit appended.
    assert int(_scalar("SELECT COUNT(*) FROM audit_logs")) > audit_count_before
    assert _scalar(
        "SELECT COUNT(*) FROM audit_logs WHERE action = 'test.legacy_review'"
    ) == 1
    assert _scalar(
        "SELECT COUNT(*) FROM audit_logs WHERE action = 'season.close_registration'"
    ) == 1
    relock_audits = _rows(
        "SELECT payload FROM audit_logs WHERE action = 'season.relock_initial_roster' ORDER BY id DESC"
    )
    assert len(relock_audits) == 1
    payload = json.loads(relock_audits[0]["payload"])
    assert late in payload["registered_player_ids"]
    assert original[0] not in payload["registered_player_ids"]
    assert late in payload["candidate_player_ids"]
    assert original[0] not in payload["candidate_player_ids"]
    assert _scalar(
        "SELECT COUNT(*) FROM player_relations WHERE from_player = :pid AND to_steam_id = '99999999999'",
        {"pid": original[5]},
    ) == 1
    assert _scalar(
        "SELECT status FROM player_reports WHERE id = :id", {"id": report_id}
    ) == "resolved_upheld"

    # New snapshot: home/me/ops candidate markers now include the late player.
    home = app_client.get("/api/home").json()
    assert home["willing_captain_count"] == 4
    assert home["signup_count"] == 20
    by_nick = {p["nickname"]: p for p in home["signup_players"]}
    assert by_nick["后报21"]["willing_captain"] is True
    _login_player(app_client, late)
    assert app_client.get("/api/me").json()["in_initial_roster"] is True
    assert app_client.get("/api/home").json()["my"]["in_initial_roster"] is True

    # Lock score + open vote now succeeds with the new 20/4 set.
    _login_ops(app_client)
    assert app_client.post("/api/ops/season/lock-score").status_code == 200
    opened = app_client.post("/api/ops/season/vote/open")
    assert opened.status_code == 200, opened.text
    assert opened.json()["registered_count"] == 20
    assert opened.json()["candidate_count"] == 4
    expected_candidates = sorted([*original[1:4], late])
    assert sorted(opened.json()["candidate_ids"]) == expected_candidates

    # Late player is now a legitimate voter/candidate in the new snapshot.
    _login_player(app_client, late)
    vote = app_client.get("/api/vote").json()
    assert vote["can_vote"] is True
    assert late in {int(c["player_id"]) for c in vote["candidates"]}
    allowed = app_client.put("/api/vote", json={"candidate_ids": [late]})
    assert allowed.status_code == 200, allowed.text

    # Once voting opened, re-lock is forbidden.
    _login_ops(app_client)
    late_relock = app_client.post(
        "/api/ops/season/lock-initial-roster", json={"confirm": True}
    )
    assert late_relock.status_code == 409
    assert late_relock.json()["code"] == "state_conflict"
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "captain_vote"


def test_relock_rejected_when_current_valid_counts_insufficient(
    app_client, fixed_clock, ops_env, db_path
):
    db.init_db()
    sid = _create_season()
    now = fixed_clock.now_ms
    original = _seed_players(20, willing_first=4, created_at=_iso(now - 1000))
    with db.write_connect() as conn:
        season_service.close_registration(conn, now_ms=now)
    _login_ops(app_client)
    report_id = _insert_report(sid, original[0], original[5], "impersonation")
    _resolve_report(app_client, report_id, action="anonymize")
    before = _rows(
        "SELECT status, registration_closed_at, score_lock_at FROM seasons WHERE id = :sid",
        {"sid": sid},
    )
    resp = app_client.post("/api/ops/season/lock-initial-roster", json={"confirm": True})
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "eligibility"
    assert body["need_players"] == 1
    assert body["need_candidates"] == 1
    assert _rows(
        "SELECT status, registration_closed_at, score_lock_at FROM seasons WHERE id = :sid",
        {"sid": sid},
    ) == before
    # After enough valid signups arrive (20 total: 19 originals + 1 late
    # willing), re-lock succeeds.
    late = _signup(app_client, "补足21", steam="12345678912", willing=True)
    fixed_clock.advance(1_000)
    relocked = app_client.post("/api/ops/season/lock-initial-roster", json={"confirm": True})
    assert relocked.status_code == 200, relocked.text
    assert relocked.json()["relocked"] is True
    assert relocked.json()["registered_count"] == 20
    assert relocked.json()["candidate_count"] == 4
    assert _scalar(
        "SELECT COUNT(*) FROM audit_logs WHERE action = 'season.relock_initial_roster'"
    ) == 1
    assert _scalar(
        "SELECT id FROM players WHERE id = :id", {"id": late}
    ) == late


def test_report_exclude_breaches_threshold_without_contract_blocking(
    app_client, fixed_clock, ops_env, db_path
):
    db.init_db()
    sid = _create_season()
    now = fixed_clock.now_ms
    original = _seed_players(20, willing_first=4, created_at=_iso(now - 1000))
    with db.write_connect() as conn:
        season_service.close_registration(conn, now_ms=now)
    _login_ops(app_client)
    report_id = _insert_report(sid, original[0], original[5], "other")
    resolved = _resolve_report(app_client, report_id, action="exclude")
    assert resolved["action"] == "exclude"
    assert _scalar(
        "SELECT COUNT(*) FROM season_exclusions WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": original[0]},
    ) == 1
    state = app_client.get("/api/ops/state").json()
    assert state["candidate_count"] == 3
    assert state["thresholds"]["met"] is False
    assert state["thresholds"]["need_candidates"] == 1
    # Current eligible candidates are 3 too; re-lock cannot proceed until a
    # replacement willing signup arrives.
    assert app_client.post("/api/ops/season/lock-initial-roster", json={"confirm": True}).status_code == 409
    late = _signup(app_client, "补候选", steam="12345678913", willing=True)
    fixed_clock.advance(1_000)
    relocked = app_client.post("/api/ops/season/lock-initial-roster", json={"confirm": True})
    assert relocked.status_code == 200, relocked.text
    assert relocked.json()["candidate_count"] == 4
    state2 = app_client.get("/api/ops/state").json()
    assert late in {p["player_id"] for p in state2["players"] if p["candidate"]}
