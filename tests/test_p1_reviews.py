"""P1-B tests: public-phase score disputes, appeals, player reports and
respondent statements, plus the shared vision extraction and audit services.

All data is synthetic; every test uses the isolated temp SQLite DB from
``tests/conftest.py``.  The vision model is always mocked (or left
unconfigured) — no network access and no real URLs/model names/keys.
"""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app import clock, db, session
from app.services import audit, vision

PASSWORD = "pw-123456"
DAY_MS = 24 * 60 * 60 * 1000
FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z
LOCK_FUTURE = "2026-01-10T00:00:00.000000+00:00"
LOCK_PAST = "2025-12-31T00:00:00.000000+00:00"

JPEG = b"\xff\xd8\xff\xe0" + b"JPEG-MARKER" + b"\x00" * 48
PNG = b"\x89PNG\r\n\x1a\n" + b"PNG-MARKER" + b"\x00" * 48
GIF = b"GIF89a" + b"\x00" * 32
MAX_IMAGE_BYTES = 2 * 1024 * 1024


# ---------------------------------------------------------------------------
# DB / auth helpers
# ---------------------------------------------------------------------------


def _rows(sql: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    with db.connect() as conn:
        return [dict(row) for row in conn.execute(text(sql), params or {}).mappings().all()]


def _scalar(sql: str, params: dict[str, Any] | None = None) -> Any:
    with db.connect() as conn:
        return conn.execute(text(sql), params or {}).scalar_one()


def _seed_season(
    *,
    status: str = "score_public",
    lock_at: str | None = LOCK_FUTURE,
    name: str = "S1",
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO seasons (name, status, score_lock_at) "
                    "VALUES (:name, :status, :lock_at) RETURNING id"
                ),
                {"name": name, "status": status, "lock_at": lock_at},
            ).scalar_one()
        )


def _seed_player(
    nickname: str,
    *,
    mmr: int = 5000,
    status: str = "registered",
    anonymized_at: str | None = None,
) -> tuple[int, str]:
    with db.write_connect() as conn:
        player_id = int(
            conn.execute(
                text(
                    "INSERT INTO players (nickname, mmr, status, anonymized_at) "
                    "VALUES (:nickname, :mmr, :status, :anonymized_at) RETURNING id"
                ),
                {
                    "nickname": nickname,
                    "mmr": mmr,
                    "status": status,
                    "anonymized_at": anonymized_at,
                },
            ).scalar_one()
        )
        token = session.issue_player_session(conn, player_id, now_ms=FIXED_NOW_MS)
    return player_id, token


def _seed_roster() -> dict[str, Any]:
    """Season in score_public plus 5 players (submitter, 4 targets)."""
    season_id = _seed_season()
    roster: dict[str, Any] = {"season_id": season_id}
    for key, nickname, mmr in (
        ("me", "提交者", 6000),
        ("target", "目标玩家", 5000),
        ("t2", "目标二", 5100),
        ("t3", "目标三", 5200),
        ("t4", "目标四", 5300),
    ):
        pid, token = _seed_player(nickname, mmr=mmr)
        roster[key] = pid
        roster[f"{key}_token"] = token
    return roster


def _auth(token: str) -> dict[str, str]:
    return {session.PLAYER_SESSION_COOKIE: token}


def _patch_vision(monkeypatch: pytest.MonkeyPatch, result: Any) -> list[tuple[bytes, str]]:
    calls: list[tuple[bytes, str]] = []

    def fake(image_bytes: bytes, mime: str):
        calls.append((image_bytes, mime))
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr("app.services.vision.extract_score", fake)
    return calls


def _submit_dispute(
    client,
    token: str,
    target_id: Any,
    *,
    image: bytes | None = JPEG,
    mime: str = "image/jpeg",
    filename: str = "shot.jpg",
    note: str | None = None,
):
    data: dict[str, str] = {}
    if target_id is not None:
        data["target_player_id"] = str(target_id)
    if note is not None:
        data["note"] = note
    files = {"image": (filename, image, mime)} if image is not None else None
    return client.post(
        "/api/score-disputes",
        data=data,
        files=files,
        cookies=_auth(token),
    )


def _appeal(
    client,
    token: str,
    dispute_id: Any,
    *,
    note: str | None = None,
    image: bytes | None = None,
    mime: str = "image/png",
    filename: str = "appeal.png",
):
    data: dict[str, str] = {}
    if note is not None:
        data["note"] = note
    files = {"image": (filename, image, mime)} if image is not None else None
    return client.post(
        f"/api/score-disputes/{dispute_id}/appeal",
        data=data,
        files=files,
        cookies=_auth(token),
    )


def _submit_report(
    client,
    token: str,
    target_id: Any,
    *,
    kind: str | None = "smurf",
    note: str | None = "疑似小号",
    image: bytes | None = None,
    mime: str = "image/jpeg",
    filename: str = "report.jpg",
):
    data: dict[str, str] = {}
    if target_id is not None:
        data["target_player_id"] = str(target_id)
    if kind is not None:
        data["kind"] = kind
    if note is not None:
        data["note"] = note
    files = {"image": (filename, image, mime)} if image is not None else None
    return client.post(
        "/api/player-reports",
        data=data,
        files=files,
        cookies=_auth(token),
    )


def _statement(
    client,
    token: str,
    report_id: Any,
    *,
    note: str | None = None,
    image: bytes | None = None,
    mime: str = "image/png",
    filename: str = "statement.png",
):
    data: dict[str, str] = {}
    if note is not None:
        data["note"] = note
    files = {"image": (filename, image, mime)} if image is not None else None
    return client.post(
        f"/api/player-reports/{report_id}/statement",
        data=data,
        files=files,
        cookies=_auth(token),
    )


def _configure_vision_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VISION_BASE_URL", "https://vision.test/v1")
    monkeypatch.setenv("VISION_MODEL", "test-vision-model")
    monkeypatch.setenv("VISION_API_KEY", "test-vision-key")


class _FakeResponse:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://vision.test/v1/chat/completions")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("bad status", request=request, response=response)

    def json(self) -> Any:
        return self._payload


def _chat_response(content: str) -> dict[str, Any]:
    return {"choices": [{"message": {"role": "assistant", "content": content}}]}


# ===========================================================================
# Vision service
# ===========================================================================


