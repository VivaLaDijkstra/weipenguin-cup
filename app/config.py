"""赛事配置读取。

所有路径都相对项目根目录解析（app/config.py 的上一级），不硬编码绝对路径。
配置本体只有一份：config/tournament.yaml，改配置不改代码。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------- 路径

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = PROJECT_ROOT / "config" / "tournament.yaml"
SCHEMA_PATH = PROJECT_ROOT / "db" / "schema.sql"


def _resolve(raw: str | Path) -> Path:
    """相对路径按项目根解析。"""
    path = Path(raw).expanduser()
    return path if path.is_absolute() else (PROJECT_ROOT / path)


# ---------------------------------------------------------------- YAML


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    """读取 tournament.yaml，返回 dict。文件缺失时返回空 dict（页面仍可打开）。"""
    target = _resolve(path) if path else CONFIG_PATH
    try:
        with target.open("r", encoding="utf-8") as fp:
            data = yaml.safe_load(fp)
    except FileNotFoundError:
        return {}
    return data if isinstance(data, dict) else {}


CONFIG: dict[str, Any] = load_config()


def cfg(*keys: str, default: Any = None) -> Any:
    """按层级取配置：cfg("registration", "max_players", default=48)。"""
    node: Any = CONFIG
    for key in keys:
        if not isinstance(node, dict) or key not in node:
            return default
        node = node[key]
    return node if node is not None else default


# ---------------------------------------------------------------- 数据库

_db_env = os.environ.get("DB_PATH", "").strip()
DB_PATH: Path = _resolve(_db_env) if _db_env else (PROJECT_ROOT / "db" / "weipenguin.db")

# ---------------------------------------------------------------- 报名 / 赛事规模

INVITE_CODE: str = os.environ.get("INVITE_CODE", "").strip()   # 留空 = 不启用邀请码
MAX_PLAYERS: int = int(cfg("registration", "max_players", default=48))
TEAM_SIZE: int = int(cfg("registration", "team_size", default=5))
MAX_TEAMS: int = int(cfg("registration", "max_teams", default=8))
MIN_TEAMS: int = int(cfg("format_guard", "min_teams", default=3))

# ---------------------------------------------------------------- 阶段

STAGE_LABELS: dict[str, str] = {
    "signup": "报名中",
    "recommend": "举荐提名中",
    "vote": "话事人投票中",
    "auction": "拍卖夜",
    "schedule": "赛程编排",
    "playoff": "淘汰赛进行中",
    "done": "赛事已落幕",
}

STAGE_ORDER: tuple[str, ...] = tuple(STAGE_LABELS)

_stage_env = os.environ.get("STAGE", "signup").strip().lower()
STAGE: str = _stage_env if _stage_env in STAGE_LABELS else "signup"


def stage_label(stage: str | None = None) -> str:
    """阶段的中文名；未知阶段原样返回。"""
    key = (stage or STAGE).strip().lower()
    return STAGE_LABELS.get(key, key)


def stage_reached(stage: str) -> bool:
    """当前阶段是否已经走到（或越过）给定阶段。"""
    if stage not in STAGE_ORDER or STAGE not in STAGE_ORDER:
        return False
    return STAGE_ORDER.index(STAGE) >= STAGE_ORDER.index(stage)


# ---------------------------------------------------------------- 队伍数 N


def derive_n_teams(player_count: int | None = None) -> int:
    """由报名人数粗推队伍数 N（报名截止前仅供页面展示用）。

    报名截止时 N 以候选人/主办确认值为准，这里只保证页面上的「前 N 名」
    有一个不荒唐的数字。
    """
    if player_count is None:
        return max(1, min(MAX_TEAMS, MAX_PLAYERS // max(TEAM_SIZE, 1)))
    teams = int(player_count) // max(TEAM_SIZE, 1)
    return max(1, min(MAX_TEAMS, teams))


# ---------------------------------------------------------------- 大肥鱼（[C] 的 fish service 用）

def agent_config() -> dict[str, Any]:
    """agent 段配置 + 环境变量里的 key。key 只在服务端使用，绝不下发前端。"""
    key_env = str(cfg("agent", "api_key_env", default="FISH_API_KEY"))
    provider = os.getenv("FISH_PROVIDER", "").strip().lower() or "deepseek"
    if provider == "responses":
        # OpenAI Responses API 兼容渠道：地址与模型名只从环境变量取，仓库不写死
        base_url = os.getenv("FISH_RESPONSES_BASE_URL", "").strip()
        model = os.getenv("FISH_RESPONSES_MODEL", "").strip()
    else:
        base_url = os.getenv("FISH_BASE_URL") or cfg("agent", "base_url", default="https://api.deepseek.com")
        model = os.getenv("FISH_MODEL") or cfg("agent", "model", default="deepseek-flash")
    return {
        "display_name": cfg("agent", "display_name", default="万能的大肥鱼"),
        "provider": provider,
        "base_url": base_url,
        "model": model,
        "temperature": cfg("agent", "temperature", default=0.7),
        "max_tokens": cfg("agent", "max_tokens", default=1200),
        "api_key_env": key_env,
        "api_key": os.environ.get(key_env, "").strip(),
    }


# ---------------------------------------------------------------- 展示开关

_show_votes_env = os.environ.get("SHOW_VOTES", "").strip().lower()
SHOW_VOTES_FORCED: bool | None = (
    True if _show_votes_env in ("1", "true", "yes", "on") else False if _show_votes_env else None
)
