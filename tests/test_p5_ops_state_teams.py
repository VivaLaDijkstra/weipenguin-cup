"""P5 ops state exposes replayed period teams and roster_changes."""
from __future__ import annotations

from tests.p4_helpers import ops_login, seed_scene


def _login_headers(client):
    token = ops_login(client)
    return token


def test_ops_state_replays_chained_roster_changes_and_ever_members(
    app_client, db_path, fixed_clock
):
    scene = seed_scene(periods_total=4, finalize=True, season_name="S1-STATE-TEAMS")
    team_id = int(scene["teams"][1])
    extras = scene["extras"]
    ops_login(app_client)
    state = app_client.get("/api/ops/state").json()
    cp = state["current_period"]
    teams = {int(t["team_id"]): t for t in cp["teams"]}
    assert set(teams) == set(int(t) for t in scene["teams"].values())
    team = teams[team_id]
    assert len(team["members"]) == 5
    assert team["captain"]["player_id"] == int(scene["captains"][0])
    base_ids = list(team["base_member_ids"])
    assert len(base_ids) == 5
    out1 = next(pid for pid in team["member_ids"] if pid != int(scene["captains"][0]))
    in1, in2 = int(extras[0]), int(extras[1])

    resp = app_client.post(
        f"/api/ops/periods/{scene['period_id']}/roster-change",
        json={
            "team_id": team_id,
            "kind": "substitute",
            "out_player_id": out1,
            "in_player_id": in1,
            "note": "第一笔",
        },
    )
    assert resp.status_code == 200, resp.text
    state1 = app_client.get("/api/ops/state").json()
    t1 = next(t for t in state1["current_period"]["teams"] if int(t["team_id"]) == team_id)
    assert out1 not in t1["member_ids"]
    assert in1 in t1["member_ids"]
    assert out1 in t1["base_member_ids"]
    assert t1["substitute_in_ids"] == [in1]
    assert set(t1["ever_member_ids"]) >= {out1, in1, *base_ids}
    assert len(state1["current_period"]["roster_changes"]) == 1
    assert state1["current_period"]["roster_changes_seq"] == 1
    change = state1["current_period"]["roster_changes"][0]
    assert change["kind"] == "substitute"
    assert change["out_player_id"] == out1
    assert change["in_player_id"] == in1
    assert change["out_nickname"] and change["in_nickname"]
    ever = {int(m["player_id"]): m for m in t1["ever_members"]}
    assert ever[in1]["current"] is True and ever[in1]["substituted_in"] is True
    assert ever[out1]["current"] is False and ever[out1]["out"] is True

    # Chain: substitute in1 -> in2; old out/in options must reflect replay.
    resp = app_client.post(
        f"/api/ops/periods/{scene['period_id']}/roster-change",
        json={
            "team_id": team_id,
            "kind": "substitute",
            "out_player_id": in1,
            "in_player_id": in2,
            "note": "第二笔",
        },
    )
    assert resp.status_code == 200, resp.text
    state2 = app_client.get("/api/ops/state").json()
    t2 = next(t for t in state2["current_period"]["teams"] if int(t["team_id"]) == team_id)
    assert in1 not in t2["member_ids"] and in2 in t2["member_ids"]
    assert out1 not in t2["member_ids"]
    assert t2["substitute_in_ids"] == [in1, in2]
    assert set(t2["ever_member_ids"]) >= {out1, in1, in2, *base_ids}
    assert state2["current_period"]["roster_changes_seq"] == 2
    assert [c["seq"] for c in state2["current_period"]["roster_changes"]] == [1, 2]


def test_ops_state_exposes_teams_while_drafting_when_bracket_empty(
    app_client, db_path, fixed_clock
):
    """During drafting period_teams exist though public /api/bracket hides teams."""
    scene = seed_scene(
        periods_total=4,
        finalize=False,
        period_status="drafting",
        with_draft_state=True,
        season_name="S1-STATE-DRAFTING",
    )
    ops_login(app_client)
    state = app_client.get("/api/ops/state").json()
    cp = state["current_period"]
    assert cp["status"] == "drafting"
    assert len(cp["teams"]) == 4
    assert all(len(t["members"]) == 5 for t in cp["teams"])
    identity = cp["captain_identity"]
    captain_ids = [int(c) for c in scene["captains"]]
    assert identity["formal_ids"] == sorted(captain_ids)
    assert identity["seated_ids"] == sorted(captain_ids)
    assert identity["substitute_ids"] == []
    assert [int(f["player_id"]) for f in identity["formal"]] == captain_ids
    # Public bracket intentionally hides teams until drafted.
    bracket = app_client.get("/api/bracket").json()
    assert bracket["teams"] == []

    # No-show is allowed while drafting, using ops state team members.
    team = cp["teams"][1]
    payload = {
        "team_id": int(team["team_id"]),
        "player_id": int(team["members"][1]["player_id"]),
        "note": "选人中放鸽子",
    }
    resp = app_client.post(
        f"/api/ops/periods/{scene['period_id']}/no-show", json=payload
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["kind"] == "no_show"
    assert body["team_id"] == int(team["team_id"])
    state2 = app_client.get("/api/ops/state").json()
    changes = state2["current_period"]["roster_changes"]
    assert any(c["kind"] == "no_show" and c["team_id"] == int(team["team_id"]) for c in changes)
    assert state2["current_period"]["roster_changes_seq"] == 1