def test_vision_unconfigured_returns_none_without_network(monkeypatch):
    def _must_not_call(*_args, **_kwargs):
        raise AssertionError("vision must not perform network calls when unconfigured")

    monkeypatch.setattr(vision.httpx, "post", _must_not_call)
    assert vision.extract_score(JPEG, "image/jpeg") is None


def test_vision_success_posts_openai_compatible_payload(monkeypatch):
    _configure_vision_env(monkeypatch)
    captured: dict[str, Any] = {}

    def fake_post(url, *, json=None, headers=None, timeout=None):
        captured.update(url=url, json=json, headers=headers, timeout=timeout)
        return _FakeResponse(
            _chat_response('{"nickname": "玩家甲", "mmr": 5120, "confidence": 0.93}')
        )

    monkeypatch.setattr(vision.httpx, "post", fake_post)
    result = vision.extract_score(JPEG, "image/jpeg")
    assert result == {"nickname": "玩家甲", "mmr": 5120, "confidence": 0.93}
    assert set(result) == {"nickname", "mmr", "confidence"}
    assert captured["url"] == "https://vision.test/v1/chat/completions"
    assert captured["headers"]["Authorization"] == "Bearer test-vision-key"
    assert captured["json"]["model"] == "test-vision-model"
    assert captured["timeout"] == vision.VISION_TIMEOUT_SECONDS
    content = captured["json"]["messages"][0]["content"]
    image_part = [part for part in content if part.get("type") == "image_url"][0]
    assert image_part["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "test-vision-key" not in json.dumps(result)


def test_vision_parses_fenced_prose_and_parts_content(monkeypatch):
    _configure_vision_env(monkeypatch)
    cases = [
        ('```json\n{"nickname": "甲", "mmr": 5000, "confidence": 0.9}\n```', 0.9),
        ('这是结果： {"nickname": "甲", "mmr": 5000, "confidence": 1} 谢谢', 1.0),
    ]
    for content, expected_conf in cases:
        monkeypatch.setattr(
            vision.httpx, "post", lambda *a, content=content, **k: _FakeResponse(_chat_response(content))
        )
        assert vision.extract_score(JPEG, "image/jpeg") == {
            "nickname": "甲",
            "mmr": 5000,
            "confidence": expected_conf,
        }

    # Some compatible providers return content as a list of text parts.
    parts_payload = {
        "choices": [
            {
                "message": {
                    "content": [
                        {"type": "text", "text": '{"nickname": "乙", "mmr": 5120.0,'},
                        {"type": "text", "text": ' "confidence": 0.5}'},
                    ]
                }
            }
        ]
    }
    monkeypatch.setattr(vision.httpx, "post", lambda *a, **k: _FakeResponse(parts_payload))
    assert vision.extract_score(PNG, "image/png") == {
        "nickname": "乙",
        "mmr": 5120,
        "confidence": 0.5,
    }


@pytest.mark.parametrize(
    "content",
    [
        "not json at all",
        '{"nickname": 123, "mmr": 5000, "confidence": 0.9}',
        '{"nickname": "甲", "mmr": true, "confidence": 0.9}',
        '{"nickname": "甲", "mmr": 5000.5, "confidence": 0.9}',
        '{"nickname": "甲", "mmr": 5000, "confidence": 1.2}',
        '{"nickname": "甲", "mmr": 5000, "confidence": -0.1}',
        '{"nickname": "甲", "mmr": 5000, "confidence": "0.9"}',
        '{"nickname": "甲", "mmr": 5000, "confidence": null}',
        '{"nickname": "", "mmr": 5000, "confidence": 0.9}',
        '{"nickname": "甲", "mmr": "5000", "confidence": 0.9}',
        '{"nickname": "甲", "confidence": 0.9}',
    ],
)
def test_vision_invalid_outputs_return_none(monkeypatch, content):
    _configure_vision_env(monkeypatch)
    monkeypatch.setattr(
        vision.httpx, "post", lambda *a, **k: _FakeResponse(_chat_response(content))
    )
    assert vision.extract_score(JPEG, "image/jpeg") is None


def test_vision_transport_http_and_shape_errors_return_none(monkeypatch):
    _configure_vision_env(monkeypatch)
    assert vision.extract_score(JPEG, "image/gif") is None
    assert vision.extract_score(b"", "image/jpeg") is None

    def boom(*_a, **_k):
        raise httpx.ConnectTimeout("timeout")

    monkeypatch.setattr(vision.httpx, "post", boom)
    assert vision.extract_score(JPEG, "image/jpeg") is None

    monkeypatch.setattr(
        vision.httpx, "post", lambda *a, **k: _FakeResponse({"choices": []}, status_code=500)
    )
    assert vision.extract_score(JPEG, "image/jpeg") is None

    monkeypatch.setattr(
        vision.httpx, "post", lambda *a, **k: _FakeResponse({"unexpected": True})
    )
    assert vision.extract_score(JPEG, "image/jpeg") is None


# ===========================================================================
# Audit service
# ===========================================================================


def test_audit_write_and_list_roundtrip_and_redaction(app_client, fixed_clock, db_path):
    with db.write_connect() as conn:
        audit.write_audit(
            conn,
            "player",
            7,
            "demo_action",
            "score_dispute",
            42,
            {
                "note": "中文说明",
                "api_key": "dummy-key",
                "password": "secret",
                "image_bytes": b"\x01\x02",
                "nested": {"token": "abc", "items": [b"raw", 3]},
            },
        )
        audit.write_audit(conn, "system", None, "second_action")

    rows = _rows("SELECT * FROM audit_logs ORDER BY id")
    assert len(rows) == 2
    first, second = rows
    assert first["actor_type"] == "player"
    assert first["actor_id"] == 7
    assert first["action"] == "demo_action"
    assert first["target_type"] == "score_dispute"
    assert first["target_id"] == 42
    assert first["created_at"] == clock.db_now()
    payload = json.loads(first["payload"])
    assert payload["note"] == "中文说明"
    assert "dummy-key" not in first["payload"]
    assert "secret" not in first["payload"]
    assert "abc" not in first["payload"]
    assert "<binary redacted>" in first["payload"]
    assert "\\u" not in first["payload"]  # ensure_ascii=False
    assert second["payload"] is None
    assert second["actor_type"] == "system"

    with db.connect() as conn:
        listed = audit.list_audit(conn, limit=10)
        assert [row["action"] for row in listed] == ["second_action", "demo_action"]
        filtered = audit.list_audit(conn, action="demo_action", target_type="score_dispute")
        assert len(filtered) == 1
        assert filtered[0]["payload"]["note"] == "中文说明"
        assert audit.list_audit(conn, actor_type="ops") == []

    with pytest.raises(ValueError):
        with db.write_connect() as conn:
            audit.write_audit(conn, "intruder", None, "x")
    with pytest.raises(ValueError):
        with db.write_connect() as conn:
            audit.write_audit(conn, "system", None, "   ")


# ===========================================================================
# Auth, CSRF and period window guards
# ===========================================================================


def test_reviews_require_login_and_same_origin(app_client, fixed_clock):
    roster = _seed_roster()
    me_token = roster["me_token"]

    # Unauthenticated requests -> 401.
    assert app_client.post("/api/score-disputes").status_code == 401
    assert app_client.get("/api/score-disputes/mine").status_code == 401
    assert app_client.post("/api/score-disputes/1/appeal").status_code == 401
    assert app_client.post("/api/player-reports").status_code == 401
    assert app_client.get("/api/player-reports/mine").status_code == 401
    assert app_client.post("/api/player-reports/1/statement").status_code == 401

    evil = {"origin": "https://evil.invalid"}
    assert (
        app_client.post(
            "/api/score-disputes",
            data={"target_player_id": str(roster["target"])},
            files={"image": ("a.jpg", JPEG, "image/jpeg")},
            cookies=_auth(me_token),
            headers=evil,
        ).status_code
        == 403
    )
    assert (
        app_client.post(
            "/api/player-reports",
            data={
                "target_player_id": str(roster["target"]),
                "kind": "smurf",
                "note": "x",
            },
            cookies=_auth(me_token),
            headers=evil,
        ).status_code
        == 403
    )
    assert app_client.get("/api/score-disputes/mine", cookies=_auth(me_token)).status_code == 200
    assert app_client.get("/api/player-reports/mine", cookies=_auth(me_token)).status_code == 200
    assert _scalar("SELECT COUNT(*) FROM score_disputes") == 0
    assert _scalar("SELECT COUNT(*) FROM player_reports") == 0

    # Non-integer path ids -> 400 validation error from the global handler.
    bad_path = app_client.post(
        "/api/score-disputes/not-a-number/appeal", cookies=_auth(me_token)
    )
    assert bad_path.status_code == 400
    assert bad_path.json()["code"] == "validation_error"


@pytest.mark.parametrize("status", ["signup", "score_locked", "captain_vote"])
def test_reviews_reject_non_public_period(app_client, fixed_clock, status):
    season_id = _seed_season(status=status, lock_at=LOCK_FUTURE)
    me_id, me_token = _seed_player("提交者")
    target_id, _ = _seed_player("目标玩家")

    resp = _submit_dispute(app_client, me_token, target_id)
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"
    rep = _submit_report(app_client, me_token, target_id)
    assert rep.status_code == 409
    assert rep.json()["code"] == "state_conflict"

    # Row was not inserted and the season status was left untouched.
    assert _scalar("SELECT COUNT(*) FROM score_disputes") == 0
    assert _scalar("SELECT COUNT(*) FROM player_reports") == 0
    assert _scalar("SELECT status FROM seasons WHERE id=:id", {"id": season_id}) == status

    # GET /mine remains readable and shows nothing.
    mine = app_client.get("/api/score-disputes/mine", cookies=_auth(me_token))
    assert mine.status_code == 200 and mine.json() == {"items": []}


def test_past_score_lock_at_rejects_and_lazily_locks_season(app_client, fixed_clock, monkeypatch):
    season_id = _seed_season(status="score_public", lock_at=LOCK_PAST)
    me_id, me_token = _seed_player("提交者")
    target_id, _ = _seed_player("目标玩家")
    _patch_vision(monkeypatch, {"nickname": "目标玩家", "mmr": 5120, "confidence": 0.95})

    resp = _submit_dispute(app_client, me_token, target_id)
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"
    assert _scalar("SELECT status FROM seasons WHERE id=:id", {"id": season_id}) == "score_locked"
    assert _scalar("SELECT COUNT(*) FROM score_disputes") == 0
    lock_audits = _rows(
        "SELECT * FROM audit_logs WHERE action = 'score_lock_auto' AND target_id = :sid",
        {"sid": season_id},
    )
    assert len(lock_audits) == 1
    assert lock_audits[0]["actor_type"] == "system"

    # A second attempt does not write a duplicate audit row.
    assert _submit_dispute(app_client, me_token, target_id).status_code == 409
    assert (
        _scalar(
            "SELECT COUNT(*) FROM audit_logs WHERE action = 'score_lock_auto' AND target_id = :sid",
            {"sid": season_id},
        )
        == 1
    )


# ===========================================================================
# Score disputes
# ===========================================================================


def test_dispute_pending_confirm_stores_extraction_and_never_changes_mmr(
    app_client, fixed_clock, monkeypatch
):
    roster = _seed_roster()
    monkeypatch.setenv("VISION_MODEL", "test-vision-model")
    monkeypatch.setenv("VISION_API_KEY", "test-vision-key")
    extracted = {"nickname": "目标玩家", "mmr": 5120, "confidence": 0.95}
    calls = _patch_vision(monkeypatch, extracted)

    resp = _submit_dispute(
        app_client, roster["me_token"], roster["target"], image=JPEG, note="  分数  对不上  "
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "pending_confirm"
    assert body["extracted"] == extracted
    assert body["id"] > 0
    assert calls == [(JPEG, "image/jpeg")]

    row = _rows("SELECT * FROM score_disputes WHERE id = :id", {"id": body["id"]})[0]
    assert row["season_id"] == roster["season_id"]
    assert row["target_player_id"] == roster["target"]
    assert row["submitted_by"] == roster["me"]
    assert row["status"] == "pending_confirm"
    assert row["image_mime"] == "image/jpeg"
    assert row["image_bytes"] == JPEG
    assert row["note"] == "分数 对不上"
    assert json.loads(row["extracted"]) == extracted
    assert row["confidence"] == pytest.approx(0.95)
    assert row["model"] == "test-vision-model"
    assert row["appealed_at"] is None and row["resolved_at"] is None

    # MMR is only changed by ops confirmation — never by the dispute itself.
    assert _scalar("SELECT mmr FROM players WHERE id=:id", {"id": roster["target"]}) == 5000
    assert _scalar("SELECT COUNT(*) FROM players WHERE id=:id AND mmr != 5000", {"id": roster["target"]}) == 0

    audit_rows = _rows(
        "SELECT * FROM audit_logs WHERE action='score_dispute_submit' AND target_id=:id",
        {"id": body["id"]},
    )
    assert len(audit_rows) == 1
    assert audit_rows[0]["actor_type"] == "player"
    assert audit_rows[0]["actor_id"] == roster["me"]
    assert "test-vision-key" not in (audit_rows[0]["payload"] or "")


def test_dispute_auto_rejected_when_extracted_mmr_matches(app_client, fixed_clock, monkeypatch):
    roster = _seed_roster()
    _patch_vision(monkeypatch, {"nickname": "目标玩家", "mmr": 5000, "confidence": 0.99})
    resp = _submit_dispute(app_client, roster["me_token"], roster["target"], image=PNG, mime="image/png")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "auto_rejected"
    row = _rows("SELECT * FROM score_disputes WHERE id=:id", {"id": body["id"]})[0]
    assert row["status"] == "auto_rejected"
    assert row["image_mime"] == "image/png"
    assert row["image_bytes"] == PNG
    assert _scalar("SELECT mmr FROM players WHERE id=:id", {"id": roster["target"]}) == 5000


@pytest.mark.parametrize(
    ("label", "extracted", "expected"),
    [
        ("nickname_mismatch", {"nickname": "别人", "mmr": 5120, "confidence": 0.99}, "pending_manual"),
        ("low_confidence", {"nickname": "目标玩家", "mmr": 5120, "confidence": 0.79}, "pending_manual"),
        ("low_confidence_even_same_mmr", {"nickname": "目标玩家", "mmr": 5000, "confidence": 0.79}, "pending_manual"),
        ("threshold_boundary_passes", {"nickname": "目标玩家", "mmr": 5120, "confidence": 0.8}, "pending_confirm"),
        ("vision_none", None, "pending_manual"),
    ],
)
def test_dispute_classification_matrix(app_client, fixed_clock, monkeypatch, label, extracted, expected):
    roster = _seed_roster()
    _patch_vision(monkeypatch, extracted)
    resp = _submit_dispute(app_client, roster["me_token"], roster["target"])
    assert resp.status_code == 200, label
    assert resp.json()["status"] == expected, label
    assert resp.json()["extracted"] == extracted


def test_dispute_vision_unconfigured_routes_to_pending_manual(app_client, fixed_clock, monkeypatch):
    roster = _seed_roster()

    def _must_not_call(*_a, **_k):
        raise AssertionError("no network call expected when VISION_* is unset")

    monkeypatch.setattr(vision.httpx, "post", _must_not_call)
    resp = _submit_dispute(app_client, roster["me_token"], roster["target"])
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "pending_manual"
    assert body["extracted"] is None
    row = _rows("SELECT * FROM score_disputes WHERE id=:id", {"id": body["id"]})[0]
    assert row["status"] == "pending_manual"
    assert row["extracted"] is None
    assert row["confidence"] is None
    assert row["model"] is None
    assert row["image_bytes"] == JPEG


def test_dispute_input_validation(app_client, fixed_clock, monkeypatch):
    roster = _seed_roster()
    _patch_vision(monkeypatch, {"nickname": "目标玩家", "mmr": 5120, "confidence": 0.95})
    token = roster["me_token"]

    # Cannot dispute self -> 400.
    self_resp = _submit_dispute(app_client, token, roster["me"])
    assert self_resp.status_code == 400 and self_resp.json()["code"] == "validation_error"
    # Missing / malformed / unknown / ineligible targets -> 400.
    assert _submit_dispute(app_client, token, None).status_code == 400
    assert _submit_dispute(app_client, token, "abc").status_code == 400
    assert _submit_dispute(app_client, token, 999999).status_code == 400
    withdrawn_id, _ = _seed_player("已退赛", status="withdrawn")
    assert _submit_dispute(app_client, token, withdrawn_id).status_code == 400
    anon_id, _ = _seed_player("已匿名", anonymized_at="2026-01-01T00:00:00.000000+00:00")
    assert _submit_dispute(app_client, token, anon_id).status_code == 400

    # Image validation: missing, empty, non-image magic, gif, oversized -> 400/413.
    missing = _submit_dispute(app_client, token, roster["target"], image=None)
    assert missing.status_code == 400
    assert _submit_dispute(app_client, token, roster["target"], image=b"").status_code == 400
    assert _submit_dispute(app_client, token, roster["target"], image=b"not an image").status_code == 400
    assert _submit_dispute(app_client, token, roster["target"], image=GIF, mime="image/gif").status_code == 400
    oversized = JPEG + b"\x00" * (MAX_IMAGE_BYTES - len(JPEG) + 1)
    too_big = _submit_dispute(app_client, token, roster["target"], image=oversized)
    assert too_big.status_code == 413
    assert too_big.json()["code"] == "payload_too_large"
    # Nothing above was inserted.
    assert _scalar("SELECT COUNT(*) FROM score_disputes") == 0

    # Note length limit (200 chars after whitespace cleaning).
    long_note = _submit_dispute(app_client, token, roster["target"], note="字" * 201)
    assert long_note.status_code == 400
    exact_note = _submit_dispute(app_client, token, roster["target"], note="字" * 200)
    assert exact_note.status_code == 200
    assert _scalar("SELECT note FROM score_disputes") == "字" * 200

    # Exactly 2MB is accepted.
    exact = JPEG + b"\x00" * (MAX_IMAGE_BYTES - len(JPEG))
    assert len(exact) == MAX_IMAGE_BYTES
    resp_2mb = _submit_dispute(app_client, token, roster["t2"], image=exact)
    assert resp_2mb.status_code == 200


def test_dispute_daily_limit_and_same_target_same_day(app_client, fixed_clock, monkeypatch):
    roster = _seed_roster()
    _patch_vision(monkeypatch, {"nickname": "目标玩家", "mmr": 5120, "confidence": 0.95})
    # Nickname must match the target; give each target the same nickname is impossible
    # (UNIQUE), so use a fake that echoes the target nickname from the call order.
    targets = [roster["target"], roster["t2"], roster["t3"], roster["t4"]]
    nicknames = {
        roster["target"]: "目标玩家",
        roster["t2"]: "目标二",
        roster["t3"]: "目标三",
        roster["t4"]: "目标四",
    }
    current: dict[str, int] = {"target_id": targets[0]}

    def fake(image_bytes: bytes, mime: str):
        return {"nickname": nicknames[current["target_id"]], "mmr": 9999, "confidence": 0.95}

    monkeypatch.setattr("app.services.vision.extract_score", fake)
    token = roster["me_token"]

    for target in targets[:3]:
        current["target_id"] = target
        resp = _submit_dispute(app_client, token, target)
        assert resp.status_code == 200, target
    assert _scalar("SELECT COUNT(*) FROM score_disputes") == 3

    # 4th distinct target on the same day -> 429.
    current["target_id"] = targets[3]
    fourth = _submit_dispute(app_client, token, targets[3])
    assert fourth.status_code == 429
    assert fourth.json()["code"] == "rate_limited"
    assert _scalar("SELECT COUNT(*) FROM score_disputes") == 3

    # Same target twice on the same day -> 429 (even from another submitter? no: per submitter).
    fixed_clock.advance(DAY_MS)
    current["target_id"] = targets[0]
    first_next_day = _submit_dispute(app_client, token, targets[0])
    assert first_next_day.status_code == 200
    duplicate = _submit_dispute(app_client, token, targets[0])
    assert duplicate.status_code == 429
    assert duplicate.json()["code"] == "rate_limited"
    assert _scalar("SELECT COUNT(*) FROM score_disputes") == 4

    # Another submitter may still target the same player on the same day.
    other_pid, other_token = _seed_player("另一位", mmr=5500)
    current["target_id"] = targets[0]
    other = _submit_dispute(app_client, other_token, targets[0])
    assert other.status_code == 200

    # Next day the quota resets and same-target is accepted again.
    fixed_clock.advance(DAY_MS)
    current["target_id"] = targets[0]
    assert _submit_dispute(app_client, token, targets[0]).status_code == 200


def test_dispute_mine_only_own_and_privacy(app_client, fixed_clock, monkeypatch):
    roster = _seed_roster()
    extracted = {"nickname": "目标玩家", "mmr": 5120, "confidence": 0.91}
    _patch_vision(monkeypatch, extracted)
    token = roster["me_token"]

    first = _submit_dispute(app_client, token, roster["target"], note="我的备注")
    assert first.status_code == 200
    second = _submit_dispute(app_client, roster["t2_token"], roster["t3"])
    assert second.status_code == 200

    mine = app_client.get("/api/score-disputes/mine", cookies=_auth(token))
    assert mine.status_code == 200
    body = mine.json()
    assert [item["id"] for item in body["items"]] == [first.json()["id"]]
    item = body["items"][0]
    assert item["target_player_id"] == roster["target"]
    assert item["target_nickname"] == "目标玩家"
    assert item["status"] == "pending_confirm"
    assert item["note"] == "我的备注"
    assert item["extracted"] == extracted
    assert "image_bytes" not in item and "image_mime" not in item
    assert "JPEG-MARKER" not in mine.text

    # Target (who did not submit anything) sees nothing in "mine".
    target_mine = app_client.get("/api/score-disputes/mine", cookies=_auth(roster["target_token"]))
    assert target_mine.json() == {"items": []}
    # Second submitter sees only their own submission.
    other_mine = app_client.get("/api/score-disputes/mine", cookies=_auth(roster["t2_token"]))
    assert [i["id"] for i in other_mine.json()["items"]] == [second.json()["id"]]


# ===========================================================================
# Appeals
# ===========================================================================


def test_dispute_appeal_once_flow_and_privacy(app_client, fixed_clock, monkeypatch):
    roster = _seed_roster()
    _patch_vision(monkeypatch, {"nickname": "目标玩家", "mmr": 5120, "confidence": 0.95})
    created = _submit_dispute(app_client, roster["me_token"], roster["target"])
    dispute_id = created.json()["id"]

    # Non-target cannot appeal -> 409 (dev-plan: 409 非本人).
    non_owner = _appeal(app_client, roster["me_token"], dispute_id, note="我不是本人")
    assert non_owner.status_code == 409
    assert non_owner.json()["code"] == "state_conflict"
    stranger = _appeal(app_client, roster["t2_token"], dispute_id, note="也不是我")
    assert stranger.status_code == 409
    assert _scalar("SELECT status FROM score_disputes WHERE id=:id", {"id": dispute_id}) == "pending_confirm"

    # Target appeals with note + png image -> appealed.
    appealed = _appeal(
        app_client,
        roster["target_token"],
        dispute_id,
        note="  我这是主号  截图如下  ",
        image=PNG,
    )
    assert appealed.status_code == 200
    assert appealed.json()["status"] == "appealed"
    assert "submitted_by" not in appealed.json()
    row = _rows("SELECT * FROM score_disputes WHERE id=:id", {"id": dispute_id})[0]
    assert row["status"] == "appealed"
    assert row["appeal_note"] == "我这是主号 截图如下"
    assert row["appeal_image_mime"] == "image/png"
    assert row["appeal_image_bytes"] == PNG
    assert row["appealed_at"] is not None
    # Original dispute data untouched and MMR still unchanged.
    assert row["image_bytes"] == JPEG
    assert _scalar("SELECT mmr FROM players WHERE id=:id", {"id": roster["target"]}) == 5000
    audit_rows = _rows(
        "SELECT * FROM audit_logs WHERE action='score_dispute_appeal' AND target_id=:id",
        {"id": dispute_id},
    )
    assert len(audit_rows) == 1
    assert audit_rows[0]["actor_id"] == roster["target"]

    # Second appeal -> 409 and does not overwrite the first appeal.
    again = _appeal(app_client, roster["target_token"], dispute_id, note="再申诉一次", image=JPEG)
    assert again.status_code == 409
    row_after = _rows("SELECT * FROM score_disputes WHERE id=:id", {"id": dispute_id})[0]
    assert row_after["appeal_note"] == "我这是主号 截图如下"
    assert row_after["appeal_image_bytes"] == PNG

    # Submitter's "mine" reflects status but does not expose the target's appeal note/image.
    mine = app_client.get("/api/score-disputes/mine", cookies=_auth(roster["me_token"]))
    assert mine.status_code == 200
    assert mine.json()["items"][0]["status"] == "appealed"
    assert "我这是主号" not in mine.text
    assert "appeal_note" not in mine.json()["items"][0]
    assert "appeal_image" not in mine.json()["items"][0]
    assert "PNG-MARKER" not in mine.text


def test_dispute_appeal_guards_and_validation(app_client, fixed_clock, monkeypatch):
    roster = _seed_roster()
    _patch_vision(monkeypatch, {"nickname": "目标玩家", "mmr": 5120, "confidence": 0.95})
    token = roster["target_token"]

    # Missing dispute -> 404.
    assert _appeal(app_client, token, 999999).status_code == 404

    # Each fresh dispute needs a distinct target-day slot for submitter, so use separate days.
    created = _submit_dispute(app_client, roster["me_token"], roster["target"])
    dispute_id = created.json()["id"]

    # Optional image/note may both be omitted.
    empty_ok = _submit_dispute(app_client, roster["t2_token"], roster["t3"])
    # Make this one pending_manual then appeal with no body at all.
    assert _appeal(app_client, roster["t3_token"], empty_ok.json()["id"]).status_code == 200

    # Bad image / oversized image are rejected before state change.
    assert _appeal(app_client, token, dispute_id, image=b"nope").status_code == 400
    assert _appeal(app_client, token, dispute_id, image=GIF, mime="image/gif").status_code == 400
    too_big = PNG + b"\x00" * (MAX_IMAGE_BYTES - len(PNG) + 1)
    over = _appeal(app_client, token, dispute_id, image=too_big)
    assert over.status_code == 413 and over.json()["code"] == "payload_too_large"
    assert _appeal(app_client, token, dispute_id, note="x" * 201).status_code == 400
    assert _scalar("SELECT status FROM score_disputes WHERE id=:id", {"id": dispute_id}) == "pending_confirm"

    # auto_rejected disputes cannot be appealed.
    monkeypatch.setattr(
        "app.services.vision.extract_score",
        lambda image_bytes, mime: {"nickname": "目标二", "mmr": 5100, "confidence": 0.99},
    )
    auto = _submit_dispute(app_client, roster["me_token"], roster["t2"])
    assert auto.json()["status"] == "auto_rejected"
    auto_appeal = _appeal(app_client, roster["t2_token"], auto.json()["id"])
    assert auto_appeal.status_code == 409

    # Resolved disputes cannot be appealed.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE score_disputes SET status='resolved_correct' WHERE id=:id"),
            {"id": dispute_id},
        )
    assert _appeal(app_client, token, dispute_id, note="晚了").status_code == 409

    # Once the public window has ended, appeal -> 409 and does not mutate.
    pending = _submit_dispute(app_client, roster["me_token"], roster["t4"])
    pending_id = pending.json()["id"]
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET score_lock_at = :past WHERE id = :sid"),
            {"past": LOCK_PAST, "sid": roster["season_id"]},
        )
    locked = _appeal(app_client, roster["t4_token"], pending_id, note="锁后申诉")
    assert locked.status_code == 409
    row = _rows("SELECT status, appeal_note, appealed_at FROM score_disputes WHERE id=:id", {"id": pending_id})[0]
    assert row["status"] in ("pending_confirm", "pending_manual")
    assert row["appeal_note"] is None and row["appealed_at"] is None
    assert _scalar("SELECT status FROM seasons WHERE id=:sid", {"sid": roster["season_id"]}) == "score_locked"


