"""P4-A tests: 22-title settlement engine, idempotency, snapshots, pure rules.

Covers FR-7.3/7.4/7.5/7.6, FR-8.1–8.9, TC-21–24, TC-28–30, TC-43, contract
§4/§5/§6/§7: pure event computation for every match-scoped title, draft title
replay, once_mixed 老六/错付, forfeit/void, substitute/less_one timing,
head/tail fallback, draft-title preservation, preview not writing, settle
snapshot/audit, idempotent repeats, preconditions and terminal-season guards.
"""
from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text

from app import clock, db
from app.services import scoring, settlement
from tests.p4_helpers import (
    DAY_MS,
    FIXED_NOW_MS,
    SNAKE,
    add_relation,
    iso,
    ledger_rows,
    ops_login,
    post_result,
    rows,
    scalar,
    seed_scene,
    settle,
    insert_ledger,
)


# ---------------------------------------------------------------------------
# Pure event-generation helpers
# ---------------------------------------------------------------------------


def _team(tid: int, seed: int, captain: int, team_sp: int | None = None):
    return {
        "id": tid,
        "seed_no": seed,
        "captain_id": captain,
        "team_sp": team_sp,
    }


def _match(mid: int, stage: str, slot: int, a: int, b: int, winner: int | None, status: str = "done"):
    return {
        "id": mid,
        "stage": stage,
        "slot": slot,
        "team_a": a,
        "team_b": b,
        "winner_team": winner,
        "status": status,
    }


def _pick(pick_no: int, team_id: int, captain_id: int, player_id: int):
    return {
        "pick_no": pick_no,
        "team_id": team_id,
        "captain_id": captain_id,
        "player_id": player_id,
        "sp": 10,
    }


def _keys(events):
    return [e["event_key"] for e in events]


def _by_title(events, title):
    return [e for e in events if e["title_code"] == title]


def _play_bracket(client, period_id: int, *, played_at: Any = None, final_status: str = "done"):
    """Record both semis (team_a wins) and the final (backfilled team_a wins)."""
    match_rows = rows(
        "SELECT * FROM period_matches WHERE period_id = :p "
        " ORDER BY CASE stage WHEN 'semi' THEN 0 ELSE 1 END, slot, id",
        {"p": period_id},
    )
    for m in [row for row in match_rows if row["stage"] == "semi"]:
        post_result(client, m["id"], m["team_a"], played_at=played_at)
    final_row = rows(
        "SELECT * FROM period_matches WHERE period_id = :p AND stage = 'final'",
        {"p": period_id},
    )[0]
    assert final_row["team_a"] is not None and final_row["team_b"] is not None
    post_result(
        client,
        final_row["id"],
        final_row["team_a"],
        status=final_status,
        played_at=played_at,
    )


def test_pure_match_events_all_titles_and_scope_boards():
    # Team 1: captain 1 + picks 11,12,13,14 (head=11 pick1, tail=14 pick4).
    # Team 2: captain 2 + picks 21,22,23,24.
    # Bond 11-12 same team; grudge 13-21 opposing; grudge 1-2 opposing.
    teams = [_team(1, 1, 1, 100), _team(2, 2, 2, 80)]
    picks = [
        _pick(1, 1, 1, 11),
        _pick(2, 2, 2, 21),
        _pick(3, 1, 1, 12),
        _pick(4, 2, 2, 22),
        _pick(5, 1, 1, 13),
        _pick(6, 2, 2, 23),
        _pick(7, 1, 1, 14),
        _pick(8, 2, 2, 24),
    ]
    relations = [
        {"id": 1, "player_a": 11, "player_b": 12, "kind": "bond"},
        {"id": 2, "player_a": 13, "player_b": 21, "kind": "grudge"},
        {"id": 3, "player_a": 1, "player_b": 2, "kind": "grudge"},
    ]
    matches = [
        _match(101, "semi", 1, 1, 2, 2, status="forfeit"),  # team 2 wins by forfeit
    ]
    members = {
        101: {1: {1, 11, 12, 13, 14}, 2: {2, 21, 22, 23, 24}},
    }
    events, encounters = settlement.compute_match_events(
        1,
        matches=matches,
        teams=teams,
        picks=picks,
        relations=relations,
        members_by_match=members,
        board_of=lambda pid: "captain" if pid in (1, 2) else "pokemon",
        season_id=5,
        period_id=7,
    )
    keys = _keys(events)
    assert len(keys) == len(set(keys))

    # 到阵 once for everyone in the match; board follows identity.
    daozhen = _by_title(events, "daozhen")
    assert len(daozhen) == 10
    daozhen_by_player = {e["player_id"]: e for e in daozhen}
    assert daozhen_by_player[1]["board"] == "captain"
    assert daozhen_by_player[11]["board"] == "pokemon"
    assert daozhen_by_player[2]["delta"] == 1
    assert all(e["match_id"] == 101 for e in daozhen)

    # 破阵 for team 2 winner (forfeit counts); no 夺冠 (semi) / no 击掌.
    pozhen = _by_title(events, "pozhen")
    assert {e["player_id"] for e in pozhen} == {2, 21, 22, 23, 24}
    assert all(e["delta"] == 3 for e in pozhen)
    assert _by_title(events, "duoguan") == []
    assert _by_title(events, "jizhang") == []
    # Bond pair 11-12 is on the losing team -> 拥泣 both, -5.
    yongqi = _by_title(events, "yongqi")
    assert {e["player_id"] for e in yongqi} == {11, 12}
    assert all(e["delta"] == -5 for e in yongqi)
    assert all(e["counterpart_id"] in (11, 12) for e in yongqi)

    # 手刃 / 伏诛: team 2 won, so 21 手刃 13; 13 伏诛. Also 2 手刃 1 / 1 伏诛 2.
    shouren = {(e["player_id"], e["counterpart_id"]) for e in _by_title(events, "shouren")}
    fuzhu = {(e["player_id"], e["counterpart_id"]) for e in _by_title(events, "fuzhu")}
    assert shouren == {(21, 13), (2, 1)}
    assert fuzhu == {(13, 21), (1, 2)}
    assert all(
        e["event_key"] == f"p1:shouren:{e['player_id']}:101:{e['counterpart_id']}"
        for e in _by_title(events, "shouren")
    )
    assert len(encounters) == 2
    assert {(c["relation_id"], c["winner_id"], c["loser_id"]) for c in encounters} == {
        (2, 21, 13),
        (3, 2, 1),
    }

    # Head/tail: global head 11 is team 1 (lost) -> 马失前蹄; global tail 24 is
    # team 2 (won) -> 黑马.
    assert [(e["player_id"], e["delta"]) for e in _by_title(events, "mashiqianti")] == [
        (11, -3)
    ]
    assert [(e["player_id"], e["delta"]) for e in _by_title(events, "heima")] == [
        (24, 3)
    ]
    assert _by_title(events, "yimadangxian") == []
    assert _by_title(events, "xiaciyiding") == []
    # 分有什么用? team 2 SP 80 <= 100-10 -> winner's pokemon only (captain 2 excluded).
    assert {e["player_id"] for e in _by_title(events, "fenyoushenme")} == {
        21,
        22,
        23,
        24,
    }
    assert all(e["board"] == "pokemon" for e in _by_title(events, "fenyoushenme"))
    # diff 20 > 5 -> no 旗鼓相当.
    assert _by_title(events, "qiguxiangdang") == []
    # Omitted draft/once titles are never generated by compute_match_events.
    for code in ("nuofu", "mianzi", "tuojiadaikou", "baobanhunyin", "meiyingguo", "dajiehe", "laoliu", "cuofu", "linzhentaotao"):
        assert _by_title(events, code) == []


