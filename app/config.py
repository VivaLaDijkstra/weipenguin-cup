"""应用配置：config/tournament.yaml（非敏感赛制配置）+ 环境变量读取。

公开仓库铁律：模型服务地址、模型名、密钥只从服务端环境变量读取
（FISH_* / VISION_*），任何文件、默认值、日志都不得写入真实值。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = REPO_ROOT / "config" / "tournament.yaml"

OPS_PASSWORD_MIN_LENGTH = 16
DEFAULT_FISH_PROVIDER = "chat"
DEFAULT_FISH_DAILY_LIMIT = 50
DEFAULT_DRAFT_TURN_MS = 60_000
DEFAULT_DRAFT_GRACE_MS = 1_500
DEFAULT_VISION_CONFIDENCE_THRESHOLD = 0.8


@lru_cache(maxsize=1)
def load_config() -> dict[str, Any]:
    """读取并缓存 config/tournament.yaml。"""
    try:
        raw = CONFIG_PATH.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise RuntimeError(f"配置文件不存在：{CONFIG_PATH}") from exc
    data = yaml.safe_load(raw)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise RuntimeError(f"配置文件格式错误（顶层必须是 mapping）：{CONFIG_PATH}")
    return data


def config() -> dict[str, Any]:
    """完整配置 dict（只读使用，不要修改返回值）。"""
    return load_config()


def _section(name: str) -> dict[str, Any]:
    value = load_config().get(name)
    return value if isinstance(value, dict) else {}


# ---- 赛制 / 展示 ----
def tournament_name() -> str:
    return str(_section("tournament").get("name") or "微企鹅杯")


def season_name() -> str:
    return str(_section("tournament").get("season") or "S1")


def periods_total() -> int:
    return int(_section("tournament").get("periods_total", 4))


def draft_turn_ms() -> int:
    return int(_section("draft").get("turn_ms", DEFAULT_DRAFT_TURN_MS))


def draft_grace_ms() -> int:
    return int(_section("draft").get("grace_ms", DEFAULT_DRAFT_GRACE_MS))


def agent_display_name() -> str:
    return str(_section("agent").get("display_name") or "万能的大肥鱼")


def vision_confidence_threshold() -> float:
    return float(_section("vision").get("confidence_threshold", DEFAULT_VISION_CONFIDENCE_THRESHOLD))


# ---- 环境变量 ----
def env(name: str, default: str | None = None) -> str | None:
    """读取环境变量；未设置或仅空白视为未设置（返回 default）。"""
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value


def env_int(name: str, default: int) -> int:
    raw = env(name)
    if raw is None:
        return default
    try:
        return int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是整数") from exc


def ops_password() -> str | None:
    """运营口令（OPS_PASSWORD）；长度 ≥ OPS_PASSWORD_MIN_LENGTH 才视为有效。"""
    return env("OPS_PASSWORD")


def ops_password_configured() -> bool:
    password = ops_password()
    return password is not None and len(password) >= OPS_PASSWORD_MIN_LENGTH


def invite_code() -> str | None:
    """报名邀请码（INVITE_CODE）；未设置 = 不设邀请码门槛。"""
    return env("INVITE_CODE")


@dataclass(frozen=True)
class FishConfig:
    provider: str
    base_url: str | None
    model: str | None
    api_key: str | None
    daily_limit: int

    @property
    def configured(self) -> bool:
        """base_url / model / api_key 齐全才算可调用模型，否则走本地赛规兜底。"""
        return bool(self.base_url and self.model and self.api_key)


def fish_config() -> FishConfig:
    """大肥鱼聊天配置：只读 FISH_* 环境变量。"""
    provider = (env("FISH_PROVIDER") or DEFAULT_FISH_PROVIDER).strip().lower()
    base_url = env("FISH_BASE_URL")
    model = env("FISH_MODEL")
    if provider == "responses":
        # 成对设置 FISH_RESPONSES_BASE_URL + FISH_RESPONSES_MODEL 才覆盖通用配置
        responses_base_url = env("FISH_RESPONSES_BASE_URL")
        responses_model = env("FISH_RESPONSES_MODEL")
        if responses_base_url and responses_model:
            base_url = responses_base_url
            model = responses_model
    return FishConfig(
        provider=provider,
        base_url=base_url,
        model=model,
        api_key=env("FISH_API_KEY"),
        daily_limit=env_int("FISH_DAILY_LIMIT", DEFAULT_FISH_DAILY_LIMIT),
    )


@dataclass(frozen=True)
class VisionConfig:
    base_url: str | None
    model: str | None
    api_key: str | None
    confidence_threshold: float

    @property
    def configured(self) -> bool:
        """三者齐全才调用视觉模型，否则转人工。"""
        return bool(self.base_url and self.model and self.api_key)


def vision_config() -> VisionConfig:
    """分数异议截图识别配置：只读 VISION_* 环境变量。"""
    return VisionConfig(
        base_url=env("VISION_BASE_URL"),
        model=env("VISION_MODEL"),
        api_key=env("VISION_API_KEY"),
        confidence_threshold=vision_confidence_threshold(),
    )
