"""P1-A tests: signup, login, logout, /api/me, /api/home, invite gate,
player/ops session helpers and related security behavior.

All data is synthetic; every test uses the per-test isolated SQLite DB from
``tests/conftest.py``.
"""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import text
from starlette.responses import Response

from app import db, session
from app.routers import pages
from app.services import players

PASSWORD = "pw-123456"
DAY_MS = 24 * 60 * 60 * 1000
_MISSING = object()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [
            dict(row)
            for row in conn.execute(text(sql), params or {}).mappings().all()
        ]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _create_season(
    *,
    status: str = "signup",
    registration_closed_at: str | None = None,
    league_url: str | None = None,
    periods_total: int = 4,
) -> int:
    with db.write_connect() as conn:
        row = conn.execute(
            text(
                "INSERT INTO seasons "
                "  (name, status, periods_total, registration_closed_at, league_url) "
                "VALUES ('S1', :status, :periods_total, :closed_at, :league_url) "
                "RETURNING id"
            ),
            {
                "status": status,
                "periods_total": periods_total,
                "closed_at": registration_closed_at,
                "league_url": league_url,
            },
        ).scalar_one()
    return int(row)


def _close_registration(status: str = "score_public") -> None:
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE seasons SET status = :status, registration_closed_at = :closed_at"
            ),
            {"status": status, "closed_at": "2026-01-02T00:00:00.000000+00:00"},
        )


def _payload(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "nickname": "测试玩家",
        "password": PASSWORD,
        "password_confirm": PASSWORD,
        "mmr": 5000,
        "steam_friend_code": "123456789",
        "positions": [1, 3],
        "allies": [],
        "rivals": [],
        "intro": "图一乐",
        "willing_captain": False,
    }
    for key, value in overrides.items():
        if value is _MISSING:
            data.pop(key, None)
        else:
            data[key] = value
    return data


def _signup(client, *, headers: dict[str, str] | None = None, **overrides: Any):
    return client.post("/api/signup", json=_payload(**overrides), headers=headers)


def _cookie_token(response, name: str = session.PLAYER_SESSION_COOKIE) -> str:
    return response.cookies[name]


# ---------------------------------------------------------------------------
# Signup happy path & privacy
# ---------------------------------------------------------------------------


def test_signup_happy_path_cookie_session_and_relations(app_client, fixed_clock):
    _create_season()
    now_ms = fixed_clock.now_ms
    resp = _signup(
        app_client,
        nickname="  测试  玩家  ",
        positions=[3, 1, 3],
        allies=["  11111222223  ", ""],
        rivals=["22222333334"],
        intro="  你好 \n 世界  ",
        willing_captain=True,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True}

    set_cookie = resp.headers.get("set-cookie", "")
    lowered = set_cookie.lower()
    assert "player_session=" in set_cookie
    assert "httponly" in lowered
    assert "samesite=lax" in lowered
    assert "path=/" in lowered
    assert "max-age=604800" in lowered
    assert "secure" not in lowered

    token = _cookie_token(resp)
    assert len(token) == 43

    player_rows = _rows("SELECT * FROM players")
    assert len(player_rows) == 1
    player = player_rows[0]
    assert player["nickname"] == "测试 玩家"
    assert player["mmr"] == 5000
    assert player["steam_friend_code"] == "123456789"
    assert player["positions"] == "1,3"
    assert player["intro"] == "你好 世界"
    assert player["willing_captain"] == 1
    assert player["status"] == "registered"
    assert player["needs_review"] == 0
    password_hash = player["password_hash"]
    assert password_hash.startswith("scrypt$")
    assert len(password_hash.split("$")) == 3
    assert PASSWORD not in password_hash
    assert player["signup_ip_hash"] == hashlib.sha256(b"testclient").hexdigest()
    assert player["created_at"] == "2026-01-01T00:00:00.000000+00:00"
    assert player["updated_at"] == "2026-01-01T00:00:00.000000+00:00"

    session_rows = _rows("SELECT * FROM player_sessions")
    assert len(session_rows) == 1
    assert session_rows[0]["player_id"] == player["id"]
    assert session_rows[0]["token_hash"] == hashlib.sha256(token.encode()).hexdigest()
    assert session_rows[0]["expires_at"] == now_ms // 1000 + 7 * 86400

    relations = _rows(
        "SELECT from_player, to_player, to_steam_id, kind FROM player_relations "
        "ORDER BY id"
    )
    assert relations == [
        {
            "from_player": player["id"],
            "to_player": None,
            "to_steam_id": "11111222223",
            "kind": "ally",
        },
        {
            "from_player": player["id"],
            "to_player": None,
            "to_steam_id": "22222333334",
            "kind": "rival",
        },
    ]

    # GET /api/me exposes own private fields, never password/ip-hash material.
    me_resp = app_client.get("/api/me")
    assert me_resp.status_code == 200, me_resp.text
    me = me_resp.json()
    assert me["player_id"] == player["id"]
    assert me["nickname"] == "测试 玩家"
    assert me["mmr"] == 5000
    assert me["sp"] == 50
    assert me["positions"] == [1, 3]
    assert me["intro"] == "你好 世界"
    assert me["steam_friend_code"] == "123456789"
    assert me["willing_captain"] is True
    assert me["allies"] == ["11111222223"]
    assert me["rivals"] == ["22222333334"]
    assert me["role"] == "player"
    assert me["season_status"] == "signup"
    assert me["can_edit"] is True
    serialized = json.dumps(me, ensure_ascii=False)
    assert "password_hash" not in me
    assert "signup_ip_hash" not in me
    assert "password_confirm" not in me
    assert "scrypt" not in serialized
    assert PASSWORD not in serialized
    assert "password_confirm" not in player
    assert "nickname_confirmed" not in player

    # Public home must never leak private fields.
    home_resp = app_client.get("/api/home")
    assert home_resp.status_code == 200
    home = home_resp.json()
    assert home["signup_count"] == 1
    assert home["season"]["status"] == "signup"
    assert home["signup_open"] is True
    assert home["my"] == {
        "player_id": player["id"],
        "nickname": "测试 玩家",
        "role": "player",
        "willing_captain": True,
        "can_edit": True,
        "in_initial_roster": True,
    }
    assert "123456789" not in home_resp.text
    assert "11111222223" not in home_resp.text
    assert "22222333334" not in home_resp.text
    assert "scrypt" not in home_resp.text
    assert PASSWORD not in home_resp.text


def test_relation_to_registered_player_resolved_unknown_stays_pending(
    app_client, fixed_clock
):
    _create_season()
    assert (
        _signup(
            app_client, nickname="已报名者", steam_friend_code="55555666667"
        ).status_code
        == 200
    )
    target = _rows("SELECT id FROM players WHERE nickname = '已报名者'")[0]

    assert (
        _signup(
            app_client,
            nickname="填写者",
            allies=["55555666667", "77777888889"],
            rivals=["99999000001"],
        ).status_code
        == 200
    )
    filler = _rows("SELECT id FROM players WHERE nickname = '填写者'")[0]
    relations = {
        row["to_steam_id"]: row
        for row in _rows(
            "SELECT to_player, to_steam_id, kind FROM player_relations "
            "WHERE from_player = :pid",
            {"pid": filler["id"]},
        )
    }
    assert relations["55555666667"]["to_player"] == target["id"]
    assert relations["55555666667"]["kind"] == "ally"
    assert relations["77777888889"]["to_player"] is None
    assert relations["77777888889"]["kind"] == "ally"
    assert relations["99999000001"]["to_player"] is None
    assert relations["99999000001"]["kind"] == "rival"


