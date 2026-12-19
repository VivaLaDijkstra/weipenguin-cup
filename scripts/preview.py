"""Run the built site with fictional registrations, no external DB or AI calls."""

import argparse
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import uvicorn

ROOT = Path(__file__).resolve().parents[1]
NAMES = "咸鱼队长 中路小满 夜航企鹅 五号位老陈 雪糕刺客 摸鱼阿北 南极快递 少年阿柴 蜜桃乌龙 铁板鱿鱼 早睡冠军 青柠汽水 一口年糕 白熊 浮冰 热可可 满天星 小岛 冰川 雪松 点点 阿茶 菠萝包 山风 小栗子 潮汐 糖豆 白露".split()
SPEECHES = [
    "团战我先上，锅也我先背。你们负责把基地拆了。",
    "中路交给我。先说好，喊集合的时候，野也得放下。",
    "每个辅助都值得一把被保的快乐。来我队，轮流当大哥。",
    "打完再复盘，输赢都不耽误吃夜宵。",
    "会报点，能听劝，开局先把大家的麦调到一样响。",
    "别急着敲下 GG。只要基地还在，下一波就有机会。",
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8717)
    args = parser.parse_args()
    if not (ROOT / "frontend/dist/index.html").is_file():
        parser.error("请先运行 npm run build --prefix frontend")
    os.chdir(ROOT)
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="penguin-preview-") as folder:
        path = Path(folder) / "preview.db"
        os.environ.update(
            DB_PATH=str(path), DATABASE_URL="", VERCEL="", INVITE_CODE="",
            STAGE="signup", SHOW_VOTES="0", FISH_API_KEY="",
        )
        from app import config, db, session
        from app.main import app

        os.environ[config.agent_config()["api_key_env"]] = ""
        # Cookies are shared across ports. Keep the preview identity separate.
        session.COOKIE = "penguin_preview_session"
        app.state.preview = True
        db.init_db()
        with sqlite3.connect(path) as conn:
            for i, nick in enumerate(NAMES[:config.MAX_PLAYERS or None]):
                row = conn.execute(
                    """INSERT INTO players (nickname, is_player, is_candidate, rank_tier, positions)
                       VALUES (?, 1, ?, ?, ?)""",
                    (nick, int(i < len(SPEECHES)), ["ancient", "divine", "legend", "archon"][i % 4],
                     ["3,4", "2", "1,5", "5", "1", "2,3"][i % 6]),
                )
                if i < len(SPEECHES):
                    conn.execute("INSERT INTO candidates (player_id, speech) VALUES (?, ?)",
                                 (row.lastrowid, SPEECHES[i]))
        conn.close()
        try:
            uvicorn.run(app, host="127.0.0.1", port=args.port)
        finally:
            db.engine().dispose()


if __name__ == "__main__":
    main()
