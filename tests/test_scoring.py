"""Unit tests for Phase 0 pure domain functions and shared queries.

Self-contained: builds a minimal in-memory SQLite schema so the tests do not
depend on other agents' fixtures. Run with:

    .venv/bin/python -m pytest -q tests/test_scoring.py
"""

from __future__ import annotations

import re
import sys
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, text

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import clock, rng  # noqa: E402
from app.services import queries  # noqa: E402
from app.services import relations as rel  # noqa: E402
from app.services import scoring  # noqa: E402

# ===========================================================================
# clock / rng
# ===========================================================================


def test_clock_override_env_and_db_now(monkeypatch):
    try:
        clock.set_now_ms_for_tests(1_700_000_000_123)
        assert clock.now_ms() == 1_700_000_000_123
        assert clock.db_now() == "2023-11-14T22:13:20.123000+00:00"

        # Module-level override wins over env var.
        monkeypatch.setenv(clock.FAKE_NOW_ENV, "1700000000456")
        assert clock.now_ms() == 1_700_000_000_123
        assert clock.db_now() == "2023-11-14T22:13:20.123000+00:00"

        # Resetting the module override falls back to the env var.
        clock.reset_clock_for_tests()
        assert clock.now_ms() == 1_700_000_000_456
        assert clock.db_now() == "2023-11-14T22:13:20.456000+00:00"
    finally:
        clock.reset_clock_for_tests()

    # Real clock still produces the canonical shapes.
    assert isinstance(clock.now_ms(), int)
    assert re.fullmatch(
        r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00", clock.db_now()
    )


def test_rng_seeded_reproducible_and_unseeded_default():
    try:
        rng.set_seed_for_tests(12345)
        lots = [rng.lot() for _ in range(5)]
        choices = [rng.choice(["a", "b", "c"]) for _ in range(10)]
        sampled = rng.sample([1, 2, 3, 4, 5], 3)

        rng.set_seed_for_tests(12345)
        assert [rng.lot() for _ in range(5)] == lots
        assert [rng.choice(["a", "b", "c"]) for _ in range(10)] == choices
        assert rng.sample([1, 2, 3, 4, 5], 3) == sampled

        assert all(isinstance(lot, int) and 0 <= lot < (1 << 63) for lot in lots)
        assert len(set(sampled)) == 3
    finally:
        rng.reset_rng_for_tests()

    # After reset the secure production RNG is active again.
    assert rng._test_rng is None
    assert 0 <= rng.lot() < (1 << 63)
    assert rng.choice(["only"]) == "only"
    assert sorted(rng.sample([1, 2, 3], 2)) in ([1, 2], [1, 3], [2, 3])


# ===========================================================================
# scoring: SP / snake order / helpers
# ===========================================================================


@pytest.mark.parametrize(
    ("mmr", "expected"),
    [
        (0, 0),
        (49, 0),
        (50, 1),
        (99, 1),
        (100, 1),
        (4849, 48),
        (4850, 49),
        (4851, 49),
        (4949, 49),
        (4950, 50),
        (5000, 50),
        (9999, 100),
    ],
)
def test_sp_half_up(mmr, expected):
    assert scoring.sp(mmr) == expected


def test_snake_order_pattern_and_counts():
    pattern = [1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1]
    assert scoring.snake_order() == pattern
    assert list(scoring.SNAKE_PATTERN) == pattern
    assert list(scoring.PICK_ORDER) == pattern
    for seed in (1, 2, 3, 4):
        assert pattern.count(seed) == 4


def test_snake_order_with_captains():
    expected = [11, 22, 33, 44, 44, 33, 22, 11, 11, 22, 33, 44, 44, 33, 22, 11]
    assert scoring.snake_order([11, 22, 33, 44]) == expected
    assert scoring.snake_order({1: 11, 2: 22, 3: 33, 4: 44}) == expected

    rows = [
        {"seed_no": 4, "player_id": 44},
        {"seed_no": 2, "player_id": 22},
        {"seed_no": 1, "player_id": 11},
        {"seed_no": 3, "player_id": 33},
    ]
    assert scoring.snake_order(rows) == expected

    objs = [
        SimpleNamespace(seed_no=3, player_id=33),
        SimpleNamespace(seed_no=1, player_id=11),
        SimpleNamespace(seed_no=4, player_id=44),
        SimpleNamespace(seed_no=2, player_id=22),
    ]
    assert scoring.snake_order(objs) == expected


def test_snake_order_validation_and_pick_helpers():
    with pytest.raises(ValueError):
        scoring.snake_order([1, 2, 3])
    with pytest.raises(ValueError):
        scoring.snake_order({1: "a", 2: "b", 3: "c"})
    with pytest.raises(ValueError):
        scoring.snake_order({1: "a", 2: "b", 3: "c", 5: "e"})

    order = scoring.snake_order(["a", "b", "c", "d"])
    assert scoring.pick_owner(order, 1) == "a"
    assert scoring.pick_owner(order, 4) == "d"
    assert scoring.pick_owner(order, 5) == "d"
    assert scoring.pick_owner(order, 15) == "b"
    assert scoring.pick_owner(order, 16) == "a"
    with pytest.raises(ValueError):
        scoring.pick_owner(order, 0)
    with pytest.raises(ValueError):
        scoring.pick_owner(order, 17)
    with pytest.raises(ValueError):
        scoring.pick_owner(order[:4], 1)

    assert [scoring.round_no(k) for k in (1, 4, 5, 8, 9, 12, 13, 16)] == [
        1, 1, 2, 2, 3, 3, 4, 4,
    ]
    with pytest.raises(ValueError):
        scoring.round_no(17)


