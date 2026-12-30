"""Pure scoring helpers for 微企鹅杯 S1 (Phase 0: no DB writes).

Everything here is deterministic and side-effect free so later phases (draft,
pairing, settlement, standings) can share one implementation. DB-backed
settlement lives in later phases and reuses these helpers.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from fractions import Fraction
from typing import Any

# ---------------------------------------------------------------------------
# SP / snake order
# ---------------------------------------------------------------------------


def sp(mmr: int) -> int:
    """SP = MMR / 100 rounded half-up.

    Never use Python's ``round()`` (banker's rounding): 4850 -> 49,
    4849 -> 48, 5000 -> 50, 0 -> 0.
    """
    return (int(mmr) + 50) // 100


#: 16-hand snake order by seed number.
SNAKE_PATTERN: tuple[int, ...] = (1, 2, 3, 4, 4, 3, 2, 1, 1, 2, 3, 4, 4, 3, 2, 1)

#: Alias used in docs: pick_order is the 16-element sequence of hand owners.
PICK_ORDER: tuple[int, ...] = SNAKE_PATTERN


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    if hasattr(obj, key):
        return getattr(obj, key)
    try:
        return obj[key]
    except (TypeError, KeyError, IndexError):
        return default


def _is_row(obj: Any) -> bool:
    if isinstance(
        obj,
        (Mapping, int, float, str, bytes, bytearray, bool, list, tuple, set, frozenset),
    ) or obj is None:
        return False
    return any(
        hasattr(obj, attr)
        for attr in ("id", "player_id", "captain_id", "nickname", "seed_no", "pick_no")
    )


def _extract_owner(value: Any) -> Any:
    """Extract the captain identifier from a row/mapping, else return scalar."""
    if isinstance(value, Mapping):
        for key in ("player_id", "captain_id", "captain", "id"):
            if key in value and value[key] is not None:
                return value[key]
        return value
    if _is_row(value):
        for attr in ("player_id", "captain_id", "captain", "id"):
            if hasattr(value, attr):
                return getattr(value, attr)
    return value


def snake_order(seed_captains: Any = None) -> list[Any]:
    """Return the 16 hand owners in snake order.

    Flexible input:

    - ``None`` -> the seed-number pattern
      ``[1,2,3,4,4,3,2,1,1,2,3,4,4,3,2,1]`` (each seed appears 4 times).
    - ``{seed_no: captain_id}`` (or any mapping with keys 1..4).
    - sequence of the 4 captains ordered by seed 1..4 (ids, rows with
      ``seed_no`` + ``player_id``, or mappings such as ``period_captains`` rows).
    """
    if seed_captains is None:
        return list(SNAKE_PATTERN)

    if isinstance(seed_captains, Mapping):
        owners: dict[int, Any] = {}
        for key, value in seed_captains.items():
            seed = int(key)
            owners[seed] = _extract_owner(value)
        if set(owners) != {1, 2, 3, 4}:
            raise ValueError(
                "seed_captains mapping must have exactly keys 1, 2, 3, 4, "
                f"got {sorted(owners)}"
            )
        return [owners[seed] for seed in SNAKE_PATTERN]

    items = list(seed_captains)
    if len(items) != 4:
        raise ValueError(
            f"seed_captains must have 4 entries (seeds 1..4), got {len(items)}"
        )

    if all(_get(item, "seed_no") is not None for item in items):
        ordered = sorted(items, key=lambda item: int(_get(item, "seed_no")))
        seeds = [int(_get(item, "seed_no")) for item in ordered]
        if seeds != [1, 2, 3, 4]:
            raise ValueError(f"seed_captains seed_no must be 1..4, got {seeds}")
        owners_list = [_extract_owner(item) for item in ordered]
    else:
        owners_list = [_extract_owner(item) for item in items]

    return [owners_list[seed - 1] for seed in SNAKE_PATTERN]


def pick_owner(pick_order: Sequence[Any], pick_no: int) -> Any:
    """Owner (captain / seed) of the 1-based ``pick_no`` hand."""
    pick_no = int(pick_no)
    if not 1 <= pick_no <= 16:
        raise ValueError(f"pick_no must be between 1 and 16, got {pick_no}")
    if len(pick_order) != 16:
        raise ValueError(f"pick_order must have 16 entries, got {len(pick_order)}")
    return pick_order[pick_no - 1]


def round_no(pick_no: int) -> int:
    """Snake round (1..4) for a 1-based pick number."""
    pick_no = int(pick_no)
    if not 1 <= pick_no <= 16:
        raise ValueError(f"pick_no must be between 1 and 16, got {pick_no}")
    return (pick_no - 1) // 4 + 1


# ---------------------------------------------------------------------------
# Title scopes / track attribution
# ---------------------------------------------------------------------------

#: Scope (``both`` / ``captain`` / ``pokemon``) of all 22 title codes.
TITLE_SCOPES: dict[str, str] = {
    "daozhen": "both",
    "pozhen": "both",
    "duoguan": "both",
    "jizhang": "both",
    "yongqi": "both",
    "shouren": "both",
    "fuzhu": "both",
    "laoliu": "both",
    "cuofu": "both",
    "linzhentaotao": "both",
    "nuofu": "captain",
    "mianzi": "captain",
    "tuojiadaikou": "captain",
    "baobanhunyin": "captain",
    "meiyingguo": "captain",
    "dajiehe": "captain",
    "yimadangxian": "pokemon",
    "mashiqianti": "pokemon",
    "heima": "pokemon",
    "xiaciyiding": "pokemon",
    "fenyoushenme": "pokemon",
    "qiguxiangdang": "pokemon",
}

#: Canonical title codes ordered by ``title_defs.sort_no`` (FR-8.2 #1-#22).
TITLE_ORDER: tuple[str, ...] = (
    "daozhen",
    "pozhen",
    "duoguan",
    "jizhang",
    "yongqi",
    "shouren",
    "fuzhu",
    "nuofu",
    "mianzi",
    "tuojiadaikou",
    "baobanhunyin",
    "yimadangxian",
    "mashiqianti",
    "heima",
    "xiaciyiding",
    "laoliu",
    "cuofu",
    "meiyingguo",
    "dajiehe",
    "linzhentaotao",
    "fenyoushenme",
    "qiguxiangdang",
)

#: Final point values for all 22 titles (matches the ``title_defs`` seed).
TITLE_POINTS: dict[str, int] = {
    "daozhen": 1,
    "pozhen": 3,
    "duoguan": 5,
    "jizhang": 5,
    "yongqi": -5,
    "shouren": 7,
    "fuzhu": -7,
    "nuofu": -3,
    "mianzi": -3,
    "tuojiadaikou": 1,
    "baobanhunyin": 3,
    "yimadangxian": 3,
    "mashiqianti": -3,
    "heima": 3,
    "xiaciyiding": -3,
    "laoliu": 5,
    "cuofu": -5,
    "meiyingguo": 0,
    "dajiehe": 0,
    "linzhentaotao": -7,
    "fenyoushenme": 7,
    "qiguxiangdang": 1,
}

#: Chinese display names for all 22 titles (matches the ``title_defs`` seed).
TITLE_NAMES: dict[str, str] = {
    "daozhen": "到阵",
    "pozhen": "破阵",
    "duoguan": "夺冠",
    "jizhang": "击掌",
    "yongqi": "拥泣",
    "shouren": "手刃",
    "fuzhu": "伏诛",
    "nuofu": "懦夫",
    "mianzi": "都给我个面子",
    "tuojiadaikou": "拖家带口",
    "baobanhunyin": "包办婚姻",
    "yimadangxian": "一马当先",
    "mashiqianti": "马失前蹄",
    "heima": "黑马",
    "xiaciyiding": "下次一定",
    "laoliu": "老六",
    "cuofu": "错付",
    "meiyingguo": "没赢过？",
    "dajiehe": "世纪特么大和解",
    "linzhentaotao": "临阵脱逃",
    "fenyoushenme": "分有什么用？",
    "qiguxiangdang": "旗鼓相当的对手",
}

#: ``sort_no`` (1..22) for each title code.
TITLE_SORT_NO: dict[str, int] = {
    code: index + 1 for index, code in enumerate(TITLE_ORDER)
}


def title_sort_no(code: Any) -> int:
    """Return the canonical sort number for a title code (unknown -> 999)."""
    if isinstance(code, str) and code in TITLE_SORT_NO:
        return TITLE_SORT_NO[code]
    return 999


#: ``period_matches.status`` values that count as a completed result.
RESULT_STATUSES: tuple[str, ...] = ("done", "forfeit")


def match_order_key(match: Any) -> tuple[int, int]:
    """Fixed report/settlement order: 半决赛 A → 半决赛 B → 决赛."""
    stage = _get(match, "stage")
    slot = _get(match, "slot")
    try:
        slot_no = int(slot)
    except (TypeError, ValueError):
        slot_no = 0
    return (0 if stage == "semi" else 1, slot_no)


def is_countable_match(match: Any) -> bool:
    """True when a match has a usable result (``done``/``forfeit`` + winner).

    ``pending`` and ``void`` matches never produce events (FR-8.2 判负与口径).
    """
    if _get(match, "status") not in RESULT_STATUSES:
        return False
    team_a = _get(match, "team_a")
    team_b = _get(match, "team_b")
    winner = _get(match, "winner_team")
    if team_a is None or team_b is None or winner is None:
        return False
    try:
        return int(winner) in (int(team_a), int(team_b))
    except (TypeError, ValueError):
        return False


def title_scope(title_code: Any) -> str:
    """Return ``both`` / ``captain`` / ``pokemon`` for a title code or title_defs row."""
    if not isinstance(title_code, str):
        scope = _get(title_code, "scope")
        if scope is not None:
            return scope
        title_code = _get(title_code, "code")
    code = str(title_code)
    if code not in TITLE_SCOPES:
        raise KeyError(f"unknown title code: {code!r}")
    return TITLE_SCOPES[code]


def _captain_ids(captains: Any) -> set:
    """Normalize captain input (ids, rows, mapping) into a set of player ids."""
    if captains is None:
        return set()
    if isinstance(captains, (int, str)) and not isinstance(captains, bool):
        return {captains}

    if isinstance(captains, Mapping):
        # A single row mapping like {"player_id": 1, "seed_no": 1, ...}.
        if "player_id" in captains or "id" in captains:
            pid = captains.get("player_id", captains.get("id"))
            if pid is not None and not isinstance(pid, (Mapping, list, tuple, set)):
                return {pid}
        out: set = set()
        for key, value in captains.items():
            if isinstance(value, Mapping) or _is_row(value):
                pid = _get(value, "player_id")
                if pid is None:
                    pid = _get(value, "id")
                out.add(pid if pid is not None else key)
            else:
                out.add(key)
        return out

    out = set()
    for item in captains:
        if isinstance(item, Mapping) or _is_row(item):
            pid = _get(item, "player_id")
            if pid is None:
                pid = _get(item, "id")
            if pid is not None:
                out.add(pid)
        else:
            out.add(item)
    return out


def track_for_player(
    player_id: Any,
    season_captains: Any = None,
    *,
    period_captains: Any = None,
) -> str:
    """Track of a player: ``'captain'`` if a captain, else ``'pokemon'``.

    Contract §6: ``board='captain'`` iff ``player_id`` is in ``season_captains``
    (which includes withdrew history and substitute captains), else
    ``'pokemon'``. Pass ``period_captains`` for acting/顶班 seats when computing
    in-period attribution (dev-plan §5.6.1: 顶班者当期为话事人).
    """
    captains = _captain_ids(season_captains)
    if period_captains is not None:
        captains |= _captain_ids(period_captains)
    return "captain" if player_id in captains else "pokemon"


def effective_track(
    board: str | None,
    player_id: Any,
    season_captains: Any = None,
    *,
    period_captains: Any = None,
) -> str:
    """Effective track for a ``points_ledger`` row.

    Explicit ``board`` wins; ``board IS NULL`` (``once_mixed`` rows) is
    attributed at read time by whether the player is a captain.
    """
    if board in ("captain", "pokemon"):
        return board
    if board is not None:
        raise ValueError(f"invalid board: {board!r}")
    return track_for_player(
        player_id, season_captains, period_captains=period_captains
    )


# ---------------------------------------------------------------------------
# Event keys (contract §7)
# ---------------------------------------------------------------------------


def event_key(*parts: Any) -> str:
    """Join non-``None`` parts with ``':'`` (low-level builder)."""
    return ":".join(str(part) for part in parts if part is not None)


def period_event_key(period_no: int, title: str, player_id: Any) -> str:
    """Per-period key: ``p{period}:{title}:{player}``.

    Used by 到阵, 夺冠, 没赢过？, 世纪特么大和解.
    """
    return event_key(f"p{period_no}", title, player_id)


def match_event_key(period_no: int, title: str, player_id: Any, match_id: Any) -> str:
    """Per-match key: ``p{period}:{title}:{player}:{match}``.

    Used by 破阵, 击掌, 拥泣, 分有什么用？, 旗鼓相当的对手, 一马当先/马失前蹄,
    黑马/下次一定.
    """
    return event_key(f"p{period_no}", title, player_id, match_id)


def match_counterpart_event_key(
    period_no: int,
    title: str,
    player_id: Any,
    match_id: Any,
    counterpart_id: Any,
) -> str:
    """Per-match counterpart key: ``p{period}:{title}:{player}:{match}:{counterpart}``.

    Used by 手刃 / 伏诛.
    """
    return event_key(f"p{period_no}", title, player_id, match_id, counterpart_id)


def pick_event_key(
    period_no: int, title: str, captain_id: Any, pick_no: int
) -> str:
    """Per-pick key: ``p{period}:{title}:{captain}:{pick_no}``.

    Used by 懦夫, 拖家带口, 都给我个面子, 包办婚姻.
    """
    return event_key(f"p{period_no}", title, captain_id, pick_no)


def once_event_key(
    season_no: int, title: str, player_id: Any, counterpart_id: Any
) -> str:
    """One-off key: ``once:{season}:{title}:{player}:{counterpart}``.

    Used by 老六 / 错付.
    """
    return event_key("once", season_no, title, player_id, counterpart_id)


def linzhentaotao_event_key(season_no: int, player_id: Any) -> str:
    """临阵脱逃 key: ``s{season}:linzhentaotao:{player}`` (at most once per season)."""
    return event_key(f"s{season_no}", "linzhentaotao", player_id)


# ---------------------------------------------------------------------------
# Auto-assign order (timeout) / head & tail picks
# ---------------------------------------------------------------------------


def _lookup_sp(sp_map: Any, player_id: Any) -> Any:
    if sp_map is None:
        return None
    value: Any = None
    found = False
    if isinstance(sp_map, Mapping):
        if player_id in sp_map:
            value = sp_map[player_id]
            found = True
        elif str(player_id) in sp_map:
            value = sp_map[str(player_id)]
            found = True
    else:
        try:
            value = sp_map[player_id]
            found = True
        except (KeyError, IndexError, TypeError):
            found = False
    if not found or value is None:
        return None
    if isinstance(value, Mapping):
        return value.get("sp")
    if isinstance(value, (tuple, list)):
        return value[0] if value else None
    if _is_row(value):
        return _get(value, "sp")
    return value


def _pool_entry(item: Any) -> tuple[Any, Any, Any]:
    """Return ``(player_id, nickname, embedded_sp)`` for a pool entry."""
    if isinstance(item, Mapping):
        pid = item.get("player_id")
        if pid is None:
            pid = item.get("id")
        nickname = item.get("nickname")
        if nickname is None:
            nickname = item.get("name")
        return pid, nickname, item.get("sp")
    if isinstance(item, (tuple, list)):
        if len(item) >= 2:
            pid = item[0]
            nickname = item[1]
            own_sp = item[2] if len(item) >= 3 else None
            return pid, nickname, own_sp
        return (item[0] if item else None), None, None
    if isinstance(item, bool):
        return item, None, None
    if isinstance(item, (int, str)):
        return item, None, None
    pid = _get(item, "player_id")
    if pid is None:
        pid = _get(item, "id")
    return pid, _get(item, "nickname"), _get(item, "sp")


def auto_assign_order(pool: Any, sp_map: Any = None) -> list[Any]:
    """Order the remaining pool for timeout auto-assignment.

    Sorted by SP descending, ties by nickname ascending (FR-5.6). ``pool``
    entries may be ids, ``(player_id, nickname)`` pairs, or mappings/rows with
    ``player_id``/``id`` and ``nickname``; ``sp_map`` maps player id -> sp (or
    a row/tuple carrying ``sp``). Missing SP raises ``KeyError``.
    Returns the ordered list of player ids.
    """
    entries: list[tuple[Any, int, str]] = []
    for item in pool or ():
        player_id, nickname, own_sp = _pool_entry(item)
        if player_id is None:
            raise ValueError(f"pool entry missing player_id: {item!r}")
        sp_value = _lookup_sp(sp_map, player_id)
        if sp_value is None:
            sp_value = own_sp
        if sp_value is None:
            raise KeyError(f"missing SP for player {player_id!r}")
        if nickname is None:
            nickname = str(player_id)
        entries.append((player_id, int(sp_value), str(nickname)))

    entries.sort(key=lambda entry: (-entry[1], entry[2]))
    return [entry[0] for entry in entries]


def head_tail_from_picks(picks: Any, members: Any) -> tuple[Any, Any]:
    """Head (头马) and tail (自动马) picks adjusted for a match's member set.

    ``picks`` are the team's ``draft_picks`` rows (``pick_no`` + ``player_id``,
    or ``(pick_no, player_id)`` pairs). ``members`` is ``members(team, m)``.
    Head = first picked by ``pick_no`` still in ``members``; tail = last such
    picked. Returns ``(None, None)`` when none remain (FR-8.3).
    """
    member_set = set(members or ())
    ordered: list[tuple[int, Any]] = []
    for pick in picks or ():
        if isinstance(pick, (tuple, list)):
            if len(pick) < 2:
                continue
            pick_no, player_id = pick[0], pick[1]
        else:
            pick_no = _get(pick, "pick_no")
            player_id = _get(pick, "player_id")
        if pick_no is None or player_id is None:
            continue
        ordered.append((int(pick_no), player_id))

    ordered.sort(key=lambda pair: pair[0])
    remaining = [player_id for _, player_id in ordered if player_id in member_set]
    if not remaining:
        return None, None
    return remaining[0], remaining[-1]


# ---------------------------------------------------------------------------
# BT pairing expectations (dev-plan §5.3)
# ---------------------------------------------------------------------------

#: Three BT schemes expressed by seed_no pairs.
BT_SCHEMES: tuple[tuple[tuple[int, int], tuple[int, int]], ...] = (
    ((1, 2), (3, 4)),
    ((1, 3), (2, 4)),
    ((1, 4), (2, 3)),
)


def p_win(sp_i: int, sp_j: int) -> Fraction:
    """Exact win probability of team i vs team j based on total SP."""
    denominator = int(sp_i) + int(sp_j)
    if denominator <= 0:
        return Fraction(1, 2)
    return Fraction(int(sp_i), denominator)


def format_expected(value: Fraction) -> str:
    """Render an exact expected value as ``"numerator/denominator"``."""
    fraction = value if isinstance(value, Fraction) else Fraction(value)
    return f"{fraction.numerator}/{fraction.denominator}"


def bt_expected(
    team_sp_by_seed: Any,
    grudge_pairs: Any,
    schemes: Sequence[Sequence[Sequence[int]]] = BT_SCHEMES,
) -> list[Fraction]:
    """Exact expected number of grudge encounters for each scheme.

    ``team_sp_by_seed`` maps seed_no (1..4) -> total team SP (a 4-element
    sequence ordered by seed is also accepted). ``grudge_pairs`` is an iterable
    of ``(seed_a, seed_b)`` pairs, one per established grudge relation, already
    mapped to seeds; same-team pairs and seeds absent from the mapping are
    skipped. Each input pair contributes independently (two grudge relations
    between the same two teams count twice). Returns a list of
    :class:`Fraction` aligned with ``schemes`` (same order as ``BT_SCHEMES``).
    """
    if isinstance(team_sp_by_seed, Mapping):
        sp_by_seed = {int(key): int(value) for key, value in team_sp_by_seed.items()}
    else:
        values = list(team_sp_by_seed)
        if len(values) != 4:
            raise ValueError(
                f"team_sp_by_seed must have 4 seeds, got {len(values)}"
            )
        sp_by_seed = {index + 1: int(value) for index, value in enumerate(values)}

    normalized: list[tuple[int, int]] = []
    for pair in grudge_pairs or ():
        a, b = pair[0], pair[1]
        if a is None or b is None:
            continue
        a, b = int(a), int(b)
        if a == b:
            continue
        if a not in sp_by_seed or b not in sp_by_seed:
            continue
        normalized.append((a, b) if a < b else (b, a))

    results: list[Fraction] = []
    for scheme in schemes:
        pair_sets = {frozenset(pair) for pair in scheme}
        opponent: dict[int, int] = {}
        for team_a, team_b in scheme:
            opponent[int(team_a)] = int(team_b)
            opponent[int(team_b)] = int(team_a)

        expected = Fraction(0)
        for seed_u, seed_v in normalized:
            if frozenset((seed_u, seed_v)) in pair_sets:
                expected += 1
            else:
                expected += p_win(
                    sp_by_seed[seed_u], sp_by_seed[opponent[seed_u]]
                ) * p_win(sp_by_seed[seed_v], sp_by_seed[opponent[seed_v]])
        results.append(expected)
    return results


# ---------------------------------------------------------------------------
# Draft titles (P2-C, FR-8.2 #8/#9/#10/#11/#18/#19, FR-5.4 hints)
# ---------------------------------------------------------------------------

#: Points of the six draft-time captain titles (matches ``title_defs`` seed).
DRAFT_TITLE_POINTS: dict[str, int] = {
    "nuofu": -3,
    "mianzi": -3,
    "tuojiadaikou": 1,
    "baobanhunyin": 3,
    "meiyingguo": 0,
    "dajiehe": 0,
}

#: Canonical hint code order returned by :func:`draft_pick_hints`.
DRAFT_HINT_ORDER: tuple[str, ...] = (
    "nuofu",
    "mianzi",
    "tuojiadaikou",
    "baobanhunyin",
    "dajiehe",
)


def _normalized_pair(a: Any, b: Any) -> tuple[int, int] | None:
    """Normalise two player ids into ``(small, large)``; ``None`` if equal/invalid."""
    if a is None or b is None:
        return None
    try:
        ai, bi = int(a), int(b)
    except (TypeError, ValueError):
        return None
    if ai == bi:
        return None
    return (ai, bi) if ai < bi else (bi, ai)


def _relation_pair_sets(
    relations: Any,
) -> tuple[set[tuple[int, int]], set[tuple[int, int]]]:
    """Split ``season_relations`` rows (established only) into grudge/bond pairs.

    ``season_relations`` already encodes mixed fills as ``kind='grudge'`` so
    they participate automatically. Single-way relations never appear there.
    """
    grudge: set[tuple[int, int]] = set()
    bond: set[tuple[int, int]] = set()
    for row in relations or ():
        kind = _get(row, "kind")
        if kind not in ("grudge", "bond"):
            continue
        pair = _normalized_pair(_get(row, "player_a"), _get(row, "player_b"))
        if pair is None:
            continue
        (grudge if kind == "grudge" else bond).add(pair)
    return grudge, bond


def draft_pick_hints(
    captain_id: Any,
    player_id: Any,
    picked_player_ids: Any = (),
    relations: Any = (),
    *,
    remaining_count: int | None = None,
) -> list[str]:
    """Hints shown on a candidate card for the current captain (FR-5.4).

    Returns the draft title codes selecting ``player_id`` would trigger for
    ``captain_id`` (preview only; the server decides at completion):

    - ``nuofu`` / ``tuojiadaikou``: candidate is the captain's own grudge/bond;
    - ``mianzi`` / ``baobanhunyin``: candidate would complete a grudge/bond
      pair with one of the captain's already picked pokemon (``picked_player_ids``);
    - ``dajiehe``: the pool's last remaining card is the captain's own grudge —
      replaces ``nuofu`` (FR-5.4 / FR-8.2 #19).

    ``remaining_count`` is the number of still-unpicked cards in the pool
    (``1`` means this is the last card).
    """
    if captain_id is None or player_id is None:
        return []
    captain = int(captain_id)
    candidate = int(player_id)
    if captain == candidate:
        return []
    grudge_pairs, bond_pairs = _relation_pair_sets(relations)
    own_grudge = _normalized_pair(captain, candidate) in grudge_pairs
    own_bond = _normalized_pair(captain, candidate) in bond_pairs
    picked = {
        int(pid)
        for pid in (picked_player_ids or ())
        if pid is not None and int(pid) != captain and int(pid) != candidate
    }
    pair_grudge = any(
        _normalized_pair(candidate, other) in grudge_pairs for other in picked
    )
    pair_bond = any(
        _normalized_pair(candidate, other) in bond_pairs for other in picked
    )
    last_one = remaining_count is not None and int(remaining_count) <= 1

    hints: list[str] = []
    if own_grudge and not last_one:
        hints.append("nuofu")
    if pair_grudge:
        hints.append("mianzi")
    if own_bond:
        hints.append("tuojiadaikou")
    if pair_bond:
        hints.append("baobanhunyin")
    if own_grudge and last_one:
        hints.append("dajiehe")
    return hints


def draft_pick_preview(
    captain_id: Any,
    player_id: Any,
    picked_picks: Any = (),
    relations: Any = (),
    *,
    remaining_count: int | None = None,
    unpicked_ids: Any = (),
) -> list[dict[str, Any]]:
    """Structured preview for the current captain only (FR-5.4 / D6).

    Each entry: ``{other_player_id, kind, state, title_code, delta}``.

    - ``state == "ready"``: selecting this candidate now triggers the title
      (own relation with captain, pair with an already picked teammate, or
      ``dajiehe`` on the last card). ``title_code``/``delta`` populated.
    - ``state == "waiting"``: candidate has an established relation with
      another still-unpicked candidate (not the captain); it only becomes a
      future pair possibility, so ``title_code`` and ``delta`` are ``None``.
    """
    if captain_id is None or player_id is None:
        return []
    captain = int(captain_id)
    candidate = int(player_id)
    if captain == candidate:
        return []
    grudge_pairs, bond_pairs = _relation_pair_sets(relations)
    entries_picked: list[tuple[int, int]] = []
    for order, item in enumerate(picked_picks or ()):
        if isinstance(item, Mapping):
            raw_pid = _get(item, "player_id")
            raw_no = _get(item, "pick_no")
            if raw_pid is None:
                continue
            try:
                pid = int(raw_pid)
                pick_no = int(raw_no) if raw_no is not None else order + 1
            except (TypeError, ValueError):
                continue
        else:
            try:
                pid = int(item)
            except (TypeError, ValueError):
                continue
            pick_no = order + 1
        if pid == captain or pid == candidate:
            continue
        entries_picked.append((pick_no, pid))
    entries_picked.sort(key=lambda pair: (pair[0], pair[1]))
    picked_ids = {pid for _, pid in entries_picked}
    own_grudge = _normalized_pair(captain, candidate) in grudge_pairs
    own_bond = _normalized_pair(captain, candidate) in bond_pairs
    last_one = remaining_count is not None and int(remaining_count) <= 1
    preview: list[dict[str, Any]] = []

    def add(other: int, kind: str, state: str, code: str | None, delta: int | None) -> None:
        preview.append(
            {
                "other_player_id": other,
                "kind": kind,
                "state": state,
                "title_code": code,
                "delta": delta,
            }
        )

    if own_grudge and not last_one:
        add(captain, "grudge", "ready", "nuofu", DRAFT_TITLE_POINTS["nuofu"])
    for _pick_no, other in entries_picked:
        if _normalized_pair(candidate, other) in grudge_pairs:
            add(other, "grudge", "ready", "mianzi", DRAFT_TITLE_POINTS["mianzi"])
    if own_bond:
        add(captain, "bond", "ready", "tuojiadaikou", DRAFT_TITLE_POINTS["tuojiadaikou"])
    for _pick_no, other in entries_picked:
        if _normalized_pair(candidate, other) in bond_pairs:
            add(other, "bond", "ready", "baobanhunyin", DRAFT_TITLE_POINTS["baobanhunyin"])
    if own_grudge and last_one:
        add(captain, "grudge", "ready", "dajiehe", DRAFT_TITLE_POINTS["dajiehe"])

    # Future pair possibilities with other still-unpicked cards.
    others: list[int] = []
    for raw in unpicked_ids or ():
        try:
            other = int(raw)
        except (TypeError, ValueError):
            continue
        if other in (captain, candidate) or other in picked_ids or other in others:
            continue
        others.append(other)
    for other in sorted(others):
        pair = _normalized_pair(candidate, other)
        if pair in grudge_pairs:
            add(other, "grudge", "waiting", None, None)
        if pair in bond_pairs:
            add(other, "bond", "waiting", None, None)
    return preview


def draft_team_pairs(
    captain_id: Any,
    picks: Any = (),
    relations: Any = (),
    *,
    last_pick_no: int = 16,
) -> list[dict[str, Any]]:
    """Public relationship marks for one team's draft picks (D6/D7).

    Derived from the same rules as :func:`draft_title_events` (excluding
    ``meiyingguo`` which is team-level and only known at completion). Each row:
    ``{player_a, player_b, kind, formed_pick_no, title_code, delta}`` where
    ``player_a`` is the captain / earlier-picked teammate and ``player_b`` is
    the picked player at ``formed_pick_no``.
    """
    if captain_id is None:
        return []
    captain = int(captain_id)
    grudge_pairs, bond_pairs = _relation_pair_sets(relations)
    normalized: list[dict[str, Any]] = []
    for order, item in enumerate(picks or ()):
        if not isinstance(item, Mapping):
            continue
        raw_pid = _get(item, "player_id")
        raw_no = _get(item, "pick_no")
        if raw_pid is None:
            continue
        try:
            pid = int(raw_pid)
            pick_no = int(raw_no) if raw_no is not None else order + 1
        except (TypeError, ValueError):
            continue
        normalized.append({"pick_no": pick_no, "player_id": pid})
    normalized.sort(key=lambda row: (row["pick_no"], row["player_id"]))
    pairs: list[dict[str, Any]] = []

    def add(
        a: int, b: int, kind: str, formed_pick_no: int, code: str, delta: int
    ) -> None:
        pairs.append(
            {
                "player_a": a,
                "player_b": b,
                "kind": kind,
                "formed_pick_no": formed_pick_no,
                "title_code": code,
                "delta": delta,
            }
        )

    for pick in normalized:
        pid = pick["player_id"]
        pick_no = pick["pick_no"]
        if pid == captain:
            continue
        pair = _normalized_pair(captain, pid)
        if pair in grudge_pairs:
            if pick_no == int(last_pick_no):
                add(captain, pid, "grudge", pick_no, "dajiehe", DRAFT_TITLE_POINTS["dajiehe"])
            else:
                add(captain, pid, "grudge", pick_no, "nuofu", DRAFT_TITLE_POINTS["nuofu"])
        if pair in bond_pairs:
            add(captain, pid, "bond", pick_no, "tuojiadaikou", DRAFT_TITLE_POINTS["tuojiadaikou"])
    for i in range(len(normalized)):
        earlier = normalized[i]
        for j in range(i + 1, len(normalized)):
            later = normalized[j]
            pair = _normalized_pair(earlier["player_id"], later["player_id"])
            if pair is None:
                continue
            if pair in grudge_pairs:
                add(
                    earlier["player_id"],
                    later["player_id"],
                    "grudge",
                    later["pick_no"],
                    "mianzi",
                    DRAFT_TITLE_POINTS["mianzi"],
                )
            if pair in bond_pairs:
                add(
                    earlier["player_id"],
                    later["player_id"],
                    "bond",
                    later["pick_no"],
                    "baobanhunyin",
                    DRAFT_TITLE_POINTS["baobanhunyin"],
                )
    order_map = {code: idx for idx, code in enumerate(DRAFT_HINT_ORDER)}
    pairs.sort(
        key=lambda r: (
            r["formed_pick_no"],
            order_map.get(r["title_code"], 99),
            r["player_a"],
            r["player_b"],
        )
    )
    return pairs


def _normalize_draft_pick(
    item: Any, sp_by_player: Any = None
) -> dict[str, Any]:
    pick_no = _get(item, "pick_no")
    captain_id = _get(item, "captain_id")
    player_id = _get(item, "player_id")
    if pick_no is None or captain_id is None or player_id is None:
        raise ValueError(
            f"draft pick must carry pick_no/captain_id/player_id: {item!r}"
        )
    sp_value = _get(item, "sp")
    if sp_value is None and sp_by_player is not None:
        sp_value = _lookup_sp(sp_by_player, player_id)
    if sp_value is None:
        raise KeyError(f"missing SP for draft pick player {player_id!r}")
    return {
        "pick_no": int(pick_no),
        "captain_id": int(captain_id),
        "player_id": int(player_id),
        "sp": int(sp_value),
    }


def draft_title_events(
    period_no: int,
    picks: Any,
    relations: Any = (),
    *,
    sp_by_player: Any = None,
) -> list[dict[str, Any]]:
    """Compute all six draft-time title ledger events for one completed draft.

    Pure function (no DB writes) shared by P2-C completion and later settlement
    replays. ``picks`` is the complete ``draft_picks`` set for the period
    (16 rows: ``pick_no, captain_id, player_id, sp`` — rows/mappings accepted).
    ``relations`` are the season's established ``season_relations`` rows.

    Rules (FR-8.2 / dev-plan §5.5):

    - 懦夫 ``nuofu`` −3: captain picked own grudge while other cards remained
      (``pick_no < last``); one event per such pick.
    - 拖家带口 ``tuojiadaikou`` +1: captain picked own bond; one per pick.
    - 都给我个面子 ``mianzi`` −3 / 包办婚姻 ``baobanhunyin`` +3: among the
      captain's picked pokemon, every established grudge/bond pair counts once,
      regardless of adjacency/order; the event is booked on the later pick.
    - 没赢过？ ``meiyingguo`` 0: sum of the captain's 4 picked pokemon SP
      vs the average of the four teams' picked-pokemon SP sums; triggers iff
      ``4 * team_sum > total + 20`` (strictly greater than avg + 5).
    - 世纪特么大和解 ``dajiehe`` 0: the last hand's pick (pool had one card
      left) is the owner's own grudge → replaces 懦夫 for that hand.

    Event keys follow contract §7 (``p{n}:{title}:{captain}:{pick_no}`` /
    ``p{n}:{title}:{captain}``). When several grudge/bond pairs complete on
    the same pick (e.g. a 3-person pairwise triangle, where FR-8.6/TC-22 still
    require one event per pair), the first pair (smallest earlier pick_no) uses
    the plain key and additional pairs append ``:{earlier_player_id}`` so each
    pair gets its own ledger row.
    """
    normalized = [_normalize_draft_pick(item, sp_by_player) for item in picks or ()]
    if not normalized:
        return []
    normalized.sort(key=lambda entry: entry["pick_no"])
    for prev, cur in zip(normalized, normalized[1:]):
        if prev["pick_no"] == cur["pick_no"]:
            raise ValueError(f"duplicate pick_no: {cur['pick_no']}")
    grudge_pairs, bond_pairs = _relation_pair_sets(relations)
    last_pick_no = normalized[-1]["pick_no"]

    events: list[dict[str, Any]] = []
    dajiehe_captains: set[int] = set()

    # 1) Per-pick own-relation titles (nuofu / tuojiadaikou / dajiehe).
    for pick in normalized:
        captain = pick["captain_id"]
        player = pick["player_id"]
        pick_no = pick["pick_no"]
        if captain == player:
            continue
        pair = _normalized_pair(captain, player)
        own_grudge = pair in grudge_pairs
        own_bond = pair in bond_pairs
        if own_grudge and pick_no == last_pick_no:
            if captain not in dajiehe_captains:
                dajiehe_captains.add(captain)
                events.append(
                    {
                        "title_code": "dajiehe",
                        "player_id": captain,
                        "delta": DRAFT_TITLE_POINTS["dajiehe"],
                        "board": "captain",
                        "pick_no": pick_no,
                        "counterpart_id": player,
                        "event_key": period_event_key(period_no, "dajiehe", captain),
                        "note": f"最后一手（第{pick_no}手）选中自己的宿敌，不记懦夫",
                    }
                )
        elif own_grudge and pick_no < last_pick_no:
            events.append(
                {
                    "title_code": "nuofu",
                    "player_id": captain,
                    "delta": DRAFT_TITLE_POINTS["nuofu"],
                    "board": "captain",
                    "pick_no": pick_no,
                    "counterpart_id": player,
                    "event_key": pick_event_key(period_no, "nuofu", captain, pick_no),
                    "note": f"第{pick_no}手主动选中自己的宿敌",
                }
            )
        if own_bond:
            events.append(
                {
                    "title_code": "tuojiadaikou",
                    "player_id": captain,
                    "delta": DRAFT_TITLE_POINTS["tuojiadaikou"],
                    "board": "captain",
                    "pick_no": pick_no,
                    "counterpart_id": player,
                    "event_key": pick_event_key(
                        period_no, "tuojiadaikou", captain, pick_no
                    ),
                    "note": f"第{pick_no}手选中自己的羁绊",
                }
            )

    # 2) Pair titles among each captain's picked pokemon (unordered pairs).
    by_captain: dict[int, list[dict[str, Any]]] = {}
    for pick in normalized:
        by_captain.setdefault(pick["captain_id"], []).append(pick)
    for captain in sorted(by_captain):
        picked = by_captain[captain]
        completed: dict[tuple[str, int], list[tuple[int, int, int]]] = {}
        for i in range(len(picked)):
            earlier = picked[i]
            for j in range(i + 1, len(picked)):
                later = picked[j]
                pair = _normalized_pair(earlier["player_id"], later["player_id"])
                if pair is None:
                    continue
                if pair in grudge_pairs:
                    completed.setdefault(("mianzi", later["pick_no"]), []).append(
                        (earlier["pick_no"], earlier["player_id"], later["pick_no"])
                    )
                if pair in bond_pairs:
                    completed.setdefault(
                        ("baobanhunyin", later["pick_no"]), []
                    ).append(
                        (earlier["pick_no"], earlier["player_id"], later["pick_no"])
                    )
        for title_code, label in (
            ("mianzi", "宿敌"),
            ("baobanhunyin", "羁绊"),
        ):
            for later_pick_no in sorted(
                later for (kind, later) in completed if kind == title_code
            ):
                pairs = sorted(completed[(title_code, later_pick_no)])
                for index, (earlier_pick_no, earlier_player, later_pick) in enumerate(pairs):
                    if index == 0:
                        key = pick_event_key(
                            period_no, title_code, captain, later_pick_no
                        )
                    else:
                        # Same later pick completes multiple pairs (3-person
                        # pairwise / 4-person ring): keep every pair idempotent
                        # by appending the earlier member's id.
                        key = event_key(
                            f"p{period_no}",
                            title_code,
                            captain,
                            later_pick_no,
                            earlier_player,
                        )
                    events.append(
                        {
                            "title_code": title_code,
                            "player_id": captain,
                            "delta": DRAFT_TITLE_POINTS[title_code],
                            "board": "captain",
                            "pick_no": later_pick_no,
                            "counterpart_id": earlier_player,
                            "event_key": key,
                            "note": (
                                f"第{later_pick_no}手凑成{label}对"
                                f"（第{earlier_pick_no}手与第{later_pick}手）"
                            ),
                        }
                    )

    # 3) 没赢过？: captain's picked pokemon SP sum vs average of all four
    # teams' picked pokemon SP sums (captain SP is excluded; 4 * sum > total + 20).
    captains = sorted(by_captain)
    team_sums = {
        captain: sum(p["sp"] for p in by_captain[captain]) for captain in captains
    }
    total = sum(p["sp"] for p in normalized)
    for captain in captains:
        team_sum = team_sums[captain]
        if 4 * team_sum > total + 20:
            events.append(
                {
                    "title_code": "meiyingguo",
                    "player_id": captain,
                    "delta": DRAFT_TITLE_POINTS["meiyingguo"],
                    "board": "captain",
                    "pick_no": None,
                    "counterpart_id": None,
                    "event_key": period_event_key(period_no, "meiyingguo", captain),
                    "note": f"4 位宝可梦 SP 之和 {team_sum} > 四队平均 + 5",
                }
            )
    return events