# ===========================================================================
# Player reports
# ===========================================================================


def test_report_happy_path_never_calls_vision(app_client, fixed_clock, monkeypatch):
    roster = _seed_roster()

    def _must_not_call(*_a, **_k):
        raise AssertionError("player reports must not invoke the vision model")

    monkeypatch.setattr("app.services.vision.extract_score", _must_not_call)
    token = roster["me_token"]

    resp = _submit_report(app_client, token, roster["target"], kind="smurf", note="  疑似小号  ", image=PNG, mime="image/png", filename="r.png")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "pending_manual"
    assert body["id"] > 0

    row = _rows("SELECT * FROM player_reports WHERE id=:id", {"id": body["id"]})[0]
    assert row["season_id"] == roster["season_id"]
    assert row["target_player_id"] == roster["target"]
    assert row["submitted_by"] == roster["me"]
    assert row["kind"] == "smurf"
    assert row["note"] == "疑似小号"
    assert row["image_mime"] == "image/png"
    assert row["image_bytes"] == PNG
    assert row["status"] == "pending_manual"
    assert row["statement_note"] is None and row["stated_at"] is None

    audit_rows = _rows(
        "SELECT * FROM audit_logs WHERE action='player_report_submit' AND target_id=:id",
        {"id": body["id"]},
    )
    assert len(audit_rows) == 1 and audit_rows[0]["actor_id"] == roster["me"]

    # All three kinds accepted; image is optional.
    for kind, target in (("impersonation", roster["t2"]), ("other", roster["t3"])):
        r = _submit_report(app_client, token, target, kind=kind, note=f"{kind} 说明")
        assert r.status_code == 200
        assert r.json()["status"] == "pending_manual"
        saved = _rows("SELECT * FROM player_reports WHERE id=:id", {"id": r.json()["id"]})[0]
        assert saved["kind"] == kind
        assert saved["image_mime"] is None and saved["image_bytes"] is None


