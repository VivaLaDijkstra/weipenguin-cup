"""Public standings route (``GET /api/standings``).

Routes are declared without the ``/api`` prefix; :mod:`app.main` registers
this router under ``/api``.  Query parameters: ``period=all|N`` (default
``all``) and optional ``track=captain|pokemon`` for the track sub-ranking.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app import db
from app.services import standings as standings_service

router = APIRouter(tags=["standings"])


@router.get("/standings")
def get_standings_endpoint(
    period: str = "all", track: str | None = None
) -> dict[str, Any]:
    """Combined leaderboard (provisional when current period has results)."""
    with db.connect() as conn:
        return standings_service.get_standings(conn, period=period, track=track)
