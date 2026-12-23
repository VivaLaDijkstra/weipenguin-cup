"""Player / ops session helpers shared by all routers.

Cookies
-------
- ``player_session``: 43-char URL-safe token, stored as sha256 hex in
  ``player_sessions`` (``expires_at`` epoch seconds, 7-day TTL).  Sliding
  renewal: only when the remaining TTL is < 3 days does a **write** endpoint
  extend ``expires_at`` to ``now + 7d`` and re-send the cookie.  Read-only
  polling (GET) never writes to the DB.
- ``ops_session``: 43-char URL-safe token, sha256 hex in ``ops_sessions``
  (12-hour TTL).  Ops routers use ``Path=/api/ops``.
- ``invite``: invite-code gate cookie (set by ``POST /api/invite``).

Write helpers (``issue_*_session``, ``touch_player_session``) execute plain
SQL on the given connection: callers must run them inside
``app.db.write_tx`` / ``app.db.write_connect`` so they commit atomically with
the surrounding write.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timezone

from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import clock, config

PLAYER_SESSION_COOKIE = "player_session"
OPS_SESSION_COOKIE = "ops_session"
INVITE_COOKIE = "invite"

PLAYER_SESSION_TTL_SECONDS = 7 * 24 * 60 * 60
#: Renew only when remaining TTL is strictly below this many seconds (3 days).
PLAYER_SESSION_RENEW_WINDOW_SECONDS = 3 * 24 * 60 * 60
OPS_SESSION_TTL_SECONDS = 12 * 60 * 60
INVITE_COOKIE_TTL_SECONDS = 7 * 24 * 60 * 60

#: Token entropy: 32 random bytes -> 43 URL-safe characters.
_TOKEN_BYTES = 32


def _error(status_code: int, detail: str, code: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"detail": detail, "code": code})


def digest(token: str) -> str:
    """sha256 hex digest of a raw session token (what the DB stores)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def make_token() -> str:
    """Generate a fresh opaque session token (43 URL-safe characters)."""
    return secrets.token_urlsafe(_TOKEN_BYTES)


def _now_ms(now_ms: int | None) -> int:
    return clock.now_ms() if now_ms is None else int(now_ms)


def _now_seconds(now_ms: int | None = None) -> int:
    return _now_ms(now_ms) // 1000


def _iso_from_ms(ms: int) -> str:
    """UTC ISO8601 text identical in shape to :func:`app.clock.db_now`."""
    seconds, millis = divmod(int(ms), 1000)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(microsecond=millis * 1000)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


# ---------------------------------------------------------------------------
# Player sessions
# ---------------------------------------------------------------------------

_PLAYER_SESSION_SQL = """
SELECT ps.token_hash        AS session_token_hash,
       ps.expires_at        AS session_expires_at,
       p.id, p.nickname, p.mmr, p.positions, p.intro,
       p.steam_friend_code, p.willing_captain, p.status,
       p.anonymized_at, p.created_at, p.updated_at
  FROM player_sessions ps
  JOIN players p ON p.id = ps.player_id
 WHERE ps.token_hash = :token_hash
"""


def issue_player_session(conn: Connection, player_id: int, now_ms: int | None = None) -> str:
    """Insert a ``player_sessions`` row (7-day TTL) and return the raw token.

    Must be called inside a write transaction.  Only the sha256 digest of the
    token is persisted.
    """
    token = make_token()
    now_sec = _now_seconds(now_ms)
    expires_at = now_sec + PLAYER_SESSION_TTL_SECONDS
    conn.execute(
        text(
            "INSERT INTO player_sessions (token_hash, player_id, expires_at) "
            "VALUES (:token_hash, :player_id, :expires_at)"
        ),
        {
            "token_hash": digest(token),
            "player_id": int(player_id),
            "expires_at": int(expires_at),
        },
    )
    return token


def lookup_player_session(
    conn: Connection, token: str | None, now_ms: int | None = None
) -> dict | None:
    """Return the player row (plus session metadata) for a valid token.

    Expired sessions and players in a non-participating state
    (``status NOT IN ('registered','active')`` or anonymized) yield ``None``.
    Never returns ``password_hash`` or other secret columns.
    """
    if not token or not isinstance(token, str):
        return None
    row = conn.execute(
        text(_PLAYER_SESSION_SQL), {"token_hash": digest(token)}
    ).mappings().first()
    if row is None:
        return None
    data = dict(row)
    now_sec = _now_seconds(now_ms)
    if int(data["session_expires_at"]) <= now_sec:
        return None
    if data.get("status") not in ("registered", "active"):
        return None
    if data.get("anonymized_at") not in (None, ""):
        return None
    data.pop("anonymized_at", None)
    data["player_id"] = data["id"]
    return data


