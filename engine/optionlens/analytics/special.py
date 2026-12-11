"""SciPy's functions the engine uses, in one place. Imported at engine start: importing SciPy on first use instead
(~0.25 s off the start on macOS / Linux) made the first calculation wait seconds on Windows, past its callers'
timeouts."""
from __future__ import annotations

from scipy.optimize import nnls
from scipy.special import ndtr

__all__ = ["ndtr", "nnls"]
