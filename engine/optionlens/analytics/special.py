"""SciPy's functions the engine uses, imported on first use: SciPy costs ~0.25 s to import, which would otherwise
delay every engine start (api/app.py warms it in the background once the server is up)."""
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


def warm() -> None:
    """Import SciPy's modules now (a background thread at startup), so no request waits for them."""
    from scipy.optimize import nnls  # noqa: F401
    from scipy.special import ndtr as f  # noqa: F401