@pytest.mark.parametrize(
    ("overrides", "expected_fragment"),
    [
        ({"nickname": _MISSING}, "参赛昵称"),
        ({"nickname": "   "}, "参赛昵称"),
        ({"nickname": "长" * 33}, "32"),
        ({"password": _MISSING}, "密码"),
        ({"password": "12345"}, "6"),
        ({"password": "p" * 33}, "32"),
        ({"password": "      "}, "空白"),
        ({"password_confirm": _MISSING}, "确认本站登录密码"),
        ({"password_confirm": "different-pw"}, "不一致"),
        ({"password_confirm": 123456}, "格式"),
        ({"mmr": _MISSING}, "MMR"),
        ({"mmr": 0}, "1–20000"),
        ({"mmr": 20001}, "1–20000"),
        ({"mmr": "abc"}, "整数"),
        ({"mmr": 5000.5}, "整数"),
        ({"steam_friend_code": _MISSING}, "Steam"),
        ({"steam_friend_code": "1234"}, "5–20"),
        ({"steam_friend_code": "1" * 21}, "5–20"),
        ({"steam_friend_code": "12ab56"}, "5–20"),
        ({"positions": _MISSING}, "位置"),
        ({"positions": None}, "位置"),
        ({"positions": []}, "位置"),
        ({"positions": "1,2"}, "格式"),
        ({"positions": [0, 6]}, "1–5"),
        ({"positions": ["x"]}, "1–5"),
        ({"positions": [True]}, "1–5"),
        ({"intro": "字" * 121}, "120"),
        ({"allies": ["11111", "22222", "33333"]}, "最多"),
        ({"rivals": ["11111", "22222", "33333"]}, "最多"),
        ({"allies": ["123456789"]}, "自己"),
        ({"rivals": ["  123456789  "]}, "自己"),
        ({"allies": ["11111"], "rivals": ["11111"]}, "同时"),
        ({"allies": ["11111", "11111"]}, "重复"),
        ({"allies": ["1234"]}, "5–20"),
        ({"allies": ["abcde"]}, "5–20"),
        ({"allies": ["1" * 21]}, "5–20"),
        ({"allies": "11111"}, "列表"),
        ({"allies": [123]}, "格式"),
        ({"willing_captain": "yes"}, "布尔"),
    ],
)
def test_signup_validation_errors(
    app_client, fixed_clock, overrides, expected_fragment
):
    _create_season()
    # Distinct source IP per case so the signup failure counter never trips.
    idx = int(hashlib.sha256(expected_fragment.encode()).hexdigest()[:8], 16) % 200 + 1
    token = app_client.post(
        "/api/signup",
        json=_payload(**overrides),
        headers={"x-forwarded-for": f"203.0.113.{idx}"},
    )
    assert token.status_code == 400, token.text
    body = token.json()
    assert expected_fragment in body["detail"]
    assert body["code"] == "validation_error"
    assert _scalar("SELECT COUNT(*) FROM players") == 0
    assert _scalar("SELECT COUNT(*) FROM player_sessions") == 0


def test_signup_validation_missing_and_non_object_body(app_client, fixed_clock):
    _create_season()
    headers = {"x-forwarded-for": "203.0.113.201"}
    assert app_client.post("/api/signup", headers=headers).status_code == 400
    resp = app_client.post("/api/signup", json=["not", "object"], headers=headers)
    assert resp.status_code == 400
    assert "JSON 对象" in resp.json()["detail"]
    bad = app_client.post(
        "/api/signup",
        content=b"{not-json",
        headers={**headers, "content-type": "application/json"},
    )
    assert bad.status_code == 400
    assert _scalar("SELECT COUNT(*) FROM players") == 0


def test_signup_frontend_only_confirm_fields_are_not_stored(app_client, fixed_clock):
    _create_season()
    resp = _signup(
        app_client,
        nickname="确认字段不落库",
        nickname_confirmed=True,
        password_confirm=PASSWORD,
    )
    assert resp.status_code == 200, resp.text
    row = _rows("SELECT * FROM players WHERE nickname = '确认字段不落库'")[0]
    assert "nickname_confirmed" not in row
    assert "password_confirm" not in row
    me = app_client.get("/api/me").json()
    assert "nickname_confirmed" not in json.dumps(me, ensure_ascii=False)
    assert "password_confirm" not in json.dumps(me, ensure_ascii=False)


def test_signup_duplicate_nickname_409(app_client, fixed_clock):
    _create_season()
    assert _signup(app_client, nickname="重复 昵称").status_code == 200
    dup = _signup(app_client, nickname="重复 昵称", headers={"x-forwarded-for": "203.0.113.5"})
    assert dup.status_code == 409
    body = dup.json()
    assert body["code"] == "state_conflict"
    assert "已被使用" in body["detail"]
    # Whitespace compression makes "重复  昵称" collide with "重复 昵称".
    dup2 = _signup(
        app_client, nickname="重复   昵称", headers={"x-forwarded-for": "203.0.113.6"}
    )
    assert dup2.status_code == 409
    assert _scalar("SELECT COUNT(*) FROM players") == 1


def test_signup_open_all_active_season_and_rejected_after_terminal(app_client, fixed_clock):
    # No season row yet -> not open.
    assert _signup(app_client).status_code == 409

    _create_season()
    # P9: ordinary registration stays open throughout every non-terminal stage.
    for idx, status in enumerate(
        ["signup", "score_public", "score_locked", "captain_vote", "captains_set", "ongoing"]
    ):
        with db.write_connect() as conn:
            conn.execute(
                text(
                    "UPDATE seasons SET status = :status, registration_closed_at = :t WHERE id = 1"
                ),
                {
                    "status": status,
                    "t": "2026-01-01T00:00:00.000000+00:00" if status != "signup" else None,
                },
            )
        resp = _signup(
            app_client,
            nickname=f"活跃报名{idx}",
            steam_friend_code=f"12345678{idx:03d}",
            headers={"x-forwarded-for": f"203.0.113.{20 + idx}"},
        )
        assert resp.status_code == 200, (status, resp.text)

    # registration_closed_at alone is legacy metadata and does not close signup.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET status = 'signup', registration_closed_at = :t"),
            {"t": "2026-01-01T00:00:00.000000+00:00"},
        )
    assert (
        _signup(
            app_client,
            nickname="旧时间戳报名",
            steam_friend_code="12345678099",
            headers={"x-forwarded-for": "203.0.113.90"},
        ).status_code
        == 200
    )

    # Only terminal seasons reject new registrations.
    for idx, status in enumerate(["finished", "ended_early"]):
        with db.write_connect() as conn:
            conn.execute(
                text("UPDATE seasons SET status = :status WHERE id = 1"),
                {"status": status},
            )
        closed = _signup(
            app_client,
            nickname=f"终态报名{idx}",
            steam_friend_code=f"12345679{idx:03d}",
            headers={"x-forwarded-for": f"203.0.113.{100 + idx}"},
        )
        assert closed.status_code == 409
        assert closed.json()["code"] == "state_conflict"
    assert _scalar("SELECT COUNT(*) FROM players WHERE nickname IN ('终态报名0','终态报名1')") == 0


def test_relation_changes_write_audit_logs(app_client, fixed_clock):
    _create_season()
    resp = _signup(
        app_client, allies=["11111222223"], rivals=["22222333334"]
    )
    assert resp.status_code == 200, resp.text
    player_id = int(_scalar("SELECT id FROM players WHERE nickname = '测试玩家'"))
    rows = _rows(
        "SELECT actor_type, actor_id, target_type, target_id, payload "
        "  FROM audit_logs WHERE action = 'player_relations_signup'"
    )
    assert len(rows) == 1
    assert rows[0]["actor_type"] == "player"
    assert rows[0]["actor_id"] == player_id
    assert rows[0]["target_type"] == "player"
    assert rows[0]["target_id"] == player_id
    assert json.loads(rows[0]["payload"]) == {
        "allies_count": 1,
        "rivals_count": 1,
    }
    assert "11111222223" not in (rows[0]["payload"] or "")
    assert "22222333334" not in (rows[0]["payload"] or "")

    put = app_client.put(
        "/api/me", json={"allies": [], "rivals": ["22222333334", "33333444445"]}
    )
    assert put.status_code == 200, put.text
    updates = _rows(
        "SELECT actor_type, actor_id, target_type, target_id, payload "
        "  FROM audit_logs WHERE action = 'player_relations_update'"
    )
    assert len(updates) == 1
    assert updates[0]["actor_type"] == "player"
    assert updates[0]["actor_id"] == player_id
    assert updates[0]["target_type"] == "player"
    assert updates[0]["target_id"] == player_id
    assert json.loads(updates[0]["payload"]) == {
        "allies_count": 0,
        "rivals_count": 2,
    }
    assert "22222333334" not in (updates[0]["payload"] or "")
    assert "33333444445" not in (updates[0]["payload"] or "")

    # Updating non-relation fields must not create a relation audit row.
    assert app_client.put("/api/me", json={"mmr": 5001}).status_code == 200
    assert len(_rows("SELECT id FROM audit_logs WHERE action = 'player_relations_update'")) == 1


