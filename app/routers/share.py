"""Public share-data routes (FR-13.5): poster + personal stats card.

Routes are declared without the ``/api`` prefix; :mod:`app.main` registers
this router under ``/api``.  Both endpoints are read-only GETs and apply the
public privacy whitelist (nicknames + public event data only).
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app import db
from app.services import share as share_service

router = APIRouter(tags=["share"])


@router.get("/share/poster")
def get_share_poster_endpoint(period: str = "all") -> dict[str, Any]:
    """Official poster data for a settled period (default: latest settled)."""
    with db.connect() as conn:
        return share_service.get_share_poster(conn, period=period)


@router.get("/share/card/{player_id}")
def get_share_card_endpoint(
    player_id: int, period: str = "all"
) -> dict[str, Any]:
    """Personal stats card data (official settled snapshot)."""
    with db.connect() as conn:
        return share_service.get_share_card(
            conn, player_id=player_id, period=period
        )
