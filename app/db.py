"""Database connections for local SQLite and hosted PostgreSQL."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from functools import lru_cache

from sqlalchemy import URL, Connection, create_engine, event, text
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.pool import NullPool

from app import config


@lru_cache
def engine() -> Engine:
    url = os.getenv("DATABASE_URL", "").strip()
    if url:
        address = make_url(url)
        if address.get_backend_name() not in ("postgres", "postgresql"):
            raise ValueError("DATABASE_URL must be a PostgreSQL URL")
        return create_engine(
            address.set(drivername="postgresql+psycopg"),
            poolclass=NullPool,
            connect_args={"connect_timeout": 10, "prepare_threshold": None},
        )
    if os.getenv("VERCEL"):
        raise RuntimeError("Set DATABASE_URL to a Neon connection string on Vercel")
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    local = create_engine(
        URL.create("sqlite", database=str(config.DB_PATH)),
        connect_args={"check_same_thread": False, "timeout": 10},
    )

    @event.listens_for(local, "connect")
    def enable_foreign_keys(connection, _):
        connection.execute("PRAGMA foreign_keys = ON")

    return local


def get_db() -> Iterator[Connection]:
    with engine().connect() as conn:
        yield conn


def init_db() -> str:
    target = engine()
    if target.dialect.name == "sqlite":
        with closing(sqlite3.connect(config.DB_PATH)) as conn:
            conn.executescript(config.SCHEMA_PATH.read_text(encoding="utf-8"))
        return str(config.DB_PATH)

    schema = config.SCHEMA_PATH.with_name("schema.postgres.sql").read_text(encoding="utf-8")
    with target.begin() as conn:
        # Serialize two deployment jobs initializing the same branch.
        conn.execute(text("SELECT pg_advisory_xact_lock(538821)"))
        conn.connection.driver_connection.execute(schema, prepare=False)
    return "PostgreSQL"
