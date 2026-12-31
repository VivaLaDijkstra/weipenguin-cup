#!/usr/bin/env python3
"""微企鹅杯 S1 防御式迁移脚本（SQLite / PostgreSQL）。

- SQLite（DB_PATH / 默认 db/weipenguin.db / --sqlite PATH）：
    1. 若已存在旧 v0.2 `players` 表，按列自检并补齐 S1 新列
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
        conn.commit()
    finally:
        conn.close()
    return changes


def upgrade_sqlite_boarding_events(path: Path) -> bool:
    """Rebuild old boarding_events table when its CHECK lacks ``jump``.

    SQLite cannot alter a CHECK constraint in place; rebuild the table
    atomically and preserve existing rows/indexes. Returns True if rebuilt.
    """
    conn = sqlite3.connect(str(path))
    try:
        row = conn.execute(
            "SELECT sql FROM sqlite_master WHERE type='table' AND name='boarding_events'"
        ).fetchone()
        if row is None or not row[0] or "'jump'" in row[0]:
            return False
        conn.executescript(
            """
            BEGIN;
            CREATE TABLE boarding_events_p9_new (
              id         INTEGER PRIMARY KEY AUTOINCREMENT,
              period_id  INTEGER NOT NULL REFERENCES periods(id),
              player_id  INTEGER NOT NULL REFERENCES players(id),
              action     TEXT    NOT NULL CHECK (action IN ('board','leave','jump')),
              seq        BIGINT  NOT NULL,
              created_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now'))
            );
            INSERT INTO boarding_events_p9_new (id, period_id, player_id, action, seq, created_at)
              SELECT id, period_id, player_id, action, seq, created_at FROM boarding_events;
            DROP TABLE boarding_events;
            ALTER TABLE boarding_events_p9_new RENAME TO boarding_events;
            CREATE INDEX IF NOT EXISTS idx_boarding_events_period_seq
              ON boarding_events(period_id, seq);
            COMMIT;
            """
        )
        return True
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        conn.close()




def _periods_legacy_schema(conn: sqlite3.Connection) -> str | None:
    """Return the old periods DDL when the DB predates P9.1."""
    row = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='periods'"
    ).fetchone()
    if row is None or not row[0]:
        return None
    ddl = row[0]
    if "'closed'" in ddl or "close_epoch" in ddl or "closed_at" in ddl:
        return ddl
    return None


def upgrade_sqlite_periods_v91(path: Path) -> list[int]:
    """P9.1 SQLite upgrade.

    - Rebuild the ``periods`` table to drop ``closed`` / ``close_epoch`` /
      ``reopen_epoch`` / ``closed_at`` and update the status CHECK.
    - Old ``periods.status='closed'`` (not yet drafting) -> ``boarding``,
      preserve queue/depart state/history, delete any pre-snapshot
      ``period_roster`` rows.
    - Invalidate old ``start_draft`` votes for old ``boarding``/``closed``
      periods (bump ``draft_epoch`` once) while leaving ``drafting`` /
      ``drafted`` / ``settled`` periods untouched.
    - Idempotent: once the table has no legacy markers this is a no-op.
    Returns migrated old closed period ids for a post-init seat recalculation.
    """
    conn = sqlite3.connect(str(path))
    migrated_closed: list[int] = []
    try:
        if _periods_legacy_schema(conn) is None:
            return migrated_closed
        migrated_closed = [
            int(r[0])
            for r in conn.execute(
                "SELECT id FROM periods WHERE status = 'closed' ORDER BY id"
            ).fetchall()
        ]
        tables = {
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        cleanup_sql = ""
        if "period_roster" in tables:
            cleanup_sql += """
            DELETE FROM period_roster
             WHERE period_id IN (SELECT id FROM periods WHERE status = 'closed');
            """
        if "period_actions" in tables:
            cleanup_sql += """
            DELETE FROM period_actions
             WHERE action = 'start_draft'
               AND period_id IN (
                 SELECT id FROM periods WHERE status IN ('boarding','closed')
               );
            """
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.executescript(
            """
            BEGIN;
            """
            + cleanup_sql
            + """
            UPDATE periods
               SET status = 'boarding'
             WHERE status = 'closed';
            UPDATE periods
               SET draft_epoch = draft_epoch + 1
             WHERE status = 'boarding';
            CREATE TABLE periods_p91_new (
              id               INTEGER PRIMARY KEY AUTOINCREMENT,
              season_id        INTEGER NOT NULL REFERENCES seasons(id),
              period_no        INTEGER NOT NULL CHECK (period_no >= 1),
              status           TEXT    NOT NULL DEFAULT 'idle'
                               CHECK (status IN ('idle','boarding','drafting','drafted','settled')),
              depart_epoch     INTEGER NOT NULL DEFAULT 0,
              clear_epoch      INTEGER NOT NULL DEFAULT 0,
              draft_epoch      INTEGER NOT NULL DEFAULT 0,
              boarding_seq     INTEGER NOT NULL DEFAULT 0,
              departed_at      TEXT,
              draft_started_at TEXT,
              drafted_at       TEXT,
              settled_at       TEXT,
              created_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
              UNIQUE (season_id, period_no)
            );
            INSERT INTO periods_p91_new
              (id, season_id, period_no, status, depart_epoch, clear_epoch,
               draft_epoch, boarding_seq, departed_at, draft_started_at,
               drafted_at, settled_at, created_at)
            SELECT id, season_id, period_no, status, depart_epoch, clear_epoch,
                   draft_epoch, boarding_seq, departed_at, draft_started_at,
                   drafted_at, settled_at, created_at
              FROM periods;
            DROP TABLE periods;
            ALTER TABLE periods_p91_new RENAME TO periods;
            COMMIT;
            """
        )
        return migrated_closed
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        raise
    finally:
        try:
            conn.execute("PRAGMA foreign_keys = ON")
        except sqlite3.Error:
            pass
        conn.close()


def _recalc_migrated_closed_seats(path: Path, period_ids: list[int]) -> None:
    """Recalculate acting 4 seats for migrated old-closed periods via app service."""
    if not period_ids:
        return
    try:
        from sqlalchemy import text

        from app import db as app_db
        from app.services import period as period_service
    except Exception:
        return
    url = f"sqlite:///{path}"
    now_db = (
        __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        .isoformat(timespec="microseconds")
    )
    with app_db.connect(url) as conn:
        with app_db.write_tx(conn):
            for pid in period_ids:
                row = conn.execute(
                    text("SELECT season_id, status FROM periods WHERE id = :pid"),
                    {"pid": int(pid)},
                ).mappings().first()
                if row is None or row["status"] != "boarding":
                    continue
                period_service.recompute_seats_without_version_bump(
                    conn, int(pid), int(row["season_id"]), now_db
                )


def migrate_sqlite(path: Path) -> str:
    if path.exists():
        changes = upgrade_sqlite_columns(path)
        if changes:
            print("已补齐旧表缺失列：" + ", ".join(changes))
        if upgrade_sqlite_boarding_events(path):
            print("已升级 boarding_events.action（新增 jump）")
        migrated_closed = upgrade_sqlite_periods_v91(path)
        if migrated_closed:
            print(
                "已升级 periods P9.1（closed→boarding，作废旧开选票）："
                + ", ".join(str(x) for x in migrated_closed)
            )
    else:
        migrated_closed = []
    result = init_lib._init_via_app_db(path)
    if result is None:
        print("提示：未加载到 app.db.init_db，直接执行 db/schema.sql", file=sys.stderr)
        result = init_lib._init_sqlite_direct(path)
    _recalc_migrated_closed_seats(path, migrated_closed)
    return result


def migrate_postgres(engine) -> str:
    sql = MIGRATION_POSTGRES.read_text(encoding="utf-8")
    migrated_closed: list[int] = []
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        from sqlalchemy import text

        has_old = conn.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM information_schema.columns "
                " WHERE table_schema = current_schema() AND table_name = 'periods' "
                "   AND column_name IN ('close_epoch','reopen_epoch','closed_at'))"
            )
        ).scalar()
        if has_old:
            migrated_closed = [
                int(r[0])
                for r in conn.execute(
                    text("SELECT id FROM periods WHERE status = 'closed' ORDER BY id")
                ).fetchall()
            ]
        raw = conn.connection.driver_connection
        raw.execute(sql, prepare=False)
    if migrated_closed:
        try:
            from datetime import datetime, timezone

            from sqlalchemy import text

            from app.services import period as period_service

            now_db = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            with engine.begin() as conn:
                for pid in migrated_closed:
                    row = conn.execute(
                        text("SELECT season_id, status FROM periods WHERE id = :pid"),
                        {"pid": int(pid)},
                    ).mappings().first()
                    if row is None or row["status"] != "boarding":
                        continue
                    period_service.recompute_seats(
                        conn, int(pid), int(row["season_id"]), now_db
                    )
        except Exception as exc:  # pragma: no cover - PG optional environment
            print(f"提示：PG 迁移后席位重算失败（可手动重算）：{exc}", file=sys.stderr)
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