def test_event_key_formats():
    assert scoring.event_key("a", None, 3, "") == "a:3:"
    assert scoring.period_event_key(2, "daozhen", 7) == "p2:daozhen:7"
    assert scoring.period_event_key(2, "duoguan", 7) == "p2:duoguan:7"
    assert scoring.period_event_key(2, "meiyingguo", 3) == "p2:meiyingguo:3"
    assert scoring.period_event_key(2, "dajiehe", 3) == "p2:dajiehe:3"
    assert scoring.match_event_key(2, "pozhen", 7, 15) == "p2:pozhen:7:15"
    assert scoring.match_event_key(2, "jizhang", 7, 15) == "p2:jizhang:7:15"
    assert scoring.match_event_key(2, "yongqi", 7, 15) == "p2:yongqi:7:15"
    assert (
        scoring.match_counterpart_event_key(2, "shouren", 7, 15, 8)
        == "p2:shouren:7:15:8"
    )
    assert (
        scoring.match_counterpart_event_key(2, "fuzhu", 7, 15, 8)
        == "p2:fuzhu:7:15:8"
    )
    assert scoring.pick_event_key(2, "nuofu", 3, 5) == "p2:nuofu:3:5"
    assert (
        scoring.pick_event_key(2, "tuojiadaikou", 3, 5) == "p2:tuojiadaikou:3:5"
    )
    assert scoring.pick_event_key(2, "mianzi", 3, 5) == "p2:mianzi:3:5"
    assert (
        scoring.pick_event_key(2, "baobanhunyin", 3, 5) == "p2:baobanhunyin:3:5"
    )
    assert scoring.once_event_key(1, "laoliu", 7, 8) == "once:1:laoliu:7:8"
    assert scoring.once_event_key(1, "cuofu", 7, 8) == "once:1:cuofu:7:8"
    assert scoring.linzhentaotao_event_key(1, 5) == "s1:linzhentaotao:5"


def test_title_scope_and_track_helpers():
    assert len(scoring.TITLE_SCOPES) == 22
    assert scoring.title_scope("nuofu") == "captain"
    assert scoring.title_scope("dajiehe") == "captain"
    assert scoring.title_scope("heima") == "pokemon"
    assert scoring.title_scope("fenyoushenme") == "pokemon"
    assert scoring.title_scope("daozhen") == "both"
    assert scoring.title_scope("linzhentaotao") == "both"

    # Accepts a title_defs row as well.
    assert scoring.title_scope({"code": "nuofu", "scope": "captain"}) == "captain"
    assert scoring.title_scope(SimpleNamespace(code="heima", scope="pokemon")) == "pokemon"
    with pytest.raises(KeyError):
        scoring.title_scope("unknown_title")

    captains = [{"player_id": 1, "seed_no": 1}, {"player_id": 2, "seed_no": 2}]
    assert scoring.track_for_player(1, captains) == "captain"
    assert scoring.track_for_player(2, [1, 2]) == "captain"
    assert scoring.track_for_player(9, [1, 2]) == "pokemon"
    assert scoring.track_for_player(1, {1: "alice", 2: "bob"}) == "captain"
    assert scoring.track_for_player(9, {1: "alice", 2: "bob"}) == "pokemon"
    assert scoring.track_for_player(9, None) == "pokemon"

    # Acting (顶班) period captains count as captain track in that period.
    assert scoring.track_for_player(9, [1, 2], period_captains=[9]) == "captain"
    assert (
        scoring.track_for_player(
            9, [1, 2], period_captains=[{"player_id": 9, "seed_no": 4}]
        )
        == "captain"
    )

    # once_mixed ledger rows have board=NULL -> derived at read time.
    assert scoring.effective_track(None, 1, [1, 2]) == "captain"
    assert scoring.effective_track(None, 9, [1, 2]) == "pokemon"
    # Explicit board wins (e.g. 临阵脱逃 by a withdrawn captain -> pokemon).
    assert scoring.effective_track("pokemon", 1, [1, 2]) == "pokemon"
    assert scoring.effective_track("captain", 9, [1, 2]) == "captain"
    with pytest.raises(ValueError):
        scoring.effective_track("both", 1, [1])


