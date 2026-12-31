"""P5 ops period-identity, privacy and terminal-cleanup regressions.

Covers:
- FR-3.10/TC-41: withdraw/decline during a non-idle current period keeps the
  launch formal/substitute identity for display, seats, boarding, close,
  draft and substitute eligibility; the promoted person applies next period.
- Substitute decline clears ``period_captain_presence`` (idle/boarding
  recompute seats; closed clears presence without touching the snapshot).
- Automatic season end reason is a fixed public string (operator reason only
  in audit logs).
- FR-12.2: terminal cleanup allows anonymizing an active captain in place.

All names/ids are synthetic; each test runs on the isolated temp SQLite DB
from ``tests/conftest.py``.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text

from app import clock, db, session
from app.services import ops as ops_service

OPS_PASSWORD = "ops-test-password-1234567890"
FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z
SNAKE = [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]


@pytest.fixture
def ops_env(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("OPS_PASSWORD", OPS_PASSWORD)
    return OPS_PASSWORD


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _iso(ms: int = FIXED_NOW_MS) -> str:
    return ops_service.iso_from_ms(ms)


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _create_season(
    *,
    status: str = "captains_set",
    periods_total: int = 2,
    name: str = "S1-Identity",
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons (name, status, periods_total, created_at) "
                    "VALUES (:name, :status, :total, :at) RETURNING id"
                ),
                {
                    "name": name,
                    "status": status,
                    "total": int(periods_total),
                    "at": _iso(),
                },
            ).scalar_one()
        )


def _add_player(
    nickname: str,
    *,
    mmr: int = 5000,
    willing_captain: int = 0,
    steam: str = "98765000001",
    password_hash: str | None = "scrypt$aa$bb",
    status: str = "registered",
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO players "
                    "  (nickname, password_hash, mmr, steam_friend_code, positions, "
                    "   intro, willing_captain, needs_review, status, created_at, updated_at) "
                    "VALUES (:nick, :pw, :mmr, :steam, '1,3', :intro, :willing, 0, "
                    "        :status, :at, :at) RETURNING id"
                ),
                {
                    "nick": nickname,
                    "pw": password_hash,
                    "mmr": int(mmr),
                    "steam": steam,
                    "intro": f"介绍-{nickname}",
                    "willing": int(willing_captain),
                    "status": status,
                    "at": _iso(),
                },
            ).scalar_one()
        )


def _insert_ranking(
    season_id: int,
    formal: list[int],
    subs: list[int],
) -> None:
    ranking: list[dict[str, Any]] = []
    with db.write_connect() as conn:
        for idx, pid in enumerate(formal, start=1):
            conn.execute(
                text(
                    "INSERT INTO season_captains "
                    "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
                    "VALUES (:sid, :pid, :seed, 'main', 'active', :at)"
                ),
                {"sid": season_id, "pid": int(pid), "seed": idx, "at": _iso()},
            )
            ranking.append(
                {
                    "rank": idx,
                    "player_id": int(pid),
                    "votes": 10 - idx,
                    "grudge": 0,
                    "bond": 0,
                    "lot": None,
                    "elected_via": "main",
                    "elected": True,
                    "seed_no": idx,
                    "substitute": False,
                    "seed_lot": None,
                }
            )
        for offset, pid in enumerate(subs):
            rank = 5 + offset
            ranking.append(
                {
                    "rank": rank,
                    "player_id": int(pid),
                    "votes": 1,
                    "grudge": 0,
                    "bond": 0,
                    "lot": None,
                    "elected_via": None,
                    "elected": False,
                    "seed_no": None,
                    "substitute": True,
                    "seed_lot": None,
                }
            )
        conn.execute(
            text(
                "INSERT INTO captain_vote_rounds "
                "  (season_id, round_no, status, candidate_ids, slots, result, "
                "   opened_at, closed_at) "
                "VALUES (:sid, 1, 'closed', :cands, 4, :result, :at, :at)"
            ),
            {
                "sid": season_id,
                "cands": json.dumps([*formal, *subs]),
                "result": json.dumps({"ranking": ranking}, ensure_ascii=False),
                "at": _iso(),
            },
        )


def _captain_scene(
    *,
    season_status: str = "captains_set",
    periods_total: int = 2,
    formal_mmrs: tuple[int, ...] = (4000, 4200, 4400, 4600),
    sub_mmrs: tuple[int, ...] = (4100, 4500),
    pokemon_count: int = 14,
    name: str = "S1-Identity",
) -> dict[str, Any]:
    season_id = _create_season(
        status=season_status, periods_total=periods_total, name=name
    )
    formal = [
        _add_player(
            f"正式{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1,
            steam=f"9876560000{idx + 1}",
        )
        for idx, mmr in enumerate(formal_mmrs)
    ]
    subs = [
        _add_player(
            f"候补{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1,
            steam=f"9876560010{idx + 1}",
        )
        for idx, mmr in enumerate(sub_mmrs)
    ]
    pokemon = [
        _add_player(
            f"宝可梦{idx + 1:02d}",
            mmr=5000 + idx * 20,
            steam=f"987656002{idx:02d}",
        )
        for idx in range(pokemon_count)
    ]
    _insert_ranking(season_id, formal, subs)
    return {
        "season_id": season_id,
        "formal": formal,
        "subs": subs,
        "pokemon": pokemon,
    }


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------


def _login_ops(client) -> str:
    resp = client.post("/api/ops/login", json={"password": OPS_PASSWORD})
    assert resp.status_code == 200, resp.text
    token = resp.cookies.get(session.OPS_SESSION_COOKIE)
    assert token
    client.cookies.clear()
    return token


def _ops_headers(token: str) -> dict[str, str]:
    return {"cookie": f"{session.OPS_SESSION_COOKIE}={token}"}


def _issue_player_token(player_id: int) -> str:
    with db.write_connect() as conn:
        return session.issue_player_session(conn, player_id, now_ms=FIXED_NOW_MS)


def _player_headers(player_id: int) -> dict[str, str]:
    return {
        "cookie": f"{session.PLAYER_SESSION_COOKIE}={_issue_player_token(player_id)}"
    }


def _post_ok(
    client,
    path: str,
    player_id: int,
    *,
    expect: int = 200,
    json_body: Any = None,
) -> dict[str, Any]:
    if json_body is None:
        resp = client.post(path, headers=_player_headers(player_id))
    else:
        resp = client.post(path, json=json_body, headers=_player_headers(player_id))
    assert resp.status_code == expect, (path, player_id, resp.status_code, resp.text)
    return resp.json()


def _period_payload(client) -> dict[str, Any]:
    p = _get_period(client)["period"]
    return {"period_id": p["id"], "draft_epoch": p["draft_epoch"]}


def _start_draft_all(client, captain_ids: list[int]) -> dict[str, Any]:
    payload = _period_payload(client)
    last: dict[str, Any] = {}
    for cid in captain_ids:
        last = _post_ok(client, "/api/period/start-draft", cid, json_body=payload)
    return last


def _get_period(client, viewer_id: int | None = None) -> dict[str, Any]:
    headers = _player_headers(viewer_id) if viewer_id is not None else {}
    resp = client.get("/api/period", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()


def _period_state_snapshot(client) -> dict[str, Any]:
    p = _get_period(client)["period"]
    return {
        "captains": [
            (c["player_id"], c["seed_no"], c["source"], c["replaced_player_id"])
            for c in p["captains"]
        ],
        "formal": [
            (f["player_id"], f["base_seed_no"]) for f in p["formal_captains"]
        ],
        "substitutes": [(s["player_id"], s["rank"]) for s in p["substitutes"]],
        "roster": [
            (r["player_id"], r["role"], r["slot_no"]) for r in p["roster"]
        ],
    }


def _drive_to_boarding(client, headers: dict[str, str], scene: dict[str, Any]) -> int:
    opened = client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text
    period_id = int(opened.json()["period_id"])
    for cid in scene["formal"]:
        _post_ok(client, "/api/period/depart", cid)
    for pid in [*scene["subs"], *scene["pokemon"]]:
        _post_ok(client, "/api/period/board", pid)
    state = _get_period(client)
    assert state["period"]["status"] == "boarding"
    assert state["period"]["boarding"]["on_board_count"] == 16
    return period_id


def _drive_to_drafting(client, headers: dict[str, str], scene: dict[str, Any]) -> int:
    period_id = _drive_to_boarding(client, headers, scene)
    last = _start_draft_all(client, scene["formal"])
    assert last["period"]["status"] == "drafting"
    return period_id


def _complete_draft(client, draft: dict[str, Any] | None = None) -> dict[str, Any]:
    if draft is None:
        draft = client.get("/api/draft").json()
    while draft["status"] == "running":
        captain_id = draft["current_captain_id"]
        candidate = next(p for p in draft["pool"] if not p["picked"])
        resp = client.post(
            "/api/draft/pick",
            json={
                "pick_no": draft["pick_no"],
                "player_id": candidate["player_id"],
                "version": draft["version"],
            },
            headers=_player_headers(captain_id),
        )
        assert resp.status_code == 200, resp.text
        draft = resp.json()
    assert draft["status"] == "done"
    assert draft["pick_no"] == 17
    return draft


def _audit_rows(action: str) -> list[dict[str, Any]]:
    rows = _rows(
        "SELECT * FROM audit_logs WHERE action = :action ORDER BY id",
        {"action": action},
    )
    for row in rows:
        raw = row.get("payload")
        row["payload"] = json.loads(raw) if raw else {}
    return rows


def _settle_and_open_next(client, headers: dict[str, str], period_id: int) -> dict[str, Any]:
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE periods SET status = 'settled', settled_at = :at "
                " WHERE id = :pid"
            ),
            {"at": _iso(), "pid": period_id},
        )
    opened = client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text
    return opened.json()


# ---------------------------------------------------------------------------
# FR-3.10 / TC-41: launch identity during a non-idle period
# ---------------------------------------------------------------------------


def test_boarding_withdraw_keeps_launch_identity_close_and_start_draft(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    period_id = _drive_to_boarding(app_client, headers, scene)

    # Operator registers A's withdrawal during boarding; A still finishes
    # this period and sub 5 stays the launch substitute on board as pokemon.
    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "boarding 阶段退出"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    wbody = w.json()
    assert wbody["current_period_effect"] == "deferred_to_next_period"
    assert wbody["current_period"]["id"] == period_id
    assert [x["player_id"] for x in wbody["captains"]] == [s5, c2, c3, c4]
    audit = _audit_rows("ops.captain_withdraw")[-1]["payload"]
    assert audit["seed_no_before"] == 1
    assert audit["elected_via_before"] == "main"
    assert audit["current_period_effect"] == "deferred_to_next_period"

    state = _get_period(app_client)
    p = state["period"]
    assert p["status"] == "boarding"
    assert [f["player_id"] for f in p["formal_captains"]] == [c1, c2, c3, c4]
    assert [f["base_seed_no"] for f in p["formal_captains"]] == [1, 2, 3, 4]
    assert [s["player_id"] for s in p["substitutes"]] == [s5, s6]
    assert [s["rank"] for s in p["substitutes"]] == [5, 6]
    assert [c["player_id"] for c in p["captains"]] == [c1, c2, c3, c4]
    assert p["action_counts"]["depart"] == 4
    assert state["action_counts"]["depart"] == 4
    boarding = p["boarding"]
    assert boarding["on_board_count"] == 16
    on_board_ids = {row["player_id"] for row in boarding["on_board"]}
    assert on_board_ids == {s5, s6, *scene["pokemon"]}

    # Viewer roles follow launch identity too.
    a_view = _get_period(app_client, c1)
    assert a_view["my_role"] == "captain"
    assert a_view["my"]["is_formal_captain"] is True
    s5_view = _get_period(app_client, s5)
    assert s5_view["my_role"] == "substitute"
    assert s5_view["my"]["is_substitute"] is True
    assert s5_view["my"]["is_formal_captain"] is False

    # Boarding still sees 16 pokemon (sub 5 not silently promoted out of the list).
    assert p["roster"] == []
    assert _scalar(
        "SELECT COUNT(*) FROM period_roster WHERE period_id = :pid", {"pid": period_id}
    ) == 0

    # Same-version start-draft freezes the 20-player roster with A/B/C/D.
    last = _start_draft_all(app_client, [c1, c2, c3, c4])
    assert last["period"]["status"] == "drafting"
    roster_pokemon = {
        r["player_id"] for r in last["period"]["roster"] if r["role"] == "pokemon"
    }
    assert roster_pokemon == {s5, s6, *scene["pokemon"]}
    assert len(roster_pokemon) == 16
    teams = _rows(
        "SELECT seed_no, captain_id FROM period_teams "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": period_id},
    )
    assert [(int(t["seed_no"]), int(t["captain_id"])) for t in teams] == [
        (1, c1),
        (2, c2),
        (3, c3),
        (4, c4),
    ]
    drafting = _get_period(app_client)["period"]
    assert [f["player_id"] for f in drafting["formal_captains"]] == [c1, c2, c3, c4]
    assert [s["player_id"] for s in drafting["substitutes"]] == [s5, s6]

    # Next period's active captains are B/C/D/5 with reseeded order.
    ops_state = app_client.get("/api/ops/state", headers=headers).json()
    active_caps = [c for c in ops_state["captains"] if c["status"] == "active"]
    assert [c["player_id"] for c in active_caps] == [s5, c2, c3, c4]
    assert [c["seed_no"] for c in active_caps] == [1, 2, 3, 4]
    opened2 = _settle_and_open_next(app_client, headers, period_id)
    assert opened2["period_no"] == 2
    next_state = _get_period(app_client)["period"]
    assert next_state["status"] == "idle"
    assert [f["player_id"] for f in next_state["formal_captains"]] == [s5, c2, c3, c4]
    assert [f["base_seed_no"] for f in next_state["formal_captains"]] == [1, 2, 3, 4]
    assert [(s["player_id"], s["rank"]) for s in next_state["substitutes"]] == [(s6, 6)]


def test_boarding_ops_withdraw_keeps_launch_identity_and_allows_start_draft(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    period_id = _drive_to_boarding(app_client, headers, scene)
    before = _period_state_snapshot(app_client)

    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "boarding 阶段退出"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    assert w.json()["current_period_effect"] == "deferred_to_next_period"

    after = _period_state_snapshot(app_client)
    assert after == before
    p = _get_period(app_client)["period"]
    assert p["status"] == "boarding"
    assert [f["player_id"] for f in p["formal_captains"]] == [c1, c2, c3, c4]
    assert [s["player_id"] for s in p["substitutes"]] == [s5, s6]
    assert p["action_counts"]["depart"] == 4

    # A is present and effective seats still match the launch snapshot.
    last = _start_draft_all(app_client, [c1, c2, c3, c4])
    assert last["period"]["status"] == "drafting"
    teams = _rows(
        "SELECT seed_no, captain_id FROM period_teams "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": period_id},
    )
    assert [(int(t["seed_no"]), int(t["captain_id"])) for t in teams] == [
        (1, c1),
        (2, c2),
        (3, c3),
        (4, c4),
    ]


def test_boarding_ops_withdraw_then_player_jump_recalcs_and_blocks_start_draft(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    period_id = _drive_to_boarding(app_client, headers, scene)

    # Ops-level season withdraw is deferred for the current launch identity,
    # but a player jump during boarding clears presence and recalculates seats.
    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "boarding 阶段退出"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    # Seated captain in boarding must use jump, not undepart.
    _post_ok(app_client, "/api/period/undepart", c1, expect=409)
    und = _post_ok(app_client, "/api/period/jump", c1)
    assert und["period"]["status"] == "boarding"
    assert und["period"]["action_counts"]["depart"] == 3
    assert [c["player_id"] for c in und["period"]["captains"]] == [c2, c3, c4]
    assert und["period"]["roster"] == []
    assert _scalar("SELECT COUNT(*) FROM period_roster WHERE period_id = :pid", {"pid": period_id}) == 0
    assert _rows(
        "SELECT action FROM boarding_events WHERE period_id = :pid AND player_id = :u",
        {"pid": period_id, "u": c1},
    ) == [{"action": "jump"}]

    # With only 3 seats left, start-draft is rejected until someone fills.
    payload = _period_payload(app_client)
    for cid in (c2, c3, c4):
        resp = app_client.post(
            "/api/period/start-draft", json=payload, headers=_player_headers(cid)
        )
        assert resp.status_code == 409, resp.text
        body = resp.json()
        assert body["code"] == "state_conflict"
        assert "在任话事人不足" in body["detail"]
    assert _get_period(app_client)["period"]["status"] == "boarding"
    assert _scalar("SELECT COUNT(*) FROM period_teams WHERE period_id = :pid", {"pid": period_id}) == 0
    assert _scalar("SELECT COUNT(*) FROM draft_state WHERE period_id = :pid", {"pid": period_id}) == 0

    # Retired close/reopen routes are gone (P9.1).
    for cid in (c2, c3, c4):
        for path in ("/api/period/close", "/api/period/reopen"):
            resp = app_client.post(path, headers=_player_headers(cid))
            assert resp.status_code == 404, (path, resp.text)

    # An available substitute fills the open seat, but their frozen boarding
    # row leaves only 15 unfrozen pokemon -> start_draft still rejects cleanly.
    _post_ok(app_client, "/api/period/depart", s5)
    state = _get_period(app_client)["period"]
    assert {c["player_id"] for c in state["captains"]} == {c2, c3, c4, s5}
    payload2 = _period_payload(app_client)
    for cid in (c2, c3, c4, s5):
        resp = app_client.post(
            "/api/period/start-draft", json=payload2, headers=_player_headers(cid)
        )
        assert resp.status_code == 409, resp.text
        assert "车上宝可梦不足" in resp.json()["detail"]
    assert _get_period(app_client)["period"]["status"] == "boarding"
    assert _scalar("SELECT COUNT(*) FROM period_roster WHERE period_id = :pid", {"pid": period_id}) == 0


def test_drafting_and_drafted_withdraw_keep_current_period_identity(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    period_id = _drive_to_drafting(app_client, headers, scene)

    before_period = _period_state_snapshot(app_client)
    before_draft = app_client.get("/api/draft").json()
    before_teams = _rows(
        "SELECT id, seed_no, captain_id FROM period_teams "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": period_id},
    )
    before_draft_state = _rows(
        "SELECT status, pick_order, current_pick_no, version, turn_started_at_ms, "
        "       turn_void_at_ms FROM draft_state WHERE period_id = :pid",
        {"pid": period_id},
    )
    assert before_draft["current_captain_id"] == c1  # seed 1 = lowest MMR

    # Withdraw during drafting: current period/draft unchanged.
    w1 = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "选人阶段退出"},
        headers=headers,
    )
    assert w1.status_code == 200, w1.text
    assert w1.json()["current_period_effect"] == "deferred_to_next_period"
    assert _period_state_snapshot(app_client) == before_period
    assert app_client.get("/api/draft").json() == before_draft
    assert _rows(
        "SELECT id, seed_no, captain_id FROM period_teams "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": period_id},
    ) == before_teams
    assert _rows(
        "SELECT status, pick_order, current_pick_no, version, turn_started_at_ms, "
        "       turn_void_at_ms FROM draft_state WHERE period_id = :pid",
        {"pid": period_id},
    ) == before_draft_state

    # The withdrawn launch captain can still act on their draft turn.
    candidate = next(p for p in before_draft["pool"] if not p["picked"])
    pick = app_client.post(
        "/api/draft/pick",
        json={
            "pick_no": before_draft["pick_no"],
            "player_id": candidate["player_id"],
            "version": before_draft["version"],
        },
        headers=_player_headers(c1),
    )
    assert pick.status_code == 200, pick.text
    draft = _complete_draft(app_client, pick.json())
    drafted_period = _get_period(app_client)
    assert drafted_period["period"]["status"] == "drafted"
    drafted_snapshot = _period_state_snapshot(app_client)
    drafted_teams = _rows(
        "SELECT id, seed_no, captain_id FROM period_teams "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": period_id},
    )
    drafted_state = _rows(
        "SELECT status, pick_order, current_pick_no, version, turn_started_at_ms, "
        "       turn_void_at_ms FROM draft_state WHERE period_id = :pid",
        {"pid": period_id},
    )
    assert draft["status"] == "done"

    # Withdraw during drafted: still the launch identity; teams/draft frozen.
    w2 = app_client.post(
        f"/api/ops/season/captains/{c2}/withdraw",
        json={"reason": "选人后退出"},
        headers=headers,
    )
    assert w2.status_code == 200, w2.text
    assert w2.json()["current_period_effect"] == "deferred_to_next_period"
    assert _period_state_snapshot(app_client) == drafted_snapshot
    assert [f[0] for f in drafted_snapshot["formal"]] == [c1, c2, c3, c4]
    assert [s[0] for s in drafted_snapshot["substitutes"]] == [s5, s6]
    assert _rows(
        "SELECT id, seed_no, captain_id FROM period_teams "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": period_id},
    ) == drafted_teams
    assert _rows(
        "SELECT status, pick_order, current_pick_no, version, turn_started_at_ms, "
        "       turn_void_at_ms FROM draft_state WHERE period_id = :pid",
        {"pid": period_id},
    ) == drafted_state
    assert app_client.get("/api/draft").json()["status"] == "done"

    # Next period uses both promoted substitutes: A->5, B->6.
    ops_state = app_client.get("/api/ops/state", headers=headers).json()
    active_caps = [c for c in ops_state["captains"] if c["status"] == "active"]
    assert [c["player_id"] for c in active_caps] == [s5, c3, s6, c4]
    assert [c["seed_no"] for c in active_caps] == [1, 2, 3, 4]
    opened2 = _settle_and_open_next(app_client, headers, period_id)
    assert opened2["period_no"] == 2
    next_period = _get_period(app_client)["period"]
    assert [f["player_id"] for f in next_period["formal_captains"]] == [s5, c3, s6, c4]
    assert [f["base_seed_no"] for f in next_period["formal_captains"]] == [1, 2, 3, 4]
    assert next_period["substitutes"] == []


# ---------------------------------------------------------------------------
# 1b: decline clears presence/seats
# ---------------------------------------------------------------------------


def test_idle_decline_clears_presence_seats_and_depart_count(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, _s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    opened = app_client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text
    period_id = int(opened.json()["period_id"])

    # A and B formal present + substitute 5 present -> seats A, B, 5 (C/D absent).
    for pid in (c1, c2, s5):
        _post_ok(app_client, "/api/period/depart", pid)
    p_before = _get_period(app_client)["period"]
    assert p_before["status"] == "idle"
    # Seats are seed-ordered by MMR (A 4000, sub5 4100, B 4200).
    assert [c["player_id"] for c in p_before["captains"]] == [c1, s5, c2]
    assert {c["player_id"] for c in p_before["captains"]} == {c1, c2, s5}
    assert p_before["action_counts"]["depart"] == 3

    declined = app_client.post(
        f"/api/ops/season/captains/{s5}/decline",
        json={"reason": "候补不接"},
        headers=headers,
    )
    assert declined.status_code == 200, declined.text
    body = declined.json()
    assert body["declined"] is True
    assert body["removed_active"] is False
    assert body["current_period"]["id"] == period_id
    assert body["current_period"]["status"] == "idle"

    state = _get_period(app_client)
    p = state["period"]
    assert p["status"] == "idle"
    # Seats and depart count agree: only A and B remain.
    assert [c["player_id"] for c in p["captains"]] == [c1, c2]
    assert p["action_counts"]["depart"] == 2
    assert state["action_counts"]["depart"] == 2
    assert p["actions"]["depart"]["count"] == 2
    assert [s["player_id"] for s in p["substitutes"]] == [scene["subs"][1]]
    assert [s["rank"] for s in p["substitutes"]] == [6]
    assert _scalar(
        "SELECT present FROM period_captain_presence "
        " WHERE period_id = :pid AND player_id = :uid",
        {"pid": period_id, "uid": s5},
    ) == 0
    seats = _rows(
        "SELECT player_id FROM period_captains WHERE period_id = :pid ORDER BY seed_no",
        {"pid": period_id},
    )
    assert [int(r["player_id"]) for r in seats] == [c1, c2]
    # Season-level active captains unchanged; penalty booked once.
    active = _rows(
        "SELECT player_id FROM season_captains "
        " WHERE season_id = :sid AND status = 'active' ORDER BY seed_no",
        {"sid": sid},
    )
    assert [int(r["player_id"]) for r in active] == [c1, c2, c3, c4]
    ledger = _rows(
        "SELECT * FROM points_ledger WHERE event_key = :key",
        {"key": f"s{sid}:linzhentaotao:{s5}"},
    )
    assert len(ledger) == 1
    assert ledger[0]["board"] == "pokemon" and int(ledger[0]["delta"]) == -7
    # Declined substitute is no longer a substitute actor.
    s5_view = _get_period(app_client, s5)
    assert s5_view["my_role"] == "player"
    assert s5_view["my"]["can_depart"] is False


def test_boarding_decline_clears_presence_without_mutating_seats(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    period_id = _drive_to_boarding(app_client, headers, scene)
    # Substitute 5 also marks present during boarding (not seated; all formals
    # present), so decline in boarding must clear that presence.
    _post_ok(app_client, "/api/period/depart", s5)
    assert _scalar(
        "SELECT present FROM period_captain_presence "
        " WHERE period_id = :pid AND player_id = :uid",
        {"pid": period_id, "uid": s5},
    ) == 1
    assert _get_period(app_client)["period"]["status"] == "boarding"
    roster_before = _rows(
        "SELECT player_id, role, slot_no FROM period_roster "
        " WHERE period_id = :pid ORDER BY role, slot_no",
        {"pid": period_id},
    )
    seats_before = _rows(
        "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": period_id},
    )
    # Boarding has no roster snapshot; roster is written only by start_draft.
    assert len(roster_before) == 0 and len(seats_before) == 4

    declined = app_client.post(
        f"/api/ops/season/captains/{s5}/decline",
        json={"reason": "boarding 阶段拒接"},
        headers=headers,
    )
    assert declined.status_code == 200, declined.text
    body = declined.json()
    assert body["declined"] is True
    assert body["removed_active"] is False

    # Presence cleared, launch seats untouched (all 4 formals still present).
    assert _scalar(
        "SELECT present FROM period_captain_presence "
        " WHERE period_id = :pid AND player_id = :uid",
        {"pid": period_id, "uid": s5},
    ) == 0
    assert _rows(
        "SELECT player_id, seed_no, source, replaced_player_id FROM period_captains "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": period_id},
    ) == seats_before
    assert _rows(
        "SELECT player_id, role, slot_no FROM period_roster "
        " WHERE period_id = :pid ORDER BY role, slot_no",
        {"pid": period_id},
    ) == roster_before
    p = _get_period(app_client)["period"]
    assert p["status"] == "boarding"
    assert [f["player_id"] for f in p["formal_captains"]] == [c1, c2, c3, c4]
    assert [s["player_id"] for s in p["substitutes"]] == [s6]
    assert p["action_counts"]["depart"] == 4

    # Still startable; declined s5 (not seated; on board as pokemon) stays in
    # the 16-pokemon snapshot written at start_draft.
    last = _start_draft_all(app_client, [c1, c2, c3, c4])
    assert last["period"]["status"] == "drafting"
    roster_after = _rows(
        "SELECT player_id, role, slot_no FROM period_roster "
        " WHERE period_id = :pid ORDER BY role, slot_no",
        {"pid": period_id},
    )
    assert len(roster_after) == 20
    assert {r["player_id"] for r in roster_after if r["role"] == "pokemon"} == {
        s5, s6, *scene["pokemon"]
    }


def test_boarding_active_substitute_decline_recomputes_launch_seats(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    opened = app_client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text
    period_id = int(opened.json()["period_id"])
    # Idle-period withdrawal applies immediately: active becomes 5/B/C/D.
    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "赛前退出"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    assert w.json()["current_period_effect"] == "applied"
    # Everyone departs -> boarding with seats 5/B/C/D and sub 6 present too.
    for pid in (s5, c2, c3, c4, s6):
        _post_ok(app_client, "/api/period/depart", pid)
    state_before = _get_period(app_client)["period"]
    assert state_before["status"] == "boarding"
    assert [c["player_id"] for c in state_before["captains"]] == [s5, c2, c3, c4]

    # Active substitute 5 declines during boarding -> 6 promoted next period,
    # but launch identity keeps 5/B/C/D as formal and 6 as launch substitute.
    declined = app_client.post(
        f"/api/ops/season/captains/{s5}/decline",
        json={"reason": "临阵退出"},
        headers=headers,
    )
    assert declined.status_code == 200, declined.text
    body = declined.json()
    assert body["removed_active"] is True
    assert body["substitute"]["player_id"] == s6
    assert body["current_period_effect"] == "deferred_to_next_period"
    audit = _audit_rows("ops.captain_decline")[-1]["payload"]
    assert audit["seed_no_before"] == 1
    assert audit["elected_via_before"] == "substitute"

    state = _get_period(app_client)
    p = state["period"]
    assert p["status"] == "boarding"
    assert [f["player_id"] for f in p["formal_captains"]] == [s5, c2, c3, c4]
    assert [f["base_seed_no"] for f in p["formal_captains"]] == [1, 2, 3, 4]
    s5_formal = p["formal_captains"][0]
    assert s5_formal["present"] is False and s5_formal["seated"] is False
    assert [(s["player_id"], s["rank"]) for s in p["substitutes"]] == [(s6, 6)]
    # 6 fills 5's seat as acting; declined 5 cannot remain seated.
    seats = {c["player_id"]: c for c in p["captains"]}
    assert set(seats) == {c2, c3, s6, c4}
    assert s5 not in seats
    assert seats[s6]["source"] == "acting"
    assert seats[s6]["replaced_player_id"] == s5
    assert p["action_counts"]["depart"] == 4

    ops_state = app_client.get("/api/ops/state", headers=headers).json()
    active_caps = [c for c in ops_state["captains"] if c["status"] == "active"]
    assert [c["player_id"] for c in active_caps] == [c2, c3, s6, c4]
    assert [c["seed_no"] for c in active_caps] == [1, 2, 3, 4]
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND status = 'active'",
        {"sid": sid},
    ) == 4


def test_clear_then_relaunch_uses_new_identity_without_stale_rollback(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    """FR-4.6/TC-11: a completed clear resets the launch-identity boundary.

    A withdraws during boarding (deferred; launch identity ABCD), B/C clear
    2/4 -> idle with active 5/B/C/D, then 5/B/C/D launch again.  The old A
    withdraw must NOT be rolled back for the re-launch: formal identity is
    5/B/C/D and A (withdrawn, not a launch captain/substitute) gets 403.
    """
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    period_id = _drive_to_boarding(app_client, headers, scene)

    # A withdraws during boarding: deferred to next period, active is 5/B/C/D.
    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "boarding 退出"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    assert w.json()["current_period_effect"] == "deferred_to_next_period"
    assert {x["player_id"] for x in w.json()["captains"]} == {s5, c2, c3, c4}
    # Before clear the launch identity still rolls back A's withdraw.
    p = _get_period(app_client)["period"]
    assert [f["player_id"] for f in p["formal_captains"]] == [c1, c2, c3, c4]
    assert [s["player_id"] for s in p["substitutes"]] == [s5, s6]

    # B + C clear (2/4) -> idle, seats/presence/boardings reset.
    first_clear = _post_ok(app_client, "/api/period/clear", c2)
    assert first_clear["period"]["status"] == "boarding"
    assert first_clear["period"]["action_counts"]["clear"] == 1
    cleared = _post_ok(app_client, "/api/period/clear", c3)
    assert cleared["period"]["status"] == "idle"
    clear_audit = _audit_rows("period.clear")[-1]["payload"]
    assert clear_audit["status_after"] == "idle"
    assert set(clear_audit["valid_clicker_ids"]) == {c2, c3}

    idle_state = _get_period(app_client)["period"]
    assert idle_state["status"] == "idle"
    assert idle_state["captains"] == []
    assert [f["player_id"] for f in idle_state["formal_captains"]] == [s5, c2, c3, c4]
    assert [s["player_id"] for s in idle_state["substitutes"]] == [s6]
    # Idle ops-state identity follows the reset period (no seats yet).
    ci = app_client.get("/api/ops/state", headers=headers).json()[
        "current_period"
    ]["captain_identity"]
    assert set(ci["formal_ids"]) == {s5, c2, c3, c4}
    assert ci["seated_ids"] == []

    # 5/B/C/D launch again: a new successful launch audit is the boundary.
    last: dict[str, Any] = {}
    for pid in (s5, c2, c3, c4):
        last = _post_ok(app_client, "/api/period/depart", pid)
    assert last["period"]["status"] == "boarding"
    assert last["period"]["action_counts"]["depart"] == 4
    p = _get_period(app_client)["period"]
    assert [f["player_id"] for f in p["formal_captains"]] == [s5, c2, c3, c4]
    assert [f["base_seed_no"] for f in p["formal_captains"]] == [1, 2, 3, 4]
    assert [s["player_id"] for s in p["substitutes"]] == [s6]
    assert {c["player_id"] for c in p["captains"]} == {s5, c2, c3, c4}

    # The stale A withdraw is NOT rolled back: A is a plain player (403) and
    # cannot evict 5 or touch seats.
    a_view = _get_period(app_client, c1)
    assert a_view["my_role"] == "player"
    assert a_view["my"]["can_depart"] is False
    for action in ("depart", "undepart"):
        denied = _post_ok(app_client, f"/api/period/{action}", c1, expect=403)
        assert denied["code"] == "forbidden"
    p = _get_period(app_client)["period"]
    assert [f["player_id"] for f in p["formal_captains"]] == [s5, c2, c3, c4]
    assert {c["player_id"] for c in p["captains"]} == {s5, c2, c3, c4}

    # Re-launched captains still operate normally (jump/re-depart recalc).
    und = _post_ok(app_client, "/api/period/jump", s5)
    assert und["period"]["status"] == "boarding"
    assert und["period"]["action_counts"]["depart"] == 3
    assert {c["player_id"] for c in und["period"]["captains"]} == {c2, c3, c4}
    red = _post_ok(app_client, "/api/period/depart", s5)
    assert red["period"]["status"] == "boarding"
    assert {c["player_id"] for c in red["period"]["captains"]} == {s5, c2, c3, c4}
    assert [f["player_id"] for f in red["period"]["formal_captains"]] == [s5, c2, c3, c4]
    assert _scalar(
        "SELECT COUNT(*) FROM period_captains WHERE period_id = :pid AND player_id = :cid",
        {"pid": period_id, "cid": c1},
    ) == 0
    assert _scalar(
        "SELECT COUNT(*) FROM period_captains WHERE period_id = :pid AND player_id = :cid",
        {"pid": period_id, "cid": s5},
    ) == 1

    # A captain change AFTER the re-launch is still deferred/rolled back:
    # B withdraws -> 6 promoted next period, but launch identity stays 5/B/C/D.
    w2 = app_client.post(
        f"/api/ops/season/captains/{c2}/withdraw",
        json={"reason": "复赛后退出"},
        headers=headers,
    )
    assert w2.status_code == 200, w2.text
    assert w2.json()["current_period_effect"] == "deferred_to_next_period"
    assert w2.json()["substitute"]["player_id"] == s6
    p = _get_period(app_client)["period"]
    assert [f["player_id"] for f in p["formal_captains"]] == [s5, c2, c3, c4]
    assert [s["player_id"] for s in p["substitutes"]] == [s6]
    assert {c["player_id"] for c in p["captains"]} == {s5, c2, c3, c4}
    # A remains a plain player after the second deferred change too.
    denied_again = _post_ok(app_client, "/api/period/depart", c1, expect=403)
    assert denied_again["code"] == "forbidden"


def test_incomplete_clear_click_does_not_reset_identity_boundary(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    """A single non-completing clear click must not act as a boundary."""
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    _drive_to_boarding(app_client, headers, scene)

    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "boarding 退出"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    assert w.json()["current_period_effect"] == "deferred_to_next_period"

    # B clicks clear once: 1/2, state stays boarding, audit not completed.
    one = _post_ok(app_client, "/api/period/clear", c2)
    assert one["period"]["status"] == "boarding"
    assert one["period"]["action_counts"]["clear"] == 1
    clear_audit = _audit_rows("period.clear")[-1]["payload"]
    assert clear_audit["status_after"] == "boarding"
    assert "valid_clicker_ids" not in clear_audit

    # Deferred A withdraw is still rolled back: launch identity remains ABCD.
    p = _get_period(app_client)["period"]
    assert [f["player_id"] for f in p["formal_captains"]] == [c1, c2, c3, c4]
    assert [s["player_id"] for s in p["substitutes"]] == [s5, s6]
    assert {c["player_id"] for c in p["captains"]} == {c1, c2, c3, c4}
    a_view = _get_period(app_client, c1)
    assert a_view["my_role"] == "captain"
    assert a_view["my"]["is_formal_captain"] is True

    # A still operates as launch captain despite the stray clear click.
    und = _post_ok(app_client, "/api/period/jump", c1)
    assert und["period"]["status"] == "boarding"
    assert {c["player_id"] for c in und["period"]["captains"]} == {c2, c3, c4}
    red = _post_ok(app_client, "/api/period/depart", c1)
    assert {c["player_id"] for c in red["period"]["captains"]} == {c1, c2, c3, c4}
    assert [f["player_id"] for f in red["period"]["formal_captains"]] == [c1, c2, c3, c4]


def _swap_rank5_substitute(season_id: int, old_pid: int, new_pid: int) -> None:
    """Replace the rank-5 ranking substitute in the closed vote result."""
    with db.write_connect() as conn:
        row = conn.execute(
            text(
                "SELECT id, candidate_ids, result FROM captain_vote_rounds "
                " WHERE season_id = :sid AND round_no = 1 AND status = 'closed' "
                " ORDER BY id DESC LIMIT 1"
            ),
            {"sid": int(season_id)},
        ).mappings().first()
        assert row is not None
        result = json.loads(row["result"])
        ranking = result.get("ranking", [])
        replaced = 0
        for item in ranking:
            if (
                isinstance(item, dict)
                and int(item.get("rank") or 0) == 5
                and int(item.get("player_id") or 0) == int(old_pid)
            ):
                item["player_id"] = int(new_pid)
                replaced += 1
        assert replaced == 1
        candidates = json.loads(row["candidate_ids"]) if row["candidate_ids"] else []
        candidates = [
            int(new_pid) if int(x) == int(old_pid) else int(x) for x in candidates
        ]
        conn.execute(
            text(
                "UPDATE captain_vote_rounds "
                "   SET candidate_ids = :cands, result = :result "
                " WHERE id = :rid"
            ),
            {
                "cands": json.dumps(candidates),
                "result": json.dumps(result, ensure_ascii=False),
                "rid": int(row["id"]),
            },
        )


def test_drafted_next_period_promotion_remains_current_period_substitute(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    """FR-3.10/7.5: current-period substitute eligibility uses launch identity.

    A withdraws while drafted -> bench rank-5 candidate promoted to active
    ``season_captains`` for the NEXT period.  For the current period the
    promoted candidate is still a launch substitute (not a formal captain),
    so they remain eligible as a roster-change substitute, and no-show
    penalties still apply only to current seated captains.
    """
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    # Registered bench player #21 (not boarded/drafted in this period).
    bench = _add_player(
        "候补路人", mmr=4300, willing_captain=1, steam="9876560099"
    )
    _swap_rank5_substitute(sid, s5, bench)
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    period_id = _drive_to_drafting(app_client, headers, scene)
    draft = _complete_draft(app_client)
    assert draft["status"] == "done"

    before = _get_period(app_client)["period"]
    assert before["status"] == "drafted"
    assert [f["player_id"] for f in before["formal_captains"]] == [c1, c2, c3, c4]
    assert [(s["player_id"], s["rank"]) for s in before["substitutes"]] == [
        (bench, 5),
        (s6, 6),
    ]

    # A withdraws during drafted: deferred; bench promoted for NEXT period.
    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "选人完成后退赛"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    wbody = w.json()
    assert wbody["current_period_effect"] == "deferred_to_next_period"
    assert wbody["substitute"]["player_id"] == bench
    assert {x["player_id"] for x in wbody["captains"]} == {bench, c2, c3, c4}

    # Public period state keeps launch identity: A formal, bench substitute.
    period = _get_period(app_client)["period"]
    assert period["status"] == "drafted"
    assert [f["player_id"] for f in period["formal_captains"]] == [c1, c2, c3, c4]
    assert [s["player_id"] for s in period["substitutes"]] == [bench, s6]
    assert bench not in {f["player_id"] for f in period["formal_captains"]}
    bench_view = _get_period(app_client, bench)
    assert bench_view["my_role"] == "substitute"
    assert bench_view["my"]["is_formal_captain"] is False

    # Ops state exposes current launch identity for the frontend substitute
    # menu and keeps season-level active captains separate (bench active).
    ops_state = app_client.get("/api/ops/state", headers=headers).json()
    cp = ops_state["current_period"]
    ci = cp["captain_identity"]
    assert set(ci["formal_ids"]) == {c1, c2, c3, c4}
    assert bench not in ci["formal_ids"]
    assert set(ci["substitute_ids"]) == {bench, s6}
    assert set(ci["seated_ids"]) == {c1, c2, c3, c4}
    assert [f["player_id"] for f in ci["formal"]] == [c1, c2, c3, c4]
    assert {int(c["player_id"]) for c in cp["captains"]} == {
        c1,
        c2,
        c3,
        c4,
    }
    active_caps = {
        c["player_id"] for c in ops_state["captains"] if c["status"] == "active"
    }
    assert active_caps == {bench, c2, c3, c4}

    teams = cp["teams"]
    assert len(teams) == 4

    # Current formal captain A is still rejected as a substitute.
    a_team = next(t for t in teams if int(t["captain_id"]) == c1)
    a_out = next(
        int(m["player_id"])
        for m in a_team["members"]
        if int(m["player_id"]) != c1
    )
    bad = app_client.post(
        f"/api/ops/periods/{period_id}/roster-change",
        json={
            "team_id": int(a_team["team_id"]),
            "kind": "substitute",
            "out_player_id": a_out,
            "in_player_id": c1,
        },
        headers=headers,
    )
    assert bad.status_code == 400, bad.text
    assert bad.json()["code"] == "validation_error"
    assert "话事人不能作为替补" in bad.json()["detail"]

    # Bench (only active for NEXT period) IS eligible as a current substitute.
    target_team = next(t for t in teams if int(t["captain_id"]) != c1)
    target_team_id = int(target_team["team_id"])
    out_pid = next(
        int(m["player_id"])
        for m in target_team["members"]
        if int(m["player_id"]) != int(target_team["captain_id"])
    )
    ok = app_client.post(
        f"/api/ops/periods/{period_id}/roster-change",
        json={
            "team_id": target_team_id,
            "kind": "substitute",
            "out_player_id": out_pid,
            "in_player_id": bench,
            "note": "下一期话事人本期仍可替补",
        },
        headers=headers,
    )
    assert ok.status_code == 200, ok.text
    ok_body = ok.json()
    assert ok_body["ok"] is True
    assert ok_body["in_player_id"] == bench
    assert bench in ok_body["members"] and out_pid not in ok_body["members"]

    # No-show: bench is not a seated current-period captain -> no -7 penalty.
    ns = app_client.post(
        f"/api/ops/periods/{period_id}/no-show",
        json={"team_id": target_team_id, "player_id": bench},
        headers=headers,
    )
    assert ns.status_code == 200, ns.text
    ns_body = ns.json()
    assert ns_body["captain"] is False
    assert ns_body["linzhentaotao"] is None
    assert _rows(
        "SELECT * FROM points_ledger WHERE event_key = :key",
        {"key": f"s{sid}:linzhentaotao:{bench}"},
    ) == []

    # A current seated captain (B) still gets the 临阵脱逃 -7 penalty.
    b_team = next(t for t in teams if int(t["captain_id"]) == c2)
    ns_b = app_client.post(
        f"/api/ops/periods/{period_id}/no-show",
        json={"team_id": int(b_team["team_id"]), "player_id": c2},
        headers=headers,
    )
    assert ns_b.status_code == 200, ns_b.text
    ns_b_body = ns_b.json()
    assert ns_b_body["captain"] is True
    assert ns_b_body["linzhentaotao"]["applied"] is True
    assert ns_b_body["linzhentaotao"]["inserted"] is True
    assert ns_b_body["linzhentaotao"]["event_key"] == f"s{sid}:linzhentaotao:{c2}"


def test_ops_state_captain_identity_across_period_statuses(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    """``current_period.captain_identity`` is populated for every status."""
    db.init_db()
    scene = _captain_scene(season_status="captains_set", periods_total=2)
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    opened = app_client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text

    def _identity() -> dict[str, Any]:
        state = app_client.get("/api/ops/state", headers=headers).json()
        ci = state["current_period"]["captain_identity"]
        assert state["current_period"]["status"] in (
            "idle",
            "boarding",
            "drafting",
            "drafted",
        )
        return ci

    # idle (no seats yet)
    ci = _identity()
    assert ci["formal_ids"] == sorted([c1, c2, c3, c4])
    assert ci["substitute_ids"] == sorted([s5, s6])
    assert ci["seated_ids"] == []
    assert [f["player_id"] for f in ci["formal"]] == [c1, c2, c3, c4]
    assert all(f["seated"] is False for f in ci["formal"])

    # boarding (launch seats ABCD)
    for cid in (c1, c2, c3, c4):
        _post_ok(app_client, "/api/period/depart", cid)
    ci = _identity()
    assert ci["formal_ids"] == sorted([c1, c2, c3, c4])
    assert ci["seated_ids"] == sorted([c1, c2, c3, c4])
    assert all(f["seated"] is True for f in ci["formal"])

    # 16 pokemon on board, still boarding (no separate closed state).
    for pid in [*scene["subs"], *scene["pokemon"]]:
        _post_ok(app_client, "/api/period/board", pid)
    ci = _identity()
    assert ci["formal_ids"] == sorted([c1, c2, c3, c4])
    assert ci["seated_ids"] == sorted([c1, c2, c3, c4])
    assert ci["substitute_ids"] == sorted([s5, s6])

    # drafting then drafted
    _start_draft_all(app_client, [c1, c2, c3, c4])
    ci = _identity()
    assert ci["formal_ids"] == sorted([c1, c2, c3, c4])
    assert ci["seated_ids"] == sorted([c1, c2, c3, c4])
    _complete_draft(app_client)
    ci = _identity()
    assert ci["formal_ids"] == sorted([c1, c2, c3, c4])
    assert ci["seated_ids"] == sorted([c1, c2, c3, c4])
    assert ci["substitute_ids"] == sorted([s5, s6])


# ---------------------------------------------------------------------------
# Privacy: automatic season end reason
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["withdraw", "decline"])
def test_auto_end_reason_fixed_and_operator_reason_only_in_audit(
    app_client, db_path, fixed_clock, fixed_rng, ops_env, kind
):
    db.init_db()
    marker = f"PRIV-MARKER-{kind}-7f3a9c"
    scene = _captain_scene(
        season_status="captains_set", periods_total=2, sub_mmrs=(4100,)
    )
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5 = scene["subs"][0]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    opened = app_client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text

    # c1 withdraws -> s5 promoted; then s5 exhausts the bench.
    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "先退出"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    assert w.json()["substitute"]["player_id"] == s5
    resp = app_client.post(
        f"/api/ops/season/captains/{s5}/{kind}",
        json={"reason": marker},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    fixed_reason = (
        "话事人弃权/退出且候补用尽，赛季提前结束"
        if kind == "withdraw"
        else "候补拒绝递补且候补用尽，赛季提前结束"
    )
    assert body["ended_early"] is True
    assert body["ended_reason"] == fixed_reason
    assert marker not in (body["ended_reason"] or "")
    assert body["reason"] == marker
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "ended_early"
    assert _scalar("SELECT ended_reason FROM seasons WHERE id = :sid", {"sid": sid}) == fixed_reason

    # Operator reason is still recorded in the audit payload.
    action = "ops.captain_withdraw" if kind == "withdraw" else "ops.captain_decline"
    audits = _audit_rows(action)
    assert audits
    payload = audits[-1]["payload"]
    assert payload["reason"] == marker
    assert payload["ended_reason"] == fixed_reason
    assert marker in json.dumps(payload, ensure_ascii=False)
    end_audits = _audit_rows("season.end")
    assert len(end_audits) == 1
    assert end_audits[0]["payload"].get("reason") == fixed_reason
    assert marker not in json.dumps(end_audits[0]["payload"], ensure_ascii=False)

    # No public endpoint leaks the operator reason.
    for path in ("/api/home", "/api/season", "/api/period"):
        public = app_client.get(path)
        assert public.status_code == 200, (path, public.status_code, public.text)
        text_dump = json.dumps(public.json(), ensure_ascii=False)
        assert marker not in text_dump, path
        assert fixed_reason in text_dump, path


# ---------------------------------------------------------------------------
# FR-12.2 terminal cleanup: anonymize active captains in place
# ---------------------------------------------------------------------------


def test_delete_active_captain_anonymizes_in_place_after_ended_early(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(
        season_status="captains_set", periods_total=2, sub_mmrs=(4100,)
    )
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5 = scene["subs"][0]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    opened = app_client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text

    # Real ended_early path: c1 withdraw -> s5 promoted; s5 withdraw exhausts.
    for pid, reason in ((c1, "退出1"), (s5, "退出2")):
        resp = app_client.post(
            f"/api/ops/season/captains/{pid}/withdraw",
            json={"reason": reason},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "ended_early"
    active_before = _rows(
        "SELECT player_id, seed_no, status FROM season_captains "
        " WHERE season_id = :sid AND status = 'active' ORDER BY seed_no",
        {"sid": sid},
    )
    assert [int(r["player_id"]) for r in active_before] == [c2, c3, c4]
    ledger_before = _scalar("SELECT COUNT(*) FROM points_ledger")
    caps_total_before = _scalar("SELECT COUNT(*) FROM season_captains WHERE season_id = :sid", {"sid": sid})

    # Give c2 a live session and private fields to verify cleanup.
    _issue_player_token(c2)
    assert _scalar("SELECT COUNT(*) FROM player_sessions WHERE player_id = :pid", {"pid": c2}) >= 1

    # Explicit mode=anonymize on an active captain in place.
    resp = app_client.post(
        f"/api/ops/players/{c2}/delete",
        json={"mode": "anonymize", "reason": "清理"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["actual_mode"] == "anonymize"
    assert body["anonymized"] is True
    assert body["deleted"] is False
    assert body["fallback"] is False
    assert body["nickname"] == f"已删除-{c2}"
    assert body["stage"] == "ended_early"
    prow = _rows(
        "SELECT nickname, status, anonymized_at, steam_friend_code, wechat_nick, "
        "       intro, password_hash, signup_ip_hash FROM players WHERE id = :pid",
        {"pid": c2},
    )[0]
    assert prow["nickname"] == f"已删除-{c2}"
    assert prow["status"] == "withdrawn"
    assert prow["anonymized_at"] == _iso()
    for field in ("steam_friend_code", "wechat_nick", "intro", "password_hash", "signup_ip_hash"):
        assert prow[field] is None, field
    assert _scalar("SELECT COUNT(*) FROM player_sessions WHERE player_id = :pid", {"pid": c2}) == 0

    # mode=delete falls back to anonymize for another active captain.
    resp = app_client.post(
        f"/api/ops/players/{c3}/delete",
        json={"mode": "delete", "reason": "清理2"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body3 = resp.json()
    assert body3["actual_mode"] == "anonymize"
    assert body3["anonymized"] is True
    assert body3["deleted"] is False
    assert body3["fallback"] is True
    assert body3["fallback_reason"] == "stage_not_signup"
    assert body3["nickname"] == f"已删除-{c3}"
    assert body3["stage"] == "ended_early"

    # History kept: season_captains rows remain active, no penalty/backfill,
    # no new substitutes/declines/ledger.
    active_after = _rows(
        "SELECT player_id, seed_no, status FROM season_captains "
        " WHERE season_id = :sid AND status = 'active' ORDER BY seed_no",
        {"sid": sid},
    )
    assert active_after == active_before
    assert _scalar("SELECT COUNT(*) FROM season_captains WHERE season_id = :sid", {"sid": sid}) == caps_total_before
    assert _scalar("SELECT COUNT(*) FROM points_ledger") == ledger_before
    assert _scalar("SELECT COUNT(*) FROM captain_declines") == 0
    # Player rows survive with anonymized nicknames (historical refs resolve).
    assert _rows(
        "SELECT id, nickname FROM players WHERE id IN (:a, :b) ORDER BY id",
        {"a": c2, "b": c3},
    ) == [
        {"id": c2, "nickname": f"已删除-{c2}"},
        {"id": c3, "nickname": f"已删除-{c3}"},
    ]


def _bootstrap_full_to_finished(client, ops_token: str) -> dict[str, Any]:
    """Empty DB -> season finished via the real HTTP flow (1 period)."""
    headers = _ops_headers(ops_token)
    init = client.post(
        "/api/ops/season/init",
        json={"name": "S1-Finish", "periods_total": 1},
        headers=headers,
    )
    assert init.status_code == 200, init.text
    season_id = int(init.json()["season_id"])
    players_ids = [
        _add_player(
            f"选手{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1 if idx < 6 else 0,
            steam=f"9876570{idx:04d}",
        )
        for idx, mmr in enumerate(
            [4000, 4200, 4400, 4600, 4100, 4500, *[5000 + i * 20 for i in range(14)]]
        )
    ]
    formal = players_ids[:4]
    subs = players_ids[4:6]
    pokemon = players_ids[6:]
    assert len(players_ids) == 20 and len(pokemon) == 14

    for path in (
        "/api/ops/season/close-registration",
        "/api/ops/season/lock-score",
        "/api/ops/season/vote/open",
    ):
        resp = client.post(path, headers=headers)
        assert resp.status_code == 200, (path, resp.text)
    voted = client.put(
        "/api/vote",
        json={"candidate_ids": formal},
        headers=_player_headers(pokemon[0]),
    )
    assert voted.status_code == 200, voted.text
    vote_closed = client.post("/api/ops/season/vote/close", headers=headers)
    assert vote_closed.status_code == 200, vote_closed.text
    vc = vote_closed.json()
    assert [c["player_id"] for c in vc["captains"]] == formal
    assert [s["player_id"] for s in vc["substitutes"]] == subs

    opened = client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text
    period_id = int(opened.json()["period_id"])
    assert opened.json()["period_no"] == 1
    for cid in formal:
        _post_ok(client, "/api/period/depart", cid)
    for bid in [*pokemon, *subs]:
        _post_ok(client, "/api/period/board", bid)
    _start_draft_all(client, formal)
    assert _get_period(client)["period"]["status"] == "drafting"
    draft = client.get("/api/draft").json()
    assert draft["pick_order"] == SNAKE
    _complete_draft(client, draft)
    assert _get_period(client)["period"]["status"] == "drafted"

    bracket = client.get("/api/bracket").json()
    semis = sorted(
        (m for m in bracket["matches"] if m["stage"] == "semi"),
        key=lambda m: m["slot"],
    )
    assert len(semis) == 2
    for idx, semi in enumerate(semis):
        resp = client.post(
            f"/api/ops/matches/{semi['id']}/result",
            json={
                "status": "done",
                "winner_team": semi["team_a"],
                "score_a": 2,
                "score_b": 0,
                "dota_match_id": 413456789 + idx,
                "note": f"半决赛 {idx}",
            },
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
    bracket = client.get("/api/bracket").json()
    final = next(m for m in bracket["matches"] if m["stage"] == "final")
    assert final["team_a"] is not None and final["team_b"] is not None
    resp = client.post(
        f"/api/ops/matches/{final['id']}/result",
        json={
            "status": "done",
            "winner_team": final["team_a"],
            "score_a": 2,
            "score_b": 1,
            "dota_match_id": 423456789,
            "note": "决赛",
        },
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    preview = client.post(f"/api/ops/periods/{period_id}/settle", headers=headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()["can_settle"] is True
    settled = client.post(
        f"/api/ops/periods/{period_id}/settle",
        json={"confirm": True},
        headers=headers,
    )
    assert settled.status_code == 200, settled.text
    assert settled.json()["season_status"] == "finished"
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": season_id}) == "finished"
    return {
        "season_id": season_id,
        "period_id": period_id,
        "formal": formal,
        "subs": subs,
        "pokemon": pokemon,
    }


def test_delete_active_captain_anonymizes_in_place_after_finished(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    scene = _bootstrap_full_to_finished(app_client, ops_token)
    sid = scene["season_id"]
    formal = scene["formal"]
    c1, c2, c3, _c4 = formal

    # Finished path: active captains exist and both modes anonymize in place.
    active_before = _rows(
        "SELECT player_id, seed_no, status FROM season_captains "
        " WHERE season_id = :sid AND status = 'active' ORDER BY seed_no",
        {"sid": sid},
    )
    assert [int(r["player_id"]) for r in active_before] == formal
    ledger_before = _scalar("SELECT COUNT(*) FROM points_ledger")
    caps_total_before = _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid", {"sid": sid}
    )
    history_tables = {
        "season_captains": _scalar(
            "SELECT COUNT(*) FROM season_captains WHERE player_id = :pid", {"pid": c1}
        ),
        "period_captains": _scalar(
            "SELECT COUNT(*) FROM period_captains WHERE player_id = :pid", {"pid": c1}
        ),
        "period_roster": _scalar(
            "SELECT COUNT(*) FROM period_roster WHERE player_id = :pid", {"pid": c1}
        ),
        "period_teams": _scalar(
            "SELECT COUNT(*) FROM period_teams WHERE captain_id = :pid", {"pid": c1}
        ),
    }
    assert all(v > 0 for v in history_tables.values())

    resp = app_client.post(
        f"/api/ops/players/{c1}/delete",
        json={"mode": "anonymize", "reason": "终局清理"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["actual_mode"] == "anonymize"
    assert body["anonymized"] is True
    assert body["fallback"] is False
    assert body["nickname"] == f"已删除-{c1}"
    assert body["stage"] == "finished"
    prow = _rows(
        "SELECT nickname, status, anonymized_at, steam_friend_code, wechat_nick, "
        "       intro, password_hash, signup_ip_hash FROM players WHERE id = :pid",
        {"pid": c1},
    )[0]
    assert prow["nickname"] == f"已删除-{c1}"
    assert prow["status"] == "withdrawn"
    assert prow["anonymized_at"] == _iso()
    for field in ("steam_friend_code", "wechat_nick", "intro", "password_hash", "signup_ip_hash"):
        assert prow[field] is None, field
    assert _scalar("SELECT COUNT(*) FROM player_sessions WHERE player_id = :pid", {"pid": c1}) == 0

    # mode=delete also falls back to anonymize in terminal cleanup.
    resp = app_client.post(
        f"/api/ops/players/{c2}/delete",
        json={"mode": "delete", "reason": "终局清理2"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body2 = resp.json()
    assert body2["actual_mode"] == "anonymize"
    assert body2["fallback"] is True
    assert body2["fallback_reason"] == "stage_not_signup"
    assert body2["nickname"] == f"已删除-{c2}"
    assert body2["stage"] == "finished"

    # Season captains/history untouched; no penalty/backfill; ledger unchanged.
    assert _rows(
        "SELECT player_id, seed_no, status FROM season_captains "
        " WHERE season_id = :sid AND status = 'active' ORDER BY seed_no",
        {"sid": sid},
    ) == active_before
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid", {"sid": sid}
    ) == caps_total_before
    assert _scalar("SELECT COUNT(*) FROM points_ledger") == ledger_before
    assert _scalar("SELECT COUNT(*) FROM captain_declines") == 0
    for table, sql, params in (
        ("season_captains", "SELECT COUNT(*) FROM season_captains WHERE player_id = :pid", {"pid": c1}),
        ("period_captains", "SELECT COUNT(*) FROM period_captains WHERE player_id = :pid", {"pid": c1}),
        ("period_roster", "SELECT COUNT(*) FROM period_roster WHERE player_id = :pid", {"pid": c1}),
        ("period_teams", "SELECT COUNT(*) FROM period_teams WHERE captain_id = :pid", {"pid": c1}),
    ):
        assert _scalar(sql, params) == history_tables[table], table
    assert _rows(
        "SELECT id, nickname FROM players WHERE id IN (:a, :b) ORDER BY id",
        {"a": c1, "b": c2},
    ) == [
        {"id": c1, "nickname": f"已删除-{c1}"},
        {"id": c2, "nickname": f"已删除-{c2}"},
    ]


def test_delete_active_captain_still_rejected_before_terminal(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="ongoing", periods_total=2)
    sid = scene["season_id"]
    c1 = scene["formal"][0]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    for mode in ("anonymize", "delete"):
        resp = app_client.post(
            f"/api/ops/players/{c1}/delete",
            json={"mode": mode, "reason": "尝试"},
            headers=headers,
        )
        assert resp.status_code == 409, (mode, resp.text)
        body = resp.json()
        assert body["code"] == "state_conflict"
        assert "话事人" in body["detail"]
    assert _scalar("SELECT status FROM players WHERE id = :pid", {"pid": c1}) == "registered"
    assert _scalar(
        "SELECT status FROM season_captains WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": c1},
    ) == "active"
