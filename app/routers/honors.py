"""Public honors & hall-of-fame route (``GET /api/honors``).

Routes are declared without the ``/api`` prefix; :mod:`app.main` registers
this router under ``/api``.  Query parameter: ``period=all|N`` (default
``all`` = current/latest settled period).  Public read-only: no write routes.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app import db
from app.services import honors as honors_service

router = APIRouter(tags=["honors"])


@router.get("/honors")
def get_honors_endpoint(period: str = "all") -> dict[str, Any]:
    """Flowing honors (with per-period history) + season hall of fame."""
    with db.connect() as conn:
        return honors_service.get_honors(conn, period=period)
