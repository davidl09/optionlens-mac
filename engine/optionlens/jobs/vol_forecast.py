"""Volatility forecast job (services/vol_forecast.py): `vol_forecast` refits every served symbol's forecast after
the end-of-day job (its bars and IV30 are final), stores the universe's pooled priors, and drops the cached chains
so screeners and the calculator pick the new fits up."""
from __future__ import annotations

import asyncio

from ..services import context, vol_forecast


async def nightly() -> str:
    out = await asyncio.to_thread(vol_forecast.fit_universe)
    context.invalidate()
    methods = ", ".join(f"{k} {v}" for k, v in sorted(out["methods"].items())) or "none"
    pooled = out["pooled"]
    pool = f"; pooled ratio {pooled['ratio']:.2f}, w {pooled['weight']:.2f}" if pooled else ""
    return f"fitted {out['fitted']} symbols in {out['seconds']:.1f}s ({methods}){pool}"
