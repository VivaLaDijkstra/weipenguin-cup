"""Registration relation parsing for 微企鹅杯 S1 (pure, no DB writes).

Implements dev-plan §5.4 / contract §1:

- Relations are matched by counterpart Steam friend code (5–20 digits).
- Both sides filled the same kind -> mutual bond (ally/ally) or grudge (rival/rival).
- Mixed fills (one ally, one rival) -> grudge with ``origin='mixed'``; the
  ``a_fill`` / ``b_fill`` columns record which side filled what (used later for
  老六 +5 / 错付 −5 after both players have appeared).
- One-way fills (counterpart did not reciprocate, or counterpart is not an
  eligible registered player) are archived only and never produce a
  ``season_relations`` row.

Public API (all pure):

- :func:`normalize_relations` -> resolved deduped directed edges.
- :func:`parse_relations` -> established undirected rows (``player_a < player_b``).
- :func:`compute_season_relations` -> same rows plus ``season_id`` / ``resolved_at``
  ready to insert into ``season_relations``.
- Helpers: :func:`bond_pairs`, :func:`grudge_pairs`, :func:`bond_set`,
  :func:`grudge_set`, :func:`are_bonded`, :func:`are_grudged`, :func:`is_mixed`,
  :func:`mixed_parties`.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from app.clock import db_now

_ELIGIBLE_STATUSES = ("registered", "active")


def _get(obj: Any, key: str, default: Any = None) -> Any:
    """Read a field from a Mapping, an object with attributes, or a Row."""
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    if hasattr(obj, key):
        return getattr(obj, key)
    try:
        return obj[key]
    except (TypeError, KeyError, IndexError):
        return default


def _is_record(obj: Any) -> bool:
    if isinstance(
        obj,
        (Mapping, int, float, str, bytes, bytearray, bool, list, tuple, set, frozenset),
    ) or obj is None:
        return False
    return any(
        hasattr(obj, attr)
        for attr in (
            "id",
            "player_id",
            "nickname",
            "steam_friend_code",
            "from_player",
            "to_player",
            "to_steam_id",
            "kind",
        )
    )


def _player_is_eligible(player: Any) -> bool:
    """Eligible = status registered/active and not anonymized.

    Missing ``status`` / ``anonymized_at`` fields (minimal fixtures) are
    treated as eligible.
    """
    status = _get(player, "status")
    if status is not None and status not in _ELIGIBLE_STATUSES:
        return False
    anonymized_at = _get(player, "anonymized_at")
    if anonymized_at is not None and anonymized_at != "":
        return False
    return True


def _norm_code(value: Any) -> str | None:
    """Normalise a Steam friend code to a stripped string (``None`` if blank)."""
    if value is None:
        return None
    code = str(value).strip()
    return code or None


def _index_players(players: Any) -> tuple[set, dict[str, Any], set]:
    """Build id/Steam-code indexes from flexible ``players`` input.

    Accepts ``None``, an iterable of mapping/object rows (``id``/``player_id``
    and ``steam_friend_code``), an iterable of player ids, an iterable of
    ``(id, steam_friend_code)`` pairs, a ``{id: row}`` mapping,
    ``{id: steam_friend_code}``, or ``{steam_friend_code: id}``.

    Returns ``(eligible_ids, steam_code_to_id, ineligible_ids)``. Duplicate
    Steam codes resolve deterministically to the lowest player id.
    """
    eligible_ids: set = set()
    ineligible_ids: set = set()
    by_steam_code: dict[str, Any] = {}
    code_candidates: dict[str, list[Any]] = {}

    def add(pid: Any, steam_code: Any, row: Any) -> None:
        if pid is None:
            return
        if row is not None and not _player_is_eligible(row):
            ineligible_ids.add(pid)
            return
        eligible_ids.add(pid)
        code = _norm_code(steam_code)
        if code is not None:
            code_candidates.setdefault(code, []).append(pid)

    if players is None:
        return eligible_ids, by_steam_code, ineligible_ids

    def add_row(row: Any, fallback_id: Any = None, fallback_code: Any = None) -> None:
        pid = _get(row, "id")
        if pid is None:
            pid = _get(row, "player_id")
        if pid is None:
            pid = fallback_id
        steam_code = _get(row, "steam_friend_code")
        if steam_code is None:
            steam_code = fallback_code
        add(pid, steam_code, row)

    if isinstance(players, Mapping):
        for key, value in players.items():
            if isinstance(value, Mapping) or _is_record(value):
                add_row(value, fallback_id=None if isinstance(key, str) else key)
            elif isinstance(value, bool):
                add(key, None, {"id": key})
            elif isinstance(value, int):
                if isinstance(key, str):
                    add(value, key, None)  # {steam_code: id}
                else:
                    add(key, None, None)
            elif isinstance(value, str):
                if not isinstance(key, str):
                    add(key, value, None)  # {id: steam_code}
                else:
                    add_row({"id": None, "steam_friend_code": value}, fallback_code=key)
            else:
                add(key, None, None)
    else:
        for item in players:
            if isinstance(item, Mapping) or _is_record(item):
                add_row(item)
            elif isinstance(item, bool):
                continue
            elif isinstance(item, int):
                add(item, None, None)
            elif isinstance(item, (tuple, list)) and len(item) >= 2:
                add(item[0], item[1], None)

    for code, ids in code_candidates.items():
        try:
            by_steam_code[code] = min(ids)
        except TypeError:
            by_steam_code[code] = ids[0]

    return eligible_ids, by_steam_code, ineligible_ids


def _relation_fields(row: Any) -> tuple[Any, Any, Any, Any]:
    """Extract ``(from_player, to_player, to_steam_id, kind)`` from a raw row."""
    if isinstance(row, Mapping) or _is_record(row):
        return (
            _get(row, "from_player"),
            _get(row, "to_player"),
            _get(row, "to_steam_id"),
            _get(row, "kind"),
        )
    if isinstance(row, (tuple, list)):
        if len(row) >= 4:
            return row[0], row[1], row[2], row[3]
        if len(row) == 3:
            from_player, target, kind = row
            if isinstance(target, str):
                return from_player, None, target, kind
            return from_player, target, None, kind
    raise ValueError(f"unsupported relation row: {row!r}")


def normalize_relations(players: Any, raw_relations: Iterable[Any] | None) -> list[dict]:
    """Resolve raw ``player_relations`` rows into directed edges.

    ``players`` supplies the eligible player set used to resolve
    ``to_steam_id`` (by ``steam_friend_code``) and to drop pointers to
    withdrawn/anonymized/unknown players — pass the full eligible-registered
    list (``eligible_registered_players`` plus their Steam codes).  Pass
    ``None`` when raw rows already carry trusted ``to_player`` ids.

    Returns ``[{"from_player", "to_player", "kind"}]`` sorted by ids; self
    pointers, unresolved targets and duplicates are dropped.
    """
    eligible_ids, by_steam_code, ineligible_ids = _index_players(players)
    has_players = players is not None

    edges: dict[tuple[Any, Any], dict] = {}
    for row in raw_relations or ():
        from_player, to_player, to_steam_id, kind = _relation_fields(row)
        if from_player is None:
            continue
        if kind not in ("ally", "rival"):
            raise ValueError(f"invalid relation kind: {kind!r}")

        if has_players and from_player in ineligible_ids:
            continue

        target: Any = None
        if to_player is not None and (not has_players or to_player in eligible_ids):
            target = to_player
        elif to_steam_id is not None:
            code = _norm_code(to_steam_id)
            if code is not None:
                target = by_steam_code.get(code)

        if target is None or target == from_player:
            continue

        key = (from_player, target)
        if key not in edges:
            edges[key] = {
                "from_player": from_player,
                "to_player": target,
                "kind": kind,
            }

    try:
        return sorted(edges.values(), key=lambda e: (e["from_player"], e["to_player"]))
    except TypeError:
        return sorted(
            edges.values(),
            key=lambda e: (str(e["from_player"]), str(e["to_player"])),
        )


def parse_relations(players: Any, raw_relations: Iterable[Any] | None) -> list[dict]:
    """Classify raw registration relations into established season relations.

    Each output row is a ``season_relations`` dict without ``season_id`` /
    ``resolved_at``::

        {"player_a": int, "player_b": int, "kind": "bond"|"grudge",
         "origin": "mutual_ally"|"mutual_rival"|"mixed",
         "a_fill": "ally"|"rival", "b_fill": "ally"|"rival"}

    ``player_a < player_b``; rows are sorted by ``(player_a, player_b)``.
    One-way and unresolved fills are archived only and omitted here.
    """
    edges = normalize_relations(players, raw_relations)
    kinds: dict[tuple[Any, Any], str] = {
        (edge["from_player"], edge["to_player"]): edge["kind"] for edge in edges
    }

    pairs: set[tuple[Any, Any]] = set()
    for from_player, to_player in kinds:
        if (to_player, from_player) in kinds:
            pairs.add(
                (from_player, to_player)
                if from_player < to_player
                else (to_player, from_player)
            )

    rows: list[dict] = []
    for player_a, player_b in sorted(pairs):
        a_fill = kinds[(player_a, player_b)]
        b_fill = kinds[(player_b, player_a)]
        if a_fill == "ally" and b_fill == "ally":
            kind, origin = "bond", "mutual_ally"
        elif a_fill == "rival" and b_fill == "rival":
            kind, origin = "grudge", "mutual_rival"
        else:
            kind, origin = "grudge", "mixed"
        rows.append(
            {
                "player_a": player_a,
                "player_b": player_b,
                "kind": kind,
                "origin": origin,
                "a_fill": a_fill,
                "b_fill": b_fill,
            }
        )
    return rows


def compute_season_relations(
    players: Any,
    raw_relations: Iterable[Any] | None,
    season_id: int | None = None,
    resolved_at: str | None = None,
) -> list[dict]:
    """Return ``season_relations`` insert rows (pure; caller writes the DB).

    ``resolved_at`` defaults to :func:`app.clock.db_now`; tests may pass a
    fixed timestamp. ``season_id`` is echoed into every row (may be filled by
    the caller when omitted).
    """
    timestamp = resolved_at if resolved_at is not None else db_now()
    rows = parse_relations(players, raw_relations)
    return [
        {
            "season_id": season_id,
            "player_a": row["player_a"],
            "player_b": row["player_b"],
            "kind": row["kind"],
            "origin": row["origin"],
            "a_fill": row["a_fill"],
            "b_fill": row["b_fill"],
            "resolved_at": timestamp,
        }
        for row in rows
    ]


# -- relation-set helpers ----------------------------------------------------


def _row_pair(row: Any) -> tuple[Any, Any]:
    player_a = _get(row, "player_a")
    player_b = _get(row, "player_b")
    if player_a is None or player_b is None:
        raise ValueError(f"relation row missing player_a/player_b: {row!r}")
    return (player_a, player_b) if player_a <= player_b else (player_b, player_a)


def _pairs_of_kind(relations: Iterable[Any] | None, kind: str) -> set[tuple[Any, Any]]:
    pairs: set[tuple[Any, Any]] = set()
    for row in relations or ():
        if _get(row, "kind") == kind:
            pairs.add(_row_pair(row))
    return pairs


def bond_pairs(relations: Iterable[Any] | None) -> set[tuple[Any, Any]]:
    """Normalized ``(a, b)`` pairs (``a < b``) of established bonds."""
    return _pairs_of_kind(relations, "bond")


def grudge_pairs(relations: Iterable[Any] | None) -> set[tuple[Any, Any]]:
    """Normalized ``(a, b)`` pairs (``a < b``) of established grudges."""
    return _pairs_of_kind(relations, "grudge")


def _counterparts(relations: Iterable[Any] | None, player_id: Any, kind: str) -> set:
    out: set = set()
    for row in relations or ():
        if _get(row, "kind") != kind:
            continue
        player_a = _get(row, "player_a")
        player_b = _get(row, "player_b")
        if player_a == player_id:
            out.add(player_b)
        elif player_b == player_id:
            out.add(player_a)
    return out


def bond_set(relations: Iterable[Any] | None, player_id: Any) -> set:
    """All players bonded with ``player_id``."""
    return _counterparts(relations, player_id, "bond")


def grudge_set(relations: Iterable[Any] | None, player_id: Any) -> set:
    """All players in a grudge relation with ``player_id``."""
    return _counterparts(relations, player_id, "grudge")


def are_bonded(relations: Iterable[Any] | None, player_a: Any, player_b: Any) -> bool:
    if player_a == player_b:
        return False
    pair = (player_a, player_b) if player_a < player_b else (player_b, player_a)
    return pair in bond_pairs(relations)


def are_grudged(relations: Iterable[Any] | None, player_a: Any, player_b: Any) -> bool:
    if player_a == player_b:
        return False
    pair = (player_a, player_b) if player_a < player_b else (player_b, player_a)
    return pair in grudge_pairs(relations)


def is_mixed(relation: Any) -> bool:
    """True when the relation row is a mixed-fill grudge (origin='mixed')."""
    return _get(relation, "origin") == "mixed"


def mixed_parties(relation: Any) -> tuple[Any, Any] | None:
    """For a mixed relation return ``(laoliu_player_id, cuofu_player_id)``.

    The side that filled 宿敌 (``rival``) gets 老六 +5; the side that filled
    战友 (``ally``) gets 错付 −5. Returns ``None`` for a non-mixed row.
    """
    if not is_mixed(relation):
        return None
    player_a = _get(relation, "player_a")
    player_b = _get(relation, "player_b")
    a_fill = _get(relation, "a_fill")
    b_fill = _get(relation, "b_fill")
    if a_fill == "rival" and b_fill == "ally":
        return player_a, player_b
    if a_fill == "ally" and b_fill == "rival":
        return player_b, player_a
    return None


# ---------------------------------------------------------------------------
# Grudge board (FR-10; established relations + encounters aggregation)
# ---------------------------------------------------------------------------


def build_grudge_board(
    relations: Iterable[Any] | None,
    encounters: Iterable[Any] | None,
    settled_periods: int = 0,
) -> dict[str, Any]:
    """Build the public grudge board read model.

    Only established ``season_relations`` rows (grudge/bond) are accepted;
    one-way raw fills never reach this function.  Encounters are grouped by
    ``relation_id`` and exposed per grudge with latest period/winner plus
    total count; bonds carry no encounter fields.
    """
    enc_by_relation: dict[int, list[dict[str, Any]]] = {}
    for row in encounters or ():
        rid = _get(row, "relation_id")
        if rid is None:
            continue
        enc_by_relation.setdefault(int(rid), []).append(
            {
                "period_no": int(_get(row, "period_no")),
                "match_id": int(_get(row, "match_id")),
                "winner_player_id": int(_get(row, "winner_player_id")),
                "winner_nickname": _get(row, "winner_nickname"),
                "loser_player_id": int(_get(row, "loser_player_id")),
            }
        )

    settled = max(int(settled_periods or 0), 0)
    grudges: list[dict[str, Any]] = []
    bonds: list[dict[str, Any]] = []
    for rel in relations or ():
        kind = _get(rel, "kind")
        relation_id = int(_get(rel, "id"))
        base: dict[str, Any] = {
            "relation_id": relation_id,
            "player_a": {
                "player_id": int(_get(rel, "player_a")),
                "nickname": _get(rel, "player_a_nickname"),
            },
            "player_b": {
                "player_id": int(_get(rel, "player_b")),
                "nickname": _get(rel, "player_b_nickname"),
            },
            "origin": _get(rel, "origin"),
            "a_fill": _get(rel, "a_fill"),
            "b_fill": _get(rel, "b_fill"),
        }
        if kind == "bond":
            bonds.append(base)
            continue
        if kind != "grudge":
            continue
        rows = sorted(
            enc_by_relation.get(relation_id, []),
            key=lambda e: (e["period_no"], e["match_id"]),
        )
        periods_met = len({e["period_no"] for e in rows})
        last = rows[-1] if rows else None
        base.update(
            {
                "met": bool(rows),
                "encounter_count": len(rows),
                "periods_met": periods_met,
                "waiting_periods": 0 if rows else settled,
                "last_period_no": last["period_no"] if last else None,
                "last_winner_player_id": last["winner_player_id"] if last else None,
                "last_winner_nickname": last["winner_nickname"] if last else None,
                "encounters": rows,
            }
        )
        grudges.append(base)

    return {
        "settled_periods": settled,
        "grudges": grudges,
        "bonds": bonds,
    }