def test_deleted_or_anonymized_nickname_cannot_be_reused(app_client, fixed_clock):
    _create_season()
    assert (
        _signup(
            app_client, nickname="被删选手", steam_friend_code="70000000001"
        ).status_code
        == 200
    )
    assert (
        _signup(
            app_client, nickname="被匿名选手", steam_friend_code="70000000002"
        ).status_code
        == 200
    )
    with db.write_connect() as conn:
        for nickname in ("被删选手", "被匿名选手"):
            pid = conn.execute(
                text("SELECT id FROM players WHERE nickname = :nickname"),
                {"nickname": nickname},
            ).scalar_one()
            conn.execute(
                text("DELETE FROM player_sessions WHERE player_id = :pid"),
                {"pid": pid},
            )
            conn.execute(
                text("DELETE FROM players WHERE id = :pid"), {"pid": pid}
            )
        conn.execute(
            text(
                "INSERT INTO audit_logs (actor_type, action, target_type, target_id, payload) "
                "VALUES ('ops', 'ops.player_delete', 'player', 901, :payload)"
            ),
            {"payload": json.dumps({"old_nickname": "被删选手"}, ensure_ascii=False)},
        )
        conn.execute(
            text(
                "INSERT INTO audit_logs (actor_type, action, target_type, target_id, payload) "
                "VALUES ('ops', 'ops.player_anonymize', 'player', 902, :payload)"
            ),
            {"payload": json.dumps({"old_nickname": "被匿名选手", "new_nickname": "已退赛#902"}, ensure_ascii=False)},
        )
    for nickname in ("被删选手", "被匿名选手"):
        resp = _signup(
            app_client,
            nickname=nickname,
            headers={"x-forwarded-for": f"203.0.113.{len(nickname) + 20}"},
        )
        assert resp.status_code == 409, resp.text
        assert resp.json()["code"] == "state_conflict"
    assert _scalar("SELECT COUNT(*) FROM players") == 0


# ---------------------------------------------------------------------------
# Invite gate
# ---------------------------------------------------------------------------


def test_invite_gating_and_cookie(app_client, fixed_clock, monkeypatch):
    _create_season()
    monkeypatch.setenv("INVITE_CODE", "invite-123")
    app_client.cookies.clear()

    # No invite at all -> 403.
    denied = _signup(app_client, headers={"x-forwarded-for": "203.0.113.10"})
    assert denied.status_code == 403
    assert denied.json()["code"] == "forbidden"
    assert "邀请码" in denied.json()["detail"]
    assert _scalar("SELECT COUNT(*) FROM players") == 0

    # /api/invite input validation.
    assert app_client.post("/api/invite", json={}).status_code == 400
    assert app_client.post("/api/invite", json={"invite": "   "}).status_code == 400
    wrong = app_client.post("/api/invite", json={"invite": "bad-code"})
    assert wrong.status_code == 403
    assert "邀请码" in wrong.json()["detail"]
    assert app_client.cookies.get(session.INVITE_COOKIE) is None

    # Correct invite sets HttpOnly cookie.
    ok = app_client.post("/api/invite", json={"invite": "  invite-123  "})
    assert ok.status_code == 200
    assert ok.json() == {"ok": True}
    invite_cookie = ok.headers.get("set-cookie", "")
    assert "invite=invite-123" in invite_cookie
    assert "httponly" in invite_cookie.lower()
    assert "samesite=lax" in invite_cookie.lower()
    assert "path=/" in invite_cookie.lower()
    assert app_client.cookies.get(session.INVITE_COOKIE) == "invite-123"

    # Cookie alone satisfies signup.
    first = _signup(
        app_client,
        nickname="有邀请甲",
        steam_friend_code="71000000001",
        headers={"x-forwarded-for": "203.0.113.11"},
    )
    assert first.status_code == 200

    # Body invite_code works without cookie.
    app_client.cookies.clear()
    second = _signup(
        app_client,
        nickname="有邀请乙",
        steam_friend_code="71000000002",
        invite_code="invite-123",
        headers={"x-forwarded-for": "203.0.113.12"},
    )
    assert second.status_code == 200

    # Wrong body code + no cookie -> 403.
    app_client.cookies.clear()
    third = _signup(
        app_client,
        nickname="有邀请丙",
        steam_friend_code="71000000003",
        invite_code="bad-code",
        headers={"x-forwarded-for": "203.0.113.13"},
    )
    assert third.status_code == 403
    assert _scalar("SELECT COUNT(*) FROM players") == 2

    # No INVITE_CODE configured: /api/invite returns ok without cookie; signup open.
    monkeypatch.delenv("INVITE_CODE", raising=False)
    app_client.cookies.clear()
    no_gate = app_client.post("/api/invite", json={})
    assert no_gate.status_code == 200
    assert no_gate.json() == {"ok": True}
    assert "set-cookie" not in no_gate.headers
    fourth = _signup(
        app_client,
        nickname="无邀请丁",
        steam_friend_code="71000000004",
        headers={"x-forwarded-for": "203.0.113.14"},
    )
    assert fourth.status_code == 200


# ---------------------------------------------------------------------------
# Login / logout
# ---------------------------------------------------------------------------


def test_login_success_wrong_password_hash_and_missing(app_client, fixed_clock):
    _create_season()
    assert _signup(app_client, nickname="登录甲").status_code == 200
    signup_token = app_client.cookies.get(session.PLAYER_SESSION_COOKIE)
    assert signup_token
    stored_hash = _scalar("SELECT password_hash FROM players WHERE nickname = '登录甲'")
    assert stored_hash.startswith("scrypt$")
    assert PASSWORD not in stored_hash

    app_client.cookies.clear()

    # Missing fields -> 400.
    missing = app_client.post("/api/login", json={"nickname": "登录甲"})
    assert missing.status_code == 400
    assert missing.json()["code"] == "validation_error"
    empty_pw = app_client.post(
        "/api/login", json={"nickname": "登录甲", "password": ""}
    )
    assert empty_pw.status_code == 400
    assert app_client.post("/api/login", json={}).status_code == 400

    # Wrong credentials -> 401 with identical Chinese detail.
    unknown = app_client.post(
        "/api/login", json={"nickname": "不存在的人", "password": PASSWORD}
    )
    wrong_pw = app_client.post(
        "/api/login", json={"nickname": "登录甲", "password": "wrong-pass"}
    )
    assert unknown.status_code == 401
    assert wrong_pw.status_code == 401
    assert unknown.json() == wrong_pw.json()
    assert "昵称或密码错误" in wrong_pw.json()["detail"]
    assert unknown.json()["code"] == "unauthorized"

    assert (
        _scalar(
            "SELECT COUNT(*) FROM rate_limit_events WHERE bucket = 'login_fail_ip'"
        )
        == 2
    )
    assert (
        _scalar(
            "SELECT COUNT(*) FROM rate_limit_events WHERE bucket = 'login_fail_nick'"
        )
        == 2
    )

    # Correct login -> 200 + fresh session cookie.
    good = app_client.post(
        "/api/login", json={"nickname": "  登录甲  ", "password": PASSWORD}
    )
    assert good.status_code == 200, good.text
    assert good.json() == {"ok": True}
    login_cookie = good.headers.get("set-cookie", "")
    assert "player_session=" in login_cookie
    assert "httponly" in login_cookie.lower()
    login_token = _cookie_token(good)
    assert login_token != signup_token

    sessions = _rows("SELECT * FROM player_sessions ORDER BY expires_at, player_id")
    assert len(sessions) == 2
    hashes = {row["token_hash"] for row in sessions}
    assert hashlib.sha256(login_token.encode()).hexdigest() in hashes
    assert hashlib.sha256(signup_token.encode()).hexdigest() in hashes
    assert all(row["expires_at"] == fixed_clock.now_ms // 1000 + 7 * 86400 for row in sessions)

    # Successful login clears this IP's and this nickname's failure counters.
    assert (
        _scalar(
            "SELECT COUNT(*) FROM rate_limit_events WHERE bucket = 'login_fail_ip'"
        )
        == 0
    )
    assert (
        _scalar(
            "SELECT COUNT(*) FROM rate_limit_events "
            " WHERE bucket = 'login_fail_nick' AND key_hash = :key",
            {"key": players.hash_key("nickname", "登录甲")},
        )
        == 0
    )
    assert app_client.get("/api/me").status_code == 200

    # Same password for two users yields different per-user salts/hashes.
    assert (
        _signup(
            app_client, nickname="登录乙", steam_friend_code="72000000002"
        ).status_code
        == 200
    )
    other_hash = _scalar("SELECT password_hash FROM players WHERE nickname = '登录乙'")
    assert other_hash != stored_hash
    assert other_hash.startswith("scrypt$")

    # Withdrawn/anonymized accounts cannot log in.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE players SET status = 'withdrawn' WHERE nickname = '登录乙'")
        )
    app_client.cookies.clear()
    withdrawn = app_client.post(
        "/api/login", json={"nickname": "登录乙", "password": PASSWORD}
    )
    assert withdrawn.status_code == 401
    assert "昵称或密码错误" in withdrawn.json()["detail"]


