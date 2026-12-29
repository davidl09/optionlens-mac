"""AM- and PM-settled option roots of the cash indices. Pure.

SPX, NDX and RUT list some days twice: the standard monthly under the index's own root (AM-settled: it stops trading
the day before and settles on the expiry's opening prices) and a contract of the same strike under the PM root (SPXW,
NDXP, RUTW: settled at the close). They are different contracts with their own quotes, volume and open interest.
Chains store both, each under its own OSI root. Prices and IVs of a day are read from its PM contracts alone (`pm_only`,
services/context.dedupe_roots); open interest, volume and dealer gamma count both (services/context.all_roots)."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Iterable

from .calendar import NY, OPEN

# PM-settled roots of index weeklies: an option given only as (symbol, expiry, right, strike) gets this root.
PM_ROOTS = {"SPX": "SPXW", "NDX": "NDXP", "RUT": "RUTW"}
PREFERRED = frozenset({*PM_ROOTS.values(), "VIXW"})     # kept for prices when an AM root lists the same day


def root_of(osi: str) -> str:
    return osi[:-15]


def pm_code(osi: str) -> str | None:
    """The PM contract's code of an AM index contract (SPX270115C… -> SPXW270115C…), None for any other contract."""
    pm = PM_ROOTS.get(root_of(osi))
    return None if pm is None else pm + osi[-15:]


def am_settled(osi: str | None, expiry: date, at: datetime) -> bool:
    """Whether an AM-settled index contract has settled by `at` (the open of its expiry day): no position is left."""
    return osi is not None and root_of(osi) in PM_ROOTS and datetime.combine(expiry, OPEN, NY) <= at


def pm_only(contracts: Iterable[Any]) -> list[Any]:
    """`contracts` (with `osi` and `expiry`) without the AM contracts of the days that have PM ones."""
    rows = list(contracts)
    pm = {c.expiry for c in rows if root_of(c.osi) in PREFERRED}
    return [c for c in rows if c.expiry not in pm or root_of(c.osi) in PREFERRED] if pm else rows
