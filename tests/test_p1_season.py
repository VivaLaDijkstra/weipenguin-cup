"""P1-D + season-state tests: close/reopen registration, 24h lazy lock,
score correction, candidate exclusion, vote open/close with boundary
tie-break, seed ordering, PUT vote overwrite/events, scoreboard privacy and
GET vote phases.

All data is synthetic; every test uses the per-test isolated SQLite DB from
``tests/conftest.py``.
"""
from __future__ import annotations

import json
import random
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import text

from app import clock, db, session
from app.services import scoring
from app.services import season as season_service
from app.services.season import CAPTAIN_SLOTS, SCORE_PUBLIC_WINDOW_MS

FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z (matches conftest)
FIXED_RNG_SEED = 20260101
DAY_MS = 24 * 60 * 60 * 1000


# ---------------------------------------------------------------------------
# DB helpers
# ---------------------------------------------------------------------------


def _iso(ms: int) -> str:
    return season_service._iso_from_ms(ms)


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(text(sql), params or {}).mappings().all()]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _create_season(
    *,
    status: str = "signup",
    name: str = "S1",
    registration_closed_at: str | None = None,
    score_lock_at: str | None = None,
    ended_at: str | None = None,
    ended_reason: str | None = None,
    league_url: str | None = None,
    periods_total: int = 4,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons "
                    "  (name, status, periods_total, registration_closed_at, "
                    "   score_lock_at, ended_at, ended_reason, league_url) "
                    "VALUES (:name, :status, :periods_total, :closed_at, :lock_at, "
                    "        :ended_at, :ended_reason, :league_url) RETURNING id"
                ),
                {
                    "name": name,
                    "status": status,
                    "periods_total": periods_total,
                    "closed_at": registration_closed_at,
                    "lock_at": score_lock_at,
                    "ended_at": ended_at,
                    "ended_reason": ended_reason,
                    "league_url": league_url,
                },
            ).scalar_one()
        )


def _add_player(
    nickname: str,
    *,
    mmr: int = 5000,
    willing_captain: int = 0,
    status: str = "registered",
    positions: str = "1,3",
    intro: str = "",
    steam: str | None = None,
    wechat: str | None = None,
    anonymized_at: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO players "
                    "  (nickname, password_hash, mmr, steam_friend_code, wechat_nick, "
                    "   positions, intro, willing_captain, status, anonymized_at) "
                    "VALUES (:nickname, 'scrypt$aa$bb', :mmr, :steam, :wechat, "
                    "        :positions, :intro, :willing, :status, :anonymized_at) "
                    "RETURNING id"
                ),
                {
                    "nickname": nickname,
                    "mmr": mmr,
                    "steam": steam if steam is not None else f"9876{nickname[-4:].rjust(4, '0')}"
                    if nickname[-4:].isdigit()
                    else "98765000001",
                    "wechat": wechat,
                    "positions": positions,
                    "intro": intro,
                    "willing": willing_captain,
                    "status": status,
                    "anonymized_at": anonymized_at,
                },
            ).scalar_one()
        )


def _add_players(
    count: int,
    *,
    willing_first: int = 0,
    prefix: str = "选手",
    mmr_start: int = 4000,
    mmr_step: int = 100,
) -> list[int]:
    ids: list[int] = []
    for idx in range(count):
        ids.append(
            _add_player(
                f"{prefix}{idx + 1:02d}",
                mmr=mmr_start + idx * mmr_step,
                willing_captain=1 if idx < willing_first else 0,
                steam=f"98765{idx:05d}",
                intro=f"介绍{idx + 1}",
            )
        )
    return ids


def _steam(player_id: int) -> str:
    return _scalar(
        "SELECT steam_friend_code FROM players WHERE id = :id", {"id": player_id}
    )


def _add_player_relation(from_id: int, to_id: int | None, to_steam_id: str, kind: str) -> None:
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO player_relations "
                "  (from_player, to_player, to_steam_id, kind) "
                "VALUES (:f, :t, :steam, :kind)"
            ),
            {"f": from_id, "t": to_id, "steam": to_steam_id, "kind": kind},
        )


def _add_season_relation(
    season_id: int,
    player_a: int,
    player_b: int,
    kind: str,
    *,
    origin: str | None = None,
    a_fill: str | None = None,
    b_fill: str | None = None,
) -> None:
    if player_a > player_b:
        player_a, player_b = player_b, player_a
        a_fill, b_fill = b_fill, a_fill
    if kind == "bond":
        origin = origin or "mutual_ally"
        a_fill = a_fill or "ally"
        b_fill = b_fill or "ally"
    else:
        origin = origin or "mutual_rival"
        a_fill = a_fill or "rival"
        b_fill = b_fill or "rival"
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO season_relations "
                "  (season_id, player_a, player_b, kind, origin, a_fill, b_fill, resolved_at) "
                "VALUES (:sid, :a, :b, :kind, :origin, :a_fill, :b_fill, :resolved_at)"
            ),
            {
                "sid": season_id,
                "a": player_a,
                "b": player_b,
                "kind": kind,
                "origin": origin,
                "a_fill": a_fill,
                "b_fill": b_fill,
                "resolved_at": _iso(FIXED_NOW_MS),
            },
        )


def _issues_token(player_id: int, *, expires_at: int | None = None, now_ms: int = FIXED_NOW_MS) -> str:
    with db.write_connect() as conn:
        token = session.issue_player_session(conn, player_id, now_ms=now_ms)
        if expires_at is not None:
            conn.execute(
                text(
                    "UPDATE player_sessions SET expires_at = :exp WHERE token_hash = :h"
                ),
                {"exp": expires_at, "h": session.digest(token)},
            )
    return token


def _login(client, player_id: int, **kwargs: Any) -> str:
    token = _issues_token(player_id, **kwargs)
    client.cookies.set(session.PLAYER_SESSION_COOKIE, token, path="/")
    return token


def _cast_votes(season_id: int, pairs: list[tuple[int, int]]) -> None:
    """Insert raw captain_votes rows: ``[(voter_id, candidate_id), ...]``."""
    with db.write_connect() as conn:
        for voter_id, candidate_id in pairs:
            conn.execute(
                text(
                    "INSERT INTO captain_votes "
                    "  (season_id, round_no, voter_id, candidate_id, created_at) "
                    "VALUES (:sid, 1, :voter, :cid, :created_at)"
                ),
                {
                    "sid": season_id,
                    "voter": voter_id,
                    "cid": candidate_id,
                    "created_at": _iso(FIXED_NOW_MS),
                },
            )


def _audit_rows(action: str) -> list[dict[str, Any]]:
    return _rows(
        "SELECT * FROM audit_logs WHERE action = :action ORDER BY id", {"action": action}
    )


def _call_expect_http_error(status_code: int, fn, *args: Any, **kwargs: Any) -> dict[str, Any]:
    with pytest.raises(HTTPException) as excinfo:
        with db.write_connect() as conn:
            fn(conn, *args, **kwargs)
    exc = excinfo.value
    assert exc.status_code == status_code, exc.detail
    return exc.detail if isinstance(exc.detail, dict) else {"detail": exc.detail}


def _open_round(sid: int, candidate_ids: list[int] | None = None) -> int:
    """Insert an open round directly (for tests not exercising open_vote)."""
    with db.write_connect() as conn:
        round_id = int(
            conn.execute(
                text(
                    "INSERT INTO captain_vote_rounds "
                    "  (season_id, round_no, status, candidate_ids, slots, opened_at) "
                    "VALUES (:sid, 1, 'open', :cands, 4, :opened_at) RETURNING id"
                ),
                {
                    "sid": sid,
                    "cands": json.dumps(candidate_ids) if candidate_ids is not None else None,
                    "opened_at": _iso(FIXED_NOW_MS),
                },
            ).scalar_one()
        )
    return round_id


# ---------------------------------------------------------------------------
# close_registration
# ---------------------------------------------------------------------------


def test_close_registration_thresholds_and_success(db_path):
    db.init_db()
    fixed_now = FIXED_NOW_MS
    clock.set_now_ms_for_tests(fixed_now)
    sid = _create_season(status="signup")

    # 19 registered players with 4 willing candidates -> short 1 player.
    ids = _add_players(19, willing_first=4)
    detail = _call_expect_http_error(409, season_service.close_registration)
    assert detail["code"] == "eligibility"
    assert detail["need_players"] == 1
    assert detail["need_candidates"] == 0
    season = _rows("SELECT * FROM seasons WHERE id = :sid", {"sid": sid})[0]
    assert season["status"] == "signup"
    assert season["registration_closed_at"] is None
    assert season["score_lock_at"] is None

    # Add the 20th player -> thresholds met, close succeeds.
    _add_player("选手20", mmr=5900, willing_captain=0)
    assert len(ids) == 19
    with db.write_connect() as conn:
        result = season_service.close_registration(conn)
    assert result["ok"] is True
    assert result["status"] == "score_public"
    assert result["registered_count"] == 20
    assert result["candidate_count"] == 4
    season = _rows("SELECT * FROM seasons WHERE id = :sid", {"sid": sid})[0]
    assert season["status"] == "score_public"
    assert season["registration_closed_at"] == _iso(fixed_now)
    assert season["score_lock_at"] == _iso(fixed_now + SCORE_PUBLIC_WINDOW_MS)

    # Closing again -> state conflict.
    detail = _call_expect_http_error(409, season_service.close_registration)
    assert detail["code"] == "state_conflict"

    audits = _audit_rows("season.close_registration")
    assert len(audits) == 1
    assert json.loads(audits[0]["payload"])["registered_count"] == 20


