"""vol_forecasts: each symbol's fitted volatility forecast (services/vol_forecast.py) and the pooled priors."""
from __future__ import annotations

from datetime import date
from typing import Iterable, Sequence

from .. import db
from ._sql import dumps, insert_arrow, loads, now_utc, query


def upsert(rows: Iterable[dict]) -> int:
    """Insert or replace rows {symbol, asof, method, params, diagnostics, origins, loss, loss_hv30} (JSON-able)."""
    rows = list(rows)
    if not rows:
        return 0
    now = now_utc()
    data = {"symbol": [r["symbol"] for r in rows], "bar_date": [r["asof"] for r in rows], "fitted_at": [now] * len(rows),
            "method": [r["method"] for r in rows]}
    for k in ("params", "diagnostics", "origins", "loss", "loss_hv30"):
        data[k] = [dumps(r[k]) for r in rows]
    with db.write() as cur:
        return insert_arrow(cur, "vol_forecasts", data, "INSERT OR REPLACE")


def _row(r: dict) -> dict:
    return {**r, **{k: loads(r[k]) for k in ("params", "diagnostics", "origins", "loss", "loss_hv30")}}


def get_many(symbols: Sequence[str] | None = None, losses: bool = False) -> dict[str, dict]:
    """{symbol: row} (params, diagnostics decoded; origins / loss / loss_hv30 only with ``losses``)."""
    syms = None if symbols is None else list(symbols)
    extra = ", origins, loss, loss_hv30" if losses else ", NULL AS origins, NULL AS loss, NULL AS loss_hv30"
    return {r["symbol"]: _row(r) for r in query(
        f"""SELECT symbol, bar_date AS asof, fitted_at, method, params, diagnostics{extra} FROM vol_forecasts
            WHERE ?::VARCHAR[] IS NULL OR symbol IN (SELECT unnest(?::VARCHAR[]))""", [syms, syms])}


def get(symbol: str) -> dict | None:
    return get_many([symbol]).get(symbol)


def pooled() -> dict | None:
    rows = query("SELECT ratio, weight, n_symbols, fitted_at FROM vol_forecast_pooled WHERE id = 1")
    return rows[0] if rows else None


def set_pooled(ratio: float, weight: float, n_symbols: int) -> None:
    with db.write() as cur:
        cur.execute("INSERT OR REPLACE INTO vol_forecast_pooled VALUES (1, ?, ?, ?, ?)",
                    [ratio, weight, n_symbols, now_utc()])


def last_asof() -> date | None:
    rows = query("SELECT max(bar_date) AS d FROM vol_forecasts")
    return rows[0]["d"] if rows else None
