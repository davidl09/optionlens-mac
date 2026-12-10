"""Statistics of the signal scorecard (docs/INTEGRATION.md §5 "Signal scorecard"). Pure; deterministic (the bootstrap
uses a fixed seed).

Every statistic is an effect against a null (what chance gives) in the direction the signal predicts, with a 95%
interval, and a plain verdict:
- "insufficient data": fewer than MIN_N observations (in the sample or in its baseline);
- "useful": the interval excludes the null on the predicted side AND the effect is material (≥ the signal's MATERIAL);
- "weak": only one of the two (significant but small, or material but not significant);
- "no edge": neither.
"""
from __future__ import annotations

import math

import numpy as np

Z95 = 1.959963984540054
MIN_N = 20             # observations below which a statistic is "insufficient data"
MIN_CLUSTERS = 5       # sessions (bootstrap clusters) below which a ratio is "insufficient data"
BOOTSTRAP = 2000
SEED = 7
MATERIAL_HOLD = 0.10   # wall hold rate: ≥ 10 points over the controls' rate
MATERIAL_HIT = 0.05    # hit rates: ≥ 55% (null 50%)
MATERIAL_RATIO = 0.25  # volatility ratio: ≥ 1.25 (null 1)
MATERIAL_LOSS = 0.10   # forecast loss: ≥ 10% lower than the baseline forecast's (null 0)
VERDICTS = ("useful", "weak", "no edge", "insufficient data")


def verdict(n: int, effect: float | None, lo: float | None, material: float, enough: bool = True) -> str:
    """The plain verdict of an effect (value − null, + = as predicted) with its interval's lower end ``lo``.
    ``enough``: any further sample condition (a baseline's size, clusters)."""
    if n < MIN_N or not enough or effect is None or lo is None or not math.isfinite(lo):
        return "insufficient data"
    significant, big = lo > 0, effect >= material
    if significant and big:
        return "useful"
    return "weak" if significant or big else "no edge"


