"""P5-B tests: share data endpoints (FR-13.5 / FR-13.6).

Covers ``GET /api/share/poster`` and ``GET /api/share/card/{player_id}``:

- empty / unsettled behaviour, validation errors, read-only GETs;
- poster: champion lineup (final winner + members replay), period MVP /
  cumulative leader ties and vacancies, first-period new entries, rank change
  vs the pre-open baseline (including one-off NULL ledger cutoffs), snapshot
  immutability against later promotions / no-shows / later periods;
- card: zero-data player, real ledger + match stats, wins/losses/periods/
  win rate, positive/negative sums, period filter vs cumulative scope,
  flowing + hall-of-fame honors, established grudge encounters only,
  anonymized nicknames, privacy whitelist;
- both endpoints stay stable when a later promotion or NULL-period no-show
  row lands after the latest settled instant.
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from app import db
from app.services import queries
from tests.p4_helpers import (
    FIXED_NOW_MS,
    add_player,
    add_relation,
    insert_ledger,
    iso,
    ledger_rows as fetch_ledger_rows,
    ops_login,
    post_result,
    rows,
    seed_scene,
    settle,
)

FORBIDDEN_KEYS = {
    "steam_friend_code",
    "wechat_nick",
    "password_hash",
    "signup_ip_hash",
    "password",
    "token_hash",
}
POSTER_KEYS = {
    "available",
    "season",
    "period",
    "status",
    "generated_at",
    "champion",
    "period_mvp",
    "cumulative_leader",
    "rank_changes",
    "rank_changes_count",
    "notes",
}
CARD_KEYS = {
    "season",
    "player",
    "scope",
    "period_filter",
    "period",
    "available_periods",
    "latest_settled_period",
    "status",
    "generated_at",
    "has_data",
    "rank",
    "total",
    "positive_sum",
    "negative_title_count",
    "negative_sum",
    "periods_played",
    "matches_played",
    "wins",
    "losses",
    "win_rate",
    "honors",
    "grudges",
    "note",
    "empty_label",
}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _get(client, path: str) -> dict[str, Any]:
    resp = client.get(path)
    assert resp.status_code == 200, f"{resp.status_code} {resp.text}"
    return resp.json()


def _poster(client, query: str = "") -> dict[str, Any]:
    url = "/api/share/poster" + (f"?{query}" if query else "")
    return _get(client, url)


def _card(client, player_id: int, query: str = "") -> dict[str, Any]:
    url = f"/api/share/card/{player_id}" + (f"?{query}" if query else "")
    return _get(client, url)


def _collect(value: Any, keys: set[str], strings: list[str]) -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            keys.add(str(key))
            _collect(nested, keys, strings)
    elif isinstance(value, list):
        for item in value:
            _collect(item, keys, strings)
    elif isinstance(value, str):
        strings.append(value)


def _assert_no_private(value: Any) -> None:
    keys: set[str] = set()
    strings: list[str] = []
    _collect(value, keys, strings)
    assert not (keys & FORBIDDEN_KEYS), keys & FORBIDDEN_KEYS
    joined = "\n".join(strings)
    assert "wx_" not in joined
    assert "98765" not in joined
    assert "scrypt$" not in joined


def _insert_period(
    season_id: int,
    period_no: int,
    *,
    status: str = "settled",
    created_at: str,
    drafted_at: str | None = None,
    settled_at: str | None = None,
) -> int:
    with db.write_connect() as conn:
        return int(
            conn.execute(
                text(
                    "INSERT INTO periods "
                    "  (season_id, period_no, status, drafted_at, settled_at, created_at) "
                    "VALUES (:sid, :no, :status, :drafted, :settled, :created) RETURNING id"
                ),
                {
                    "sid": int(season_id),
                    "no": int(period_no),
                    "status": status,
                    "drafted": drafted_at,
                    "settled": settled_at,
                    "created": created_at,
                },
            ).scalar_one()
        )


def _anonymize(player_id: int) -> None:
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE players SET nickname = :nick, status = 'withdrawn', "
                "       anonymized_at = :at, steam_friend_code = NULL, "
                "       wechat_nick = NULL, password_hash = NULL, "
                "       signup_ip_hash = NULL "
                " WHERE id = :id"
            ),
            {
                "nick": f"已删除-{player_id}",
                "at": iso(FIXED_NOW_MS),
                "id": int(player_id),
            },
        )


def _nickname(player_id: int) -> str:
    return rows(
        "SELECT nickname FROM players WHERE id = :pid", {"pid": int(player_id)}
    )[0]["nickname"]


def _steam(player_id: int) -> str:
    return rows(
        "SELECT steam_friend_code FROM players WHERE id = :pid",
        {"pid": int(player_id)},
    )[0]["steam_friend_code"]


def _expected_honor_players(
    honors_body: dict[str, Any], code: str
) -> list[dict[str, Any]]:
    entry = next(
        item for item in honors_body["honors"] if item["code"] == code
    )
    if entry["vacant"]:
        return []
    return [
        {
            "player_id": int(player["player_id"]),
            "nickname": player["nickname"],
            "value": int(player["value"]),
            "value_label": player["value_label"],
            "shared_rank": int(entry["shared_rank"]),
            "tied": bool(entry["tied"]),
        }
        for player in entry["players"]
    ]


def _expected_card_honors(
    honors_body: dict[str, Any], player_id: int, *, include_hall: bool
) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()

    def add(code: str, name: str) -> None:
        key = (code, name)
        if key not in seen:
            seen.add(key)
            out.append({"code": code, "name": name})

    def has_player(entry: dict[str, Any]) -> bool:
        return any(
            int(p["player_id"]) == int(player_id) for p in entry.get("players", [])
        )

    for honor in honors_body["honors"]:
        if honor.get("vacant"):
            continue
        if has_player(honor):
            add(honor["code"], honor["name"])
    if include_hall and honors_body["hall_of_fame"]["available"]:
        for entry in honors_body["hall_of_fame"]["entries"]:
            if entry.get("vacant"):
                continue
            if has_player(entry):
                add(entry["code"], entry["name"])
    return out


def _summarize_deltas(selected: list[dict[str, Any]]) -> dict[str, int]:
    deltas = [int(row["delta"]) for row in selected]
    negative = [delta for delta in deltas if delta < 0]
    return {
        "total": sum(deltas),
        "positive_sum": sum(delta for delta in deltas if delta > 0),
        "negative_title_count": len(negative),
        "negative_sum": sum(negative),
    }


def _expected_match_stats(
    season_id: int, player_id: int, period_ids: set[int]
) -> dict[str, int]:
    with db.connect() as conn:
        match_rows = [
            dict(row)
            for row in conn.execute(
                text(
                    "SELECT pm.id, pm.period_id, pm.team_a, pm.team_b, pm.status, "
                    "       pm.winner_team, p.period_no "
                    "  FROM period_matches pm "
                    "  JOIN periods p ON p.id = pm.period_id "
                    " WHERE p.season_id = :sid AND p.status = 'settled'"
                ),
                {"sid": int(season_id)},
            ).mappings().all()
        ]
        matches_played = 0
        wins = 0
        periods: set[int] = set()
        for match in match_rows:
            if int(match["period_id"]) not in period_ids:
                continue
            if match["status"] not in ("done", "forfeit"):
                continue
            if match["team_a"] is None or match["team_b"] is None:
                continue
            if match["winner_team"] is None:
                continue
            team_a_members = queries.members(
                conn, int(match["team_a"]), int(match["id"])
            )
            team_b_members = queries.members(
                conn, int(match["team_b"]), int(match["id"])
            )
            if int(player_id) not in (team_a_members | team_b_members):
                continue
            matches_played += 1
            periods.add(int(match["period_no"]))
            winner_team = int(match["winner_team"])
            winning = (
                team_a_members
                if winner_team == int(match["team_a"])
                else team_b_members
            )
            if int(player_id) in winning:
                wins += 1
    return {
        "periods_played": len(periods),
        "matches_played": matches_played,
        "wins": wins,
        "losses": matches_played - wins,
    }


# ---------------------------------------------------------------------------
# Empty / validation / read-only
# ---------------------------------------------------------------------------


def test_share_empty_no_season_validation_and_readonly(
    app_client, fixed_clock, db_path
):
    # No season yet: poster is 404; card is a graceful 200 empty card.
    resp = app_client.get("/api/share/poster")
    assert resp.status_code == 404
    body = resp.json()
    assert body["code"] == "not_found"
    assert "尚无已结算期次" in body["detail"]
    resp = app_client.get("/api/share/poster?period=1")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
    for bad in ("foo", "0", "-1"):
        resp_bad = app_client.get(f"/api/share/poster?period={bad}")
        assert resp_bad.status_code == 400, bad
        assert resp_bad.json()["code"] == "validation_error"

    pid = add_player(
        "零号选手",
        steam="98765999111",
        wechat="wx_secret",
        intro="介绍",
    )
    card = _card(app_client, pid)
    assert set(card) == CARD_KEYS
    assert card["season"] is None
    assert card["player"] == {"player_id": pid, "nickname": "零号选手"}
    assert card["scope"] == "all"
    assert card["period_filter"] == "all"
    assert card["period"] is None
    assert card["available_periods"] == []
    assert card["latest_settled_period"] is None
    assert card["status"] == "official"
    assert card["has_data"] is False
    assert card["rank"] is None
    assert card["total"] == 0
    assert card["positive_sum"] == 0
    assert card["negative_title_count"] == 0
    assert card["negative_sum"] == 0
    assert card["periods_played"] == 0
    assert card["matches_played"] == 0
    assert card["wins"] == 0
    assert card["losses"] == 0
    assert card["win_rate"] is None
    assert card["honors"] == []
    assert card["grudges"] == []
    assert card["note"] == "暂无战绩"
    assert card["empty_label"] == "暂无战绩"
    assert card["generated_at"]
    _assert_no_private(card)

    resp = app_client.get(f"/api/share/card/{pid}?period=1")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
    for bad_pid in ("0", "-1", "abc"):
        resp_bad = app_client.get(f"/api/share/card/{bad_pid}")
        assert resp_bad.status_code == 400, bad_pid
        assert resp_bad.json()["code"] == "validation_error"
    resp = app_client.get("/api/share/card/999999")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
    for bad in ("foo", "0", "-1"):
        resp_bad = app_client.get(f"/api/share/card/{pid}?period={bad}")
        assert resp_bad.status_code == 400, bad
        assert resp_bad.json()["code"] == "validation_error"

    # Public read-only: no write routes.
    assert app_client.post("/api/share/poster", json={}).status_code in (404, 405)
    assert app_client.post(f"/api/share/card/{pid}", json={}).status_code in (
        404,
        405,
    )

    # Season exists but no settled period: draft ledger rows never leak.
    scene = seed_scene(
        periods_total=2,
        finalize=True,
        relation_specs=[(("c", 0), ("p", 0), "grudge")],
    )
    sid, period_id = scene["season_id"], scene["period_id"]
    c0 = scene["captains"][0]
    assert any(r["period_id"] == period_id for r in fetch_ledger_rows(season_id=sid))

    resp = app_client.get("/api/share/poster")
    assert resp.status_code == 404
    assert resp.json()["code"] == "not_found"
    resp = app_client.get("/api/share/poster?period=1")
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"
    assert "第 1 期尚未结算" in resp.json()["detail"]
    for missing in (2, 3):
        resp = app_client.get(f"/api/share/poster?period={missing}")
        assert resp.status_code == 404
        assert resp.json()["code"] == "not_found"

    card = _card(app_client, c0)
    assert card["season"]["id"] == sid
    assert card["player"] == {"player_id": c0, "nickname": _nickname(c0)}
    assert card["available_periods"] == []
    assert card["latest_settled_period"] is None
    assert card["period"] is None
    assert card["has_data"] is False
    assert card["rank"] is None
    assert card["total"] == 0
    assert card["honors"] == []
    assert card["grudges"] == []
    assert card["note"] == "暂无战绩"
    resp = app_client.get(f"/api/share/card/{c0}?period=1")
    assert resp.status_code == 409
    assert resp.json()["code"] == "state_conflict"
    assert "第 1 期尚未结算" in resp.json()["detail"]
    assert app_client.get(f"/api/share/card/{c0}?period=2").status_code == 404
    _assert_no_private(card)


# ---------------------------------------------------------------------------
# Poster: settled shape, champion lineup, MVP/leader, first-period new entries
# ---------------------------------------------------------------------------


def test_share_poster_settled_champion_lineup_and_first_period_entries(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        periods_total=2,
        finalize=True,
        relation_specs=[(("c", 0), ("p", 0), "grudge")],
    )
    sid, period_id = scene["season_id"], scene["period_id"]
    # Mixed-fill grudge between p0 (team 1) and p1 (team 2): both appear, so
    # settlement books once_mixed NULL-period rows.  Clock advances so they are
    # created after period 1 opened (baseline excludes them).
    fixed_clock.advance(10_000)
    add_relation(
        sid,
        scene["pokemon"][0],
        scene["pokemon"][1],
        kind="grudge",
        a_fill="ally",
        b_fill="rival",
    )

    assert app_client.get("/api/share/poster").status_code == 404
    assert app_client.get("/api/share/poster?period=1").status_code == 409

    ops_login(app_client)
    rows_by_id = {int(m["id"]): m for m in scene["match_rows"]}
    semi_a = scene["matches"][("semi", 1)]
    semi_b = scene["matches"][("semi", 2)]
    post_result(app_client, semi_a, rows_by_id[semi_a]["team_a"])
    post_result(app_client, semi_b, rows_by_id[semi_b]["team_a"])
    final_row = rows(
        "SELECT * FROM period_matches WHERE period_id = :pid AND stage = 'final'",
        {"pid": period_id},
    )[0]
    final_id = int(final_row["id"])
    final_winner_team = int(final_row["team_a"])
    post_result(app_client, final_id, final_winner_team, score_a=2, score_b=1)
    settle(app_client, period_id, confirm=True)

    poster = _poster(app_client)
    assert set(poster) == POSTER_KEYS
    assert poster["available"] is True
    assert poster["status"] == "official"
    assert poster["season"] == {
        "id": sid,
        "name": "P4赛季",
        "status": "ongoing",
        "periods_total": 2,
    }
    period_brief = rows(
        "SELECT id, period_no, status, settled_at FROM periods WHERE id = :pid",
        {"pid": period_id},
    )[0]
    assert poster["period"] == {
        "id": period_id,
        "period_no": 1,
        "status": "settled",
        "settled_at": period_brief["settled_at"],
    }
    assert poster["generated_at"]
    poster_p1 = _poster(app_client, "period=1")
    assert poster_p1 == poster

    # ---- Champion lineup from the final winner's member replay ----
    team_row = rows(
        "SELECT id, seed_no, captain_id, team_sp FROM period_teams WHERE id = :tid",
        {"tid": final_winner_team},
    )[0]
    captain_id = int(team_row["captain_id"])
    with db.connect() as conn:
        expected_member_set = queries.members(
            conn, final_winner_team, final_id
        )
    pick_rows = rows(
        "SELECT player_id FROM draft_picks "
        " WHERE period_id = :pid AND team_id = :tid ORDER BY pick_no, id",
        {"pid": period_id, "tid": final_winner_team},
    )
    expected_order: list[int] = []
    if captain_id in expected_member_set:
        expected_order.append(captain_id)
    for pick in pick_rows:
        pid_ = int(pick["player_id"])
        if pid_ in expected_member_set and pid_ not in expected_order:
            expected_order.append(pid_)
    for pid_ in sorted(expected_member_set):
        if pid_ not in expected_order:
            expected_order.append(pid_)
    nick_map = {
        int(r["id"]): r["nickname"]
        for r in rows("SELECT id, nickname FROM players")
    }
    champion = poster["champion"]
    assert champion is not None
    assert champion["team_id"] == final_winner_team
    assert champion["seed_no"] == int(team_row["seed_no"])
    assert champion["team_sp"] == int(team_row["team_sp"])
    assert champion["captain"] == {
        "player_id": captain_id,
        "nickname": nick_map[captain_id],
    }
    assert champion["members"] == [
        {
            "player_id": pid_,
            "nickname": nick_map[pid_],
            "role": "captain" if pid_ == captain_id else "pokemon",
        }
        for pid_ in expected_order
    ]
    assert champion["members"][0]["role"] == "captain"
    assert len(champion["members"]) == len(expected_member_set)
    assert champion["match_score"] == {
        "score_a": 2,
        "score_b": 1,
        "winner_team": final_winner_team,
        "status": "done",
    }

    # ---- Period MVP / cumulative leader from the honors read model ----
    honors_body = _get(app_client, "/api/honors?period=1")
    assert poster["period_mvp"] == _expected_honor_players(
        honors_body, "period_mvp"
    )
    assert poster["cumulative_leader"] == _expected_honor_players(
        honors_body, "leader_goose"
    )
    assert poster["period_mvp"]
    assert poster["cumulative_leader"]
    for item in poster["period_mvp"] + poster["cumulative_leader"]:
        assert set(item) == {
            "player_id",
            "nickname",
            "value",
            "value_label",
            "shared_rank",
            "tied",
        }

    # ---- First period: empty baseline → every after row is a new entry ----
    standings_p1 = _get(app_client, "/api/standings?period=1")
    standings_by_pid = {
        int(row["player_id"]): row for row in standings_p1["rows"]
    }
    changes = poster["rank_changes"]
    assert poster["rank_changes_count"] == len(changes) == len(standings_by_pid)
    assert changes == sorted(
        changes, key=lambda item: (item["rank_after"], item["player_id"])
    )
    for item in changes:
        assert set(item) == {
            "player_id",
            "nickname",
            "rank_before",
            "rank_after",
            "rank_change",
            "total_before",
            "total_after",
            "is_new_entry",
        }
        expect_row = standings_by_pid[item["player_id"]]
        assert item["rank_after"] == int(expect_row["rank"])
        assert item["total_after"] == int(expect_row["total"])
        assert item["rank_before"] is None
        assert item["rank_change"] is None
        assert item["total_before"] == 0
        assert item["is_new_entry"] is True
        assert item["nickname"] == nick_map[item["player_id"]]
    assert poster["notes"] == []
    _assert_no_private(poster)


# ---------------------------------------------------------------------------
# Poster: ties, vacancy, rank skipping, anonymization
# ---------------------------------------------------------------------------


def test_share_poster_ties_vacant_and_anonymized(app_client, fixed_clock, db_path):
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, period_id = scene["season_id"], scene["period_id"]
    c0, c1 = scene["captains"][0], scene["captains"][1]
    p0, p1, p2 = (
        scene["pokemon"][0],
        scene["pokemon"][1],
        scene["pokemon"][2],
    )
    # Period 1: c0/c1 tie at 10 (MVP shared rank 1); p0/p2 tie at 4; p1 -5.
    for cap in (c0, c1):
        insert_ledger(
            sid, period_id, cap, "shouren", 7, board="captain",
            event_key=f"tie:p1:{cap}:sr",
        )
        insert_ledger(
            sid, period_id, cap, "pozhen", 3, board="captain",
            event_key=f"tie:p1:{cap}:pz",
        )
    for poke in (p0, p2):
        insert_ledger(
            sid, period_id, poke, "daozhen", 1, board="pokemon",
            event_key=f"tie:p1:{poke}:dz",
        )
        insert_ledger(
            sid, period_id, poke, "pozhen", 3, board="pokemon",
            event_key=f"tie:p1:{poke}:pz",
        )
    insert_ledger(
        sid, period_id, p1, "yongqi", -5, board="pokemon",
        event_key="tie:p1:p1:yq",
    )
    # One-off NULL row for p0 created before period 1 settled: p0 cumulative
    # 4 + 7 = 11 > 10, so cumulative leader is p0 alone while period MVP stays
    # the c0/c1 tie (once_mixed never enters the period board).
    insert_ledger(
        sid, None, p0, "laoliu", 7, board=None,
        created_at=iso(FIXED_NOW_MS + 500), event_key="tie:null:p0:l6",
    )

    poster = _poster(app_client, "period=1")
    assert poster["champion"] is None
    assert poster["notes"]  # champion vacancy note

    # Tied MVP: shared rank 1, both listed, period label.
    mvp = poster["period_mvp"]
    assert {item["player_id"] for item in mvp} == {c0, c1}
    assert all(item["value"] == 10 for item in mvp)
    assert all(item["value_label"] == "本期积分 10 分" for item in mvp)
    assert all(item["shared_rank"] == 1 and item["tied"] is True for item in mvp)

    # Cumulative leader: p0 alone at 11 (includes NULL one-off row).
    leader = poster["cumulative_leader"]
    assert [item["player_id"] for item in leader] == [p0]
    assert leader[0]["value"] == 11
    assert leader[0]["value_label"] == "总分 11 分"
    assert leader[0]["shared_rank"] == 1
    assert leader[0]["tied"] is False

    # Rank changes: all new entries; p0 rank 1 / c0+c1 tied rank 2 / p2 rank 4.
    changes = {item["player_id"]: item for item in poster["rank_changes"]}
    assert changes[p0]["rank_after"] == 1
    assert changes[p0]["total_after"] == 11
    assert changes[c0]["rank_after"] == 2
    assert changes[c1]["rank_after"] == 2
    assert changes[p2]["rank_after"] == 4
    assert changes[p1]["total_after"] == -5
    assert all(item["is_new_entry"] for item in poster["rank_changes"])
    assert all(item["rank_before"] is None for item in poster["rank_changes"])
    assert all(item["rank_change"] is None for item in poster["rank_changes"])

    # Anonymized players only show 已删除-{id}.
    orig_c0 = _nickname(c0)
    orig_p0 = _nickname(p0)
    _anonymize(c0)
    _anonymize(p0)
    after = _poster(app_client, "period=1")
    serialized = json.dumps(after, ensure_ascii=False)
    assert orig_c0 not in serialized
    assert orig_p0 not in serialized
    assert f"已删除-{c0}" in serialized
    assert f"已删除-{p0}" in serialized
    mvp_after = {item["player_id"]: item for item in after["period_mvp"]}
    assert mvp_after[c0]["nickname"] == f"已删除-{c0}"
    assert after["cumulative_leader"][0]["nickname"] == f"已删除-{p0}"
    changes_after = {
        item["player_id"]: item for item in after["rank_changes"]
    }
    assert changes_after[c0]["nickname"] == f"已删除-{c0}"
    assert changes_after[p0]["nickname"] == f"已删除-{p0}"
    _assert_no_private(after)

    card = _card(app_client, c0, "period=1")
    assert card["player"] == {"player_id": c0, "nickname": f"已删除-{c0}"}
    assert orig_c0 not in json.dumps(card, ensure_ascii=False)
    _assert_no_private(card)


def test_share_poster_vacant_honors_and_zero_board(app_client, fixed_clock, db_path):
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    poster = _poster(app_client, "period=1")
    assert poster["champion"] is None
    assert poster["period_mvp"] == []
    assert poster["cumulative_leader"] == []
    assert poster["notes"]
    changes = poster["rank_changes"]
    assert len(changes) == poster["rank_changes_count"] == 20
    # No ledger rows at all: every entrant ties at rank 1 with total 0 and is
    # marked as a new entry because the baseline has no data.
    assert all(item["rank_after"] == 1 for item in changes)
    assert all(item["total_after"] == 0 for item in changes)
    assert all(item["is_new_entry"] is True for item in changes)
    assert all(item["rank_before"] is None for item in changes)
    assert all(item["rank_change"] is None for item in changes)
    assert [item["player_id"] for item in changes] == sorted(
        item["player_id"] for item in changes
    )


# ---------------------------------------------------------------------------
# Poster: rank changes vs pre-open baseline + snapshot immutability
# ---------------------------------------------------------------------------


def test_share_poster_rank_changes_baseline_and_snapshot_stability(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, p1_id = scene["season_id"], scene["period_id"]
    c0, c1, c2, c3 = scene["captains"]
    p0 = scene["pokemon"][0]
    p1 = scene["pokemon"][1]
    p5 = scene["pokemon"][5]

    # Period 1: c0 10, c1 4, p0 3.
    insert_ledger(sid, p1_id, c0, "shouren", 7, board="captain", event_key="base:p1:c0:sr")
    insert_ledger(sid, p1_id, c0, "pozhen", 3, board="captain", event_key="base:p1:c0:pz")
    insert_ledger(sid, p1_id, c1, "pozhen", 3, board="captain", event_key="base:p1:c1:pz")
    insert_ledger(sid, p1_id, c1, "daozhen", 1, board="captain", event_key="base:p1:c1:dz")
    insert_ledger(sid, p1_id, p0, "pozhen", 3, board="pokemon", event_key="base:p1:p0:pz")

    poster_p1_before = _poster(app_client, "period=1")
    p1_changes = {item["player_id"]: item for item in poster_p1_before["rank_changes"]}
    assert p1_changes[c0]["rank_after"] == 1 and p1_changes[c0]["total_after"] == 10
    assert p1_changes[c1]["rank_after"] == 2 and p1_changes[c1]["total_after"] == 4
    assert p1_changes[p0]["rank_after"] == 3 and p1_changes[p0]["total_after"] == 3
    assert p1_changes[c3]["rank_after"] == 4 and p1_changes[c3]["total_after"] == 0
    assert all(item["is_new_entry"] for item in poster_p1_before["rank_changes"])

    # Period 2 opens at +5000 and settles at +9000.
    p2_id = _insert_period(
        sid,
        2,
        status="settled",
        created_at=iso(FIXED_NOW_MS + 5000),
        drafted_at=iso(FIXED_NOW_MS + 6000),
        settled_at=iso(FIXED_NOW_MS + 9000),
    )
    # c3 no-show row created at +2000 (before P2 opened) → in baseline.
    insert_ledger(
        sid, None, c3, "linzhentaotao", -7, board="pokemon",
        created_at=iso(FIXED_NOW_MS + 2000), event_key="base:null:c3:lzt",
    )
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE season_captains SET status = 'withdrawn', withdrawn_at = :at "
                " WHERE season_id = :sid AND player_id = :pid"
            ),
            {"sid": sid, "pid": c3, "at": iso(FIXED_NOW_MS + 2000)},
        )
    # P2 period rows: c1 +10, p0 +8, c2 +5.
    insert_ledger(sid, p2_id, c1, "shouren", 7, board="captain", event_key="base:p2:c1:sr")
    insert_ledger(sid, p2_id, c1, "pozhen", 3, board="captain", event_key="base:p2:c1:pz")
    insert_ledger(sid, p2_id, p0, "shouren", 7, board="pokemon", event_key="base:p2:p0:sr")
    insert_ledger(sid, p2_id, p0, "daozhen", 1, board="pokemon", event_key="base:p2:p0:dz")
    insert_ledger(sid, p2_id, c2, "duoguan", 5, board="captain", event_key="base:p2:c2:dg")
    # p0 one-off +5 created at +7000 (after P2 opened, before settled):
    # excluded from baseline, included in after snapshot.
    insert_ledger(
        sid, None, p0, "laoliu", 5, board=None,
        created_at=iso(FIXED_NOW_MS + 7000), event_key="base:null:p0:l6",
    )
    # c2 one-off +50 created at +12000 (after P2 settled): excluded from P2.
    insert_ledger(
        sid, None, c2, "laoliu", 50, board=None,
        created_at=iso(FIXED_NOW_MS + 12000), event_key="base:later:c2:l6",
    )

    poster_p2 = _poster(app_client, "period=2")
    assert poster_p2["period"]["period_no"] == 2
    assert poster_p2["champion"] is None
    # Period MVP is c1 (P2-only board: c1 10, p0 8, c2 5).
    assert [(i["player_id"], i["value"]) for i in poster_p2["period_mvp"]] == [
        (c1, 10)
    ]
    assert poster_p2["period_mvp"][0]["value_label"] == "本期积分 10 分"
    # Cumulative leader is p0 at 16 (P1 3 + p0 NULL 5 + P2 8).
    assert [(i["player_id"], i["value"]) for i in poster_p2["cumulative_leader"]] == [
        (p0, 16)
    ]
    assert poster_p2["cumulative_leader"][0]["value_label"] == "总分 16 分"

    changes = poster_p2["rank_changes"]
    assert len(changes) == poster_p2["rank_changes_count"] == 20
    assert changes == sorted(
        changes, key=lambda item: (item["rank_after"], item["player_id"])
    )
    by_pid = {item["player_id"]: item for item in changes}
    # p0: baseline 3 (P1 only, P2-opened-onwards NULL excluded) → after 1.
    assert by_pid[p0]["rank_before"] == 3
    assert by_pid[p0]["total_before"] == 3
    assert by_pid[p0]["rank_after"] == 1
    assert by_pid[p0]["total_after"] == 16
    assert by_pid[p0]["rank_change"] == 2
    assert by_pid[p0]["is_new_entry"] is False
    # c1: 4 → 14, rank unchanged 2.
    assert by_pid[c1]["rank_before"] == 2
    assert by_pid[c1]["total_before"] == 4
    assert by_pid[c1]["rank_after"] == 2
    assert by_pid[c1]["total_after"] == 14
    assert by_pid[c1]["rank_change"] == 0
    assert by_pid[c1]["is_new_entry"] is False
    # c0: 10 → 10, rank 1 → 3.
    assert by_pid[c0]["rank_before"] == 1
    assert by_pid[c0]["rank_after"] == 3
    assert by_pid[c0]["rank_change"] == -2
    assert by_pid[c0]["total_before"] == 10
    assert by_pid[c0]["total_after"] == 10
    # c2: baseline zero tie rank 4 → 5 points, still rank 4 (later +50 excluded).
    assert by_pid[c2]["rank_before"] == 4
    assert by_pid[c2]["total_before"] == 0
    assert by_pid[c2]["rank_after"] == 4
    assert by_pid[c2]["total_after"] == 5
    assert by_pid[c2]["rank_change"] == 0
    # c3: baseline includes pre-open -7; zero-total entrants outrank negative
    # totals too, so c3 stays last at rank 20 in both snapshots.
    assert by_pid[c3]["rank_before"] == 20
    assert by_pid[c3]["total_before"] == -7
    assert by_pid[c3]["rank_after"] == 20
    assert by_pid[c3]["total_after"] == -7
    assert by_pid[c3]["rank_change"] == 0
    # A zero-total entrant shares baseline rank 4 and after rank 5.
    assert by_pid[p1]["rank_before"] == 4
    assert by_pid[p1]["total_before"] == 0
    assert by_pid[p1]["rank_after"] == 5
    assert by_pid[p1]["total_after"] == 0
    assert by_pid[p1]["rank_change"] == -1
    # Ties share rank and skip: ranks 1..4, fifteen tied zeros at 5, c3 at 20.
    assert [item["rank_after"] for item in changes[:4]] == [1, 2, 3, 4]
    assert all(item["rank_after"] == 5 for item in changes[4:19])
    assert changes[19]["player_id"] == c3
    assert changes[19]["rank_after"] == 20
    assert poster_p2["notes"]  # no final match

    # ---- Later promotion + no-show + later settled period: P2 unchanged ----
    p3_id = _insert_period(
        sid,
        3,
        status="settled",
        created_at=iso(FIXED_NOW_MS + 20000),
        drafted_at=iso(FIXED_NOW_MS + 21000),
        settled_at=iso(FIXED_NOW_MS + 25000),
    )
    insert_ledger(sid, p3_id, c0, "duoguan", 5, board="captain", event_key="base:p3:c0:dg")
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO season_captains "
                "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
                "VALUES (:sid, :pid, 4, 'substitute', 'active', :at)"
            ),
            {"sid": sid, "pid": p5, "at": iso(FIXED_NOW_MS + 13000)},
        )
    insert_ledger(
        sid, None, p5, "laoliu", 40, board=None,
        created_at=iso(FIXED_NOW_MS + 14000), event_key="base:later:p5:l6",
    )
    insert_ledger(
        sid, None, c3, "linzhentaotao", -7, board="pokemon",
        created_at=iso(FIXED_NOW_MS + 15000), event_key="base:later:c3:lzt",
    )

    assert _poster(app_client, "period=2") == poster_p2
    assert _poster(app_client, "period=1") == poster_p1_before
    latest = _poster(app_client)
    assert latest["period"]["period_no"] == 3
    assert latest["period"]["id"] == p3_id


# ---------------------------------------------------------------------------
# Card: full settle flow stats, honors, grudges, privacy
# ---------------------------------------------------------------------------


def test_share_card_full_flow_stats_honors_grudges_and_privacy(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        periods_total=2,
        finalize=True,
        relation_specs=[(("c", 0), ("p", 0), "grudge")],
    )
    sid, period_id = scene["season_id"], scene["period_id"]
    fixed_clock.advance(10_000)

    rows_by_id = {int(m["id"]): m for m in scene["match_rows"]}
    semi_a = scene["matches"][("semi", 1)]
    semi_b = scene["matches"][("semi", 2)]
    semi1 = rows_by_id[semi_a]
    team_a1, team_b1 = int(semi1["team_a"]), int(semi1["team_b"])
    captains = {
        int(r["id"]): int(r["captain_id"])
        for r in rows(
            "SELECT id, captain_id FROM period_teams WHERE period_id = :pid",
            {"pid": period_id},
        )
    }
    picks: dict[int, list[int]] = {}
    for pick in rows(
        "SELECT team_id, player_id FROM draft_picks "
        " WHERE period_id = :pid ORDER BY pick_no, id",
        {"pid": period_id},
    ):
        picks.setdefault(int(pick["team_id"]), []).append(int(pick["player_id"]))

    grudge_a = captains[team_a1]
    grudge_b = captains[team_b1]
    bond_x, bond_y = picks[team_a1][2], picks[team_a1][3]
    mixed_x, mixed_y = picks[team_a1][0], picks[team_b1][0]
    oneway_target = picks[team_a1][1]
    assert len({grudge_a, grudge_b, bond_x, bond_y, mixed_x, mixed_y, oneway_target}) == 7

    # Established relations: bond (teammates), mixed grudge (opposing teams).
    add_relation(sid, bond_x, bond_y, kind="bond")
    add_relation(sid, mixed_x, mixed_y, kind="grudge", a_fill="ally", b_fill="rival")
    add_relation(sid, grudge_a, grudge_b, kind="grudge")
    # One-way raw fill: never an established relation, never on the card.
    with db.write_connect() as conn:
        conn.execute(
            text(
                "INSERT INTO player_relations "
                "  (from_player, to_player, to_steam_id, kind) "
                "VALUES (:a, :b, :steam, 'rival')"
            ),
            {
                "a": grudge_a,
                "b": oneway_target,
                "steam": _steam(oneway_target),
            },
        )

    ops_login(app_client)
    post_result(app_client, semi_a, rows_by_id[semi_a]["team_a"])
    post_result(app_client, semi_b, rows_by_id[semi_b]["team_a"])
    final_row = rows(
        "SELECT * FROM period_matches WHERE period_id = :pid AND stage = 'final'",
        {"pid": period_id},
    )[0]
    final_id = int(final_row["id"])
    assert int(final_row["team_a"]) == team_a1
    post_result(app_client, final_id, team_a1, score_a=2, score_b=1)
    settle(app_client, period_id, confirm=True)

    settled_at = rows(
        "SELECT settled_at FROM periods WHERE id = :pid", {"pid": period_id}
    )[0]["settled_at"]
    all_ledger = fetch_ledger_rows(season_id=sid)
    assert any(
        r["period_id"] is None and int(r["player_id"]) == mixed_x
        for r in all_ledger
    )
    assert any(
        r["period_id"] is None and int(r["player_id"]) == mixed_y
        for r in all_ledger
    )

    standings_all = _get(app_client, "/api/standings")
    standings_p1 = _get(app_client, "/api/standings?period=1")
    honors_p1 = _get(app_client, "/api/honors?period=1")

    def standings_row(body: dict[str, Any], pid: int) -> dict[str, Any]:
        return next(int_row for int_row in body["rows"] if int(int_row["player_id"]) == pid)

    def ledger_for(pid: int, *, period_scope: bool = True) -> list[dict[str, Any]]:
        selected = []
        for row in all_ledger:
            if int(row["player_id"]) != pid:
                continue
            if row["period_id"] is None:
                created = row.get("created_at")
                if period_scope and created and str(created) > str(settled_at):
                    continue
                selected.append(row)
            elif int(row["period_id"]) == period_id:
                selected.append(row)
        return selected

    for pid in (grudge_a, grudge_b, mixed_x, mixed_y, bond_x):
        card_all = _card(app_client, pid)
        card_p1 = _card(app_client, pid, "period=1")
        assert set(card_all) == CARD_KEYS
        assert card_all["season"] == {
            "id": sid,
            "name": "P4赛季",
            "status": "ongoing",
            "periods_total": 2,
        }
        assert card_all["player"] == {"player_id": pid, "nickname": _nickname(pid)}
        assert card_all["scope"] == "all"
        assert card_all["period_filter"] == "all"
        assert card_all["period"] is None
        assert card_all["available_periods"] == [1]
        assert card_all["latest_settled_period"]["period_no"] == 1
        assert card_all["latest_settled_period"]["id"] == period_id
        assert card_all["status"] == "official"
        assert card_all["note"] is None
        assert card_all["empty_label"] == "暂无战绩"
        assert card_all["has_data"] is True

        for card, standings_body in ((card_all, standings_all), (card_p1, standings_p1)):
            expect_row = standings_row(standings_body, pid)
            assert card["rank"] == int(expect_row["rank"])
            assert card["total"] == int(expect_row["total"])
            delta = _summarize_deltas(ledger_for(pid))
            assert card["total"] == delta["total"]
            assert card["positive_sum"] == delta["positive_sum"]
            assert card["negative_title_count"] == delta["negative_title_count"]
            assert card["negative_sum"] == delta["negative_sum"]
            expect_match = _expected_match_stats(sid, pid, {period_id})
            assert card["periods_played"] == expect_match["periods_played"]
            assert card["matches_played"] == expect_match["matches_played"]
            assert card["wins"] == expect_match["wins"]
            assert card["losses"] == expect_match["losses"]
            if expect_match["matches_played"] > 0:
                assert card["win_rate"] == round(
                    expect_match["wins"] / expect_match["matches_played"], 4
                )
            else:
                assert card["win_rate"] is None
            assert card["honors"] == _expected_card_honors(
                honors_p1, pid, include_hall=False
            )
        assert card_p1["scope"] == 1
        assert card_p1["period_filter"] == 1
        assert card_p1["period"]["id"] == period_id
        assert card_p1["period"]["period_no"] == 1
        _assert_no_private(card_all)
        _assert_no_private(card_p1)

    # Explicit expected values for the target pair.
    card_a = _card(app_client, grudge_a, "period=1")
    assert card_a["matches_played"] == 2  # semi 1 + final (team_a1 won both)
    assert card_a["wins"] == 2
    assert card_a["losses"] == 0
    assert card_a["periods_played"] == 1
    assert card_a["win_rate"] == 1.0
    assert isinstance(card_a["rank"], int)
    card_b = _card(app_client, grudge_b, "period=1")
    assert card_b["matches_played"] == 1  # semi 1 only, lost
    assert card_b["wins"] == 0
    assert card_b["losses"] == 1
    assert card_b["periods_played"] == 1
    assert card_b["win_rate"] == 0.0

    # ---- Grudges: established kind='grudge' encounters only ----
    nick_a, nick_b = _nickname(grudge_a), _nickname(grudge_b)
    assert card_a["grudges"] == [
        {
            "opponent_id": grudge_b,
            "opponent_nickname": nick_b,
            "wins": 1,
            "losses": 0,
            "encounters": [
                {
                    "period_no": 1,
                    "match_id": semi_a,
                    "winner_id": grudge_a,
                    "winner_nickname": nick_a,
                    "loser_id": grudge_b,
                    "loser_nickname": nick_b,
                }
            ],
        }
    ]
    assert card_b["grudges"] == [
        {
            "opponent_id": grudge_a,
            "opponent_nickname": nick_a,
            "wins": 0,
            "losses": 1,
            "encounters": [
                {
                    "period_no": 1,
                    "match_id": semi_a,
                    "winner_id": grudge_a,
                    "winner_nickname": nick_a,
                    "loser_id": grudge_b,
                    "loser_nickname": nick_b,
                }
            ],
        }
    ]
    # One-way raw relation is never exposed.
    assert all(g["opponent_id"] != oneway_target for g in card_a["grudges"])
    # Bonds never appear as grudges.
    card_bond = _card(app_client, bond_x, "period=1")
    assert all(g["opponent_id"] != bond_y for g in card_bond["grudges"])
    card_oneway = _card(app_client, oneway_target, "period=1")
    assert card_oneway["grudges"] == []
    # Mixed-fill grudge pair met in semi 1 (mixed_x's team_a1 won).
    card_mixed = _card(app_client, mixed_y, "period=1")
    assert card_mixed["grudges"][0]["opponent_id"] == mixed_x
    assert card_mixed["grudges"][0]["wins"] == 0
    assert card_mixed["grudges"][0]["losses"] == 1
    assert len(card_mixed["grudges"][0]["encounters"]) == 1
    # mixed_y's NULL once_mixed negative row is included in the card stats.
    mixed_rows = ledger_for(mixed_y)
    assert any(row["period_id"] is None for row in mixed_rows)
    expected_mixed = _summarize_deltas(mixed_rows)
    assert card_mixed["total"] == expected_mixed["total"]
    assert card_mixed["positive_sum"] == expected_mixed["positive_sum"]
    assert card_mixed["negative_title_count"] == expected_mixed["negative_title_count"]
    assert card_mixed["negative_sum"] == expected_mixed["negative_sum"]

    # ---- Zero-data non-entrant: graceful empty card ----
    extra = scene["extras"][0]
    zero = _card(app_client, extra)
    assert zero["has_data"] is False
    assert zero["rank"] is None
    assert zero["total"] == 0
    assert zero["matches_played"] == 0
    assert zero["win_rate"] is None
    assert zero["honors"] == []
    assert zero["grudges"] == []
    assert zero["note"] == "暂无战绩"
    assert zero["empty_label"] == "暂无战绩"
    assert zero["available_periods"] == [1]
    _assert_no_private(zero)

    # ---- Anonymization: live nicknames only, no private fields ----
    orig_b = _nickname(grudge_b)
    _anonymize(grudge_b)
    card_a_after = _card(app_client, grudge_a, "period=1")
    assert orig_b not in json.dumps(card_a_after, ensure_ascii=False)
    assert card_a_after["grudges"][0]["opponent_nickname"] == f"已删除-{grudge_b}"
    enc = card_a_after["grudges"][0]["encounters"][0]
    assert enc["loser_nickname"] == f"已删除-{grudge_b}"
    card_b_after = _card(app_client, grudge_b, "period=1")
    assert card_b_after["player"] == {
        "player_id": grudge_b,
        "nickname": f"已删除-{grudge_b}",
    }
    _assert_no_private(card_a_after)
    _assert_no_private(card_b_after)

    # Read-only: GETs never mutate the ledger.
    ledger_before = [(r["id"], r["event_key"]) for r in fetch_ledger_rows(season_id=sid)]
    _card(app_client, grudge_a)
    _card(app_client, mixed_x, "period=1")
    _poster(app_client, "period=1")
    assert [
        (r["id"], r["event_key"]) for r in fetch_ledger_rows(season_id=sid)
    ] == ledger_before


# ---------------------------------------------------------------------------
# Card: period filter vs all, flowing + hall honors, snapshot stability
# ---------------------------------------------------------------------------


def test_share_card_period_filter_hall_of_fame_and_snapshot_stability(
    app_client, fixed_clock, db_path
):
    scene = seed_scene(
        season_status="finished",
        periods_total=2,
        finalize=False,
        period_status="settled",
        with_draft_state=False,
    )
    sid, p1_id = scene["season_id"], scene["period_id"]
    c0, c1, c2, c3 = scene["captains"]
    p0, p1, p2 = (
        scene["pokemon"][0],
        scene["pokemon"][1],
        scene["pokemon"][2],
    )
    p5 = scene["pokemon"][5]
    extra = scene["extras"][0]

    # Period 1 ledger: c0 15 (duoguan+shouren+pozhen), c1 4, p0 3, p1 1, p2 -5.
    insert_ledger(sid, p1_id, c0, "duoguan", 5, board="captain", event_key="card:p1:c0:dg")
    insert_ledger(sid, p1_id, c0, "shouren", 7, board="captain", event_key="card:p1:c0:sr")
    insert_ledger(sid, p1_id, c0, "pozhen", 3, board="captain", event_key="card:p1:c0:pz")
    insert_ledger(sid, p1_id, c1, "pozhen", 3, board="captain", event_key="card:p1:c1:pz")
    insert_ledger(sid, p1_id, c1, "daozhen", 1, board="captain", event_key="card:p1:c1:dz")
    insert_ledger(sid, p1_id, p0, "pozhen", 3, board="pokemon", event_key="card:p1:p0:pz")
    insert_ledger(sid, p1_id, p1, "daozhen", 1, board="pokemon", event_key="card:p1:p1:dz")
    insert_ledger(sid, p1_id, p2, "yongqi", -5, board="pokemon", event_key="card:p1:p2:yq")

    # Period 1 view: c0 leads; hall of fame is NOT included for period scope.
    card_c0_p1 = _card(app_client, c0, "period=1")
    assert card_c0_p1["scope"] == 1
    assert card_c0_p1["period"]["id"] == p1_id
    assert card_c0_p1["period"]["period_no"] == 1
    assert card_c0_p1["available_periods"] == [1]
    assert card_c0_p1["latest_settled_period"]["period_no"] == 1
    assert card_c0_p1["rank"] == 1
    assert card_c0_p1["total"] == 15
    assert card_c0_p1["positive_sum"] == 15
    assert card_c0_p1["negative_title_count"] == 0
    assert card_c0_p1["matches_played"] == 0
    assert card_c0_p1["periods_played"] == 0
    assert card_c0_p1["win_rate"] is None
    honors_p1 = _get(app_client, "/api/honors?period=1")
    expected_p1_honors = _expected_card_honors(
        honors_p1, c0, include_hall=False
    )
    assert card_c0_p1["honors"] == expected_p1_honors
    assert {item["code"] for item in card_c0_p1["honors"]} == {
        "leader_goose",
        "captain_king",
        "period_mvp",
        "defending_champion",
        "avenger",
    }
    assert "legend_captain" not in {i["code"] for i in card_c0_p1["honors"]}

    # Season scope (latest settled = period 1): flowing + available hall honors.
    card_c0_all_p1 = _card(app_client, c0)
    honors_p1_all = _get(app_client, "/api/honors?period=1")
    assert honors_p1_all["hall_of_fame"]["available"] is True
    assert card_c0_all_p1["period"] is None
    assert card_c0_all_p1["latest_settled_period"]["period_no"] == 1
    assert card_c0_all_p1["honors"] == _expected_card_honors(
        honors_p1_all, c0, include_hall=True
    )
    c0_all_codes = {item["code"] for item in card_c0_all_p1["honors"]}
    assert {
        "leader_goose",
        "captain_king",
        "period_mvp",
        "defending_champion",
        "avenger",
        "legend_captain",
        "champion_harvester",
        "nemesis_finisher",
    } <= c0_all_codes
    # No duplicates by (code, name).
    pairs = [(item["code"], item["name"]) for item in card_c0_all_p1["honors"]]
    assert len(pairs) == len(set(pairs))
    # p0: strongest pokemon flowing + pokemon_master hall for season scope.
    card_p0_all = _card(app_client, p0)
    p0_codes = {item["code"] for item in card_p0_all["honors"]}
    assert {"strongest_pokemon", "pokemon_master"} <= p0_codes
    p0_p1_codes = {
        item["code"] for item in _card(app_client, p0, "period=1")["honors"]
    }
    assert p0_p1_codes == {"strongest_pokemon"}
    # p2 negative stats in period 1.
    card_p2 = _card(app_client, p2, "period=1")
    assert card_p2["total"] == -5
    assert card_p2["positive_sum"] == 0
    assert card_p2["negative_title_count"] == 1
    assert card_p2["negative_sum"] == -5

    # Zero-data non-entrant card.
    zero = _card(app_client, extra)
    assert zero["has_data"] is False
    assert zero["rank"] is None
    assert zero["total"] == 0
    assert zero["note"] == "暂无战绩"

    # ---- Period 2 opened at +2000, settled at +5000 ----
    assert app_client.get(f"/api/share/card/{c0}?period=2").status_code == 404
    p2_id = _insert_period(
        sid,
        2,
        status="settled",
        created_at=iso(FIXED_NOW_MS + 2000),
        drafted_at=iso(FIXED_NOW_MS + 2500),
        settled_at=iso(FIXED_NOW_MS + 5000),
    )
    insert_ledger(sid, p2_id, c1, "duoguan", 5, board="captain", event_key="card:p2:c1:dg")
    insert_ledger(sid, p2_id, c1, "shouren", 7, board="captain", event_key="card:p2:c1:sr")
    insert_ledger(sid, p2_id, c1, "pozhen", 3, board="captain", event_key="card:p2:c1:pz")
    # c0 NULL laoliu +6 created at +1500: after P1 settled (+1000) so excluded
    # from period 1 scope, but before P2 settled (+5000) so included in P2
    # scope and the cumulative latest-settled snapshot (c0 total 21).
    insert_ledger(
        sid, None, c0, "laoliu", 6, board=None,
        created_at=iso(FIXED_NOW_MS + 1500), event_key="card:null:c0:l6",
    )

    standings_p2 = _get(app_client, "/api/standings?period=2")
    standings_all_p2 = _get(app_client, "/api/standings")
    honors_p2 = _get(app_client, "/api/honors?period=2")

    card_c0_p2 = _card(app_client, c0, "period=2")
    assert card_c0_p2["scope"] == 2
    assert card_c0_p2["period"]["id"] == p2_id
    assert card_c0_p2["period"]["period_no"] == 2
    assert card_c0_p2["available_periods"] == [1, 2]
    assert card_c0_p2["latest_settled_period"]["period_no"] == 2
    assert card_c0_p2["has_data"] is True
    row_p2 = next(
        r for r in standings_p2["rows"] if int(r["player_id"]) == c0
    )
    assert card_c0_p2["rank"] == int(row_p2["rank"])  # rank 2 behind c1 (15)
    assert card_c0_p2["total"] == int(row_p2["total"]) == 6
    assert card_c0_p2["positive_sum"] == 6
    assert card_c0_p2["negative_title_count"] == 0
    assert card_c0_p2["matches_played"] == 0
    assert card_c0_p2["periods_played"] == 0
    assert card_c0_p2["win_rate"] is None
    assert card_c0_p2["honors"] == _expected_card_honors(
        honors_p2, c0, include_hall=False
    )
    assert {i["code"] for i in card_c0_p2["honors"]} == {
        "leader_goose",
        "captain_king",
    }

    # Period 1 card stats are unchanged by period 2 data (season-level
    # available/latest period lists naturally advance).
    card_c0_p1_after = _card(app_client, c0, "period=1")
    for key in (
        "season",
        "player",
        "scope",
        "period_filter",
        "period",
        "status",
        "has_data",
        "rank",
        "total",
        "positive_sum",
        "negative_title_count",
        "negative_sum",
        "periods_played",
        "matches_played",
        "wins",
        "losses",
        "win_rate",
        "honors",
        "grudges",
        "note",
        "empty_label",
    ):
        assert card_c0_p1_after[key] == card_c0_p1[key], key
    assert card_c0_p1_after["available_periods"] == [1, 2]
    assert card_c0_p1_after["latest_settled_period"]["period_no"] == 2
    assert _card(app_client, p2, "period=1")["total"] == -5

    # Period 2 card for c1: period-scoped stats and period honors.
    card_c1_p2 = _card(app_client, c1, "period=2")
    row_c1_p2 = next(
        r for r in standings_p2["rows"] if int(r["player_id"]) == c1
    )
    assert card_c1_p2["rank"] == int(row_c1_p2["rank"]) == 1
    assert card_c1_p2["total"] == int(row_c1_p2["total"]) == 15
    assert card_c1_p2["honors"] == _expected_card_honors(
        honors_p2, c1, include_hall=False
    )
    assert {i["code"] for i in card_c1_p2["honors"]} == {
        "period_mvp",
        "defending_champion",
        "avenger",
    }
    # Cumulative scope for c1: 4 + 15 = 19, rank 2 behind c0 21; hall included.
    card_c1_all = _card(app_client, c1)
    row_c1_all = next(
        r for r in standings_all_p2["rows"] if int(r["player_id"]) == c1
    )
    assert card_c1_all["rank"] == int(row_c1_all["rank"]) == 2
    assert card_c1_all["total"] == int(row_c1_all["total"]) == 19
    assert card_c1_all["honors"] == _expected_card_honors(
        honors_p2, c1, include_hall=True
    )
    card_c0_all_p2 = _card(app_client, c0)
    row_c0_all = next(
        r for r in standings_all_p2["rows"] if int(r["player_id"]) == c0
    )
    assert card_c0_all_p2["rank"] == int(row_c0_all["rank"]) == 1
    assert card_c0_all_p2["total"] == int(row_c0_all["total"]) == 21
    assert card_c0_all_p2["positive_sum"] == 21
    assert card_c0_all_p2["honors"] == _expected_card_honors(
        honors_p2, c0, include_hall=True
    )

    # ---- Later promotion + no-show + NULL rows after latest settled ----
    snapshot_c0_all = _card(app_client, c0)
    snapshot_c0_p2 = _card(app_client, c0, "period=2")
    snapshot_p5_all = _card(app_client, p5)
    snapshot_c1_all = _card(app_client, c1)
    with db.write_connect() as conn:
        conn.execute(
            text(
                "UPDATE season_captains SET status = 'withdrawn', withdrawn_at = :at "
                " WHERE season_id = :sid AND player_id = :pid"
            ),
            {"sid": sid, "pid": c3, "at": iso(FIXED_NOW_MS + 8000)},
        )
        conn.execute(
            text(
                "INSERT INTO season_captains "
                "  (season_id, player_id, seed_no, elected_via, status, elected_at) "
                "VALUES (:sid, :pid, 4, 'substitute', 'active', :at)"
            ),
            {"sid": sid, "pid": p5, "at": iso(FIXED_NOW_MS + 8000)},
        )
    insert_ledger(
        sid, None, c3, "linzhentaotao", -7, board="pokemon",
        created_at=iso(FIXED_NOW_MS + 8000), event_key="card:later:c3:lzt",
    )
    insert_ledger(
        sid, None, c0, "laoliu", 30, board=None,
        created_at=iso(FIXED_NOW_MS + 9000), event_key="card:later:c0:l6",
    )

    assert _card(app_client, c0) == snapshot_c0_all
    assert _card(app_client, c0, "period=2") == snapshot_c0_p2
    assert _card(app_client, p5) == snapshot_p5_all
    assert _card(app_client, c1) == snapshot_c1_all

    # ---- Later settled period 3: period 2 snapshot stats stay stable ----
    p3_id = _insert_period(
        sid,
        3,
        status="settled",
        created_at=iso(FIXED_NOW_MS + 10000),
        drafted_at=iso(FIXED_NOW_MS + 11000),
        settled_at=iso(FIXED_NOW_MS + 12000),
    )
    insert_ledger(sid, p3_id, c0, "pozhen", 3, board="captain", event_key="card:p3:c0:pz")
    insert_ledger(sid, p3_id, c1, "pozhen", 3, board="captain", event_key="card:p3:c1:pz")

    card_c0_p2_after = _card(app_client, c0, "period=2")
    for key in (
        "season",
        "player",
        "scope",
        "period_filter",
        "period",
        "status",
        "has_data",
        "rank",
        "total",
        "positive_sum",
        "negative_title_count",
        "negative_sum",
        "periods_played",
        "matches_played",
        "wins",
        "losses",
        "win_rate",
        "honors",
        "grudges",
        "note",
        "empty_label",
    ):
        assert card_c0_p2_after[key] == snapshot_c0_p2[key], key
    assert card_c0_p2_after["available_periods"] == [1, 2, 3]
    assert card_c0_p2_after["latest_settled_period"]["period_no"] == 3

    # Latest-settled cumulative card now includes period 3 and the later NULL
    # rows up to P3.settled_at: c0 = 15 + 6 + 30 + 3 = 54.
    standings_all_p3 = _get(app_client, "/api/standings")
    honors_p3 = _get(app_client, "/api/honors?period=3")
    card_c0_all_p3 = _card(app_client, c0)
    row_c0_p3 = next(
        r for r in standings_all_p3["rows"] if int(r["player_id"]) == c0
    )
    assert card_c0_all_p3["rank"] == int(row_c0_p3["rank"]) == 1
    assert card_c0_all_p3["total"] == int(row_c0_p3["total"]) == 54
    assert card_c0_all_p3["available_periods"] == [1, 2, 3]
    assert card_c0_all_p3["latest_settled_period"]["period_no"] == 3
    assert card_c0_all_p3["honors"] == _expected_card_honors(
        honors_p3, c0, include_hall=True
    )
    _assert_no_private(card_c0_all_p3)
    _assert_no_private(card_c0_p2_after)
    assert card_c1_all["player"]["nickname"] == _nickname(c1)