def test_auto_assign_order():
    pool = [
        {"player_id": 1, "nickname": "bob"},
        {"player_id": 2, "nickname": "alice"},
        {"player_id": 3, "nickname": "carol"},
        {"player_id": 4, "nickname": "dave"},
        {"player_id": 5, "nickname": "erin"},
    ]
    snapshot = [dict(item) for item in pool]
    sp_map = {1: 50, 2: 50, 3: 60, 5: 60, 4: 40}
    assert scoring.auto_assign_order(pool, sp_map) == [3, 5, 2, 1, 4]
    assert pool == snapshot  # input not mutated

    # Tuple entries (player_id, nickname) + string keys in sp_map.
    assert scoring.auto_assign_order(
        [(2, "bob"), (1, "alice")], {1: 50, 2: 50}
    ) == [1, 2]
    assert scoring.auto_assign_order(
        [2, 1], {"1": 50, "2": 60}
    ) == [2, 1]

    # Embedded sp / mapping values carrying sp, with sp_map=None.
    assert scoring.auto_assign_order(
        [
            {"player_id": 1, "nickname": "a", "sp": 40},
            {"player_id": 2, "nickname": "b", "sp": 50},
        ],
        None,
    ) == [2, 1]
    assert scoring.auto_assign_order(
        [{"player_id": 1, "nickname": "a"}, {"player_id": 2, "nickname": "b"}],
        {1: {"sp": 50, "nickname": "z"}, 2: (49, "y")},
    ) == [1, 2]

    with pytest.raises(KeyError):
        scoring.auto_assign_order([{"player_id": 1, "nickname": "a"}], {})


def test_head_tail_from_picks():
    picks = [
        {"pick_no": 4, "player_id": 11},
        {"pick_no": 1, "player_id": 7},
        {"pick_no": 3, "player_id": 10},
        {"pick_no": 2, "player_id": 8},
    ]
    assert scoring.head_tail_from_picks(picks, {7, 8, 10, 11}) == (7, 11)
    # Head substituted/less-one -> next picked still in members.
    assert scoring.head_tail_from_picks(picks, {8, 10, 11}) == (8, 11)
    # Tail substituted/less-one -> previous picked still in members.
    assert scoring.head_tail_from_picks(picks, {7, 8, 10}) == (7, 10)
    assert scoring.head_tail_from_picks(picks, {8, 10}) == (8, 10)
    # Only the captain remains in members -> no picked left -> not counted.
    assert scoring.head_tail_from_picks(picks, {99}) == (None, None)
    assert scoring.head_tail_from_picks(picks, set()) == (None, None)
    assert scoring.head_tail_from_picks([], {1}) == (None, None)
    assert scoring.head_tail_from_picks([(3, 30), (1, 10), (2, 20)], {10, 20}) == (
        10,
        20,
    )


def test_bt_expected_and_format():
    flat = {1: 100, 2: 100, 3: 100, 4: 100}
    assert scoring.p_win(100, 50) == Fraction(2, 3)
    assert scoring.p_win(0, 0) == Fraction(1, 2)
    assert scoring.format_expected(Fraction(2, 9)) == "2/9"
    assert scoring.format_expected(Fraction(0)) == "0/1"
    assert scoring.format_expected(Fraction(1)) == "1/1"

    # Same semi -> guaranteed encounter for that scheme only.
    assert scoring.bt_expected(flat, [(1, 2)]) == [
        Fraction(1),
        Fraction(1, 4),
        Fraction(1, 4),
    ]
    assert scoring.bt_expected(flat, [(1, 3)]) == [
        Fraction(1, 4),
        Fraction(1),
        Fraction(1, 4),
    ]
    assert scoring.bt_expected(flat, [(1, 2), (3, 4)]) == [
        Fraction(2),
        Fraction(1, 2),
        Fraction(1, 2),
    ]

    # Same team / missing seed -> skipped. Distinct grudge relations between
    # the same two teams each contribute independently (dev-plan §5.3).
    assert scoring.bt_expected(flat, [(1, 1), (1, 9), (9, 10)]) == [0, 0, 0]
    assert scoring.bt_expected(flat, [(1, 2), (2, 1)]) == [
        Fraction(2),
        Fraction(1, 2),
        Fraction(1, 2),
    ]

    # Asymmetric SP: p_win(1 vs 2)=2/3, p_win(3 vs 4)=1/3 -> 2/9 in scheme 1.
    asymmetric = {1: 100, 2: 50, 3: 50, 4: 100}
    assert scoring.bt_expected(asymmetric, [(1, 3)]) == [
        Fraction(2, 9),
        Fraction(1),
        Fraction(1, 4),
    ]
    # A 4-element sequence ordered by seed is accepted too.
    assert scoring.bt_expected([100, 50, 50, 100], [(1, 3)]) == [
        Fraction(2, 9),
        Fraction(1),
        Fraction(1, 4),
    ]
    # All-zero SP degenerates to coin flips (never division by zero).
    assert scoring.bt_expected({1: 0, 2: 0, 3: 0, 4: 0}, [(1, 2)]) == [
        Fraction(1),
        Fraction(1, 4),
        Fraction(1, 4),
    ]


# ===========================================================================
# relations parsing
# ===========================================================================


def _code(pid: int) -> str:
    return f"90000{pid:06d}"


