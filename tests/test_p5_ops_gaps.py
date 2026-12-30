"""P5-B ops gaps tests: ``periods/open``, captain ``withdraw`` and ``decline``.

Covers FR-3.8/FR-3.10/FR-4.1/FR-12.2/TC-41 plus an end-to-end operations
path from an empty database to ``finished`` and to ``ended_early``.

All names, ids and scores are synthetic; every test runs on the isolated temp
SQLite DB and frozen clock from ``tests/conftest.py``.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text

from app import clock, db, session
from app.services import ops as ops_service

OPS_PASSWORD = "ops-test-password-1234567890"
FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z (matches conftest)
SNAKE = [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]
FORBIDDEN_KEYS = ("password", "passwd", "token", "secret", "steam", "wechat")
FORBIDDEN_VALUES = ("scrypt$aa$bb", "98765000001", "98765000002")


# ---------------------------------------------------------------------------
# Fixtures / DB helpers
# ---------------------------------------------------------------------------


@pytest.fixture
def ops_env(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("OPS_PASSWORD", OPS_PASSWORD)
    return OPS_PASSWORD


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
    status: str = "ongoing",
    periods_total: int = 4,
    name: str = "S1-P5",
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


def _add_period(season_id: int, period_no: int = 1, status: str = "idle") -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO periods (season_id, period_no, status, created_at) "
                    "VALUES (:sid, :no, :status, :at) RETURNING id"
                ),
                {"sid": season_id, "no": period_no, "status": status, "at": _iso()},
            ).scalar_one()
        )


def _seed_period_seats(period_id: int, captain_ids: list[int]) -> None:
    with db.write_connect() as conn:
        for idx, pid in enumerate(captain_ids, start=1):
            conn.execute(
                text(
                    "INSERT INTO period_captains "
                    "  (period_id, player_id, seed_no, source, created_at) "
                    "VALUES (:pid, :uid, :seed, 'captain', :at)"
                ),
                {"pid": period_id, "uid": int(pid), "seed": idx, "at": _iso()},
            )


def _insert_ranking(
    season_id: int,
    formal: list[int],
    subs: list[int],
    *,
    active_formal: list[int] | None = None,
) -> None:
    """Write closed vote result + active ``season_captains`` rows."""
    if active_formal is None:
        active_formal = formal
    ranking: list[dict[str, Any]] = []
    with db.write_connect() as conn:
        for idx, pid in enumerate(active_formal, start=1):
            conn.execute(
                text(
                    "INSERT INTO season_captains "
                    "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
                    "VALUES (:sid, :pid, :seed, 'main', 'active', :at)"
                ),
                {"sid": season_id, "pid": int(pid), "seed": idx, "at": _iso()},
            )
        for idx, pid in enumerate(formal, start=1):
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
                    "seed_no": idx if pid in active_formal else None,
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
    season_status: str = "ongoing",
    periods_total: int = 4,
    formal_mmrs: tuple[int, ...] = (4000, 4200, 4400, 4600),
    sub_mmrs: tuple[int, ...] = (4100, 4500),
    active_formal_count: int = 4,
    name: str = "S1-P5",
) -> dict[str, Any]:
    season_id = _create_season(
        status=season_status, periods_total=periods_total, name=name
    )
    formal = [
        _add_player(
            f"正式{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1,
            steam=f"9876500000{idx + 1}",
        )
        for idx, mmr in enumerate(formal_mmrs)
    ]
    subs = [
        _add_player(
            f"候补{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1,
            steam=f"9876500010{idx + 1}",
        )
        for idx, mmr in enumerate(sub_mmrs)
    ]
    _insert_ranking(
        season_id,
        formal,
        subs,
        active_formal=formal[:active_formal_count],
    )
    return {
        "season_id": season_id,
        "formal": formal,
        "subs": subs,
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
    return {"cookie": f"{session.PLAYER_SESSION_COOKIE}={_issue_player_token(player_id)}"}


def _audit_rows(action: str) -> list[dict[str, Any]]:
    return _rows(
        "SELECT * FROM audit_logs WHERE action = :action ORDER BY id",
        {"action": action},
    )


def _audit_payload(row: dict[str, Any]) -> dict[str, Any]:
    raw = row.get("payload")
    if not raw:
        return {}
    return json.loads(raw)


def _all_keys(value: Any, out: set[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            out.add(str(key).lower())
            _all_keys(item, out)
    elif isinstance(value, list):
        for item in value:
            _all_keys(item, out)


def _assert_no_sensitive(value: Any) -> None:
    keys: set[str] = set()
    _all_keys(value, keys)
    for key in keys:
        for forbidden in FORBIDDEN_KEYS:
            assert forbidden not in key, f"forbidden response/audit key: {key}"
    text_value = json.dumps(value, ensure_ascii=False)
    for forbidden in FORBIDDEN_VALUES:
        assert forbidden not in text_value


# ---------------------------------------------------------------------------
# periods/open
# ---------------------------------------------------------------------------


def test_periods_open_preconditions_and_transitions(
    app_client, db_path, fixed_clock, ops_env
):
    db.init_db()
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)

    # No season yet.
    resp = app_client.post("/api/ops/periods/open", headers=headers)
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"
    assert "尚未初始化" in resp.json()["detail"]

    season_id = _create_season(status="signup", periods_total=2, name="S1-Open")
    for status in ("signup", "score_public", "score_locked", "captain_vote"):
        with db.write_connect() as conn:
            conn.execute(
                text("UPDATE seasons SET status = :s WHERE id = :sid"),
                {"s": status, "sid": season_id},
            )
        resp = app_client.post("/api/ops/periods/open", headers=headers)
        assert resp.status_code == 409, status
        assert resp.json()["code"] == "state_conflict"
    assert _scalar("SELECT COUNT(*) FROM periods") == 0

    # Terminal stages.
    for status, word in (("ended_early", "提前结束"), ("finished", "已结束")):
        with db.write_connect() as conn:
            conn.execute(
                text("UPDATE seasons SET status = :s WHERE id = :sid"),
                {"s": status, "sid": season_id},
            )
        resp = app_client.post("/api/ops/periods/open", headers=headers)
        assert resp.status_code == 409
        assert word in resp.json()["detail"]

    # captains_set -> first period opens, season moves to ongoing.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET status = 'captains_set' WHERE id = :sid"),
            {"sid": season_id},
        )
    resp = app_client.post("/api/ops/periods/open", headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["period_no"] == 1
    assert body["status"] == "idle"
    assert body["season_status"] == "ongoing"
    assert body["season_status_before"] == "captains_set"
    assert body["periods_total"] == 2
    assert body["period"]["id"] == body["period_id"]
    assert body["period"]["period_no"] == 1
    assert body["period"]["status"] == "idle"
    assert body["period"]["boarding_count"] == 0
    assert body["current_period"]["period_no"] == 1
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": season_id}) == "ongoing"
    assert _scalar("SELECT status FROM periods WHERE id = :pid", {"pid": body["period_id"]}) == "idle"
    audits = _audit_rows("ops.periods_open")
    assert len(audits) == 1
    assert audits[0]["actor_type"] == "ops"
    assert audits[0]["target_type"] == "period"
    assert audits[0]["target_id"] == body["period_id"]
    payload = _audit_payload(audits[0])
    assert payload["period_no"] == 1
    assert payload["season_status_after"] == "ongoing"
    assert payload["is_first_period"] is True
    _assert_no_sensitive(body)
    _assert_no_sensitive(payload)

    # Public state agrees.
    period_state = app_client.get("/api/period").json()
    assert period_state["period"]["period_no"] == 1
    assert period_state["period"]["status"] == "idle"
    ops_state = app_client.get("/api/ops/state", headers=headers).json()
    assert ops_state["status"] == "ongoing"
    assert ops_state["current_period"]["period_no"] == 1

    # Unsettled latest period blocks opening the next one.
    resp = app_client.post("/api/ops/periods/open", headers=headers)
    assert resp.status_code == 409
    assert "尚未结算" in resp.json()["detail"]
    assert _scalar("SELECT COUNT(*) FROM periods") == 1

    # Settle period 1 (simulated state) -> period 2 opens.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE periods SET status = 'settled', settled_at = :at "
                " WHERE id = :pid"
            ),
            {"at": _iso(), "pid": body["period_id"]},
        )
    resp = app_client.post("/api/ops/periods/open", headers=headers)
    assert resp.status_code == 200, resp.text
    second = resp.json()
    assert second["period_no"] == 2
    assert second["status"] == "idle"
    assert second["season_status"] == "ongoing"
    assert second["periods_total"] == 2
    assert len(_audit_rows("ops.periods_open")) == 2
    assert _scalar("SELECT MAX(period_no) FROM periods") == 2

    # Last period settled but season not yet reconciled -> 409 (cap reached).
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE periods SET status = 'settled', settled_at = :at "
                " WHERE id = :pid"
            ),
            {"at": _iso(), "pid": second["period_id"]},
        )
    resp = app_client.post("/api/ops/periods/open", headers=headers)
    assert resp.status_code == 409
    assert "已开满" in resp.json()["detail"]
    assert _scalar("SELECT COUNT(*) FROM periods") == 2


# ---------------------------------------------------------------------------
# withdraw
# ---------------------------------------------------------------------------


def test_withdraw_promotes_substitute_reseeds_and_is_idempotent(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="captains_set")
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)

    resp = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "  个人原因  "},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    assert body["withdrawn"] is True
    assert body["already_withdrawn"] is False
    assert body["player_id"] == c1
    assert body["reason"] == "个人原因"
    assert body["season_status_after"] == "captains_set"
    assert body["ended_early"] is False
    assert body["seeds_rescheduled"] is True
    # New active set: c5(4100) c2(4200) c3(4400) c4(4600)
    assert body["seed_order"] == [s5, c2, c3, c4]
    assert body["seed_no"] == {
        str(s5): 1,
        str(c2): 2,
        str(c3): 3,
        str(c4): 4,
    }
    assert body["captains"] and [x["player_id"] for x in body["captains"]] == [
        s5,
        c2,
        c3,
        c4,
    ]
    assert [x["seed_no"] for x in body["captains"]] == [1, 2, 3, 4]
    sub = body["substitute"]
    assert sub["player_id"] == s5
    assert sub["elected_via"] == "substitute"
    assert sub["seed_no"] == 1
    assert sub["rank"] == 5
    assert body["current_period"] is None
    assert body["current_period_effect"] == "no_period"

    penalty = body["penalty"]
    expected_key = f"s{sid}:linzhentaotao:{c1}"
    assert penalty["event_key"] == expected_key
    assert penalty["title_code"] == "linzhentaotao"
    assert penalty["delta"] == -7
    assert penalty["board"] == "pokemon"
    assert penalty["period_id"] is None
    assert penalty["inserted"] is True
    assert penalty["already_exists"] is False

    # DB state: withdrawn row keeps history; ledger booked once.
    cap_rows = _rows(
        "SELECT player_id, seed_no, elected_via, status, withdrawn_at "
        "  FROM season_captains WHERE season_id = :sid ORDER BY seed_no, player_id",
        {"sid": sid},
    )
    by_pid = {int(r["player_id"]): r for r in cap_rows}
    assert by_pid[c1]["status"] == "withdrawn"
    assert by_pid[c1]["withdrawn_at"] == _iso()
    active_rows = sorted(
        (int(r["seed_no"]), int(r["player_id"]), r["elected_via"])
        for r in cap_rows
        if r["status"] == "active"
    )
    assert active_rows == [
        (1, s5, "substitute"),
        (2, c2, "main"),
        (3, c3, "main"),
        (4, c4, "main"),
    ]
    ledger = _rows(
        "SELECT * FROM points_ledger WHERE event_key = :key", {"key": expected_key}
    )
    assert len(ledger) == 1
    assert ledger[0]["period_id"] is None
    assert ledger[0]["player_id"] == c1
    assert ledger[0]["title_code"] == "linzhentaotao"
    assert ledger[0]["delta"] == -7
    assert ledger[0]["board"] == "pokemon"
    assert "个人原因" in (ledger[0]["note"] or "")

    audits = _audit_rows("ops.captain_withdraw")
    assert len(audits) == 1
    apayload = _audit_payload(audits[0])
    assert apayload["player_id"] == c1
    assert apayload["promoted_player_id"] == s5
    assert apayload["seed_order"] == [s5, c2, c3, c4]
    assert apayload["penalty"]["event_key"] == expected_key
    _assert_no_sensitive(body)
    _assert_no_sensitive(apayload)

    # Repeated click: idempotent, no second penalty/substitute.
    repeat = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "重复点击"},
        headers=headers,
    )
    assert repeat.status_code == 200, repeat.text
    rbody = repeat.json()
    assert rbody["already_withdrawn"] is True
    assert rbody["withdrawn_at"] == _iso()
    assert rbody["penalty"]["inserted"] is False
    assert rbody["penalty"]["already_exists"] is True
    assert rbody["substitute"] is None
    assert rbody["seeds_rescheduled"] is False
    assert _scalar(
        "SELECT COUNT(*) FROM points_ledger WHERE title_code = 'linzhentaotao'"
    ) == 1
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND status = 'active'",
        {"sid": sid},
    ) == 4
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": s6},
    ) == 0
    assert len(_audit_rows("ops.captain_withdraw")) == 1

    # Non-active players / unknown players / bad input.
    pokemon = _add_player("普通选手", mmr=5000, steam="98765000099")
    resp = app_client.post(
        f"/api/ops/season/captains/{pokemon}/withdraw",
        json={"reason": "x"},
        headers=headers,
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"
    resp = app_client.post(
        "/api/ops/season/captains/999999/withdraw",
        json={"reason": "x"},
        headers=headers,
    )
    assert resp.status_code == 404
    for bad_reason in (123, True, "x" * 501):
        resp = app_client.post(
            f"/api/ops/season/captains/{c2}/withdraw",
            json={"reason": bad_reason},
            headers=headers,
        )
        assert resp.status_code == 400, bad_reason
        assert resp.json()["code"] == "validation_error"
    resp = app_client.post(
        f"/api/ops/season/captains/{c2}/withdraw",
        json=["not", "object"],
        headers=headers,
    )
    assert resp.status_code == 400
    # c2 untouched by invalid attempts.
    assert _scalar(
        "SELECT status FROM season_captains WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": c2},
    ) == "active"


def test_withdraw_tie_mmr_draws_lot_and_records_seed_lots(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    # c1 and c2 share MMR 4000; withdrawing c3 leaves the tied pair active.
    scene = _captain_scene(
        season_status="ongoing",
        formal_mmrs=(4000, 4000, 4400, 4600),
        sub_mmrs=(4100, 4500),
    )
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, _s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    resp = app_client.post(
        f"/api/ops/season/captains/{c3}/withdraw",
        json={"reason": "同分测试"},
        headers=_ops_headers(ops_token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert set(body["seed_lots"]) == {str(c1), str(c2)}
    # c1/c2 occupy seeds 1-2 in lot order; s5(4100) is seed 3, c4(4600) seed 4.
    assert body["seed_order"][:2] in ([c1, c2], [c2, c1])
    assert body["seed_order"][2:] == [s5, c4]
    assert body["seed_no"][str(c1)] in (1, 2)
    assert body["seed_no"][str(c2)] in (1, 2)
    assert body["seed_no"][str(s5)] == 3
    assert body["seed_no"][str(c4)] == 4
    assert [x["player_id"] for x in body["captains"]] == body["seed_order"]
    # Persisted lots match the response and DB active seeds.
    stored = _rows(
        "SELECT player_id, seed_no FROM season_captains "
        " WHERE season_id = :sid AND status = 'active' ORDER BY seed_no",
        {"sid": sid},
    )
    assert [int(r["player_id"]) for r in stored] == body["seed_order"]


def test_withdraw_idle_period_applies_immediately(app_client, db_path, fixed_clock, fixed_rng, ops_env):
    db.init_db()
    scene = _captain_scene(season_status="captains_set")
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)

    opened = app_client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text
    pid = opened.json()["period_id"]

    # 3/4 captains depart -> period stays idle with 3 seats.
    for cid in (c1, c2, c3):
        resp = app_client.post("/api/period/depart", headers=_player_headers(cid))
        assert resp.status_code == 200, resp.text
    assert _scalar("SELECT status FROM periods WHERE id = :pid", {"pid": pid}) == "idle"
    seats_before = _rows(
        "SELECT player_id, seed_no, source FROM period_captains "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": pid},
    )
    assert [int(r["player_id"]) for r in seats_before] == [c1, c2, c3]

    # Withdrawing the present c1 takes effect in the current idle period.
    resp = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "赛前退出"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["current_period_effect"] == "applied"
    assert body["current_period"]["status"] == "idle"
    assert body["current_period"]["effect"] == "applied"
    assert body["seed_order"] == [s5, c2, c3, c4]

    seats_after = _rows(
        "SELECT player_id, seed_no, source FROM period_captains "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": pid},
    )
    assert [int(r["player_id"]) for r in seats_after] == [c2, c3]
    assert [int(r["seed_no"]) for r in seats_after] == [1, 2]
    assert _scalar(
        "SELECT present FROM period_captain_presence "
        " WHERE period_id = :pid AND player_id = :uid",
        {"pid": pid, "uid": c1},
    ) == 0
    # season_captains active seeds updated for the current period.
    active_rows = _rows(
        "SELECT player_id, seed_no FROM season_captains "
        " WHERE season_id = :sid AND status = 'active' ORDER BY seed_no",
        {"sid": sid},
    )
    assert [int(r["player_id"]) for r in active_rows] == [s5, c2, c3, c4]
    assert [int(r["seed_no"]) for r in active_rows] == [1, 2, 3, 4]

    # Withdrawn captain can no longer depart; promoted substitute can.
    resp = app_client.post("/api/period/depart", headers=_player_headers(c1))
    assert resp.status_code == 403
    for cid in (c4, s5):
        resp = app_client.post("/api/period/depart", headers=_player_headers(cid))
        assert resp.status_code == 200, resp.text
    assert _scalar("SELECT status FROM periods WHERE id = :pid", {"pid": pid}) == "boarding"
    seats_boarding = _rows(
        "SELECT player_id, seed_no FROM period_captains "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": pid},
    )
    assert [int(r["player_id"]) for r in seats_boarding] == [s5, c2, c3, c4]
    assert [int(r["seed_no"]) for r in seats_boarding] == [1, 2, 3, 4]


@pytest.mark.parametrize(
    "period_status", ["boarding", "drafting", "drafted", "settled"]
)
def test_withdraw_in_started_period_keeps_current_order_and_defers_next(
    app_client, db_path, fixed_clock, fixed_rng, ops_env, period_status
):
    db.init_db()
    scene = _captain_scene(season_status="ongoing", periods_total=4)
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, _s6 = scene["subs"]
    pid = _add_period(sid, 1, period_status)
    _seed_period_seats(pid, [c1, c2, c3, c4])
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO period_captain_presence "
                "  (period_id, player_id, present, updated_at) "
                "VALUES (:pid, :uid, 1, :at)"
            ),
            {"pid": pid, "uid": c1, "at": _iso()},
        )

    ops_token = _login_ops(app_client)
    resp = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "赛季中途退出"},
        headers=_ops_headers(ops_token),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["current_period_effect"] == "deferred_to_next_period"
    assert body["current_period"]["status"] == period_status
    assert body["current_period"]["effect"] == "deferred_to_next_period"
    assert body["ended_early"] is False
    assert body["season_status_after"] == "ongoing"
    # Next-period/season basis: 4 active captains reseeded by MMR.
    assert body["seed_order"] == [s5, c2, c3, c4]
    assert [x["player_id"] for x in body["captains"]] == [s5, c2, c3, c4]

    # Current period snapshot and presence remain untouched.
    seats = _rows(
        "SELECT player_id, seed_no, source FROM period_captains "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": pid},
    )
    assert [int(r["player_id"]) for r in seats] == [c1, c2, c3, c4]
    assert [int(r["seed_no"]) for r in seats] == [1, 2, 3, 4]
    assert _scalar(
        "SELECT present FROM period_captain_presence "
        " WHERE period_id = :pid AND player_id = :uid",
        {"pid": pid, "uid": c1},
    ) == 1
    assert _scalar("SELECT status FROM periods WHERE id = :pid", {"pid": pid}) == period_status

    # Penalty still immutably booked on the pokemon track.
    ledger = _rows(
        "SELECT * FROM points_ledger WHERE event_key = :key",
        {"key": f"s{sid}:linzhentaotao:{c1}"},
    )
    assert len(ledger) == 1
    assert ledger[0]["board"] == "pokemon"
    assert ledger[0]["delta"] == -7


def test_withdraw_without_substitute_ends_season_early(app_client, db_path, fixed_clock, ops_env):
    db.init_db()
    # Only one substitute in the ranking.
    scene = _captain_scene(season_status="ongoing", sub_mmrs=(4100,))
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5 = scene["subs"][0]
    pid = _add_period(sid, 1, "drafting")
    _seed_period_seats(pid, [c1, c2, c3, c4])
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)

    first = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "退出1"},
        headers=headers,
    )
    assert first.status_code == 200, first.text
    assert first.json()["ended_early"] is False
    assert first.json()["substitute"]["player_id"] == s5

    # Withdrawing the promoted substitute exhausts the bench -> ended_early.
    second = app_client.post(
        f"/api/ops/season/captains/{s5}/withdraw",
        json={"reason": "退出2"},
        headers=headers,
    )
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["ended_early"] is True
    assert body["season_status_after"] == "ended_early"
    assert body["substitute"] is None
    assert body["seeds_rescheduled"] is False
    assert body["current_period_effect"] == "frozen"
    assert body["current_period"]["status"] == "drafting"
    assert "候补用尽" in (body["ended_reason"] or "")
    season_row = _rows("SELECT * FROM seasons WHERE id = :sid", {"sid": sid})[0]
    assert season_row["status"] == "ended_early"
    assert season_row["ended_at"] == _iso()
    assert "候补用尽" in (season_row["ended_reason"] or "")
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND status = 'active'",
        {"sid": sid},
    ) == 3
    # Ledger booked for both withdrawn captains, board pokemon.
    ledger = _rows(
        "SELECT player_id, board, delta FROM points_ledger "
        " WHERE season_id = :sid AND title_code = 'linzhentaotao' ORDER BY player_id",
        {"sid": sid},
    )
    assert {(int(r["player_id"]), r["board"], int(r["delta"])) for r in ledger} == {
        (c1, "pokemon", -7),
        (s5, "pokemon", -7),
    }
    # Draft state was frozen in place, not mutated.
    assert _scalar("SELECT status FROM periods WHERE id = :pid", {"pid": pid}) == "drafting"
    assert len(_audit_rows("ops.captain_withdraw")) == 2
    assert len(_audit_rows("season.end")) == 1


# ---------------------------------------------------------------------------
# decline
# ---------------------------------------------------------------------------


def test_decline_promotes_next_and_exhaustion_ends_early(app_client, db_path, fixed_clock, fixed_rng, ops_env):
    db.init_db()
    scene = _captain_scene(season_status="ongoing")
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)

    # Formal captain must use withdraw, not decline.
    resp = app_client.post(
        f"/api/ops/season/captains/{c1}/decline",
        json={"reason": "x"},
        headers=headers,
    )
    assert resp.status_code == 409
    assert "弃权" in resp.json()["detail"]

    # Non-candidate and unknown players.
    outsider = _add_player("路人选手", mmr=5100, steam="98765000088")
    resp = app_client.post(
        f"/api/ops/season/captains/{outsider}/decline",
        json={"reason": "x"},
        headers=headers,
    )
    assert resp.status_code == 409
    resp = app_client.post(
        "/api/ops/season/captains/999999/decline",
        json={"reason": "x"},
        headers=headers,
    )
    assert resp.status_code == 404

    # c1 withdraws -> s5 is promoted (called to fill the vacancy).
    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "退出"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    assert w.json()["substitute"]["player_id"] == s5

    # s5 refuses the promoted seat -> s6 is promoted next.
    declined = app_client.post(
        f"/api/ops/season/captains/{s5}/decline",
        json={"reason": " 临时有事 "},
        headers=headers,
    )
    assert declined.status_code == 200, declined.text
    body = declined.json()
    assert body["ok"] is True
    assert body["declined"] is True
    assert body["already_declined"] is False
    assert body["removed_active"] is True
    assert body["reason"] == "临时有事"
    assert body["ended_early"] is False
    assert body["season_status_after"] == "ongoing"
    assert body["seeds_rescheduled"] is True
    # c6(4500) comes before c4(4600); c2(4200), c3(4400) rise.
    assert body["seed_order"] == [c2, c3, s6, c4]
    assert [x["player_id"] for x in body["captains"]] == [c2, c3, s6, c4]
    assert [x["seed_no"] for x in body["captains"]] == [1, 2, 3, 4]
    assert body["substitute"]["player_id"] == s6
    assert body["substitute"]["elected_via"] == "substitute"
    assert body["substitute"]["rank"] == 6
    assert body["penalty"]["event_key"] == f"s{sid}:linzhentaotao:{s5}"
    assert body["penalty"]["board"] == "pokemon"
    assert body["penalty"]["delta"] == -7
    assert body["penalty"]["period_id"] is None
    assert body["penalty"]["inserted"] is True

    declines = _rows(
        "SELECT * FROM captain_declines WHERE season_id = :sid", {"sid": sid}
    )
    assert len(declines) == 1
    assert int(declines[0]["player_id"]) == s5
    assert declines[0]["reason"] == "临时有事"
    assert _scalar(
        "SELECT status FROM season_captains WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": s5},
    ) == "withdrawn"
    assert _scalar(
        "SELECT status FROM season_captains WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": s6},
    ) == "active"
    audits = _audit_rows("ops.captain_decline")
    assert len(audits) == 1
    apayload = _audit_payload(audits[0])
    assert apayload["player_id"] == s5
    assert apayload["removed_active"] is True
    assert apayload["promoted_player_id"] == s6
    _assert_no_sensitive(body)
    _assert_no_sensitive(apayload)

    # Repeated decline click is idempotent.
    repeat = app_client.post(
        f"/api/ops/season/captains/{s5}/decline",
        json={"reason": "重复"},
        headers=headers,
    )
    assert repeat.status_code == 200, repeat.text
    rbody = repeat.json()
    assert rbody["already_declined"] is True
    assert rbody["reason"] == "临时有事"
    assert rbody["penalty"]["inserted"] is False
    assert rbody["substitute"] is None
    assert rbody["seeds_rescheduled"] is False
    assert len(_audit_rows("ops.captain_decline")) == 1
    assert _scalar("SELECT COUNT(*) FROM captain_declines") == 1
    assert _scalar(
        "SELECT COUNT(*) FROM points_ledger WHERE title_code = 'linzhentaotao'"
    ) == 2  # c1 withdraw + s5 decline

    # Last substitute declines -> bench exhausted -> ended_early.
    last = app_client.post(
        f"/api/ops/season/captains/{s6}/decline",
        json={"reason": "也不去"},
        headers=headers,
    )
    assert last.status_code == 200, last.text
    lbody = last.json()
    assert lbody["removed_active"] is True
    assert lbody["substitute"] is None
    assert lbody["ended_early"] is True
    assert lbody["season_status_after"] == "ended_early"
    assert "候补用尽" in (lbody["ended_reason"] or "")
    assert lbody["penalty"]["event_key"] == f"s{sid}:linzhentaotao:{s6}"
    assert lbody["penalty"]["board"] == "pokemon"
    assert len(lbody["captains"]) == 3
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "ended_early"
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND status = 'active'",
        {"sid": sid},
    ) == 3
    assert _scalar("SELECT COUNT(*) FROM captain_declines") == 2
    assert len(_audit_rows("ops.captain_decline")) == 2
    assert len(_audit_rows("season.end")) == 1

    # Repeated decline on an already-declined player stays idempotent after end.
    repeat_last = app_client.post(
        f"/api/ops/season/captains/{s6}/decline",
        json={"reason": "再来一次"},
        headers=headers,
    )
    assert repeat_last.status_code == 200
    assert repeat_last.json()["already_declined"] is True
    assert len(_audit_rows("ops.captain_decline")) == 2

    # Terminal season blocks further captain changes and period opening.
    resp = app_client.post(
        f"/api/ops/season/captains/{c2}/withdraw",
        json={"reason": "晚了"},
        headers=headers,
    )
    assert resp.status_code == 409
    assert "提前结束" in resp.json()["detail"]
    resp = app_client.post("/api/ops/periods/open", headers=headers)
    assert resp.status_code == 409
    assert "提前结束" in resp.json()["detail"]


def test_decline_uncalled_ranking_substitute_fills_existing_vacancy(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    # Three active captains (one vacancy already exists) + two ranking subs.
    scene = _captain_scene(season_status="ongoing", active_formal_count=3)
    sid = scene["season_id"]
    c1, c2, c3, _c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)

    resp = app_client.post(
        f"/api/ops/season/captains/{s5}/decline",
        json={"reason": "不递补"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["declined"] is True
    assert body["removed_active"] is False
    assert body["ended_early"] is False
    assert body["substitute"]["player_id"] == s6
    assert body["seed_order"] == [c1, c2, c3, s6]
    assert [x["player_id"] for x in body["captains"]] == [c1, c2, c3, s6]
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND status = 'active'",
        {"sid": sid},
    ) == 4
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": s5},
    ) == 0
    assert _scalar(
        "SELECT reason FROM captain_declines WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": s5},
    ) == "不递补"
    penalty = _rows(
        "SELECT * FROM points_ledger WHERE event_key = :key",
        {"key": f"s{sid}:linzhentaotao:{s5}"},
    )
    assert len(penalty) == 1
    assert penalty[0]["board"] == "pokemon"
    assert penalty[0]["delta"] == -7


def test_decline_bench_substitute_with_full_captains_records_and_withdraw_skips_them(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="ongoing")
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)

    # All four seats are filled: decline records the penalty but no backfill.
    resp = app_client.post(
        f"/api/ops/season/captains/{s5}/decline",
        json={"reason": "若被叫到也不去"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["declined"] is True
    assert body["removed_active"] is False
    assert body["substitute"] is None
    assert body["ended_early"] is False
    assert body["vacancy_open"] is False
    assert body["seeds_rescheduled"] is False
    assert [x["player_id"] for x in body["captains"]] == [c1, c2, c3, c4]
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND status = 'active'",
        {"sid": sid},
    ) == 4
    assert _scalar(
        "SELECT COUNT(*) FROM captain_declines WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": s5},
    ) == 1
    ledger = _rows(
        "SELECT * FROM points_ledger WHERE event_key = :key",
        {"key": f"s{sid}:linzhentaotao:{s5}"},
    )
    assert len(ledger) == 1
    assert ledger[0]["board"] == "pokemon"
    assert ledger[0]["delta"] == -7

    # Later withdrawal skips the declined s5 and promotes s6.
    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "退出"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    wbody = w.json()
    assert wbody["substitute"]["player_id"] == s6
    assert [x["player_id"] for x in wbody["captains"]] == [c2, c3, s6, c4]
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": s5},
    ) == 0


# ---------------------------------------------------------------------------
# Auth / same-origin / validation / privacy
# ---------------------------------------------------------------------------


def test_new_ops_endpoints_auth_same_origin_validation_privacy(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    scene = _captain_scene(season_status="ongoing")
    sid = scene["season_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]
    stranger = _add_player("陌生报名者", mmr=4800, steam="98765000077")
    endpoints = [
        ("/api/ops/periods/open", None),
        (f"/api/ops/season/captains/{c1}/withdraw", {"reason": "测试"}),
        (f"/api/ops/season/captains/{s5}/decline", {"reason": "测试"}),
    ]

    app_client.cookies.clear()
    # No ops session -> 401.
    for path, body in endpoints:
        resp = app_client.post(path, json=body)
        assert resp.status_code == 401, (path, resp.status_code, resp.text)
        assert resp.json()["code"] == "unauthorized"

    # Player session is not an ops session -> 401.
    for path, body in endpoints:
        resp = app_client.post(path, json=body, headers=_player_headers(stranger))
        assert resp.status_code == 401, (path, resp.status_code)

    # Invalid ops cookie -> 403.
    bad_ops = {"cookie": f"{session.OPS_SESSION_COOKIE}=not-a-real-token"}
    for path, body in endpoints:
        resp = app_client.post(path, json=body, headers=bad_ops)
        assert resp.status_code == 403, (path, resp.status_code)
        assert resp.json()["code"] == "forbidden"

    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)

    # Cross-origin / cross-site writes rejected with 403 before any mutation.
    for path, body in endpoints:
        resp = app_client.post(
            path,
            json=body,
            headers={
                **headers,
                "origin": "https://evil.example.invalid",
                "host": "testserver",
            },
        )
        assert resp.status_code == 403, (path, resp.status_code, resp.text)
        resp = app_client.post(
            path,
            json=body,
            headers={**headers, "sec-fetch-site": "cross-site"},
        )
        assert resp.status_code == 403, (path, resp.status_code, resp.text)
    assert _scalar("SELECT COUNT(*) FROM periods") == 0
    assert _scalar("SELECT COUNT(*) FROM points_ledger") == 0
    assert _scalar(
        "SELECT COUNT(*) FROM season_captains WHERE season_id = :sid AND status = 'withdrawn'",
        {"sid": sid},
    ) == 0

    # Validation: bad bodies / reasons / unknown players / wrong roles.
    for path in (
        f"/api/ops/season/captains/{c1}/withdraw",
        f"/api/ops/season/captains/{s5}/decline",
    ):
        for bad_body in (["x"], "x", 5):
            resp = app_client.post(path, json=bad_body, headers=headers)
            assert resp.status_code == 400, (path, bad_body, resp.text)
        for bad_reason in (123, True, {"a": 1}, "x" * 501):
            resp = app_client.post(
                path, json={"reason": bad_reason}, headers=headers
            )
            assert resp.status_code == 400, (path, bad_reason)
            assert resp.json()["code"] == "validation_error"
    for path in (
        "/api/ops/season/captains/999999/withdraw",
        "/api/ops/season/captains/999999/decline",
    ):
        resp = app_client.post(path, json={"reason": "x"}, headers=headers)
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"
    resp = app_client.post(
        f"/api/ops/season/captains/{stranger}/withdraw",
        json={"reason": "x"},
        headers=headers,
    )
    assert resp.status_code == 409
    resp = app_client.post(
        f"/api/ops/season/captains/{stranger}/decline",
        json={"reason": "x"},
        headers=headers,
    )
    assert resp.status_code == 409
    resp = app_client.post(
        f"/api/ops/season/captains/{c2}/decline",
        json={"reason": "x"},
        headers=headers,
    )
    assert resp.status_code == 409
    assert _scalar("SELECT COUNT(*) FROM points_ledger") == 0

    # Valid ops requests succeed and audit records stay desensitized.
    opened = app_client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text
    withdrawn = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "授权测试"},
        headers=headers,
    )
    assert withdrawn.status_code == 200, withdrawn.text
    declined = app_client.post(
        f"/api/ops/season/captains/{s5}/decline",
        json={"reason": "授权测试"},
        headers=headers,
    )
    assert declined.status_code == 200, declined.text
    for body in (opened.json(), withdrawn.json(), declined.json()):
        _assert_no_sensitive(body)
        assert "password_hash" not in body

    assert len(_audit_rows("ops.periods_open")) == 1
    assert len(_audit_rows("ops.captain_withdraw")) == 1
    assert len(_audit_rows("ops.captain_decline")) == 1
    for action in ("ops.periods_open", "ops.captain_withdraw", "ops.captain_decline"):
        for row in _audit_rows(action):
            assert row["actor_type"] == "ops"
            payload = _audit_payload(row)
            _assert_no_sensitive(payload)
            raw = row["payload"] or ""
            assert "授权测试" in raw or action == "ops.periods_open"

    audit_resp = app_client.get("/api/ops/audit?limit=50", headers=headers)
    assert audit_resp.status_code == 200
    _assert_no_sensitive(audit_resp.json())


# ---------------------------------------------------------------------------
# End-to-end operations flows
# ---------------------------------------------------------------------------


def _bootstrap_to_drafting(client, ops_token: str, *, periods_total: int = 2) -> dict[str, Any]:
    """Empty DB -> season init -> 20 players -> vote -> period -> drafting."""
    headers = _ops_headers(ops_token)
    init = client.post(
        "/api/ops/season/init",
        json={"name": "S1-E2E", "periods_total": periods_total},
        headers=headers,
    )
    assert init.status_code == 200, init.text
    season_id = int(init.json()["season_id"])

    # 6 willing captains + 14 pokemon = 20 registered players.
    players_ids = [
        _add_player(
            f"选手{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1 if idx < 6 else 0,
            steam=f"9876510{idx:04d}",
        )
        for idx, mmr in enumerate(
            [4000, 4200, 4400, 4600, 4100, 4500, *[5000 + i * 20 for i in range(14)]]
        )
    ]
    formal = players_ids[:4]
    subs = players_ids[4:6]
    pokemon = players_ids[6:]
    assert len(players_ids) == 20 and len(pokemon) == 14

    closed = client.post("/api/ops/season/close-registration", headers=headers)
    assert closed.status_code == 200, closed.text

    locked = client.post("/api/ops/season/lock-score", headers=headers)
    assert locked.status_code == 200, locked.text

    opened = client.post("/api/ops/season/vote/open", headers=headers)
    assert opened.status_code == 200, opened.text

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
    assert [s["rank"] for s in vc["substitutes"]] == [5, 6]

    period_open = client.post("/api/ops/periods/open", headers=headers)
    assert period_open.status_code == 200, period_open.text
    open_body = period_open.json()
    assert open_body["period_no"] == 1
    assert open_body["season_status"] == "ongoing"
    period_id = int(open_body["period_id"])

    for cid in formal:
        resp = client.post("/api/period/depart", headers=_player_headers(cid))
        assert resp.status_code == 200, resp.text
    assert client.get("/api/period").json()["period"]["status"] == "boarding"

    for bid in [*pokemon, *subs]:
        resp = client.post("/api/period/board", headers=_player_headers(bid))
        assert resp.status_code == 200, resp.text
    assert (
        client.get("/api/period").json()["period"]["boarding"]["on_board_count"] == 16
    )

    pstate = client.get("/api/period").json()["period"]
    for cid in formal:
        resp = client.post(
            "/api/period/start-draft",
            json={"period_id": pstate["id"], "draft_epoch": pstate["draft_epoch"]},
            headers=_player_headers(cid),
        )
        assert resp.status_code == 200, resp.text
    assert client.get("/api/period").json()["period"]["status"] == "drafting"

    return {
        "season_id": season_id,
        "period_id": period_id,
        "formal": formal,
        "subs": subs,
        "pokemon": pokemon,
        "players": players_ids,
    }


def test_e2e_empty_db_to_finished(app_client, db_path, fixed_clock, fixed_rng, ops_env):
    db.init_db()
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)

    # Verify extend-score-lock works in the public window before locking.
    init = app_client.post(
        "/api/ops/season/init",
        json={"name": "S1-E2E", "periods_total": 1},
        headers=headers,
    )
    assert init.status_code == 200, init.text
    season_id = int(init.json()["season_id"])
    already_closed = app_client.post(
        "/api/ops/season/close-registration", headers=headers
    )
    assert already_closed.status_code == 409  # no players yet

    # 20 players: 6 willing candidates + 14 pokemon.
    player_ids = [
        _add_player(
            f"选手{idx + 1:02d}",
            mmr=mmr,
            willing_captain=1 if idx < 6 else 0,
            steam=f"9876520{idx:04d}",
        )
        for idx, mmr in enumerate(
            [4000, 4200, 4400, 4600, 4100, 4500, *[5000 + i * 10 for i in range(14)]]
        )
    ]
    formal = player_ids[:4]
    subs = player_ids[4:6]
    pokemon = player_ids[6:]

    resp = app_client.post("/api/ops/season/close-registration", headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["status"] == "score_public"

    resp = app_client.post(
        "/api/ops/season/extend-score-lock",
        json={"minutes": 30, "reason": "E2E 延长时间"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text

    resp = app_client.post("/api/ops/season/lock-score", headers=headers)
    assert resp.status_code == 200, resp.text

    resp = app_client.post("/api/ops/season/vote/open", headers=headers)
    assert resp.status_code == 200, resp.text

    resp = app_client.put(
        "/api/vote",
        json={"candidate_ids": formal},
        headers=_player_headers(pokemon[0]),
    )
    assert resp.status_code == 200, resp.text

    resp = app_client.post("/api/ops/season/vote/close", headers=headers)
    assert resp.status_code == 200, resp.text
    vote_body = resp.json()
    assert [c["player_id"] for c in vote_body["captains"]] == formal
    assert [s["player_id"] for s in vote_body["substitutes"]] == subs
    # Seed order matches MMR asc (4000, 4200, 4400, 4600).
    assert [c["seed_no"] for c in vote_body["captains"]] == [1, 2, 3, 4]

    opened = app_client.post("/api/ops/periods/open", headers=headers)
    assert opened.status_code == 200, opened.text
    open_body = opened.json()
    period_id = int(open_body["period_id"])
    assert open_body["period_no"] == 1
    assert open_body["season_status"] == "ongoing"

    # Second open before settle -> 409.
    dup = app_client.post("/api/ops/periods/open", headers=headers)
    assert dup.status_code == 409

    # Period attendance: 4/4 depart -> 16 pokemon board -> same-version 4/4 start_draft.
    for cid in formal:
        resp = app_client.post("/api/period/depart", headers=_player_headers(cid))
        assert resp.status_code == 200, resp.text
    for bid in [*pokemon, *subs]:
        resp = app_client.post("/api/period/board", headers=_player_headers(bid))
        assert resp.status_code == 200, resp.text
    pstate = app_client.get("/api/period").json()["period"]
    assert pstate["status"] == "boarding"
    for cid in formal:
        resp = app_client.post(
            "/api/period/start-draft",
            json={"period_id": pstate["id"], "draft_epoch": pstate["draft_epoch"]},
            headers=_player_headers(cid),
        )
        assert resp.status_code == 200, resp.text

    # 16 manual picks through the real draft API.
    draft = app_client.get("/api/draft").json()
    assert draft["status"] == "running"
    assert draft["pick_order"] == SNAKE
    pick_count = 0
    while draft["status"] == "running":
        assert pick_count < 16
        captain_id = draft["current_captain_id"]
        assert captain_id in formal
        candidate = next(p for p in draft["pool"] if not p["picked"])
        pick = app_client.post(
            "/api/draft/pick",
            json={
                "pick_no": draft["pick_no"],
                "player_id": candidate["player_id"],
                "version": draft["version"],
            },
            headers=_player_headers(captain_id),
        )
        assert pick.status_code == 200, pick.text
        draft = pick.json()
        pick_count += 1
    assert pick_count == 16
    assert draft["status"] == "done"
    assert draft["pick_no"] == 17
    assert client_period_status(app_client) == "drafted"

    # Record three match results via ops API.
    bracket = app_client.get("/api/bracket").json()
    semis = sorted(
        (m for m in bracket["matches"] if m["stage"] == "semi"),
        key=lambda m: m["slot"],
    )
    assert len(semis) == 2
    r1 = app_client.post(
        f"/api/ops/matches/{semis[0]['id']}/result",
        json={
            "status": "done",
            "winner_team": semis[0]["team_a"],
            "score_a": 2,
            "score_b": 0,
            "dota_match_id": 123456789,
            "note": "半决赛 A",
        },
        headers=headers,
    )
    assert r1.status_code == 200, r1.text
    r2 = app_client.post(
        f"/api/ops/matches/{semis[1]['id']}/result",
        json={
            "status": "done",
            "winner_team": semis[1]["team_b"],
            "score_a": 1,
            "score_b": 2,
            "dota_match_id": 223456789,
            "note": "半决赛 B",
        },
        headers=headers,
    )
    assert r2.status_code == 200, r2.text
    bracket = app_client.get("/api/bracket").json()
    final = next(m for m in bracket["matches"] if m["stage"] == "final")
    assert final["team_a"] is not None and final["team_b"] is not None
    r3 = app_client.post(
        f"/api/ops/matches/{final['id']}/result",
        json={
            "status": "done",
            "winner_team": final["team_a"],
            "score_a": 2,
            "score_b": 1,
            "dota_match_id": 323456789,
            "note": "决赛",
        },
        headers=headers,
    )
    assert r3.status_code == 200, r3.text

    preview = app_client.post(f"/api/ops/periods/{period_id}/settle", headers=headers)
    assert preview.status_code == 200, preview.text
    assert preview.json()["preview"] is True
    assert preview.json()["can_settle"] is True

    settled = app_client.post(
        f"/api/ops/periods/{period_id}/settle",
        json={"confirm": True},
        headers=headers,
    )
    assert settled.status_code == 200, settled.text
    sbody = settled.json()
    assert sbody["confirmed"] is True
    assert sbody["status"] == "settled"
    assert sbody["season_finished"] is True
    assert sbody["season_status"] == "finished"
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": season_id}) == "finished"
    assert _scalar("SELECT status FROM periods WHERE id = :pid", {"pid": period_id}) == "settled"

    # Season finished -> no more periods.
    resp = app_client.post("/api/ops/periods/open", headers=headers)
    assert resp.status_code == 409
    assert "已结束" in resp.json()["detail"]
    assert _scalar("SELECT COUNT(*) FROM periods") == 1

    # Audited actions from the new endpoint and the rest of the chain.
    assert len(_audit_rows("ops.periods_open")) == 1
    for action in ("season.init", "vote.close", "ops.match_result", "ops.settle"):
        assert len(_audit_rows(action)) >= 1, action


def client_period_status(client) -> str:
    return client.get("/api/period").json()["period"]["status"]


def test_e2e_draft_in_progress_withdraw_decline_exhaustion_freezes(
    app_client, db_path, fixed_clock, fixed_rng, ops_env
):
    db.init_db()
    ops_token = _login_ops(app_client)
    headers = _ops_headers(ops_token)
    scene = _bootstrap_to_drafting(app_client, ops_token, periods_total=2)
    sid = scene["season_id"]
    pid = scene["period_id"]
    c1, c2, c3, c4 = scene["formal"]
    s5, s6 = scene["subs"]

    seats_before = _rows(
        "SELECT player_id, seed_no, source FROM period_captains "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": pid},
    )
    draft_before = _rows(
        "SELECT period_id, status, pick_order, current_pick_no, turn_started_at_ms, "
        "       turn_void_at_ms, version FROM draft_state WHERE period_id = :pid",
        {"pid": pid},
    )[0]
    assert draft_before["status"] == "running"

    # 1) Withdraw with the period already drafting -> current order unchanged.
    w = app_client.post(
        f"/api/ops/season/captains/{c1}/withdraw",
        json={"reason": "选人阶段退出"},
        headers=headers,
    )
    assert w.status_code == 200, w.text
    wbody = w.json()
    assert wbody["ended_early"] is False
    assert wbody["season_status_after"] == "ongoing"
    assert wbody["current_period_effect"] == "deferred_to_next_period"
    assert wbody["current_period"]["status"] == "drafting"
    assert wbody["substitute"]["player_id"] == s5
    assert wbody["seed_order"] == [s5, c2, c3, c4]
    assert _rows(
        "SELECT player_id, seed_no, source FROM period_captains "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": pid},
    ) == seats_before
    assert _rows(
        "SELECT period_id, status, pick_order, current_pick_no, turn_started_at_ms, "
        "       turn_void_at_ms, version FROM draft_state WHERE period_id = :pid",
        {"pid": pid},
    ) == [draft_before]
    assert _scalar("SELECT status FROM periods WHERE id = :pid", {"pid": pid}) == "drafting"

    # 2) s5 declines the promoted seat -> s6 promoted.
    d5 = app_client.post(
        f"/api/ops/season/captains/{s5}/decline",
        json={"reason": "我没空"},
        headers=headers,
    )
    assert d5.status_code == 200, d5.text
    d5body = d5.json()
    assert d5body["removed_active"] is True
    assert d5body["substitute"]["player_id"] == s6
    assert d5body["seed_order"] == [c2, c3, s6, c4]
    assert d5body["ended_early"] is False
    assert _rows(
        "SELECT player_id, seed_no, source FROM period_captains "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": pid},
    ) == seats_before
    assert _rows(
        "SELECT version FROM draft_state WHERE period_id = :pid", {"pid": pid}
    )[0]["version"] == draft_before["version"]

    # 3) s6 declines too -> bench exhausted -> ended_early; period/draft frozen.
    d6 = app_client.post(
        f"/api/ops/season/captains/{s6}/decline",
        json={"reason": "我也没空"},
        headers=headers,
    )
    assert d6.status_code == 200, d6.text
    d6body = d6.json()
    assert d6body["removed_active"] is True
    assert d6body["substitute"] is None
    assert d6body["ended_early"] is True
    assert d6body["season_status_after"] == "ended_early"
    assert d6body["current_period_effect"] == "frozen"
    assert "候补用尽" in (d6body["ended_reason"] or "")
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "ended_early"
    assert _scalar("SELECT status FROM periods WHERE id = :pid", {"pid": pid}) == "drafting"
    assert _rows(
        "SELECT period_id, status, pick_order, current_pick_no, turn_started_at_ms, "
        "       turn_void_at_ms, version FROM draft_state WHERE period_id = :pid",
        {"pid": pid},
    ) == [draft_before]
    assert _rows(
        "SELECT player_id, seed_no, source FROM period_captains "
        " WHERE period_id = :pid ORDER BY seed_no",
        {"pid": pid},
    ) == seats_before

    # Draft GET is frozen and picks are rejected without mutating the state.
    frozen = app_client.get("/api/draft").json()
    assert frozen["status"] == "running"
    assert frozen["version"] == draft_before["version"]
    assert frozen["can_pick"] is False
    captain_id = frozen["current_captain_id"]
    candidate = next(p for p in frozen["pool"] if not p["picked"])
    pick_resp = app_client.post(
        "/api/draft/pick",
        json={
            "pick_no": frozen["pick_no"],
            "player_id": candidate["player_id"],
            "version": frozen["version"],
        },
        headers=_player_headers(captain_id),
    )
    assert pick_resp.status_code == 409, pick_resp.text
    assert pick_resp.json()["code"] == "state_conflict"
    assert _scalar(
        "SELECT COUNT(*) FROM draft_picks WHERE period_id = :pid", {"pid": pid}
    ) == 0
    assert _rows(
        "SELECT version FROM draft_state WHERE period_id = :pid", {"pid": pid}
    )[0]["version"] == draft_before["version"]

    # Terminal season blocks opening, settling, and period writes.
    resp = app_client.post("/api/ops/periods/open", headers=headers)
    assert resp.status_code == 409
    assert "提前结束" in resp.json()["detail"]
    resp = app_client.post(
        f"/api/ops/periods/{pid}/settle", json={"confirm": True}, headers=headers
    )
    assert resp.status_code == 409
    assert "提前结束" in resp.json()["detail"]
    resp = app_client.post("/api/period/depart", headers=_player_headers(c2))
    assert resp.status_code == 409

    # Audits: withdraw + 2 declines + season.end, all desensitized.
    assert len(_audit_rows("ops.captain_withdraw")) == 1
    assert len(_audit_rows("ops.captain_decline")) == 2
    assert len(_audit_rows("season.end")) == 1
    for action in ("ops.captain_withdraw", "ops.captain_decline"):
        for row in _audit_rows(action):
            _assert_no_sensitive(_audit_payload(row))


def test_ops_state_exposes_roster_captains_and_flags(app_client, db_path, ops_env):
    """Ops state carries registrant private fields + captain/decline flags."""
    sid = _create_season(status="captains_set", name="S1-STATE")
    p1 = _add_player("运营选手01", mmr=5100, willing_captain=1, steam="98765009901")
    p2 = _add_player("运营选手02", mmr=5200, willing_captain=1, steam="98765009902")
    p3 = _add_player("运营选手03", mmr=5300, willing_captain=0, steam="98765009903")
    _add_player("已删选手", status="withdrawn", password_hash=None)
    _insert_ranking(sid, [p1], [p2])
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO season_exclusions (season_id, player_id, reason, created_at) "
                "VALUES (:sid, :pid, '退选', :at)"
            ),
            {"sid": sid, "pid": p1, "at": _iso()},
        )
        conn.execute(
            text(
                "INSERT INTO captain_declines (season_id, player_id, reason, created_at) "
                "VALUES (:sid, :pid, '不接任', :at)"
            ),
            {"sid": sid, "pid": p2, "at": _iso()},
        )
        conn.execute(
            text("UPDATE players SET needs_review = 1 WHERE id = :pid"), {"pid": p3}
        )

    token = _login_ops(app_client)
    resp = app_client.get("/api/ops/state", headers=_ops_headers(token))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    by_id = {p["player_id"]: p for p in body["players"]}
    assert set(by_id) == {p1, p2, p3}  # withdrawn/anonymized excluded
    assert by_id[p1]["steam_friend_code"] == "98765009901"
    assert by_id[p1]["excluded"] is True and by_id[p1]["candidate"] is False
    assert by_id[p2]["declined"] is True and by_id[p2]["candidate"] is True
    assert by_id[p3]["needs_review"] is True and by_id[p3]["willing_captain"] is False
    assert body["captains"] == [
        {
            "player_id": p1,
            "nickname": "运营选手01",
            "seed_no": 1,
            "elected_via": "main",
            "status": "active",
            "elected_at": body["captains"][0]["elected_at"],
            "withdrawn_at": None,
        }
    ]
    assert body["captain_declines"][0]["player_id"] == p2
    assert body["captain_declines"][0]["reason"] == "不接任"
    # Never leak password hashes or raw IP hashes.
    assert "scrypt$" not in json.dumps(body, ensure_ascii=False)
    assert "signup_ip_hash" not in json.dumps(body)