def test_close_registration_requires_four_willing_candidates(db_path):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    _create_season(status="signup")
    _add_players(20, willing_first=3)

    detail = _call_expect_http_error(409, season_service.close_registration)
    assert detail["code"] == "eligibility"
    assert detail["need_players"] == 0
    assert detail["need_candidates"] == 1
    assert _scalar("SELECT status FROM seasons ORDER BY id DESC LIMIT 1") == "signup"


def test_close_registration_resolves_relations_and_keeps_raw(db_path):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid = _create_season(status="signup")
    ids = _add_players(20, willing_first=5)
    p = ids  # p[0] == player 1 ...
    _add_player_relation(p[0], p[1], _steam(p[1]), "rival")
    _add_player_relation(p[1], p[0], _steam(p[0]), "rival")
    _add_player_relation(p[2], p[3], _steam(p[3]), "ally")
    _add_player_relation(p[3], p[2], _steam(p[2]), "ally")
    _add_player_relation(p[0], p[4], _steam(p[4]), "ally")  # mixed: A ally, B rival
    _add_player_relation(p[4], p[0], _steam(p[0]), "rival")
    _add_player_relation(p[1], p[5], _steam(p[5]), "ally")  # one-way only
    _add_player_relation(p[3], None, "99999999999", "rival")  # unresolved target
    raw_before = _rows("SELECT * FROM player_relations ORDER BY id")
    assert len(raw_before) == 8

    with db.write_connect() as conn:
        result = season_service.close_registration(conn)
    assert result["relation_count"] == 3
    assert result["bond_count"] == 1
    assert result["grudge_count"] == 2

    rels = {
        (r["player_a"], r["player_b"]): r
        for r in _rows("SELECT * FROM season_relations WHERE season_id = :sid", {"sid": sid})
    }
    assert set(rels) == {(p[0], p[1]), (p[2], p[3]), (p[0], p[4])}

    g1 = rels[(p[0], p[1])]
    assert g1["kind"] == "grudge"
    assert g1["origin"] == "mutual_rival"
    assert g1["a_fill"] == "rival" and g1["b_fill"] == "rival"
    assert g1["resolved_at"] == result["registration_closed_at"]

    b1 = rels[(p[2], p[3])]
    assert b1["kind"] == "bond"
    assert b1["origin"] == "mutual_ally"
    assert b1["a_fill"] == "ally" and b1["b_fill"] == "ally"

    mixed = rels[(p[0], p[4])]
    assert mixed["kind"] == "grudge"
    assert mixed["origin"] == "mixed"
    assert mixed["a_fill"] == "ally" and mixed["b_fill"] == "rival"

    # Raw player_relations are preserved untouched (pending pointers stay NULL).
    raw_after = _rows("SELECT * FROM player_relations ORDER BY id")
    assert raw_after == raw_before
    unresolved = [
        r for r in raw_after if r["to_player"] is None and r["to_steam_id"] == "99999999999"
    ]
    assert len(unresolved) == 1


def test_close_registration_matches_pending_relation_by_steam_code_after_nickname_change(
    db_path,
):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid = _create_season(status="signup")
    ids = _add_players(20, willing_first=5)
    codes = {pid: _steam(pid) for pid in ids}
    # The target changes nickname before close; the raw relation is still
    # pending (to_player NULL) and stores only the target's Steam code.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE players SET nickname = '改名后的选手02' WHERE id = :id"),
            {"id": ids[1]},
        )
    _add_player_relation(ids[0], None, codes[ids[1]], "ally")
    _add_player_relation(ids[1], None, codes[ids[0]], "ally")

    with db.write_connect() as conn:
        result = season_service.close_registration(conn)
    assert result["relation_count"] == 1
    assert result["bond_count"] == 1
    rows = _rows(
        "SELECT player_a, player_b, kind, origin FROM season_relations "
        "WHERE season_id = :sid",
        {"sid": sid},
    )
    assert rows == [
        {
            "player_a": ids[0],
            "player_b": ids[1],
            "kind": "bond",
            "origin": "mutual_ally",
        }
    ]


# ---------------------------------------------------------------------------
# 24h lazy lock / score_correct / lock_score
# ---------------------------------------------------------------------------


def test_lazy_lock_writes_state_and_blocks_correction(app_client, db_path, fixed_clock):
    db.init_db()
    now_ms = fixed_clock.now_ms
    sid = _create_season(
        status="score_public",
        registration_closed_at=_iso(now_ms - 1000),
        score_lock_at=_iso(now_ms + 60_000),
        league_url="https://example.invalid/league",
    )
    ids = _add_players(20, willing_first=5)
    target = ids[0]

    resp = app_client.get("/api/season")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "score_public"
    assert body["score_public"] is True
    assert body["score_locked"] is False
    assert body["score_lock_remaining_ms"] == 60_000
    assert body["league_url"] == "https://example.invalid/league"
    assert body["registration_closed_at"] == _iso(now_ms - 1000)
    assert body["score_lock_at"] == _iso(now_ms + 60_000)
    assert body["timeline"]["score_lock_at"] == body["score_lock_at"]
    assert body["season"]["id"] == sid
    assert body["my"] is None

    # score_correct works before the deadline.
    with db.write_connect() as conn:
        corrected = season_service.score_correct(
            conn, target, 4700, reason="截图核对", evidence={"source": "test"}
        )
    assert corrected["ok"] is True
    assert corrected["old_mmr"] == 4000
    assert corrected["new_mmr"] == 4700
    assert corrected["sp"] == scoring.sp(4700) == 47
    assert _scalar("SELECT mmr FROM players WHERE id = :id", {"id": target}) == 4700
    audit = _audit_rows("season.score_correct")
    assert len(audit) == 1
    payload = json.loads(audit[0]["payload"])
    assert payload["old_mmr"] == 4000 and payload["new_mmr"] == 4700
    assert payload["old_sp"] == 40 and payload["new_sp"] == 47
    assert payload["reason"] == "截图核对"

    # One millisecond before the deadline -> still public.
    fixed_clock.advance(59_999)
    body = app_client.get("/api/season").json()
    assert body["status"] == "score_public"
    assert body["score_lock_remaining_ms"] == 1
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "score_public"

    # Exactly at the deadline -> GET persists score_locked.
    fixed_clock.advance(1)
    body = app_client.get("/api/season").json()
    assert body["status"] == "score_locked"
    assert body["score_locked"] is True
    assert body["score_public"] is False
    assert body["score_lock_remaining_ms"] == 0
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "score_locked"

    lock_audits = _audit_rows("season.lock_score")
    assert len(lock_audits) == 1
    lock_payload = json.loads(lock_audits[0]["payload"])
    assert lock_payload["trigger"] == "auto"
    assert lock_audits[0]["actor_type"] == "system"

    # Corrections rejected after the lazy lock.
    detail = _call_expect_http_error(409, season_service.score_correct, target, 5000)
    assert detail["code"] == "state_conflict"

    # Subsequent GETs are stable and do not write another audit row.
    assert app_client.get("/api/season").json()["status"] == "score_locked"
    assert app_client.get("/api/scoreboard").json()["score_locked"] is True
    assert len(_audit_rows("season.lock_score")) == 1


def test_manual_lock_score_and_score_correct_validation(db_path):
    db.init_db()
    now_ms = FIXED_NOW_MS
    clock.set_now_ms_for_tests(now_ms)
    sid = _create_season(
        status="score_public",
        registration_closed_at=_iso(now_ms - 1000),
        score_lock_at=_iso(now_ms + 3_600_000),
    )
    ids = _add_players(20, willing_first=5)
    target = ids[0]

    # Validation errors in score_correct.
    detail = _call_expect_http_error(400, season_service.score_correct, target, 0)
    assert detail["code"] == "validation_error"
    detail = _call_expect_http_error(400, season_service.score_correct, target, 20001)
    assert detail["code"] == "validation_error"
    detail = _call_expect_http_error(404, season_service.score_correct, 99999, 5000)
    assert detail["code"] == "not_found"

    with db.write_connect() as conn:
        locked = season_service.lock_score(conn)
    assert locked["ok"] is True
    assert locked["status"] == "score_locked"
    assert locked["trigger"] == "manual"
    assert locked["already_locked"] is False
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "score_locked"
    audits = _audit_rows("season.lock_score")
    assert len(audits) == 1
    assert json.loads(audits[0]["payload"])["trigger"] == "manual"

    # Repeat manual lock -> 409; correction -> 409.
    detail = _call_expect_http_error(409, season_service.lock_score)
    assert detail["code"] == "state_conflict"
    detail = _call_expect_http_error(409, season_service.score_correct, target, 4800)
    assert detail["code"] == "state_conflict"

    # lock_score on a due score_public season performs the auto lock instead.
    sid2 = _create_season(
        name="S2",
        status="score_public",
        registration_closed_at=_iso(now_ms - DAY_MS),
        score_lock_at=_iso(now_ms - 1),
    )
    assert sid2 != sid
    with db.write_connect() as conn:
        auto = season_service.lock_score(conn)
    assert auto["already_locked"] is True
    assert auto["trigger"] == "auto"
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid2}) == "score_locked"


