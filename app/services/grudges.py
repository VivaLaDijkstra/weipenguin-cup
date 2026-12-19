"""Record nickname mentions inside an isolated part of the signup transaction."""

import logging

from sqlalchemy import Connection, text

logger = logging.getLogger(__name__)


def _mentions(raw: str | None, nickname: str) -> bool:
    return len(nickname) >= 2 and nickname.lower() in (raw or "").lower()


def extract_grudges_safely(
    conn: Connection, player_id: int, raw_text: str | None, source: str = "signup"
) -> None:
    if not raw_text:
        return
    try:
        with conn.begin_nested():
            me = conn.scalar(text("SELECT nickname FROM players WHERE id = :id"), {"id": player_id})
            others = (
                conn.execute(
                    text("""
                SELECT id, nickname, want_to_beat FROM players
                WHERE id <> :id AND status IN ('registered','active')
            """),
                    {"id": player_id},
                )
                .mappings()
                .all()
            )
            insert = text("""
                INSERT INTO grudges (from_player, to_player, strength, source)
                VALUES (:a, :b, 'single', :source) ON CONFLICT (from_player, to_player) DO NOTHING
            """)
            for other in others:
                if not _mentions(raw_text, other["nickname"]):
                    continue
                params = {"a": player_id, "b": other["id"], "source": source}
                conn.execute(insert, params)
                reverse = conn.scalar(
                    text("""
                    SELECT 1 FROM grudges WHERE from_player = :b AND to_player = :a
                """),
                    params,
                )
                if reverse or _mentions(other["want_to_beat"], me):
                    conn.execute(insert, {"a": other["id"], "b": player_id, "source": source})
                    conn.execute(
                        text("""
                        UPDATE grudges SET strength = 'mutual'
                        WHERE (from_player = :a AND to_player = :b) OR (from_player = :b AND to_player = :a)
                    """),
                        params,
                    )
    except Exception:
        logger.warning("恩怨抽取失败，已跳过 player_id=%s", player_id, exc_info=True)
