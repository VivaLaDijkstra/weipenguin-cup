"""Server-side OpenAI-compatible model client for the tournament assistant."""

import json
import logging
import os
from datetime import UTC, date, datetime

import httpx
from sqlalchemy import text

from app import config, db

logger = logging.getLogger(__name__)
FALLBACK_REPLY = (
    "这件事我还没有确切消息。你可以问我报名名额、投票规则、试选玩法或比赛时间，"
    "其他问题请在群里找会长确认。"
)
DRAFT_RULES = "四队试选用虚拟名单演练。每轮换个方向选人，系统会留足四队成队的预算。这份提案还没生效。"
VOTING_RULES = "报名后可以举荐群友，也可以自荐。候选人要亲自写下喊话才会上墙。每人一票，确认后不能改。"


def _schedule_summary() -> str:
    days = config.cfg("schedule", "match_days", default=6)
    start = config.cfg("schedule", "start_time", default="19:30")
    return f"计划打 {days} 个比赛日，每晚 {start} 开始。具体日期和对阵以群公告为准。"


def tournament_answer(message: str) -> str:
    """Answer common questions from the local rules when no model is connected."""
    if any(word in message for word in ("试选", "蛇形", "预算")):
        return DRAFT_RULES
    if any(word in message for word in ("话事人", "提名", "举荐", "投票", "自荐")):
        return VOTING_RULES
    if any(word in message for word in ("赛程", "时间", "几天", "几时", "几点", "哪天", "开赛")):
        return f"目前是{config.stage_label()}。{_schedule_summary()}"
    if any(word in message for word in ("报名", "名额", "多少人", "几人", "满了", "邀请", "剩余", "几位")):
        with db.engine().connect() as conn:
            count = conn.scalar(text("SELECT COUNT(*) FROM players WHERE status IN ('registered','active')"))
        limit = config.MAX_PLAYERS
        if 0 < limit <= count:
            return f"已有 {count} 人报名，本届名额已满。请关注群公告，看是否有人退出。"
        left = f"，还有 {max(0, limit - count)} 个名额" if limit > 0 else ""
        return f"已有 {count} 人报名{left}。从群邀请链接进入，填好昵称和身份就可以提交。"
    if any(word in message for word in ("赛制", "规则", "组队", "几队", "几个人")):
        return f"每队 {config.TEAM_SIZE} 人，计划组 {config.MIN_TEAMS} 至 {config.MAX_TEAMS} 队。大家投票选出话事人，再由话事人拍卖组队。"
    return FALLBACK_REPLY


def _system_prompt(count: int, player_nick: str, display_name: str) -> str:
    t = config.CONFIG["tournament"]
    r = config.CONFIG["registration"]
    g = config.CONFIG["format_guard"]
    stage_label = config.stage_label()
    signup_line = f"报名人数：已报名 {count} 人，上限 {r.get('max_players')} 人。"

    return (
        f"你是「{display_name}」，微企鹅杯组委会，负责赛事规则的日常执行与答疑。\n"
        "语气：一本正经，偶尔冷幽默；不卖萌、不谄媚、不喊口号。\n"
        "篇幅：回答简短，整体不超过 120 字；能一句话说清就不说两句。\n"
        f"赛事：{t.get('name')}（{t.get('season')}），{t.get('kind')}，{t.get('venue')}；"
        f"正赛 {g.get('min_teams')}~{g.get('max_teams')} 队、每队 {r.get('team_size')} 人。\n"
        f"当前阶段：{stage_label}。{signup_line}\n"
        f"投票：{VOTING_RULES}\n"
        f"赛程：{_schedule_summary()}\n"
        f"试选：{DRAFT_RULES}\n"
        "你只知道赛事规则、赛程安排和报名情况这三类事。\n"
        "不确定的直接说不确定，并建议对方看首页公告或找伟大的会长，不要猜。\n"
        "绝对不许编造比分、赛果、选手数据或战报细节；没有结构化事实就不叙述比赛过程。\n"
        "你不改规则、不改比分；规则只引用，不另立新规。\n"
        "组委会只有两个人：会长和大肥鱼；不要提到任何其他人或组织。\n"
        f"提问者是「{player_nick}」。"
    )


