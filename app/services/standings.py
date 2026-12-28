"""P4-B: standings read model (total / tracks / period filter / provisional).

Implements ``GET /api/standings`` (FR-9, FR-13.4, TC-24, TC-33, TC-39,
contract §6):

- One combined leaderboard: ``total = track_captain + track_pokemon``.
- ``board`` on each ``points_ledger`` row decides the track; ``board IS NULL``
  (``once_mixed`` 老六/错付) is attributed at read time: captain iff the
  player was ever elected into ``season_captains`` (any status, by the
  relevant cutoff), else pokemon.  Total is unchanged either way.
- Period filter: ``period=N`` includes rows with ``period_id = N`` **plus all
  ``period_id IS NULL`` one-off rows** (老六/错付, 临阵脱逃) so one-off points
  never disappear from a period view.
- Entrants (FR-9.1 / §14#9): ``draft_picks`` ∪ ``roster_changes`` substitutes
  ∪ ``season_captains`` (incl. withdrawn/substitute) ∪ ``period_captains``
  (acting seats) ∪ players booked 临阵脱逃.  Players who only received
  once_mixed points without ever playing / being a captain are NOT listed
  (their ledger rows are preserved).
- Provisional board (FR-13.4): formal ledger + the current unsettled period's
  not-yet-booked match events, computed with the exact same event generator as
  settlement (``settlement.build_match_events``), accumulated in fixed order
  半决赛 A → 半决赛 B → 决赛.  Read-only: never writes ``points_ledger``.
- Ties share the same rank and following ranks skip (e.g. 1, 1, 3); rows are
  ordered by nickname for stable presentation.
"""
from __future__ import annotations

import json
from typing import Any, Iterable, Mapping, Sequence

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import clock
from app.services import players, queries, scoring, settlement

CATEGORY_TRACKS = ("captain", "pokemon")


def _error(status_code: int, detail: str, code: str, **extra: Any) -> HTTPException:
    payload: dict[str, Any] = {"detail": detail, "code": code}
    payload.update(extra)
    return HTTPException(status_code=status_code, detail=payload)


def _parse_period(raw: Any) -> tuple[str, int | None]:
    """Return ``("all", None)`` or ``("period", N)``; raise 400 on bad input."""
    if raw is None:
        return "all", None
    if isinstance(raw, bool):
        raise _error(400, "period 只能是 all 或正整数", "validation_error")
    if isinstance(raw, int):
        if raw <= 0:
            raise _error(400, "period 只能是 all 或正整数", "validation_error")
        return "period", int(raw)
    text_value = str(raw).strip()
    if text_value.lower() == "all":
        return "all", None
    if text_value.isdigit():
        number = int(text_value)
        if number > 0:
            return "period", number
    raise _error(400, "period 只能是 all 或正整数", "validation_error")


def _parse_track(raw: Any) -> str | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, str) and raw in CATEGORY_TRACKS:
        return raw
    raise _error(400, "track 只能是 captain 或 pokemon", "validation_error")


def load_nicknames(conn: Connection) -> dict[int, str]:
    rows = conn.execute(text("SELECT id, nickname FROM players")).mappings().all()
    return {int(row["id"]): row["nickname"] for row in rows}


def _elected_captain_ids(
    conn: Connection, season_id: int, *, as_of: str | None = None
) -> set[int]:
    """Captains elected by ``as_of`` (any status: active or withdrawn)."""
    params: dict[str, Any] = {"sid": int(season_id)}
    clause = ""
    if as_of:
        params["as_of"] = str(as_of)
        clause = " AND elected_at <= :as_of"
    rows = conn.execute(
        text(
            "SELECT player_id FROM season_captains "
            f" WHERE season_id = :sid{clause}"
        ),
        params,
    ).scalars().all()
    return {int(pid) for pid in rows if pid is not None}


def season_captain_ids(
    conn: Connection,
    season_id: int,
    as_of: str | None = None,
) -> set[int]:
    """All ``season_captains`` player ids ever elected (active + withdrawn + substitutes).

    With ``as_of`` (UTC ISO timestamp) return only captains elected by that
    instant (``elected_at <= as_of``).  Withdrawals do not remove a captain:
    ``once_mixed``/NULL-board attribution follows ``player_id ∈
    season_captains`` (contract §6 / dev-plan §556, entrant list keeps former
    captains), so a captain who withdrew before the cutoff keeps the captain
    track in historical views exactly as in the live view.
    """
    return _elected_captain_ids(conn, int(season_id), as_of=as_of or None)