def test_pure_sp_boundaries_and_qiguxiangdang():
    teams = [_team(1, 1, 1, 110), _team(2, 2, 2, 100)]
    picks = [
        _pick(1, 1, 1, 11),
        _pick(2, 2, 2, 21),
        _pick(3, 1, 1, 12),
        _pick(4, 2, 2, 22),
    ]
    # Winner team 2 has SP 100 vs 110: exactly 10 lower -> triggers both?
    # 100 <= 110-10 -> 分有什么用; abs diff 10 > 5 -> no 旗鼓相当.
    events, _ = settlement.compute_match_events(
        1,
        matches=[_match(1, "final", 1, 1, 2, 2)],
        teams=teams,
        picks=picks,
        relations=[],
        members_by_match={1: {1: {1, 11, 12}, 2: {2, 21, 22}}},
        board_of=lambda pid: "captain" if pid in (1, 2) else "pokemon",
    )
    assert {e["player_id"] for e in _by_title(events, "fenyoushenme")} == {21, 22}
    assert _by_title(events, "qiguxiangdang") == []

    # Lower by 9 -> neither.
    teams[0]["team_sp"] = 109
    events, _ = settlement.compute_match_events(
        1,
        matches=[_match(1, "final", 1, 1, 2, 2)],
        teams=teams,
        picks=picks,
        relations=[],
        members_by_match={1: {1: {1, 11, 12}, 2: {2, 21, 22}}},
        board_of=lambda pid: "captain" if pid in (1, 2) else "pokemon",
    )
    assert _by_title(events, "fenyoushenme") == []
    assert _by_title(events, "qiguxiangdang") == []

    # Diff exactly 5 -> 旗鼓相当 only.
    teams[0]["team_sp"] = 105
    events, _ = settlement.compute_match_events(
        1,
        matches=[_match(1, "final", 1, 1, 2, 2)],
        teams=teams,
        picks=picks,
        relations=[],
        members_by_match={1: {1: {1, 11, 12}, 2: {2, 21, 22}}},
        board_of=lambda pid: "captain" if pid in (1, 2) else "pokemon",
    )
    assert {e["player_id"] for e in _by_title(events, "qiguxiangdang")} == {21, 22}
    assert _by_title(events, "fenyoushenme") == []

    # Winner higher by 5 -> 旗鼓相当 also triggers (abs diff <= 5).
    teams[0]["team_sp"] = 95
    events, _ = settlement.compute_match_events(
        1,
        matches=[_match(1, "final", 1, 1, 2, 2)],
        teams=teams,
        picks=picks,
        relations=[],
        members_by_match={1: {1: {1, 11, 12}, 2: {2, 21, 22}}},
        board_of=lambda pid: "captain" if pid in (1, 2) else "pokemon",
    )
    assert {e["player_id"] for e in _by_title(events, "qiguxiangdang")} == {21, 22}
    assert _by_title(events, "fenyoushenme") == []

    # Diff 6 -> none.
    teams[0]["team_sp"] = 94
    events, _ = settlement.compute_match_events(
        1,
        matches=[_match(1, "final", 1, 1, 2, 2)],
        teams=teams,
        picks=picks,
        relations=[],
        members_by_match={1: {1: {1, 11, 12}, 2: {2, 21, 22}}},
        board_of=lambda pid: "captain" if pid in (1, 2) else "pokemon",
    )
    assert _by_title(events, "qiguxiangdang") == []
    assert _by_title(events, "fenyoushenme") == []


def test_pure_head_tail_fallback_stays_in_same_team_and_skips_void():
    teams = [_team(1, 1, 1, 100), _team(2, 2, 2, 90), _team(3, 3, 3, 80), _team(4, 4, 4, 70)]
    # Global head is 11 (team 1), global tail is 14 (team 1).
    picks = [
        _pick(1, 1, 1, 11),
        _pick(2, 2, 2, 21),
        _pick(3, 3, 3, 31),
        _pick(4, 4, 4, 41),
        _pick(5, 4, 4, 42),
        _pick(6, 3, 3, 32),
        _pick(7, 2, 2, 22),
        _pick(8, 1, 1, 12),
        _pick(9, 1, 1, 13),
        _pick(10, 2, 2, 23),
        _pick(11, 3, 3, 33),
        _pick(12, 4, 4, 43),
        _pick(13, 4, 4, 44),
        _pick(14, 3, 3, 34),
        _pick(15, 2, 2, 24),
        _pick(16, 1, 1, 14),
    ]
    # Semi A: team 1 vs team 2, team 1 wins; head 11 subbed out -> 12;
    # tail 14 subbed out -> 13. Semi B: teams 3 vs 4 -> no head/tail events.
    matches = [
        _match(1, "semi", 1, 1, 2, 1),
        _match(2, "semi", 2, 3, 4, 3),
        _match(3, "final", 1, 1, 3, 3, status="void"),
    ]
    members = {
        1: {1: {1, 12, 13}, 2: {2, 21, 22, 23, 24}},
        2: {3: {3, 31, 32, 33, 34}, 4: {4, 41, 42, 43, 44}},
        3: {1: {1, 12, 13, 14}, 3: {3, 31, 32, 33, 34}},
    }
    events, _ = settlement.compute_match_events(
        2,
        matches=matches,
        teams=teams,
        picks=picks,
        relations=[],
        members_by_match=members,
        board_of=lambda pid: "captain" if pid in (1, 2, 3, 4) else "pokemon",
    )
    assert [(e["player_id"], e["match_id"]) for e in _by_title(events, "yimadangxian")] == [
        (12, 1)
    ]
    assert [(e["player_id"], e["match_id"]) for e in _by_title(events, "heima")] == [
        (13, 1)
    ]
    # Semi B did not involve team 1 -> no head/tail. Final is void -> skipped.
    assert _by_title(events, "mashiqianti") == []
    assert _by_title(events, "xiaciyiding") == []
    # Void match participants do not get 到阵/破阵/夺冠.
    assert len(_by_title(events, "daozhen")) == 18
    assert _by_title(events, "duoguan") == []
    # All team-1 picks out -> no head/tail event at all.
    members[1][1] = {1}
    events2, _ = settlement.compute_match_events(
        2,
        matches=[_match(1, "semi", 1, 1, 2, 1)],
        teams=teams,
        picks=picks,
        relations=[],
        members_by_match=members,
        board_of=lambda pid: "pokemon",
    )
    assert _by_title(events2, "yimadangxian") == []
    assert _by_title(events2, "heima") == []


