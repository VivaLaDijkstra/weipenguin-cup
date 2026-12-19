"""微企鹅杯 分组算法模拟实验

比较两件事：
  A. 实力估计：直接 MMR / 0.618 历史混合 / 同伴排序(Plackett-Luce) / 两者融合
  B. 分组算法：贪心(LPT) / 局部搜索 / 模拟退火

评价指标一律用「真实实力」算，不看算法自己以为的分数。
"""
import argparse
import json
import numpy as np
from multiprocessing import Pool

# ---------------------------------------------------------------- 群体生成

POS_WEIGHTS = np.array([0.26, 0.22, 0.19, 0.17, 0.16])  # 1~3 号位人多，辅助稀缺


def gen_population(rng, n=30):
    positions = rng.choice(5, size=n, p=POS_WEIGHTS)
    skill = np.clip(rng.normal(5000, 900, size=n), 1500, 9500)
    return positions, skill


# ---------------------------------------------------------------- 观测

def observe_mmr(rng, skill, mmr_game=False):
    """观测到的天梯分。含：噪声、高分段压缩、未出分、恶意下分。"""
    n = len(skill)
    obs = skill + rng.normal(0, 250, size=n)

    # V 社对高分段做过压缩（不公开公式），这里模拟成 7000 以上斜率 0.45
    hi = obs > 7000
    obs[hi] = 7000 + (obs[hi] - 7000) * 0.45

    # 未出分 / 最近没打：分数偏低
    inactive = rng.random(n) < 0.15
    if inactive.sum():
        obs[inactive] -= np.abs(rng.normal(800, 250, size=inactive.sum()))

    # 恶意下分
    if mmr_game:
        gamers = rng.random(n) < 0.2
        obs[gamers] -= 1500

    return np.clip(obs, 500, 12000), inactive


def gen_peer_rankings(rng, skill, participation=0.65, topk=8, collude=False):
    """每人给出「比你强的 top-k」名单。含感知噪声与可能的抱团互推。"""
    n = len(skill)
    rankings = []
    colluders = rng.choice(n, size=5, replace=False) if collude else np.array([], dtype=int)

    for i in range(n):
        if rng.random() > participation:
            continue
        noisy = skill + rng.normal(0, 600, size=n)
        if len(colluders) and i in colluders:
            for c in colluders:
                if c != i:
                    noisy[c] += 1500
        order = np.argsort(-noisy)
        order = [int(j) for j in order if j != i][:topk]
        rankings.append((i, order))
    return rankings


# ---------------------------------------------------------------- 实力估计

def fit_pl(n, rankings, iters=150):
    """Plackett-Luce 的 MM 算法，支持部分排名。"""
    gamma = np.ones(n)
    for _ in range(iters):
        w = np.zeros(n)
        acc = np.zeros(n)
        for _, order in rankings:
            k = len(order)
            for j in range(k):
                S = order[j:]
                s = gamma[S].sum()
                if s <= 1e-12:
                    continue
                w[order[j]] += 1.0
                acc[S] += 1.0 / s
        newg = np.where(acc > 0, w / np.maximum(acc, 1e-12), gamma)
        newg = np.maximum(newg, 1e-9)
        newg /= newg.mean()
        if np.max(np.abs(newg - gamma)) < 1e-9:
            gamma = newg
            break
        gamma = newg
    return gamma


def pl_to_skill(pl, ref_mean=5000.0, ref_std=900.0):
    """PL 只给相对强弱：取 log 后对齐到 MMR 的尺度。"""
    x = np.log(pl)
    x = x - x.mean()
    sd = x.std()
    if sd < 1e-9:
        return np.full_like(x, ref_mean)
    return x / sd * ref_std + ref_mean


# ---------------------------------------------------------------- 分组

def team_sums(assign, strength, k):
    out = np.zeros(k)
    for i, t in enumerate(assign):
        out[t] += strength[i]
    return out


def penalty(assign, strength, k, bonds, grudges, positions):
    sums = team_sums(assign, strength, k)
    spread = sums.max() - sums.min()
    g_same = sum(1 for a, b in grudges if assign[a] == assign[b])
    b_split = sum(1 for a, b in bonds if assign[a] != assign[b])
    missing = 0
    for t in range(k):
        covered = {positions[i] for i in range(len(assign)) if assign[i] == t}
        missing += 5 - len(covered)
    return (1000 * g_same + 100 * b_split + 50 * missing + 1.0 * spread,
            g_same, b_split, missing, spread)


def greedy_lpt(strength, k, size):
    """最长处理时间优先：强的先放，塞进当前总和最小的队。"""
    order = np.argsort(-strength)
    sums = np.zeros(k)
    counts = np.zeros(k, dtype=int)
    assign = np.full(len(strength), -1)
    for i in order:
        cand = [t for t in range(k) if counts[t] < size]
        if not cand:
            break
        t = min(cand, key=lambda t: (sums[t], t))
        assign[i] = t
        sums[t] += strength[i]
        counts[t] += 1
    return assign


def local_search(assign, strength, k, bonds, grudges, positions, rng, iters=4000):
    cur = assign.copy()
    cur_p = penalty(cur, strength, k, bonds, grudges, positions)
    n = len(cur)
    for _ in range(iters):
        i, j = rng.integers(0, n), rng.integers(0, n)
        if cur[i] == cur[j]:
            continue
        cur[i], cur[j] = cur[j], cur[i]
        new_p = penalty(cur, strength, k, bonds, grudges, positions)
        if new_p[0] <= cur_p[0]:
            cur_p = new_p
        else:
            cur[i], cur[j] = cur[j], cur[i]
    return cur, cur_p


