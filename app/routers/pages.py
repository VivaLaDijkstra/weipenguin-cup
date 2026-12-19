"""Tournament pages and form requests, including repeated position fields."""

from __future__ import annotations

import os
from typing import Annotated
from urllib.parse import quote, unquote

from fastapi import APIRouter, Depends, Form, HTTPException, Request, Response
from sqlalchemy import Connection, text

from app import config, db
from app.services.grudges import extract_grudges_safely
from app.session import MAX_AGE, current_player, issue_session

router = APIRouter(prefix="/api")
Database = Annotated[Connection, Depends(db.get_db)]
ACTIVE_PLAYERS = "SELECT COUNT(*) FROM players WHERE status IN ('registered','active')"


def clean(value: str, limit: int) -> str:
    return " ".join(value.split())[:limit]


def require_player(request: Request, conn: Connection):
    player = current_player(request, conn)
    if not player:
        raise HTTPException(401, "请先报名。")
    return player


@router.get("/home")
def home(request: Request, conn: Database):
    player = current_player(request, conn)
    count = conn.scalar(text(ACTIVE_PLAYERS))
    teams = config.derive_n_teams(count)
    # Keep the preview in nomination order, independent of unpublished votes.
    featured = conn.execute(text("""
        SELECT c.id, p.nickname, p.rank_tier, p.positions, c.speech,
               COUNT(*) OVER () AS total
        FROM candidates c JOIN players p ON p.id = c.player_id
        WHERE p.status IN ('registered','active') ORDER BY c.id LIMIT 3
    """)).mappings().all()
    candidates = featured[0]["total"] if featured else 0
    nominations = 0
    needs_speech = False
    if player:
        pending = conn.execute(text("""
            SELECT (SELECT COUNT(*) FROM recommendations
                    WHERE target_id = :id AND recommender_id <> :id) AS incoming,
                   EXISTS (SELECT 1 FROM candidates WHERE player_id = :id) AS published
        """), {"id": player["id"]}).mappings().one()
        nominations = pending["incoming"]
        needs_speech = bool((player["is_candidate"] or nominations) and not pending["published"])
    return {
        "current_player": player,
        "preview": getattr(request.app.state, "preview", False),
        "stage": config.STAGE,
        "stage_label": config.stage_label(),
        "player_count": count,
        "max_players": config.MAX_PLAYERS,
        "n_teams": teams,
        "team_size": config.TEAM_SIZE,
        "match_days": config.cfg("schedule", "match_days", default=6),
        "start_time": config.cfg("schedule", "start_time", default="19:30"),
        "invite_ready": (not config.INVITE_CODE and not os.getenv("VERCEL"))
        or bool(config.INVITE_CODE and unquote(request.cookies.get("invite", "")) == config.INVITE_CODE),
        "candidate_count": candidates,
        "featured": [{key: value for key, value in row.items() if key != "total"} for row in featured],
        "nominations": nominations,
        "needs_speech": needs_speech,
        "stage_hint": "候选人数不足，建议补提名"
        if config.STAGE in ("recommend", "vote") and candidates < teams
        else None,
    }


@router.post("/invite")
def capture_invite(response: Response, invite: Annotated[str, Form(max_length=64)]):
    response.set_cookie(
        "invite",
        quote(invite.strip(), safe=""),
        max_age=MAX_AGE,
        httponly=True,
        secure=bool(os.getenv("VERCEL")),
        samesite="lax",
    )
    return {"ok": True}


@router.post("/signup")
def signup(
    request: Request,
    response: Response,
    conn: Database,
    nickname: str = Form(""),
    rank_tier: str = Form(""),
    positions: Annotated[list[str] | None, Form()] = None,
    want_to_beat: str = Form(""),
    intro: str = Form(""),
    speech: str = Form(""),
    invite_code: str = Form(""),
    wechat_nick: str = Form(""),
    is_player: bool = Form(False),
    is_candidate: bool = Form(False),
    is_caster: bool = Form(False),
    is_streamer: bool = Form(False),
    is_referee: bool = Form(False),
    is_spectator: bool = Form(False),
):
    if current_player(request, conn):
        return {"ok": True}
    nick = " ".join(nickname.split())
    if not nick or len(nick) > 32:
        raise HTTPException(400, "请填写 1 至 32 字的昵称。")
    if os.getenv("VERCEL") and not os.getenv("INVITE_CODE", "").strip():
        raise HTTPException(503, "报名邀请码尚未配置，请联系组委会。")
    invite = invite_code.strip() or unquote(request.cookies.get("invite", ""))
    if config.INVITE_CODE and invite != config.INVITE_CODE:
        raise HTTPException(400, "邀请码不对，回去群里看一眼公告。")

    # Hold the lock through count, insert and commit, including across Vercel instances.
    if conn.dialect.name == "postgresql":
        conn.execute(text("LOCK TABLE players IN SHARE ROW EXCLUSIVE MODE"))
    else:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    if config.MAX_PLAYERS > 0 and conn.scalar(text(ACTIVE_PLAYERS)) >= config.MAX_PLAYERS:
        raise HTTPException(409, f"名额已满（上限 {config.MAX_PLAYERS} 人）。")

    player_id = conn.scalar(
        text("""
        INSERT INTO players (nickname, wechat_nick, invite_code, rank_tier, positions,
            want_to_beat, intro, is_player, is_candidate, is_caster, is_streamer,
            is_referee, is_spectator)
        VALUES (:nick, :wechat, :invite, :rank, :positions, :rival, :intro, :player,
            :candidate, :caster, :streamer, :referee, :spectator)
        ON CONFLICT (nickname) DO NOTHING RETURNING id
    """),
        {
            "nick": nick,
            "wechat": wechat_nick.strip() or None,
            "invite": invite or None,
            "rank": rank_tier.strip() or None,
            "positions": ",".join(sorted(set(positions or ()) & set("12345"))) or None,
            "rival": clean(want_to_beat, 60) or None,
            "intro": clean(intro, 120) or None,
            "player": int(is_player or is_candidate),
            "candidate": int(is_candidate),
            "caster": int(is_caster),
            "streamer": int(is_streamer),
            "referee": int(is_referee),
            "spectator": int(is_spectator),
        },
    )
    if player_id is None:
        raise HTTPException(409, "这个昵称已经有人占了，换一个或联系大肥鱼。")
    if is_candidate and speech.strip():
        record_recommendation(conn, player_id, player_id, clean(speech, 200))
    extract_grudges_safely(conn, player_id, want_to_beat)
    issue_session(conn, response, player_id, secure=bool(os.getenv("VERCEL")))
    conn.commit()
    return {"ok": True}


