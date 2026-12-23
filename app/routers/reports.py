"""Public single-match report route (``GET /api/reports/{match_id}``).

Routes are declared without the ``/api`` prefix; :mod:`app.main` registers
this router under ``/api``.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app import db
from app.services import reporting as reporting_service

router = APIRouter(tags=["reports"])


@router.get("/reports/{match_id}")
def get_report_endpoint(match_id: int) -> dict[str, Any]:
    """Single-match report (provisional or official; 404 when absent/void)."""
    with db.connect() as conn:
        return reporting_service.get_match_report(conn, match_id)
