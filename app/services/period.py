"""Period attendance state machine, acting captains and boarding queue (P2-A).

The service operates on a SQLAlchemy ``Connection``.  Write helpers **must** be
called inside :func:`app.db.write_tx` / :func:`app.db.write_connect`; the
router opens the transaction, requires a player session and records the
per-player write rate limit before calling into this module.  All write helpers
re-read the latest period row with ``SELECT ... FOR UPDATE`` on PostgreSQL
(SQLite ``BEGIN IMMEDIATE`` already serialises writers) and then re-check the
state before mutating anything.

State machine (``periods.status``, requirements §5.2 / FR-4, P9.1)
-----------------------------------------------------------------
``idle`` --4/4 depart--> ``boarding``
``boarding`` --2/4 clear--> ``idle``
``boarding`` --same-version 4/4 start_draft--> ``drafting``
``drafting`` -> ``drafted`` -> ``settled`` (frozen snapshots)

There is no separate ``closed`` / ``close`` / ``reopen`` state or action;
``start_draft`` is the sole final confirmation and freeze entry point.

Presence and acting captains (FR-3.10 / FR-4.2 / contract §2)
-------------------------------------------------------------
- ``period_captain_presence(period_id, player_id, present)``: every active
  formal captain and every substitute captain (full ``ranking`` ranks 5 and 6)
  may click ``depart`` (present=1).  ``undepart`` (present=0) is allowed in
  ``idle`` before launch, or for a non-seated substitute withdrawing acting
  willingness in ``boarding`` while keeping their pokemon boarding row; a
  seated captain leaves via ``jump``.  A missing row means "not coming".
- Formal captains are the ``season_captains`` rows with ``status='active'``
  (this includes a substitute who was permanently promoted via
  ``elected_via='substitute'``).  For a non-idle period the formal/substitute
  sets are the period's **launch identity**: in-period withdraw/decline
  audits whose ``current_period_effect`` is ``deferred_to_next_period`` or
  ``frozen`` are rolled back in memory (undo promoted active player, restore
  withdrawn/removed-active player) so ``boarding``/``drafting``/``drafted``
  display, seats, boarding, start-draft and substitute eligibility stay
  stable; the promoted substitute applies from the next period.  Only captain changes recorded **after** the latest completed
  launch (idle ``depart`` 4/4 -> ``boarding``) or completed ``clear``
  (``clear`` 2/4 -> ``idle``) audit are rolled back; an earlier launch's
  deferred change must not leak across a completed clear and re-launch.
  Incomplete clear clicks are not boundaries.  An ``idle`` period uses the
  current active rows (immediate).  Substitute captains are derived from the
  latest closed ``captain_vote_rounds.result['ranking']`` entries at ranks 5
  and 6, excluding promoted captains (except mid-period promotions in a
  non-idle period) and ``captain_declines`` rows.
- 在任 4 席 = present formal captains first (up to 4), then present substitutes
  in ranking order (5 then 6) filling the remaining seats.  Each recalc
  rewrites ``period_captains`` (``seed_no`` ordered by MMR ascending with
  ``app.rng.lot()`` tie-breaks, ``source='captain'|'acting'``,
  ``replaced_player_id`` = missing formal captain for an acting seat) and
  appends ``fill`` / ``evict`` rows to ``period_acting_captains``.
- During ``boarding``, depart/undepart/jump recalculate seats immediately.
  ``drafting`` and later freeze ``period_captains`` and the 20-player
  ``period_roster`` snapshot written atomically by ``start_draft``.

Epoch semantics (dev-plan §2.3 / contract §2.1)
-----------------------------------------------
``depart_epoch/clear_epoch/draft_epoch`` start at 0 and only increase.
``depart`` 4/4 launch, ``clear`` 2/4 and ``start_draft`` 4/4 transition
increment all three in the same transaction.  ``draft_epoch`` additionally
increments whenever the proposed lock list (seated captains by seed + ordered
top-16 pokemon) changes during ``boarding``; queue-tail-only changes do not
bump it.  ``period_actions`` rows are deduplicated per (period, action, epoch,
captain); old versions remain as audit only.  Legacy ``close``/``reopen``
actions are preserved as historical rows only.

Action count display (``GET /api/period``)
------------------------------------------
For each action the payload exposes the current-epoch deduplicated click
count.  The action whose threshold produced the current state ("just
completed") instead reports the previous epoch (``epoch - 1``) count, i.e.
``4/4`` / ``3/3`` / ``2/2`` with the captains who clicked.  Current-action
counts for ``clear``/``start_draft`` are intersected with
the current 在任 4 席 seats so a stale click from a seat holder who left is not
counted; ``depart`` counts all formal/substitute clicks in the epoch.

Boarding order & candidate slot freeze (FR-4.3)
-----------------------------------------------
``boardings.seq`` comes from ``periods.boarding_seq`` (monotonic; never reset
by clear).  Rows with ``status='on'`` are ordered by ``seq``; the
first 16 non-frozen rows are the on-board pokemon, the rest queue.  If an
acting substitute already has a ``boardings`` row it is "frozen": excluded
from both the 16 seats and the queue, so later queue members move up into the
16 temporarily.  Evicting the substitute un-freezes the row and it returns to its
original ``seq`` position (a temporary fill-in drops back to the queue); if the
substitute remains seated until ``start_draft`` the freeze is void and their
boarding row is discarded while the temporary fill-in stays in the snapshot.

Service payload shapes (JSON contract for the router/frontend)
------------------------------------
``GET /api/period`` returns::

    {
      "now_ms": int,
      "status": str | None,                 # periods.status or None
      "season": {id, name, status, periods_total, registration_closed_at,
                 score_lock_at, ended_at, ended_reason, league_url,
                 created_at} | null,
      "period": null | {
        "id", "season_id", "period_no", "status",
        "depart_epoch", "clear_epoch", "draft_epoch", "boarding_seq",
        "departed_at", "draft_started_at", "drafted_at",
        "settled_at", "created_at",
        "captains": [                     # 在任 4 席 (period_captains, seed order)
          {"player_id", "nickname", "seed_no", "source": "captain"|"acting",
           "replaced_player_id", "replaced_nickname", "is_acting",
           "mmr", "sp", "positions"}
        ],
        "formal_captains": [              # active season_captains (base seeds)
          {"player_id", "nickname", "base_seed_no", "elected_via",
           "present", "seated", "seed_no", "source", "replaced_player_id",
           "mmr", "sp"}
        ],
        "substitutes": [                  # ranking ranks 5, 6
          {"player_id", "nickname", "rank", "present", "seated",
           "seed_no", "replaced_player_id", "mmr", "sp"}
        ],
        "boarding": {
          "limit": 16,
          "on_board_count": int,
          "total_on_count": int,          # all visible status='on' rows
          "on_board": [{"player_id", "nickname", "seq", "slot_no", "mmr",
                        "sp", "positions", "is_me", "frozen": false}],
          "queue": [{"player_id", "nickname", "seq", "mmr", "sp",
                     "positions", "is_me", "frozen": false}],
          "frozen": [{"player_id", "nickname", "seq", "mmr", "sp",
                      "positions", "is_me", "frozen": true}]
        },
        "roster": [                       # period_roster snapshot (drafting+)
          {"player_id", "nickname", "role": "captain"|"pokemon",
           "slot_no", "mmr", "sp"}
        ],
        "actions": {
          "depart"|"clear"|"start_draft": {
            "key", "count", "required", "epoch", "completed", "allowed",
            "clicked_player_ids": [int],
            "captains": [{"player_id", "nickname", "clicked", ...}]
          }
        },
        "action_counts": {"depart", "clear", "start_draft"}
      },
      "action_counts": {"depart": int, "clear": int, "start_draft": int},
      "last_action": null | {"action", "epoch", "count", "required",
                             "captain_id", "captain_ids", "at",
                             "status_after"},
      "my_actions": {"depart": bool, "clear": bool, "start_draft": bool},
      "my_role": null | "captain" | "substitute" | "player",
      "my": null | {"player_id", "nickname", "role", "period_role",
                    "seated", "present", "seed_no", "source",
                    "is_formal_captain", "is_substitute", "is_seated_captain",
                    "on_board", "queued", "frozen", "board_seq",
                    "can_board", "can_leave", "can_jump", "can_depart",
                    "can_undepart", "can_click_actions"}
    }

``my`` / ``my_role`` are derived from the session cookie (``my`` is ``null``
for guests) and contain only public player fields; private columns (Steam
friend code, WeChat nickname, password hash, IP hash, session tokens) are
never selected.

All ``POST /api/period/*`` endpoints return the same state payload plus
``{"ok": true, "action": "<verb>", "changed": bool}``.  Repeated clicks are
idempotent (``changed`` false); an already-advanced state returns ``409`` and
``drafting``/later freezes every period write.

P2-A / P2-B handoff
-------------------
``POST /api/period/start-draft`` creates the four ``period_teams`` rows
(``seed_no`` and ``captain_id`` from ``period_captains``, ``team_sp`` NULL)
and initialises ``draft_state`` with the snake pick order, ``status='running'``,
``current_pick_no=1`` and the first turn's ``turn_started_at_ms`` /
``turn_void_at_ms`` (``turn_ms + grace_ms`` from config).  P2-B's
``app/services/draft.py`` owns every later ``draft_state`` / ``draft_picks`` /
``draft_events`` transition and can consume this row directly.
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import HTTPException
from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection

from app import clock, config, rng
from app.services import audit, players as players_service, queries, scoring

CAPTAIN_SLOTS = 4
SUBSTITUTE_RANKS = (5, 6)
BOARDING_SLOTS = 16
ACTIONS = ("depart", "clear", "start_draft")
ACTION_REQUIRED: dict[str, int] = {
    "depart": 4,
    "clear": 2,
    "start_draft": 4,
}
EPOCH_COLUMNS: dict[str, str] = {
    "depart": "depart_epoch",
    "clear": "clear_epoch",
    "start_draft": "draft_epoch",
}
ACTION_ALLOWED_STATES: dict[str, frozenset[str]] = {
    "depart": frozenset({"idle", "boarding"}),
    "clear": frozenset({"boarding"}),
    "start_draft": frozenset({"boarding"}),
}
TERMINAL_SEASON_STATUSES = frozenset({"ended_early", "finished"})
ELIGIBLE_PLAYER_STATUSES = ("registered", "active")

_SEASON_COLUMNS = (
    "id, name, status, periods_total, registration_closed_at, score_lock_at, "
    "ended_at, ended_reason, league_url, created_at"
)
_PERIOD_COLUMNS = (
    "id, season_id, period_no, status, depart_epoch, clear_epoch, "
    "draft_epoch, boarding_seq, departed_at, draft_started_at, drafted_at, "
    "settled_at, created_at"
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _error(status_code: int, detail: str, code: str, **extra: Any) -> HTTPException:
    payload: dict[str, Any] = {"detail": detail, "code": code}
    payload.update(extra)
    return HTTPException(status_code=status_code, detail=payload)


def _now_ms(now_ms: int | None = None) -> int:
    return clock.now_ms() if now_ms is None else int(now_ms)


def _iso_from_ms(ms: int) -> str:
    """UTC ISO8601 text identical in shape to :func:`app.clock.db_now`."""
    from datetime import datetime, timezone

    seconds, millis = divmod(int(ms), 1000)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(
        microsecond=millis * 1000
    )
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _json_loads(raw: Any, default: Any = None) -> Any:
    if raw is None or raw == "":
        return default
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _int_or_zero(value: Any) -> int:
    if value is None or value == "":
        return 0
    return int(value)


def _is_postgres(conn: Connection) -> bool:
    return conn.dialect.name == "postgresql"


def _is_eligible_row(row: Any) -> bool:
    if row is None:
        return False
    status = row.get("status") if hasattr(row, "get") else row["status"]
    anonymized = row.get("anonymized_at") if hasattr(row, "get") else row["anonymized_at"]
    return status in ELIGIBLE_PLAYER_STATUSES and anonymized in (None, "")


def _eligible_ids(conn: Connection, season_id: int) -> set[int]:
    """Effective registrants via the shared query contract (contract §1)."""
    return {
        int(row["id"])
        for row in queries.eligible_registered_players(conn, int(season_id))
    }


# ---------------------------------------------------------------------------
# Loading helpers
# ---------------------------------------------------------------------------


def _load_season(conn: Connection, *, for_update: bool = False) -> dict[str, Any] | None:
    sql = f"SELECT {_SEASON_COLUMNS} FROM seasons ORDER BY id DESC LIMIT 1"
    if for_update and _is_postgres(conn):
        sql += " FOR UPDATE"
    row = conn.execute(text(sql)).mappings().first()
    return dict(row) if row is not None else None


def _load_period(
    conn: Connection, season_id: int, *, for_update: bool = False
) -> dict[str, Any] | None:
    sql = (
        f"SELECT {_PERIOD_COLUMNS} FROM periods "
        " WHERE season_id = :season_id "
        " ORDER BY period_no DESC, id DESC LIMIT 1"
    )
    if for_update and _is_postgres(conn):
        sql += " FOR UPDATE"
    row = conn.execute(text(sql), {"season_id": int(season_id)}).mappings().first()
    return dict(row) if row is not None else None


def _fetch_players(conn: Connection, ids: list[int] | set[int]) -> dict[int, dict[str, Any]]:
    unique = sorted({int(i) for i in ids if i is not None})
    if not unique:
        return {}
    stmt = text(
        "SELECT id, nickname, mmr, positions, intro, status, anonymized_at "
        "  FROM players WHERE id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    rows = conn.execute(stmt, {"ids": unique}).mappings().all()
    return {int(row["id"]): dict(row) for row in rows}


def _player_public(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """Public fields only (never steam/wechat/password/session columns)."""
    if row is None:
        return None
    mmr_raw = row.get("mmr")
    mmr = int(mmr_raw) if mmr_raw is not None else None
    return {
        "player_id": int(row["id"]),
        "nickname": row.get("nickname"),
        "mmr": mmr,
        "sp": scoring.sp(mmr) if mmr is not None else None,
        "positions": players_service.parse_positions_csv(row.get("positions")),
        "intro": row.get("intro") or "",
    }


def _require_eligible_player(
    conn: Connection, player_id: int, season_id: int | None = None
) -> dict[str, Any]:
    info = _fetch_players(conn, [player_id]).get(int(player_id))
    if season_id is not None:
        eligible = int(player_id) in _eligible_ids(conn, season_id)
    else:
        eligible = _is_eligible_row(info)
    if not eligible or info is None:
        raise _error(401, "仅报名的选手可操作", "unauthorized")
    return info


def _load_substitutes(
    conn: Connection,
    season_id: int,
    formal_ids: set[int],
    declined_ids: set[int],
    eligible: set[int],
    promoted_after_launch: set[int] | None = None,
) -> list[dict[str, Any]]:
    """Derive substitute captains (full ranking ranks 5 and 6, in order).

    ``promoted_after_launch`` holds players elected to active during the
    current (non-idle) period.  A period keeps its launch identity (FR-3.10 /
    TC-41), so a substitute promoted mid-period must still be offered as the
    launch substitute; they only become unavailable from the next period on.
    """
    row = conn.execute(
        text(
            "SELECT result FROM captain_vote_rounds "
            " WHERE season_id = :sid AND round_no = 1 AND status = 'closed' "
            " ORDER BY id DESC LIMIT 1"
        ),
        {"sid": int(season_id)},
    ).mappings().first()
    if row is None:
        return []
    stored = _json_loads(row.get("result"), None)
    ranking = stored.get("ranking") if isinstance(stored, dict) else None
    if not isinstance(ranking, list):
        return []

    # Anyone who has ever served as a season captain (active or withdrawn,
    # including a promoted substitute who later declined/withdrew) must not be
    # offered as a substitute again (FR-3.10 / TC-41).  Exception: for a
    # non-idle period, players promoted to active after that period launched
    # still hold their launch substitute identity.
    served_ids = {
        int(x)
        for x in conn.execute(
            text("SELECT player_id FROM season_captains WHERE season_id = :sid"),
            {"sid": int(season_id)},
        )
        .scalars()
        .all()
    }
    if promoted_after_launch:
        served_ids.difference_update(int(pid) for pid in promoted_after_launch)

    entries: list[tuple[int, int]] = []
    for item in ranking:
        if not isinstance(item, dict):
            continue
        raw_rank = item.get("rank")
        raw_pid = item.get("player_id")
        if isinstance(raw_pid, bool) or raw_pid is None:
            continue
        try:
            pid = int(raw_pid)
        except (TypeError, ValueError):
            continue
        try:
            rank = int(raw_rank) if raw_rank is not None else 0
        except (TypeError, ValueError):
            rank = 0
        is_substitute = rank in SUBSTITUTE_RANKS or (
            bool(item.get("substitute")) and 0 < rank <= SUBSTITUTE_RANKS[-1]
        )
        if not is_substitute:
            continue
        if pid in formal_ids or pid in declined_ids or pid in served_ids:
            continue
        entries.append((rank if rank > 0 else SUBSTITUTE_RANKS[0], pid))
    if not entries:
        return []
    entries.sort(key=lambda pair: (pair[0], pair[1]))

    info = _fetch_players(conn, [pid for _, pid in entries])
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for rank, pid in entries:
        if pid in seen:
            continue
        if pid not in eligible:
            continue
        prow = info.get(pid)
        if prow is None:
            continue
        seen.add(pid)
        mmr = _int_or_zero(prow.get("mmr"))
        out.append(
            {
                "player_id": pid,
                "nickname": prow.get("nickname"),
                "mmr": mmr,
                "sp": scoring.sp(mmr),
                "positions": players_service.parse_positions_csv(prow.get("positions")),
                "intro": prow.get("intro") or "",
                "kind": "substitute",
                "rank": rank,
            }
        )
    return out


def _safe_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _period_identity_boundary_audit_id(
    conn: Connection, period_id: int
) -> int | None:
    """Latest completed launch/clear audit id for the period's identity.

    A launch is a ``period.depart`` audit with ``transitioned: True``
    (idle -> boarding); a completed clear is a ``period.clear`` audit that
    returned the period to ``idle`` (``status_after == 'idle'``; completion
    audits also carry ``valid_clicker_ids``).  Intermediate clear clicks keep
    the old status and are ignored.
    """
    rows = conn.execute(
        text(
            "SELECT id, action, payload FROM audit_logs "
            " WHERE target_type = 'period' AND target_id = :pid "
            "   AND action IN ('period.depart', 'period.clear') "
            " ORDER BY id ASC"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    boundary: int | None = None
    for row in rows:
        payload = _json_loads(row.get("payload"), None)
        if not isinstance(payload, dict):
            continue
        payload_period = _safe_int(payload.get("period_id"))
        if payload_period is not None and payload_period != int(period_id):
            continue
        action = str(row.get("action") or "")
        completed = False
        if action == "period.depart":
            completed = payload.get("transitioned") is True
        elif action == "period.clear":
            completed = (
                payload.get("status_after") == "idle"
                or payload.get("transitioned") is True
            )
        if completed:
            boundary = int(row["id"])
    return boundary


def _deferred_captain_change_events(
    conn: Connection, season_id: int, period_id: int
) -> list[dict[str, Any]]:
    """In-period captain changes whose formal effect was deferred/frozen.

    These audit rows are recorded by :mod:`app.services.ops` when a captain
    withdraws or a substitute declines while the current period is already
    underway (``boarding``/``drafting``/``drafted``/``settled``)
    or the season ends early.  They are rolled back in memory so the current
    period keeps its launch formal/substitute identity.

    Only changes recorded after the period's latest completed launch/clear
    audit count: a completed clear resets the period identity and a later
    re-launch must not roll back captain changes from the earlier launch.
    """
    boundary_id = _period_identity_boundary_audit_id(conn, period_id)
    sql = (
        "SELECT id, action, payload FROM audit_logs "
        " WHERE action IN ('ops.captain_withdraw', 'ops.captain_decline') "
    )
    params: dict[str, Any] = {}
    if boundary_id is not None:
        sql += " AND id > :boundary_id "
        params["boundary_id"] = boundary_id
    sql += " ORDER BY id ASC"
    rows = conn.execute(text(sql), params).mappings().all()
    events: list[dict[str, Any]] = []
    for row in rows:
        payload = _json_loads(row.get("payload"), None)
        if not isinstance(payload, dict):
            continue
        payload_season = _safe_int(payload.get("season_id"))
        if payload_season is not None and payload_season != int(season_id):
            continue
        current_period = payload.get("current_period")
        if not isinstance(current_period, dict):
            continue
        if _safe_int(current_period.get("id")) != int(period_id):
            continue
        effect = payload.get("current_period_effect")
        if effect is None:
            effect = current_period.get("effect")
        if effect not in ("deferred_to_next_period", "frozen"):
            continue
        events.append(
            {
                "id": int(row["id"]),
                "action": str(row["action"]),
                "payload": payload,
            }
        )
    return events


def _launch_seed_order(
    events: list[dict[str, Any]],
    active: dict[int, dict[str, Any]],
) -> list[int]:
    """Reconstruct launch seed order for a non-idle period.

    The earliest deferred event carries the post-event ``seed_order`` (all
    active captains re-seeded by MMR after a promotion).  Removing the
    promoted player and re-inserting the removed captain at
    ``seed_no_before`` recovers the launch order.
    """
    launch_ids = set(active)
    order: list[int] = []
    if events:
        first = events[0]
        payload = first["payload"]
        promoted = _safe_int(payload.get("promoted_player_id"))
        raw_order = payload.get("seed_order")
        if isinstance(raw_order, list):
            remaining: list[int] = []
            for item in raw_order:
                pid = _safe_int(item)
                if (
                    pid is not None
                    and pid in launch_ids
                    and pid != promoted
                    and pid not in remaining
                ):
                    remaining.append(pid)
            removed = _safe_int(payload.get("player_id"))
            should_restore = first["action"] == "ops.captain_withdraw" or bool(
                payload.get("removed_active")
            )
            if (
                should_restore
                and removed is not None
                and removed in launch_ids
                and removed not in remaining
            ):
                seed_before = _safe_int(payload.get("seed_no_before"))
                if seed_before is None:
                    seed_before = active[removed].get("seed_no")
                pos = (
                    int(seed_before) - 1
                    if isinstance(seed_before, int) and seed_before > 0
                    else len(remaining)
                )
                pos = max(0, min(pos, len(remaining)))
                remaining.insert(pos, removed)
            order = remaining
    if not order:
        order = sorted(
            launch_ids,
            key=lambda pid: (
                active[pid]["seed_no"]
                if active[pid].get("seed_no") is not None
                else 10**9,
                pid,
            ),
        )
    for pid in sorted(launch_ids):
        if pid not in order:
            order.append(pid)
    return order


def _load_captain_context(
    conn: Connection,
    season_id: int,
    period: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Formal captains + ranking-derived substitute captains.

    For a non-idle period the formal/substitute sets reflect the launch
    identity of that period: in-period withdraw/decline audits with effect
    ``deferred_to_next_period``/``frozen`` are rolled back in reverse order
    (undo promoted player, restore withdrawn/removed-active player).  An
    ``idle`` period (or no period) uses the current ``season_captains`` rows,
    so idle-period changes still apply immediately.
    """
    eligible = _eligible_ids(conn, season_id)
    if isinstance(period, int) and not isinstance(period, bool):
        period = _load_period_row(conn, period)
    rows_by_pid: dict[int, dict[str, Any]] = {}
    for row in conn.execute(
        text(
            "SELECT sc.player_id, sc.seed_no AS base_seed_no, sc.elected_via, "
            "       sc.status AS captain_status, p.nickname, p.mmr, p.positions, "
            "       p.intro, p.status AS player_status, p.anonymized_at "
            "  FROM season_captains sc "
            "  JOIN players p ON p.id = sc.player_id "
            " WHERE sc.season_id = :sid"
        ),
        {"sid": int(season_id)},
    ).mappings().all():
        rows_by_pid[int(row["player_id"])] = dict(row)

    active: dict[int, dict[str, Any]] = {
        pid: {
            "player_id": pid,
            "seed_no": _safe_int(row.get("base_seed_no")),
            "elected_via": row.get("elected_via"),
        }
        for pid, row in rows_by_pid.items()
        if row.get("captain_status") == "active"
    }

    use_launch = bool(period is not None and period.get("status") != "idle")
    period_id = _safe_int(period.get("id")) if period is not None else None
    promoted_after_launch: set[int] = set()
    rolled_back = False
    if use_launch and period_id is not None:
        events = _deferred_captain_change_events(conn, season_id, period_id)
        rolled_back = bool(events)
        for event in reversed(events):
            payload = event["payload"]
            promoted = _safe_int(payload.get("promoted_player_id"))
            if promoted is not None:
                promoted_after_launch.add(promoted)
                active.pop(promoted, None)
            removed = _safe_int(payload.get("player_id"))
            should_restore = event["action"] == "ops.captain_withdraw" or bool(
                payload.get("removed_active")
            )
            if (
                should_restore
                and removed is not None
                and removed in rows_by_pid
            ):
                seed_before = _safe_int(payload.get("seed_no_before"))
                if seed_before is None:
                    seed_before = _safe_int(
                        rows_by_pid[removed].get("base_seed_no")
                    )
                elected_before = payload.get("elected_via_before")
                if not elected_before:
                    elected_before = rows_by_pid[removed].get("elected_via")
                active[removed] = {
                    "player_id": removed,
                    "seed_no": seed_before,
                    "elected_via": elected_before,
                }
        launch_order = _launch_seed_order(events, active)
        if rolled_back:
            for idx, pid in enumerate(launch_order, start=1):
                active[pid]["seed_no"] = idx
    else:
        launch_order = sorted(
            active,
            key=lambda pid: (
                active[pid]["seed_no"]
                if active[pid].get("seed_no") is not None
                else 10**9,
                pid,
            ),
        )

    formal: list[dict[str, Any]] = []
    for idx, pid in enumerate(launch_order, start=1):
        row = rows_by_pid.get(pid)
        if row is None or pid not in eligible:
            continue
        mmr = _int_or_zero(row.get("mmr"))
        seed_value = active[pid].get("seed_no")
        if seed_value is None:
            seed_value = idx
        formal.append(
            {
                "player_id": pid,
                "nickname": row.get("nickname"),
                "mmr": mmr,
                "sp": scoring.sp(mmr),
                "positions": players_service.parse_positions_csv(row.get("positions")),
                "intro": row.get("intro") or "",
                "kind": "captain",
                "rank": None,
                "base_seed_no": int(seed_value),
                "elected_via": active[pid].get("elected_via"),
            }
        )
    formal_ids = {int(f["player_id"]) for f in formal}
    declined_ids = {
        int(x)
        for x in conn.execute(
            text("SELECT player_id FROM captain_declines WHERE season_id = :sid"),
            {"sid": int(season_id)},
        )
        .scalars()
        .all()
    }
    substitutes = _load_substitutes(
        conn,
        season_id,
        formal_ids,
        declined_ids,
        eligible,
        promoted_after_launch=promoted_after_launch,
    )
    substitute_ids = {int(s["player_id"]) for s in substitutes}
    return {
        "formal": formal,
        "substitutes": substitutes,
        "formal_ids": formal_ids,
        "substitute_ids": substitute_ids,
        "eligible_ids": eligible,
    }


