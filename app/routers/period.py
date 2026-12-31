"""Period roster routes (P2-A / P9.1).

Routes are declared without the ``/api`` prefix; :mod:`app.main` registers
this router under ``/api`` (same convention as :mod:`app.routers.season`):

- ``GET  /api/period``              — public period state (see
  :mod:`app.services.period` for the full payload contract)
- ``POST /api/period/board``        — registered pokemon joins the boarding list (boarding)
- ``POST /api/period/leave``        — queued pokemon 下车 (boarding only)
- ``POST /api/period/jump``         — seated captain or top-16 pokemon 跳车 (boarding)
- ``POST /api/period/depart``       — formal / substitute captain present=1
- ``POST /api/period/undepart``     — pre-launch withdrawal / non-seated substitute
- ``POST /api/period/clear``        — 2/4 seated captains (boarding -> idle)
- ``POST /api/period/start-draft``  — same-version 4/4 confirm (boarding -> drafting, body
  ``{period_id, draft_epoch}`` required)

The retired ``/period/close`` and ``/period/reopen`` routes deliberately no
longer exist (P9.1).

Every write endpoint requires a logged-in eligible player session
(``session.require_player`` -> 401), enforces same-origin, and applies the
per-player write rate limit (5 requests / 2 seconds, shared by all
``/api/period/*`` write actions -> 429 ``rate_limited``).  The rate-limit
attempt is committed before the state mutation so failed/conflicting clicks
still count; the state mutation then runs in its own write transaction which
locks the ``periods`` row (PostgreSQL ``FOR UPDATE`` / SQLite
``BEGIN IMMEDIATE``) and re-validates the state.  Sliding session renewal
only happens inside successful write transactions.

Success responses are the public state payload plus
``{"ok": true, "action": "<verb>", "changed": bool}`` so clients can update
the page without a follow-up GET.  Errors use the shared
``{"detail": "...", "code": "..."}`` envelope.
"""
from __future__ import annotations

from typing import Any, Callable

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy.engine import Connection

from app import clock, db, session
from app.services import period as period_service
from app.services import players

router = APIRouter(tags=["period"])

#: ``/api/period/*`` write actions: 5 requests / 2 seconds per player.
PERIOD_WRITE_LIMIT = 5
PERIOD_WRITE_WINDOW_MS = 2000
PERIOD_WRITE_BUCKET = "period_write_player"


def _error(status_code: int, detail: str, code: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"detail": detail, "code": code})


def _run_write(
    request: Request,
    action: Callable[[Connection, int, int], dict[str, Any]],
) -> dict[str, Any]:
    """Shared write pipeline: origin check, session, rate limit, locked tx."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    token = request.cookies.get(session.PLAYER_SESSION_COOKIE)
    with db.connect() as conn:
        viewer = session.require_player(conn, request)
        player_id = int(viewer["id"])
        player_key = players.hash_key("player", player_id)
        # Commit the rate-limit attempt separately so conflicted clicks count.
        with db.write_tx(conn):
            if players.rate_limit_check(
                conn,
                PERIOD_WRITE_BUCKET,
                player_key,
                limit=PERIOD_WRITE_LIMIT,
                window_ms=PERIOD_WRITE_WINDOW_MS,
                now_ms=now_ms,
            ):
                raise _error(429, "操作过于频繁，请稍后再试", "rate_limited")
        with db.write_tx(conn):
            # 传 None：动作在取到写锁后按实际时刻读取 clock（保留测试时钟注入）。
            result = action(conn, player_id, None)
            session.touch_player_session(conn, token, now_ms=clock.now_ms())
            return result


@router.get("/period")
def get_period_endpoint(request: Request) -> dict[str, Any]:
    """Public period state; viewer-specific fields come from the session."""
    now_ms = clock.now_ms()
    with db.connect() as conn:
        viewer = session.optional_player(conn, request)
        viewer_id = int(viewer["id"]) if viewer is not None else None
        return period_service.get_period_state(
            conn, viewer_player_id=viewer_id, now_ms=now_ms
        )


@router.post("/period/board")
def post_board_endpoint(request: Request) -> dict[str, Any]:
    return _run_write(request, period_service.board)


@router.post("/period/leave")
def post_leave_endpoint(request: Request) -> dict[str, Any]:
    return _run_write(request, period_service.leave)


@router.post("/period/jump")
def post_jump_endpoint(request: Request) -> dict[str, Any]:
    return _run_write(request, period_service.jump)


@router.post("/period/depart")
def post_depart_endpoint(request: Request) -> dict[str, Any]:
    return _run_write(request, period_service.depart)


@router.post("/period/undepart")
def post_undepart_endpoint(request: Request) -> dict[str, Any]:
    return _run_write(request, period_service.undepart)


@router.post("/period/clear")
def post_clear_endpoint(request: Request) -> dict[str, Any]:
    return _run_write(request, period_service.clear_period)


async def _read_optional_json(request: Request) -> Any:
    """Read JSON body without turning missing/invalid JSON into a 422."""
    raw = await request.body()
    if not raw:
        return None
    try:
        import json

        return json.loads(raw)
    except (TypeError, ValueError):
        return None


@router.post("/period/start-draft")
async def post_start_draft_endpoint(request: Request) -> dict[str, Any]:
    payload = await _read_optional_json(request)

    def _action(conn: Connection, player_id: int, now_ms: int | None) -> dict[str, Any]:
        return period_service.start_draft(
            conn, player_id, now_ms, payload=payload
        )

    return _run_write(request, _action)