def test_report_input_validation(app_client, fixed_clock):
    roster = _seed_roster()
    token = roster["me_token"]

    self_resp = _submit_report(app_client, token, roster["me"], note="举报自己")
    assert self_resp.status_code == 400 and self_resp.json()["code"] == "validation_error"
    assert _submit_report(app_client, token, roster["target"], kind="cheater", note="x").status_code == 400
    assert _submit_report(app_client, token, roster["target"], kind=None, note="x").status_code == 400
    assert _submit_report(app_client, token, roster["target"], note=None).status_code == 400
    assert _submit_report(app_client, token, roster["target"], note="   ").status_code == 400
    assert _submit_report(app_client, token, roster["target"], note="字" * 201).status_code == 400
    assert _submit_report(app_client, token, None, note="x").status_code == 400
    assert _submit_report(app_client, token, 999999, note="x").status_code == 400
    bad_img = _submit_report(app_client, token, roster["target"], note="x", image=b"plain text")
    assert bad_img.status_code == 400
    oversized = JPEG + b"\x00" * (MAX_IMAGE_BYTES - len(JPEG) + 1)
    over = _submit_report(app_client, token, roster["target"], note="x", image=oversized)
    assert over.status_code == 413 and over.json()["code"] == "payload_too_large"
    assert _scalar("SELECT COUNT(*) FROM player_reports") == 0

    # Exactly 200 chars is accepted.
    ok = _submit_report(app_client, token, roster["target"], note="字" * 200)
    assert ok.status_code == 200
    assert _scalar("SELECT note FROM player_reports") == "字" * 200


