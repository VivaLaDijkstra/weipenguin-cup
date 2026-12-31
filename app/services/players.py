"""Player registration validation, password hashing, relation input handling
and privacy-safe serializers for 微企鹅杯 S1 (no HTTP routes here).

Validation rules follow FR-1.2/1.3/1.4 and dev-plan §6:

- nickname: trimmed + whitespace-compressed, 1–32 chars, globally unique;
- password: 6–32 chars, not all whitespace, stored as ``scrypt$salt$hash``
  (stdlib :mod:`hashlib`, per-user random salt);
- MMR: integer 1–20000; Steam friend code: 5–20 digits (private);
- positions: non-empty subset of {1..5}, stored as sorted CSV ``"1,2"``;
- allies / rivals: <= 2 each, counterpart Steam friend codes (5–20 digits),
  never self, a person cannot appear in both kinds, pending targets stay
  unresolved (NULL id);
- intro: <= 120 chars after whitespace compression.

Validation failures raise :class:`PlayerValidationError` (Chinese message);
the router maps that to HTTP 400.  Write helpers, like the session helpers,
must be called inside an active ``app.db.write_tx`` transaction.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Iterable, Mapping
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import clock
from app.services import scoring

# ---------------------------------------------------------------------------
# Field limits / constants
# ---------------------------------------------------------------------------

NICKNAME_MIN_LEN = 1
NICKNAME_MAX_LEN = 32
PASSWORD_MIN_LEN = 6
PASSWORD_MAX_LEN = 32
MMR_MIN = 1
MMR_MAX = 20000
STEAM_FRIEND_CODE_MIN_DIGITS = 5
STEAM_FRIEND_CODE_MAX_DIGITS = 20
POSITION_VALUES = frozenset({1, 2, 3, 4, 5})
MAX_RELATIONS_PER_KIND = 2
INTRO_MAX_LEN = 120
WILLING_CAPTAIN_DEFAULT = 0

_SCRYPT_PREFIX = "scrypt"
_SCRYPT_N = 2 ** 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_DKLEN = 32
_SCRYPT_SALT_BYTES = 16

_DIGITS_RE = re.compile(r"[0-9]+")
_STEAM_RE = re.compile(r"[0-9]{5,20}")

RATE_LIMIT_RETENTION_MS = 24 * 60 * 60 * 1000


class PlayerValidationError(ValueError):
    """User-facing validation error (Chinese message, mapped to HTTP 400)."""


# ---------------------------------------------------------------------------
# Text / field validation
# ---------------------------------------------------------------------------


def clean(value: str) -> str:
    """Trim surrounding whitespace and compress inner whitespace runs to one space."""
    return " ".join(value.split())


#: Alias kept for callers that used the old prototype naming.
clean_text = clean


def _parse_int(value: Any) -> int | None:
    """Accept JSON ints and digit-only strings; reject bools/floats/others."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        stripped = value.strip()
        if _DIGITS_RE.fullmatch(stripped):
            return int(stripped)
    return None


def clean_nickname(value: Any) -> str:
    if value is None:
        raise PlayerValidationError("请填写参赛昵称")
    if not isinstance(value, str):
        raise PlayerValidationError("参赛昵称格式不正确")
    nickname = clean(value)
    if len(nickname) < NICKNAME_MIN_LEN:
        raise PlayerValidationError("请填写参赛昵称")
    if len(nickname) > NICKNAME_MAX_LEN:
        raise PlayerValidationError(f"参赛昵称最多 {NICKNAME_MAX_LEN} 字")
    return nickname


def validate_password(value: Any) -> str:
    if value is None:
        raise PlayerValidationError("请填写登录密码")
    if not isinstance(value, str):
        raise PlayerValidationError("登录密码格式不正确")
    if len(value) < PASSWORD_MIN_LEN:
        raise PlayerValidationError(f"登录密码至少 {PASSWORD_MIN_LEN} 位")
    if len(value) > PASSWORD_MAX_LEN:
        raise PlayerValidationError(f"登录密码最多 {PASSWORD_MAX_LEN} 位")
    if not value.strip():
        raise PlayerValidationError("登录密码不能全为空白")
    return value


