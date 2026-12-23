"""P3-C: roster changes (缺人 / 替补 / 少打) and no-show marking.

Contracts (``docs/implementation-contract.md`` §1/§4, FR-7.5/FR-7.6):

- Base membership = ``period_teams.captain_id`` ∪ ``draft_picks(team_id)``.
- ``members(team, match)`` replays ``roster_changes`` with
  ``kind IN ('less_one','substitute')`` in ``seq`` order: ``out_player_id``
  leaves and a ``substitute`` adds ``in_player_id``.  Only changes whose
  ``created_at <= match.played_at`` apply to a played match (already-played
  matches are never rewritten); an unplayed match (``played_at IS NULL``) sees
  all registered changes.  ``no_show`` is **always ignored** by the membership
  replay (it is orthogonal to membership and awards).
- A player may be moved out only once (original member ``active→out`` or
  substitute ``substitute_in→out``); ``in_player_id`` is unique per period;
  nobody who was moved out can re-enter.  ``seq`` is monotonic per period.
- ``register_roster_change`` / ``register_no_show`` must run inside a write
  transaction; they lock the season and period rows (PG ``FOR UPDATE`` /
  SQLite ``BEGIN IMMEDIATE``), re-validate the period state and write a
  desensitized audit row atomically.
- Marking a no-show whose ``player_id`` is a seated captain of the period
  (``period_captains`` / ``period_teams.captain_id``) after drafting has
  started (``periods.status IN ('drafting','drafted')``) books 临阵脱逃 −7
  (``event_key = s{season}:linzhentaotao:{player}``, ``board='captain'``,
  ``period_id=NULL``) via ``ON CONFLICT(event_key) DO NOTHING``; repeated
  markings never double-book.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from app import clock
from app.services import audit, players, queries, scoring

TERMINAL_SEASON_STATUSES = frozenset({"ended_early", "finished"})
REGISTRATION_KINDS = frozenset({"substitute", "less_one"})
NO_SHOW_ALLOWED_STATUSES = frozenset({"drafting", "drafted"})
NO_SHOW_PENALTY_STATUSES = frozenset({"drafting", "drafted"})
MAX_NOTE_LEN = 500

_SEASON_COLUMNS = (
    "id, name, status, periods_total, registration_closed_at, score_lock_at, "
    "ended_at, ended_reason, league_url, created_at"
)
_PERIOD_COLUMNS = (
    "id, season_id, period_no, status, depart_epoch, close_epoch, "
    "reopen_epoch, clear_epoch, draft_epoch, boarding_seq, departed_at, "
    "closed_at, draft_started_at, drafted_at, settled_at, created_at"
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


def _coerce_player_id(value: Any, label: str) -> int:
    if isinstance(value, bool) or value is None:
        raise _error(400, f"{label}不合法", "validation_error")
    if isinstance(value, int):
        if value <= 0:
            raise _error(400, f"{label}不合法", "validation_error")
        return int(value)
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        if parsed > 0:
            return parsed
    raise _error(400, f"{label}不合法", "validation_error")


def _clean_note(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _error(400, "备注格式不正确", "validation_error")
    cleaned = players.clean(raw)
    if len(cleaned) > MAX_NOTE_LEN:
        raise _error(400, f"备注最多 {MAX_NOTE_LEN} 字", "validation_error")
    return cleaned or None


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


def _load_team(conn: Connection, team_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT id, period_id, seed_no, captain_id, team_sp "
            "  FROM period_teams WHERE id = :tid"
        ),
        {"tid": int(team_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _require_period_team(
    conn: Connection, period_id: int, team_id: Any
) -> tuple[int, dict[str, Any]]:
    tid = _coerce_player_id(team_id, "队伍 ID")
    team = _load_team(conn, tid)
    if team is None or int(team["period_id"]) != int(period_id):
        raise _error(400, "队伍不属于本期", "validation_error")
    return tid, team


def _lock_and_check_state(
    conn: Connection, period_id: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Lock season → period rows and enforce the shared write guards."""
    pid = _coerce_player_id(period_id, "期次 ID")
    plain = _load_period(conn, pid)
    if plain is None:
        raise _error(404, "期次不存在", "not_found")
    season = _load_season(conn, int(plain["season_id"]), for_update=True)
    period = _load_period(conn, pid, for_update=True)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    if period is None:
        raise _error(404, "期次不存在", "not_found")
    if season.get("status") in TERMINAL_SEASON_STATUSES:
        raise _error(409, "赛季已结束或提前终止，不能修改名单", "state_conflict")
    if period.get("status") == "settled":
        raise _error(409, "本期已结算，不能再修改名单", "already_settled")
    return season, period


