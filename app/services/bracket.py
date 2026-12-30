"""P3-A/P3-B: BT pairings, bracket read model and match result recording.

The module is split into three layers:

- **Pure pairing logic** (:func:`compute_pairings`): exact ``Fraction``
  expected grudge counts for the three BT schemes (dev-plan §5.3 / FR-6.1),
  maximum selection and verifiable ``app.rng.lot()`` tie-breaks when several
  schemes share the exact same maximum expectation.  ``expected`` is rendered
  as ``"numerator/denominator"`` (:func:`app.services.scoring.format_expected`).
- **DB writes** (:func:`create_pairings_and_matches`,
  :func:`record_match_result`): callers must wrap them in
  :func:`app.db.write_tx` / :func:`app.db.write_connect`.  Pairing creation is
  idempotent (re-running after a completed draft never duplicates or
  overwrites rows); result recording locks the season/period rows (PG
  ``FOR UPDATE`` / SQLite ``BEGIN IMMEDIATE``), enforces the FR-7.2 semi/final
  state machine, validates ``played_at`` and writes a desensitized audit row.
- **Public read model** (:func:`get_bracket_payload`): the ``GET /api/bracket``
  payload (season/period summary, public team members + SP, three pairing
  schemes, matches/results, final/next match) with stable empty states and no
  private player fields.

Match state machine (FR-7.2 / dev-plan §5.3)
--------------------------------------------
- ``semi`` ``done``/``forfeit`` backfills its winner into ``final.team_a``
  (slot 1) / ``final.team_b`` (slot 2); ``pending``/``void`` clears that slot.
- Any change to a semi result while the final is not ``pending`` is rejected
  with ``409 state_conflict`` (set the final back to ``pending`` first).
- The final can only be recorded as ``done``/``forfeit`` once both teams are
  backfilled (non-NULL) and the winner is one of them.
- ``settled`` periods reject every result change with ``409 already_settled``;
  terminal seasons reject with ``409 state_conflict``.
- ``pending``/``void`` always store ``played_at = NULL``.

``played_at`` rules (dev-plan §3.2)
-----------------------------------
Accepted inputs: epoch milliseconds (integer) or a timezone-aware ISO8601
string (e.g. ``2026-12-18T21:50:00+08:00`` / ``...Z``).  Stored as UTC in the
canonical ``YYYY-MM-DDTHH:MM:SS.ffffff+00:00`` shape; must fall inside
``[periods.drafted_at - 7 days, now + 5 minutes]`` (so a 10-digit second epoch
is rejected).  A first recording (or a re-recording after ``played_at`` was
NULL) requires ``played_at`` when the period already has any
``roster_changes``; otherwise it defaults to ``now``.  Updating an existing
result whose ``played_at`` is set preserves it when omitted.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Sequence

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import clock, rng
from app.services import audit, players, scoring

TERMINAL_SEASON_STATUSES = frozenset({"ended_early", "finished"})
MATCH_STATUSES: tuple[str, ...] = ("pending", "done", "forfeit", "void")
RESULT_STATUSES = frozenset({"done", "forfeit"})

#: Allowed ``played_at`` window relative to the period's ``drafted_at`` / now.
PLAYED_AT_LOOKBACK_MS = 7 * 24 * 60 * 60 * 1000
PLAYED_AT_FUTURE_SLACK_MS = 5 * 60 * 1000

MAX_NOTE_LEN = 500
MAX_DOTA_MATCH_ID_LEN = 64

_SEASON_COLUMNS = (
    "id, name, status, periods_total, registration_closed_at, score_lock_at, "
    "ended_at, ended_reason, league_url, created_at"
)
_PERIOD_COLUMNS = (
    "id, season_id, period_no, status, depart_epoch, close_epoch, "
    "reopen_epoch, clear_epoch, draft_epoch, boarding_seq, departed_at, "
    "closed_at, draft_started_at, drafted_at, settled_at, created_at"
)
_MATCH_COLUMNS = (
    "id, period_id, stage, slot, team_a, team_b, status, winner_team, "
    "score_a, score_b, dota_match_id, note, recorded_by, recorded_at, "
    "played_at, created_at"
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _error(status_code: int, detail: str, code: str, **extra: Any) -> HTTPException:
    payload: dict[str, Any] = {"detail": detail, "code": code}
    payload.update(extra)
    return HTTPException(status_code=status_code, detail=payload)


def _is_postgres(conn: Connection) -> bool:
    return conn.dialect.name == "postgresql"


def _iso_from_ms(ms: int) -> str:
    """UTC ISO8601 text identical in shape to :func:`app.clock.db_now`."""
    seconds, millis = divmod(int(ms), 1000)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(
        microsecond=millis * 1000
    )
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _now_pair(now_ms: int | None) -> tuple[int, str]:
    if now_ms is not None:
        value = int(now_ms)
        return value, _iso_from_ms(value)
    return clock.now_ms(), clock.db_now()


def _db_time(value: str | int | None) -> str:
    if value is None:
        return clock.db_now()
    if isinstance(value, int):
        return _iso_from_ms(value)
    return str(value)


def _json_loads(raw: Any, default: Any = None) -> Any:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _coerce_positive_int(value: Any) -> int | None:
    """Accept JSON ints or digit-only strings; reject bools/floats/others."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.isdigit():
            parsed = int(stripped)
            return parsed if parsed > 0 else None
    return None