def validate_password_confirm(password: str, confirm: Any) -> str:
    """Require a matching ``password_confirm`` for every password write."""
    if confirm is None or confirm == "":
        raise PlayerValidationError("请填写确认本站登录密码")
    if not isinstance(confirm, str):
        raise PlayerValidationError("确认本站登录密码格式不正确")
    if confirm != password:
        raise PlayerValidationError("两次输入的本站登录密码不一致")
    return confirm


def validate_mmr(value: Any) -> int:
    if value is None or (isinstance(value, str) and not value.strip()):
        raise PlayerValidationError("请填写天梯分（MMR）")
    mmr = _parse_int(value)
    if mmr is None:
        raise PlayerValidationError("天梯分（MMR）必须是整数")
    if mmr < MMR_MIN or mmr > MMR_MAX:
        raise PlayerValidationError(f"天梯分（MMR）需在 {MMR_MIN}–{MMR_MAX} 之间")
    return mmr


def validate_steam_friend_code(value: Any) -> str:
    if value is None:
        raise PlayerValidationError("请填写 Steam 好友代码")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise PlayerValidationError(
            f"Steam 好友代码需为 {STEAM_FRIEND_CODE_MIN_DIGITS}–{STEAM_FRIEND_CODE_MAX_DIGITS} 位数字"
        )
    code = str(value).strip()
    if not _STEAM_RE.fullmatch(code):
        raise PlayerValidationError(
            f"Steam 好友代码需为 {STEAM_FRIEND_CODE_MIN_DIGITS}–{STEAM_FRIEND_CODE_MAX_DIGITS} 位数字"
        )
    return code


def validate_positions(value: Any) -> str:
    """Validate a positions list and return the normalised CSV string (sorted)."""
    if value is None:
        raise PlayerValidationError("请至少选择 1 个常打位置")
    if not isinstance(value, (list, tuple)):
        raise PlayerValidationError("常打位置格式不正确")
    positions: set[int] = set()
    for item in value:
        pos = _parse_int(item)
        if pos is None or pos not in POSITION_VALUES:
            raise PlayerValidationError("常打位置只能选择 1–5 号位")
        positions.add(pos)
    if not positions:
        raise PlayerValidationError("请至少选择 1 个常打位置")
    return ",".join(str(p) for p in sorted(positions))


def parse_positions_csv(raw: Any) -> list[int]:
    """Parse ``players.positions`` CSV into a sorted list of 1..5 ints."""
    if not raw:
        return []
    out: set[int] = set()
    for part in str(raw).split(","):
        part = part.strip()
        if part.isdigit():
            val = int(part)
            if val in POSITION_VALUES:
                out.add(val)
    return sorted(out)


def validate_intro(value: Any) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise PlayerValidationError("自我介绍格式不正确")
    intro = clean(value)
    if len(intro) > INTRO_MAX_LEN:
        raise PlayerValidationError(f"自我介绍最多 {INTRO_MAX_LEN} 字")
    return intro


def validate_willing_captain(value: Any) -> int:
    if value is None:
        return WILLING_CAPTAIN_DEFAULT
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int) and value in (0, 1):
        return int(value)
    raise PlayerValidationError("愿意当话事人必须是布尔值")


