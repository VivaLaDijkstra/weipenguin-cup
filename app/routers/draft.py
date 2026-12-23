"""Draft routes (P2-B + P2-C).

Routes are declared without the ``/api`` prefix; :mod:`app.main` registers
this router under ``/api`` (same convention as :mod:`app.routers.period`):

- ``GET  /api/draft``       — public draft state (optional session viewer);
  read-only except for the lazy timeout advance when the current hand is
  strictly past ``turn_void_at_ms`` (dev-plan §5.2 fast path)
- ``POST /api/draft/pick``  — current-turn captain picks a pokemon:
  ``{pick_no, player_id, version}`` -> latest GET-shaped state plus
  ``{"ok": true, "action": "pick", "changed": true}``

``POST /api/draft/pick`` requires a logged-in eligible player session
(``session.require_player`` -> 401), enforces same-origin, and applies the
per-player write rate limit (5 requests / 2 seconds, bucket
``draft_pick_player`` -> 429 ``rate_limited``).  The rate-limit attempt commits
before the state mutation so conflicted clicks still count; the pick itself
runs in its own write transaction which locks the season/period/draft_state
rows and re-validates everything.  Sliding session renewal only happens inside
successful write transactions (GET polling never writes the session).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from app import clock, db, session
from app.services import draft as draft_service
from app.services import players

router = APIRouter(tags=["draft"])

#: ``POST /api/draft/pick``: 5 requests / 2 seconds per player (shared bucket).
DRAFT_WRITE_LIMIT = 5
DRAFT_WRITE_WINDOW_MS = 2000
DRAFT_WRITE_BUCKET = "draft_pick_player"


def _error(status_code: int, detail: str, code: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"detail": detail, "code": code})


@router.get("/draft")
def get_draft_endpoint(request: Request) -> dict[str, Any]:
    """Public draft state; viewer-specific fields come from the optional session."""
    now_ms = clock.now_ms()
    with db.connect() as conn:
        viewer = session.optional_player(conn, request)
        viewer_id = int(viewer["id"]) if viewer is not None else None
        return draft_service.get_draft_state(
            conn, viewer_player_id=viewer_id, now_ms=now_ms
        )


@router.post("/draft/pick")
def post_pick_endpoint(
    request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Current captain picks; validates lock + version + rate limit."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    token = request.cookies.get(session.PLAYER_SESSION_COOKIE)
    with db.connect() as conn:
        viewer = session.require_player(conn, request)
        player_id = int(viewer["id"])
        player_key = players.hash_key("player", player_id)
        # Commit the rate-limit attempt separately so conflicted picks count.
        with db.write_tx(conn):
            if players.rate_limit_check(
                conn,
                DRAFT_WRITE_BUCKET,
                player_key,
                limit=DRAFT_WRITE_LIMIT,
                window_ms=DRAFT_WRITE_WINDOW_MS,
                now_ms=now_ms,
            ):
                raise _error(429, "操作过于频繁，请稍后再试", "rate_limited")
        with db.write_tx(conn):
            # 取到写锁后按实际时刻推进/落库（测试时钟注入保持一致）。
            locked_now_ms = clock.now_ms()
            # Lazy timeout advance runs before payload validation and must
            # persist even when the pick itself is rejected (e.g. 409 voided
            # for a late request), hence commit-on-advance below.
            advanced = draft_service.advance_if_due(conn, now_ms=locked_now_ms)
            pending_error: HTTPException | None = None
            try:
                result = draft_service.pick(
                    conn, player_id, payload, now_ms=locked_now_ms
                )
            except HTTPException as exc:
                if not advanced:
                    raise
                pending_error = exc
            else:
                session.touch_player_session(conn, token, now_ms=locked_now_ms)
                return result
        if pending_error is not None:
            raise pending_error
        raise _error(500, "服务器内部错误", "internal_error")  # pragma: no cover
