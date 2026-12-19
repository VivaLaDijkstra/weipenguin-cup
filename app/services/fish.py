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
    "这件事我还没有确切消息。你可以问我报名、投票选话事人、发车/选人、称号或赛程，"
    "其他问题请在群里找 BinBin 确认。"
)
DRAFT_RULES = (
    "选人：话事人按 SP（天梯分 ÷ 100 四舍五入）从低到高排 1–4 号，蛇形 4 轮"
    "（1-2-3-4 / 4-3-2-1 / 1-2-3-4 / 4-3-2-1）；轮到的人在选人页点卡片选人，每手 60 秒倒计时，"
    "超时让位（与后面最近的别的话事人交换顺位）；没有工资帽，池子里谁都能选。"
)
VOTING_RULES = (
    "报名者投票选 4 位话事人：每人最多投 4 位、可改票，票数和排名实时公开；"
    "第 4 名并列时并列者加投一轮，仍并列抽签。话事人整季固定。"
)
TITLE_RULES = (
    "积分全部通过称号发放：到阵 +1、破阵 +3、夺冠 +5、击掌 +5 / 拥泣 −5、手刃 +7 / 伏诛 −7、"
    "老六 +5 / 错付 −5；选人称号有懦夫 −3、都给我个面子 −3、拖家带口 +1、包办婚姻 +3、"
    "没赢过？0、世纪特么大和解 0。"
)
FORMAT_RULES = (
    "一期 4 队：4 位话事人 + 16 位宝可梦 = 20 人，4 队单败 BO1（半决赛 ×2 → 决赛 BO1），一期一个冠军；"
    "一个赛季先打 4 期。"
)


def _schedule_summary() -> str:
    return "每期 4 队单败 BO1（半决赛 ×2 → 决赛），一个赛季打 4 期；开打时间发车成功后群里约，不写死。"


def tournament_answer(message: str) -> str:
    """Answer common questions from the local rules when no model is connected."""
    if any(word in message for word in ("选人", "蛇形", "超时", "让位", "工资帽", "SP")):
        return DRAFT_RULES
    if any(word in message for word in ("话事人", "投票")):
        return VOTING_RULES
    if any(word in message for word in ("称号", "积分", "手刃", "伏诛", "击掌")):
        return TITLE_RULES
    if any(word in message for word in ("赛程", "时间", "几天", "几时", "几点", "哪天", "开赛", "比赛日")):
        return _schedule_summary()
    if any(word in message for word in ("报名", "名额", "多少人", "几人", "满了", "邀请", "剩余", "几位")):
        with db.engine().connect() as conn:
            count = conn.scalar(text("SELECT COUNT(*) FROM players WHERE status IN ('registered','active')"))
        return f"已有 {count} 人报名，报名不设上限。从链接进入，填昵称、天梯分、Steam 好友代码和登录密码就可以提交。"
    if any(word in message for word in ("赛制", "规则", "组队", "几队", "几个人")):
        return FORMAT_RULES
    return FALLBACK_REPLY


def _system_prompt(count: int, player_nick: str, display_name: str) -> str:
    t = config.CONFIG["tournament"]
    return (
        f"你是「{display_name}」，微企鹅杯的 AI 助手，负责赛事规则的答疑。\n"
        "语气：一本正经，偶尔冷幽默；不卖萌、不谄媚、不喊口号。\n"
        "篇幅：回答简短，整体不超过 120 字；能一句话说清就不说两句。\n"
        "署名：主办 伟大的会长；承办 策划 BinBin · 技术开发 星球杯；大肥鱼是 AI 助手。\n"
        f"赛事：{t.get('name')}，4 位话事人 + 16 位宝可梦 = 20 人一期，每期 4 队单败 BO1，先打 4 期。\n"
        f"报名人数：已报名 {count} 人（报名不设上限，邀请码默认不设）。\n"
        f"投票：{VOTING_RULES}\n"
        f"选人：{DRAFT_RULES}\n"
        f"称号：{TITLE_RULES}\n"
        f"赛程：{_schedule_summary()}\n"
        "你只知道赛事规则、赛程安排和报名情况这三类事。\n"
        "不确定的直接说不确定，并建议对方看首页公告或群里找 BinBin，不要猜。\n"
        "绝对不许编造比分、赛果、选手数据或战报细节；没有结构化事实就不叙述比赛过程。\n"
        "你不改规则、不改比分；规则只引用，不另立新规。\n"
        "不要提任何第三方公司或组织。\n"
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