REL_PLAYERS = [
    {"id": 1, "nickname": "alice", "steam_friend_code": _code(1), "status": "registered"},
    {"id": 2, "nickname": "bob", "steam_friend_code": _code(2), "status": "active"},
    {"id": 3, "nickname": "carol", "steam_friend_code": _code(3), "status": "registered"},
    {"id": 4, "nickname": "dave", "steam_friend_code": _code(4), "status": "registered"},
    {"id": 5, "nickname": "erin", "steam_friend_code": _code(5), "status": "withdrawn"},
    {
        "id": 6,
        "nickname": "frank",
        "steam_friend_code": _code(6),
        "status": "registered",
        "anonymized_at": "2026-12-01T00:00:00.000000+00:00",
    },
    {"id": 7, "nickname": "grace", "steam_friend_code": _code(7), "status": "registered"},
    {"id": 8, "nickname": "heidi", "steam_friend_code": _code(8), "status": "registered"},
    {"id": 10, "nickname": "judy", "steam_friend_code": _code(10), "status": "registered"},
    {"id": 11, "nickname": "kate", "steam_friend_code": _code(11), "status": "registered"},
]

REL_RAW = [
    # mutual ally -> bond
    {"from_player": 1, "to_player": 2, "to_steam_id": _code(2), "kind": "ally"},
    {"from_player": 2, "to_player": 1, "to_steam_id": _code(1), "kind": "ally"},
    # mutual rival -> grudge
    {"from_player": 3, "to_player": 4, "to_steam_id": _code(4), "kind": "rival"},
    {"from_player": 4, "to_player": 3, "to_steam_id": _code(3), "kind": "rival"},
    # mixed: 7 filled ally, 8 filled rival
    {"from_player": 7, "to_player": 8, "to_steam_id": _code(8), "kind": "ally"},
    {"from_player": 8, "to_player": 7, "to_steam_id": _code(7), "kind": "rival"},
    # mixed: 10 filled rival, 11 filled ally
    {"from_player": 10, "to_player": 11, "to_steam_id": _code(11), "kind": "rival"},
    {"from_player": 11, "to_player": 10, "to_steam_id": _code(10), "kind": "ally"},
    # one-way (archived only)
    {"from_player": 1, "to_player": 3, "to_steam_id": _code(3), "kind": "ally"},
    {"from_player": 2, "to_player": 7, "to_steam_id": _code(7), "kind": "rival"},
    # self reference
    {"from_player": 7, "to_player": 7, "to_steam_id": _code(7), "kind": "ally"},
    # withdrawn / anonymized participants
    {"from_player": 5, "to_player": 2, "to_steam_id": _code(2), "kind": "ally"},
    {"from_player": 2, "to_player": 5, "to_steam_id": _code(5), "kind": "ally"},
    {"from_player": 6, "to_player": 1, "to_steam_id": _code(1), "kind": "ally"},
    {"from_player": 1, "to_player": 6, "to_steam_id": _code(6), "kind": "ally"},
    # unresolved Steam code
    {"from_player": 3, "to_player": None, "to_steam_id": "99999999999", "kind": "ally"},
]


def test_parse_relations_mutual_mixed_oneway():
    rows = rel.parse_relations(REL_PLAYERS, REL_RAW)
    assert rows == [
        {
            "player_a": 1,
            "player_b": 2,
            "kind": "bond",
            "origin": "mutual_ally",
            "a_fill": "ally",
            "b_fill": "ally",
        },
        {
            "player_a": 3,
            "player_b": 4,
            "kind": "grudge",
            "origin": "mutual_rival",
            "a_fill": "rival",
            "b_fill": "rival",
        },
        {
            "player_a": 7,
            "player_b": 8,
            "kind": "grudge",
            "origin": "mixed",
            "a_fill": "ally",
            "b_fill": "rival",
        },
        {
            "player_a": 10,
            "player_b": 11,
            "kind": "grudge",
            "origin": "mixed",
            "a_fill": "rival",
            "b_fill": "ally",
        },
    ]

    # One-way edges are archived in normalize but never become season relations.
    edges = rel.normalize_relations(REL_PLAYERS, REL_RAW)
    edge_keys = {(e["from_player"], e["to_player"]): e["kind"] for e in edges}
    assert edge_keys[(1, 3)] == "ally"
    assert edge_keys[(2, 7)] == "rival"
    assert (7, 7) not in edge_keys
    # Withdrawn / anonymized players and unresolved Steam codes never appear.
    for player_id in (5, 6):
        assert all(
            e["from_player"] != player_id and e["to_player"] != player_id
            for e in edges
        )


