"""P1 ops API tests: ops login/logout/rate limit, season controls, review
resolution, player delete/anonymize/reset-password, seed-titles and audit.

All data is synthetic; every test uses the isolated temp SQLite DB from
``tests/conftest.py`` and the frozen clock.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text

from app import clock, db, session
from app.services import ops as ops_service
from app.services import players, scoring

OPS_PASSWORD = "ops-test-password-1234567890"
WRONG_CREDENTIAL = "wrong-password-000000000"
PLAYER_PASSWORD = "pw-123456"
FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z (matches conftest)
DAY_MS = 24 * 60 * 60 * 1000
LOCK_FUTURE = "2026-01-10T00:00:00.000000+00:00"
PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def ops_env(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("OPS_PASSWORD", OPS_PASSWORD)
    return OPS_PASSWORD


def _iso(ms: int) -> str:
    return ops_service.iso_from_ms(ms)


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _seed_season(
    *,
    status: str = "signup",
    name: str = "S1",
    periods_total: int = 4,
    registration_closed_at: str | None = None,
    score_lock_at: str | None = None,
    ended_at: str | None = None,
    ended_reason: str | None = None,
    league_url: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons "
                    "  (name, status, periods_total, registration_closed_at, "
                    "   score_lock_at, ended_at, ended_reason, league_url, created_at) "
                    "VALUES (:name, :status, :periods_total, :closed_at, :lock_at, "
                    "        :ended_at, :ended_reason, :league_url, :created_at) "
                    "RETURNING id"
                ),
                {
                    "name": name,
                    "status": status,
                    "periods_total": periods_total,
                    "closed_at": registration_closed_at,
                    "lock_at": score_lock_at,
                    "ended_at": ended_at,
                    "ended_reason": ended_reason,
                    "league_url": league_url,
                    "created_at": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def _seed_player(
    nickname: str,
    *,
    mmr: int = 5000,
    willing_captain: int = 0,
    status: str = "registered",
    positions: str = "1,3",
    intro: str = "",
    steam: str = "98765000001",
    wechat: str | None = None,
    password_hash: str | None = "scrypt$aa$bb",
    signup_ip_hash: str | None = None,
    anonymized_at: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO players "
                    "  (nickname, password_hash, mmr, steam_friend_code, wechat_nick, "
                    "   positions, intro, willing_captain, needs_review, signup_ip_hash, "
                    "   status, anonymized_at, created_at, updated_at) "
                    "VALUES (:nickname, :password_hash, :mmr, :steam, :wechat, "
                    "        :positions, :intro, :willing, 0, :signup_ip, "
                    "        :status, :anonymized_at, :now, :now) "
                    "RETURNING id"
                ),
                {
                    "nickname": nickname,
                    "password_hash": password_hash,
                    "mmr": mmr,
                    "steam": steam,
                    "wechat": wechat,
                    "positions": positions,
                    "intro": intro,
                    "willing": willing_captain,
                    "signup_ip": signup_ip_hash,
                    "status": status,
                    "anonymized_at": anonymized_at,
                    "now": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )


def _seed_players(
    count: int,
    *,
    prefix: str = "选手",
    willing_first: int = 0,
    mmr_start: int = 4000,
    mmr_step: int = 100,
    steam_start: int = 98765000000,
) -> list[int]:
    ids: list[int] = []
    for idx in range(count):
        ids.append(
            _seed_player(
                f"{prefix}{idx + 1:02d}",
                mmr=mmr_start + idx * mmr_step,
                willing_captain=1 if idx < willing_first else 0,
                intro=f"介绍{idx + 1}",
                steam=str(steam_start + idx),
            )
        )
    return ids


def _login_ops(client, *, headers: dict[str, str] | None = None):
    resp = client.post(
        "/api/ops/login", json={"password": OPS_PASSWORD}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    return resp


def _ops_token(response) -> str:
    token = response.cookies.get(session.OPS_SESSION_COOKIE)
    assert token, response.headers.get("set-cookie")
    return token


def _auth_cookie(token: str) -> dict[str, str]:
    return {"cookie": f"{session.OPS_SESSION_COOKIE}={token}"}


def _insert_dispute(
    season_id: int,
    target_id: int,
    submitter_id: int,
    *,
    status: str = "pending_confirm",
    extracted: dict[str, Any] | None = None,
    confidence: float | None = None,
    note: str | None = None,
    image: bytes = PNG_MAGIC + b"DISPUTE",
    image_mime: str = "image/png",
    appeal_note: str | None = None,
    appeal_image: bytes | None = None,
    appeal_image_mime: str | None = None,
    resolved_at: str | None = None,
    resolution_reason: str | None = None,
) -> int:
    extracted_json = (
        json.dumps(extracted, ensure_ascii=False) if extracted is not None else None
    )
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO score_disputes "
                    "  (season_id, target_player_id, submitted_by, image_mime, image_bytes, "
                    "   note, status, extracted, confidence, appeal_note, "
                    "   appeal_image_mime, appeal_image_bytes, appealed_at, created_at, "
                    "   resolved_by, resolved_at, resolution_reason) "
                    "VALUES (:season_id, :target, :submitter, :image_mime, :image_bytes, "
                    "        :note, :status, :extracted, :confidence, :appeal_note, "
                    "        :appeal_mime, :appeal_image, :appealed_at, :created_at, "
                    "        :resolved_by, :resolved_at, :resolution_reason) "
                    "RETURNING id"
                ),
                {
                    "season_id": season_id,
                    "target": target_id,
                    "submitter": submitter_id,
                    "image_mime": image_mime,
                    "image_bytes": image,
                    "note": note,
                    "status": status,
                    "extracted": extracted_json,
                    "confidence": confidence,
                    "appeal_note": appeal_note,
                    "appeal_mime": appeal_image_mime,
                    "appeal_image": appeal_image,
                    "appealed_at": _iso(FIXED_NOW_MS) if appeal_note else None,
                    "created_at": _iso(FIXED_NOW_MS),
                    "resolved_by": "ops" if resolved_at else None,
                    "resolved_at": resolved_at,
                    "resolution_reason": resolution_reason,
                },
            ).scalar_one()
        )


def _insert_report(
    season_id: int,
    target_id: int,
    submitter_id: int,
    *,
    kind: str = "smurf",
    note: str = "举报说明",
    status: str = "pending_manual",
    image: bytes | None = PNG_MAGIC + b"REPORT",
    statement_note: str | None = None,
    statement_image: bytes | None = None,
    statement_image_mime: str | None = None,
    resolution_action: str | None = None,
    resolution_reason: str | None = None,
    resolved_at: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO player_reports "
                    "  (season_id, target_player_id, submitted_by, kind, note, "
                    "   image_mime, image_bytes, status, statement_note, "
                    "   statement_image_mime, statement_image_bytes, stated_at, "
                    "   resolution_action, resolution_reason, created_at, "
                    "   resolved_by, resolved_at) "
                    "VALUES (:season_id, :target, :submitter, :kind, :note, "
                    "        :image_mime, :image_bytes, :status, :statement_note, "
                    "        :statement_mime, :statement_image, :stated_at, "
                    "        :resolution_action, :resolution_reason, :created_at, "
                    "        :resolved_by, :resolved_at) "
                    "RETURNING id"
                ),
                {
                    "season_id": season_id,
                    "target": target_id,
                    "submitter": submitter_id,
                    "kind": kind,
                    "note": note,
                    "image_mime": "image/png" if image is not None else None,
                    "image_bytes": image,
                    "status": status,
                    "statement_note": statement_note,
                    "statement_mime": statement_image_mime,
                    "statement_image": statement_image,
                    "stated_at": _iso(FIXED_NOW_MS) if statement_note else None,
                    "resolution_action": resolution_action,
                    "resolution_reason": resolution_reason,
                    "created_at": _iso(FIXED_NOW_MS),
                    "resolved_by": "ops" if resolved_at else None,
                    "resolved_at": resolved_at,
                },
            ).scalar_one()
        )


def _audit_rows(action: str) -> list[dict[str, Any]]:
    return _rows(
        "SELECT * FROM audit_logs WHERE action = :action ORDER BY id", {"action": action}
    )


def _audit_payload(row: dict[str, Any]) -> dict[str, Any]:
    return json.loads(row["payload"]) if row.get("payload") else {}


# ---------------------------------------------------------------------------
# Ops login / logout / rate limit / auth
# ---------------------------------------------------------------------------


def test_ops_login_config_wrong_right_cookie_and_logout(
    app_client, db_path, fixed_clock, monkeypatch
):
    db.init_db()

    # Missing or too-short OPS_PASSWORD -> 503 configuration error.
    resp = app_client.post("/api/ops/login", json={"password": "whatever-12345678"})
    assert resp.status_code == 503
    assert resp.json()["code"] == "ops_not_configured"
    monkeypatch.setenv("OPS_PASSWORD", "short-pw")
    resp = app_client.post("/api/ops/login", json={"password": "short-pw"})
    assert resp.status_code == 503
    assert resp.json()["code"] == "ops_not_configured"
    assert _scalar("SELECT COUNT(*) FROM ops_sessions") == 0

    monkeypatch.setenv("OPS_PASSWORD", OPS_PASSWORD)
    # Missing / empty password -> 400 validation error.
    assert app_client.post("/api/ops/login", json={}).status_code == 400
    assert app_client.post("/api/ops/login", json={"password": ""}).status_code == 400
    assert app_client.post("/api/ops/login", json=["x"]).status_code == 400

    # Wrong password -> 401 and counted.
    resp = app_client.post(
        "/api/ops/login",
        json={"password": WRONG_CREDENTIAL},
        headers={"x-forwarded-for": "203.0.113.10"},
    )
    assert resp.status_code == 401
    assert resp.json()["code"] == "unauthorized"
    assert _scalar("SELECT COUNT(*) FROM ops_sessions") == 0
    assert (
        _scalar(
            "SELECT COUNT(*) FROM ops_login_attempts WHERE ip_hash = :h",
            {"h": players.hash_ip("203.0.113.10")},
        )
        == 1
    )

    # Correct password -> 200, cookie flags, 12h session, failure rows cleared.
    resp = app_client.post(
        "/api/ops/login",
        json={"password": OPS_PASSWORD},
        headers={"x-forwarded-for": "203.0.113.10"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["ok"] is True
    assert resp.json()["expires_in"] == session.OPS_SESSION_TTL_SECONDS
    set_cookie = resp.headers.get("set-cookie", "")
    lowered = set_cookie.lower()
    assert "ops_session=" in set_cookie
    assert "httponly" in lowered
    assert "samesite=lax" in lowered
    assert "path=/api/ops" in lowered
    assert f"max-age={session.OPS_SESSION_TTL_SECONDS}" in lowered
    token = _ops_token(resp)
    assert len(token) == 43
    sessions = _rows("SELECT * FROM ops_sessions")
    assert len(sessions) == 1
    assert sessions[0]["token_hash"] == session.digest(token)
    assert sessions[0]["expires_at"] == (
        fixed_clock.now_ms // 1000 + session.OPS_SESSION_TTL_SECONDS
    )
    assert (
        _scalar(
            "SELECT COUNT(*) FROM ops_login_attempts WHERE ip_hash = :h",
            {"h": players.hash_ip("203.0.113.10")},
        )
        == 0
    )
    assert len(_audit_rows("ops.login")) == 1

    # Session cookie authorises ops routes.
    state_resp = app_client.get("/api/ops/state")
    assert state_resp.status_code == 200, state_resp.text
    assert state_resp.json()["status"] is None

    # Logout deletes the current session row, clears cookie, and old token fails.
    logout = app_client.post("/api/ops/logout")
    assert logout.status_code == 200, logout.text
    assert logout.json() == {"ok": True}
    delete_cookie = logout.headers.get("set-cookie", "").lower()
    assert "ops_session=" in delete_cookie
    assert "path=/api/ops" in delete_cookie
    assert _scalar("SELECT COUNT(*) FROM ops_sessions") == 0
    stale = app_client.get("/api/ops/state", headers=_auth_cookie(token))
    assert stale.status_code == 403
    assert stale.json()["code"] == "forbidden"
    assert len(_audit_rows("ops.logout")) == 1
    # Logout without a session -> 401.
    assert app_client.post("/api/ops/logout").status_code == 401


def test_ops_login_rate_limit_per_ip_and_correct_password_bypass(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    blocked_ip = {"x-forwarded-for": "203.0.113.50"}
    other_ip = {"x-forwarded-for": "203.0.113.51"}

    for idx in range(5):
        resp = app_client.post(
            "/api/ops/login", json={"password": WRONG_CREDENTIAL}, headers=blocked_ip
        )
        assert resp.status_code == 401, (idx, resp.text)
    assert (
        _scalar(
            "SELECT COUNT(*) FROM ops_login_attempts WHERE ip_hash = :h",
            {"h": players.hash_ip("203.0.113.50")},
        )
        == 5
    )
    # 6th wrong attempt from the same IP -> 429 (no extra failure row).
    resp = app_client.post(
        "/api/ops/login", json={"password": WRONG_CREDENTIAL}, headers=blocked_ip
    )
    assert resp.status_code == 429
    assert resp.json()["code"] == "rate_limited"
    assert (
        _scalar(
            "SELECT COUNT(*) FROM ops_login_attempts WHERE ip_hash = :h",
            {"h": players.hash_ip("203.0.113.50")},
        )
        == 5
    )
    # Other IPs are unaffected.
    resp = app_client.post(
        "/api/ops/login", json={"password": WRONG_CREDENTIAL}, headers=other_ip
    )
    assert resp.status_code == 401

    # Correct password is compared BEFORE the rate-limit check: still allowed.
    resp = app_client.post(
        "/api/ops/login", json={"password": OPS_PASSWORD}, headers=blocked_ip
    )
    assert resp.status_code == 200, resp.text
    assert (
        _scalar(
            "SELECT COUNT(*) FROM ops_login_attempts WHERE ip_hash = :h",
            {"h": players.hash_ip("203.0.113.50")},
        )
        == 0
    )
    # After the reset, a wrong attempt is a plain 401 again (not 429).
    resp = app_client.post(
        "/api/ops/login", json={"password": WRONG_CREDENTIAL}, headers=blocked_ip
    )
    assert resp.status_code == 401


def test_ops_logout_all_clears_every_session(app_client, db_path, fixed_clock, ops_env):
    db.init_db()
    first = _login_ops(app_client)
    token_a = _ops_token(first)
    with db.write_connect() as conn:
        token_b = session.issue_ops_session(conn)
    assert _scalar("SELECT COUNT(*) FROM ops_sessions") == 2

    resp = app_client.post("/api/ops/logout-all")
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "cleared_count": 2}
    assert _scalar("SELECT COUNT(*) FROM ops_sessions") == 0
    assert "path=/api/ops" in resp.headers.get("set-cookie", "").lower()
    asserts = _audit_rows("ops.logout_all")
    assert len(asserts) == 1
    assert _audit_payload(asserts[0])["cleared_count"] == 2

    # Both tokens are now invalid.
    for token in (token_a, token_b):
        stale = app_client.get("/api/ops/state", headers=_auth_cookie(token))
        assert stale.status_code == 403
    assert app_client.post("/api/ops/logout-all").status_code == 401


def test_non_ops_access_and_same_origin_guard(app_client, db_path, fixed_clock):
    db.init_db()
    # No cookie -> 401 on every ops endpoint shape.
    for method, path in (
        ("get", "/api/ops/state"),
        ("get", "/api/ops/audit"),
        ("get", "/api/ops/score-disputes"),
        ("get", "/api/ops/player-reports"),
        ("post", "/api/ops/season/init"),
        ("post", "/api/ops/seed-titles"),
        ("post", "/api/ops/logout-all"),
    ):
        resp = getattr(app_client, method)(path)
        assert resp.status_code == 401, (path, resp.status_code, resp.text)
        assert resp.json()["code"] == "unauthorized"

    # Invalid session cookie -> 403.
    bad = {"cookie": f"{session.OPS_SESSION_COOKIE}=not-a-real-token"}
    assert app_client.get("/api/ops/state", headers=bad).status_code == 403
    assert app_client.post("/api/ops/season/init", headers=bad).status_code == 403

    # A player session cookie does not authorise ops.
    pid = _seed_player("普通玩家")
    _seed_season(status="signup")
    with db.write_connect() as conn:
        player_token = session.issue_player_session(conn, pid)
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, player_token, path="/")
    assert app_client.get("/api/ops/state").status_code == 401
    app_client.cookies.clear()


def test_ops_same_origin_guard_rejects_cross_site_writes(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    _seed_season(status="signup")
    _login_ops(app_client)

    resp = app_client.post(
        "/api/ops/season/end",
        json={"reason": "x"},
        headers={"origin": "https://evil.invalid"},
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "forbidden"
    resp = app_client.post(
        "/api/ops/season/end",
        json={"reason": "x"},
        headers={"sec-fetch-site": "cross-site"},
    )
    assert resp.status_code == 403
    assert _scalar("SELECT status FROM seasons ORDER BY id DESC LIMIT 1") == "signup"


# ---------------------------------------------------------------------------
# Season init / league URL / state / audit
# ---------------------------------------------------------------------------


def test_season_init_and_league_url_validation(app_client, db_path, fixed_clock, ops_env):
    db.init_db()
    _login_ops(app_client)

    # No season yet.
    resp = app_client.post(
        "/api/ops/season/league-url",
        json={"league_url": "https://example.invalid/league"},
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"

    # Invalid init payloads.
    for payload in (
        {"name": "", "periods_total": 4},
        {"name": "S1", "periods_total": 0},
        {"name": "S1", "periods_total": 4.5},
        {"name": "S1", "periods_total": "4"},
        {"name": "S1", "periods_total": 4, "league_url": "ftp://example.invalid/x"},
        {"name": "S1", "periods_total": 4, "league_url": "javascript:alert(1)"},
        {"name": "S1", "periods_total": 4, "league_url": "https://example.invalid/" + "a" * 500},
    ):
        resp = app_client.post("/api/ops/season/init", json=payload)
        assert resp.status_code == 400, (payload, resp.status_code, resp.text)
        assert resp.json()["code"] == "validation_error"
    assert _scalar("SELECT COUNT(*) FROM seasons") == 0

    # Valid init.
    resp = app_client.post(
        "/api/ops/season/init",
        json={
            "name": "S1",
            "periods_total": 4,
            "league_url": "https://example.invalid/league",
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["status"] == "signup"
    season_id = body["season_id"]
    assert body["season"]["name"] == "S1"
    assert body["season"]["status"] == "signup"
    assert body["season"]["periods_total"] == 4
    assert body["season"]["league_url"] == "https://example.invalid/league"
    assert body["season"]["created_at"] == _iso(fixed_clock.now_ms)
    audits = _audit_rows("season.init")
    assert len(audits) == 1
    assert _audit_payload(audits[0])["season_id"] == season_id

    # Duplicate init -> 409.
    resp = app_client.post("/api/ops/season/init", json={"name": "S2", "periods_total": 2})
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"

    # Invalid league URL updates.
    for bad in (
        None,
        "",
        "ftp://example.invalid/league",
        "javascript:alert(1)",
        "https://example.invalid/" + "a" * 500,
        "not-a-url",
    ):
        resp = app_client.post("/api/ops/season/league-url", json={"league_url": bad})
        assert resp.status_code == 400, (bad, resp.status_code, resp.text)
    assert (
        _scalar("SELECT league_url FROM seasons WHERE id = :id", {"id": season_id})
        == "https://example.invalid/league"
    )

    # Valid league URL update in any stage (audited with old/new).
    resp = app_client.post(
        "/api/ops/season/league-url",
        json={"league_url": "https://example.invalid/s1/league"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["league_url"] == "https://example.invalid/s1/league"
    assert body["old_league_url"] == "https://example.invalid/league"
    assert (
        _scalar("SELECT league_url FROM seasons WHERE id = :id", {"id": season_id})
        == "https://example.invalid/s1/league"
    )
    audits = _audit_rows("season.league_url")
    assert len(audits) == 1
    assert _audit_payload(audits[0])["new_league_url"] == "https://example.invalid/s1/league"


def test_ops_state_summary_todos_period_and_audit(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    season_id = _seed_season(status="signup")
    ids = _seed_players(20, willing_first=4)
    with db.write_connect() as conn:
        period_id = int(
            conn.execute(
                text(
                    "INSERT INTO periods (season_id, period_no, status, departed_at) "
                    "VALUES (:sid, 1, 'idle', :now) RETURNING id"
                ),
                {"sid": season_id, "now": _iso(fixed_clock.now_ms)},
            ).scalar_one()
        )
        conn.execute(
            text(
                "INSERT INTO boardings (period_id, player_id, status, seq, updated_at) "
                "VALUES (:pid, :player, 'on', 1, :now)"
            ),
            {"pid": period_id, "player": ids[0], "now": _iso(fixed_clock.now_ms)},
        )
        conn.execute(
            text(
                "INSERT INTO period_captain_presence (period_id, player_id, present, updated_at) "
                "VALUES (:pid, :player, 1, :now), (:pid, :player2, 1, :now)"
            ),
            {
                "pid": period_id,
                "player": ids[0],
                "player2": ids[1],
                "now": _iso(fixed_clock.now_ms),
            },
        )

    _login_ops(app_client)
    resp = app_client.get("/api/ops/state")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "signup"
    assert body["season"]["id"] == season_id
    assert body["registered_count"] == 20
    assert body["signup_count"] == 20
    assert body["candidate_count"] == 4
    assert body["thresholds"]["met"] is True
    assert body["thresholds"]["need_players"] == 0
    assert body["thresholds"]["need_candidates"] == 0
    assert body["counts"]["title_defs"] == 22
    assert body["counts"]["registered_players"] == 20
    period = body["current_period"]
    assert period["period_no"] == 1
    assert period["status"] == "idle"
    assert period["boarding_count"] == 1
    assert period["roster_count"] == 0
    assert period["captains_present"] == 2
    assert period["captains"] == []
    todos = body["todos"]
    assert todos[0]["key"] == "close_registration"
    assert todos[0]["blocked"] is False
    assert any(row["action"] == "ops.login" for row in body["recent_audit"])

    # Audit endpoint returns newest-first rows with decoded payloads and limit.
    for idx in range(3):
        with db.write_connect() as conn:
            conn.execute(
                text(
                    "INSERT INTO audit_logs (actor_type, action, payload, created_at) "
                    "VALUES ('ops', :action, :payload, :now)"
                ),
                {
                    "action": f"test.action{idx}",
                    "payload": json.dumps({"idx": idx}),
                    "now": _iso(fixed_clock.now_ms + idx),
                },
            )
    resp = app_client.get("/api/ops/audit?limit=2")
    assert resp.status_code == 200, resp.text
    items = resp.json()["items"]
    assert len(items) == 2
    assert [i["action"] for i in items] == ["test.action2", "test.action1"]
    assert items[0]["payload"] == {"idx": 2}
    assert app_client.get("/api/ops/audit?limit=0").status_code == 400
    assert app_client.get("/api/ops/audit?limit=-5").status_code == 400
    assert app_client.get("/api/ops/audit?limit=abc").status_code == 400
    assert app_client.get("/api/ops/audit?limit=9999").status_code == 200


# ---------------------------------------------------------------------------
# Season controls
# ---------------------------------------------------------------------------


def test_close_registration_thresholds_reopen_lock_score_correct_and_end(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    now_ms = fixed_clock.now_ms
    _login_ops(app_client)
    init = app_client.post("/api/ops/season/init", json={"name": "S1", "periods_total": 4})
    assert init.status_code == 200, init.text
    season_id = init.json()["season_id"]

    # 19 registrants with 3 willing candidates -> both thresholds short by 1.
    ids = _seed_players(19, willing_first=3)
    resp = app_client.post("/api/ops/season/close-registration")
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "eligibility"
    assert body["need_players"] == 1
    assert body["need_candidates"] == 1
    assert _scalar("SELECT status FROM seasons WHERE id = :id", {"id": season_id}) == "signup"
    assert _scalar("SELECT registration_closed_at FROM seasons WHERE id = :id", {"id": season_id}) is None

    # Add one willing candidate (20 total, 4 candidates) -> closes successfully.
    _seed_player("第四候选", mmr=4900, willing_captain=1, steam="98765000099")
    resp = app_client.post("/api/ops/season/close-registration")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["status"] == "score_public"
    assert body["registered_count"] == 20
    assert body["candidate_count"] == 4
    season = _rows("SELECT * FROM seasons WHERE id = :id", {"id": season_id})[0]
    assert season["status"] == "score_public"
    assert season["registration_closed_at"] == _iso(now_ms)
    expected_lock = _iso(now_ms + 24 * 60 * 60 * 1000)
    assert season["score_lock_at"] == expected_lock
    assert len(_audit_rows("season.close_registration")) == 1

    # Repeat close -> 409.
    assert app_client.post("/api/ops/season/close-registration").status_code == 409

    # score-correct during score_public.
    target = ids[0]
    resp = app_client.post(
        "/api/ops/season/score-correct",
        json={
            "player_id": target,
            "mmr": 4700,
            "reason": "截图核对",
            "evidence": {"source": "test"},
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["old_mmr"] == 4000
    assert body["new_mmr"] == 4700
    assert body["sp"] == scoring.sp(4700) == 47
    assert _scalar("SELECT mmr FROM players WHERE id = :id", {"id": target}) == 4700
    assert len(_audit_rows("season.score_correct")) == 1
    # Validation errors.
    assert (
        app_client.post(
            "/api/ops/season/score-correct",
            json={"player_id": target, "mmr": 0, "reason": "x"},
        ).status_code
        == 400
    )
    assert (
        app_client.post(
            "/api/ops/season/score-correct",
            json={"player_id": 999999, "mmr": 4700, "reason": "x"},
        ).status_code
        == 404
    )

    # extend-score-lock only accepts positive integer minutes.
    for bad in (0, -5, 1.5, "30", True, 20000, None):
        resp = app_client.post(
            "/api/ops/season/extend-score-lock",
            json={"minutes": bad, "reason": "测试"},
        )
        assert resp.status_code == 400, (bad, resp.status_code, resp.text)
    resp = app_client.post(
        "/api/ops/season/extend-score-lock",
        json={"minutes": 30, "reason": "处理举报"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["old_score_lock_at"] == expected_lock
    expected_extended = _iso(now_ms + 24 * 60 * 60 * 1000 + 30 * 60 * 1000)
    assert body["score_lock_at"] == expected_extended
    assert (
        _scalar("SELECT score_lock_at FROM seasons WHERE id = :id", {"id": season_id})
        == expected_extended
    )
    ext_audits = _audit_rows("season.extend_score_lock")
    assert len(ext_audits) == 1
    assert _audit_payload(ext_audits[0])["minutes"] == 30
    assert _audit_payload(ext_audits[0])["reason"] == "处理举报"

    # reopen-registration before voting -> back to signup and timestamps cleared.
    resp = app_client.post("/api/ops/season/reopen-registration")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "signup"
    season = _rows("SELECT * FROM seasons WHERE id = :id", {"id": season_id})[0]
    assert season["status"] == "signup"
    assert season["registration_closed_at"] is None
    assert season["score_lock_at"] is None
    assert len(_audit_rows("season.reopen_registration")) == 1
    assert app_client.post("/api/ops/season/reopen-registration").status_code == 409

    # Close again, then manually lock the score.
    assert app_client.post("/api/ops/season/close-registration").status_code == 200
    resp = app_client.post("/api/ops/season/lock-score")
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "score_locked"
    assert resp.json()["trigger"] == "manual"
    assert _scalar("SELECT status FROM seasons WHERE id = :id", {"id": season_id}) == "score_locked"
    assert app_client.post("/api/ops/season/lock-score").status_code == 409
    # Corrections and extensions are rejected once locked.
    assert (
        app_client.post(
            "/api/ops/season/score-correct",
            json={"player_id": target, "mmr": 4800, "reason": "太晚"},
        ).status_code
        == 409
    )
    assert (
        app_client.post(
            "/api/ops/season/extend-score-lock",
            json={"minutes": 10, "reason": "太晚"},
        ).status_code
        == 409
    )

    # Early termination via ops (idempotent).
    resp = app_client.post("/api/ops/season/end", json={"reason": "人数不足"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "ended_early"
    assert resp.json()["already_ended"] is False
    assert _scalar("SELECT status FROM seasons WHERE id = :id", {"id": season_id}) == "ended_early"
    resp2 = app_client.post("/api/ops/season/end", json={"reason": "再次点击"})
    assert resp2.status_code == 200
    assert resp2.json()["already_ended"] is True
    assert len(_audit_rows("season.end")) == 1


def test_extend_score_lock_lazy_lock_expiry_persists_and_blocks(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    now_ms = fixed_clock.now_ms
    season_id = _seed_season(
        status="score_public",
        registration_closed_at=_iso(now_ms - 1000),
        score_lock_at=_iso(now_ms + 1000),
    )
    _login_ops(app_client)

    resp = app_client.post(
        "/api/ops/season/extend-score-lock",
        json={"minutes": 1, "reason": "顺延"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["score_lock_at"] == _iso(now_ms + 1000 + 60_000)

    # Advance past the (extended) deadline: lazy lock is persisted and blocks.
    fixed_clock.set(now_ms + 61_000)
    resp = app_client.post(
        "/api/ops/season/extend-score-lock",
        json={"minutes": 5, "reason": "过期再延"},
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"
    assert _scalar("SELECT status FROM seasons WHERE id = :id", {"id": season_id}) == "score_locked"
    auto_audits = [
        row
        for row in _audit_rows("season.lock_score")
        if _audit_payload(row).get("trigger") == "auto"
    ]
    assert len(auto_audits) == 1


def test_vote_open_close_and_candidate_exclude_via_ops(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    _login_ops(app_client)
    init = app_client.post("/api/ops/season/init", json={"name": "S1", "periods_total": 4})
    assert init.status_code == 200
    season_id = init.json()["season_id"]
    ids = _seed_players(20, willing_first=5)  # ids[0..4] candidates

    # Exclude one candidate: remaining 4 (ok).
    resp = app_client.post(
        f"/api/ops/season/candidates/{ids[4]}/exclude", json={"reason": "退选"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["excluded"] is True
    assert resp.json()["candidate_count"] == 4
    assert _scalar("SELECT COUNT(*) FROM season_exclusions WHERE season_id = :sid", {"sid": season_id}) == 1
    assert len(_audit_rows("season.exclude_candidate")) == 1

    # Excluding another would leave 3 candidates -> 409 with shortfall.
    resp = app_client.post(
        f"/api/ops/season/candidates/{ids[3]}/exclude", json={"reason": "再退一个"}
    )
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "eligibility"
    assert body["need_candidates"] == 1
    assert body["need_players"] == 0
    assert _scalar("SELECT COUNT(*) FROM season_exclusions WHERE season_id = :sid", {"sid": season_id}) == 1

    # Add a replacement candidate; close registration.
    replacement = _seed_player("候补候选", mmr=5200, willing_captain=1, steam="98765000100")
    assert app_client.post("/api/ops/season/close-registration").status_code == 200
    # vote/open before score lock -> 409.
    resp = app_client.post("/api/ops/season/vote/open")
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"

    assert app_client.post("/api/ops/season/lock-score").status_code == 200
    resp = app_client.post("/api/ops/season/vote/open")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "captain_vote"
    assert body["round_no"] == 1
    assert body["candidate_count"] == 5
    assert set(body["candidate_ids"]) == {ids[0], ids[1], ids[2], ids[3], replacement}
    assert len(_audit_rows("vote.open")) == 1
    # Repeating open is idempotent.
    repeat = app_client.post("/api/ops/season/vote/open")
    assert repeat.status_code == 200
    assert repeat.json()["already_open"] is True
    assert len(_audit_rows("vote.open")) == 1

    # Excluding a candidate after voting opened -> 409.
    resp = app_client.post(
        f"/api/ops/season/candidates/{ids[0]}/exclude", json={"reason": "太晚"}
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"

    # Close voting with 5 candidates and zero votes -> boundary tie via lot.
    resp = app_client.post("/api/ops/season/vote/close")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["already_closed"] is False
    assert body["boundary"] is not None
    assert len(body["ranking"]) == 5
    assert len(body["captains"]) == 4
    assert sum(1 for r in body["ranking"] if r["elected"]) == 4
    assert body["ranking"][4]["substitute"] is True
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": season_id}) == "captains_set"
    assert _scalar("SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND status = 'active'", {"sid": season_id}) == 4
    assert len(_audit_rows("vote.close")) == 1
    # Repeated close returns the stored result.
    repeat = app_client.post("/api/ops/season/vote/close")
    assert repeat.status_code == 200
    assert repeat.json()["already_closed"] is True
    assert _scalar("SELECT COUNT(*) FROM season_captains WHERE season_id = :sid", {"sid": season_id}) == 4


# ---------------------------------------------------------------------------
# seed-titles
# ---------------------------------------------------------------------------


def test_seed_titles_idempotent_upsert_and_gating(app_client, db_path, fixed_clock, ops_env):
    db.init_db()
    assert _scalar("SELECT COUNT(*) FROM title_defs") == 22
    _login_ops(app_client)

    # Remove all rows and re-seed -> 22 inserted.
    with db.write_connect() as conn:
        conn.execute(text("DELETE FROM title_defs"))
    resp = app_client.post("/api/ops/seed-titles")
    assert resp.status_code == 200, resp.text
    assert resp.json()["total"] == 22
    assert resp.json()["inserted"] == 22
    assert resp.json()["updated"] == 0
    assert _scalar("SELECT COUNT(*) FROM title_defs") == 22
    assert _scalar("SELECT points FROM title_defs WHERE code = 'linzhentaotao'") == -7
    assert _scalar("SELECT points FROM title_defs WHERE code = 'shouren'") == 7
    assert _scalar("SELECT points FROM title_defs WHERE code = 'fenyoushenme'") == 7
    assert _scalar("SELECT scope FROM title_defs WHERE code = 'nuofu'") == "captain"

    # Corrupt a value; re-seed updates it in place (idempotent).
    with db.write_connect() as conn:
        conn.execute(text("UPDATE title_defs SET points = 999 WHERE code = 'daozhen'"))
    resp = app_client.post("/api/ops/seed-titles")
    assert resp.status_code == 200, resp.text
    assert resp.json()["inserted"] == 0
    assert resp.json()["updated"] == 22
    assert _scalar("SELECT points FROM title_defs WHERE code = 'daozhen'") == 1
    assert len(_audit_rows("ops.seed_titles")) == 2

    # Blocked once a period exists or the season has started.
    season_id = _seed_season(status="signup")
    with db.write_connect() as conn:
        conn.execute(
            text("INSERT INTO periods (season_id, period_no) VALUES (:sid, 1)"),
            {"sid": season_id},
        )
    resp = app_client.post("/api/ops/seed-titles")
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"
    with db.write_connect() as conn:
        conn.execute(text("DELETE FROM periods"))
        conn.execute(
            text("UPDATE seasons SET status = 'ongoing' WHERE id = :sid"), {"sid": season_id}
        )
    resp = app_client.post("/api/ops/seed-titles")
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"


# ---------------------------------------------------------------------------
# Player password reset
# ---------------------------------------------------------------------------


def test_reset_password_revokes_sessions_and_updates_hash(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    _seed_season(status="signup")
    old_password = "oldpass1"
    new_password = "newpass2"
    pid = _seed_player(
        "改密玩家",
        mmr=5000,
        password_hash=players.hash_password(old_password),
    )
    with db.write_connect() as conn:
        player_token = session.issue_player_session(conn, pid)
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, player_token, path="/")
    assert app_client.get("/api/me").status_code == 200

    _login_ops(app_client)
    resp = app_client.post(
        f"/api/ops/players/{pid}/reset-password", json={"new_password": new_password}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "player_id": pid, "sessions_revoked": 1}
    stored_hash = _scalar("SELECT password_hash FROM players WHERE id = :id", {"id": pid})
    assert players.verify_password(new_password, stored_hash) is True
    assert players.verify_password(old_password, stored_hash) is False
    assert _scalar("SELECT COUNT(*) FROM player_sessions WHERE player_id = :id", {"id": pid}) == 0
    audits = _audit_rows("ops.player_reset_password")
    assert len(audits) == 1
    payload_text = audits[0]["payload"] or ""
    assert "newpass2" not in payload_text
    assert "scrypt" not in payload_text
    assert _audit_payload(audits[0])["sessions_revoked"] == 1

    # Old session cookie no longer works; old password rejected; new works.
    assert app_client.get("/api/me", headers={"cookie": f"{session.PLAYER_SESSION_COOKIE}={player_token}"}).status_code == 401
    app_client.cookies.clear()
    resp = app_client.post(
        "/api/login", json={"nickname": "改密玩家", "password": old_password}
    )
    assert resp.status_code == 401
    resp = app_client.post(
        "/api/login", json={"nickname": "改密玩家", "password": new_password}
    )
    assert resp.status_code == 200, resp.text

    # Ops session cookie is scoped to /api/ops; re-login ops for validation tests.
    _login_ops(app_client)
    for bad in ("123", "x" * 33, None):
        resp = app_client.post(
            f"/api/ops/players/{pid}/reset-password", json={"new_password": bad}
        )
        assert resp.status_code == 400, (bad, resp.status_code, resp.text)
    resp = app_client.post(
        "/api/ops/players/999999/reset-password", json={"new_password": new_password}
    )
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Player delete / anonymize
# ---------------------------------------------------------------------------


def test_delete_and_anonymize_thresholds_and_effects(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    season_id = _seed_season(status="signup")
    ids = _seed_players(20, willing_first=4)  # ids[0..3] candidates, rest ordinary
    _login_ops(app_client)

    # Candidate removal must keep >= 4 effective candidates (either mode).
    for mode in ("delete", "anonymize"):
        resp = app_client.post(
            f"/api/ops/players/{ids[3]}/delete",
            json={"mode": mode, "reason": "退选"},
        )
        assert resp.status_code == 409, (mode, resp.text)
        body = resp.json()
        assert body["code"] == "eligibility"
        assert body["need_candidates"] == 1
        assert body["need_players"] == 0

    # Ordinary registrant cannot drop effective registrants from 20 to 19.
    for mode in ("delete", "anonymize"):
        resp = app_client.post(
            f"/api/ops/players/{ids[10]}/delete",
            json={"mode": mode, "reason": "冒名"},
        )
        assert resp.status_code == 409, (mode, resp.text)
        body = resp.json()
        assert body["code"] == "eligibility"
        assert body["need_players"] == 1
        assert body["need_candidates"] == 0
    assert _scalar("SELECT COUNT(*) FROM players") == 20

    # Add an extra ordinary registrant with dependent rows -> hard delete in signup.
    extra = _seed_player(
        "额外玩家",
        mmr=4500,
        steam="11111222223",
        intro="待删介绍",
        password_hash=players.hash_password("pw123456"),
        signup_ip_hash="deadbeef",
    )
    other = ids[5]
    other_steam = _scalar(
        "SELECT steam_friend_code FROM players WHERE id = :id", {"id": other}
    )
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO player_relations "
                "  (from_player, to_player, to_steam_id, kind) "
                "VALUES (:f, :t, :steam, 'ally')"
            ),
            {"f": extra, "t": other, "steam": other_steam},
        )
        conn.execute(
            text(
                "INSERT INTO player_relations "
                "  (from_player, to_player, to_steam_id, kind) "
                "VALUES (:f, :t, :steam, 'rival')"
            ),
            {"f": other, "t": extra, "steam": "11111222223"},
        )
        session.issue_player_session(conn, extra)
        conn.execute(
            text("INSERT INTO fish_usage (player_id, usage_day, calls) VALUES (:p, '2026-01-01', 2)"),
            {"p": extra},
        )
        conn.execute(
            text("INSERT INTO agent_logs (player_id, trigger_pt) VALUES (:p, 'fish')"),
            {"p": extra},
        )
        conn.execute(
            text(
                "INSERT INTO season_exclusions (season_id, player_id, reason) "
                "VALUES (:sid, :pid, '临时')"
            ),
            {"sid": season_id, "pid": extra},
        )

    resp = app_client.post(
        f"/api/ops/players/{extra}/delete", json={"mode": "delete", "reason": "冒名报名"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["deleted"] is True
    assert body["anonymized"] is False
    assert body["mode"] == "delete"
    assert body["fallback"] is False
    assert _scalar("SELECT COUNT(*) FROM players WHERE id = :id", {"id": extra}) == 0
    assert _scalar("SELECT COUNT(*) FROM player_relations WHERE from_player = :id", {"id": extra}) == 0
    other_rel = _rows(
        "SELECT * FROM player_relations "
        " WHERE from_player = :f AND to_steam_id = '11111222223'",
        {"f": other},
    )
    assert len(other_rel) == 1
    assert other_rel[0]["to_player"] is None
    assert _scalar("SELECT COUNT(*) FROM player_sessions WHERE player_id = :id", {"id": extra}) == 0
    assert _scalar("SELECT COUNT(*) FROM fish_usage WHERE player_id = :id", {"id": extra}) == 0
    assert _scalar("SELECT COUNT(*) FROM agent_logs WHERE player_id = :id", {"id": extra}) == 0
    assert _scalar("SELECT COUNT(*) FROM season_exclusions WHERE player_id = :id", {"id": extra}) == 0
    audits = _audit_rows("ops.player_delete")
    assert len(audits) == 1
    payload = _audit_payload(audits[0])
    assert payload["old_nickname"] == "额外玩家"
    assert payload["stage"] == "signup"
    assert "11111222223" not in (audits[0]["payload"] or "")
    assert _scalar("SELECT COUNT(*) FROM players") == 20

    # Extra candidate -> 5 candidates; deleting a candidate is allowed (4 remain).
    cand_extra = _seed_player("候选补位", mmr=4900, willing_captain=1, steam="98765000101")
    assert _scalar("SELECT COUNT(*) FROM players") == 21
    resp = app_client.post(
        f"/api/ops/players/{ids[3]}/delete", json={"mode": "delete", "reason": "退选删除"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["deleted"] is True
    assert _scalar("SELECT COUNT(*) FROM players WHERE id = :id", {"id": ids[3]}) == 0
    assert _scalar("SELECT COUNT(*) FROM players") == 20
    assert cand_extra > 0

    # Anonymize an ordinary player: private fields cleared, relations/sessions gone.
    victim = _seed_player(
        "待匿名",
        mmr=4300,
        steam="22222333334",
        wechat="wx-secret-name",
        intro="私密介绍",
        password_hash=players.hash_password("pw123456"),
        signup_ip_hash="cafebabe",
        positions="2,4",
    )
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO player_relations "
                "  (from_player, to_player, to_steam_id, kind) "
                "VALUES (:f, :t, :steam, 'ally')"
            ),
            {"f": victim, "t": other, "steam": other_steam},
        )
        conn.execute(
            text(
                "INSERT INTO player_relations "
                "  (from_player, to_player, to_steam_id, kind) "
                "VALUES (:f, :t, :steam, 'rival')"
            ),
            {"f": other, "t": victim, "steam": "22222333334"},
        )
        session.issue_player_session(conn, victim)
        conn.execute(
            text("INSERT INTO fish_usage (player_id, usage_day, calls) VALUES (:p, '2026-01-01', 1)"),
            {"p": victim},
        )
    resp = app_client.post(
        f"/api/ops/players/{victim}/delete",
        json={"mode": "anonymize", "reason": "玩家要求删除"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["anonymized"] is True
    assert body["deleted"] is False
    assert body["mode"] == "anonymize"
    assert body["nickname"] == f"已删除-{victim}"
    row = _rows("SELECT * FROM players WHERE id = :id", {"id": victim})[0]
    assert row["nickname"] == f"已删除-{victim}"
    assert row["status"] == "withdrawn"
    assert row["anonymized_at"] == _iso(fixed_clock.now_ms)
    assert row["steam_friend_code"] is None
    assert row["wechat_nick"] is None
    assert row["intro"] is None
    assert row["password_hash"] is None
    assert row["signup_ip_hash"] is None
    assert _scalar("SELECT COUNT(*) FROM player_relations WHERE from_player = :id", {"id": victim}) == 0
    to_victim = _rows(
        "SELECT * FROM player_relations "
        " WHERE from_player = :f AND to_steam_id = '22222333334'",
        {"f": other},
    )
    assert len(to_victim) == 1 and to_victim[0]["to_player"] is None
    assert _scalar("SELECT COUNT(*) FROM player_sessions WHERE player_id = :id", {"id": victim}) == 0
    assert _scalar("SELECT COUNT(*) FROM fish_usage WHERE player_id = :id", {"id": victim}) == 0
    anon_audits = _audit_rows("ops.player_anonymize")
    assert len(anon_audits) == 1
    anon_payload_raw = anon_audits[0]["payload"] or ""
    assert "22222333334" not in anon_payload_raw
    assert "wx-secret-name" not in anon_payload_raw
    assert "私密介绍" not in anon_payload_raw
    assert "scrypt" not in anon_payload_raw
    anon_payload = json.loads(anon_payload_raw)
    assert anon_payload["old_nickname"] == "待匿名"
    assert anon_payload["new_nickname"] == f"已删除-{victim}"
    # Repeat anonymize -> 409.
    resp = app_client.post(
        f"/api/ops/players/{victim}/delete",
        json={"mode": "anonymize", "reason": "重复"},
    )
    assert resp.status_code == 409

    # Hard delete falls back to anonymize when a dependent row exists (signup).
    dep = _seed_player("有依赖选手", mmr=4400, steam="33333444445")
    with db.write_connect() as conn:
        a, b = sorted((dep, other))
        conn.execute(
            text(
                "INSERT INTO season_relations "
                "  (season_id, player_a, player_b, kind, origin, a_fill, b_fill, resolved_at) "
                "VALUES (:sid, :a, :b, 'grudge', 'mutual_rival', 'rival', 'rival', :now)"
            ),
            {"sid": season_id, "a": a, "b": b, "now": _iso(fixed_clock.now_ms)},
        )
    resp = app_client.post(
        f"/api/ops/players/{dep}/delete", json={"mode": "delete", "reason": "冒名"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["fallback"] is True
    assert body["fallback_reason"] == "dependencies"
    assert body["actual_mode"] == "anonymize"
    assert body["anonymized"] is True
    assert _scalar("SELECT nickname FROM players WHERE id = :id", {"id": dep}) == f"已删除-{dep}"
    assert _scalar("SELECT COUNT(*) FROM season_relations WHERE season_id = :sid", {"sid": season_id}) == 1
    last_anon = _audit_rows("ops.player_anonymize")[-1]
    assert _audit_payload(last_anon)["fallback_reason"] == "dependencies"
    assert "season_relations" in _audit_payload(last_anon)["blockers"]

    # Validation errors.
    assert app_client.post(
        f"/api/ops/players/{ids[5]}/delete", json={"mode": "unknown", "reason": "x"}
    ).status_code == 400
    assert app_client.post(f"/api/ops/players/{ids[5]}/delete", json={}).status_code == 400
    assert app_client.post(
        "/api/ops/players/999999/delete", json={"mode": "delete", "reason": "x"}
    ).status_code == 404


def test_delete_in_score_public_falls_back_and_active_captain_blocked(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    season_id = _seed_season(
        status="score_public",
        registration_closed_at=_iso(FIXED_NOW_MS - 1000),
        score_lock_at=LOCK_FUTURE,
    )
    ids = _seed_players(5, willing_first=4)  # 4 candidates + 1 ordinary
    _login_ops(app_client)

    # Candidate removal in score_public still keeps >= 4 candidates.
    resp = app_client.post(
        f"/api/ops/players/{ids[0]}/delete", json={"mode": "delete", "reason": "x"}
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "eligibility"
    assert resp.json()["need_candidates"] == 1

    # Ordinary hard delete after signup falls back to anonymize (small pool ok).
    resp = app_client.post(
        f"/api/ops/players/{ids[4]}/delete", json={"mode": "delete", "reason": "冒名"}
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["fallback"] is True
    assert body["fallback_reason"] == "stage_not_signup"
    assert body["actual_mode"] == "anonymize"
    assert body["anonymized"] is True
    assert _scalar("SELECT status FROM players WHERE id = :id", {"id": ids[4]}) == "withdrawn"
    assert _scalar("SELECT nickname FROM players WHERE id = :id", {"id": ids[4]}) == f"已删除-{ids[4]}"

    # Active captains cannot be deleted/anonymized (must withdraw first).
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO season_captains "
                "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
                "VALUES (:sid, :pid, 1, 'main', 'active', :now)"
            ),
            {"sid": season_id, "pid": ids[1], "now": _iso(FIXED_NOW_MS)},
        )
    for mode in ("delete", "anonymize"):
        resp = app_client.post(
            f"/api/ops/players/{ids[1]}/delete", json={"mode": mode, "reason": "x"}
        )
        assert resp.status_code == 409, (mode, resp.text)
        assert resp.json()["code"] == "state_conflict"
        assert "话事人" in resp.json()["detail"]

    # With 5 candidates, removing one in score_public is allowed (4 remain).
    _seed_player("新增候选", mmr=5100, willing_captain=1, steam="98765000200")
    resp = app_client.post(
        f"/api/ops/players/{ids[2]}/delete", json={"mode": "anonymize", "reason": "退选"}
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["actual_mode"] == "anonymize"


# ---------------------------------------------------------------------------
# Score disputes (ops)
# ---------------------------------------------------------------------------


def test_ops_score_disputes_list_resolve_and_images(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    season_id = _seed_season(
        status="score_public",
        registration_closed_at=_iso(FIXED_NOW_MS - 1000),
        score_lock_at=LOCK_FUTURE,
    )
    t1 = _seed_player("目标一", mmr=4000, steam="98765000301")
    t2 = _seed_player("目标二", mmr=4500, steam="98765000302")
    submitter = _seed_player("提交者", mmr=5000, steam="98765000303")
    other = _seed_player("路人", mmr=5100, steam="98765000304")

    d1 = _insert_dispute(
        season_id,
        t1,
        submitter,
        status="pending_confirm",
        extracted={"nickname": "目标一", "mmr": 4700, "confidence": 0.95},
        confidence=0.95,
        note="截图显示 4700",
        image=PNG_MAGIC + b"PNGDATA-D1",
    )
    d2 = _insert_dispute(
        season_id, t2, submitter, status="pending_manual", note="看不清",
        image=PNG_MAGIC + b"PNGDATA-D2",
    )
    d3 = _insert_dispute(
        season_id,
        t1,
        other,
        status="appealed",
        extracted={"nickname": "目标一", "mmr": 4700, "confidence": 0.92},
        confidence=0.92,
        note="原异议",
        image=PNG_MAGIC + b"PNGDATA-D3",
        appeal_note="本人申诉说明",
        appeal_image=PNG_MAGIC + b"APPEAL-D3",
        appeal_image_mime="image/png",
    )
    d4 = _insert_dispute(season_id, t2, submitter, status="auto_rejected")
    d5 = _insert_dispute(
        season_id,
        t1,
        submitter,
        status="resolved_reject",
        resolved_at=_iso(FIXED_NOW_MS - 500),
        resolution_reason="旧驳回",
    )
    d6 = _insert_dispute(
        season_id, t2, other, status="pending_manual", note="无提取结果",
        image=PNG_MAGIC + b"PNGDATA-D6",
    )

    _login_ops(app_client)
    resp = app_client.get("/api/ops/score-disputes?status=pending_confirm")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [item["id"] for item in body["items"]] == [d1]
    item = body["items"][0]
    assert item["target_player_id"] == t1
    assert item["target_nickname"] == "目标一"
    assert item["target_mmr"] == 4000
    assert item["submitted_by"] == submitter
    assert item["submitter_nickname"] == "提交者"
    assert item["extracted"] == {"nickname": "目标一", "mmr": 4700, "confidence": 0.95}
    assert item["confidence"] == 0.95
    assert item["has_image"] is True
    assert item["image_mime"] == "image/png"
    assert item["note"] == "截图显示 4700"
    assert item["status"] == "pending_confirm"
    assert body["counts"]["pending_confirm"] == 1
    text_body = resp.text
    assert "PNGDATA" not in text_body
    assert "image_bytes" not in text_body

    resp = app_client.get("/api/ops/score-disputes?status=appealed")
    body = resp.json()
    assert [item["id"] for item in body["items"]] == [d3]
    item = body["items"][0]
    assert item["appeal_note"] == "本人申诉说明"
    assert item["has_appeal_image"] is True
    assert item["appeal_image_mime"] == "image/png"
    assert item["appealed_at"] == _iso(FIXED_NOW_MS)

    resp = app_client.get("/api/ops/score-disputes?status=pending_manual")
    assert [item["id"] for item in resp.json()["items"]] == [d6, d2]
    resp = app_client.get("/api/ops/score-disputes?status=all")
    body = resp.json()
    assert [item["id"] for item in body["items"]] == [d6, d5, d4, d3, d2, d1]
    assert body["counts"] == {
        "pending_confirm": 1,
        "pending_manual": 2,
        "appealed": 1,
        "auto_rejected": 1,
        "resolved_reject": 1,
    }
    assert app_client.get("/api/ops/score-disputes?status=bogus").status_code == 400

    # Correct without mmr: uses the vision-extracted MMR.
    resp = app_client.post(
        f"/api/ops/score-disputes/{d1}/resolve",
        json={"decision": "correct", "reason": "核对截图"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "resolved_correct"
    assert body["old_mmr"] == 4000
    assert body["new_mmr"] == 4700
    assert body["old_sp"] == scoring.sp(4000) == 40
    assert body["new_sp"] == scoring.sp(4700) == 47
    assert _scalar("SELECT mmr FROM players WHERE id = :id", {"id": t1}) == 4700
    row = _rows("SELECT * FROM score_disputes WHERE id = :id", {"id": d1})[0]
    assert row["status"] == "resolved_correct"
    assert row["resolved_by"] == "ops"
    assert row["resolved_at"] == _iso(FIXED_NOW_MS)
    assert row["resolution_reason"] == "核对截图"
    audits = _audit_rows("ops.score_dispute_resolve")
    assert len(audits) == 1
    payload = _audit_payload(audits[0])
    assert payload["old_mmr"] == 4000 and payload["new_mmr"] == 4700
    assert payload["decision"] == "correct"

    # Correct with explicit mmr.
    resp = app_client.post(
        f"/api/ops/score-disputes/{d2}/resolve",
        json={"decision": "correct", "mmr": 4600, "reason": "人工核实"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["new_mmr"] == 4600
    assert _scalar("SELECT mmr FROM players WHERE id = :id", {"id": t2}) == 4600

    # Reject an appealed dispute: MMR unchanged.
    resp = app_client.post(
        f"/api/ops/score-disputes/{d3}/resolve",
        json={"decision": "reject", "reason": "申诉不成立"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "resolved_reject"
    assert body["old_mmr"] == 4700 and body["new_mmr"] == 4700
    assert _scalar("SELECT mmr FROM players WHERE id = :id", {"id": t1}) == 4700
    row = _rows("SELECT * FROM score_disputes WHERE id = :id", {"id": d3})[0]
    assert row["status"] == "resolved_reject"
    assert row["resolved_by"] == "ops"
    assert len(_audit_rows("ops.score_dispute_resolve")) == 3

    # Dispute without extracted MMR cannot be corrected without an explicit mmr.
    resp = app_client.post(
        f"/api/ops/score-disputes/{d6}/resolve",
        json={"decision": "correct", "reason": "缺 mmr"},
    )
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation_error"

    # Already-resolved / non-reviewable disputes -> 409; unknown -> 404.
    assert app_client.post(
        f"/api/ops/score-disputes/{d1}/resolve", json={"decision": "reject"}
    ).status_code == 409
    assert app_client.post(
        f"/api/ops/score-disputes/{d4}/resolve", json={"decision": "reject"}
    ).status_code == 409
    assert app_client.post(
        f"/api/ops/score-disputes/{d5}/resolve", json={"decision": "reject"}
    ).status_code == 409
    assert app_client.post(
        "/api/ops/score-disputes/999999/resolve", json={"decision": "reject"}
    ).status_code == 404
    assert app_client.post(
        f"/api/ops/score-disputes/{d6}/resolve", json={"decision": "maybe"}
    ).status_code == 400
    assert app_client.post(f"/api/ops/score-disputes/{d6}/resolve").status_code == 400

    # Ops-only image streaming (original + appeal); bytes never in JSON.
    img = app_client.get(f"/api/ops/score-disputes/{d1}/image")
    assert img.status_code == 200
    assert img.content == PNG_MAGIC + b"PNGDATA-D1"
    assert img.headers["content-type"] == "image/png"
    appeal_img = app_client.get(f"/api/ops/score-disputes/{d3}/image?kind=appeal")
    assert appeal_img.status_code == 200
    assert appeal_img.content == PNG_MAGIC + b"APPEAL-D3"
    assert app_client.get(f"/api/ops/score-disputes/{d1}/image?kind=appeal").status_code == 404
    assert app_client.get(f"/api/ops/score-disputes/{d1}/image?kind=bad").status_code == 400
    assert app_client.get("/api/ops/score-disputes/999999/image").status_code == 404
    assert app_client.get(f"/api/ops/score-disputes/{d1}/image", headers={"cookie": "ops_session=bad"}).status_code == 403

    # Once the score is locked, pending disputes can no longer be resolved.
    assert app_client.post("/api/ops/season/lock-score").status_code == 200
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE score_disputes SET status = 'pending_manual' WHERE id = :id"),
            {"id": d6},
        )
    resp = app_client.post(
        f"/api/ops/score-disputes/{d6}/resolve", json={"decision": "reject", "reason": "太晚"}
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"


# ---------------------------------------------------------------------------
# Player reports (ops)
# ---------------------------------------------------------------------------


def test_ops_player_reports_list_resolve_actions_and_images(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    season_id = _seed_season(
        status="score_public",
        registration_closed_at=_iso(FIXED_NOW_MS - 1000),
        score_lock_at=LOCK_FUTURE,
    )
    t1 = _seed_player("目标一", mmr=4000, steam="98765000401")
    t2 = _seed_player("目标二", mmr=4500, willing_captain=1, steam="98765000402")
    t3 = _seed_player("目标三", mmr=4600, willing_captain=1, steam="98765000403")
    t4 = _seed_player("目标四", mmr=4700, steam="98765000404")
    t5 = _seed_player("目标五", mmr=4800, steam="98765000405")
    t6 = _seed_player("目标六", mmr=4900, willing_captain=1, steam="98765000406")
    t7 = _seed_player("目标七", mmr=4950, steam="98765000407")
    submitter = _seed_player("举报人", mmr=5000, willing_captain=1, steam="98765000408")
    other = _seed_player("其他人", mmr=5100, willing_captain=1, steam="98765000409")

    r1 = _insert_report(
        season_id,
        t1,
        submitter,
        kind="smurf",
        note="疑似小号",
        image=PNG_MAGIC + b"PNGDATA-R1",
        statement_note="这是我大号",
        statement_image=PNG_MAGIC + b"STMT-R1",
        statement_image_mime="image/png",
    )
    r2 = _insert_report(season_id, t2, submitter, kind="impersonation", note="冒充")
    r3 = _insert_report(season_id, t3, submitter, kind="other", note="其他违规")
    r4 = _insert_report(season_id, t4, submitter, kind="smurf", note="小号")
    r5 = _insert_report(season_id, t5, submitter, kind="smurf", note="删除测试")
    r6 = _insert_report(
        season_id,
        t1,
        other,
        kind="other",
        note="已驳回旧举报",
        status="resolved_dismissed",
        resolution_action="none",
        resolution_reason="证据不足",
        resolved_at=_iso(FIXED_NOW_MS - 1000),
    )
    r7 = _insert_report(season_id, t6, submitter, kind="smurf", note="锁定后处理")

    _login_ops(app_client)
    resp = app_client.get("/api/ops/player-reports?status=pending_manual")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert [item["id"] for item in body["items"]] == [r7, r5, r4, r3, r2, r1]
    first = body["items"][-1]
    assert first["id"] == r1
    assert first["target_player_id"] == t1
    assert first["target_nickname"] == "目标一"
    assert first["submitted_by"] == submitter
    assert first["submitter_nickname"] == "举报人"
    assert first["kind"] == "smurf"
    assert first["note"] == "疑似小号"
    assert first["has_image"] is True
    assert first["statement_note"] == "这是我大号"
    assert first["has_statement_image"] is True
    assert first["statement_image_mime"] == "image/png"
    assert first["stated_at"] == _iso(FIXED_NOW_MS)
    assert body["counts"] == {"pending_manual": 6, "resolved_dismissed": 1}
    text_body = resp.text
    assert "PNGDATA" not in text_body
    assert "STMT-R1" not in text_body
    assert "image_bytes" not in text_body

    resp = app_client.get("/api/ops/player-reports?status=resolved_dismissed")
    assert [item["id"] for item in resp.json()["items"]] == [r6]
    resp = app_client.get("/api/ops/player-reports?status=all")
    assert len(resp.json()["items"]) == 7
    assert app_client.get("/api/ops/player-reports?status=bogus").status_code == 400

    # Ops-only image streaming for report + statement.
    img = app_client.get(f"/api/ops/player-reports/{r1}/image")
    assert img.status_code == 200
    assert img.content == PNG_MAGIC + b"PNGDATA-R1"
    stmt = app_client.get(f"/api/ops/player-reports/{r1}/image?kind=statement")
    assert stmt.status_code == 200
    assert stmt.content == PNG_MAGIC + b"STMT-R1"
    assert app_client.get(f"/api/ops/player-reports/{r2}/image?kind=statement").status_code == 404
    assert app_client.get(f"/api/ops/player-reports/{r1}/image?kind=bad").status_code == 400
    assert app_client.get("/api/ops/player-reports/999999/image").status_code == 404

    # dismiss with a disposition action -> 400; plain dismiss works.
    resp = app_client.post(
        f"/api/ops/player-reports/{r1}/resolve",
        json={"decision": "dismiss", "action": "delete", "reason": "x"},
    )
    assert resp.status_code == 400
    resp = app_client.post(
        f"/api/ops/player-reports/{r1}/resolve",
        json={"decision": "dismiss", "reason": "证据不足"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "resolved_dismissed"
    assert body["action"] == "none"
    assert body["resolution_action"] == "none"
    row = _rows("SELECT * FROM player_reports WHERE id = :id", {"id": r1})[0]
    assert row["status"] == "resolved_dismissed"
    assert row["resolution_action"] == "none"
    assert row["resolution_reason"] == "证据不足"
    assert row["resolved_by"] == "ops"
    assert row["resolved_at"] == _iso(FIXED_NOW_MS)
    # Repeat resolve -> 409.
    assert app_client.post(
        f"/api/ops/player-reports/{r1}/resolve", json={"decision": "dismiss"}
    ).status_code == 409

    # uphold + correct_mmr: missing mmr -> 400, then corrects MMR.
    resp = app_client.post(
        f"/api/ops/player-reports/{r2}/resolve",
        json={"decision": "uphold", "action": "correct_mmr", "reason": "改分"},
    )
    assert resp.status_code == 400
    resp = app_client.post(
        f"/api/ops/player-reports/{r2}/resolve",
        json={"decision": "uphold", "action": "correct_mmr", "mmr": 4800, "reason": "限期改正"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "resolved_upheld"
    assert body["action"] == "correct_mmr"
    assert body["old_mmr"] == 4500 and body["new_mmr"] == 4800
    assert _scalar("SELECT mmr FROM players WHERE id = :id", {"id": t2}) == 4800
    row = _rows("SELECT * FROM player_reports WHERE id = :id", {"id": r2})[0]
    assert row["status"] == "resolved_upheld"
    assert row["resolution_action"] == "correct_mmr"

    # uphold + exclude: adds season_exclusions (5 candidates -> 4 remain).
    resp = app_client.post(
        f"/api/ops/player-reports/{r3}/resolve",
        json={"decision": "uphold", "action": "exclude", "reason": "违规移出候选"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["action"] == "exclude"
    assert _scalar(
        "SELECT COUNT(*) FROM season_exclusions WHERE season_id = :sid AND player_id = :pid",
        {"sid": season_id, "pid": t3},
    ) == 1
    assert _scalar("SELECT status FROM players WHERE id = :id", {"id": t3}) == "registered"
    assert len(_audit_rows("season.exclude_candidate")) == 1

    # uphold + anonymize: clears private fields, payload desensitized.
    resp = app_client.post(
        f"/api/ops/player-reports/{r4}/resolve",
        json={"decision": "uphold", "action": "anonymize", "reason": "冒名报名"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "resolved_upheld"
    assert body["action"] == "anonymize"
    row = _rows("SELECT * FROM players WHERE id = :id", {"id": t4})[0]
    assert row["nickname"] == f"已删除-{t4}"
    assert row["status"] == "withdrawn"
    assert row["anonymized_at"] == _iso(FIXED_NOW_MS)
    assert row["password_hash"] is None
    assert row["steam_friend_code"] is None
    report_row = _rows("SELECT * FROM player_reports WHERE id = :id", {"id": r4})[0]
    assert report_row["status"] == "resolved_upheld"
    assert report_row["resolution_action"] == "anonymize"
    assert _scalar("SELECT COUNT(*) FROM player_sessions WHERE player_id = :id", {"id": t4}) == 0

    # uphold + delete in score_public falls back to anonymize (recorded as such).
    resp = app_client.post(
        f"/api/ops/player-reports/{r5}/resolve",
        json={"decision": "uphold", "action": "delete", "reason": "冒名删除"},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["requested_action"] == "delete"
    assert body["action"] == "anonymize"
    assert body["player"]["fallback"] is True
    row = _rows("SELECT * FROM players WHERE id = :id", {"id": t5})[0]
    assert row["nickname"] == f"已删除-{t5}"
    assert row["status"] == "withdrawn"
    report_row = _rows("SELECT * FROM player_reports WHERE id = :id", {"id": r5})[0]
    assert report_row["resolution_action"] == "anonymize"

    # Audit rows for each resolution (no sensitive fields / image bytes).
    report_audits = _audit_rows("ops.player_report_resolve")
    assert len(report_audits) == 5
    for audit_row in report_audits:
        raw = audit_row["payload"] or ""
        assert "PNGDATA" not in raw
        assert "STMT-R1" not in raw
        assert "scrypt" not in raw
        assert json.loads(raw)["decision"] in ("uphold", "dismiss")
    assert _audit_payload(report_audits[1])["decision"] == "uphold"

    # Unknown id / invalid decision.
    assert app_client.post(
        "/api/ops/player-reports/999999/resolve", json={"decision": "dismiss"}
    ).status_code == 404
    assert app_client.post(
        f"/api/ops/player-reports/{r7}/resolve", json={"decision": "nope"}
    ).status_code == 400

    # Once locked, pending reports can no longer be resolved.
    assert app_client.post("/api/ops/season/lock-score").status_code == 200
    resp = app_client.post(
        f"/api/ops/player-reports/{r7}/resolve",
        json={"decision": "dismiss", "reason": "太晚"},
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"

    assert t7 > 0