def test_report_daily_limit_and_same_target_same_day(app_client, fixed_clock):
    roster = _seed_roster()
    targets = [roster["target"], roster["t2"], roster["t3"], roster["t4"]]
    token = roster["me_token"]

    for target in targets[:3]:
        assert _submit_report(app_client, token, target, note="ok").status_code == 200
    fourth = _submit_report(app_client, token, targets[3], note="超额")
    assert fourth.status_code == 429 and fourth.json()["code"] == "rate_limited"
    assert _scalar("SELECT COUNT(*) FROM player_reports") == 3

    fixed_clock.advance(DAY_MS)
    assert _submit_report(app_client, token, targets[0], note="新一天第一条").status_code == 200
    dup = _submit_report(app_client, token, targets[0], note="同日同目标第二条")
    assert dup.status_code == 429 and dup.json()["code"] == "rate_limited"
    assert _scalar("SELECT COUNT(*) FROM player_reports") == 4

    # Other submitters are unaffected by this submitter's quota.
    _, other_token = _seed_player("另一位举报者")
    assert _submit_report(app_client, other_token, targets[0], note="他人举报").status_code == 200

    fixed_clock.advance(DAY_MS)
    assert _submit_report(app_client, token, targets[0], note="次日同目标").status_code == 200


def test_report_mine_only_own_and_does_not_leak_against_me(app_client, fixed_clock):
    roster = _seed_roster()
    mine_resp = _submit_report(
        app_client, roster["me_token"], roster["target"], kind="impersonation", note="我的举报说明"
    )
    assert mine_resp.status_code == 200
    other_resp = _submit_report(
        app_client, roster["t2_token"], roster["t3"], kind="other", note="别人的举报"
    )
    assert other_resp.status_code == 200

    mine = app_client.get("/api/player-reports/mine", cookies=_auth(roster["me_token"]))
    assert mine.status_code == 200
    items = mine.json()["items"]
    assert [item["id"] for item in items] == [mine_resp.json()["id"]]
    item = items[0]
    assert item["target_player_id"] == roster["target"]
    assert item["target_nickname"] == "目标玩家"
    assert item["kind"] == "impersonation"
    assert item["note"] == "我的举报说明"
    assert item["status"] == "pending_manual"
    assert "image_bytes" not in item
    assert "statement_note" not in item and "statement_image" not in item

    # The reported player's "mine" shows nothing (does not leak reports against them).
    target_mine = app_client.get("/api/player-reports/mine", cookies=_auth(roster["target_token"]))
    assert target_mine.json() == {"items": []}
    # Another submitter sees only their own report.
    other_mine = app_client.get("/api/player-reports/mine", cookies=_auth(roster["t2_token"]))
    assert [i["id"] for i in other_mine.json()["items"]] == [other_resp.json()["id"]]


