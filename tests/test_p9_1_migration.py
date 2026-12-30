"""P9.1 SQLite migration tests (TC-47).

Builds an old-schema SQLite database (P8/P9: periods.closed + close/reopen/
closed_at; old boarding_events without jump), runs ``scripts/migrate_s1.py``
and verifies the one-time, idempotent upgrade.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app import db
from scripts import migrate_s1

REPO_ROOT = Path(__file__).resolve().parents[1]
NOW = "2026-01-01T00:00:00.000000+00:00"

OLD_PERIODS_DDL = """CREATE TABLE IF NOT EXISTS periods (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  season_id        INTEGER NOT NULL REFERENCES seasons(id),
  period_no        INTEGER NOT NULL CHECK (period_no >= 1),
  status           TEXT    NOT NULL DEFAULT 'idle'
                   CHECK (status IN ('idle','boarding','closed','drafting','drafted','settled')),
  depart_epoch     INTEGER NOT NULL DEFAULT 0,
  close_epoch      INTEGER NOT NULL DEFAULT 0,
  reopen_epoch     INTEGER NOT NULL DEFAULT 0,
  clear_epoch      INTEGER NOT NULL DEFAULT 0,
  draft_epoch      INTEGER NOT NULL DEFAULT 0,
  boarding_seq     INTEGER NOT NULL DEFAULT 0,
  departed_at      TEXT,
  closed_at        TEXT,
  draft_started_at TEXT,
  drafted_at       TEXT,
  settled_at       TEXT,
  created_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00','now')),
  UNIQUE (season_id, period_no)
);