def test_pure_bond_pair_multi_variant_and_grudge_requires_both_members():
    teams = [_team(1, 1, 1, 100), _team(2, 2, 2, 100)]
    picks = [
        _pick(1, 1, 1, 11),
        _pick(2, 2, 2, 21),
        _pick(3, 1, 1, 12),
        _pick(4, 2, 2, 22),
    ]
    relations = [
        {"id": 1, "player_a": 11, "player_b": 12, "kind": "bond"},
        {"id": 2, "player_a": 11, "player_b": 1, "kind": "bond"},
        {"id": 3, "player_a": 13, "player_b": 21, "kind": "grudge"},
    ]
    # 11 bonded with 12 AND captain 1 -> two pairs in one match; first base
    # key, second appended counterpart. Grudge 13-21: 13 not in members -> no
    # 手刃/伏诛/encounter.
    members = {5: {1: {1, 11, 12}, 2: {2, 21, 22}}}
    events, encounters = settlement.compute_match_events(
        3,
        matches=[_match(5, "semi", 1, 1, 2, 1)],
        teams=teams,
        picks=picks,
        relations=relations,
        members_by_match=members,
        board_of=lambda pid: "captain" if pid in (1, 2) else "pokemon",
    )
    jizhang = [e for e in events if e["title_code"] == "jizhang" and e["player_id"] == 11]
    assert len(jizhang) == 2
    assert jizhang[0]["event_key"] == "p3:jizhang:11:5"
    assert jizhang[1]["event_key"] == "p3:jizhang:11:5:1"
    assert {e["counterpart_id"] for e in jizhang} == {12, 1}
    assert _by_title(events, "shouren") == []
    assert _by_title(events, "fuzhu") == []
    assert encounters == []


def test_pure_daozhen_triggers_at_first_appearance_and_final_duoguan():
    teams = [_team(1, 1, 1, 100), _team(2, 2, 2, 100), _team(3, 3, 3, 100), _team(4, 4, 4, 100)]
    picks = [
        _pick(1, 1, 1, 11),
        _pick(2, 2, 2, 21),
        _pick(3, 3, 3, 31),
        _pick(4, 4, 4, 41),
    ]
    matches = [
        _match(2, "semi", 2, 3, 4, 3),
        _match(3, "final", 1, 1, 3, 3),
        _match(1, "semi", 1, 1, 2, 1),
    ]
    members = {
        1: {1: {1, 11}, 2: {2, 21}},
        2: {3: {3, 31}, 4: {4, 41}},
        3: {1: {1, 11}, 3: {3, 31}},
    }
    events, _ = settlement.compute_match_events(
        4,
        matches=matches,  # unordered input -> fixed order semi A, semi B, final
        teams=teams,
        picks=picks,
        relations=[],
        members_by_match=members,
        board_of=lambda pid: "captain" if pid in (1, 2, 3, 4) else "pokemon",
    )
    daozhen = {e["player_id"]: e["match_id"] for e in _by_title(events, "daozhen")}
    assert daozhen == {1: 1, 11: 1, 2: 1, 21: 1, 3: 2, 31: 2, 4: 2, 41: 2}
    duoguan = _by_title(events, "duoguan")
    assert {e["player_id"] for e in duoguan} == {3, 31}
    assert all(e["match_id"] == 3 for e in duoguan)
    # Event ordering follows fixed bracket order.
    match_ids = [e["match_id"] for e in events if e["title_code"] in ("pozhen", "duoguan")]
    assert match_ids == sorted(match_ids, key=lambda x: {1: 0, 2: 1, 3: 2}[x])


def test_pure_once_mixed_events_direction_and_qualification():
    relations = [
        {"id": 1, "player_a": 1, "player_b": 2, "kind": "grudge", "origin": "mixed", "a_fill": "rival", "b_fill": "ally"},
        {"id": 2, "player_a": 3, "player_b": 4, "kind": "grudge", "origin": "mixed", "a_fill": "ally", "b_fill": "rival"},
        {"id": 3, "player_a": 5, "player_b": 6, "kind": "grudge", "origin": "mixed", "a_fill": "rival", "b_fill": "ally"},
        {"id": 4, "player_a": 7, "player_b": 8, "kind": "grudge", "origin": "mutual_rival", "a_fill": "rival", "b_fill": "rival"},
    ]
    # Pair 1 (1,2): both appeared -> laoliu 1, cuofu 2.
    # Pair 2 (3,4): both appeared -> laoliu 4 (filled rival), cuofu 3.
    # Pair 3 (5,6): only 5 appeared -> none.
    appeared = {1, 2, 3, 4, 5}
    events = settlement.compute_once_mixed_events(9, relations, appeared)
    by_key = {e["event_key"]: e for e in events}
    assert set(by_key) == {
        "once:9:laoliu:1:2",
        "once:9:cuofu:2:1",
        "once:9:laoliu:4:3",
        "once:9:cuofu:3:4",
    }
    assert by_key["once:9:laoliu:1:2"]["delta"] == 5
    assert by_key["once:9:laoliu:1:2"]["board"] is None
    assert by_key["once:9:laoliu:1:2"]["period_id"] is None
    assert by_key["once:9:laoliu:1:2"]["counterpart_id"] == 2
    assert by_key["once:9:cuofu:3:4"]["delta"] == -5
    assert by_key["once:9:cuofu:3:4"]["player_id"] == 3
    assert by_key["once:9:cuofu:3:4"]["counterpart_id"] == 4
    assert settlement.compute_once_mixed_events(9, relations, set()) == []
    assert settlement.compute_once_mixed_events(9, relations, {1, 2, 3}) == [
        by_key["once:9:laoliu:1:2"],
        by_key["once:9:cuofu:2:1"],
    ]


# ---------------------------------------------------------------------------
# Full integration scene (all 22 titles)
# ---------------------------------------------------------------------------


def _seed_all_titles_scene():
    """Deterministic schema scene exercising all 22 titles.

    Default snake picks -> T1: p0,p7,p8,p15; T2: p1,p6,p9,p14;
    T3: p2,p5,p10,p13; T4: p3,p4,p11,p12.
    p0/p7/p8/p15 SP=50, others SP=10 -> team_sp = T1 210, others 50.
    Grudge pairs (p8,p1)=T1-T2, (p2,p3)=T3-T4, (p7,p4)=T1-T4 force BT
    scheme 1: semi A T1 vs T2, semi B T3 vs T4.
    """
    pokemon_sp = [10] * 16
    for idx in (0, 7, 8, 15):
        pokemon_sp[idx] = 50
    relation_specs = [
        (("c", 0), ("p", 0), "grudge"),   # c0 own grudge p0 -> nuofu (pick1)
        (("c", 0), ("p", 7), "bond"),     # c0 own bond p7 -> tuojiadaikou
        (("c", 0), ("p", 15), "grudge"),  # c0 own grudge p15 last -> dajiehe
        (("p", 0), ("p", 7), "grudge"),   # c0 picked both -> mianzi
        (("p", 7), ("p", 8), "bond"),     # c0 picked both -> baobanhunyin
        (("p", 8), ("p", 1), "grudge"),   # T1 vs T2
        (("p", 2), ("p", 3), "grudge"),   # T3 vs T4
        (("p", 7), ("p", 4), "grudge"),   # T1 vs T4 (final)
        (("p", 2), ("p", 5), "bond"),     # T3 internal -> c2 baobanhunyin
    ]
    scene = seed_scene(
        captain_sp=(10, 10, 10, 10),
        pokemon_sp=pokemon_sp,
        relation_specs=relation_specs,
        finalize=True,
        completed_ms=FIXED_NOW_MS,
    )
    c0, c1 = scene["captains"][0], scene["captains"][1]
    # Mixed fill: c0 filled rival, c1 filled ally -> c0 老六 +5 / c1 错付 -5.
    add_relation(
        scene["season_id"],
        c0,
        c1,
        kind="grudge",
        origin="mixed",
        a_fill="rival",
        b_fill="ally",
    )
    # Pre-existing 临阵脱逃 row booked by registration (must be preserved).
    lin_id = insert_ledger(
        scene["season_id"],
        None,
        scene["extras"][0],
        "linzhentaotao",
        -7,
        board="pokemon",
        event_key=scoring.linzhentaotao_event_key(
            scene["season_id"], scene["extras"][0]
        ),
        note="预置临阵脱逃",
    )
    scene["linzhentaotao_id"] = lin_id
    return scene


