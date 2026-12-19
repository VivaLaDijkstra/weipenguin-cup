#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""微企鹅杯 · 称号系统 reward-hacking / 公平性 专项测试

用法: python3 hacks.py [--seasons 2000] [--out hacks.json]
"""
import argparse
import json
import random
from collections import defaultdict

import titlesim as ts


def season_scores(rng, cfg, n_seasons, pool_size=20, policy="rational",
                  rel_params=None, forced_grudge=None, forced_bonds=None):
    rel_params = rel_params or ts.REL_DEFAULT
    out = []
    meetings = 0
    for _ in range(n_seasons):
        scores, role, counts, pinfo, meta = ts.simulate_season(
            rng, cfg, rel_params, policy, pool_size=pool_size,
            forced_grudge=forced_grudge, forced_bonds=forced_bonds, collect_pairs=True)
        out.append((scores, role, counts, pinfo, meta))
    return out


def mean(xs):
    return sum(xs) / len(xs) if xs else float("nan")


# ---------------------------------------------------------------- H1 互填宿敌
def hack_grudge_collusion(cfg, n_seasons, seed, pair_ids, forced, rel_params=None):
    """强制两名玩家互为宿敌，测其赛季均分 vs 其余同角色玩家。"""
    rng = random.Random(seed)
    a, b = pair_ids
    forced_scores, ctrl_scores = [], []
    meet_total = 0
    for _ in range(n_seasons):
        scores, role, counts, pinfo, meta = ts.simulate_season(
            rng, cfg, rel_params or ts.REL_DEFAULT, "rational",
            forced_grudge=[(a, b)] if forced else None, collect_pairs=True)
        forced_scores.append(scores[a])
        forced_scores.append(scores[b])
        for p in scores:
            if p not in (a, b) and role[p] == role[a]:
                ctrl_scores.append(scores[p])
        for (u, v, meet, uwin) in pinfo["grudge"]:
            if {u, v} == {a, b}:
                meet_total += meet
    return {
        "pair": pair_ids, "forced": forced,
        "colluders_mean": round(mean(forced_scores), 2),
        "controls_mean": round(mean(ctrl_scores), 2),
        "gain": round(mean(forced_scores) - mean(ctrl_scores), 2),
        "meetings_per_season": round(meet_total / n_seasons, 2),
    }


# ---------------------------------------------------------------- H2 混填 2x2
def fill_matrix(cfg, pair_ev):
    """由模拟测得的每对 EV 构造 2x2 填充收益矩阵（每填 1 个名额、每赛季、每人）。"""
    e_grudge = pair_ev["grudge"]["points_per_pair_period"] * 4.0  # 每期一次，4 期
    # 羁绊：同队概率 × 同队时每期收益
    # 同队概率 = 同队 pair-period 数 / 羁绊对数（来自 run_scheme 的 structure）
    return e_grudge


# ---------------------------------------------------------------- H3 话事人抱团
def hack_captain_friends(cfg, n_seasons, seed):
    """强制 0 号话事人与 2 位宝可梦互为羁绊，看其收益与对队友的外溢。"""
    rng = random.Random(seed)
    cap0, cap_ctrl, mate, mate_ctrl = [], [], [], []
    for _ in range(n_seasons):
        scores, role, counts, pinfo, meta = ts.simulate_season(
            rng, cfg, ts.REL_DEFAULT, "rational", forced_bonds=[(0, 4), (0, 5)], collect_pairs=True)
        cap0.append(scores[0])
        mate.extend([scores[4], scores[5]])
        for c in (1, 2, 3):
            cap_ctrl.append(scores[c])
        for p in range(6, 20):
            mate_ctrl.append(scores[p])
    return {
        "captain0_mean": round(mean(cap0), 2),
        "other_captains_mean": round(mean(cap_ctrl), 2),
        "captain_gain": round(mean(cap0) - mean(cap_ctrl), 2),
        "friends_mean": round(mean(mate), 2),
        "other_pokemon_mean": round(mean(mate_ctrl), 2),
        "friends_gain": round(mean(mate) - mean(mate_ctrl), 2),
    }


# ---------------------------------------------------------------- H4 抱团羁绊
def hack_bond_clique(cfg, n_seasons, seed, rel_params=None):
    """5 名宝可梦互填羁绊成环（每人 2 个羁绊），测其赛季均分 vs 其余宝可梦。"""
    rng = random.Random(seed)
    clique = [4, 5, 6, 7, 8]
    edges = [(4, 5), (5, 6), (6, 7), (7, 8), (8, 4)]
    cs, ctrl = [], []
    for _ in range(n_seasons):
        scores, role, counts, pinfo, meta = ts.simulate_season(
            rng, cfg, rel_params or ts.REL_DEFAULT, "rational", forced_bonds=edges, collect_pairs=True)
        for p in clique:
            cs.append(scores[p])
        for p in range(9, 20):
            ctrl.append(scores[p])
    return {"clique_mean": round(mean(cs), 2), "controls_mean": round(mean(ctrl), 2),
            "gain": round(mean(cs) - mean(ctrl), 2)}


# ---------------------------------------------------------------- H5 占位拿分
def attendance_only(cfg, n_seasons, seed):
    """占位不赢的分数 vs 全体宝可梦分数分布的分位。"""
    rng = random.Random(seed)
    scores_all = []
    for _ in range(n_seasons):
        scores, role, counts, pinfo, meta = ts.simulate_season(rng, cfg, ts.REL_DEFAULT, "rational")
        for p in range(4, 20):
            scores_all.append(scores[p])
    scores_all.sort()
    n = len(scores_all)

    def pct(v):
        return round(sum(1 for x in scores_all if x < v) / n, 4)

    att = 4 * cfg["到阵"]
    one_champ = cfg["到阵"] + 2 * cfg["破阵"] + cfg["夺冠"]
    one_final = cfg["到阵"] + cfg["破阵"]
    return {
        "attendance_only_4_periods": att, "percentile_of_attendance_only": pct(att),
        "one_period_champion": one_champ, "percentile_one_period_champion": pct(one_champ),
        "one_period_runner_up": one_final, "percentile_one_period_runner_up": pct(one_final),
        "mean": round(mean(scores_all), 2),
    }


def fill_matrix_from(cfg, r):
    """2x2 填充收益矩阵（每互填 1 个名额、每赛季、每人，单位分）。
    单元格 = (我方填法, 对方填法) -> 我方期望得分。
    由模拟测得：E_grudge = 每次见面玩家期望分 × 每对每季见面次数；
    E_bond = 每对每季期望分（同队概率已含在内，用 H4 抱团测得的每羁绊值）。"""
    pe = r["pair_ev"]
    e_grudge = pe["grudge"]["points_per_pair_per_meeting"] * pe["grudge"]["meetings_per_pair_per_season"]
    # 羁绊：同队 pair-period 数 / 羁绊对数（每季）× 每 pair-period 分 × 4 期
    bonds = r["structure"]["bonds_per_season"]
    same = pe["bond"]["same_team_pair_periods_per_period"]
    e_bond = (same / bonds) * pe["bond"]["points_per_pair_period"] * 4.0 if bonds else 0.0
    lao = cfg["老六"]
    cuo = cfg["错付"]
    return {
        "E_grudge_per_season": round(e_grudge, 2),
        "E_bond_per_season": round(e_bond, 2),
        "matrix": {
            "宿敌_vs_宿敌": round(e_grudge, 2),
            "宿敌_vs_战友": round(lao + e_grudge, 2),
            "战友_vs_宿敌": round(cuo + e_grudge, 2),
            "战友_vs_战友": round(e_bond, 2),
        },
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seasons", type=int, default=2000)
    ap.add_argument("--out", default="")
    ap.add_argument("--no-cap", action="store_true", help="无工资帽（不设预算上限）")
    a = ap.parse_args()

    ts.NO_CAP = bool(a.no_cap)

    cfgA = ts.BASE_CFG
    cfgB = ts.merge_cfg(伏诛=-7)
    cfgD = ts.merge_cfg(伏诛=-7, 错付=-5, 击掌=5, 拥泣=-5, 拖家带口=2, 包办婚姻=2)
    cfgF = ts.merge_cfg(**ts.FINAL3_OVER)
    cfgs = {"A_baseline": cfgA, "B_sym7": cfgB, "D_cap2": cfgD, "FINAL": cfgF}

    out = {}
    print("== H1 互填宿敌（宝可梦 4↔5；话事人 0↔1）==")
    out["h1"] = {}
    for nm, cfg in cfgs.items():
        r_poke = hack_grudge_collusion(cfg, a.seasons, 101, (4, 5), True)
        r_poke_ctrl = hack_grudge_collusion(cfg, a.seasons, 101, (4, 5), False)
        r_cap = hack_grudge_collusion(cfg, a.seasons, 102, (0, 1), True)
        r_cap_ctrl = hack_grudge_collusion(cfg, a.seasons, 102, (0, 1), False)
        out["h1"][nm] = {"pokemon": r_poke, "pokemon_no_force": r_poke_ctrl,
                         "captain": r_cap, "captain_no_force": r_cap_ctrl}
        print(f" [{nm}] 宝可梦 互填={r_poke['colluders_mean']} 未强填={r_poke_ctrl['colluders_mean']} 增益={r_poke['gain']:+.2f} (见面 {r_poke['meetings_per_season']}/季)")
        print(f" [{nm}] 话事人 互填={r_cap['colluders_mean']} 未强填={r_cap_ctrl['colluders_mean']} 增益={r_cap['gain']:+.2f} (见面 {r_cap['meetings_per_season']}/季)")

    print("\n== H2 混填 2x2 矩阵（每互填 1 名额 / 每季 / 每人）==")
    main_res = {r["scheme"]: r for r in json.load(open("results_main.json"))}
    out["h2"] = {}
    for nm, key in (("A_baseline", "A_baseline"), ("FINAL", "FINAL")):
        m = fill_matrix_from(cfgs[nm], main_res[key])
        out["h2"][nm] = m
        print(f" [{nm}] E_grudge={m['E_grudge_per_season']} E_bond={m['E_bond_per_season']} matrix={m['matrix']}")

    print("\n== H3 话事人抱团（0 号与 2 位宝可梦互为羁绊）==")
    out["h3"] = {}
    for nm in ("A_baseline", "D_cap2", "FINAL"):
        r = hack_captain_friends(cfgs[nm], a.seasons, 201)
        out["h3"][nm] = r
        print(f" [{nm}] {r}")

    print("\n== H4 抱团羁绊（5 名宝可梦成环）==")
    out["h4"] = {}
    for nm, cfg in cfgs.items():
        r = hack_bond_clique(cfg, a.seasons, 301)
        out["h4"][nm] = r
        print(f" [{nm}] {r}")

    print("\n== H5 占位拿分 ==")
    out["h5"] = {nm: attendance_only(cfg, 800, 401) for nm, cfg in cfgs.items()}
    for nm, r in out["h5"].items():
        print(f" [{nm}] {r}")

    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        print("wrote", a.out)


if __name__ == "__main__":
    main()
