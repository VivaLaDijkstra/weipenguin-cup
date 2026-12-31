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
from app.services import period as period_service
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

    cleanup_stage = stage in ("finished", "ended_early")

    active_captain = conn.execute(
        text(
            "SELECT 1 FROM season_captains "
            " WHERE season_id = :season_id AND player_id = :player_id "
            "   AND status = 'active' LIMIT 1"
        ),
        {"season_id": season_id, "player_id": pid},
    ).first()
    if active_captain is not None and not cleanup_stage:
        raise _error(
            409,
            "该玩家是在任话事人，须先登记弃权/退出（由候补递补）",
            "state_conflict",
        )

    # Deletion protection uses the initial roster snapshot ∩ current valid
    # identities; post-lock signups cannot mask losing an original roster
    # member/candidate. Report resolution uses enforce_registrant_threshold=
    # False so fraud can still be removed (FR-1.8 allows then blocking vote).
    registered = season_service.initial_vote_registered_players(conn, season)
    registered_ids = {int(r["id"]) for r in registered}
    candidates = season_service.initial_vote_candidate_players(conn, season)
    candidate_ids = {int(c["id"]) for c in candidates}
    target_registered = pid in registered_ids
    target_candidate = pid in candidate_ids

    if target_candidate:
        if stage in ("signup", "score_public", "score_locked"):
            remaining = len(candidate_ids) - 1
            if (
                enforce_registrant_threshold
                and remaining < MIN_CANDIDATES
            ):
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
    if (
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
    list_before = period_service.capture_proposed_list(conn, season_id)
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
    conn.execute(text("DELETE FROM boardings WHERE player_id = :pid"), {"pid": pid})
    latest_period = _latest_period_row(conn, season_id)
    if latest_period is not None and latest_period["status"] in ("idle", "boarding"):
        period_service.recompute_seats_without_version_bump(
            conn, int(latest_period["id"]), season_id, now_db
        )
    period_service.bump_proposed_list_version(conn, season_id, list_before)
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
                enforce_threshold=False,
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
# Periods: open next period
# ---------------------------------------------------------------------------

_PERIOD_COLUMNS = (
    "id, season_id, period_no, status, depart_epoch, clear_epoch, "
    "draft_epoch, boarding_seq, departed_at, draft_started_at, drafted_at, "
    "settled_at, created_at"
)


def _period_summary(row: dict[str, Any]) -> dict[str, Any]:
    summary = dict(row)
    summary["boarding_count"] = 0
    summary["roster_count"] = 0
    summary["captains_present"] = 0
    summary["captains"] = []
    return summary


def open_period(conn: Connection, *, now_ms: int | None = None) -> dict[str, Any]:
    """``POST /api/ops/periods/open`` — open ``period_no + 1`` in ``idle``.

    Preconditions: season is ``captains_set`` or ``ongoing`` (never
    ``ended_early``/``finished``), the latest period is ``settled`` (or none),
    and ``period_no < periods_total``.  The first period moves the season to
    ``ongoing``.  The final period's settlement sets the season to ``finished``
    (see :mod:`app.services.settlement`), so opening beyond ``periods_total`` is
    rejected with 409.
    """
    now, now_db = _now_pair(now_ms)
    season = _load_season_plain(conn, for_update=True)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    season_id = int(season["id"])
    status_before = season.get("status")
    if status_before == "ended_early":
        raise _error(409, "赛季已提前结束，不能开启下一期", "state_conflict")
    if status_before == "finished":
        raise _error(409, "赛季已结束，不能开启下一期", "state_conflict")
    if status_before not in ("captains_set", "ongoing"):
        raise _error(
            409, "当前阶段不能开启下一期（需已完成话事人当选）", "state_conflict"
        )

    latest = conn.execute(
        text(
            f"SELECT {_PERIOD_COLUMNS} FROM periods "
            " WHERE season_id = :sid ORDER BY period_no DESC, id DESC LIMIT 1"
        ),
        {"sid": season_id},
    ).mappings().first()
    latest_row = dict(latest) if latest is not None else None
    unsettled = conn.execute(
        text(
            "SELECT id, period_no, status FROM periods "
            " WHERE season_id = :sid AND status <> 'settled' "
            " ORDER BY period_no DESC, id DESC LIMIT 1"
        ),
        {"sid": season_id},
    ).mappings().first()
    if unsettled is not None:
        raise _error(
            409,
            f"第 {unsettled['period_no']} 期尚未结算（当前状态：{unsettled['status']}），不能开启下一期",
            "state_conflict",
        )
    next_no = (int(latest_row["period_no"]) + 1) if latest_row is not None else 1
    total = int(season["periods_total"])
    if next_no > total:
        raise _error(
            409,
            f"已开满全部 {total} 期，不能开启下一期",
            "state_conflict",
        )

    try:
        period_id = int(
            conn.execute(
                text(
                    "INSERT INTO periods (season_id, period_no, status, created_at) "
                    "VALUES (:sid, :no, 'idle', :created_at) RETURNING id"
                ),
                {"sid": season_id, "no": next_no, "created_at": now_db},
            ).scalar_one()
        )
    except IntegrityError:
        raise _error(409, "该期次已存在，不能重复开启", "state_conflict")

    season_status_after = status_before
    if status_before == "captains_set":
        conn.execute(
            text(
                "UPDATE seasons SET status = 'ongoing' "
                " WHERE id = :sid AND status = 'captains_set'"
            ),
            {"sid": season_id},
        )
        season_status_after = "ongoing"

    row = conn.execute(
        text(f"SELECT {_PERIOD_COLUMNS} FROM periods WHERE id = :pid"),
        {"pid": period_id},
    ).mappings().first()
    assert row is not None
    period_out = _period_summary(dict(row))

    audit.write_audit(
        conn,
        "ops",
        None,
        "ops.periods_open",
        "period",
        period_id,
        payload={
            "season_id": season_id,
            "period_id": period_id,
            "period_no": next_no,
            "periods_total": total,
            "previous_period_id": (
                int(latest_row["id"]) if latest_row is not None else None
            ),
            "previous_period_no": (
                int(latest_row["period_no"]) if latest_row is not None else None
            ),
            "season_status_before": status_before,
            "season_status_after": season_status_after,
            "is_first_period": latest_row is None,
        },
        created_at=now_db,
    )
    return {
        "ok": True,
        "season_id": season_id,
        "season_status": season_status_after,
        "season_status_before": status_before,
        "periods_total": total,
        "period_id": period_id,
        "period_no": next_no,
        "status": "idle",
        "period": period_out,
        "current_period": period_out,
        "season": _load_season_plain(conn),
        "now_ms": now,
    }


# ---------------------------------------------------------------------------
# Captains: withdraw / decline (substitute backfill, FR-3.10)
# ---------------------------------------------------------------------------

_SUBSTITUTE_RANKS = (5, 6)
_CAPTAIN_SLOTS = 4
_CAPTAIN_STAGE_STATUSES = ("captains_set", "ongoing")


def _player_basic(conn: Connection, player_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT id, nickname, mmr, status, anonymized_at "
            "  FROM players WHERE id = :pid"
        ),
        {"pid": int(player_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _season_captain_row(
    conn: Connection, season_id: int, player_id: int
) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT id, season_id, player_id, seed_no, elected_via, status, "
            "       elected_at, withdrawn_at "
            "  FROM season_captains "
            " WHERE season_id = :sid AND player_id = :pid"
        ),
        {"sid": int(season_id), "pid": int(player_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _active_captains(conn: Connection, season_id: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        text(
            "SELECT sc.player_id, sc.seed_no, sc.elected_via, sc.elected_at, "
            "       p.nickname, p.mmr "
            "  FROM season_captains sc "
            "  JOIN players p ON p.id = sc.player_id "
            " WHERE sc.season_id = :sid AND sc.status = 'active' "
            " ORDER BY sc.seed_no, sc.player_id"
        ),
        {"sid": int(season_id)},
    ).mappings().all()
    return [
        {
            "player_id": int(r["player_id"]),
            "nickname": r.get("nickname"),
            "mmr": int(r["mmr"]) if r.get("mmr") is not None else None,
            "seed_no": int(r["seed_no"]),
            "elected_via": r["elected_via"],
            "elected_at": r.get("elected_at"),
        }
        for r in rows
    ]


def _active_captain_ids(conn: Connection, season_id: int) -> list[int]:
    return [
        int(x)
        for x in conn.execute(
            text(
                "SELECT player_id FROM season_captains "
                " WHERE season_id = :sid AND status = 'active' "
                " ORDER BY seed_no, player_id"
            ),
            {"sid": int(season_id)},
        )
        .scalars()
        .all()
    ]


def _ranking_substitute_entries(
    conn: Connection, season_id: int
) -> list[dict[str, Any]]:
    """Parse full-ranking ranks 5 and 6 from the closed vote result."""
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
    stored = _decode_json(row.get("result"))
    if not isinstance(stored, dict):
        return []
    entries: list[dict[str, Any]] = []
    ranking = stored.get("ranking")
    if isinstance(ranking, list):
        for item in ranking:
            if not isinstance(item, dict):
                continue
            raw_pid = item.get("player_id")
            if isinstance(raw_pid, bool) or raw_pid is None:
                continue
            try:
                pid = int(raw_pid)
            except (TypeError, ValueError):
                continue
            if pid <= 0:
                continue
            raw_rank = item.get("rank")
            try:
                rank = int(raw_rank) if raw_rank is not None else 0
            except (TypeError, ValueError):
                rank = 0
            is_substitute = rank in _SUBSTITUTE_RANKS or (
                bool(item.get("substitute")) and 0 < rank <= _SUBSTITUTE_RANKS[-1]
            )
            if not is_substitute:
                continue
            entries.append(
                {
                    "rank": rank if rank > 0 else _SUBSTITUTE_RANKS[0],
                    "player_id": pid,
                    "nickname": item.get("nickname"),
                    "mmr": item.get("mmr"),
                }
            )
    if not entries:
        subs = stored.get("substitutes")
        if isinstance(subs, list):
            for idx, item in enumerate(subs):
                if not isinstance(item, dict):
                    continue
                raw_pid = item.get("player_id")
                if isinstance(raw_pid, bool) or raw_pid is None:
                    continue
                try:
                    pid = int(raw_pid)
                except (TypeError, ValueError):
                    continue
                raw_rank = item.get("rank")
                try:
                    rank = (
                        int(raw_rank)
                        if raw_rank is not None
                        else _SUBSTITUTE_RANKS[0] + idx
                    )
                except (TypeError, ValueError):
                    rank = _SUBSTITUTE_RANKS[0] + idx
                if rank not in _SUBSTITUTE_RANKS:
                    continue
                entries.append(
                    {
                        "rank": rank,
                        "player_id": pid,
                        "nickname": item.get("nickname"),
                        "mmr": item.get("mmr"),
                    }
                )
    entries.sort(key=lambda e: (int(e["rank"]), int(e["player_id"])))
    seen: set[int] = set()
    out: list[dict[str, Any]] = []
    for entry in entries:
        pid = int(entry["player_id"])
        if pid in seen:
            continue
        seen.add(pid)
        out.append(entry)
    return out


def _next_substitute(conn: Connection, season_id: int) -> dict[str, Any] | None:
    """First eligible ranking substitute not yet served or declined."""
    candidates = _ranking_substitute_entries(conn, season_id)
    if not candidates:
        return None
    taken = {
        int(x)
        for x in conn.execute(
            text("SELECT player_id FROM season_captains WHERE season_id = :sid"),
            {"sid": int(season_id)},
        )
        .scalars()
        .all()
    }
    taken |= {
        int(x)
        for x in conn.execute(
            text("SELECT player_id FROM captain_declines WHERE season_id = :sid"),
            {"sid": int(season_id)},
        )
        .scalars()
        .all()
    }
    for entry in candidates:
        pid = int(entry["player_id"])
        if pid in taken:
            continue
        info = _player_basic(conn, pid)
        if info is None:
            continue
        if info.get("status") not in ("registered", "active"):
            continue
        if info.get("anonymized_at") is not None:
            continue
        return {
            "player_id": pid,
            "rank": int(entry["rank"]),
            "nickname": info.get("nickname"),
            "mmr": int(info.get("mmr") or 0),
        }
    return None


def _book_linzhentaotao_penalty(
    conn: Connection,
    *,
    season_id: int,
    player_id: int,
    board: str,
    note: str,
    now_db: str,
) -> dict[str, Any]:
    """Book 临阵脱逃 −7 once per season (``event_key`` unique, idempotent)."""
    event_key = scoring.linzhentaotao_event_key(season_id, player_id)
    delta = int(scoring.TITLE_POINTS["linzhentaotao"])
    result = conn.execute(
        text(
            "INSERT INTO points_ledger "
            "  (season_id, period_id, player_id, title_code, delta, board, "
            "   counterpart_id, match_id, pick_no, event_key, note, created_at) "
            "VALUES (:season_id, NULL, :player_id, 'linzhentaotao', :delta, "
            "        :board, NULL, NULL, NULL, :event_key, :note, :created_at) "
            "ON CONFLICT(event_key) DO NOTHING"
        ),
        {
            "season_id": int(season_id),
            "player_id": int(player_id),
            "delta": delta,
            "board": board,
            "event_key": event_key,
            "note": note,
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
        "delta": int(row["delta"]) if row is not None else delta,
        "board": row["board"] if row is not None else board,
        "period_id": (
            int(row["period_id"])
            if row is not None and row["period_id"] is not None
            else None
        ),
        "player_id": int(player_id),
        "ledger_id": int(row["id"]) if row is not None else None,
        "created_at": row["created_at"] if row is not None else now_db,
        "note": row["note"] if row is not None else note,
    }


def _promote_substitute_and_reseed(
    conn: Connection,
    *,
    season_id: int,
    candidate: dict[str, Any],
    now_db: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Insert the substitute as active captain and reseed all 4 active by MMR."""
    active_ids = _active_captain_ids(conn, season_id)
    new_pid = int(candidate["player_id"])
    if new_pid in active_ids:
        raise _error(409, "候补已在任，无法重复递补", "state_conflict")
    target_ids = active_ids + [new_pid]
    if len(target_ids) > _CAPTAIN_SLOTS:
        raise _error(409, "在任话事人超过 4 位，无法递补", "state_conflict")

    mmr_map: dict[int, int] = {}
    for pid in target_ids:
        info = _player_basic(conn, pid)
        mmr_map[pid] = int(info.get("mmr") or 0) if info is not None else 0
    seed_order, seed_map, seed_lots = season_service.assign_seeds(
        target_ids, mmr_map
    )

    # ``ux_season_captains_active_seed`` is a plain partial unique index, so
    # park the currently active rows as withdrawn (withdrawn_at stays NULL
    # inside this transaction) before rewriting the permutation of 1..4.
    for pid in active_ids:
        conn.execute(
            text(
                "UPDATE season_captains SET status = 'withdrawn' "
                " WHERE season_id = :sid AND player_id = :pid AND status = 'active'"
            ),
            {"sid": int(season_id), "pid": int(pid)},
        )
    conn.execute(
        text(
            "INSERT INTO season_captains "
            "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
            "VALUES (:sid, :pid, :seed_no, 'substitute', 'active', :elected_at)"
        ),
        {
            "sid": int(season_id),
            "pid": new_pid,
            "seed_no": int(seed_map[new_pid]),
            "elected_at": now_db,
        },
    )
    for pid in active_ids:
        restored = conn.execute(
            text(
                "UPDATE season_captains SET status = 'active', seed_no = :seed_no "
                " WHERE season_id = :sid AND player_id = :pid "
                "   AND status = 'withdrawn' AND withdrawn_at IS NULL"
            ),
            {
                "sid": int(season_id),
                "pid": int(pid),
                "seed_no": int(seed_map[pid]),
            },
        )
        if int(getattr(restored, "rowcount", 0) or 0) != 1:
            raise _error(409, "重排话事人种子失败，请刷新后重试", "state_conflict")

    promoted = {
        "player_id": new_pid,
        "nickname": candidate.get("nickname"),
        "rank": candidate.get("rank"),
        "elected_via": "substitute",
        "seed_no": int(seed_map[new_pid]),
        "elected_at": now_db,
        "mmr": int(mmr_map[new_pid]),
    }
    seeds_info = {
        "seed_order": [int(pid) for pid in seed_order],
        "seed_no": {str(pid): int(seed_map[pid]) for pid in seed_order},
        "seed_lots": {str(pid): int(lot) for pid, lot in seed_lots.items()},
    }
    return promoted, seeds_info


def _latest_period_row(conn: Connection, season_id: int) -> dict[str, Any] | None:
    row = conn.execute(
        text(
            "SELECT id, season_id, period_no, status FROM periods "
            " WHERE season_id = :sid ORDER BY period_no DESC, id DESC LIMIT 1"
        ),
        {"sid": int(season_id)},
    ).mappings().first()
    return dict(row) if row is not None else None


def _clear_presence_for_ids(
    conn: Connection,
    period_id: int,
    player_ids: set[int] | list[int],
    now_db: str,
) -> None:
    for uid in player_ids:
        conn.execute(
            text(
                "UPDATE period_captain_presence SET present = 0, updated_at = :now "
                " WHERE period_id = :pid AND player_id = :uid"
            ),
            {"pid": int(period_id), "uid": int(uid), "now": now_db},
        )


def _apply_idle_period_effect(
    conn: Connection,
    season_id: int,
    *,
    cleared_player_ids: set[int],
    now_db: str,
) -> tuple[dict[str, Any] | None, str]:
    """Apply captain changes to the current period when it is still ``idle``.

    Non-idle periods keep their current seat order (deferred to next period).
    """
    period = _latest_period_row(conn, season_id)
    if period is None:
        return None, "no_period"
    period_id = int(period["id"])
    if period["status"] != "idle":
        return (
            {
                "id": period_id,
                "period_no": int(period["period_no"]),
                "status": period["status"],
                "effect": "deferred_to_next_period",
            },
            "deferred_to_next_period",
        )
    _clear_presence_for_ids(conn, period_id, cleared_player_ids, now_db)
    period_service.recompute_seats(conn, period_id, int(season_id), now_db)
    return (
        {
            "id": period_id,
            "period_no": int(period["period_no"]),
            "status": "idle",
            "effect": "applied",
        },
        "applied",
    )


def _preview_candidate_period_effect(
    conn: Connection, season_id: int
) -> tuple[dict[str, Any] | None, str]:
    """Period summary/effect for a backfilled substitute (before mutations)."""
    period = _latest_period_row(conn, season_id)
    if period is None:
        return None, "no_period"
    status = period["status"]
    effect = "applied" if status == "idle" else "deferred_to_next_period"
    return (
        {
            "id": int(period["id"]),
            "period_no": int(period["period_no"]),
            "status": status,
            "effect": effect,
        },
        effect,
    )


def _clear_decline_presence(
    conn: Connection,
    season_id: int,
    player_id: int,
    now_db: str,
) -> None:
    """Clear a declining substitute's presence without changing seats identity.

    Idle/boarding recalculate ``period_captains``; drafting and later are
    irrelevant.  Call this *after* the decline audit row is written so
    boarding recalc can roll back the deferred captain change to the launch
    identity.
    """
    period = _latest_period_row(conn, season_id)
    if period is None:
        return
    status = period["status"]
    if status not in ("idle", "boarding"):
        return
    period_id = int(period["id"])
    _clear_presence_for_ids(conn, period_id, {int(player_id)}, now_db)
    period_service.recompute_seats(conn, period_id, int(season_id), now_db)


def _period_snapshot_without_change(
    conn: Connection, season: dict[str, Any], season_id: int
) -> tuple[dict[str, Any] | None, str]:
    period = _latest_period_row(conn, season_id)
    if period is None:
        return None, "no_period"
    effect = (
        "frozen"
        if season.get("status") in ("ended_early", "finished")
        else "unchanged"
    )
    return (
        {
            "id": int(period["id"]),
            "period_no": int(period["period_no"]),
            "status": period["status"],
            "effect": effect,
        },
        effect,
    )


def _require_captain_change_stage(season: dict[str, Any], action_label: str) -> None:
    status = season.get("status")
    if status == "ended_early":
        raise _error(409, f"赛季已提前结束，不能{action_label}", "state_conflict")
    if status == "finished":
        raise _error(409, f"赛季已结束，不能{action_label}", "state_conflict")
    if status not in _CAPTAIN_STAGE_STATUSES:
        raise _error(409, f"当前阶段不能{action_label}", "state_conflict")


def withdraw_captain(
    conn: Connection,
    player_id: Any,
    reason: Any = "",
    *,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """``POST /api/ops/season/captains/{player_id}/withdraw`` (FR-3.10).

    Same transaction: mark captain withdrawn, book 临阵脱逃 −7 on the
    ``pokemon`` track, promote the next ranking substitute (``substitute``) and
    reseed the 4 active captains by MMR asc + lot; no substitute left ->
    ``ended_early`` (freezing the current period / draft state via season
    status).  Repeated calls are idempotent.
    """
    now, now_db = _now_pair(now_ms)
    season = _load_season_plain(conn, for_update=True)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    season_id = int(season["id"])
    status = season.get("status")

    pid = _coerce_player_id(player_id)
    if pid is None:
        raise _error(400, "玩家 ID 不合法", "validation_error")
    player = _player_basic(conn, pid)
    if player is None:
        raise _error(404, "玩家不存在", "not_found")
    reason_text = _clean_reason(reason, label="原因")

    row = _season_captain_row(conn, season_id, pid)
    penalty_note = "话事人弃权/退出" + (
        f"：{reason_text}" if reason_text else ""
    )
    if row is not None and row["status"] == "withdrawn":
        penalty = _book_linzhentaotao_penalty(
            conn,
            season_id=season_id,
            player_id=pid,
            board="pokemon",
            note=penalty_note,
            now_db=now_db,
        )
        period_summary, effect = _period_snapshot_without_change(
            conn, season, season_id
        )
        return {
            "ok": True,
            "season_id": season_id,
            "season_status": status,
            "season_status_after": status,
            "player_id": pid,
            "nickname": player.get("nickname"),
            "withdrawn": True,
            "already_withdrawn": True,
            "withdrawn_at": row.get("withdrawn_at"),
            "reason": reason_text,
            "penalty": penalty,
            "substitute": None,
            "captains": _active_captains(conn, season_id),
            "seeds_rescheduled": False,
            "seed_order": None,
            "seed_lots": {},
            "current_period": period_summary,
            "current_period_effect": effect,
            "ended_early": status == "ended_early",
            "ended_at": season.get("ended_at"),
            "ended_reason": season.get("ended_reason"),
            "now_ms": now,
        }

    _require_captain_change_stage(season, "登记话事人弃权/退出")
    if row is None:
        raise _error(409, "该玩家不是在任话事人", "state_conflict")

    updated = conn.execute(
        text(
            "UPDATE season_captains "
            "   SET status = 'withdrawn', withdrawn_at = :withdrawn_at "
            " WHERE id = :rid AND status = 'active'"
        ),
        {"withdrawn_at": now_db, "rid": int(row["id"])},
    )
    if int(getattr(updated, "rowcount", 0) or 0) != 1:
        raise _error(409, "话事人状态已变化，请刷新后重试", "state_conflict")

    penalty = _book_linzhentaotao_penalty(
        conn,
        season_id=season_id,
        player_id=pid,
        board="pokemon",
        note=penalty_note,
        now_db=now_db,
    )

    candidate = _next_substitute(conn, season_id)
    promoted: dict[str, Any] | None = None
    seeds_info: dict[str, Any] | None = None
    ended_early = False
    ended_info: dict[str, Any] | None = None
    if candidate is not None:
        promoted, seeds_info = _promote_substitute_and_reseed(
            conn, season_id=season_id, candidate=candidate, now_db=now_db
        )
        period_summary, effect = _apply_idle_period_effect(
            conn, season_id, cleared_player_ids={pid}, now_db=now_db
        )
        season_status_after = status
    else:
        end_reason = "话事人弃权/退出且候补用尽，赛季提前结束"
        ended_info = season_service.end_season(
            conn, reason=end_reason, now_ms=now
        )
        ended_early = True
        season_status_after = ended_info["status"]
        period = _latest_period_row(conn, season_id)
        if period is None:
            period_summary, effect = None, "no_period"
        else:
            period_summary, effect = (
                {
                    "id": int(period["id"]),
                    "period_no": int(period["period_no"]),
                    "status": period["status"],
                    "effect": "frozen",
                },
                "frozen",
            )

    active = _active_captains(conn, season_id)
    audit_payload: dict[str, Any] = {
        "season_id": season_id,
        "season_status_after": season_status_after,
        "player_id": pid,
        "nickname": player.get("nickname"),
        "reason": reason_text,
        "withdrawn_at": now_db,
        "seed_no_before": int(row["seed_no"]),
        "elected_via_before": row.get("elected_via"),
        "penalty": {
            "event_key": penalty["event_key"],
            "title_code": penalty["title_code"],
            "delta": penalty["delta"],
            "board": penalty["board"],
            "inserted": penalty["inserted"],
            "already_exists": penalty["already_exists"],
            "ledger_id": penalty["ledger_id"],
        },
        "promoted_player_id": (
            int(promoted["player_id"]) if promoted is not None else None
        ),
        "promoted_rank": promoted.get("rank") if promoted is not None else None,
        "seeds_rescheduled": seeds_info is not None,
        "seed_order": (
            seeds_info["seed_order"] if seeds_info is not None else None
        ),
        "seed_lots": seeds_info["seed_lots"] if seeds_info is not None else {},
        "current_period": period_summary,
        "current_period_effect": effect,
        "ended_early": ended_early,
        "ended_at": (
            ended_info.get("ended_at") if ended_info is not None else None
        ),
        "ended_reason": (
            ended_info.get("ended_reason") if ended_info is not None else None
        ),
    }
    audit.write_audit(
        conn,
        "ops",
        None,
        "ops.captain_withdraw",
        "player",
        pid,
        payload=audit_payload,
        created_at=now_db,
    )

    return {
        "ok": True,
        "season_id": season_id,
        "season_status": season_status_after,
        "season_status_after": season_status_after,
        "player_id": pid,
        "nickname": player.get("nickname"),
        "withdrawn": True,
        "already_withdrawn": False,
        "withdrawn_at": now_db,
        "reason": reason_text,
        "penalty": penalty,
        "substitute": promoted,
        "captains": active,
        "seeds_rescheduled": seeds_info is not None,
        "seed_order": seeds_info["seed_order"] if seeds_info is not None else None,
        "seed_no": seeds_info["seed_no"] if seeds_info is not None else {},
        "seed_lots": seeds_info["seed_lots"] if seeds_info is not None else {},
        "current_period": period_summary,
        "current_period_effect": effect,
        "ended_early": ended_early,
        "ended_at": ended_info.get("ended_at") if ended_info is not None else None,
        "ended_reason": (
            ended_info.get("ended_reason") if ended_info is not None else None
        ),
        "now_ms": now,
    }


def decline_captain(
    conn: Connection,
    player_id: Any,
    reason: Any = "",
    *,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """``POST /api/ops/season/captains/{player_id}/decline`` (FR-3.10).

    Registers a called substitute refusing the seat: write ``captain_declines``
    + 临阵脱逃 −7 (``board='pokemon'``), remove them from active if they had
    already been promoted (``elected_via='substitute'``), then promote the next
    ranking substitute; exhausted -> ``ended_early``.  Repeated calls return the
    stored decline without side effects.
    """
    now, now_db = _now_pair(now_ms)
    season = _load_season_plain(conn, for_update=True)
    if season is None:
        raise _error(409, "赛季尚未初始化", "state_conflict")
    season_id = int(season["id"])
    status = season.get("status")

    pid = _coerce_player_id(player_id)
    if pid is None:
        raise _error(400, "玩家 ID 不合法", "validation_error")
    player = _player_basic(conn, pid)
    if player is None:
        raise _error(404, "玩家不存在", "not_found")
    reason_text = _clean_reason(reason, label="原因")

    existing_decline = conn.execute(
        text(
            "SELECT id, reason, created_at FROM captain_declines "
            " WHERE season_id = :sid AND player_id = :pid"
        ),
        {"sid": season_id, "pid": pid},
    ).mappings().first()
    penalty_note_base = "候补拒绝递补"
    if existing_decline is not None:
        stored_reason = existing_decline.get("reason") or ""
        penalty = _book_linzhentaotao_penalty(
            conn,
            season_id=season_id,
            player_id=pid,
            board="pokemon",
            note=penalty_note_base + (f"：{stored_reason}" if stored_reason else ""),
            now_db=now_db,
        )
        period_summary, effect = _period_snapshot_without_change(
            conn, season, season_id
        )
        return {
            "ok": True,
            "season_id": season_id,
            "season_status": status,
            "season_status_after": status,
            "player_id": pid,
            "nickname": player.get("nickname"),
            "declined": True,
            "already_declined": True,
            "declined_at": existing_decline.get("created_at"),
            "reason": stored_reason,
            "removed_active": False,
            "penalty": penalty,
            "substitute": None,
            "captains": _active_captains(conn, season_id),
            "seeds_rescheduled": False,
            "seed_order": None,
            "seed_lots": {},
            "current_period": period_summary,
            "current_period_effect": effect,
            "ended_early": status == "ended_early",
            "ended_at": season.get("ended_at"),
            "ended_reason": season.get("ended_reason"),
            "now_ms": now,
        }

    _require_captain_change_stage(season, "登记候补拒绝递补")

    row = _season_captain_row(conn, season_id, pid)
    ranking_entries = _ranking_substitute_entries(conn, season_id)
    is_ranking_substitute = any(
        int(entry["player_id"]) == pid for entry in ranking_entries
    )
    active_ids_before = _active_captain_ids(conn, season_id)

    removed_active = False
    if row is not None:
        if row.get("status") == "active":
            if row.get("elected_via") != "substitute":
                raise _error(
                    409,
                    "该玩家是在任正式话事人，请登记话事人弃权/退出",
                    "state_conflict",
                )
            # Active substitute refusing the seat they were called to fill.
            removed_active = True
        else:
            raise _error(
                409, "该玩家已不是在任话事人或候补话事人", "state_conflict"
            )
    else:
        if not is_ranking_substitute:
            raise _error(409, "该玩家不是候补话事人", "state_conflict")
        if player.get("status") not in ("registered", "active") or player.get(
            "anonymized_at"
        ) is not None:
            raise _error(409, "该玩家不是有效候补话事人", "state_conflict")

    conn.execute(
        text(
            "INSERT INTO captain_declines (season_id, player_id, reason, created_at) "
            "VALUES (:sid, :pid, :reason, :created_at) "
            "ON CONFLICT(season_id, player_id) DO NOTHING"
        ),
        {
            "sid": season_id,
            "pid": pid,
            "reason": reason_text,
            "created_at": now_db,
        },
    )
    if removed_active:
        updated = conn.execute(
            text(
                "UPDATE season_captains "
                "   SET status = 'withdrawn', withdrawn_at = :withdrawn_at "
                " WHERE season_id = :sid AND player_id = :pid "
                "   AND status = 'active' AND elected_via = 'substitute'"
            ),
            {"sid": season_id, "pid": pid, "withdrawn_at": now_db},
        )
        if int(getattr(updated, "rowcount", 0) or 0) != 1:
            raise _error(409, "话事人状态已变化，请刷新后重试", "state_conflict")

    penalty = _book_linzhentaotao_penalty(
        conn,
        season_id=season_id,
        player_id=pid,
        board="pokemon",
        note=penalty_note_base + (f"：{reason_text}" if reason_text else ""),
        now_db=now_db,
    )

    vacancy_after = removed_active or len(active_ids_before) < _CAPTAIN_SLOTS
    candidate = _next_substitute(conn, season_id) if vacancy_after else None
    promoted: dict[str, Any] | None = None
    seeds_info: dict[str, Any] | None = None
    ended_early = False
    ended_info: dict[str, Any] | None = None
    season_status_after = status
    apply_decline_presence = False
    if not vacancy_after:
        # Proactive refusal / withdrawal by a bench substitute while all four
        # seats are still filled: record the decline + penalty, no backfill.
        # Still drop them from the current period's attendance/seats.
        period_summary, effect = _period_snapshot_without_change(
            conn, season, season_id
        )
        apply_decline_presence = True
    elif candidate is not None:
        promoted, seeds_info = _promote_substitute_and_reseed(
            conn, season_id=season_id, candidate=candidate, now_db=now_db
        )
        period_summary, effect = _preview_candidate_period_effect(conn, season_id)
        apply_decline_presence = True
    else:
        end_reason = "候补拒绝递补且候补用尽，赛季提前结束"
        ended_info = season_service.end_season(
            conn, reason=end_reason, now_ms=now
        )
        ended_early = True
        season_status_after = ended_info["status"]
        period = _latest_period_row(conn, season_id)
        if period is None:
            period_summary, effect = None, "no_period"
        else:
            period_summary, effect = (
                {
                    "id": int(period["id"]),
                    "period_no": int(period["period_no"]),
                    "status": period["status"],
                    "effect": "frozen",
                },
                "frozen",
            )
        apply_decline_presence = True

    active = _active_captains(conn, season_id)
    audit_payload: dict[str, Any] = {
        "season_id": season_id,
        "season_status_after": season_status_after,
        "player_id": pid,
        "nickname": player.get("nickname"),
        "reason": reason_text,
        "declined_at": now_db,
        "seed_no_before": int(row["seed_no"]) if row is not None else None,
        "elected_via_before": (
            row.get("elected_via") if row is not None else None
        ),
        "removed_active": removed_active,
        "vacancy_open": vacancy_after,
        "penalty": {
            "event_key": penalty["event_key"],
            "title_code": penalty["title_code"],
            "delta": penalty["delta"],
            "board": penalty["board"],
            "inserted": penalty["inserted"],
            "already_exists": penalty["already_exists"],
            "ledger_id": penalty["ledger_id"],
        },
        "promoted_player_id": (
            int(promoted["player_id"]) if promoted is not None else None
        ),
        "promoted_rank": promoted.get("rank") if promoted is not None else None,
        "seeds_rescheduled": seeds_info is not None,
        "seed_order": (
            seeds_info["seed_order"] if seeds_info is not None else None
        ),
        "seed_lots": seeds_info["seed_lots"] if seeds_info is not None else {},
        "current_period": period_summary,
        "current_period_effect": effect,
        "ended_early": ended_early,
        "ended_at": (
            ended_info.get("ended_at") if ended_info is not None else None
        ),
        "ended_reason": (
            ended_info.get("ended_reason") if ended_info is not None else None
        ),
    }
    audit.write_audit(
        conn,
        "ops",
        None,
        "ops.captain_decline",
        "player",
        pid,
        payload=audit_payload,
        created_at=now_db,
    )
    if apply_decline_presence:
        # Recalc after the audit is visible so boarding recompute reflects the
        # launch identity (with this deferred change rolled back).
        _clear_decline_presence(conn, season_id, pid, now_db)

    return {
        "ok": True,
        "season_id": season_id,
        "season_status": season_status_after,
        "season_status_after": season_status_after,
        "player_id": pid,
        "nickname": player.get("nickname"),
        "declined": True,
        "already_declined": False,
        "declined_at": now_db,
        "reason": reason_text,
        "removed_active": removed_active,
        "vacancy_open": vacancy_after,
        "penalty": penalty,
        "substitute": promoted,
        "captains": active,
        "seeds_rescheduled": seeds_info is not None,
        "seed_order": seeds_info["seed_order"] if seeds_info is not None else None,
        "seed_no": seeds_info["seed_no"] if seeds_info is not None else {},
        "seed_lots": seeds_info["seed_lots"] if seeds_info is not None else {},
        "current_period": period_summary,
        "current_period_effect": effect,
        "ended_early": ended_early,
        "ended_at": ended_info.get("ended_at") if ended_info is not None else None,
        "ended_reason": (
            ended_info.get("ended_reason") if ended_info is not None else None
        ),
        "now_ms": now,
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