def test_end_season_is_idempotent(db_path):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid = _create_season(status="signup")

    with db.write_connect() as conn:
        ended = season_service.end_season(conn, "报名不足，取消")
    assert ended["ok"] is True
    assert ended["status"] == "ended_early"
    assert ended["previous_status"] == "signup"
    assert ended["ended_at"] == _iso(FIXED_NOW_MS)
    assert ended["ended_reason"] == "报名不足，取消"
    assert ended["already_ended"] is False

    # Ending during signup never publishes the scoreboard / MMR list.
    with db.connect() as conn:
        board = season_service.get_scoreboard(conn)
    assert board["published"] is False
    assert board["players"] == []

    with db.write_connect() as conn:
        again = season_service.end_season(conn, "再次点击")
    assert again["already_ended"] is True
    assert again["ended_at"] == ended["ended_at"]
    assert again["ended_reason"] == "报名不足，取消"
    assert len(_audit_rows("season.end")) == 1

    with db.write_connect() as conn:
        conn.execute(text("UPDATE seasons SET status = 'finished' WHERE id = :sid"), {"sid": sid})
    detail = _call_expect_http_error(409, season_service.end_season, "x")
    assert detail["code"] == "state_conflict"


def test_get_vote_hides_candidates_when_ended_before_publication(
    app_client, db_path, fixed_clock
):
    db.init_db()
    sid = _create_season(status="signup")
    ids = _add_players(20, willing_first=5)
    with db.write_connect() as conn:
        season_service.end_season(conn, "报名不足，取消")

    resp = app_client.get("/api/vote")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ended_early"
    assert body["candidates"] == []
    assert body["candidate_count"] == 0
    assert body["ranking"] == []
    assert body["tied"] is False
    assert "选手01" not in resp.text
    assert str(ids[0]) not in [str(c.get("player_id")) for c in body["candidates"]]


def test_get_vote_keeps_candidates_when_ended_after_publication(
    app_client, db_path, fixed_clock
):
    db.init_db()
    sid = _create_season(status="signup")
    ids = _add_players(20, willing_first=5)
    with db.write_connect() as conn:
        season_service.close_registration(conn)
    with db.write_connect() as conn:
        season_service.end_season(conn, "提前结束")

    body = app_client.get("/api/vote").json()
    assert body["status"] == "ended_early"
    assert body["candidate_count"] == 5
    assert {c["player_id"] for c in body["candidates"]} == set(ids[:5])


# ---------------------------------------------------------------------------
# reopen_registration
# ---------------------------------------------------------------------------


def test_reopen_registration_round_trip(db_path):
    db.init_db()
    now_ms = FIXED_NOW_MS
    clock.set_now_ms_for_tests(now_ms)
    sid = _create_season(
        status="score_locked",
        registration_closed_at=_iso(now_ms - 1000),
        score_lock_at=_iso(now_ms + DAY_MS),
    )
    ids = _add_players(20, willing_first=5)
    codes = {
        r["id"]: r["steam_friend_code"]
        for r in _rows("SELECT id, steam_friend_code FROM players")
    }
    _add_player_relation(ids[0], ids[1], codes[ids[1]], "rival")
    _add_player_relation(ids[1], ids[0], codes[ids[0]], "rival")
    _add_season_relation(sid, ids[0], ids[1], "grudge")

    with db.write_connect() as conn:
        reopened = season_service.reopen_registration(conn)
    assert reopened["ok"] is True
    assert reopened["status"] == "signup"
    assert reopened["previous_status"] == "score_locked"
    assert reopened["registration_closed_at"] is None
    assert reopened["score_lock_at"] is None
    season = _rows("SELECT * FROM seasons WHERE id = :sid", {"sid": sid})[0]
    assert season["status"] == "signup"
    assert season["registration_closed_at"] is None and season["score_lock_at"] is None
    assert _scalar("SELECT COUNT(*) FROM players") == 20
    assert _scalar("SELECT COUNT(*) FROM season_relations WHERE season_id = :sid", {"sid": sid}) == 0
    assert len(_audit_rows("season.reopen_registration")) == 1

    # Reopen again from signup -> conflict.
    detail = _call_expect_http_error(409, season_service.reopen_registration)
    assert detail["code"] == "state_conflict"

    # Closing again re-resolves relations from the preserved raw rows.
    with db.write_connect() as conn:
        closed = season_service.close_registration(conn)
    assert closed["status"] == "score_public"
    assert closed["relation_count"] == 1
    assert _scalar("SELECT COUNT(*) FROM season_relations WHERE season_id = :sid", {"sid": sid}) == 1

    # A vote round blocks reopening even if the season row says score_public.
    round_id = _open_round(sid)
    detail = _call_expect_http_error(409, season_service.reopen_registration)
    assert detail["code"] == "state_conflict"
    with db.write_connect() as conn:
        conn.execute(text("DELETE FROM captain_vote_rounds WHERE id = :id"), {"id": round_id})
    with db.write_connect() as conn:
        again = season_service.reopen_registration(conn)
    assert again["status"] == "signup"
    assert again["previous_status"] == "score_public"


# ---------------------------------------------------------------------------
# exclude_candidate
# ---------------------------------------------------------------------------


def test_exclude_candidate_rules(db_path):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid = _create_season(status="score_locked", registration_closed_at=_iso(FIXED_NOW_MS - 1000))
    ids = _add_players(20, willing_first=5)

    # Non-candidate -> 409.
    detail = _call_expect_http_error(409, season_service.exclude_candidate, ids[6], "x")
    assert detail["code"] == "state_conflict"
    # Unknown player -> 404.
    detail = _call_expect_http_error(404, season_service.exclude_candidate, 99999, "x")
    assert detail["code"] == "not_found"

    with db.write_connect() as conn:
        res = season_service.exclude_candidate(conn, ids[4], reason="退选")
    assert res["ok"] is True
    assert res["excluded"] is True
    assert res["already_excluded"] is False
    assert res["candidate_count"] == 4
    assert _scalar(
        "SELECT COUNT(*) FROM season_exclusions WHERE season_id = :sid AND player_id = :pid",
        {"sid": sid, "pid": ids[4]},
    ) == 1
    audit = _audit_rows("season.exclude_candidate")
    assert len(audit) == 1
    assert json.loads(audit[0]["payload"])["reason"] == "退选"

    # Idempotent repeat.
    with db.write_connect() as conn:
        repeat = season_service.exclude_candidate(conn, ids[4], reason="退选")
    assert repeat["already_excluded"] is True
    assert repeat["candidate_count"] == 4
    assert len(_audit_rows("season.exclude_candidate")) == 1

    # Excluding down to 3 candidates -> 409 with the shortfall.
    detail = _call_expect_http_error(409, season_service.exclude_candidate, ids[3], "再退一个")
    assert detail["code"] == "eligibility"
    assert detail["need_candidates"] == 1
    assert _scalar(
        "SELECT COUNT(*) FROM season_exclusions WHERE season_id = :sid", {"sid": sid}
    ) == 1

    # After voting opens, exclusion is rejected.
    _open_round(sid, ids[:4])
    with db.write_connect() as conn:
        conn.execute(text("UPDATE seasons SET status = 'captain_vote' WHERE id = :sid"), {"sid": sid})
    detail = _call_expect_http_error(409, season_service.exclude_candidate, ids[0], "太晚")
    assert detail["code"] == "state_conflict"


# ---------------------------------------------------------------------------
# open_vote / close_vote
# ---------------------------------------------------------------------------