def _substitute_captain_ids(conn: Connection, season_id: int) -> set[int]:
    """Candidates ranked 5–6 (候补话事人) from the closed vote result."""
    row = conn.execute(
        text(
            "SELECT result FROM captain_vote_rounds "
            " WHERE season_id = :sid AND round_no = 1 "
            " ORDER BY id DESC LIMIT 1"
        ),
        {"sid": int(season_id)},
    ).first()
    if row is None or row[0] in (None, ""):
        return set()
    raw = row[0]
    try:
        result = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return set()
    if not isinstance(result, dict):
        return set()
    out: set[int] = set()
    for item in result.get("substitutes") or ():
        if isinstance(item, Mapping) and item.get("player_id") is not None:
            out.add(int(item["player_id"]))
    for item in result.get("ranking") or ():
        if not isinstance(item, Mapping):
            continue
        if item.get("substitute") and item.get("player_id") is not None:
            out.add(int(item["player_id"]))
    return out


def _period_filter_sql(max_period_no: int | None, alias: str = "p") -> str:
    if max_period_no is None:
        return ""
    return f" AND {alias}.period_no <= :max_period_no"


def season_entrant_ids(
    conn: Connection,
    season_id: int,
    *,
    max_period_no: int | None = None,
    as_of: str | None = None,
) -> set[int]:
    """Who appears on the leaderboard (FR-9.1 / §14#9).

    ``as_of`` (UTC ISO timestamp) bounds the history-sensitive sources:
    ``season_captains`` rows elected by then (withdrawn included: they were
    still entrants), ``roster_changes(kind='substitute')`` rows registered by
    then (a later substitute must not enter an earlier match/period snapshot),
    and 临阵脱逃 ledger rows created by then.
    """
    cutoff = as_of or None
    params: dict[str, Any] = {"sid": int(season_id)}
    if max_period_no is not None:
        params["max_period_no"] = int(max_period_no)
    if cutoff is not None:
        params["as_of"] = str(cutoff)
    period_clause = _period_filter_sql(max_period_no)
    captain_cutoff = " AND sc.elected_at <= :as_of" if cutoff is not None else ""
    substitute_cutoff = " AND rc.created_at <= :as_of" if cutoff is not None else ""
    linzhen_cutoff = " AND pl.created_at <= :as_of" if cutoff is not None else ""
    out: set[int] = set()

    queries_sql = (
        # Drafted pokemon (draft_picks = final picks).
        "SELECT dp.player_id AS pid FROM draft_picks dp "
        "  JOIN periods p ON p.id = dp.period_id "
        f" WHERE p.season_id = :sid{period_clause} "
        "UNION "
        # Substitutes (in_player_id).
        "SELECT rc.in_player_id AS pid FROM roster_changes rc "
        "  JOIN periods p ON p.id = rc.period_id "
        " WHERE p.season_id = :sid "
        "   AND rc.kind = 'substitute' AND rc.in_player_id IS NOT NULL"
        f"{substitute_cutoff}"
        f"{period_clause} "
        "UNION "
        # Season captains (all statuses, incl. withdrawn / promoted subs).
        "SELECT sc.player_id AS pid FROM season_captains sc "
        " WHERE sc.season_id = :sid"
        f"{captain_cutoff} "
        "UNION "
        # Acting captains (顶班候补) for periods up to the cutoff.
        "SELECT pc.player_id AS pid FROM period_captains pc "
        "  JOIN periods p ON p.id = pc.period_id "
        f" WHERE p.season_id = :sid{period_clause} "
        "UNION "
        # Team captains (covers minimal fixtures without period_captains rows).
        "SELECT pt.captain_id AS pid FROM period_teams pt "
        "  JOIN periods p ON p.id = pt.period_id "
        f" WHERE p.season_id = :sid{period_clause} "
        "UNION "
        # 临阵脱逃: always on the board even if never played.
        "SELECT pl.player_id AS pid FROM points_ledger pl "
        " WHERE pl.season_id = :sid AND pl.title_code = 'linzhentaotao'"
        f"{linzhen_cutoff}"
    )
    for pid in conn.execute(text(queries_sql), params).scalars().all():
        if pid is not None:
            out.add(int(pid))
    return out


