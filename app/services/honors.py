"""P5-A: honors and hall-of-fame read model (``GET /api/honors``).

Implements FR-13.1–13.3 / ``docs/honors.md`` read-only:

- **Source of truth**: the same formal ``points_ledger`` rows and read-time
  track attribution as :mod:`app.services.standings` (``board IS NULL`` rows
  such as 老六/错付 are attributed to the captain track iff the player is in
  ``season_captains``, else pokemon; one-off rows carry ``period_id IS NULL``
  and follow the standings period convention, i.e. they are included in every
  cumulative view).  A period only produces **formal** honors after it is
  ``settled``; draft-title rows of an unsettled period never leak in.
- **Flowing honors** (流动荣誉): for each settled period ``N`` a record is
  derived "截至第 N 期":
  - 领头鹅 = cumulative total first; 话事之王 / 最强宝可梦 = cumulative
    captain / pokemon track first (candidate pool = players with at least one
    recorded ledger row on that scope, so an empty board is vacant and a
    negative top still wins).
  - 卫冕冠军 = members who received 本期「夺冠」; 当期 MVP = highest 本期分榜
    total (draft/captain selection scores included; one-off 老六/错付 rows are
    excluded because they carry ``period_id IS NULL``); 复仇者 = most 本期
    「手刃」 (at least once).
  - Ties share the same rank and following ranks skip (1, 1, 3); the full
    ``ranking`` is returned alongside the rank-1 ``players``.  ``history``
    keeps every settled period's record so a shared title stays visible after
    one player falls behind later.
- **Hall of fame** (赛季名人堂): generated only when the season is
  ``finished`` and has at least one settled period.  ``ended_early`` keeps the
  confirmed period history but leaves season awards vacant.  最强羁绊 counts
  击掌 rows deduplicated by (pair, match); 伯乐 counts distinct pokemon
  appearing with a winning captain (``queries.members``, substitutes
  included), deduplicated across periods.
- Public whitelist only: player ids and live public nicknames (anonymized
  players therefore show ``已删除-{id}``); never steam/wechat/password hashes.
"""
from __future__ import annotations

from collections import Counter
from typing import Any, Callable, Iterable, Mapping

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app import clock
from app.services import players, queries, scoring, standings

#: Canonical flowing-honor definitions in display order (docs/honors.md).
HONOR_DEFS: tuple[dict[str, Any], ...] = (
    {
        "code": "leader_goose",
        "name": "领头鹅",
        "scope": "cumulative",
        "metric": "total",
        "value_unit": "分",
        "description": "截至本期的赛季累计总榜总分最高",
    },
    {
        "code": "captain_king",
        "name": "话事之王",
        "scope": "cumulative",
        "metric": "captain_track",
        "value_unit": "分",
        "description": "截至本期的赛季累计话事人 track 最高",
    },
    {
        "code": "strongest_pokemon",
        "name": "最强宝可梦",
        "scope": "cumulative",
        "metric": "pokemon_track",
        "value_unit": "分",
        "description": "截至本期的赛季累计宝可梦 track 最高",
    },
    {
        "code": "defending_champion",
        "name": "卫冕冠军",
        "scope": "period",
        "metric": "duoguan_count",
        "value_unit": "次",
        "description": "本期获得「夺冠」称号的成员（含并列）",
    },
    {
        "code": "period_mvp",
        "name": "当期 MVP",
        "scope": "period",
        "metric": "period_total",
        "value_unit": "分",
        "description": "本期分榜积分最高（含选人得分；一次性混填分 老六/错付 只进入累计榜，不算本期）",
    },
    {
        "code": "avenger",
        "name": "复仇者",
        "scope": "period",
        "metric": "shouren_count",
        "value_unit": "次",
        "description": "本期分榜手刃次数最多（至少发生一次才颁发）",
    },
)

HONOR_BY_CODE: dict[str, dict[str, Any]] = {item["code"]: item for item in HONOR_DEFS}