"""


def _old_schema_sql() -> str:
    sql = (REPO_ROOT / "db" / "schema.sql").read_text(encoding="utf-8")
    start = sql.index("CREATE TABLE IF NOT EXISTS periods (")
    end = sql.index("CREATE TABLE IF NOT EXISTS period_actions (", start)
    sql = sql[:start] + OLD_PERIODS_DDL + sql[end:]
    sql = sql.replace(
        "CHECK (action IN ('board','leave','jump'))",
        "CHECK (action IN ('board','leave'))",
    )
    return sql


def _build_old_db(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        conn.executescript(_old_schema_sql())
        conn.execute(
            "INSERT INTO seasons (id, name, status, periods_total, created_at) "
            "VALUES (1, 'S1', 'captains_set', 5, ?)",
            (NOW,),
        )
        players: list[tuple[int, str, int]] = []
        for idx in range(1, 5):
            players.append((idx, f"正式{idx}", 3000 + (idx - 1) * 200))
        players.append((5, "候补1", 3100))
        players.append((6, "候补2", 3700))
        for idx in range(7, 7 + 18):
            players.append((idx, f"选手{idx}", 4000 + idx))
        for pid, nick, mmr in players:
            conn.execute(
                "INSERT INTO players (id, nickname, password_hash, mmr, positions, "
                "steam_friend_code, willing_captain, status, created_at) "
                "VALUES (?, ?, 'scrypt$aa$bb', ?, '1,3', ?, 0, 'registered', ?)",
                (pid, nick, mmr, f"98765{pid:06d}", NOW),
            )
        ranking = [
            {"rank": idx, "player_id": pid, "substitute": False}
            for idx, pid in enumerate([1, 2, 3, 4], start=1)
        ] + [
            {"rank": 5, "player_id": 5, "substitute": True},
            {"rank": 6, "player_id": 6, "substitute": True},
        ]
        conn.execute(
            "INSERT INTO captain_vote_rounds "
            " (season_id, round_no, status, candidate_ids, slots, result, opened_at, closed_at) "
            "VALUES (1, 1, 'closed', ?, 4, ?, ?, ?)",
            (
                json.dumps([1, 2, 3, 4, 5, 6]),
                json.dumps({"ranking": ranking}),
                NOW,
                NOW,
            ),
        )
        for idx in (1, 2, 3, 4):
            conn.execute(
                "INSERT INTO season_captains "
                " (season_id, player_id, seed_no, elected_via, status, elected_at) "
                "VALUES (1, ?, ?, 'main', 'active', ?)",
                (idx, idx, NOW),
            )
        periods = [
            (1, 1, "closed", 5, 2, "2026-01-01T01:00:00.000000+00:00"),
            (2, 2, "boarding", 3, 4, None),
            (3, 3, "drafting", 7, 1, None),
            (4, 4, "drafted", 8, 1, None),
            (5, 5, "settled", 9, 1, None),
        ]
        for pid, no, status, draft_ep, seq, closed_at in periods:
            conn.execute(
                "INSERT INTO periods "
                " (id, season_id, period_no, status, depart_epoch, close_epoch, "
                "  reopen_epoch, clear_epoch, draft_epoch, boarding_seq, departed_at, "
                "  closed_at, draft_started_at, drafted_at, settled_at, created_at) "
                "VALUES (?, 1, ?, ?, 1, 1, 1, 1, ?, ?, ?, ?, NULL, NULL, NULL, ?)",
                (
                    pid,
                    no,
                    status,
                    draft_ep,
                    seq,
                    NOW if status != "idle" else None,
                    closed_at,
                    NOW,
                ),
            )
        # Old closed period pre-snapshot + stale seats (c4 absent; s5 present).
        conn.execute(
            "INSERT INTO period_roster (period_id, player_id, role, slot_no, mmr, sp) "
            "VALUES (1, 1, 'captain', 1, 3000, 30), (1, 7, 'pokemon', 1, 4007, 40)"
        )
        conn.execute(
            "INSERT INTO period_roster (period_id, player_id, role, slot_no, mmr, sp) "
            "VALUES (3, 1, 'captain', 1, 3000, 30), (5, 1, 'captain', 1, 3000, 30)"
        )
        for seed, pid in enumerate([1, 2, 3, 4], start=1):
            conn.execute(
                "INSERT INTO period_captains "
                " (period_id, player_id, seed_no, source, replaced_player_id) "
                "VALUES (1, ?, ?, 'captain', NULL)",
                (pid, seed),
            )
        for pid in (1, 2, 3, 5):
            conn.execute(
                "INSERT INTO period_captain_presence (period_id, player_id, present) "
                "VALUES (1, ?, 1)",
                (pid,),
            )
        # Boarding queue state preserved across migration.
        conn.execute(
            "INSERT INTO boardings (period_id, player_id, status, seq) "
            "VALUES (1, 7, 'on', 1), (1, 8, 'on', 2)"
        )
        conn.execute(
            "INSERT INTO boarding_events (period_id, player_id, action, seq) "
            "VALUES (1, 7, 'board', 1)"
        )
        # Historical close/reopen + old start_draft votes.
        for action, pid, epoch in (
            ("depart", 1, 0),
            ("close", 1, 0),
            ("reopen", 1, 1),
            ("start_draft", 1, 5),
            ("start_draft", 2, 3),
            ("start_draft", 3, 7),
        ):
            conn.execute(
                "INSERT INTO period_actions (period_id, action, epoch, captain_id) "
                "VALUES (?, ?, ?, ?)",
                (pid, action, epoch, 1),
            )
        conn.commit()
    finally:
        conn.close()


def test_sqlite_migration_old_periods_is_idempotent(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    _build_old_db(path)
    monkeypatch.setenv("DB_PATH", str(path))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_engine()
    try:
        migrate_s1.migrate_sqlite(path)
        migrate_s1.migrate_sqlite(path)  # idempotent rerun

        conn = sqlite3.connect(str(path))
        try:
            ddl = conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='periods'"
            ).fetchone()[0]
            assert "'closed'" not in ddl
            assert "close_epoch" not in ddl and "reopen_epoch" not in ddl
            cols = {row[1] for row in conn.execute("PRAGMA table_info(periods)")}
            assert "close_epoch" not in cols and "reopen_epoch" not in cols
            assert "closed_at" not in cols

            rows = {
                row[0]: row
                for row in conn.execute(
                    "SELECT id, status, draft_epoch, boarding_seq, departed_at "
                    "  FROM periods ORDER BY id"
                )
            }
            assert rows[1][1] == "boarding" and rows[1][2] == 6
            assert rows[1][3] == 2 and rows[1][4] is not None
            assert rows[2][1] == "boarding" and rows[2][2] == 4
            assert rows[3][1] == "drafting" and rows[3][2] == 7
            assert rows[4][1] == "drafted" and rows[4][2] == 8
            assert rows[5][1] == "settled" and rows[5][2] == 9

            # Queue / departure state / history preserved.
            boardings = conn.execute(
                "SELECT player_id, status, seq FROM boardings "
                " WHERE period_id=1 AND status='on' ORDER BY seq"
            ).fetchall()
            assert boardings == [(7, "on", 1), (8, "on", 2)]
            presence = conn.execute(
                "SELECT player_id FROM period_captain_presence "
                " WHERE period_id=1 AND present=1 ORDER BY player_id"
            ).fetchall()
            assert [r[0] for r in presence] == [1, 2, 3, 5]
            assert conn.execute(
                "SELECT COUNT(*) FROM boarding_events WHERE period_id=1"
            ).fetchone()[0] == 1

            # Old closed pre-snapshot removed; drafting/settled preserved.
            assert conn.execute(
                "SELECT COUNT(*) FROM period_roster WHERE period_id=1"
            ).fetchone()[0] == 0
            assert conn.execute(
                "SELECT COUNT(*) FROM period_roster WHERE period_id=3"
            ).fetchone()[0] == 1
            assert conn.execute(
                "SELECT COUNT(*) FROM period_roster WHERE period_id=5"
            ).fetchone()[0] == 1

            # Old start_draft votes removed for old closed/boarding; other
            # periods and legacy close/reopen history preserved.
            acts = conn.execute(
                "SELECT period_id, action, epoch FROM period_actions "
                " ORDER BY period_id, id"
            ).fetchall()
            assert (1, "start_draft", 5) not in acts
            assert (2, "start_draft", 3) not in acts
            assert (3, "start_draft", 7) in acts
            assert (1, "close", 0) in acts and (1, "reopen", 1) in acts
            assert (1, "depart", 0) in acts

            # Seats for old closed recalculated from presence/ranking: s5
            # replaces absent c4, seed ordered by MMR ascending.
            seats = conn.execute(
                "SELECT player_id, seed_no, source, replaced_player_id "
                " FROM period_captains WHERE period_id=1 ORDER BY seed_no"
            ).fetchall()
            assert [r[0] for r in seats] == [1, 5, 2, 3]
            assert [r[1] for r in seats] == [1, 2, 3, 4]
            assert seats[1][2] == "acting" and seats[1][3] == 4
            assert conn.execute(
                "SELECT COUNT(*) FROM period_acting_captains "
                " WHERE period_id=1 AND action='fill' AND player_id=5"
            ).fetchone()[0] >= 1

            # Old boarding_events CHECK accepts jump after upgrade.
            conn.execute(
                "INSERT INTO boarding_events (period_id, player_id, action, seq) "
                "VALUES (1, 7, 'jump', 1)"
            )
            conn.commit()
            assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        finally:
            conn.close()

        # Rerun must not delete new votes or bump epochs again.
        conn = sqlite3.connect(str(path))
        try:
            conn.execute(
                "INSERT INTO period_actions (period_id, action, epoch, captain_id) "
                "VALUES (2, 'start_draft', 4, 2)"
            )
            conn.commit()
        finally:
            conn.close()
        migrate_s1.migrate_sqlite(path)
        conn = sqlite3.connect(str(path))
        try:
            assert conn.execute(
                "SELECT draft_epoch, status FROM periods WHERE id=2"
            ).fetchone() == (4, "boarding")
            assert conn.execute(
                "SELECT COUNT(*) FROM period_actions "
                " WHERE period_id=2 AND action='start_draft' AND epoch=4"
            ).fetchone()[0] == 1
            assert conn.execute(
                "SELECT status FROM periods WHERE id=1"
            ).fetchone()[0] == "boarding"
        finally:
            conn.close()
    finally:
        db.reset_engine()
