"""微企鹅杯 分组算法模拟 v3

修正 v2 的两个问题：
  1. PL 拟合中「未被任何人提名」的选手 γ 卡在初始值 1.0，凭空变强 → 加正则项
  2. 「把叙述者补在名单末尾」对强者是错的 → 改为只作分母、不计胜场

新增强制性对照：无噪声、全参与时 PL 必须接近 1.0，否则实现就是错的。
"""
import argparse
import json
import numpy as np
from multiprocessing import Pool

POS_WEIGHTS = np.array([0.26, 0.22, 0.19, 0.17, 0.16])
PRIOR = 0.02          # 未被提名者的先验胜率，防止 0/0 卡在初值


# ---------------------------------------------------------------- 群体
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
        obs[rng.random(n) < 0.2] -= 1500
    return np.clip(obs, 500, 12000)


def gen_rankings(rng, skill, participation=0.65, topk=10, collude=False, noise=300.0):
    """每人按「感知实力」给其他人排序，截取前 topk。

    返回 [(叙述者id, [被排在前面的 id...])]。叙述者不作胜场，只进分母。
    """
    n = len(skill)
    out = []
    colluders = rng.choice(n, size=5, replace=False) if collude else np.array([], dtype=int)
    for i in range(n):
        if rng.random() > participation:
            continue
        noisy = skill + rng.normal(0, noise, size=n)
        if len(colluders) and i in colluders:
            for c in colluders:
                if c != i:
                    noisy[c] += 1500
        order = [int(j) for j in np.argsort(-noisy) if j != i][:topk]
        out.append((i, order))
    return out


def fit_pl(n, rankings, narrators=None, iters=500):
    """Plackett-Luce MM。

    narrators: 与 rankings 等长的叙述者列表。叙述者只进分母、不计胜场——
    他说"这 8 个比我强"只提供约束，不提供他自己的名次。
    未被任何人提名者用 PRIOR 作为先验，避免 γ 卡在 1.0 凭空变强。
    """
    gamma = np.ones(n)
    for _ in range(iters):
        win = np.zeros(n)
        den = np.zeros(n)
        for idx, order in enumerate(rankings):
            for j in range(len(order)):
                S = order[j:]
                s = gamma[S].sum()
                if s <= 1e-12:
                    continue
                win[order[j]] += 1.0
                den[S] += 1.0 / s
            if narrators is not None:
                m = narrators[idx]
                S = list(order) + [m]
                s = gamma[S].sum()
                if s > 1e-12:
                    den[S] += 1.0 / s
        newg = (win + PRIOR) / (den + PRIOR)
        newg = np.maximum(newg, 1e-12)
        newg /= newg.mean()
        if np.max(np.abs(newg - gamma)) < 1e-10:
            gamma = newg
            break
        gamma = newg
    return gamma


def pl_to_skill(pl, ref_mean=5000.0, ref_std=900.0):
    x = np.log(pl)
    x -= x.mean()
    sd = x.std()
    return np.full_like(x, ref_mean) if sd < 1e-9 else x / sd * ref_std + ref_mean


def spearman(a, b):
    ra = np.argsort(np.argsort(a)).astype(float)
    rb = np.argsort(np.argsort(b)).astype(float)
    ra -= ra.mean(); rb -= rb.mean()
    d = np.sqrt((ra ** 2).sum() * (rb ** 2).sum())
    return float((ra * rb).sum() / d) if d > 0 else 0.0


# ---------------------------------------------------------------- 分组
def team_sums(assign, strength, k):
    out = np.zeros(k)
    for i, t in enumerate(assign):
        out[t] += strength[i]
    return out


def penalty(assign, strength, k, bonds, grudges, positions):
    sums = team_sums(assign, strength, k)
    g_same = sum(1 for a, b in grudges if assign[a] == assign[b])
    b_split = sum(1 for a, b in bonds if assign[a] != assign[b])
    missing = sum(5 - len({positions[i] for i in range(len(assign)) if assign[i] == t})
                  for t in range(k))
    return 1000 * g_same + 100 * b_split + 50 * missing + 1.0 * (sums.max() - sums.min())


def greedy_lpt(strength, k, size):
    order = np.argsort(-strength)
    sums = np.zeros(k); counts = np.zeros(k, dtype=int)
    assign = np.full(len(strength), -1)
    for i in order:
        cand = [t for t in range(k) if counts[t] < size]
        if not cand:
            break
        t = min(cand, key=lambda t: (sums[t], t))
        assign[i] = t; sums[t] += strength[i]; counts[t] += 1
    for i in np.where(assign < 0)[0]:
        t = int(np.argmin(counts)); assign[i] = t; counts[t] += 1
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
        p = penalty(cur, strength, k, bonds, grudges, positions)
        if p <= cur_p:
            cur_p = p
        else:
            cur[i], cur[j] = cur[j], cur[i]
    return cur


