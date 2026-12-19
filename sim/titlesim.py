#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""微企鹅杯 · 称号系统数值模拟

复现方式（本机 python3 标准库，无第三方依赖）:
  python3 titlesim.py --seasons 4000 --out results_baseline.json
  python3 titlesim.py --all --out results_all.json
  python3 titlesim.py --print --all

模型要点:
  * 池子 20 人（4 话事人 + 16 宝可梦）或 30 人（4 话事人 + 26 宝可梦，每晚抽 16 上车）
  * 天梯分 ~ N(4500, 900) 截断 [1500, 9000]；SP = round(MMR/100)（四舍五入）
  * 每队预算 = 当晚 20 人 MMR 之和 // 400；前 3 位宝可梦卡预算，第 4 位豁免；兜底取消约束
  * 选人：话事人 SP 从低到高，蛇形 4 轮；选人页「60 秒扣帽」不建模（不影响期望）
  * 关系（战友/宿敌/混填）：按每对概率生成，受每人「战友槽 2 / 宿敌槽 2」约束
  * 配对：三种半决赛配对里取「BT 期望手刃次数」最大者（并列随机）
  * 对局：BT 胜率 P(i 胜 j) = s_i / (s_i + s_j)，s = 队伍总 SP
  * 4 期/赛季；每期 3 局 BO1（半决赛 ×2 → 决赛）
  * 结算按 docs/requirements.md FR-8（17 称号，按局 / 按期 / 一次性）