def test_open_vote_preconditions_and_four_candidate_close(db_path):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid = _create_season(status="signup")
    ids = _add_players(19, willing_first=4)

    # Wrong stage -> 409 state_conflict.
    detail = _call_expect_http_error(409, season_service.open_vote)
    assert detail["code"] == "state_conflict"

    with db.write_connect() as conn:
        conn.execute(text("UPDATE seasons SET status = 'score_locked' WHERE id = :sid"), {"sid": sid})
    # 19 registered -> threshold shortfall.
    detail = _call_expect_http_error(409, season_service.open_vote)
    assert detail["code"] == "eligibility"
    assert detail["need_players"] == 1
    assert detail["need_candidates"] == 0

    _add_player("选手20", mmr=5900, willing_captain=0)
    # Distinct MMRs for deterministic seed order: ids[0]=4000 -> seed 1 ...
    with db.write_connect() as conn:
        opened = season_service.open_vote(conn)
    assert opened["ok"] is True
    assert opened["status"] == "captain_vote"
    assert opened["round_no"] == 1
    assert opened["already_open"] is False
    assert opened["candidate_ids"] == ids[:4]
    assert opened["candidate_count"] == 4
    assert opened["registered_count"] == 20
    assert opened["opened_at"] == _iso(FIXED_NOW_MS)
    season = _rows("SELECT * FROM seasons WHERE id = :sid", {"sid": sid})[0]
    assert season["status"] == "captain_vote"
    round_row = _rows("SELECT * FROM captain_vote_rounds WHERE season_id = :sid", {"sid": sid})[0]
    assert round_row["status"] == "open"
    assert round_row["round_no"] == 1
    assert round_row["slots"] == CAPTAIN_SLOTS
    assert json.loads(round_row["candidate_ids"]) == ids[:4]
    assert len(_audit_rows("vote.open")) == 1

    # Repeat open -> idempotent current state.
    with db.write_connect() as conn:
        again = season_service.open_vote(conn)
    assert again["already_open"] is True
    assert again["candidate_ids"] == ids[:4]
    assert len(_audit_rows("vote.open")) == 1

    # Close with exactly 4 candidates and no votes: all elected via main.
    with db.write_connect() as conn:
        closed = season_service.close_vote(conn)
    assert closed["ok"] is True
    assert closed["already_closed"] is False
    assert closed["boundary"] is None
    assert closed["total_votes"] == 0
    assert [r["player_id"] for r in closed["ranking"]] == ids[:4]
    assert all(r["elected"] is True for r in closed["ranking"])
    assert all(r["elected_via"] == "main" for r in closed["ranking"])
    assert [r["seed_no"] for r in closed["ranking"]] == [1, 2, 3, 4]
    assert closed["substitutes"] == []
    assert closed["captains"] == [
        {
            "player_id": ids[i],
            "nickname": f"选手{i + 1:02d}",
            "seed_no": i + 1,
            "elected_via": "main",
            "mmr": 4000 + i * 100,
        }
        for i in range(4)
    ]
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "captains_set"
    caps = _rows("SELECT * FROM season_captains WHERE season_id = :sid ORDER BY seed_no", {"sid": sid})
    assert len(caps) == 4
    assert [(c["player_id"], c["seed_no"], c["elected_via"], c["status"]) for c in caps] == [
        (ids[i], i + 1, "main", "active") for i in range(4)
    ]
    assert all(c["elected_at"] == _iso(FIXED_NOW_MS) for c in caps)
    round_row = _rows("SELECT * FROM captain_vote_rounds WHERE season_id = :sid", {"sid": sid})[0]
    assert round_row["status"] == "closed"
    assert round_row["closed_at"] == _iso(FIXED_NOW_MS)
    stored = json.loads(round_row["result"])
    assert stored["ranking"] == closed["ranking"]
    assert stored["captains"] == closed["captains"]
    assert len(_audit_rows("vote.close")) == 1

    # Repeated close returns the stored result, no duplicate captains.
    with db.write_connect() as conn:
        repeat = season_service.close_vote(conn)
    assert repeat["already_closed"] is True
    assert repeat["ok"] is True
    assert repeat["ranking"] == closed["ranking"]
    assert _scalar("SELECT COUNT(*) FROM season_captains WHERE season_id = :sid", {"sid": sid}) == 4
    assert len(_audit_rows("vote.close")) == 1


def test_close_vote_rejects_fewer_than_four_live_candidates(db_path):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid = _create_season(status="score_locked")
    ids = _add_players(20, willing_first=4)
    with db.write_connect() as conn:
        season_service.open_vote(conn)
    # Candidate withdraws after the vote opened.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE players SET status = 'withdrawn' WHERE id = :id"), {"id": ids[3]}
        )
    detail = _call_expect_http_error(409, season_service.close_vote)
    assert detail["code"] == "eligibility"
    assert detail["need_candidates"] == 1
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "captain_vote"
    round_row = _rows("SELECT status FROM captain_vote_rounds WHERE season_id = :sid", {"sid": sid})[0]
    assert round_row["status"] == "open"


def test_close_vote_happy_path_full_ranking_and_substitutes(db_path):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid = _create_season(status="score_locked")
    ids = _add_players(20, willing_first=6)
    c1, c2, c3, c4, c5, c6 = ids[:6]

    with db.write_connect() as conn:
        season_service.open_vote(conn)
    # c1=5, c2=4, c3=3, c4=2, c5=1, c6=0
    pairs: list[tuple[int, int]] = []
    pairs += [(v, c1) for v in ids[6:11]]
    pairs += [(v, c2) for v in ids[11:15]]
    pairs += [(v, c3) for v in ids[15:18]]
    pairs += [(v, c4) for v in ids[18:20]]
    pairs += [(ids[6], c5)]
    _cast_votes(sid, pairs)

    with db.write_connect() as conn:
        closed = season_service.close_vote(conn)
    assert closed["boundary"] is None
    assert closed["candidate_count"] == 6
    assert closed["total_votes"] == 15
    assert closed["voter_count"] == 14  # ids[6..19]
    ranking = closed["ranking"]
    assert len(ranking) == 6
    assert [r["rank"] for r in ranking] == [1, 2, 3, 4, 5, 6]
    assert [r["player_id"] for r in ranking] == [c1, c2, c3, c4, c5, c6]
    assert [r["votes"] for r in ranking] == [5, 4, 3, 2, 1, 0]
    assert [r["elected"] for r in ranking] == [True, True, True, True, False, False]
    assert [r["elected_via"] for r in ranking] == ["main", "main", "main", "main", None, None]
    assert [r["seed_no"] for r in ranking] == [1, 2, 3, 4, None, None]
    assert [r["substitute"] for r in ranking] == [False, False, False, False, True, True]
    for row in ranking:
        for key in ("votes", "grudge", "bond", "lot", "elected_via"):
            assert key in row
        assert row["grudge"] == 0 and row["bond"] == 0 and row["lot"] is None

    assert [s["rank"] for s in closed["substitutes"]] == [5, 6]
    assert [s["player_id"] for s in closed["substitutes"]] == [c5, c6]
    assert [cap["player_id"] for cap in closed["captains"]] == [c1, c2, c3, c4]
    assert [cap["seed_no"] for cap in closed["captains"]] == [1, 2, 3, 4]
    assert [cap["elected_via"] for cap in closed["captains"]] == ["main"] * 4

    caps = _rows(
        "SELECT player_id, seed_no, elected_via, status FROM season_captains "
        " WHERE season_id = :sid ORDER BY seed_no",
        {"sid": sid},
    )
    assert [(c["player_id"], c["seed_no"], c["elected_via"], c["status"]) for c in caps] == [
        (c1, 1, "main", "active"),
        (c2, 2, "main", "active"),
        (c3, 3, "main", "active"),
        (c4, 4, "main", "active"),
    ]
    audit = _audit_rows("vote.close")
    assert len(audit) == 1
    apayload = json.loads(audit[0]["payload"])
    assert apayload["boundary_tied"] is False
    assert [c["player_id"] for c in apayload["captains"]] == [c1, c2, c3, c4]


# ---------------------------------------------------------------------------
# Boundary tie-break: grudge -> bond -> lot
# ---------------------------------------------------------------------------


def _setup_five_candidate_tie(
    *,
    votes_pattern: str = "3-3-3",
) -> tuple[int, list[int]]:
    """Season score_locked with 5 candidates; c1/c2 strictly above, c3/c4/c5 tied.

    ``votes_pattern`` picks the tied vote counts: ``"3-3-3"`` (c3..c5 each 3)
    or ``"0-0-0"`` (c3..c5 each 0).
    """
    sid = _create_season(status="score_locked")
    ids = _add_players(20, willing_first=5)
    c1, c2, c3, c4, c5 = ids[:5]
    with db.write_connect() as conn:
        season_service.open_vote(conn)
    pairs: list[tuple[int, int]] = []
    pairs += [(v, c1) for v in ids[7:12]]  # 5 votes
    if votes_pattern == "3-3-3":
        pairs += [(v, c2) for v in ids[12:16]]  # 4 votes
        pairs += [(v, c3) for v in ids[16:19]]  # 3
        pairs += [(v, c4) for v in (ids[19], ids[5], ids[6])]  # 3
        pairs += [(v, c5) for v in (ids[0], ids[1], ids[2])]  # 3 (self votes allowed)
    elif votes_pattern == "0-0-0":
        pairs += [(ids[12], c2)]  # 1 vote
    else:  # pragma: no cover - defensive
        raise AssertionError(votes_pattern)
    _cast_votes(sid, pairs)
    return sid, ids