# ===========================================================================
# Statements
# ===========================================================================


def test_report_statement_once_and_privacy(app_client, fixed_clock):
    roster = _seed_roster()
    created = _submit_report(
        app_client, roster["me_token"], roster["target"], kind="smurf", note="举报说明"
    )
    report_id = created.json()["id"]

    # Reporter and unrelated player cannot submit a statement -> 409 (409 非本人).
    for wrong_token in (roster["me_token"], roster["t2_token"]):
        resp = _statement(app_client, wrong_token, report_id, note="不是我")
        assert resp.status_code == 409
        assert resp.json()["code"] == "state_conflict"

    # Reported player submits note + image once.
    stmt = _statement(
        app_client,
        roster["target_token"],
        report_id,
        note="  这是我的主号说明  ",
        image=PNG,
    )
    assert stmt.status_code == 200
    body = stmt.json()
    assert body["status"] == "pending_manual"
    assert body["id"] == report_id
    assert set(body) == {"ok", "id", "status", "stated_at"}
    assert "submitted_by" not in stmt.text
    assert "举报说明" not in stmt.text

    row = _rows("SELECT * FROM player_reports WHERE id=:id", {"id": report_id})[0]
    assert row["status"] == "pending_manual"
    assert row["statement_note"] == "这是我的主号说明"
    assert row["statement_image_mime"] == "image/png"
    assert row["statement_image_bytes"] == PNG
    assert row["stated_at"] is not None
    audit_rows = _rows(
        "SELECT * FROM audit_logs WHERE action='player_report_statement' AND target_id=:id",
        {"id": report_id},
    )
    assert len(audit_rows) == 1
    assert audit_rows[0]["actor_id"] == roster["target"]
    assert str(roster["me"]) not in (audit_rows[0]["payload"] or "")

    # Second statement -> 409 and first statement is preserved.
    again = _statement(app_client, roster["target_token"], report_id, note="改口", image=JPEG)
    assert again.status_code == 409
    row2 = _rows("SELECT * FROM player_reports WHERE id=:id", {"id": report_id})[0]
    assert row2["statement_note"] == "这是我的主号说明"
    assert row2["statement_image_bytes"] == PNG

    # Reporter's "mine" never exposes the respondent's statement.
    mine = app_client.get("/api/player-reports/mine", cookies=_auth(roster["me_token"]))
    assert "这是我的主号说明" not in mine.text
    assert "PNG-MARKER" not in mine.text
    assert "statement_note" not in mine.json()["items"][0]

    # The scoreboard's my_reports view must match /mine (no statement text).
    board = app_client.get("/api/scoreboard", cookies=_auth(roster["me_token"]))
    assert board.status_code == 200
    assert "这是我的主号说明" not in board.text
    assert "statement_note" not in board.text
    board_item = next(
        item for item in board.json()["my_reports"] if item["report_id"] == report_id
    )
    assert "statement_note" not in board_item
    assert "stated_at" not in board_item


