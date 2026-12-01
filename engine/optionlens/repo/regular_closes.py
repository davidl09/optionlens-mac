"""The regular-session closes overnight quotes change against (analytics/overnight.py), per session: the stored daily
bars' closes, read at most once per TTL_S per session (a close stored later, e.g. by a late EOD, is found on the next
read; a miss is never kept all night), and the regular-hours prices observed for it (the closing snapshot's price,
Questrade's lastTradePriceTrHrs) where no bar is stored yet. Process memory; thread-safe."""
from __future__ import annotations

import threading
import time
from datetime import date
from typing import Callable, Mapping

from . import bars as bars_repo

TTL_S = 300.0


def _stored(day: date) -> dict[str, float]:
    return {s: float(b.close) for s, b in bars_repo.bars_on(day).items() if b.close}


class RegularCloses:
    def __init__(self, read: Callable[[date], Mapping[str, float]] = _stored,
                 clock: Callable[[], float] = time.monotonic):
        self._read, self._clock = read, clock
        self._lock = threading.Lock()
        self._bars: dict[date, tuple[float, dict[str, float]]] = {}
        self._noted: dict[date, dict[str, float]] = {}

    def clear(self) -> None:
        with self._lock:
            self._bars.clear()
            self._noted.clear()

    def stale(self, day: date) -> bool:
        got = self._bars.get(day)
        return got is None or self._clock() - got[0] > TTL_S

    def load(self, day: date) -> None:
        """Blocking: read the stored closes of `day` (older sessions are dropped)."""
        closes = dict(self._read(day))
        with self._lock:
            self._bars = {d: v for d, v in self._bars.items() if d >= day} | {day: (self._clock(), closes)}
            self._noted = {d: v for d, v in self._noted.items() if d >= day}

    def forget(self, day: date) -> None:
        """New bars of `day` were stored: read them on the next lookup."""
        with self._lock:
            self._bars.pop(day, None)

    def note(self, day: date, symbol: str, price: float | None) -> None:
        """A regular-hours price of `symbol` observed for session `day` (used where no bar is stored)."""
        if price and price > 0:
            with self._lock:
                self._noted.setdefault(day, {})[symbol] = float(price)

    def noted(self, day: date, symbol: str) -> float | None:
        """The regular-hours price observed for `symbol`'s session `day` (closing snapshot, lastTradePriceTrHrs), if
        any: no stored bar (the EOD bars, which may replace a stored bar, ask this)."""
        return self._noted.get(day, {}).get(symbol)

    def lookup(self, day: date, symbol: str, read: bool = True) -> float | None:
        """The close of `symbol`'s session `day` (stored bar, else an observed regular-hours price); with `read` the
        stored closes are (re)read first when stale (blocking)."""
        if read and self.stale(day):
            self.load(day)
        got = self._bars.get(day)
        return (got[1].get(symbol) if got else None) or self._noted.get(day, {}).get(symbol)


CLOSES = RegularCloses()
