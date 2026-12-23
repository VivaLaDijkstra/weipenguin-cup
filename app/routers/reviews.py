"""Phase 1-B player-facing routes: score disputes, appeals, player reports
and respondent statements.

Endpoints (all JSON except the multipart request bodies):

- ``POST /api/score-disputes`` — submit a score dispute with a jpg/png
  screenshot (<= 2MB).  Only during ``score_public`` while
  ``now < score_lock_at``.  The screenshot is sent to the vision service
  (:mod:`app.services.vision`); the outcome is ``pending_confirm`` (nickname
  matches, MMR differs — **MMR is never changed here**), ``auto_rejected``
  (nickname matches, MMR equals the public value), or ``pending_manual``
  (low confidence, nickname mismatch, unclear, or vision unavailable).
  Response: ``{"ok", "id", "status", "extracted"}``.
- ``GET /api/score-disputes/mine`` — disputes I submitted: ``{"items": [...]}``.
- ``POST /api/score-disputes/{dispute_id}/appeal`` — disputee appeals once
  (optional note + jpg/png <= 2MB); ``status -> appealed``.
- ``POST /api/player-reports`` — report a player (``smurf`` /
  ``impersonation`` / ``other``, required note <= 200 chars, optional image).
  Never calls the vision model; always ``pending_manual``.  Response:
  ``{"ok", "id", "status": "pending_manual"}``.
- ``GET /api/player-reports/mine`` — reports I submitted: ``{"items": [...]}``.
- ``POST /api/player-reports/{report_id}/statement`` — reported player's
  one-time statement (optional note + image); does not reveal the reporter.

Rules enforced on submissions: only registered/active non-anonymized players
(``require_player``), cannot target self, at most 3 submissions per player
per calendar day (Asia/Shanghai), and only the first submission against the
same target per day is accepted (both overflow cases -> 429).

Privacy: image bytes are stored only in DB BLOB columns and are never
returned by these endpoints; reporter identity is never exposed to the
reported player; list endpoints only return rows the caller owns.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import clock, config, db, session
from app.services import audit, players, season as season_service, vision

router = APIRouter(tags=["reviews"])

MAX_IMAGE_BYTES = 2 * 1024 * 1024
MAX_NOTE_LEN = 200
MAX_DAILY_SUBMISSIONS = 3
REPORT_KINDS = frozenset({"smurf", "impersonation", "other"})
APPEALABLE_DISPUTE_STATUSES = frozenset({"pending_confirm", "pending_manual"})
PENDING_REPORT_STATUS = "pending_manual"

#: Asia/Shanghai has no DST; a fixed +08:00 offset defines the calendar day
#: used for "每天/同日" quotas (storage stays UTC).
APP_TZ = timezone(timedelta(hours=8))

_PLAYER_ID_RE = re.compile(r"[0-9]+")
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


class _WindowClosed(Exception):
    """Raised inside a write transaction when ``score_lock_at`` just passed."""

    def __init__(self, season_id: int) -> None:
        super().__init__(str(season_id))
        self.season_id = season_id


def _error(status_code: int, detail: str, code: str) -> HTTPException:
    return HTTPException(status_code=status_code, detail={"detail": detail, "code": code})


# ---------------------------------------------------------------------------
# Time / season-window helpers
# ---------------------------------------------------------------------------


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _utc_text(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def _day_bounds(now_ms: int) -> tuple[str, str]:
    """UTC text bounds ``[start, end)`` of the Asia/Shanghai day containing ``now_ms``."""
    now_utc = datetime.fromtimestamp(int(now_ms) / 1000.0, tz=timezone.utc)
    local = now_utc.astimezone(APP_TZ)
    start_local = local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return (
        _utc_text(start_local.astimezone(timezone.utc)),
        _utc_text(end_local.astimezone(timezone.utc)),
    )


def _within_public_window(season: dict[str, Any], now_db: str) -> bool:
    lock_at = _parse_time(season.get("score_lock_at"))
    now_dt = _parse_time(now_db)
    if lock_at is None or now_dt is None:
        return False
    return now_dt < lock_at


def _expire_score_public(season_id: int) -> None:
    """Lazily persist ``score_public -> score_locked`` once ``score_lock_at`` passed."""
    with db.write_connect() as wconn:
        result = wconn.execute(
            text(
                "UPDATE seasons SET status = 'score_locked' "
                " WHERE id = :season_id AND status = 'score_public'"
            ),
            {"season_id": season_id},
        )
        if result.rowcount:
            audit.write_audit(
                wconn,
                "system",
                None,
                "score_lock_auto",
                "season",
                season_id,
                {"reason": "score_lock_at reached"},
            )


def _require_open_period(conn: Connection) -> dict[str, Any]:
    """Require ``score_public`` with ``now < score_lock_at``; lazily lock if due."""
    season = players.latest_season(conn)
    if not season or season.get("status") != "score_public":
        raise _error(409, "当前不在分数公示期", "state_conflict")
    now_db = clock.db_now()
    if not _within_public_window(season, now_db):
        _expire_score_public(int(season["id"]))
        raise _error(409, "公示期已结束，分数已锁定", "state_conflict")
    return season


def _assert_open_in_tx(conn: Connection, now_db: str) -> dict[str, Any]:
    """Re-check the public window under the write lock (raises _WindowClosed)."""
    season = players.latest_season(conn)
    if not season or season.get("status") != "score_public":
        raise _error(409, "当前不在分数公示期", "state_conflict")
    if not _within_public_window(season, now_db):
        raise _WindowClosed(int(season["id"]))
    return season


def _now_ms_from_db(now_db: str) -> int:
    parsed = _parse_time(now_db)
    if parsed is None:
        return clock.now_ms()
    return int(parsed.timestamp() * 1000)


def _require_new_feedback_period(conn: Connection) -> dict[str, Any]:
    """New disputes/reports: public window AND before min(close+24h, lock)."""
    season = _require_open_period(conn)
    if not season_service.is_new_feedback_open(season, clock.now_ms()):
        raise _error(409, "公示期已结束，只处理已提交的异议和举报", "state_conflict")
    return season


def _assert_new_feedback_in_tx(conn: Connection, now_db: str) -> dict[str, Any]:
    """Re-check new-feedback cutoff under the write lock."""
    season = _assert_open_in_tx(conn, now_db)
    if not season_service.is_new_feedback_open(season, _now_ms_from_db(now_db)):
        raise _error(409, "公示期已结束，只处理已提交的异议和举报", "state_conflict")
    return season


# ---------------------------------------------------------------------------
# Input validation helpers
# ---------------------------------------------------------------------------


def _parse_player_id(raw: Any) -> int:
    if isinstance(raw, bool) or raw is None:
        raise _error(400, "请选择目标玩家", "validation_error")
    if isinstance(raw, int):
        value = raw
    elif isinstance(raw, str) and _PLAYER_ID_RE.fullmatch(raw.strip()):
        value = int(raw.strip())
    else:
        raise _error(400, "目标玩家参数不合法", "validation_error")
    if value <= 0:
        raise _error(400, "目标玩家参数不合法", "validation_error")
    return value


def _clean_kind(raw: Any) -> str:
    if not isinstance(raw, str):
        raise _error(400, "请选择举报类型", "validation_error")
    kind = raw.strip()
    if kind not in REPORT_KINDS:
        raise _error(400, "举报类型不合法", "validation_error")
    return kind


def _clean_note(raw: Any, *, required: bool, label: str) -> str | None:
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        raise _error(400, f"{label}格式不正确", "validation_error")
    note = players.clean(raw)
    if required and not note:
        raise _error(400, f"请填写{label}", "validation_error")
    if len(note) > MAX_NOTE_LEN:
        raise _error(400, f"{label}最多 {MAX_NOTE_LEN} 字", "validation_error")
    return note or None


def _sniff_image_mime(data: bytes) -> str | None:
    if data.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    if data.startswith(_PNG_MAGIC):
        return "image/png"
    return None


def _read_image(
    upload: UploadFile | None, *, required: bool, missing_message: str
) -> tuple[str | None, bytes | None]:
    """Validate an uploaded screenshot by magic bytes; returns (mime, bytes)."""
    if upload is None:
        if required:
            raise _error(400, missing_message, "validation_error")
        return None, None
    try:
        upload.file.seek(0)
        data = upload.file.read(MAX_IMAGE_BYTES + 1)
    except Exception:
        raise _error(400, "图片读取失败", "validation_error")
    if not isinstance(data, bytes):
        raise _error(400, "图片格式不正确", "validation_error")
    if len(data) == 0:
        raise _error(400, "图片不能为空", "validation_error")
    if len(data) > MAX_IMAGE_BYTES:
        raise _error(413, "图片不能超过 2MB", "payload_too_large")
    mime = _sniff_image_mime(data)
    if mime is None:
        raise _error(400, "仅支持 jpg/png 图片", "validation_error")
    return mime, data


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _load_target_player(conn: Connection, target_id: int) -> dict[str, Any]:
    row = conn.execute(
        text(
            "SELECT id, nickname, mmr, status, anonymized_at "
            "  FROM players WHERE id = :player_id"
        ),
        {"player_id": target_id},
    ).mappings().first()
    if (
        row is None
        or row.get("status") not in ("registered", "active")
        or row.get("anonymized_at") not in (None, "")
    ):
        raise _error(400, "目标玩家不存在或不可选", "validation_error")
    return dict(row)


def _lock_submitter(conn: Connection, player_id: int) -> None:
    """Serialize same-submitter submissions (PG row lock; SQLite already locked)."""
    if db.is_postgres(conn):
        conn.execute(
            text("SELECT id FROM players WHERE id = :player_id FOR UPDATE"),
            {"player_id": int(player_id)},
        )


def _count_today(
    conn: Connection,
    table: str,
    *,
    season_id: int,
    submitter_id: int,
    day_start: str,
    day_end: str,
    target_id: int | None = None,
) -> int:
    # ``table`` is one of the two internal constants below, never user input.
    assert table in ("score_disputes", "player_reports")
    clauses = [
        "season_id = :season_id",
        "submitted_by = :submitter_id",
        "created_at >= :day_start",
        "created_at < :day_end",
    ]
    params: dict[str, Any] = {
        "season_id": season_id,
        "submitter_id": submitter_id,
        "day_start": day_start,
        "day_end": day_end,
    }
    if target_id is not None:
        clauses.append("target_player_id = :target_id")
        params["target_id"] = target_id
    count = conn.execute(
        text(f"SELECT COUNT(*) FROM {table} WHERE {' AND '.join(clauses)}"),
        params,
    ).scalar_one()
    return int(count)


def _enforce_submission_limits(
    conn: Connection,
    table: str,
    *,
    season_id: int,
    submitter_id: int,
    target_id: int,
    now_ms: int,
) -> None:
    """Reject when the submitter already targeted this player today or hit 3/day."""
    day_start, day_end = _day_bounds(now_ms)
    if (
        _count_today(
            conn,
            table,
            season_id=season_id,
            submitter_id=submitter_id,
            day_start=day_start,
            day_end=day_end,
            target_id=target_id,
        )
        > 0
    ):
        raise _error(
            429,
            "今天已对该玩家提交过，同一目标每天只受理第一条",
            "rate_limited",
        )
    if (
        _count_today(
            conn,
            table,
            season_id=season_id,
            submitter_id=submitter_id,
            day_start=day_start,
            day_end=day_end,
        )
        >= MAX_DAILY_SUBMISSIONS
    ):
        raise _error(429, f"每天最多提交 {MAX_DAILY_SUBMISSIONS} 条", "rate_limited")


def _narrow_extraction(raw: Any) -> dict[str, Any] | None:
    """Keep only validated ``{nickname, mmr, confidence}`` from vision output."""
    if not isinstance(raw, dict):
        return None
    nickname = raw.get("nickname")
    mmr = raw.get("mmr")
    confidence = raw.get("confidence")
    if not isinstance(nickname, str) or not nickname.strip():
        return None
    if isinstance(mmr, bool):
        return None
    if isinstance(mmr, int):
        mmr_value = mmr
    elif isinstance(mmr, float) and math.isfinite(mmr) and mmr.is_integer():
        mmr_value = int(mmr)
    else:
        return None
    if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
        return None
    conf_value = float(confidence)
    if not math.isfinite(conf_value) or conf_value < 0.0 or conf_value > 1.0:
        return None
    return {
        "nickname": nickname.strip(),
        "mmr": mmr_value,
        "confidence": conf_value,
    }


def _classify_extraction(
    extracted: dict[str, Any] | None,
    target: dict[str, Any],
    confidence_threshold: float,
) -> str:
    """Decide dispute status; never mutates the target's MMR."""
    if extracted is None:
        return "pending_manual"
    if float(extracted["confidence"]) < confidence_threshold:
        return "pending_manual"
    if players.clean(str(extracted["nickname"])) != players.clean(str(target["nickname"])):
        return "pending_manual"
    target_mmr = target.get("mmr")
    if target_mmr is None:
        return "pending_manual"
    if int(extracted["mmr"]) == int(target_mmr):
        return "auto_rejected"
    return "pending_confirm"