def validate_relation_steam_ids(
    raw: Any,
    *,
    kind: str,
    own_steam_code: str | None = None,
    forbidden: Iterable[str] = (),
) -> list[str]:
    """Validate one relation list (``allies``/``rivals``) of Steam codes.

    Blank entries are ignored (empty form slots are allowed); each non-blank
    entry must be a 5–20 digit Steam friend code after trimming.  Duplicates,
    self references, cross-kind overlap and > 2 entries are rejected.
    """
    if kind not in ("ally", "rival"):
        raise ValueError(f"invalid relation kind: {kind!r}")
    label = "战友" if kind == "ally" else "宿敌"
    if raw is None:
        return []
    if not isinstance(raw, (list, tuple)):
        raise PlayerValidationError(f"{label}必须是 Steam 好友代码列表")
    own_code = None if own_steam_code is None else str(own_steam_code).strip()
    forbidden_set = {
        str(code).strip() for code in forbidden if code is not None
    }
    codes: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str):
            raise PlayerValidationError(f"{label} Steam 好友代码格式不正确")
        code = item.strip()
        if not code:
            continue
        if not _STEAM_RE.fullmatch(code):
            raise PlayerValidationError(
                f"{label} Steam 好友代码需为 "
                f"{STEAM_FRIEND_CODE_MIN_DIGITS}–{STEAM_FRIEND_CODE_MAX_DIGITS} 位数字"
            )
        if own_code is not None and code == own_code:
            raise PlayerValidationError("不能把自己填为战友或宿敌")
        if code in seen:
            raise PlayerValidationError(f"{label}不能重复填写同一人")
        if code in forbidden_set:
            raise PlayerValidationError("同一人不能同时填为战友和宿敌")
        seen.add(code)
        codes.append(code)
    if len(codes) > MAX_RELATIONS_PER_KIND:
        raise PlayerValidationError(f"{label}最多填写 {MAX_RELATIONS_PER_KIND} 位")
    return codes


def validate_signup_payload(data: Mapping[str, Any]) -> dict[str, Any]:
    """Validate a full ``POST /api/signup`` payload.

    Returns normalized fields plus the raw ``password`` (to be hashed inside
    the write transaction; never persisted as plaintext).
    """
    nickname = clean_nickname(data.get("nickname"))
    password = validate_password(data.get("password"))
    validate_password_confirm(password, data.get("password_confirm"))
    mmr = validate_mmr(data.get("mmr"))
    steam_friend_code = validate_steam_friend_code(data.get("steam_friend_code"))
    positions = validate_positions(data.get("positions"))
    intro = validate_intro(data.get("intro"))
    willing_captain = validate_willing_captain(data.get("willing_captain"))
    allies = validate_relation_steam_ids(
        data.get("allies"), kind="ally", own_steam_code=steam_friend_code
    )
    rivals = validate_relation_steam_ids(
        data.get("rivals"),
        kind="rival",
        own_steam_code=steam_friend_code,
        forbidden=allies,
    )
    return {
        "nickname": nickname,
        "password": password,
        "mmr": mmr,
        "steam_friend_code": steam_friend_code,
        "positions": positions,
        "intro": intro,
        "willing_captain": willing_captain,
        "allies": allies,
        "rivals": rivals,
    }


# ---------------------------------------------------------------------------
# Password hashing (stdlib scrypt, per-user random salt)
# ---------------------------------------------------------------------------


