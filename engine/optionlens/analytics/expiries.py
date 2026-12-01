"""Which listed option expiries a chain covers, and the strike band of one expiry. Pure (docs/INTEGRATION.md §6
"Expiries").

- A scheduled chain (sweeps, closing snapshots, a symbol's on-demand refresh) covers the first `n` listed expiries
  and, for the symbols that get them (jobs/bridge_plan.deep_symbols), the standard monthly expiries listed within
  MONTHLY_HORIZON_DAYS: calendar.is_monthly_expiry, the third Friday or the trading day before when that Friday is a
  holiday (picked from what the source lists, so a holiday-shifted Thursday monthly is found as listed).
- One expiry fetched on demand gets a strike band widened with its time to expiry (band): ±max(base, BAND_SIGMAS ×
  σ√T) around spot, σ the ATM IV, so a LEAPS chain is not cut to the near-the-money strikes of a 25% band.
"""
from __future__ import annotations

import math
from datetime import date, timedelta
from typing import Iterable

from .calendar import TradingCalendar

MONTHLY_HORIZON_DAYS = 366
BASE_BAND = 0.25        # strikes within ±25% of spot: every chain's band (sweeps, bridge, on demand)
BAND_SIGMAS = 2.5       # one expiry on demand: at least ±2.5 standard deviations of the move to expiry
MAX_BAND = 0.9          # the band's lower edge stays above 0


def monthly_expiries(cal: TradingCalendar, today: date, horizon_days: int = MONTHLY_HORIZON_DAYS) -> list[date]:
    """The standard monthly expiry dates of `cal`'s market from `today` through today + `horizon_days`, ascending."""
    end = today + timedelta(days=horizon_days)
    out, d = [], date(today.year, today.month, 1)
    while d <= end:
        # the monthly is in days 14..21 of its month (third Friday, or the Thursday before it)
        m = next((x for x in (date(d.year, d.month, k) for k in range(14, 22)) if cal.is_monthly_expiry(x)), None)
        if m is not None and today <= m <= end:
            out.append(m)
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return out


def chain_expiries(listed: Iterable[date], today: date, n: int, cal: TradingCalendar | None = None,
                   horizon_days: int = MONTHLY_HORIZON_DAYS) -> list[date]:
    """Of the `listed` expiries, those a chain covers: the first `n` on/after `today`, plus (with `cal`, the
    underlying's calendar) every standard monthly within `horizon_days`. Ascending."""
    future = sorted({d for d in listed if d >= today})
    picks = set(future[:n])
    if cal is not None:
        end = today + timedelta(days=horizon_days)
        picks |= {d for d in future if d <= end and cal.is_monthly_expiry(d)}
    return sorted(picks)


def band(t_years: float, atm_iv: float | None, base: float = BASE_BAND) -> float:
    """Strike band (± fraction of spot) of one expiry `t_years` away: max(base, BAND_SIGMAS·σ·√T), at most MAX_BAND;
    `base` when the ATM IV is unknown."""
    if atm_iv is None or not atm_iv > 0 or not t_years > 0:
        return base
    return min(max(base, BAND_SIGMAS * atm_iv * math.sqrt(t_years)), MAX_BAND)