def _next_seq(conn: Connection, period_id: int) -> int:
    value = conn.execute(
        text(
            "SELECT COALESCE(MAX(seq), 0) FROM roster_changes "
            " WHERE period_id = :pid"
        ),
        {"pid": int(period_id)},
    ).scalar_one()
    return int(value or 0) + 1


# ---------------------------------------------------------------------------
# Membership replay (pure + DB)
# ---------------------------------------------------------------------------


def replay_members(
    base_ids: Iterable[int],
    changes: Sequence[Mapping[str, Any]] | Iterable[Mapping[str, Any]],
    played_at: str | None = None,
) -> set[int]:
    """Replay roster changes over ``base_ids`` and return the member set.

    ``changes`` rows carry ``kind``, ``out_player_id``, ``in_player_id`` and
    optionally ``created_at``/``seq``/``id``.  Only ``less_one`` and
    ``substitute`` participate (``no_show`` is always ignored).  When
    ``played_at`` is given, changes with ``created_at > played_at`` are skipped
    (already-played matches keep their historical membership); ``played_at is
    None`` applies every registered change.
    """
    current: set[int] = {int(pid) for pid in base_ids}
    ordered = sorted(
        changes,
        key=lambda row: (
            int(row.get("seq")) if row.get("seq") is not None else 0,
            int(row.get("id")) if row.get("id") is not None else 0,
        ),
    )
    for change in ordered:
        kind = change.get("kind")
        if kind not in REGISTRATION_KINDS:
            continue
        if played_at is not None:
            created_at = change.get("created_at")
            if created_at is not None and str(created_at) > str(played_at):
                continue
        out_player = change.get("out_player_id")
        if out_player is not None:
            current.discard(int(out_player))
        in_player = change.get("in_player_id")
        if kind == "substitute" and in_player is not None:
            current.add(int(in_player))
    return current


def base_members(conn: Connection, team_id: int) -> set[int]:
    """Base membership: team captain ∪ ``draft_picks(team_id)`` players."""
    team = _load_team(conn, int(team_id))
    if team is None:
        raise LookupError(f"period_teams id={team_id} not found")
    period_id = int(team["period_id"])
    picks = conn.execute(
        text(
            "SELECT player_id FROM draft_picks "
            " WHERE period_id = :pid AND team_id = :tid"
        ),
        {"pid": period_id, "tid": int(team_id)},
    ).scalars().all()
    members_set = {int(team["captain_id"])}
    members_set.update(int(pid) for pid in picks if pid is not None)
    return members_set


def _team_change_rows(conn: Connection, team_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT id, period_id, team_id, kind, seq, out_player_id, "
            "       in_player_id, note, decided_by, created_at "
            "  FROM roster_changes "
            " WHERE team_id = :tid ORDER BY seq, id"
        ),
        {"tid": int(team_id)},
    ).mappings().all()
    return [dict(row) for row in rows]


def team_members_now(conn: Connection, team_id: int) -> set[int]:
    """Current membership for a team (all registered changes applied)."""
    base = base_members(conn, team_id)
    rows = _team_change_rows(conn, team_id)
    return replay_members(base, rows, played_at=None)


def members(conn: Connection, team_id: int, match_id: int) -> set[int]:
    """Match-scoped membership (contract §1; delegates to ``queries.members``)."""
    return queries.members(conn, team_id, match_id)