def test_login_rate_limit_ip_and_nickname(app_client, fixed_clock):
    _create_season()
    assert _signup(app_client, nickname="限速用户").status_code == 200
    app_client.cookies.clear()

    # 10 failures from one IP -> 11th blocked with 429 even with right password.
    for _ in range(10):
        resp = app_client.post(
            "/api/login",
            json={"nickname": "限速用户", "password": "wrong-pass"},
            headers={"x-forwarded-for": "198.51.100.10"},
        )
        assert resp.status_code == 401
    blocked = app_client.post(
        "/api/login",
        json={"nickname": "限速用户", "password": PASSWORD},
        headers={"x-forwarded-for": "198.51.100.10"},
    )
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "rate_limited"

    # After 15 minutes the window expires and login works again.
    fixed_clock.advance(15 * 60 * 1000 + 1000)
    recovered = app_client.post(
        "/api/login",
        json={"nickname": "限速用户", "password": PASSWORD},
        headers={"x-forwarded-for": "198.51.100.10"},
    )
    assert recovered.status_code == 200

    # Nickname dimension: 10 failures across different IPs block the nickname.
    app_client.cookies.clear()
    for index in range(10):
        resp = app_client.post(
            "/api/login",
            json={"nickname": "限速用户", "password": "wrong-pass"},
            headers={"x-forwarded-for": f"198.51.100.{20 + index}"},
        )
        assert resp.status_code == 401
    blocked_nick = app_client.post(
        "/api/login",
        json={"nickname": "限速用户", "password": PASSWORD},
        headers={"x-forwarded-for": "198.51.100.30"},
    )
    assert blocked_nick.status_code == 429
    fixed_clock.advance(15 * 60 * 1000 + 1000)
    ok = app_client.post(
        "/api/login",
        json={"nickname": "限速用户", "password": PASSWORD},
        headers={"x-forwarded-for": "198.51.100.30"},
    )
    assert ok.status_code == 200


def test_login_ip_attempt_cap(app_client, fixed_clock, monkeypatch):
    _create_season()
    assert _signup(app_client, nickname="尝试上限").status_code == 200
    app_client.cookies.clear()
    monkeypatch.setattr(pages, "LOGIN_IP_ATTEMPT_LIMIT", 3)
    headers = {"x-forwarded-for": "198.51.100.50"}
    for _ in range(3):
        resp = app_client.post(
            "/api/login",
            json={"nickname": "尝试上限", "password": PASSWORD},
            headers=headers,
        )
        assert resp.status_code == 200
    capped = app_client.post(
        "/api/login",
        json={"nickname": "尝试上限", "password": PASSWORD},
        headers=headers,
    )
    assert capped.status_code == 429


def test_logout_deletes_current_session_and_clears_cookie(app_client, fixed_clock):
    _create_season()
    signup_resp = _signup(app_client, nickname="登出用户")
    assert signup_resp.status_code == 200
    token1 = _cookie_token(signup_resp)

    login_resp = app_client.post(
        "/api/login", json={"nickname": "登出用户", "password": PASSWORD}
    )
    assert login_resp.status_code == 200
    token2 = _cookie_token(login_resp)
    assert token2 != token1
    assert _scalar("SELECT COUNT(*) FROM player_sessions") == 2

    out = app_client.post("/api/logout")
    assert out.status_code == 200
    assert out.json() == {"ok": True}
    clear_header = out.headers.get("set-cookie", "")
    assert "player_session=" in clear_header
    assert "max-age=0" in clear_header.lower()

    # Only the current session row is removed.
    remaining = _rows("SELECT token_hash FROM player_sessions")
    assert len(remaining) == 1
    assert remaining[0]["token_hash"] == hashlib.sha256(token1.encode()).hexdigest()

    # Cleared cookie -> 401; old token2 -> 401; other token1 still valid.
    app_client.cookies.clear()
    assert app_client.get("/api/me").status_code == 401
    stale = app_client.get(
        "/api/me", headers={"cookie": f"player_session={token2}"}
    )
    assert stale.status_code == 401
    alive = app_client.get(
        "/api/me", headers={"cookie": f"player_session={token1}"}
    )
    assert alive.status_code == 200
    assert alive.json()["nickname"] == "登出用户"

    # Logout without any session -> 401.
    assert app_client.post("/api/logout").status_code == 401

    # Logging out via explicit cookie removes the remaining session.
    out2 = app_client.post(
        "/api/logout", headers={"cookie": f"player_session={token1}"}
    )
    assert out2.status_code == 200
    assert _scalar("SELECT COUNT(*) FROM player_sessions") == 0


# ---------------------------------------------------------------------------
# GET / PUT /api/me
# ---------------------------------------------------------------------------


def test_me_requires_auth(app_client, fixed_clock):
    _create_season()
    me = app_client.get("/api/me")
    assert me.status_code == 401
    assert me.json()["code"] == "unauthorized"
    put = app_client.put("/api/me", json={"mmr": 6000})
    assert put.status_code == 401


