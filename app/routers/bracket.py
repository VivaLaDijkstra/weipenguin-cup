"""Public bracket/standings/grudges routes.

P1-C grudge board and P3-A/P3-B bracket read model implemented here;
standings/report/honors routes arrive with later phases.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from sqlalchemy import text

from app import db
from app.services import bracket as bracket_service
from app.services import players, relations

router = APIRouter(tags=["bracket"])


@router.get("/bracket")
def get_bracket(period: str | None = None) -> dict[str, Any]:
    """Public bracket: teams + SP, three BT pairing schemes, matches/results.

    ``period`` omitted/``all`` selects the latest period; a positive integer
    selects that ``period_no`` in the latest season (read-only archive when
    it is not the current/latest period).
    """
    with db.connect() as conn:
        return bracket_service.get_bracket_payload(conn, period=period)


@router.get("/grudges")
def get_grudges() -> dict[str, Any]:
    """Public established grudge/bond board (never one-way raw relations)."""
    with db.connect() as conn:
        season = players.latest_season(conn)
        if season is None:
            return {
                "status": None,
                "settled_periods": 0,
                "grudges": [],
                "bonds": [],
            }
        sid = int(season["id"])
        settled_periods = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM periods "
                    " WHERE season_id = :sid AND status = 'settled'"
                ),
                {"sid": sid},
            ).scalar_one()
        )
        rel_rows = conn.execute(
            text(
                "SELECT r.id, r.kind, r.origin, r.a_fill, r.b_fill, "
                "       r.player_a, r.player_b, "
                "       pa.nickname AS player_a_nickname, "
                "       pb.nickname AS player_b_nickname "
                "  FROM season_relations r "
                "  JOIN players pa ON pa.id = r.player_a "
                "  JOIN players pb ON pb.id = r.player_b "
                " WHERE r.season_id = :sid "
                " ORDER BY r.id"
            ),
            {"sid": sid},
        ).mappings().all()
        enc_rows = conn.execute(
            text(
                "SELECT e.relation_id, e.match_id, p.period_no, "
                "       e.winner_id AS winner_player_id, "
                "       e.loser_id AS loser_player_id, "
                "       pw.nickname AS winner_nickname "
                "  FROM encounters e "
                "  JOIN periods p ON p.id = e.period_id "
                "  JOIN players pw ON pw.id = e.winner_id "
                " WHERE e.season_id = :sid AND p.status = 'settled' "
                " ORDER BY p.period_no, e.match_id, e.id"
            ),
            {"sid": sid},
        ).mappings().all()
    board = relations.build_grudge_board(
        [dict(r) for r in rel_rows],
        [dict(e) for e in enc_rows],
        settled_periods,
    )
    return {"status": season["status"], **board}