# ---------------------------------------------------------------------------
# Registration: roster-change / no-show
# ---------------------------------------------------------------------------


def _existing_out_row(
    conn: Connection, period_id: int, out_player_id: int
) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT id, team_id, kind, seq FROM roster_changes "
            " WHERE period_id = :pid AND out_player_id = :oid "
            "   AND kind IN ('less_one', 'substitute') LIMIT 1"
        ),
        {"pid": int(period_id), "oid": int(out_player_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _player_in_period_teams(
    conn: Connection, period_id: int, player_id: int
) -> list[int]:
    rows = conn.execute(
        text(
            "SELECT team_id FROM draft_picks "
            " WHERE period_id = :pid AND player_id = :pid_player "
            "UNION "
            "SELECT id AS team_id FROM period_teams "
            " WHERE period_id = :pid AND captain_id = :pid_player"
        ),
        {"pid": int(period_id), "pid_player": int(player_id)},
    ).scalars().all()
    return sorted({int(team_id) for team_id in rows})


def _is_season_or_period_captain(
    conn: Connection,
    season_id: int,
    period: dict[str, Any],
    player_id: int,
) -> bool:
    """Current-period captain exclusion for roster-change substitutes.

    Seated captains (``period_captains`` / ``period_teams.captain_id``) are
    always excluded.  For a non-idle period the remaining excluded set is the
    period's launch formal identity (``period._load_captain_context``), so a
    player promoted to active ``season_captains`` for the *next* period (due
    to a deferred withdraw/decline) is NOT treated as a current-period captain
    unless they are also a launch formal captain here.  An ``idle`` period
    uses the current active ``season_captains`` rows.
    """
    pid = int(player_id)
    period_id = int(period["id"])
    if _is_seated_captain(conn, period_id, pid):
        return True
    if period.get("status") != "idle":
        # Local import avoids a module-level cycle (period does not import
        # roster_changes, but keep the dependency one-way and lazy).
        from app.services import period as period_service

        ctx = period_service._load_captain_context(conn, int(season_id), period)
        return pid in {int(x) for x in ctx["formal_ids"]}
    row = conn.execute(
        text(
            "SELECT 1 FROM season_captains "
            " WHERE season_id = :sid AND player_id = :pid AND status = 'active' "
            " LIMIT 1"
        ),
        {"sid": int(season_id), "pid": pid},
    ).first()
    return row is not None


def _is_seated_captain(
    conn: Connection, period_id: int, player_id: int
) -> bool:
    """在任话事人: the period's seated 4 seats (``period_captains`` / team)."""
    row = conn.execute(
        text(
            "SELECT 1 FROM period_captains "
            " WHERE period_id = :period_id AND player_id = :pid "
            "UNION ALL "
            "SELECT 1 FROM period_teams "
            " WHERE period_id = :period_id AND captain_id = :pid "
            " LIMIT 1"
        ),
        {"period_id": int(period_id), "pid": int(player_id)},
    ).first()
    return row is not None


def _audit_actor_type(actor: str) -> str:
    return actor if actor in ("ops", "player", "system") else "ops"


def register_roster_change(
    conn: Connection,
    period_id: int,
    team_id: int,
    kind: str,
    out_player_id: Any,
    in_player_id: Any = None,
    note: Any = None,
    actor: str = "ops",
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Register one ``substitute`` / ``less_one`` roster change.

    Must run inside a write transaction.  Returns the new row fields plus
    ``ok: true`` and the team's current member ids after the change.
    """
    if kind not in REGISTRATION_KINDS:
        raise _error(
            400, "kind 只能是 substitute 或 less_one", "validation_error"
        )
    season, period = _lock_and_check_state(conn, period_id)
    pid = int(period["id"])
    sid = int(season["id"])
    if period.get("status") != "drafted":
        raise _error(
            409, "仅选人完成（drafted）后可登记缺人/替补", "state_conflict"
        )
    tid, team = _require_period_team(conn, pid, team_id)
    out_id = _coerce_player_id(out_player_id, "换下玩家 ID")
    note_text = _clean_note(note)
    in_id: int | None
    if kind == "less_one":
        if in_player_id is not None:
            raise _error(
                400, "少打登记不能填写替补玩家 in_player_id", "validation_error"
            )
        in_id = None
    else:
        if in_player_id is None:
            raise _error(
                400, "替补登记必须填写替补玩家 in_player_id", "validation_error"
            )
        in_id = _coerce_player_id(in_player_id, "替补玩家 ID")
        if in_id == out_id:
            raise _error(
                400, "换下玩家与替补玩家不能是同一人", "validation_error"
            )

    existing_out = _existing_out_row(conn, pid, out_id)
    if existing_out is not None:
        raise _error(400, "该玩家已登记过换下/少打，不能重复登记", "validation_error")

    before_members = team_members_now(conn, tid)
    if out_id not in before_members:
        raise _error(
            400, "该玩家不在队伍当前成员中，不能登记换下/少打", "validation_error"
        )

    if kind == "substitute":
        assert in_id is not None
        eligible = {
            int(row["id"])
            for row in queries.eligible_registered_players(conn, sid)
        }
        if in_id not in eligible:
            raise _error(400, "替补必须是有效报名者", "validation_error")
        if _is_season_or_period_captain(conn, sid, period, in_id):
            raise _error(400, "话事人不能作为替补", "validation_error")
        existing_in = conn.execute(
            text(
                "SELECT 1 FROM roster_changes "
                " WHERE period_id = :pid AND in_player_id = :iid LIMIT 1"
            ),
            {"pid": pid, "iid": in_id},
        ).first()
        if existing_in is not None:
            raise _error(
                400, "该玩家本期已作为替补登记过", "validation_error"
            )
        existing_out_any = conn.execute(
            text(
                "SELECT 1 FROM roster_changes "
                " WHERE period_id = :pid AND out_player_id = :iid "
                "   AND kind IN ('less_one', 'substitute') LIMIT 1"
            ),
            {"pid": pid, "iid": in_id},
        ).first()
        if existing_out_any is not None:
            raise _error(
                400,
                "该玩家本期已被登记换下/少打，不能作为替补再加入",
                "validation_error",
            )
        if in_id in before_members:
            raise _error(400, "该玩家已是本队当前成员", "validation_error")
        team_history = _team_change_rows(conn, tid)
        ever_team = base_members(conn, tid) | {
            int(row["in_player_id"])
            for row in team_history
            if row.get("in_player_id") is not None
        }
        if in_id in ever_team:
            raise _error(
                400,
                "该玩家曾属于本队（含已少打/换下），不能作为替补再加入",
                "validation_error",
            )
        other_teams = [
            team_id
            for team_id in _player_in_period_teams(conn, pid, in_id)
            if int(team_id) != tid
        ]
        if other_teams:
            raise _error(
                400,
                "该玩家本期已在其他队伍名单中，不能作为替补",
                "validation_error",
            )

    seq = _next_seq(conn, pid)
    _now_ms_value, now_db = _now_pair(now_ms)
    try:
        change_id = int(
            conn.execute(
                text(
                    "INSERT INTO roster_changes "
                    "  (period_id, team_id, kind, seq, out_player_id, in_player_id, "
                    "   note, decided_by, created_at) "
                    "VALUES (:period_id, :team_id, :kind, :seq, :out_player_id, "
                    "        :in_player_id, :note, :decided_by, :created_at) "
                    "RETURNING id"
                ),
                {
                    "period_id": pid,
                    "team_id": tid,
                    "kind": kind,
                    "seq": seq,
                    "out_player_id": out_id,
                    "in_player_id": in_id,
                    "note": note_text,
                    "decided_by": actor,
                    "created_at": now_db,
                },
            ).scalar_one()
        )
    except IntegrityError as exc:
        raise _error(409, "名单变更冲突，请刷新后重试", "state_conflict") from exc

    after_members = team_members_now(conn, tid)
    audit.write_audit(
        conn,
        _audit_actor_type(actor),
        None,
        "ops.roster_change",
        "roster_change",
        change_id,
        payload={
            "roster_change_id": change_id,
            "period_id": pid,
            "period_no": int(period["period_no"]),
            "season_id": sid,
            "team_id": tid,
            "kind": kind,
            "seq": seq,
            "out_player_id": out_id,
            "in_player_id": in_id,
            "note": note_text,
            "reason": note_text,
            "before_members": sorted(before_members),
            "after_members": sorted(after_members),
            "old": {"members": sorted(before_members)},
            "new": {"members": sorted(after_members)},
        },
        created_at=now_db,
    )
    return {
        "ok": True,
        "id": change_id,
        "seq": seq,
        "period_id": pid,
        "team_id": tid,
        "kind": kind,
        "out_player_id": out_id,
        "in_player_id": in_id,
        "note": note_text,
        "decided_by": actor,
        "created_at": now_db,
        "members": sorted(after_members),
    }


def _mark_no_show_penalty(
    conn: Connection,
    *,
    season: dict[str, Any],
    period: dict[str, Any],
    player_id: int,
    note_text: str | None,
    now_db: str,
) -> dict[str, Any]:
    """Book 临阵脱逃 −7 for a seated captain after drafting started."""
    season_id = int(season["id"])
    event_key = scoring.linzhentaotao_event_key(season_id, player_id)
    ledger_note = note_text or "选人开始后放鸽子"
    result = conn.execute(
        text(
            "INSERT INTO points_ledger "
            "  (season_id, period_id, player_id, title_code, delta, board, "
            "   counterpart_id, match_id, pick_no, event_key, note, created_at) "
            "VALUES (:season_id, NULL, :player_id, 'linzhentaotao', -7, 'captain', "
            "        NULL, NULL, NULL, :event_key, :note, :created_at) "
            "ON CONFLICT(event_key) DO NOTHING"
        ),
        {
            "season_id": season_id,
            "player_id": int(player_id),
            "event_key": event_key,
            "note": ledger_note,
            "created_at": now_db,
        },
    )
    inserted = int(getattr(result, "rowcount", 0) or 0) == 1
    row = conn.execute(
        text(
            "SELECT id, season_id, period_id, player_id, title_code, delta, "
            "       board, event_key, note, created_at "
            "  FROM points_ledger WHERE event_key = :event_key"
        ),
        {"event_key": event_key},
    ).mappings().first()
    return {
        "applied": True,
        "inserted": inserted,
        "already_exists": not inserted,
        "event_key": event_key,
        "title_code": "linzhentaotao",
        "delta": -7,
        "board": "captain",
        "period_id": None,
        "player_id": int(player_id),
        "ledger_id": int(row["id"]) if row is not None else None,
        "created_at": row["created_at"] if row is not None else now_db,
    }


def register_no_show(
    conn: Connection,
    period_id: int,
    team_id: int,
    player_id: Any,
    note: Any = None,
    actor: str = "ops",
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Mark a no-show (``kind='no_show'``); never changes member sets.

    Idempotent per (period, team, player): a repeated marking returns the
    existing row with ``changed=False`` and never writes a duplicate audit.
    When the player is a seated captain after drafting started, the 临阵脱逃
    −7 ledger row is ensured in the same transaction (``event_key`` idempotent).
    """
    season, period = _lock_and_check_state(conn, period_id)
    pid = int(period["id"])
    sid = int(season["id"])
    if period.get("status") not in NO_SHOW_ALLOWED_STATUSES:
        raise _error(
            409, "当前期次状态不能登记放鸽子（需已开始选人）", "state_conflict"
        )
    tid, team = _require_period_team(conn, pid, team_id)
    player = _coerce_player_id(player_id, "玩家 ID")
    note_text = _clean_note(note)
    _now_ms_value, now_db = _now_pair(now_ms)

    player_row = conn.execute(
        text("SELECT id, nickname FROM players WHERE id = :pid"),
        {"pid": player},
    ).mappings().first()
    if player_row is None:
        raise _error(400, "玩家不存在", "validation_error")
    base = base_members(conn, tid)
    current = team_members_now(conn, tid)
    rows = _team_change_rows(conn, tid)
    associated = base | current
    for row in rows:
        for key in ("out_player_id", "in_player_id"):
            if row.get(key) is not None:
                associated.add(int(row[key]))
    if player not in associated:
        raise _error(400, "该玩家不属于该队伍", "validation_error")

    existing = conn.execute(
        text(
            "SELECT id, period_id, team_id, kind, seq, out_player_id, "
            "       in_player_id, note, decided_by, created_at "
            "  FROM roster_changes "
            " WHERE period_id = :pid AND team_id = :tid "
            "   AND kind = 'no_show' AND out_player_id = :player "
            " ORDER BY id LIMIT 1"
        ),
        {"pid": pid, "tid": tid, "player": player},
    ).mappings().first()

    is_captain = _is_seated_captain(conn, pid, player)
    penalty: dict[str, Any] | None
    if existing is not None:
        change_id = int(existing["id"])
        seq = int(existing["seq"])
        created_at = existing["created_at"]
        stored_note = existing["note"]
        changed = False
        if is_captain and period.get("status") in NO_SHOW_PENALTY_STATUSES:
            penalty = _mark_no_show_penalty(
                conn,
                season=season,
                period=period,
                player_id=player,
                note_text=stored_note,
                now_db=now_db,
            )
        else:
            penalty = None
    else:
        seq = _next_seq(conn, pid)
        try:
            change_id = int(
                conn.execute(
                    text(
                        "INSERT INTO roster_changes "
                        "  (period_id, team_id, kind, seq, out_player_id, in_player_id, "
                        "   note, decided_by, created_at) "
                        "VALUES (:period_id, :team_id, 'no_show', :seq, :out_player_id, "
                        "        NULL, :note, :decided_by, :created_at) "
                        "RETURNING id"
                    ),
                    {
                        "period_id": pid,
                        "team_id": tid,
                        "seq": seq,
                        "out_player_id": player,
                        "note": note_text,
                        "decided_by": actor,
                        "created_at": now_db,
                    },
                ).scalar_one()
            )
        except IntegrityError as exc:
            raise _error(409, "名单变更冲突，请刷新后重试", "state_conflict") from exc
        created_at = now_db
        stored_note = note_text
        changed = True
        if is_captain and period.get("status") in NO_SHOW_PENALTY_STATUSES:
            penalty = _mark_no_show_penalty(
                conn,
                season=season,
                period=period,
                player_id=player,
                note_text=note_text,
                now_db=now_db,
            )
        else:
            penalty = None
        audit.write_audit(
            conn,
            _audit_actor_type(actor),
            None,
            "ops.no_show",
            "roster_change",
            change_id,
            payload={
                "roster_change_id": change_id,
                "period_id": pid,
                "period_no": int(period["period_no"]),
                "season_id": sid,
                "team_id": tid,
                "kind": "no_show",
                "seq": seq,
                "player_id": player,
                "out_player_id": player,
                "note": note_text,
                "reason": note_text,
                "captain": bool(is_captain),
                "members_unchanged": True,
                "members": sorted(current),
                "linzhentaotao": penalty,
            },
            created_at=now_db,
        )

    return {
        "ok": True,
        "changed": changed,
        "id": change_id,
        "seq": seq,
        "period_id": pid,
        "team_id": tid,
        "kind": "no_show",
        "out_player_id": player,
        "in_player_id": None,
        "player_id": player,
        "note": stored_note,
        "decided_by": actor if changed else (existing["decided_by"] if existing else actor),
        "created_at": created_at,
        "members": sorted(team_members_now(conn, tid)),
        "captain": bool(is_captain),
        "linzhentaotao": penalty,
    }