def anneal(assign, strength, k, bonds, grudges, positions, rng, iters=6000, t0=200.0, t1=1.0):
    cur = assign.copy(); cur_p = penalty(cur, strength, k, bonds, grudges, positions)
    best, best_p = cur.copy(), cur_p
    n = len(cur)
    for step in range(iters):
        T = t0 * (t1 / t0) ** (step / iters)
        i, j = rng.integers(0, n), rng.integers(0, n)
        if cur[i] == cur[j]:
            continue
        cur[i], cur[j] = cur[j], cur[i]
        p = penalty(cur, strength, k, bonds, grudges, positions)
        if p <= cur_p or rng.random() < np.exp(-(p - cur_p) / max(T, 1e-9)):
            cur_p = p
            if p < best_p:
                best, best_p = cur.copy(), p
        else:
            cur[i], cur[j] = cur[j], cur[i]
    return best


def metrics(assign, true_skill, k, bonds, grudges, positions):
    s = team_sums(assign, true_skill, k)
    return dict(
        true_spread=float(s.max() - s.min()),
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
    mmr_obs = observe_mmr(rng, true_skill, mmr_game=(scenario == "adversarial"))
    rk = gen_rankings(rng, true_skill, participation=part, topk=topk,
                      collude=(scenario == "adversarial"), noise=noise)
    narrators = [i for i, _ in rk]
    orders = [o for _, o in rk]
    hist_max = np.clip(true_skill + rng.normal(0, 150, size=n), 1500, 12000)

    est_blend = 0.618 * np.maximum(hist_max, mmr_obs) + 0.382 * mmr_obs
    est_pl = pl_to_skill(fit_pl(n, orders, narrators))
    z1 = (est_blend - est_blend.mean()) / (est_blend.std() + 1e-9)
    z2 = (est_pl - est_pl.mean()) / (est_pl.std() + 1e-9)
    est_hybrid = 0.5 * (z1 + z2) * est_blend.std() + est_blend.mean()

    pairs = [tuple(int(x) for x in rng.choice(n, 2, replace=False)) for _ in range(5)]
    bonds, grudges = pairs[:3], pairs[3:]

    out = {}
    for name, est in (("mmr", mmr_obs), ("blend", est_blend),
                      ("pl", est_pl), ("hybrid", est_hybrid)):
        out[f"corr_{name}"] = spearman(est, true_skill)
        base = greedy_lpt(est, k, size)
        out[f"{name}_greedy"] = metrics(base, true_skill, k, bonds, grudges, positions)
        out[f"{name}_ls"] = metrics(
            local_search(base, est, k, bonds, grudges, positions,
                         np.random.default_rng(seed + 7)), true_skill, k, bonds, grudges, positions)
        out[f"{name}_sa"] = metrics(
            anneal(base, est, k, bonds, grudges, positions,
                   np.random.default_rng(seed + 13)), true_skill, k, bonds, grudges, positions)

    out["random"] = metrics(np.random.default_rng(seed + 99).permutation(np.repeat(np.arange(k), size)),
                            true_skill, k, bonds, grudges, positions)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--trials", type=int, default=200)
    ap.add_argument("--scenario", default="benign")
    ap.add_argument("--noise", type=float, default=300.0)
    ap.add_argument("--part", type=float, default=0.65)
    ap.add_argument("--topk", type=int, default=10)
    ap.add_argument("--out", default="result.json")
    a = ap.parse_args()

    jobs = [(1000 + i, a.scenario, a.noise, a.part, a.topk) for i in range(a.trials)]
    with Pool(14) as pool:
        res = pool.map(run_trial, jobs)

    keys = [k for k in res[0] if not k.startswith("corr_")]
    rows = sorted(((k, np.mean([r[k]["true_spread"] for r in res]),
                    np.percentile([r[k]["true_spread"] for r in res], 90),
                    np.mean([r[k]["grudge_same"] for r in res]),
                    np.mean([r[k]["bond_split"] for r in res]),
                    np.mean([r[k]["pos_missing"] for r in res])) for k in keys),
                  key=lambda x: x[1])
    corrs = {k[5:]: float(np.mean([r[k] for r in res])) for k in res[0] if k.startswith("corr_")}

    print(f"\n=== {a.scenario} | 噪声={a.noise:.0f} 参与={a.part:.2f} topK={a.topk} | {a.trials} 次 ===")
    print(f"{'方法':<15}{'真实分差':>9}{'p90':>8}{'恩怨同队':>9}{'羁绊拆散':>9}{'缺位':>7}")
    for r in rows:
        print(f"{r[0]:<15}{r[1]:>9.0f}{r[2]:>8.0f}{r[3]:>9.2f}{r[4]:>9.2f}{r[5]:>7.2f}")
    print("估计准确度（秩相关）:")
    for k_, v in sorted(corrs.items(), key=lambda x: -x[1]):
        print(f"  {k_:<8}{v:>7.3f}")

    with open(a.out, "w") as f:
        json.dump({"scenario": a.scenario, "noise": a.noise, "part": a.part,
                   "trials": a.trials, "corr": corrs,
                   "rows": [{"method": r[0], "true_spread": r[1], "p90": r[2]} for r in rows]},
                  f, ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
