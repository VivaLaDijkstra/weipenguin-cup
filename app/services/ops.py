"""Ops mutation helpers for 微企鹅杯 S1 (运营台后端核心逻辑).

The HTTP layer lives in :mod:`app.routers.ops`; this module holds the
transactional helpers so each operation can be exercised inside
``app.db.write_tx``.  All mutating helpers execute SQL on the given
SQLAlchemy ``Connection`` and **must be called inside** a write transaction
(the caller commits/rolls back).  Audit rows are written on the same
connection via :mod:`app.services.audit` so state changes and audit records
commit atomically.

Audit payloads are desensitized: no Steam friend codes, passwords, password
hashes, session tokens or image bytes are ever written.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from app import clock, config
from app.services import audit, players, queries, scoring
from app.services import season as season_service

MIN_REGISTERED_PLAYERS = 20
MIN_CANDIDATES = 4
MAX_LEAGUE_URL_LEN = 500
MAX_EXTEND_MINUTES = 10_080  # 7 days
MAX_REASON_LEN = 500
DELETED_NICKNAME_TEMPLATE = "已删除-{id}"

#: Official 22 title definitions (mirrors the seed block in db/schema.sql).
#: ``POST /api/ops/seed-titles`` upserts this list (before the first period).
TITLE_DEFS: tuple[dict[str, Any], ...] = (
    {
        "code": "daozhen",
        "name": "到阵",
        "points": 1,
        "scope": "both",
        "timing": "per_period",
        "sort_no": 1,
        "description": "本期至少有一场已完成对局（含判负）且本人在该场参赛成员中；每期一次",
    },
    {
        "code": "pozhen",
        "name": "破阵",
        "points": 3,
        "scope": "both",
        "timing": "per_game",
        "sort_no": 2,
        "description": "赢下一局；每局一次",
    },
    {
        "code": "duoguan",
        "name": "夺冠",
        "points": 5,
        "scope": "both",
        "timing": "per_period",
        "sort_no": 3,
        "description": "本期决赛胜方参赛成员；每期一次",
    },
    {
        "code": "jizhang",
        "name": "击掌",
        "points": 5,
        "scope": "both",
        "timing": "per_game",
        "sort_no": 4,
        "description": "羁绊两人同队且该队赢下一局；双方各得",
    },
    {
        "code": "yongqi",
        "name": "拥泣",
        "points": -5,
        "scope": "both",
        "timing": "per_game",
        "sort_no": 5,
        "description": "羁绊两人同队且该队输掉一局；双方各扣",
    },
    {
        "code": "shouren",
        "name": "手刃",
        "points": 7,
        "scope": "both",
        "timing": "per_game",
        "sort_no": 6,
        "description": "自己的宿敌在对面且我方赢下该局；每局每恩怨对",
    },
    {
        "code": "fuzhu",
        "name": "伏诛",
        "points": -7,
        "scope": "both",
        "timing": "per_game",
        "sort_no": 7,
        "description": "自己的宿敌在对面且我方输掉该局；每局每恩怨对",
    },
    {
        "code": "nuofu",
        "name": "懦夫",
        "points": -3,
        "scope": "captain",
        "timing": "per_period",
        "sort_no": 8,
        "description": "池中还有其他可选时，主动把自己的宿敌选进自己队；选人完成时结算",
    },
    {
        "code": "mianzi",
        "name": "都给我个面子",
        "points": -3,
        "scope": "captain",
        "timing": "per_period",
        "sort_no": 9,
        "description": "同一期把一对宿敌都选进自己队；每对一次，选人完成时结算",
    },
    {
        "code": "tuojiadaikou",
        "name": "拖家带口",
        "points": 1,
        "scope": "captain",
        "timing": "per_period",
        "sort_no": 10,
        "description": "把自己的羁绊选进自己队；选人完成时结算",
    },
    {
        "code": "baobanhunyin",
        "name": "包办婚姻",
        "points": 3,
        "scope": "captain",
        "timing": "per_period",
        "sort_no": 11,
        "description": "同一期把一对羁绊都选进自己队；每对一次，选人完成时结算",
    },
    {
        "code": "yimadangxian",
        "name": "一马当先",
        "points": 3,
        "scope": "pokemon",
        "timing": "per_game",
        "sort_no": 12,
        "description": "头马所在队赢下一局；每局一次",
    },
    {
        "code": "mashiqianti",
        "name": "马失前蹄",
        "points": -3,
        "scope": "pokemon",
        "timing": "per_game",
        "sort_no": 13,
        "description": "头马所在队输掉一局；每局一次",
    },
    {
        "code": "heima",
        "name": "黑马",
        "points": 3,
        "scope": "pokemon",
        "timing": "per_game",
        "sort_no": 14,
        "description": "自动马所在队赢下一局；每局一次",
    },
    {
        "code": "xiaciyiding",
        "name": "下次一定",
        "points": -3,
        "scope": "pokemon",
        "timing": "per_game",
        "sort_no": 15,
        "description": "自动马所在队输掉一局；每局一次",
    },
    {
        "code": "laoliu",
        "name": "老六",
        "points": 5,
        "scope": "both",
        "timing": "once",
        "sort_no": 16,
        "description": "混填中填宿敌的一方（对方填战友）；双方本赛季均出场后一次性结算",
    },
    {
        "code": "cuofu",
        "name": "错付",
        "points": -5,
        "scope": "both",
        "timing": "once",
        "sort_no": 17,
        "description": "混填中填战友的一方（对方填宿敌）；双方本赛季均出场后一次性结算",
    },
    {
        "code": "meiyingguo",
        "name": "没赢过？",
        "points": 0,
        "scope": "captain",
        "timing": "per_period",
        "sort_no": 18,
        "description": "本期选到的 4 位宝可梦 SP 之和大于四队平均 + 5；选人完成时结算（0 分）",
    },
    {
        "code": "dajiehe",
        "name": "世纪特么大和解",
        "points": 0,
        "scope": "captain",
        "timing": "per_period",
        "sort_no": 19,
        "description": "最后一手池里仅剩一张且恰为自己的宿敌；该手不记懦夫（0 分）",
    },
    {
        "code": "linzhentaotao",
        "name": "临阵脱逃",
        "points": -7,
        "scope": "both",
        "timing": "once",
        "sort_no": 20,
        "description": "话事人弃权/退出、候补拒递补或选人开始后放鸽子；登记时结算，每季一次",
    },
    {
        "code": "fenyoushenme",
        "name": "分有什么用？",
        "points": 7,
        "scope": "pokemon",
        "timing": "per_game",
        "sort_no": 21,
        "description": "本队总 SP 比对手低 10 分及以上却赢下该局；胜方该场参赛宝可梦各得",
    },
    {
        "code": "qiguxiangdang",
        "name": "旗鼓相当的对手",
        "points": 1,
        "scope": "pokemon",
        "timing": "per_game",
        "sort_no": 22,
        "description": "对阵双方总 SP 差不超过 5 分且本方赢下该局；胜方该场参赛宝可梦各得",
    },
)

#: Tables that reference ``players`` and are *not* cleaned by a hard delete.
#: Any row here forces a fallback from ``delete`` to ``anonymize``.
_HARD_DELETE_BLOCKERS: tuple[tuple[str, str], ...] = (
    ("season_relations", "player_a = :pid OR player_b = :pid"),
    ("encounters", "winner_id = :pid OR loser_id = :pid"),
    ("roster_changes", "out_player_id = :pid OR in_player_id = :pid"),
    ("season_captains", "player_id = :pid"),
    ("period_roster", "player_id = :pid"),
    ("draft_picks", "player_id = :pid OR captain_id = :pid OR actor_id = :pid"),
    ("period_teams", "captain_id = :pid"),
    ("points_ledger", "player_id = :pid OR counterpart_id = :pid"),
    ("captain_declines", "player_id = :pid"),
    ("period_captains", "player_id = :pid OR replaced_player_id = :pid"),
    ("period_acting_captains", "player_id = :pid OR for_player_id = :pid"),
    ("period_captain_presence", "player_id = :pid"),
    ("period_actions", "captain_id = :pid"),
    ("boardings", "player_id = :pid"),
    ("boarding_events", "player_id = :pid"),
    ("score_disputes", "target_player_id = :pid OR submitted_by = :pid"),
    ("player_reports", "target_player_id = :pid OR submitted_by = :pid"),
)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _error(status_code: int, detail: str, code: str, **extra: Any) -> HTTPException:
    payload: dict[str, Any] = {"detail": detail, "code": code}
    payload.update(extra)
    return HTTPException(status_code=status_code, detail=payload)


def iso_from_ms(ms: int) -> str:
    """UTC ISO8601 text identical in shape to :func:`app.clock.db_now`."""
    seconds, millis = divmod(int(ms), 1000)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(
        microsecond=millis * 1000
    )
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def parse_iso_ms(value: Any) -> int | None:
    """Parse an ISO8601 timestamp into epoch milliseconds (``None`` if invalid)."""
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
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    delta = dt.astimezone(timezone.utc) - epoch
    return (delta.days * 86400 + delta.seconds) * 1000 + delta.microseconds // 1000


def _now_pair(now_ms: int | None) -> tuple[int, str]:
    if now_ms is not None:
        value = int(now_ms)
        return value, iso_from_ms(value)
    return clock.now_ms(), clock.db_now()


def _clean_reason(raw: Any, *, label: str = "原因") -> str:
    if raw is None:
        return ""
    if not isinstance(raw, str):
        raise _error(400, f"{label}格式不正确", "validation_error")
    value = players.clean(raw)
    if len(value) > MAX_REASON_LEN:
        raise _error(400, f"{label}最多 {MAX_REASON_LEN} 字", "validation_error")
    return value


def _decode_json(raw: Any) -> Any:
    if raw is None or raw == "":
        return None
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return None


def _coerce_player_id(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        parsed = int(value.strip())
        return parsed if parsed > 0 else None
    return None


def _load_season_plain(conn: Connection, *, for_update: bool = False) -> dict[str, Any] | None:
    sql = (
        "SELECT id, name, status, periods_total, registration_closed_at, "
        "       score_lock_at, ended_at, ended_reason, league_url, created_at "
        "  FROM seasons ORDER BY id DESC LIMIT 1"
    )
    if for_update and conn.dialect.name == "postgresql":
        sql += " FOR UPDATE"
    row = conn.execute(text(sql)).mappings().first()
    return dict(row) if row is not None else None


def validate_league_url(raw: Any) -> str:
    """Validate the Steam league URL (``http://``/``https://``, length <= 500)."""
    if not isinstance(raw, str):
        raise ValueError("联赛链接格式不正确")
    value = raw.strip()
    if not value or len(value) > MAX_LEAGUE_URL_LEN:
        raise ValueError(f"联赛链接长度需在 1–{MAX_LEAGUE_URL_LEN} 之间")
    if any(ch.isspace() for ch in value):
        raise ValueError("联赛链接不能包含空白字符")
    try:
        parts = urlsplit(value)
    except ValueError as exc:
        raise ValueError("联赛链接格式不正确") from exc
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("联赛链接仅支持 http:// 或 https:// 开头")
    return value


# ---------------------------------------------------------------------------
# Season init / league URL
# ---------------------------------------------------------------------------


def init_season(
    conn: Connection,
    *,
    name: Any = None,
    periods_total: Any = None,
    league_url: Any = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Create the single S1 season row in ``signup`` status (409 if one exists)."""
    now, now_db = _now_pair(now_ms)

    raw_name = config.season_name() if name is None else name
    if not isinstance(raw_name, str):
        raise _error(400, "赛季名称格式不正确", "validation_error")
    season_name = players.clean(raw_name)
    if not season_name or len(season_name) > 64:
        raise _error(400, "赛季名称长度需在 1–64 字之间", "validation_error")

    raw_total = config.periods_total() if periods_total is None else periods_total
    if (
        isinstance(raw_total, bool)
        or not isinstance(raw_total, int)
        or raw_total < 1
        or raw_total > 100
    ):
        raise _error(400, "期数必须是 1–100 的整数", "validation_error")

    url_value: str | None = None
    if league_url is not None and not (isinstance(league_url, str) and league_url.strip() == ""):
        try:
            url_value = validate_league_url(league_url)
        except ValueError as exc:
            raise _error(400, str(exc), "validation_error")

    existing = conn.execute(text("SELECT id FROM seasons ORDER BY id LIMIT 1")).first()
    if existing is not None:
        raise _error(409, "赛季已存在，不能重复初始化", "state_conflict")

    try:
        season_id = int(
            conn.execute(
                text(
                    "INSERT INTO seasons "
                    "  (name, status, periods_total, league_url, created_at) "
                    "VALUES (:name, 'signup', :periods_total, :league_url, :created_at) "
                    "RETURNING id"
                ),
                {
                    "name": season_name,
                    "periods_total": raw_total,
                    "league_url": url_value,
                    "created_at": now_db,
                },
            ).scalar_one()
        )
    except IntegrityError:
        raise _error(409, "赛季已存在，不能重复初始化", "state_conflict")

    audit.write_audit(
        conn,
        "ops",
        None,
        "season.init",
        "season",
        season_id,
        payload={
            "season_id": season_id,
            "name": season_name,
            "periods_total": raw_total,
            "league_url": url_value,
        },
        created_at=now_db,
    )
    season = _load_season_plain(conn) or {}
    return {
        "ok": True,
        "season_id": season_id,
        "status": "signup",
        "season": season,
        "created_at": now_db,
        "now_ms": now,
    }


def update_league_url(
    conn: Connection, league_url: Any, *, now_ms: int | None = None
) -> dict[str, Any]:
    """Update ``seasons.league_url`` in any stage (audited)."""
    _now, now_db = _now_pair(now_ms)
    try:
        url = validate_league_url(league_url)
    except ValueError as exc:
        raise _error(400, str(exc), "validation_error")

    season = _load_season_plain(conn, for_update=True)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    season_id = int(season["id"])
    old_url = season.get("league_url")
    conn.execute(
        text("UPDATE seasons SET league_url = :league_url WHERE id = :id"),
        {"league_url": url, "id": season_id},
    )
    audit.write_audit(
        conn,
        "ops",
        None,
        "season.league_url",
        "season",
        season_id,
        payload={
            "season_id": season_id,
            "old_league_url": old_url,
            "new_league_url": url,
        },
        created_at=now_db,
    )
    return {
        "ok": True,
        "season_id": season_id,
        "league_url": url,
        "old_league_url": old_url,
    }


# ---------------------------------------------------------------------------
# Extend score public window
# ---------------------------------------------------------------------------


def extend_score_lock(
    conn: Connection, minutes: Any, reason: Any = "", *, now_ms: int | None = None
) -> dict[str, Any]:
    """Extend ``score_lock_at`` (only during ``score_public``)."""
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise _error(400, "顺延分钟数必须是正整数", "validation_error")
    if minutes < 1 or minutes > MAX_EXTEND_MINUTES:
        raise _error(
            400, f"顺延分钟数需在 1–{MAX_EXTEND_MINUTES} 之间", "validation_error"
        )
    reason_text = _clean_reason(reason, label="原因")
    now, now_db = _now_pair(now_ms)

    season = season_service.get_season(conn, now)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    if season["status"] != "score_public":
        raise _error(409, "仅公示期内可顺延公示期", "state_conflict")
    season_id = int(season["id"])
    old_lock_iso = season.get("score_lock_at")
    old_lock_ms = parse_iso_ms(old_lock_iso)
    if old_lock_ms is None:
        raise _error(409, "当前公示截止时间无效，无法顺延", "state_conflict")
    new_lock_ms = old_lock_ms + minutes * 60_000
    new_lock_iso = iso_from_ms(new_lock_ms)
    conn.execute(
        text("UPDATE seasons SET score_lock_at = :lock_at WHERE id = :id"),
        {"lock_at": new_lock_iso, "id": season_id},
    )
    audit.write_audit(
        conn,
        "ops",
        None,
        "season.extend_score_lock",
        "season",
        season_id,
        payload={
            "season_id": season_id,
            "minutes": minutes,
            "reason": reason_text,
            "old_score_lock_at": old_lock_iso,
            "new_score_lock_at": new_lock_iso,
        },
        created_at=now_db,
    )
    return {
        "ok": True,
        "season_id": season_id,
        "status": "score_public",
        "minutes": minutes,
        "reason": reason_text,
        "old_score_lock_at": old_lock_iso,
        "score_lock_at": new_lock_iso,
    }


# ---------------------------------------------------------------------------
# Score dispute resolution
# ---------------------------------------------------------------------------


_DISPUTE_PENDING_STATUSES = ("pending_confirm", "pending_manual", "appealed")


def resolve_dispute(
    conn: Connection,
    dispute_id: Any,
    decision: Any,
    *,
    mmr: Any = None,
    reason: Any = "",
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Manually resolve a pending/appealed score dispute (during ``score_public``)."""
    if isinstance(dispute_id, bool) or not isinstance(dispute_id, int) or dispute_id <= 0:
        raise _error(400, "异议 ID 不合法", "validation_error")
    if decision not in ("correct", "reject"):
        raise _error(400, "decision 只能是 correct 或 reject", "validation_error")
    reason_text = _clean_reason(reason, label="原因")
    now, now_db = _now_pair(now_ms)

    season = season_service.get_season(conn, now)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    if season["status"] != "score_public":
        raise _error(409, "仅公示期内可复核分数异议（公示已结束或尚未开始）", "state_conflict")
    season_id = int(season["id"])

    row = conn.execute(
        text(
            "SELECT id, season_id, target_player_id, submitted_by, status, "
            "       extracted, confidence "
            "  FROM score_disputes "
            " WHERE id = :id AND season_id = :season_id"
        ),
        {"id": dispute_id, "season_id": season_id},
    ).mappings().first()
    if row is None:
        raise _error(404, "异议不存在", "not_found")
    dispute = dict(row)
    previous_status = dispute["status"]
    if previous_status not in _DISPUTE_PENDING_STATUSES:
        if previous_status == "auto_rejected":
            raise _error(409, "该异议已自动驳回，无需人工复核", "state_conflict")
        raise _error(409, "该异议已处理，不能重复复核", "state_conflict")

    target_id = int(dispute["target_player_id"])
    target = conn.execute(
        text(
            "SELECT id, nickname, mmr, status, anonymized_at "
            "  FROM players WHERE id = :id"
        ),
        {"id": target_id},
    ).mappings().first()
    if target is None:
        raise _error(404, "目标玩家不存在", "not_found")
    target_row = dict(target)
    target_nickname = target_row.get("nickname")
    old_mmr_raw = target_row.get("mmr")
    old_mmr = int(old_mmr_raw) if old_mmr_raw is not None else None
    new_mmr = old_mmr

    if decision == "correct":
        if target_row.get("anonymized_at") not in (None, ""):
            raise _error(409, "目标玩家已匿名化，无法更正分数", "state_conflict")
        candidate_mmr = mmr
        if candidate_mmr is None:
            extracted = _decode_json(dispute.get("extracted"))
            if isinstance(extracted, dict):
                raw_mmr = extracted.get("mmr")
                if isinstance(raw_mmr, int) and not isinstance(raw_mmr, bool):
                    candidate_mmr = raw_mmr
        if candidate_mmr is None:
            raise _error(400, "请填写更正后的 MMR", "validation_error")
        try:
            new_mmr = players.validate_mmr(candidate_mmr)
        except players.PlayerValidationError as exc:
            raise _error(400, str(exc), "validation_error")
        conn.execute(
            text("UPDATE players SET mmr = :mmr, updated_at = :updated_at WHERE id = :id"),
            {"mmr": new_mmr, "updated_at": now_db, "id": target_id},
        )
        new_status = "resolved_correct"
    else:
        new_status = "resolved_reject"

    updated = conn.execute(
        text(
            "UPDATE score_disputes "
            "   SET status = :status, resolved_by = 'ops', resolved_at = :resolved_at, "
            "       resolution_reason = :reason "
            " WHERE id = :id AND status IN ('pending_confirm', 'pending_manual', 'appealed')"
        ),
        {
            "status": new_status,
            "resolved_at": now_db,
            "reason": reason_text,
            "id": dispute_id,
        },
    )
    if int(getattr(updated, "rowcount", 0) or 0) != 1:
        raise _error(409, "该异议已处理，不能重复复核", "state_conflict")

    old_sp = scoring.sp(old_mmr) if old_mmr is not None else None
    new_sp = scoring.sp(new_mmr) if new_mmr is not None else None
    audit.write_audit(
        conn,
        "ops",
        None,
        "ops.score_dispute_resolve",
        "score_dispute",
        dispute_id,
        payload={
            "dispute_id": dispute_id,
            "season_id": season_id,
            "decision": decision,
            "previous_status": previous_status,
            "status": new_status,
            "target_player_id": target_id,
            "target_nickname": target_nickname,
            "old_mmr": old_mmr,
            "new_mmr": new_mmr,
            "old_sp": old_sp,
            "new_sp": new_sp,
            "reason": reason_text,
        },
        created_at=now_db,
    )
    return {
        "ok": True,
        "id": dispute_id,
        "dispute_id": dispute_id,
        "status": new_status,
        "decision": decision,
        "previous_status": previous_status,
        "target_player_id": target_id,
        "target_nickname": target_nickname,
        "old_mmr": old_mmr,
        "new_mmr": new_mmr,
        "old_sp": old_sp,
        "new_sp": new_sp,
        "resolution_reason": reason_text,
        "resolved_by": "ops",
        "resolved_at": now_db,
    }


# ---------------------------------------------------------------------------
# Player report resolution
# ---------------------------------------------------------------------------


_REPORT_UPHOLD_ACTIONS = ("correct_mmr", "anonymize", "delete", "exclude", "none")


def _hard_delete_blockers(conn: Connection, player_id: int) -> list[str]:
    found: list[str] = []
    for table, where in _HARD_DELETE_BLOCKERS:
        row = conn.execute(
            text(f"SELECT 1 FROM {table} WHERE {where} LIMIT 1"),
            {"pid": player_id},
        ).first()
        if row is not None:
            found.append(table)
    return found


def delete_player(
    conn: Connection,
    player_id: Any,
    *,
    mode: Any = "delete",
    reason: Any = "",
    now_ms: int | None = None,
    enforce_registrant_threshold: bool = True,
) -> dict[str, Any]:
    """Delete (hard, signup only) or anonymize a player.

    ``mode='delete'`` falls back to anonymization whenever hard delete is not
    allowed (after ``signup``, or when any dependent row exists).  Thresholds:

    - effective captain candidates removed before voting opens must leave >= 4
      candidates; during ``captain_vote`` candidates cannot be removed;
    - ordinary effective registrants cannot drop the effective registrant count
      from >= 20 to < 20 (except during cleanup after the season ended, and
      when called from report resolution where FR-1.8 allows breaching the
      threshold and then blocking vote/open).
    """
    pid = _coerce_player_id(player_id)
    if pid is None:
        raise _error(400, "玩家 ID 不合法", "validation_error")
    if mode not in ("delete", "anonymize"):
        raise _error(400, "mode 只能是 delete 或 anonymize", "validation_error")
    reason_text = _clean_reason(reason, label="原因")
    now, now_db = _now_pair(now_ms)

    season = season_service.get_season(conn, now)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    season_id = int(season["id"])
    stage = season["status"]

    prow_raw = conn.execute(
        text(
            "SELECT id, nickname, mmr, status, anonymized_at, willing_captain "
            "  FROM players WHERE id = :id"
        ),
        {"id": pid},
    ).mappings().first()
    if prow_raw is None:
        raise _error(404, "玩家不存在", "not_found")
    prow = dict(prow_raw)
    if prow.get("anonymized_at") not in (None, ""):
        raise _error(409, "该玩家已删除（已匿名化）", "state_conflict")

    active_captain = conn.execute(
        text(
            "SELECT 1 FROM season_captains "
            " WHERE season_id = :season_id AND player_id = :player_id "
            "   AND status = 'active' LIMIT 1"
        ),
        {"season_id": season_id, "player_id": pid},
    ).first()
    if active_captain is not None:
        raise _error(
            409,
            "该玩家是在任话事人，须先登记弃权/退出（由候补递补）",
            "state_conflict",
        )

    registered = queries.eligible_registered_players(conn, season_id)
    registered_ids = {int(r["id"]) for r in registered}
    candidates = queries.eligible_captain_candidates(conn, season_id)
    candidate_ids = {int(c["id"]) for c in candidates}
    target_registered = pid in registered_ids
    target_candidate = pid in candidate_ids
    cleanup_stage = stage in ("finished", "ended_early")

    if target_candidate:
        if stage in ("signup", "score_public", "score_locked"):
            remaining = len(candidate_ids) - 1
            if remaining < MIN_CANDIDATES:
                need = MIN_CANDIDATES - remaining
                raise _error(
                    409,
                    f"删除后有效候选人不足 {MIN_CANDIDATES} 位（还差 {need} 位）",
                    "eligibility",
                    need_candidates=need,
                    need_players=0,
                )
        elif stage == "captain_vote":
            raise _error(
                409,
                "投票进行中，不能删除候选人（仅投票开始前可移出候选）",
                "state_conflict",
            )
    elif (
        target_registered
        and enforce_registrant_threshold
        and not cleanup_stage
        and len(registered_ids) >= MIN_REGISTERED_PLAYERS
        and len(registered_ids) - 1 < MIN_REGISTERED_PLAYERS
    ):
        need = MIN_REGISTERED_PLAYERS - (len(registered_ids) - 1)
        raise _error(
            409,
            f"删除后有效报名者不足 {MIN_REGISTERED_PLAYERS} 名（还差 {need} 名）",
            "eligibility",
            need_players=need,
            need_candidates=0,
        )

    old_nickname = prow["nickname"]
    requested_mode = mode
    fallback = False
    fallback_reason: str | None = None
    blockers: list[str] = []
    if mode == "delete":
        if stage != "signup":
            fallback = True
            fallback_reason = "stage_not_signup"
        else:
            blockers = _hard_delete_blockers(conn, pid)
            if blockers:
                fallback = True
                fallback_reason = "dependencies"

    if mode == "delete" and not fallback:
        # Hard delete (signup stage, no dependent rows).
        conn.execute(
            text("DELETE FROM player_relations WHERE from_player = :pid"),
            {"pid": pid},
        )
        conn.execute(
            text("UPDATE player_relations SET to_player = NULL WHERE to_player = :pid"),
            {"pid": pid},
        )
        conn.execute(
            text(
                "DELETE FROM captain_votes "
                " WHERE voter_id = :pid OR candidate_id = :pid"
            ),
            {"pid": pid},
        )
        conn.execute(
            text("DELETE FROM captain_vote_events WHERE voter_id = :pid"),
            {"pid": pid},
        )
        conn.execute(
            text("DELETE FROM player_sessions WHERE player_id = :pid"), {"pid": pid}
        )
        conn.execute(
            text("DELETE FROM fish_usage WHERE player_id = :pid"), {"pid": pid}
        )
        conn.execute(
            text("DELETE FROM agent_logs WHERE player_id = :pid"), {"pid": pid}
        )
        conn.execute(
            text("DELETE FROM season_exclusions WHERE player_id = :pid"), {"pid": pid}
        )
        conn.execute(text("DELETE FROM players WHERE id = :pid"), {"pid": pid})
        audit.write_audit(
            conn,
            "ops",
            None,
            "ops.player_delete",
            "player",
            pid,
            payload={
                "player_id": pid,
                "old_nickname": old_nickname,
                "requested_mode": requested_mode,
                "actual_mode": "delete",
                "fallback": False,
                "reason": reason_text,
                "season_id": season_id,
                "stage": stage,
                "was_candidate": target_candidate,
                "was_registered": target_registered,
            },
            created_at=now_db,
        )
        return {
            "ok": True,
            "player_id": pid,
            "nickname": old_nickname,
            "mode": "delete",
            "actual_mode": "delete",
            "requested_mode": requested_mode,
            "fallback": False,
            "fallback_reason": None,
            "deleted": True,
            "anonymized": False,
            "season_id": season_id,
            "stage": stage,
            "reason": reason_text,
        }

    # Anonymize (explicit mode, or fallback from hard delete).
    new_nickname = DELETED_NICKNAME_TEMPLATE.format(id=pid)
    conn.execute(
        text(
            "UPDATE players "
            "   SET status = 'withdrawn', anonymized_at = :now, nickname = :new_nickname, "
            "       steam_friend_code = NULL, wechat_nick = NULL, intro = NULL, "
            "       password_hash = NULL, signup_ip_hash = NULL, updated_at = :now "
            " WHERE id = :pid"
        ),
        {"now": now_db, "new_nickname": new_nickname, "pid": pid},
    )
    conn.execute(
        text("DELETE FROM player_relations WHERE from_player = :pid"), {"pid": pid}
    )
    conn.execute(
        text("UPDATE player_relations SET to_player = NULL WHERE to_player = :pid"),
        {"pid": pid},
    )
    conn.execute(
        text("DELETE FROM player_sessions WHERE player_id = :pid"), {"pid": pid}
    )
    conn.execute(text("DELETE FROM fish_usage WHERE player_id = :pid"), {"pid": pid})
    conn.execute(text("DELETE FROM boardings WHERE player_id = :pid"), {"pid": pid})
    audit.write_audit(
        conn,
        "ops",
        None,
        "ops.player_anonymize",
        "player",
        pid,
        payload={
            "player_id": pid,
            "old_nickname": old_nickname,
            "new_nickname": new_nickname,
            "requested_mode": requested_mode,
            "actual_mode": "anonymize",
            "fallback": fallback,
            "fallback_reason": fallback_reason,
            "blockers": blockers,
            "reason": reason_text,
            "season_id": season_id,
            "stage": stage,
            "was_candidate": target_candidate,
            "was_registered": target_registered,
        },
        created_at=now_db,
    )
    return {
        "ok": True,
        "player_id": pid,
        "nickname": new_nickname,
        "mode": "anonymize",
        "actual_mode": "anonymize",
        "requested_mode": requested_mode,
        "fallback": fallback,
        "fallback_reason": fallback_reason,
        "deleted": False,
        "anonymized": True,
        "season_id": season_id,
        "stage": stage,
        "reason": reason_text,
    }


def resolve_report(
    conn: Connection,
    report_id: Any,
    decision: Any,
    *,
    action: Any = None,
    mmr: Any = None,
    reason: Any = "",
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Resolve a public-phase player report (``score_public`` only)."""
    if isinstance(report_id, bool) or not isinstance(report_id, int) or report_id <= 0:
        raise _error(400, "举报 ID 不合法", "validation_error")
    if decision not in ("uphold", "dismiss"):
        raise _error(400, "decision 只能是 uphold 或 dismiss", "validation_error")
    reason_text = _clean_reason(reason, label="原因")

    if decision == "dismiss":
        if action not in (None, "", "none"):
            raise _error(400, "驳回举报时不能同时执行处置动作", "validation_error")
        action = "none"
    else:
        if action in (None, ""):
            action = "none"
        if action not in _REPORT_UPHOLD_ACTIONS:
            raise _error(400, "处置动作不合法", "validation_error")

    now, now_db = _now_pair(now_ms)
    season = season_service.get_season(conn, now)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    if season["status"] != "score_public":
        raise _error(409, "仅公示期内可裁决举报（公示已结束或尚未开始）", "state_conflict")
    season_id = int(season["id"])

    row = conn.execute(
        text(
            "SELECT id, season_id, target_player_id, submitted_by, kind, status "
            "  FROM player_reports "
            " WHERE id = :id AND season_id = :season_id"
        ),
        {"id": report_id, "season_id": season_id},
    ).mappings().first()
    if row is None:
        raise _error(404, "举报不存在", "not_found")
    report = dict(row)
    if report["status"] != "pending_manual":
        raise _error(409, "该举报已裁决", "state_conflict")

    target_id = int(report["target_player_id"])
    target = conn.execute(
        text(
            "SELECT id, nickname, mmr, status, anonymized_at "
            "  FROM players WHERE id = :id"
        ),
        {"id": target_id},
    ).mappings().first()
    if target is None:
        raise _error(404, "被举报玩家不存在", "not_found")
    target_row = dict(target)
    target_nickname = target_row.get("nickname")
    old_mmr_raw = target_row.get("mmr")
    old_mmr = int(old_mmr_raw) if old_mmr_raw is not None else None
    new_mmr = old_mmr
    effective_action = action
    player_action_result: dict[str, Any] | None = None

    if decision == "uphold":
        if action == "correct_mmr":
            if target_row.get("anonymized_at") not in (None, ""):
                raise _error(409, "被举报玩家已匿名化，无法更正分数", "state_conflict")
            if mmr is None:
                raise _error(400, "请填写更正后的 MMR", "validation_error")
            try:
                new_mmr = players.validate_mmr(mmr)
            except players.PlayerValidationError as exc:
                raise _error(400, str(exc), "validation_error")
            conn.execute(
                text(
                    "UPDATE players SET mmr = :mmr, updated_at = :updated_at WHERE id = :id"
                ),
                {"mmr": new_mmr, "updated_at": now_db, "id": target_id},
            )
        elif action == "exclude":
            player_action_result = season_service.exclude_candidate(
                conn,
                target_id,
                reason_text or "举报成立移出候选",
                now_ms=now,
            )
        elif action in ("anonymize", "delete"):
            player_action_result = delete_player(
                conn,
                target_id,
                mode=action,
                reason=reason_text or "举报成立",
                now_ms=now,
                enforce_registrant_threshold=False,
            )
            effective_action = player_action_result["actual_mode"]
        # action == 'none': uphold without further action.

    new_status = "resolved_dismissed" if decision == "dismiss" else "resolved_upheld"
    updated = conn.execute(
        text(
            "UPDATE player_reports "
            "   SET status = :status, resolution_action = :action, "
            "       resolution_reason = :reason, resolved_by = 'ops', "
            "       resolved_at = :resolved_at "
            " WHERE id = :id AND status = 'pending_manual'"
        ),
        {
            "status": new_status,
            "action": effective_action,
            "reason": reason_text,
            "resolved_at": now_db,
            "id": report_id,
        },
    )
    if int(getattr(updated, "rowcount", 0) or 0) != 1:
        raise _error(409, "该举报已裁决", "state_conflict")

    old_sp = scoring.sp(old_mmr) if old_mmr is not None else None
    new_sp = scoring.sp(new_mmr) if new_mmr is not None else None
    audit.write_audit(
        conn,
        "ops",
        None,
        "ops.player_report_resolve",
        "player_report",
        report_id,
        payload={
            "report_id": report_id,
            "season_id": season_id,
            "decision": decision,
            "previous_status": "pending_manual",
            "status": new_status,
            "action": effective_action,
            "requested_action": action,
            "target_player_id": target_id,
            "target_nickname": target_nickname,
            "kind": report.get("kind"),
            "old_mmr": old_mmr,
            "new_mmr": new_mmr,
            "old_sp": old_sp,
            "new_sp": new_sp,
            "reason": reason_text,
            "player_action": player_action_result,
        },
        created_at=now_db,
    )
    return {
        "ok": True,
        "id": report_id,
        "report_id": report_id,
        "status": new_status,
        "decision": decision,
        "action": effective_action,
        "requested_action": action,
        "target_player_id": target_id,
        "target_nickname": target_nickname,
        "kind": report.get("kind"),
        "old_mmr": old_mmr,
        "new_mmr": new_mmr,
        "old_sp": old_sp,
        "new_sp": new_sp,
        "resolution_action": effective_action,
        "resolution_reason": reason_text,
        "resolved_by": "ops",
        "resolved_at": now_db,
        "player": player_action_result,
    }


# ---------------------------------------------------------------------------
# Player password reset
# ---------------------------------------------------------------------------


def reset_player_password(
    conn: Connection,
    player_id: Any,
    new_password: Any,
    *,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Replace a player's password hash and revoke all of their sessions."""
    pid = _coerce_player_id(player_id)
    if pid is None:
        raise _error(400, "玩家 ID 不合法", "validation_error")
    _now, now_db = _now_pair(now_ms)
    try:
        password = players.validate_password(new_password)
    except players.PlayerValidationError as exc:
        raise _error(400, str(exc), "validation_error")

    prow = conn.execute(
        text(
            "SELECT id, nickname, status, anonymized_at "
            "  FROM players WHERE id = :id"
        ),
        {"id": pid},
    ).mappings().first()
    if prow is None:
        raise _error(404, "玩家不存在", "not_found")
    if prow.get("anonymized_at") not in (None, ""):
        raise _error(409, "该玩家已匿名化，无法重置密码", "state_conflict")

    password_hash = players.hash_password(password)
    conn.execute(
        text(
            "UPDATE players SET password_hash = :password_hash, updated_at = :updated_at "
            " WHERE id = :id"
        ),
        {"password_hash": password_hash, "updated_at": now_db, "id": pid},
    )
    deleted = conn.execute(
        text("DELETE FROM player_sessions WHERE player_id = :id"), {"id": pid}
    )
    revoked = int(getattr(deleted, "rowcount", 0) or 0)
    audit.write_audit(
        conn,
        "ops",
        None,
        "ops.player_reset_password",
        "player",
        pid,
        payload={
            "player_id": pid,
            "nickname": prow.get("nickname"),
            "sessions_revoked": revoked,
        },
        created_at=now_db,
    )
    return {
        "ok": True,
        "player_id": pid,
        "sessions_revoked": revoked,
    }


# ---------------------------------------------------------------------------
# Title dictionary seed
# ---------------------------------------------------------------------------


def seed_titles(conn: Connection, *, now_ms: int | None = None) -> dict[str, Any]:
    """Idempotently upsert the 22 ``title_defs`` rows (only before first period)."""
    _now, now_db = _now_pair(now_ms)
    season = _load_season_plain(conn)
    period = conn.execute(text("SELECT 1 FROM periods LIMIT 1")).first()
    if period is not None:
        raise _error(409, "期次已建立，不能再更新称号字典", "state_conflict")
    if season is not None and season.get("status") in ("ongoing", "finished", "ended_early"):
        raise _error(409, "赛季已开赛或结束，不能再更新称号字典", "state_conflict")

    existing_codes = {
        str(code)
        for code in conn.execute(text("SELECT code FROM title_defs")).scalars().all()
    }
    inserted = 0
    updated = 0
    for row in TITLE_DEFS:
        conn.execute(
            text(
                "INSERT INTO title_defs "
                "  (code, name, points, scope, timing, sort_no, description) "
                "VALUES (:code, :name, :points, :scope, :timing, :sort_no, :description) "
                "ON CONFLICT(code) DO UPDATE SET "
                "  name = excluded.name, points = excluded.points, "
                "  scope = excluded.scope, timing = excluded.timing, "
                "  sort_no = excluded.sort_no, description = excluded.description"
            ),
            row,
        )
        if row["code"] in existing_codes:
            updated += 1
        else:
            inserted += 1

    audit.write_audit(
        conn,
        "ops",
        None,
        "ops.seed_titles",
        "title_defs",
        None,
        payload={
            "total": len(TITLE_DEFS),
            "inserted": inserted,
            "updated": updated,
        },
        created_at=now_db,
    )
    return {
        "ok": True,
        "total": len(TITLE_DEFS),
        "count": len(TITLE_DEFS),
        "inserted": inserted,
        "updated": updated,
    }