def hash_password(password: str) -> str:
    """Return ``scrypt$<salt_hex>$<hash_hex>`` with a fresh 16-byte random salt."""
    salt = secrets.token_bytes(_SCRYPT_SALT_BYTES)
    derived = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_SCRYPT_DKLEN,
    )
    return f"{_SCRYPT_PREFIX}${salt.hex()}${derived.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    """Constant-time verification of a ``password`` against a stored scrypt hash."""
    if not isinstance(password, str) or not isinstance(stored, str) or not stored:
        return False
    parts = stored.split("$")
    if len(parts) != 3 or parts[0] != _SCRYPT_PREFIX:
        return False
    _, salt_hex, hash_hex = parts
    try:
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(hash_hex)
    except ValueError:
        return False
    if not salt or not expected:
        return False
    try:
        derived = hashlib.scrypt(
            password.encode("utf-8"),
            salt=salt,
            n=_SCRYPT_N,
            r=_SCRYPT_R,
            p=_SCRYPT_P,
            dklen=len(expected),
        )
    except (ValueError, MemoryError):
        return False
    return hmac.compare_digest(derived, expected)


# ---------------------------------------------------------------------------
# Serialization (privacy whitelist)
# ---------------------------------------------------------------------------


def _row_get(row: Any, key: str, default: Any = None) -> Any:
    if not isinstance(row, Mapping) and hasattr(row, "_mapping"):
        row = row._mapping
    if isinstance(row, Mapping):
        return row.get(key, default)
    if hasattr(row, "get"):
        try:
            return row.get(key, default)
        except Exception:  # pragma: no cover - defensive for exotic rows
            pass
    try:
        return row[key]
    except (KeyError, IndexError, TypeError):
        return default


def serialize_public_player(row: Any) -> dict[str, Any]:
    """Public whitelist for scoreboard/vote/bracket: no steam / password / relations."""
    mmr_raw = _row_get(row, "mmr")
    mmr = int(mmr_raw) if mmr_raw is not None else None
    return {
        "player_id": _row_get(row, "id", _row_get(row, "player_id")),
        "nickname": _row_get(row, "nickname"),
        "mmr": mmr,
        "sp": scoring.sp(mmr) if mmr is not None else None,
        "positions": parse_positions_csv(_row_get(row, "positions")),
        "intro": _row_get(row, "intro") or "",
    }


def _eligible_nickname_for_steam_code(
    conn: Connection, steam_code: str, self_player_id: int
) -> str | None:
    """Current nickname of an eligible registrant with this Steam friend code."""
    row = conn.execute(
        text(
            "SELECT nickname FROM players "
            " WHERE steam_friend_code = :steam_code "
            "   AND status IN ('registered', 'active') "
            "   AND anonymized_at IS NULL "
            "   AND id <> :self_id "
            " ORDER BY id "
            " LIMIT 1"
        ),
        {"steam_code": steam_code, "self_id": int(self_player_id)},
    ).first()
    if row is None or not row[0]:
        return None
    return str(row[0])


def load_relation_details(
    conn: Connection,
    player_id: int,
    relations: Mapping[str, list[str]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Own relation codes paired with the counterpart's current nickname if registered.

    Only used for the caller's own ``/api/me`` display: if the Steam friend code
    belongs to an eligible registered player (not anonymized), show that
    nickname alongside the code; otherwise nickname is ``None``.
    """
    current = relations if relations is not None else load_player_relations(conn, player_id)
    out: dict[str, list[dict[str, Any]]] = {"allies": [], "rivals": []}
    for kind in ("allies", "rivals"):
        for code in current.get(kind, []):
            out[kind].append(
                {
                    "steam_friend_code": code,
                    "nickname": _eligible_nickname_for_steam_code(
                        conn, code, player_id
                    ),
                }
            )
    return out


def serialize_me(
    player: Mapping[str, Any],
    *,
    relations: Mapping[str, list[str]],
    can_edit: bool,
    role: str = "player",
    season_status: str | None = None,
    relation_details: Mapping[str, list[Mapping[str, Any]]] | None = None,
    in_initial_roster: bool = True,
) -> dict[str, Any]:
    """``GET /api/me`` payload: own private fields (incl. steam code) + relations."""
    mmr_raw = player.get("mmr")
    mmr = int(mmr_raw) if mmr_raw is not None else None
    details = relation_details or {}
    allies_detail = [dict(item) for item in details.get("allies", [])]
    rivals_detail = [dict(item) for item in details.get("rivals", [])]
    if not allies_detail:
        allies_detail = [
            {"steam_friend_code": code, "nickname": None}
            for code in relations.get("allies", [])
        ]
    if not rivals_detail:
        rivals_detail = [
            {"steam_friend_code": code, "nickname": None}
            for code in relations.get("rivals", [])
        ]
    return {
        "player_id": player.get("id", player.get("player_id")),
        "nickname": player.get("nickname"),
        "mmr": mmr,
        "sp": scoring.sp(mmr) if mmr is not None else None,
        "positions": parse_positions_csv(player.get("positions")),
        "intro": player.get("intro") or "",
        "steam_friend_code": player.get("steam_friend_code"),
        "willing_captain": bool(player.get("willing_captain")),
        "allies": list(relations.get("allies", [])),
        "rivals": list(relations.get("rivals", [])),
        "allies_detail": allies_detail,
        "rivals_detail": rivals_detail,
        "status": player.get("status"),
        "role": role,
        "season_status": season_status,
        "can_edit": bool(can_edit),
        "in_initial_roster": bool(in_initial_roster),
        "created_at": player.get("created_at"),
        "updated_at": player.get("updated_at"),
    }