def _team_players(scene, seed: int) -> set[int]:
    return {scene["captains"][seed - 1]} | {
        pick["player_id"] for pick in scene["picks"] if pick["team_seed"] == seed
    }


def test_settle_all_22_titles_preview_confirm_snapshot_and_idempotency(
    app_client, fixed_clock, db_path
):
    scene = _seed_all_titles_scene()
    sid = scene["season_id"]
    pid = scene["period_id"]
    teams = scene["teams"]
    t1, t2, t3, t4 = teams[1], teams[2], teams[3], teams[4]
    matches = scene["matches"]
    semi_a, semi_b, final_id = matches[("semi", 1)], matches[("semi", 2)], matches[("final", 1)]

    # BT scheme 1: semi A T1 vs T2, semi B T3 vs T4.
    match_rows = {m["id"]: m for m in scene["match_rows"]}
    assert (match_rows[semi_a]["team_a"], match_rows[semi_a]["team_b"]) == (t1, t2)
    assert (match_rows[semi_b]["team_a"], match_rows[semi_b]["team_b"]) == (t3, t4)

    ops_login(app_client)
    post_result(app_client, semi_a, t1)  # T1 beats T2
    post_result(app_client, semi_b, t4)  # T4 beats T3 (SP diff 0 -> 旗鼓相当)
    post_result(app_client, final_id, t4)  # T4 (SP 50) upsets T1 (SP 210)

    ledger_before = ledger_rows(season_id=sid)
    draft_rows_before = {
        r["event_key"]: r for r in ledger_before if r["title_code"] in scoring.DRAFT_TITLE_POINTS
    }
    assert len(draft_rows_before) == 7
    assert len(ledger_before) == 8  # 7 draft titles + pre-existing 临阵脱逃

    # ---- preview: no writes at all ----
    preview = settle(app_client, pid)
    assert preview["ok"] is True
    assert preview["preview"] is True
    assert preview["confirmed"] is False
    assert preview["can_settle"] is True
    assert preview["status"] == "drafted"
    assert len(preview["matches"]) == 3
    assert preview["final"]["winner_team"] == t4
    assert preview["final_teams"]["winner"]["team_id"] == t4
    assert len(preview["member_counts"]) == 3
    assert all(
        item["team_a_count"] == 5 and item["team_b_count"] == 5
        for item in preview["member_counts"]
    )
    assert preview["events_count"] == 77  # 7 draft replay + 70 match events
    assert preview["once_mixed"]["qualified"] is True
    assert preview["once_mixed"]["count"] == 2
    assert preview["ledger"] == {"inserted": 0, "skipped": 0}
    assert preview["encounters"]["planned"] == 4
    assert scalar("SELECT status FROM periods WHERE id = :p", {"p": pid}) == "drafted"
    assert scalar("SELECT COUNT(*) FROM settlements") == 0
    assert scalar("SELECT COUNT(*) FROM encounters") == 0
    assert scalar("SELECT COUNT(*) FROM audit_logs WHERE action = 'ops.settle'") == 0
    assert len(ledger_rows(season_id=sid)) == 8

    # Explicit preview also does not write.
    preview2 = settle(app_client, pid, confirm=False)
    assert preview2["preview"] is True
    assert len(ledger_rows(season_id=sid)) == 8

    # ---- confirm ----
    resp = settle(app_client, pid, confirm=True)
    assert resp["ok"] is True
    assert resp["confirmed"] is True
    assert resp["already_settled"] is False
    assert resp["status"] == "settled"
    assert resp["period_id"] == pid
    assert resp["period_no"] == 1
    assert resp["season_status"] == "ongoing"
    assert resp["season_finished"] is False
    assert resp["settled_at"] == iso(FIXED_NOW_MS)
    assert resp["confirmed_by"] == "ops"
    assert resp["status"] == "settled"

    period_row = rows("SELECT * FROM periods WHERE id = :p", {"p": pid})[0]
    assert period_row["status"] == "settled"
    assert period_row["settled_at"] == iso(FIXED_NOW_MS)
    assert scalar("SELECT status FROM seasons WHERE id = :s", {"s": sid}) == "ongoing"
    settlements = rows("SELECT * FROM settlements WHERE period_id = :p", {"p": pid})
    assert len(settlements) == 1
    assert settlements[0]["kind"] == "period"
    assert settlements[0]["status"] == "confirmed"
    assert settlements[0]["confirmed_by"] == "ops"
    audit_rows = rows("SELECT * FROM audit_logs WHERE action = 'ops.settle'")
    assert len(audit_rows) == 1
    audit_payload = json.loads(audit_rows[0]["payload"])
    assert audit_payload["confirm"] is True
    assert audit_payload["period_id"] == pid
    assert audit_payload["ledger_inserted"] == 70  # 70 match events; 7 draft replay skipped
    assert audit_payload["ledger_skipped"] == 7
    assert audit_payload["encounters_inserted"] == 4
    assert audit_payload["once_inserted"] == 2

    snapshot = resp["snapshot"]
    assert snapshot["kind"] == "period"
    assert snapshot["period_id"] == pid
    assert snapshot["season_id"] == sid
    assert snapshot["summary"]["match_count"] == 3
    assert snapshot["summary"]["team_sp"][str(t1)] == 210
    assert snapshot["summary"]["team_sp"][str(t4)] == 50
    assert snapshot["summary"]["member_counts"] == preview["member_counts"]
    assert len(snapshot["events"]) == 77
    assert len(snapshot["once_mixed"]["events"]) == 2
    assert len(snapshot["encounters"]) == 4
    assert len(snapshot["teams"]) == 4
    assert len(snapshot["picks"]) == 16
    assert len(snapshot["roster_changes"]) == 0
    assert len(snapshot["ledger_rows"]) == 80
    draft_snapshot = [e for e in snapshot["events"] if e["source"] == "draft"]
    assert len(draft_snapshot) == 7
    assert all(e["ledger_inserted"] is False for e in draft_snapshot)
    match_snapshot = [e for e in snapshot["events"] if e["source"] == "match"]
    assert len(match_snapshot) == 70
    assert all(e["ledger_inserted"] is True for e in match_snapshot)

    ledger = ledger_rows(season_id=sid)
    assert len(ledger) == 80
    assert {r["title_code"] for r in ledger} == set(scoring.TITLE_SCOPES)
    by_key = {r["event_key"]: r for r in ledger}

    # Draft title rows written by P2-C are preserved (same id/created_at).
    for key, row in draft_rows_before.items():
        assert by_key[key]["id"] == row["id"]
        assert by_key[key]["created_at"] == row["created_at"]
    # Pre-existing 临阵脱逃 preserved; no duplicate.
    lin_rows = [r for r in ledger if r["title_code"] == "linzhentaotao"]
    assert len(lin_rows) == 1
    assert lin_rows[0]["id"] == scene["linzhentaotao_id"]
    assert lin_rows[0]["period_id"] is None
    assert lin_rows[0]["board"] == "pokemon"

    # 到阵: all 20 players once, keyed by period, trigger match attached.
    daozhen = [r for r in ledger if r["title_code"] == "daozhen"]
    assert len(daozhen) == 20
    all_players = set(scene["captains"]) | set(scene["pokemon"])
    assert {r["player_id"] for r in daozhen} == all_players
    for r in daozhen:
        assert r["event_key"] == f"p1:daozhen:{r['player_id']}"
        assert r["delta"] == 1
        assert r["period_id"] == pid
        assert r["match_id"] in (semi_a, semi_b)
        expected_board = "captain" if r["player_id"] in scene["captains"] else "pokemon"
        assert r["board"] == expected_board

    # 破阵: T1 once (semi A) + T4 twice (semi B + final).
    pozhen = [r for r in ledger if r["title_code"] == "pozhen"]
    assert len(pozhen) == 15
    assert {r["player_id"] for r in pozhen if r["match_id"] == semi_a} == _team_players(scene, 1)
    assert {r["player_id"] for r in pozhen if r["match_id"] == semi_b} == _team_players(scene, 4)
    assert {r["player_id"] for r in pozhen if r["match_id"] == final_id} == _team_players(scene, 4)
    t4_pokemon = _team_players(scene, 4) - {scene["captains"][3]}
    for r in pozhen:
        assert r["event_key"] == f"p1:pozhen:{r['player_id']}:{r['match_id']}"

    # 夺冠: final winner T4 members only, period key, match_id=final.
    duoguan = [r for r in ledger if r["title_code"] == "duoguan"]
    assert len(duoguan) == 5
    assert {r["player_id"] for r in duoguan} == _team_players(scene, 4)
    assert all(r["delta"] == 5 and r["match_id"] == final_id for r in duoguan)
    for r in duoguan:
        assert r["event_key"] == f"p1:duoguan:{r['player_id']}"

    # 击掌 / 拥泣 with multi-bond variant keys.
    c0, c1 = scene["captains"][0], scene["captains"][1]
    p7, p8 = scene["pokemon"][7], scene["pokemon"][8]
    p2, p5 = scene["pokemon"][2], scene["pokemon"][5]
    jizhang = [r for r in ledger if r["title_code"] == "jizhang"]
    assert len(jizhang) == 4
    assert all(r["match_id"] == semi_a and r["delta"] == 5 for r in jizhang)
    p7_jz = [r for r in jizhang if r["player_id"] == p7]
    assert {r["event_key"] for r in p7_jz} == {
        f"p1:jizhang:{p7}:{semi_a}",
        f"p1:jizhang:{p7}:{semi_a}:{p8}",
    }
    assert {r["player_id"] for r in jizhang} == {c0, p7, p8}
    yongqi = [r for r in ledger if r["title_code"] == "yongqi"]
    assert len(yongqi) == 6  # T3 pair lost semi B (2) + T1 pair lost final (4)
    assert {r["player_id"] for r in yongqi if r["match_id"] == semi_b} == {p2, p5}
    assert {r["player_id"] for r in yongqi if r["match_id"] == final_id} == {c0, p7, p8}
    assert all(r["delta"] == -5 for r in yongqi)

    # 手刃 / 伏诛 with counterpart keys.
    p1, p3, p4 = scene["pokemon"][1], scene["pokemon"][3], scene["pokemon"][4]
    shouren = {
        (r["player_id"], r["counterpart_id"], r["match_id"], r["event_key"]): r
        for r in ledger
        if r["title_code"] == "shouren"
    }
    assert set((k[0], k[1], k[2]) for k in shouren) == {
        (c0, c1, semi_a),
        (p8, p1, semi_a),
        (p3, p2, semi_b),
        (p4, p7, final_id),
    }
    for (player, counterpart, mid, key), r in shouren.items():
        assert key == f"p1:shouren:{player}:{mid}:{counterpart}"
        assert r["delta"] == 7
    fuzhu = {
        (r["player_id"], r["counterpart_id"], r["match_id"])
        for r in ledger
        if r["title_code"] == "fuzhu"
    }
    assert fuzhu == {
        (c1, c0, semi_a),
        (p1, p8, semi_a),
        (p2, p3, semi_b),
        (p7, p4, final_id),
    }

    # 头马/自动马: T1's matches only; no events in semi B.
    p0, p15 = scene["pokemon"][0], scene["pokemon"][15]
    assert {
        (r["title_code"], r["player_id"], r["match_id"], r["delta"])
        for r in ledger
        if r["title_code"] in ("yimadangxian", "mashiqianti", "heima", "xiaciyiding")
    } == {
        ("yimadangxian", p0, semi_a, 3),
        ("heima", p15, semi_a, 3),
        ("mashiqianti", p0, final_id, -3),
        ("xiaciyiding", p15, final_id, -3),
    }

    # 分有什么用? only final winner T4's pokemon; 旗鼓相当 only semi B T4's pokemon.
    fenyong = [r for r in ledger if r["title_code"] == "fenyoushenme"]
    assert {(r["player_id"], r["match_id"], r["delta"]) for r in fenyong} == {
        (p, final_id, 7) for p in t4_pokemon
    }
    qigu = [r for r in ledger if r["title_code"] == "qiguxiangdang"]
    assert {(r["player_id"], r["match_id"], r["delta"]) for r in qigu} == {
        (p, semi_b, 1) for p in t4_pokemon
    }
    assert all(r["board"] == "pokemon" for r in fenyong + qigu)

    # Draft titles: expected 7 rows with exact keys/pick numbers.
    draft = {r["event_key"]: r for r in ledger if r["title_code"] in scoring.DRAFT_TITLE_POINTS}
    assert set(draft) == {
        f"p1:nuofu:{c0}:1",
        f"p1:tuojiadaikou:{c0}:8",
        f"p1:mianzi:{c0}:8",
        f"p1:baobanhunyin:{c0}:9",
        f"p1:dajiehe:{c0}",
        f"p1:meiyingguo:{c0}",
        f"p1:baobanhunyin:{scene['captains'][2]}:6",
    }
    assert draft[f"p1:nuofu:{c0}:1"]["counterpart_id"] == p0
    assert draft[f"p1:nuofu:{c0}:1"]["delta"] == -3
    assert draft[f"p1:tuojiadaikou:{c0}:8"]["delta"] == 1
    assert draft[f"p1:mianzi:{c0}:8"]["counterpart_id"] == p0
    assert draft[f"p1:mianzi:{c0}:8"]["delta"] == -3
    assert draft[f"p1:baobanhunyin:{c0}:9"]["counterpart_id"] == p7
    assert draft[f"p1:baobanhunyin:{c0}:9"]["delta"] == 3
    assert draft[f"p1:dajiehe:{c0}"]["pick_no"] == 16
    assert draft[f"p1:dajiehe:{c0}"]["delta"] == 0
    assert draft[f"p1:dajiehe:{c0}"]["counterpart_id"] == p15
    assert draft[f"p1:meiyingguo:{c0}"]["delta"] == 0

    # once_mixed: period_id NULL, board NULL, board-less read-time track later.
    laoliu = [r for r in ledger if r["title_code"] == "laoliu"]
    cuofu = [r for r in ledger if r["title_code"] == "cuofu"]
    assert len(laoliu) == 1 and len(cuofu) == 1
    assert laoliu[0]["player_id"] == c0
    assert laoliu[0]["counterpart_id"] == c1
    assert laoliu[0]["delta"] == 5
    assert laoliu[0]["period_id"] is None
    assert laoliu[0]["board"] is None
    assert laoliu[0]["event_key"] == f"once:{sid}:laoliu:{c0}:{c1}"
    assert cuofu[0]["player_id"] == c1
    assert cuofu[0]["counterpart_id"] == c0
    assert cuofu[0]["delta"] == -5
    assert cuofu[0]["period_id"] is None
    assert cuofu[0]["board"] is None
    assert cuofu[0]["event_key"] == f"once:{sid}:cuofu:{c1}:{c0}"
    once_settlements = rows(
        "SELECT * FROM settlements WHERE season_id = :s AND kind = 'once_mixed'",
        {"s": sid},
    )
    assert len(once_settlements) == 1
    assert once_settlements[0]["period_id"] is None
    assert once_settlements[0]["status"] == "confirmed"
    once_snapshot = json.loads(once_settlements[0]["snapshot"])
    assert {e["event_key"] for e in once_snapshot["events"]} == {
        f"once:{sid}:laoliu:{c0}:{c1}",
        f"once:{sid}:cuofu:{c1}:{c0}",
    }
    assert resp["once_mixed"]["inserted"] == 2
    assert resp["once_mixed"]["settlement_written"] is True

    # Encounters: 4 rows across opposing grudge pairs (same-team pairs skipped).
    enc = rows("SELECT * FROM encounters WHERE season_id = :s ORDER BY id", {"s": sid})
    assert len(enc) == 4
    assert {(e["match_id"], e["winner_id"], e["loser_id"]) for e in enc} == {
        (semi_a, c0, c1),
        (semi_a, p8, p1),
        (semi_b, p3, p2),
        (final_id, p4, p7),
    }
    assert all(e["period_id"] == pid for e in enc)

    # ---- idempotent repeat confirm ----
    ledger_keys = [r["event_key"] for r in ledger_rows(season_id=sid)]
    enc_count = scalar("SELECT COUNT(*) FROM encounters")
    settlement_count = scalar("SELECT COUNT(*) FROM settlements")
    audit_count = scalar("SELECT COUNT(*) FROM audit_logs WHERE action = 'ops.settle'")
    again = settle(app_client, pid, confirm=True)
    assert again["already_settled"] is True
    assert again["status"] == "settled"
    assert again["settled_at"] == resp["settled_at"]
    assert again["snapshot"] == snapshot or again["snapshot"]["summary"]["event_count"] == 77
    assert [r["event_key"] for r in ledger_rows(season_id=sid)] == ledger_keys
    assert scalar("SELECT COUNT(*) FROM encounters") == enc_count
    assert scalar("SELECT COUNT(*) FROM settlements") == settlement_count
    assert scalar("SELECT COUNT(*) FROM audit_logs WHERE action = 'ops.settle'") == audit_count
    # Preview on settled period also returns snapshot (idempotent).
    settled_preview = settle(app_client, pid)
    assert settled_preview["already_settled"] is True
    assert settled_preview["snapshot"]["period_id"] == pid

    # ---- settled guards: result / roster changes rejected 409 ----
    resp_mod = app_client.post(
        f"/api/ops/matches/{semi_a}/result",
        json={"status": "done", "winner_team": t2},
    )
    assert resp_mod.status_code == 409
    assert resp_mod.json()["code"] == "already_settled"
    resp_roster = app_client.post(
        f"/api/ops/periods/{pid}/roster-change",
        json={
            "team_id": t1,
            "kind": "less_one",
            "out_player_id": p0,
        },
    )
    assert resp_roster.status_code == 409
    assert resp_roster.json()["code"] == "already_settled"


