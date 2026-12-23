#!/usr/bin/env python3
"""初始化微企鹅杯 S1 数据库（SQLite 或 PostgreSQL）。

- SQLite：默认 db/weipenguin.db，可用 DB_PATH 环境变量或 --sqlite PATH 覆盖。
- PostgreSQL：设置 DATABASE_URL 时使用（Neon / 本地 PG）。
- 优先调用 app.db.init_db()（与线上冷启动同一路径）；若 app.db 尚未就绪，
  则直接执行 db/schema.sql 或 db/schema.postgres.sql。
- 初始化是幂等的（IF NOT EXISTS / INSERT OR IGNORE / ON CONFLICT DO NOTHING）。

用法：
  .venv/bin/python scripts/init_db.py --check
  DB_PATH=/tmp/wpc_p0.db .venv/bin/python scripts/init_db.py --check
  .venv/bin/python scripts/init_db.py --sqlite db/weipenguin.db
  DATABASE_URL=postgresql://user:pass@host/db .venv/bin/python scripts/init_db.py --check
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

SCHEMA_SQLITE = ROOT / "db" / "schema.sql"
SCHEMA_POSTGRES = ROOT / "db" / "schema.postgres.sql"
DEFAULT_SQLITE = ROOT / "db" / "weipenguin.db"
EXPECTED_TITLE_COUNT = 22


# ---------------------------------------------------------------------------
# 目标解析
# ---------------------------------------------------------------------------
def resolve_target(sqlite_arg: str | None) -> tuple[str, Path | str]:
    """返回 ('sqlite', Path) 或 ('postgres', url)。同时把环境变量摆成 app.db 期望的样子。"""
    if sqlite_arg:
        path = Path(sqlite_arg).expanduser().resolve()
        os.environ["DB_PATH"] = str(path)
        os.environ.pop("DATABASE_URL", None)  # --sqlite 显式优先
        return "sqlite", path

    database_url = os.environ.get("DATABASE_URL", "").strip()
    if database_url:
        return "postgres", database_url

    raw = os.environ.get("DB_PATH", "").strip()
    path = Path(raw).expanduser().resolve() if raw else DEFAULT_SQLITE
    os.environ["DB_PATH"] = str(path)
    return "sqlite", path


# ---------------------------------------------------------------------------
# 初始化
# ---------------------------------------------------------------------------
def _init_via_app_db(sqlite_path: Path | None) -> str | None:
    """优先走 app.db.init_db()；模块不存在/无该函数时返回 None。"""
    try:
        from app import db as app_db  # type: ignore
    except Exception:
        return None
    init_db = getattr(app_db, "init_db", None)
    if not callable(init_db):
        return None
    if sqlite_path is not None:
        # 兼容按配置模块取路径的 app.db 实现（当前 app.db 走环境变量 DB_PATH）
        try:
            from app import config as app_config  # type: ignore

            if hasattr(app_config, "DB_PATH"):
                app_config.DB_PATH = Path(sqlite_path)
        except Exception:
            pass
    result = init_db()
    if result:
        return str(result)
    # app.db.init_db() 约定返回 None：按目标回填可读标签
    return str(sqlite_path) if sqlite_path is not None else "PostgreSQL"


def _init_sqlite_direct(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(SCHEMA_SQLITE.read_text(encoding="utf-8"))
        conn.commit()
    finally:
        conn.close()
    return str(path)


def _engine_from_url(url: str):
    from sqlalchemy import create_engine
    from sqlalchemy.engine import make_url
    from sqlalchemy.pool import NullPool

    parsed = make_url(url)
    if parsed.get_backend_name() in ("postgres", "postgresql"):
        parsed = parsed.set(drivername="postgresql+psycopg")
    return create_engine(
        parsed,
        poolclass=NullPool,
        connect_args={"connect_timeout": 10, "prepare_threshold": None},
    )


def _init_pg_direct(url: str) -> str:
    engine = _engine_from_url(url)
    try:
        with engine.begin() as conn:
            raw = conn.connection.driver_connection
            raw.execute(SCHEMA_POSTGRES.read_text(encoding="utf-8"), prepare=False)
    finally:
        engine.dispose()
    return "PostgreSQL"


def init_database(backend: str, target: Path | str) -> str:
    if backend == "sqlite":
        path = Path(target)
        result = _init_via_app_db(path)
        if result is None:
            print("提示：未加载到 app.db.init_db，直接执行 db/schema.sql", file=sys.stderr)
            result = _init_sqlite_direct(path)
        return result
    result = _init_via_app_db(None)
    if result is None:
        print("提示：未加载到 app.db.init_db，直接执行 db/schema.postgres.sql", file=sys.stderr)
        result = _init_pg_direct(str(target))
    return result


# ---------------------------------------------------------------------------
# 校验
# ---------------------------------------------------------------------------
def verify_sqlite(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"数据库文件不存在：{path}")
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            )
        ]
        titles = conn.execute("SELECT count(*) FROM title_defs").fetchone()[0]
        fk_rows = list(conn.execute("PRAGMA foreign_key_check"))
    finally:
        conn.close()
    return {
        "backend": "sqlite",
        "target": str(path),
        "tables": tables,
        "title_defs": titles,
        "foreign_key_violations": fk_rows,
    }


def verify_postgres(engine) -> dict:
    from sqlalchemy import text

    with engine.connect() as conn:
        titles = conn.execute(text("SELECT count(*) FROM title_defs")).scalar_one()
        tables = [
            row[0]
            for row in conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE' "
                    "ORDER BY table_name"
                )
            )
        ]
    return {
        "backend": "postgres",
        "target": str(engine.url.render_as_string(hide_password=True)),
        "tables": tables,
        "title_defs": int(titles),
        "foreign_key_violations": [],
    }


def _pg_engine():
    try:
        from app import db as app_db  # type: ignore

        engine_fn = getattr(app_db, "engine", None)
        if callable(engine_fn):
            return engine_fn()
    except Exception:
        pass
    return _engine_from_url(os.environ["DATABASE_URL"])


def verify_database(backend: str, target: Path | str) -> dict:
    if backend == "sqlite":
        return verify_sqlite(Path(target))
    return verify_postgres(_pg_engine())


def report(info: dict) -> bool:
    """打印校验结果；返回是否通过。"""
    ok = info["title_defs"] == EXPECTED_TITLE_COUNT and not info["foreign_key_violations"]
    print(f"校验目标：{info['target']}")
    print(f"数据表：{len(info['tables'])} 张")
    print(f"title_defs：{info['title_defs']} 条（期望 {EXPECTED_TITLE_COUNT}）")
    if info["backend"] == "sqlite":
        violations = info["foreign_key_violations"]
        if violations:
            print(f"外键检查：失败（{len(violations)} 行）")
            for row in violations[:10]:
                print(f"  {row}")
        else:
            print("外键检查：通过（PRAGMA foreign_key_check 无输出）")
    else:
        print("外键检查：由 PostgreSQL 外键约束保证")
    return ok


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="初始化微企鹅杯 S1 数据库（SQLite / PostgreSQL，幂等）。",
        epilog="默认 SQLite 路径为 db/weipenguin.db；设置 DATABASE_URL 则走 PostgreSQL。",
    )
    parser.add_argument(
        "--sqlite",
        metavar="PATH",
        help="指定 SQLite 文件路径（等价于 DB_PATH，并忽略 DATABASE_URL）",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="初始化后校验：表数量、title_defs=22、SQLite PRAGMA foreign_key_check",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    backend, target = resolve_target(args.sqlite)

    result = init_database(backend, target)
    print(f"数据库就绪：{result}")

    if args.check:
        info = verify_database(backend, target)
        if not report(info):
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