# ---------------------------------------------------------------------------
# DB helpers (season state, relations)
# ---------------------------------------------------------------------------


def latest_season(conn: Connection) -> dict[str, Any] | None:
    """Return the latest ``seasons`` row as a dict (or ``None`` before init)."""
    row = conn.execute(
        text(
            "SELECT id, name, status, periods_total, registration_closed_at, "
            "       score_lock_at, ended_at, ended_reason, league_url, created_at "
            "  FROM seasons ORDER BY id DESC LIMIT 1"
        )
    ).mappings().first()
    return dict(row) if row is not None else None


TERMINAL_SEASON_STATUSES = frozenset({"finished", "ended_early"})


def registration_is_open(season: Mapping[str, Any] | None) -> bool:
    """P9: registration stays open for the whole active season.

    A season exists and is not in a terminal state (``finished`` /
    ``ended_early``).  Locking the initial roster for score publication /
    captain voting does not close later registrations.
    """
    if season is None:
        return False
    status = season.get("status")
    return bool(status) and status not in TERMINAL_SEASON_STATUSES


def initial_roster_locked(season: Mapping[str, Any] | None) -> bool:
    """True once the initial public/vote roster has been locked."""
    if season is None:
        return False
    status = season.get("status")
    if status and status != "signup":
        return True
    return bool(season.get("registration_closed_at"))


def player_role(
    conn: Connection, season_id: int | None, player_id: int | None
) -> str:
    """Return ``"captain"`` for an active elected captain of the season, else ``"player"``."""
    if season_id is None or player_id is None:
        return "player"
    row = conn.execute(
        text(
            "SELECT 1 FROM season_captains "
            " WHERE season_id = :season_id AND player_id = :player_id "
            "   AND status = 'active' LIMIT 1"
        ),
        {"season_id": int(season_id), "player_id": int(player_id)},
    ).first()
    return "captain" if row is not None else "player"


def load_player_relations(conn: Connection, player_id: int) -> dict[str, list[str]]:
    """Return this player's own relation inputs grouped as ``allies`` / ``rivals``.

    Returns the Steam friend codes the player entered: whether a target is
    already registered or matched is never exposed.
    """
    rows = conn.execute(
        text(
            "SELECT to_steam_id, kind FROM player_relations "
            " WHERE from_player = :player_id ORDER BY id"
        ),
        {"player_id": int(player_id)},
    ).mappings().all()
    out: dict[str, list[str]] = {"allies": [], "rivals": []}
    for row in rows:
        if row["kind"] == "ally":
            out["allies"].append(row["to_steam_id"])
        elif row["kind"] == "rival":
            out["rivals"].append(row["to_steam_id"])
    return out


def _resolve_relation_target(
    conn: Connection, steam_code: str, self_player_id: int
) -> int | None:
    """Resolve a counterpart Steam friend code to an eligible player id, else ``None``."""
    row = conn.execute(
        text(
            "SELECT id FROM players "
            " WHERE steam_friend_code = :steam_code "
            "   AND status IN ('registered', 'active') "
            "   AND anonymized_at IS NULL "
            "   AND id <> :self_id "
            " ORDER BY id "
            " LIMIT 1"
        ),
        {"steam_code": steam_code, "self_id": int(self_player_id)},
    ).first()
    return int(row[0]) if row is not None else None


