"""P5 archive tests: ``GET /api/bracket?period=all|N`` (read-only past periods).

Covers period selection on the latest season (default/latest unchanged,
explicit ``period_no`` lookup, ``all`` alias), validation (400
``validation_error`` / 404 ``not_found``), drafted/settled vs pending/idle
empty states, archive metadata (``periods``/``is_current``/``archived``) and
public payload privacy.  All data is synthetic; every test uses the isolated
temp SQLite DB from ``tests/conftest.py``.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from app import db
from tests.p4_helpers import (
    DAY_MS,
    FIXED_NOW_MS,
    add_period,
    iso,
    ops_login,
    post_result,
    rows,
    seed_scene,
)

FORBIDDEN_KEYS = {
    "steam_friend_code",
    "wechat_nick",
    "password_hash",
    "signup_ip_hash",
    "intro",
    "session",
    "token_hash",
}


def _get_bracket(client, period: Any = None) -> dict[str, Any]:
    params = {} if period is None else {"period": period}
    resp = client.get("/api/bracket", params=params)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _set_period_status(period_id: int, status: str, *, settled_at: str | None = None) -> None:
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE periods SET status = :status, settled_at = :settled_at "
                " WHERE id = :pid"
            ),
            {"status": status, "settled_at": settled_at, "pid": int(period_id)},
        )


def _collect_keys(value: Any, out: set[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            out.add(str(key))
            _collect_keys(item, out)
    elif isinstance(value, list):
        for item in value:
            _collect_keys(item, out)


def _assert_period_summary(entry: dict[str, Any], period_no: int, status: str) -> None:
    assert set(entry) == {"id", "period_no", "status", "drafted_at", "settled_at"}
    assert entry["period_no"] == period_no
    assert entry["status"] == status
    assert isinstance(entry["id"], int) and entry["id"] > 0


def test_bracket_period_default_latest_and_archived_past_period(
    app_client, fixed_clock, fixed_rng, db_path
):
    scene = seed_scene(
        periods_total=4,
        period_status="drafting",
        finalize=True,
        season_name="ArchiveS1",
    )
    p1_id = int(scene["period_id"])
    p1_team_ids = set(scene["teams"].values())
    p1_match_ids = set(scene["match_ids"])
    assert len(p1_match_ids) == 3

    # Record a semi result on period 1 so archived matches carry results.
    ops_login(app_client)
    semi1 = next(
        m for m in scene["match_rows"] if m["stage"] == "semi" and int(m["slot"]) == 1
    )
    post_result(
        app_client,
        semi1["id"],
        semi1["team_a"],
        score_a=2,
        score_b=1,
        note="往期半决赛",
    )

    # Period 2 is drafted with its own teams/pairings/matches; it becomes latest.
    p2_completed = FIXED_NOW_MS + DAY_MS
    fixed_clock.set(p2_completed)
    p2 = add_period(scene, period_no=2, completed_ms=p2_completed, finalize=True)
    p2_id = int(p2["period_id"])
    p2_team_ids = set(p2["teams"].values())
    p2_match_ids = set(p2["match_ids"])
    assert p1_team_ids.isdisjoint(p2_team_ids)
    assert p1_match_ids.isdisjoint(p2_match_ids)

    # Default / all / explicit current period all target the latest period (2).
    default_body = _get_bracket(app_client)
    all_body = _get_bracket(app_client, "all")
    p2_body = _get_bracket(app_client, "2")
    assert default_body == all_body == p2_body
    assert default_body["period"]["id"] == p2_id
    assert default_body["period"]["period_no"] == 2
    assert default_body["is_current"] is True
    assert default_body["archived"] is False
    assert {t["team_id"] for t in default_body["teams"]} == p2_team_ids
    assert {m["id"] for m in default_body["matches"]} == p2_match_ids
    assert all(m["period_id"] == p2_id for m in default_body["matches"])
    assert len(default_body["schemes"]) == 3

    # Explicit period=1 returns period 1's own teams/schemes/matches/final/stats.
    archived = _get_bracket(app_client, "1")
    assert archived["period"]["id"] == p1_id
    assert archived["period"]["period_no"] == 1
    assert archived["period"]["status"] == "drafted"
    assert archived["is_current"] is False
    assert archived["archived"] is True
    assert archived["season"]["id"] == default_body["season"]["id"]
    assert archived["league_url"] == default_body["league_url"]
    assert {t["team_id"] for t in archived["teams"]} == p1_team_ids
    assert {m["id"] for m in archived["matches"]} == p1_match_ids
    assert all(m["period_id"] == p1_id for m in archived["matches"])
    assert len(archived["schemes"]) == 3
    assert archived["chosen_scheme_no"] in (1, 2, 3)
    assert archived["final"]["stage"] == "final"
    assert archived["next_match"] is not None
    assert archived["next_match"]["id"] in p1_match_ids
    archived_semi1 = next(m for m in archived["matches"] if m["id"] == semi1["id"])
    assert archived_semi1["status"] == "done"
    assert archived_semi1["winner_team"] == semi1["team_a"]
    assert archived_semi1["note"] == "往期半决赛"
    # Report links are id-based; every archived match exposes a usable id.
    assert all(isinstance(m["id"], int) and m["id"] > 0 for m in archived["matches"])

    # The periods list always describes all periods of the season (ascending).
    assert [p["period_no"] for p in archived["periods"]] == [1, 2]
    assert [p["period_no"] for p in default_body["periods"]] == [1, 2]
    _assert_period_summary(archived["periods"][0], 1, "drafted")
    _assert_period_summary(archived["periods"][1], 2, "drafted")
    assert archived["periods"][0]["id"] == p1_id
    assert archived["periods"][1]["id"] == p2_id
    assert archived["periods"][0]["drafted_at"] is not None
    assert archived["periods"][0]["settled_at"] is None

    # Once period 1 is settled, its archive view stays available and reports
    # the settled summary; the latest period default is unchanged.
    settled_at = iso(FIXED_NOW_MS + 2 * DAY_MS)
    _set_period_status(p1_id, "settled", settled_at=settled_at)
    settled_archived = _get_bracket(app_client, "1")
    assert settled_archived["period"]["status"] == "settled"
    assert settled_archived["period"]["settled_at"] == settled_at
    assert settled_archived["archived"] is True
    assert {m["id"] for m in settled_archived["matches"]} == p1_match_ids
    assert len(settled_archived["teams"]) == 4
    _assert_period_summary(settled_archived["periods"][0], 1, "settled")
    assert settled_archived["periods"][0]["settled_at"] == settled_at
    assert _get_bracket(app_client)["period"]["id"] == p2_id
    assert _get_bracket(app_client)["periods"][0]["status"] == "settled"


def test_bracket_period_validation_errors(app_client, fixed_clock, db_path):
    # No season yet: invalid input is 400, explicit valid-looking period is 404.
    for raw in ("abc", "0", "-1", "1.5", "+1", " ", "true", "1e2", "一"):
        resp = app_client.get("/api/bracket", params={"period": raw})
        assert resp.status_code == 400, (raw, resp.text)
        payload = resp.json()
        assert payload["code"] == "validation_error"
        assert isinstance(payload["detail"], str) and payload["detail"]

    resp = app_client.get("/api/bracket?period=")
    assert resp.status_code == 400
    assert resp.json()["code"] == "validation_error"

    resp = app_client.get("/api/bracket", params={"period": "1"})
    assert resp.status_code == 404
    payload = resp.json()
    assert payload["code"] == "not_found"
    assert isinstance(payload["detail"], str) and payload["detail"]

    # Omitted / all / ALL with no season still return the stable empty payload.
    empty = _get_bracket(app_client)
    assert _get_bracket(app_client, "all") == empty
    assert _get_bracket(app_client, "ALL") == empty
    assert empty["season"] is None
    assert empty["periods"] == []
    assert empty["is_current"] is False and empty["archived"] is False

    scene = seed_scene(
        periods_total=2, period_status="drafting", finalize=True, season_name="ValidS1"
    )
    assert scene["period_no"] == 1

    # Nonexistent period_no in an existing season -> 404.
    resp = app_client.get("/api/bracket", params={"period": "99"})
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"

    # Negative / malformed values -> 400; period 0 is invalid too.
    for raw in ("0", "-2", "x", "1.0", ""):
        resp = app_client.get("/api/bracket", params={"period": raw})
        assert resp.status_code == 400, (raw, resp.text)
        assert resp.json()["code"] == "validation_error"

    # The only period is also the latest: explicit period=1 is current, not archived.
    p1 = _get_bracket(app_client, "1")
    assert p1["period"]["period_no"] == 1
    assert p1["is_current"] is True
    assert p1["archived"] is False
    assert p1 == _get_bracket(app_client)

    # Leading zeros still denote the same positive integer period.
    assert _get_bracket(app_client, "01")["period"]["period_no"] == 1


def test_bracket_period_lookup_is_scoped_to_latest_season(
    app_client, fixed_clock, fixed_rng, db_path
):
    old = seed_scene(
        periods_total=2, period_status="drafting", finalize=True, season_name="OldSeason"
    )
    # Players.nickname is globally unique; free the synthetic names for the
    # second (latest) season while keeping the old season/period rows intact.
    with db.write_connect() as conn:
        conn.execute(text("UPDATE players SET nickname = nickname || '-old'"))
    new = seed_scene(
        periods_total=2, period_status="drafting", finalize=True, season_name="NewSeason"
    )
    assert old["season_id"] != new["season_id"]

    body = _get_bracket(app_client, "1")
    assert body["season"]["id"] == new["season_id"]
    assert body["season"]["name"] == "NewSeason"
    assert body["period"]["id"] == new["period_id"]
    assert [p["period_no"] for p in body["periods"]] == [1]
    assert body["is_current"] is True and body["archived"] is False

    # A period_no that only exists on an older season is not found.
    old_p2 = add_period(old, period_no=2, finalize=False, period_status="idle", with_draft_state=False)
    assert rows("SELECT id FROM periods WHERE id = :p", {"p": old_p2["period_id"]})
    resp = app_client.get("/api/bracket", params={"period": "2"})
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"


def test_bracket_pending_or_idle_periods_return_empty_states(
    app_client, fixed_clock, fixed_rng, db_path
):
    scene = seed_scene(
        periods_total=3,
        period_status="drafting",
        finalize=True,
        season_name="EmptyStates",
    )
    p1_id = int(scene["period_id"])
    p1_match_ids = set(scene["match_ids"])

    # Period 2 exists but is idle (not yet drafted).
    p2 = add_period(
        scene,
        period_no=2,
        finalize=False,
        period_status="idle",
        with_draft_state=False,
    )
    p2_id = int(p2["period_id"])
    body = _get_bracket(app_client)
    assert body["period"]["id"] == p2_id
    assert body["period"]["period_no"] == 2
    assert body["period"]["status"] == "idle"
    assert body["is_current"] is True
    assert body["archived"] is False
    assert body["teams"] == []
    assert body["schemes"] == []
    assert body["chosen_scheme_no"] is None
    assert body["matches"] == []
    assert body["final"] is None and body["next_match"] is None
    assert [p["period_no"] for p in body["periods"]] == [1, 2]
    _assert_period_summary(body["periods"][0], 1, "drafted")
    _assert_period_summary(body["periods"][1], 2, "idle")

    # Explicit current period matches default; the earlier drafted period stays
    # fully readable as an archived snapshot.
    assert _get_bracket(app_client, "2") == body
    archived = _get_bracket(app_client, "1")
    assert archived["period"]["id"] == p1_id
    assert archived["period"]["status"] == "drafted"
    assert archived["is_current"] is False
    assert archived["archived"] is True
    assert len(archived["teams"]) == 4
    assert len(archived["schemes"]) == 3
    assert {m["id"] for m in archived["matches"]} == p1_match_ids

    # Non-drafted historical statuses also render an archived empty state.
    p3 = add_period(
        scene,
        period_no=3,
        finalize=False,
        period_status="boarding",
        with_draft_state=False,
    )
    p3_id = int(p3["period_id"])
    default_with_p3 = _get_bracket(app_client)
    assert default_with_p3["period"]["id"] == p3_id
    assert default_with_p3["period"]["status"] == "boarding"
    assert default_with_p3["teams"] == [] and default_with_p3["matches"] == []
    assert default_with_p3["is_current"] is True and default_with_p3["archived"] is False

    archived_idle = _get_bracket(app_client, "2")
    assert archived_idle["period"]["id"] == p2_id
    assert archived_idle["period"]["status"] == "idle"
    assert archived_idle["is_current"] is False
    assert archived_idle["archived"] is True
    assert archived_idle["teams"] == [] and archived_idle["schemes"] == []
    assert archived_idle["matches"] == [] and archived_idle["final"] is None
    assert [p["period_no"] for p in archived_idle["periods"]] == [1, 2, 3]

    # Archived period 1 remains intact after later periods are added.
    archived_p1 = _get_bracket(app_client, "1")
    assert archived_p1["archived"] is True
    assert {m["id"] for m in archived_p1["matches"]} == p1_match_ids


def test_bracket_archived_payload_privacy_unchanged(
    app_client, fixed_clock, fixed_rng, db_path
):
    scene = seed_scene(
        periods_total=2,
        period_status="drafting",
        finalize=True,
        season_name="PrivacyS2",
    )
    add_period(scene, period_no=2, finalize=False, period_status="idle", with_draft_state=False)

    archived = _get_bracket(app_client, "1")
    assert archived["archived"] is True
    assert len(archived["teams"]) == 4

    keys: set[str] = set()
    _collect_keys(archived, keys)
    assert not (keys & FORBIDDEN_KEYS)
    dumped = json.dumps(archived, ensure_ascii=False)
    for secret in ("98765100", "98765200", "98765300", "wx_cap_", "wx_extra_", "scrypt$"):
        assert secret not in dumped