def test_boundary_tie_break_grudge_then_bond(db_path, fixed_rng):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid, ids = _setup_five_candidate_tie(votes_pattern="3-3-3")
    c1, c2, c3, c4, c5 = ids[:5]

    # c3 has an established grudge with a regular registrant (id 6).
    _add_season_relation(sid, c3, ids[5], "grudge")
    # c4 has an established bond with a regular registrant (id 7).
    _add_season_relation(sid, c4, ids[6], "bond")
    # c5 has a relation with a withdrawn player -> must not count.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE players SET status = 'withdrawn' WHERE id = :id"), {"id": ids[8]}
        )
    _add_season_relation(sid, c5, ids[8], "grudge")

    with db.write_connect() as conn:
        closed = season_service.close_vote(conn)

    ranking = closed["ranking"]
    assert [r["player_id"] for r in ranking] == [c1, c2, c3, c4, c5]
    assert [r["votes"] for r in ranking] == [5, 4, 3, 3, 3]
    assert [r["grudge"] for r in ranking] == [0, 0, 1, 0, 0]
    assert [r["bond"] for r in ranking] == [0, 0, 0, 1, 0]
    assert [r["elected_via"] for r in ranking] == ["main", "main", "grudge", "bond", None]
    assert [r["elected"] for r in ranking] == [True, True, True, True, False]
    assert ranking[4]["substitute"] is True
    assert ranking[3]["seed_no"] == 4
    assert ranking[4]["seed_no"] is None

    boundary = closed["boundary"]
    assert boundary is not None
    assert boundary["votes"] == 3
    assert boundary["slots"] == 2
    assert boundary["tied_player_ids"] == [c3, c4, c5]
    assert boundary["ranked_player_ids"] == [c3, c4, c5]
    assert boundary["elected_player_ids"] == [c3, c4]
    assert boundary["grudge"] == {str(c3): 1, str(c4): 0, str(c5): 0}
    assert boundary["bond"] == {str(c3): 0, str(c4): 1, str(c5): 0}
    assert boundary["elected_via"] == {str(c3): "grudge", str(c4): "bond"}
    assert set(boundary["lot"]) == {str(c3), str(c4), str(c5)}
    assert all(isinstance(v, int) for v in boundary["lot"].values())
    # Lots were drawn for every tied candidate, in ascending player_id order;
    # grudge/bond already decided the seats, so all three values are recorded.
    expected_rng = random.Random(FIXED_RNG_SEED)
    assert boundary["lot"] == {
        str(c3): expected_rng.randrange(1 << 63),
        str(c4): expected_rng.randrange(1 << 63),
        str(c5): expected_rng.randrange(1 << 63),
    }

    caps = _rows(
        "SELECT player_id, elected_via FROM season_captains WHERE season_id = :sid ORDER BY seed_no",
        {"sid": sid},
    )
    assert [(c["player_id"], c["elected_via"]) for c in caps] == [
        (c1, "main"),
        (c2, "main"),
        (c3, "grudge"),
        (c4, "bond"),
    ]
    # The excluded-from-count grudge on c5 did not leak into the ranking.
    assert _scalar("SELECT COUNT(*) FROM season_captains WHERE season_id = :sid", {"sid": sid}) == 4


def test_zero_vote_boundary_tie_uses_same_rules(db_path, fixed_rng):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid, ids = _setup_five_candidate_tie(votes_pattern="0-0-0")
    c1, c2, c3, c4, c5 = ids[:5]

    _add_season_relation(sid, c5, ids[5], "grudge")  # c5 grudge 1
    _add_season_relation(sid, c4, ids[6], "bond")  # c4 bond 1

    with db.write_connect() as conn:
        closed = season_service.close_vote(conn)
    ranking = closed["ranking"]
    assert [r["player_id"] for r in ranking] == [c1, c2, c5, c4, c3]
    assert [r["votes"] for r in ranking] == [5, 1, 0, 0, 0]
    assert [r["elected_via"] for r in ranking] == ["main", "main", "grudge", "bond", None]
    boundary = closed["boundary"]
    assert boundary["votes"] == 0
    assert boundary["slots"] == 2
    assert boundary["tied_player_ids"] == [c3, c4, c5]
    assert boundary["elected_player_ids"] == [c5, c4]
    assert [s["player_id"] for s in closed["substitutes"]] == [c3]


def test_boundary_tie_lot_is_deterministic_with_fixed_rng(db_path, fixed_rng):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid, ids = _setup_five_candidate_tie(votes_pattern="3-3-3")
    c1, c2, c3, c4, c5 = ids[:5]

    expected_rng = random.Random(FIXED_RNG_SEED)
    expected_lots = {
        c3: expected_rng.randrange(1 << 63),
        c4: expected_rng.randrange(1 << 63),
        c5: expected_rng.randrange(1 << 63),
    }
    expected_tied_order = sorted([c3, c4, c5], key=lambda cid: (expected_lots[cid], cid))
    expected_winners = expected_tied_order[:2]
    expected_loser = expected_tied_order[2]

    with db.write_connect() as conn:
        closed = season_service.close_vote(conn)

    ranking = closed["ranking"]
    assert [r["player_id"] for r in ranking] == [c1, c2, *expected_tied_order]
    assert [r["elected_via"] for r in ranking] == ["main", "main", "lot", "lot", None]
    assert [r["elected"] for r in ranking] == [True, True, True, True, False]
    assert ranking[2]["player_id"] == expected_winners[0]
    assert ranking[3]["player_id"] == expected_winners[1]
    assert ranking[4]["player_id"] == expected_loser
    assert ranking[4]["substitute"] is True
    boundary = closed["boundary"]
    assert boundary["lot"] == {str(cid): expected_lots[cid] for cid in (c3, c4, c5)}
    assert boundary["ranked_player_ids"] == expected_tied_order
    assert boundary["elected_player_ids"] == expected_winners
    assert boundary["elected_via"] == {str(cid): "lot" for cid in expected_winners}

    # Distinct MMRs -> seed order follows MMR ascending among the elected four.
    elected_mmrs = sorted(
        ((_scalar("SELECT mmr FROM players WHERE id = :id", {"id": cid}), cid) for cid in [c1, c2, *expected_winners])
    )
    seeds = _rows(
        "SELECT player_id, seed_no FROM season_captains WHERE season_id = :sid ORDER BY seed_no",
        {"sid": sid},
    )
    assert [(r["player_id"], r["seed_no"]) for r in seeds] == [
        (cid, idx + 1) for idx, (_, cid) in enumerate(elected_mmrs)
    ]


# ---------------------------------------------------------------------------
# Seed ordering with MMR ties
# ---------------------------------------------------------------------------


def test_seed_order_mmr_asc_and_lot_tie_break(db_path, fixed_rng):
    db.init_db()
    clock.set_now_ms_for_tests(FIXED_NOW_MS)
    sid = _create_season(status="score_locked")
    # 4 candidates: mmr 5000, 5000, 4000, 6000.
    c1 = _add_player("候选甲", mmr=5000, willing_captain=1)
    c2 = _add_player("候选乙", mmr=5000, willing_captain=1)
    c3 = _add_player("候选丙", mmr=4000, willing_captain=1)
    c4 = _add_player("候选丁", mmr=6000, willing_captain=1)
    for idx in range(16):
        _add_player(f"路人{idx + 1:02d}", mmr=3000 + idx, willing_captain=0)

    expected_rng = random.Random(FIXED_RNG_SEED)
    lot_c1 = expected_rng.randrange(1 << 63)
    lot_c2 = expected_rng.randrange(1 << 63)
    tied_order = [c1, c2] if (lot_c1, c1) <= (lot_c2, c2) else [c2, c1]
    expected_seed_order = [c3, *tied_order, c4]
    expected_seed_no = {cid: idx + 1 for idx, cid in enumerate(expected_seed_order)}

    with db.write_connect() as conn:
        season_service.open_vote(conn)
        closed = season_service.close_vote(conn)

    assert closed["boundary"] is None
    # Vote ranking is by id (all tied at 0 votes); seeds are assigned separately.
    assert [r["player_id"] for r in closed["ranking"]] == [c1, c2, c3, c4]
    assert [r["rank"] for r in closed["ranking"]] == [1, 2, 3, 4]
    assert [r["seed_no"] for r in closed["ranking"]] == [
        expected_seed_no[cid] for cid in (c1, c2, c3, c4)
    ]
    assert all(r["elected_via"] == "main" for r in closed["ranking"])
    assert closed["seed_draws"] == {str(c1): lot_c1, str(c2): lot_c2}
    assert closed["ranking"][0]["lot"] is None  # boundary lot, not seed lot
    assert closed["ranking"][0]["seed_lot"] == lot_c1
    assert closed["ranking"][1]["seed_lot"] == lot_c2
    assert [cap["player_id"] for cap in closed["captains"]] == expected_seed_order
    assert [cap["seed_no"] for cap in closed["captains"]] == [1, 2, 3, 4]

    seeds = _rows(
        "SELECT player_id, seed_no FROM season_captains WHERE season_id = :sid ORDER BY seed_no",
        {"sid": sid},
    )
    assert [(r["player_id"], r["seed_no"]) for r in seeds] == [
        (cid, idx + 1) for idx, cid in enumerate(expected_seed_order)
    ]
    # Each elected candidate appears exactly once; order 5/6 substitutes absent.
    assert _scalar("SELECT COUNT(*) FROM season_captains WHERE season_id = :sid", {"sid": sid}) == 4


# ---------------------------------------------------------------------------
# PUT /api/vote: overwrite, events audit, validation
# ---------------------------------------------------------------------------


