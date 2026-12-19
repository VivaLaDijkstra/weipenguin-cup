import hashlib
import secrets
import time

from fastapi import Request, Response
from sqlalchemy import Connection, text

COOKIE = "player_session"
MAX_AGE = 7 * 24 * 3600


def current_player(request: Request, conn: Connection):
    token = request.cookies.get(COOKIE, "")
    if len(token) != 43:
        return None
    row = (
        conn.execute(
            text("""
        SELECT p.id, p.nickname, p.is_candidate
        FROM player_sessions s JOIN players p ON p.id = s.player_id
        WHERE s.token_hash = :digest AND s.expires_at > :now
          AND p.status IN ('registered', 'active')
    """),
            {"digest": _digest(token), "now": int(time.time())},
        )
        .mappings()
        .first()
    )
    return dict(row) if row else None


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def issue_session(conn: Connection, response: Response, player_id: int, secure: bool):
    token = secrets.token_urlsafe(32)
    conn.execute(
        text("""
        INSERT INTO player_sessions (token_hash, player_id, expires_at)
        VALUES (:digest, :player, :expires)
    """),
        {"digest": _digest(token), "player": player_id, "expires": int(time.time()) + MAX_AGE},
    )
    response.set_cookie(
        COOKIE, token, max_age=MAX_AGE, httponly=True, secure=secure, samesite="lax"
    )
