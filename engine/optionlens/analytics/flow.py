"""Customer option flow: who traded each contract, measured from successive chain snapshots, and the dealer side it
implies (gex sign model "flow").

Between two snapshots of a contract on one trade date, its day volume grew by `dv` contracts. They are split into
customer buys and sells by where the contract's last trade sits in its bid/ask (the quote of the new snapshot):
at the ask = customers bought, at the bid = customers sold, in between in proportion (a trade at the mid is half
each). A snapshot only shows the last trade, so a burst of trades between two snapshots is classified by its last
one: an estimate, sharper the more often a chain is fetched. A contract without a usable quote or last price is
not classified.

The dealer side: dealers take the other side of customer flow, so a contract customers net-bought over the recent
window (FLOW_WINDOW_DAYS) is dealer-short (−1) and one they net-sold dealer-long (+1), when the flow is one-sided
enough to mean something (MIN_CONTRACTS traded, the net at least MIN_SHARE of them); other contracts keep the naive
side (calls +1, puts −1). Pure.
"""
from __future__ import annotations

import numpy as np

FLOW_WINDOW_DAYS = 14      # customer flow of this many calendar days decides a contract's dealer side
FLOW_KEEP_DAYS = 21        # stored flow older than this is pruned
MIN_CONTRACTS = 50         # classified contracts (buys + sells) a contract needs in the window to be attributed ...
MIN_SHARE = 0.20           # ... and its net at least this share of them (else the naive side)


def classify(prev_volume, new_volume, same_day, last, bid, ask) -> tuple[np.ndarray, np.ndarray]:
    """(customer buys, customer sells) per contract of its volume since the previous snapshot. ``prev_volume``: the
    previous snapshot's day volume (NaN: none); ``same_day``: the previous snapshot is of the same trade date (else
    the new day volume is all new); ``last``, ``bid``, ``ask``: the new snapshot's. Unclassifiable rows: 0, 0."""
    pv, nv = np.asarray(prev_volume, dtype=float), np.asarray(new_volume, dtype=float)
    last, bid, ask = (np.asarray(x, dtype=float) for x in (last, bid, ask))
    same = np.asarray(same_day, dtype=bool)
    with np.errstate(invalid="ignore"):
        dv = np.where(same & np.isfinite(pv), nv - pv, nv)
        dv = np.where(np.isfinite(dv) & (dv > 0), dv, 0.0)
        quoted = np.isfinite(last) & (last > 0) & np.isfinite(bid) & np.isfinite(ask) & (bid >= 0) & (ask > bid)
        f = np.clip((last - bid) / np.where(quoted, ask - bid, 1.0), 0.0, 1.0)
    buy = np.where(quoted, dv * f, 0.0)
    sell = np.where(quoted, dv * (1.0 - f), 0.0)
    return buy, sell


def dealer_side(buy, sell, is_call) -> np.ndarray:
    """Per contract: −1 dealers short (customers net bought), +1 long (net sold) where the window's flow is
    attributable (module docstring), else the naive side. ``buy`` / ``sell``: the window's customer contracts
    (NaN = no flow recorded)."""
    net = np.nan_to_num(np.asarray(buy, dtype=float)) - np.nan_to_num(np.asarray(sell, dtype=float))
    naive = np.where(np.asarray(is_call, dtype=bool), 1.0, -1.0)
    return np.where(attributed(buy, sell), -np.sign(net), naive)


def attributed(buy, sell) -> np.ndarray:
    """Per contract: its dealer side comes from measured flow (not the naive fallback)."""
    b, s = np.nan_to_num(np.asarray(buy, dtype=float)), np.nan_to_num(np.asarray(sell, dtype=float))
    total, net = b + s, b - s
    return (total >= MIN_CONTRACTS) & (np.abs(net) >= MIN_SHARE * total) & (net != 0)
