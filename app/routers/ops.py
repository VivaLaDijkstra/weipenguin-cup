"""Ops routes (运营台后端, ``/api/ops/*``, requires ``ops_session``).

Routes are declared without the ``/api`` prefix; :mod:`app.main` registers
this router under ``/api``:

Auth / session
- ``POST /api/ops/login``       — ``{password}``; constant-time comparison with
  ``OPS_PASSWORD`` (must be >= 16 chars, else 503); DB rate limit
  (5 failures / 15 min per IP -> 429) applied **after** the password check so a
  correct password always succeeds and clears that IP's failures.
- ``POST /api/ops/logout``      — delete current ops session + clear cookie.
- ``POST /api/ops/logout-all``  — delete all ops sessions (audited).

Season controls
- ``GET  /api/ops/state``
- ``POST /api/ops/season/init``
- ``POST /api/ops/season/league-url``
- ``POST /api/ops/season/close-registration``
- ``POST /api/ops/season/reopen-registration``
- ``POST /api/ops/season/lock-score``
- ``POST /api/ops/season/extend-score-lock``
- ``POST /api/ops/season/score-correct``
- ``POST /api/ops/season/vote/open`` / ``vote/close``
- ``POST /api/ops/season/candidates/{player_id}/exclude``
- ``POST /api/ops/season/captains/{player_id}/withdraw`` / ``decline``
- ``POST /api/ops/periods/open``
- ``POST /api/ops/season/end``

Review resolution
- ``GET  /api/ops/score-disputes`` / ``POST .../{id}/resolve`` / ``GET .../{id}/image``
- ``GET  /api/ops/player-reports`` / ``POST .../{id}/resolve`` / ``GET .../{id}/image``

Players / misc
- ``POST /api/ops/players/{player_id}/delete``
- ``POST /api/ops/players/{player_id}/reset-password``
- ``POST /api/ops/seed-titles``
- ``GET  /api/ops/audit``

All state-changing calls run inside :func:`app.db.write_tx` / ``write_connect``
and write an audit row through :mod:`app.services.audit`.  Image bytes are
never returned in JSON lists; the dedicated ops-only image endpoints stream
them with ops authentication.
"""
from __future__ import annotations

import hmac
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import clock, config, db, session
from app.services import audit, players, queries
from app.services import bracket as bracket_service
from app.services import ops as ops_service
from app.services import period as period_service
from app.services import roster_changes as roster_changes_service
from app.services import season as season_service
from app.services import settlement as settlement_service

router = APIRouter(tags=["ops"])

#: Failed-login allowance: 5 failures per IP within 15 minutes -> 429.
OPS_LOGIN_FAIL_LIMIT = 5
OPS_LOGIN_FAIL_WINDOW_MS = 15 * 60 * 1000
OPS_LOGIN_ATTEMPT_RETENTION_MS = 24 * 60 * 60 * 1000
#: Ops cookie path (isolated from player_session).
OPS_COOKIE_PATH = "/api/ops"

DISPUTE_LIST_STATUSES = frozenset(
    {"pending_confirm", "pending_manual", "appealed", "all"}
)
REPORT_LIST_STATUSES = frozenset(
    {"pending_manual", "resolved_upheld", "resolved_dismissed", "all"}
)

SEASON_COLUMNS = (
    "id, name, status, periods_total, registration_closed_at, "
    "score_lock_at, ended_at, ended_reason, league_url, created_at"
)

AUDIT_MAX_LIMIT = 500


def _error(status_code: int, detail: str, code: str, **extra: Any) -> HTTPException:
    payload: dict[str, Any] = {"detail": detail, "code": code}
    payload.update(extra)
    return HTTPException(status_code=status_code, detail=payload)


def _require_json_object(payload: Any) -> dict[str, Any]:
    if payload is None:
        raise _error(400, "请求体不能为空", "validation_error")
    if not isinstance(payload, dict):
        raise _error(400, "请求体必须是 JSON 对象", "validation_error")
    return payload


def _body_or_empty(payload: Any) -> dict[str, Any]:
    if payload is None:
        return {}
    if not isinstance(payload, dict):
        raise _error(400, "请求体必须是 JSON 对象", "validation_error")
    return payload


def _persist_lazy_lock(conn: Connection, now_ms: int) -> None:
    """Persist a due 24h lazy lock in its own write transaction (if due)."""
    if season_service.is_lazy_lock_due(conn, now_ms=now_ms):
        with db.write_tx(conn):
            season_service.lock_if_due(conn, now_ms=now_ms)


# ---------------------------------------------------------------------------
# Auth: login / logout / logout-all
# ---------------------------------------------------------------------------


