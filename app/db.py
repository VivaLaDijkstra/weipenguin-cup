"""数据库连接辅助（SQLAlchemy 2 Core Connection + 原生 SQL）。

- 设置环境变量 DATABASE_URL 时使用 PostgreSQL（线上 Neon，`NullPool`）；
- 否则使用 SQLite：路径取环境变量 DB_PATH，缺省 `db/weipenguin.db`
  （相对路径以仓库根目录为基准，自动创建父目录）。
- SQLite 写事务只在写路径显式 `BEGIN IMMEDIATE`（见 `write_tx` / `write_connect`），
  只读查询不获取全局写锁。
- `init_db()` 执行 `db/schema.sql`（SQLite）或 `db/schema.postgres.sql`（PG），
  不在此创建任何表；schema 文件本身幂等。
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.pool import NullPool, StaticPool

from app.config import REPO_ROOT, env

DEFAULT_DB_PATH = "db/weipenguin.db"
SQLITE_SCHEMA_PATH = REPO_ROOT / "db" / "schema.sql"
POSTGRES_SCHEMA_PATH = REPO_ROOT / "db" / "schema.postgres.sql"

_engines: dict[str, Engine] = {}


def _normalize_postgres_url(url: str) -> str:
    """`postgres://` → `postgresql://`；已安装 psycopg 3 时用 `postgresql+psycopg://`。"""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        try:
            import psycopg  # noqa: F401
        except ModuleNotFoundError:
            return url  # 交给 SQLAlchemy 默认驱动（psycopg2）
        return "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def resolve_database_url() -> str:
    """解析当前生效的 SQLAlchemy 数据库 URL。"""
    database_url = env("DATABASE_URL")
    if database_url:
        return _normalize_postgres_url(database_url)

    raw_path = env("DB_PATH") or DEFAULT_DB_PATH
    if raw_path == ":memory:":
        return "sqlite:///:memory:"
    path = Path(raw_path).expanduser()
    if not path.is_absolute():
        path = REPO_ROOT / path
    return f"sqlite:///{path}"


def _sqlite_database_info(url: str) -> tuple[str, bool]:
    """返回 (用于建 engine 的 URL, 是否内存库)；文件库自动创建父目录。"""
    parsed = make_url(url)
    database = parsed.database or ""
    is_memory = database in ("", ":memory:") or parsed.query.get("mode") == "memory"
    if is_memory:
        return parsed.render_as_string(hide_password=False), True
    path = Path(database)
    path.parent.mkdir(parents=True, exist_ok=True)
    if str(path) != database:
        url = parsed.set(database=str(path)).render_as_string(hide_password=False)
    return url, False


def _create_sqlite_engine(url: str) -> Engine:
    url, is_memory = _sqlite_database_info(url)
    if is_memory:
        eng = create_engine(url, connect_args={"check_same_thread": False}, poolclass=StaticPool)
    else:
        eng = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(eng, "connect")
    def _on_sqlite_connect(dbapi_connection, _record) -> None:  # pragma: no cover - 驱动回调
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            if not is_memory:
                cursor.execute("PRAGMA journal_mode=WAL")
        finally:
            cursor.close()

    return eng


def engine(url: str | None = None) -> Engine:
    """返回（按 URL 缓存的）SQLAlchemy Engine。"""
    resolved = resolve_database_url() if url is None else _normalize_postgres_url(url)
    existing = _engines.get(resolved)
    if existing is not None:
        return existing
    if resolved.startswith("sqlite"):
        eng = _create_sqlite_engine(resolved)
    else:
        eng = create_engine(resolved, poolclass=NullPool)
    _engines[resolved] = eng
    return eng


def reset_engine() -> None:
    """释放并清空 engine 缓存（测试切换 DATABASE_URL / DB_PATH 时调用）。"""
    for eng in list(_engines.values()):
        eng.dispose()
    _engines.clear()


@contextmanager
def connect(url: str | None = None) -> Iterator[Connection]:
    """只读/普通连接；退出时自动关闭（未提交事务回滚）。"""
    with engine(url).connect() as conn:
        yield conn


def is_sqlite(conn: Connection) -> bool:
    return conn.dialect.name == "sqlite"


def is_postgres(conn: Connection) -> bool:
    return conn.dialect.name == "postgresql"


@contextmanager
def write_tx(conn: Connection) -> Iterator[Connection]:
    """在 ``conn`` 上执行写事务。

    - SQLite：先显式 `BEGIN IMMEDIATE` 拿写锁（若连接上已有只读自动事务则先结束它）；
      正常退出 commit，异常 rollback。
    - PostgreSQL：普通事务（SQLAlchemy 自动 BEGIN），需要行锁的调用方在事务内
      `SELECT ... FOR UPDATE`；正常退出 commit，异常 rollback。
    """
    if is_sqlite(conn):
        if conn.in_transaction():
            conn.rollback()
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        if conn.in_transaction():
            conn.rollback()
        raise
    else:
        conn.commit()


@contextmanager
def write_connect(url: str | None = None) -> Iterator[Connection]:
    """打开连接并直接进入写事务（`connect` + `write_tx` 的便捷组合）。"""
    with connect(url) as conn:
        with write_tx(conn) as tx:
            yield tx


def init_db(url: str | None = None) -> None:
    """执行 schema 文件建库/补表（幂等）。

    SQLite 执行 `db/schema.sql`（沿用连接的 `PRAGMA foreign_keys=ON`）；
    PostgreSQL 执行 `db/schema.postgres.sql`。schema 文件缺失时抛 FileNotFoundError。
    """
    eng = engine(url)
    if eng.dialect.name == "postgresql":
        schema_path = POSTGRES_SCHEMA_PATH
    else:
        schema_path = SQLITE_SCHEMA_PATH
    if not schema_path.is_file():
        raise FileNotFoundError(f"找不到 schema 文件：{schema_path}")
    sql = schema_path.read_text(encoding="utf-8")

    if eng.dialect.name == "sqlite":
        with eng.connect() as conn:
            raw = conn.connection.driver_connection
            raw.executescript(sql)
    else:
        with eng.begin() as conn:
            conn.exec_driver_sql(sql)


def db_now(dt: datetime | None = None) -> str:
    """UTC ISO8601 文本时间：`YYYY-MM-DDTHH:MM:SS.ffffff+00:00`（定长、可字典序比较）。"""
    if dt is None:
        dt = datetime.now(timezone.utc)
    elif dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.isoformat(timespec="microseconds")