def optional_player(conn: Connection, request: Request) -> dict | None:
    """Return the logged-in player dict from the ``player_session`` cookie, if any."""
    token = request.cookies.get(PLAYER_SESSION_COOKIE)
    return lookup_player_session(conn, token)


def require_player(conn: Connection, request: Request) -> dict:
    """Return the logged-in player dict, or raise 401 (Chinese detail)."""
    player = optional_player(conn, request)
    if player is None:
        raise _error(401, "请先登录（未登录或登录已过期）", "unauthorized")
    return player


def touch_player_session(conn: Connection, token: str | None, now_ms: int | None = None) -> None:
    """Sliding renewal: extend an unexpired session to ``now + 7d`` only when
    its remaining TTL is < 3 days.

    Call only from write endpoints (never from read-only GET polling).  Must be
    called inside a write transaction.
    """
    if not token or not isinstance(token, str):
        return
    now_sec = _now_seconds(now_ms)
    renew_before = now_sec + PLAYER_SESSION_RENEW_WINDOW_SECONDS
    new_expires = now_sec + PLAYER_SESSION_TTL_SECONDS
    conn.execute(
        text(
            "UPDATE player_sessions "
            "   SET expires_at = :new_expires "
            " WHERE token_hash = :token_hash "
            "   AND expires_at > :now_sec "
            "   AND expires_at < :renew_before"
        ),
        {
            "new_expires": int(new_expires),
            "token_hash": digest(token),
            "now_sec": int(now_sec),
            "renew_before": int(renew_before),
        },
    )


# ---------------------------------------------------------------------------
# Ops sessions
# ---------------------------------------------------------------------------


def issue_ops_session(conn: Connection, now_ms: int | None = None) -> str:
    """Insert an ``ops_sessions`` row (12-hour TTL) and return the raw token.

    Must be called inside a write transaction.
    """
    token = make_token()
    now_ms_value = _now_ms(now_ms)
    now_sec = now_ms_value // 1000
    conn.execute(
        text(
            "INSERT INTO ops_sessions (token_hash, expires_at, created_at) "
            "VALUES (:token_hash, :expires_at, :created_at)"
        ),
        {
            "token_hash": digest(token),
            "expires_at": int(now_sec + OPS_SESSION_TTL_SECONDS),
            "created_at": _iso_from_ms(now_ms_value),
        },
    )
    return token


def lookup_ops_session(conn: Connection, token: str | None) -> dict | None:
    """Return the ops session row for a valid (non-expired) token, else ``None``."""
    if not token or not isinstance(token, str):
        return None
    row = conn.execute(
        text(
            "SELECT token_hash, expires_at, created_at "
            "  FROM ops_sessions WHERE token_hash = :token_hash"
        ),
        {"token_hash": digest(token)},
    ).mappings().first()
    if row is None:
        return None
    data = dict(row)
    if int(data["expires_at"]) <= _now_seconds():
        return None
    return data


def require_ops(conn: Connection, request: Request) -> None:
    """Require a valid ``ops_session`` cookie.

    Missing cookie -> 401; unknown/expired session -> 403.
    """
    token = request.cookies.get(OPS_SESSION_COOKIE)
    if not token:
        raise _error(401, "请先登录运营台", "unauthorized")
    if lookup_ops_session(conn, token) is None:
        raise _error(403, "运营登录已失效，请重新登录", "forbidden")


# ---------------------------------------------------------------------------
# Cookie helpers
# ---------------------------------------------------------------------------


def _cookie_secure() -> bool:
    """``Secure`` on Vercel deployments (HTTPS); plain HTTP locally/tests."""
    return bool(config.env("VERCEL") or config.env("VERCEL_ENV"))


def set_session_cookie(
    response,
    name: str,
    token: str,
    max_age_seconds: int,
    path: str = "/",
) -> None:
    """Set an HttpOnly, SameSite=Lax cookie (Secure on Vercel)."""
    response.set_cookie(
        key=name,
        value=token,
        max_age=int(max_age_seconds),
        path=path,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(),
    )


def clear_session_cookie(response, name: str, path: str = "/") -> None:
    """Expire and remove a session cookie with matching attributes."""
    response.delete_cookie(
        key=name,
        path=path,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(),
    )


def invite_matches(provided: str | None, expected: str) -> bool:
    """Constant-time invite-code comparison (after trimming whitespace)."""
    if not isinstance(provided, str):
        return False
    return hmac.compare_digest(
        provided.strip().encode("utf-8"), expected.strip().encode("utf-8")
    )
