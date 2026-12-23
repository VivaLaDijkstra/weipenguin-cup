"""Shared query contract for 微企鹅杯 S1.

All functions take a SQLAlchemy ``Connection`` (see :mod:`app.db`) plus ids and
are the single source of truth for the definitions frozen in
``docs/implementation-contract.md`` §1. Downstream services must reuse these
instead of re-implementing the predicates.

Return shapes
-------------
- ``eligible_registered_players`` / ``eligible_captain_candidates`` /
  ``active_period_players`` / ``acting_captains`` return ``list[dict]`` rows
  (deterministically ordered; only public player columns are selected).
- ``members`` returns ``set[int]`` of player ids.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

#: Public player columns safe to hand to serializers (never steam / password).
_PLAYER_COLUMNS = "p.id, p.nickname, p.mmr, p.positions, p.intro, p.willing_captain, p.status"


def _rows(conn: Connection, sql: str, params: dict[str, Any] | None = None) -> list[dict]:
    result = conn.execute(text(sql), params or {})
    return [dict(row) for row in result.mappings().all()]


def eligible_registered_players(conn: Connection, season_id: int) -> list[dict]:
    """有效报名者：``players.status IN ('registered','active')`` 且未匿名化。

    ``season_exclusions`` only affects the captain candidate pool; it never
    removes a player from the effective registrant count (contract §1).
    ``season_id`` is accepted for contract symmetry (exclusions are not applied).
    """
    del season_id  # exclusions intentionally do not reduce effective registrants
    return _rows(
        conn,
        f"""
        SELECT {_PLAYER_COLUMNS}
          FROM players p
         WHERE p.status IN ('registered', 'active')
           AND p.anonymized_at IS NULL
         ORDER BY p.id
        """,
    )


def eligible_captain_candidates(conn: Connection, season_id: int) -> list[dict]:
    """有效话事人候选：有效报名者中 ``willing_captain = 1`` 且未被移出候选。"""
    return _rows(
        conn,
        f"""
        SELECT {_PLAYER_COLUMNS}
          FROM players p
         WHERE p.status IN ('registered', 'active')
           AND p.anonymized_at IS NULL
           AND p.willing_captain = 1
           AND NOT EXISTS (
               SELECT 1
                 FROM season_exclusions se
                WHERE se.season_id = :season_id
                  AND se.player_id = p.id
           )
         ORDER BY p.id
        """,
        {"season_id": season_id},
    )


def active_period_players(conn: Connection, period_id: int) -> list[dict]:
    """当期快照 20 人（``period_roster``）：4 话事人 + 16 宝可梦。

    Ordered captains first (slot 1..4) then pokemon (slot 1..16). Returns an
    empty list when the period snapshot has not been written (not ``closed``).
    """
    return _rows(
        conn,
        """
        SELECT pr.player_id, p.nickname, pr.role, pr.slot_no, pr.mmr, pr.sp
          FROM period_roster pr
          LEFT JOIN players p ON p.id = pr.player_id
         WHERE pr.period_id = :period_id
         ORDER BY CASE pr.role WHEN 'captain' THEN 0 ELSE 1 END,
                  pr.slot_no
        """,
        {"period_id": period_id},
    )


def acting_captains(conn: Connection, period_id: int) -> list[dict]:
    """当期在任 4 席（``period_captains``，含顶班候补），按 ``seed_no`` 排序。"""
    return _rows(
        conn,
        """
        SELECT pc.player_id, p.nickname, pc.seed_no, pc.source, pc.replaced_player_id
          FROM period_captains pc
          LEFT JOIN players p ON p.id = pc.player_id
         WHERE pc.period_id = :period_id
           AND pc.source IN ('captain', 'acting')
         ORDER BY pc.seed_no
        """,
        {"period_id": period_id},
    )


def members(conn: Connection, team_id: int, match_id: int) -> set[int]:
    """该场实际成员集合。

    Base membership = team captain + the team's ``draft_picks`` players.
    Replay ``roster_changes`` (``kind IN ('less_one','substitute')``) in ``seq``
    order: ``out_player_id`` leaves, ``substitute`` adds ``in_player_id``.
    Only changes with ``created_at <= period_matches.played_at`` apply when the
    match has been played; an unplayed (pending) match sees all registered
    changes (current roster). ``no_show`` never changes membership.

    Raises ``LookupError`` for unknown team/match and ``ValueError`` when the
    team and match belong to different periods.
    """
    team = conn.execute(
        text("SELECT id, period_id, captain_id FROM period_teams WHERE id = :team_id"),
        {"team_id": team_id},
    ).mappings().first()
    if team is None:
        raise LookupError(f"period_teams id={team_id} not found")

    match = conn.execute(
        text("SELECT id, period_id, played_at FROM period_matches WHERE id = :match_id"),
        {"match_id": match_id},
    ).mappings().first()
    if match is None:
        raise LookupError(f"period_matches id={match_id} not found")

    period_id = team["period_id"]
    if match["period_id"] != period_id:
        raise ValueError(
            f"team {team_id} (period {period_id}) and match {match_id} "
            f"(period {match['period_id']}) belong to different periods"
        )

    picks = conn.execute(
        text(
            "SELECT player_id FROM draft_picks "
            "WHERE period_id = :period_id AND team_id = :team_id"
        ),
        {"period_id": period_id, "team_id": team_id},
    ).scalars().all()

    current: set[int] = {int(team["captain_id"])}
    current.update(int(pid) for pid in picks if pid is not None)

    played_at = match["played_at"]
    if played_at is None or played_at == "":
        change_sql = """
            SELECT kind, out_player_id, in_player_id
              FROM roster_changes
             WHERE period_id = :period_id
               AND team_id = :team_id
               AND kind IN ('less_one', 'substitute')
             ORDER BY seq, id
        """
        change_params: dict[str, Any] = {"period_id": period_id, "team_id": team_id}
    else:
        change_sql = """
            SELECT kind, out_player_id, in_player_id
              FROM roster_changes
             WHERE period_id = :period_id
               AND team_id = :team_id
               AND kind IN ('less_one', 'substitute')
               AND created_at <= :played_at
             ORDER BY seq, id
        """
        change_params = {
            "period_id": period_id,
            "team_id": team_id,
            "played_at": played_at,
        }

    changes = conn.execute(text(change_sql), change_params).mappings().all()
    for change in changes:
        out_player = change["out_player_id"]
        if out_player is not None:
            current.discard(int(out_player))
        if change["kind"] == "substitute" and change["in_player_id"] is not None:
            current.add(int(change["in_player_id"]))

    return current
