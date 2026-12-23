"""Regression: no_show alone must not require played_at on first result."""
from __future__ import annotations

from sqlalchemy import text

from app import db
from tests.p4_helpers import iso, FIXED_NOW_MS
from tests.test_p3_bracket import _post_result, _seed_result_scene, _ops_login


def test_no_show_alone_does_not_require_played_at(app_client, fixed_clock, db_path):
    setup = _seed_result_scene()
    period_id = setup["period_id"]
    semi1, semi2, _final = setup["matches"]
    team_id = int(semi2["team_a"])
    out_id = int(setup["captains"][0])
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO roster_changes "
                "  (period_id, team_id, kind, seq, out_player_id, in_player_id, "
                "   note, decided_by, created_at) "
                "VALUES (:p, :t, 'no_show', 1, :out, NULL, '放鸽子', 'ops', :at)"
            ),
            {
                "p": period_id,
                "t": team_id,
                "out": out_id,
                "at": iso(FIXED_NOW_MS - 10_000),
            },
        )
    _ops_login(app_client)
    res = _post_result(
        app_client,
        semi2["id"],
        {"status": "done", "winner_team": int(semi2["team_b"])},
    )
    assert res["match"]["played_at"] == iso(FIXED_NOW_MS)

    # A less_one change still requires an explicit played_at for the first result.
    _post_result(app_client, semi2["id"], {"status": "pending"})
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO roster_changes "
                "  (period_id, team_id, kind, seq, out_player_id, in_player_id, "
                "   note, decided_by, created_at) "
                "VALUES (:p, :t, 'less_one', 2, :out, NULL, '缺人', 'ops', :at)"
            ),
            {
                "p": period_id,
                "t": team_id,
                "out": out_id,
                "at": iso(FIXED_NOW_MS - 5_000),
            },
        )
    missing = _post_result(
        app_client,
        semi2["id"],
        {"status": "done", "winner_team": int(semi2["team_b"])},
        expect=400,
    )
    assert missing["code"] == "validation_error"
    assert "played_at" in missing["detail"]
    del semi1