@router.post("/ops/login")
def ops_login(
    request: Request, response: Response, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Ops password login (constant-time compare, DB-backed IP failure limit)."""
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    if not config.ops_password_configured():
        raise _error(
            503,
            "运营口令未配置或长度不足（至少 16 位），请检查 OPS_PASSWORD",
            "ops_not_configured",
        )
    raw_password = data.get("password")
    if not isinstance(raw_password, str) or raw_password == "":
        raise _error(400, "请输入运营口令", "validation_error")
    expected = config.ops_password() or ""
    # Compare bytes so non-ASCII input can never raise TypeError.
    password_ok = hmac.compare_digest(
        raw_password.encode("utf-8"), expected.encode("utf-8")
    )

    now_ms = clock.now_ms()
    now_db = ops_service.iso_from_ms(now_ms)
    ip_hash = players.hash_ip(players.client_ip(request))
    cutoff = ops_service.iso_from_ms(now_ms - OPS_LOGIN_ATTEMPT_RETENTION_MS)
    since = ops_service.iso_from_ms(now_ms - OPS_LOGIN_FAIL_WINDOW_MS)

    outcome = "ok"
    token: str | None = None
    with db.write_connect() as conn:
        # Opportunistic cleanup of old failure rows (docs: prune rows > 1 day).
        conn.execute(
            text("DELETE FROM ops_login_attempts WHERE failed_at < :cutoff"),
            {"cutoff": cutoff},
        )
        if password_ok:
            # Correct password always succeeds and clears this IP's failures.
            conn.execute(
                text("DELETE FROM ops_login_attempts WHERE ip_hash = :ip_hash"),
                {"ip_hash": ip_hash},
            )
            conn.execute(
                text("DELETE FROM ops_sessions WHERE expires_at <= :now_sec"),
                {"now_sec": now_ms // 1000},
            )
            token = session.issue_ops_session(conn, now_ms=now_ms)
            audit.write_audit(
                conn,
                "ops",
                None,
                "ops.login",
                "ops_session",
                None,
                payload={"ip_hash": ip_hash},
                created_at=now_db,
            )
        else:
            failures = int(
                conn.execute(
                    text(
                        "SELECT COUNT(*) FROM ops_login_attempts "
                        " WHERE ip_hash = :ip_hash AND failed_at > :since"
                    ),
                    {"ip_hash": ip_hash, "since": since},
                ).scalar_one()
                or 0
            )
            if failures >= OPS_LOGIN_FAIL_LIMIT:
                outcome = "limited"
                audit.write_audit(
                    conn,
                    "ops",
                    None,
                    "ops.login_failed",
                    "ops_session",
                    None,
                    payload={
                        "ip_hash": ip_hash,
                        "failures": failures,
                        "rate_limited": True,
                    },
                    created_at=now_db,
                )
            else:
                outcome = "bad"
                conn.execute(
                    text(
                        "INSERT INTO ops_login_attempts (ip_hash, failed_at) "
                        "VALUES (:ip_hash, :failed_at)"
                    ),
                    {"ip_hash": ip_hash, "failed_at": now_db},
                )
                audit.write_audit(
                    conn,
                    "ops",
                    None,
                    "ops.login_failed",
                    "ops_session",
                    None,
                    payload={
                        "ip_hash": ip_hash,
                        "failures": failures + 1,
                        "rate_limited": False,
                    },
                    created_at=now_db,
                )

    if outcome == "limited":
        raise _error(429, "登录失败次数过多，请 15 分钟后再试", "rate_limited")
    if outcome == "bad":
        raise _error(401, "运营口令错误", "unauthorized")

    assert token is not None
    session.set_session_cookie(
        response,
        session.OPS_SESSION_COOKIE,
        token,
        session.OPS_SESSION_TTL_SECONDS,
        path=OPS_COOKIE_PATH,
    )
    return {"ok": True, "expires_in": session.OPS_SESSION_TTL_SECONDS}


@router.post("/ops/logout")
def ops_logout(request: Request, response: Response) -> dict[str, bool]:
    """Delete the current ops session row and clear the cookie."""
    players.enforce_same_origin(request)
    token = request.cookies.get(session.OPS_SESSION_COOKIE)
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        assert token
        conn.execute(
            text("DELETE FROM ops_sessions WHERE token_hash = :token_hash"),
            {"token_hash": session.digest(token)},
        )
        audit.write_audit(
            conn,
            "ops",
            None,
            "ops.logout",
            "ops_session",
            None,
            payload={},
            created_at=clock.db_now(),
        )
    session.clear_session_cookie(
        response, session.OPS_SESSION_COOKIE, path=OPS_COOKIE_PATH
    )
    return {"ok": True}


@router.post("/ops/logout-all")
def ops_logout_all(request: Request, response: Response) -> dict[str, Any]:
    """Delete every ops session (use after rotating OPS_PASSWORD); audited."""
    players.enforce_same_origin(request)
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        result = conn.execute(text("DELETE FROM ops_sessions"))
        cleared = int(getattr(result, "rowcount", 0) or 0)
        audit.write_audit(
            conn,
            "ops",
            None,
            "ops.logout_all",
            "ops_session",
            None,
            payload={"cleared_count": cleared},
            created_at=clock.db_now(),
        )
    session.clear_session_cookie(
        response, session.OPS_SESSION_COOKIE, path=OPS_COOKIE_PATH
    )
    return {"ok": True, "cleared_count": cleared}


# ---------------------------------------------------------------------------
# Ops state
# ---------------------------------------------------------------------------


def _status_counts(conn: Connection, table: str, season_id: int) -> dict[str, int]:
    assert table in ("score_disputes", "player_reports")
    rows = conn.execute(
        text(
            f"SELECT status, COUNT(*) AS cnt FROM {table} "
            " WHERE season_id = :season_id GROUP BY status"
        ),
        {"season_id": season_id},
    ).mappings().all()
    return {str(r["status"]): int(r["cnt"]) for r in rows}


_PERIOD_STATUS_LABELS = {
    "idle": "未发车",
    "boarding": "已发车",
    "drafting": "选人中",
    "drafted": "选人完成",
    "settled": "已结算",
}


def _period_ops_roster(conn: Connection, period_id: int) -> dict[str, Any]:
    """Replayed teams + roster_changes for the ops console (FR-7.5/7.6)."""
    change_rows = [
        dict(row)
        for row in conn.execute(
            text(
                "SELECT id, period_id, team_id, kind, seq, out_player_id, "
                "       in_player_id, note, decided_by, created_at "
                "  FROM roster_changes WHERE period_id = :pid "
                " ORDER BY seq, id"
            ),
            {"pid": int(period_id)},
        ).mappings().all()
    ]
    team_rows = [
        dict(row)
        for row in conn.execute(
            text(
                "SELECT pt.id, pt.seed_no, pt.captain_id, pt.team_sp, "
                "       p.nickname AS captain_nickname "
                "  FROM period_teams pt "
                "  LEFT JOIN players p ON p.id = pt.captain_id "
                " WHERE pt.period_id = :pid ORDER BY pt.seed_no, pt.id"
            ),
            {"pid": int(period_id)},
        ).mappings().all()
    ]
    all_ids: set[int] = set()
    for row in change_rows:
        for key in ("out_player_id", "in_player_id"):
            if row.get(key) is not None:
                all_ids.add(int(row[key]))
    pick_rows = [
        dict(row)
        for row in conn.execute(
            text(
                "SELECT team_id, player_id FROM draft_picks "
                " WHERE period_id = :pid ORDER BY team_id, pick_no"
            ),
            {"pid": int(period_id)},
        ).mappings().all()
    ]
    picks_by_team: dict[int, list[int]] = {}
    for row in pick_rows:
        picks_by_team.setdefault(int(row["team_id"]), []).append(int(row["player_id"]))
        all_ids.add(int(row["player_id"]))
    for row in team_rows:
        all_ids.add(int(row["captain_id"]))
    name_map: dict[int, str] = {}
    if all_ids:
        placeholders = ", ".join(f":p{i}" for i in range(len(all_ids)))
        params = {f"p{i}": pid for i, pid in enumerate(sorted(all_ids))}
        for row in conn.execute(
            text(f"SELECT id, nickname FROM players WHERE id IN ({placeholders})"),
            params,
        ).mappings().all():
            name_map[int(row["id"])] = row.get("nickname") or f"玩家 #{row['id']}"

    teams_out: list[dict[str, Any]] = []
    for team in team_rows:
        team_id = int(team["id"])
        captain_id = int(team["captain_id"])
        base_order = [captain_id] + [
            pid for pid in picks_by_team.get(team_id, []) if pid != captain_id
        ]
        base_set = set(base_order)
        team_changes = [c for c in change_rows if int(c["team_id"]) == team_id]
        current_set = roster_changes_service.replay_members(
            base_set, team_changes, played_at=None
        )
        sub_in_order = [
            int(c["in_player_id"])
            for c in team_changes
            if c.get("kind") == "substitute" and c.get("in_player_id") is not None
        ]
        current_order = [pid for pid in base_order if pid in current_set]
        for pid in sub_in_order:
            if pid in current_set and pid not in current_order:
                current_order.append(pid)
        out_ids = {
            int(c["out_player_id"])
            for c in team_changes
            if c.get("kind") in ("less_one", "substitute")
            and c.get("out_player_id") is not None
        }
        sub_in_ids = {
            int(c["in_player_id"])
            for c in team_changes
            if c.get("kind") == "substitute" and c.get("in_player_id") is not None
        }
        ever_set = base_set | sub_in_ids
        ever_order = list(base_order)
        for pid in sub_in_order:
            if pid in ever_set and pid not in ever_order:
                ever_order.append(pid)
        for pid in sorted(ever_set):
            if pid not in ever_order:
                ever_order.append(pid)

        def _member(pid: int) -> dict[str, Any]:
            return {
                "player_id": int(pid),
                "nickname": name_map.get(int(pid), f"玩家 #{pid}"),
                "role": "captain" if int(pid) == captain_id else "pokemon",
                "is_captain": int(pid) == captain_id,
            }

        teams_out.append(
            {
                "team_id": team_id,
                "seed_no": int(team["seed_no"]),
                "team_sp": (
                    int(team["team_sp"])
                    if team.get("team_sp") is not None
                    else None
                ),
                "captain": _member(captain_id),
                "captain_id": captain_id,
                "captain_nickname": team.get("captain_nickname")
                or name_map.get(captain_id),
                "members": [_member(pid) for pid in current_order],
                "member_ids": [int(pid) for pid in current_order],
                "base_member_ids": [int(pid) for pid in base_order],
                "substitute_in_ids": sorted(sub_in_ids),
                "out_ids": sorted(out_ids),
                "ever_member_ids": [int(pid) for pid in ever_order],
                "ever_members": [
                    {
                        **_member(pid),
                        "base": int(pid) in base_set,
                        "current": int(pid) in current_set,
                        "out": int(pid) in out_ids,
                        "substituted_in": int(pid) in sub_in_ids,
                    }
                    for pid in ever_order
                ],
            }
        )
    # Attach resolved nicknames to roster_changes for readable ops lists.
    for change in change_rows:
        for key in ("out_player_id", "in_player_id"):
            pid = change.get(key)
            change[f"{'out' if key == 'out_player_id' else 'in'}_nickname"] = (
                name_map.get(int(pid)) if pid is not None else None
            )
    max_seq = max((int(c["seq"]) for c in change_rows), default=0)
    return {
        "teams": teams_out,
        "roster_changes": change_rows,
        "roster_changes_seq": max_seq,
    }


def _latest_period_summary(conn: Connection, season_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT id, season_id, period_no, status, depart_epoch, "
            "       clear_epoch, draft_epoch, boarding_seq, "
            "       departed_at, draft_started_at, drafted_at, "
            "       settled_at, created_at "
            "  FROM periods WHERE season_id = :season_id "
            " ORDER BY period_no DESC, id DESC LIMIT 1"
        ),
        {"season_id": season_id},
    ).mappings().first()
    if row is None:
        return None
    summary = dict(row)
    period_id = int(summary["id"])
    summary["boarding_count"] = int(
        conn.execute(
            text(
                "SELECT COUNT(*) FROM boardings "
                " WHERE period_id = :period_id AND status = 'on'"
            ),
            {"period_id": period_id},
        ).scalar_one()
    )
    summary["roster_count"] = int(
        conn.execute(
            text("SELECT COUNT(*) FROM period_roster WHERE period_id = :period_id"),
            {"period_id": period_id},
        ).scalar_one()
    )
    summary["captains_present"] = int(
        conn.execute(
            text(
                "SELECT COUNT(*) FROM period_captain_presence "
                " WHERE period_id = :period_id AND present = 1"
            ),
            {"period_id": period_id},
        ).scalar_one()
    )
    summary["captains"] = queries.acting_captains(conn, period_id)
    # Current-period launch identity (formal/substitute) + seated ids for
    # substitute filtering; season-level ``state.captains`` stays intact.
    summary["captain_identity"] = period_service.captain_identity(
        conn, int(summary["season_id"]), summary
    )
    summary.update(_period_ops_roster(conn, period_id))
    return summary


def _append_relock_todo(
    items: list[dict[str, Any]], relock: dict[str, Any] | None
) -> list[dict[str, Any]]:
    if not isinstance(relock, dict) or not relock.get("allowed_stage"):
        return items
    if not relock.get("needed"):
        return items
    if relock.get("met"):
        label = "重新锁定首轮名单并重新公示 24 小时"
        blocked = False
    else:
        parts: list[str] = []
        if relock.get("need_players"):
            parts.append(f"还差 {relock['need_players']} 名有效报名者")
        if relock.get("need_candidates"):
            parts.append(f"还差 {relock['need_candidates']} 位愿意当话事人的候选")
        label = "重新锁定首轮名单（当前人数不足：" + "；".join(parts) + "）"
        blocked = True
    items.append(
        {
            "key": "relock_initial_roster",
            "label": label,
            "blocked": blocked,
            "need_players": relock.get("need_players", 0),
            "need_candidates": relock.get("need_candidates", 0),
        }
    )
    return items


def _build_ops_todos(
    *,
    status: str | None,
    need_players: int,
    need_candidates: int,
    pending_disputes: int,
    pending_reports: int,
    period: dict[str, Any] | None,
    relock: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    if status is None:
        return [{"key": "init_season", "label": "初始化赛季（S1）", "blocked": False}]
    if status == "signup":
        blocked = need_players > 0 or need_candidates > 0
        parts: list[str] = []
        if need_players:
            parts.append(f"还差 {need_players} 名有效报名者")
        if need_candidates:
            parts.append(f"还差 {need_candidates} 位愿意当话事人的候选")
        return [
            {
                "key": "close_registration",
                "label": "锁定首轮名单并进入分数公示"
                if not blocked
                else "锁定首轮名单（门槛未满足：" + "；".join(parts) + "）",
                "blocked": blocked,
                "need_players": need_players,
                "need_candidates": need_candidates,
            }
        ]
    if status == "score_public":
        items: list[dict[str, Any]] = [
            {"key": "lock_score", "label": "提前锁定公示分数", "blocked": False},
            {
                "key": "review_disputes",
                "label": f"复核分数异议（待处理 {pending_disputes} 条）",
                "blocked": False,
                "pending": pending_disputes,
            },
            {
                "key": "review_reports",
                "label": f"裁决公示期举报（待处理 {pending_reports} 条）",
                "blocked": False,
                "pending": pending_reports,
            },
        ]
        return _append_relock_todo(items, relock)
    if status == "score_locked":
        blocked = need_players > 0 or need_candidates > 0
        parts: list[str] = []
        if need_players:
            parts.append(f"还差 {need_players} 名有效报名者")
        if need_candidates:
            parts.append(f"还差 {need_candidates} 位愿意当话事人的候选")
        items = [
            {
                "key": "open_vote",
                "label": (
                    "开启话事人投票"
                    if not blocked
                    else "开启话事人投票（首轮门槛未满足：" + "；".join(parts) + "）"
                ),
                "blocked": blocked,
                "need_players": need_players,
                "need_candidates": need_candidates,
            }
        ]
        return _append_relock_todo(items, relock)
    if status == "captain_vote":
        return [{"key": "close_vote", "label": "关闭投票并统计", "blocked": False}]
    if status in ("captains_set", "ongoing"):
        todo: dict[str, Any] = {
            "key": "open_next_period",
            "label": (
            "开启下一期"
            if period is None
            else f"当前第 {period['period_no']} 期：{_PERIOD_STATUS_LABELS.get(period['status'], period['status'])}"
        ),
            "blocked": False,
        }
        return [todo]
    if status in ("finished", "ended_early"):
        return [
            {
                "key": "anonymize_players",
                "label": "活动结束：30 天内匿名化报名数据",
                "blocked": False,
            }
        ]
    return []


def _build_state(conn: Connection, now_ms: int) -> dict[str, Any]:
    season = players.latest_season(conn)
    season_id = int(season["id"]) if season is not None else None
    status = season.get("status") if season is not None else None

    total_registered = (
        queries.eligible_registered_players(conn, season_id) if season_id is not None else []
    )
    registered = (
        season_service.initial_vote_registered_players(conn, season)
        if season is not None
        else []
    )
    candidates = (
        season_service.initial_vote_candidate_players(conn, season)
        if season is not None
        else []
    )
    current_candidates = (
        queries.eligible_captain_candidates(conn, season_id)
        if season_id is not None
        else []
    )
    snapshot_ids = (
        season_service.initial_vote_snapshot_ids(conn, season)
        if season is not None
        else None
    )
    initial_registered_ids = {int(r["id"]) for r in registered}
    candidate_ids = {int(c["id"]) for c in candidates}
    initial_total_ids = {int(r["id"]) for r in total_registered}
    late_signup_count = (
        len(initial_total_ids - snapshot_ids[0]) if snapshot_ids is not None else 0
    )
    missing_initial_count = (
        max(0, len(snapshot_ids[0]) - len(initial_registered_ids))
        if snapshot_ids is not None
        else 0
    )
    excluded_count = 0
    if season_id is not None:
        excluded_count = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM season_exclusions WHERE season_id = :season_id"
                ),
                {"season_id": season_id},
            ).scalar_one()
        )
    needs_review = int(
        conn.execute(
            text(
                "SELECT COUNT(*) FROM players "
                " WHERE needs_review = 1 AND status IN ('registered', 'active') "
                "   AND anonymized_at IS NULL"
            )
        ).scalar_one()
    )
    title_defs_count = int(
        conn.execute(text("SELECT COUNT(*) FROM title_defs")).scalar_one()
    )

    dispute_counts = (
        _status_counts(conn, "score_disputes", season_id)
        if season_id is not None
        else {}
    )
    report_counts = (
        _status_counts(conn, "player_reports", season_id)
        if season_id is not None
        else {}
    )
    pending_disputes = sum(
        dispute_counts.get(s, 0)
        for s in ("pending_confirm", "pending_manual", "appealed")
    )
    pending_reports = report_counts.get("pending_manual", 0)

    period = _latest_period_summary(conn, season_id) if season_id is not None else None
    need_players = max(0, ops_service.MIN_REGISTERED_PLAYERS - len(registered))
    need_candidates = max(0, ops_service.MIN_CANDIDATES - len(candidates))
    relock_need_players = max(
        0, ops_service.MIN_REGISTERED_PLAYERS - len(total_registered)
    )
    relock_need_candidates = max(
        0, ops_service.MIN_CANDIDATES - len(current_candidates)
    )
    round_exists = False
    if season_id is not None:
        round_exists = (
            conn.execute(
                text(
                    "SELECT 1 FROM captain_vote_rounds "
                    " WHERE season_id = :sid LIMIT 1"
                ),
                {"sid": season_id},
            ).first()
            is not None
        )
    relock_allowed_stage = (
        status in ("score_public", "score_locked") and not round_exists
    )
    relock_met = (
        relock_allowed_stage
        and relock_need_players == 0
        and relock_need_candidates == 0
    )
    relock = {
        "allowed_stage": relock_allowed_stage,
        "needed": bool(need_players > 0 or need_candidates > 0),
        "met": relock_met,
        "registered_count": len(total_registered),
        "candidate_count": len(current_candidates),
        "min_registered_players": ops_service.MIN_REGISTERED_PLAYERS,
        "min_candidates": ops_service.MIN_CANDIDATES,
        "need_players": relock_need_players,
        "need_candidates": relock_need_candidates,
    }

    excluded_ids: set[int] = set()
    declined_ids: set[int] = set()
    captains_out: list[dict[str, Any]] = []
    declines_out: list[dict[str, Any]] = []
    player_rows: list[dict[str, Any]] = []
    if season_id is not None:
        excluded_ids = {
            int(pid)
            for pid in conn.execute(
                text("SELECT player_id FROM season_exclusions WHERE season_id = :sid"),
                {"sid": season_id},
            ).scalars().all()
        }
        decline_rows = conn.execute(
            text(
                "SELECT cd.player_id, cd.reason, cd.created_at, p.nickname "
                "  FROM captain_declines cd "
                "  LEFT JOIN players p ON p.id = cd.player_id "
                " WHERE cd.season_id = :sid ORDER BY cd.id"
            ),
            {"sid": season_id},
        ).mappings().all()
        declined_ids = {int(r["player_id"]) for r in decline_rows}
        declines_out = [
            {
                "player_id": int(r["player_id"]),
                "nickname": r.get("nickname"),
                "reason": r.get("reason"),
                "created_at": r.get("created_at"),
            }
            for r in decline_rows
        ]
        captain_rows = conn.execute(
            text(
                "SELECT sc.player_id, sc.seed_no, sc.elected_via, sc.status, "
                "       sc.elected_at, sc.withdrawn_at, p.nickname "
                "  FROM season_captains sc "
                "  LEFT JOIN players p ON p.id = sc.player_id "
                " WHERE sc.season_id = :sid "
                " ORDER BY CASE sc.status WHEN 'active' THEN 0 ELSE 1 END, "
                "          sc.seed_no, sc.id"
            ),
            {"sid": season_id},
        ).mappings().all()
        captains_out = [
            {
                "player_id": int(r["player_id"]),
                "nickname": r.get("nickname"),
                "seed_no": int(r["seed_no"]),
                "elected_via": r["elected_via"],
                "status": r["status"],
                "elected_at": r.get("elected_at"),
                "withdrawn_at": r.get("withdrawn_at"),
            }
            for r in captain_rows
        ]
    player_rows = [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT id, nickname, mmr, positions, intro, steam_friend_code, "
                "       willing_captain, status, needs_review, created_at "
                "  FROM players "
                " WHERE status IN ('registered', 'active') AND anonymized_at IS NULL "
                " ORDER BY id"
            )
        ).mappings().all()
    ]
    players_out = [
        {
            "player_id": int(r["id"]),
            "nickname": r.get("nickname"),
            "mmr": int(r["mmr"]) if r.get("mmr") is not None else None,
            "positions": players.parse_positions_csv(r.get("positions")),
            "intro": r.get("intro") or "",
            "steam_friend_code": r.get("steam_friend_code"),
            "willing_captain": bool(r.get("willing_captain")),
            "status": r.get("status"),
            "needs_review": bool(r.get("needs_review")),
            "created_at": r.get("created_at"),
            "excluded": int(r["id"]) in excluded_ids,
            "declined": int(r["id"]) in declined_ids,
            "candidate": int(r["id"]) in candidate_ids,
            "in_initial_roster": (
                snapshot_ids is None or int(r["id"]) in snapshot_ids[0]
            ),
        }
        for r in player_rows
    ]

    return {
        "now_ms": now_ms,
        "status": status,
        "season": season,
        "league_url": season.get("league_url") if season is not None else None,
        "signup_count": len(total_registered),
        "season_signup_count": len(total_registered),
        "initial_registered_count": len(registered),
        "late_signup_count": late_signup_count,
        "missing_initial_count": missing_initial_count,
        "registered_count": len(registered),
        "candidate_count": len(candidates),
        "initial_candidate_count": len(candidates),
        "current_candidate_count": len(current_candidates),
        "excluded_candidate_count": excluded_count,
        "thresholds": {
            "min_registered_players": ops_service.MIN_REGISTERED_PLAYERS,
            "min_candidates": ops_service.MIN_CANDIDATES,
            "need_players": need_players,
            "need_candidates": need_candidates,
            "met": need_players == 0 and need_candidates == 0,
        },
        "relock": relock,
        "counts": {
            "registered_players": len(total_registered),
            "initial_registered_players": len(registered),
            "candidate_players": len(candidates),
            "current_candidate_players": len(current_candidates),
            "excluded_candidates": excluded_count,
            "needs_review": needs_review,
            "title_defs": title_defs_count,
        },
        "dispute_counts": dispute_counts,
        "report_counts": report_counts,
        "pending_disputes": pending_disputes,
        "pending_reports": pending_reports,
        "current_period": period,
        "players": players_out,
        "captains": captains_out,
        "captain_declines": declines_out,
        "todos": _build_ops_todos(
            status=status,
            need_players=need_players,
            need_candidates=need_candidates,
            pending_disputes=pending_disputes,
            pending_reports=pending_reports,
            period=period,
            relock=relock,
        ),
        "recent_audit": audit.list_audit(conn, limit=10),
    }


@router.get("/ops/state")
def ops_state(request: Request) -> dict[str, Any]:
    """Season state, current period, thresholds, todos, counts and audit tail."""
    now_ms = clock.now_ms()
    with db.connect() as conn:
        session.require_ops(conn, request)
        _persist_lazy_lock(conn, now_ms)
        return _build_state(conn, now_ms)


# ---------------------------------------------------------------------------
# Season controls
# ---------------------------------------------------------------------------


@router.post("/ops/season/init")
def ops_init_season(
    request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Create the S1 season row (status=signup); 409 if one already exists."""
    players.enforce_same_origin(request)
    data = _body_or_empty(payload)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return ops_service.init_season(
            conn,
            name=data.get("name"),
            periods_total=data.get("periods_total"),
            league_url=data.get("league_url"),
            now_ms=now_ms,
        )


@router.post("/ops/season/league-url")
def ops_set_league_url(
    request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Update the Steam league URL (http/https, <= 500; any stage)."""
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return ops_service.update_league_url(
            conn, data.get("league_url"), now_ms=now_ms
        )


@router.post("/ops/season/close-registration")
def ops_close_registration(request: Request) -> dict[str, Any]:
    """``signup → score_public`` with FR-1.8 thresholds + relation resolution."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return season_service.close_registration(conn, now_ms=now_ms)


@router.post("/ops/season/lock-initial-roster")
def ops_lock_initial_roster(
    request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Lock the initial roster, or re-lock before voting opens.

    Re-locking from ``score_public`` / ``score_locked`` uses the current valid
    registrants/candidates, resets the public window to 24 hours and preserves
    registrations/raw relations/history/audit; explicit ``confirm:false`` is
    rejected.  Voting/later stages cannot re-lock.
    """
    players.enforce_same_origin(request)
    data = _body_or_empty(payload)
    if "confirm" in data and data["confirm"] is not True:
        raise _error(400, "重新锁定首轮名单需要明确确认（confirm=true）", "validation_error")
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return season_service.lock_initial_roster(conn, now_ms=now_ms)


@router.post("/ops/season/reopen-registration")
def ops_reopen_registration(request: Request) -> dict[str, Any]:
    """Reopen registration before voting opens (``score_public/score_locked → signup``)."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.connect() as conn:
        session.require_ops(conn, request)
        _persist_lazy_lock(conn, now_ms)
        with db.write_tx(conn):
            return season_service.reopen_registration(conn, now_ms=now_ms)


@router.post("/ops/season/lock-score")
def ops_lock_score(request: Request) -> dict[str, Any]:
    """Manually lock the public score window (``score_public → score_locked``)."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return season_service.lock_score(conn, now_ms=now_ms)


@router.post("/ops/season/extend-score-lock")
def ops_extend_score_lock(
    request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Extend ``score_lock_at`` by ``minutes`` (only during ``score_public``)."""
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    now_ms = clock.now_ms()
    with db.connect() as conn:
        session.require_ops(conn, request)
        _persist_lazy_lock(conn, now_ms)
        with db.write_tx(conn):
            return ops_service.extend_score_lock(
                conn, data.get("minutes"), reason=data.get("reason"), now_ms=now_ms
            )


@router.post("/ops/season/score-correct")
def ops_score_correct(
    request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Correct a registrant's MMR during ``score_public`` (before lock)."""
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    now_ms = clock.now_ms()
    with db.connect() as conn:
        session.require_ops(conn, request)
        _persist_lazy_lock(conn, now_ms)
        with db.write_tx(conn):
            return season_service.score_correct(
                conn,
                data.get("player_id"),
                data.get("mmr"),
                reason=data.get("reason") or "",
                evidence=data.get("evidence"),
                now_ms=now_ms,
            )


@router.post("/ops/season/vote/open")
def ops_open_vote(request: Request) -> dict[str, Any]:
    """Open captain voting (lazy lock applied first; requires ``score_locked``)."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.connect() as conn:
        session.require_ops(conn, request)
        _persist_lazy_lock(conn, now_ms)
        with db.write_tx(conn):
            return season_service.open_vote(conn, now_ms=now_ms)


@router.post("/ops/season/vote/close")
def ops_close_vote(request: Request) -> dict[str, Any]:
    """Close voting, resolve boundary ties, write captains + full ranking."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return season_service.close_vote(conn, now_ms=now_ms)


@router.post("/ops/season/candidates/{player_id}/exclude")
def ops_exclude_candidate(
    player_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Remove a captain candidate before voting opens (effective candidates >= 4)."""
    players.enforce_same_origin(request)
    data = _body_or_empty(payload)
    now_ms = clock.now_ms()
    with db.connect() as conn:
        session.require_ops(conn, request)
        _persist_lazy_lock(conn, now_ms)
        with db.write_tx(conn):
            return season_service.exclude_candidate(
                conn, player_id, reason=data.get("reason") or "", now_ms=now_ms
            )


@router.post("/ops/season/end")
def ops_end_season(
    request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """End the season early (idempotent)."""
    players.enforce_same_origin(request)
    data = _body_or_empty(payload)
    now_ms = clock.now_ms()
    with db.connect() as conn:
        session.require_ops(conn, request)
        _persist_lazy_lock(conn, now_ms)
        with db.write_tx(conn):
            return season_service.end_season(
                conn, data.get("reason") or "", now_ms=now_ms
            )


@router.post("/ops/season/captains/{player_id}/withdraw")
def ops_withdraw_captain(
    player_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Register a seated captain's withdrawal/forfeit (FR-3.10 backfill)."""
    players.enforce_same_origin(request)
    data = _body_or_empty(payload)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return ops_service.withdraw_captain(
            conn, player_id, reason=data.get("reason"), now_ms=now_ms
        )


@router.post("/ops/season/captains/{player_id}/decline")
def ops_decline_captain(
    player_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Register a called substitute refusing the seat (FR-3.10 backfill)."""
    players.enforce_same_origin(request)
    data = _body_or_empty(payload)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return ops_service.decline_captain(
            conn, player_id, reason=data.get("reason"), now_ms=now_ms
        )


@router.post("/ops/periods/open")
def ops_open_period(request: Request) -> dict[str, Any]:
    """Open the next period (``period_no + 1``, ``idle``)."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return ops_service.open_period(conn, now_ms=now_ms)


# ---------------------------------------------------------------------------
# Review lists & resolution
# ---------------------------------------------------------------------------


def _serialize_dispute(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "season_id": int(row["season_id"]),
        "target_player_id": int(row["target_player_id"]),
        "target_nickname": row.get("target_nickname"),
        "target_mmr": row.get("target_mmr"),
        "submitted_by": int(row["submitted_by"]),
        "submitter_nickname": row.get("submitter_nickname"),
        "image_mime": row.get("image_mime"),
        "has_image": row.get("image_mime") is not None,
        "note": row.get("note"),
        "status": row["status"],
        "model": row.get("model"),
        "extracted": ops_service._decode_json(row.get("extracted")),
        "confidence": row.get("confidence"),
        "appeal_note": row.get("appeal_note"),
        "appeal_image_mime": row.get("appeal_image_mime"),
        "has_appeal_image": row.get("appeal_image_mime") is not None,
        "appealed_at": row.get("appealed_at"),
        "created_at": row.get("created_at"),
        "resolved_by": row.get("resolved_by"),
        "resolved_at": row.get("resolved_at"),
        "resolution_reason": row.get("resolution_reason"),
    }


@router.get("/ops/score-disputes")
def ops_list_score_disputes(request: Request, status: str = "all") -> dict[str, Any]:
    """List score disputes for the latest season (no image bytes / no URLs)."""
    if status not in DISPUTE_LIST_STATUSES:
        raise _error(
            400,
            "status 只能是 pending_confirm / pending_manual / appealed / all",
            "validation_error",
        )
    with db.connect() as conn:
        session.require_ops(conn, request)
        season = players.latest_season(conn)
        if season is None:
            return {"items": [], "counts": {}}
        season_id = int(season["id"])
        counts = _status_counts(conn, "score_disputes", season_id)
        clauses = ["d.season_id = :season_id"]
        params: dict[str, Any] = {"season_id": season_id}
        if status != "all":
            clauses.append("d.status = :status")
            params["status"] = status
        rows = conn.execute(
            text(
                "SELECT d.id, d.season_id, d.target_player_id, "
                "       tp.nickname AS target_nickname, tp.mmr AS target_mmr, "
                "       d.submitted_by, sp.nickname AS submitter_nickname, "
                "       d.image_mime, d.note, d.status, d.model, d.extracted, "
                "       d.confidence, d.appeal_note, d.appeal_image_mime, "
                "       d.appealed_at, d.created_at, d.resolved_by, "
                "       d.resolved_at, d.resolution_reason "
                "  FROM score_disputes d "
                "  LEFT JOIN players tp ON tp.id = d.target_player_id "
                "  LEFT JOIN players sp ON sp.id = d.submitted_by "
                f" WHERE {' AND '.join(clauses)} "
                " ORDER BY d.id DESC"
            ),
            params,
        ).mappings().all()
        items = [_serialize_dispute(dict(row)) for row in rows]
    return {"items": items, "counts": counts}


@router.post("/ops/score-disputes/{dispute_id}/resolve")
def ops_resolve_score_dispute(
    dispute_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Correct or reject a ``pending_confirm``/``pending_manual``/``appealed`` dispute."""
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    now_ms = clock.now_ms()
    with db.connect() as conn:
        session.require_ops(conn, request)
        _persist_lazy_lock(conn, now_ms)
        with db.write_tx(conn):
            return ops_service.resolve_dispute(
                conn,
                dispute_id,
                data.get("decision"),
                mmr=data.get("mmr"),
                reason=data.get("reason"),
                now_ms=now_ms,
            )


@router.get("/ops/score-disputes/{dispute_id}/image")
def ops_score_dispute_image(
    dispute_id: int, request: Request, kind: str = "original"
) -> Response:
    """Stream a dispute screenshot (original/appeal) to authenticated ops only."""
    if kind not in ("original", "appeal"):
        raise _error(400, "kind 只能是 original 或 appeal", "validation_error")
    with db.connect() as conn:
        session.require_ops(conn, request)
        if kind == "original":
            row = conn.execute(
                text(
                    "SELECT image_bytes AS data, image_mime AS mime "
                    "  FROM score_disputes WHERE id = :id"
                ),
                {"id": dispute_id},
            ).mappings().first()
        else:
            row = conn.execute(
                text(
                    "SELECT appeal_image_bytes AS data, appeal_image_mime AS mime "
                    "  FROM score_disputes WHERE id = :id"
                ),
                {"id": dispute_id},
            ).mappings().first()
    if row is None:
        raise _error(404, "异议不存在", "not_found")
    data = row.get("data")
    if data is None:
        raise _error(404, "图片不存在", "not_found")
    return Response(
        content=bytes(data),
        media_type=row.get("mime") or "application/octet-stream",
        headers={"Cache-Control": "private, no-store"},
    )


def _serialize_report(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "season_id": int(row["season_id"]),
        "target_player_id": int(row["target_player_id"]),
        "target_nickname": row.get("target_nickname"),
        "submitted_by": int(row["submitted_by"]),
        "submitter_nickname": row.get("submitter_nickname"),
        "kind": row.get("kind"),
        "note": row.get("note"),
        "image_mime": row.get("image_mime"),
        "has_image": row.get("image_mime") is not None,
        "status": row["status"],
        "statement_note": row.get("statement_note"),
        "statement_image_mime": row.get("statement_image_mime"),
        "has_statement_image": row.get("statement_image_mime") is not None,
        "stated_at": row.get("stated_at"),
        "resolution_action": row.get("resolution_action"),
        "resolution_reason": row.get("resolution_reason"),
        "created_at": row.get("created_at"),
        "resolved_by": row.get("resolved_by"),
        "resolved_at": row.get("resolved_at"),
    }


@router.get("/ops/player-reports")
def ops_list_player_reports(request: Request, status: str = "all") -> dict[str, Any]:
    """List public-phase player reports for the latest season."""
    if status not in REPORT_LIST_STATUSES:
        raise _error(
            400,
            "status 只能是 pending_manual / resolved_upheld / resolved_dismissed / all",
            "validation_error",
        )
    with db.connect() as conn:
        session.require_ops(conn, request)
        season = players.latest_season(conn)
        if season is None:
            return {"items": [], "counts": {}}
        season_id = int(season["id"])
        counts = _status_counts(conn, "player_reports", season_id)
        clauses = ["r.season_id = :season_id"]
        params: dict[str, Any] = {"season_id": season_id}
        if status != "all":
            clauses.append("r.status = :status")
            params["status"] = status
        rows = conn.execute(
            text(
                "SELECT r.id, r.season_id, r.target_player_id, "
                "       tp.nickname AS target_nickname, "
                "       r.submitted_by, sp.nickname AS submitter_nickname, "
                "       r.kind, r.note, r.image_mime, r.status, "
                "       r.statement_note, r.statement_image_mime, r.stated_at, "
                "       r.resolution_action, r.resolution_reason, r.created_at, "
                "       r.resolved_by, r.resolved_at "
                "  FROM player_reports r "
                "  LEFT JOIN players tp ON tp.id = r.target_player_id "
                "  LEFT JOIN players sp ON sp.id = r.submitted_by "
                f" WHERE {' AND '.join(clauses)} "
                " ORDER BY r.id DESC"
            ),
            params,
        ).mappings().all()
        items = [_serialize_report(dict(row)) for row in rows]
    return {"items": items, "counts": counts}


@router.post("/ops/player-reports/{report_id}/resolve")
def ops_resolve_player_report(
    report_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Uphold/dismiss a report and apply the disposition in the same transaction."""
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    now_ms = clock.now_ms()
    with db.connect() as conn:
        session.require_ops(conn, request)
        _persist_lazy_lock(conn, now_ms)
        with db.write_tx(conn):
            return ops_service.resolve_report(
                conn,
                report_id,
                data.get("decision"),
                action=data.get("action"),
                mmr=data.get("mmr"),
                reason=data.get("reason"),
                now_ms=now_ms,
            )


@router.get("/ops/player-reports/{report_id}/image")
def ops_player_report_image(
    report_id: int, request: Request, kind: str = "report"
) -> Response:
    """Stream a report screenshot or respondent statement image to ops only."""
    if kind not in ("report", "statement"):
        raise _error(400, "kind 只能是 report 或 statement", "validation_error")
    with db.connect() as conn:
        session.require_ops(conn, request)
        if kind == "report":
            row = conn.execute(
                text(
                    "SELECT image_bytes AS data, image_mime AS mime "
                    "  FROM player_reports WHERE id = :id"
                ),
                {"id": report_id},
            ).mappings().first()
        else:
            row = conn.execute(
                text(
                    "SELECT statement_image_bytes AS data, "
                    "       statement_image_mime AS mime "
                    "  FROM player_reports WHERE id = :id"
                ),
                {"id": report_id},
            ).mappings().first()
    if row is None:
        raise _error(404, "举报不存在", "not_found")
    data = row.get("data")
    if data is None:
        raise _error(404, "图片不存在", "not_found")
    return Response(
        content=bytes(data),
        media_type=row.get("mime") or "application/octet-stream",
        headers={"Cache-Control": "private, no-store"},
    )


# ---------------------------------------------------------------------------
# Players: delete / anonymize / reset password
# ---------------------------------------------------------------------------


@router.post("/ops/players/{player_id}/delete")
def ops_delete_player(
    player_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Hard-delete (signup only, falls back to anonymize) or anonymize a player."""
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    mode = data.get("mode")
    if mode not in ("delete", "anonymize"):
        raise _error(400, "mode 只能是 delete 或 anonymize", "validation_error")
    now_ms = clock.now_ms()
    with db.connect() as conn:
        session.require_ops(conn, request)
        _persist_lazy_lock(conn, now_ms)
        with db.write_tx(conn):
            return ops_service.delete_player(
                conn,
                player_id,
                mode=mode,
                reason=data.get("reason"),
                now_ms=now_ms,
            )


@router.post("/ops/players/{player_id}/reset-password")
def ops_reset_password(
    player_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Reset a player's password (6–32 chars), revoke their sessions, audit."""
    players.enforce_same_origin(request)
    data = _require_json_object(payload)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return ops_service.reset_player_password(
            conn, player_id, data.get("new_password"), now_ms=now_ms
        )


# ---------------------------------------------------------------------------
# P3: match results / roster changes / no-show
# ---------------------------------------------------------------------------


@router.post("/ops/matches/{match_id}/result")
def ops_match_result(
    match_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Record/modify a match result (semi → final backfill; audit; FR-7.2)."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        data = _require_json_object(payload)
        return bracket_service.record_match_result(
            conn, match_id, data, now_ms=now_ms
        )


@router.post("/ops/periods/{period_id}/roster-change")
def ops_roster_change(
    period_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Register a ``substitute`` / ``less_one`` roster change (FR-7.5)."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        data = _require_json_object(payload)
        return roster_changes_service.register_roster_change(
            conn,
            period_id,
            data.get("team_id"),
            data.get("kind"),
            data.get("out_player_id"),
            in_player_id=data.get("in_player_id"),
            note=data.get("note"),
            actor="ops",
            now_ms=now_ms,
        )


@router.post("/ops/periods/{period_id}/no-show")
def ops_no_show(
    period_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Mark a no-show (``kind='no_show'``; captain penalty when drafting)."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        data = _require_json_object(payload)
        return roster_changes_service.register_no_show(
            conn,
            period_id,
            data.get("team_id"),
            data.get("player_id"),
            note=data.get("note"),
            actor="ops",
            now_ms=now_ms,
        )


@router.post("/ops/periods/{period_id}/settle")
def ops_settle_period(
    period_id: int, request: Request, payload: Any = Body(default=None)
) -> dict[str, Any]:
    """Preview (no body / ``confirm:false``) or confirm period settlement.

    A single call with ``confirm:true`` computes all 22 titles, writes the
    idempotent ledger/encounters/settlement snapshot and sets the period to
    ``settled`` inside one write transaction.  Repeating on a settled period
    returns the stored snapshot (200).  Preconditions (three matches all
    ``done``/``forfeit``) failing -> 409 ``state_conflict``.
    """
    players.enforce_same_origin(request)
    data = _body_or_empty(payload)
    confirm = data.get("confirm", False)
    if not isinstance(confirm, bool):
        raise _error(400, "confirm 必须是布尔值", "validation_error")
    now_ms = clock.now_ms()
    if confirm:
        with db.write_connect() as conn:
            session.require_ops(conn, request)
            return settlement_service.settle_period(
                conn,
                period_id,
                confirm=True,
                actor="ops",
                now_ms=now_ms,
            )
    with db.connect() as conn:
        session.require_ops(conn, request)
        return settlement_service.settle_period(
            conn,
            period_id,
            confirm=False,
            actor="ops",
            now_ms=now_ms,
        )


# ---------------------------------------------------------------------------
# Seed titles
# ---------------------------------------------------------------------------


@router.post("/ops/seed-titles")
def ops_seed_titles(request: Request) -> dict[str, Any]:
    """Idempotently upsert the 22 title definitions (only before first period)."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.write_connect() as conn:
        session.require_ops(conn, request)
        return ops_service.seed_titles(conn, now_ms=now_ms)


# ---------------------------------------------------------------------------
# Audit log
# ---------------------------------------------------------------------------


@router.get("/ops/audit")
def ops_list_audit(request: Request, limit: int = 100) -> dict[str, Any]:
    """Return audit log rows newest-first (``?limit=``)."""
    if limit <= 0:
        raise _error(400, "limit 必须是正整数", "validation_error")
    limit = min(int(limit), AUDIT_MAX_LIMIT)
    with db.connect() as conn:
        session.require_ops(conn, request)
        items = audit.list_audit(conn, limit=limit)
    return {"items": items, "limit": limit}