def wilson(k: int, n: int) -> tuple[float, float] | None:
    """95% Wilson score interval of a proportion k / n (None for n = 0)."""
    if n <= 0:
        return None
    p = k / n
    d = 1 + Z95 * Z95 / n
    c = (p + Z95 * Z95 / (2 * n)) / d
    h = Z95 * math.sqrt(p * (1 - p) / n + Z95 * Z95 / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def proportion_vs_baseline(k: int, n: int, k0: int, n0: int, material: float = MATERIAL_HOLD) -> dict:
    """A rate k / n against a baseline rate k0 / n0 (two independent samples): value, baseline, ci (Wilson, of the
    value), diff_ci (Wald interval of value − baseline) and the verdict on the difference."""
    p = k / n if n else None
    p0 = k0 / n0 if n0 else None
    if p is None or p0 is None:
        return {"value": p, "baseline": p0, "n": n, "ci": wilson(k, n), "diff_ci": None,
                "verdict": verdict(0, None, None, material)}
    se = math.sqrt(p * (1 - p) / n + p0 * (1 - p0) / n0)
    d = p - p0
    lo, hi = d - Z95 * se, d + Z95 * se
    return {"value": p, "baseline": p0, "n": n, "ci": wilson(k, n), "diff_ci": (lo, hi),
            "verdict": verdict(n, d, lo, material, n0 >= MIN_N)}


def hit_rate(predicted, actual, material: float = MATERIAL_HIT) -> dict:
    """How often sign(predicted) = sign(actual), pairs with either 0 left out, against a coin flip (0.5)."""
    p, a = np.sign(np.asarray(predicted, dtype=float)), np.sign(np.asarray(actual, dtype=float))
    use = (p != 0) & (a != 0) & np.isfinite(p) & np.isfinite(a)
    n = int(use.sum())
    k = int((p[use] == a[use]).sum())
    ci = wilson(k, n)
    value = k / n if n else None
    return {"value": value, "baseline": 0.5, "n": n, "ci": ci,
            "verdict": verdict(n, None if value is None else value - 0.5, None if ci is None else ci[0] - 0.5,
                               material)}


def _ranks(v: np.ndarray) -> np.ndarray:
    """Ranks with ties averaged."""
    r = np.empty(len(v))
    r[np.argsort(v, kind="stable")] = np.arange(len(v))
    _, inv = np.unique(v, return_inverse=True)
    return (np.bincount(inv, weights=r) / np.bincount(inv))[inv]


def spearman(x, y) -> float | None:
    """Spearman rank correlation of the finite pairs (None below 3 pairs or without spread)."""
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    use = np.isfinite(x) & np.isfinite(y)
    if use.sum() < 3:
        return None
    rx, ry = _ranks(x[use]), _ranks(y[use])
    if rx.std() == 0 or ry.std() == 0:
        return None
    return float(np.corrcoef(rx, ry)[0, 1])


def vol_ratio(moves, below, cluster, material: float = MATERIAL_RATIO) -> dict:
    """Mean |move| when below the flip over the mean |move| when above it (null 1; > 1 = moves larger below), with a
    95% percentile interval from a cluster bootstrap over ``cluster`` (one session per cluster: returns in a session
    are not independent). n = moves; both sides need MIN_N moves and MIN_CLUSTERS clusters."""
    x = np.abs(np.asarray(moves, dtype=float))
    b = np.asarray(below, dtype=bool)
    ids, inv = np.unique(np.asarray(cluster), return_inverse=True)
    nb, na = int(b.sum()), int((~b).sum())
    n = nb + na
    out = {"value": None, "baseline": 1.0, "n": n, "ci": None, "n_below": nb, "n_above": na, "clusters": len(ids),
           "verdict": "insufficient data"}
    if nb == 0 or na == 0 or x[~b].mean() == 0:
        return out
    ratio = float(x[b].mean() / x[~b].mean())
    sums = [np.bincount(inv, weights=w, minlength=len(ids)) for w in (x * b, b, x * ~b, ~b)]
    idx = np.random.default_rng(SEED).integers(0, len(ids), (BOOTSTRAP, len(ids)))
    sb, cb, sa, ca = (s[idx].sum(axis=1) for s in sums)
    with np.errstate(divide="ignore", invalid="ignore"):
        boot = (sb / cb) / (sa / ca)
    boot = boot[np.isfinite(boot)]
    ci = (float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))) if len(boot) else None
    enough = min(nb, na) >= MIN_N and len(ids) >= MIN_CLUSTERS
    return {**out, "value": ratio, "ci": ci,
            "verdict": verdict(n, ratio - 1, None if ci is None else ci[0] - 1, material, enough)}


def loss_reduction(loss, base, cluster, material: float = MATERIAL_LOSS) -> dict:
    """How much lower a forecast's mean loss is than a baseline forecast's on the same targets: 1 − Σloss / Σbase
    (null 0; > 0 = the forecast is better), with a 95% percentile interval from a cluster bootstrap over ``cluster``
    (targets that overlap in time are not independent: one cluster per non-overlapping window). Pairs with a
    non-finite loss are left out; MIN_CLUSTERS clusters needed."""
    x, b = np.asarray(loss, dtype=float), np.asarray(base, dtype=float)
    use = np.isfinite(x) & np.isfinite(b)
    x, b = x[use], b[use]
    ids, inv = np.unique(np.asarray(cluster)[use], return_inverse=True)
    n = len(x)
    out = {"value": None, "baseline": 0.0, "n": n, "ci": None, "clusters": len(ids), "verdict": "insufficient data"}
    if n == 0 or b.sum() <= 0:
        return out
    value = float(1.0 - x.sum() / b.sum())
    sx, sb = np.bincount(inv, weights=x, minlength=len(ids)), np.bincount(inv, weights=b, minlength=len(ids))
    idx = np.random.default_rng(SEED).integers(0, len(ids), (BOOTSTRAP, len(ids)))
    with np.errstate(divide="ignore", invalid="ignore"):
        boot = 1.0 - sx[idx].sum(axis=1) / sb[idx].sum(axis=1)
    boot = boot[np.isfinite(boot)]
    ci = (float(np.percentile(boot, 2.5)), float(np.percentile(boot, 97.5))) if len(boot) else None
    return {**out, "value": value, "ci": ci,
            "verdict": verdict(n, value, None if ci is None else ci[0], material, len(ids) >= MIN_CLUSTERS)}
