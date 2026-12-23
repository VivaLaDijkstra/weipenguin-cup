"""Fair random draws for 微企鹅杯 S1.

Production uses :class:`secrets.SystemRandom` (OS entropy) and is never seeded.
Tests may opt into a deterministic source via :func:`set_seed_for_tests`; the
seed must be cleared with :func:`reset_rng_for_tests` afterwards.
"""

from __future__ import annotations

import random
import secrets
from collections.abc import Sequence
from typing import TypeVar

T = TypeVar("T")

#: Production RNG: cryptographically secure, unseeded.
_SECURE_RNG = secrets.SystemRandom()

#: Test-only deterministic RNG. ``None`` = production secure RNG.
_test_rng: random.Random | None = None


def set_seed_for_tests(seed: int | float | str | bytes | bytearray | None = None) -> None:
    """Enable a deterministic RNG for tests.

    Passing ``None`` is equivalent to :func:`reset_rng_for_tests`.
    Production code must never call this.
    """
    global _test_rng
    _test_rng = None if seed is None else random.Random(seed)


def reset_rng_for_tests() -> None:
    """Drop the deterministic test RNG and return to the secure source."""
    set_seed_for_tests(None)


def _rng() -> random.Random:
    return _test_rng if _test_rng is not None else _SECURE_RNG


def lot() -> int:
    """Draw a non-negative 63-bit integer tie-break value.

    The value is recorded alongside the result (seed order / boundary tie /
    pairing draw) so the draw can be reviewed.
    """
    return _rng().randrange(1 << 63)


def choice(seq: Sequence[T]) -> T:
    """Pick one element uniformly at random from a non-empty sequence."""
    return _rng().choice(seq)


def sample(seq: Sequence[T], k: int) -> list[T]:
    """Pick ``k`` distinct elements uniformly at random from ``seq``."""
    return _rng().sample(list(seq), k)
