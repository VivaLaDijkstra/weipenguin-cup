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
