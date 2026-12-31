"""option_flow: customer buys / sells per contract, recorded when a chain snapshot replaces the previous one
(repo/options.replace_option_latest), summed over a window when read (analytics/flow.py)."""
from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any

import numpy as np

from ..analytics import flow
from ..analytics.calendar import NY
from ._sql import insert_arrow, query

_pruned: date | None = None   # the last trade date pruning ran for (once per day)


def _ny_date(ts: datetime | None) -> date | None:
    return None if ts is None else ts.replace(tzinfo=ts.tzinfo or timezone.utc).astimezone(NY).date()   # naive = stored UTC


def record(cur: Any, symbol: str, prev: dict[str, dict], data: dict[str, list], fetched_at: datetime) -> int:
    """Within the chain write (`cur`): the customer flow of the new rows (`data`: option_latest columns osi, volume,
    last, bid, ask, quote_ts) since `prev` ({osi: the replaced row: volume, same_source, quote_ts, ts}), stored for
    each contract that traded. Returns rows stored."""
    global _pruned
    osis = data["osi"]
    if not osis:
        return 0
    today = _ny_date(fetched_at)
    days = [_ny_date(q) or today for q in data["quote_ts"]]
    old = [prev.get(o) for o in osis]
    prev_days = [None if o is None else _ny_date(o["quote_ts"] or o["ts"]) for o in old]
    same_day = [p == d for p, d in zip(prev_days, days)]
    num = lambda xs: np.array([np.nan if x is None else x for x in xs], dtype=float)  # noqa: E731
    buy, sell = flow.classify(
        prev_volume=num([None if o is None or not o["same_source"] else o["volume"] for o in old]),
        new_volume=num(data["volume"]), same_day=same_day, last=num(data["last"]), bid=num(data["bid"]),
        ask=num(data["ask"]))
    # the same day's earlier volume from another source is not comparable: nothing is counted for that contract
    other = np.array([o is not None and not o["same_source"] for o in old], dtype=bool) & np.array(same_day, dtype=bool)
    keep = np.flatnonzero(~other & (buy + sell > 0))
    n = insert_arrow(cur, "option_flow", {
        "trade_date": [days[i] for i in keep], "symbol": [symbol] * len(keep), "osi": [osis[i] for i in keep],
        "buy": buy[keep].tolist(), "sell": sell[keep].tolist()})
    if today is not None and _pruned != today:
        cur.execute("DELETE FROM option_flow WHERE trade_date < ?",
                    [date.fromordinal(today.toordinal() - flow.FLOW_KEEP_DAYS)])
        _pruned = today
    return n


def window(symbol: str, since: date, before: date | None = None) -> dict[str, tuple[float, float]]:
    """{osi: (customer buys, sells)} of `symbol` from `since` (trade dates), up to the day before `before`."""
    return {r["osi"]: (float(r["buy"]), float(r["sell"]))
            for r in query("""SELECT osi, sum(buy) AS buy, sum(sell) AS sell FROM option_flow
                              WHERE symbol = ? AND trade_date >= ? AND (?::DATE IS NULL OR trade_date < ?)
                              GROUP BY osi""", [symbol, since, before, before])}
