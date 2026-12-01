"""Volume at price (volume profile) of a set of OHLCV bars (pure, vectorised).

Each bar's volume is spread uniformly over its [low, high] range (a bar with high == low puts all of it in the bin
holding that price) into equal-width bins spanning the bars' lowest low to highest high. A bar closing at or above its
open counts as up volume, else down volume: a buy/sell-side proxy, not traded aggressor data.

Point of control (POC): the bin with the most volume (the lowest such bin on a tie). Value area: the contiguous bins
around the POC holding VALUE_AREA_SHARE of the volume, grown the standard way: each step compares the two bins just
above it with the two just below and adds the pair with more volume (above on a tie; one side alone once the other
reaches the edge).
"""
from __future__ import annotations

import numpy as np

DEFAULT_BINS = 60
MIN_BINS, MAX_BINS = 10, 200
VALUE_AREA_SHARE = 0.70
_FLAT_HALF_WIDTH = 0.005   # bars that never move: a one-cent range around their price


def histogram(low, high, close, open_, volume, bins: int = DEFAULT_BINS) -> dict | None:
    """Volume per price bin of the bars (equal-length arrays; volume NaN counts as 0).
    -> {edges: n+1 ascending prices, volume, up, down: n each} or None without bars or volume."""
    lo, hi = np.asarray(low, float), np.asarray(high, float)
    vol = np.nan_to_num(np.asarray(volume, float), nan=0.0)
    if lo.size == 0 or vol.sum() <= 0:
        return None
    lo, hi = np.minimum(lo, hi), np.maximum(lo, hi)
    a, b = float(lo.min()), float(hi.max())
    if b - a <= 0:
        a, b = a - _FLAT_HALF_WIDTH, b + _FLAT_HALF_WIDTH
    edges = np.linspace(a, b, bins + 1)
    span = hi - lo
    moving = span > 0
    # share of each moving bar's range inside each bin: (clip(upper edge) - clip(lower edge)) / range
    clipped = np.clip(edges[None, :], lo[moving, None], hi[moving, None])
    share = np.diff(clipped, axis=1) / span[moving, None]
    per_bar = np.zeros((lo.size, bins))
    per_bar[moving] = share * vol[moving, None]
    flat = np.flatnonzero(~moving)
    per_bar[flat, np.clip(np.searchsorted(edges, lo[flat], side="right") - 1, 0, bins - 1)] = vol[flat]
    up_bar = np.asarray(close, float) >= np.asarray(open_, float)
    up, down = per_bar[up_bar].sum(axis=0), per_bar[~up_bar].sum(axis=0)
    return {"edges": edges, "volume": up + down, "up": up, "down": down}


def value_area(volume, share: float = VALUE_AREA_SHARE) -> tuple[int, int, int]:
    """(poc, first, last): the POC bin and the inclusive bin range of the value area (see the module docstring)."""
    v = np.asarray(volume, float)
    poc = int(np.argmax(v))
    target = share * v.sum()
    first = last = poc
    inside = v[poc]
    n = v.size
    while inside < target and (first > 0 or last < n - 1):
        above = v[last + 1:last + 3].sum() if last < n - 1 else -1.0
        below = v[max(first - 2, 0):first].sum() if first > 0 else -1.0
        if above >= below:
            step = min(2, n - 1 - last)
            last += step
            inside += above
        else:
            step = min(2, first)
            first -= step
            inside += below
    return poc, first, last


def profile(low, high, close, open_, volume, bins: int = DEFAULT_BINS) -> dict:
    """The profile of the bars: bins [{low, high, volume, up_volume, down_volume}] (ascending price), total volume,
    POC (the POC bin's middle price) and the value area's high and low prices (its outer bin edges); empty bins and
    null levels without volume."""
    h = histogram(low, high, close, open_, volume, bins)
    if h is None:
        return {"bins": [], "total_volume": 0.0, "bin_size": None, "poc": None, "value_area_high": None,
                "value_area_low": None, "value_area_volume": None}
    e, v = h["edges"], h["volume"]
    poc, first, last = value_area(v)
    return {
        "bins": [{"low": float(e[i]), "high": float(e[i + 1]), "volume": float(v[i]), "up_volume": float(h["up"][i]),
                  "down_volume": float(h["down"][i])} for i in range(v.size)],
        "total_volume": float(v.sum()), "bin_size": float(e[1] - e[0]),
        "poc": float((e[poc] + e[poc + 1]) / 2),
        "value_area_high": float(e[last + 1]), "value_area_low": float(e[first]),
        "value_area_volume": float(v[first:last + 1].sum()),
    }