def _insert_relation_rows(
    conn: Connection,
    player_id: int,
    steam_ids: list[str],
    kind: str,
    created_at: str,
) -> None:
    for steam_id in steam_ids:
        to_player = _resolve_relation_target(conn, steam_id, player_id)
        conn.execute(
            text(
                "INSERT INTO player_relations "
                "  (from_player, to_player, to_steam_id, kind, created_at) "
                "VALUES (:from_player, :to_player, :to_steam_id, :kind, :created_at)"
            ),
            {
                "from_player": int(player_id),
                "to_player": to_player,
                "to_steam_id": steam_id,
                "kind": kind,
                "created_at": created_at,
            },
        )


def replace_player_relations(
    conn: Connection,
    player_id: int,
    *,
    allies: list[str] | None = None,
    rivals: list[str] | None = None,
    now: str | None = None,
) -> None:
    """Replace the provided relation kinds for ``player_id``.

    ``None`` leaves that kind untouched; an empty list clears it.  Each new
    Steam friend code is resolved to an eligible player id when possible,
    otherwise stored pending with ``to_player = NULL`` and ``to_steam_id``
    kept.  Must be called inside a write transaction.
    """
    timestamp = now if now is not None else clock.db_now()
    if allies is not None:
        conn.execute(
            text(
                "DELETE FROM player_relations "
                " WHERE from_player = :player_id AND kind = 'ally'"
            ),
            {"player_id": int(player_id)},
        )
        _insert_relation_rows(conn, player_id, list(allies), "ally", timestamp)
    if rivals is not None:
        conn.execute(
            text(
                "DELETE FROM player_relations "
                " WHERE from_player = :player_id AND kind = 'rival'"
            ),
            {"player_id": int(player_id)},
        )
        _insert_relation_rows(conn, player_id, list(rivals), "rival", timestamp)


def steam_friend_code_in_use(
    conn: Connection,
    steam_code: str,
    *,
    exclude_player_id: int | None = None,
) -> bool:
    """True when an eligible player already uses ``steam_code``.

    Eligible = ``status IN ('registered','active')`` and not anonymized;
    ``exclude_player_id`` lets ``/api/me`` ignore the caller's own row.
    """
    sql = (
        "SELECT 1 FROM players "
        " WHERE steam_friend_code = :steam_code "
        "   AND status IN ('registered', 'active') "
        "   AND anonymized_at IS NULL "
    )
    params: dict[str, Any] = {"steam_code": str(steam_code).strip()}
    if exclude_player_id is not None:
        sql += "   AND id <> :exclude_id "
        params["exclude_id"] = int(exclude_player_id)
    sql += " LIMIT 1"
    return conn.execute(text(sql), params).first() is not None


DELETED_NICKNAME_AUDIT_ACTIONS = ("ops.player_delete", "ops.player_anonymize")


def nickname_was_deleted(conn: Connection, nickname: str) -> bool:
    """Return True if ``nickname`` belonged to a deleted/anonymized player.

    Deleted or anonymized players are removed/renamed, so their old nickname
    would otherwise become reusable; audit payloads keep ``old_nickname``.
    """
    rows = conn.execute(
        text(
            "SELECT payload FROM audit_logs "
            " WHERE action IN ('ops.player_delete', 'ops.player_anonymize') "
            "   AND payload IS NOT NULL "
            " ORDER BY id"
        )
    ).scalars().all()
    target = nickname.strip()
    for raw in rows:
        try:
            payload = json.loads(raw)
        except (TypeError, ValueError):
            continue
        if isinstance(payload, dict):
            old = payload.get("old_nickname")
            if isinstance(old, str) and old.strip() == target:
                return True
    return False


# ---------------------------------------------------------------------------
# Request helpers: client IP, rate-limit events, same-origin guard
# ---------------------------------------------------------------------------


