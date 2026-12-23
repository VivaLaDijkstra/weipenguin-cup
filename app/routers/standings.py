"""Public standings route (``GET /api/standings``).

Routes are declared without the ``/api`` prefix; :mod:`app.main` registers
this router under ``/api``.  Query parameters: ``period=all|N`` (default
``all``) and optional ``track=captain|pokemon`` for the track sub-ranking.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter

from app import db
from app.services import honors as honors_service
from app.services import standings as standings_service

router = APIRouter(tags=["standings"])


@router.get("/standings")
def get_standings_endpoint(
    period: str = "all", track: str | None = None
) -> dict[str, Any]:
    """Combined leaderboard (provisional when current period has results)."""
    with db.connect() as conn:
        payload = standings_service.get_standings(conn, period=period, track=track)
        _attach_honor_markers(conn, payload)
        return payload


def _attach_honor_markers(conn, payload: dict[str, Any]) -> None:
    """Attach the current formal honor names to each row (FR-13.2).

    ``GET /api/honors`` and standings share the same ledger source; this only
    decorates rows with ``[{code, name}]`` for the latest settled state in the
    requested period scope (``all`` = latest settled period).  Provisional
    periods and unsettled scopes therefore never produce markers.
    """
    rows = payload.get("rows") or []
    if not rows:
        return
    period_filter = payload.get("period_filter", "all")
    honors_payload = honors_service.get_honors(
        conn,
        period="all" if period_filter == "all" else str(period_filter),
    )
    markers: dict[int, list[dict[str, str]]] = {}
    seen: dict[int, set[str]] = {}
    for honor in honors_payload.get("honors") or []:
        if not isinstance(honor, dict) or honor.get("vacant"):
            continue
        code = honor.get("code")
        name = honor.get("name")
        if not code or not name:
            continue
        for player in honor.get("players") or []:
            if not isinstance(player, dict):
                continue
            pid_raw = player.get("player_id")
            if pid_raw is None:
                continue
            try:
                pid = int(pid_raw)
            except (TypeError, ValueError):
                continue
            codes = seen.setdefault(pid, set())
            if code in codes:
                continue
            codes.add(code)
            markers.setdefault(pid, []).append({"code": code, "name": name})
    for row in rows:
        try:
            pid = int(row.get("player_id"))
        except (TypeError, ValueError):
            row["honors"] = []
            continue
        row["honors"] = list(markers.get(pid, []))