def season_track_roles(
    conn: Connection,
    season_id: int,
    *,
    max_period_no: int | None = None,
    as_of: str | None = None,
) -> dict[str, set[int]]:
    """Players with each track opened (captain / pokemon), for track views.

    ``as_of`` (UTC ISO timestamp) keeps historical views from being rewritten
    by later captain promotions / substitutes / 临阵脱逃 rows: captain roles
    only include captains elected by then, NULL-period ledger rows and
    substitute ``roster_changes`` are bounded by ``created_at <= as_of``, and
    ``once_mixed`` attribution uses the captain identity elected by ``as_of``
    (withdrawn captains remain captains, matching the live view).
    """
    sid = int(season_id)
    cutoff = as_of or None
    params: dict[str, Any] = {"sid": sid}
    if max_period_no is not None:
        params["max_period_no"] = int(max_period_no)
    if cutoff is not None:
        params["as_of"] = str(cutoff)
    period_clause = _period_filter_sql(max_period_no)
    substitute_cutoff = " AND rc.created_at <= :as_of" if cutoff is not None else ""
    season_caps = season_captain_ids(conn, sid, as_of=cutoff)
    captain_roles: set[int] = _elected_captain_ids(conn, sid, as_of=cutoff)
    pokemon_roles: set[int] = set()

    def _collect(sql: str) -> set[int]:
        return {
            int(pid)
            for pid in conn.execute(text(sql), params).scalars().all()
            if pid is not None
        }

    captain_roles |= _collect(
        "SELECT pc.player_id AS pid FROM period_captains pc "
        "  JOIN periods p ON p.id = pc.period_id "
        f" WHERE p.season_id = :sid{period_clause}"
    )
    captain_roles |= _collect(
        "SELECT pt.captain_id AS pid FROM period_teams pt "
        "  JOIN periods p ON p.id = pt.period_id "
        f" WHERE p.season_id = :sid{period_clause}"
    )
    pokemon_roles |= _collect(
        "SELECT dp.player_id AS pid FROM draft_picks dp "
        "  JOIN periods p ON p.id = dp.period_id "
        f" WHERE p.season_id = :sid{period_clause}"
    )
    pokemon_roles |= _collect(
        "SELECT rc.in_player_id AS pid FROM roster_changes rc "
        "  JOIN periods p ON p.id = rc.period_id "
        " WHERE p.season_id = :sid AND rc.kind = 'substitute' "
        "   AND rc.in_player_id IS NOT NULL"
        f"{substitute_cutoff}"
        f"{period_clause}"
    )
    # Ledger rows opening a track (e.g. 临阵脱逃 board='pokemon' for a player
    # who never played; former captains' pokemon-side penalty rows).
    ledger_rows = load_ledger_rows(conn, sid)
    for row in ledger_rows:
        if max_period_no is not None:
            period_no = row.get("period_no")
            if period_no is not None and int(period_no) > int(max_period_no):
                continue
        if cutoff is not None and row.get("period_id") is None:
            created = row.get("created_at")
            if created and str(created) > str(cutoff):
                continue
        pid = int(row["player_id"])
        board = row.get("board")
        if board in CATEGORY_TRACKS:
            track = board
        else:
            track = "captain" if pid in season_caps else "pokemon"
        (captain_roles if track == "captain" else pokemon_roles).add(pid)
    # 候补话事人 (ranking 5–6) have both tracks open (FR-9.1).
    substitutes = _substitute_captain_ids(conn, sid)
    captain_roles |= substitutes
    pokemon_roles |= substitutes
    return {"captain": captain_roles, "pokemon": pokemon_roles}


def load_ledger_rows(conn: Connection, season_id: int) -> list[dict[str, Any]]:
    """Season ledger rows with the resolved ``period_no`` (NULL periods → None)."""
    rows = conn.execute(
        text(
            "SELECT pl.id, pl.season_id, pl.period_id, pl.player_id, "
            "       pl.title_code, pl.delta, pl.board, pl.counterpart_id, "
            "       pl.match_id, pl.pick_no, pl.event_key, pl.note, "
            "       pl.created_at, p.period_no AS period_no "
            "  FROM points_ledger pl "
            "  LEFT JOIN periods p ON p.id = pl.period_id "
            " WHERE pl.season_id = :sid "
            " ORDER BY pl.id"
        ),
        {"sid": int(season_id)},
    ).mappings().all()
    return [dict(row) for row in rows]