def test_parse_relations_resolves_steam_code_and_target_eligibility():
    players = [
        {"id": 1, "nickname": "alice", "steam_friend_code": _code(1), "status": "registered"},
        {"id": 2, "nickname": "bob", "steam_friend_code": _code(2), "status": "registered"},
    ]
    raw = [
        {"from_player": 1, "to_player": None, "to_steam_id": _code(2), "kind": "ally"},
        {"from_player": 2, "to_player": 1, "to_steam_id": _code(1), "kind": "ally"},
    ]
    rows = rel.compute_season_relations(
        players, raw, season_id=7, resolved_at="2026-12-10T00:00:00.000000+00:00"
    )
    assert rows == [
        {
            "season_id": 7,
            "player_a": 1,
            "player_b": 2,
            "kind": "bond",
            "origin": "mutual_ally",
            "a_fill": "ally",
            "b_fill": "ally",
            "resolved_at": "2026-12-10T00:00:00.000000+00:00",
        }
    ]

    # A Steam code pointing at a withdrawn/anonymized player is unresolved.
    ineligible_players = [
        {"id": 1, "steam_friend_code": _code(1), "status": "registered"},
        {"id": 2, "steam_friend_code": _code(2), "status": "withdrawn"},
        {"id": 3, "steam_friend_code": _code(3), "status": "registered", "anonymized_at": "x"},
        {"id": 4, "steam_friend_code": _code(4), "status": "registered"},
    ]
    raw_ineligible = [
        (1, None, _code(2), "ally"),
        (2, None, _code(1), "ally"),
        (1, None, _code(3), "rival"),
        (3, None, _code(1), "rival"),
        # Explicit pointer to an anonymized id must not establish either.
        (4, 3, _code(3), "ally"),
        (3, 4, _code(4), "ally"),
    ]
    assert rel.parse_relations(ineligible_players, raw_ineligible) == []

    # players=None trusts explicit to_player ids but cannot resolve codes.
    raw_resolved = [(1, 2, _code(2), "rival"), (2, 1, _code(1), "rival")]
    assert rel.parse_relations(None, raw_resolved) == [
        {
            "player_a": 1,
            "player_b": 2,
            "kind": "grudge",
            "origin": "mutual_rival",
            "a_fill": "rival",
            "b_fill": "rival",
        }
    ]
    assert rel.parse_relations(None, [(1, None, _code(2), "ally")]) == []

    # Nickname is no longer a matching key.
    nickname_only_players = [
        {"id": 1, "nickname": "alice", "steam_friend_code": _code(1), "status": "registered"},
        {"id": 2, "nickname": "bob", "steam_friend_code": _code(2), "status": "registered"},
    ]
    assert (
        rel.parse_relations(
            nickname_only_players,
            [{"from_player": 1, "to_player": None, "to_steam_id": "bob", "kind": "ally"}],
        )
        == []
    )


def test_parse_relations_duplicate_steam_code_self_and_mapping_inputs():
    # Duplicate Steam code resolves deterministically to the lowest player id.
    dup_players = [
        {"id": 5, "steam_friend_code": "99990000001", "status": "registered"},
        {"id": 2, "steam_friend_code": "99990000001", "status": "registered"},
    ]
    edges = rel.normalize_relations(
        dup_players,
        [{"from_player": 1, "to_player": None, "to_steam_id": "99990000001", "kind": "ally"}],
    )
    assert edges == [{"from_player": 1, "to_player": 2, "kind": "ally"}]

    # Self-reference via Steam code is dropped.
    assert (
        rel.parse_relations(
            [{"id": 1, "steam_friend_code": _code(1)}],
            [
                {"from_player": 1, "to_player": None, "to_steam_id": _code(1), "kind": "ally"},
                {"from_player": 1, "to_player": 1, "to_steam_id": _code(1), "kind": "ally"},
            ],
        )
        == []
    )

    # {id: steam_code} and {steam_code: id} mappings both resolve targets.
    raw = [(1, None, _code(2), "ally"), (2, None, _code(1), "ally")]
    assert rel.parse_relations({1: _code(1), 2: _code(2)}, raw) == [
        {
            "player_a": 1,
            "player_b": 2,
            "kind": "bond",
            "origin": "mutual_ally",
            "a_fill": "ally",
            "b_fill": "ally",
        }
    ]
    assert rel.parse_relations({_code(1): 1, _code(2): 2}, raw) == rel.parse_relations(
        {1: _code(1), 2: _code(2)}, raw
    )

    with pytest.raises(ValueError):
        rel.parse_relations(
            None,
            [{"from_player": 1, "to_player": 2, "to_steam_id": _code(2), "kind": "enemy"}],
        )