def _decode_extracted(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, str) or not raw:
        return None
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


# ---------------------------------------------------------------------------
# Session sliding renewal helpers (write endpoints only)
# ---------------------------------------------------------------------------


def _renew_token_in_tx(
    conn: Connection, request: Request, player: dict[str, Any], now_ms: int
) -> str | None:
    """Extend the session when its remaining TTL < 3 days; returns token if renewed."""
    token = request.cookies.get(session.PLAYER_SESSION_COOKIE)
    if not token:
        return None
    expires_at = int(player.get("session_expires_at") or 0)
    remaining = expires_at - (now_ms // 1000)
    if 0 < remaining < session.PLAYER_SESSION_RENEW_WINDOW_SECONDS:
        session.touch_player_session(conn, token, now_ms=now_ms)
        return token
    return None


def _apply_renewal(response: Response, token: str | None) -> None:
    if token:
        session.set_session_cookie(
            response,
            session.PLAYER_SESSION_COOKIE,
            token,
            session.PLAYER_SESSION_TTL_SECONDS,
        )


# ---------------------------------------------------------------------------
# POST /api/score-disputes
# ---------------------------------------------------------------------------


@router.post("/api/score-disputes")
def post_score_dispute(
    request: Request,
    response: Response,
    target_player_id: str | None = Form(None),
    note: str | None = Form(None),
    image: UploadFile | None = File(None),
) -> dict[str, Any]:
    """Submit a score dispute (vision-assisted) without modifying any MMR."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    with db.connect() as conn:
        player = session.require_player(conn, request)
        season = _require_new_feedback_period(conn)
        target_id = _parse_player_id(target_player_id)
        note_value = _clean_note(note, required=False, label="备注")
        image_mime, image_bytes = _read_image(
            image, required=True, missing_message="请上传天梯分截图"
        )
        assert image_mime is not None and image_bytes is not None
        if target_id == int(player["id"]):
            raise _error(400, "不能对自己的分数提出异议", "validation_error")
        _load_target_player(conn, target_id)
        _enforce_submission_limits(
            conn,
            "score_disputes",
            season_id=int(season["id"]),
            submitter_id=int(player["id"]),
            target_id=target_id,
            now_ms=now_ms,
        )

    # External call outside any DB transaction/lock.
    extracted = _narrow_extraction(vision.extract_score(image_bytes, image_mime))
    cfg = config.vision_config()
    model_name = cfg.model if extracted is not None else None
    extracted_json = (
        json.dumps(extracted, ensure_ascii=False) if extracted is not None else None
    )
    confidence = float(extracted["confidence"]) if extracted is not None else None

    renew_token: str | None = None
    with db.connect() as conn:
        try:
            with db.write_tx(conn):
                renew_token = _renew_token_in_tx(conn, request, player, now_ms)
                _lock_submitter(conn, int(player["id"]))
                now_db = clock.db_now()
                season_locked = _assert_new_feedback_in_tx(conn, now_db)
                fresh_target = _load_target_player(conn, target_id)
                _enforce_submission_limits(
                    conn,
                    "score_disputes",
                    season_id=int(season_locked["id"]),
                    submitter_id=int(player["id"]),
                    target_id=target_id,
                    now_ms=now_ms,
                )
                status = _classify_extraction(
                    extracted, fresh_target, cfg.confidence_threshold
                )
                dispute_id = int(
                    conn.execute(
                        text(
                            "INSERT INTO score_disputes "
                            "  (season_id, target_player_id, submitted_by, image_mime, image_bytes, "
                            "   note, status, model, extracted, confidence, created_at) "
                            "VALUES (:season_id, :target_player_id, :submitted_by, :image_mime, "
                            "        :image_bytes, :note, :status, :model, :extracted, :confidence, "
                            "        :created_at) "
                            "RETURNING id"
                        ),
                        {
                            "season_id": int(season_locked["id"]),
                            "target_player_id": target_id,
                            "submitted_by": int(player["id"]),
                            "image_mime": image_mime,
                            "image_bytes": image_bytes,
                            "note": note_value,
                            "status": status,
                            "model": model_name,
                            "extracted": extracted_json,
                            "confidence": confidence,
                            "created_at": now_db,
                        },
                    ).scalar_one()
                )
                audit.write_audit(
                    conn,
                    "player",
                    int(player["id"]),
                    "score_dispute_submit",
                    "score_dispute",
                    dispute_id,
                    {
                        "target_player_id": target_id,
                        "status": status,
                        "confidence": confidence,
                        "model": model_name,
                    },
                )
        except _WindowClosed as exc:
            _expire_score_public(exc.season_id)
            raise _error(409, "公示期已结束，分数已锁定", "state_conflict")

    _apply_renewal(response, renew_token)
    return {
        "ok": True,
        "id": dispute_id,
        "status": status,
        "extracted": extracted,
    }


# ---------------------------------------------------------------------------
# GET /api/score-disputes/mine
# ---------------------------------------------------------------------------


def _serialize_my_dispute(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "target_player_id": row["target_player_id"],
        "target_nickname": row.get("target_nickname"),
        "status": row["status"],
        "note": row.get("note"),
        "extracted": _decode_extracted(row.get("extracted")),
        "confidence": row.get("confidence"),
        "created_at": row["created_at"],
        "resolved_at": row.get("resolved_at"),
        "resolution_reason": row.get("resolution_reason"),
        "has_image": row.get("image_mime") is not None,
    }


@router.get("/api/score-disputes/mine")
def get_my_score_disputes(request: Request) -> dict[str, Any]:
    """Disputes submitted by the logged-in player (never image bytes)."""
    with db.connect() as conn:
        player = session.require_player(conn, request)
        season = players.latest_season(conn)
        if season is None:
            return {"items": []}
        rows = conn.execute(
            text(
                "SELECT d.id, d.target_player_id, p.nickname AS target_nickname, "
                "       d.status, d.note, d.extracted, d.confidence, d.created_at, "
                "       d.resolved_at, d.resolution_reason, d.image_mime "
                "  FROM score_disputes d "
                "  LEFT JOIN players p ON p.id = d.target_player_id "
                " WHERE d.season_id = :season_id AND d.submitted_by = :player_id "
                " ORDER BY d.created_at DESC, d.id DESC"
            ),
            {"season_id": int(season["id"]), "player_id": int(player["id"])},
        ).mappings().all()
    return {"items": [_serialize_my_dispute(dict(row)) for row in rows]}


# ---------------------------------------------------------------------------
# POST /api/score-disputes/{dispute_id}/appeal
# ---------------------------------------------------------------------------


@router.post("/api/score-disputes/{dispute_id}/appeal")
def post_score_dispute_appeal(
    dispute_id: int,
    request: Request,
    response: Response,
    note: str | None = Form(None),
    image: UploadFile | None = File(None),
) -> dict[str, Any]:
    """Disputee appeals once during ``score_public`` -> status ``appealed``."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    renew_token: str | None = None
    with db.connect() as conn:
        player = session.require_player(conn, request)
        season = _require_open_period(conn)
        note_value = _clean_note(note, required=False, label="申诉说明")
        image_mime, image_bytes = _read_image(
            image, required=False, missing_message=""
        )

        def _load_row() -> dict[str, Any]:
            row = conn.execute(
                text(
                    "SELECT id, target_player_id, status, appealed_at "
                    "  FROM score_disputes "
                    " WHERE id = :dispute_id AND season_id = :season_id"
                ),
                {"dispute_id": dispute_id, "season_id": int(season["id"])},
            ).mappings().first()
            if row is None:
                raise _error(404, "异议不存在", "not_found")
            return dict(row)

        row = _load_row()
        if int(row["target_player_id"]) != int(player["id"]):
            raise _error(409, "只有被异议者本人可以申诉", "state_conflict")
        if row.get("appealed_at") is not None or row["status"] == "appealed":
            raise _error(409, "该异议已申诉过", "state_conflict")
        if row["status"] not in APPEALABLE_DISPUTE_STATUSES:
            raise _error(409, "该异议当前状态不可申诉", "state_conflict")

        try:
            with db.write_tx(conn):
                renew_token = _renew_token_in_tx(conn, request, player, now_ms)
                _lock_submitter(conn, int(player["id"]))
                now_db = clock.db_now()
                season_locked = _assert_open_in_tx(conn, now_db)
                row2 = conn.execute(
                    text(
                        "SELECT id, target_player_id, status, appealed_at "
                        "  FROM score_disputes "
                        " WHERE id = :dispute_id AND season_id = :season_id"
                    ),
                    {"dispute_id": dispute_id, "season_id": int(season_locked["id"])},
                ).mappings().first()
                if row2 is None:
                    raise _error(404, "异议不存在", "not_found")
                if int(row2["target_player_id"]) != int(player["id"]):
                    raise _error(409, "只有被异议者本人可以申诉", "state_conflict")
                if row2.get("appealed_at") is not None or row2["status"] == "appealed":
                    raise _error(409, "该异议已申诉过", "state_conflict")
                if row2["status"] not in APPEALABLE_DISPUTE_STATUSES:
                    raise _error(409, "该异议当前状态不可申诉", "state_conflict")
                updated = conn.execute(
                    text(
                        "UPDATE score_disputes "
                        "   SET status = 'appealed', appeal_note = :appeal_note, "
                        "       appeal_image_mime = :appeal_image_mime, "
                        "       appeal_image_bytes = :appeal_image_bytes, "
                        "       appealed_at = :appealed_at "
                        " WHERE id = :dispute_id "
                        "   AND status IN ('pending_confirm', 'pending_manual') "
                        "   AND appealed_at IS NULL"
                    ),
                    {
                        "appeal_note": note_value,
                        "appeal_image_mime": image_mime,
                        "appeal_image_bytes": image_bytes,
                        "appealed_at": now_db,
                        "dispute_id": dispute_id,
                    },
                )
                if updated.rowcount != 1:
                    raise _error(409, "该异议已申诉过", "state_conflict")
                audit.write_audit(
                    conn,
                    "player",
                    int(player["id"]),
                    "score_dispute_appeal",
                    "score_dispute",
                    dispute_id,
                    {
                        "from_status": row2["status"],
                        "to_status": "appealed",
                        "has_note": bool(note_value),
                        "has_image": image_bytes is not None,
                    },
                )
        except _WindowClosed as exc:
            _expire_score_public(exc.season_id)
            raise _error(409, "公示期已结束，分数已锁定", "state_conflict")

    _apply_renewal(response, renew_token)
    return {"ok": True, "id": dispute_id, "status": "appealed"}


# ---------------------------------------------------------------------------
# POST /api/player-reports
# ---------------------------------------------------------------------------


@router.post("/api/player-reports")
def post_player_report(
    request: Request,
    response: Response,
    target_player_id: str | None = Form(None),
    kind: str | None = Form(None),
    note: str | None = Form(None),
    image: UploadFile | None = File(None),
) -> dict[str, Any]:
    """Submit a public-phase report; never uses vision, always manual review."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    renew_token: str | None = None
    with db.connect() as conn:
        player = session.require_player(conn, request)
        season = _require_new_feedback_period(conn)
        target_id = _parse_player_id(target_player_id)
        kind_value = _clean_kind(kind)
        note_value = _clean_note(note, required=True, label="举报说明")
        image_mime, image_bytes = _read_image(
            image, required=False, missing_message=""
        )
        if target_id == int(player["id"]):
            raise _error(400, "不能举报自己", "validation_error")
        _load_target_player(conn, target_id)
        _enforce_submission_limits(
            conn,
            "player_reports",
            season_id=int(season["id"]),
            submitter_id=int(player["id"]),
            target_id=target_id,
            now_ms=now_ms,
        )

        try:
            with db.write_tx(conn):
                renew_token = _renew_token_in_tx(conn, request, player, now_ms)
                _lock_submitter(conn, int(player["id"]))
                now_db = clock.db_now()
                season_locked = _assert_new_feedback_in_tx(conn, now_db)
                _load_target_player(conn, target_id)
                _enforce_submission_limits(
                    conn,
                    "player_reports",
                    season_id=int(season_locked["id"]),
                    submitter_id=int(player["id"]),
                    target_id=target_id,
                    now_ms=now_ms,
                )
                report_id = int(
                    conn.execute(
                        text(
                            "INSERT INTO player_reports "
                            "  (season_id, target_player_id, submitted_by, kind, note, "
                            "   image_mime, image_bytes, status, created_at) "
                            "VALUES (:season_id, :target_player_id, :submitted_by, :kind, :note, "
                            "        :image_mime, :image_bytes, :status, :created_at) "
                            "RETURNING id"
                        ),
                        {
                            "season_id": int(season_locked["id"]),
                            "target_player_id": target_id,
                            "submitted_by": int(player["id"]),
                            "kind": kind_value,
                            "note": note_value,
                            "image_mime": image_mime,
                            "image_bytes": image_bytes,
                            "status": PENDING_REPORT_STATUS,
                            "created_at": now_db,
                        },
                    ).scalar_one()
                )
                audit.write_audit(
                    conn,
                    "player",
                    int(player["id"]),
                    "player_report_submit",
                    "player_report",
                    report_id,
                    {
                        "target_player_id": target_id,
                        "kind": kind_value,
                        "has_note": True,
                        "has_image": image_bytes is not None,
                    },
                )
        except _WindowClosed as exc:
            _expire_score_public(exc.season_id)
            raise _error(409, "公示期已结束，分数已锁定", "state_conflict")

    _apply_renewal(response, renew_token)
    return {"ok": True, "id": report_id, "status": PENDING_REPORT_STATUS}


# ---------------------------------------------------------------------------
# GET /api/player-reports/mine
# ---------------------------------------------------------------------------


def _serialize_my_report(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row["id"],
        "target_player_id": row["target_player_id"],
        "target_nickname": row.get("target_nickname"),
        "kind": row["kind"],
        "note": row["note"],
        "status": row["status"],
        "created_at": row["created_at"],
        "resolved_at": row.get("resolved_at"),
        "resolution_action": row.get("resolution_action"),
        "resolution_reason": row.get("resolution_reason"),
    }


@router.get("/api/player-reports/mine")
def get_my_player_reports(request: Request) -> dict[str, Any]:
    """Reports submitted by the logged-in player (excludes others' reports)."""
    with db.connect() as conn:
        player = session.require_player(conn, request)
        season = players.latest_season(conn)
        if season is None:
            return {"items": []}
        rows = conn.execute(
            text(
                "SELECT r.id, r.target_player_id, p.nickname AS target_nickname, "
                "       r.kind, r.note, r.status, r.created_at, r.resolved_at, "
                "       r.resolution_action, r.resolution_reason "
                "  FROM player_reports r "
                "  LEFT JOIN players p ON p.id = r.target_player_id "
                " WHERE r.season_id = :season_id AND r.submitted_by = :player_id "
                " ORDER BY r.created_at DESC, r.id DESC"
            ),
            {"season_id": int(season["id"]), "player_id": int(player["id"])},
        ).mappings().all()
    return {"items": [_serialize_my_report(dict(row)) for row in rows]}


# ---------------------------------------------------------------------------
# POST /api/player-reports/{report_id}/statement
# ---------------------------------------------------------------------------


@router.post("/api/player-reports/{report_id}/statement")
def post_player_report_statement(
    report_id: int,
    request: Request,
    response: Response,
    note: str | None = Form(None),
    image: UploadFile | None = File(None),
) -> dict[str, Any]:
    """Reported player's one-time statement; reporter identity is never exposed."""
    players.enforce_same_origin(request)
    now_ms = clock.now_ms()
    renew_token: str | None = None
    with db.connect() as conn:
        player = session.require_player(conn, request)
        season = _require_open_period(conn)
        note_value = _clean_note(note, required=False, label="说明")
        image_mime, image_bytes = _read_image(
            image, required=False, missing_message=""
        )

        def _validate_row(row: dict[str, Any] | None) -> dict[str, Any]:
            if row is None:
                raise _error(404, "举报不存在", "not_found")
            if int(row["target_player_id"]) != int(player["id"]):
                raise _error(409, "只有被举报者本人可以提交说明", "state_conflict")
            if row.get("stated_at") is not None:
                raise _error(409, "已提交过说明，每条举报仅可说明一次", "state_conflict")
            if row["status"] != PENDING_REPORT_STATUS:
                raise _error(409, "举报已裁决，无法再提交说明", "state_conflict")
            return row

        row = conn.execute(
            text(
                "SELECT id, target_player_id, status, stated_at "
                "  FROM player_reports "
                " WHERE id = :report_id AND season_id = :season_id"
            ),
            {"report_id": report_id, "season_id": int(season["id"])},
        ).mappings().first()
        _validate_row(dict(row) if row is not None else None)

        try:
            with db.write_tx(conn):
                renew_token = _renew_token_in_tx(conn, request, player, now_ms)
                _lock_submitter(conn, int(player["id"]))
                now_db = clock.db_now()
                season_locked = _assert_open_in_tx(conn, now_db)
                row2 = conn.execute(
                    text(
                        "SELECT id, target_player_id, status, stated_at "
                        "  FROM player_reports "
                        " WHERE id = :report_id AND season_id = :season_id"
                    ),
                    {"report_id": report_id, "season_id": int(season_locked["id"])},
                ).mappings().first()
                _validate_row(dict(row2) if row2 is not None else None)
                updated = conn.execute(
                    text(
                        "UPDATE player_reports "
                        "   SET statement_note = :statement_note, "
                        "       statement_image_mime = :statement_image_mime, "
                        "       statement_image_bytes = :statement_image_bytes, "
                        "       stated_at = :stated_at "
                        " WHERE id = :report_id "
                        "   AND stated_at IS NULL "
                        "   AND status = 'pending_manual'"
                    ),
                    {
                        "statement_note": note_value,
                        "statement_image_mime": image_mime,
                        "statement_image_bytes": image_bytes,
                        "stated_at": now_db,
                        "report_id": report_id,
                    },
                )
                if updated.rowcount != 1:
                    raise _error(409, "已提交过说明，每条举报仅可说明一次", "state_conflict")
                audit.write_audit(
                    conn,
                    "player",
                    int(player["id"]),
                    "player_report_statement",
                    "player_report",
                    report_id,
                    {
                        "has_note": bool(note_value),
                        "has_image": image_bytes is not None,
                    },
                )
        except _WindowClosed as exc:
            _expire_score_public(exc.season_id)
            raise _error(409, "公示期已结束，分数已锁定", "state_conflict")

    _apply_renewal(response, renew_token)
    return {
        "ok": True,
        "id": report_id,
        "status": PENDING_REPORT_STATUS,
        "stated_at": now_db,
    }