def test_put_me_updates_relations_password_and_locks_after_close(
    app_client, fixed_clock
):
    _create_season()
    assert (
        _signup(
            app_client,
            nickname="已报名对手",
            mmr=4100,
            steam_friend_code="55555666667",
        ).status_code
        == 200
    )
    target_id = _scalar("SELECT id FROM players WHERE nickname = '已报名对手'")

    assert (
        _signup(
            app_client,
            nickname="资料用户",
            allies=["11111222223"],
            rivals=["22222333334"],
        ).status_code
        == 200
    )
    my_id = _scalar("SELECT id FROM players WHERE nickname = '资料用户'")
    created_at = _scalar("SELECT created_at FROM players WHERE id = :id", {"id": my_id})

    # Partial update: only provided fields change.
    fixed_clock.advance(1000)
    resp = app_client.put(
        "/api/me",
        json={
            "mmr": 6400,
            "positions": [2, 4, 2],
            "intro": "  更新后的 介绍 ",
            "steam_friend_code": "987654321",
            "willing_captain": True,
        },
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True}
    me = app_client.get("/api/me").json()
    assert me["mmr"] == 6400
    assert me["sp"] == 64
    assert me["positions"] == [2, 4]
    assert me["intro"] == "更新后的 介绍"
    assert me["steam_friend_code"] == "987654321"
    assert me["willing_captain"] is True
    assert me["nickname"] == "资料用户"
    assert me["allies"] == ["11111222223"]
    assert me["rivals"] == ["22222333334"]
    row = _rows("SELECT * FROM players WHERE id = :id", {"id": my_id})[0]
    assert row["created_at"] == created_at
    assert row["updated_at"] == "2026-01-01T00:00:01.000000+00:00"

    # Nickname is immutable.
    rename = app_client.put("/api/me", json={"nickname": "改名"})
    assert rename.status_code == 400
    assert "不可修改" in rename.json()["detail"]
    same_name = app_client.put("/api/me", json={"nickname": "资料用户"})
    assert same_name.status_code == 200

    # Relations: provided kinds are replaced, pending targets stored with NULL id.
    rel = app_client.put(
        "/api/me",
        json={"allies": ["55555666667", "77777888889"], "rivals": []},
    )
    assert rel.status_code == 200
    assert rel.json() == {"ok": True}
    rel_rows = _rows(
        "SELECT to_player, to_steam_id, kind FROM player_relations "
        "WHERE from_player = :pid ORDER BY id",
        {"pid": my_id},
    )
    assert rel_rows[0]["to_steam_id"] == "55555666667"
    assert rel_rows[0]["to_player"] == target_id
    assert rel_rows[0]["kind"] == "ally"
    assert rel_rows[1]["to_steam_id"] == "77777888889"
    assert rel_rows[1]["to_player"] is None
    assert rel_rows[1]["kind"] == "ally"
    me = app_client.get("/api/me").json()
    assert me["allies"] == ["55555666667", "77777888889"]
    assert me["rivals"] == []

    # Only provided kind is replaced; the other is preserved.
    assert app_client.put("/api/me", json={"rivals": ["33333444445"]}).status_code == 200
    me = app_client.get("/api/me").json()
    assert me["allies"] == ["55555666667", "77777888889"]
    assert me["rivals"] == ["33333444445"]

    # Cross-kind conflict against existing relations is rejected.
    conflict = app_client.put("/api/me", json={"allies": ["33333444445"]})
    assert conflict.status_code == 400
    assert "同时" in conflict.json()["detail"]
    self_rel = app_client.put("/api/me", json={"allies": ["987654321"]})
    assert self_rel.status_code == 400
    dup_rel = app_client.put("/api/me", json={"allies": ["11111", "11111"]})
    assert dup_rel.status_code == 400
    assert "重复" in dup_rel.json()["detail"]
    bad_rel = app_client.put("/api/me", json={"allies": ["abc"]})
    assert bad_rel.status_code == 400
    assert "5–20" in bad_rel.json()["detail"]
    too_many = app_client.put(
        "/api/me", json={"allies": ["11111", "22222", "33333"]}
    )
    assert too_many.status_code == 400
    # Changing own Steam code must not collide with an effective relation code.
    steam_self = app_client.put("/api/me", json={"steam_friend_code": "33333444445"})
    assert steam_self.status_code == 400
    assert "自己" in steam_self.json()["detail"]
    steam_self2 = app_client.put(
        "/api/me",
        json={"steam_friend_code": "33333444445", "allies": []},
    )
    assert steam_self2.status_code == 400
    assert "自己" in steam_self2.json()["detail"]
    me = app_client.get("/api/me").json()
    assert me["allies"] == ["55555666667", "77777888889"]
    assert me["rivals"] == ["33333444445"]
    assert me["steam_friend_code"] == "987654321"

    # Password change requires a matching password_confirm.
    old_hash = _scalar("SELECT password_hash FROM players WHERE id = :id", {"id": my_id})
    missing_confirm = app_client.put("/api/me", json={"password": "new-pass2"})
    assert missing_confirm.status_code == 400
    assert "确认本站登录密码" in missing_confirm.json()["detail"]
    mismatch_confirm = app_client.put(
        "/api/me", json={"password": "new-pass2", "password_confirm": "other-pass"}
    )
    assert mismatch_confirm.status_code == 400
    assert "不一致" in mismatch_confirm.json()["detail"]
    confirm_only = app_client.put("/api/me", json={"password_confirm": "new-pass2"})
    assert confirm_only.status_code == 400
    assert "新的登录密码" in confirm_only.json()["detail"]
    empty_with_confirm = app_client.put(
        "/api/me", json={"password": "", "password_confirm": "new-pass2"}
    )
    assert empty_with_confirm.status_code == 400
    assert "新的登录密码" in empty_with_confirm.json()["detail"]
    assert _scalar("SELECT password_hash FROM players WHERE id = :id", {"id": my_id}) == old_hash
    changed = app_client.put(
        "/api/me", json={"password": "new-pass2", "password_confirm": "new-pass2"}
    )
    assert changed.status_code == 200
    new_hash = _scalar("SELECT password_hash FROM players WHERE id = :id", {"id": my_id})
    assert new_hash != old_hash and new_hash.startswith("scrypt$")
    old_login = app_client.post(
        "/api/login", json={"nickname": "资料用户", "password": PASSWORD}
    )
    assert old_login.status_code == 401
    new_login = app_client.post(
        "/api/login", json={"nickname": "资料用户", "password": "new-pass2"}
    )
    assert new_login.status_code == 200

    # Empty/omitted password leaves it unchanged.
    empty_pw = app_client.put("/api/me", json={"password": ""})
    assert empty_pw.status_code == 200
    empty_both = app_client.put("/api/me", json={"password": "", "password_confirm": ""})
    assert empty_both.status_code == 200
    assert (
        app_client.post(
            "/api/login", json={"nickname": "资料用户", "password": "new-pass2"}
        ).status_code
        == 200
    )
    short_pw = app_client.put(
        "/api/me", json={"password": "123", "password_confirm": "123"}
    )
    assert short_pw.status_code == 400
    assert "6" in short_pw.json()["detail"]

    # P9: initial roster lock keeps ordinary registration open and editable
    # fields open, while MMR / willing_captain lock once public.
    _close_registration("score_public")
    me_after = app_client.get("/api/me")
    assert me_after.status_code == 200
    assert me_after.json()["can_edit"] is True
    assert me_after.json()["season_status"] == "score_public"
    assert me_after.json()["mmr"] == 6400
    locked = app_client.put("/api/me", json={"mmr": 7000})
    assert locked.status_code == 409
    assert locked.json()["code"] == "state_conflict"
    assert "首轮名单已锁定" in locked.json()["detail"]
    locked_willing = app_client.put("/api/me", json={"willing_captain": False})
    assert locked_willing.status_code == 409
    assert locked_willing.json()["code"] == "state_conflict"
    locked_invalid = app_client.put("/api/me", json={"mmr": 0})
    assert locked_invalid.status_code == 400
    assert _scalar("SELECT mmr FROM players WHERE id = :id", {"id": my_id}) == 6400
    # Editable profile fields still change; unchanged MMR is accepted (form posts all).
    editable = app_client.put(
        "/api/me",
        json={"mmr": 6400, "willing_captain": True, "positions": [2, 4], "intro": "更新后"},
    )
    assert editable.status_code == 200, editable.text
    me_editable = app_client.get("/api/me").json()
    assert me_editable["positions"] == [2, 4]
    assert me_editable["intro"] == "更新后"

    new_signup = _signup(
        app_client,
        nickname="截止后新用户",
        steam_friend_code="12345678050",
        headers={"x-forwarded-for": "203.0.113.50"},
    )
    assert new_signup.status_code == 200, new_signup.text
    assert _scalar("SELECT COUNT(*) FROM players WHERE nickname = '截止后新用户'") == 1

    # Terminal seasons reject profile edits too.
    with db.write_connect() as conn:
        conn.execute(text("UPDATE seasons SET status = 'finished' WHERE id = 1"))
    ended_edit = app_client.put("/api/me", json={"intro": "终态"})
    assert ended_edit.status_code == 409


