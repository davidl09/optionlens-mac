"""SciPy's functions the engine uses, imported on first use: SciPy costs ~0.25 s to import (more on Windows), which
would otherwise delay every engine start. Not warmed in a background thread: its import holds the interpreter long
enough on Windows that the engine's first health check times out."""
from __future__ import annotations

from typing import Any, Callable

_ndtr: Callable[[Any], Any] | None = None


def ndtr(x: Any) -> Any:
    """The standard normal CDF (scipy.special.ndtr)."""
    global _ndtr
    if _ndtr is None:
        from scipy.special import ndtr as f
        _ndtr = f
    return _ndtr(x)


def nnls(A: Any, b: Any) -> Any:
    """Non-negative least squares (scipy.optimize.nnls)."""
    from scipy.optimize import nnls as f
    return f(A, b)