#: Canonical season hall-of-fame definitions (docs/honors.md 赛季荣誉表).
HALL_OF_FAME_DEFS: tuple[dict[str, Any], ...] = (
    {
        "code": "legend_captain",
        "name": "传奇话事人",
        "scope": "season",
        "metric": "captain_track",
        "value_unit": "分",
        "description": "赛季累计话事人 track 第一",
    },
    {
        "code": "pokemon_master",
        "name": "宝可梦大师",
        "scope": "season",
        "metric": "pokemon_track",
        "value_unit": "分",
        "description": "赛季累计宝可梦 track 第一",
    },
    {
        "code": "champion_harvester",
        "name": "冠军收割机",
        "scope": "season",
        "metric": "duoguan_count",
        "value_unit": "次",
        "description": "分榜夺冠次数最高（至少发生一次才颁发）",
    },
    {
        "code": "nemesis_finisher",
        "name": "宿敌终结者",
        "scope": "season",
        "metric": "shouren_count",
        "value_unit": "次",
        "description": "分榜手刃次数最高（至少发生一次才颁发）",
    },
    {
        "code": "best_bond",
        "name": "最强羁绊",
        "scope": "season",
        "metric": "bond_wins",
        "value_unit": "局",
        "description": "共同获胜局数最多的羁绊组合，按双方与场次去重",
    },
    {
        "code": "talent_scout",
        "name": "伯乐",
        "scope": "season",
        "metric": "distinct_pokemon",
        "value_unit": "位",
        "description": "带队获胜时共同出场的不同宝可梦人数最多，按话事人统计，同一人跨期只算一次，含替补",
    },
)

HALL_OF_FAME_BY_CODE: dict[str, dict[str, Any]] = {
    item["code"]: item for item in HALL_OF_FAME_DEFS
}

PERIOD_COLUMNS = "id, season_id, period_no, status, drafted_at, settled_at"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------


def _to_int(value: Any, default: int = 0) -> int:
    try:
        if value is None or isinstance(value, bool):
            return default
        return int(value)
    except (TypeError, ValueError):
        return default