def test_me_session_expiry_and_sliding_renewal(app_client, fixed_clock):
    _create_season()
    signup = _signup(app_client, nickname="会话用户")
    assert signup.status_code == 200
    token = _cookie_token(signup)
    expires_at = fixed_clock.now_ms // 1000 + 7 * 86400
    assert _scalar("SELECT expires_at FROM player_sessions") == expires_at

    # remaining == exactly 3 days: neither GET nor PUT renews (strict < 3 days).
    fixed_clock.advance(4 * DAY_MS)
    assert app_client.get("/api/me").status_code == 200
    assert _scalar("SELECT expires_at FROM player_sessions") == expires_at
    put_boundary = app_client.put("/api/me", json={"mmr": 5001})
    assert put_boundary.status_code == 200
    assert "set-cookie" not in put_boundary.headers
    assert _scalar("SELECT expires_at FROM player_sessions") == expires_at

    # remaining == 2 days: GET still read-only, PUT renews to now + 7d + re-sends cookie.
    fixed_clock.advance(1 * DAY_MS)
    assert app_client.get("/api/me").status_code == 200
    assert _scalar("SELECT expires_at FROM player_sessions") == expires_at
    put_renew = app_client.put("/api/me", json={"mmr": 5002})
    assert put_renew.status_code == 200
    renew_header = put_renew.headers.get("set-cookie", "")
    assert "player_session=" in renew_header
    assert "max-age=604800" in renew_header.lower()
    new_expires = fixed_clock.now_ms // 1000 + 7 * 86400
    assert _scalar("SELECT expires_at FROM player_sessions") == new_expires
    assert _cookie_token(put_renew) == token

    # Still valid before renewed expiry.
    fixed_clock.advance(6 * DAY_MS)
    assert app_client.get("/api/me").status_code == 200

    # Past renewed expiry: session invalid; GET/PUT 401; password login recovers.
    fixed_clock.advance(2 * DAY_MS)
    expired = app_client.get("/api/me")
    assert expired.status_code == 401
    assert app_client.put("/api/me", json={"mmr": 5003}).status_code == 401
    relogin = app_client.post(
        "/api/login", json={"nickname": "会话用户", "password": PASSWORD}
    )
    assert relogin.status_code == 200
    assert app_client.get("/api/me").status_code == 200


# ---------------------------------------------------------------------------
# /api/home
# ---------------------------------------------------------------------------


def test_home_empty_schema_and_summary(app_client, fixed_clock, monkeypatch):
    empty = app_client.get("/api/home")
    assert empty.status_code == 200
    body = empty.json()
    assert body["season"] is None
    assert body["league_url"] is None
    assert body["signup_open"] is False
    assert body["signup_count"] == 0
    assert body["signup_players"] == []
    assert body["willing_captain_count"] == 0
    assert body["invite_required"] is False
    assert body["period"] is None
    assert body["my"] is None
    assert [todo["key"] for todo in body["todos"]] == ["login"]

    season_id = _create_season(league_url="https://example.invalid/league")
    with db.write_connect() as conn:
        period_id = int(
            conn.execute(
                text(
                    "INSERT INTO periods (season_id, period_no, status) "
                    "VALUES (:sid, 1, 'boarding') RETURNING id"
                ),
                {"sid": season_id},
            ).scalar_one()
        )

    monkeypatch.setenv("INVITE_CODE", "invite-xyz")
    body = app_client.get("/api/home").json()
    assert body["season"]["status"] == "signup"
    assert body["league_url"] == "https://example.invalid/league"
    assert body["signup_open"] is True
    assert body["invite_required"] is True
    assert body["period"]["id"] == period_id
    assert body["period"]["period_no"] == 1
    assert body["period"]["status"] == "boarding"
    assert body["period"]["boarding_count"] == 0
    assert body["period"]["roster_count"] == 0
    assert body["period"]["captains_present"] == 0
    assert [todo["key"] for todo in body["todos"]] == ["signup", "login"]
    monkeypatch.delenv("INVITE_CODE", raising=False)

    # Signup (with invite code in body) -> home shows my role & effective count.
    signed = _signup(
        app_client,
        nickname="大厅用户",
        invite_code="invite-xyz",
        willing_captain=True,
    )
    assert signed.status_code == 200
    player_id = _scalar("SELECT id FROM players WHERE nickname = '大厅用户'")
    body = app_client.get("/api/home").json()
    assert body["signup_count"] == 1
    assert body["signup_players"] == [
        {"nickname": "大厅用户", "willing_captain": True}
    ]
    assert set(body["signup_players"][0]) == {"nickname", "willing_captain"}
    assert body["willing_captain_count"] == 1
    assert body["my"]["role"] == "player"
    assert body["my"]["willing_captain"] is True
    assert body["my"]["can_edit"] is True
    assert [todo["key"] for todo in body["todos"]] == ["me"]

    # Withdrawn players are not counted as effective signups.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO players (nickname, status) VALUES ('已退出', 'withdrawn')"
            )
        )
        conn.execute(
            text(
                "INSERT INTO boardings (period_id, player_id, status, seq) "
                "VALUES (:pid, :player_id, 'on', 1)"
            ),
            {"pid": period_id, "player_id": player_id},
        )
        conn.execute(
            text(
                "INSERT INTO period_captain_presence (period_id, player_id, present) "
                "VALUES (:pid, :player_id, 1)"
            ),
            {"pid": period_id, "player_id": player_id},
        )
        conn.execute(
            text(
                "INSERT INTO period_roster "
                "  (period_id, player_id, role, slot_no, mmr, sp) "
                "VALUES (:pid, :player_id, 'pokemon', 1, 5000, 50)"
            ),
            {"pid": period_id, "player_id": player_id},
        )
    body = app_client.get("/api/home").json()
    assert body["signup_count"] == 1
    assert body["signup_players"] == [
        {"nickname": "大厅用户", "willing_captain": True}
    ]
    assert body["period"]["boarding_count"] == 1
    assert body["period"]["roster_count"] == 1
    assert body["period"]["captains_present"] == 1

    # Active elected captain -> role "captain"; closed signup -> can_edit false + vote todo.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO season_captains "
                "  (season_id, player_id, seed_no, elected_via, status) "
                "VALUES (:sid, :pid, 1, 'main', 'active')"
            ),
            {"sid": season_id, "pid": player_id},
        )
    _close_registration("captain_vote")
    body = app_client.get("/api/home").json()
    assert body["signup_open"] is True
    assert body["my"]["role"] == "captain"
    assert body["my"]["can_edit"] is True
    assert [todo["key"] for todo in body["todos"]] == ["me", "vote"]


# ---------------------------------------------------------------------------
# Rate limits on the other write endpoints + CSRF guard
# ---------------------------------------------------------------------------


