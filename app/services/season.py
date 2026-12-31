"""Season state machine, score publication, captain voting and ranking (P1-D).

All mutating helpers execute SQL on the given SQLAlchemy ``Connection`` and
**must be called inside** ``app.db.write_tx`` / ``app.db.write_connect`` so the
state transition, audit row and side effects commit atomically.  Read helpers
accept a plain ``db.connect()`` connection.

State machine (FR-1.8 / FR-2.1–2.4 / FR-3.1–3.10 / FR-12.2)
------------------------------------------------------------
``signup`` → ``close_registration`` → ``score_public`` (24h window)
``score_public`` → ``lock_score`` (or lazy lock at ``score_lock_at``) → ``score_locked``
``score_public``/``score_locked`` (before any vote round) → ``reopen_registration`` → ``signup``
``score_locked`` → ``open_vote`` → ``captain_vote`` (single round, ``round_no = 1``)
``captain_vote`` → ``close_vote`` → ``captains_set`` (4 captains + full ranking)
any active stage → ``end_season`` → ``ended_early`` (idempotent)

24h lazy lock
-------------
``lock_if_due(conn, now_ms)`` writes ``status = 'score_locked'`` when
``status == 'score_public'`` and ``now >= score_lock_at``.  Read helpers call
it too so a direct service call returns the effective state, but only callers
inside ``write_tx`` persist the transition; the HTTP routers check
``is_lazy_lock_due`` first and wrap the transition in ``write_tx``.

Audit actions written to ``audit_logs`` (payloads never contain secrets /
Steam friend codes):
``season.close_registration``, ``season.reopen_registration``,
``season.lock_score``, ``vote.open``, ``vote.close``,
``season.exclude_candidate``, ``season.score_correct``, ``season.end``.

Response shapes
---------------
``get_state`` — ``GET /api/season``::

    {
      "now_ms": int,
      "status": str | None,                # 赛季阶段
      "season": {id, name, status, periods_total, registration_closed_at,
                 score_lock_at, ended_at, ended_reason, league_url,
                 created_at} | null,
      "league_url": str | None,
      "periods_total": int | None,
      "registration_closed_at": str | None,
      "score_lock_at": str | None,
      "ended_at": str | None,
      "ended_reason": str | None,
      "timeline": {"registration_closed_at", "score_lock_at", "ended_at"},
      "score_public": bool,                # status == 'score_public'
      "score_locked": bool,                # 分数已锁定 / 已冻结
      "score_lock_remaining_ms": int,      # >0 only during score_public
      "signup_open": bool,
      "signup_count": int,                 # 有效报名者数
      "my": {"player_id", "nickname", "role": "player"|"captain",
             "willing_captain": bool, "is_candidate": bool} | null
    }

``get_scoreboard`` — ``GET /api/scoreboard`` (uniform object; privacy-safe)::

    {
      "published": bool,                   # false while unreleased (signup / ended before publication)
      "status": str | None,
      "signup_count": int,
      "score_public": bool,
      "score_locked": bool,
      "score_lock_at": str | None,
      "score_lock_remaining_ms": int,
      "players": [{"player_id", "nickname", "mmr", "sp", "positions": [int],
                   "intro"}],              # [] until score_public
      "new_feedback_open": bool,            # 新建异议/举报仍开放（截止 = min(报名截止+24h, score_lock_at)）
      "my_reports": [{"report_id", "target_player_id", "target_nickname",
                      "kind", "note", "status", "created_at", "resolved_at",
                      "resolution_action", "resolution_reason",
                      "has_image"}],        # 不含被举报者说明正文/附言
      "report_against_me": [
         {"pending", "report_id", "status", "kind", "note", "created_at",
          "resolution_action", "resolution_reason", "resolved_at", "stated"}
      ],
      "score_disputes_against_me": [
         {"dispute_id", "status", "note", "created_at", "appealed",
          "can_appeal", "resolved_at", "resolution_reason"}
      ]
    }

``report_against_me`` / ``score_disputes_against_me`` never expose
``submitted_by``; they are empty when the viewer is not a logged-in eligible
registrant or before publication (signup).  Image bytes and the reported
player's statement text never leave the DB through this payload.

``get_vote`` — ``GET /api/vote``::

    {
      "status": str | None,                # 赛季阶段
      "round_no": 1 | None,
      "round_status": "open"|"closed"|None,
      "opened_at": str | None,
      "closed_at": str | None,
      "slots": 4,
      "candidate_count": int,
      "can_vote": bool,
      "my_votes": [int],                   # viewer's current ballot (sorted ids)
      "tied": bool,                        # live boundary tie (open) or tie resolved (closed)
      "tied_candidate_ids": [int],
      "candidates": [{"player_id", "nickname", "mmr", "sp", "positions",
                      "intro", "votes", "rank", "elected", "elected_via",
                      "seed_no", "substitute"}],   # [] in signup
      "ranking": [...],                    # [] until closed; full ranking after
      "boundary": {...} | None             # tie-break record after close
    }

``ranking`` rows (also stored in ``captain_vote_rounds.result["ranking"]``):
``{rank, player_id, nickname, votes, grudge, bond, lot, elected_via, elected,
seed_no, substitute, ...}``.  Ranks 5 and 6 are the substitute captains
(``substitute = True``, no ``season_captains`` row).

Boundary tie-break (FR-3.5 / FR-3.6): only when the tied group at the 4th-place
boundary is larger than the remaining slots.  Tied candidates are ordered by
① established grudge count desc → ② established bond count desc → ③
``app.rng.lot()``; counts come from ``season_relations`` (both origins,
one-way fills absent, counterparts must be eligible registrants not excluded
from candidacy).  ``elected_via`` is ``main`` (strictly above boundary),
``grudge`` / ``bond`` / ``lot`` (decided against the first non-elected tied
candidate).  RNG draws happen in a deterministic order: boundary lots for tied
candidates sorted by ``player_id``, then seed-order lots for equal-MMR groups
ascending by MMR and ``player_id``.

``submit_vote`` — ``PUT /api/vote``: whole-ballot overwrite (0–4 distinct
valid candidates).  Returns ``{"ok": true, "votes": [sorted ids],
"round_no": 1, "changed": bool}``.  When the ballot changes, the new ballot is
appended to ``captain_vote_events`` (``action='set'`` or ``'clear'``,
``candidate_ids`` = JSON of the new ballot) before the old rows are deleted and
the new rows inserted.  Repeating the same ballot is a no-op.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection

from app import clock, rng
from app.services import players, queries, relations, scoring

MIN_REGISTERED_PLAYERS = 20
MIN_CANDIDATES = 4
CAPTAIN_SLOTS = 4
SUBSTITUTE_RANKS = (5, 6)
SCORE_PUBLIC_WINDOW_MS = 24 * 60 * 60 * 1000
MAX_VOTES_PER_VOTER = 4

_ELIGIBLE_STATUSES = ("registered", "active")
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

_SEASON_COLUMNS = (
    "id, name, status, periods_total, registration_closed_at, score_lock_at, "
    "ended_at, ended_reason, league_url, created_at"
)

_ROUND_COLUMNS = (
    "id, season_id, round_no, status, candidate_ids, slots, result, "
    "opened_at, closed_at"
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _now_ms(now_ms: int | None = None) -> int:
    return clock.now_ms() if now_ms is None else int(now_ms)


def _iso_from_ms(ms: int) -> str:
    """UTC ISO8601 text identical in shape to :func:`app.clock.db_now`."""
    seconds, millis = divmod(int(ms), 1000)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(
        microsecond=millis * 1000
    )
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _parse_iso_ms(value: Any) -> int | None:
    """Parse an ISO8601 timestamp into epoch ms (``None`` if unparsable)."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = dt.astimezone(timezone.utc) - _EPOCH
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def _json_loads(raw: Any, default: Any = None) -> Any:
    if raw is None or raw == "":
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default


def _error(status_code: int, detail: str, code: str, **extra: Any) -> HTTPException:
    payload: dict[str, Any] = {"detail": detail, "code": code}
    payload.update(extra)
    return HTTPException(status_code=status_code, detail=payload)