def simulated_annealing(assign, strength, k, bonds, grudges, positions, rng,
                        iters=6000, t0=200.0, t1=1.0):
    cur = assign.copy()
    cur_p = penalty(cur, strength, k, bonds, grudges, positions)[0]
    best, best_p = cur.copy(), cur_p
    n = len(cur)
    for step in range(iters):
        T = t0 * (t1 / t0) ** (step / iters)
        i, j = rng.integers(0, n), rng.integers(0, n)
        if cur[i] == cur[j]:
            continue
        cur[i], cur[j] = cur[j], cur[i]
        new_p = penalty(cur, strength, k, bonds, grudges, positions)[0]
        if new_p <= cur_p or rng.random() < np.exp(-(new_p - cur_p) / max(T, 1e-9)):
            cur_p = new_p
            if new_p < best_p:
                best, best_p = cur.copy(), new_p
        else:
            cur[i], cur[j] = cur[j], cur[i]
    return best, penalty(best, strength, k, bonds, grudges, positions)


# ---------------------------------------------------------------- 单次试验

def run_trial(args):
    seed, scenario = args
    rng = np.random.default_rng(seed)
    n, k, size = 30, 6, 5

    positions, true_skill = gen_population(rng, n)
    mmr_obs, _ = observe_mmr(rng, true_skill, mmr_game=(scenario == "adversarial"))
    rankings = gen_peer_rankings(rng, true_skill,
                                 collude=(scenario == "adversarial"))

    # 历史最高分：模拟成真实水平的无噪声读数（查 Dotabuff 得到的）
    hist_max = np.clip(true_skill + rng.normal(0, 150, size=n), 1500, 12000)

    # 四种估计
    est_mmr = mmr_obs
    est_blend = 0.618 * np.maximum(hist_max, mmr_obs) + 0.382 * mmr_obs
    pl = fit_pl(n, rankings)
    est_pl = pl_to_skill(pl)
    # 融合：两者 z-score 平均
    z1 = (est_blend - est_blend.mean()) / (est_blend.std() + 1e-9)
    z2 = (est_pl - est_pl.mean()) / (est_pl.std() + 1e-9)
    est_hybrid = 0.5 * (z1 + z2) * est_blend.std() + est_blend.mean()

    # 关系约束：3 对羁绊、2 对恩怨（互填才成立，这里直接给成立的）
    pairs = [tuple(rng.choice(n, 2, replace=False)) for _ in range(5)]
    bonds = [tuple(int(x) for x in p) for p in pairs[:3]]
    grudges = [tuple(int(x) for x in p) for p in pairs[3:]]

    results = {}
    for name, est in (("mmr", est_mmr), ("blend", est_blend),
                      ("pl", est_pl), ("hybrid", est_hybrid)):
        base = greedy_lpt(est, k, size)
        methods = {"greedy": (base, penalty(base, est, k, bonds, grudges, positions))}
        r2 = np.random.default_rng(seed + 7)
        methods["ls"] = local_search(base, est, k, bonds, grudges, positions, r2)
        r3 = np.random.default_rng(seed + 13)
        methods["sa"] = simulated_annealing(base, est, k, bonds, grudges, positions, r3)

        for mname, (assign, _) in methods.items():
            # 用真实实力评估
            sums_true = team_sums(assign, true_skill, k)
            true_spread = float(sums_true.max() - sums_true.min())
            sums_est = team_sums(assign, est, k)
            est_spread = float(sums_est.max() - sums_est.min())
            g_same = sum(1 for a, b in grudges if assign[a] == assign[b])
            b_split = sum(1 for a, b in bonds if assign[a] != assign[b])
            missing = 0
            for t in range(k):
                cov = {positions[i] for i in range(n) if assign[i] == t}
                missing += 5 - len(cov)
            results[f"{name}_{mname}"] = dict(
                true_spread=true_spread, est_spread=est_spread,
                grudge_same=g_same, bond_split=b_split, pos_missing=missing,
            )
    return results


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=200)
    ap.add_argument("--scenario", default="benign", choices=["benign", "adversarial"])
    ap.add_argument("--out", default="result.json")
    a = ap.parse_args()

    jobs = [(1000 + i, a.scenario) for i in range(a.trials)]
    with Pool(processes=14) as pool:
        all_results = pool.map(run_trial, jobs)

    keys = all_results[0].keys()
    agg = {}
    for k_ in keys:
        vals = [r[k_] for r in all_results]
        agg[k_] = {
            "true_spread_mean": float(np.mean([v["true_spread"] for v in vals])),
            "true_spread_p90": float(np.percentile([v["true_spread"] for v in vals], 90)),
            "est_spread_mean": float(np.mean([v["est_spread"] for v in vals])),
            "grudge_same": float(np.mean([v["grudge_same"] for v in vals])),
            "bond_split": float(np.mean([v["bond_split"] for v in vals])),
            "pos_missing": float(np.mean([v["pos_missing"] for v in vals])),
        }
    out = {"scenario": a.scenario, "trials": a.trials, "agg": agg}
    with open(a.out, "w") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)

    print(f"\n=== {a.scenario} / {a.trials} 次试验 ===")
    print(f"{'方法':<18}{'真实分差':>10}{'p90':>10}{'估计分差':>10}{'恩怨同队':>10}{'羁绊拆散':>10}{'缺位':>8}")
    for name, m in sorted(agg.items(), key=lambda x: x[1]["true_spread_mean"]):
        print(f"{name:<18}{m['true_spread_mean']:>10.0f}{m['true_spread_p90']:>10.0f}"
              f"{m['est_spread_mean']:>10.0f}{m['grudge_same']:>10.2f}"
              f"{m['bond_split']:>10.2f}{m['pos_missing']:>8.2f}")


if __name__ == "__main__":
    main()