def test_invite_me_and_signup_rate_limits(app_client, fixed_clock, monkeypatch):
    _create_season()

    # /api/invite without INVITE_CODE: no gate, no rate-limit budget consumed.
    monkeypatch.setattr(pages, "INVITE_IP_LIMIT", 2)
    headers_a = {"x-forwarded-for": "203.0.113.60, 198.51.100.70"}
    for _ in range(3):
        assert app_client.post("/api/invite", json={"invite": "x"}, headers=headers_a).status_code == 200

    # /api/invite with gate: per-IP limit; XFF uses the last (edge-appended) entry.
    monkeypatch.setenv("INVITE_CODE", "invite-123")
    headers_b = {"x-forwarded-for": "203.0.113.60, 198.51.100.72"}
    assert app_client.post("/api/invite", json={"invite": "invite-123"}, headers=headers_b).status_code == 200
    assert app_client.post("/api/invite", json={"invite": "invite-123"}, headers=headers_b).status_code == 200
    limited = app_client.post("/api/invite", json={"invite": "invite-123"}, headers=headers_b)
    assert limited.status_code == 429
    assert limited.json()["code"] == "rate_limited"
    other_ip = {"x-forwarded-for": "10.0.0.1, 198.51.100.73"}
    assert app_client.post("/api/invite", json={"invite": "invite-123"}, headers=other_ip).status_code == 200
    monkeypatch.delenv("INVITE_CODE", raising=False)

    # /api/signup: failures only; limit trips after configured failure count.
    monkeypatch.setattr(pages, "SIGNUP_FAIL_IP_LIMIT", 2)
    bad_ip = {"x-forwarded-for": "198.51.100.80"}
    for _ in range(2):
        resp = _signup(app_client, mmr=0, headers=bad_ip)
        assert resp.status_code == 400
    blocked = _signup(app_client, nickname="被限速", headers=bad_ip)
    assert blocked.status_code == 429
    assert _scalar("SELECT COUNT(*) FROM players") == 0
    different_ip = _signup(
        app_client, nickname="没被限速", headers={"x-forwarded-for": "198.51.100.81"}
    )
    assert different_ip.status_code == 200

    # /api/me: counted per player_id (not IP).
    monkeypatch.setattr(pages, "ME_UPDATE_PLAYER_LIMIT", 2)
    assert app_client.put("/api/me", json={"mmr": 5001}).status_code == 200
    assert app_client.put("/api/me", json={"mmr": 5002}).status_code == 200
    me_limited = app_client.put("/api/me", json={"mmr": 5003})
    assert me_limited.status_code == 429
    assert me_limited.json()["code"] == "rate_limited"


def test_write_endpoints_reject_cross_site_requests(app_client, fixed_clock):
    _create_season()
    evil = {"origin": "https://evil.invalid"}
    cross = _signup(app_client, headers=evil)
    assert cross.status_code == 403
    assert cross.json()["code"] == "forbidden"
    assert _scalar("SELECT COUNT(*) FROM players") == 0

    assert (
        app_client.post("/api/invite", json={"invite": "x"}, headers=evil).status_code
        == 403
    )
    assert (
        app_client.post(
            "/api/login", json={"nickname": "a", "password": "b"}, headers=evil
        ).status_code
        == 403
    )
    cross_site = _signup(app_client, headers={"sec-fetch-site": "cross-site"})
    assert cross_site.status_code == 403

    same_origin = _signup(
        app_client,
        headers={
            "origin": str(app_client.base_url).rstrip("/"),
            "sec-fetch-site": "same-origin",
        },
    )
    assert same_origin.status_code == 200

    # Logout/me PUT also guarded; session stays valid after rejected logout.
    assert app_client.post("/api/logout", headers=evil).status_code == 403
    assert app_client.get("/api/me").status_code == 200
    assert (
        app_client.put(
            "/api/me",
            json={"mmr": 5100},
            headers={"sec-fetch-site": "cross-site"},
        ).status_code
        == 403
    )
    assert app_client.get("/api/me").json()["mmr"] == 5000


# ---------------------------------------------------------------------------
# Session helpers (direct unit tests)
# ---------------------------------------------------------------------------


def test_session_helpers_and_cookie_flags(app_client, fixed_clock, monkeypatch):
    now_ms = fixed_clock.now_ms
    assert session.digest("abc") == hashlib.sha256(b"abc").hexdigest()
    token_a, token_b = session.make_token(), session.make_token()
    assert len(token_a) == 43 and token_a != token_b

    with db.write_connect() as conn:
        player_id = int(
            conn.execute(
                text("INSERT INTO players (nickname) VALUES ('直连用户') RETURNING id")
            ).scalar_one()
        )
        player_token = session.issue_player_session(conn, player_id)

    with db.connect() as conn:
        looked = session.lookup_player_session(conn, player_token)
        assert looked is not None
        assert looked["id"] == player_id
        assert looked["player_id"] == player_id
        assert looked["nickname"] == "直连用户"
        assert looked["session_expires_at"] == now_ms // 1000 + 7 * 86400
        assert "password_hash" not in looked
        assert session.lookup_player_session(conn, "nope") is None
        assert session.lookup_player_session(conn, None) is None

        # Remaining 5 days: touch does nothing.
        with db.write_tx(conn):
            session.touch_player_session(
                conn, player_token, now_ms=now_ms + 2 * DAY_MS
            )
        assert (
            conn.execute(
                text("SELECT expires_at FROM player_sessions WHERE player_id = :pid"),
                {"pid": player_id},
            ).scalar_one()
            == now_ms // 1000 + 7 * 86400
        )

        # Remaining 2 days: touch extends to now + 7d.
        later_ms = now_ms + 5 * DAY_MS
        with db.write_tx(conn):
            session.touch_player_session(conn, player_token, now_ms=later_ms)
        assert (
            conn.execute(
                text("SELECT expires_at FROM player_sessions WHERE player_id = :pid"),
                {"pid": player_id},
            ).scalar_one()
            == later_ms // 1000 + 7 * 86400
        )

    # Expired token is rejected.
    with db.connect() as conn:
        assert (
            session.lookup_player_session(conn, player_token, now_ms=later_ms + 7 * DAY_MS)
            is None
        )

    # Ops sessions: 12h TTL; require_ops 401 missing / 403 invalid.
    with db.write_connect() as conn:
        ops_token = session.issue_ops_session(conn)
    assert len(ops_token) == 43
    with db.connect() as conn:
        ops = session.lookup_ops_session(conn, ops_token)
        assert ops is not None
        assert ops["token_hash"] == session.digest(ops_token)
        assert ops["expires_at"] == now_ms // 1000 + 12 * 3600
        assert ops["created_at"] == "2026-01-01T00:00:00.000000+00:00"
        assert session.lookup_ops_session(conn, "bad") is None

        good_req = SimpleNamespace(cookies={session.OPS_SESSION_COOKIE: ops_token})
        assert session.require_ops(conn, good_req) is None

        with pytest.raises(HTTPException) as missing_exc:
            session.require_ops(conn, SimpleNamespace(cookies={}))
        assert missing_exc.value.status_code == 401
        assert missing_exc.value.detail["code"] == "unauthorized"

        with pytest.raises(HTTPException) as bad_exc:
            session.require_ops(
                conn,
                SimpleNamespace(cookies={session.OPS_SESSION_COOKIE: "bad-token"}),
            )
        assert bad_exc.value.status_code == 403
        assert bad_exc.value.detail["code"] == "forbidden"

    with db.connect() as conn:
        assert (
            session.lookup_ops_session(conn, ops_token) is not None
        )
    fixed_clock.advance(12 * 3600 * 1000 + 1000)
    with db.connect() as conn:
        assert session.lookup_ops_session(conn, ops_token) is None
        with pytest.raises(HTTPException) as expired_exc:
            session.require_ops(
                conn,
                SimpleNamespace(cookies={session.OPS_SESSION_COOKIE: ops_token}),
            )
        assert expired_exc.value.status_code == 403

    # Cookie helpers: HttpOnly + SameSite=Lax + Path=/; Secure only on Vercel.
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    plain = Response()
    session.set_session_cookie(plain, "player_session", "tok", 600)
    plain_header = plain.headers.get("set-cookie", "")
    assert "HttpOnly" in plain_header
    assert "SameSite=lax" in plain_header
    assert "Path=/" in plain_header
    assert "Max-Age=600" in plain_header
    assert "Secure" not in plain_header

    cleared = Response()
    session.clear_session_cookie(cleared, "player_session")
    cleared_header = cleared.headers.get("set-cookie", "")
    assert "Max-Age=0" in cleared_header
    assert "Path=/" in cleared_header

    ops_resp = Response()
    session.set_session_cookie(ops_resp, "ops_session", "tok", 600, path="/api/ops")
    assert "Path=/api/ops" in ops_resp.headers.get("set-cookie", "")

    monkeypatch.setenv("VERCEL", "1")
    secure_resp = Response()
    session.set_session_cookie(secure_resp, "player_session", "tok", 600)
    assert "Secure" in secure_resp.headers.get("set-cookie", "")
    secure_cleared = Response()
    session.clear_session_cookie(secure_cleared, "player_session")
    assert "Secure" in secure_cleared.headers.get("set-cookie", "")