def test_report_statement_guards_and_validation(app_client, fixed_clock):
    roster = _seed_roster()
    token = roster["target_token"]

    assert _statement(app_client, token, 999999, note="不存在").status_code == 404

    created = _submit_report(app_client, roster["me_token"], roster["target"], note="举报")
    report_id = created.json()["id"]

    assert _statement(app_client, token, report_id, image=b"bad").status_code == 400
    assert _statement(app_client, token, report_id, image=GIF, mime="image/gif").status_code == 400
    oversized = PNG + b"\x00" * (MAX_IMAGE_BYTES - len(PNG) + 1)
    over = _statement(app_client, token, report_id, image=oversized)
    assert over.status_code == 413 and over.json()["code"] == "payload_too_large"
    assert _statement(app_client, token, report_id, note="x" * 201).status_code == 400
    row = _rows("SELECT stated_at FROM player_reports WHERE id=:id", {"id": report_id})[0]
    assert row["stated_at"] is None

    # Note/image are optional; empty statement is allowed once.
    empty_stmt = _statement(app_client, token, report_id)
    assert empty_stmt.status_code == 200
    row = _rows("SELECT * FROM player_reports WHERE id=:id", {"id": report_id})[0]
    assert row["stated_at"] is not None
    assert row["statement_note"] is None and row["statement_image_bytes"] is None

    # A resolved report cannot be stated.
    second = _submit_report(app_client, roster["me_token"], roster["t2"], note="第二条举报")
    second_id = second.json()["id"]
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE player_reports SET status='resolved_upheld' WHERE id=:id"),
            {"id": second_id},
        )
    resolved_stmt = _statement(app_client, roster["t2_token"], second_id, note="裁决后说明")
    assert resolved_stmt.status_code == 409

    # After the public window closes, statements are rejected.
    third = _submit_report(app_client, roster["me_token"], roster["t3"], note="第三条举报")
    third_id = third.json()["id"]
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET score_lock_at = :past WHERE id = :sid"),
            {"past": LOCK_PAST, "sid": roster["season_id"]},
        )
    locked_stmt = _statement(app_client, roster["t3_token"], third_id, note="锁后说明")
    assert locked_stmt.status_code == 409
    row3 = _rows("SELECT stated_at FROM player_reports WHERE id=:id", {"id": third_id})[0]
    assert row3["stated_at"] is None


