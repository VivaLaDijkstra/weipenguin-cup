"""P1-C grudge board tests: established relations only, encounter aggregation,
privacy (no one-way raw fills or private fields), anonymized players.

All data is synthetic; uses the per-test isolated SQLite DB.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import text

from app import clock, db
from app.services import season as season_service

FIXED_NOW_MS = 1_767_225_600_000


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _seed_players(count: int = 20, willing_first: int = 5) -> list[int]:
    ids: list[int] = []
    with db.write_connect() as conn:
        for i in range(count):
            ids.append(
                int(
                    conn.execute(
                        text(
                            "INSERT INTO players "
                            "  (nickname, password_hash, mmr, steam_friend_code, positions, "
                            "   intro, willing_captain, status) "
                            "VALUES (:nick, 'scrypt$aa$bb', :mmr, :steam, '1,3', :intro, "
                            "        :willing, 'registered') RETURNING id"
                        ),
                        {
                            "nick": f"选手{i + 1:02d}",
                            "mmr": 4000 + i * 50,
                            "steam": f"98765{i:05d}",
                            "intro": f"介绍{i + 1}",
                            "willing": 1 if i < willing_first else 0,
                        },
                    ).scalar_one()
                )
            )
    return ids


def _code(index: int) -> str:
    return f"98765{index:05d}"


def _add_relation(a: int, b: int | None, to_steam_id: str, kind: str) -> None:
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO player_relations "
                "  (from_player, to_player, to_steam_id, kind) "
                "VALUES (:a, :b, :steam, :kind)"
            ),
            {"a": a, "b": b, "steam": to_steam_id, "kind": kind},
        )


def test_grudges_empty_without_season(app_client):
    resp = app_client.get("/api/grudges")
    assert resp.status_code == 200
    assert resp.json() == {
        "status": None,
        "settled_periods": 0,
        "grudges": [],
        "bonds": [],
    }


def test_grudges_shows_only_established_no_oneway_or_private_fields(
    app_client, fixed_clock
):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO seasons (name, status, periods_total) "
                "VALUES ('S1', 'signup', 4)"
            )
        )
    ids = _seed_players()
    # mutual rivals 01-02 -> grudge; mixed 01/05 -> grudge; mutual allies 03-04 -> bond.
    _add_relation(ids[0], ids[1], _code(1), "rival")
    _add_relation(ids[1], ids[0], _code(0), "rival")
    _add_relation(ids[0], ids[4], _code(4), "ally")
    _add_relation(ids[4], ids[0], _code(0), "rival")
    _add_relation(ids[2], ids[3], _code(3), "ally")
    _add_relation(ids[3], ids[2], _code(2), "ally")
    # One-way 02 -> 06 must never appear.
    _add_relation(ids[1], ids[5], _code(5), "rival")
    with db.write_connect() as conn:
        season_service.close_registration(conn)

    resp = app_client.get("/api/grudges")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "score_public"
    assert body["settled_periods"] == 0
    assert len(body["grudges"]) == 2
    assert len(body["bonds"]) == 1

    by_pair = {frozenset((g["player_a"]["player_id"], g["player_b"]["player_id"])): g for g in body["grudges"]}
    mutual = by_pair[frozenset((ids[0], ids[1]))]
    assert mutual["origin"] == "mutual_rival"
    assert mutual["a_fill"] == "rival" and mutual["b_fill"] == "rival"
    assert mutual["met"] is False
    assert mutual["encounter_count"] == 0
    assert mutual["waiting_periods"] == 0
    assert mutual["last_period_no"] is None
    assert mutual["encounters"] == []
    assert mutual["player_a"]["nickname"] == "选手01"
    assert mutual["player_b"]["nickname"] == "选手02"

    mixed = by_pair[frozenset((ids[0], ids[4]))]
    assert mixed["origin"] == "mixed"
    assert mixed["a_fill"] == "ally" and mixed["b_fill"] == "rival"

    bond = body["bonds"][0]
    assert bond["origin"] == "mutual_ally"
    assert frozenset((bond["player_a"]["player_id"], bond["player_b"]["player_id"])) == frozenset((ids[2], ids[3]))
    assert "encounters" not in bond and "met" not in bond

    text_body = resp.text
    assert "选手06" not in text_body
    assert "9876500001" not in text_body
    assert "scrypt$aa$bb" not in text_body
    assert "steam" not in text_body


def test_grudges_encounter_aggregation_anonymized_and_settled_periods(
    app_client, fixed_clock
):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    with db.write_connect() as conn:
        sid = int(
            conn.execute(
                text(
                    "INSERT INTO seasons (name, status, periods_total) "
                    "VALUES ('S1', 'signup', 4) RETURNING id"
                )
            ).scalar_one()
        )
    ids = _seed_players()
    _add_relation(ids[0], ids[1], _code(1), "rival")
    _add_relation(ids[1], ids[0], _code(0), "rival")
    _add_relation(ids[0], ids[4], _code(4), "ally")
    _add_relation(ids[4], ids[0], _code(0), "rival")
    with db.write_connect() as conn:
        season_service.close_registration(conn)

    grudge_pair = {
        frozenset((g["player_a"]["player_id"], g["player_b"]["player_id"])): g
        for g in app_client.get("/api/grudges").json()["grudges"]
    }[frozenset((ids[0], ids[1]))]
    rel_id = grudge_pair["relation_id"]

    # Two settled periods with one encounter each, latest winner = ids[0].
    with db.write_connect() as conn:
        for period_no, winner, loser, match_offset in (
            (1, ids[1], ids[0], 10),
            (2, ids[0], ids[1], 20),
        ):
            period_id = int(
                conn.execute(
                    text(
                        "INSERT INTO periods (season_id, period_no, status) "
                        "VALUES (:sid, :no, 'settled') RETURNING id"
                    ),
                    {"sid": sid, "no": period_no},
                ).scalar_one()
            )
            team_ids = []
            for seed_no in (1, 2):
                team_ids.append(
                    int(
                        conn.execute(
                            text(
                                "INSERT INTO period_teams (period_id, seed_no, captain_id, team_sp) "
                                "VALUES (:pid, :seed, :captain, 45) RETURNING id"
                            ),
                            {
                                "pid": period_id,
                                "seed": seed_no,
                                "captain": ids[10 + period_no + seed_no],
                            },
                        ).scalar_one()
                    )
                )
            winner_team = team_ids[0] if winner == ids[0] else team_ids[1]
            match_id = int(
                conn.execute(
                    text(
                        "INSERT INTO period_matches "
                        "  (period_id, stage, slot, team_a, team_b, status, winner_team, "
                        "   recorded_at, played_at) "
                        "VALUES (:pid, 'semi', 1, :a, :b, 'done', :winner, :now, :now) "
                        "RETURNING id"
                    ),
                    {
                        "pid": period_id,
                        "a": team_ids[0],
                        "b": team_ids[1],
                        "winner": winner_team,
                        "now": clock.db_now(),
                    },
                ).scalar_one()
            )
            conn.execute(
                text(
                    "INSERT INTO encounters "
                    "  (season_id, period_id, match_id, relation_id, winner_id, loser_id) "
                    "VALUES (:sid, :pid, :mid, :rid, :winner, :loser)"
                ),
                {
                    "sid": sid,
                    "pid": period_id,
                    "mid": match_id,
                    "rid": rel_id,
                    "winner": winner,
                    "loser": loser,
                },
            )
        # A drafted (unsettled) period with a stray encounter row must not count.
        extra_period = int(
            conn.execute(
                text(
                    "INSERT INTO periods (season_id, period_no, status) "
                    "VALUES (:sid, 3, 'drafted') RETURNING id"
                ),
                {"sid": sid},
            ).scalar_one()
        )
        extra_team = int(
            conn.execute(
                text(
                    "INSERT INTO period_teams (period_id, seed_no, captain_id, team_sp) "
                    "VALUES (:pid, 1, :captain, 45) RETURNING id"
                ),
                {"pid": extra_period, "captain": ids[15]},
            ).scalar_one()
        )
        extra_match = int(
            conn.execute(
                text(
                    "INSERT INTO period_matches "
                    "  (period_id, stage, slot, team_a, team_b, status, winner_team, "
                    "   recorded_at, played_at) "
                    "VALUES (:pid, 'semi', 1, :a, :a, 'done', :a, :now, :now) RETURNING id"
                ),
                {"pid": extra_period, "a": extra_team, "now": clock.db_now()},
            ).scalar_one()
        )
        conn.execute(
            text(
                "INSERT INTO encounters "
                "  (season_id, period_id, match_id, relation_id, winner_id, loser_id) "
                "VALUES (:sid, :pid, :mid, :rid, :winner, :loser)"
            ),
            {
                "sid": sid,
                "pid": extra_period,
                "mid": extra_match,
                "rid": rel_id,
                "winner": ids[0],
                "loser": ids[1],
            },
        )
        # Anonymize 选手02: board keeps the relation but shows the new name only.
        conn.execute(
            text(
                "UPDATE players SET status = 'withdrawn', anonymized_at = :now, "
                "       nickname = :new WHERE id = :pid"
            ),
            {"now": clock.db_now(), "new": f"已删除-{ids[1]}", "pid": ids[1]},
        )

    body = app_client.get("/api/grudges").json()
    assert body["settled_periods"] == 2
    assert all(g["last_period_no"] in (None, 1, 2) for g in body["grudges"])
    by_pair = {
        frozenset((g["player_a"]["player_id"], g["player_b"]["player_id"])): g
        for g in body["grudges"]
    }
    met = by_pair[frozenset((ids[0], ids[1]))]
    assert met["met"] is True
    assert met["encounter_count"] == 2
    assert met["periods_met"] == 2
    assert met["waiting_periods"] == 0
    assert met["last_period_no"] == 2
    assert met["last_winner_player_id"] == ids[0]
    assert met["last_winner_nickname"] == "选手01"
    assert [e["period_no"] for e in met["encounters"]] == [1, 2]
    # Old nickname of the anonymized player is gone from the payload.
    assert "选手02" not in app_client.get("/api/grudges").text
    assert f"已删除-{ids[1]}" in app_client.get("/api/grudges").text

    unmet = by_pair[frozenset((ids[0], ids[4]))]
    assert unmet["met"] is False
    assert unmet["encounter_count"] == 0
    assert unmet["waiting_periods"] == 2
    assert unmet["last_period_no"] is None