def test_players_service_public_serializer_redacts_private_fields():
    row = {
        "id": 7,
        "nickname": "公开昵称",
        "mmr": 4850,
        "positions": "1,3,2",
        "intro": "介绍",
        "steam_friend_code": "999888777",
        "password_hash": "scrypt$aa$bb",
        "wechat_nick": "wx",
    }
    public = players.serialize_public_player(row)
    assert public == {
        "player_id": 7,
        "nickname": "公开昵称",
        "mmr": 4850,
        "sp": 49,
        "positions": [1, 2, 3],
        "intro": "介绍",
    }
    serialized = json.dumps(public, ensure_ascii=False)
    assert "999888777" not in serialized
    assert "scrypt" not in serialized
    assert "wx" not in serialized


# ---------------------------------------------------------------------------
# Steam-code identity: uniqueness and relation matching
# ---------------------------------------------------------------------------


def test_steam_friend_code_unique_on_signup_and_me_update(app_client, fixed_clock):
    _create_season()
    assert (
        _signup(
            app_client, nickname="甲", steam_friend_code="55555666667"
        ).status_code
        == 200
    )

    dup = _signup(
        app_client,
        nickname="乙",
        steam_friend_code="55555666667",
        headers={"x-forwarded-for": "203.0.113.61"},
    )
    assert dup.status_code == 409
    assert dup.json()["code"] == "state_conflict"
    assert dup.json()["detail"] == "该 Steam 好友代码已被其他选手使用"
    assert _scalar("SELECT COUNT(*) FROM players") == 1

    # A second player may register with a different code.
    assert (
        _signup(
            app_client,
            nickname="丙",
            steam_friend_code="55555666668",
            headers={"x-forwarded-for": "203.0.113.62"},
        ).status_code
        == 200
    )
    # /api/me cannot take another eligible player's code.
    upd = app_client.put("/api/me", json={"steam_friend_code": "55555666667"})
    assert upd.status_code == 409
    assert upd.json()["code"] == "state_conflict"
    assert upd.json()["detail"] == "该 Steam 好友代码已被其他选手使用"
    # Saving one's own current code is allowed (self excluded).
    same = app_client.put("/api/me", json={"steam_friend_code": "55555666668"})
    assert same.status_code == 200, same.text
    me = app_client.get("/api/me").json()
    assert me["steam_friend_code"] == "55555666668"

    # Withdrawn players are outside the eligible uniqueness pool.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE players SET status = 'withdrawn' WHERE nickname = '甲'")
        )
    freed = _signup(
        app_client,
        nickname="丁",
        steam_friend_code="55555666667",
        headers={"x-forwarded-for": "203.0.113.63"},
    )
    assert freed.status_code == 200, freed.text


def test_relations_match_by_steam_code_after_nickname_change(
    app_client, fixed_clock
):
    _create_season()
    assert (
        _signup(
            app_client, nickname="选手A", steam_friend_code="60000000001"
        ).status_code
        == 200
    )
    a_id = int(_scalar("SELECT id FROM players WHERE nickname = '选手A'"))
    assert (
        _signup(
            app_client, nickname="选手B", steam_friend_code="60000000002"
        ).status_code
        == 200
    )
    b_id = int(_scalar("SELECT id FROM players WHERE nickname = '选手B'"))

    # Target's nickname changes before the filler submits; matching is by code.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE players SET nickname = '选手B改名' WHERE id = :id"),
            {"id": b_id},
        )

    resp = _signup(
        app_client,
        nickname="选手C",
        steam_friend_code="60000000003",
        allies=["60000000002"],
        rivals=["60000000001"],
    )
    assert resp.status_code == 200, resp.text
    c_id = int(_scalar("SELECT id FROM players WHERE nickname = '选手C'"))
    rel_rows = _rows(
        "SELECT to_player, to_steam_id, kind FROM player_relations "
        "WHERE from_player = :pid ORDER BY id",
        {"pid": c_id},
    )
    assert rel_rows == [
        {"to_player": b_id, "to_steam_id": "60000000002", "kind": "ally"},
        {"to_player": a_id, "to_steam_id": "60000000001", "kind": "rival"},
    ]

    # Nicknames are no longer accepted as relation targets.
    bad_nick = _signup(
        app_client,
        nickname="选手D",
        steam_friend_code="60000000004",
        allies=["选手A"],
        headers={"x-forwarded-for": "203.0.113.64"},
    )
    assert bad_nick.status_code == 400
    assert "5–20" in bad_nick.json()["detail"]

    # /api/me exposes the caller's own entered codes; public home never does.
    me = app_client.get("/api/me").json()
    assert me["steam_friend_code"] == "60000000003"
    assert me["allies"] == ["60000000002"]
    assert me["rivals"] == ["60000000001"]
    home = app_client.get("/api/home")
    assert home.status_code == 200
    for code in ("60000000001", "60000000002", "60000000003"):
        assert code not in home.text


def test_me_relation_details_show_registered_nicknames(app_client, fixed_clock):
    _create_season()
    a_resp = _signup(
        app_client,
        nickname="选手A",
        steam_friend_code="61000000001",
        allies=["61000000002", "61000000009"],
        rivals=["61000000003"],
    )
    assert a_resp.status_code == 200, a_resp.text
    a_token = _cookie_token(a_resp)
    a_id = int(_scalar("SELECT id FROM players WHERE nickname = '选手A'"))

    # Before targets register: only codes, nickname null.
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, a_token, path="/")
    me = app_client.get("/api/me").json()
    assert me["allies"] == ["61000000002", "61000000009"]
    assert me["rivals"] == ["61000000003"]
    assert me["allies_detail"] == [
        {"steam_friend_code": "61000000002", "nickname": None},
        {"steam_friend_code": "61000000009", "nickname": None},
    ]
    assert me["rivals_detail"] == [
        {"steam_friend_code": "61000000003", "nickname": None}
    ]

    # Targets register later; A's stored relation rows still have NULL to_player
    # until close, but /api/me resolves current registered nicknames dynamically.
    b_resp = _signup(
        app_client, nickname="选手B", steam_friend_code="61000000002"
    )
    assert b_resp.status_code == 200, b_resp.text
    c_resp = _signup(
        app_client, nickname="选手C", steam_friend_code="61000000003"
    )
    assert c_resp.status_code == 200, c_resp.text
    c_id = int(_scalar("SELECT id FROM players WHERE nickname = '选手C'"))
    assert _rows(
        "SELECT to_player FROM player_relations WHERE from_player = :pid ORDER BY id",
        {"pid": a_id},
    ) == [{"to_player": None}, {"to_player": None}, {"to_player": None}]

    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, a_token, path="/")
    me = app_client.get("/api/me").json()
    assert me["allies_detail"] == [
        {"steam_friend_code": "61000000002", "nickname": "选手B"},
        {"steam_friend_code": "61000000009", "nickname": None},
    ]
    assert me["rivals_detail"] == [
        {"steam_friend_code": "61000000003", "nickname": "选手C"}
    ]

    # Nickname change is reflected; anonymized/withdrawn target hides nickname.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE players SET nickname = '选手B改名' WHERE nickname = '选手B'")
        )
        conn.execute(
            text(
                "UPDATE players SET status = 'withdrawn', anonymized_at = :now, "
                "       nickname = '已删除-测试' WHERE id = :id"
            ),
            {"now": "2026-01-02T00:00:00.000000+00:00", "id": c_id},
        )
    me = app_client.get("/api/me").json()
    assert me["allies_detail"][0] == {
        "steam_friend_code": "61000000002",
        "nickname": "选手B改名",
    }
    assert me["rivals_detail"] == [
        {"steam_friend_code": "61000000003", "nickname": None}
    ]