# ---------------------------------------------------------------------------
# Pure pairing logic (dev-plan §5.3, FR-6.1/6.2/6.3)
# ---------------------------------------------------------------------------


def grudge_seed_pairs(
    relations: Sequence[Mapping[str, Any]],
    player_team_seed: Mapping[int, int],
) -> list[tuple[int, int]]:
    """Map established grudge relations (incl. mixed) onto seed pairs.

    ``player_team_seed`` maps ``player_id -> seed_no`` for the current period
    (captains + drafted pokemon).  Relations whose players are not in a team
    this period are skipped (``bt_expected`` also ignores same-team pairs).
    """
    pairs: list[tuple[int, int]] = []
    for relation in relations:
        if relation.get("kind") != "grudge":
            continue
        try:
            a = int(relation["player_a"])
            b = int(relation["player_b"])
        except (KeyError, TypeError, ValueError):
            continue
        seed_a = player_team_seed.get(a)
        seed_b = player_team_seed.get(b)
        if seed_a is None or seed_b is None:
            continue
        pairs.append((int(seed_a), int(seed_b)))
    return pairs


def compute_pairings(
    team_sp_by_seed: Mapping[int, int] | Sequence[int],
    grudge_pairs: Iterable[tuple[int, int]] | None,
    *,
    schemes: Sequence[Sequence[Sequence[int]]] = scoring.BT_SCHEMES,
    lot_fn: Callable[[], int] | None = None,
) -> dict[str, Any]:
    """Compute the three BT schemes and choose the maximum-expectation one.

    Returns ``{"schemes": [...], "chosen_scheme_no": int, "random_lot": dict|None}``.
    Each scheme entry carries ``scheme_no``, ``pairs`` (``[[1,2],[3,4]]``),
    ``expected`` (``"a/b"``), ``expected_fraction`` (:class:`Fraction`),
    ``chosen`` and ``random_lot`` (the shared draw record on the chosen row,
    ``None`` otherwise).

    Exact ties draw one ``app.rng.lot()`` per tied scheme in ascending
    ``scheme_no`` order; the smallest lot wins (tie-break by smaller
    ``scheme_no``).  The draw values and candidate schemes are returned so the
    caller can persist them in ``period_pairings.random_lot`` for review.
    """
    lot = lot_fn if lot_fn is not None else rng.lot
    expectations = scoring.bt_expected(team_sp_by_seed, grudge_pairs or (), schemes)
    entries: list[dict[str, Any]] = []
    for index, (scheme, expected) in enumerate(zip(schemes, expectations), start=1):
        entries.append(
            {
                "scheme_no": index,
                "pairs": [[int(a), int(b)] for a, b in scheme],
                "expected": scoring.format_expected(expected),
                "expected_fraction": expected,
            }
        )
    best = max(expectations)
    tied = [
        index + 1
        for index, expected in enumerate(expectations)
        if expected == best
    ]
    chosen_no = tied[0]
    random_lot: dict[str, Any] | None = None
    if len(tied) > 1:
        lots = {str(candidate): int(lot()) for candidate in tied}
        chosen_no = min(tied, key=lambda candidate: (lots[str(candidate)], candidate))
        random_lot = {
            "method": "lot",
            "rule": "min_lot",
            "tied_schemes": list(tied),
            "lots": lots,
            "chosen_scheme_no": chosen_no,
        }
    for entry in entries:
        is_chosen = entry["scheme_no"] == chosen_no
        entry["chosen"] = is_chosen
        entry["random_lot"] = random_lot if is_chosen else None
    return {
        "schemes": entries,
        "chosen_scheme_no": chosen_no,
        "random_lot": random_lot,
    }


# ---------------------------------------------------------------------------
# DB loading helpers
# ---------------------------------------------------------------------------


def _load_season(
    conn: Connection, season_id: int, *, for_update: bool = False
) -> dict[str, Any] | None:
    sql = f"SELECT {_SEASON_COLUMNS} FROM seasons WHERE id = :sid"
    if for_update and _is_postgres(conn):
        sql += " FOR UPDATE"
    row = conn.execute(text(sql), {"sid": int(season_id)}).mappings().first()
    return dict(row) if row is not None else None


def _load_period(
    conn: Connection, period_id: int, *, for_update: bool = False
) -> dict[str, Any] | None:
    sql = f"SELECT {_PERIOD_COLUMNS} FROM periods WHERE id = :pid"
    if for_update and _is_postgres(conn):
        sql += " FOR UPDATE"
    row = conn.execute(text(sql), {"pid": int(period_id)}).mappings().first()
    return dict(row) if row is not None else None