"""
import argparse
import json
import math
import random
from collections import defaultdict

TITLES = [
    "到阵", "破阵", "夺冠", "击掌", "拥泣", "手刃", "伏诛",
    "懦夫", "都给我个面子", "拖家带口", "包办婚姻",
    "一马当先", "马失前蹄", "黑马", "下次一定",
    "老六", "错付",
]
BASE_CFG = {
    "到阵": 1, "破阵": 3, "夺冠": 5,
    "击掌": 6, "拥泣": -6,
    "手刃": 7, "伏诛": -5,
    "懦夫": -3, "都给我个面子": -3, "拖家带口": 3, "包办婚姻": 3,
    "一马当先": 3, "马失前蹄": -3, "黑马": 3, "下次一定": -3,
    "老六": 5, "错付": -3,
}
CAPTAIN_TITLES = ["懦夫", "都给我个面子", "拖家带口", "包办婚姻"]
POKEMON_TITLES = ["一马当先", "马失前蹄", "黑马", "下次一定"]
ONE_TIME_TITLES = ["老六", "错付"]
BASE_TITLES = ["到阵", "破阵", "夺冠"]
BOND_TITLES = ["击掌", "拥泣"]
GRUDGE_TITLES = ["手刃", "伏诛"]

# 关系生成默认参数：任意一对成为「羁绊 / 互填宿敌 / 混填」的概率
REL_DEFAULT = dict(p_bond=0.060, p_grudge=0.035, p_mixed=0.018)
REL_LOW = dict(p_bond=0.030, p_grudge=0.020, p_mixed=0.010)
REL_HIGH = dict(p_bond=0.100, p_grudge=0.060, p_mixed=0.030)

# 选人时 SP 的边际积分价值（每 1 SP ≈ 0.03 分/期，见报告推导）；用于「理性话事人」策略
SOCIAL_W = 0.03

# 2026-12-19：工资帽已删除。--no-cap 时选人无预算约束（B=∞）。
NO_CAP = False


def merge_cfg(**over):
    c = dict(BASE_CFG)
    c.update(over)
    return c


def pair(a, b):
    return (a, b) if a < b else (b, a)


# ------------------------------------------------------------------ 人口与关系
def gen_population(rng, n_pokemon, n_captains=4):
    n = n_captains + n_pokemon
    mmr = [min(9000.0, max(1500.0, rng.gauss(4500, 900))) for _ in range(n)]
    sp = [int(math.floor(m / 100.0 + 0.5)) for m in mmr]  # 四舍五入，非 banker's rounding
    captains = list(range(n_captains))
    pokemon = list(range(n_captains, n))
    return mmr, sp, captains, pokemon


def gen_relations(rng, n, p_bond, p_grudge, p_mixed):
    """按每人「战友槽 2、宿敌槽 2」约束生成关系。返回 (bond_set, grudge_set, mixed_list)。"""
    bond_set, grudge_set, mixed = set(), set(), []
    bond_slots = [0] * n
    grudge_slots = [0] * n
    pairs = [(i, j) for i in range(n) for j in range(i + 1, n)]
    rng.shuffle(pairs)
    pb = p_bond
    pg = pb + p_grudge
    pm = pg + p_mixed
    for (i, j) in pairs:
        u = rng.random()
        if u < pb:
            if bond_slots[i] < 2 and bond_slots[j] < 2:
                bond_set.add((i, j))
                bond_slots[i] += 1
                bond_slots[j] += 1
        elif u < pg:
            if grudge_slots[i] < 2 and grudge_slots[j] < 2:
                grudge_set.add((i, j))
                grudge_slots[i] += 1
                grudge_slots[j] += 1
        elif u < pm:
            lucky, sucker = (i, j) if rng.random() < 0.5 else (j, i)
            if grudge_slots[lucky] < 2 and bond_slots[sucker] < 2:
                mixed.append((lucky, sucker))
                grudge_slots[lucky] += 1
                bond_slots[sucker] += 1
                grudge_set.add((i, j))
    return bond_set, grudge_set, mixed


def force_bond(bond_set, grudge_set, a, b):
    """强制 a、b 互为羁绊（若已有关系则先移除）。"""
    grudge_set.discard(pair(a, b))
    bond_set.add(pair(a, b))


def force_grudge(bond_set, grudge_set, a, b):
    bond_set.discard(pair(a, b))
    grudge_set.add(pair(a, b))


# ------------------------------------------------------------------ 选人
def _util(cap, x, mates, sp, bond_set, grudge_set, cfg, social_w):
    """话事人 cap 选 x 的效用：SP + 自己的羁绊/宿敌 + 与队内已选宝可梦成对（包办婚姻 / 都给我个面子）。
    mates = 该话事人本期已选中的宝可梦列表（不含话事人本人）。不再要求「接连」。"""
    v = social_w * sp[x]
    p = pair(cap, x)
    if p in bond_set:
        v += cfg["拖家带口"]
    if p in grudge_set:
        v += cfg["懦夫"]  # 负值
    for m in mates:
        p2 = pair(m, x)
        if p2 in bond_set:
            v += cfg["包办婚姻"]
        if p2 in grudge_set:
            v += cfg["都给我个面子"]  # 负值
    return v


def run_draft(rng, mmr, sp, captains, pokemon, bond_set, grudge_set, cfg, policy, social_w=SOCIAL_W, eps=None):
    """蛇形 4 轮（工资帽已删；NO_CAP 时无预算约束）。返回 (teams, team_of, picks)。"""
    caps = sorted(captains, key=lambda c: (sp[c], rng.random()))
    order_idx = [0, 1, 2, 3, 3, 2, 1, 0, 0, 1, 2, 3, 3, 2, 1, 0]
    B = float("inf") if NO_CAP else int(sum(mmr) // 400)
    team_sp = {c: sp[c] for c in caps}
    avail = list(pokemon)
    rng.shuffle(avail)
    teams = {c: [c] for c in caps}
    picks = []
    unconstrained = {c: False for c in caps}
    planned = {}  # (k) -> (cap, pid) 由 lookahead 预定的下一手

    for k, ci in enumerate(order_idx):
        cap = caps[ci]
        exempt = (k // 4 == 3)

        def affordable(x, cap=cap, exempt=exempt, team_sp=team_sp):
            return exempt or unconstrained[cap] or team_sp[cap] + sp[x] <= B

        aff = [x for x in avail if affordable(x)]
        if not aff:
            unconstrained[cap] = True
            aff = list(avail)

        mates = teams[cap][1:]  # 本期该话事人已选中的宝可梦

        if k in planned and planned[k][1] in aff:
            x = planned[k][1]
        elif policy == "greedy":
            # 只看 SP；同分随机（avail 已洗牌）
            x = max(aff, key=lambda t: sp[t])
        elif policy in ("gauss", "gauss_p"):
            # 各向同性高斯先验（随机效用）：已建模项（SP + 称号项）+ 每个 (话事人, 候选) 的 i.i.d. 高斯扰动
            # gauss：扰动整季固定（关系好坏、群内活跃度、话事人性格等稳定偏好）
            # gauss_p：扰动每期重抽（今晚谁在冒泡、话事人今晚心情等临时偏好）
            x = max(aff, key=lambda t: _util(cap, t, mates, sp, bond_set, grudge_set, cfg, social_w)
                    + (eps.get((cap, t), 0.0) if eps else 0.0))
        else:
            # 理性话事人：最大化自身称号积分期望 + 微小 SP 项；若选此人还能配成一对羁绊（同队）
            best_u = {}
            for cand in aff:
                u = _util(cap, cand, mates, sp, bond_set, grudge_set, cfg, social_w)
                # 潜在配对：cand 与某个仍可选的羁绊搭档，若后面买得起 → 把「包办婚姻」计入期望
                if not any(pair(cand, m) in bond_set for m in mates):
                    for y in aff:
                        if y == cand:
                            continue
                        if pair(cand, y) in bond_set and (
                                exempt or unconstrained[cap] or team_sp[cap] + sp[cand] + sp[y] <= B):
                            u += cfg["包办婚姻"]
                            break
                best_u[cand] = u
            x = max(aff, key=lambda t: best_u[t])

        avail.remove(x)
        picks.append((cap, x))
        teams[cap].append(x)
        team_sp[cap] += sp[x]

    team_of = {}
    for c, members in teams.items():
        for p in members:
            team_of[p] = c
    return teams, team_of, picks, B, caps


# ------------------------------------------------------------------ 配对与对局
def win_prob(sa, sb):
    return sa / (sa + sb)


def choose_pairing(rng, caps, team_sp, grudge_set, team_of):
    """三种半决赛配对里取 BT 期望手刃次数最大者；并列随机。caps 为 4 位话事人（队标识）。"""
    pairings = [
        ((caps[0], caps[1]), (caps[2], caps[3])),
        ((caps[0], caps[2]), (caps[1], caps[3])),
        ((caps[0], caps[3]), (caps[1], caps[2])),
    ]
    vals = []
    for pr in pairings:
        val = 0.0
        opp = {}
        for (a, b) in pr:
            opp[a] = b
            opp[b] = a
        for (u, v) in grudge_set:
            tu, tv = team_of.get(u), team_of.get(v)
            if tu is None or tv is None or tu == tv:
                continue
            if opp.get(tu) == tv:
                val += 1.0
            else:
                val += win_prob(team_sp[tu], team_sp[opp[tu]]) * win_prob(team_sp[tv], team_sp[opp[tv]])
        vals.append(val)
    mx = max(vals)
    best = [i for i, v in enumerate(vals) if abs(v - mx) < 1e-12]
    pr = pairings[rng.choice(best)]
    return pr


def play_games(rng, pr, team_sp):
    games = []
    winners = []
    for (a, b) in pr:
        w = a if rng.random() < win_prob(team_sp[a], team_sp[b]) else b
        games.append((a, b, w))
        winners.append(w)
    a, b = winners
    w = a if rng.random() < win_prob(team_sp[a], team_sp[b]) else b
    games.append((a, b, w))
    return games, w


# ------------------------------------------------------------------ 结算
def settle_period(counts, cfg, teams, team_of, bond_set, grudge_set, picks, games, champion, participants):
    """把一期的事件累加进 counts[pid][title]。"""
    for p in participants:
        counts[p]["到阵"] += 1
    for (a, b, w) in games:
        for p in teams[w]:
            counts[p]["破阵"] += 1
    for p in teams[champion]:
        counts[p]["夺冠"] += 1

    # 击掌 / 拥泣
    for (u, v) in bond_set:
        tu = team_of.get(u)
        tv = team_of.get(v)
        if tu is None or tv is None or tu != tv:
            continue
        for (a, b, w) in games:
            if tu not in (a, b):
                continue
            if w == tu:
                counts[u]["击掌"] += 1
                counts[v]["击掌"] += 1
            else:
                counts[u]["拥泣"] += 1
                counts[v]["拥泣"] += 1

    # 手刃 / 伏诛
    for (u, v) in grudge_set:
        tu = team_of.get(u)
        tv = team_of.get(v)
        if tu is None or tv is None or tu == tv:
            continue
        for (a, b, w) in games:
            if {tu, tv} == {a, b}:
                if tu == w:
                    counts[u]["手刃"] += 1
                    counts[v]["伏诛"] += 1
                else:
                    counts[v]["手刃"] += 1
                    counts[u]["伏诛"] += 1

    # 头马 / 自动马（每局各算）
    head = picks[0][1]
    tail = picks[-1][1]
    for p, is_head in ((head, True), (tail, False)):
        tp = team_of.get(p)
        if tp is None:
            continue
        for (a, b, w) in games:
            if tp not in (a, b):
                continue
            win = (w == tp)
            if is_head:
                counts[p]["一马当先" if win else "马失前蹄"] += 1
            else:
                counts[p]["黑马" if win else "下次一定"] += 1

    # 选人称号（话事人）
    for k, (cap, x) in enumerate(picks):
        if pair(cap, x) in grudge_set:
            counts[cap]["懦夫"] += 1
        if pair(cap, x) in bond_set:
            counts[cap]["拖家带口"] += 1
    # 都给我个面子 / 包办婚姻：同一话事人本期选中的宝可梦两两成对（不要求接连）
    picked_by_cap = defaultdict(list)
    for (cap, x) in picks:
        picked_by_cap[cap].append(x)
    for cap, xs in picked_by_cap.items():
        for i in range(len(xs)):
            for j in range(i + 1, len(xs)):
                if pair(xs[i], xs[j]) in grudge_set:
                    counts[cap]["都给我个面子"] += 1
                if pair(xs[i], xs[j]) in bond_set:
                    counts[cap]["包办婚姻"] += 1


# ------------------------------------------------------------------ 单赛季
def simulate_season(rng, cfg, rel_params, policy, pool_size=20, social_w=SOCIAL_W,
                    gauss_sigma=0.0,
                    forced_grudge=None, forced_bonds=None, forced_mixed=None,
                    collect_pairs=False):
    """跑一个完整赛季（4 期）。返回 (scores, role, counts, pair_info, meta)。"""
    n_cap = 4
    n_poke = pool_size - n_cap
    mmr, sp, captains, pokemon_pool = gen_population(rng, n_poke, n_cap)
    bond_set, grudge_set, mixed = gen_relations(rng, pool_size, **rel_params)
    if forced_bonds:
        for (a, b) in forced_bonds:
            force_bond(bond_set, grudge_set, a, b)
    if forced_grudge:
        for (a, b) in forced_grudge:
            force_grudge(bond_set, grudge_set, a, b)
    if forced_mixed:
        for (lucky, sucker) in forced_mixed:
            bond_set.discard(pair(lucky, sucker))
            grudge_set.add(pair(lucky, sucker))
            mixed.append((lucky, sucker))

    counts = defaultdict(lambda: defaultdict(int))
    # 老六 / 错付：报名截止一次性
    for lucky, sucker in mixed:
        counts[lucky]["老六"] += 1
        counts[sucker]["错付"] += 1

    attended = defaultdict(int)
    pair_info = defaultdict(list) if collect_pairs else None
    team_spreads, head_sps, tail_sps, head_tail_same = [], [], [], []
    head_ids, tail_ids = [], []
    team_sp_hist = []
    cap_pts_hist = []
    eps = None
    if policy == "gauss":
        eps = {(c, q): rng.gauss(0.0, gauss_sigma) for c in captains for q in pokemon_pool}

    for period in range(4):
        if n_poke > 16:
            attend = rng.sample(pokemon_pool, 16)
        else:
            attend = list(pokemon_pool)
        if policy == "gauss_p":
            # 每期重抽：代表「今晚心情/谁在冒泡」这类临时随机偏好
            eps = {(c, q): rng.gauss(0.0, gauss_sigma) for c in captains for q in attend}
        participants = captains + attend
        for p in participants:
            attended[p] += 1
        teams, team_of, picks, B, caps = run_draft(
            rng, mmr, sp, captains, attend, bond_set, grudge_set, cfg, policy, social_w, eps=eps)
        team_sp = {c: sum(sp[p] for p in members) for c, members in teams.items()}
        team_sp_hist.append(dict(team_sp))
        team_spreads.append(max(team_sp.values()) - min(team_sp.values()))
        head_sps.append(sp[picks[0][1]])
        tail_sps.append(sp[picks[-1][1]])
        head_ids.append(picks[0][1])
        tail_ids.append(picks[-1][1])
        head_tail_same.append(1 if team_of[picks[0][1]] == team_of[picks[-1][1]] else 0)
        pr = choose_pairing(rng, caps, team_sp, grudge_set, team_of)
        games, champion = play_games(rng, pr, team_sp)
        settle_period(counts, cfg, teams, team_of, bond_set, grudge_set, picks, games, champion, participants)
        cap_pts_hist.append({c: sum(counts[c][t] * cfg[t] for t in TITLES) for c in captains})

        if collect_pairs:
            # 记录羁绊对 / 恩怨对在本期的结算（按 games 重算，不依赖 counts）
            for (u, v) in bond_set:
                tu, tv = team_of.get(u), team_of.get(v)
                if tu is None or tv is None or tu != tv:
                    continue
                g = 0
                w_cnt = 0
                for (a, b, w) in games:
                    if tu in (a, b):
                        g += 1
                        if w == tu:
                            w_cnt += 1
                pair_info["bond"].append((u, v, g, w_cnt))
            for (u, v) in grudge_set:
                tu, tv = team_of.get(u), team_of.get(v)
                if tu is None or tv is None or tu == tv:
                    continue
                meet = 0
                uwin = 0
                for (a, b, w) in games:
                    if {tu, tv} == {a, b}:
                        meet += 1
                        if tu == w:
                            uwin += 1
                pair_info["grudge"].append((u, v, meet, uwin))

    scores = {}
    role = {}
    for p in range(pool_size):
        s = 0
        for t in TITLES:
            s += counts[p][t] * cfg[t]
        scores[p] = s
        role[p] = "captain" if p < n_cap else "pokemon"
    meta = {"attended": dict(attended), "bond_set": bond_set, "grudge_set": grudge_set,
            "mixed": mixed, "sp": sp, "mmr": mmr, "captains": captains, "pokemon_pool": pokemon_pool,
            "team_spreads": team_spreads, "head_sps": head_sps, "tail_sps": tail_sps,
            "head_tail_same": head_tail_same, "head_ids": head_ids, "tail_ids": tail_ids,
            "team_sp_hist": team_sp_hist, "cap_pts_hist": cap_pts_hist}
    return scores, role, counts, pair_info, meta


# ------------------------------------------------------------------ 统计工具
def mean(xs):
    return sum(xs) / len(xs) if xs else float("nan")


def quantile(sorted_xs, q):
    if not sorted_xs:
        return float("nan")
    n = len(sorted_xs)
    pos = q * (n - 1)
    lo = int(math.floor(pos))
    hi = min(n - 1, lo + 1)
    frac = pos - lo
    return sorted_xs[lo] * (1 - frac) + sorted_xs[hi] * frac


def sd(xs):
    if len(xs) < 2:
        return 0.0
    m = mean(xs)
    return math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))


def gini_shifted(xs):
    if not xs:
        return 0.0
    mn = min(xs)
    ys = sorted(x - mn + 1e-9 for x in xs)
    n = len(ys)
    s = sum(ys)
    if s <= 0:
        return 0.0
    return (2 * sum((i + 1) * y for i, y in enumerate(ys)) - (n + 1) * s) / (n * s)


def rankdata(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(xs):
        j = i
        while j + 1 < len(xs) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        r = (i + j) / 2.0 + 1.0
        for kk in range(i, j + 1):
            ranks[order[kk]] = r
        i = j + 1
    return ranks


def spearman(a, b):
    ra, rb = rankdata(a), rankdata(b)
    n = len(a)
    ma, mb = sum(ra) / n, sum(rb) / n
    cov = sum((x - ma) * (y - mb) for x, y in zip(ra, rb))
    va = sum((x - ma) ** 2 for x in ra)
    vb = sum((y - mb) ** 2 for y in rb)
    if va <= 0 or vb <= 0:
        return 1.0
    return cov / math.sqrt(va * vb)


def dist_stats(xs):
    if not xs:
        return {}
    s = sorted(xs)
    m = mean(xs)
    return {
        "n": len(xs),
        "mean": round(m, 2),
        "median": round(quantile(s, 0.5), 2),
        "sd": round(sd(xs), 2),
        "min": round(s[0], 2),
        "p10": round(quantile(s, 0.10), 2),
        "p25": round(quantile(s, 0.25), 2),
        "p75": round(quantile(s, 0.75), 2),
        "p90": round(quantile(s, 0.90), 2),
        "p95": round(quantile(s, 0.95), 2),
        "p99": round(quantile(s, 0.99), 2),
        "max": round(s[-1], 2),
        "range": round(s[-1] - s[0], 2),
        "neg_frac": round(sum(1 for x in xs if x < 0) / len(xs), 4),
        "gini_shifted": round(gini_shifted(xs), 4),
    }


def title_group(t):
    if t in BASE_TITLES:
        return "base"
    if t in BOND_TITLES:
        return "bond"
    if t in GRUDGE_TITLES:
        return "grudge"
    if t in ONE_TIME_TITLES:
        return "mixed"
    if t in CAPTAIN_TITLES:
        return "captain"
    return "special"


# ------------------------------------------------------------------ 主模拟
def run_scheme(name, cfg, n_seasons=3000, seed=20261218, pool_size=20, policy="rational",
               rel_params=None, social_w=SOCIAL_W, gauss_sigma=0.0):
    rel_params = rel_params or REL_DEFAULT
    rng = random.Random(seed)
    n_poke = pool_size - 4
    n_periods = n_seasons * 4

    score_samples = {"captain": [], "pokemon": []}
    title_pts = {"captain": defaultdict(list), "pokemon": defaultdict(list)}
    title_cnt_total = defaultdict(int)
    title_cnt_role = {"captain": defaultdict(int), "pokemon": defaultdict(int)}
    title_players_season = {"captain": defaultdict(int), "pokemon": defaultdict(int)}
    title_seasons_with = defaultdict(int)  # 有该称号出现的赛季数
    n_player_seasons = {"captain": 0, "pokemon": 0}

    # leave-one-out / top1
    loo_sp = {"captain": defaultdict(list), "pokemon": defaultdict(list)}
    loo_top3 = {"pokemon": defaultdict(list)}
    loo_top1 = {"captain": defaultdict(list), "pokemon": defaultdict(list)}
    top1_group_share = {"captain": defaultdict(list), "pokemon": defaultdict(list)}
    top1_has = {"captain": defaultdict(int), "pokemon": defaultdict(int)}
    top1_total = {"captain": 0, "pokemon": 0}
    top1_margin = {"captain": [], "pokemon": []}

    # 关系对统计
    bond_pair_n = 0
    bond_games = []
    bond_pts = []
    grudge_pair_n = 0
    grudge_meet = []
    grudge_pts = []
    grudge_win = 0
    grudge_meet_tot = 0

    # 选人结构诊断 / 公平性
    team_spread_all = []
    head_sp_all, tail_sp_all, head_tail_same_all = [], [], []
    sp_quartile_scores = {"pokemon": defaultdict(list), "captain": defaultdict(list)}
    bond_deg_scores = {"pokemon": defaultdict(list)}
    bond_pairs_n, grudge_pairs_n, mixed_pairs_n = [], [], []
    pick_pos_scores = defaultdict(list)  # 宝可梦被选中的顺位 -> 分数

    # 奖励漏洞相关
    captain_with_friend = []  # (has_bond_pokemon, score)
    bond_player_scores = {"bond": [], "nobond": []}
    grudge_player_scores = {"grudge": [], "nogrudge": []}

    for season in range(n_seasons):
        scores, role, counts, pinfo, meta = simulate_season(
            rng, cfg, rel_params, policy, pool_size=pool_size, social_w=social_w,
            gauss_sigma=gauss_sigma, collect_pairs=True)
        attended = meta["attended"]
        caps = set(meta["captains"])
        bond_set, grudge_set = meta["bond_set"], meta["grudge_set"]
        team_spread_all.extend(meta["team_spreads"])
        head_sp_all.extend(meta["head_sps"])
        tail_sp_all.extend(meta["tail_sps"])
        head_tail_same_all.extend(meta["head_tail_same"])
        bond_pairs_n.append(len(bond_set))
        grudge_pairs_n.append(len(grudge_set))
        mixed_pairs_n.append(len(meta["mixed"]))
        # 宝可梦 SP 四分位
        pokes = [p for p in scores if role[p] == "pokemon" and attended.get(p, 0) > 0]
        if pokes:
            sps_sorted = sorted(meta["sp"][p] for p in pokes)
            q1 = sps_sorted[len(sps_sorted) // 4]
            q3 = sps_sorted[(3 * len(sps_sorted)) // 4]
            for p in pokes:
                sp_p = meta["sp"][p]
                q = 0 if sp_p <= q1 else (3 if sp_p >= q3 else (1 if sp_p < (q1 + q3) / 2 else 2))
                sp_quartile_scores["pokemon"][q].append(scores[p])
                bd = sum(1 for qq in scores if pair(p, qq) in bond_set)
                bond_deg_scores["pokemon"][bd].append(scores[p])
        for rank, c in enumerate(sorted(caps, key=lambda c: meta["sp"][c])):
            sp_quartile_scores["captain"][rank].append(scores[c])

        season_total = {"captain": 0, "pokemon": 0}
        season_n = {"captain": 0, "pokemon": 0}
        for p, sc in scores.items():
            r = role[p]
            if r == "pokemon" and attended.get(p, 0) == 0:
                continue  # 未上过场的宝可梦不入榜
            score_samples[r].append(sc)
            n_player_seasons[r] += 1
            season_total[r] += sc
            season_n[r] += 1
            for t in TITLES:
                pts = counts[p][t] * cfg[t]
                title_pts[r][t].append(pts)
                title_cnt_total[t] += counts[p][t]
                title_cnt_role[r][t] += counts[p][t]
            for t in TITLES:
                if counts[p][t] > 0:
                    title_players_season[r][t] += 1
        for t in TITLES:
            if any(counts[p][t] > 0 for p in scores):
                title_seasons_with[t] += 1

        # 排名相关
        for r in ("captain", "pokemon"):
            ps = [p for p in scores if role[p] == r and (r == "captain" or attended.get(p, 0) > 0)]
            if len(ps) < 2:
                continue
            tot = [scores[p] for p in ps]
            s_sorted = sorted(tot, reverse=True)
            top1_margin[r].append(s_sorted[0] - s_sorted[1])
            top1 = ps[max(range(len(ps)), key=lambda i: tot[i])]
            top1_total[r] += 1
            t1 = scores[top1]
            if t1 > 0:
                for g in ("base", "bond", "grudge", "mixed", "captain", "special"):
                    gpts = sum(counts[top1][t] * cfg[t] for t in TITLES if title_group(t) == g)
                    top1_group_share[r][g].append(gpts / t1)
            for t in TITLES:
                if counts[top1][t] > 0:
                    top1_has[r][t] += 1
            # leave-one-out
            for t in TITLES:
                alt = [scores[p] - counts[p][t] * cfg[t] for p in ps]
                loo_sp[r][t].append(spearman(tot, alt))
                if r == "pokemon":
                    top3_a = set(sorted(range(len(ps)), key=lambda i: -tot[i])[:3])
                    top3_b = set(sorted(range(len(ps)), key=lambda i: -alt[i])[:3])
                    loo_top3[r][t].append(len(top3_a & top3_b) / 3.0)
                top1_alt = max(range(len(ps)), key=lambda i: alt[i])
                top1_orig = max(range(len(ps)), key=lambda i: tot[i])
                loo_top1[r][t].append(1.0 if top1_alt == top1_orig else 0.0)

        # 对子统计
        for (u, v, g, wcnt) in pinfo["bond"]:
            bond_pair_n += 1
            bond_games.append(g)
            bond_pts.append((wcnt * cfg["击掌"] + (g - wcnt) * cfg["拥泣"]))
        for (u, v, meet, uwin) in pinfo["grudge"]:
            grudge_pair_n += 1
            grudge_meet.append(meet)
            grudge_pts.append(uwin * cfg["手刃"] + (meet - uwin) * cfg["伏诛"])
            grudge_win += uwin
            grudge_meet_tot += meet

        # 分组样本
        has_bond = {p: any(pair(p, q) in bond_set for q in scores) for p in scores}
        has_grudge = {p: any(pair(p, q) in grudge_set for q in scores) for p in scores}
        for p, sc in scores.items():
            if role[p] == "pokemon" and attended.get(p, 0) > 0:
                bond_player_scores["bond" if has_bond[p] else "nobond"].append(sc)
                grudge_player_scores["grudge" if has_grudge[p] else "nogrudge"].append(sc)
        for c in caps:
            cap_has_poke_friend = any(pair(c, q) in bond_set for q in scores if role[q] == "pokemon")
            captain_with_friend.append((cap_has_poke_friend, scores[c]))

    # ---- 汇总 ----
    res = {
        "scheme": name,
        "cfg": cfg,
        "meta": {"seasons": n_seasons, "pool_size": pool_size, "policy": policy,
                 "rel_params": rel_params, "seed": seed, "social_w": social_w,
                 "gauss_sigma": gauss_sigma, "no_cap": NO_CAP},
        "dist": {r: dist_stats(score_samples[r]) for r in score_samples},
    }

    # 称号频率与贡献
    titles = {}
    for t in TITLES:
        roles = ["captain", "pokemon"] if t not in POKEMON_TITLES else ["pokemon"]
        if t in CAPTAIN_TITLES:
            roles = ["captain"]
        per_role = {}
        for r in roles:
            nps = n_player_seasons[r]
            per_role[r] = {
                "triggers_per_period": round(title_cnt_role[r][t] / n_periods, 3),
                "triggers_per_season": round(title_cnt_role[r][t] / n_seasons, 3),
                "per_player_season": round(title_cnt_role[r][t] / nps, 3),
                "pct_players_season": round(title_players_season[r][t] / nps, 4),
                "points_per_player_season": round(sum(title_pts[r][t]) / nps, 3),
            }
        titles[t] = {
            "score": cfg[t],
            "group": title_group(t),
            "triggers_per_season_all": round(title_cnt_total[t] / n_seasons, 3),
            "seasons_with_pct": round(title_seasons_with[t] / n_seasons, 4),
            "roles": per_role,
        }
    res["titles"] = titles

    # 贡献度 / 方差占比
    contrib = {}
    for r in ("captain", "pokemon"):
        ys = score_samples[r]
        my = mean(ys)
        vy = sum((y - my) ** 2 for y in ys) / len(ys) if ys else 1.0
        cr = {}
        for t in TITLES:
            xs = title_pts[r][t]
            mx = mean(xs)
            cov = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / len(ys) if ys else 0.0
            abs_mean = mean([abs(x) for x in xs])
            cr[t] = {
                "mean_points": round(mx, 3),
                "abs_mean": round(abs_mean, 3),
                "var_share": round(cov / vy, 4) if vy > 0 else 0.0,
            }
        contrib[r] = cr
    res["contrib"] = contrib

    # 去掉某称号后的标准差（leave-one-title-out dispersion）
    loo_sd = {}
    for r in ("captain", "pokemon"):
        ys = score_samples[r]
        d = {}
        for t in TITLES:
            xs = title_pts[r][t]
            d[t] = round(sd([y - x for y, x in zip(ys, xs)]), 2)
        d["_all"] = round(sd(ys), 2)
        loo_sd[r] = d
    res["loo_sd"] = loo_sd

    # leave-one-out / top1
    loo = {}
    for r in ("captain", "pokemon"):
        loo[r] = {}
        for t in TITLES:
            if not loo_sp[r][t]:
                continue
            d = {"spearman": round(mean(loo_sp[r][t]), 4),
                 "top1_same": round(mean(loo_top1[r][t]), 4)}
            if r == "pokemon":
                d["top3_same"] = round(mean(loo_top3[r][t]), 4)
            loo[r][t] = d
    res["loo"] = loo
    res["top1"] = {
        r: {
            "group_share": {g: round(mean(v), 4) for g, v in top1_group_share[r].items() if v},
            "has_title_pct": {t: round(top1_has[r][t] / top1_total[r], 4) for t in TITLES if top1_has[r][t] > 0},
            "margin_mean": round(mean(top1_margin[r]), 2) if top1_margin[r] else None,
        } for r in ("captain", "pokemon")
    }

    # 对子 EV
    res["pair_ev"] = {
        "bond": {
            "same_team_pair_periods_per_period": round(bond_pair_n / n_seasons / 4, 3),
            "games_per_pair_period": round(mean(bond_games), 3) if bond_games else 0.0,
            "points_per_pair_period": round(mean(bond_pts), 3) if bond_pts else 0.0,
            "points_per_pair_game": round(mean(bond_pts) / mean(bond_games), 3) if bond_games and mean(bond_games) > 0 else 0.0,
        },
        "grudge": {
            "diff_team_pair_periods_per_period": round(grudge_pair_n / n_seasons / 4, 3),
            "meet_prob_per_pair_period": round(mean(grudge_meet), 3) if grudge_meet else 0.0,
            "meetings_per_pair_per_season": round(mean(grudge_meet) * 4, 3) if grudge_meet else 0.0,
            "win_prob_per_meeting": round(grudge_win / grudge_meet_tot, 4) if grudge_meet_tot else 0.0,
            "points_per_pair_period": round(mean(grudge_pts), 3) if grudge_pts else 0.0,
            "points_per_pair_per_meeting": round(mean(grudge_pts) / mean(grudge_meet), 3) if grudge_meet and mean(grudge_meet) > 0 else 0.0,
        },
    }

    # 分组均值
    def gm(vals):
        return round(mean(vals), 2) if vals else None
    res["structure"] = {
        "team_sp_spread_mean": round(mean(team_spread_all), 1),
        "team_sp_spread_p90": round(sorted(team_spread_all)[int(0.9 * len(team_spread_all))], 1),
        "head_sp_mean": round(mean(head_sp_all), 1),
        "tail_sp_mean": round(mean(tail_sp_all), 1),
        "head_tail_same_team_pct": round(mean(head_tail_same_all), 3),
        "bonds_per_season": round(mean(bond_pairs_n), 2),
        "grudges_per_season": round(mean(grudge_pairs_n), 2),
        "mixed_per_season": round(mean(mixed_pairs_n), 2),
        "pokemon_sp_quartile_mean": {str(q): round(mean(v), 2) for q, v in sorted(sp_quartile_scores["pokemon"].items())},
        "pokemon_bond_degree_mean": {str(q): round(mean(v), 2) for q, v in sorted(bond_deg_scores["pokemon"].items())},
    }
    res["groups"] = {
        "pokemon_bond": gm(bond_player_scores["bond"]),
        "pokemon_nobond": gm(bond_player_scores["nobond"]),
        "pokemon_grudge": gm(grudge_player_scores["grudge"]),
        "pokemon_nogrudge": gm(grudge_player_scores["nogrudge"]),
        "captain_with_poke_friend": gm([s for h, s in captain_with_friend if h]),
        "captain_without_poke_friend": gm([s for h, s in captain_with_friend if not h]),
        "captain_has_poke_friend_pct": round(sum(1 for h, _ in captain_with_friend if h) / len(captain_with_friend), 4) if captain_with_friend else 0,
    }
    return res


# ------------------------------------------------------------------ 报告输出
def fmt_row(cols, widths):
    return "| " + " | ".join(str(c).ljust(w) for c, w in zip(cols, widths)) + " |"


def print_summary(res):
    print(f"\n=== {res['scheme']} ===")
    print("cfg:", {k: v for k, v in res["cfg"].items() if v != BASE_CFG[k]} or "baseline")
    for r in ("captain", "pokemon"):
        d = res["dist"][r]
        print(f"[{r}] mean={d['mean']} med={d['median']} sd={d['sd']} min={d['min']} p10={d['p10']} p25={d['p25']} p75={d['p75']} p90={d['p90']} max={d['max']} range={d['range']} neg={d['neg_frac']} gini={d['gini_shifted']}")
    print("titles:")
    for t in TITLES:
        ti = res["titles"][t]
        rs = " ".join(f"{r}:{v['triggers_per_period']}/期 {v['pct_players_season']*100:.1f}%" for r, v in ti["roles"].items())
        print(f"  {t:<8} {ti['score']:>3} | {rs} | 赛季出现率 {ti['seasons_with_pct']*100:.0f}%")
    print("var_share pokemon:", {t: res["contrib"]["pokemon"][t]["var_share"] for t in TITLES if abs(res["contrib"]["pokemon"][t]["var_share"]) > 0.01})
    print("var_share captain:", {t: res["contrib"]["captain"][t]["var_share"] for t in TITLES if abs(res["contrib"]["captain"][t]["var_share"]) > 0.01})
    print("pair_ev:", json.dumps(res["pair_ev"], ensure_ascii=False))
    print("groups:", json.dumps(res["groups"], ensure_ascii=False))
    print("top1 pokemon:", json.dumps(res["top1"]["pokemon"], ensure_ascii=False))


FINAL_OVER = dict(伏诛=-7, 错付=-5, 击掌=5, 拥泣=-5, 拖家带口=1, 包办婚姻=1)
# 2026-12-18 回调：包办婚姻 +1 → +3（定稿）
FINAL3_OVER = dict(FINAL_OVER, 包办婚姻=3)

SCHEMES = {
    "A_baseline": (dict(), dict()),
    "B_sym_grudge7": (dict(伏诛=-7), dict()),
    "C_sym7_mixed5": (dict(伏诛=-7, 错付=-5), dict()),
    "D_sym7_mixed5_bond5_cap2": (dict(伏诛=-7, 错付=-5, 击掌=5, 拥泣=-5, 拖家带口=2, 包办婚姻=2), dict()),
    "FINAL": (dict(FINAL_OVER), dict()),
    "FINAL3": (dict(FINAL3_OVER), dict()),   # 定稿参数：包办婚姻 +3
    "E_tight_bond4": (dict(FINAL_OVER, 击掌=4, 拥泣=-4), dict()),
    "F_grudge6": (dict(FINAL_OVER, 手刃=6, 伏诛=-6), dict()),
    "H_att2": (dict(FINAL_OVER, 到阵=2), dict()),
    "I_base2_title6": (dict(FINAL_OVER, 破阵=2, 夺冠=6), dict()),
    "J_special4": (dict(FINAL_OVER, 一马当先=4, 马失前蹄=-4, 黑马=4, 下次一定=-4), dict()),
    "K_grudge5_bond4": (dict(FINAL_OVER, 手刃=5, 伏诛=-5, 击掌=4, 拥泣=-4), dict()),
    "L_sym6_only": (dict(手刃=6, 伏诛=-6), dict()),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seasons", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=20261218)
    ap.add_argument("--scheme", default="A_baseline")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--pool", type=int, default=20)
    ap.add_argument("--policy", default="rational", choices=["rational", "greedy", "gauss", "gauss_p"])
    ap.add_argument("--sigma", type=float, default=1.0)
    ap.add_argument("--rel", default="default", choices=["default", "low", "high"])
    ap.add_argument("--out", default="")
    ap.add_argument("--print", action="store_true")
    ap.add_argument("--no-cap", action="store_true", help="无工资帽（不设预算上限）")
    a = ap.parse_args()

    global NO_CAP
    NO_CAP = bool(a.no_cap)

    rel = {"default": REL_DEFAULT, "low": REL_LOW, "high": REL_HIGH}[a.rel]
    results = []
    names = list(SCHEMES) if a.all else [a.scheme]
    for nm in names:
        over, _ = SCHEMES[nm]
        cfg = merge_cfg(**over)
        r = run_scheme(nm, cfg, n_seasons=a.seasons, seed=a.seed, pool_size=a.pool,
                       policy=a.policy, rel_params=rel, gauss_sigma=a.sigma)
        results.append(r)
        if a.print:
            print_summary(r)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            json.dump(results if len(results) > 1 else results[0], f, ensure_ascii=False, indent=1)
        print("wrote", a.out)


if __name__ == "__main__":
    main()