def test_settle_replays_missing_draft_title_without_duplicating(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        captain_sp=(10, 10, 10, 10),
        finalize=True,
        completed_ms=FIXED_NOW_MS,
        relation_specs=[(("c", 0), ("p", 0), "grudge")],
    )
    sid, pid = scene["season_id"], scene["period_id"]
    # P2-C booked nuofu; simulate a missing draft row by deleting it.
    deleted_key = f"p1:nuofu:{scene['captains'][0]}:1"
    assert scalar(
        "SELECT COUNT(*) FROM points_ledger WHERE event_key = :k", {"k": deleted_key}
    ) == 1
    with db.write_connect() as conn:
        conn.execute(
            text("DELETE FROM points_ledger WHERE event_key = :k"), {"k": deleted_key}
        )
    ops_login(app_client)
    _play_bracket(app_client, pid)
    resp = settle(app_client, pid, confirm=True)
    ledger = ledger_rows(season_id=sid)
    by_key = {r["event_key"]: r for r in ledger}
    assert deleted_key in by_key
    assert by_key[deleted_key]["delta"] == -3
    assert by_key[deleted_key]["period_id"] == pid
    assert by_key[deleted_key]["pick_no"] == 1
    # Every event key unique and replay did not duplicate any other draft title.
    keys = [r["event_key"] for r in ledger]
    assert len(keys) == len(set(keys))
    draft_keys = [k for k in keys if ":nuofu:" in k or ":mianzi:" in k or ":tuojiadaikou:" in k or ":baobanhunyin:" in k or ":meiyingguo:" in k or ":dajiehe:" in k]
    assert draft_keys.count(deleted_key) == 1
    assert resp["snapshot"]["summary"]["draft_event_count"] >= 1


