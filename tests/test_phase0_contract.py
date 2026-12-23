"""Phase 0 contract smoke tests.

These tests only rely on the frozen Phase 0 contract (22 ``title_defs``,
``/api/health``, key tables in ``db/schema.sql``).  Modules created by other
Phase 0 agents are imported lazily and skipped if they do not exist yet.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_SQL = REPO_ROOT / "db" / "schema.sql"

REQUIRED_KEY_TABLES = (
    "title_defs",
    "draft_picks",
    "draft_events",
    "period_captains",
    "period_acting_captains",
    "roster_changes",
)

_CREATE_TABLE_RE = re.compile(
    r"CREATE\s+TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?[\"`\[]?([A-Za-z_][A-Za-z0-9_]*)",
    re.IGNORECASE,
)


def test_schema_sql_declares_key_tables():
    if not SCHEMA_SQL.is_file():
        pytest.skip("db/schema.sql 尚未创建")
    sql = SCHEMA_SQL.read_text(encoding="utf-8")
    tables = {match.group(1).lower() for match in _CREATE_TABLE_RE.finditer(sql)}
    missing = [table for table in REQUIRED_KEY_TABLES if table not in tables]
    assert not missing, f"db/schema.sql 缺少关键表: {missing}"


def test_init_db_seeds_22_title_defs(db_path: Path):
    db_mod = pytest.importorskip("app.db")
    init_db = getattr(db_mod, "init_db", None)
    if not callable(init_db):
        pytest.skip("app.db.init_db 尚未实现")

    init_db()
    init_db()  # idempotent re-run must not duplicate seeds

    assert db_path.exists(), "init_db 应写入 DB_PATH 指向的临时库"
    uri = db_path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        total = conn.execute("SELECT count(*) FROM title_defs").fetchone()[0]
        distinct_codes = conn.execute("SELECT count(DISTINCT code) FROM title_defs").fetchone()[0]
    finally:
        conn.close()
    assert total == 22
    assert distinct_codes == 22


def test_health_endpoint(app_client):
    response = app_client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body.get("ok") is True