def _presence_map(conn: Connection, period_id: int) -> dict[int, bool]:
    rows = conn.execute(
        text(
            "SELECT player_id, present FROM period_captain_presence "
            " WHERE period_id = :pid"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    return {int(r["player_id"]): bool(int(r["present"])) for r in rows}


def _load_period_captains(conn: Connection, period_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT pc.player_id, pc.seed_no, pc.source, pc.replaced_player_id, "
            "       p.nickname, p.mmr, p.positions, p.intro "
            "  FROM period_captains pc "
            "  JOIN players p ON p.id = pc.player_id "
            " WHERE pc.period_id = :pid "
            " ORDER BY pc.seed_no, pc.player_id"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    out: list[dict[str, Any]] = []
    for row in rows:
        mmr = _int_or_zero(row.get("mmr"))
        out.append(
            {
                "player_id": int(row["player_id"]),
                "seed_no": int(row["seed_no"]),
                "source": row["source"],
                "replaced_player_id": (
                    int(row["replaced_player_id"])
                    if row["replaced_player_id"] is not None
                    else None
                ),
                "nickname": row.get("nickname"),
                "mmr": mmr,
                "sp": scoring.sp(mmr),
                "positions": players_service.parse_positions_csv(row.get("positions")),
                "intro": row.get("intro") or "",
            }
        )
    return out


def captain_identity(
    conn: Connection,
    season_id: int,
    period: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Current-period captain identity for ops state / substitute filtering.

    Uses the same launch-identity context as ``GET /api/period`` (a non-idle
    period keeps its launch formal/substitute identity even after a deferred
    withdraw/decline) and the current ``period_captains`` seats.  Stable for
    every period status, including ``idle``.
    """
    if period is None:
        period = _load_period(conn, int(season_id))
    if period is None:
        return {
            "formal_ids": [],
            "substitute_ids": [],
            "seated_ids": [],
            "formal": [],
        }
    ctx = _load_captain_context(conn, int(season_id), period)
    seats = _load_period_captains(conn, int(period["id"]))
    seated_ids = {int(s["player_id"]) for s in seats}
    formal = [
        {
            "player_id": int(f["player_id"]),
            "nickname": f.get("nickname"),
            "base_seed_no": int(f["base_seed_no"]),
            "elected_via": f.get("elected_via"),
            "seated": int(f["player_id"]) in seated_ids,
        }
        for f in ctx["formal"]
    ]
    return {
        "formal_ids": sorted(int(pid) for pid in ctx["formal_ids"]),
        "substitute_ids": sorted(int(pid) for pid in ctx["substitute_ids"]),
        "seated_ids": sorted(seated_ids),
        "formal": formal,
    }


def _boarding_rows(
    conn: Connection, period_id: int, eligible_ids: set[int] | None = None
) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT b.player_id, b.seq, p.nickname, p.mmr, p.positions "
            "  FROM boardings b "
            "  JOIN players p ON p.id = b.player_id "
            " WHERE b.period_id = :pid AND b.status = 'on' "
            " ORDER BY b.seq ASC, b.player_id ASC"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    out: list[dict[str, Any]] = []
    for row in rows:
        pid = int(row["player_id"])
        if eligible_ids is not None and pid not in eligible_ids:
            continue
        mmr = _int_or_zero(row.get("mmr"))
        out.append(
            {
                "player_id": pid,
                "nickname": row.get("nickname"),
                "seq": int(row["seq"]),
                "mmr": mmr,
                "sp": scoring.sp(mmr),
                "positions": players_service.parse_positions_csv(row.get("positions")),
            }
        )
    return out


def _live_board_split(
    conn: Connection, period_id: int, ctx: dict[str, Any]
) -> dict[str, Any]:
    """Split live ``boardings`` rows into on-board/queue/frozen for the period.

    P9.1: ``boarding`` uses the live ordered list.  Frozen rows (seated acting
    captains who had previously boarded as pokemon) are excluded from the 16
    seats and the queue; their original seq is preserved so they restore
    automatically if evicted.  Formal captains never board.
    """
    raw_rows = _boarding_rows(conn, period_id, ctx["eligible_ids"])
    seats = _load_period_captains(conn, period_id)
    seat_ids = {int(s["player_id"]) for s in seats}
    formal_ids = {int(x) for x in ctx["formal_ids"]}
    visible: list[dict[str, Any]] = []
    for row in raw_rows:
        pid = int(row["player_id"])
        if pid in formal_ids:
            continue
        entry = dict(row)
        entry["player_id"] = pid
        visible.append(entry)
    frozen = [r for r in visible if int(r["player_id"]) in seat_ids]
    unfrozen = [r for r in visible if int(r["player_id"]) not in seat_ids]
    return {
        "seats": seats,
        "seat_ids": seat_ids,
        "formal_ids": formal_ids,
        "visible": visible,
        "frozen": frozen,
        "unfrozen": unfrozen,
        "on_board": unfrozen[:BOARDING_SLOTS],
        "queue": unfrozen[BOARDING_SLOTS:],
    }


def _draft_list_signature(
    conn: Connection, period_id: int, season_id: int
) -> tuple[Any, ...] | None:
    """Identity of the proposed lock list while ``boarding`` (P9.1).

    Captains are compared by (seed_no, player_id) in seed order; pokemon by
    the player ids of the top 16 unfrozen onboard rows in boarding order.
    Queue-only changes leave this signature unchanged.
    """
    period = _load_period_row(conn, period_id)
    if period is None or period["status"] != "boarding":
        return None
    ctx = _load_captain_context(conn, season_id, period)
    seats = _load_period_captains(conn, period_id)
    seat_sig = tuple(
        (int(seat["seed_no"]), int(seat["player_id"]))
        for seat in sorted(seats, key=lambda s: int(s["seed_no"]))
    )
    split = _live_board_split(conn, period_id, ctx)
    pokemon_sig = tuple(int(row["player_id"]) for row in split["on_board"])
    return seat_sig, pokemon_sig


def _bump_draft_epoch_if_changed(
    conn: Connection,
    period_id: int,
    season_id: int,
    before: tuple[Any, ...] | None,
) -> bool:
    """Increment ``draft_epoch`` once when the proposed list changed."""
    if before is None:
        return False
    after = _draft_list_signature(conn, period_id, season_id)
    if after is None or after == before:
        return False
    conn.execute(
        text(
            "UPDATE periods SET draft_epoch = draft_epoch + 1 WHERE id = :pid"
        ),
        {"pid": int(period_id)},
    )
    return True


def capture_proposed_list(
    conn: Connection, season_id: int
) -> tuple[int, tuple[Any, ...]] | None:
    """Capture (period_id, signature) before an external list-changing write."""
    period = _load_period(conn, int(season_id))
    if period is None or period["status"] != "boarding":
        return None
    sig = _draft_list_signature(conn, int(period["id"]), int(season_id))
    if sig is None:
        return None
    return int(period["id"]), sig


def bump_proposed_list_version(
    conn: Connection,
    season_id: int,
    before: tuple[int, tuple[Any, ...]] | None,
) -> bool:
    """Bump draft_epoch if the proposed lock list changed since ``before``.

    Used by ops paths (e.g. player anonymization, captain decline) that mutate
    eligibility or seats outside the player-facing period actions.
    """
    if before is None:
        return False
    period_id, old_sig = before
    period = _load_period_row(conn, int(period_id))
    if period is None or period["status"] != "boarding":
        return False
    new_sig = _draft_list_signature(conn, int(period_id), int(season_id))
    if new_sig is None or new_sig == old_sig:
        return False
    conn.execute(
        text("UPDATE periods SET draft_epoch = draft_epoch + 1 WHERE id = :pid"),
        {"pid": int(period_id)},
    )
    return True


def _record_boarding_event(
    conn: Connection,
    period_id: int,
    player_id: int,
    action: str,
    seq: int,
    now_db: str,
) -> None:
    conn.execute(
        text(
            "INSERT INTO boarding_events "
            "  (period_id, player_id, action, seq, created_at) "
            "VALUES (:pid, :player_id, :action, :seq, :created_at)"
        ),
        {
            "pid": int(period_id),
            "player_id": int(player_id),
            "action": action,
            "seq": int(seq),
            "created_at": now_db,
        },
    )


def _roster_rows(conn: Connection, period_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT pr.player_id, pr.role, pr.slot_no, pr.mmr, pr.sp, p.nickname "
            "  FROM period_roster pr "
            "  LEFT JOIN players p ON p.id = pr.player_id "
            " WHERE pr.period_id = :pid "
            " ORDER BY CASE pr.role WHEN 'captain' THEN 0 ELSE 1 END, pr.slot_no"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    return [
        {
            "player_id": int(r["player_id"]),
            "nickname": r.get("nickname"),
            "role": r["role"],
            "slot_no": int(r["slot_no"]),
            "mmr": int(r["mmr"]),
            "sp": int(r["sp"]),
        }
        for r in rows
    ]


# ---------------------------------------------------------------------------
# Seat calculation / persistence
# ---------------------------------------------------------------------------


def _compute_seats(
    formal: list[dict[str, Any]],
    substitutes: list[dict[str, Any]],
    present_ids: set[int],
) -> list[dict[str, Any]]:
    """在任 4 席: present formal first, then present substitutes by rank."""
    present_formal = [
        f for f in formal if int(f["player_id"]) in present_ids
    ][:CAPTAIN_SLOTS]
    seats: list[dict[str, Any]] = [
        {
            "player_id": int(f["player_id"]),
            "source": "captain",
            "replaced_player_id": None,
        }
        for f in present_formal
    ]
    open_slots = CAPTAIN_SLOTS - len(seats)
    missing_formal = [
        int(f["player_id"]) for f in formal if int(f["player_id"]) not in present_ids
    ]
    present_subs = [
        s for s in substitutes if int(s["player_id"]) in present_ids
    ]
    if open_slots > 0:
        for index, sub in enumerate(present_subs[:open_slots]):
            replaced = missing_formal[index] if index < len(missing_formal) else None
            seats.append(
                {
                    "player_id": int(sub["player_id"]),
                    "source": "acting",
                    "replaced_player_id": replaced,
                }
            )
    return seats


def _assign_period_seeds(
    seats: list[dict[str, Any]], mmr_by_id: dict[int, int]
) -> dict[int, int]:
    """Rank seats 1..N by MMR ascending; equal-MMR groups draw lots."""
    order: list[int] = []
    pids = [int(s["player_id"]) for s in seats]
    mmr_values = sorted({mmr_by_id.get(pid, 0) for pid in pids})
    for mmr_value in mmr_values:
        group = sorted(pid for pid in pids if mmr_by_id.get(pid, 0) == mmr_value)
        if len(group) > 1:
            lots = {pid: int(rng.lot()) for pid in group}
            group = sorted(group, key=lambda pid: (lots[pid], pid))
        order.extend(group)
    return {pid: index + 1 for index, pid in enumerate(order)}


def _write_seats(
    conn: Connection,
    period_id: int,
    seats: list[dict[str, Any]],
    mmr_by_id: dict[int, int],
    now_db: str,
) -> dict[str, Any]:
    """Persist a new seat layout, logging acting fill/evict audit events."""
    old_rows = conn.execute(
        text(
            "SELECT player_id, seed_no, source, replaced_player_id "
            "  FROM period_captains WHERE period_id = :pid "
            " ORDER BY seed_no, player_id"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    old: dict[int, dict[str, Any]] = {
        int(r["player_id"]): {
            "seed_no": int(r["seed_no"]),
            "source": r["source"],
            "replaced_player_id": (
                int(r["replaced_player_id"])
                if r["replaced_player_id"] is not None
                else None
            ),
        }
        for r in old_rows
    }
    new_by_pid = {
        int(s["player_id"]): {
            "source": s["source"],
            "replaced_player_id": s["replaced_player_id"],
        }
        for s in seats
    }

    same_members = set(old) == set(new_by_pid) and all(
        old[pid]["source"] == meta["source"]
        for pid, meta in new_by_pid.items()
    )
    if same_members:
        changed = False
        for pid, meta in new_by_pid.items():
            if old[pid]["replaced_player_id"] != meta["replaced_player_id"]:
                conn.execute(
                    text(
                        "UPDATE period_captains "
                        "   SET replaced_player_id = :replaced "
                        " WHERE period_id = :pid AND player_id = :player_id"
                    ),
                    {
                        "replaced": meta["replaced_player_id"],
                        "pid": int(period_id),
                        "player_id": pid,
                    },
                )
                changed = True
        return {"changed": changed, "fills": [], "evicts": []}

    old_acting = {
        pid: row["replaced_player_id"]
        for pid, row in old.items()
        if row["source"] == "acting"
    }
    new_acting_order = [
        (int(s["player_id"]), s["replaced_player_id"])
        for s in seats
        if s["source"] == "acting"
    ]
    new_acting = {pid: replaced for pid, replaced in new_acting_order}
    fills = [
        (pid, replaced) for pid, replaced in new_acting_order if pid not in old_acting
    ]
    evicts = [
        (pid, replaced) for pid, replaced in old_acting.items() if pid not in new_acting
    ]
    for pid, replaced in fills:
        conn.execute(
            text(
                "INSERT INTO period_acting_captains "
                "  (period_id, player_id, for_player_id, action, created_at) "
                "VALUES (:pid, :player_id, :for_player_id, 'fill', :created_at)"
            ),
            {
                "pid": int(period_id),
                "player_id": pid,
                "for_player_id": replaced,
                "created_at": now_db,
            },
        )
    for pid, replaced in evicts:
        conn.execute(
            text(
                "INSERT INTO period_acting_captains "
                "  (period_id, player_id, for_player_id, action, created_at) "
                "VALUES (:pid, :player_id, :for_player_id, 'evict', :created_at)"
            ),
            {
                "pid": int(period_id),
                "player_id": pid,
                "for_player_id": replaced,
                "created_at": now_db,
            },
        )

    seed_map = _assign_period_seeds(seats, mmr_by_id)
    conn.execute(
        text("DELETE FROM period_captains WHERE period_id = :pid"),
        {"pid": int(period_id)},
    )
    for seat in sorted(seats, key=lambda s: seed_map[int(s["player_id"])]):
        conn.execute(
            text(
                "INSERT INTO period_captains "
                "  (period_id, player_id, seed_no, source, replaced_player_id, created_at) "
                "VALUES (:pid, :player_id, :seed_no, :source, :replaced, :created_at)"
            ),
            {
                "pid": int(period_id),
                "player_id": int(seat["player_id"]),
                "seed_no": seed_map[int(seat["player_id"])],
                "source": seat["source"],
                "replaced": seat["replaced_player_id"],
                "created_at": now_db,
            },
        )
    return {"changed": True, "fills": fills, "evicts": evicts}


def _recompute_seats(
    conn: Connection,
    period_id: int,
    season_id: int,
    now_db: str,
    period: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if period is None:
        period = _load_period_row(conn, period_id)
    ctx = _load_captain_context(conn, season_id, period)
    present_ids = {pid for pid, present in _presence_map(conn, period_id).items() if present}
    seats = _compute_seats(ctx["formal"], ctx["substitutes"], present_ids)
    mmr_by_id = {
        int(p["player_id"]): int(p["mmr"])
        for p in (*ctx["formal"], *ctx["substitutes"])
    }
    return _write_seats(conn, period_id, seats, mmr_by_id, now_db)


def recompute_seats_without_version_bump(
    conn: Connection, period_id: int, season_id: int, now_db: str
) -> dict[str, Any]:
    """Recalc seats only; caller is responsible for the single epoch bump."""
    return _recompute_seats(conn, period_id, season_id, now_db)


def recompute_seats(
    conn: Connection, period_id: int, season_id: int, now_db: str
) -> dict[str, Any]:
    """Public wrapper: recalc 在任 4 席 from presence (ops captain changes).

    In ``boarding`` any change to the proposed lock list bumps ``draft_epoch``
    in the same transaction so open confirmation panels become stale.
    """
    before = _draft_list_signature(conn, period_id, season_id)
    result = _recompute_seats(conn, period_id, season_id, now_db)
    _bump_draft_epoch_if_changed(conn, period_id, season_id, before)
    return result


# ---------------------------------------------------------------------------
# period_actions helpers
# ---------------------------------------------------------------------------


def _record_action(
    conn: Connection,
    period_id: int,
    action: str,
    epoch: int,
    captain_id: int,
    now_db: str,
) -> bool:
    """Insert one click row; returns True only for a new (not duplicate) row."""
    existing = conn.execute(
        text(
            "SELECT 1 FROM period_actions "
            " WHERE period_id = :pid AND action = :action "
            "   AND epoch = :epoch AND captain_id = :captain_id"
        ),
        {
            "pid": int(period_id),
            "action": action,
            "epoch": int(epoch),
            "captain_id": int(captain_id),
        },
    ).first()
    if existing is not None:
        return False
    conn.execute(
        text(
            "INSERT INTO period_actions "
            "  (period_id, epoch, action, captain_id, created_at) "
            "VALUES (:pid, :epoch, :action, :captain_id, :created_at) "
            "ON CONFLICT(period_id, action, epoch, captain_id) DO NOTHING"
        ),
        {
            "pid": int(period_id),
            "epoch": int(epoch),
            "action": action,
            "captain_id": int(captain_id),
            "created_at": now_db,
        },
    )
    return True


def _action_clickers(
    conn: Connection, period_id: int, action: str, epoch: int
) -> list[int]:
    rows = conn.execute(
        text(
            "SELECT captain_id FROM period_actions "
            " WHERE period_id = :pid AND action = :action AND epoch = :epoch "
            " GROUP BY captain_id ORDER BY MIN(id)"
        ),
        {"pid": int(period_id), "action": action, "epoch": int(epoch)},
    ).scalars().all()
    return [int(x) for x in rows]


def _completed_action_audit(
    conn: Connection, period_id: int, action: str, epoch: int
) -> dict[str, Any] | None:
    """Return audit row info recorded when ``action`` completed.

    Contains ``valid_clicker_ids`` (current seated valid clickers),
    ``actor_id`` and ``created_at`` of the click that triggered the transition.
    """
    rows = conn.execute(
        text(
            "SELECT actor_id, payload, created_at FROM audit_logs "
            " WHERE actor_type = 'player' AND action = :action "
            "   AND target_type = 'period' AND target_id = :pid "
            " ORDER BY id DESC"
        ),
        {"action": f"period.{action}", "pid": int(period_id)},
    ).mappings().all()
    for row in rows:
        raw = row.get("payload")
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        if payload.get("epoch") != int(epoch):
            continue
        ids = payload.get("valid_clicker_ids")
        if not isinstance(ids, list):
            continue
        if action == "depart" and payload.get("transitioned") is not True:
            continue
        return {
            "valid_clicker_ids": [int(x) for x in ids],
            "actor_id": row.get("actor_id"),
            "created_at": row.get("created_at"),
        }
    return None


def _audit_period_action(
    conn: Connection,
    action: str,
    player_id: int,
    period: dict[str, Any],
    now_db: str,
    *,
    changed: bool,
    status_after: str,
    extra: dict[str, Any] | None = None,
) -> None:
    payload: dict[str, Any] = {
        "period_id": int(period["id"]),
        "period_no": int(period["period_no"]),
        "action": action,
        "changed": bool(changed),
        "status_after": status_after,
    }
    if extra:
        payload.update(extra)
    audit.write_audit(
        conn,
        "player",
        int(player_id),
        f"period.{action}",
        "period",
        int(period["id"]),
        payload=payload,
        created_at=now_db,
    )


# ---------------------------------------------------------------------------
# Write guard / loading
# ---------------------------------------------------------------------------


def _load_for_write(conn: Connection) -> tuple[dict[str, Any], dict[str, Any]]:
    """Lock season then period rows (PG order) and enforce write guards."""
    season = _load_season(conn, for_update=True)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    period = _load_period(conn, int(season["id"]), for_update=True)
    if period is None:
        raise _error(409, "当前没有进行中的期次", "state_conflict")
    if season["status"] in TERMINAL_SEASON_STATUSES:
        raise _error(409, "赛季已结束或提前终止，不能继续操作", "state_conflict")
    if period["status"] == "settled":
        raise _error(409, "本期已结算，不能再操作", "already_settled")
    return season, period


def _load_period_row(conn: Connection, period_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(f"SELECT {_PERIOD_COLUMNS} FROM periods WHERE id = :pid"),
        {"pid": int(period_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _load_period_fresh(conn: Connection, period_id: int) -> dict[str, Any]:
    row = _load_period_row(conn, period_id)
    if row is None:
        raise _error(409, "期次不存在", "state_conflict")
    return row


def _require_captain_actor(
    conn: Connection,
    period_id: int,
    player_id: int,
    ctx: dict[str, Any],
    *,
    for_seat_action: bool,
) -> None:
    """Enforce captain permissions.

    ``depart``/``undepart``: any active formal captain or substitute may click.
    Seat actions (``clear`` / ``start_draft``): the actor must be in the
    current ``period_captains`` seats; when no seats exist yet (e.g. an idle
    period) formal captains / substitutes are treated as captain-capable so
    the state machine can return ``409`` instead of ``403`` for legitimate
    captains.
    """
    pid = int(player_id)
    if not for_seat_action:
        if pid not in ctx["formal_ids"] and pid not in ctx["substitute_ids"]:
            raise _error(403, "仅话事人或候补话事人可操作", "forbidden")
        return
    seat_ids = {int(s["player_id"]) for s in _load_period_captains(conn, period_id)}
    if seat_ids:
        if pid not in seat_ids:
            raise _error(403, "仅当期在任话事人可执行该操作", "forbidden")
        return
    if pid not in ctx["formal_ids"] and pid not in ctx["substitute_ids"]:
        raise _error(403, "仅话事人或候补话事人可操作", "forbidden")


# ---------------------------------------------------------------------------
# State building (GET /api/period)
# ---------------------------------------------------------------------------


def _last_action_info(
    conn: Connection, period: dict[str, Any], epochs: dict[str, int]
) -> dict[str, Any] | None:
    """Latest completed state-transition action from the append-only audit."""
    rows = conn.execute(
        text(
            "SELECT action, actor_id, payload, created_at "
            "  FROM audit_logs "
            " WHERE actor_type = 'player' AND action LIKE 'period.%' "
            "   AND target_type = 'period' AND target_id = :pid "
            "   AND payload LIKE '%valid_clicker_ids%' "
            " ORDER BY id DESC LIMIT 80"
        ),
        {"pid": int(period["id"])},
    ).mappings().all()
    for row in rows:
        action = str(row["action"]).split(".", 1)[-1]
        if action not in ACTIONS:
            continue
        payload = _json_loads(row.get("payload"), {})
        if not isinstance(payload, dict):
            continue
        clickers: Any
        if action == "depart":
            if payload.get("transitioned") is not True:
                continue
            clickers = payload.get("valid_clicker_ids")
        else:
            clickers = payload.get("valid_clicker_ids")
        if not isinstance(clickers, list) or not clickers:
            continue
        return {
            "action": action,
            "epoch": int(payload.get("epoch", 0)),
            "count": len(clickers),
            "required": ACTION_REQUIRED.get(action, 0),
            "captain_id": (
                int(row["actor_id"]) if row["actor_id"] is not None else None
            ),
            "captain_ids": [int(x) for x in clickers],
            "at": row["created_at"],
            "status_after": payload.get("status_after", period["status"]),
        }
    return None


def _empty_action_counts() -> dict[str, int]:
    return {action: 0 for action in ACTIONS}


def _empty_my_actions() -> dict[str, bool]:
    return {action: False for action in ACTIONS}


def _season_summary(season: dict[str, Any] | None) -> dict[str, Any] | None:
    if season is None:
        return None
    return {
        key: season.get(key)
        for key in (
            "id",
            "name",
            "status",
            "periods_total",
            "registration_closed_at",
            "score_lock_at",
            "ended_at",
            "ended_reason",
            "league_url",
            "created_at",
        )
    }


def _build_my_basic(
    viewer_row: dict[str, Any] | None, role: str | None
) -> dict[str, Any] | None:
    if viewer_row is None or role is None:
        return None
    return {
        "player_id": int(viewer_row["id"]),
        "nickname": viewer_row.get("nickname"),
        "role": role,
        "period_role": None,
        "seated": False,
        "present": False,
        "seed_no": None,
        "source": None,
        "is_formal_captain": role == "captain",
        "is_substitute": role == "substitute",
        "is_seated_captain": False,
        "on_board": False,
        "queued": False,
        "frozen": False,
        "board_seq": None,
        "can_board": False,
        "can_leave": False,
        "can_jump": False,
        "can_depart": False,
        "can_undepart": False,
        "can_click_actions": False,
    }


def _build_state(
    conn: Connection,
    viewer_player_id: int | None,
    now_ms: int,
) -> dict[str, Any]:
    season = _load_season(conn)
    season_id = int(season["id"]) if season is not None else None
    period = (
        _load_period(conn, season_id) if season_id is not None else None
    )
    ctx = (
        _load_captain_context(conn, season_id, period)
        if season_id is not None
        else {
            "formal": [],
            "substitutes": [],
            "formal_ids": set(),
            "substitute_ids": set(),
            "eligible_ids": set(),
        }
    )

    viewer_row: dict[str, Any] | None = None
    if viewer_player_id is not None:
        candidate = _fetch_players(conn, [int(viewer_player_id)]).get(
            int(viewer_player_id)
        )
        if season_id is not None:
            viewer_ok = int(viewer_player_id) in ctx["eligible_ids"]
        else:
            viewer_ok = _is_eligible_row(candidate)
        if viewer_ok:
            viewer_row = candidate
    viewer_id = int(viewer_row["id"]) if viewer_row is not None else None

    my_role: str | None = None
    if viewer_id is not None:
        if viewer_id in ctx["formal_ids"]:
            my_role = "captain"
        elif viewer_id in ctx["substitute_ids"]:
            my_role = "substitute"
        else:
            my_role = "player"

    if period is None:
        return {
            "now_ms": int(now_ms),
            "status": None,
            "season": _season_summary(season),
            "period": None,
            "action_counts": _empty_action_counts(),
            "last_action": None,
            "my_actions": _empty_my_actions(),
            "my_role": my_role,
            "my": _build_my_basic(viewer_row, my_role),
        }

    period_id = int(period["id"])
    season_status = season.get("status") if season is not None else None
    season_writable = season_status not in TERMINAL_SEASON_STATUSES
    period_writable = period["status"] != "settled"
    writable = bool(season_writable and period_writable)

    presence = _presence_map(conn, period_id)
    present_ids = {pid for pid, present in presence.items() if present}
    seats_out = _load_period_captains(conn, period_id)
    seat_by_pid = {int(s["player_id"]): s for s in seats_out}
    seat_ids = set(seat_by_pid)

    # Player info for seat/replaced names.
    name_ids: set[int] = set(seat_ids) | {int(f["player_id"]) for f in ctx["formal"]}
    name_ids |= {int(s["player_id"]) for s in ctx["substitutes"]}
    name_ids |= {
        int(s["replaced_player_id"])
        for s in seats_out
        if s["replaced_player_id"] is not None
    }
    name_info = _fetch_players(conn, name_ids)

    captains_out: list[dict[str, Any]] = []
    for seat in seats_out:
        pid = int(seat["player_id"])
        replaced_pid = seat["replaced_player_id"]
        replaced_row = name_info.get(int(replaced_pid)) if replaced_pid is not None else None
        captains_out.append(
            {
                "player_id": pid,
                "nickname": seat.get("nickname"),
                "seed_no": int(seat["seed_no"]),
                "source": seat["source"],
                "replaced_player_id": replaced_pid,
                "replaced_nickname": replaced_row.get("nickname") if replaced_row else None,
                "is_acting": seat["source"] == "acting",
                "mmr": int(seat["mmr"]),
                "sp": int(seat["sp"]),
                "positions": seat["positions"],
            }
        )

    formal_out: list[dict[str, Any]] = []
    for f in ctx["formal"]:
        pid = int(f["player_id"])
        seat = seat_by_pid.get(pid)
        formal_out.append(
            {
                "player_id": pid,
                "nickname": f.get("nickname"),
                "base_seed_no": int(f["base_seed_no"]),
                "elected_via": f.get("elected_via"),
                "present": pid in present_ids,
                "seated": seat is not None,
                "seed_no": int(seat["seed_no"]) if seat is not None else None,
                "source": seat["source"] if seat is not None else None,
                "replaced_player_id": (
                    seat["replaced_player_id"] if seat is not None else None
                ),
                "mmr": int(f["mmr"]),
                "sp": int(f["sp"]),
                "positions": f["positions"],
            }
        )

    substitutes_out: list[dict[str, Any]] = []
    for s in ctx["substitutes"]:
        pid = int(s["player_id"])
        seat = seat_by_pid.get(pid)
        substitutes_out.append(
            {
                "player_id": pid,
                "nickname": s.get("nickname"),
                "rank": int(s["rank"]),
                "present": pid in present_ids,
                "seated": seat is not None,
                "seed_no": int(seat["seed_no"]) if seat is not None else None,
                "replaced_player_id": (
                    seat["replaced_player_id"] if seat is not None else None
                ),
                "mmr": int(s["mmr"]),
                "sp": int(s["sp"]),
                "positions": s["positions"],
            }
        )

    # Live boarding list: ``boarding`` uses current boardings.  Only
    # drafting and later are frozen to the period_roster written atomically by
    # start_draft (P9.1: sole freeze point; no closed state).
    formal_ids = ctx["formal_ids"]
    roster_snapshot = _roster_rows(conn, period_id)
    split = _live_board_split(conn, period_id, ctx)
    visible_rows: list[dict[str, Any]] = []
    for row in split["visible"]:
        entry = dict(row)
        entry["is_me"] = viewer_id is not None and int(entry["player_id"]) == viewer_id
        visible_rows.append(entry)
    frozen_rows = split["frozen"]
    roster_pokemon = [r for r in roster_snapshot if r["role"] == "pokemon"]
    frozen_display = period["status"] in (
        "drafting",
        "drafted",
        "settled",
    ) and len(roster_pokemon) == BOARDING_SLOTS
    if frozen_display:
        # drafting+ 唯一数据源是 start_draft 写入的 period_roster：按快照
        # ID/slot/MMR/SP 构建车上 16 人；昵称跟随 players 当前值（匿名化同步）。
        roster_pids = [int(r["player_id"]) for r in roster_pokemon]
        roster_info = _fetch_players(conn, roster_pids)
        seq_by_pid = {
            int(r["player_id"]): int(r["seq"])
            for r in _boarding_rows(conn, period_id, None)
        }
        on_board_rows = []
        for r in sorted(roster_pokemon, key=lambda x: int(x["slot_no"])):
            pid = int(r["player_id"])
            prow = roster_info.get(pid) or {}
            on_board_rows.append(
                {
                    "player_id": pid,
                    "nickname": r.get("nickname") or prow.get("nickname"),
                    "seq": seq_by_pid.get(pid, int(r["slot_no"])),
                    "mmr": int(r["mmr"]),
                    "sp": int(r["sp"]),
                    "positions": players_service.parse_positions_csv(
                        prow.get("positions")
                    ),
                    "is_me": viewer_id is not None and pid == viewer_id,
                }
            )
        roster_pid_set = set(roster_pids)
        queue_rows = [
            row for row in split["unfrozen"] if row["player_id"] not in roster_pid_set
        ]
    else:
        on_board_rows = split["on_board"]
        queue_rows = split["queue"]

    on_board_out: list[dict[str, Any]] = []
    for idx, row in enumerate(on_board_rows, start=1):
        on_board_out.append(
            {
                "player_id": row["player_id"],
                "nickname": row.get("nickname"),
                "seq": int(row["seq"]),
                "slot_no": idx,
                "mmr": int(row["mmr"]),
                "sp": int(row["sp"]),
                "positions": row["positions"],
                "is_me": viewer_id is not None and int(row["player_id"]) == viewer_id,
                "frozen": False,
            }
        )
    queue_out = [
        {
            "player_id": row["player_id"],
            "nickname": row.get("nickname"),
            "seq": int(row["seq"]),
            "mmr": int(row["mmr"]),
            "sp": int(row["sp"]),
            "positions": row["positions"],
            "is_me": viewer_id is not None and int(row["player_id"]) == viewer_id,
            "frozen": False,
        }
        for row in queue_rows
    ]
    frozen_out = [
        {
            "player_id": row["player_id"],
            "nickname": row.get("nickname"),
            "seq": int(row["seq"]),
            "mmr": int(row["mmr"]),
            "sp": int(row["sp"]),
            "positions": row["positions"],
            "is_me": viewer_id is not None and int(row["player_id"]) == viewer_id,
            "frozen": True,
        }
        for row in frozen_rows
    ]

    epochs = {action: int(period[EPOCH_COLUMNS[action]]) for action in ACTIONS}
    last_action = _last_action_info(conn, period, epochs)
    depart_seats = _compute_seats(ctx["formal"], ctx["substitutes"], present_ids)
    depart_seat_ids = {int(s["player_id"]) for s in depart_seats}

    action_map: dict[str, dict[str, Any]] = {}
    action_counts: dict[str, int] = {}
    for action in ACTIONS:
        if action == "depart":
            # The "来/不来" two-state presence table is authoritative for
            # depart: undepart withdraws a ballot without touching the
            # append-only period_actions log, so count/flags derive from
            # presence.
            clicker_ids = [
                int(item["player_id"])
                for item in (*ctx["formal"], *ctx["substitutes"])
                if int(item["player_id"]) in present_ids
            ]
            clicked_set = set(clicker_ids)
            count = len(depart_seat_ids)
            completed = bool(
                last_action is not None
                and last_action["action"] == "depart"
                and period["status"] in ("boarding", "drafting", "drafted", "settled")
                and count >= CAPTAIN_SLOTS
            )
            epoch_used = (
                int(last_action["epoch"]) if completed and last_action else int(epochs[action])
            )
            captains_list = [
                {
                    "player_id": int(f["player_id"]),
                    "nickname": f.get("nickname"),
                    "kind": "captain",
                    "rank": None,
                    "present": int(f["player_id"]) in present_ids,
                    "seated": int(f["player_id"]) in depart_seat_ids,
                    "clicked": int(f["player_id"]) in clicked_set,
                }
                for f in ctx["formal"]
            ] + [
                {
                    "player_id": int(s["player_id"]),
                    "nickname": s.get("nickname"),
                    "kind": "substitute",
                    "rank": int(s["rank"]),
                    "present": int(s["player_id"]) in present_ids,
                    "seated": int(s["player_id"]) in depart_seat_ids,
                    "clicked": int(s["player_id"]) in clicked_set,
                }
                for s in ctx["substitutes"]
            ]
            allowed = bool(
                period["status"] in ACTION_ALLOWED_STATES[action] and writable
            )
            action_map[action] = {
                "key": action,
                "count": count,
                "required": ACTION_REQUIRED[action],
                "epoch": epoch_used,
                "completed": completed,
                "allowed": allowed,
                "clicked_player_ids": clicker_ids,
                "captains": captains_list,
            }
            action_counts[action] = count
            continue

        completed = bool(last_action is not None and last_action["action"] == action)
        if completed and last_action is not None:
            epoch_used = int(last_action["epoch"])
            clicker_ids = list(last_action["captain_ids"])
        else:
            epoch_used = int(epochs[action])
            raw_clickers = _action_clickers(conn, period_id, action, epoch_used)
            clicker_ids = [cid for cid in raw_clickers if cid in seat_ids]
        clicked_set = set(clicker_ids)
        captains_list = [
            {
                "player_id": int(seat["player_id"]),
                "nickname": seat.get("nickname"),
                "seed_no": int(seat["seed_no"]),
                "clicked": int(seat["player_id"]) in clicked_set,
            }
            for seat in seats_out
        ]
        if completed:
            known = {c["player_id"] for c in captains_list}
            extra_ids = [cid for cid in clicker_ids if cid not in known]
            if extra_ids:
                extra_info = _fetch_players(conn, extra_ids)
                for cid in extra_ids:
                    prow = extra_info.get(int(cid))
                    captains_list.append(
                        {
                            "player_id": int(cid),
                            "nickname": prow.get("nickname") if prow else None,
                            "seed_no": None,
                            "clicked": True,
                        }
                    )
        allowed = bool(
            period["status"] in ACTION_ALLOWED_STATES[action] and writable
        )
        action_map[action] = {
            "key": action,
            "count": len(clicker_ids),
            "required": ACTION_REQUIRED[action],
            "epoch": epoch_used,
            "completed": completed,
            "allowed": allowed,
            "clicked_player_ids": clicker_ids,
            "captains": captains_list,
        }
        action_counts[action] = len(clicker_ids)

    my_actions = {
        action: bool(
            viewer_id is not None
            and viewer_id in set(action_map[action]["clicked_player_ids"])
        )
        for action in ACTIONS
    }

    roster_out = (
        roster_snapshot
        if period["status"] in ("drafting", "drafted", "settled")
        else []
    )

    my_detail: dict[str, Any] | None = None
    if viewer_row is not None and my_role is not None:
        vid = int(viewer_row["id"])
        seat = seat_by_pid.get(vid)
        seated = seat is not None
        per_role = None
        if seated:
            per_role = "captain" if seat["source"] == "captain" else "acting_captain"
        elif my_role == "substitute":
            per_role = "substitute"
        else:
            per_role = my_role
        board_entry = next((r for r in visible_rows if r["player_id"] == vid), None)
        on_board = any(r["player_id"] == vid for r in on_board_rows)
        queued = any(r["player_id"] == vid for r in queue_rows)
        frozen = any(r["player_id"] == vid for r in frozen_rows)
        status = period["status"]
        can_depart = bool(
            writable
            and status in ("idle", "boarding")
            and my_role in ("captain", "substitute")
        )
        joined_board = board_entry is not None
        can_board = bool(
            writable
            and status == "boarding"
            and my_role != "captain"
            and not seated
            and not frozen
            and not joined_board
        )
        # P9.1: queued players leave (下车); the seated captains and the top 16
        # onboard pokemon jump (跳车).  Leaving and jumping are never silently
        # upgraded into each other; the API returns 409 on a conflicting click.
        can_leave = bool(
            writable
            and status == "boarding"
            and my_role != "captain"
            and not seated
            and not frozen
            and queued
        )
        can_jump = bool(
            writable
            and status == "boarding"
            and (
                (seated and my_role in ("captain", "substitute"))
                or (
                    my_role != "captain"
                    and not seated
                    and not frozen
                    and on_board
                )
            )
        )
        my_detail = {
            "player_id": vid,
            "nickname": viewer_row.get("nickname"),
            "role": my_role,
            "period_role": per_role,
            "seated": seated,
            "present": vid in present_ids,
            "seed_no": int(seat["seed_no"]) if seated else None,
            "source": seat["source"] if seated else None,
            "is_formal_captain": my_role == "captain",
            "is_substitute": my_role == "substitute",
            "is_seated_captain": seated,
            "on_board": on_board,
            "queued": queued,
            "frozen": frozen,
            "board_seq": (
                int(board_entry["seq"])
                if board_entry is not None
                else next(
                    (
                        int(r["seq"])
                        for r in on_board_rows
                        if int(r["player_id"]) == vid
                    ),
                    None,
                )
            ),
            "can_board": can_board,
            "can_leave": can_leave,
            "can_jump": can_jump,
            "can_depart": can_depart,
            "can_undepart": bool(
                writable
                and vid in present_ids
                and (
                    (status == "idle" and my_role in ("captain", "substitute"))
                    or (
                        status == "boarding"
                        and my_role == "substitute"
                        and not seated
                    )
                )
            ),
            "can_click_actions": bool(
                seated and writable and status == "boarding"
            ),
        }

    period_out: dict[str, Any] = {
        "id": period_id,
        "season_id": int(period["season_id"]),
        "period_no": int(period["period_no"]),
        "status": period["status"],
        "depart_epoch": int(period["depart_epoch"]),
        "clear_epoch": int(period["clear_epoch"]),
        "draft_epoch": int(period["draft_epoch"]),
        "boarding_seq": int(period["boarding_seq"]),
        "departed_at": period.get("departed_at"),
        "draft_started_at": period.get("draft_started_at"),
        "drafted_at": period.get("drafted_at"),
        "settled_at": period.get("settled_at"),
        "created_at": period.get("created_at"),
        "captains": captains_out,
        "formal_captains": formal_out,
        "substitutes": substitutes_out,
        "boarding": {
            "limit": BOARDING_SLOTS,
            "on_board_count": len(on_board_out),
            "total_on_count": (
                len(on_board_rows) + len(queue_rows) + len(frozen_rows)
                if frozen_display
                else len(visible_rows)
            ),
            "on_board": on_board_out,
            "queue": queue_out,
            "frozen": frozen_out,
        },
        "roster": roster_out,
        "actions": action_map,
        "action_counts": action_counts,
    }
    return {
        "now_ms": int(now_ms),
        "status": period["status"],
        "season": _season_summary(season),
        "period": period_out,
        "action_counts": action_counts,
        "last_action": last_action,
        "my_actions": my_actions,
        "my_role": my_role,
        "my": my_detail,
    }


def get_period_state(
    conn: Connection,
    viewer_player_id: int | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Public ``GET /api/period`` state (read-only; never writes)."""
    return _build_state(conn, viewer_player_id, _now_ms(now_ms))


def _write_response(
    conn: Connection,
    action: str,
    changed: bool,
    viewer_id: int,
    now_ms: int,
) -> dict[str, Any]:
    state = _build_state(conn, viewer_id, int(now_ms))
    state["ok"] = True
    state["action"] = action
    state["changed"] = bool(changed)
    return state


# ---------------------------------------------------------------------------
# Writes: board / leave / jump (FR-4.3)
# ---------------------------------------------------------------------------


def _ensure_boardable_actor(
    conn: Connection,
    season_id: int,
    period: dict[str, Any],
    player_id: int,
) -> None:
    period_id = int(period["id"])
    ctx = _load_captain_context(conn, season_id, period)
    if int(player_id) in ctx["formal_ids"]:
        raise _error(403, "话事人自动在名单中，无需上车/下车", "forbidden")
    seat_ids = {int(s["player_id"]) for s in _load_period_captains(conn, period_id)}
    if int(player_id) in seat_ids:
        raise _error(403, "当期在任话事人不占宝可梦名额，不能上车/下车", "forbidden")


def _boarding_row(
    conn: Connection, period_id: int, player_id: int
) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT status, seq FROM boardings "
            " WHERE period_id = :pid AND player_id = :player_id"
        ),
        {"pid": int(period_id), "player_id": int(player_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _deactivate_boarding_row(
    conn: Connection, period_id: int, player_id: int, now_db: str
) -> None:
    conn.execute(
        text(
            "UPDATE boardings "
            "   SET status = 'off', updated_at = :updated_at "
            " WHERE period_id = :pid AND player_id = :player_id"
        ),
        {"pid": int(period_id), "player_id": int(player_id), "updated_at": now_db},
    )


def _clear_boarding_row(
    conn: Connection, period_id: int, player_id: int
) -> None:
    """Remove a seated captain's row at freeze/anonymize time."""
    conn.execute(
        text(
            "DELETE FROM boardings "
            " WHERE period_id = :pid AND player_id = :player_id"
        ),
        {"pid": int(period_id), "player_id": int(player_id)},
    )


def board(conn: Connection, player_id: int, now_ms: int | None = None) -> dict[str, Any]:
    """POST /api/period/board — join the ordered boarding list in boarding."""
    now = _now_ms(now_ms)
    now_db = _iso_from_ms(now)
    season, period = _load_for_write(conn)
    pid = int(player_id)
    _require_eligible_player(conn, pid, int(season["id"]))
    season_id = int(season["id"])
    period_id = int(period["id"])
    _ensure_boardable_actor(conn, season_id, period, pid)
    if period["status"] == "idle":
        raise _error(409, "尚未发车，不能上车", "state_conflict")
    if period["status"] != "boarding":
        raise _error(409, "已开始选人，名单已冻结，不能再上车", "state_conflict")

    before = _draft_list_signature(conn, period_id, season_id)
    row = _boarding_row(conn, period_id, pid)
    changed = False
    seq: int | None = None
    if row is not None and row["status"] == "on":
        seq = int(row["seq"])
    else:
        conn.execute(
            text(
                "UPDATE periods SET boarding_seq = boarding_seq + 1 "
                " WHERE id = :pid"
            ),
            {"pid": period_id},
        )
        seq = int(
            conn.execute(
                text("SELECT boarding_seq FROM periods WHERE id = :pid"),
                {"pid": period_id},
            ).scalar_one()
        )
        if row is None:
            conn.execute(
                text(
                    "INSERT INTO boardings "
                    "  (period_id, player_id, status, seq, updated_at) "
                    "VALUES (:pid, :player_id, 'on', :seq, :updated_at)"
                ),
                {"pid": period_id, "player_id": pid, "seq": seq, "updated_at": now_db},
            )
        else:
            conn.execute(
                text(
                    "UPDATE boardings "
                    "   SET status = 'on', seq = :seq, updated_at = :updated_at "
                    " WHERE period_id = :pid AND player_id = :player_id"
                ),
                {
                    "pid": period_id,
                    "player_id": pid,
                    "seq": seq,
                    "updated_at": now_db,
                },
            )
        _record_boarding_event(conn, period_id, pid, "board", seq, now_db)
        changed = True
        # New registrants resolve their relations before their first
        # participating (not-yet-started) period; append-only.
        from app.services import season as season_service

        season_service.resolve_new_participant_relations(
            conn, season, period, [pid], now_db=now_db
        )
        _bump_draft_epoch_if_changed(conn, period_id, season_id, before)

    _audit_period_action(
        conn,
        "board",
        pid,
        period,
        now_db,
        changed=changed,
        status_after=period["status"],
        extra={"seq": seq},
    )
    return _write_response(conn, "board", changed, pid, now)


def leave(conn: Connection, player_id: int, now_ms: int | None = None) -> dict[str, Any]:
    """POST /api/period/leave — queued player exits (下车) during boarding."""
    now = _now_ms(now_ms)
    now_db = _iso_from_ms(now)
    season, period = _load_for_write(conn)
    pid = int(player_id)
    _require_eligible_player(conn, pid, int(season["id"]))
    season_id = int(season["id"])
    period_id = int(period["id"])
    ctx = _load_captain_context(conn, season_id, period)
    _ensure_boardable_actor(conn, season_id, period, pid)
    if period["status"] == "idle":
        raise _error(409, "尚未发车，不能下车", "state_conflict")
    if period["status"] != "boarding":
        raise _error(409, "已开始选人，名单已冻结，不能下车或改名单", "state_conflict")

    split = _live_board_split(conn, period_id, ctx)
    queue_ids = {int(r["player_id"]) for r in split["queue"]}
    on_board_ids = {int(r["player_id"]) for r in split["on_board"]}
    row = _boarding_row(conn, period_id, pid)
    active = row is not None and row["status"] == "on"
    if active and pid in on_board_ids:
        raise _error(409, "你已在车上，离车请使用跳车", "state_conflict")
    if active and pid not in queue_ids:
        raise _error(409, "你当前不处于排队状态，不能下车", "state_conflict")

    before = _draft_list_signature(conn, period_id, season_id)
    changed = False
    seq: int | None = None
    if active:
        seq = int(row["seq"])
        willingness_cleared = _clear_captain_willingness(
            conn, period_id, pid, ctx, now_db
        )
        _deactivate_boarding_row(conn, period_id, pid, now_db)
        if willingness_cleared:
            _recompute_seats(conn, period_id, season_id, now_db, period=period)
        _record_boarding_event(conn, period_id, pid, "leave", seq, now_db)
        changed = True
        _bump_draft_epoch_if_changed(conn, period_id, season_id, before)

    _audit_period_action(
        conn,
        "leave",
        pid,
        period,
        now_db,
        changed=changed,
        status_after=period["status"],
        extra={"seq": seq},
    )
    return _write_response(conn, "leave", changed, pid, now)


def _clear_captain_willingness(
    conn: Connection,
    period_id: int,
    pid: int,
    ctx: dict[str, Any],
    now_db: str,
) -> bool:
    """Clear a captain/substitute presence when they leave/jump as pokemon."""
    if pid not in ctx["formal_ids"] and pid not in ctx["substitute_ids"]:
        return False
    row = conn.execute(
        text(
            "SELECT present FROM period_captain_presence "
            " WHERE period_id = :pid AND player_id = :player_id"
        ),
        {"pid": int(period_id), "player_id": int(pid)},
    ).mappings().first()
    if row is None or int(row["present"]) != 1:
        return False
    _upsert_presence(conn, period_id, pid, 0, now_db)
    return True


def _captain_jump(
    conn: Connection,
    season: dict[str, Any],
    period: dict[str, Any],
    ctx: dict[str, Any],
    pid: int,
    now: int,
    now_db: str,
) -> dict[str, Any]:
    """Seated captain 跳车 in boarding: clear presence + retained slot, recalc seats."""
    season_id = int(season["id"])
    period_id = int(period["id"])
    before = _draft_list_signature(conn, period_id, season_id)
    board_row = _boarding_row(conn, period_id, pid)
    event_seq = 0
    if board_row is not None and board_row["status"] == "on":
        event_seq = int(board_row["seq"])
    _upsert_presence(conn, period_id, pid, 0, now_db)
    _deactivate_boarding_row(conn, period_id, pid, now_db)
    _record_boarding_event(conn, period_id, pid, "jump", event_seq, now_db)
    _recompute_seats(conn, period_id, season_id, now_db, period=period)
    _bump_draft_epoch_if_changed(conn, period_id, season_id, before)
    _audit_period_action(
        conn,
        "jump",
        pid,
        period,
        now_db,
        changed=True,
        status_after=period["status"],
        extra={"seq": event_seq, "captain": True},
    )
    return _write_response(conn, "jump", True, pid, now)


def jump(conn: Connection, player_id: int, now_ms: int | None = None) -> dict[str, Any]:
    """POST /api/period/jump — 跳车 in boarding.

    Seated captains (formal or acting) jump and trigger an automatic seat
    recalculation (formal first, then substitutes by rank).  On-board top-16
    pokemon jump and release their slot to the next queued player.  Queued
    players must use ``leave`` and receive 409 here; no silent upgrade.
    """
    now = _now_ms(now_ms)
    now_db = _iso_from_ms(now)
    season, period = _load_for_write(conn)
    pid = int(player_id)
    _require_eligible_player(conn, pid, int(season["id"]))
    season_id = int(season["id"])
    period_id = int(period["id"])
    ctx = _load_captain_context(conn, season_id, period)
    status = period["status"]
    if status == "idle":
        raise _error(409, "尚未发车，不能跳车", "state_conflict")
    if status != "boarding":
        raise _error(409, "已开始选人，名单已冻结，不能跳车", "state_conflict")

    seats = _load_period_captains(conn, period_id)
    seat_ids = {int(s["player_id"]) for s in seats}
    if pid in seat_ids:
        return _captain_jump(conn, season, period, ctx, pid, now, now_db)
    if pid in ctx["formal_ids"]:
        raise _error(409, "你当前不在任，不能跳车", "state_conflict")

    _ensure_boardable_actor(conn, season_id, period, pid)
    split = _live_board_split(conn, period_id, ctx)
    on_board_ids = {int(r["player_id"]) for r in split["on_board"]}
    row = _boarding_row(conn, period_id, pid)
    if row is None or row["status"] != "on":
        raise _error(409, "你当前不在车上，不能跳车", "state_conflict")
    if pid not in on_board_ids:
        raise _error(409, "你当前在排队，退出排队请使用下车", "state_conflict")

    before = _draft_list_signature(conn, period_id, season_id)
    seq = int(row["seq"])
    willingness_cleared = _clear_captain_willingness(
        conn, period_id, pid, ctx, now_db
    )
    _deactivate_boarding_row(conn, period_id, pid, now_db)
    if willingness_cleared:
        _recompute_seats(conn, period_id, season_id, now_db, period=period)
    _record_boarding_event(conn, period_id, pid, "jump", seq, now_db)
    _bump_draft_epoch_if_changed(conn, period_id, season_id, before)
    _audit_period_action(
        conn,
        "jump",
        pid,
        period,
        now_db,
        changed=True,
        status_after=period["status"],
        extra={"seq": seq},
    )
    return _write_response(conn, "jump", True, pid, now)


# ---------------------------------------------------------------------------
# Writes: depart / undepart (FR-4.2 / FR-3.10)
# ---------------------------------------------------------------------------


def _upsert_presence(
    conn: Connection, period_id: int, player_id: int, present: int, now_db: str
) -> None:
    existing = conn.execute(
        text(
            "SELECT 1 FROM period_captain_presence "
            " WHERE period_id = :pid AND player_id = :player_id"
        ),
        {"pid": int(period_id), "player_id": int(player_id)},
    ).first()
    if existing is None:
        conn.execute(
            text(
                "INSERT INTO period_captain_presence "
                "  (period_id, player_id, present, updated_at) "
                "VALUES (:pid, :player_id, :present, :updated_at)"
            ),
            {
                "pid": int(period_id),
                "player_id": int(player_id),
                "present": int(present),
                "updated_at": now_db,
            },
        )
    else:
        conn.execute(
            text(
                "UPDATE period_captain_presence "
                "   SET present = :present, updated_at = :updated_at "
                " WHERE period_id = :pid AND player_id = :player_id"
            ),
            {
                "pid": int(period_id),
                "player_id": int(player_id),
                "present": int(present),
                "updated_at": now_db,
            },
        )


def depart(conn: Connection, player_id: int, now_ms: int | None = None) -> dict[str, Any]:
    """POST /api/period/depart — present=1, recalc seats, launch when 4/4."""
    now = _now_ms(now_ms)
    now_db = _iso_from_ms(now)
    season, period = _load_for_write(conn)
    pid = int(player_id)
    _require_eligible_player(conn, pid, int(season["id"]))
    season_id = int(season["id"])
    period_id = int(period["id"])
    ctx = _load_captain_context(conn, season_id, period)
    _require_captain_actor(conn, period_id, pid, ctx, for_seat_action=False)
    status = period["status"]
    if status in ("drafting", "drafted", "settled"):
        raise _error(409, "已开始选人，名单已冻结，不能发车或跳车", "state_conflict")

    epoch = int(period["depart_epoch"])
    action_exists = (
        conn.execute(
            text(
                "SELECT 1 FROM period_actions "
                " WHERE period_id = :pid AND action = 'depart' "
                "   AND epoch = :epoch AND captain_id = :captain_id"
            ),
            {"pid": period_id, "epoch": epoch, "captain_id": pid},
        ).first()
        is not None
    )
    presence_row = conn.execute(
        text(
            "SELECT present FROM period_captain_presence "
            " WHERE period_id = :pid AND player_id = :player_id"
        ),
        {"pid": period_id, "player_id": pid},
    ).mappings().first()
    was_present = presence_row is not None and int(presence_row["present"]) == 1

    changed = False
    transitioned = False
    transition_clickers: list[int] | None = None
    before = _draft_list_signature(conn, period_id, season_id)

    if status == "idle":
        # In idle a present captain must also have an action row in the current
        # epoch (the ballot).  Re-affirming after a reset records a fresh one.
        if not (was_present and action_exists):
            if not was_present:
                _upsert_presence(conn, period_id, pid, 1, now_db)
                changed = True
            if not action_exists:
                if _record_action(conn, period_id, "depart", epoch, pid, now_db):
                    changed = True
            _recompute_seats(conn, period_id, season_id, now_db, period=period)
            seats = _load_period_captains(conn, period_id)
            clicked = set(_action_clickers(conn, period_id, "depart", epoch))
            seat_ids_now = {int(s["player_id"]) for s in seats}
            if len(seats) >= CAPTAIN_SLOTS and seat_ids_now.issubset(clicked):
                updated = conn.execute(
                    text(
                        "UPDATE periods "
                        "   SET status = 'boarding', departed_at = :departed_at, "
                        "       depart_epoch = depart_epoch + 1, "
                        "       clear_epoch = clear_epoch + 1, "
                        "       draft_epoch = draft_epoch + 1 "
                        " WHERE id = :pid AND status = 'idle'"
                    ),
                    {"departed_at": now_db, "pid": period_id},
                )
                if int(getattr(updated, "rowcount", 0) or 0) == 0:
                    raise _error(409, "期次状态已变化，请刷新后重试", "state_conflict")
                transitioned = True
                transition_clickers = sorted(seat_ids_now)
                changed = True
    else:  # boarding
        if not was_present:
            _upsert_presence(conn, period_id, pid, 1, now_db)
            _record_action(conn, period_id, "depart", epoch, pid, now_db)
            _recompute_seats(conn, period_id, season_id, now_db, period=period)
            _bump_draft_epoch_if_changed(conn, period_id, season_id, before)
            changed = True

    fresh = _load_period_fresh(conn, period_id)
    depart_extra: dict[str, Any] = {
        "epoch": epoch,
        "transitioned": transitioned,
    }
    if transition_clickers is not None:
        depart_extra["valid_clicker_ids"] = transition_clickers
    _audit_period_action(
        conn,
        "depart",
        pid,
        period,
        now_db,
        changed=changed,
        status_after=fresh["status"],
        extra=depart_extra,
    )
    return _write_response(conn, "depart", changed, pid, now)


def undepart(conn: Connection, player_id: int, now_ms: int | None = None) -> dict[str, Any]:
    """POST /api/period/undepart.

    Allowed only before launch (idle withdrawal) or for a non-seated
    substitute withdrawing acting willingness in boarding (keeping their
    pokemon boarding row/seq).  Seated captains in boarding must use ``jump``;
    the endpoint returns 409 rather than silently upgrading the action.
    """
    now = _now_ms(now_ms)
    now_db = _iso_from_ms(now)
    season, period = _load_for_write(conn)
    pid = int(player_id)
    _require_eligible_player(conn, pid, int(season["id"]))
    season_id = int(season["id"])
    period_id = int(period["id"])
    ctx = _load_captain_context(conn, season_id, period)
    _require_captain_actor(conn, period_id, pid, ctx, for_seat_action=False)
    status = period["status"]
    if status in ("drafting", "drafted", "settled"):
        raise _error(409, "已开始选人，名单已冻结，不能撤回或跳车", "state_conflict")

    seats = _load_period_captains(conn, period_id)
    seat_ids = {int(s["player_id"]) for s in seats}
    presence_row = conn.execute(
        text(
            "SELECT present FROM period_captain_presence "
            " WHERE period_id = :pid AND player_id = :player_id"
        ),
        {"pid": period_id, "player_id": pid},
    ).mappings().first()
    was_present = presence_row is not None and int(presence_row["present"]) == 1
    changed = False
    before = _draft_list_signature(conn, period_id, season_id)

    if status == "idle":
        if was_present:
            _upsert_presence(conn, period_id, pid, 0, now_db)
            _recompute_seats(conn, period_id, season_id, now_db, period=period)
            changed = True
    else:  # boarding
        if pid in seat_ids:
            raise _error(
                409, "你已在任话事人席位，离任请使用跳车", "state_conflict"
            )
        if pid not in ctx["substitute_ids"]:
            raise _error(409, "仅未在任候补话事人可单独撤回顶班意愿", "state_conflict")
        if was_present:
            _upsert_presence(conn, period_id, pid, 0, now_db)
            _recompute_seats(conn, period_id, season_id, now_db, period=period)
            _bump_draft_epoch_if_changed(conn, period_id, season_id, before)
            changed = True

    fresh = _load_period_fresh(conn, period_id)
    _audit_period_action(
        conn,
        "undepart",
        pid,
        period,
        now_db,
        changed=changed,
        status_after=fresh["status"],
        extra={"kept_board_row": status == "boarding"},
    )
    return _write_response(conn, "undepart", changed, pid, now)


# ---------------------------------------------------------------------------
# Writes: clear / start_draft (P9.1)
# ---------------------------------------------------------------------------


def _write_roster_snapshot(
    conn: Connection,
    period_id: int,
    seats: list[dict[str, Any]],
    pokemon_rows: list[dict[str, Any]],
    now_db: str,
) -> None:
    conn.execute(
        text("DELETE FROM period_roster WHERE period_id = :pid"),
        {"pid": int(period_id)},
    )
    for seat in sorted(seats, key=lambda s: int(s["seed_no"])):
        conn.execute(
            text(
                "INSERT INTO period_roster "
                "  (period_id, player_id, role, slot_no, mmr, sp) "
                "VALUES (:pid, :player_id, 'captain', :slot_no, :mmr, :sp)"
            ),
            {
                "pid": int(period_id),
                "player_id": int(seat["player_id"]),
                "slot_no": int(seat["seed_no"]),
                "mmr": int(seat["mmr"]),
                "sp": int(seat["sp"]),
            },
        )
    for index, row in enumerate(pokemon_rows, start=1):
        conn.execute(
            text(
                "INSERT INTO period_roster "
                "  (period_id, player_id, role, slot_no, mmr, sp) "
                "VALUES (:pid, :player_id, 'pokemon', :slot_no, :mmr, :sp)"
            ),
            {
                "pid": int(period_id),
                "player_id": int(row["player_id"]),
                "slot_no": index,
                "mmr": int(row["mmr"]),
                "sp": int(row["sp"]),
            },
        )


def clear_period(
    conn: Connection, player_id: int, now_ms: int | None = None
) -> dict[str, Any]:
    """POST /api/period/clear — 2/4 seated captains in boarding -> idle."""
    now = _now_ms(now_ms)
    now_db = _iso_from_ms(now)
    season, period = _load_for_write(conn)
    pid = int(player_id)
    _require_eligible_player(conn, pid, int(season["id"]))
    season_id = int(season["id"])
    period_id = int(period["id"])
    ctx = _load_captain_context(conn, season_id, period)
    _require_captain_actor(conn, period_id, pid, ctx, for_seat_action=True)
    if period["status"] != "boarding":
        raise _error(409, "只有车已发（boarding）状态才能清车", "state_conflict")

    seats = _load_period_captains(conn, period_id)
    seat_ids = {int(s["player_id"]) for s in seats}
    epoch = int(period["clear_epoch"])
    inserted = _record_action(conn, period_id, "clear", epoch, pid, now_db)
    clicked = set(_action_clickers(conn, period_id, "clear", epoch))
    active_clicked = clicked & seat_ids
    changed = inserted
    completed_now = False
    if len(active_clicked) >= ACTION_REQUIRED["clear"]:
        conn.execute(
            text("DELETE FROM boardings WHERE period_id = :pid"),
            {"pid": period_id},
        )
        conn.execute(
            text("DELETE FROM period_roster WHERE period_id = :pid"),
            {"pid": period_id},
        )
        conn.execute(
            text("DELETE FROM period_captain_presence WHERE period_id = :pid"),
            {"pid": period_id},
        )
        conn.execute(
            text("DELETE FROM period_captains WHERE period_id = :pid"),
            {"pid": period_id},
        )
        updated = conn.execute(
            text(
                "UPDATE periods "
                "   SET status = 'idle', departed_at = NULL, "
                "       depart_epoch = depart_epoch + 1, "
                "       clear_epoch = clear_epoch + 1, "
                "       draft_epoch = draft_epoch + 1 "
                " WHERE id = :pid AND status = 'boarding'"
            ),
            {"pid": period_id},
        )
        if int(getattr(updated, "rowcount", 0) or 0) == 0:
            raise _error(409, "期次状态已变化，请刷新后重试", "state_conflict")
        changed = True
        completed_now = True

    fresh = _load_period_fresh(conn, period_id)
    clear_extra: dict[str, Any] = {"epoch": epoch}
    if completed_now:
        clear_extra["valid_clicker_ids"] = sorted(active_clicked)
    _audit_period_action(
        conn,
        "clear",
        pid,
        period,
        now_db,
        changed=changed,
        status_after=fresh["status"],
        extra=clear_extra,
    )
    return _write_response(conn, "clear", changed, pid, now)


def _init_draft_state(
    conn: Connection, period_id: int, now_ms: int, now_db: str
) -> None:
    """Initialize ``draft_state`` for pick 1 (P2-B takes over afterwards)."""
    pick_order = json.dumps(list(scoring.SNAKE_PATTERN))
    turn_ms = config.draft_turn_ms()
    grace_ms = config.draft_grace_ms()
    turn_started_at_ms = int(now_ms)
    turn_void_at_ms = turn_started_at_ms + int(turn_ms) + int(grace_ms)
    conn.execute(
        text(
            "INSERT INTO draft_state "
            "  (period_id, status, pick_order, current_pick_no, "
            "   turn_started_at_ms, turn_void_at_ms, version, updated_at) "
            "VALUES (:pid, 'running', :pick_order, 1, :started, :void_at, 0, :updated_at)"
        ),
        {
            "pid": int(period_id),
            "pick_order": pick_order,
            "started": turn_started_at_ms,
            "void_at": turn_void_at_ms,
            "updated_at": now_db,
        },
    )


def _parse_start_draft_payload(payload: Any) -> tuple[int, int]:
    if not isinstance(payload, dict):
        raise _error(400, "请求体必须是 JSON 对象", "validation_error")
    period_raw = payload.get("period_id")
    epoch_raw = payload.get("draft_epoch")
    if period_raw is None or epoch_raw is None:
        raise _error(400, "缺少 period_id 或 draft_epoch", "validation_error")
    if (
        isinstance(period_raw, bool)
        or not isinstance(period_raw, int)
        or isinstance(epoch_raw, bool)
        or not isinstance(epoch_raw, int)
    ):
        raise _error(400, "period_id 或 draft_epoch 必须是整数", "validation_error")
    if period_raw <= 0 or epoch_raw < 0:
        raise _error(400, "period_id 或 draft_epoch 不合法", "validation_error")
    return int(period_raw), int(epoch_raw)


def start_draft(
    conn: Connection,
    player_id: int,
    now_ms: int | None = None,
    *,
    payload: Any = None,
) -> dict[str, Any]:
    """POST /api/period/start-draft — same-version 4/4 lock + freeze in boarding."""
    season, period = _load_for_write(conn)
    # Use the actual lock-time clock for the first-turn timer.
    now = _now_ms(now_ms)
    now_db = _iso_from_ms(now)
    pid = int(player_id)
    _require_eligible_player(conn, pid, int(season["id"]))
    season_id = int(season["id"])
    period_id = int(period["id"])
    body_period_id, body_draft_epoch = _parse_start_draft_payload(payload)
    ctx = _load_captain_context(conn, season_id, period)
    _require_captain_actor(conn, period_id, pid, ctx, for_seat_action=True)

    if period["status"] != "boarding":
        if period["status"] == "idle":
            raise _error(409, "尚未发车，不能开始选人", "state_conflict")
        raise _error(409, "本期已开始选人或已结束，不能重复开始选人", "state_conflict")
    if body_period_id != period_id:
        raise _error(409, "期次已变化，请刷新后重新确认", "state_conflict")
    if body_draft_epoch != int(period["draft_epoch"]):
        raise _error(
            409, "名单已变，请刷新后重新核对", "stale_version"
        )

    seats = _load_period_captains(conn, period_id)
    if len(seats) != CAPTAIN_SLOTS:
        raise _error(
            409,
            f"在任话事人不足 {CAPTAIN_SLOTS} 位（当前 {len(seats)} 位），无法开始选人",
            "state_conflict",
        )
    seat_ids = {int(seat["player_id"]) for seat in seats}
    presence = _presence_map(conn, period_id)
    present_ids = {pid for pid, present in presence.items() if present}
    effective_seats = _compute_seats(ctx["formal"], ctx["substitutes"], present_ids)
    effective_ids = {int(s["player_id"]) for s in effective_seats}
    if len(effective_ids) != CAPTAIN_SLOTS or effective_ids != seat_ids:
        raise _error(409, "在任话事人有变动，请刷新后重新确认", "state_conflict")

    split = _live_board_split(conn, period_id, ctx)
    pokemon_rows = [
        row
        for row in split["unfrozen"]
        if int(row["player_id"]) not in seat_ids
        and int(row["player_id"]) not in split["formal_ids"]
    ][:BOARDING_SLOTS]
    if len(pokemon_rows) < BOARDING_SLOTS:
        raise _error(
            409,
            f"车上宝可梦不足 {BOARDING_SLOTS} 人（当前 {len(pokemon_rows)} 人），无法开始选人",
            "state_conflict",
        )
    # 4 distinct seated captains + 16 distinct eligible pokemon = 20 identities.
    all_ids = list(seat_ids) + [int(row["player_id"]) for row in pokemon_rows]
    if len(all_ids) != 20 or len(set(all_ids)) != 20:
        raise _error(409, "名单身份数量或有效性异常，请刷新后重新确认", "state_conflict")
    if not all(int(x) in ctx["eligible_ids"] for x in all_ids):
        raise _error(409, "名单包含无效报名者，请刷新后重新确认", "state_conflict")

    epoch = int(period["draft_epoch"])
    inserted = _record_action(conn, period_id, "start_draft", epoch, pid, now_db)
    clicked = set(_action_clickers(conn, period_id, "start_draft", epoch))
    active_clicked = clicked & seat_ids
    changed = inserted
    completed_now = False
    if len(active_clicked) >= ACTION_REQUIRED["start_draft"]:
        existing_teams = conn.execute(
            text("SELECT 1 FROM period_teams WHERE period_id = :pid LIMIT 1"),
            {"pid": period_id},
        ).first()
        existing_state = conn.execute(
            text("SELECT 1 FROM draft_state WHERE period_id = :pid LIMIT 1"),
            {"pid": period_id},
        ).first()
        if existing_teams is not None or existing_state is not None:
            raise _error(409, "本期选人队伍已存在，状态异常", "state_conflict")
        # Freeze the 20-player roster exactly once, in the same transaction as
        # teams, draft_state and the boarding -> drafting transition.
        _write_roster_snapshot(conn, period_id, seats, pokemon_rows, now_db)
        for seat in seats:
            _clear_boarding_row(conn, period_id, int(seat["player_id"]))
        from app.services import season as season_service

        season_service.resolve_new_participant_relations(
            conn,
            season,
            period,
            [int(s["player_id"]) for s in seats]
            + [int(row["player_id"]) for row in pokemon_rows],
            now_db=now_db,
        )
        for seat in sorted(seats, key=lambda s: int(s["seed_no"])):
            conn.execute(
                text(
                    "INSERT INTO period_teams (period_id, seed_no, captain_id, team_sp) "
                    "VALUES (:pid, :seed_no, :captain_id, NULL)"
                ),
                {
                    "pid": period_id,
                    "seed_no": int(seat["seed_no"]),
                    "captain_id": int(seat["player_id"]),
                },
            )
        _init_draft_state(conn, period_id, now, now_db)
        updated = conn.execute(
            text(
                "UPDATE periods "
                "   SET status = 'drafting', draft_started_at = :started_at, "
                "       depart_epoch = depart_epoch + 1, "
                "       clear_epoch = clear_epoch + 1, "
                "       draft_epoch = draft_epoch + 1 "
                " WHERE id = :pid AND status = 'boarding'"
            ),
            {"started_at": now_db, "pid": period_id},
        )
        if int(getattr(updated, "rowcount", 0) or 0) == 0:
            raise _error(409, "期次状态已变化，请刷新后重试", "state_conflict")
        changed = True
        completed_now = True

    fresh = _load_period_fresh(conn, period_id)
    draft_extra: dict[str, Any] = {
        "epoch": epoch,
        "period_id": period_id,
        "draft_epoch": epoch,
    }
    if completed_now:
        draft_extra["valid_clicker_ids"] = sorted(active_clicked)
    _audit_period_action(
        conn,
        "start_draft",
        pid,
        period,
        now_db,
        changed=changed,
        status_after=fresh["status"],
        extra=draft_extra,
    )
    return _write_response(conn, "start_draft", changed, pid, now)