def _effective_track(
    row: Mapping[str, Any], season_captain_set: set[int]
) -> str:
    board = row.get("board")
    if board in CATEGORY_TRACKS:
        return str(board)
    return "captain" if int(row["player_id"]) in season_captain_set else "pokemon"


def aggregate_ledger_rows(
    rows: Iterable[Mapping[str, Any]],
    season_captain_set: set[int],
) -> dict[int, dict[str, Any]]:
    """Aggregate ledger-like rows per player (total, tracks, titles, entries)."""
    acc: dict[int, dict[str, Any]] = {}
    for row in rows or ():
        pid = row.get("player_id")
        if pid is None:
            continue
        pid_int = int(pid)
        try:
            delta = int(row.get("delta", 0))
        except (TypeError, ValueError):
            delta = 0
        entry = acc.setdefault(
            pid_int,
            {
                "total": 0,
                "track_captain": 0,
                "track_pokemon": 0,
                "titles": {},
                "entry_count": 0,
            },
        )
        track = _effective_track(row, season_captain_set)
        entry["total"] += delta
        entry["track_captain" if track == "captain" else "track_pokemon"] += delta
        entry["entry_count"] += 1
        title_code = str(row.get("title_code"))
        title_entry = entry["titles"].setdefault(
            title_code, {"count": 0, "delta": 0}
        )
        title_entry["count"] += 1
        title_entry["delta"] += delta
    return acc


def add_event_to_aggregate(
    acc: dict[int, dict[str, Any]],
    event: Mapping[str, Any],
    season_captain_set: set[int],
) -> None:
    """Accumulate one provisional event into an existing aggregation."""
    pid = int(event["player_id"])
    delta = int(event.get("delta", 0))
    board = event.get("board")
    if board in CATEGORY_TRACKS:
        track = str(board)
    else:
        track = "captain" if pid in season_captain_set else "pokemon"
    entry = acc.setdefault(
        pid,
        {
            "total": 0,
            "track_captain": 0,
            "track_pokemon": 0,
            "titles": {},
            "entry_count": 0,
        },
    )
    entry["total"] += delta
    entry["track_captain" if track == "captain" else "track_pokemon"] += delta
    entry["entry_count"] += 1
    code = str(event["title_code"])
    title_entry = entry["titles"].setdefault(code, {"count": 0, "delta": 0})
    title_entry["count"] += 1
    title_entry["delta"] += delta


def build_standings_rows(
    acc: Mapping[int, Mapping[str, Any]],
    entrant_ids: Iterable[int],
    *,
    nickname_map: Mapping[int, str],
    title_defs: Mapping[str, Mapping[str, Any]],
    order_by_track: str | None = None,
    allowed_track: str | None = None,
    roles: Mapping[str, Iterable[int]] | None = None,
) -> list[dict[str, Any]]:
    """Turn aggregates into ranked rows (competition ranks, nickname order)."""
    pids = {int(pid) for pid in (entrant_ids or ())}
    if allowed_track is not None and roles is not None:
        pids &= {int(pid) for pid in roles.get(allowed_track, ())}
    entries: list[dict[str, Any]] = []
    for pid in pids:
        data = acc.get(pid) or {
            "total": 0,
            "track_captain": 0,
            "track_pokemon": 0,
            "titles": {},
            "entry_count": 0,
        }
        total = int(data.get("total", 0))
        tc = int(data.get("track_captain", 0))
        tp = int(data.get("track_pokemon", 0))
        if order_by_track == "captain":
            score = tc
        elif order_by_track == "pokemon":
            score = tp
        else:
            score = total
        titles_raw = data.get("titles", {})
        titles: list[dict[str, Any]] = []
        for code in sorted(
            titles_raw,
            key=lambda value: (scoring.title_sort_no(value), value),
        ):
            title_data = titles_raw[code]
            titles.append(
                {
                    "code": code,
                    "name": settlement.title_name_from_defs(title_defs, code),
                    "count": int(title_data.get("count", 0)),
                    "delta": int(title_data.get("delta", 0)),
                }
            )
        nickname = nickname_map.get(pid)
        row: dict[str, Any] = {
            "rank": 0,
            "player_id": pid,
            "nickname": nickname,
            "total": total,
            "track_captain": tc,
            "track_pokemon": tp,
            "rank_score": score,
            "titles": titles,
            "honors": [],
        }
        if roles is not None:
            row["tracks_open"] = [
                track
                for track in CATEGORY_TRACKS
                if pid in {int(value) for value in roles.get(track, ())}
            ]
        entries.append(row)
    entries.sort(
        key=lambda row: (
            -int(row["rank_score"]),
            str(row.get("nickname") or ""),
            int(row["player_id"]),
        )
    )
    previous_score: int | None = None
    previous_rank = 0
    for index, row in enumerate(entries, start=1):
        score = int(row["rank_score"])
        if previous_score is not None and score == previous_score:
            rank = previous_rank
        else:
            rank = index
            previous_score = score
            previous_rank = rank
        row["rank"] = rank
    return entries