def _coerce_player_id(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _threshold_error(registered_count: int, candidate_count: int) -> HTTPException:
    need_players = max(0, MIN_REGISTERED_PLAYERS - registered_count)
    need_candidates = max(0, MIN_CANDIDATES - candidate_count)
    parts: list[str] = []
    if need_players:
        parts.append(
            f"报名人数还差 {need_players} 名（需 ≥{MIN_REGISTERED_PLAYERS}）"
        )
    if need_candidates:
        parts.append(
            f"愿意当话事人的还差 {need_candidates} 位（需 ≥{MIN_CANDIDATES}）"
        )
    detail = "开赛门槛未满足：" + "；".join(parts) if parts else "开赛门槛未满足"
    return _error(
        409,
        detail,
        "eligibility",
        need_players=need_players,
        need_candidates=need_candidates,
    )


# ---------------------------------------------------------------------------
# Audit helper (uses app.services.audit when available, else direct insert)
# ---------------------------------------------------------------------------


def _audit(
    conn: Connection,
    action: str,
    *,
    payload: dict[str, Any] | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
    actor_type: str = "ops",
    actor_id: int | None = None,
    now_ms: int | None = None,
) -> None:
    """Append one desensitized ``audit_logs`` row on the current transaction."""
    created_at = _iso_from_ms(_now_ms(now_ms))
    body = payload or {}
    payload_json = json.dumps(body, ensure_ascii=False, sort_keys=True, default=str)

    audit_service = None
    try:  # optional shared writer created by another phase
        from app.services import audit as audit_service  # type: ignore
    except Exception:
        audit_service = None
    writer = None
    if audit_service is not None:
        for name in ("write_audit", "log_audit", "record_audit"):
            candidate = getattr(audit_service, name, None)
            if callable(candidate):
                writer = candidate
                break
    if writer is not None:
        try:
            writer(
                conn,
                action=action,
                actor_type=actor_type,
                actor_id=actor_id,
                target_type=target_type,
                target_id=target_id,
                payload=body,
                created_at=created_at,
            )
            return
        except TypeError:
            pass

    conn.execute(
        text(
            "INSERT INTO audit_logs "
            "  (actor_type, actor_id, action, target_type, target_id, payload, created_at) "
            "VALUES (:actor_type, :actor_id, :action, :target_type, :target_id, "
            "        :payload, :created_at)"
        ),
        {
            "actor_type": actor_type,
            "actor_id": actor_id,
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "payload": payload_json,
            "created_at": created_at,
        },
    )


# ---------------------------------------------------------------------------
# Season row loading & lazy lock
# ---------------------------------------------------------------------------


def _load_season(conn: Connection, *, for_update: bool = False) -> dict[str, Any] | None:
    sql = f"SELECT {_SEASON_COLUMNS} FROM seasons ORDER BY id DESC LIMIT 1"
    if for_update and conn.dialect.name == "postgresql":
        sql += " FOR UPDATE"
    row = conn.execute(text(sql)).mappings().first()
    return dict(row) if row is not None else None


def _require_season(conn: Connection, *, for_update: bool = False) -> dict[str, Any]:
    season = _load_season(conn, for_update=for_update)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    return season


def _lock_due(season: dict[str, Any] | None, now_ms: int) -> bool:
    if not season or season.get("status") != "score_public":
        return False
    lock_at_ms = _parse_iso_ms(season.get("score_lock_at"))
    return lock_at_ms is not None and now_ms >= lock_at_ms


def is_lazy_lock_due(conn: Connection, now_ms: int | None = None) -> bool:
    """Pure read check: would the 24h window have elapsed right now?"""
    return _lock_due(_load_season(conn), _now_ms(now_ms))


def lock_if_due(
    conn: Connection, now_ms: int | None = None, *, trigger: str = "auto"
) -> bool:
    """Persist ``score_public → score_locked`` when ``now >= score_lock_at``.

    Caller must be inside a write transaction for the transition to commit.
    Returns ``True`` only when this call actually transitioned the row.
    """
    now = _now_ms(now_ms)
    season = _load_season(conn)
    if not _lock_due(season, now):
        return False
    lock_at = season["score_lock_at"]
    result = conn.execute(
        text(
            "UPDATE seasons SET status = 'score_locked' "
            " WHERE id = :id AND status = 'score_public'"
        ),
        {"id": int(season["id"])},
    )
    if int(getattr(result, "rowcount", 0) or 0) == 0:
        return False
    _audit(
        conn,
        "season.lock_score",
        actor_type="system",
        target_type="season",
        target_id=int(season["id"]),
        now_ms=now,
        payload={
            "season_id": int(season["id"]),
            "trigger": trigger,
            "score_lock_at": lock_at,
            "locked_at": _iso_from_ms(now),
        },
    )
    return True


def _refresh_season(
    conn: Connection, now_ms: int, *, for_update: bool = False
) -> dict[str, Any]:
    """Apply due lazy lock, then return the season row (optionally row-locked)."""
    lock_if_due(conn, now_ms, trigger="auto")
    return _require_season(conn, for_update=for_update)


def get_season(conn: Connection, now_ms: int | None = None) -> dict[str, Any] | None:
    """Return the latest season row dict (or ``None``), with lazy lock applied.

    The lazy lock write only persists when the caller is inside a write
    transaction; read-only callers still see the effective ``score_locked``
    status in the returned dict.
    """
    now = _now_ms(now_ms)
    lock_if_due(conn, now, trigger="auto")
    return _load_season(conn)


def _score_locked_status(status: str | None) -> bool:
    return status is not None and status not in ("signup", "score_public")


def _remaining_lock_ms(season: dict[str, Any] | None, now_ms: int) -> int:
    if not season or season.get("status") != "score_public":
        return 0
    lock_at_ms = _parse_iso_ms(season.get("score_lock_at"))
    if lock_at_ms is None:
        return 0
    return max(0, lock_at_ms - now_ms)


_PUBLISHED_STATUSES = frozenset(
    {
        "score_public",
        "score_locked",
        "captain_vote",
        "captains_set",
        "ongoing",
        "finished",
    }
)


def is_published(season: dict[str, Any] | None) -> bool:
    """True once registration closed at least once (MMR list may be public)."""
    if not season:
        return False
    status = season.get("status")
    return bool(
        status in _PUBLISHED_STATUSES
        or season.get("registration_closed_at") not in (None, "")
    )


def is_new_feedback_open(season: dict[str, Any] | None, now_ms: int) -> bool:
    """New disputes/reports close at min(close+24h, score_lock_at).

    Extending ``score_lock_at`` only keeps existing records open for
    appeal/statement; it must not open new submissions.
    """
    if not season or season.get("status") != "score_public":
        return False
    lock_ms = _parse_iso_ms(season.get("score_lock_at"))
    if lock_ms is None or now_ms >= lock_ms:
        return False
    close_ms = _parse_iso_ms(season.get("registration_closed_at"))
    if close_ms is None:
        return True
    cutoff = min(close_ms + SCORE_PUBLIC_WINDOW_MS, lock_ms)
    return now_ms < cutoff


def _public_player_row(row: dict[str, Any]) -> dict[str, Any]:
    """Whitelisted public player payload + SP (never steam/wechat/password)."""
    mmr_raw = row.get("mmr")
    mmr = int(mmr_raw) if mmr_raw is not None else None
    return {
        "player_id": int(row["id"]) if row.get("id") is not None else row.get("player_id"),
        "nickname": row.get("nickname"),
        "mmr": mmr,
        "sp": scoring.sp(mmr) if mmr is not None else None,
        "positions": players.parse_positions_csv(row.get("positions")),
        "intro": row.get("intro") or "",
    }


def _fetch_player_row(conn: Connection, player_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT id, nickname, mmr, positions, intro, willing_captain, "
            "       status, anonymized_at "
            "  FROM players WHERE id = :id"
        ),
        {"id": int(player_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _is_eligible_player_row(row: dict[str, Any] | None) -> bool:
    if row is None:
        return False
    return (
        row.get("status") in _ELIGIBLE_STATUSES
        and row.get("anonymized_at") in (None, "")
    )


# ---------------------------------------------------------------------------
# Season state (GET /api/season)
# ---------------------------------------------------------------------------


def get_state(
    conn: Connection,
    viewer_player_id: int | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Build the ``GET /api/season`` payload (lazy lock handled)."""
    now = _now_ms(now_ms)
    lock_if_due(conn, now, trigger="auto")
    season = _load_season(conn)
    status = season["status"] if season is not None else None
    sid = int(season["id"]) if season is not None else None

    signup_count = (
        len(queries.eligible_registered_players(conn, sid)) if sid is not None else 0
    )

    my: dict[str, Any] | None = None
    if viewer_player_id is not None:
        viewer_id = _coerce_player_id(viewer_player_id)
        prow = _fetch_player_row(conn, viewer_id) if viewer_id is not None else None
        if _is_eligible_player_row(prow):
            role = players.player_role(conn, sid, viewer_id)
            is_candidate = False
            if sid is not None and prow.get("willing_captain") == 1:
                excluded = conn.execute(
                    text(
                        "SELECT 1 FROM season_exclusions "
                        " WHERE season_id = :sid AND player_id = :pid LIMIT 1"
                    ),
                    {"sid": sid, "pid": viewer_id},
                ).first()
                snapshot_candidates = _vote_candidate_snapshot_ids(conn, season)
                is_candidate = excluded is None and (
                    snapshot_candidates is None
                    or viewer_id in snapshot_candidates
                )
            my = {
                "player_id": viewer_id,
                "nickname": prow.get("nickname"),
                "role": role,
                "willing_captain": bool(prow.get("willing_captain")),
                "is_candidate": bool(is_candidate),
            }

    season_payload = None
    if season is not None:
        season_payload = {
            "id": int(season["id"]),
            "name": season["name"],
            "status": season["status"],
            "periods_total": int(season["periods_total"]),
            "registration_closed_at": season["registration_closed_at"],
            "score_lock_at": season["score_lock_at"],
            "ended_at": season["ended_at"],
            "ended_reason": season["ended_reason"],
            "league_url": season["league_url"],
            "created_at": season["created_at"],
        }

    period_payload = None
    if sid is not None:
        prow = conn.execute(
            text(
                "SELECT id, period_no, status FROM periods "
                " WHERE season_id = :sid "
                " ORDER BY period_no DESC, id DESC LIMIT 1"
            ),
            {"sid": sid},
        ).mappings().first()
        if prow is not None:
            period_payload = {
                "id": int(prow["id"]),
                "period_no": int(prow["period_no"]),
                "status": prow["status"],
            }

    return {
        "now_ms": now,
        "status": status,
        "period": period_payload,
        "season": season_payload,
        "league_url": season["league_url"] if season is not None else None,
        "periods_total": int(season["periods_total"]) if season is not None else None,
        "registration_closed_at": (
            season["registration_closed_at"] if season is not None else None
        ),
        "score_lock_at": season["score_lock_at"] if season is not None else None,
        "ended_at": season["ended_at"] if season is not None else None,
        "ended_reason": season["ended_reason"] if season is not None else None,
        "timeline": {
            "registration_closed_at": (
                season["registration_closed_at"] if season is not None else None
            ),
            "score_lock_at": season["score_lock_at"] if season is not None else None,
            "ended_at": season["ended_at"] if season is not None else None,
        },
        "score_public": status == "score_public",
        "score_locked": _score_locked_status(status),
        "score_lock_remaining_ms": _remaining_lock_ms(season, now),
        "signup_open": bool(season is not None and players.registration_is_open(season)),
        "signup_count": signup_count,
        "my": my,
    }


# ---------------------------------------------------------------------------
# Season transitions (ops)
# ---------------------------------------------------------------------------


def _initial_lock_snapshot_ids(
    conn: Connection, season_id: int
) -> tuple[set[int], set[int]] | None:
    """Return (registered_ids, candidate_ids) recorded by the latest initial lock.

    P9: locking the initial public/vote roster does not close registration.
    New registrants can still sign up and join later periods, but cannot be
    added retroactively to the locked public/vote candidate snapshot.
    """
    row = conn.execute(
        text(
            "SELECT payload FROM audit_logs "
            " WHERE action IN ('season.close_registration', 'season.relock_initial_roster') "
            "   AND target_type = 'season' AND target_id = :sid "
            " ORDER BY id DESC LIMIT 1"
        ),
        {"sid": int(season_id)},
    ).mappings().first()
    if row is None or not row.get("payload"):
        return None
    try:
        payload = json.loads(row["payload"])
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    raw_reg = payload.get("registered_player_ids")
    raw_cand = payload.get("candidate_player_ids")
    if not isinstance(raw_reg, list) or not isinstance(raw_cand, list):
        return None
    try:
        return ({int(x) for x in raw_reg}, {int(x) for x in raw_cand})
    except (TypeError, ValueError):
        return None


def _vote_initial_snapshot_ids(
    conn: Connection, season: dict[str, Any] | None
) -> tuple[set[int], set[int]] | None:
    """Initial roster snapshot for voting: lock audit snapshot, or legacy fallback.

    Returns ``(registered_ids, candidate_ids)`` recorded at the initial roster
    lock.  Old databases predating the audit snapshot IDs are reconstructed
    from ``registration_closed_at`` + ``players.created_at`` so post-lock
    registrants still cannot enter the initial vote snapshot.
    """
    if season is None:
        return None
    sid = int(season["id"])
    snapshot = _initial_lock_snapshot_ids(conn, sid)
    if snapshot is not None:
        return snapshot
    lock_ms = _parse_iso_ms(season.get("registration_closed_at"))
    if lock_ms is None:
        return None
    rows = conn.execute(
        text("SELECT id, created_at, willing_captain FROM players")
    ).mappings().all()
    initial_ids: set[int] = set()
    candidate_ids: set[int] = set()
    for row in rows:
        raw_created = row.get("created_at")
        created_ms = _parse_iso_ms(raw_created)
        if created_ms is None and raw_created is not None:
            created_ms = _parse_iso_ms(str(raw_created))
        if created_ms is not None and created_ms > lock_ms:
            continue
        pid = int(row["id"])
        initial_ids.add(pid)
        if int(row.get("willing_captain") or 0) == 1:
            candidate_ids.add(pid)
    if not initial_ids:
        return None
    return initial_ids, candidate_ids


def _vote_registered_players(
    conn: Connection, season: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Current eligible registrants intersected with the initial roster snapshot."""
    if season is None:
        return []
    sid = int(season["id"])
    registered = queries.eligible_registered_players(conn, sid)
    snapshot = _vote_initial_snapshot_ids(conn, season)
    if snapshot is not None and snapshot[0] is not None:
        allowed = snapshot[0]
        registered = [r for r in registered if int(r["id"]) in allowed]
    return registered


def _vote_voter_ids(
    conn: Connection, season: dict[str, Any] | None
) -> set[int]:
    return {int(row["id"]) for row in _vote_registered_players(conn, season)}


def _vote_candidate_snapshot_ids(
    conn: Connection, season: dict[str, Any] | None
) -> set[int] | None:
    snapshot = _vote_initial_snapshot_ids(conn, season)
    if snapshot is None:
        return None
    return snapshot[1]


def initial_vote_registered_players(
    conn: Connection, season: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Public helper: current valid registrants in the initial vote roster."""
    return _vote_registered_players(conn, season)


def initial_vote_candidate_players(
    conn: Connection, season: dict[str, Any] | None
) -> list[dict[str, Any]]:
    """Public helper: current valid candidates in the initial vote roster."""
    if season is None:
        return []
    return _effective_candidates(
        conn, int(season["id"]), None, season=season
    )


def initial_vote_snapshot_ids(
    conn: Connection, season: dict[str, Any] | None
) -> tuple[set[int], set[int]] | None:
    """Public helper: (registered_ids, candidate_ids) of the initial snapshot."""
    return _vote_initial_snapshot_ids(conn, season)


def _relation_inputs(conn: Connection) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Load raw relations and eligible player rows with Steam codes (internal)."""
    raw_relations = [
        dict(row)
        for row in conn.execute(
            text(
                "SELECT from_player, to_player, to_steam_id, kind "
                "  FROM player_relations ORDER BY id"
            )
        ).mappings().all()
    ]
    eligible_rows = conn.execute(
        text(
            "SELECT id, nickname, mmr, positions, intro, willing_captain, status, "
            "       steam_friend_code "
            "  FROM players "
            " WHERE status IN ('registered', 'active') "
            "   AND anonymized_at IS NULL "
            " ORDER BY id"
        )
    ).mappings().all()
    return raw_relations, [dict(row) for row in eligible_rows]


def resolve_new_participant_relations(
    conn: Connection,
    season: dict[str, Any] | None,
    period: dict[str, Any] | None,
    participant_ids: list[int] | set[int] | tuple[int, ...],
    *,
    now_db: str | None = None,
) -> int:
    """Append established relations for post-lock new registrants.

    P9 rule: the initial roster lock resolves all existing relations.  A
    later registrant's relations are resolved before their first not-yet-
    started period (called on boarding in boarding/closed and again at
    start_draft as a fallback).  Append-only: existing season_relations are
    never rewritten, so completed periods are not retroactively changed.
    """
    if season is None or period is None:
        return 0
    sid = int(season["id"])
    pids = {int(x) for x in participant_ids if x is not None}
    if not pids:
        return 0
    snapshot = _initial_lock_snapshot_ids(conn, sid)
    if snapshot is not None:
        new_ids = pids - snapshot[0]
    else:
        lock_at = season.get("registration_closed_at")
        if lock_at:
            new_ids = {
                pid
                for pid in pids
                if str(pid) in {
                    str(row["id"])
                    for row in conn.execute(
                        text(
                            "SELECT id FROM players "
                            " WHERE id IN :ids AND created_at > :lock_at"
                        ).bindparams(bindparam("ids", expanding=True)),
                        {"ids": sorted(pids), "lock_at": str(lock_at)},
                    ).mappings().all()
                }
            }
        else:
            new_ids = set(pids)
    if not new_ids:
        return 0
    raw_relations, relation_players = _relation_inputs(conn)
    resolved = relations.compute_season_relations(
        relation_players,
        raw_relations,
        season_id=sid,
        resolved_at=now_db or clock.db_now(),
    )
    existing = {
        (int(row["player_a"]), int(row["player_b"]))
        for row in conn.execute(
            text(
                "SELECT player_a, player_b FROM season_relations "
                " WHERE season_id = :sid"
            ),
            {"sid": sid},
        ).mappings().all()
    }
    inserted = 0
    for row in resolved:
        a, b = int(row["player_a"]), int(row["player_b"])
        if a not in new_ids and b not in new_ids:
            continue
        if (a, b) in existing:
            continue
        conn.execute(
            text(
                "INSERT INTO season_relations "
                "  (season_id, player_a, player_b, kind, origin, a_fill, b_fill, "
                "   resolved_at) "
                "VALUES (:season_id, :player_a, :player_b, :kind, :origin, "
                "        :a_fill, :b_fill, :resolved_at) "
                "ON CONFLICT(season_id, player_a, player_b) DO NOTHING"
            ),
            row,
        )
        existing.add((a, b))
        inserted += 1
    return inserted


def _store_initial_roster_lock(
    conn: Connection,
    season: dict[str, Any],
    registered: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
    now: int,
    *,
    relock: bool,
) -> dict[str, Any]:
    sid = int(season["id"])
    previous_status = season["status"]
    closed_at = _iso_from_ms(now)
    lock_at = _iso_from_ms(now + SCORE_PUBLIC_WINDOW_MS)
    updated = conn.execute(
        text(
            "UPDATE seasons "
            "   SET status = 'score_public', registration_closed_at = :closed_at, "
            "       score_lock_at = :lock_at "
            " WHERE id = :id"
        ),
        {"closed_at": closed_at, "lock_at": lock_at, "id": sid},
    )
    if int(getattr(updated, "rowcount", 0) or 0) == 0:
        raise _error(409, "赛季状态已变化，请刷新后重试", "state_conflict")

    raw_relations = [
        dict(row)
        for row in conn.execute(
            text(
                "SELECT from_player, to_player, to_steam_id, kind "
                "  FROM player_relations ORDER BY id"
            )
        ).mappings().all()
    ]
    # ``eligible_registered_players`` is privacy-whitelisted (no Steam codes);
    # build a local lookup so relation matching stays by Steam friend code.
    steam_codes = {
        int(row["id"]): row["steam_friend_code"]
        for row in conn.execute(
            text(
                "SELECT id, steam_friend_code FROM players "
                " WHERE status IN ('registered', 'active') "
                "   AND anonymized_at IS NULL"
            )
        ).mappings().all()
    }
    relation_players = [
        {**row, "steam_friend_code": steam_codes.get(int(row["id"]))}
        for row in registered
    ]
    resolved = relations.compute_season_relations(
        relation_players, raw_relations, season_id=sid, resolved_at=closed_at
    )
    conn.execute(
        text("DELETE FROM season_relations WHERE season_id = :sid"), {"sid": sid}
    )
    for row in resolved:
        conn.execute(
            text(
                "INSERT INTO season_relations "
                "  (season_id, player_a, player_b, kind, origin, a_fill, b_fill, "
                "   resolved_at) "
                "VALUES (:season_id, :player_a, :player_b, :kind, :origin, "
                "        :a_fill, :b_fill, :resolved_at)"
            ),
            row,
        )

    bond_count = sum(1 for row in resolved if row["kind"] == "bond")
    grudge_count = sum(1 for row in resolved if row["kind"] == "grudge")
    payload: dict[str, Any] = {
        "season_id": sid,
        "registration_closed_at": closed_at,
        "score_lock_at": lock_at,
        "registered_count": len(registered),
        "candidate_count": len(candidates),
        "registered_player_ids": [int(r["id"]) for r in registered],
        "candidate_player_ids": [int(c["id"]) for c in candidates],
        "relation_count": len(resolved),
        "bond_count": bond_count,
        "grudge_count": grudge_count,
    }
    audit_action = "season.close_registration"
    if relock:
        audit_action = "season.relock_initial_roster"
        payload["previous_status"] = previous_status
    _audit(
        conn,
        audit_action,
        target_type="season",
        target_id=sid,
        now_ms=now,
        payload=payload,
    )
    result: dict[str, Any] = {
        "ok": True,
        "status": "score_public",
        "season_id": sid,
        "registration_closed_at": closed_at,
        "score_lock_at": lock_at,
        "registered_count": len(registered),
        "candidate_count": len(candidates),
        "relation_count": len(resolved),
        "bond_count": bond_count,
        "grudge_count": grudge_count,
        "relocked": bool(relock),
    }
    if relock:
        result["previous_status"] = previous_status
    return result


def close_registration(conn: Connection, now_ms: int | None = None) -> dict[str, Any]:
    """Lock the initial public/vote roster and enter ``score_public``.

    P9: this is the initial roster snapshot point (legacy path name kept for
    compatibility with /api/ops/season/close-registration; the canonical route
    is /api/ops/season/lock-initial-roster).  Ordinary registration remains
    open after this transition.

    Raises ``HTTPException(409)`` with ``code='eligibility'`` and
    ``need_players`` / ``need_candidates`` when the thresholds are not met.
    Relations are re-resolved from the raw ``player_relations`` rows (which are
    kept intact) into ``season_relations`` in the same transaction.
    """
    now = _now_ms(now_ms)
    season = _require_season(conn, for_update=True)
    if season["status"] != "signup":
        raise _error(409, "当前不在报名期，无法关闭报名", "state_conflict")
    sid = int(season["id"])

    registered = queries.eligible_registered_players(conn, sid)
    candidates = queries.eligible_captain_candidates(conn, sid)
    if (
        len(registered) < MIN_REGISTERED_PLAYERS
        or len(candidates) < MIN_CANDIDATES
    ):
        raise _threshold_error(len(registered), len(candidates))
    return _store_initial_roster_lock(
        conn, season, registered, candidates, now, relock=False
    )


def lock_initial_roster(conn: Connection, now_ms: int | None = None) -> dict[str, Any]:
    """Lock or re-lock the initial roster before voting opens.

    - ``signup``: initial lock (same semantics as :func:`close_registration`).
    - ``score_public`` / ``score_locked``: re-lock from the current valid
      registrants/candidates (including post-lock signups, excluding removed
      identities), reset the public window to a fresh 24 hours, preserve all
      registrations/raw relations/history/audits, and append a re-lock audit.
      Rejected once a vote round exists or after voting opens.
    """
    now = _now_ms(now_ms)
    season = _require_season(conn, for_update=True)
    status = season["status"]
    sid = int(season["id"])
    if status == "signup":
        registered = queries.eligible_registered_players(conn, sid)
        candidates = queries.eligible_captain_candidates(conn, sid)
        if (
            len(registered) < MIN_REGISTERED_PLAYERS
            or len(candidates) < MIN_CANDIDATES
        ):
            raise _threshold_error(len(registered), len(candidates))
        return _store_initial_roster_lock(
            conn, season, registered, candidates, now, relock=False
        )
    if status not in ("score_public", "score_locked"):
        raise _error(
            409,
            "当前阶段不能重新锁定首轮名单（投票开启后不可重锁）",
            "state_conflict",
        )
    round_row = _load_round(conn, sid, for_update=True)
    if round_row is not None:
        raise _error(
            409, "投票已开启，不能重新锁定首轮名单", "state_conflict"
        )
    registered = queries.eligible_registered_players(conn, sid)
    candidates = queries.eligible_captain_candidates(conn, sid)
    if (
        len(registered) < MIN_REGISTERED_PLAYERS
        or len(candidates) < MIN_CANDIDATES
    ):
        raise _threshold_error(len(registered), len(candidates))
    return _store_initial_roster_lock(
        conn, season, registered, candidates, now, relock=True
    )


def reopen_registration(conn: Connection, now_ms: int | None = None) -> dict[str, Any]:
    """Deprecated P9.1 legacy route: registration stays open; no-op rejection.

    The old flow reset the season to ``signup`` and deleted resolved relations.
    P9.1 keeps registration open all season and only freezes initial public /
    vote snapshots, so this route must not clear or rewrite existing data.
    """
    _require_season(conn, for_update=True)
    raise _error(
        409,
        "报名持续开放，重开报名已废弃；首轮名单锁定不会关闭后续报名",
        "state_conflict",
    )


def lock_score(conn: Connection, now_ms: int | None = None) -> dict[str, Any]:
    """Manually ``score_public → score_locked`` (early lock)."""
    now = _now_ms(now_ms)
    season = _require_season(conn, for_update=True)
    sid = int(season["id"])
    if _lock_due(season, now):
        lock_if_due(conn, now, trigger="auto")
        season = _load_season(conn)
        return {
            "ok": True,
            "status": "score_locked",
            "season_id": sid,
            "score_lock_at": season["score_lock_at"] if season else None,
            "already_locked": True,
            "trigger": "auto",
        }
    if season["status"] != "score_public":
        raise _error(409, "当前阶段不能锁定分数", "state_conflict")
    conn.execute(
        text(
            "UPDATE seasons SET status = 'score_locked' "
            " WHERE id = :id AND status = 'score_public'"
        ),
        {"id": sid},
    )
    _audit(
        conn,
        "season.lock_score",
        target_type="season",
        target_id=sid,
        now_ms=now,
        payload={
            "season_id": sid,
            "trigger": "manual",
            "score_lock_at": season["score_lock_at"],
            "locked_at": _iso_from_ms(now),
        },
    )
    return {
        "ok": True,
        "status": "score_locked",
        "season_id": sid,
        "score_lock_at": season["score_lock_at"],
        "already_locked": False,
        "trigger": "manual",
    }


def score_correct(
    conn: Connection,
    player_id: int,
    mmr: int,
    reason: str = "",
    evidence: Any = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Correct a registrant's MMR during ``score_public`` (before lock)."""
    now = _now_ms(now_ms)
    season = _refresh_season(conn, now, for_update=True)
    sid = int(season["id"])
    if season["status"] != "score_public":
        raise _error(409, "仅公示期内可更正分数（公示已结束或尚未开始）", "state_conflict")

    pid = _coerce_player_id(player_id)
    if pid is None:
        raise _error(400, "玩家 ID 不合法", "validation_error")
    prow = _fetch_player_row(conn, pid)
    if prow is None:
        raise _error(404, "玩家不存在", "not_found")
    if not _is_eligible_player_row(prow):
        raise _error(409, "该玩家不在公示名单中", "state_conflict")

    try:
        new_mmr = players.validate_mmr(mmr)
    except players.PlayerValidationError as exc:
        raise _error(400, str(exc), "validation_error")

    old_mmr_raw = prow.get("mmr")
    old_mmr = int(old_mmr_raw) if old_mmr_raw is not None else None
    old_sp = scoring.sp(old_mmr) if old_mmr is not None else None
    new_sp = scoring.sp(new_mmr)
    now_iso = _iso_from_ms(now)
    conn.execute(
        text("UPDATE players SET mmr = :mmr, updated_at = :updated_at WHERE id = :id"),
        {"mmr": new_mmr, "updated_at": now_iso, "id": pid},
    )
    reason_text = "" if reason is None else str(reason)
    _audit(
        conn,
        "season.score_correct",
        target_type="player",
        target_id=pid,
        now_ms=now,
        payload={
            "season_id": sid,
            "player_id": pid,
            "nickname": prow.get("nickname"),
            "old_mmr": old_mmr,
            "new_mmr": new_mmr,
            "old_sp": old_sp,
            "new_sp": new_sp,
            "reason": reason_text,
            "evidence": evidence,
        },
    )
    return {
        "ok": True,
        "season_id": sid,
        "player_id": pid,
        "nickname": prow.get("nickname"),
        "old_mmr": old_mmr,
        "new_mmr": new_mmr,
        "mmr": new_mmr,
        "old_sp": old_sp,
        "sp": new_sp,
        "changed": old_mmr != new_mmr,
        "reason": reason_text,
    }


def exclude_candidate(
    conn: Connection,
    player_id: int,
    reason: str = "",
    now_ms: int | None = None,
    *,
    enforce_threshold: bool = True,
) -> dict[str, Any]:
    """Remove a captain candidate before voting opens (effective pool ≥ 4).

    ``enforce_threshold=False`` is used only by report resolution, where
    FR-1.8 allows the initial pool to drop below threshold and consequently
    blocks vote/open until a re-lock/termination.
    """
    now = _now_ms(now_ms)
    season = _refresh_season(conn, now, for_update=True)
    sid = int(season["id"])
    if season["status"] not in ("signup", "score_public", "score_locked"):
        raise _error(409, "投票已开启，不能再移出候选人", "state_conflict")

    pid = _coerce_player_id(player_id)
    if pid is None:
        raise _error(400, "玩家 ID 不合法", "validation_error")
    prow = _fetch_player_row(conn, pid)
    if prow is None:
        raise _error(404, "玩家不存在", "not_found")

    existing = conn.execute(
        text(
            "SELECT id, reason, created_at FROM season_exclusions "
            " WHERE season_id = :sid AND player_id = :pid"
        ),
        {"sid": sid, "pid": pid},
    ).mappings().first()
    candidates = _effective_candidates(conn, sid, None, season=season)
    if existing is not None:
        return {
            "ok": True,
            "season_id": sid,
            "player_id": pid,
            "nickname": prow.get("nickname"),
            "excluded": True,
            "already_excluded": True,
            "candidate_count": len(candidates),
        }

    if (
        not _is_eligible_player_row(prow)
        or int(prow.get("willing_captain") or 0) != 1
    ):
        raise _error(409, "该玩家不是有效话事人候选", "state_conflict")

    candidate_ids = {int(c["id"]) for c in candidates}
    if pid not in candidate_ids:
        raise _error(409, "该玩家不在有效候选人名单中", "state_conflict")

    remaining = len(candidate_ids) - 1
    if enforce_threshold and remaining < MIN_CANDIDATES:
        need = MIN_CANDIDATES - remaining
        raise _error(
            409,
            f"移出后有效候选人不足 {MIN_CANDIDATES} 位（还差 {need} 位）",
            "eligibility",
            need_candidates=need,
            need_players=0,
        )

    reason_text = "" if reason is None else str(reason)
    conn.execute(
        text(
            "INSERT INTO season_exclusions (season_id, player_id, reason, created_at) "
            "VALUES (:sid, :pid, :reason, :created_at)"
        ),
        {
            "sid": sid,
            "pid": pid,
            "reason": reason_text,
            "created_at": _iso_from_ms(now),
        },
    )
    _audit(
        conn,
        "season.exclude_candidate",
        target_type="player",
        target_id=pid,
        now_ms=now,
        payload={
            "season_id": sid,
            "player_id": pid,
            "nickname": prow.get("nickname"),
            "reason": reason_text,
            "remaining_candidates": remaining,
        },
    )
    return {
        "ok": True,
        "season_id": sid,
        "player_id": pid,
        "nickname": prow.get("nickname"),
        "excluded": True,
        "already_excluded": False,
        "candidate_count": remaining,
    }


def end_season(
    conn: Connection, reason: str = "", now_ms: int | None = None
) -> dict[str, Any]:
    """Early termination: any active stage → ``ended_early`` (idempotent)."""
    now = _now_ms(now_ms)
    season = _refresh_season(conn, now, for_update=True)
    sid = int(season["id"])
    status = season["status"]
    reason_text = "" if reason is None else str(reason)
    if status == "ended_early":
        return {
            "ok": True,
            "status": "ended_early",
            "season_id": sid,
            "previous_status": status,
            "ended_at": season["ended_at"],
            "ended_reason": season["ended_reason"],
            "already_ended": True,
        }
    if status == "finished":
        raise _error(409, "赛季已正常结束，无法提前终止", "state_conflict")

    ended_at = _iso_from_ms(now)
    conn.execute(
        text(
            "UPDATE seasons "
            "   SET status = 'ended_early', ended_at = :ended_at, "
            "       ended_reason = :ended_reason "
            " WHERE id = :id"
        ),
        {"ended_at": ended_at, "ended_reason": reason_text, "id": sid},
    )
    _audit(
        conn,
        "season.end",
        target_type="season",
        target_id=sid,
        now_ms=now,
        payload={
            "season_id": sid,
            "previous_status": status,
            "reason": reason_text,
            "ended_at": ended_at,
        },
    )
    return {
        "ok": True,
        "status": "ended_early",
        "season_id": sid,
        "previous_status": status,
        "ended_at": ended_at,
        "ended_reason": reason_text,
        "already_ended": False,
    }


# ---------------------------------------------------------------------------
# Scoreboard (GET /api/scoreboard)
# ---------------------------------------------------------------------------


def get_scoreboard(
    conn: Connection,
    viewer_player_id: int | None = None,
    request: Any = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Build the privacy-safe ``GET /api/scoreboard`` payload.

    ``request`` is accepted for router symmetry and unused (the router resolves
    the viewer and passes ``viewer_player_id``).
    """
    del request
    now = _now_ms(now_ms)
    lock_if_due(conn, now, trigger="auto")
    season = _load_season(conn)
    status = season["status"] if season is not None else None
    sid = int(season["id"]) if season is not None else None
    published = is_published(season)

    if published and season is not None:
        registered = _vote_registered_players(conn, season)
    else:
        registered = (
            queries.eligible_registered_players(conn, sid) if sid is not None else []
        )
    listed = [_public_player_row(row) for row in registered] if published else []

    my_reports: list[dict[str, Any]] = []
    report_against_me: list[dict[str, Any]] = []
    score_disputes_against_me: list[dict[str, Any]] = []

    viewer_id = _coerce_player_id(viewer_player_id) if viewer_player_id is not None else None
    viewer = _fetch_player_row(conn, viewer_id) if viewer_id is not None else None
    if published and sid is not None and _is_eligible_player_row(viewer) and viewer_id is not None:
        target_names = {
            int(row["id"]): row["nickname"]
            for row in conn.execute(
                text("SELECT id, nickname FROM players")
            ).mappings().all()
        }
        report_rows = conn.execute(
            text(
                "SELECT id, target_player_id, kind, note, status, created_at, "
                "       resolution_action, resolution_reason, resolved_at, "
                "       image_mime "
                "  FROM player_reports "
                " WHERE season_id = :sid AND submitted_by = :pid "
                " ORDER BY id DESC"
            ),
            {"sid": sid, "pid": viewer_id},
        ).mappings().all()
        for row in report_rows:
            target_id = int(row["target_player_id"])
            my_reports.append(
                {
                    "report_id": int(row["id"]),
                    "target_player_id": target_id,
                    "target_nickname": target_names.get(target_id),
                    "kind": row["kind"],
                    "note": row["note"],
                    "status": row["status"],
                    "created_at": row["created_at"],
                    "resolved_at": row["resolved_at"],
                    "resolution_action": row["resolution_action"],
                    "resolution_reason": row["resolution_reason"],
                    "has_image": row["image_mime"] is not None,
                }
            )

        against_rows = conn.execute(
            text(
                "SELECT id, kind, note, status, created_at, resolution_action, "
                "       resolution_reason, resolved_at, stated_at "
                "  FROM player_reports "
                " WHERE season_id = :sid AND target_player_id = :pid "
                " ORDER BY id DESC"
            ),
            {"sid": sid, "pid": viewer_id},
        ).mappings().all()
        for row in against_rows:
            # 被举报者本人可见类型与说明（FR-2.5）；永不返回举报人身份。
            report_against_me.append(
                {
                    "pending": row["status"] == "pending_manual",
                    "report_id": int(row["id"]),
                    "status": row["status"],
                    "kind": row["kind"],
                    "note": row["note"],
                    "created_at": row["created_at"],
                    "resolution_action": row["resolution_action"],
                    "resolution_reason": row["resolution_reason"],
                    "resolved_at": row["resolved_at"],
                    "stated": row["stated_at"] is not None,
                }
            )

        # 被异议者本人视图（FR-2.2）：能看到有人对自己提异议并可申诉；不泄露提交人。
        dispute_rows = conn.execute(
            text(
                "SELECT id, status, note, created_at, appealed_at, resolved_at, resolution_reason "
                "  FROM score_disputes "
                " WHERE season_id = :sid AND target_player_id = :pid "
                " ORDER BY id DESC"
            ),
            {"sid": sid, "pid": viewer_id},
        ).mappings().all()
        lock_open = _remaining_lock_ms(season, now) > 0
        for row in dispute_rows:
            appealed = row["appealed_at"] is not None
            can_appeal = bool(
                lock_open
                and not appealed
                and row["status"] in ("pending_confirm", "pending_manual")
            )
            score_disputes_against_me.append(
                {
                    "dispute_id": int(row["id"]),
                    "status": row["status"],
                    "note": row["note"],
                    "created_at": row["created_at"],
                    "appealed": appealed,
                    "can_appeal": can_appeal,
                    "resolved_at": row["resolved_at"],
                    "resolution_reason": row["resolution_reason"],
                }
            )

    return {
        "published": published,
        "status": status,
        "signup_count": len(registered),
        "score_public": status == "score_public",
        "score_locked": _score_locked_status(status),
        "score_lock_at": season["score_lock_at"] if season is not None else None,
        "score_lock_remaining_ms": _remaining_lock_ms(season, now),
        "new_feedback_open": is_new_feedback_open(season, now),
        "players": listed,
        "my_reports": my_reports,
        "report_against_me": report_against_me,
        "score_disputes_against_me": score_disputes_against_me,
    }


# ---------------------------------------------------------------------------
# Vote rounds: loading / counting helpers
# ---------------------------------------------------------------------------


def _load_round(
    conn: Connection,
    season_id: int,
    round_no: int = 1,
    *,
    for_update: bool = False,
) -> dict[str, Any] | None:
    sql = (
        f"SELECT {_ROUND_COLUMNS} FROM captain_vote_rounds "
        " WHERE season_id = :sid AND round_no = :round_no"
    )
    if for_update and conn.dialect.name == "postgresql":
        sql += " FOR UPDATE"
    row = conn.execute(
        text(sql), {"sid": int(season_id), "round_no": int(round_no)}
    ).mappings().first()
    return dict(row) if row is not None else None


def _effective_candidates(
    conn: Connection,
    season_id: int,
    round_row: dict[str, Any] | None = None,
    *,
    season: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Valid candidates: current eligible ∩ initial snapshot ∩ round snapshot."""
    eligible = queries.eligible_captain_candidates(conn, season_id)
    if season is None:
        loaded = _load_season(conn)
        if loaded is not None and int(loaded["id"]) == int(season_id):
            season = loaded
    if season is not None and int(season["id"]) == int(season_id):
        snapshot_candidates = _vote_candidate_snapshot_ids(conn, season)
        if snapshot_candidates is not None:
            eligible = [
                c for c in eligible if int(c["id"]) in snapshot_candidates
            ]
    if round_row is None:
        return eligible
    raw = round_row.get("candidate_ids")
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        return eligible
    parsed = _json_loads(raw, None)
    if not isinstance(parsed, list):
        return eligible
    snapshot: set[int] = set()
    for item in parsed:
        if isinstance(item, bool):
            continue
        try:
            snapshot.add(int(item))
        except (TypeError, ValueError):
            continue
    return [c for c in eligible if int(c["id"]) in snapshot]


def _vote_counts(
    conn: Connection,
    season_id: int,
    round_no: int = 1,
    candidate_ids: set[int] | list[int] | None = None,
    *,
    voter_ids: set[int] | list[int] | None = None,
) -> dict[int, int]:
    """Count ballots, optionally restricted to valid candidate/voter ids."""
    if voter_ids is not None:
        allowed_voters = sorted({int(v) for v in voter_ids})
        if not allowed_voters:
            return (
                {int(cid): 0 for cid in candidate_ids}
                if candidate_ids is not None
                else {}
            )
        stmt = text(
            "SELECT candidate_id, COUNT(*) AS cnt FROM captain_votes "
            " WHERE season_id = :sid AND round_no = :round_no "
            "   AND voter_id IN :voter_ids "
            " GROUP BY candidate_id"
        ).bindparams(bindparam("voter_ids", expanding=True))
        params: dict[str, Any] = {
            "sid": int(season_id),
            "round_no": int(round_no),
            "voter_ids": allowed_voters,
        }
    else:
        stmt = text(
            "SELECT candidate_id, COUNT(*) AS cnt FROM captain_votes "
            " WHERE season_id = :sid AND round_no = :round_no "
            " GROUP BY candidate_id"
        )
        params = {"sid": int(season_id), "round_no": int(round_no)}
    rows = conn.execute(stmt, params).mappings().all()
    raw = {int(r["candidate_id"]): int(r["cnt"]) for r in rows}
    if candidate_ids is None:
        return raw
    return {int(cid): raw.get(int(cid), 0) for cid in candidate_ids}


def _relation_counts(
    conn: Connection,
    season_id: int,
    candidate_ids: set[int],
    allowed_counterparts: set[int] | None = None,
) -> tuple[dict[int, int], dict[int, int]]:
    """Count established grudge/bond relations involving each candidate.

    ``allowed_counterparts`` restricts which counterparts count (eligible
    registrants that were not excluded from candidacy — FR-3.6).  The
    ``origin`` column is ignored (mutual + mixed both count); one-way fills are
    absent from ``season_relations`` by construction.
    """
    grudge = {cid: 0 for cid in candidate_ids}
    bond = {cid: 0 for cid in candidate_ids}
    rows = conn.execute(
        text(
            "SELECT player_a, player_b, kind FROM season_relations "
            " WHERE season_id = :sid"
        ),
        {"sid": int(season_id)},
    ).mappings().all()
    for row in rows:
        a = int(row["player_a"])
        b = int(row["player_b"])
        kind = row["kind"]
        bucket = grudge if kind == "grudge" else bond if kind == "bond" else None
        if bucket is None:
            continue
        if a in candidate_ids and (
            allowed_counterparts is None or b in allowed_counterparts
        ):
            bucket[a] += 1
        if b in candidate_ids and (
            allowed_counterparts is None or a in allowed_counterparts
        ):
            bucket[b] += 1
    return grudge, bond


def _competition_ranks(ordered_ids: list[int], votes: dict[int, int]) -> dict[int, int]:
    ranks: dict[int, int] = {}
    current_rank = 0
    prev_votes: int | None = None
    for idx, cid in enumerate(ordered_ids, start=1):
        count = votes[cid]
        if count != prev_votes:
            current_rank = idx
            prev_votes = count
        ranks[cid] = current_rank
    return ranks


def _boundary_tie_info(
    ordered_ids: list[int], votes: dict[int, int]
) -> tuple[bool, list[int]]:
    """Whether the current standings have a boundary tie at 4th place."""
    if len(ordered_ids) <= CAPTAIN_SLOTS:
        return False, []
    boundary_votes = votes[ordered_ids[CAPTAIN_SLOTS - 1]]
    if votes[ordered_ids[CAPTAIN_SLOTS]] != boundary_votes:
        return False, []
    tied = [cid for cid in ordered_ids if votes[cid] == boundary_votes]
    return True, tied


def _players_by_ids(conn: Connection, ids: list[int]) -> dict[int, dict[str, Any]]:
    if not ids:
        return {}
    stmt = text(
        "SELECT id, nickname, mmr, positions, intro FROM players WHERE id IN :ids"
    ).bindparams(bindparam("ids", expanding=True))
    rows = conn.execute(stmt, {"ids": [int(i) for i in ids]}).mappings().all()
    return {int(r["id"]): dict(r) for r in rows}


# ---------------------------------------------------------------------------
# Vote open / close (ops)
# ---------------------------------------------------------------------------


def open_vote(conn: Connection, now_ms: int | None = None) -> dict[str, Any]:
    """``score_locked → captain_vote``: snapshot candidates, open round 1."""
    now = _now_ms(now_ms)
    season = _refresh_season(conn, now, for_update=True)
    sid = int(season["id"])
    status = season["status"]

    if status == "captain_vote":
        round_row = _load_round(conn, sid, for_update=True)
        if round_row is not None and round_row["status"] == "open":
            raw_ids = _json_loads(round_row["candidate_ids"], []) or []
            effective_ids = {
                int(c["id"])
                for c in _effective_candidates(
                    conn, sid, round_row, season=season
                )
            }
            cand_ids = [
                int(item)
                for item in raw_ids
                if not isinstance(item, bool)
                and str(item).lstrip("-").isdigit()
                and int(item) in effective_ids
            ]
            return {
                "ok": True,
                "status": "captain_vote",
                "season_id": sid,
                "round_no": 1,
                "opened_at": round_row["opened_at"],
                "candidate_ids": cand_ids,
                "candidate_count": len(cand_ids),
                "slots": CAPTAIN_SLOTS,
                "already_open": True,
            }
        raise _error(409, "投票轮次状态异常，无法重复开启", "state_conflict")

    if status != "score_locked":
        raise _error(409, "仅分数锁定后可开启投票", "state_conflict")

    registered = _vote_registered_players(conn, season)
    candidates = _effective_candidates(conn, sid, None, season=season)
    if (
        len(registered) < MIN_REGISTERED_PLAYERS
        or len(candidates) < MIN_CANDIDATES
    ):
        raise _threshold_error(len(registered), len(candidates))

    existing = _load_round(conn, sid, for_update=True)
    if existing is not None:
        raise _error(409, "投票轮次已存在", "state_conflict")

    candidate_ids = [int(c["id"]) for c in candidates]
    opened_at = _iso_from_ms(now)
    conn.execute(
        text(
            "INSERT INTO captain_vote_rounds "
            "  (season_id, round_no, status, candidate_ids, slots, opened_at) "
            "VALUES (:sid, 1, 'open', :candidate_ids, :slots, :opened_at)"
        ),
        {
            "sid": sid,
            "candidate_ids": json.dumps(candidate_ids, ensure_ascii=False),
            "slots": CAPTAIN_SLOTS,
            "opened_at": opened_at,
        },
    )
    updated = conn.execute(
        text(
            "UPDATE seasons SET status = 'captain_vote' "
            " WHERE id = :id AND status = 'score_locked'"
        ),
        {"id": sid},
    )
    if int(getattr(updated, "rowcount", 0) or 0) == 0:
        raise _error(409, "赛季状态已变化，请刷新后重试", "state_conflict")
    _audit(
        conn,
        "vote.open",
        target_type="season",
        target_id=sid,
        now_ms=now,
        payload={
            "season_id": sid,
            "round_no": 1,
            "opened_at": opened_at,
            "candidate_count": len(candidate_ids),
            "registered_count": len(registered),
            "candidate_ids": candidate_ids,
        },
    )
    return {
        "ok": True,
        "status": "captain_vote",
        "season_id": sid,
        "round_no": 1,
        "opened_at": opened_at,
        "candidate_ids": candidate_ids,
        "candidate_count": len(candidate_ids),
        "registered_count": len(registered),
        "slots": CAPTAIN_SLOTS,
        "already_open": False,
    }


def _assign_seeds(
    elected_ids: list[int], mmr_map: dict[int, int]
) -> tuple[list[int], dict[int, int], dict[int, int]]:
    """Order elected captains by MMR asc, breaking equal-MMR groups by lot.

    Returns ``(seed_order, seed_no_by_player, seed_lot_by_player)``.  RNG lots
    are drawn per member of an equal-MMR group in ``player_id`` ascending
    order (deterministic with a seeded test RNG).
    """
    seed_order: list[int] = []
    seed_lots: dict[int, int] = {}
    for mmr_value in sorted({mmr_map[cid] for cid in elected_ids}):
        group = sorted(cid for cid in elected_ids if mmr_map[cid] == mmr_value)
        if len(group) > 1:
            lots = {cid: int(rng.lot()) for cid in group}
            seed_lots.update(lots)
            group = sorted(group, key=lambda cid: (lots[cid], cid))
        seed_order.extend(group)
    seed_no = {cid: idx + 1 for idx, cid in enumerate(seed_order)}
    return seed_order, seed_no, seed_lots


def assign_seeds(
    elected_ids: list[int], mmr_map: dict[int, int]
) -> tuple[list[int], dict[int, int], dict[int, int]]:
    """Public wrapper around :func:`_assign_seeds` for ops captain transitions."""
    return _assign_seeds(elected_ids, mmr_map)


def close_vote(conn: Connection, now_ms: int | None = None) -> dict[str, Any]:
    """``captain_vote → captains_set``: tally, tie-break, write full ranking.

    Idempotent: when the round is already closed the stored
    ``captain_vote_rounds.result`` is returned (``already_closed=True``).
    """
    now = _now_ms(now_ms)
    season = _refresh_season(conn, now, for_update=True)
    sid = int(season["id"])
    round_row = _load_round(conn, sid, for_update=True)
    if round_row is None:
        raise _error(409, "投票尚未开启", "state_conflict")
    if round_row["status"] == "closed":
        stored = _json_loads(round_row["result"], None)
        if isinstance(stored, dict):
            payload = dict(stored)
            payload["ok"] = True
            payload["already_closed"] = True
            return payload
        raise _error(409, "投票已关闭", "state_conflict")
    if season["status"] != "captain_vote":
        raise _error(409, "当前阶段不能关闭投票", "state_conflict")

    candidates = _effective_candidates(conn, sid, round_row, season=season)
    if len(candidates) < MIN_CANDIDATES:
        need = MIN_CANDIDATES - len(candidates)
        raise _error(
            409,
            f"有效候选人不足 {MIN_CANDIDATES} 位，无法选出 {CAPTAIN_SLOTS} 位话事人（还差 {need} 位）",
            "eligibility",
            need_candidates=need,
            need_players=0,
        )

    cand_by_id = {int(c["id"]): c for c in candidates}
    registered_ids = _vote_voter_ids(conn, season)
    votes = _vote_counts(
        conn, sid, 1, set(cand_by_id), voter_ids=registered_ids
    )
    if registered_ids:
        voter_count = len(
            conn.execute(
                text(
                    "SELECT DISTINCT voter_id FROM captain_votes "
                    " WHERE season_id = :sid AND round_no = 1 "
                    "   AND voter_id IN :voter_ids"
                ).bindparams(bindparam("voter_ids", expanding=True)),
                {"sid": sid, "voter_ids": sorted(registered_ids)},
            ).scalars().all()
        )
    else:
        voter_count = 0
    total_votes = sum(votes.values())
    excluded_ids = {
        int(x)
        for x in conn.execute(
            text("SELECT player_id FROM season_exclusions WHERE season_id = :sid"),
            {"sid": sid},
        ).scalars().all()
    }
    allowed_counterparts = registered_ids - excluded_ids
    grudge_counts, bond_counts = _relation_counts(
        conn, sid, set(cand_by_id), allowed_counterparts
    )

    ordered_ids = sorted(
        cand_by_id, key=lambda cid: (-votes[cid], cid)
    )
    boundary_votes = votes[ordered_ids[CAPTAIN_SLOTS - 1]]
    strictly_above = [
        cid for cid in ordered_ids if votes[cid] > boundary_votes
    ]
    slots = CAPTAIN_SLOTS - len(strictly_above)
    tied_ids = [cid for cid in ordered_ids if votes[cid] == boundary_votes]
    boundary_tie = len(tied_ids) > slots

    lot_vals: dict[int, int] = {}
    elected_via_map: dict[int, str] = {cid: "main" for cid in strictly_above}
    boundary_info: dict[str, Any] | None = None

    if boundary_tie:
        for cid in sorted(tied_ids):
            lot_vals[cid] = int(rng.lot())
        tied_sorted = sorted(
            tied_ids,
            key=lambda cid: (-grudge_counts[cid], -bond_counts[cid], lot_vals[cid], cid),
        )
        winners = tied_sorted[:slots]
        losers = tied_sorted[slots:]
        cut = losers[0]
        for cid in winners:
            if grudge_counts[cid] > grudge_counts[cut]:
                elected_via_map[cid] = "grudge"
            elif bond_counts[cid] > bond_counts[cut]:
                elected_via_map[cid] = "bond"
            else:
                elected_via_map[cid] = "lot"
        below = [cid for cid in ordered_ids if votes[cid] < boundary_votes]
        final_ids = strictly_above + tied_sorted + below
        boundary_info = {
            "votes": boundary_votes,
            "slots": slots,
            "tied_player_ids": list(tied_ids),
            "ranked_player_ids": list(tied_sorted),
            "elected_player_ids": list(winners),
            "grudge": {str(cid): grudge_counts[cid] for cid in tied_ids},
            "bond": {str(cid): bond_counts[cid] for cid in tied_ids},
            "lot": {str(cid): lot_vals[cid] for cid in tied_ids},
            "elected_via": {str(cid): elected_via_map[cid] for cid in winners},
        }
    else:
        final_ids = ordered_ids
        elected_via_map = {cid: "main" for cid in final_ids[:CAPTAIN_SLOTS]}

    elected_ids = final_ids[:CAPTAIN_SLOTS]
    mmr_map: dict[int, int] = {}
    for cid in elected_ids:
        raw_mmr = cand_by_id[cid].get("mmr")
        mmr_map[cid] = int(raw_mmr) if raw_mmr is not None else 0
    seed_order, seed_map, seed_lots = _assign_seeds(elected_ids, mmr_map)

    ranking: list[dict[str, Any]] = []
    for idx, cid in enumerate(final_ids, start=1):
        c = cand_by_id[cid]
        elected = idx <= CAPTAIN_SLOTS
        raw_mmr = c.get("mmr")
        ranking.append(
            {
                "rank": idx,
                "player_id": cid,
                "nickname": c.get("nickname"),
                "mmr": int(raw_mmr) if raw_mmr is not None else None,
                "votes": votes[cid],
                "grudge": grudge_counts[cid],
                "bond": bond_counts[cid],
                "lot": lot_vals.get(cid),
                "elected_via": elected_via_map.get(cid) if elected else None,
                "elected": elected,
                "seed_no": seed_map.get(cid) if elected else None,
                "substitute": idx in SUBSTITUTE_RANKS,
                "seed_lot": seed_lots.get(cid),
            }
        )

    captains = [
        {
            "player_id": cid,
            "nickname": cand_by_id[cid].get("nickname"),
            "seed_no": seed_map[cid],
            "elected_via": elected_via_map[cid],
            "mmr": mmr_map[cid],
        }
        for cid in seed_order
    ]
    substitutes = [
        {
            "rank": row["rank"],
            "player_id": row["player_id"],
            "nickname": row["nickname"],
        }
        for row in ranking[CAPTAIN_SLOTS:SUBSTITUTE_RANKS[-1]]
    ]

    closed_at = _iso_from_ms(now)
    result = {
        "season_id": sid,
        "round_no": 1,
        "slots": CAPTAIN_SLOTS,
        "closed_at": closed_at,
        "candidate_count": len(candidates),
        "total_votes": total_votes,
        "voter_count": voter_count,
        "boundary": boundary_info,
        "ranking": ranking,
        "captains": captains,
        "substitutes": substitutes,
        "seed_draws": {str(cid): lot for cid, lot in seed_lots.items()},
    }

    for cid in seed_order:
        conn.execute(
            text(
                "INSERT INTO season_captains "
                "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
                "VALUES (:sid, :pid, :seed_no, :elected_via, 'active', :elected_at)"
            ),
            {
                "sid": sid,
                "pid": cid,
                "seed_no": seed_map[cid],
                "elected_via": elected_via_map[cid],
                "elected_at": closed_at,
            },
        )

    snapshot_ids = json.dumps(
        [int(c["id"]) for c in candidates], ensure_ascii=False
    )
    conn.execute(
        text(
            "UPDATE captain_vote_rounds "
            "   SET status = 'closed', closed_at = :closed_at, result = :result, "
            "       candidate_ids = :candidate_ids, slots = :slots "
            " WHERE id = :rid"
        ),
        {
            "closed_at": closed_at,
            "result": json.dumps(result, ensure_ascii=False),
            "candidate_ids": snapshot_ids,
            "slots": CAPTAIN_SLOTS,
            "rid": int(round_row["id"]),
        },
    )
    updated = conn.execute(
        text(
            "UPDATE seasons SET status = 'captains_set' "
            " WHERE id = :id AND status = 'captain_vote'"
        ),
        {"id": sid},
    )
    if int(getattr(updated, "rowcount", 0) or 0) == 0:
        raise _error(409, "赛季状态已变化，请刷新后重试", "state_conflict")

    _audit(
        conn,
        "vote.close",
        target_type="season",
        target_id=sid,
        now_ms=now,
        payload={
            "season_id": sid,
            "round_no": 1,
            "closed_at": closed_at,
            "candidate_count": len(candidates),
            "total_votes": total_votes,
            "voter_count": voter_count,
            "boundary_tied": boundary_info is not None,
            "captains": [
                {
                    "player_id": cap["player_id"],
                    "seed_no": cap["seed_no"],
                    "elected_via": cap["elected_via"],
                }
                for cap in captains
            ],
            "substitutes": substitutes,
        },
    )

    payload = dict(result)
    payload["ok"] = True
    payload["already_closed"] = False
    return payload


# ---------------------------------------------------------------------------
# Vote reads (GET /api/vote)
# ---------------------------------------------------------------------------


def _closed_view(
    conn: Connection, sid: int, round_row: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], Any, bool, list[int]]:
    """Build ``(candidates, ranking, boundary, tied, tied_ids)`` after close."""
    stored = _json_loads(round_row.get("result"), None)
    ranking_raw = stored.get("ranking") if isinstance(stored, dict) else None
    boundary = stored.get("boundary") if isinstance(stored, dict) else None
    if not isinstance(ranking_raw, list) or not ranking_raw:
        # Defensive fallback when a closed round has no stored result JSON.
        fallback = _effective_candidates(conn, sid, round_row)
        fallback_season = _load_season(conn)
        votes = _vote_counts(
            conn,
            sid,
            1,
            {int(c["id"]) for c in fallback},
            voter_ids=_vote_voter_ids(conn, fallback_season),
        )
        ordered = sorted(fallback, key=lambda c: (-votes[int(c["id"])], int(c["id"])))
        cap_rows = conn.execute(
            text(
                "SELECT player_id, seed_no, elected_via FROM season_captains "
                " WHERE season_id = :sid AND status = 'active'"
            ),
            {"sid": sid},
        ).mappings().all()
        cap_map = {int(r["player_id"]): dict(r) for r in cap_rows}
        ranking_raw = []
        for idx, c in enumerate(ordered, start=1):
            cid = int(c["id"])
            cap = cap_map.get(cid)
            ranking_raw.append(
                {
                    "rank": idx,
                    "player_id": cid,
                    "nickname": c.get("nickname"),
                    "mmr": c.get("mmr"),
                    "votes": votes[cid],
                    "grudge": 0,
                    "bond": 0,
                    "lot": None,
                    "elected_via": cap["elected_via"] if cap else None,
                    "elected": cap is not None,
                    "seed_no": cap["seed_no"] if cap else None,
                    "substitute": idx in SUBSTITUTE_RANKS,
                    "seed_lot": None,
                }
            )
        boundary = None

    ids: list[int] = []
    for row in ranking_raw:
        if isinstance(row, dict) and row.get("player_id") is not None:
            try:
                if not isinstance(row["player_id"], bool):
                    ids.append(int(row["player_id"]))
            except (TypeError, ValueError):
                continue
    info = _players_by_ids(conn, ids)

    ranking: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for pos, row in enumerate(ranking_raw, start=1):
        if not isinstance(row, dict):
            continue
        try:
            if isinstance(row.get("player_id"), bool) or row.get("player_id") is None:
                continue
            pid = int(row["player_id"])
        except (TypeError, ValueError):
            continue
        rank = int(row.get("rank") or pos)
        prow = info.get(pid, {})
        mmr_raw = prow.get("mmr", row.get("mmr"))
        mmr = int(mmr_raw) if mmr_raw is not None else None
        elected = bool(row.get("elected", rank <= CAPTAIN_SLOTS))
        item = {
            "player_id": pid,
            "nickname": prow.get("nickname") or row.get("nickname"),
            "mmr": mmr,
            "sp": scoring.sp(mmr) if mmr is not None else None,
            "positions": players.parse_positions_csv(prow.get("positions")),
            "intro": prow.get("intro") or "",
            "votes": int(row.get("votes") or 0),
            "rank": rank,
            "elected": elected,
            "elected_via": row.get("elected_via") if elected else None,
            "seed_no": row.get("seed_no") if elected else None,
            "substitute": bool(row.get("substitute", rank in SUBSTITUTE_RANKS)),
        }
        candidates.append(item)
        ranking.append(
            {
                "rank": rank,
                "player_id": pid,
                "nickname": item["nickname"],
                "votes": item["votes"],
                "grudge": int(row.get("grudge") or 0),
                "bond": int(row.get("bond") or 0),
                "lot": row.get("lot"),
                "elected_via": item["elected_via"],
                "elected": elected,
                "seed_no": item["seed_no"],
                "substitute": item["substitute"],
            }
        )
    ranking.sort(key=lambda r: r["rank"])
    candidates.sort(key=lambda c: c["rank"])
    tied = boundary is not None
    tied_ids: list[int] = []
    if isinstance(boundary, dict):
        raw_tied = boundary.get("tied_player_ids") or []
        if isinstance(raw_tied, list):
            for item in raw_tied:
                try:
                    if not isinstance(item, bool):
                        tied_ids.append(int(item))
                except (TypeError, ValueError):
                    continue
    return candidates, ranking, boundary, tied, tied_ids


def get_vote(
    conn: Connection,
    viewer_player_id: int | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Build the public ``GET /api/vote`` payload."""
    now = _now_ms(now_ms)
    lock_if_due(conn, now, trigger="auto")
    season = _load_season(conn)
    status = season["status"] if season is not None else None
    sid = int(season["id"]) if season is not None else None

    viewer_id = (
        _coerce_player_id(viewer_player_id) if viewer_player_id is not None else None
    )
    viewer_row = _fetch_player_row(conn, viewer_id) if viewer_id is not None else None
    round_row = _load_round(conn, sid) if sid is not None else None
    voter_ids = (
        _vote_voter_ids(conn, season)
        if season is not None and sid is not None
        else None
    )
    viewer_in_snapshot = viewer_id is not None and (
        voter_ids is None or viewer_id in voter_ids
    )
    viewer_eligible = _is_eligible_player_row(viewer_row) and viewer_in_snapshot

    round_status = round_row["status"] if round_row is not None else None
    round_open = bool(
        round_row is not None
        and round_status == "open"
        and status == "captain_vote"
    )
    round_closed = bool(round_row is not None and round_status == "closed")

    my_votes: list[int] = []
    if viewer_eligible and sid is not None and round_row is not None:
        rows = conn.execute(
            text(
                "SELECT candidate_id FROM captain_votes "
                " WHERE season_id = :sid AND round_no = 1 AND voter_id = :pid "
                " ORDER BY candidate_id"
            ),
            {"sid": sid, "pid": viewer_id},
        ).scalars().all()
        my_votes = [int(x) for x in rows]

    can_vote = bool(
        viewer_eligible
        and sid is not None
        and status == "captain_vote"
        and round_open
    )

    base: dict[str, Any] = {
        "status": status,
        "round_no": int(round_row["round_no"]) if round_row is not None else None,
        "round_status": round_status,
        "opened_at": round_row["opened_at"] if round_row is not None else None,
        "closed_at": round_row["closed_at"] if round_row is not None else None,
        "slots": CAPTAIN_SLOTS,
        "candidate_count": 0,
        "can_vote": can_vote,
        "my_votes": my_votes,
        "tied": False,
        "tied_candidate_ids": [],
        "candidates": [],
        "ranking": [],
        "boundary": None,
    }

    if season is None or not is_published(season):
        return base

    if round_closed and sid is not None and round_row is not None:
        candidates, ranking, boundary, tied, tied_ids = _closed_view(
            conn, sid, round_row
        )
        valid_candidate_ids = {int(c["player_id"]) for c in candidates}
        base.update(
            {
                "candidate_count": len(candidates),
                "tied": tied,
                "tied_candidate_ids": tied_ids,
                "candidates": candidates,
                "ranking": ranking,
                "boundary": boundary,
                "my_votes": [
                    cid for cid in my_votes if cid in valid_candidate_ids
                ],
            }
        )
        return base

    if sid is None:
        return base

    effective = _effective_candidates(conn, sid, round_row, season=season)
    cand_ids = {int(c["id"]) for c in effective}
    votes = (
        _vote_counts(conn, sid, 1, cand_ids, voter_ids=voter_ids)
        if round_row is not None
        else {cid: 0 for cid in cand_ids}
    )
    my_votes = [cid for cid in my_votes if cid in cand_ids]
    ordered_ids = sorted(cand_ids, key=lambda cid: (-votes[cid], cid))
    ranks = _competition_ranks(ordered_ids, votes)
    by_id = {int(c["id"]): c for c in effective}
    candidates_out: list[dict[str, Any]] = []
    for cid in ordered_ids:
        item = _public_player_row(by_id[cid])
        item.update(
            {
                "votes": votes[cid],
                "rank": ranks[cid],
                "elected": False,
                "elected_via": None,
                "seed_no": None,
                "substitute": False,
            }
        )
        candidates_out.append(item)

    tied = False
    tied_ids: list[int] = []
    if round_open:
        tied, tied_ids = _boundary_tie_info(ordered_ids, votes)

    base.update(
        {
            "candidate_count": len(candidates_out),
            "tied": tied,
            "tied_candidate_ids": tied_ids,
            "candidates": candidates_out,
        }
    )
    return base


# ---------------------------------------------------------------------------
# Vote submit (PUT /api/vote)
# ---------------------------------------------------------------------------


def submit_vote(
    conn: Connection,
    player_id: int,
    candidate_ids: Any,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Whole-ballot overwrite: 0–4 distinct valid candidates (FR-3.3 / FR-3.9)."""
    now = _now_ms(now_ms)
    season = _refresh_season(conn, now, for_update=True)
    sid = int(season["id"])
    if season["status"] != "captain_vote":
        raise _error(409, "当前不在投票期，无法投票", "state_conflict")
    round_row = _load_round(conn, sid, for_update=True)
    if round_row is None:
        raise _error(409, "投票尚未开启", "state_conflict")
    if round_row["status"] != "open":
        raise _error(409, "投票已关闭，无法提交选票", "state_conflict")

    pid = _coerce_player_id(player_id)
    voter = _fetch_player_row(conn, pid) if pid is not None else None
    if pid is None or not _is_eligible_player_row(voter):
        raise _error(401, "仅报名的选手可投票", "unauthorized")
    voter_ids = _vote_voter_ids(conn, season)
    if pid not in voter_ids:
        raise _error(
            403, "你不在首轮投票名单内，不能参与本次投票", "forbidden"
        )

    if not isinstance(candidate_ids, (list, tuple)):
        raise _error(400, "candidate_ids 必须是数组", "validation_error")
    ids: list[int] = []
    for item in candidate_ids:
        if isinstance(item, bool) or not isinstance(item, int):
            raise _error(400, "候选人 ID 格式不正确", "validation_error")
        ids.append(int(item))
    if len(ids) > MAX_VOTES_PER_VOTER:
        raise _error(400, f"每人最多投 {MAX_VOTES_PER_VOTER} 位候选人", "validation_error")
    if len(set(ids)) != len(ids):
        raise _error(400, "不能重复投同一位候选人", "validation_error")

    effective = _effective_candidates(conn, sid, round_row, season=season)
    valid_ids = {int(c["id"]) for c in effective}
    if any(cid not in valid_ids for cid in ids):
        raise _error(400, "候选人不属于有效候选人名单", "validation_error")

    new_ids = sorted(ids)
    old_rows = conn.execute(
        text(
            "SELECT candidate_id FROM captain_votes "
            " WHERE season_id = :sid AND round_no = 1 AND voter_id = :pid "
            " ORDER BY candidate_id"
        ),
        {"sid": sid, "pid": pid},
    ).scalars().all()
    old_ids = [int(x) for x in old_rows]
    changed = old_ids != new_ids
    if changed:
        now_iso = _iso_from_ms(now)
        conn.execute(
            text(
                "INSERT INTO captain_vote_events "
                "  (season_id, round_no, voter_id, action, candidate_ids, created_at) "
                "VALUES (:sid, 1, :pid, :action, :candidate_ids, :created_at)"
            ),
            {
                "sid": sid,
                "pid": pid,
                "action": "set" if new_ids else "clear",
                "candidate_ids": json.dumps(new_ids, ensure_ascii=False),
                "created_at": now_iso,
            },
        )
        conn.execute(
            text(
                "DELETE FROM captain_votes "
                " WHERE season_id = :sid AND round_no = 1 AND voter_id = :pid"
            ),
            {"sid": sid, "pid": pid},
        )
        for cid in new_ids:
            conn.execute(
                text(
                    "INSERT INTO captain_votes "
                    "  (season_id, round_no, voter_id, candidate_id, created_at) "
                    "VALUES (:sid, 1, :pid, :cid, :created_at)"
                ),
                {"sid": sid, "pid": pid, "cid": cid, "created_at": now_iso},
            )

    return {
        "ok": True,
        "votes": new_ids,
        "round_no": 1,
        "changed": changed,
    }
