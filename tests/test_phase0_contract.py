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

def test_title_defs_seed_upsert_corrects_stale_values(db_path: Path):
    """旧库里同 code 的错误分值/归属必须被 seed upsert 纠正（不能靠 ON CONFLICT DO NOTHING）。"""
    db_mod = pytest.importorskip("app.db")
    db_mod.init_db()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "UPDATE title_defs SET points=999, scope='captain', timing='once', description='stale' "
            "WHERE code='fenyoushenme'"
        )
        conn.commit()
    finally:
        conn.close()

    db_mod.init_db()

    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT name, points, scope, timing, description FROM title_defs WHERE code='fenyoushenme'"
        ).fetchone()
        total = conn.execute("SELECT count(*) FROM title_defs").fetchone()[0]
    finally:
        conn.close()
    assert total == 22
    assert row[0] == "分有什么用？"
    assert row[1] == 7
    assert row[2] == "pokemon"
    assert row[3] == "per_game"
    assert "总 SP" in row[4]


def test_draft_picks_selection_mode_actor_constraint(db_path: Path):
    """manual 必须 actor_id 非空；auto_timeout 必须 actor_id 为空（DB CHECK 兜底）。"""
    db_mod = pytest.importorskip("app.db")
    db_mod.init_db()
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("INSERT INTO seasons (name) VALUES ('S1')")
        season_id = conn.execute("SELECT id FROM seasons WHERE name='S1'").fetchone()[0]
        conn.execute("INSERT INTO periods (season_id, period_no) VALUES (?, 1)", (season_id,))
        period_id = conn.execute("SELECT id FROM periods WHERE period_no=1").fetchone()[0]
        conn.execute("INSERT INTO players (nickname) VALUES ('cap')")
        cap_id = conn.execute("SELECT id FROM players WHERE nickname='cap'").fetchone()[0]
        conn.execute("INSERT INTO players (nickname) VALUES ('pk')")
        pk_id = conn.execute("SELECT id FROM players WHERE nickname='pk'").fetchone()[0]
        conn.execute(
            "INSERT INTO period_teams (period_id, seed_no, captain_id) VALUES (?, 1, ?)",
            (period_id, cap_id),
        )
        team_id = conn.execute("SELECT id FROM period_teams WHERE period_id=?", (period_id,)).fetchone()[0]

        def insert(mode, actor):
            conn.execute(
                "INSERT INTO draft_picks (period_id, pick_no, round_no, team_id, captain_id, actor_id, "
                "player_id, selection_mode, sp, started_at_ms, ended_at_ms) "
                "VALUES (?, 1, 1, ?, ?, ?, ?, ?, 50, 0, 1)",
                (period_id, team_id, cap_id, actor, pk_id, mode),
            )

        with pytest.raises(sqlite3.IntegrityError):
            insert("manual", None)
        with pytest.raises(sqlite3.IntegrityError):
            insert("auto_timeout", cap_id)
        insert("manual", cap_id)
        assert conn.execute("SELECT count(*) FROM draft_picks").fetchone()[0] == 1
    finally:
        conn.close()