def build_provisional_events(
    conn: Connection,
    season: Mapping[str, Any],
    period: Mapping[str, Any],
    *,
    ctx: Mapping[str, Any] | None = None,
    title_defs: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute current-period match events not yet in ``points_ledger``.

    Read-only.  Returns ``{active, events, match_ids, all_match_ids, ctx,
    title_defs}`` where ``match_ids`` are the counted matches in fixed order.
    """
    season_id = int(season["id"])
    period_id = int(period["id"])
    defs = title_defs or settlement.load_title_defs(conn)
    empty = {
        "active": False,
        "events": [],
        "match_ids": [],
        "all_match_ids": [],
        "ctx": ctx,
        "title_defs": defs,
    }
    if period.get("status") != "drafted":
        return empty
    loaded_ctx = ctx if ctx is not None else settlement.load_period_data(
        conn, season, period
    )
    points = settlement.title_points_from_defs(defs)
    match_events, _encounters = settlement.build_match_events(
        loaded_ctx,
        title_points=points,
        season_id=season_id,
        period_id=period_id,
    )
    existing_keys = {
        str(key)
        for key in conn.execute(
            text("SELECT event_key FROM points_ledger WHERE season_id = :sid"),
            {"sid": season_id},
        ).scalars().all()
    }
    filtered = [
        event for event in match_events if event["event_key"] not in existing_keys
    ]
    ordered_matches = sorted(
        [dict(row) for row in loaded_ctx.get("matches", ())],
        key=scoring.match_order_key,
    )
    all_match_ids = [int(row["id"]) for row in ordered_matches]
    countable = [row for row in ordered_matches if scoring.is_countable_match(row)]
    match_ids = [int(row["id"]) for row in countable]
    return {
        "active": bool(countable),
        "events": filtered,
        "match_ids": match_ids,
        "all_match_ids": all_match_ids,
        "ctx": loaded_ctx,
        "title_defs": defs,
    }


def _period_brief(period: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if period is None:
        return None
    return {
        "id": int(period["id"]),
        "period_no": int(period["period_no"]),
        "status": period.get("status"),
        "drafted_at": period.get("drafted_at"),
        "settled_at": period.get("settled_at"),
    }


def get_standings(
    conn: Connection,
    *,
    period: Any = "all",
    track: Any = None,
) -> dict[str, Any]:
    """Build the public ``GET /api/standings`` payload (read-only)."""
    scope_kind, scope_period_no = _parse_period(period)
    track_filter = _parse_track(track)

    season = players.latest_season(conn)
    if season is None:
        if scope_kind == "period":
            raise _error(404, "期次不存在", "not_found")
        return {
            "season": None,
            "period": None,
            "latest_period": None,
            "scope": "all",
            "period_filter": "all",
            "track": track_filter,
            "status": "official",
            "has_provisional": False,
            "settled_periods": 0,
            "provisional_period_no": None,
            "provisional_match_ids": [],
            "provisional_events_count": 0,
            "signup_count": 0,
            "rows": [],
            "generated_at": clock.db_now(),
        }
    sid = int(season["id"])
    period_rows = [
        dict(row)
        for row in conn.execute(
            text(
                "SELECT id, season_id, period_no, status, drafted_at, settled_at "
                "  FROM periods WHERE season_id = :sid ORDER BY period_no, id"
            ),
            {"sid": sid},
        ).mappings().all()
    ]
    target_period: dict[str, Any] | None = None
    if scope_kind == "period":
        target_period = next(
            (row for row in period_rows if int(row["period_no"]) == int(scope_period_no)),
            None,
        )
        if target_period is None:
            raise _error(404, "期次不存在", "not_found")
    latest_period = period_rows[-1] if period_rows else None
    settled_periods = sum(
        1 for row in period_rows if row.get("status") == "settled"
    )
    title_defs = settlement.load_title_defs(conn)

    provisional_info: dict[str, Any] = {
        "active": False,
        "events": [],
        "match_ids": [],
    }
    provisional_applied = False
    if latest_period is not None and latest_period.get("status") == "drafted":
        provisional_info = build_provisional_events(
            conn, season, latest_period, title_defs=title_defs
        )
        if provisional_info["active"]:
            if scope_kind == "all":
                provisional_applied = True
            elif target_period is not None and int(target_period["id"]) == int(
                latest_period["id"]
            ):
                provisional_applied = True

    ledger_rows = load_ledger_rows(conn, sid)
    # A period-scoped view is bounded to entrants/roles/draft picks up to that
    # period; a settled period's view is additionally a snapshot as of its
    # ``settled_at`` so later captain promotions / roster changes / 临阵脱逃 /
    # once_mixed rows must not rewrite it (the default ``all`` view keeps
    # FR-9.1 read-time attribution from the current ``season_captains`` rows
    # and is not bounded by any period or cutoff).
    max_period_no: int | None = None
    as_of_cutoff: str | None = None
    if scope_kind == "period":
        assert target_period is not None
        max_period_no = int(target_period["period_no"])
        if target_period.get("status") == "settled":
            as_of_cutoff = target_period.get("settled_at") or None
    if scope_kind == "all":
        base_rows = ledger_rows
    else:
        assert target_period is not None
        target_id = int(target_period["id"])
        base_rows = []
        for row in ledger_rows:
            if row.get("period_id") is None:
                if as_of_cutoff:
                    created = row.get("created_at")
                    if created and str(created) > as_of_cutoff:
                        continue
                base_rows.append(row)
            elif int(row["period_id"]) == target_id:
                base_rows.append(row)

    season_caps = season_captain_ids(conn, sid, as_of=as_of_cutoff)
    acc = aggregate_ledger_rows(base_rows, season_caps)
    roles = season_track_roles(
        conn, sid, max_period_no=max_period_no, as_of=as_of_cutoff
    )
    if provisional_applied:
        for event in provisional_info["events"]:
            add_event_to_aggregate(acc, event, season_caps)
            board = event.get("board")
            if board in CATEGORY_TRACKS:
                roles[board].add(int(event["player_id"]))

    entrant_ids = season_entrant_ids(
        conn, sid, max_period_no=max_period_no, as_of=as_of_cutoff
    )
    nickname_map = load_nicknames(conn)
    rows = build_standings_rows(
        acc,
        entrant_ids,
        nickname_map=nickname_map,
        title_defs=title_defs,
        order_by_track=track_filter,
        allowed_track=track_filter,
        roles=roles,
    )

    return {
        "season": {
            "id": sid,
            "name": season.get("name"),
            "status": season.get("status"),
            "periods_total": season.get("periods_total"),
        },
        "period": _period_brief(target_period) if scope_kind == "period" else None,
        "latest_period": _period_brief(latest_period),
        "scope": "all" if scope_kind == "all" else int(scope_period_no),
        "period_filter": "all" if scope_kind == "all" else int(scope_period_no),
        "track": track_filter,
        "status": "provisional" if provisional_applied else "official",
        "has_provisional": provisional_applied,
        "settled_periods": settled_periods,
        "provisional_period_no": (
            int(latest_period["period_no"])
            if provisional_applied and latest_period is not None
            else None
        ),
        "provisional_period_id": (
            int(latest_period["id"])
            if provisional_applied and latest_period is not None
            else None
        ),
        "provisional_match_ids": (
            list(provisional_info["match_ids"]) if provisional_applied else []
        ),
        "provisional_events_count": (
            len(provisional_info["events"]) if provisional_applied else 0
        ),
        "signup_count": len(queries.eligible_registered_players(conn, sid)),
        "rows": rows,
        "generated_at": clock.db_now(),
    }
