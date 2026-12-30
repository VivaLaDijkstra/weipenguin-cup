"""Draft state machine and draft-title pre-settlement (P2-B + P2-C).

The service operates on a SQLAlchemy ``Connection``.  Mutating helpers
(:func:`pick`, :func:`advance`, :func:`start_turn`, :func:`skip_on_timeout`,
:func:`finalize_draft`) **must** be called inside a write transaction
(:func:`app.db.write_tx` / :func:`app.db.write_connect`).  The router opens the
transaction, requires a player session, checks same-origin and applies the
per-player write rate limit before calling :func:`pick`.  On PostgreSQL the
locks follow the shared P2-A order **seasons → periods → draft_state**
(``SELECT ... FOR UPDATE``, same as ``period.py``'s ``_load_for_write``) so
season.end / period settlement cannot race a draft advance; SQLite serialises
writers via ``BEGIN IMMEDIATE``.  Any terminal state (season
``ended_early``/``finished`` or period ``settled``) freezes the draft: GET and
pick never mutate ``draft_state`` / ``draft_picks`` / ``draft_events`` /
``points_ledger``, and :func:`advance` stops immediately.

P2-A handoff
------------
``POST /api/period/start-draft`` already created the four ``period_teams`` rows
(``seed_no`` / ``captain_id`` from ``period_captains``, ``team_sp`` NULL) and
the ``draft_state`` row (``status='running'``,
``pick_order=[1,2,3,4,4,3,2,1,1,2,3,4,4,3,2,1]``, ``current_pick_no=1``,
``turn_started_at_ms`` / ``turn_void_at_ms = now + turn_ms + grace_ms``,
``version=0``).  This module owns every later transition.

State machine (dev-plan §5.2 / FR-5.6)
--------------------------------------
- ``pick_order`` holds the 16 hand owners as **seed numbers** (1..4); the
  current owner's team comes from ``period_teams(seed_no)``.  Each captain
  always has exactly 4 hands; swaps preserve the multiset.
- A hand expires when ``now_ms > turn_void_at_ms`` (equality still counts as
  on time).  The timeout swaps the current hand ``k`` with the nearest later
  hand ``j`` owned by a *different* captain, moves the timed-out captain to
  position ``j`` and restarts the same hand ``k`` for the new owner with a
  fresh ``turn_ms + grace_ms`` window.
- "同一手可连续让位": if the new owner also times out on the same hand, the
  next hand goes to the nearest later owner who has **not** already timed out
  on this hand (recorded ``timeout_swap`` events for this ``pick_no`` supply
  that set, so the rule survives across requests and never ping-pongs).
  When no such owner exists the remaining hands are auto-assigned in
  ``pick_order`` order; in the common case ("后面已没有别的话事人的手") all
  remaining hands belong to the current owner, which matches FR-5.6 exactly.
- ``advance`` loops lazily using each hand's fixed ``turn_void_at_ms`` as the
  next turn's start (never the request arrival time), so the outcome is
  independent of polling frequency.  Each iteration either records a swap
  (consuming a previously untried owner) or finishes by auto-assigning all
  remaining hands, so a single ``advance`` call terminates.
- ``version`` only changes in :func:`advance` (``+1`` when anything moved) and
  :func:`pick` (``+1`` on success); GET never bumps it on a read-only call.
  Completion sets ``status='done'`` and ``current_pick_no=17`` (schema allows
  1..17); GET exposes ``pick_no=17`` / ``round_no=None`` / no current captain
  for the done snapshot.

GET fast path (dev-plan §5.2)
-----------------------------
:func:`get_draft_state` is read-only unless ``status=='running'`` **and**
``now_ms > turn_void_at_ms`` **and** neither the season is terminal nor the
period is ``settled``.  Only then does it open a write transaction, re-lock,
re-check and run :func:`advance`.  Frozen drafts are never advanced.

P2-C titles
-----------
When the last hand finishes (:func:`start_turn` with ``k > 16`` /
:func:`finalize_draft`), the transaction computes every team's ``team_sp``
(captain SP + the four picked pokemon SP, written to ``period_teams``) and
inserts the six draft titles (懦夫 / 拖家带口 / 都给我个面子 / 包办婚姻 /
没赢过？ / 世纪特么大和解) into ``points_ledger`` using
``ON CONFLICT(event_key) DO NOTHING``.  The pure event generator lives in
:func:`app.services.scoring.draft_title_events`.  Draft titles are settled
immediately and are not reverted if the period later ends early.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import clock, config, db
from app.services import audit, bracket as bracket_service
from app.services import players as players_service, scoring

TOTAL_PICKS = 16
DONE_PICK_NO = 17
TERMINAL_SEASON_STATUSES = frozenset({"ended_early", "finished"})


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


def _is_postgres(conn: Connection) -> bool:
    return conn.dialect.name == "postgresql"


def _is_frozen(season: dict[str, Any] | None, period: dict[str, Any] | None) -> bool:
    """True when writes/advance must stop (season terminal or period settled)."""
    if season is not None and season.get("status") in TERMINAL_SEASON_STATUSES:
        return True
    if period is not None and period.get("status") == "settled":
        return True
    return False


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

_SEASON_COLUMNS = (
    "id, name, status, periods_total, registration_closed_at, score_lock_at, "
    "ended_at, ended_reason, league_url, created_at"
)
_PERIOD_COLUMNS = (
    "id, season_id, period_no, status, depart_epoch, close_epoch, "
    "reopen_epoch, clear_epoch, draft_epoch, boarding_seq, departed_at, "
    "closed_at, draft_started_at, drafted_at, settled_at, created_at"
)
_STATE_COLUMNS = (
    "period_id, status, pick_order, current_pick_no, turn_started_at_ms, "
    "turn_void_at_ms, version, updated_at"
)


def _load_season(
    conn: Connection, *, for_update: bool = False
) -> dict[str, Any] | None:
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


def _load_period_by_id(
    conn: Connection, period_id: int, *, for_update: bool = False
) -> dict[str, Any] | None:
    sql = f"SELECT {_PERIOD_COLUMNS} FROM periods WHERE id = :pid"
    if for_update and _is_postgres(conn):
        sql += " FOR UPDATE"
    row = conn.execute(text(sql), {"pid": int(period_id)}).mappings().first()
    return dict(row) if row is not None else None


def _load_state(
    conn: Connection, period_id: int, *, for_update: bool = False
) -> dict[str, Any] | None:
    sql = f"SELECT {_STATE_COLUMNS} FROM draft_state WHERE period_id = :pid"
    if for_update and _is_postgres(conn):
        sql += " FOR UPDATE"
    row = conn.execute(text(sql), {"pid": int(period_id)}).mappings().first()
    if row is None:
        return None
    data = dict(row)
    raw_order = _json_loads(data.get("pick_order"), [])
    order: list[int] = []
    if isinstance(raw_order, list):
        for item in raw_order:
            try:
                order.append(int(item))
            except (TypeError, ValueError):
                continue
    data["pick_order"] = order
    return data


def _load_teams(conn: Connection, period_id: int) -> dict[int, dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT id, seed_no, captain_id, team_sp FROM period_teams "
            " WHERE period_id = :pid ORDER BY seed_no"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    teams: dict[int, dict[str, Any]] = {}
    for row in rows:
        teams[int(row["seed_no"])] = {
            "id": int(row["id"]),
            "seed_no": int(row["seed_no"]),
            "captain_id": int(row["captain_id"]),
            "team_sp": int(row["team_sp"]) if row["team_sp"] is not None else None,
        }
    return teams


def _load_roster(
    conn: Connection, period_id: int
) -> tuple[
    dict[int, dict[str, Any]],
    dict[int, dict[str, Any]],
    list[dict[str, Any]],
]:
    rows = conn.execute(
        text(
            "SELECT pr.player_id, pr.role, pr.slot_no, pr.mmr, pr.sp, "
            "       p.nickname, p.positions, p.intro "
            "  FROM period_roster pr "
            "  LEFT JOIN players p ON p.id = pr.player_id "
            " WHERE pr.period_id = :pid "
            " ORDER BY CASE pr.role WHEN 'captain' THEN 0 ELSE 1 END, pr.slot_no"
        ),
        {"pid": int(period_id)},
    ).mappings().all()
    captains_by_player: dict[int, dict[str, Any]] = {}
    captains_by_seed: dict[int, dict[str, Any]] = {}
    pokemon: list[dict[str, Any]] = []
    for row in rows:
        item = {
            "player_id": int(row["player_id"]),
            "nickname": row.get("nickname"),
            "slot_no": int(row["slot_no"]),
            "mmr": int(row["mmr"]),
            "sp": int(row["sp"]),
            "positions": players_service.parse_positions_csv(row.get("positions")),
            "intro": row.get("intro") or "",
        }
        if row["role"] == "captain":
            captains_by_player[item["player_id"]] = item
            captains_by_seed[item["slot_no"]] = item
        else:
            pokemon.append(item)
    return captains_by_player, captains_by_seed, pokemon


def load_context(conn: Connection, *, lock: bool = False) -> dict[str, Any]:
    """Load the latest season/period draft context.

    With ``lock=True`` (inside a write transaction) the latest ``seasons``,
    ``periods`` and ``draft_state`` rows are locked with ``FOR UPDATE`` on
    PostgreSQL; SQLite writers are already serialised by ``BEGIN IMMEDIATE``.
    """
    season = _load_season(conn, for_update=lock)
    ctx: dict[str, Any] = {
        "season": season,
        "period": None,
        "state": None,
        "season_id": int(season["id"]) if season is not None else None,
        "period_id": None,
        "teams": {},
        "teams_by_id": {},
        "roster_captains": {},
        "roster_captains_by_seed": {},
        "roster_pokemon": [],
    }
    if season is None:
        return ctx
    period = _load_period(conn, int(season["id"]), for_update=lock)
    ctx["period"] = period
    if period is None:
        return ctx
    period_id = int(period["id"])
    ctx["period_id"] = period_id
    ctx["state"] = _load_state(conn, period_id, for_update=lock)
    teams = _load_teams(conn, period_id)
    ctx["teams"] = teams
    ctx["teams_by_id"] = {int(team["id"]): team for team in teams.values()}
    (
        caps_by_pid,
        caps_by_seed,
        pokemon,
    ) = _load_roster(conn, period_id)
    ctx["roster_captains"] = caps_by_pid
    ctx["roster_captains_by_seed"] = caps_by_seed
    ctx["roster_pokemon"] = pokemon
    return ctx


# ---------------------------------------------------------------------------
# Persistence helpers
# ---------------------------------------------------------------------------


def _persist_state(
    conn: Connection, state: dict[str, Any], *, updated_at: str | None = None
) -> None:
    conn.execute(
        text(
            "UPDATE draft_state "
            "   SET status = :status, pick_order = :pick_order, "
            "       current_pick_no = :current_pick_no, "
            "       turn_started_at_ms = :turn_started_at_ms, "
            "       turn_void_at_ms = :turn_void_at_ms, "
            "       version = :version, updated_at = :updated_at "
            " WHERE period_id = :period_id"
        ),
        {
            "status": state["status"],
            "pick_order": json.dumps(list(state["pick_order"])),
            "current_pick_no": int(state["current_pick_no"]),
            "turn_started_at_ms": state.get("turn_started_at_ms"),
            "turn_void_at_ms": state.get("turn_void_at_ms"),
            "version": int(state["version"]),
            "updated_at": updated_at if updated_at is not None else clock.db_now(),
            "period_id": int(state["period_id"]),
        },
    )


def _picked_ids(conn: Connection, period_id: int) -> set[int]:
    rows = conn.execute(
        text("SELECT player_id FROM draft_picks WHERE period_id = :pid"),
        {"pid": int(period_id)},
    ).scalars().all()
    return {int(pid) for pid in rows if pid is not None}


def _next_event_seq(conn: Connection, period_id: int) -> int:
    value = conn.execute(
        text(
            "SELECT COALESCE(MAX(seq), 0) FROM draft_events "
            " WHERE period_id = :pid"
        ),
        {"pid": int(period_id)},
    ).scalar_one()
    return int(value) + 1


def _insert_event(
    conn: Connection,
    *,
    period_id: int,
    seq: int,
    kind: str,
    pick_no: int,
    from_captain_id: int | None,
    to_captain_id: int | None,
    occurred_at_ms: int,
    detail: dict[str, Any] | None,
) -> None:
    conn.execute(
        text(
            "INSERT INTO draft_events "
            "  (period_id, seq, kind, pick_no, from_captain_id, to_captain_id, "
            "   occurred_at_ms, detail) "
            "VALUES (:pid, :seq, :kind, :pick_no, :from_captain_id, "
            "        :to_captain_id, :occurred_at_ms, :detail)"
        ),
        {
            "pid": int(period_id),
            "seq": int(seq),
            "kind": kind,
            "pick_no": int(pick_no),
            "from_captain_id": from_captain_id,
            "to_captain_id": to_captain_id,
            "occurred_at_ms": int(occurred_at_ms),
            "detail": (
                json.dumps(detail, ensure_ascii=False, separators=(",", ":"))
                if detail is not None
                else None
            ),
        },
    )


# ---------------------------------------------------------------------------
# State machine core (P2-B)
# ---------------------------------------------------------------------------


def start_turn(
    conn: Connection,
    ctx: dict[str, Any],
    k: int,
    started_at_ms: int,
    *,
    updated_at: str | None = None,
) -> None:
    """Begin hand ``k`` at ``started_at_ms``; ``k > 16`` finalizes the draft."""
    state = ctx["state"]
    k = int(k)
    if k > TOTAL_PICKS:
        finalize_draft(conn, ctx, int(started_at_ms))
        return
    if state is None:
        raise _error(409, "本期尚未开始选人", "state_conflict")
    state["status"] = "running"
    state["current_pick_no"] = k
    state["turn_started_at_ms"] = int(started_at_ms)
    state["turn_void_at_ms"] = (
        int(started_at_ms) + int(config.draft_turn_ms()) + int(config.draft_grace_ms())
    )
    _persist_state(conn, state, updated_at=updated_at)


def _auto_assign_remaining(
    conn: Connection,
    ctx: dict[str, Any],
    t: int,
    k: int,
    reason: str,
) -> int:
    """Auto-assign hands ``k..16`` in ``pick_order`` order (SP desc, name asc).

    Returns ``17`` so the caller's ``start_turn(17, t)`` finishes the draft.
    """
    state = ctx["state"]
    period_id = int(ctx["period_id"])
    order = [int(seed) for seed in state["pick_order"]]
    teams = ctx["teams"]
    seed_to_captain = {
        int(seed): int(team["captain_id"]) for seed, team in teams.items()
    }
    picked = _picked_ids(conn, period_id)
    remaining = [
        row
        for row in ctx["roster_pokemon"]
        if int(row["player_id"]) not in picked
    ]
    needed = TOTAL_PICKS - k + 1
    if len(remaining) != needed:
        raise _error(409, "待选人数与剩余手数不一致，无法自动归队", "state_conflict")
    sp_map = {int(row["player_id"]): int(row["sp"]) for row in remaining}
    ordered_ids = scoring.auto_assign_order(remaining, sp_map)
    seq = _next_event_seq(conn, period_id)
    summary: list[dict[str, Any]] = []
    for offset, raw_pid in enumerate(ordered_ids):
        hand = k + offset
        owner_seed = order[hand - 1]
        captain_id = seed_to_captain[owner_seed]
        team_id = int(teams[owner_seed]["id"])
        player_id = int(raw_pid)
        sp_value = int(sp_map[player_id])
        conn.execute(
            text(
                "INSERT INTO draft_picks "
                "  (period_id, pick_no, round_no, team_id, captain_id, actor_id, "
                "   player_id, selection_mode, sp, started_at_ms, ended_at_ms) "
                "VALUES (:pid, :pick_no, :round_no, :team_id, :captain_id, NULL, "
                "        :player_id, 'auto_timeout', :sp, :started_at_ms, :ended_at_ms)"
            ),
            {
                "pid": period_id,
                "pick_no": hand,
                "round_no": scoring.round_no(hand),
                "team_id": team_id,
                "captain_id": captain_id,
                "player_id": player_id,
                "sp": sp_value,
                "started_at_ms": int(t),
                "ended_at_ms": int(t),
            },
        )
        _insert_event(
            conn,
            period_id=period_id,
            seq=seq,
            kind="timeout_auto",
            pick_no=hand,
            from_captain_id=captain_id,
            to_captain_id=captain_id,
            occurred_at_ms=int(t),
            detail={
                "seed_no": owner_seed,
                "player_id": player_id,
                "sp": sp_value,
                "reason": reason,
                "from_pick_no": k,
            },
        )
        seq += 1
        summary.append(
            {
                "pick_no": hand,
                "captain_id": captain_id,
                "player_id": player_id,
                "sp": sp_value,
            }
        )
    state["current_pick_no"] = TOTAL_PICKS
    audit.write_audit(
        conn,
        "system",
        None,
        "draft.timeout_auto",
        "period",
        period_id,
        payload={
            "period_id": period_id,
            "from_pick_no": k,
            "to_pick_no": TOTAL_PICKS,
            "reason": reason,
            "occurred_at_ms": int(t),
            "picks": summary,
        },
        created_at=_iso_from_ms(int(t)),
    )
    return TOTAL_PICKS + 1


def _auto_assign_current_hand(
    conn: Connection, ctx: dict[str, Any], t: int, k: int
) -> int:
    """Auto-assign only hand ``k`` to its current owner (all captains timed out).

    Chosen minimal boundary per FR-5.6: when every captain has timed out on
    this hand, we still need one final pick for pick_no k; take the best
    remaining card for the hand's current owner, then continue hand k+1 in the
    existing pick_order with a fresh timer. Returns ``k + 1``.
    """
    state = ctx["state"]
    period_id = int(ctx["period_id"])
    order = [int(seed) for seed in state["pick_order"]]
    owner_seed = order[k - 1]
    teams = ctx["teams"]
    team = teams.get(owner_seed)
    if team is None:
        raise _error(409, "选人队伍状态异常", "state_conflict")
    captain_id = int(team["captain_id"])
    team_id = int(team["id"])
    picked = _picked_ids(conn, period_id)
    remaining = [
        row
        for row in ctx["roster_pokemon"]
        if int(row["player_id"]) not in picked
    ]
    if not remaining:
        raise _error(409, "待选名单已空，无法自动归队", "state_conflict")
    sp_map = {int(row["player_id"]): int(row["sp"]) for row in remaining}
    ordered_ids = scoring.auto_assign_order(remaining, sp_map)
    player_id = int(ordered_ids[0])
    sp_value = int(sp_map[player_id])
    conn.execute(
        text(
            "INSERT INTO draft_picks "
            "  (period_id, pick_no, round_no, team_id, captain_id, actor_id, "
            "   player_id, selection_mode, sp, started_at_ms, ended_at_ms) "
            "VALUES (:pid, :pick_no, :round_no, :team_id, :captain_id, NULL, "
            "        :player_id, 'auto_timeout', :sp, :started_at_ms, :ended_at_ms)"
        ),
        {
            "pid": period_id,
            "pick_no": k,
            "round_no": scoring.round_no(k),
            "team_id": team_id,
            "captain_id": captain_id,
            "player_id": player_id,
            "sp": sp_value,
            "started_at_ms": int(t),
            "ended_at_ms": int(t),
        },
    )
    seq = _next_event_seq(conn, period_id)
    _insert_event(
        conn,
        period_id=period_id,
        seq=seq,
        kind="timeout_auto",
        pick_no=k,
        from_captain_id=captain_id,
        to_captain_id=captain_id,
        occurred_at_ms=int(t),
        detail={
            "seed_no": owner_seed,
            "player_id": player_id,
            "sp": sp_value,
            "reason": "all_captains_timeout",
            "from_pick_no": k,
        },
    )
    audit.write_audit(
        conn,
        "system",
        None,
        "draft.timeout_auto",
        "period",
        period_id,
        payload={
            "period_id": period_id,
            "from_pick_no": k,
            "to_pick_no": k,
            "reason": "all_captains_timeout",
            "occurred_at_ms": int(t),
            "picks": [
                {
                    "pick_no": k,
                    "captain_id": captain_id,
                    "player_id": player_id,
                    "sp": sp_value,
                }
            ],
        },
        created_at=_iso_from_ms(int(t)),
    )
    return k + 1


def skip_on_timeout(conn: Connection, ctx: dict[str, Any], t: int) -> int:
    """Handle one timeout at the current hand at time ``t``.

    Swaps the current hand ``k`` with the nearest later hand owned by a
    captain who has not already timed out on this hand.  If no such hand
    exists, automatically assigns the remaining hands.  Returns the hand to
    pass to :func:`start_turn`: ``k`` for a swap (same hand restarts with the
    new owner), or ``17`` after auto-assignment.
    """
    state = ctx["state"]
    if state is None:
        raise _error(409, "本期尚未开始选人", "state_conflict")
    period_id = int(ctx["period_id"])
    k = int(state["current_pick_no"])
    order = [int(seed) for seed in state["pick_order"]]
    if len(order) != TOTAL_PICKS or not 1 <= k <= TOTAL_PICKS:
        raise _error(409, "选人状态异常，无法处理超时", "state_conflict")
    teams = ctx["teams"]
    seed_to_captain = {
        int(seed): int(team["captain_id"]) for seed, team in teams.items()
    }
    captain_to_seed = {cid: seed for seed, cid in seed_to_captain.items()}
    if len(seed_to_captain) != 4:
        raise _error(409, "选人队伍不存在或状态异常", "state_conflict")
    owner_seed = order[k - 1]
    owner_captain = seed_to_captain.get(owner_seed)
    if owner_captain is None:
        raise _error(409, "选人队伍状态异常", "state_conflict")

    # Captains that already timed out on this hand: derived from persisted
    # timeout_swap events so a consecutive timeout cannot bounce back.
    previous = conn.execute(
        text(
            "SELECT from_captain_id FROM draft_events "
            " WHERE period_id = :pid AND pick_no = :pick_no "
            "   AND kind = 'timeout_swap'"
        ),
        {"pid": period_id, "pick_no": k},
    ).scalars().all()
    tried = {owner_seed}
    for raw_cid in previous:
        if raw_cid is None:
            continue
        seed = captain_to_seed.get(int(raw_cid))
        if seed is not None:
            tried.add(seed)

    j: int | None = None
    for idx in range(k + 1, TOTAL_PICKS + 1):
        if order[idx - 1] not in tried:
            j = idx
            break

    if j is not None:
        order[k - 1], order[j - 1] = order[j - 1], order[k - 1]
        new_owner_seed = order[k - 1]
        new_owner_captain = seed_to_captain[new_owner_seed]
        state["pick_order"] = order
        seq = _next_event_seq(conn, period_id)
        _insert_event(
            conn,
            period_id=period_id,
            seq=seq,
            kind="timeout_swap",
            pick_no=k,
            from_captain_id=owner_captain,
            to_captain_id=new_owner_captain,
            occurred_at_ms=int(t),
            detail={
                "from_seed": owner_seed,
                "to_seed": new_owner_seed,
                "swap_with_pick_no": j,
                "pick_order": list(order),
            },
        )
        audit.write_audit(
            conn,
            "system",
            None,
            "draft.timeout_swap",
            "period",
            period_id,
            payload={
                "period_id": period_id,
                "pick_no": k,
                "from_captain_id": owner_captain,
                "to_captain_id": new_owner_captain,
                "from_seed": owner_seed,
                "to_seed": new_owner_seed,
                "swap_with_pick_no": j,
                "occurred_at_ms": int(t),
                "version": int(state["version"]),
            },
            created_at=_iso_from_ms(int(t)),
        )
        return k

    # No eligible different captain remains for this hand.  In the normal
    # FR-5.6 case all remaining hands belong to the current owner and are
    # auto-assigned continuously.  Otherwise every captain already timed out
    # on this hand: auto-assign only this hand, then continue the next hand in
    # pick_order with a fresh timer (do not auto-finish the whole draft).
    all_same_owner = all(
        order[idx - 1] == owner_seed for idx in range(k, TOTAL_PICKS + 1)
    )
    if all_same_owner:
        return _auto_assign_remaining(conn, ctx, int(t), k, "remaining_all_owner")
    return _auto_assign_current_hand(conn, ctx, int(t), k)


def advance_if_due(conn: Connection, now_ms: int | None = None) -> bool:
    """Locked check + lazy :func:`advance`; call inside a write transaction.

    Used by the pick endpoint before validating the request so a late pick
    still persists the timeout progression it triggered (dev-plan §5.2 note ③)
    even though the pick itself is subsequently rejected with ``409 voided``.
    """
    now = _now_ms(now_ms)
    ctx = load_context(conn, lock=True)
    state = ctx.get("state")
    if state is None or state.get("status") != "running":
        return False
    if state.get("turn_void_at_ms") is None or now <= int(state["turn_void_at_ms"]):
        return False
    if _is_frozen(ctx.get("season"), ctx.get("period")):
        return False
    return advance(conn, ctx, now)


def advance(conn: Connection, ctx: dict[str, Any], now_ms: int) -> bool:
    """Lazily process every expired timeout up to ``now_ms`` (write tx).

    Each iteration uses the expired hand's fixed ``turn_void_at_ms`` as ``t``
    (never the request arrival time), so results do not depend on polling
    frequency.  Stops immediately when frozen (terminal season / settled
    period).  Returns ``True`` when anything advanced (``version += 1``).
    """
    state = ctx.get("state")
    if state is None or state.get("status") != "running":
        return False
    if ctx.get("season_id") is None or ctx.get("period_id") is None:
        return False
    season = _load_season(conn)
    if season is None or season.get("status") in TERMINAL_SEASON_STATUSES:
        return False
    period = _load_period_by_id(conn, int(ctx["period_id"]))
    if period is None or period.get("status") == "settled":
        return False

    now = int(now_ms)
    advanced = False
    guard = 0
    while state["status"] == "running":
        void_at = state.get("turn_void_at_ms")
        if void_at is None or now <= int(void_at):
            break
        guard += 1
        if guard > 256:  # pragma: no cover - defensive bound
            raise RuntimeError("draft advance loop exceeded")
        t = int(void_at)
        next_k = skip_on_timeout(conn, ctx, t)
        start_turn(conn, ctx, next_k, t, updated_at=_iso_from_ms(now))
        advanced = True
    if advanced:
        state["version"] = int(state["version"]) + 1
        _persist_state(conn, state, updated_at=_iso_from_ms(now))
    return advanced


# ---------------------------------------------------------------------------
# Draft completion + P2-C titles
# ---------------------------------------------------------------------------


def finalize_draft(
    conn: Connection, ctx: dict[str, Any], completed_at_ms: int
) -> None:
    """Finish the draft: team_sp, draft titles, period -> drafted, state -> done.

    Idempotent: repeated calls keep ``team_sp`` identical and rely on
    ``points_ledger.event_key`` uniqueness (``ON CONFLICT DO NOTHING``) so no
    duplicate rows are written.  Pairings/matches are created by P3-A.
    """
    state = ctx.get("state")
    if state is None:
        raise _error(409, "本期尚未开始选人", "state_conflict")
    period_id = int(ctx["period_id"])
    season_id = int(ctx["season_id"])
    # Terminal freeze: a finished/ended season or a settled period must never
    # mutate draft_state / draft_picks / draft_events / points_ledger.
    fresh_season = _load_season(conn)
    if fresh_season is not None and fresh_season.get("status") in TERMINAL_SEASON_STATUSES:
        return
    fresh_period = _load_period_by_id(conn, period_id)
    if fresh_period is not None and fresh_period.get("status") == "settled":
        return
    period = fresh_period or ctx.get("period")
    if period is None:
        raise _error(409, "期次不存在", "state_conflict")
    period_no = int(period["period_no"])
    completed_at = int(completed_at_ms)
    created_at = _iso_from_ms(completed_at)
    was_done = state.get("status") == "done"

    pick_rows = conn.execute(
        text(
            "SELECT pick_no, team_id, captain_id, player_id, selection_mode, sp "
            "  FROM draft_picks WHERE period_id = :pid ORDER BY pick_no"
        ),
        {"pid": period_id},
    ).mappings().all()
    sp_by_player = {
        int(row["player_id"]): int(row["sp"]) for row in ctx["roster_pokemon"]
    }
    picks: list[dict[str, Any]] = []
    for row in pick_rows:
        sp_value = row["sp"]
        if sp_value is None:
            sp_value = sp_by_player.get(int(row["player_id"]), 0)
        picks.append(
            {
                "pick_no": int(row["pick_no"]),
                "team_id": int(row["team_id"]),
                "captain_id": int(row["captain_id"]),
                "player_id": int(row["player_id"]),
                "selection_mode": row["selection_mode"],
                "sp": int(sp_value),
            }
        )

    teams = _load_teams(conn, period_id)
    roster_captains = ctx["roster_captains"]
    roster_captains_by_seed = ctx["roster_captains_by_seed"]
    team_sp_by_seed: dict[int, int] = {}
    for seed in sorted(teams):
        team = teams[seed]
        captain_id = int(team["captain_id"])
        cap_info = roster_captains.get(captain_id) or roster_captains_by_seed.get(seed)
        captain_sp = int(cap_info["sp"]) if cap_info is not None else 0
        picked_sum = sum(
            int(pick["sp"])
            for pick in picks
            if int(pick["team_id"]) == int(team["id"])
        )
        total_sp = captain_sp + picked_sum
        team_sp_by_seed[seed] = total_sp
        conn.execute(
            text("UPDATE period_teams SET team_sp = :sp WHERE id = :tid"),
            {"sp": total_sp, "tid": int(team["id"])},
        )
        if ctx.get("teams") and seed in ctx["teams"]:
            ctx["teams"][seed]["team_sp"] = total_sp

    relations = conn.execute(
        text(
            "SELECT player_a, player_b, kind FROM season_relations "
            " WHERE season_id = :sid ORDER BY id"
        ),
        {"sid": season_id},
    ).mappings().all()
    title_events = scoring.draft_title_events(
        period_no, picks, relations, sp_by_player=sp_by_player
    )
    for event in title_events:
        conn.execute(
            text(
                "INSERT INTO points_ledger "
                "  (season_id, period_id, player_id, title_code, delta, board, "
                "   counterpart_id, match_id, pick_no, event_key, note, created_at) "
                "VALUES (:season_id, :period_id, :player_id, :title_code, :delta, "
                "        :board, :counterpart_id, NULL, :pick_no, :event_key, "
                "        :note, :created_at) "
                "ON CONFLICT(event_key) DO NOTHING"
            ),
            {
                "season_id": season_id,
                "period_id": period_id,
                "player_id": int(event["player_id"]),
                "title_code": event["title_code"],
                "delta": int(event["delta"]),
                "board": event.get("board", "captain"),
                "counterpart_id": event.get("counterpart_id"),
                "pick_no": event.get("pick_no"),
                "event_key": event["event_key"],
                "note": event.get("note"),
                "created_at": created_at,
            },
        )

    if period["status"] == "drafting":
        conn.execute(
            text(
                "UPDATE periods SET status = 'drafted', drafted_at = :drafted_at "
                " WHERE id = :pid AND status = 'drafting'"
            ),
            {"drafted_at": created_at, "pid": period_id},
        )

    state["status"] = "done"
    state["current_pick_no"] = DONE_PICK_NO
    state["turn_started_at_ms"] = None
    state["turn_void_at_ms"] = None
    _persist_state(conn, state, updated_at=created_at)

    if not was_done:
        audit.write_audit(
            conn,
            "system",
            None,
            "draft.complete",
            "period",
            period_id,
            payload={
                "period_id": period_id,
                "period_no": period_no,
                "completed_at_ms": completed_at,
                "team_sp": {str(seed): sp for seed, sp in sorted(team_sp_by_seed.items())},
                "title_event_keys": [event["event_key"] for event in title_events],
            },
            created_at=created_at,
        )

    # P3-A: once the period is `drafted`, create the three BT pairings and the
    # semi/final match tree in the same transaction (idempotent on replay).
    fresh_after = _load_period_by_id(conn, period_id)
    if fresh_after is not None and fresh_after.get("status") == "drafted":
        bracket_service.create_pairings_and_matches(
            conn, period_id, computed_at=created_at
        )


# ---------------------------------------------------------------------------
# GET payload
# ---------------------------------------------------------------------------


def _empty_state_payload(
    conn: Connection, ctx: dict[str, Any] | None, now_ms: int
) -> dict[str, Any]:
    season = ctx.get("season") if ctx else None
    period = ctx.get("period") if ctx else None
    return {
        "server_now_ms": int(now_ms),
        "grace_ms": int(config.draft_grace_ms()),
        "version": None,
        "status": "idle",
        "pick_no": None,
        "round_no": None,
        "current_captain_id": None,
        "turn_started_at_ms": None,
        "turn_void_at_ms": None,
        "pick_order": [],
        "teams": [],
        "pool": [],
        "can_pick": False,
        "my_team_seed": None,
        "period_id": int(period["id"]) if period is not None else None,
        "period_no": int(period["period_no"]) if period is not None else None,
        "season_id": int(season["id"]) if season is not None else None,
        "period_status": period["status"] if period is not None else None,
    }


def _build_state(
    conn: Connection, viewer_player_id: int | None, now_ms: int
) -> dict[str, Any]:
    now = int(now_ms)
    viewer_id = int(viewer_player_id) if viewer_player_id is not None else None
    ctx = load_context(conn)
    state = ctx.get("state")
    if state is None or ctx.get("period") is None or ctx.get("season") is None:
        return _empty_state_payload(conn, ctx, now)

    period_id = int(ctx["period_id"])
    season_id = int(ctx["season_id"])
    teams = ctx["teams"]
    roster_captains = ctx["roster_captains"]
    roster_captains_by_seed = ctx["roster_captains_by_seed"]
    seed_by_team = {int(team["id"]): int(seed) for seed, team in teams.items()}

    pick_rows = conn.execute(
        text(
            "SELECT dp.pick_no, dp.round_no, dp.team_id, dp.captain_id, "
            "       dp.actor_id, dp.player_id, dp.selection_mode, dp.sp, "
            "       dp.started_at_ms, dp.ended_at_ms, p.nickname "
            "  FROM draft_picks dp "
            "  LEFT JOIN players p ON p.id = dp.player_id "
            " WHERE dp.period_id = :pid "
            " ORDER BY dp.pick_no"
        ),
        {"pid": period_id},
    ).mappings().all()
    picks_by_team: dict[int, list[dict[str, Any]]] = {}
    picked_map: dict[int, dict[str, Any]] = {}
    for row in pick_rows:
        item = {
            "pick_no": int(row["pick_no"]),
            "round_no": int(row["round_no"]),
            "team_id": int(row["team_id"]),
            "captain_id": int(row["captain_id"]),
            "actor_id": int(row["actor_id"]) if row["actor_id"] is not None else None,
            "player_id": int(row["player_id"]),
            "nickname": row.get("nickname"),
            "sp": int(row["sp"]) if row["sp"] is not None else None,
            "selection_mode": row["selection_mode"],
            "started_at_ms": int(row["started_at_ms"]),
            "ended_at_ms": int(row["ended_at_ms"]),
        }
        picks_by_team.setdefault(item["team_id"], []).append(item)
        picked_map[item["player_id"]] = item

    relations = [
        dict(row)
        for row in conn.execute(
            text(
                "SELECT player_a, player_b, kind FROM season_relations "
                " WHERE season_id = :sid ORDER BY id"
            ),
            {"sid": season_id},
        )
        .mappings()
        .all()
    ]

    teams_payload: list[dict[str, Any]] = []
    for seed in sorted(teams):
        team = teams[seed]
        captain_id = int(team["captain_id"])
        cap_info = roster_captains.get(captain_id) or roster_captains_by_seed.get(seed)
        teams_payload.append(
            {
                "team_id": int(team["id"]),
                "seed_no": seed,
                "captain_id": captain_id,
                "captain": {
                    "player_id": captain_id,
                    "nickname": cap_info["nickname"] if cap_info else None,
                    "mmr": int(cap_info["mmr"]) if cap_info else None,
                    "sp": int(cap_info["sp"]) if cap_info else None,
                    "positions": cap_info["positions"] if cap_info else [],
                    "intro": cap_info["intro"] if cap_info else "",
                },
                "team_sp": (
                    int(team["team_sp"]) if team["team_sp"] is not None else None
                ),
                "picks": picks_by_team.get(int(team["id"]), []),
                "pairs": scoring.draft_team_pairs(
                    captain_id,
                    picks_by_team.get(int(team["id"]), []),
                    relations,
                    last_pick_no=TOTAL_PICKS,
                ),
            }
        )

    order = [int(seed) for seed in state["pick_order"]]
    status = state["status"]
    current_captain_id: int | None = None
    if status == "running":
        pick_no: int | None = int(state["current_pick_no"])
        round_no: int | None = (
            scoring.round_no(pick_no) if 1 <= int(pick_no) <= TOTAL_PICKS else None
        )
        if len(order) == TOTAL_PICKS and 1 <= int(state["current_pick_no"]) <= TOTAL_PICKS:
            owner_seed = order[int(state["current_pick_no"]) - 1]
            owner_team = teams.get(owner_seed)
            if owner_team is not None:
                current_captain_id = int(owner_team["captain_id"])
        turn_started = state.get("turn_started_at_ms")
        turn_void = state.get("turn_void_at_ms")
    elif status == "done":
        pick_no = DONE_PICK_NO
        round_no = None
        turn_started = None
        turn_void = None
    else:
        pick_no = (
            int(state["current_pick_no"])
            if state.get("current_pick_no") is not None
            else None
        )
        round_no = None
        turn_started = state.get("turn_started_at_ms")
        turn_void = state.get("turn_void_at_ms")

    frozen = _is_frozen(ctx.get("season"), ctx.get("period"))
    can_pick = bool(
        status == "running"
        and not frozen
        and viewer_id is not None
        and current_captain_id is not None
        and viewer_id == current_captain_id
    )
    current_picked_ids: set[int] = set()
    current_picked_entries: list[dict[str, int]] = []
    if status == "running" and current_captain_id is not None:
        current_picked_entries = sorted(
            (
                {
                    "pick_no": int(row["pick_no"]),
                    "player_id": int(row["player_id"]),
                }
                for row in pick_rows
                if int(row["captain_id"]) == current_captain_id
            ),
            key=lambda item: (item["pick_no"], item["player_id"]),
        )
        current_picked_ids = {item["player_id"] for item in current_picked_entries}

    roster_pokemon = ctx["roster_pokemon"]
    unpicked_pool_ids = [
        int(row["player_id"])
        for row in roster_pokemon
        if int(row["player_id"]) not in picked_map
    ]
    remaining_count = len(unpicked_pool_ids)
    pool_payload: list[dict[str, Any]] = []
    for row in roster_pokemon:
        pid = int(row["player_id"])
        pick = picked_map.get(pid)
        is_picked = pick is not None
        if not is_picked and can_pick:
            hints = scoring.draft_pick_hints(
                current_captain_id,
                pid,
                current_picked_ids,
                relations,
                remaining_count=remaining_count,
            )
            preview = scoring.draft_pick_preview(
                current_captain_id,
                pid,
                current_picked_entries,
                relations,
                remaining_count=remaining_count,
                unpicked_ids=unpicked_pool_ids,
            )
        else:
            hints = []
            preview = []
        pool_payload.append(
            {
                "player_id": pid,
                "slot_no": int(row["slot_no"]),
                "nickname": row.get("nickname"),
                "sp": int(row["sp"]),
                "mmr": int(row["mmr"]),
                "positions": row.get("positions", []),
                "intro": row.get("intro") or "",
                "picked": is_picked,
                "picked_by": int(pick["captain_id"]) if pick is not None else None,
                "picked_by_seed": (
                    seed_by_team.get(int(pick["team_id"]))
                    if pick is not None
                    else None
                ),
                "picked_at_pick_no": int(pick["pick_no"]) if pick else None,
                "hints": hints,
                "preview": preview,
            }
        )

    my_team_seed: int | None = None
    if viewer_id is not None:
        for seed in sorted(teams):
            if int(teams[seed]["captain_id"]) == viewer_id:
                my_team_seed = seed
                break

    return {
        "server_now_ms": now,
        "grace_ms": int(config.draft_grace_ms()),
        "version": int(state["version"]),
        "status": status,
        "pick_no": pick_no,
        "round_no": round_no,
        "current_captain_id": current_captain_id,
        "turn_started_at_ms": turn_started,
        "turn_void_at_ms": turn_void,
        "pick_order": order,
        "teams": teams_payload,
        "pool": pool_payload,
        "can_pick": can_pick,
        "my_team_seed": my_team_seed,
        "period_id": period_id,
        "period_no": int(ctx["period"]["period_no"]),
        "season_id": season_id,
        "period_status": ctx["period"]["status"],
    }


def get_draft_state(
    conn: Connection,
    viewer_player_id: int | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Public ``GET /api/draft`` state with the read-only fast path.

    Only opens a write transaction when the draft is running, the current
    hand is strictly past ``turn_void_at_ms`` and the draft is not frozen;
    otherwise no table is written (read-only GET keeps ``updated_at`` intact).
    """
    now = _now_ms(now_ms)
    ctx = load_context(conn)
    state = ctx.get("state")
    if (
        state is not None
        and state.get("status") == "running"
        and state.get("turn_void_at_ms") is not None
        and now > int(state["turn_void_at_ms"])
        and not _is_frozen(ctx.get("season"), ctx.get("period"))
    ):
        with db.write_tx(conn) as tx:
            locked = load_context(tx, lock=True)
            locked_state = locked.get("state")
            if (
                locked_state is not None
                and locked_state.get("status") == "running"
                and locked_state.get("turn_void_at_ms") is not None
                and now > int(locked_state["turn_void_at_ms"])
                and not _is_frozen(locked.get("season"), locked.get("period"))
            ):
                advance(tx, locked, now)
    return _build_state(conn, viewer_player_id, now)


