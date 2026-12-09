"""Scorecard statistics on synthetic series with known answers (analytics/signal_stats.py)."""
import numpy as np
import pytest

from optionlens.analytics import signal_stats as st


def test_verdict_rules():
    assert st.verdict(19, 0.3, 0.2, 0.1) == "insufficient data"
    assert st.verdict(20, 0.3, 0.2, 0.1) == "useful"              # significant and material
    assert st.verdict(500, 0.04, 0.01, 0.1) == "weak"            # significant, small
    assert st.verdict(30, 0.15, -0.02, 0.1) == "weak"            # material, not significant
    assert st.verdict(30, 0.02, -0.05, 0.1) == "no edge"
    assert st.verdict(30, -0.2, -0.3, 0.1) == "no edge"          # the wrong way
    assert st.verdict(30, 0.3, 0.2, 0.1, enough=False) == "insufficient data"


def test_wilson_interval():
    lo, hi = st.wilson(8, 10)
    assert lo == pytest.approx(0.4902, abs=1e-4) and hi == pytest.approx(0.9433, abs=1e-4)   # textbook values
    assert st.wilson(0, 0) is None and st.wilson(0, 5)[0] == 0.0


def test_hold_rate_against_the_control_baseline():
    r = st.proportion_vs_baseline(40, 50, 20, 50)     # 80% vs 40%
    assert r["value"] == 0.8 and r["baseline"] == 0.4 and r["n"] == 50
    assert r["diff_ci"][0] == pytest.approx(0.4 - 1.96 * np.sqrt(0.8 * 0.2 / 50 + 0.4 * 0.6 / 50), abs=1e-3)
    assert r["verdict"] == "useful"
    assert st.proportion_vs_baseline(26, 50, 25, 50)["verdict"] == "no edge"      # chance
    assert st.proportion_vs_baseline(40, 50, 5, 10)["verdict"] == "insufficient data"   # too few controls
    assert st.proportion_vs_baseline(0, 0, 5, 10)["value"] is None


def test_hit_rate_against_a_coin_flip():
    pred = np.array([1.0, -2.0, 3.0, -1.0] * 10)
    r = st.hit_rate(pred, pred * 0.01)                   # always right
    assert r["value"] == 1.0 and r["n"] == 40 and r["baseline"] == 0.5 and r["verdict"] == "useful"
    r = st.hit_rate(pred, np.array([1.0, 1.0] * 20) * 0.01)   # right half the time
    assert r["value"] == 0.5 and r["verdict"] == "no edge"
    r = st.hit_rate([1.0, 0.0, np.nan], [1.0, 1.0, 1.0])  # zeros and NaN left out
    assert r["n"] == 1 and r["verdict"] == "insufficient data"


def test_spearman():
    x = np.arange(10.0)
    assert st.spearman(x, x ** 3) == pytest.approx(1.0) and st.spearman(x, -x) == pytest.approx(-1.0)
    assert st.spearman([1, 2], [1, 2]) is None and st.spearman([1, 1, 1], [1, 2, 3]) is None


def test_vol_ratio_known_answer_and_session_bootstrap():
    rng = np.random.default_rng(0)
    days = np.repeat(np.arange(20), 30)                  # 20 sessions × 30 moves
    below = np.tile(np.arange(30) < 15, 20)
    moves = np.where(below, 2.0, 1.0) * (1 + 0.1 * rng.standard_normal(len(days)))
    r = st.vol_ratio(moves, below, days)
    assert r["value"] == pytest.approx(2.0, rel=0.03) and r["ci"][0] > 1.8 and r["ci"][1] < 2.2
    assert r["n"] == 600 and r["n_below"] == 300 and r["clusters"] == 20 and r["verdict"] == "useful"
    same = st.vol_ratio(np.abs(rng.standard_normal(600)), below, days)
    assert same["ci"][0] < 1 < same["ci"][1] and same["verdict"] in ("no edge", "weak")
    assert st.vol_ratio(moves[:90], below[:90], days[:90])["verdict"] == "insufficient data"   # 3 sessions
    assert st.vol_ratio(moves, np.zeros(600, bool), days)["value"] is None
    assert st.vol_ratio(moves, below, days) == r                      # deterministic (fixed seed)
