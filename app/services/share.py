"""P5-B: share data endpoints for FR-13.5 / FR-13.6 (poster + personal card).

Read-only public read models built from the same formal sources as
:mod:`app.services.standings`, :mod:`app.services.honors` and
:mod:`app.services.relations`:

- **Poster** (``GET /api/share/poster?period=all|N``): only **settled**
  periods are poster-eligible.  ``period=all`` resolves to the latest settled
  period; when the season has no settled period the endpoint answers
  ``404 not_found`` (``"尚无已结算期次，无法生成海报"``).  An existing but
  unsettled ``period=N`` answers ``409 state_conflict``
  (``"第 N 期尚未结算，无法生成正式海报"``); a missing period answers
  ``404 not_found``.  Invalid ``period`` values are ``400 validation_error``
  through :func:`app.services.standings._parse_period`.
  - Champion lineup: the period's countable final match (``done``/``forfeit``
    + valid winner); members come from the frozen :func:`queries.members`
    replay (captain first, then ``draft_picks`` order, substitutes last).
  - ``period_mvp`` / ``cumulative_leader`` reuse ``GET /api/honors`` for that
    settled period (ties share ``shared_rank = 1`` and ``tied = true``;
    vacant honors yield ``[]``).
  - ``rank_changes`` compares the cumulative leaderboard **after** period ``N``
    settled (settled periods ``<= N`` + NULL-period one-off rows created by
    ``settled_at``) against the cumulative baseline **before period N opened**
    (settled periods ``< N`` + NULL rows created by the period's
    ``created_at``, falling back to ``drafted_at``/``settled_at``).  Both
    snapshots bound captain identity, entrants, substitutes and 临阵脱逃 rows
    at their own cutoff, so later promotions / one-off rows / settlements
    never rewrite a historical poster.  When the baseline has no non-zero
    ledger data (e.g. period 1), every after row is ``is_new_entry = true``
    with ``rank_before = null`` and ``rank_change = null``.  ``rank_change`` is
    ``rank_before - rank_after`` (positive = moved up); rows include every
    player on the after board, sorted by ``(rank_after, player_id)``.
    ``rank_changes_count`` is ``len(rank_changes)``.
- **Personal card** (``GET /api/share/card/{player_id}?period=all|N``):
  settled-only snapshot.  ``period=all`` is cumulative through the latest
  settled period (same cutoff rules as the poster's after snapshot: settled
  periods ``<= latest`` + NULL rows created by ``latest.settled_at``, with
  captain identity/entrants as of that instant, so later promotions and
  no-show one-offs do not rewrite the card).  No settled period yields a
  graceful ``200`` empty card (``has_data=false``, zero stats,
  ``empty_label="暂无战绩"``).  ``period=N`` uses the same period-scoped ledger
  base rows as ``GET /api/standings?period=N`` (period ``N`` rows + NULL
  one-off rows created by ``settled_at``), matching that standings row's
  ``rank``/``total``; its matches/encounters/honors are limited to period
  ``N``.  An unsettled ``period=N`` is ``409 state_conflict``; a missing
  period/player is ``404``; invalid ids/periods are ``400``.
  - ``matches_played`` = counted ``done``/``forfeit`` matches in scope where
    the player is in either team's :func:`queries.members` set (deduped by
    match); ``wins`` = matches where the player is in the winning team's
    member set; ``losses = matches_played - wins``; ``win_rate`` is
    ``wins / matches_played`` rounded to 4 decimals (``null`` when 0 games).
  - ``periods_played`` = distinct settled periods in scope with >= 1 counted
    appearance.
  - ``positive_sum`` / ``negative_title_count`` / ``negative_sum`` are over
    the player's ledger rows in scope (``negative_sum`` is signed).
  - ``honors`` = flowing honors held by the player in scope (as of the target
    settled period) plus, for scope ``all`` only, available season hall-of-fame
    honors (``finished`` season), deduped by ``(code, name)``.
  - ``grudges`` = established ``season_relations.kind = 'grudge'`` pairs with
    at least one recorded ``encounters`` row in scope (settled periods only;
    scope ``period=N`` = encounters in period ``N``), with the player's
    wins/losses and public encounter list.  Bonds and one-way fills never
    appear.
- **Privacy (FR-13.6)**: only player ids and live public nicknames (anonymized
  players therefore show ``已删除-{id}``); never steam friend codes, WeChat,
  password hashes/IP hashes, tokens, submitter info or one-way relations.
"""
from __future__ import annotations

