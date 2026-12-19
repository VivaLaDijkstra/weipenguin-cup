"""微企鹅杯 分组算法模拟实验 v2

比 v1 多三件事：
  1. 估计质量的独立指标（Spearman 秩相关），把「估计差」和「分组差」分开
  2. 随机分配基线，作为「什么都不做」的参照
  3. 扫描感知噪声 / 参与率，找 PL 什么时候才开始有用
"""
import argparse
import json
import numpy as np
from multiprocessing import Pool

POS_WEIGHTS = np.array([0.26, 0.22, 0.19, 0.17, 0.16])


def gen_population(rng, n=30):
    positions = rng.choice(5, size=n, p=POS_WEIGHTS)
    skill = np.clip(rng.normal(5000, 900, size=n), 1500, 9500)
    return positions, skill


def observe_mmr(rng, skill, mmr_game=False):
    n = len(skill)
    obs = skill + rng.normal(0, 250, size=n)
    hi = obs > 7000
    obs[hi] = 7000 + (obs[hi] - 7000) * 0.45
    inactive = rng.random(n) < 0.15
    if inactive.sum():
        obs[inactive] -= np.abs(rng.normal(800, 250, size=inactive.sum()))
    if mmr_game:
        gamers = rng.random(n) < 0.2
        obs[gamers] -= 1500
    return np.clip(obs, 500, 12000), inactive


def gen_peer_rankings(rng, skill, participation=0.65, topk=8, collude=False, noise=600.0):
    n = len(skill)
    rankings = []
    colluders = rng.choice(n, size=5, replace=False) if collude else np.array([], dtype=int)
    for i in range(n):
        if rng.random() > participation:
            continue
        noisy = skill + rng.normal(0, noise, size=n)
        if len(colluders) and i in colluders:
            for c in colluders:
                if c != i:
                    noisy[c] += 1500
        order = np.argsort(-noisy)
        rankings.append((i, [int(j) for j in order if j != i][:topk]))
    return rankings


def fit_pl(n, rankings, iters=150):
    gamma = np.ones(n)
    for _ in range(iters):
        w = np.zeros(n)
        acc = np.zeros(n)
        for _, order in rankings:
            for j in range(len(order)):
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
    x = np.log(pl)
    x = x - x.mean()
    sd = x.std()
    if sd < 1e-9:
        return np.full_like(x, ref_mean)
    return x / sd * ref_std + ref_mean


def spearman(a, b):
    ra = np.argsort(np.argsort(a))
    rb = np.argsort(np.argsort(b))
    ra = ra - ra.mean()
    rb = rb - rb.mean()
    d = np.sqrt((ra ** 2).sum() * (rb ** 2).sum())
    return float((ra * rb).sum() / d) if d > 0 else 0.0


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
    return 1000 * g_same + 100 * b_split + 50 * missing + 1.0 * spread


def greedy_lpt(strength, k, size):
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
    if (assign < 0).any():
        for i in np.where(assign < 0)[0]:
            t = int(np.argmin(counts))
            assign[i] = t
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
        if new_p <= cur_p:
            cur_p = new_p
        else:
            cur[i], cur[j] = cur[j], cur[i]
    return cur


def simulated_annealing(assign, strength, k, bonds, grudges, positions, rng,
                        iters=6000, t0=200.0, t1=1.0):
    cur = assign.copy()
    cur_p = penalty(cur, strength, k, bonds, grudges, positions)
    best, best_p = cur.copy(), cur_p
    n = len(cur)
    for step in range(iters):
        T = t0 * (t1 / t0) ** (step / iters)
        i, j = rng.integers(0, n), rng.integers(0, n)
        if cur[i] == cur[j]:
            continue
        cur[i], cur[j] = cur[j], cur[i]
        new_p = penalty(cur, strength, k, bonds, grudges, positions)
        if new_p <= cur_p or rng.random() < np.exp(-(new_p - cur_p) / max(T, 1e-9)):
            cur_p = new_p
            if new_p < best_p:
                best, best_p = cur.copy(), new_p
        else:
            cur[i], cur[j] = cur[j], cur[i]
    return best


def metrics(assign, true_skill, est, k, bonds, grudges, positions):
    sums_true = team_sums(assign, true_skill, k)
    return dict(
        true_spread=float(sums_true.max() - sums_true.min()),
        est_spread=float(team_sums(assign, est, k).max() - team_sums(assign, est, k).min()),
        grudge_same=int(sum(1 for a, b in grudges if assign[a] == assign[b])),
        bond_split=int(sum(1 for a, b in bonds if assign[a] != assign[b])),
        pos_missing=int(sum(5 - len({positions[i] for i in range(len(assign)) if assign[i] == t})
                          for t in range(k))),
    )