def test_put_vote_overwrite_events_validation_and_session_touch(app_client, db_path, fixed_clock):
    db.init_db()
    now_ms = fixed_clock.now_ms
    sid = _create_season(status="score_locked")
    ids = _add_players(20, willing_first=5)
    c1, c2, c3 = ids[0], ids[1], ids[2]
    with db.write_connect() as conn:
        season_service.open_vote(conn)

    now_sec = now_ms // 1000
    token = _issues_token(ids[9], expires_at=now_sec + 1000)  # < 3 days remaining
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, token, path="/")

    resp = app_client.put("/api/vote", json={"candidate_ids": [c1, c2]})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "votes": [c1, c2], "round_no": 1, "changed": True}
    votes = _rows(
        "SELECT candidate_id FROM captain_votes WHERE season_id = :sid AND voter_id = :vid ORDER BY candidate_id",
        {"sid": sid, "vid": ids[9]},
    )
    assert [r["candidate_id"] for r in votes] == [c1, c2]
    events = _rows(
        "SELECT * FROM captain_vote_events WHERE season_id = :sid AND voter_id = :vid ORDER BY id",
        {"sid": sid, "vid": ids[9]},
    )
    assert len(events) == 1
    assert events[0]["action"] == "set"
    assert json.loads(events[0]["candidate_ids"]) == [c1, c2]
    assert events[0]["round_no"] == 1
    assert events[0]["created_at"] == _iso(now_ms)
    # Sliding session renewal persisted in the same transaction.
    assert _scalar(
        "SELECT expires_at FROM player_sessions WHERE token_hash = :h",
        {"h": session.digest(token)},
    ) == now_sec + session.PLAYER_SESSION_TTL_SECONDS

    # Overwrite with a smaller ballot.
    resp = app_client.put("/api/vote", json={"candidate_ids": [c3]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["votes"] == [c3]
    assert resp.json()["changed"] is True
    votes = _rows(
        "SELECT candidate_id FROM captain_votes WHERE season_id = :sid AND voter_id = :vid",
        {"sid": sid, "vid": ids[9]},
    )
    assert [r["candidate_id"] for r in votes] == [c3]
    events = _rows(
        "SELECT * FROM captain_vote_events WHERE season_id = :sid AND voter_id = :vid ORDER BY id",
        {"sid": sid, "vid": ids[9]},
    )
    assert len(events) == 2
    assert json.loads(events[0]["candidate_ids"]) == [c1, c2]  # append-only history
    assert events[1]["action"] == "set"
    assert json.loads(events[1]["candidate_ids"]) == [c3]

    # Withdraw the whole ballot (0 votes) -> action='clear', rows removed.
    resp = app_client.put("/api/vote", json={"candidate_ids": []})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "votes": [], "round_no": 1, "changed": True}
    assert _scalar(
        "SELECT COUNT(*) FROM captain_votes WHERE season_id = :sid AND voter_id = :vid",
        {"sid": sid, "vid": ids[9]},
    ) == 0
    events = _rows(
        "SELECT * FROM captain_vote_events WHERE season_id = :sid AND voter_id = :vid ORDER BY id",
        {"sid": sid, "vid": ids[9]},
    )
    assert len(events) == 3
    assert events[2]["action"] == "clear"
    assert json.loads(events[2]["candidate_ids"]) == []

    # Repeating the same ballot is an idempotent no-op (no new event).
    resp = app_client.put("/api/vote", json={"candidate_ids": []})
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"ok": True, "votes": [], "round_no": 1, "changed": False}
    assert len(
        _rows(
            "SELECT id FROM captain_vote_events WHERE season_id = :sid AND voter_id = :vid",
            {"sid": sid, "vid": ids[9]},
        )
    ) == 3

    # Self-vote is allowed (candidate c1 votes for c1).
    token_c1 = _issues_token(c1)
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, token_c1, path="/")
    resp = app_client.put("/api/vote", json={"candidate_ids": [c1]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["votes"] == [c1]

    # Validation errors (as a fresh voter).
    token_v = _issues_token(ids[10])
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, token_v, path="/")
    for bad_payload, expected_detail in [
        ({"candidate_ids": [c1, c2, c3, ids[3], ids[4]]}, "最多"),
        ({"candidate_ids": [c1, c1]}, "重复"),
        ({"candidate_ids": [ids[9]]}, "有效候选人"),  # non-candidate
        ({"candidate_ids": [99999]}, "有效候选人"),
        ({"candidate_ids": ["1"]}, "格式"),
        ({"candidate_ids": "abc"}, "数组"),
        ({}, "数组"),
        (["not", "an", "object"], "JSON 对象"),
    ]:
        r = app_client.put("/api/vote", json=bad_payload)
        assert r.status_code == 400, (bad_payload, r.status_code, r.text)
        body = r.json()
        assert body["code"] == "validation_error"
        assert expected_detail in body["detail"]

    # Unauthenticated -> 401.
    app_client.cookies.clear()
    r = app_client.put("/api/vote", json={"candidate_ids": [c1]})
    assert r.status_code == 401
    assert r.json()["code"] == "unauthorized"

    # GET /api/vote reflects the stored ballots for a logged-in voter.
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, token_c1, path="/")
    vote_view = app_client.get("/api/vote").json()
    assert vote_view["can_vote"] is True
    assert vote_view["my_votes"] == [c1]
    by_id = {c["player_id"]: c for c in vote_view["candidates"]}
    assert by_id[c1]["votes"] == 1
    assert by_id[c1]["rank"] == 1
    assert by_id[c2]["votes"] == 0

    # After closing, PUT is rejected with 409.
    with db.write_connect() as conn:
        season_service.close_vote(conn)
    r = app_client.put("/api/vote", json={"candidate_ids": [c1]})
    assert r.status_code == 409
    assert r.json()["code"] == "state_conflict"


def test_put_vote_rejected_outside_vote_phase(app_client, db_path, fixed_clock):
    db.init_db()
    _create_season(status="score_locked")
    ids = _add_players(20, willing_first=5)
    token = _issues_token(ids[9])
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, token, path="/")

    r = app_client.put("/api/vote", json={"candidate_ids": [ids[0]]})
    assert r.status_code == 409
    assert r.json()["code"] == "state_conflict"
    assert _scalar("SELECT COUNT(*) FROM captain_votes") == 0


# ---------------------------------------------------------------------------
# GET /api/scoreboard privacy & reports
# ---------------------------------------------------------------------------


def test_scoreboard_privacy_signup_hides_list_and_mmr(app_client, db_path, fixed_clock):
    db.init_db()
    _create_season(status="signup")
    ids = _add_players(20, willing_first=5)
    # Make the first player's private fields distinctive.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE players SET steam_friend_code = '98765432100', "
                "       wechat_nick = 'wx-secret-nick', password_hash = 'scrypt$secret$hash', "
                "       intro = '自我介绍内容' WHERE id = :id"
            ),
            {"id": ids[0]},
        )
    token = _issues_token(ids[0])
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, token, path="/")

    resp = app_client.get("/api/scoreboard")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["published"] is False
    assert body["status"] == "signup"
    assert body["signup_count"] == 20
    assert body["players"] == []
    assert body["my_reports"] == []
    assert body["report_against_me"] == []
    text_body = resp.text
    for needle in (
        "选手01",
        "98765432100",
        "wx-secret-nick",
        "scrypt$secret$hash",
        "steam_friend_code",
        "自我介绍内容",
        '"mmr"',
    ):
        assert needle not in text_body


