#!/usr/bin/env python3
"""两榜合一 + 宝可梦事件称号模拟（docs/title-sim.md §10）。

在 titlesim 的 FINAL3 无工资帽基线上，叠加两个仅宝可梦的按局事件称号：
  - 分有什么用？  +v1：胜方队伍总 SP ≤ 负方队伍总 SP − threshold（默认 10）
  - 旗鼓相当的对手 +v2：双方队伍总 SP 差 ≤ close_gap（默认 5）且胜方赢下该局
队伍总 SP = 话事人 + 4 位宝可梦的 SP 之和（titlesim meta["team_sp_hist"]）。

用法:
  cd sim
  python3 eventsim.py
  python3 eventsim.py --threshold 15 --v1 9
  python3 eventsim.py --seasons 4000 --out titlesim_results/results_events_merged.json
"""
import argparse
import json
import random
import statistics
from collections import defaultdict

import titlesim as ts


def run(seasons=4000, seed=20261218, threshold=10, v1=7, close_gap=5, v2=1):
    ts.NO_CAP = True
    cfg = ts.merge_cfg(**ts.FINAL3_OVER)
    rng = random.Random(seed)
    orig = ts.settle_period

    cap_scores, pok_scores, cap_ranks = [], [], []
    t1 = t3 = t5 = t10 = 0
    ev1 = ev2 = any_ev = 0

    for _ in range(seasons):
        store = []

        def wrapped(counts, cfg, teams, team_of, bond_set, grudge_set, picks,
                    games, champion, participants, _st=store):
            orig(counts, cfg, teams, team_of, bond_set, grudge_set, picks,
                 games, champion, participants)
            _st.append((dict(teams), games))

        ts.settle_period = wrapped
        scores, role, counts, pinfo, meta = ts.simulate_season(
            rng, cfg, ts.REL_DEFAULT, "rational")
        ts.settle_period = orig

        tsp = meta["team_sp_hist"]
        add = defaultdict(int)
        has_ev = False
        for i, (teams, games) in enumerate(store):
            for (a, b, w) in games:
                ta, tb = tsp[i][a], tsp[i][b]
                loser = b if w == a else a
                tw, tl = tsp[i][w], tsp[i][loser]
                if tw <= tl - threshold:
                    for p in teams[w]:
                        if p >= 4:
                            add[p] += v1
                            ev1 += 1
                            has_ev = True
                if abs(ta - tb) <= close_gap and v2:
                    for p in teams[w]:
                        if p >= 4:
                            add[p] += v2
                            ev2 += 1
                            has_ev = True
        if has_ev:
            any_ev += 1

        sc = [scores[p] + add[p] for p in range(20)]
        cap_scores += sc[:4]
        pok_scores += sc[4:]
        order = sorted(range(20), key=lambda p: (-sc[p], p))
        t1 += order[0] < 4
        t3 += sum(p < 4 for p in order[:3])
        t5 += sum(p < 4 for p in order[:5])
        t10 += sum(p < 4 for p in order[:10])
        cap_ranks += [order.index(p) + 1 for p in range(4)]

    n = seasons
    return {
        "seasons": n,
        "seed": seed,
        "threshold_sp": threshold,
        "v_fenyou": v1,
        "close_gap_sp": close_gap,
        "v_qigu": v2,
        "captain_mean": round(statistics.mean(cap_scores), 2),
        "captain_sd": round(statistics.stdev(cap_scores), 2),
        "pokemon_mean": round(statistics.mean(pok_scores), 2),
        "pokemon_sd": round(statistics.stdev(pok_scores), 2),
        "mean_diff": round(statistics.mean(cap_scores) - statistics.mean(pok_scores), 2),
        "top1_captain_pct": round(t1 / n * 100, 1),
        "top3_captain_pct": round(t3 / (3 * n) * 100, 1),
        "top5_captain_pct": round(t5 / (5 * n) * 100, 1),
        "top10_captain_pct": round(t10 / (10 * n) * 100, 1),
        "captain_median_rank": statistics.median(cap_ranks),
        "freq_fenyou_per_pokemon_season": round(ev1 / (n * 16), 3),
        "freq_qigu_per_pokemon_season": round(ev2 / (n * 16), 3),
        "season_with_any_new_pct": round(any_ev / n * 100, 1),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--seasons", type=int, default=4000)
    ap.add_argument("--seed", type=int, default=20261218)
    ap.add_argument("--threshold", type=int, default=10,
                    help="分有什么用？：胜方总 SP 至少比对手低多少（默认 10）")
    ap.add_argument("--v1", type=int, default=7)
    ap.add_argument("--close-gap", type=int, default=5,
                    help="旗鼓相当的对手：双方总 SP 差上限（默认 5）")
    ap.add_argument("--v2", type=int, default=1)
    ap.add_argument("--out", default=None)
    a = ap.parse_args()
    res = run(a.seasons, a.seed, a.threshold, a.v1, a.close_gap, a.v2)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if a.out:
        with open(a.out, "w") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
        print("saved", a.out)


if __name__ == "__main__":
    main()
