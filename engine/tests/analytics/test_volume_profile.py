"""Volume at price (analytics/volume_profile.py): uniform spread over each bar's range, flat bars, totals, up/down
split, the POC and the 70% value area grown by pairs of bins."""
from __future__ import annotations

import numpy as np
import pytest

from optionlens.analytics import volume_profile as vp


def test_a_bars_volume_is_spread_evenly_over_its_range():
    h = vp.histogram([10], [14], [13], [11], [400], bins=4)
    assert list(h["edges"]) == [10, 11, 12, 13, 14] and list(h["volume"]) == [100, 100, 100, 100]
    # a bar covering half of the bins' span puts its volume in those bins only, split by overlap
    h = vp.histogram([10, 11.5], [14, 12.5], [11, 12], [12, 12], [400, 100], bins=4)
    assert h["volume"] == pytest.approx([100, 150, 150, 100])


def test_a_flat_bar_puts_all_its_volume_in_its_bin_and_totals_are_kept():
    h = vp.histogram([10, 12.2], [14, 12.2], [14, 12.2], [10, 12.3], [400, 70], bins=4)
    assert h["volume"] == pytest.approx([100, 100, 170, 100])
    assert h["up"] == pytest.approx([100, 100, 100, 100]) and h["down"] == pytest.approx([0, 0, 70, 0])
    h = vp.histogram([10, 14], [14, 14], [14, 14], [10, 14], [400, 5], bins=4)    # at the top edge: the last bin
    assert h["volume"][-1] == 105
    rng = np.random.default_rng(1)
    lo = rng.uniform(90, 110, 500)
    hi = lo + rng.uniform(0, 3, 500)
    vol = rng.integers(0, 10_000, 500).astype(float)
    vol[::7] = np.nan                                                           # missing volume counts as none
    h = vp.histogram(lo, hi, hi, lo, vol, bins=60)
    assert h["volume"].sum() == pytest.approx(np.nansum(vol)) and len(h["volume"]) == 60
    assert h["edges"][0] == lo.min() and h["edges"][-1] == hi.max()


def test_bars_that_never_move_get_a_one_cent_range():
    h = vp.histogram([5, 5], [5, 5], [5, 5], [5, 5], [1, 2], bins=10)
    assert h["edges"][0] == pytest.approx(4.995) and h["edges"][-1] == pytest.approx(5.005)
    assert h["volume"].sum() == 3


def test_value_area_grows_by_the_larger_pair_of_bins():
    v = [5, 10, 20, 15, 40, 10, 5, 5, 30, 10]          # total 150, 70% = 105; POC 4 (40)
    # above 5+6 = 15 vs below 3+2 = 35 -> below (75); above 15 vs below 1+0 = 15 -> above on a tie (90);
    # above 7+8 = 35 vs below 15 -> above (125 >= 105)
    assert vp.value_area(v) == (4, 2, 8)
    assert vp.value_area([20, 3, 3, 3, 3]) == (0, 0, 2)                        # one side alone at the edge
    assert vp.value_area([100, 1, 1]) == (0, 0, 0)                             # the POC alone holds 70%
    assert vp.value_area([3, 9, 9, 3]) == (1, 1, 3)                            # tie: the lowest bin is the POC


def test_profile_levels_and_bins():
    p = vp.profile([10], [14], [13], [11], [400], bins=4)
    assert p["total_volume"] == 400 and p["bin_size"] == 1 and p["poc"] == 10.5   # all equal: the lowest bin
    assert (p["value_area_low"], p["value_area_high"]) == (10, 13) and p["value_area_volume"] == 300
    assert p["bins"][0] == {"low": 10, "high": 11, "volume": 100, "up_volume": 100, "down_volume": 0}
    empty = vp.profile([], [], [], [], [])
    assert empty["bins"] == [] and empty["poc"] is None and empty["total_volume"] == 0
    assert vp.profile([1], [2], [2], [1], [0])["poc"] is None                     # bars without volume