def test_scoreboard_published_whitelist_and_reports(app_client, db_path, fixed_clock):
    db.init_db()
    now_ms = fixed_clock.now_ms
    sid = _create_season(
        status="signup",
        league_url="https://example.invalid/league",
    )
    ids = _add_players(20, willing_first=5, mmr_start=1000, mmr_step=100)
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE players SET steam_friend_code = '98765432100', "
                "       wechat_nick = 'wx-secret-nick', password_hash = 'scrypt$secret$hash' "
                " WHERE id = :id"
            ),
            {"id": ids[0]},
        )
    # Excluding a candidate must not hide them from the public scoreboard.
    with db.write_connect() as conn:
        season_service.exclude_candidate(conn, ids[4], reason="退选")
    with db.write_connect() as conn:
        season_service.close_registration(conn)

    resp = app_client.get("/api/scoreboard")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["published"] is True
    assert body["status"] == "score_public"
    assert body["signup_count"] == 20
    assert len(body["players"]) == 20
    assert body["score_public"] is True
    assert body["score_locked"] is False
    assert body["score_lock_at"] == _iso(now_ms + SCORE_PUBLIC_WINDOW_MS)
    for row in body["players"]:
        assert set(row) == {"player_id", "nickname", "mmr", "sp", "positions", "intro"}
    first = body["players"][0]
    assert first["player_id"] == ids[0]
    assert first["mmr"] == 1000
    assert first["sp"] == scoring.sp(1000) == 10
    assert first["positions"] == [1, 3]
    assert first["intro"] == "介绍1"
    text_body = resp.text
    for needle in (
        "98765432100",
        "wx-secret-nick",
        "scrypt$secret$hash",
        "steam_friend_code",
        "wechat_nick",
        "password_hash",
        "submitted_by",
    ):
        assert needle not in text_body

    # Player reports: one I filed, one pending against me, one resolved against me.
    with db.write_connect() as conn:
        report_a = int(
            conn.execute(
                text(
                    "INSERT INTO player_reports "
                    "  (season_id, target_player_id, submitted_by, kind, note, image_mime, "
                    "   image_bytes, status, created_at) "
                    "VALUES (:sid, :target, :by, 'smurf', 'note-A', 'image/png', "
                    "        :img, 'pending_manual', :created_at) RETURNING id"
                ),
                {
                    "sid": sid,
                    "target": ids[1],
                    "by": ids[0],
                    "img": b"PNGDATA-REPORT-A",
                    "created_at": _iso(now_ms),
                },
            ).scalar_one()
        )
        report_b = int(
            conn.execute(
                text(
                    "INSERT INTO player_reports "
                    "  (season_id, target_player_id, submitted_by, kind, note, status, created_at) "
                    "VALUES (:sid, :target, :by, 'impersonation', 'secret-accusation', "
                    "        'pending_manual', :created_at) RETURNING id"
                ),
                {"sid": sid, "target": ids[0], "by": ids[1], "created_at": _iso(now_ms)},
            ).scalar_one()
        )
        report_c = int(
            conn.execute(
                text(
                    "INSERT INTO player_reports "
                    "  (season_id, target_player_id, submitted_by, kind, note, status, "
                    "   resolution_action, resolution_reason, resolved_at, created_at) "
                    "VALUES (:sid, :target, :by, 'other', 'resolved-note', 'resolved_dismissed', "
                    "        'none', '证据不足', :resolved_at, :created_at) RETURNING id"
                ),
                {
                    "sid": sid,
                    "target": ids[0],
                    "by": ids[2],
                    "resolved_at": _iso(now_ms),
                    "created_at": _iso(now_ms - 1000),
                },
            ).scalar_one()
        )
        dispute_a = int(
            conn.execute(
                text(
                    "INSERT INTO score_disputes "
                    "  (season_id, target_player_id, submitted_by, image_mime, image_bytes, "
                    "   note, status, created_at) "
                    "VALUES (:sid, :target, :by, 'image/png', :img, 'dispute-A', "
                    "        'pending_confirm', :created_at) RETURNING id"
                ),
                {
                    "sid": sid,
                    "target": ids[0],
                    "by": ids[1],
                    "img": b"PNGDATA-DISPUTE-A",
                    "created_at": _iso(now_ms),
                },
            ).scalar_one()
        )
        dispute_b = int(
            conn.execute(
                text(
                    "INSERT INTO score_disputes "
                    "  (season_id, target_player_id, submitted_by, image_mime, image_bytes, "
                    "   note, status, appealed_at, created_at) "
                    "VALUES (:sid, :target, :by, 'image/png', :img, 'dispute-B', "
                    "        'appealed', :appealed_at, :created_at) RETURNING id"
                ),
                {
                    "sid": sid,
                    "target": ids[0],
                    "by": ids[2],
                    "img": b"PNGDATA-DISPUTE-B",
                    "appealed_at": _iso(now_ms),
                    "created_at": _iso(now_ms - 1000),
                },
            ).scalar_one()
        )
        # A dispute against someone else must never appear in ids[0]'s view.
        conn.execute(
            text(
                "INSERT INTO score_disputes "
                "  (season_id, target_player_id, submitted_by, image_mime, image_bytes, "
                "   status, created_at) "
                "VALUES (:sid, :target, :by, 'image/png', :img, 'pending_manual', :created_at)"
            ),
            {
                "sid": sid,
                "target": ids[1],
                "by": ids[0],
                "img": b"PNGDATA-DISPUTE-OTHER",
                "created_at": _iso(now_ms),
            },
        )

    visitor = app_client.get("/api/scoreboard").json()
    assert visitor["my_reports"] == []
    assert visitor["report_against_me"] == []
    assert visitor["score_disputes_against_me"] == []

    token = _issues_token(ids[0])
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, token, path="/")
    resp = app_client.get("/api/scoreboard")
    body = resp.json()
    assert len(body["my_reports"]) == 1
    mine = body["my_reports"][0]
    assert mine["report_id"] == report_a
    assert mine["target_player_id"] == ids[1]
    assert mine["target_nickname"] == "选手02"
    assert mine["kind"] == "smurf"
    assert mine["note"] == "note-A"
    assert mine["status"] == "pending_manual"
    assert mine["has_image"] is True
    assert "image_bytes" not in mine

    against = {item["report_id"]: item for item in body["report_against_me"]}
    assert set(against) == {report_b, report_c}
    # Target sees kind/note/status (FR-2.5) but never who reported them.
    assert against[report_b]["pending"] is True
    assert against[report_b]["status"] == "pending_manual"
    assert against[report_b]["kind"] == "impersonation"
    assert against[report_b]["note"] == "secret-accusation"
    assert against[report_b]["stated"] is False
    assert against[report_c]["pending"] is False
    assert against[report_c]["status"] == "resolved_dismissed"
    assert against[report_c]["kind"] == "other"
    assert against[report_c]["note"] == "resolved-note"
    assert against[report_c]["resolution_action"] == "none"
    assert against[report_c]["resolution_reason"] == "证据不足"
    assert against[report_c]["stated"] is False
    assert "submitted_by" not in against[report_c]

    disputes = {item["dispute_id"]: item for item in body["score_disputes_against_me"]}
    assert set(disputes) == {dispute_a, dispute_b}
    assert disputes[dispute_a]["status"] == "pending_confirm"
    assert disputes[dispute_a]["note"] == "dispute-A"
    assert disputes[dispute_a]["appealed"] is False
    assert disputes[dispute_a]["can_appeal"] is True
    assert disputes[dispute_b]["status"] == "appealed"
    assert disputes[dispute_b]["appealed"] is True
    assert disputes[dispute_b]["can_appeal"] is False
    for item in disputes.values():
        assert "submitted_by" not in item

    text_body = resp.text
    assert "PNGDATA-REPORT-A" not in text_body
    assert "PNGDATA-DISPUTE-A" not in text_body
    assert "PNGDATA-DISPUTE-B" not in text_body
    assert "submitted_by" not in text_body


# ---------------------------------------------------------------------------
# GET /api/season payload & viewer role
# ---------------------------------------------------------------------------


def test_season_state_payload_and_viewer_role(app_client, db_path, fixed_clock, fixed_rng):
    db.init_db()
    now_ms = fixed_clock.now_ms

    # No season yet -> 200 with null state, never a crash.
    empty = app_client.get("/api/season").json()
    assert empty["status"] is None
    assert empty["season"] is None
    assert empty["my"] is None
    assert empty["signup_count"] == 0

    sid = _create_season(status="signup", league_url="https://example.invalid/s1")
    ids = _add_players(20, willing_first=5)

    # Visitor: no "my".
    guest = app_client.get("/api/season").json()
    assert guest["status"] == "signup"
    assert guest["my"] is None
    assert guest["league_url"] == "https://example.invalid/s1"
    assert guest["signup_open"] is True
    assert guest["signup_count"] == 20
    assert guest["season"]["id"] == sid
    assert guest["score_locked"] is False
    assert guest["timeline"] == {
        "registration_closed_at": None,
        "score_lock_at": None,
        "ended_at": None,
    }

    # Logged-in candidate (willing, not yet captain): role player, is_candidate.
    cand_token = _issues_token(ids[0])
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, cand_token, path="/")
    mine = app_client.get("/api/season").json()["my"]
    assert mine == {
        "player_id": ids[0],
        "nickname": "选手01",
        "role": "player",
        "willing_captain": True,
        "is_candidate": True,
    }

    # Close + lock + open + close -> elected captain sees role "captain".
    with db.write_connect() as conn:
        season_service.close_registration(conn)
        season_service.lock_score(conn)
        season_service.open_vote(conn)
        season_service.close_vote(conn)
    mine = app_client.get("/api/season").json()["my"]
    assert mine["role"] == "captain"
    assert mine["is_candidate"] is True

    # Excluded candidate is flagged is_candidate false.
    sid2 = _create_season(name="S2", status="signup")
    assert sid2 != sid
    # Latest season is S2; ids[1] is willing and not excluded there yet.
    with db.write_connect() as conn:
        season_service.exclude_candidate(conn, ids[1], reason="退选")
    token2 = _issues_token(ids[1])
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, token2, path="/")
    mine2 = app_client.get("/api/season").json()["my"]
    assert mine2["is_candidate"] is False


# ---------------------------------------------------------------------------
# GET /api/vote phases
# ---------------------------------------------------------------------------