# ---------------------------------------------------------------------------
# POST /api/draft/pick
# ---------------------------------------------------------------------------


def _validate_pick_payload(
    payload: Any,
) -> tuple[int, int, int]:
    if payload is None or not isinstance(payload, dict):
        raise _error(400, "请求体必须是 JSON 对象", "validation_error")

    def _int_field(name: str, lo: int, hi: int | None = None) -> int:
        if name not in payload or payload.get(name) is None:
            raise _error(400, f"缺少参数 {name}", "validation_error")
        value = payload.get(name)
        if isinstance(value, bool) or not isinstance(value, int):
            raise _error(400, f"参数 {name} 必须是整数", "validation_error")
        if value < lo or (hi is not None and value > hi):
            bound = f"{lo}..{hi}" if hi is not None else f">= {lo}"
            raise _error(400, f"参数 {name} 超出范围（{bound}）", "validation_error")
        return int(value)

    pick_no = _int_field("pick_no", 1, TOTAL_PICKS)
    player_id = _int_field("player_id", 1)
    version = _int_field("version", 0)
    return pick_no, player_id, version


def pick(
    conn: Connection,
    actor_id: int,
    payload: Any,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """POST /api/draft/pick inside a write transaction.

    Locks the season/period/draft_state rows, lazily advances expired timeouts,
    validates every rule from dev-plan §5.2, writes ``draft_picks``, advances
    the turn (finalizing on pick 16) and bumps ``version``.  Returns the latest
    GET-shaped state plus ``{"ok": true, "action": "pick", "changed": true}``.
    """
    now = _now_ms(now_ms)
    pick_no, player_id, version = _validate_pick_payload(payload)
    actor = int(actor_id)
    ctx = load_context(conn, lock=True)
    season = ctx.get("season")
    period = ctx.get("period")
    state = ctx.get("state")
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    if period is None:
        raise _error(409, "当前没有进行中的期次", "state_conflict")
    if season["status"] in TERMINAL_SEASON_STATUSES:
        raise _error(409, "赛季已结束或提前终止，不能继续操作", "state_conflict")
    if period["status"] == "settled":
        raise _error(409, "本期已结算，不能再操作", "already_settled")
    if state is None:
        raise _error(409, "本期尚未开始选人", "state_conflict")

    prev_status = state["status"]
    prev_current = int(state["current_pick_no"])
    prev_void_raw = state.get("turn_void_at_ms")
    prev_void = int(prev_void_raw) if prev_void_raw is not None else None
    prev_version = int(state["version"])
    late_for_own_turn = bool(
        prev_status == "running"
        and prev_void is not None
        and now > prev_void
        and pick_no == prev_current
        and version == prev_version
    )
    if prev_status == "running" and prev_void is not None and now > prev_void:
        advance(conn, ctx, now)
    state = ctx["state"]

    if state["status"] != "running":
        if state["status"] == "done":
            raise _error(409, "该手已结束或已超时让位，请刷新后重试", "voided")
        raise _error(409, "本期尚未开始选人", "state_conflict")
    current = int(state["current_pick_no"])
    if pick_no < current:
        raise _error(409, "该手已过或已超时让位，请刷新后重试", "voided")
    if pick_no > current:
        raise _error(409, "当前不是这一手，请刷新后重试", "state_conflict")
    if version != int(state["version"]):
        hand_had_timeout = conn.execute(
            text(
                "SELECT 1 FROM draft_events "
                " WHERE period_id = :pid AND pick_no = :pick_no "
                "   AND kind = 'timeout_swap' LIMIT 1"
            ),
            {"pid": int(ctx["period_id"]), "pick_no": current},
        ).first() is not None
        if late_for_own_turn or hand_had_timeout:
            # The hand timed out and was handed over; the client's version is
            # from before the swap (dev-plan §5.2 note ③).
            raise _error(409, "该手已超时让位，请刷新后重试", "voided")
        raise _error(409, "选人状态已更新，请刷新后重试", "stale_version")

    order = state["pick_order"]
    if len(order) != TOTAL_PICKS or not 1 <= current <= TOTAL_PICKS:
        raise _error(409, "选人状态异常，请刷新后重试", "state_conflict")
    owner_seed = int(order[current - 1])
    team = ctx["teams"].get(owner_seed)
    if team is None:
        raise _error(409, "选人队伍状态异常，请刷新后重试", "state_conflict")
    owner_captain = int(team["captain_id"])
    if actor != owner_captain:
        raise _error(403, "当前不是你的选人轮次", "forbidden")
    if actor == int(player_id):
        raise _error(400, "话事人不可自选", "cannot_pick_self")

    period_id = int(ctx["period_id"])
    picked_ids = _picked_ids(conn, period_id)
    if int(player_id) in picked_ids:
        raise _error(400, "该宝可梦已被选走", "already_picked")
    pool_by_id = {int(row["player_id"]): row for row in ctx["roster_pokemon"]}
    if int(player_id) not in pool_by_id:
        raise _error(400, "该玩家不在本期待选名单中", "not_in_pool")
    sp_value = int(pool_by_id[int(player_id)]["sp"])

    round_no = scoring.round_no(current)
    started_at_ms = int(state["turn_started_at_ms"])
    conn.execute(
        text(
            "INSERT INTO draft_picks "
            "  (period_id, pick_no, round_no, team_id, captain_id, actor_id, "
            "   player_id, selection_mode, sp, started_at_ms, ended_at_ms) "
            "VALUES (:pid, :pick_no, :round_no, :team_id, :captain_id, :actor_id, "
            "        :player_id, 'manual', :sp, :started_at_ms, :ended_at_ms)"
        ),
        {
            "pid": period_id,
            "pick_no": current,
            "round_no": round_no,
            "team_id": int(team["id"]),
            "captain_id": owner_captain,
            "actor_id": actor,
            "player_id": int(player_id),
            "sp": sp_value,
            "started_at_ms": started_at_ms,
            "ended_at_ms": now,
        },
    )

    start_turn(conn, ctx, current + 1, now, updated_at=_iso_from_ms(now))
    state["version"] = int(state["version"]) + 1
    _persist_state(conn, state, updated_at=_iso_from_ms(now))

    audit.write_audit(
        conn,
        "player",
        actor,
        "draft.pick",
        "period",
        period_id,
        payload={
            "period_id": period_id,
            "pick_no": current,
            "round_no": round_no,
            "team_id": int(team["id"]),
            "captain_id": owner_captain,
            "actor_id": actor,
            "player_id": int(player_id),
            "selection_mode": "manual",
            "sp": sp_value,
            "version": int(state["version"]),
        },
        created_at=_iso_from_ms(now),
    )

    result = _build_state(conn, actor, now)
    result["ok"] = True
    result["action"] = "pick"
    result["changed"] = True
    return result
