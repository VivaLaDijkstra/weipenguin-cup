#!/usr/bin/env python3
"""微企鹅杯 S1 防御式迁移脚本（SQLite / PostgreSQL）。

- SQLite（DB_PATH / 默认 db/weipenguin.db / --sqlite PATH）：
    1. 若已存在旧 v0.2 `players` / `agent_logs` 表，按列自检并补齐 S1 新列
       （SQLite 的 ALTER TABLE 不支持 ADD COLUMN IF NOT EXISTS）；
    2. 执行 db/schema.sql（全部新表 IF NOT EXISTS + 索引 + 22 条 title_defs seed，
       可用 app.db.init_db() 时优先走同一条代码路径）；
    3. 校验 title_defs 恰好 22 条 + PRAGMA foreign_key_check 无违规。
- PostgreSQL（DATABASE_URL）：
    执行 db/migrations/2026-12-s1.sql（幂等：CREATE IF NOT EXISTS /
    ADD COLUMN IF NOT EXISTS；title_defs 按 code UPSERT 纠正分值），再校验 title_defs = 22。
- 新库（无 players 表）直接按 schema 全新建库；本脚本幂等，可重复执行。
- `--check`：只校验当前库（不执行迁移）。

用法：
  DB_PATH=/tmp/wpc.db .venv/bin/python scripts/migrate_s1.py
  DB_PATH=/tmp/wpc.db .venv/bin/python scripts/migrate_s1.py --check
  DATABASE_URL=postgresql://... .venv/bin/python scripts/migrate_s1.py
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
for p in (str(ROOT), str(SCRIPTS_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import init_db as init_lib  # noqa: E402  (同目录脚本复用目标解析 / 校验）

MIGRATION_POSTGRES = ROOT / "db" / "migrations" / "2026-12-s1.sql"

# 旧 v0.2 players 表 → S1 需要但可能缺失的列（SQLite ALTER ADD COLUMN 定义；仅补缺失列）
PLAYER_UPGRADE_COLUMNS: list[tuple[str, str]] = [
    # 旧原型兼容列（若旧表更早，缺则补）
    ("wechat_nick", "TEXT"),
    ("invite_code", "TEXT"),
    ("rank_tier", "TEXT"),
    ("positions", "TEXT"),
    ("want_to_beat", "TEXT"),
    ("intro", "TEXT"),
    ("is_player", "INTEGER NOT NULL DEFAULT 0"),
    ("is_candidate", "INTEGER NOT NULL DEFAULT 0"),
    ("is_caster", "INTEGER NOT NULL DEFAULT 0"),
    ("is_streamer", "INTEGER NOT NULL DEFAULT 0"),
    ("is_referee", "INTEGER NOT NULL DEFAULT 0"),
    ("is_spectator", "INTEGER NOT NULL DEFAULT 0"),
    ("status", "TEXT NOT NULL DEFAULT 'registered'"),
    ("created_at", "TEXT"),
    # S1 新列（dev-plan §2.1 / §2.2）
    ("mmr", "INTEGER"),
    ("steam_friend_code", "TEXT"),
    ("password_hash", "TEXT"),
    ("signup_ip_hash", "TEXT"),
    ("willing_captain", "INTEGER NOT NULL DEFAULT 0"),
    ("needs_review", "INTEGER NOT NULL DEFAULT 0"),
    ("anonymized_at", "TEXT"),
    ("updated_at", "TEXT"),
]

AGENT_LOG_UPGRADE_COLUMNS: list[tuple[str, str]] = [
    ("player_id", "INTEGER REFERENCES players(id)"),
    ("trigger_pt", "TEXT NOT NULL DEFAULT 'unknown'"),
    ("model", "TEXT NOT NULL DEFAULT ''"),
    ("prompt", "TEXT"),
    ("output", "TEXT"),
    ("tokens_in", "INTEGER"),
    ("tokens_out", "INTEGER"),
    ("ok", "INTEGER NOT NULL DEFAULT 1"),
    ("related_id", "INTEGER"),
    ("created_at", "TEXT"),
]

NOW_SQL = "(strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))"


def _sql_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def upgrade_sqlite_columns(path: Path) -> list[str]:
    """对旧 SQLite 库补齐缺失列；返回新增的 `table.column` 列表。"""
    conn = sqlite3.connect(str(path))
    changes: list[str] = []
    try:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        if "players" in tables:
            existing = {row[1] for row in conn.execute("PRAGMA table_info(players)")}
            for col, ddl in PLAYER_UPGRADE_COLUMNS:
                if col not in existing:
                    conn.execute(
                        f"ALTER TABLE players ADD COLUMN {_sql_ident(col)} {ddl}"
                    )
                    changes.append(f"players.{col}")
            if "players.created_at" in changes:
                conn.execute(
                    f"UPDATE players SET created_at = {NOW_SQL} WHERE created_at IS NULL"
                )
        if "agent_logs" in tables:
            existing = {
                row[1] for row in conn.execute("PRAGMA table_info(agent_logs)")
            }
            for col, ddl in AGENT_LOG_UPGRADE_COLUMNS:
                if col not in existing:
                    conn.execute(
                        f"ALTER TABLE agent_logs ADD COLUMN {_sql_ident(col)} {ddl}"
                    )
                    changes.append(f"agent_logs.{col}")
            if "agent_logs.created_at" in changes:
                conn.execute(
                    f"UPDATE agent_logs SET created_at = {NOW_SQL} WHERE created_at IS NULL"
                )
        conn.commit()
    finally:
        conn.close()
    return changes


def migrate_sqlite(path: Path) -> str:
    if path.exists():
        changes = upgrade_sqlite_columns(path)
        if changes:
            print("已补齐旧表缺失列：" + ", ".join(changes))
    result = init_lib._init_via_app_db(path)
    if result is None:
        print("提示：未加载到 app.db.init_db，直接执行 db/schema.sql", file=sys.stderr)
        result = init_lib._init_sqlite_direct(path)
    return result


def migrate_postgres(engine) -> str:
    sql = MIGRATION_POSTGRES.read_text(encoding="utf-8")
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        raw = conn.connection.driver_connection
        raw.execute(sql, prepare=False)
    return str(engine.url.render_as_string(hide_password=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="微企鹅杯 S1 防御式迁移（SQLite 旧库补列 + 全量 schema / PG 迁移脚本）。",
    )
    parser.add_argument(
        "--sqlite",
        metavar="PATH",
        help="指定 SQLite 文件路径（等价于 DB_PATH，并忽略 DATABASE_URL）",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="只校验当前库（不执行迁移）：title_defs=22、SQLite 外键检查",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    backend, target = init_lib.resolve_target(args.sqlite)

    try:
        if backend == "sqlite":
            path = Path(target)
            if not args.check:
                result = migrate_sqlite(path)
                print(f"数据库迁移完成：{result}")
            info = init_lib.verify_sqlite(path)
        else:
            engine = init_lib._pg_engine()
            try:
                if not args.check:
                    result = migrate_postgres(engine)
                    print(f"数据库迁移完成：{result}")
                info = init_lib.verify_postgres(engine)
            finally:
                engine.dispose()
    except Exception as exc:  # 迁移/校验失败：明确报错并以非 0 退出
        print(f"迁移/校验失败：{exc}", file=sys.stderr)
        return 1

    ok = init_lib.report(info)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