def test_settle_preconditions_pending_void_teams_and_state_guards(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(captain_sp=(10, 10, 10, 10), finalize=True)
    sid, pid = scene["season_id"], scene["period_id"]
    t1, t2, t3, t4 = (scene["teams"][i] for i in (1, 2, 3, 4))
    semi_a, semi_b, final_id = (
        scene["matches"][("semi", 1)],
        scene["matches"][("semi", 2)],
        scene["matches"][("final", 1)],
    )
    match_rows = {m["id"]: m for m in scene["match_rows"]}
    semi_a_team_a = match_rows[semi_a]["team_a"]
    semi_b_team_a = match_rows[semi_b]["team_a"]
    ops_login(app_client)

    # Nothing recorded -> preview and confirm both 409 with Chinese gap detail.
    resp = app_client.post(f"/api/ops/periods/{pid}/settle")
    assert resp.status_code == 409
    body = resp.json()
    assert body["code"] == "state_conflict"
    assert "半决赛 A" in body["detail"] and "pending" in body["detail"]
    assert len(body["missing"]) == 3
    resp_confirm = app_client.post(
        f"/api/ops/periods/{pid}/settle", json={"confirm": True}
    )
    assert resp_confirm.status_code == 409
    assert scalar("SELECT status FROM periods WHERE id = :p", {"p": pid}) == "drafted"

    # Semi A done, Semi B pending -> blocked, gap names semi B / final.
    post_result(app_client, semi_a, semi_a_team_a)
    resp = app_client.post(f"/api/ops/periods/{pid}/settle")
    assert resp.status_code == 409
    body = resp.json()
    assert "半决赛 B" in body["detail"]
    assert "决赛" in body["detail"]
    assert {m["reason"] for m in body["missing"]} >= {"pending"}

    # Semi B recorded then marked void -> blocked with void wording.
    post_result(app_client, semi_b, semi_b_team_a)
    # Final is pending with both teams; mark semi B void (allowed while final pending).
    post_result(app_client, semi_b, None, status="void")
    resp = app_client.post(f"/api/ops/periods/{pid}/settle")
    assert resp.status_code == 409
    body = resp.json()
    assert "半决赛 B" in body["detail"]
    assert "void" in body["detail"]
    assert any(m["reason"] == "void" for m in body["missing"])

    # Re-record semi B and final with a forfeit final -> settles fine.
    post_result(app_client, semi_b, semi_b_team_a)
    final_row = rows("SELECT * FROM period_matches WHERE id = :m", {"m": final_id})[0]
    post_result(app_client, final_id, final_row["team_a"], status="forfeit")
    preview = settle(app_client, pid)
    assert preview["preview"] is True
    assert preview["final"]["is_forfeit"] is True
    assert preview["final"]["status"] == "forfeit"

    # Non-drafted period -> 409.
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE periods SET status = 'boarding' WHERE id = :p"), {"p": pid}
        )
    resp = app_client.post(f"/api/ops/periods/{pid}/settle")
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE periods SET status = 'drafted' WHERE id = :p"), {"p": pid}
        )

    # Auth checks: no ops session -> 401; bad confirm type -> 400.
    app_client.cookies.clear()
    resp_anon = app_client.post(f"/api/ops/periods/{pid}/settle", json={"confirm": True})
    assert resp_anon.status_code == 401
    ops_login(app_client)
    resp_bad = app_client.post(
        f"/api/ops/periods/{pid}/settle", json={"confirm": "yes"}
    )
    assert resp_bad.status_code == 400
    assert resp_bad.json()["code"] == "validation_error"
    resp_bad_body = app_client.post(
        f"/api/ops/periods/{pid}/settle", json=["confirm"]
    )
    assert resp_bad_body.status_code == 400

    # Unknown period -> 404.
    resp_404 = app_client.post("/api/ops/periods/99999/settle")
    assert resp_404.status_code == 404

    # Terminal season guards: ended_early unsettled -> 409; finished unsettled -> 409.
    for terminal in ("ended_early", "finished"):
        with db.write_connect() as conn:
            conn.execute(
                text("UPDATE seasons SET status = :s WHERE id = :sid"),
                {"s": terminal, "sid": sid},
            )
        resp = app_client.post(f"/api/ops/periods/{pid}/settle", json={"confirm": True})
        assert resp.status_code == 409
        assert resp.json()["code"] == "state_conflict"
    # Settle normally first (restore ongoing, last period -> finished).
    with db.write_connect() as conn:
        conn.execute(
            text("UPDATE seasons SET status = 'ongoing' WHERE id = :sid"), {"sid": sid}
        )
        conn.execute(
            text("UPDATE seasons SET periods_total = 1 WHERE id = :sid"), {"sid": sid}
        )
    done = settle(app_client, pid, confirm=True)
    assert done["season_finished"] is True
    assert done["season_status"] == "finished"
    season_row = rows("SELECT * FROM seasons WHERE id = :sid", {"sid": sid})[0]
    assert season_row["status"] == "finished"
    assert season_row["ended_at"] == iso(FIXED_NOW_MS)
    # Settled period under finished season still returns snapshot 200.
    again = settle(app_client, pid, confirm=True)
    assert again["already_settled"] is True
    assert again["season_status"] == "finished"
    # A new drafted period of a terminal season cannot settle.
    from tests.p4_helpers import add_period

    p2 = add_period(
        scene,
        period_no=2,
        completed_ms=FIXED_NOW_MS + 1000,
        finalize=True,
    )
    resp = app_client.post(
        f"/api/ops/periods/{p2['period_id']}/settle", json={"confirm": True}
    )
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"


