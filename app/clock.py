"""Server clock helpers.

Business time comes from this module only:

- ``now_ms()`` — epoch milliseconds (integer) for draft countdowns / ``*_ms`` columns.
- ``db_now()`` — UTC ISO8601 string for DB TEXT timestamp columns, always
  ``YYYY-MM-DDTHH:MM:SS.ffffff+00:00`` so lexicographic SQL comparisons are valid.

Tests can freeze the clock either through the module-level helpers
(:func:`set_now_ms_for_tests` / :func:`reset_clock_for_tests`) or via the
test-only environment variable ``APP_FAKE_NOW_MS`` (epoch milliseconds).
Production never sets either override.
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

#: Test-only env var: epoch milliseconds. Unset in production.
FAKE_NOW_ENV = "APP_FAKE_NOW_MS"

#: Module-level test override (epoch ms). ``None`` = use the real clock.
_override_ms: int | None = None


def _test_override_ms() -> int | None:
    if _override_ms is not None:
        return _override_ms
    raw = os.environ.get(FAKE_NOW_ENV)
    if raw is None or raw.strip() == "":
        return None
    return int(raw.strip())


def now_ms() -> int:
    """Return the current server time as epoch milliseconds."""
    override = _test_override_ms()
    if override is not None:
        return override
    return time.time_ns() // 1_000_000


def _ms_to_db_time(ms: int) -> str:
    seconds, millis = divmod(int(ms), 1000)
    dt = datetime.fromtimestamp(seconds, tz=timezone.utc).replace(
        microsecond=millis * 1000
    )
    return dt.strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def db_now() -> str:
    """Return the current UTC time as ``YYYY-MM-DDTHH:MM:SS.ffffff+00:00``.

    When a test clock override is active, the returned value follows it so
    ``created_at <= played_at`` comparisons stay deterministic in tests.
    """
    override = _test_override_ms()
    if override is not None:
        return _ms_to_db_time(override)
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f+00:00")


def set_now_ms_for_tests(ms: int | None) -> None:
    """Freeze the clock to ``ms`` (epoch ms); ``None`` restores the real clock.

    Test-only. Must not be called from production code paths.
    """
    global _override_ms
    _override_ms = None if ms is None else int(ms)


def reset_clock_for_tests() -> None:
    """Clear the module-level clock override (test helper)."""
    set_now_ms_for_tests(None)