def _load_match(conn: Connection, match_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(f"SELECT {_MATCH_COLUMNS} FROM period_matches WHERE id = :mid"),
        {"mid": int(match_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _load_final_match(conn: Connection, period_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            f"SELECT {_MATCH_COLUMNS} FROM period_matches "
            " WHERE period_id = :pid AND stage = 'final' AND slot = 1"
        ),
        {"pid": int(period_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _player_to_team_seed(
    conn: Connection, period_id: int
) -> tuple[dict[int, int], dict[int, int]]:
    """Return ``(player_id -> seed_no, team_id -> seed_no)`` for a period."""
    team_rows = conn.execute(
        text(
            "SELECT id, seed_no, captain_id FROM period_teams "
            " WHERE period_id = :pid ORDER BY seed_no"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    team_to_seed = {int(r["id"]): int(r["seed_no"]) for r in team_rows}
    player_to_seed: dict[int, int] = {}
    for r in team_rows:
        if r["captain_id"] is not None:
            player_to_seed[int(r["captain_id"])] = int(r["seed_no"])
    pick_rows = conn.execute(
        text(
            "SELECT team_id, player_id FROM draft_picks "
            " WHERE period_id = :pid ORDER BY pick_no"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    for r in pick_rows:
        seed = team_to_seed.get(int(r["team_id"]))
        if seed is not None and r["player_id"] is not None:
            player_to_seed[int(r["player_id"])] = seed
    return player_to_seed, team_to_seed


# ---------------------------------------------------------------------------
# P3-A: pairing + match tree creation (called by draft.finalize_draft)
# ---------------------------------------------------------------------------


def create_pairings_and_matches(
    conn: Connection,
    period_id: int,
    *,
    computed_at: str | int | None = None,
) -> dict[str, Any]:
    """Create ``period_pairings`` (3 rows) and ``period_matches`` (3 rows).

    Must be called inside a write transaction right after the draft finishes.
    Idempotent: existing pairings are reused untouched and existing matches are
    never duplicated or overwritten; missing matches are created from the
    chosen scheme's pairs.  Frozen states (terminal season / settled period /
    period not yet ``drafted``) are skipped.
    """
    period_id = int(period_id)
    period = _load_period(conn, period_id)
    if period is None:
        raise _error(409, "期次不存在", "state_conflict")
    season = _load_season(conn, int(period["season_id"]))
    if season is not None and season.get("status") in TERMINAL_SEASON_STATUSES:
        return {"created_pairings": False, "created_matches": False, "skipped": True}
    if period.get("status") not in ("drafting", "drafted"):
        return {"created_pairings": False, "created_matches": False, "skipped": True}

    team_rows = conn.execute(
        text(
            "SELECT id, seed_no, captain_id, team_sp FROM period_teams "
            " WHERE period_id = :pid ORDER BY seed_no"
        ),
        {"pid": period_id},
    ).mappings().all()
    teams = [dict(row) for row in team_rows]
    if len(teams) != 4 or any(team["team_sp"] is None for team in teams):
        raise _error(409, "队伍或队伍总 SP 尚未就绪，无法计算配对", "state_conflict")
    team_sp_by_seed = {int(team["seed_no"]): int(team["team_sp"]) for team in teams}
    team_id_by_seed = {int(team["seed_no"]): int(team["id"]) for team in teams}

    existing_pairings = conn.execute(
        text(
            "SELECT scheme_no, pairs, expected, chosen, random_lot, computed_at "
            "  FROM period_pairings WHERE period_id = :pid ORDER BY scheme_no"
        ),
        {"pid": period_id},
    ).mappings().all()
    created_pairings = False
    chosen_pairs: list[list[int]] | None = None
    chosen_scheme_no: int | None = None
    schemes_payload: list[dict[str, Any]] = []
    random_lot: dict[str, Any] | None = None
    computed_at_value = _db_time(computed_at)

    if not existing_pairings:
        player_to_seed, _ = _player_to_team_seed(conn, period_id)
        relations = conn.execute(
            text(
                "SELECT player_a, player_b, kind FROM season_relations "
                " WHERE season_id = :sid ORDER BY id"
            ),
            {"sid": int(period["season_id"])},
        ).mappings().all()
        grudge_pairs = grudge_seed_pairs(
            [dict(row) for row in relations], player_to_seed
        )
        computed = compute_pairings(team_sp_by_seed, grudge_pairs)
        chosen_scheme_no = int(computed["chosen_scheme_no"])
        random_lot = computed["random_lot"]
        for entry in computed["schemes"]:
            conn.execute(
                text(
                    "INSERT INTO period_pairings "
                    "  (period_id, scheme_no, pairs, expected, chosen, random_lot, computed_at) "
                    "VALUES (:period_id, :scheme_no, :pairs, :expected, :chosen, "
                    "        :random_lot, :computed_at)"
                ),
                {
                    "period_id": period_id,
                    "scheme_no": int(entry["scheme_no"]),
                    "pairs": _json_dumps(entry["pairs"]),
                    "expected": entry["expected"],
                    "chosen": 1 if entry["chosen"] else 0,
                    "random_lot": (
                        _json_dumps(entry["random_lot"])
                        if entry["random_lot"] is not None
                        else None
                    ),
                    "computed_at": computed_at_value,
                },
            )
            schemes_payload.append(
                {
                    "scheme_no": int(entry["scheme_no"]),
                    "pairs": entry["pairs"],
                    "expected": entry["expected"],
                    "chosen": bool(entry["chosen"]),
                    "random_lot": entry["random_lot"],
                }
            )
            if entry["chosen"]:
                chosen_pairs = entry["pairs"]
        created_pairings = True
        audit.write_audit(
            conn,
            "system",
            None,
            "bracket.pairings",
            "period",
            period_id,
            payload={
                "period_id": period_id,
                "period_no": int(period["period_no"]),
                "team_sp": {str(seed): sp for seed, sp in sorted(team_sp_by_seed.items())},
                "grudge_seed_pairs": [list(pair) for pair in grudge_pairs],
                "schemes": schemes_payload,
                "chosen_scheme_no": chosen_scheme_no,
                "random_lot": random_lot,
            },
            created_at=computed_at_value,
        )
    else:
        for row in existing_pairings:
            pairs = _json_loads(row["pairs"], [])
            if not isinstance(pairs, list):
                pairs = []
            entry = {
                "scheme_no": int(row["scheme_no"]),
                "pairs": pairs,
                "expected": row["expected"],
                "chosen": bool(row["chosen"]),
                "random_lot": _json_loads(row["random_lot"], row["random_lot"]),
            }
            schemes_payload.append(entry)
            if entry["chosen"]:
                chosen_scheme_no = entry["scheme_no"]
                chosen_pairs = pairs
                if isinstance(entry["random_lot"], dict):
                    random_lot = entry["random_lot"]

    existing_matches = conn.execute(
        text("SELECT id FROM period_matches WHERE period_id = :pid"),
        {"pid": period_id},
    ).all()
    created_matches = False
    if not existing_matches and chosen_pairs is not None:
        for slot, pair in enumerate(chosen_pairs[:2], start=1):
            try:
                seed_a, seed_b = int(pair[0]), int(pair[1])
            except (TypeError, ValueError, IndexError):
                raise _error(409, "配对方案数据不完整，无法生成比赛", "state_conflict")
            team_a = team_id_by_seed.get(seed_a)
            team_b = team_id_by_seed.get(seed_b)
            if team_a is None or team_b is None:
                raise _error(409, "配对方案与队伍种子不匹配", "state_conflict")
            conn.execute(
                text(
                    "INSERT INTO period_matches "
                    "  (period_id, stage, slot, team_a, team_b, status, created_at) "
                    "VALUES (:period_id, 'semi', :slot, :team_a, :team_b, 'pending', :created_at) "
                    "ON CONFLICT(period_id, stage, slot) DO NOTHING"
                ),
                {
                    "period_id": period_id,
                    "slot": slot,
                    "team_a": team_a,
                    "team_b": team_b,
                    "created_at": computed_at_value,
                },
            )
        conn.execute(
            text(
                "INSERT INTO period_matches "
                "  (period_id, stage, slot, team_a, team_b, status, created_at) "
                "VALUES (:period_id, 'final', 1, NULL, NULL, 'pending', :created_at) "
                "ON CONFLICT(period_id, stage, slot) DO NOTHING"
            ),
            {"period_id": period_id, "created_at": computed_at_value},
        )
        created_matches = True

    return {
        "created_pairings": created_pairings,
        "created_matches": created_matches,
        "chosen_scheme_no": chosen_scheme_no,
        "schemes": schemes_payload,
        "random_lot": random_lot,
    }


# ---------------------------------------------------------------------------
# Public read model: GET /api/bracket
# ---------------------------------------------------------------------------


def _team_briefs(conn: Connection, period_id: int) -> dict[int, dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT pt.id, pt.seed_no, pt.captain_id, pt.team_sp, "
            "       p.nickname AS captain_nickname "
            "  FROM period_teams pt "
            "  LEFT JOIN players p ON p.id = pt.captain_id "
            " WHERE pt.period_id = :pid ORDER BY pt.seed_no"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    briefs: dict[int, dict[str, Any]] = {}
    for row in rows:
        captain_id = int(row["captain_id"])
        briefs[int(row["id"])] = {
            "team_id": int(row["id"]),
            "seed_no": int(row["seed_no"]),
            "captain": {
                "player_id": captain_id,
                "nickname": row["captain_nickname"],
            },
            "team_sp": int(row["team_sp"]) if row["team_sp"] is not None else None,
        }
    return briefs


def _serialize_match(
    row: Mapping[str, Any], briefs: Mapping[int, dict[str, Any]]
) -> dict[str, Any]:
    team_a = row.get("team_a")
    team_b = row.get("team_b")
    team_a_id = int(team_a) if team_a is not None else None
    team_b_id = int(team_b) if team_b is not None else None
    return {
        "id": int(row["id"]),
        "period_id": int(row["period_id"]),
        "stage": row["stage"],
        "slot": int(row["slot"]),
        "team_a": team_a_id,
        "team_b": team_b_id,
        "team_a_info": briefs.get(team_a_id) if team_a_id is not None else None,
        "team_b_info": briefs.get(team_b_id) if team_b_id is not None else None,
        "status": row["status"],
        "winner_team": int(row["winner_team"]) if row["winner_team"] is not None else None,
        "score_a": int(row["score_a"]) if row["score_a"] is not None else None,
        "score_b": int(row["score_b"]) if row["score_b"] is not None else None,
        "dota_match_id": row["dota_match_id"],
        "note": row["note"],
        "recorded_by": row["recorded_by"],
        "recorded_at": row["recorded_at"],
        "played_at": row["played_at"],
    }


def _parse_period_arg(raw: Any) -> tuple[str, int | None]:
    """Return ``("all", None)`` or ``("period", N)``; raise 400 on bad input."""
    if raw is None:
        return "all", None
    if isinstance(raw, bool):
        raise _error(400, "period 只能是 all 或正整数", "validation_error")
    if isinstance(raw, int):
        if raw <= 0:
            raise _error(400, "period 只能是 all 或正整数", "validation_error")
        return "period", int(raw)
    if isinstance(raw, str):
        value = raw.strip()
        if value.lower() == "all":
            return "all", None
        if value.isascii() and value.isdigit():
            number = int(value)
            if number > 0:
                return "period", number
    raise _error(400, "period 只能是 all 或正整数", "validation_error")


def _period_summary(period: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if period is None:
        return None
    return {
        "id": int(period["id"]),
        "period_no": int(period["period_no"]),
        "status": period.get("status"),
        "drafted_at": period.get("drafted_at"),
        "settled_at": period.get("settled_at"),
    }


def _empty_bracket_payload(
    season: dict[str, Any] | None,
    period: dict[str, Any] | None,
    *,
    periods: Sequence[Mapping[str, Any]] | None = None,
    is_current: bool = False,
    archived: bool = False,
) -> dict[str, Any]:
    season_summary = None
    if season is not None:
        season_summary = {
            "id": int(season["id"]),
            "name": season.get("name"),
            "status": season.get("status"),
            "periods_total": season.get("periods_total"),
            "league_url": season.get("league_url"),
        }
    return {
        "season": season_summary,
        "league_url": season.get("league_url") if season is not None else None,
        "period": _period_summary(period),
        "periods": [_period_summary(row) for row in (periods or ())],
        "is_current": bool(is_current),
        "archived": bool(archived),
        "teams": [],
        "schemes": [],
        "chosen_scheme_no": None,
        "matches": [],
        "final": None,
        "next_match": None,
    }


def _build_team_payloads(
    conn: Connection, period_id: int
) -> list[dict[str, Any]]:
    team_rows = conn.execute(
        text(
            "SELECT pt.id, pt.seed_no, pt.captain_id, pt.team_sp, "
            "       p.nickname AS captain_nickname, p.positions AS captain_positions "
            "  FROM period_teams pt "
            "  LEFT JOIN players p ON p.id = pt.captain_id "
            " WHERE pt.period_id = :pid ORDER BY pt.seed_no"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    roster_rows = conn.execute(
        text(
            "SELECT pr.player_id, pr.role, pr.slot_no, pr.mmr, pr.sp, "
            "       p.nickname, p.positions "
            "  FROM period_roster pr "
            "  LEFT JOIN players p ON p.id = pr.player_id "
            " WHERE pr.period_id = :pid"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    roster = {int(r["player_id"]): dict(r) for r in roster_rows}
    pick_rows = conn.execute(
        text(
            "SELECT dp.team_id, dp.player_id, dp.pick_no, dp.sp AS pick_sp, "
            "       p.nickname, p.positions "
            "  FROM draft_picks dp "
            "  LEFT JOIN players p ON p.id = dp.player_id "
            " WHERE dp.period_id = :pid ORDER BY dp.pick_no"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    picks_by_team: dict[int, list[dict[str, Any]]] = {}
    for row in pick_rows:
        picks_by_team.setdefault(int(row["team_id"]), []).append(dict(row))

    teams: list[dict[str, Any]] = []
    for team in team_rows:
        team_id = int(team["id"])
        captain_id = int(team["captain_id"])
        captain_roster = roster.get(captain_id) or {}
        captain_sp_raw = captain_roster.get("sp")
        captain_mmr_raw = captain_roster.get("mmr")
        captain_info = {
            "player_id": captain_id,
            "nickname": captain_roster.get("nickname") or team["captain_nickname"],
            "mmr": int(captain_mmr_raw) if captain_mmr_raw is not None else None,
            "sp": int(captain_sp_raw) if captain_sp_raw is not None else None,
            "positions": players.parse_positions_csv(
                captain_roster.get("positions") or team["captain_positions"]
            ),
        }
        members: list[dict[str, Any]] = [
            {
                "player_id": captain_id,
                "nickname": captain_info["nickname"],
                "role": "captain",
                "is_captain": True,
                "mmr": captain_info["mmr"],
                "sp": captain_info["sp"],
                "positions": captain_info["positions"],
            }
        ]
        for pick in picks_by_team.get(team_id, []):
            player_id = int(pick["player_id"])
            roster_row = roster.get(player_id) or {}
            sp_raw = roster_row.get("sp")
            if sp_raw is None:
                sp_raw = pick.get("pick_sp")
            mmr_raw = roster_row.get("mmr")
            members.append(
                {
                    "player_id": player_id,
                    "nickname": pick.get("nickname") or roster_row.get("nickname"),
                    "role": "pokemon",
                    "is_captain": False,
                    "mmr": int(mmr_raw) if mmr_raw is not None else None,
                    "sp": int(sp_raw) if sp_raw is not None else None,
                    "positions": players.parse_positions_csv(
                        roster_row.get("positions") or pick.get("positions")
                    ),
                }
            )
        teams.append(
            {
                "team_id": team_id,
                "seed_no": int(team["seed_no"]),
                "captain": captain_info,
                "team_sp": int(team["team_sp"]) if team["team_sp"] is not None else None,
                "members": members,
            }
        )
    return teams


def get_bracket_payload(
    conn: Connection, period: Any = None
) -> dict[str, Any]:
    """Build the public ``GET /api/bracket?period=all|N`` payload (read-only).

    ``period`` omitted/``all`` selects the latest period of the latest season
    (the original default behavior).  A positive integer selects that
    ``period_no`` within the latest season; invalid input raises 400
    ``validation_error`` and an unknown period raises 404 ``not_found``.
    Non-current periods are marked ``archived`` (read-only history).
    """
    scope_kind, scope_period_no = _parse_period_arg(period)
    season = players.latest_season(conn)
    if season is None:
        if scope_kind == "period":
            raise _error(404, "期次不存在", "not_found")
        return _empty_bracket_payload(None, None)

    period_rows = [
        dict(row)
        for row in conn.execute(
            text(
                f"SELECT {_PERIOD_COLUMNS} FROM periods "
                " WHERE season_id = :sid ORDER BY period_no, id"
            ),
            {"sid": int(season["id"])},
        ).mappings().all()
    ]
    latest_period = period_rows[-1] if period_rows else None
    if scope_kind == "period":
        target_period = next(
            (
                row
                for row in period_rows
                if int(row["period_no"]) == int(scope_period_no)
            ),
            None,
        )
        if target_period is None:
            raise _error(404, "期次不存在", "not_found")
    else:
        target_period = latest_period
    is_current = (
        target_period is not None
        and latest_period is not None
        and int(target_period["id"]) == int(latest_period["id"])
    )
    archived = target_period is not None and not is_current
    if target_period is None or target_period.get("status") not in ("drafted", "settled"):
        return _empty_bracket_payload(
            season,
            target_period,
            periods=period_rows,
            is_current=is_current,
            archived=archived,
        )

    period_id = int(target_period["id"])
    teams = _build_team_payloads(conn, period_id)
    briefs = _team_briefs(conn, period_id)

    pairing_rows = conn.execute(
        text(
            "SELECT scheme_no, pairs, expected, chosen, random_lot, computed_at "
            "  FROM period_pairings WHERE period_id = :pid ORDER BY scheme_no"
        ),
        {"pid": period_id},
    ).mappings().all()
    schemes: list[dict[str, Any]] = []
    chosen_scheme_no: int | None = None
    for row in pairing_rows:
        pairs = _json_loads(row["pairs"], [])
        if not isinstance(pairs, list):
            pairs = []
        raw_lot = row["random_lot"]
        lot_value: Any = None
        if raw_lot not in (None, ""):
            lot_value = _json_loads(raw_lot, raw_lot)
        entry = {
            "scheme_no": int(row["scheme_no"]),
            "pairs": pairs,
            "expected": row["expected"],
            "chosen": bool(row["chosen"]),
            "random_lot": lot_value,
        }
        schemes.append(entry)
        if entry["chosen"]:
            chosen_scheme_no = entry["scheme_no"]

    match_rows = conn.execute(
        text(
            f"SELECT {_MATCH_COLUMNS} FROM period_matches "
            " WHERE period_id = :pid "
            " ORDER BY CASE stage WHEN 'semi' THEN 0 ELSE 1 END, slot, id"
        ),
        {"pid": period_id},
    ).mappings().all()
    matches = [_serialize_match(dict(row), briefs) for row in match_rows]
    final_match = next((m for m in matches if m["stage"] == "final"), None)
    next_match = next(
        (
            m
            for m in matches
            if m["status"] == "pending"
            and m["team_a"] is not None
            and m["team_b"] is not None
        ),
        None,
    )
    payload = _empty_bracket_payload(
        season,
        target_period,
        periods=period_rows,
        is_current=is_current,
        archived=archived,
    )
    payload.update(
        {
            "teams": teams,
            "schemes": schemes,
            "chosen_scheme_no": chosen_scheme_no,
            "matches": matches,
            "final": final_match,
            "next_match": next_match,
        }
    )
    return payload


# ---------------------------------------------------------------------------
# P3-B: match result recording
# ---------------------------------------------------------------------------


def parse_played_at(value: Any) -> tuple[int, str]:
    """Parse ``played_at`` into ``(epoch_ms, canonical UTC db string)``.

    Accepts epoch milliseconds (int, not bool) or a timezone-aware ISO8601
    string (``Z`` is accepted as UTC).  Naive ISO strings are rejected because
    the contract requires an explicit timezone.  Raises :class:`ValueError`
    with a Chinese message on invalid input.
    """
    if isinstance(value, bool) or value is None:
        raise ValueError("played_at 必须为 epoch 毫秒或带时区的 ISO8601 时间")
    if isinstance(value, int):
        if value < 0:
            raise ValueError("played_at 必须为 epoch 毫秒或带时区的 ISO8601 时间")
        return value, _iso_from_ms(value)
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("played_at 必须为 epoch 毫秒或带时区的 ISO8601 时间")
        iso = raw[:-1] + "+00:00" if raw.endswith(("Z", "z")) else raw
        try:
            dt = datetime.fromisoformat(iso)
        except ValueError as exc:
            raise ValueError(
                "played_at 必须为 epoch 毫秒或带时区的 ISO8601 时间"
            ) from exc
        if dt.tzinfo is None or dt.utcoffset() is None:
            raise ValueError("played_at 的 ISO8601 时间必须包含时区（如 +08:00）")
        utc = dt.astimezone(timezone.utc)
        epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
        delta = utc - epoch
        ms = (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000
        if ms < 0:
            raise ValueError("played_at 必须为 epoch 毫秒或带时区的 ISO8601 时间")
        db_str = utc.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")
        return ms, db_str
    raise ValueError("played_at 必须为 epoch 毫秒或带时区的 ISO8601 时间")


def _parse_db_time_ms(value: Any) -> int | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        ms, _ = parse_played_at(value)
    except ValueError:
        return None
    return ms


def _clean_optional_text(raw: Any, label: str, max_len: int) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _error(400, f"{label}格式不正确", "validation_error")
    cleaned = players.clean(raw)
    if len(cleaned) > max_len:
        raise _error(400, f"{label}最多 {max_len} 字", "validation_error")
    return cleaned or None


def _parse_score(raw: Any, label: str) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise _error(400, f"{label}必须是非负整数", "validation_error")
    if raw < 0:
        raise _error(400, f"{label}必须是非负整数", "validation_error")
    return int(raw)


def _clean_dota_match_id(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise _error(400, "dota_match_id 格式不正确", "validation_error")
    if isinstance(raw, int):
        value = str(raw)
    elif isinstance(raw, str):
        value = raw.strip()
    else:
        raise _error(400, "dota_match_id 格式不正确", "validation_error")
    if not value:
        return None
    if len(value) > MAX_DOTA_MATCH_ID_LEN:
        raise _error(
            400,
            f"dota_match_id 最多 {MAX_DOTA_MATCH_ID_LEN} 字符",
            "validation_error",
        )
    return value


def _validate_played_at_range(
    played_ms: int,
    drafted_at: Any,
    now_ms: int,
) -> None:
    drafted_ms = _parse_db_time_ms(drafted_at)
    if drafted_ms is None:
        raise _error(409, "本期选人完成时间缺失，无法校验 played_at", "state_conflict")
    lower = drafted_ms - PLAYED_AT_LOOKBACK_MS
    upper = now_ms + PLAYED_AT_FUTURE_SLACK_MS
    if played_ms < lower or played_ms > upper:
        raise _error(
            400,
            "played_at 超出允许范围（本期选人完成后 7 天至当前时间 +5 分钟）",
            "validation_error",
        )


def record_match_result(
    conn: Connection,
    match_id: int,
    payload: Any,
    *,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Record or update a match result (ops, inside a write transaction).

    Implements the FR-7.2/FR-7.3 result rules: status/winner validation,
    ``played_at`` parsing + range + re-record rules, semi-final → final
    backfill/clearing, final prerequisites and desensitized audit.  Returns
    the latest public match payload plus ``ok``/``changed``/``final``.
    """
    if not isinstance(payload, Mapping):
        raise _error(400, "请求体必须是 JSON 对象", "validation_error")
    mid = _coerce_positive_int(match_id)
    if mid is None:
        raise _error(400, "比赛 ID 不合法", "validation_error")
    match = _load_match(conn, mid)
    if match is None:
        raise _error(404, "比赛不存在", "not_found")
    period_id = int(match["period_id"])
    plain_period = _load_period(conn, period_id)
    if plain_period is None:
        raise _error(404, "期次不存在", "not_found")
    season = _load_season(conn, int(plain_period["season_id"]), for_update=True)
    period = _load_period(conn, period_id, for_update=True)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    if season.get("status") in TERMINAL_SEASON_STATUSES:
        raise _error(409, "赛季已结束或提前终止，不能修改比赛结果", "state_conflict")
    if period is None:
        raise _error(404, "期次不存在", "not_found")
    if period.get("status") == "settled":
        raise _error(409, "本期已结算，不能修改比赛结果", "already_settled")
    if period.get("status") != "drafted":
        raise _error(409, "本期尚未完成选人，不能录入比赛结果", "state_conflict")
    if _parse_db_time_ms(period.get("drafted_at")) is None:
        raise _error(
            409, "本期选人完成时间缺失，不能录入比赛结果", "state_conflict"
        )

    # Re-read the match row after acquiring the period lock so concurrent
    # updates on PostgreSQL cannot leave us acting on a stale snapshot.
    locked_match = _load_match(conn, mid)
    if locked_match is None:
        raise _error(404, "比赛不存在", "not_found")
    match = locked_match

    now_ms_value, now_db = _now_pair(now_ms)

    raw_status = payload.get("status")
    if not isinstance(raw_status, str) or raw_status not in MATCH_STATUSES:
        raise _error(
            400, "status 只能是 pending/done/forfeit/void", "validation_error"
        )
    new_status = raw_status
    raw_winner = payload.get("winner_team")
    if new_status in RESULT_STATUSES:
        winner = _coerce_positive_int(raw_winner)
        if winner is None:
            raise _error(
                400,
                "状态为 done/forfeit 时必须指定胜者 winner_team",
                "validation_error",
            )
        team_a_raw = match.get("team_a")
        team_b_raw = match.get("team_b")
        if team_a_raw is None or team_b_raw is None:
            if match["stage"] == "final":
                raise _error(
                    400, "决赛两队尚未产生，不能录入决赛结果", "validation_error"
                )
            raise _error(400, "比赛队伍尚未确定，不能录入结果", "validation_error")
        team_a = int(team_a_raw)
        team_b = int(team_b_raw)
        if winner not in (team_a, team_b):
            raise _error(
                400, "winner_team 必须是本场参赛队伍之一", "validation_error"
            )
        if match["stage"] == "final":
            semi_rows = conn.execute(
                text(
                    f"SELECT {_MATCH_COLUMNS} FROM period_matches "
                    " WHERE period_id = :pid AND stage = 'semi' ORDER BY slot"
                ),
                {"pid": period_id},
            ).mappings().all()
            for semi in semi_rows:
                column = "team_a" if int(semi["slot"]) == 1 else "team_b"
                if semi["status"] == "void":
                    raise _error(
                        400,
                        "半决赛已作废，决赛两队尚未产生，不能录入决赛结果",
                        "validation_error",
                    )
                if (
                    semi["status"] in RESULT_STATUSES
                    and semi["winner_team"] != match.get(column)
                ):
                    raise _error(
                        400,
                        "决赛队伍与半决赛结果不一致，请先重新录入半决赛",
                        "validation_error",
                    )
    else:
        if raw_winner is not None:
            raise _error(
                400, "状态为 pending/void 时不能指定胜者", "validation_error"
            )
        winner = None

    score_a = _parse_score(payload.get("score_a"), "score_a")
    score_b = _parse_score(payload.get("score_b"), "score_b")
    dota_match_id = _clean_dota_match_id(payload.get("dota_match_id"))
    note_value = _clean_optional_text(payload.get("note"), "备注", MAX_NOTE_LEN)
    reason_value = _clean_optional_text(payload.get("reason"), "原因", MAX_NOTE_LEN)
    if note_value is None and reason_value is not None:
        note_value = reason_value

    if new_status in ("pending", "void"):
        new_played_at: str | None = None
    else:
        raw_played_at = payload.get("played_at")
        if raw_played_at is not None:
            try:
                played_ms, played_db = parse_played_at(raw_played_at)
            except ValueError as exc:
                raise _error(400, str(exc), "validation_error")
            _validate_played_at_range(
                played_ms, period.get("drafted_at"), now_ms_value
            )
            new_played_at = played_db
        elif match.get("played_at") not in (None, ""):
            new_played_at = match["played_at"]
        else:
            # Only membership-affecting changes require an explicit played_at;
            # no_show is orthogonal to membership replay (FR-7.6).
            has_changes = (
                conn.execute(
                    text(
                        "SELECT 1 FROM roster_changes "
                        " WHERE period_id = :pid "
                        "   AND kind IN ('less_one', 'substitute') LIMIT 1"
                    ),
                    {"pid": period_id},
                ).first()
                is not None
            )
            if has_changes:
                raise _error(
                    400,
                    "本期已有缺人/替补登记，首次录入结果时必须提供 played_at",
                    "validation_error",
                )
            new_played_at = now_db

    new_values: dict[str, Any] = {
        "status": new_status,
        "winner_team": winner,
        "score_a": score_a,
        "score_b": score_b,
        "dota_match_id": dota_match_id,
        "note": note_value,
        "played_at": new_played_at,
    }
    old_values = {
        "status": match.get("status"),
        "winner_team": match.get("winner_team"),
        "score_a": match.get("score_a"),
        "score_b": match.get("score_b"),
        "dota_match_id": match.get("dota_match_id"),
        "note": match.get("note"),
        "played_at": match.get("played_at"),
    }
    changed = any(old_values[key] != new_values[key] for key in new_values)

    is_semi = match["stage"] == "semi"
    final_row = _load_final_match(conn, period_id) if is_semi else None
    if is_semi and final_row is not None:
        if final_row["status"] != "pending" and changed:
            raise _error(
                409,
                "请先将决赛结果改回 pending，再修改半决赛",
                "state_conflict",
            )

    if changed:
        conn.execute(
            text(
                "UPDATE period_matches "
                "   SET status = :status, winner_team = :winner_team, "
                "       score_a = :score_a, score_b = :score_b, "
                "       dota_match_id = :dota_match_id, note = :note, "
                "       recorded_by = :recorded_by, recorded_at = :recorded_at, "
                "       played_at = :played_at "
                " WHERE id = :id"
            ),
            {
                **new_values,
                "recorded_by": "ops",
                "recorded_at": now_db,
                "id": mid,
            },
        )

    final_slot_changed = False
    if is_semi and final_row is not None and final_row["status"] == "pending":
        slot_column = "team_a" if int(match["slot"]) == 1 else "team_b"
        desired = winner if new_status in RESULT_STATUSES else None
        if final_row.get(slot_column) != desired:
            conn.execute(
                text(
                    f"UPDATE period_matches SET {slot_column} = :desired "
                    " WHERE id = :fid"
                ),
                {"desired": desired, "fid": int(final_row["id"])},
            )
            final_row[slot_column] = desired
            final_slot_changed = True

    if changed or final_slot_changed:
        final_after = None
        if final_row is not None:
            final_after = {
                "id": int(final_row["id"]),
                "status": final_row["status"],
                "team_a": final_row.get("team_a"),
                "team_b": final_row.get("team_b"),
            }
        audit.write_audit(
            conn,
            "ops",
            None,
            "ops.match_result",
            "period_match",
            mid,
            payload={
                "match_id": mid,
                "period_id": period_id,
                "period_no": int(period["period_no"]),
                "stage": match["stage"],
                "slot": int(match["slot"]),
                "team_a": int(match["team_a"]) if match["team_a"] is not None else None,
                "team_b": int(match["team_b"]) if match["team_b"] is not None else None,
                "old": old_values,
                "new": new_values,
                "changed": changed,
                "final_backfill": final_after,
                "final_slot_changed": final_slot_changed,
                "note": note_value,
                "reason": reason_value if reason_value is not None else note_value,
            },
            created_at=now_db,
        )

    updated = _load_match(conn, mid)
    assert updated is not None
    briefs = _team_briefs(conn, period_id)
    result = _serialize_match(updated, briefs)
    if is_semi:
        final_now = _load_final_match(conn, period_id)
        final_payload = _serialize_match(final_now, briefs) if final_now else None
    else:
        final_payload = result
    return {
        "ok": True,
        "changed": bool(changed),
        "final_slot_changed": bool(final_slot_changed),
        **result,
        "match": result,
        "final": final_payload,
    }