def test_relation_set_helpers_and_mixed_parties():
    rows = rel.parse_relations(REL_PLAYERS, REL_RAW)

    assert rel.bond_pairs(rows) == {(1, 2)}
    assert rel.grudge_pairs(rows) == {(3, 4), (7, 8), (10, 11)}
    assert rel.bond_set(rows, 1) == {2}
    assert rel.bond_set(rows, 2) == {1}
    assert rel.bond_set(rows, 3) == set()
    assert rel.grudge_set(rows, 8) == {7}
    assert rel.grudge_set(rows, 10) == {11}
    assert rel.are_bonded(rows, 2, 1) is True
    assert rel.are_bonded(rows, 1, 2) is True
    assert rel.are_bonded(rows, 1, 1) is False
    assert rel.are_grudged(rows, 8, 7) is True
    assert rel.are_grudged(rows, 1, 2) is False

    by_pair = {(r["player_a"], r["player_b"]): r for r in rows}
    assert rel.is_mixed(by_pair[(7, 8)]) is True
    assert rel.is_mixed(by_pair[(1, 2)]) is False
    # Mixed (7,8): 8 filled rival -> 老六; 7 filled ally -> 错付.
    assert rel.mixed_parties(by_pair[(7, 8)]) == (8, 7)
    # Mixed (10,11): 10 filled rival -> 老六; 11 filled ally -> 错付.
    assert rel.mixed_parties(by_pair[(10, 11)]) == (10, 11)
    assert rel.mixed_parties(by_pair[(1, 2)]) is None
    assert rel.mixed_parties(by_pair[(3, 4)]) is None

    # Helpers also accept attribute-style rows (e.g. SQLAlchemy rows).
    ns_rows = [SimpleNamespace(**row) for row in rows]
    assert rel.grudge_set(ns_rows, 7) == {8}
    assert rel.are_bonded(ns_rows, 1, 2) is True

    # compute_season_relations without resolved_at still emits a DB timestamp.
    computed = rel.compute_season_relations(REL_PLAYERS, REL_RAW, season_id=1)
    assert len(computed) == 4
    assert all(
        re.fullmatch(
            r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00",
            row["resolved_at"],
        )
        for row in computed
    )
    assert all(row["season_id"] == 1 for row in computed)


# ===========================================================================
# shared queries (minimal in-memory SQLite)
# ===========================================================================