def _brief_period(period: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if period is None:
        return None
    return {
        "id": _to_int(period.get("id")),
        "period_no": _to_int(period.get("period_no")),
        "status": period.get("status"),
        "drafted_at": period.get("drafted_at"),
        "settled_at": period.get("settled_at"),
    }


def _value_label(code: str, value: int) -> str:
    if code == "leader_goose":
        return f"总分 {value} 分"
    if code in ("captain_king", "legend_captain"):
        return f"话事人 track {value} 分"
    if code in ("strongest_pokemon", "pokemon_master"):
        return f"宝可梦 track {value} 分"
    if code == "period_mvp":
        return f"本期积分 {value} 分"
    if code == "defending_champion":
        return f"夺冠 ×{value}"
    if code in ("avenger", "nemesis_finisher"):
        return f"手刃 {value} 次"
    if code == "champion_harvester":
        return f"夺冠 {value} 次"
    if code == "best_bond":
        return f"共同获胜 {value} 局"
    if code == "talent_scout":
        return f"带出 {value} 位不同宝可梦"
    return str(value)


# ---------------------------------------------------------------------------
# Ranking (competition ranking: 1, 1, 3) with deterministic ordering
# ---------------------------------------------------------------------------


def _scalar_ranking(
    candidates: Mapping[int, int], nickname_map: Mapping[int, str]
) -> list[dict[str, Any]]:
    """Rank scalar candidates highest-first; ties share a rank and skip."""
    items = sorted(
        ((int(pid), int(value)) for pid, value in candidates.items()),
        key=lambda item: (
            -item[1],
            str(nickname_map.get(item[0]) or ""),
            item[0],
        ),
    )
    ranked: list[dict[str, Any]] = []
    previous_value: int | None = None
    previous_rank = 0
    for index, (pid, value) in enumerate(items, start=1):
        if previous_value is not None and value == previous_value:
            rank = previous_rank
        else:
            rank = index
            previous_value = value
            previous_rank = rank
        ranked.append(
            {
                "player_id": pid,
                "nickname": nickname_map.get(pid),
                "rank": rank,
                "value": value,
            }
        )
    rank_counts = Counter(item["rank"] for item in ranked)
    for item in ranked:
        item["tied"] = rank_counts[item["rank"]] > 1
        item["value_label"] = ""
    return ranked


def _pair_ranking(
    pair_counts: Mapping[tuple[int, int], int],
    nickname_map: Mapping[int, str],
) -> list[dict[str, Any]]:
    """Rank (player_a, player_b) pairs by wins; ties share a rank and skip."""
    items = sorted(
        (
            (int(a), int(b), int(wins))
            for (a, b), wins in pair_counts.items()
        ),
        key=lambda item: (
            -item[2],
            str(nickname_map.get(item[0]) or ""),
            str(nickname_map.get(item[1]) or ""),
            item[0],
            item[1],
        ),
    )
    ranked: list[dict[str, Any]] = []
    previous_value: int | None = None
    previous_rank = 0
    for index, (a, b, wins) in enumerate(items, start=1):
        if previous_value is not None and wins == previous_value:
            rank = previous_rank
        else:
            rank = index
            previous_value = wins
            previous_rank = rank
        label = _value_label("best_bond", wins)
        nick_a = nickname_map.get(a)
        nick_b = nickname_map.get(b)
        ranked.append(
            {
                "pair": [a, b],
                "player_ids": [a, b],
                "rank": rank,
                "value": wins,
                "value_label": label,
                "players": [
                    {
                        "player_id": a,
                        "nickname": nick_a,
                        "rank": rank,
                        "value": wins,
                        "value_label": label,
                        "partner_id": b,
                        "partner_nickname": nick_b,
                    },
                    {
                        "player_id": b,
                        "nickname": nick_b,
                        "rank": rank,
                        "value": wins,
                        "value_label": label,
                        "partner_id": a,
                        "partner_nickname": nick_a,
                    },
                ],
            }
        )
    rank_counts = Counter(item["rank"] for item in ranked)
    for item in ranked:
        item["tied"] = rank_counts[item["rank"]] > 1
        for player_entry in item["players"]:
            player_entry["tied"] = item["tied"]
    return ranked


def _apply_ranking(
    ranking: Iterable[dict[str, Any]],
    code: str,
    enrich: Callable[[dict[str, Any]], None] | None = None,
) -> list[dict[str, Any]]:
    items = list(ranking)
    for item in items:
        item["value_label"] = _value_label(code, _to_int(item.get("value")))
        item.setdefault("tied", False)
        if enrich is not None:
            enrich(item)
    return items


def _scalar_honor(
    defn: Mapping[str, Any],
    *,
    ranking: Iterable[dict[str, Any]],
    period_no: int | None = None,
    period_id: int | None = None,
    note: str | None = None,
    enrich: Callable[[dict[str, Any]], None] | None = None,
) -> dict[str, Any]:
    items = _apply_ranking(ranking, str(defn["code"]), enrich=enrich)
    top = [item for item in items if item["rank"] == 1]
    tied = len(top) > 1
    vacant = not top
    return {
        "code": defn["code"],
        "name": defn["name"],
        "description": defn["description"],
        "scope": defn.get("scope", "season"),
        "metric": defn["metric"],
        "value_unit": defn.get("value_unit", ""),
        "period_no": period_no,
        "period_id": period_id,
        "vacant": vacant,
        "tied": tied,
        "shared_rank": 1 if top else None,
        "players": top,
        "pairs": [],
        "ranking": items,
        "note": note if vacant else None,
    }


def _pair_honor(
    defn: Mapping[str, Any],
    *,
    ranking: Iterable[dict[str, Any]],
    note: str | None = None,
) -> dict[str, Any]:
    items = list(ranking)
    top = [item for item in items if item["rank"] == 1]
    tied = len(top) > 1
    vacant = not top
    players = [
        player_entry
        for item in top
        for player_entry in item.get("players", [])
    ]
    return {
        "code": defn["code"],
        "name": defn["name"],
        "description": defn["description"],
        "scope": defn.get("scope", "season"),
        "metric": defn["metric"],
        "value_unit": defn.get("value_unit", ""),
        "period_no": None,
        "period_id": None,
        "vacant": vacant,
        "tied": tied,
        "shared_rank": 1 if top else None,
        "players": players,
        "pairs": top,
        "ranking": items,
        "note": note if vacant else None,
    }


# ---------------------------------------------------------------------------
# Aggregation
# ---------------------------------------------------------------------------


def _aggregate_rows(
    rows: Iterable[Mapping[str, Any]], season_caps: set[int]
) -> dict[int, dict[str, int]]:
    acc: dict[int, dict[str, int]] = {}
    for row in rows or ():
        pid_raw = row.get("player_id")
        if pid_raw is None:
            continue
        pid = int(pid_raw)
        delta = _to_int(row.get("delta"))
        track = scoring.effective_track(row.get("board"), pid, season_caps)
        entry = acc.setdefault(
            pid,
            {
                "total": 0,
                "track_captain": 0,
                "track_pokemon": 0,
                "captain_rows": 0,
                "pokemon_rows": 0,
            },
        )
        entry["total"] += delta
        if track == "captain":
            entry["track_captain"] += delta
            entry["captain_rows"] += 1
        else:
            entry["track_pokemon"] += delta
            entry["pokemon_rows"] += 1
    return acc


def _track_enricher(
    acc: Mapping[int, Mapping[str, int]]
) -> Callable[[dict[str, Any]], None]:
    def enrich(item: dict[str, Any]) -> None:
        data = acc.get(int(item["player_id"])) or {}
        item["total"] = int(data.get("total", 0))
        item["track_captain"] = int(data.get("track_captain", 0))
        item["track_pokemon"] = int(data.get("track_pokemon", 0))

    return enrich


def _cumulative_track_candidates(
    acc: Mapping[int, Mapping[str, int]], track: str
) -> dict[int, int]:
    if track == "captain":
        return {
            pid: int(data["track_captain"])
            for pid, data in acc.items()
            if int(data.get("captain_rows", 0)) > 0
        }
    return {
        pid: int(data["track_pokemon"])
        for pid, data in acc.items()
        if int(data.get("pokemon_rows", 0)) > 0
    }


# ---------------------------------------------------------------------------
# Flowing honors records
# ---------------------------------------------------------------------------


def _vacant_honor_entries(
    *, period_no: int | None, period_id: int | None, note: str
) -> list[dict[str, Any]]:
    return [
        _scalar_honor(
            defn,
            ranking=[],
            period_no=period_no,
            period_id=period_id,
            note=note,
        )
        for defn in HONOR_DEFS
    ]


def _build_period_record(
    period: Mapping[str, Any],
    *,
    ledger_rows: list[dict[str, Any]],
    settled_period_ids: set[int],
    season_caps: set[int],
    nickname_map: Mapping[int, str],
) -> dict[str, Any]:
    period_no = _to_int(period.get("period_no"))
    period_id = _to_int(period.get("id"))

    # 截至本期累计: rows of settled periods up to N plus one-off NULL rows
    # that already existed by this period's settlement time (later-period
    # NULL rows must not rewrite earlier history).
    settled_cutoff = period.get("settled_at")

    def _null_row_in_scope(row: Mapping[str, Any]) -> bool:
        if not settled_cutoff:
            return True
        created = row.get("created_at")
        if not created:
            return True
        return str(created) <= str(settled_cutoff)

    cumulative_rows = [
        row
        for row in ledger_rows
        if (row.get("period_id") is None and _null_row_in_scope(row))
        or (
            row.get("period_no") is not None
            and _to_int(row.get("period_no")) <= period_no
            and _to_int(row.get("period_id")) in settled_period_ids
        )
    ]
    cumulative_acc = _aggregate_rows(cumulative_rows, season_caps)
    enrich_cumulative = _track_enricher(cumulative_acc)

    leader_ranking = _scalar_ranking(
        {pid: int(data["total"]) for pid, data in cumulative_acc.items()},
        nickname_map,
    )
    captain_ranking = _scalar_ranking(
        _cumulative_track_candidates(cumulative_acc, "captain"), nickname_map
    )
    pokemon_ranking = _scalar_ranking(
        _cumulative_track_candidates(cumulative_acc, "pokemon"), nickname_map
    )

    # 本期分榜: rows strictly attached to this settled period (period_id = id).
    # One-off rows (老六/错付/临阵脱逃) carry period_id NULL and are excluded
    # from the period board / MVP / 复仇者.
    period_rows = [
        row
        for row in ledger_rows
        if row.get("period_id") is not None
        and _to_int(row.get("period_id")) == period_id
    ]
    champion_ids = sorted(
        {
            int(row["player_id"])
            for row in period_rows
            if row.get("title_code") == "duoguan" and row.get("player_id") is not None
        }
    )
    champion_ranking = _scalar_ranking(
        {pid: 1 for pid in champion_ids}, nickname_map
    )

    period_acc = _aggregate_rows(period_rows, season_caps)
    enrich_period = _track_enricher(period_acc)
    mvp_ranking = _scalar_ranking(
        {pid: int(data["total"]) for pid, data in period_acc.items()},
        nickname_map,
    )

    shouren_counts = Counter(
        int(row["player_id"])
        for row in period_rows
        if row.get("title_code") == "shouren" and row.get("player_id") is not None
    )
    avenger_ranking = _scalar_ranking(
        {pid: count for pid, count in shouren_counts.items() if count >= 1},
        nickname_map,
    )

    honors = [
        _scalar_honor(
            HONOR_BY_CODE["leader_goose"],
            ranking=leader_ranking,
            period_no=period_no,
            period_id=period_id,
            note="尚无累计积分记录",
            enrich=enrich_cumulative,
        ),
        _scalar_honor(
            HONOR_BY_CODE["captain_king"],
            ranking=captain_ranking,
            period_no=period_no,
            period_id=period_id,
            note="尚无话事人 track 累计记录",
            enrich=enrich_cumulative,
        ),
        _scalar_honor(
            HONOR_BY_CODE["strongest_pokemon"],
            ranking=pokemon_ranking,
            period_no=period_no,
            period_id=period_id,
            note="尚无宝可梦 track 累计记录",
            enrich=enrich_cumulative,
        ),
        _scalar_honor(
            HONOR_BY_CODE["defending_champion"],
            ranking=champion_ranking,
            period_no=period_no,
            period_id=period_id,
            note="本期无「夺冠」成员记录",
        ),
        _scalar_honor(
            HONOR_BY_CODE["period_mvp"],
            ranking=mvp_ranking,
            period_no=period_no,
            period_id=period_id,
            note="本期分榜尚无积分记录",
            enrich=enrich_period,
        ),
        _scalar_honor(
            HONOR_BY_CODE["avenger"],
            ranking=avenger_ranking,
            period_no=period_no,
            period_id=period_id,
            note="本期尚无手刃记录（至少发生一次才颁发）",
        ),
    ]
    return {
        "period_no": period_no,
        "period_id": period_id,
        "settled_at": period.get("settled_at"),
        "honors": honors,
    }


# ---------------------------------------------------------------------------
# Season hall of fame
# ---------------------------------------------------------------------------


def _bond_pair_ranking(
    settled_rows: Iterable[Mapping[str, Any]],
    nickname_map: Mapping[int, str],
) -> list[dict[str, Any]]:
    """最强羁绊: 击掌 rows deduplicated by (pair, match)."""
    seen: set[tuple[int, int, Any]] = set()
    pair_counts: Counter[tuple[int, int]] = Counter()
    for row in settled_rows:
        if row.get("title_code") != "jizhang":
            continue
        pid_raw = row.get("player_id")
        counterpart_raw = row.get("counterpart_id")
        if pid_raw is None or counterpart_raw is None:
            continue
        pid = int(pid_raw)
        counterpart = int(counterpart_raw)
        if pid == counterpart:
            continue
        a, b = (pid, counterpart) if pid < counterpart else (counterpart, pid)
        match_id = row.get("match_id")
        match_key: Any = (
            int(match_id) if match_id is not None else f"row:{row.get('id')}"
        )
        key = (a, b, match_key)
        if key in seen:
            continue
        seen.add(key)
        pair_counts[(a, b)] += 1
    return _pair_ranking(pair_counts, nickname_map)


def _settled_winning_matches(
    conn: Connection, season_id: int
) -> list[dict[str, Any]]:
    """Winning (done/forfeit) teams of settled-period matches with their captain."""
    rows = conn.execute(
        text(
            "SELECT pm.id AS match_id, pm.team_a, pm.team_b, pm.winner_team, "
            "       pt.captain_id "
            "  FROM period_matches pm "
            "  JOIN periods p ON p.id = pm.period_id "
            "  JOIN period_teams pt ON pt.id = pm.winner_team "
            " WHERE p.season_id = :sid AND p.status = 'settled' "
            "   AND pm.status IN ('done', 'forfeit') "
            "   AND pm.winner_team IS NOT NULL "
            " ORDER BY p.period_no, pm.id"
        ),
        {"sid": int(season_id)},
    ).mappings().all()
    return [dict(row) for row in rows]


def _bond_ranking_from_matches(
    conn: Connection,
    season_id: int,
    nickname_map: Mapping[int, str],
) -> list[dict[str, Any]]:
    """Fallback 最强羁绊 source: established bonds co-appearing on winning teams.

    Used only when no 击掌 ledger rows exist (e.g. minimal synthetic fixtures);
    real settled data always books 击掌 rows for every bond win.
    """
    bonds = conn.execute(
        text(
            "SELECT player_a, player_b FROM season_relations "
            " WHERE season_id = :sid AND kind = 'bond' ORDER BY id"
        ),
        {"sid": int(season_id)},
    ).mappings().all()
    pairs = set()
    for row in bonds:
        a, b = int(row["player_a"]), int(row["player_b"])
        if a == b:
            continue
        pairs.add((a, b) if a < b else (b, a))
    if not pairs:
        return []
    seen: set[tuple[int, int, int]] = set()
    pair_counts: Counter[tuple[int, int]] = Counter()
    for row in _settled_winning_matches(conn, season_id):
        team_a, team_b, winner = row.get("team_a"), row.get("team_b"), row.get("winner_team")
        if team_a is None or team_b is None or winner is None:
            continue
        try:
            if int(winner) not in (int(team_a), int(team_b)):
                continue
            member_ids = queries.members(conn, int(winner), int(row["match_id"]))
        except (LookupError, ValueError, TypeError):
            continue
        members = {int(pid) for pid in member_ids if pid is not None}
        match_id = int(row["match_id"])
        for a, b in pairs:
            if a in members and b in members:
                key = (a, b, match_id)
                if key in seen:
                    continue
                seen.add(key)
                pair_counts[(a, b)] += 1
    return _pair_ranking(pair_counts, nickname_map)


def _talent_scout_sets(
    conn: Connection, season_id: int
) -> dict[int, set[int]]:
    """伯乐: per captain, distinct pokemon in winning teams (settled matches)."""
    captains: dict[int, set[int]] = {}
    for row in _settled_winning_matches(conn, season_id):
        team_a = row.get("team_a")
        team_b = row.get("team_b")
        winner = row.get("winner_team")
        if team_a is None or team_b is None or winner is None:
            continue
        try:
            if int(winner) not in (int(team_a), int(team_b)):
                continue
            captain_id = int(row["captain_id"])
            member_ids = queries.members(conn, int(winner), int(row["match_id"]))
        except (LookupError, ValueError, TypeError):
            continue
        pokemon = {
            int(pid) for pid in member_ids if pid is not None and int(pid) != captain_id
        }
        if pokemon:
            captains.setdefault(captain_id, set()).update(pokemon)
    return captains


def _build_hall_of_fame(
    conn: Connection,
    season: Mapping[str, Any],
    settled_periods: list[dict[str, Any]],
    ledger_rows: list[dict[str, Any]],
    season_caps: set[int],
    nickname_map: Mapping[int, str],
) -> dict[str, Any]:
    status = season.get("status")
    if status == "ended_early":
        return {
            "available": False,
            "ended_early": True,
            "message": "赛季提前结束，已确认各期荣誉保留，赛季大奖空缺。",
            "entries": [],
        }
    if status != "finished":
        return {
            "available": False,
            "ended_early": False,
            "message": "赛季尚未结束，名人堂待完赛后生成。",
            "entries": [],
        }
    if not settled_periods:
        return {
            "available": False,
            "ended_early": False,
            "message": "赛季尚无已结算期次，名人堂待正式结算后生成。",
            "entries": [],
        }

    season_id = _to_int(season.get("id"))
    settled_ids = {_to_int(period.get("id")) for period in settled_periods}
    hall_rows = [
        row
        for row in ledger_rows
        if row.get("period_id") is None
        or _to_int(row.get("period_id")) in settled_ids
    ]
    settled_rows = [
        row
        for row in ledger_rows
        if row.get("period_id") is not None
        and _to_int(row.get("period_id")) in settled_ids
    ]

    cumulative_acc = _aggregate_rows(hall_rows, season_caps)
    enrich_cumulative = _track_enricher(cumulative_acc)
    legend_ranking = _scalar_ranking(
        _cumulative_track_candidates(cumulative_acc, "captain"), nickname_map
    )
    master_ranking = _scalar_ranking(
        _cumulative_track_candidates(cumulative_acc, "pokemon"), nickname_map
    )

    duoguan_counts = Counter(
        int(row["player_id"])
        for row in settled_rows
        if row.get("title_code") == "duoguan" and row.get("player_id") is not None
    )
    harvester_ranking = _scalar_ranking(
        {pid: count for pid, count in duoguan_counts.items() if count >= 1},
        nickname_map,
    )

    shouren_counts = Counter(
        int(row["player_id"])
        for row in settled_rows
        if row.get("title_code") == "shouren" and row.get("player_id") is not None
    )
    finisher_ranking = _scalar_ranking(
        {pid: count for pid, count in shouren_counts.items() if count >= 1},
        nickname_map,
    )

    bond_ranking = _bond_pair_ranking(settled_rows, nickname_map)
    if not bond_ranking:
        bond_ranking = _bond_ranking_from_matches(conn, season_id, nickname_map)

    scout_sets = _talent_scout_sets(conn, season_id)
    scout_ranking = _scalar_ranking(
        {cid: len(pids) for cid, pids in scout_sets.items() if pids},
        nickname_map,
    )

    def enrich_scout(item: dict[str, Any]) -> None:
        pids = sorted(
            scout_sets.get(int(item["player_id"]), set()),
            key=lambda pid: (str(nickname_map.get(pid) or ""), pid),
        )
        item["pokemon_count"] = len(pids)
        item["pokemon"] = [
            {"player_id": pid, "nickname": nickname_map.get(pid)} for pid in pids
        ]

    entries = [
        _scalar_honor(
            HALL_OF_FAME_BY_CODE["legend_captain"],
            ranking=legend_ranking,
            note="赛季暂无话事人 track 累计记录",
            enrich=enrich_cumulative,
        ),
        _scalar_honor(
            HALL_OF_FAME_BY_CODE["pokemon_master"],
            ranking=master_ranking,
            note="赛季暂无宝可梦 track 累计记录",
            enrich=enrich_cumulative,
        ),
        _scalar_honor(
            HALL_OF_FAME_BY_CODE["champion_harvester"],
            ranking=harvester_ranking,
            note="赛季尚无「夺冠」记录（至少发生一次才颁发）",
        ),
        _scalar_honor(
            HALL_OF_FAME_BY_CODE["nemesis_finisher"],
            ranking=finisher_ranking,
            note="赛季尚无「手刃」记录（至少发生一次才颁发）",
        ),
        _pair_honor(
            HALL_OF_FAME_BY_CODE["best_bond"],
            ranking=bond_ranking,
            note="赛季无共同获胜的羁绊组合（至少获胜 1 局才颁发）",
        ),
        _scalar_honor(
            HALL_OF_FAME_BY_CODE["talent_scout"],
            ranking=scout_ranking,
            note="赛季无带队获胜记录（至少 1 位宝可梦才颁发）",
            enrich=enrich_scout,
        ),
    ]
    return {
        "available": True,
        "ended_early": False,
        "message": None,
        "entries": entries,
    }


# ---------------------------------------------------------------------------
# Public payload
# ---------------------------------------------------------------------------


def _empty_payload() -> dict[str, Any]:
    return {
        "season": None,
        "period_filter": "all",
        "scope": "all",
        "period": None,
        "latest_period": None,
        "latest_settled_period": None,
        "status": "empty",
        "has_settled": False,
        "settled_periods": 0,
        "honors": _vacant_honor_entries(
            period_no=None,
            period_id=None,
            note="赛季尚未初始化，暂无可颁发的荣誉。",
        ),
        "history": [],
        "hall_of_fame": {
            "available": False,
            "ended_early": False,
            "message": "赛季尚未初始化，名人堂待完赛后生成。",
            "entries": [],
        },
        "generated_at": clock.db_now(),
    }


def get_honors(conn: Connection, *, period: Any = "all") -> dict[str, Any]:
    """Build the public ``GET /api/honors?period=all|N`` payload (read-only)."""
    scope_kind, scope_period_no = standings._parse_period(period)
    season = players.latest_season(conn)
    if season is None:
        if scope_kind == "period":
            raise standings._error(404, "期次不存在", "not_found")
        return _empty_payload()

    sid = int(season["id"])
    period_rows = [
        dict(row)
        for row in conn.execute(
            text(
                f"SELECT {PERIOD_COLUMNS} FROM periods "
                " WHERE season_id = :sid ORDER BY period_no, id"
            ),
            {"sid": sid},
        ).mappings().all()
    ]
    target_period: dict[str, Any] | None = None
    if scope_kind == "period":
        target_period = next(
            (
                row
                for row in period_rows
                if _to_int(row.get("period_no")) == int(scope_period_no)
            ),
            None,
        )
        if target_period is None:
            raise standings._error(404, "期次不存在", "not_found")
    latest_period = period_rows[-1] if period_rows else None
    settled_periods = sorted(
        [row for row in period_rows if row.get("status") == "settled"],
        key=lambda row: (_to_int(row.get("period_no")), _to_int(row.get("id"))),
    )
    settled_period_ids = {_to_int(row.get("id")) for row in settled_periods}

    ledger_rows = standings.load_ledger_rows(conn, sid)
    nickname_map = standings.load_nicknames(conn)

    # Each historical record attributes once_mixed rows with the captain
    # identity elected by that period's ``settled_at`` (ever-elected
    # semantics: later withdrawals do not flip attribution); later promotions
    # therefore never rewrite an already-settled period.
    history = [
        _build_period_record(
            row,
            ledger_rows=ledger_rows,
            settled_period_ids=settled_period_ids,
            season_caps=standings.season_captain_ids(
                conn, sid, as_of=row.get("settled_at") or None
            ),
            nickname_map=nickname_map,
        )
        for row in settled_periods
    ]
    history_by_no = {record["period_no"]: record for record in history}

    if scope_kind == "period":
        assert target_period is not None
        target_no = _to_int(target_period.get("period_no"))
        if (
            target_period.get("status") == "settled"
            and target_no in history_by_no
        ):
            honors = history_by_no[target_no]["honors"]
            status = "official"
        else:
            honors = _vacant_honor_entries(
                period_no=target_no,
                period_id=_to_int(target_period.get("id")),
                note=f"第 {target_no} 期尚未结算，正式荣誉将在结算后生成。",
            )
            status = "pending"
    else:
        if history:
            honors = history[-1]["honors"]
            status = "official"
        else:
            honors = _vacant_honor_entries(
                period_no=None,
                period_id=None,
                note="尚无已结算期次，正式荣誉将在首期结算后生成。",
            )
            status = "pending"

    hall_of_fame = _build_hall_of_fame(
        conn,
        season,
        settled_periods,
        ledger_rows,
        standings.season_captain_ids(conn, sid),
        nickname_map,
    )

    return {
        "season": {
            "id": sid,
            "name": season.get("name"),
            "status": season.get("status"),
            "periods_total": season.get("periods_total"),
        },
        "period_filter": "all" if scope_kind == "all" else int(scope_period_no),
        "scope": "all" if scope_kind == "all" else int(scope_period_no),
        "period": _brief_period(target_period) if scope_kind == "period" else None,
        "latest_period": _brief_period(latest_period),
        "latest_settled_period": (
            _brief_period(settled_periods[-1]) if settled_periods else None
        ),
        "status": status,
        "has_settled": bool(settled_periods),
        "settled_periods": len(settled_periods),
        "honors": honors,
        "history": history,
        "hall_of_fame": hall_of_fame,
        "generated_at": clock.db_now(),
    }
