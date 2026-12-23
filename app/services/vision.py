"""Score-dispute screenshot extraction via an OpenAI-compatible vision model.

Configuration comes exclusively from server-side environment variables
(``VISION_BASE_URL`` / ``VISION_MODEL`` / ``VISION_API_KEY``) through
:func:`app.config.vision_config`.  No URL, model name or key is ever
hardcoded, logged, or returned to callers.

``extract_score`` is deliberately fail-soft: when the model is unconfigured,
times out, errors, or returns anything that does not validate against the
``{nickname, mmr, confidence}`` schema, it returns ``None`` so the caller can
route the dispute to manual review instead of blocking the submission.
"""
from __future__ import annotations

import base64
import json
import math
import re
from typing import Any

import httpx

from app import config

VISION_TIMEOUT_SECONDS = 20.0

_PROMPT = (
    "你是 Dota2 天梯分截图信息提取器。请读取截图中的玩家昵称与天梯分（MMR），"
    "只输出一个 JSON 对象，不要输出其他解释文字，格式如下："
    '{"nickname": "截图中的玩家昵称", "mmr": 5000, "confidence": 0.9}。'
    "昵称必须逐字符照抄截图，不要翻译、补全或改写；"
    "mmr 必须是整数；confidence 是 0 到 1 之间的小数，表示你读取结果的置信度，"
    "看不清或不确定时请给较低的 confidence。"
)

_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.DOTALL)


def _extract_json_dict(text: str) -> dict[str, Any] | None:
    """Find the first JSON object in ``text`` (tolerates fences and prose)."""
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None

    candidates: list[str] = [stripped]
    for match in _FENCE_RE.finditer(stripped):
        inner = match.group(1).strip()
        if inner:
            candidates.append(inner)

    decoder = json.JSONDecoder()
    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            return parsed
        # Fall back to scanning for an embedded object (prose around JSON).
        for index, char in enumerate(candidate):
            if char != "{":
                continue
            try:
                parsed, _end = decoder.raw_decode(candidate, index)
            except (TypeError, ValueError):
                continue
            if isinstance(parsed, dict):
                return parsed
    return None


def _coerce_mmr(value: Any) -> int | None:
    """Accept JSON integers (including integral floats such as ``5000.0``)."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    return None


def _coerce_confidence(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    if not math.isfinite(result) or result < 0.0 or result > 1.0:
        return None
    return result


def _validate_payload(parsed: Any) -> dict[str, Any] | None:
    """Validate the model output; return only ``{nickname, mmr, confidence}``."""
    if not isinstance(parsed, dict):
        return None
    nickname = parsed.get("nickname")
    if not isinstance(nickname, str) or not nickname.strip():
        return None
    mmr = _coerce_mmr(parsed.get("mmr"))
    confidence = _coerce_confidence(parsed.get("confidence"))
    if mmr is None or confidence is None:
        return None
    return {
        "nickname": nickname.strip(),
        "mmr": mmr,
        "confidence": confidence,
    }


def _message_content(data: Any) -> str | None:
    if not isinstance(data, dict):
        return None
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    first = choices[0]
    if not isinstance(first, dict):
        return None
    message = first.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        return "".join(parts)
    return None


def extract_score(image_bytes: bytes, mime: str) -> dict[str, Any] | None:
    """Extract ``{nickname, mmr, confidence}`` from a score screenshot.

    Returns ``None`` when the vision model is not configured, unreachable,
    times out, or returns invalid/unparseable output.  Never raises for
    model/transport failures, and never logs the image bytes or API key.
    """
    cfg = config.vision_config()
    if not cfg.configured:
        return None
    if not image_bytes:
        return None
    if mime not in ("image/jpeg", "image/png"):
        return None
    try:
        encoded = base64.b64encode(image_bytes).decode("ascii")
        url = f"{cfg.base_url.rstrip('/')}/chat/completions"
        payload = {
            "model": cfg.model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _PROMPT},
                        {
                            "type": "image_url",
                            "image_url": {"url": f"data:{mime};base64,{encoded}"},
                        },
                    ],
                }
            ],
            "temperature": 0,
        }
        headers = {
            "Authorization": f"Bearer {cfg.api_key}",
            "Content-Type": "application/json",
        }
        response = httpx.post(
            url,
            json=payload,
            headers=headers,
            timeout=VISION_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        data = response.json()
        content = _message_content(data)
        if content is None:
            return None
        parsed = _extract_json_dict(content)
        return _validate_payload(parsed)
    except Exception:
        # Fail soft: any transport/HTTP/parse error routes to manual review.
        return None
