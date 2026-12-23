"""P4-C: single-match report read model (``GET /api/reports/{match_id}``).

Derived entirely at read time from ``points_ledger`` / ``period_matches`` /
``draft_picks`` / ``roster_changes`` (FR-13.4, dev-plan §5.7, TC-39):

- A match with no recorded result (``pending``) or ``void`` returns 404 — an
  invalidated/replayed match naturally withdraws its old report.
- Settled period → ``status = "official"``; events come from the formal
  ``points_ledger`` rows carrying that ``match_id``.
- Unsettled (``drafted``) period → ``status = "provisional"``; events are
  computed with the same pure generator as settlement in fixed order
  半决赛 A → 半决赛 B → 决赛 (到阵 triggers at a player's first counted
  appearance; 夺冠 triggers at the final).  Nothing is written to
  ``points_ledger``.
- Rank changes compare the cumulative total leaderboard immediately before
  and after this match (formal ledger + earlier provisional match events).
  ``新上榜`` marks a player's first ledger/event entry; ``反超登顶`` is only
  set when the player was strictly behind before and is the sole rank 1 after.
- ``next_match`` is the next pending bracket match with both teams determined.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Mapping, Sequence

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.services import scoring, settlement, standings

PERIOD_COLUMNS = (
    "id, season_id, period_no, status, drafted_at, settled_at, created_at"
)
SEASON_COLUMNS = (
    "id, name, status, periods_total, league_url, created_at"
)
MATCH_COLUMNS = (
    "id, period_id, stage, slot, team_a, team_b, status, winner_team, "
    "score_a, score_b, dota_match_id, note, recorded_by, recorded_at, played_at"
)


def _error(status_code: int, detail: str, code: str, **extra: Any) -> HTTPException:
    payload: dict[str, Any] = {"detail": detail, "code": code}
    payload.update(extra)
    return HTTPException(status_code=status_code, detail=payload)


def _load_match(conn: Connection, match_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(f"SELECT {MATCH_COLUMNS} FROM period_matches WHERE id = :mid"),
        {"mid": int(match_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _load_period(conn: Connection, period_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(f"SELECT {PERIOD_COLUMNS} FROM periods WHERE id = :pid"),
        {"pid": int(period_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _load_season(conn: Connection, season_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(f"SELECT {SEASON_COLUMNS} FROM seasons WHERE id = :sid"),
        {"sid": int(season_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _format_event(
    event: Mapping[str, Any],
    *,
    title_defs: Mapping[str, Mapping[str, Any]],
    nicknames: Mapping[int, str],
) -> dict[str, Any]:
    code = str(event.get("title_code"))
    player_id = event.get("player_id")
    counterpart_id = event.get("counterpart_id")
    return {
        "title_code": code,
        "title_name": settlement.title_name_from_defs(title_defs, code),
        "delta": int(event.get("delta", 0)),
        "player_id": int(player_id) if player_id is not None else None,
        "nickname": nicknames.get(int(player_id)) if player_id is not None else None,
        "board": event.get("board"),
        "counterpart_id": (
            int(counterpart_id) if counterpart_id is not None else None
        ),
        "counterpart_nickname": (
            nicknames.get(int(counterpart_id))
            if counterpart_id is not None
            else None
        ),
        "match_id": int(event["match_id"]) if event.get("match_id") is not None else None,
        "pick_no": int(event["pick_no"]) if event.get("pick_no") is not None else None,
        "note": event.get("note"),
        "event_key": event.get("event_key"),
    }


def _title_summary(
    events: Sequence[Mapping[str, Any]],
    title_defs: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    counts: dict[str, dict[str, Any]] = {}
    for event in events:
        code = str(event["title_code"])
        entry = counts.setdefault(
            code,
            {
                "title_code": code,
                "name": settlement.title_name_from_defs(title_defs, code),
                "count": 0,
                "delta": 0,
            },
        )
        entry["count"] += 1
        entry["delta"] += int(event.get("delta", 0))
    return sorted(
        counts.values(),
        key=lambda item: (scoring.title_sort_no(item["title_code"]), item["title_code"]),
    )


def _build_rank_changes(
    events: Sequence[Mapping[str, Any]],
    *,
    before_pool: Sequence[Mapping[str, Any]],
    after_pool: Sequence[Mapping[str, Any]],
    entrant_ids: set[int],
    season_caps: set[int],
    nicknames: Mapping[int, str],
    title_defs: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    affected = sorted(
        {int(event["player_id"]) for event in events if event.get("player_id") is not None}
    )
    if not affected:
        return []
    before_acc = standings.aggregate_ledger_rows(before_pool, season_caps)
    after_acc = standings.aggregate_ledger_rows(after_pool, season_caps)
    pids = set(entrant_ids) | set(affected)
    before_rows = standings.build_standings_rows(
        before_acc, pids, nickname_map=nicknames, title_defs=title_defs
    )
    after_rows = standings.build_standings_rows(
        after_acc, pids, nickname_map=nicknames, title_defs=title_defs
    )
    before_by = {int(row["player_id"]): row for row in before_rows}
    after_by = {int(row["player_id"]): row for row in after_rows}
    before_top_total = int(before_rows[0]["total"]) if before_rows else None
    after_top_total = int(after_rows[0]["total"]) if after_rows else None
    after_top_count = (
        sum(1 for row in after_rows if int(row["total"]) == after_top_total)
        if after_top_total is not None
        else 0
    )
    # "Score history" counts rows with a non-zero delta (a 0-point draft
    # title alone does not put someone on the scored leaderboard).
    before_score_counts = Counter(
        int(row["player_id"])
        for row in before_pool
        if row.get("player_id") is not None and int(row.get("delta", 0) or 0) != 0
    )
    after_score_counts = Counter(
        int(row["player_id"])
        for row in after_pool
        if row.get("player_id") is not None and int(row.get("delta", 0) or 0) != 0
    )
    changes: list[dict[str, Any]] = []
    for pid in affected:
        before_row = before_by.get(pid)
        after_row = after_by.get(pid)
        before_total = int(before_row["total"]) if before_row else 0
        after_total = int(after_row["total"]) if after_row else 0
        rank_before = int(before_row["rank"]) if before_row else None
        rank_after = int(after_row["rank"]) if after_row else None
        is_new = (
            before_score_counts.get(pid, 0) == 0
            and after_score_counts.get(pid, 0) > 0
        )
        sole_top = (
            after_row is not None
            and int(after_row["rank"]) == 1
            and after_top_count == 1
        )
        # "原先落后" requires prior scored history; a first-time scorer is
        # 新上榜 even if they land on top.
        was_behind = (
            before_row is not None
            and before_score_counts.get(pid, 0) > 0
            and before_top_total is not None
            and before_total < before_top_total
        )
        is_comeback_top = bool(sole_top and was_behind)
        if is_comeback_top:
            badge = "反超登顶"
        elif is_new:
            badge = "新上榜"
        else:
            badge = None
        changes.append(
            {
                "player_id": pid,
                "nickname": nicknames.get(pid),
                "delta": after_total - before_total,
                "total_before": before_total,
                "total_after": after_total,
                "rank_before": rank_before,
                "rank_after": rank_after,
                "rank_change": (
                    rank_before - rank_after
                    if rank_before is not None and rank_after is not None
                    else None
                ),
                "is_new": bool(is_new),
                "is_comeback_top": bool(is_comeback_top),
                "badge": badge,
            }
        )
    changes.sort(
        key=lambda item: (
            item["rank_after"] if item["rank_after"] is not None else 1 << 30,
            -int(item["delta"]),
            str(item.get("nickname") or ""),
            int(item["player_id"]),
        )
    )
    return changes


def _ledger_like_event(event: Mapping[str, Any]) -> dict[str, Any]:
    """Normalise a generated provisional event for aggregation."""
    return {
        "player_id": event.get("player_id"),
        "delta": event.get("delta", 0),
        "board": event.get("board"),
        "title_code": event.get("title_code"),
        "match_id": event.get("match_id"),
        "event_key": event.get("event_key"),
    }


def get_match_report(conn: Connection, match_id: int) -> dict[str, Any]:
    """Build the public single-match report payload (read-only)."""
    if isinstance(match_id, bool) or match_id is None or int(match_id) <= 0:
        raise _error(404, "战报不存在", "not_found")
    mid = int(match_id)
    match = _load_match(conn, mid)
    if match is None:
        raise _error(404, "战报不存在", "not_found")
    period = _load_period(conn, int(match["period_id"]))
    if period is None:
        raise _error(404, "战报不存在", "not_found")
    season = _load_season(conn, int(period["season_id"]))
    if season is None:
        raise _error(404, "战报不存在", "not_found")

    status = match.get("status")
    if status == "void":
        raise _error(
            404,
            "该场已作废（void），暂无战报",
            "not_found",
            match_id=mid,
            match_status="void",
        )
    if status not in scoring.RESULT_STATUSES:
        raise _error(
            404,
            "该场尚未录入结果，暂无战报",
            "not_found",
            match_id=mid,
            match_status=status,
        )
    team_a = match.get("team_a")
    team_b = match.get("team_b")
    winner = match.get("winner_team")
    if (
        team_a is None
        or team_b is None
        or winner is None
        or int(winner) not in (int(team_a), int(team_b))
    ):
        raise _error(
            404,
            "该场结果数据不完整，暂无战报",
            "not_found",
            match_id=mid,
        )

    sid = int(season["id"])
    pid = int(period["id"])
    period_no = int(period["period_no"])
    official = period.get("status") == "settled"
    title_defs = settlement.load_title_defs(conn)
    nicknames = standings.load_nicknames(conn)
    ctx = settlement.load_period_data(conn, season, period)
    summary = settlement.summarize_context(ctx, title_defs=title_defs)
    match_briefs = summary["matches"]
    target_brief = next(
        (brief for brief in match_briefs if int(brief["id"]) == mid), None
    )
    if target_brief is None:
        raise _error(404, "战报不存在", "not_found")
    match_brief = dict(target_brief)
    member_entry = next(
        (
            item
            for item in summary.get("members_by_match", [])
            if int(item["match_id"]) == mid
        ),
        None,
    )
    if member_entry is not None:
        match_brief["members"] = {
            "team_a": member_entry.get("team_a"),
            "team_b": member_entry.get("team_b"),
        }
    winner_team_id = int(winner)
    loser_team_id = int(team_b) if winner_team_id == int(team_a) else int(team_a)
    winner_brief = (
        match_brief.get("team_a_info")
        if int(match_brief.get("team_a") or 0) == winner_team_id
        else match_brief.get("team_b_info")
    )
    loser_brief = (
        match_brief.get("team_a_info")
        if int(match_brief.get("team_a") or 0) == loser_team_id
        else match_brief.get("team_b_info")
    )

    ordered_matches = sorted(
        [dict(row) for row in ctx.get("matches", ())], key=scoring.match_order_key
    )
    all_match_ids = [int(row["id"]) for row in ordered_matches]
    valid_matches = [row for row in ordered_matches if scoring.is_countable_match(row)]
    ahead_of_target = []
    included_match_ids: list[int] = []
    for row in valid_matches:
        if int(row["id"]) == mid:
            ahead_of_target.append(row)
            included_match_ids.append(int(row["id"]))
            break
        ahead_of_target.append(row)
        included_match_ids.append(int(row["id"]))
    # Include the target in as_of ordering even if data was unusual.
    if mid not in included_match_ids:
        included_match_ids.append(mid)

    # NULL-period ledger rows (once_mixed 老六/错付, 临阵脱逃) have no period
    # pointer; bound them by event time so later-period events never leak into
    # an earlier match's before/after cumulative snapshot (FR-13.4).  The
    # snapshot instant is the target match's ``played_at`` (falling back to the
    # period's ``settled_at`` only for legacy rows without it): matches are
    # never rewritten retroactively, so a roster change registered after this
    # match was played must not enter its entrant set or rewrite its ranking.
    # The same cutoff bounds captain identity and entrant/penalty sources so a
    # later promotion or no-show penalty cannot rewrite an earlier report.
    null_cutoff = (
        (match.get("played_at") or period.get("settled_at") or "")
        if official
        else (match.get("played_at") or "")
    )
    cutoff = null_cutoff or None
    season_caps = standings.season_captain_ids(conn, sid, as_of=cutoff)
    entrant_ids = standings.season_entrant_ids(
        conn, sid, max_period_no=period_no, as_of=cutoff
    )
    ledger_rows = standings.load_ledger_rows(conn, sid)

    def _null_row_in_scope(row: Mapping[str, Any]) -> bool:
        if not null_cutoff:
            return True
        created = row.get("created_at")
        if not created:
            return True
        return str(created) <= str(null_cutoff)

    raw_events: list[dict[str, Any]]
    before_pool: list[dict[str, Any]]
    after_pool: list[dict[str, Any]]
    if official:
        base_rows: list[dict[str, Any]] = []
        current_match_rows: dict[int, list[dict[str, Any]]] = {}
        for row in ledger_rows:
            row_period_id = row.get("period_id")
            row_match_id = row.get("match_id")
            row_period_no = row.get("period_no")
            if row_period_id is None:
                if _null_row_in_scope(row):
                    base_rows.append(row)
            elif row_period_no is not None and int(row_period_no) < period_no:
                base_rows.append(row)
            elif (
                row_period_id is not None
                and int(row_period_id) == pid
                and row_match_id is not None
            ):
                current_match_rows.setdefault(int(row_match_id), []).append(row)
            elif row_period_id is not None and int(row_period_id) == pid:
                # Current period draft-title rows (match_id IS NULL).
                base_rows.append(row)
        before_pool = list(base_rows)
        for row in ahead_of_target:
            row_id = int(row["id"])
            if row_id == mid:
                break
            before_pool.extend(current_match_rows.get(row_id, []))
        target_rows = sorted(
            current_match_rows.get(mid, []), key=lambda row: int(row["id"])
        )
        after_pool = list(before_pool) + list(target_rows)
        raw_events = [dict(row) for row in target_rows]
    else:
        # Provisional: formal ledger (earlier settled periods + current-period
        # non-match rows such as draft titles) + current period's unbooked
        # match events. Future-period ledger rows are never included.
        base_rows = []
        for row in ledger_rows:
            row_period_id = row.get("period_id")
            if row_period_id is None:
                if _null_row_in_scope(row):
                    base_rows.append(dict(row))
                continue
            row_period_no = row.get("period_no")
            if row_period_no is not None and int(row_period_no) > period_no:
                continue
            if row_period_no is not None and int(row_period_no) == period_no and row.get("match_id") is not None:
                continue
            base_rows.append(dict(row))
        prov = standings.build_provisional_events(
            conn, season, period, ctx=ctx, title_defs=title_defs
        )
        by_match: dict[int, list[dict[str, Any]]] = {}
        for event in prov["events"]:
            if event.get("match_id") is None:
                continue
            by_match.setdefault(int(event["match_id"]), []).append(dict(event))
        before_pool = list(base_rows)
        for row in ahead_of_target:
            row_id = int(row["id"])
            if row_id == mid:
                break
            before_pool.extend(
                _ledger_like_event(event) for event in by_match.get(row_id, [])
            )
        target_generated = by_match.get(mid, [])
        after_pool = list(before_pool) + [
            _ledger_like_event(event) for event in target_generated
        ]
        raw_events = target_generated

    formatted_events = [
        _format_event(event, title_defs=title_defs, nicknames=nicknames)
        for event in raw_events
    ]
    title_summary = _title_summary(formatted_events, title_defs)
    rank_changes = _build_rank_changes(
        formatted_events,
        before_pool=before_pool,
        after_pool=after_pool,
        entrant_ids=entrant_ids,
        season_caps=season_caps,
        nicknames=nicknames,
        title_defs=title_defs,
    )

    next_brief: dict[str, Any] | None = None
    target_index = next(
        (
            index
            for index, brief in enumerate(match_briefs)
            if int(brief["id"]) == mid
        ),
        len(match_briefs) - 1,
    )
    # "Next match" means a later bracket slot in fixed order whose two teams
    # are already determined (semi pairing or final backfill).
    target_stage = (
        match_briefs[target_index].get("stage")
        if 0 <= target_index < len(match_briefs)
        else None
    )

    def _assign_next(brief: Mapping[str, Any]) -> None:
        nonlocal next_brief
        next_brief = dict(brief)
        next_member = next(
            (
                item
                for item in summary.get("members_by_match", [])
                if int(item["match_id"]) == int(brief["id"])
            ),
            None,
        )
        if next_member is not None:
            next_brief["members"] = {
                "team_a": next_member.get("team_a"),
                "team_b": next_member.get("team_b"),
            }

    # Prefer the next pending match with both teams determined (original rule,
    # e.g. semi A -> pending semi B, then -> pending final).
    for brief in match_briefs[target_index + 1 :]:
        if (
            brief.get("status") == "pending"
            and brief.get("team_a") is not None
            and brief.get("team_b") is not None
        ):
            _assign_next(brief)
            break
    # After settlement every match is done/forfeit: still show the next
    # bracket stage (semi -> final) if its two teams are known, so settled
    # semi reports answer "who played next".
    if next_brief is None:
        for brief in match_briefs[target_index + 1 :]:
            if brief.get("stage") == target_stage:
                continue
            if (
                brief.get("status") in ("done", "forfeit")
                and brief.get("team_a") is not None
                and brief.get("team_b") is not None
            ):
                _assign_next(brief)
                break

    settled_periods = int(
        conn.execute(
            text(
                "SELECT COUNT(*) FROM periods "
                " WHERE season_id = :sid AND status = 'settled'"
            ),
            {"sid": sid},
        ).scalar_one()
    )

    match_brief.pop("recorded_by", None)
    return {
        "match_id": mid,
        "season": {
            "id": sid,
            "name": season.get("name"),
            "status": season.get("status"),
            "periods_total": season.get("periods_total"),
            "league_url": season.get("league_url"),
        },
        "period": {
            "id": pid,
            "period_no": period_no,
            "status": period.get("status"),
            "drafted_at": period.get("drafted_at"),
            "settled_at": period.get("settled_at"),
        },
        "stage": match_brief.get("stage"),
        "slot": match_brief.get("slot"),
        "stage_label": match_brief.get("stage_label"),
        "label": match_brief.get("stage_label"),
        "match": match_brief,
        "status": "official" if official else "provisional",
        "official": bool(official),
        "provisional": not official,
        "is_forfeit": bool(match_brief.get("is_forfeit")),
        "forfeit": bool(match_brief.get("is_forfeit")),
        "winner_team": winner_team_id,
        "loser_team": loser_team_id,
        "winner": winner_brief,
        "loser": loser_brief,
        "events": formatted_events,
        "title_summary": title_summary,
        "rank_changes": rank_changes,
        "next_match": (
            {k: v for k, v in next_brief.items() if k != "recorded_by"}
            if next_brief is not None
            else None
        ),
        "as_of": {
            "settled_periods": settled_periods,
            "official": bool(official),
            "provisional": not official,
            "period_status": period.get("status"),
            "included_match_ids": included_match_ids,
            "all_match_ids": all_match_ids,
            "provisional_match_ids": (
                [] if official else [int(row["id"]) for row in valid_matches]
            ),
        },
    }
