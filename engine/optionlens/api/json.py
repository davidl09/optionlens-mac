"""JSON encoding for API responses: NaN/inf -> null, dates/datetimes -> ISO strings, numpy -> Python."""
from __future__ import annotations

import json
import math
from datetime import date, datetime
from typing import Any

import numpy as np
from starlette.responses import JSONResponse


def clean(v: Any) -> Any:
    """Recursively make a payload JSON-safe (NaN/inf -> None)."""
    t = type(v)   # exact types first: the common nodes of a large payload
    if t is float:
        return v if v - v == 0.0 else None   # NaN and ±inf: x - x is NaN
    if t is dict:
        return {k: clean(x) for k, x in v.items()}
    if t is list:
        return [clean(x) for x in v]
    if t is str or t is int or t is bool or v is None:
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {k: clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [clean(x) for x in v]
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, np.generic):
        return clean(v.item())
    if isinstance(v, np.ndarray):
        return clean(v.tolist())
    return v


def _default(v: Any) -> Any:
    """What the C encoder can't write itself: dates, numpy values (as clean() makes them)."""
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    if isinstance(v, np.generic):
        return v.item()
    if isinstance(v, np.ndarray):
        return v.tolist()
    raise TypeError(f"{type(v).__name__} is not JSON serializable")


def dumps(content: Any) -> str:
    """JSON text of a payload as clean() + json.dumps would write it. The C encoder walks the payload in one pass;
    only a payload with a NaN / inf (written as bare NaN / Infinity) is walked by clean() first."""
    s = json.dumps(content, allow_nan=True, separators=(",", ":"), default=_default)
    if "NaN" in s or "Infinity" in s:
        return json.dumps(clean(content), allow_nan=False, separators=(",", ":"))
    return s


class ApiJSON(JSONResponse):
    def render(self, content: Any) -> bytes:
        return dumps(content).encode()
