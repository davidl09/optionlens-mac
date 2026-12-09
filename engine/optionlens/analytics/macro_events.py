"""US macro event calendar: FOMC statements (14:00 ET) and CPI releases (08:30 ET). Pure data, no I/O.

Index and ETF symbols get these as their scheduled vol events (services/symbol_gex.py "event mode"); single stocks
keep their earnings. Update once a year: add the next year's dates to FOMC_STATEMENTS / CPI_RELEASES and move the
retrieval notes below.

Sources
- FOMC: https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm, retrieved 2026-12-09 ("Last Update:
  December 09, 2026"). The statement is released at 14:00 ET on the last day of each two-day meeting; dates beyond
  the next meeting are tentative until confirmed at the meeting before them. The 2027 October 26-27 meeting is also
  marked "Monetary Policy Strategy Meeting".
- CPI: the BLS release schedule, https://www.bls.gov/schedule/news_release/cpi.htm (08:30 ET releases). bls.gov
  refuses automated retrieval. 2027: taken on 2026-12-09 from that schedule and BLS's "Schedule of Selected Releases
  2027" (https://www.bls.gov/schedule/2027/home.htm) as shown by a web search of those pages, and cross-checked against
  independent release calendars, which agree; earlier projected dates (e.g. Feb 10, Oct 13) were superseded by the
  official schedule. The 2026 dates are the published 2026 schedule as known at build time (Jan 2026 CPI moved to
  Feb 13 after the early-2026 funding lapse; Dec 10 re-checked on 2026-12-09) and stay `confirmed=False`.
  `coverage()` tells callers how far each series reaches.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time

from .calendar import NY

FOMC_URL = "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm"
CPI_URL = "https://www.bls.gov/schedule/news_release/cpi.htm"
FOMC_TIME = time(14, 0)
CPI_TIME = time(8, 30)

FOMC_STATEMENTS: dict[int, tuple[date, ...]] = {
    2026: (date(2026, 1, 28), date(2026, 3, 18), date(2026, 4, 29), date(2026, 6, 17), date(2026, 7, 29),
           date(2026, 9, 16), date(2026, 10, 28), date(2026, 12, 9)),
    2027: (date(2027, 1, 27), date(2027, 3, 17), date(2027, 4, 28), date(2027, 6, 9), date(2027, 7, 28),
           date(2027, 9, 15), date(2027, 10, 27), date(2027, 11, 17)),
}
CPI_RELEASES: dict[int, tuple[date, ...]] = {
    2026: (date(2026, 1, 13), date(2026, 2, 13), date(2026, 3, 11), date(2026, 4, 10), date(2026, 5, 12),
           date(2026, 6, 10), date(2026, 7, 14), date(2026, 8, 12), date(2026, 9, 11), date(2026, 10, 14),
           date(2026, 11, 10), date(2026, 12, 10)),
    # 2027 (reference month in comments): Dec 2026 … Nov 2027 CPI
    2027: (date(2027, 1, 13), date(2027, 2, 11), date(2027, 3, 10), date(2027, 4, 13), date(2027, 5, 12),
           date(2027, 6, 10), date(2027, 7, 14), date(2027, 8, 11), date(2027, 9, 14), date(2027, 10, 14),
           date(2027, 11, 10), date(2027, 12, 10)),
}
CPI_CONFIRMED = {2026: False, 2027: True}   # per year: checked against the BLS schedule (module docstring)


@dataclass(frozen=True)
class MacroEvent:
    kind: str              # "fomc" | "cpi"
    at: datetime           # aware, America/New_York
    name: str
    source: str            # the official schedule's URL
    confirmed: bool        # read from that schedule at build time

    @property
    def day(self) -> date:
        return self.at.date()


def _all() -> list[MacroEvent]:
    fomc = [MacroEvent("fomc", datetime.combine(d, FOMC_TIME, NY), "FOMC statement", FOMC_URL, True)
            for ds in FOMC_STATEMENTS.values() for d in ds]
    cpi = [MacroEvent("cpi", datetime.combine(d, CPI_TIME, NY), "CPI release", CPI_URL, CPI_CONFIRMED.get(year, False))
           for year, ds in CPI_RELEASES.items() for d in ds]
    return sorted(fomc + cpi, key=lambda e: e.at)


EVENTS: tuple[MacroEvent, ...] = tuple(_all())


def between(start: date, end: date) -> list[MacroEvent]:
    """The events on days in [start, end], in time order."""
    return [e for e in EVENTS if start <= e.day <= end]


def next_after(now: datetime, until: datetime | None = None) -> MacroEvent | None:
    """The first event strictly after ``now`` (and at or before ``until``), else None."""
    return next((e for e in EVENTS if e.at > now and (until is None or e.at <= until)), None)


def coverage() -> dict[str, date]:
    """The last day each series is known through (Dec 31 of its last listed year)."""
    return {"fomc": date(max(FOMC_STATEMENTS), 12, 31), "cpi": date(max(CPI_RELEASES), 12, 31)}