def test_settle_roster_change_cutoff_substitute_and_less_one(
    app_client, fixed_clock, db_path
):
    """TC-28: changes apply from registration time; earlier matches keep old set."""
    scene = seed_scene(
        captain_sp=(10, 10, 10, 10),
        pokemon_sp=[50 if i in (0, 7, 8, 15) else 10 for i in range(16)],
        finalize=True,
        completed_ms=FIXED_NOW_MS,
        relation_specs=[
            (("p", 7), ("p", 8), "bond"),
            (("p", 2), ("p", 3), "grudge"),
            (("p", 7), ("p", 4), "grudge"),
        ],
    )
    sid, pid = scene["season_id"], scene["period_id"]
    t1, t2, t3, t4 = (scene["teams"][i] for i in (1, 2, 3, 4))
    semi_a, semi_b, final_id = (
        scene["matches"][("semi", 1)],
        scene["matches"][("semi", 2)],
        scene["matches"][("final", 1)],
    )
    c1 = scene["captains"][1]
    p0, p7, p8, p15 = (scene["pokemon"][i] for i in (0, 7, 8, 15))
    p4 = scene["pokemon"][4]
    extra0 = scene["extras"][0]
    ops_login(app_client)

    # t+10min: semi A played at t+5min (before any roster change).
    fixed_clock.advance(10 * 60_000)
    played_a = iso(FIXED_NOW_MS + 5 * 60_000)
    post_result(app_client, semi_a, t1, played_at=played_a)

    # t+20min: register substitute p0 -> extra0 and less_one p7 for team 1.
    fixed_clock.set(FIXED_NOW_MS + 20 * 60_000)
    r1 = app_client.post(
        f"/api/ops/periods/{pid}/roster-change",
        json={
            "team_id": t1,
            "kind": "substitute",
            "out_player_id": p0,
            "in_player_id": extra0,
            "note": "p0 临时有事，extra0 顶替",
        },
    )
    assert r1.status_code == 200, r1.text
    assert r1.json()["seq"] == 1
    r2 = app_client.post(
        f"/api/ops/periods/{pid}/roster-change",
        json={
            "team_id": t1,
            "kind": "less_one",
            "out_player_id": p7,
            "note": "p7 少打",
        },
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["seq"] == 2
    assert set(r2.json()["members"]) == {
        scene["captains"][0],
        p8,
        p15,
        extra0,
    }

    # t+30min: semi B & final played at t+25min (changes now active).
    fixed_clock.set(FIXED_NOW_MS + 30 * 60_000)
    played_b = iso(FIXED_NOW_MS + 25 * 60_000)
    post_result(app_client, semi_b, t4, played_at=played_b)
    post_result(app_client, final_id, t4, played_at=played_b)

    resp = settle(app_client, pid, confirm=True)
    # Member counts: semi A team 1 still 5 (old set); semi B team 1 = 4; final team 1 = 4.
    by_match = {m["match_id"]: m for m in resp["summary"]["members_by_match"]}
    assert by_match[semi_a]["team_a"]["member_count"] == 5
    assert set(by_match[semi_a]["team_a"]["member_ids"]) == {
        scene["captains"][0],
        p0,
        p7,
        p8,
        p15,
    }
    assert set(by_match[final_id]["team_a"]["member_ids"]) == {
        scene["captains"][0],
        p8,
        p15,
        extra0,
    }

    ledger = ledger_rows(season_id=sid)
    by_key = {r["event_key"]: r for r in ledger}

    # Old members keep semi A points; removed players get nothing from the final.
    assert f"p1:daozhen:{p0}" in by_key
    assert f"p1:pozhen:{p0}:{semi_a}" in by_key
    assert f"p1:yimadangxian:{p0}:{semi_a}" in by_key
    assert not [r for r in ledger if r["player_id"] == p0 and r["match_id"] == final_id]
    assert not [r for r in ledger if r["player_id"] == p7 and r["match_id"] == final_id]
    # p7's semi A points are preserved (pozhen + 击掌; bond 7-8).
    assert f"p1:pozhen:{p7}:{semi_a}" in by_key
    assert f"p1:jizhang:{p7}:{semi_a}" in by_key

    # Substitute gets 到阵 at the final (first counted appearance); no semi pts.
    extra_rows = [r for r in ledger if r["player_id"] == extra0]
    assert [(r["title_code"], r["match_id"], r["delta"]) for r in extra_rows] == [
        ("daozhen", final_id, 1)
    ]
    assert extra_rows[0]["board"] == "pokemon"
    assert f"p1:daozhen:{extra0}" in by_key

    # Head horse p0 and p7 both out for the final -> fallback to p8 (first pick
    # still in members); tail p15 remains.
    assert f"p1:mashiqianti:{p8}:{final_id}" in by_key
    assert f"p1:xiaciyiding:{p15}:{final_id}" in by_key
    assert not [
        r for r in ledger if r["title_code"] == "mashiqianti" and r["player_id"] == p0
    ]

    # Bond pairs broken in final (p7 out) -> no 拥泣 for T1 in final.
    assert not [
        r
        for r in ledger
        if r["title_code"] == "yongqi" and r["match_id"] == final_id
    ]
    # Grudge p7-p4: p7 out -> no 手刃/伏诛 and no encounter in final.
    assert not [
        r
        for r in ledger
        if r["title_code"] in ("shouren", "fuzhu") and r["match_id"] == final_id
    ]
    encounter_final = rows(
        "SELECT * FROM encounters WHERE match_id = :m", {"m": final_id}
    )
    assert encounter_final == []
    # Semi B grudge p2-p3 still counted (unaffected team).
    assert f"p1:shouren:{scene['pokemon'][3]}:{semi_b}:{scene['pokemon'][2]}" in by_key

    # T4 still gets 夺冠 / 分有什么用 in final despite the T1 substitutions.
    assert f"p1:duoguan:{p4}" in by_key
    assert f"p1:fenyoushenme:{p4}:{final_id}" in by_key
    # Captain-only and pokemon-only boards follow scope.
    assert by_key[f"p1:duoguan:{scene['captains'][3]}"]["board"] == "captain"
    assert by_key[f"p1:fenyoushenme:{p4}:{final_id}"]["board"] == "pokemon"


def test_once_mixed_books_on_first_period_both_sides_appeared(
    app_client, fixed_clock, db_path
):
    """TC-21 / FR-8.7: one side absent in period 1, appears in period 2 -> once."""
    from tests.p4_helpers import add_period

    scene = seed_scene(
        captain_sp=(10, 10, 10, 10),
        finalize=True,
        completed_ms=FIXED_NOW_MS,
    )
    sid, p1_id = scene["season_id"], scene["period_id"]
    p0 = scene["pokemon"][0]      # team 1, appears in period 1
    extra0 = scene["extras"][0]   # not on any team in period 1
    add_relation(
        sid, p0, extra0, kind="grudge", origin="mixed",
        a_fill="rival", b_fill="ally",
    )
    ops_login(app_client)
    _play_bracket(app_client, p1_id)
    r1 = settle(app_client, p1_id, confirm=True)
    assert r1["once_mixed"]["qualified"] is False
    assert r1["once_mixed"]["count"] == 0
    assert not [
        r
        for r in ledger_rows(season_id=sid)
        if r["title_code"] in ("laoliu", "cuofu")
    ]
    assert scalar(
        "SELECT COUNT(*) FROM settlements WHERE kind = 'once_mixed'"
    ) == 0

    # Period 2: extra0 substitutes into team 1 before matches.
    fixed_clock.advance(DAY_MS)
    p2_completed = FIXED_NOW_MS + DAY_MS
    p2 = add_period(scene, period_no=2, completed_ms=p2_completed, finalize=True)
    p2_id = p2["period_id"]
    # Substitute out a team-1 pokemon (not extra0) so extra0 appears in matches.
    fixed_clock.set(p2_completed + 10 * 60_000)
    ops_login(app_client)  # refresh 12h ops session after advancing a day
    out_id = scene["pokemon"][7]
    resp_rc = app_client.post(
        f"/api/ops/periods/{p2_id}/roster-change",
        json={
            "team_id": p2["teams"][1],
            "kind": "substitute",
            "out_player_id": out_id,
            "in_player_id": extra0,
        },
    )
    assert resp_rc.status_code == 200, resp_rc.text
    fixed_clock.set(p2_completed + 30 * 60_000)
    played = iso(p2_completed + 25 * 60_000)
    _play_bracket(app_client, p2_id, played_at=played)

    r2 = settle(app_client, p2_id, confirm=True)
    assert r2["once_mixed"]["qualified"] is True
    assert r2["once_mixed"]["count"] == 2
    assert r2["once_mixed"]["inserted"] == 2
    ledger = ledger_rows(season_id=sid)
    once_rows = [r for r in ledger if r["title_code"] in ("laoliu", "cuofu")]
    assert len(once_rows) == 2
    by_code = {r["title_code"]: r for r in once_rows}
    assert by_code["laoliu"]["player_id"] == p0
    assert by_code["laoliu"]["counterpart_id"] == extra0
    assert by_code["laoliu"]["delta"] == 5
    assert by_code["cuofu"]["player_id"] == extra0
    assert by_code["cuofu"]["counterpart_id"] == p0
    assert by_code["cuofu"]["delta"] == -5
    for row in once_rows:
        assert row["period_id"] is None
        assert row["board"] is None
        assert row["match_id"] is None
        assert row["pick_no"] is None
        assert row["event_key"] == f"once:{sid}:{row['title_code']}:{row['player_id']}:{row['counterpart_id']}"
    once_settlements = rows(
        "SELECT * FROM settlements WHERE season_id = :s AND kind = 'once_mixed'",
        {"s": sid},
    )
    assert len(once_settlements) == 1
    snap = json.loads(once_settlements[0]["snapshot"])
    assert snap["booked_at_period_no"] == 2
    assert len(snap["events"]) == 2

    # Repeat settle of period 2 does not duplicate.
    again = settle(app_client, p2_id, confirm=True)
    assert again["already_settled"] is True
    assert len([r for r in ledger_rows(season_id=sid) if r["title_code"] in ("laoliu", "cuofu")]) == 2


def test_terminal_season_and_audit_payload_redaction_smoke(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(captain_sp=(10, 10, 10, 10), finalize=True)
    sid, pid = scene["season_id"], scene["period_id"]
    ops_login(app_client)
    _play_bracket(app_client, pid)
    resp = settle(app_client, pid, confirm=True)
    audit_row = rows("SELECT * FROM audit_logs WHERE action = 'ops.settle'")[0]
    payload_text = audit_row["payload"]
    for sensitive in ("steam_friend_code", "password", "session", "wx_"):
        assert sensitive not in payload_text
    assert resp["snapshot"]["summary"]["event_count"] >= 1


def test_pure_board_of_acting_captain():
    board_of = settlement.build_board_of(
        {
            "period_captains": [{"player_id": 5, "source": "acting"}],
            "teams": [{"id": 1, "captain_id": 1}],
        }
    )
    assert board_of(5) == "captain"
    assert board_of(1) == "captain"
    assert board_of(9) == "pokemon"


def test_settled_period_returns_snapshot_even_when_season_ended_early(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(captain_sp=(10, 10, 10, 10), finalize=True)
    sid, pid = scene["season_id"], scene["period_id"]
    ops_login(app_client)
    _play_bracket(app_client, pid)
    first = settle(app_client, pid, confirm=True)
    assert first["already_settled"] is False
    # Simulate ops ending the season early after this period was already settled.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE seasons SET status = 'ended_early', ended_at = :at, "
                "       ended_reason = '测试提前结束' WHERE id = :sid"
            ),
            {"at": iso(FIXED_NOW_MS), "sid": sid},
        )
    again = settle(app_client, pid, confirm=True)
    assert again["already_settled"] is True
    assert again["status"] == "settled"
    assert again["settled_at"] == first["settled_at"]
    assert again["snapshot"]["period_id"] == pid
    # Ledger untouched by the repeated call.
    assert len(ledger_rows(season_id=sid)) == len(first["snapshot"]["ledger_rows"])