from typing import Any, Mapping

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import clock
from app.services import honors as honors_service
from app.services import players, queries, scoring, settlement, standings

PERIOD_COLUMNS = (
    "id, season_id, period_no, status, drafted_at, settled_at, created_at"
)
EMPTY_LABEL = "暂无战绩"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _to_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _season_brief(season: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": _to_int(season.get("id")),
        "name": season.get("name"),
        "status": season.get("status"),
        "periods_total": season.get("periods_total"),
    }


def _period_brief(period: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if period is None:
        return None
    return {
        "id": _to_int(period.get("id")),
        "period_no": _to_int(period.get("period_no")),
        "status": period.get("status"),
        "settled_at": period.get("settled_at"),
    }


def _load_periods(conn: Connection, season_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            f"SELECT {PERIOD_COLUMNS} FROM periods "
            " WHERE season_id = :sid ORDER BY period_no, id"
        ),
        {"sid": int(season_id)},
    ).mappings().all()
    return [dict(row) for row in rows]


def _settled_periods(period_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(
        [row for row in period_rows if row.get("status") == "settled"],
        key=lambda row: (_to_int(row.get("period_no")), _to_int(row.get("id"))),
    )


def _baseline_cutoff(period: Mapping[str, Any]) -> str | None:
    """Instant before period N opened (fallback for legacy rows)."""
    for key in ("created_at", "drafted_at", "settled_at"):
        value = period.get(key)
        if value not in (None, ""):
            return str(value)
    return None


def _null_row_in_scope(row: Mapping[str, Any], cutoff: str | None) -> bool:
    """One-off rows (``period_id IS NULL``) created by the snapshot cutoff."""
    if not cutoff:
        return True
    created = row.get("created_at")
    if not created:
        return True
    return str(created) <= str(cutoff)


def _cumulative_rows(
    ledger_rows: list[dict[str, Any]],
    *,
    max_period_no: int,
    settled_period_ids: set[int],
    null_cutoff: str | None,
) -> list[dict[str, Any]]:
    """Settled rows of periods ``<= max_period_no`` + in-scope NULL rows."""
    out: list[dict[str, Any]] = []
    for row in ledger_rows:
        period_id = row.get("period_id")
        if period_id is None:
            if _null_row_in_scope(row, null_cutoff):
                out.append(row)
            continue
        try:
            pid = int(period_id)
        except (TypeError, ValueError):
            continue
        if pid not in settled_period_ids:
            continue
        period_no = row.get("period_no")
        if period_no is None:
            continue
        if _to_int(period_no) <= int(max_period_no):
            out.append(row)
    return out


def _period_scope_rows(
    ledger_rows: list[dict[str, Any]],
    *,
    target_period_id: int,
    null_cutoff: str | None,
) -> list[dict[str, Any]]:
    """Rows of period N + in-scope NULL one-off rows (standings period view)."""
    out: list[dict[str, Any]] = []
    for row in ledger_rows:
        period_id = row.get("period_id")
        if period_id is None:
            if _null_row_in_scope(row, null_cutoff):
                out.append(row)
            continue
        try:
            pid = int(period_id)
        except (TypeError, ValueError):
            continue
        if pid == int(target_period_id):
            out.append(row)
    return out


def _build_board(
    conn: Connection,
    season_id: int,
    ledger_rows_in_scope: list[dict[str, Any]],
    *,
    max_period_no: int,
    as_of_cutoff: str | None,
    nicknames: Mapping[int, str],
    title_defs: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Ranked leaderboard rows for the given ledger pool and snapshot cutoff."""
    season_caps = standings.season_captain_ids(
        conn, int(season_id), as_of=as_of_cutoff
    )
    acc = standings.aggregate_ledger_rows(ledger_rows_in_scope, season_caps)
    entrants = standings.season_entrant_ids(
        conn,
        int(season_id),
        max_period_no=int(max_period_no),
        as_of=as_of_cutoff,
    )
    return standings.build_standings_rows(
        acc,
        entrants,
        nickname_map=nicknames,
        title_defs=title_defs,
    )


def _build_rank_changes(
    after_board: list[dict[str, Any]],
    before_board: list[dict[str, Any]],
    *,
    has_baseline: bool,
) -> list[dict[str, Any]]:
    before_by = (
        {int(row["player_id"]): row for row in before_board}
        if has_baseline
        else {}
    )
    changes: list[dict[str, Any]] = []
    for row in sorted(
        after_board,
        key=lambda item: (int(item["rank"]), int(item["player_id"])),
    ):
        pid = int(row["player_id"])
        before = before_by.get(pid)
        rank_before = int(before["rank"]) if before is not None else None
        rank_after = int(row["rank"])
        total_before = int(before["total"]) if before is not None else 0
        total_after = int(row["total"])
        changes.append(
            {
                "player_id": pid,
                "nickname": row.get("nickname"),
                "rank_before": rank_before,
                "rank_after": rank_after,
                "rank_change": (
                    rank_before - rank_after if rank_before is not None else None
                ),
                "total_before": total_before,
                "total_after": total_after,
                "is_new_entry": rank_before is None,
            }
        )
    return changes


def _honor_players(entry: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Extract the rank-1 players of an honors entry ([] when vacant)."""
    if not isinstance(entry, Mapping) or entry.get("vacant"):
        return []
    shared_rank = entry.get("shared_rank")
    tied = bool(entry.get("tied"))
    out: list[dict[str, Any]] = []
    for player in entry.get("players") or []:
        if not isinstance(player, Mapping):
            continue
        pid = player.get("player_id")
        if pid is None:
            continue
        out.append(
            {
                "player_id": int(pid),
                "nickname": player.get("nickname"),
                "value": _to_int(player.get("value")),
                "value_label": player.get("value_label") or "",
                "shared_rank": (
                    int(shared_rank)
                    if shared_rank is not None
                    else _to_int(player.get("rank"), 1) or 1
                ),
                "tied": tied,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Poster: champion lineup
# ---------------------------------------------------------------------------


def _build_champion(
    conn: Connection,
    period_id: int,
    nicknames: Mapping[int, str],
) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT id, team_a, team_b, status, winner_team, score_a, score_b "
            "  FROM period_matches "
            " WHERE period_id = :pid AND stage = 'final' "
            " ORDER BY slot, id LIMIT 1"
        ),
        {"pid": int(period_id)},
    ).mappings().first()
    if row is None:
        return None
    match = dict(row)
    if not scoring.is_countable_match(match):
        return None
    winner_team_id = int(match["winner_team"])
    team_row = conn.execute(
        text(
            "SELECT id, seed_no, captain_id, team_sp FROM period_teams "
            " WHERE id = :tid AND period_id = :pid"
        ),
        {"tid": winner_team_id, "pid": int(period_id)},
    ).mappings().first()
    if team_row is None:
        return None
    team = dict(team_row)
    captain_id = int(team["captain_id"])
    try:
        member_set = {
            int(pid)
            for pid in queries.members(conn, winner_team_id, int(match["id"]))
            if pid is not None
        }
    except (LookupError, ValueError, TypeError):
        member_set = set()
    if not member_set:
        member_set = {captain_id}
    pick_ids = [
        int(pid)
        for pid in conn.execute(
            text(
                "SELECT player_id FROM draft_picks "
                " WHERE period_id = :pid AND team_id = :tid "
                " ORDER BY pick_no, id"
            ),
            {"pid": int(period_id), "tid": winner_team_id},
        ).scalars().all()
        if pid is not None
    ]
    ordered: list[int] = []
    if captain_id in member_set:
        ordered.append(captain_id)
    for pid in pick_ids:
        if pid in member_set and pid not in ordered:
            ordered.append(pid)
    for pid in sorted(member_set):
        if pid not in ordered:
            ordered.append(pid)
    members = [
        {
            "player_id": pid,
            "nickname": nicknames.get(pid),
            "role": "captain" if pid == captain_id else "pokemon",
        }
        for pid in ordered
    ]
    return {
        "team_id": winner_team_id,
        "seed_no": int(team["seed_no"]),
        "team_sp": (
            int(team["team_sp"]) if team.get("team_sp") is not None else None
        ),
        "captain": {
            "player_id": captain_id,
            "nickname": nicknames.get(captain_id),
        },
        "members": members,
        "match_score": {
            "score_a": (
                int(match["score_a"])
                if match.get("score_a") is not None
                else None
            ),
            "score_b": (
                int(match["score_b"])
                if match.get("score_b") is not None
                else None
            ),
            "winner_team": winner_team_id,
            "status": match.get("status"),
        },
    }


# ---------------------------------------------------------------------------
# Public poster payload
# ---------------------------------------------------------------------------


def get_share_poster(conn: Connection, *, period: Any = "all") -> dict[str, Any]:
    """Build ``GET /api/share/poster?period=all|N`` (read-only)."""
    scope_kind, scope_period_no = standings._parse_period(period)
    season = players.latest_season(conn)
    if season is None:
        if scope_kind == "period":
            raise standings._error(404, "期次不存在", "not_found")
        raise standings._error(404, "尚无已结算期次，无法生成海报", "not_found")

    sid = int(season["id"])
    period_rows = _load_periods(conn, sid)
    settled_periods = _settled_periods(period_rows)
    if scope_kind == "period":
        target_period = next(
            (
                row
                for row in period_rows
                if _to_int(row.get("period_no")) == int(scope_period_no)
            ),
            None,
        )
        if target_period is None:
            raise standings._error(404, "期次不存在", "not_found")
        target_no = _to_int(target_period.get("period_no"))
        if target_period.get("status") != "settled":
            raise standings._error(
                409,
                f"第 {target_no} 期尚未结算，无法生成正式海报",
                "state_conflict",
            )
    else:
        if not settled_periods:
            raise standings._error(404, "尚无已结算期次，无法生成海报", "not_found")
        target_period = settled_periods[-1]

    target_no = _to_int(target_period.get("period_no"))
    target_id = _to_int(target_period.get("id"))
    settled_ids = {_to_int(row.get("id")) for row in settled_periods}
    settled_at = target_period.get("settled_at") or None
    nicknames = standings.load_nicknames(conn)
    title_defs = settlement.load_title_defs(conn)
    ledger_rows = standings.load_ledger_rows(conn, sid)

    # After: cumulative through period N as of its settlement instant.
    after_rows = _cumulative_rows(
        ledger_rows,
        max_period_no=target_no,
        settled_period_ids=settled_ids,
        null_cutoff=settled_at,
    )
    after_board = _build_board(
        conn,
        sid,
        after_rows,
        max_period_no=target_no,
        as_of_cutoff=settled_at,
        nicknames=nicknames,
        title_defs=title_defs,
    )

    # Before: cumulative baseline before period N opened.
    baseline_cutoff = _baseline_cutoff(target_period)
    baseline_rows = _cumulative_rows(
        ledger_rows,
        max_period_no=max(target_no - 1, 0),
        settled_period_ids=settled_ids,
        null_cutoff=baseline_cutoff,
    )
    has_baseline = any(_to_int(row.get("delta")) != 0 for row in baseline_rows)
    if has_baseline:
        baseline_board = _build_board(
            conn,
            sid,
            baseline_rows,
            max_period_no=max(target_no - 1, 0),
            as_of_cutoff=baseline_cutoff,
            nicknames=nicknames,
            title_defs=title_defs,
        )
    else:
        baseline_board = []
    rank_changes = _build_rank_changes(
        after_board, baseline_board, has_baseline=has_baseline
    )

    champion = _build_champion(conn, target_id, nicknames)
    honors_payload = honors_service.get_honors(conn, period=str(target_no))
    honors_by_code = {
        str(item.get("code")): item
        for item in honors_payload.get("honors") or []
        if isinstance(item, Mapping)
    }
    notes: list[str] = []
    if champion is None:
        notes.append("本期尚无完成的决赛，冠军阵容空缺。")

    return {
        "available": True,
        "season": _season_brief(season),
        "period": _period_brief(target_period),
        "status": "official",
        "generated_at": clock.db_now(),
        "champion": champion,
        "period_mvp": _honor_players(honors_by_code.get("period_mvp")),
        "cumulative_leader": _honor_players(honors_by_code.get("leader_goose")),
        "rank_changes": rank_changes,
        "rank_changes_count": len(rank_changes),
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# Personal card helpers
# ---------------------------------------------------------------------------


def _load_countable_matches(
    conn: Connection, season_id: int, period_ids: set[int]
) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT pm.id, pm.period_id, pm.stage, pm.slot, pm.team_a, pm.team_b, "
            "       pm.status, pm.winner_team, p.period_no "
            "  FROM period_matches pm "
            "  JOIN periods p ON p.id = pm.period_id "
            " WHERE p.season_id = :sid AND p.status = 'settled' "
            " ORDER BY p.period_no, pm.id"
        ),
        {"sid": int(season_id)},
    ).mappings().all()
    matches: list[dict[str, Any]] = []
    for row in rows:
        match = dict(row)
        if _to_int(match.get("period_id")) not in period_ids:
            continue
        if not scoring.is_countable_match(match):
            continue
        matches.append(match)
    return matches


def _player_match_stats(
    conn: Connection,
    matches: list[dict[str, Any]],
    player_id: int,
) -> dict[str, Any]:
    periods: set[int] = set()
    matches_played = 0
    wins = 0
    for match in matches:
        mid = int(match["id"])
        team_members: dict[int, set[int]] = {}
        member_union: set[int] = set()
        for column in ("team_a", "team_b"):
            team_id = match.get(column)
            if team_id is None:
                continue
            try:
                members = {
                    int(pid)
                    for pid in queries.members(conn, int(team_id), mid)
                    if pid is not None
                }
            except (LookupError, ValueError, TypeError):
                members = set()
            team_members[int(team_id)] = members
            member_union |= members
        if player_id not in member_union:
            continue
        matches_played += 1
        periods.add(_to_int(match.get("period_no")))
        winner_team = match.get("winner_team")
        winning_members = (
            team_members.get(int(winner_team), set())
            if winner_team is not None
            else set()
        )
        if player_id in winning_members:
            wins += 1
    losses = matches_played - wins
    win_rate = (
        round(wins / matches_played, 4) if matches_played > 0 else None
    )
    return {
        "periods_played": len(periods),
        "matches_played": matches_played,
        "wins": wins,
        "losses": losses,
        "win_rate": win_rate,
    }


def _card_honors(
    honors_payload: Mapping[str, Any],
    player_id: int,
    *,
    include_hall: bool,
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(code: Any, name: Any) -> None:
        if not code or not name:
            return
        key = (str(code), str(name))
        if key in seen:
            return
        seen.add(key)
        out.append({"code": str(code), "name": str(name)})

    def contains_player(entry: Mapping[str, Any]) -> bool:
        for player in entry.get("players") or []:
            if not isinstance(player, Mapping):
                continue
            pid = player.get("player_id")
            if pid is not None and _to_int(pid, -1) == int(player_id):
                return True
        return False

    for honor in honors_payload.get("honors") or []:
        if not isinstance(honor, Mapping) or honor.get("vacant"):
            continue
        if contains_player(honor):
            add(honor.get("code"), honor.get("name"))

    if include_hall:
        hall = honors_payload.get("hall_of_fame")
        if isinstance(hall, Mapping) and hall.get("available"):
            for entry in hall.get("entries") or []:
                if not isinstance(entry, Mapping) or entry.get("vacant"):
                    continue
                if contains_player(entry):
                    add(entry.get("code"), entry.get("name"))
    return out


def _build_player_grudges(
    conn: Connection,
    season_id: int,
    player_id: int,
    *,
    target_period_id: int | None,
    settled_period_ids: set[int],
    nicknames: Mapping[int, str],
) -> list[dict[str, Any]]:
    sql = (
        "SELECT e.id, e.period_id, e.match_id, e.winner_id, e.loser_id, "
        "       p.period_no, r.player_a, r.player_b "
        "  FROM encounters e "
        "  JOIN periods p ON p.id = e.period_id "
        "  JOIN season_relations r ON r.id = e.relation_id "
        " WHERE e.season_id = :sid AND r.kind = 'grudge' "
        "   AND (r.player_a = :pid OR r.player_b = :pid) "
        "   AND p.status = 'settled'"
    )
    params: dict[str, Any] = {"sid": int(season_id), "pid": int(player_id)}
    if target_period_id is not None:
        sql += " AND e.period_id = :target_pid"
        params["target_pid"] = int(target_period_id)
    sql += " ORDER BY p.period_no, e.match_id, e.id"
    rows = conn.execute(text(sql), params).mappings().all()

    grouped: dict[int, dict[str, Any]] = {}
    for row in rows:
        row_period_id = _to_int(row.get("period_id"))
        if (
            target_period_id is None
            and row_period_id not in settled_period_ids
        ):
            continue
        rel_a = _to_int(row.get("player_a"))
        rel_b = _to_int(row.get("player_b"))
        opponent = rel_b if rel_a == int(player_id) else rel_a
        if opponent == int(player_id):
            continue
        winner_id = _to_int(row.get("winner_id"))
        loser_id = _to_int(row.get("loser_id"))
        entry = grouped.setdefault(
            opponent, {"wins": 0, "losses": 0, "encounters": []}
        )
        if winner_id == int(player_id):
            entry["wins"] += 1
        elif loser_id == int(player_id):
            entry["losses"] += 1
        entry["encounters"].append(
            {
                "period_no": _to_int(row.get("period_no")),
                "match_id": _to_int(row.get("match_id")),
                "winner_id": winner_id,
                "winner_nickname": nicknames.get(winner_id),
                "loser_id": loser_id,
                "loser_nickname": nicknames.get(loser_id),
            }
        )

    out: list[dict[str, Any]] = []
    for opponent in sorted(grouped):
        entry = grouped[opponent]
        out.append(
            {
                "opponent_id": opponent,
                "opponent_nickname": nicknames.get(opponent),
                "wins": entry["wins"],
                "losses": entry["losses"],
                "encounters": entry["encounters"],
            }
        )
    return out


def _empty_card(
    *,
    season: Mapping[str, Any] | None,
    player: Mapping[str, Any],
    scope_kind: str,
    scope_period_no: int | None,
    target_period: Mapping[str, Any] | None,
    latest_settled: Mapping[str, Any] | None,
    available_periods: list[int],
) -> dict[str, Any]:
    scope_value: Any = (
        "all" if scope_kind == "all" else int(scope_period_no or 0)
    )
    return {
        "season": _season_brief(season) if season is not None else None,
        "player": dict(player),
        "scope": scope_value,
        "period_filter": scope_value,
        "period": _period_brief(target_period),
        "available_periods": list(available_periods),
        "latest_settled_period": _period_brief(latest_settled),
        "status": "official",
        "generated_at": clock.db_now(),
        "has_data": False,
        "rank": None,
        "total": 0,
        "positive_sum": 0,
        "negative_title_count": 0,
        "negative_sum": 0,
        "periods_played": 0,
        "matches_played": 0,
        "wins": 0,
        "losses": 0,
        "win_rate": None,
        "honors": [],
        "grudges": [],
        "note": EMPTY_LABEL,
        "empty_label": EMPTY_LABEL,
    }


# ---------------------------------------------------------------------------
# Public personal card payload
# ---------------------------------------------------------------------------


def get_share_card(
    conn: Connection,
    *,
    player_id: Any,
    period: Any = "all",
) -> dict[str, Any]:
    """Build ``GET /api/share/card/{player_id}?period=all|N`` (read-only)."""
    if isinstance(player_id, bool) or player_id is None:
        raise standings._error(400, "选手 ID 不合法", "validation_error")
    try:
        pid = int(player_id)
    except (TypeError, ValueError):
        raise standings._error(400, "选手 ID 不合法", "validation_error")
    if pid <= 0:
        raise standings._error(400, "选手 ID 不合法", "validation_error")

    scope_kind, scope_period_no = standings._parse_period(period)

    player_row = conn.execute(
        text("SELECT id, nickname FROM players WHERE id = :pid"),
        {"pid": pid},
    ).mappings().first()
    if player_row is None:
        raise standings._error(404, "选手不存在", "not_found")
    player_brief = {
        "player_id": int(player_row["id"]),
        "nickname": player_row["nickname"],
    }

    season = players.latest_season(conn)
    if season is None:
        if scope_kind == "period":
            raise standings._error(404, "期次不存在", "not_found")
        return _empty_card(
            season=None,
            player=player_brief,
            scope_kind=scope_kind,
            scope_period_no=scope_period_no,
            target_period=None,
            latest_settled=None,
            available_periods=[],
        )

    sid = int(season["id"])
    period_rows = _load_periods(conn, sid)
    settled_periods = _settled_periods(period_rows)
    settled_ids = {_to_int(row.get("id")) for row in settled_periods}
    latest_settled = settled_periods[-1] if settled_periods else None
    available_periods = [_to_int(row.get("period_no")) for row in settled_periods]

    if scope_kind == "period":
        target_period = next(
            (
                row
                for row in period_rows
                if _to_int(row.get("period_no")) == int(scope_period_no)
            ),
            None,
        )
        if target_period is None:
            raise standings._error(404, "期次不存在", "not_found")
        target_no_check = _to_int(target_period.get("period_no"))
        if target_period.get("status") != "settled":
            raise standings._error(
                409,
                f"第 {target_no_check} 期尚未结算，无法生成正式战绩卡",
                "state_conflict",
            )
    else:
        target_period = latest_settled

    if target_period is None:
        return _empty_card(
            season=season,
            player=player_brief,
            scope_kind=scope_kind,
            scope_period_no=scope_period_no,
            target_period=None,
            latest_settled=None,
            available_periods=available_periods,
        )

    target_no = _to_int(target_period.get("period_no"))
    target_id = _to_int(target_period.get("id"))
    settled_at = target_period.get("settled_at") or None
    nicknames = standings.load_nicknames(conn)
    title_defs = settlement.load_title_defs(conn)
    ledger_rows = standings.load_ledger_rows(conn, sid)

    if scope_kind == "all":
        scoped_rows = _cumulative_rows(
            ledger_rows,
            max_period_no=target_no,
            settled_period_ids=settled_ids,
            null_cutoff=settled_at,
        )
        board = _build_board(
            conn,
            sid,
            scoped_rows,
            max_period_no=target_no,
            as_of_cutoff=settled_at,
            nicknames=nicknames,
            title_defs=title_defs,
        )
        match_period_ids = set(settled_ids)
        grudge_target_period_id: int | None = None
    else:
        scoped_rows = _period_scope_rows(
            ledger_rows,
            target_period_id=target_id,
            null_cutoff=settled_at,
        )
        board = _build_board(
            conn,
            sid,
            scoped_rows,
            max_period_no=target_no,
            as_of_cutoff=settled_at,
            nicknames=nicknames,
            title_defs=title_defs,
        )
        match_period_ids = {target_id}
        grudge_target_period_id = target_id

    player_rows = [
        row
        for row in scoped_rows
        if row.get("player_id") is not None and _to_int(row.get("player_id")) == pid
    ]
    deltas = [_to_int(row.get("delta")) for row in player_rows]
    total_from_ledger = sum(deltas)
    positive_sum = sum(delta for delta in deltas if delta > 0)
    negative_deltas = [delta for delta in deltas if delta < 0]
    negative_title_count = len(negative_deltas)
    negative_sum = sum(negative_deltas)

    matches = _load_countable_matches(conn, sid, match_period_ids)
    match_stats = _player_match_stats(conn, matches, pid)
    has_data = bool(player_rows) or match_stats["matches_played"] > 0

    board_row = next(
        (row for row in board if _to_int(row.get("player_id")) == pid),
        None,
    )
    rank = int(board_row["rank"]) if board_row is not None else None
    if board_row is not None:
        total = int(board_row["total"])
    else:
        total = total_from_ledger

    honors_payload = honors_service.get_honors(conn, period=str(target_no))
    honors_list = _card_honors(
        honors_payload, pid, include_hall=(scope_kind == "all")
    )
    grudges = _build_player_grudges(
        conn,
        sid,
        pid,
        target_period_id=grudge_target_period_id,
        settled_period_ids=settled_ids,
        nicknames=nicknames,
    )

    scope_value: Any = "all" if scope_kind == "all" else int(target_no)
    return {
        "season": _season_brief(season),
        "player": player_brief,
        "scope": scope_value,
        "period_filter": scope_value,
        "period": (
            _period_brief(target_period) if scope_kind == "period" else None
        ),
        "available_periods": available_periods,
        "latest_settled_period": _period_brief(latest_settled),
        "status": "official",
        "generated_at": clock.db_now(),
        "has_data": has_data,
        "rank": rank,
        "total": total,
        "positive_sum": positive_sum,
        "negative_title_count": negative_title_count,
        "negative_sum": negative_sum,
        "periods_played": match_stats["periods_played"],
        "matches_played": match_stats["matches_played"],
        "wins": match_stats["wins"],
        "losses": match_stats["losses"],
        "win_rate": match_stats["win_rate"],
        "honors": honors_list,
        "grudges": grudges,
        "note": None if has_data else EMPTY_LABEL,
        "empty_label": EMPTY_LABEL,
    }
