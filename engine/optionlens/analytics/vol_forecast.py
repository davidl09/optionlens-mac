"""The volatility forecast behind EV (forecast): the expected average variance from now to a horizon T.

A VolForecast is what the pricing model's forecast distribution (pricing.hv_distribution) asks for the volatility of
each position's horizon. ``VolForecast.trailing(hv30)`` is the trailing 30-day realized vol at every horizon.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

HV30 = "hv30"


@dataclass(frozen=True)
class VolForecast:
    method: str
    hv30: float | None = None

    @classmethod
    def trailing(cls, hv30: float | None) -> "VolForecast":
        """HV30 at every horizon."""
        return cls(HV30, hv30)

    def variance(self, T, iv) -> np.ndarray:
        """Annualised expected average variance to each horizon T (years), given the ATM IV of that horizon
        (ex-event; NaN where unknown). NaN where the forecast cannot be made."""
        T = np.asarray(T, dtype=float)
        v = np.nan if self.hv30 is None else self.hv30 * self.hv30
        return np.full(T.shape, v)
