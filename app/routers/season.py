"""Season / scoreboard / captain-vote routes (P1-D + season state).

Routes are declared without the ``/api`` prefix; :mod:`app.main` registers
this router under ``/api``:

- ``GET /api/season``      — season stage, timeline, lock state, my role
- ``GET /api/scoreboard``  — published score list (privacy-safe) + my reports
- ``GET /api/vote``        — candidates, live votes/ranking, my ballot
- ``PUT /api/vote``        — whole-ballot overwrite (0–4 distinct candidates)

The three GET routes first check the 24h lazy lock in read-only mode and
persist ``score_public → score_locked`` inside a write transaction only when
the window has elapsed.  ``PUT /api/vote`` requires a player session, enforces
same-origin, writes inside one transaction and renews the session only when its
remaining TTL is below 3 days.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from app import clock, db, session
from app.services import players
from app.services import season as season_service

router = APIRouter(tags=["season"])


def _error(status_code: int, detail: str, code: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"detail": detail, "code": code})


def _require_json_object(payload: Any) -> dict[str, Any]:
    if payload is None:
        raise _error(400, "请求体不能为空", "validation_error")
    if not isinstance(payload, dict):
        raise _error(400, "请求体必须是 JSON 对象", "validation_error")
    return payload


def _read_payload(request: Request, build) -> dict[str, Any]:
    """Resolve optional viewer, apply the lazy lock, then build the payload."""
    now_ms = clock.now_ms()
    with db.connect() as conn:
        viewer = session.optional_player(conn, request)
        viewer_id = viewer.get("player_id") if viewer else None
        if season_service.is_lazy_lock_due(conn, now_ms=now_ms):
            with db.write_tx(conn) as tx:
                season_service.lock_if_due(tx, now_ms=now_ms)
        return build(conn, viewer_id, now_ms)


@router.get("/season")
def get_season_endpoint(request: Request) -> dict[str, Any]:
    return _read_payload(
        request,
        lambda conn, viewer_id, now_ms: season_service.get_state(
            conn, viewer_player_id=viewer_id, now_ms=now_ms
        ),
    )


@router.get("/scoreboard")
def get_scoreboard_endpoint(request: Request) -> dict[str, Any]:
    return _read_payload(
        request,
        lambda conn, viewer_id, now_ms: season_service.get_scoreboard(
            conn, viewer_player_id=viewer_id, request=request, now_ms=now_ms
        ),
    )


@router.get("/vote")
def get_vote_endpoint(request: Request) -> dict[str, Any]:
    return _read_payload(
        request,
        lambda conn, viewer_id, now_ms: season_service.get_vote(
            conn, viewer_player_id=viewer_id, now_ms=now_ms
        ),
    )


@router.put("/vote")
def put_vote_endpoint(request: Request, payload: Any = Body(default=None)) -> dict[str, Any]:
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    now_ms = clock.now_ms()
    token = request.cookies.get(session.PLAYER_SESSION_COOKIE)
    with db.write_connect() as conn:
        viewer = session.require_player(conn, request)
        result = season_service.submit_vote(
            conn, viewer["player_id"], data.get("candidate_ids"), now_ms=now_ms
        )
        session.touch_player_session(conn, token, now_ms=now_ms)
    return result
