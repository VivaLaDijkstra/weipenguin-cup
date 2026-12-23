"""Shared pytest fixtures for the Weipenguin Cup S1 test suite.

Every test gets an isolated temporary SQLite database via ``DB_PATH``; tests
must never touch the database under the repository.  Helpers for clock, RNG
and the FastAPI client import app modules lazily and skip cleanly when the
corresponding module has not been created yet.
"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

FIXED_NOW_MS = 1_767_225_600_000  # 2026-01-01T00:00:00Z
FIXED_RNG_SEED = 20260101

# Environment variables the app reads; clear them so the host environment does
# not leak real values into tests.
_APP_ENV_VARS = (
    "DATABASE_URL",
    "FISH_API_KEY",
    "FISH_BASE_URL",
    "FISH_MODEL",
    "FISH_DAILY_LIMIT",
    "FISH_PROVIDER",
    "FISH_RESPONSES_BASE_URL",
    "FISH_RESPONSES_MODEL",
    "VISION_API_KEY",
    "VISION_BASE_URL",
    "VISION_MODEL",
    "OPS_PASSWORD",
    "INVITE_CODE",
    "APP_FAKE_NOW_MS",
)


def _optional_module(name: str) -> Any | None:
    try:
        return importlib.import_module(name)
    except Exception:
        return None


def _reset_db_engine() -> None:
    db = _optional_module("app.db")
    reset = getattr(db, "reset_engine", None) if db is not None else None
    if callable(reset):
        reset()


def _reset_test_hooks() -> None:
    clock = _optional_module("app.clock")
    reset_clock = getattr(clock, "reset_clock_for_tests", None) if clock is not None else None
    if callable(reset_clock):
        reset_clock()
    rng = _optional_module("app.rng")
    reset_rng = getattr(rng, "reset_rng_for_tests", None) if rng is not None else None
    if callable(reset_rng):
        reset_rng()


@pytest.fixture(autouse=True)
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Point the app at a fresh temp SQLite DB and reset test hooks per test."""
    db_file = tmp_path / "test.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    for name in _APP_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    _reset_test_hooks()
    _reset_db_engine()
    try:
        yield db_file
    finally:
        _reset_test_hooks()
        _reset_db_engine()


@pytest.fixture
def db_path(isolated_env: Path) -> Path:
    """Path to the per-test temporary SQLite database (also exported as DB_PATH)."""
    assert os.environ["DB_PATH"] == str(isolated_env)
    return isolated_env


class FixedClock:
    """Small controller around ``app.clock`` test injection helpers."""

    def __init__(self, module: Any, now_ms: int) -> None:
        self._module = module
        self._now_ms = int(now_ms)
        module.set_now_ms_for_tests(self._now_ms)

    @property
    def now_ms(self) -> int:
        return self._now_ms

    def set(self, ms: int) -> None:
        self._now_ms = int(ms)
        self._module.set_now_ms_for_tests(self._now_ms)

    def advance(self, delta_ms: int) -> None:
        self.set(self._now_ms + int(delta_ms))

    def reset(self) -> None:
        self._module.reset_clock_for_tests()


@pytest.fixture
def fixed_clock():
    """Freeze ``app.clock`` at FIXED_NOW_MS; supports set()/advance()."""
    clock = pytest.importorskip("app.clock")
    if not callable(getattr(clock, "set_now_ms_for_tests", None)):
        pytest.skip("app.clock 尚未提供测试时钟注入接口")
    controller = FixedClock(clock, FIXED_NOW_MS)
    try:
        yield controller
    finally:
        clock.reset_clock_for_tests()


@pytest.fixture
def fixed_rng():
    """Seed ``app.rng`` deterministically for the duration of the test."""
    rng = pytest.importorskip("app.rng")
    if not callable(getattr(rng, "set_seed_for_tests", None)):
        pytest.skip("app.rng 尚未提供测试随机源注入接口")
    rng.set_seed_for_tests(FIXED_RNG_SEED)
    try:
        yield rng
    finally:
        rng.reset_rng_for_tests()


@pytest.fixture
def app_client(isolated_env: Path):
    """FastAPI TestClient bound to the per-test SQLite DB; skips if app absent."""
    db_mod = pytest.importorskip("app.db")
    main_mod = pytest.importorskip("app.main")

    init_db = getattr(db_mod, "init_db", None)
    if callable(init_db):
        init_db()

    app_obj = getattr(main_mod, "app", None)
    if app_obj is None:
        factory = getattr(main_mod, "create_app", None)
        if callable(factory):
            app_obj = factory()
    if app_obj is None:
        pytest.skip("app.main 未导出 app / create_app")

    from fastapi.testclient import TestClient

    with TestClient(app_obj) as client:
        yield client


@pytest.fixture
def client(app_client):
    """Alias for :func:`app_client`."""
    return app_client
