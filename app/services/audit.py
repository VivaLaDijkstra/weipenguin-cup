"""Shared audit-log writer for 微企鹅杯 S1.

``audit_logs`` is append-only and must never contain secrets: no Steam friend
codes, passwords, session tokens, model API keys or uploaded image bytes.
``write_audit`` redacts obviously sensitive keys and replaces binary values so
callers cannot accidentally persist them through the audit payload.

Write helpers execute plain SQL on the given connection; callers must run them
inside :func:`app.db.write_tx` / :func:`app.db.write_connect`.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import clock

VALID_ACTOR_TYPES = frozenset({"ops", "player", "system"})

#: Payload keys that must never be written verbatim to ``audit_logs.payload``.
_SENSITIVE_KEY_FRAGMENTS = (
    "password",
    "passwd",
    "token",
    "secret",
    "api_key",
    "apikey",
    "image_bytes",
    "image_data",
    "steam_friend_code",
)


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return any(fragment in lowered for fragment in _SENSITIVE_KEY_FRAGMENTS)


def _sanitize(value: Any) -> Any:
    """Recursively strip binary values and redact sensitive-keyed fields."""
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "<binary redacted>"
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for key, item in value.items():
            key_str = str(key)
            if _is_sensitive_key(key_str):
                cleaned[key_str] = "<redacted>"
            else:
                cleaned[key_str] = _sanitize(item)
        return cleaned
    if isinstance(value, (list, tuple, set)):
        return [_sanitize(item) for item in value]
    return value


def write_audit(
    conn: Connection,
    actor_type: str,
    actor_id: int | None,
    action: str,
    target_type: str | None = None,
    target_id: int | None = None,
    payload: Any = None,
    created_at: str | None = None,
) -> None:
    """Insert one ``audit_logs`` row on ``conn``.

    ``payload`` may be a mapping/list/JSON-serialisable value or an already
    encoded JSON string; it is serialised with ``ensure_ascii=False``.
    ``created_at`` defaults to :func:`app.clock.db_now` so test clocks stay
    deterministic; callers may pass an explicit value (e.g. from a frozen
    business timestamp).
    """
    if actor_type not in VALID_ACTOR_TYPES:
        raise ValueError(f"invalid actor_type: {actor_type!r}")
    if not isinstance(action, str) or not action.strip():
        raise ValueError("audit action must be a non-empty string")

    payload_json: str | None
    if payload is None:
        payload_json = None
    elif isinstance(payload, str):
        payload_json = payload
    else:
        payload_json = json.dumps(
            _sanitize(payload), ensure_ascii=False, separators=(",", ":"), default=str
        )

    conn.execute(
        text(
            "INSERT INTO audit_logs "
            "  (actor_type, actor_id, action, target_type, target_id, payload, created_at) "
            "VALUES (:actor_type, :actor_id, :action, :target_type, :target_id, :payload, :created_at)"
        ),
        {
            "actor_type": actor_type,
            "actor_id": int(actor_id) if actor_id is not None else None,
            "action": action.strip(),
            "target_type": target_type,
            "target_id": int(target_id) if target_id is not None else None,
            "payload": payload_json,
            "created_at": created_at if created_at is not None else clock.db_now(),
        },
    )


def _decode_payload(raw: Any) -> Any:
    if raw is None or not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


def list_audit(
    conn: Connection,
    *,
    action: str | None = None,
    actor_type: str | None = None,
    actor_id: int | None = None,
    target_type: str | None = None,
    target_id: int | None = None,
    limit: int = 100,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Return audit rows newest-first, with ``payload`` JSON decoded."""
    clauses: list[str] = []
    params: dict[str, Any] = {
        "limit": max(0, int(limit)),
        "offset": max(0, int(offset)),
    }
    if action is not None:
        clauses.append("action = :action")
        params["action"] = action
    if actor_type is not None:
        clauses.append("actor_type = :actor_type")
        params["actor_type"] = actor_type
    if actor_id is not None:
        clauses.append("actor_id = :actor_id")
        params["actor_id"] = int(actor_id)
    if target_type is not None:
        clauses.append("target_type = :target_type")
        params["target_type"] = target_type
    if target_id is not None:
        clauses.append("target_id = :target_id")
        params["target_id"] = int(target_id)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    rows = conn.execute(
        text(
            "SELECT id, actor_type, actor_id, action, target_type, target_id, "
            "       payload, created_at "
            f"  FROM audit_logs{where} "
            " ORDER BY id DESC "
            " LIMIT :limit OFFSET :offset"
        ),
        params,
    ).mappings().all()
    items: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        item["payload"] = _decode_payload(item.get("payload"))
        items.append(item)
    return items