def run_trial(args):
    seed, scenario, noise, part, topk = args
    rng = np.random.default_rng(seed)
    n, k, size = 30, 6, 5

    positions, true_skill = gen_population(rng, n)
    mmr_obs, _ = observe_mmr(rng, true_skill, mmr_game=(scenario == "adversarial"))
    rankings = gen_peer_rankings(rng, true_skill, participation=part, topk=topk,
                                 collude=(scenario == "adversarial"), noise=noise)
    hist_max = np.clip(true_skill + rng.normal(0, 150, size=n), 1500, 12000)

    est_mmr = mmr_obs
    est_blend = 0.618 * np.maximum(hist_max, mmr_obs) + 0.382 * mmr_obs
    est_pl = pl_to_skill(fit_pl(n, rankings))
    z1 = (est_blend - est_blend.mean()) / (est_blend.std() + 1e-9)
    z2 = (est_pl - est_pl.mean()) / (est_pl.std() + 1e-9)
    est_hybrid = 0.5 * (z1 + z2) * est_blend.std() + est_blend.mean()

    pairs = [tuple(int(x) for x in rng.choice(n, 2, replace=False)) for _ in range(5)]
    bonds, grudges = pairs[:3], pairs[3:]

    out = {}
    ests = {"mmr": est_mmr, "blend": est_blend, "pl": est_pl, "hybrid": est_hybrid}
    for name, est in ests.items():
        out[f"corr_{name}"] = spearman(est, true_skill)
        base = greedy_lpt(est, k, size)
        out[f"{name}_greedy"] = metrics(base, true_skill, est, k, bonds, grudges, positions)
        out[f"{name}_ls"] = metrics(
            local_search(base, est, k, bonds, grudges, positions,
                         np.random.default_rng(seed + 7)), true_skill, est, k, bonds, grudges, positions)
        out[f"{name}_sa"] = metrics(
            simulated_annealing(base, est, k, bonds, grudges, positions,
                                np.random.default_rng(seed + 13)), true_skill, est, k, bonds, grudges, positions)

    rnd = np.random.default_rng(seed + 99)
    out["random"] = metrics(rnd.permutation(np.repeat(np.arange(k), size)),
                            true_skill, est_mmr, k, bonds, grudges, positions)
    return out


def summarize(all_results, scenario, noise, part):
    keys = [k for k in all_results[0] if not k.startswith("corr_")]
    rows = []
    for k_ in keys:
        vals = [r[k_] for r in all_results]
        rows.append((k_, np.mean([v["true_spread"] for v in vals]),
                     np.percentile([v["true_spread"] for v in vals], 90),
                     np.mean([v["grudge_same"] for v in vals]),
                     np.mean([v["bond_split"] for v in vals]),
                     np.mean([v["pos_missing"] for v in vals])))
    rows.sort(key=lambda r: r[1])
    corrs = {k[5:]: float(np.mean([r[k] for r in all_results]))
             for k in all_results[0] if k.startswith("corr_")}
    return rows, corrs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=200)
    ap.add_argument("--scenario", default="benign")
    ap.add_argument("--noise", type=float, default=600.0)
    ap.add_argument("--part", type=float, default=0.65)
    ap.add_argument("--topk", type=int, default=8)
    ap.add_argument("--out", default="result.json")
    a = ap.parse_args()

    jobs = [(1000 + i, a.scenario, a.noise, a.part, a.topk) for i in range(a.trials)]
    with Pool(processes=14) as pool:
        res = pool.map(run_trial, jobs)

    rows, corrs = summarize(res, a.scenario, a.noise, a.part)
    print(f"\n=== {a.scenario} | 噪声={a.noise:.0f} 参与率={a.part:.2f} topK={a.topk} | {a.trials} 次 ===")
    print(f"{'方法':<16}{'真实分差':>9}{'p90':>8}{'恩怨同队':>9}{'羁绊拆散':>9}{'缺位':>7}")
    for r in rows:
        print(f"{r[0]:<16}{r[1]:>9.0f}{r[2]:>8.0f}{r[3]:>9.2f}{r[4]:>9.2f}{r[5]:>7.2f}")
    print("估计准确度（与真实实力的秩相关）:")
    for k_, v in sorted(corrs.items(), key=lambda x: -x[1]):
        print(f"  {k_:<8}{v:>7.3f}")

    with open(a.out, "w") as f:
        json.dump({"scenario": a.scenario, "noise": a.noise, "part": a.part,
                   "trials": a.trials, "corr": corrs,
                   "rows": [{"method": r[0], "true_spread": r[1], "p90": r[2],
                             "grudge_same": r[3], "bond_split": r[4], "pos_missing": r[5]}
                            for r in rows]}, f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