@router.get("/recommend")
def recommend_form(request: Request, conn: Database):
    player = current_player(request, conn)
    rows = (
        conn.execute(
            text("""
        SELECT p.id, p.nickname, r.id IS NOT NULL AS recommended
        FROM players p LEFT JOIN recommendations r
          ON r.target_id = p.id AND r.recommender_id = :me
        WHERE p.status IN ('registered','active') ORDER BY LOWER(p.nickname), p.id
    """), {"me": player["id"]}
        )
        .mappings()
        .all()
        if player
        else []
    )
    return {
        "current_player": player, "players": [dict(row) for row in rows],
        "preview": getattr(request.app.state, "preview", False),
    }


@router.post("/recommend")
def recommend(
    request: Request,
    conn: Database,
    target_id: int = Form(),
    reason: str = Form(""),
    speech: str = Form(""),
):
    player = require_player(request, conn)
    reason = clean(reason, 200)
    if not reason:
        raise HTTPException(400, "举荐得写一句理由。")
    target = conn.scalar(
        text("""
        SELECT id FROM players WHERE id = :id AND status IN ('registered','active')
    """),
        {"id": target_id},
    )
    if target is None:
        raise HTTPException(400, "这个人不在报名名单里。")
    record_recommendation(conn, player["id"], target, reason, speech)
    conn.commit()
    return {"ok": True}


def record_recommendation(
    conn: Connection, player_id: int, target: int, reason: str, speech: str = ""
):
    """Keep the signup shortcut and later nominations in the same transaction as their caller."""
    added = conn.scalar(
        text("""
        INSERT INTO recommendations (recommender_id, target_id, reason)
        VALUES (:player, :target, :reason)
        ON CONFLICT (recommender_id, target_id) DO NOTHING RETURNING id
    """),
        {"player": player_id, "target": target, "reason": reason},
    )
    if added is None:
        raise HTTPException(409, "你已经举荐过这位选手了。")
    if target == player_id:
        conn.execute(
            text("""
            INSERT INTO candidates (player_id, speech) VALUES (:id, :speech)
            ON CONFLICT (player_id) DO UPDATE SET speech = excluded.speech
        """),
            {"id": target, "speech": clean(speech, 300) or reason},
        )
        conn.execute(
            text("UPDATE players SET is_candidate = 1, is_player = 1 WHERE id = :id"),
            {"id": target},
        )


@router.get("/candidates")
def candidates(request: Request, conn: Database):
    player = current_player(request, conn)
    show = config.SHOW_VOTES_FORCED
    if show is None:
        show = config.stage_reached("auction")
    # Before publication, neither the numbers nor the ranking reveals any votes.
    vote_column = (
        ", (SELECT COUNT(*) FROM votes v WHERE v.candidate_id = c.id) AS vote_count" if show else ""
    )
    order = "c.is_elected DESC, vote_count DESC, c.id" if show else "c.is_elected DESC, c.id"
    rows = conn.execute(
        text(f"""
        SELECT c.id, p.nickname, p.rank_tier, p.positions, c.speech, c.is_elected AS elected {vote_column}
        FROM candidates c JOIN players p ON p.id = c.player_id
        WHERE p.status IN ('registered','active') ORDER BY {order}
    """)
    ).mappings()
    voted = (
        conn.scalar(
            text("SELECT candidate_id FROM votes WHERE voter_id = :id"), {"id": player["id"]}
        )
        if player
        else None
    )
    return {
        "current_player": player,
        "preview": getattr(request.app.state, "preview", False),
        "candidates": [dict(row) for row in rows],
        "show_votes": show,
        "voted_candidate_id": voted,
        "n_teams": config.derive_n_teams(conn.scalar(text(ACTIVE_PLAYERS))),
    }


@router.post("/vote")
def vote(request: Request, conn: Database, candidate_id: int = Form()):
    player = require_player(request, conn)
    if not conn.scalar(text("""
        SELECT 1 FROM candidates c JOIN players p ON p.id = c.player_id
        WHERE c.id = :id AND p.status IN ('registered','active')
    """), {"id": candidate_id}):
        raise HTTPException(400, "找不到这位候选人。")
    added = conn.scalar(
        text("""
        INSERT INTO votes (voter_id, candidate_id) VALUES (:player, :candidate)
        ON CONFLICT (voter_id) DO NOTHING RETURNING id
    """),
        {"player": player["id"], "candidate": candidate_id},
    )
    if added:
        conn.execute(
            text("UPDATE candidates SET vote_count = vote_count + 1 WHERE id = :id"),
            {"id": candidate_id},
        )
    conn.commit()
    return {"ok": True}