@pytest.fixture
def db():
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(
            text(
                """
                CREATE TABLE players (
                  id INTEGER PRIMARY KEY,
                  nickname TEXT NOT NULL UNIQUE,
                  mmr INTEGER,
                  positions TEXT,
                  intro TEXT,
                  steam_friend_code TEXT,
                  willing_captain INTEGER NOT NULL DEFAULT 0,
                  status TEXT NOT NULL DEFAULT 'registered',
                  anonymized_at TEXT
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE season_exclusions (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  season_id INTEGER NOT NULL,
                  player_id INTEGER NOT NULL,
                  UNIQUE (season_id, player_id)
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE period_roster (
                  period_id INTEGER NOT NULL,
                  player_id INTEGER NOT NULL,
                  role TEXT NOT NULL,
                  slot_no INTEGER NOT NULL,
                  mmr INTEGER NOT NULL,
                  sp INTEGER NOT NULL,
                  PRIMARY KEY (period_id, player_id)
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE period_captains (
                  period_id INTEGER NOT NULL,
                  player_id INTEGER NOT NULL,
                  seed_no INTEGER NOT NULL,
                  source TEXT NOT NULL,
                  replaced_player_id INTEGER,
                  PRIMARY KEY (period_id, player_id)
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE period_teams (
                  id INTEGER PRIMARY KEY,
                  period_id INTEGER NOT NULL,
                  seed_no INTEGER NOT NULL,
                  captain_id INTEGER NOT NULL,
                  team_sp INTEGER
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE draft_picks (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  period_id INTEGER NOT NULL,
                  pick_no INTEGER NOT NULL,
                  team_id INTEGER NOT NULL,
                  player_id INTEGER NOT NULL
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE period_matches (
                  id INTEGER PRIMARY KEY,
                  period_id INTEGER NOT NULL,
                  status TEXT NOT NULL DEFAULT 'pending',
                  played_at TEXT
                )
                """
            )
        )
        conn.execute(
            text(
                """
                CREATE TABLE roster_changes (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  period_id INTEGER NOT NULL,
                  team_id INTEGER NOT NULL,
                  kind TEXT NOT NULL,
                  seq INTEGER NOT NULL,
                  out_player_id INTEGER NOT NULL,
                  in_player_id INTEGER,
                  created_at TEXT NOT NULL
                )
                """
            )
        )

        # --- players 1..26 ------------------------------------------------
        overrides = {
            1: {
                "nickname": "alice",
                "mmr": 4850,
                "willing_captain": 1,
                "status": "registered",
                "positions": "1,2",
                "intro": "hi",
            },
            2: {
                "nickname": "bob",
                "mmr": 4000,
                "willing_captain": 1,
                "status": "registered",
            },
            3: {
                "nickname": "carol",
                "mmr": 4100,
                "willing_captain": 0,
                "status": "active",
            },
            4: {
                "nickname": "dave",
                "mmr": 4200,
                "willing_captain": 1,
                "status": "withdrawn",
            },
            5: {
                "nickname": "erin",
                "mmr": 4300,
                "willing_captain": 1,
                "status": "registered",
                "anonymized_at": "2026-12-01T00:00:00.000000+00:00",
            },
            6: {
                "nickname": "frank",
                "mmr": 4400,
                "willing_captain": 1,
                "status": "registered",
            },
            9: {
                "nickname": "ivan",
                "mmr": 3900,
                "willing_captain": 1,
                "status": "registered",
            },
        }
        for player_id in range(1, 27):
            row = {
                "id": player_id,
                "nickname": f"p{player_id:02d}",
                "mmr": 3000 + player_id * 10,
                "positions": None,
                "intro": None,
                "steam_friend_code": f"900000{player_id:02d}",
                "willing_captain": 0,
                "status": "registered",
                "anonymized_at": None,
            }
            row.update(overrides.get(player_id, {}))
            conn.execute(
                text(
                    """
                    INSERT INTO players (
                      id, nickname, mmr, positions, intro, steam_friend_code,
                      willing_captain, status, anonymized_at
                    ) VALUES (
                      :id, :nickname, :mmr, :positions, :intro, :steam_friend_code,
                      :willing_captain, :status, :anonymized_at
                    )
                    """
                ),
                row,
            )

        # season_exclusions: player 6 excluded from season 1; player 9 from season 2.
        conn.execute(
            text(
                "INSERT INTO season_exclusions (season_id, player_id) "
                "VALUES (1, 6), (2, 9)"
            )
        )

        # --- period 1 roster: 4 captains + 16 pokemon --------------------
        captains = [1, 2, 3, 9]
        pokemon = [7, 8, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23]
        for slot, player_id in enumerate(captains, start=1):
            conn.execute(
                text(
                    "INSERT INTO period_roster "
                    "(period_id, player_id, role, slot_no, mmr, sp) "
                    "VALUES (1, :pid, 'captain', :slot, :mmr, :sp)"
                ),
                {
                    "pid": player_id,
                    "slot": slot,
                    "mmr": 3000 + player_id * 10,
                    "sp": 30 + player_id,
                },
            )
        for slot, player_id in enumerate(pokemon, start=1):
            conn.execute(
                text(
                    "INSERT INTO period_roster "
                    "(period_id, player_id, role, slot_no, mmr, sp) "
                    "VALUES (1, :pid, 'pokemon', :slot, :mmr, :sp)"
                ),
                {
                    "pid": player_id,
                    "slot": slot,
                    "mmr": 3000 + player_id * 10,
                    "sp": 30 + player_id,
                },
            )

        # period_captains: seed order differs from roster slot order; includes acting.
        conn.execute(
            text(
                """
                INSERT INTO period_captains
                  (period_id, player_id, seed_no, source, replaced_player_id)
                VALUES
                  (1, 3, 1, 'captain', NULL),
                  (1, 1, 2, 'captain', NULL),
                  (1, 2, 3, 'captain', NULL),
                  (1, 9, 4, 'acting', 6),
                  (2, 1, 1, 'captain', NULL)
                """
            )
        )

        # --- period 1 teams & picks --------------------------------------
        conn.execute(
            text(
                """
                INSERT INTO period_teams (id, period_id, seed_no, captain_id, team_sp)
                VALUES
                  (101, 1, 1, 3, 195),
                  (102, 1, 2, 1, 200),
                  (103, 1, 3, 2, 180),
                  (104, 1, 4, 9, 170)
                """
            )
        )
        pick_rows = [
            (1, 101, 7),
            (2, 101, 8),
            (3, 101, 10),
            (4, 101, 11),
            (5, 102, 12),
            (6, 102, 13),
            (7, 102, 14),
            (8, 102, 15),
            (9, 103, 16),
            (10, 103, 17),
            (11, 103, 18),
            (12, 103, 19),
            (13, 104, 20),
            (14, 104, 21),
            (15, 104, 22),
            (16, 104, 23),
        ]
        for pick_no, team_id, player_id in pick_rows:
            conn.execute(
                text(
                    "INSERT INTO draft_picks "
                    "(period_id, pick_no, team_id, player_id) "
                    "VALUES (1, :pick_no, :team_id, :player_id)"
                ),
                {"pick_no": pick_no, "team_id": team_id, "player_id": player_id},
            )

        # --- period 1 matches --------------------------------------------
        conn.execute(
            text(
                """
                INSERT INTO period_matches (id, period_id, status, played_at)
                VALUES
                  (201, 1, 'pending', NULL),
                  (202, 1, 'done', '2026-12-20T12:00:00.000000+00:00'),
                  (203, 1, 'done', '2026-12-20T13:00:00.000000+00:00'),
                  (204, 1, 'done', '2026-12-20T11:30:00.000000+00:00'),
                  (301, 2, 'pending', NULL)
                """
            )
        )

        # --- roster changes ----------------------------------------------
        # Team 101: substitute 7->24 @11:00; less_one 8 @12:00;
        # no_show 10 @12:10 (ignored); less_one 10 @12:30.
        # Team 102: substitute 12->25 @11:30; less_one 25 @12:15.
        conn.execute(
            text(
                """
                INSERT INTO roster_changes
                  (period_id, team_id, kind, seq, out_player_id, in_player_id, created_at)
                VALUES
                  (1, 101, 'substitute', 1, 7, 24, '2026-12-20T11:00:00.000000+00:00'),
                  (1, 101, 'less_one', 2, 8, NULL, '2026-12-20T12:00:00.000000+00:00'),
                  (1, 101, 'no_show', 3, 10, NULL, '2026-12-20T12:10:00.000000+00:00'),
                  (1, 101, 'less_one', 4, 10, NULL, '2026-12-20T12:30:00.000000+00:00'),
                  (1, 102, 'substitute', 5, 12, 25, '2026-12-20T11:30:00.000000+00:00'),
                  (1, 102, 'less_one', 6, 25, NULL, '2026-12-20T12:15:00.000000+00:00')
                """
            )
        )

        yield conn
    engine.dispose()