def test_get_vote_phases_and_live_tally(app_client, db_path, fixed_clock, fixed_rng):
    db.init_db()
    now_ms = fixed_clock.now_ms
    sid = _create_season(status="signup")
    ids = _add_players(20, willing_first=6)
    c1, c2, c3, c4, c5 = ids[:5]

    # Exclude the 6th candidate before voting opens.
    with db.write_connect() as conn:
        season_service.exclude_candidate(conn, ids[5], reason="退选")

    voter_token = _issues_token(ids[9])
    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, voter_token, path="/")

    # 1) signup -> candidates always [] even for a logged-in registrant.
    body = app_client.get("/api/vote").json()
    assert body["status"] == "signup"
    assert body["candidates"] == []
    assert body["candidate_count"] == 0
    assert body["ranking"] == []
    assert body["my_votes"] == []
    assert body["can_vote"] is False
    assert body["tied"] is False
    assert body["round_no"] is None and body["round_status"] is None
    app_client.cookies.clear()
    visitor = app_client.get("/api/vote").json()
    assert visitor["candidates"] == [] and visitor["can_vote"] is False

    # 2) score_public -> candidates visible, votes 0, cannot vote yet.
    with db.write_connect() as conn:
        season_service.close_registration(conn)
    body = app_client.get("/api/vote").json()
    assert body["status"] == "score_public"
    assert body["candidate_count"] == 5
    assert [c["player_id"] for c in body["candidates"]] == [c1, c2, c3, c4, c5]
    for cand in body["candidates"]:
        assert set(cand) >= {
            "player_id",
            "nickname",
            "mmr",
            "sp",
            "positions",
            "intro",
            "votes",
            "rank",
            "elected",
        }
        assert cand["votes"] == 0
        assert cand["rank"] == 1  # all tied at zero before voting
        assert cand["elected"] is False
        assert cand["elected_via"] is None
        assert cand["seed_no"] is None
    assert body["can_vote"] is False
    assert body["tied"] is False
    assert body["ranking"] == []
    assert body["round_no"] is None
    assert "steam" not in app_client.get("/api/vote").text

    # 3) captain_vote -> live votes/ranks; everyone tied at 0 initially.
    with db.write_connect() as conn:
        season_service.lock_score(conn)
        season_service.open_vote(conn)
    body = app_client.get("/api/vote").json()
    assert body["status"] == "captain_vote"
    assert body["round_no"] == 1
    assert body["round_status"] == "open"
    assert body["can_vote"] is False  # visitor
    assert body["tied"] is True  # 5 candidates, all at 0 -> boundary tie
    assert body["tied_candidate_ids"] == [c1, c2, c3, c4, c5]

    # Cast ballots: c1=4 (incl. player 10 voting [c1,c2]), c2=3, c3=1.
    _cast_votes(
        sid,
        [(ids[0], c1), (ids[1], c1), (ids[2], c1)]
        + [(ids[3], c2), (ids[4], c2)]
        + [(ids[5], c3)],
    )
    with db.write_connect() as conn:
        season_service.submit_vote(conn, ids[9], [c1, c2])

    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, voter_token, path="/")
    body = app_client.get("/api/vote").json()
    assert body["can_vote"] is True
    assert body["my_votes"] == [c1, c2]
    by_id = {c["player_id"]: c for c in body["candidates"]}
    assert by_id[c1]["votes"] == 4 and by_id[c1]["rank"] == 1
    assert by_id[c2]["votes"] == 3 and by_id[c2]["rank"] == 2
    assert by_id[c3]["votes"] == 1 and by_id[c3]["rank"] == 3
    assert by_id[c4]["votes"] == 0 and by_id[c4]["rank"] == 4
    assert by_id[c5]["votes"] == 0 and by_id[c5]["rank"] == 4
    assert body["tied"] is True
    assert body["tied_candidate_ids"] == [c4, c5]
    assert body["ranking"] == []

    # Visitor sees the same tally but no personal ballot.
    app_client.cookies.clear()
    visitor = app_client.get("/api/vote").json()
    assert visitor["can_vote"] is False and visitor["my_votes"] == []
    assert {c["player_id"]: c["votes"] for c in visitor["candidates"]} == {
        c1: 4,
        c2: 3,
        c3: 1,
        c4: 0,
        c5: 0,
    }

    # 4) close_vote -> full ranking, elected flags, substitutes, boundary record.
    expected_rng = random.Random(FIXED_RNG_SEED)
    lot_c4 = expected_rng.randrange(1 << 63)
    lot_c5 = expected_rng.randrange(1 << 63)
    lot_winner = c4 if (lot_c4, c4) <= (lot_c5, c5) else c5
    lot_loser = c5 if lot_winner == c4 else c4

    with db.write_connect() as conn:
        closed = season_service.close_vote(conn)
    assert closed["boundary"] is not None
    assert closed["boundary"]["votes"] == 0
    assert closed["boundary"]["tied_player_ids"] == [c4, c5]
    assert closed["boundary"]["slots"] == 1
    assert closed["boundary"]["lot"] == {str(c4): lot_c4, str(c5): lot_c5}
    assert closed["boundary"]["elected_player_ids"] == [lot_winner]

    app_client.cookies.set(session.PLAYER_SESSION_COOKIE, voter_token, path="/")
    body = app_client.get("/api/vote").json()
    assert body["status"] == "captains_set"
    assert body["round_status"] == "closed"
    assert body["can_vote"] is False
    assert body["my_votes"] == [c1, c2]
    assert len(body["candidates"]) == 5
    assert [c["rank"] for c in body["candidates"]] == [1, 2, 3, 4, 5]
    assert [c["elected"] for c in body["candidates"]] == [True, True, True, True, False]
    assert body["candidates"][3]["player_id"] == lot_winner
    assert body["candidates"][3]["elected_via"] == "lot"
    assert body["candidates"][3]["seed_no"] == 4
    assert body["candidates"][4]["player_id"] == lot_loser
    assert body["candidates"][4]["substitute"] is True
    assert body["candidates"][4]["elected_via"] is None
    assert len(body["ranking"]) == 5
    assert [r["rank"] for r in body["ranking"]] == [1, 2, 3, 4, 5]
    assert body["ranking"][3]["player_id"] == lot_winner
    assert body["ranking"][4]["player_id"] == lot_loser
    assert body["ranking"][4]["substitute"] is True
    assert body["ranking"][4]["elected"] is False
    assert body["ranking"][4]["elected_via"] is None
    for row in body["ranking"]:
        for key in ("votes", "grudge", "bond", "lot", "elected_via"):
            assert key in row
    assert body["tied"] is True  # a boundary tie was resolved at close
    assert body["tied_candidate_ids"] == [c4, c5]

    # Visitor after close: no personal fields, candidates sorted by final rank.
    app_client.cookies.clear()
    visitor = app_client.get("/api/vote").json()
    assert visitor["my_votes"] == []
    assert visitor["can_vote"] is False
    assert [c["rank"] for c in visitor["candidates"]] == [1, 2, 3, 4, 5]
    assert len(visitor["ranking"]) == 5
    assert visitor["status"] == "captains_set"


def test_home_applies_lazy_lock_and_exposes_lock_remaining(
    app_client, db_path, fixed_clock
):
    db.init_db()
    now_ms = fixed_clock.now_ms
    sid = _create_season(
        status="score_public",
        registration_closed_at=_iso(now_ms - DAY_MS),
        score_lock_at=_iso(now_ms - 1),
    )
    resp = app_client.get("/api/home")
    assert resp.status_code == 200
    body = resp.json()
    assert body["season"]["status"] == "score_locked"
    assert body["score_lock_remaining_ms"] == 0
    assert _scalar("SELECT status FROM seasons WHERE id = :sid", {"sid": sid}) == "score_locked"
    # A second read is a no-op (single lazy lock audit row).
    assert app_client.get("/api/home").status_code == 200
    assert len(_audit_rows("season.lock_score")) == 1


def test_home_exposes_feedback_window_and_settled_period_count(
    app_client, fixed_clock
):
    db.init_db()
    now_ms = fixed_clock.now_ms
    sid = _create_season(
        status="score_public",
        registration_closed_at=_iso(now_ms - 60 * 60 * 1000),
        score_lock_at=_iso(now_ms + 4 * 60 * 60 * 1000),
    )
    body = app_client.get("/api/home").json()
    assert body["new_feedback_open"] is True
    assert body["settled_periods"] == 0

    # Once close+24h passes while score_lock_at stays extended in the future,
    # new feedback closes but the public period remains open for existing records.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE seasons SET registration_closed_at = :closed, "
                "       score_lock_at = :lock WHERE id = :sid"
            ),
            {
                "closed": _iso(now_ms - 30 * 60 * 60 * 1000),
                "lock": _iso(now_ms + 30 * 60 * 60 * 1000),
                "sid": sid,
            },
        )
        conn.execute(
            text(
                "INSERT INTO periods (season_id, period_no, status) "
                "VALUES (:sid, 1, 'settled'), (:sid, 2, 'drafting')"
            ),
            {"sid": sid},
        )
    body = app_client.get("/api/home").json()
    assert body["season"]["status"] == "score_public"
    assert body["new_feedback_open"] is False
    assert body["settled_periods"] == 1
    season_state = app_client.get("/api/season").json()
    assert season_state["period"]["period_no"] == 2
    assert season_state["period"]["status"] == "drafting"