# ===========================================================================
# Session sliding renewal on write endpoints
# ===========================================================================


def test_review_write_endpoints_renew_session_when_ttl_under_3_days(app_client, fixed_clock):
    roster = _seed_roster()
    now_sec = FIXED_NOW_MS // 1000
    near_expiry = now_sec + 2 * 24 * 60 * 60
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE player_sessions SET expires_at = :exp WHERE player_id = :pid"),
            {"exp": near_expiry, "pid": roster["me"]},
        )

    resp = _submit_report(app_client, roster["me_token"], roster["target"], note="续期测试")
    assert resp.status_code == 200
    assert resp.cookies.get(session.PLAYER_SESSION_COOKIE) == roster["me_token"]
    expires = _scalar(
        "SELECT expires_at FROM player_sessions WHERE player_id = :pid",
        {"pid": roster["me"]},
    )
    assert expires == now_sec + session.PLAYER_SESSION_TTL_SECONDS

    # Read-only GET /mine never writes/renews.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE player_sessions SET expires_at = :exp WHERE player_id = :pid"),
            {"exp": near_expiry, "pid": roster["me"]},
        )
    read = app_client.get("/api/player-reports/mine", cookies=_auth(roster["me_token"]))
    assert read.status_code == 200
    assert read.cookies.get(session.PLAYER_SESSION_COOKIE) is None
    assert (
        _scalar(
            "SELECT expires_at FROM player_sessions WHERE player_id = :pid",
            {"pid": roster["me"]},
        )
        == near_expiry
    )


def test_new_feedback_cutoff_after_lock_extension_keeps_existing_flows(
    app_client, fixed_clock, monkeypatch
):
    roster = _seed_roster()
    # Close was >24h ago; score_lock_at was extended by ops, so the public
    # window is still open but new submissions must be rejected.
    closed_at = "2025-12-30T00:00:00.000000+00:00"
    extended_lock = "2026-01-01T00:30:00.000000+00:00"  # fixed now = 2026-01-01T00:00:00Z
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE seasons SET registration_closed_at = :closed, "
                "       score_lock_at = :lock WHERE id = :sid"
            ),
            {"closed": closed_at, "lock": extended_lock, "sid": roster["season_id"]},
        )

    monkeypatch.setattr(
        "app.services.vision.extract_score",
        lambda *_a, **_k: {"nickname": "目标玩家", "mmr": 5000, "confidence": 0.9},
    )
    dispute = _submit_dispute(app_client, roster["me_token"], roster["target"])
    assert dispute.status_code == 409
    assert dispute.json()["code"] == "state_conflict"
    assert "只处理已提交" in dispute.json()["detail"]

    report = _submit_report(app_client, roster["me_token"], roster["target"], note="新举报")
    assert report.status_code == 409
    assert report.json()["code"] == "state_conflict"
    assert "只处理已提交" in report.json()["detail"]

    board = app_client.get("/api/scoreboard").json()
    assert board["score_public"] is True
    assert board["new_feedback_open"] is False

    # Existing rows can still be appealed/answered until the extended lock.
    with db.write_connect() as conn:
        dispute_id = int(
            conn.execute(
                text(
                    "INSERT INTO score_disputes "
                    "  (season_id, target_player_id, submitted_by, image_mime, image_bytes, "
                    "   status, created_at) "
                    "VALUES (:sid, :target, :by, 'image/png', :img, 'pending_confirm', :now) "
                    "RETURNING id"
                ),
                {
                    "sid": roster["season_id"],
                    "target": roster["target"],
                    "by": roster["me"],
                    "img": PNG,
                    "now": clock.db_now(),
                },
            ).scalar_one()
        )
        report_id = int(
            conn.execute(
                text(
                    "INSERT INTO player_reports "
                    "  (season_id, target_player_id, submitted_by, kind, note, status, created_at) "
                    "VALUES (:sid, :target, :by, 'smurf', '旧举报', 'pending_manual', :now) "
                    "RETURNING id"
                ),
                {
                    "sid": roster["season_id"],
                    "target": roster["target"],
                    "by": roster["me"],
                    "now": clock.db_now(),
                },
            ).scalar_one()
        )

    appeal = _appeal(app_client, roster["target_token"], dispute_id, note="申诉")
    assert appeal.status_code == 200
    assert appeal.json()["status"] == "appealed"
    statement = _statement(app_client, roster["target_token"], report_id, note="说明")
    assert statement.status_code == 200
    assert statement.json()["status"] == "pending_manual"