def client_ip(request: Request) -> str:
    """Trusted client IP: last ``x-forwarded-for`` entry, else ``x-real-ip``, else peer.

    Never takes the first XFF entry (it is client-controlled).
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        parts = [part.strip() for part in forwarded.split(",") if part.strip()]
        if parts:
            return parts[-1]
    real_ip = request.headers.get("x-real-ip")
    if real_ip and real_ip.strip():
        return real_ip.strip()
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    return host or "unknown"


def hash_ip(ip: str) -> str:
    """sha256 hex of an IP address (never store raw IPs in rate-limit/signup tables)."""
    return hashlib.sha256(ip.encode("utf-8")).hexdigest()


def hash_key(*parts: Any) -> str:
    """Deterministic sha256 hex key for rate-limit buckets."""
    return hashlib.sha256(":".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def _iso_from_ms(ms: int) -> str:
    seconds, millis = divmod(int(ms), 1000)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(microsecond=millis * 1000)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def record_rate_limit_event(
    conn: Connection,
    bucket: str,
    key_hash: str,
    now_ms: int | None = None,
) -> None:
    """Append one ``rate_limit_events`` row and prune rows older than 1 day.

    Must be called inside a write transaction.
    """
    now_value = clock.now_ms() if now_ms is None else int(now_ms)
    at = _iso_from_ms(now_value)
    cutoff = _iso_from_ms(now_value - RATE_LIMIT_RETENTION_MS)
    conn.execute(
        text("DELETE FROM rate_limit_events WHERE at < :cutoff"),
        {"cutoff": cutoff},
    )
    conn.execute(
        text(
            "INSERT INTO rate_limit_events (bucket, key_hash, at) "
            "VALUES (:bucket, :key_hash, :at)"
        ),
        {"bucket": bucket, "key_hash": key_hash, "at": at},
    )


def count_rate_limit_events(
    conn: Connection,
    bucket: str,
    key_hash: str,
    *,
    window_ms: int,
    now_ms: int | None = None,
) -> int:
    """Count events in ``bucket``/``key_hash`` strictly within the last ``window_ms``."""
    now_value = clock.now_ms() if now_ms is None else int(now_ms)
    since = _iso_from_ms(now_value - int(window_ms))
    count = conn.execute(
        text(
            "SELECT COUNT(*) FROM rate_limit_events "
            " WHERE bucket = :bucket AND key_hash = :key_hash AND at > :since"
        ),
        {"bucket": bucket, "key_hash": key_hash, "since": since},
    ).scalar_one()
    return int(count)


def rate_limit_check(
    conn: Connection,
    bucket: str,
    key_hash: str,
    *,
    limit: int,
    window_ms: int,
    now_ms: int | None = None,
    record: bool = True,
) -> bool:
    """Return ``True`` when the limit is already reached; otherwise record and return ``False``.

    Recording is best done inside a write transaction.
    """
    if count_rate_limit_events(
        conn, bucket, key_hash, window_ms=window_ms, now_ms=now_ms
    ) >= limit:
        return True
    if record:
        record_rate_limit_event(conn, bucket, key_hash, now_ms=now_ms)
    return False


def enforce_same_origin(request: Request) -> None:
    """Reject cross-site write requests (dev-plan §6 CSRF guard).

    If ``Origin`` is present its host must match the request ``Host``; if
    ``Sec-Fetch-Site`` is present it must be ``same-origin`` (or ``none``).
    Requests without either header (non-browser clients, tests) pass.
    """
    origin = request.headers.get("origin")
    if origin:
        try:
            origin_host = urlsplit(origin).netloc.lower()
        except ValueError:
            origin_host = ""
        request_host = (
            request.headers.get("host") or request.url.netloc or ""
        ).lower()
        if not origin_host or origin_host != request_host:
            raise HTTPException(
                status_code=403,
                detail={"detail": "跨站请求被拒绝", "code": "forbidden"},
            )
    sec_fetch_site = request.headers.get("sec-fetch-site")
    if sec_fetch_site and sec_fetch_site.strip().lower() not in ("same-origin", "none"):
        raise HTTPException(
            status_code=403,
            detail={"detail": "跨站请求被拒绝", "code": "forbidden"},
        )