def test_eligible_registered_players_and_candidates(db):
    registered = queries.eligible_registered_players(db, 1)
    ids = [row["id"] for row in registered]
    # 26 players - withdrawn (4) - anonymized (5) = 24, exclusions don't reduce.
    assert len(ids) == 24
    assert 4 not in ids and 5 not in ids
    assert 6 in ids  # excluded from candidates, still an effective registrant
    assert ids == sorted(ids)

    # Only public fields are returned; private fields never leak.
    assert "steam_friend_code" not in registered[0]
    alice = next(row for row in registered if row["id"] == 1)
    assert alice["nickname"] == "alice"
    assert alice["positions"] == "1,2"
    assert alice["willing_captain"] == 1

    # Season 1 excludes player 6 from candidates (only 6 is willing + excluded;
    # players 4/5 are already ineligible).
    candidates_s1 = queries.eligible_captain_candidates(db, 1)
    assert [row["id"] for row in candidates_s1] == [1, 2, 9]
    assert "steam_friend_code" not in candidates_s1[0]

    # Season 2 excludes player 9 instead; player 6 is eligible again.
    candidates_s2 = queries.eligible_captain_candidates(db, 2)
    assert [row["id"] for row in candidates_s2] == [1, 2, 6]

    # Unknown season: only its exclusions differ, base registrants unchanged.
    assert len(queries.eligible_registered_players(db, 999)) == 24
    assert [row["id"] for row in queries.eligible_captain_candidates(db, 999)] == [
        1,
        2,
        6,
        9,
    ]


def test_active_period_players(db):
    rows = queries.active_period_players(db, 1)
    assert len(rows) == 20
    assert [row["role"] for row in rows[:4]] == ["captain"] * 4
    assert [row["role"] for row in rows[4:]] == ["pokemon"] * 16
    assert [row["player_id"] for row in rows[:4]] == [1, 2, 3, 9]
    assert [row["slot_no"] for row in rows[:4]] == [1, 2, 3, 4]
    assert [row["player_id"] for row in rows[4:]] == [
        7, 8, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23
    ]
    assert rows[0]["nickname"] == "alice"
    assert rows[0]["sp"] == 31
    assert queries.active_period_players(db, 2) == []


def test_acting_captains_ordered_by_seed(db):
    rows = queries.acting_captains(db, 1)
    assert [row["seed_no"] for row in rows] == [1, 2, 3, 4]
    assert [row["player_id"] for row in rows] == [3, 1, 2, 9]
    assert [row["source"] for row in rows] == ["captain", "captain", "captain", "acting"]
    assert rows[3]["replaced_player_id"] == 6
    assert rows[0]["nickname"] == "carol"
    assert queries.acting_captains(db, 2) == [
        {
            "player_id": 1,
            "nickname": "alice",
            "seed_no": 1,
            "source": "captain",
            "replaced_player_id": None,
        }
    ]


def test_members_pending_current_roster_and_replay(db):
    # Team 101 base {3,7,8,10,11}; pending match sees all changes:
    # substitute 7->24; less_one 8; no_show 10 ignored; less_one 10.
    assert queries.members(db, 101, 201) == {3, 11, 24}

    # Played match only applies changes with created_at <= played_at.
    # 12:00: seq1 (11:00) + seq2 (12:00, equal counts) -> {3,10,11,24}
    assert queries.members(db, 101, 202) == {3, 10, 11, 24}
    # 11:30: only seq1 -> {3,8,10,11,24}
    assert queries.members(db, 101, 204) == {3, 8, 10, 11, 24}
    # 13:00: all changes -> {3,11,24}
    assert queries.members(db, 101, 203) == {3, 11, 24}


def test_members_no_show_ignored_substitute_replay_team_isolation(db):
    # Team 102 base {1,12,13,14,15}; substitute 12->25 then less_one 25.
    assert queries.members(db, 102, 202) == {1, 13, 14, 15, 25}
    assert queries.members(db, 102, 201) == {1, 13, 14, 15}

    # Team 103 has no changes: base roster for pending and played matches.
    assert queries.members(db, 103, 201) == {2, 16, 17, 18, 19}
    assert queries.members(db, 103, 203) == {2, 16, 17, 18, 19}

    # Team 104 untouched by changes registered for other teams.
    assert queries.members(db, 104, 202) == {9, 20, 21, 22, 23}


def test_members_errors(db):
    with pytest.raises(LookupError):
        queries.members(db, 999, 201)
    with pytest.raises(LookupError):
        queries.members(db, 101, 999)
    with pytest.raises(ValueError):
        queries.members(db, 101, 301)  # match in period 2, team in period 1