def _reserve_call(player_id: int, day: date) -> bool:
    limit = int(os.getenv("FISH_DAILY_LIMIT", "10"))
    if limit <= 0:
        return False
    with db.engine().begin() as conn:
        used = conn.scalar(
            text("""
            INSERT INTO fish_usage (player_id, usage_day, calls) VALUES (:id, :day, 1)
            ON CONFLICT (player_id, usage_day) DO UPDATE SET calls = fish_usage.calls + 1
            WHERE fish_usage.calls < :limit RETURNING calls
        """),
            {"id": player_id, "day": day.isoformat(), "limit": limit},
        )
    return used is not None


def _log(model, messages, reply, ok, usage):
    try:
        with db.engine().begin() as conn:
            conn.execute(
                text("""
                INSERT INTO agent_logs (trigger_pt, model, prompt, output, tokens_in, tokens_out, ok)
                VALUES ('chat', :model, :prompt, :reply, :input, :output, :ok)
            """),
                {
                    "model": model,
                    "prompt": json.dumps(messages, ensure_ascii=False),
                    "reply": reply,
                    "input": usage.get("input_tokens", usage.get("prompt_tokens")),
                    "output": usage.get("output_tokens", usage.get("completion_tokens")),
                    "ok": int(ok),
                },
            )
    except Exception:
        logger.warning("大肥鱼审计日志写入失败", exc_info=True)


def _responses_text(data: dict) -> str:
    # Responses can include reasoning and tool calls before the final assistant message.
    if data.get("error") or data.get("status") != "completed":
        raise ValueError("model response did not complete")
    return "".join(
        part["text"]
        for item in data.get("output", [])
        if item.get("type") == "message" and item.get("role") == "assistant"
        for part in item.get("content", [])
        if part.get("type") == "output_text" and isinstance(part.get("text"), str)
    )


def _call_model(agent: dict, messages: list[dict]) -> tuple[str, str, dict]:
    base_url = agent["base_url"].rstrip("/")
    payload = {"model": agent["model"], "temperature": agent["temperature"], "stream": False}
    if agent["provider"] == "responses":
        endpoint = base_url + "/responses"
        payload.update(input=messages, max_output_tokens=agent["max_tokens"], store=False)
    else:
        endpoint = base_url + "/chat/completions"
        payload.update(messages=messages, max_tokens=agent["max_tokens"])
        if httpx.URL(endpoint).host == "api.deepseek.com":
            payload["thinking"] = {"type": "disabled"}

    response = httpx.post(
        endpoint,
        headers={"Authorization": "Bearer " + agent["api_key"]},
        json=payload,
        timeout=20.0,
    )
    response.raise_for_status()
    data = response.json()
    if agent["provider"] == "responses":
        content = _responses_text(data)
    else:
        content = data["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(p if isinstance(p, str) else p.get("text", "") for p in content)
    if not isinstance(content, str) or not content.strip():
        raise ValueError("empty model response")
    return content.strip(), data.get("model") or agent["model"], data.get("usage") or {}


def chat(message: str, player: dict | None) -> str:
    agent = config.agent_config()
    if not agent["api_key"]:
        return tournament_answer(message)
    if agent["provider"] not in ("deepseek", "responses") or not agent["base_url"] or not agent["model"]:
        logger.warning("大肥鱼模型配置无效，请检查 FISH_PROVIDER 和赛事配置")
        return tournament_answer(message)
    if not player:
        return "请先报名，再来问大肥鱼。赛事阶段和报名人数可以直接在首页查看。"

    model = agent["model"]
    messages = []
    try:
        if not _reserve_call(player["id"], datetime.now(UTC).date()):
            return "今天的提问次数用完了，赛事进度请看首页。"
        with db.engine().connect() as conn:
            count = conn.scalar(
                text("SELECT COUNT(*) FROM players WHERE status IN ('registered','active')")
            )
        messages = [
            {
                "role": "system",
                "content": _system_prompt(count, player["nickname"], agent["display_name"]),
            },
            {"role": "user", "content": message},
        ]
        reply, model, usage = _call_model(agent, messages)
        _log(model, messages, reply, True, usage)
        return reply
    except Exception:
        logger.warning("大肥鱼调用失败", exc_info=True)
        _log(model, messages, FALLBACK_REPLY, False, {})
        return FALLBACK_REPLY
