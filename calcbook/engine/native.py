"""Functions implemented in Python that live in the worksheet scope (e.g. an odesolve solution)."""
from __future__ import annotations

from typing import Any, Callable, Optional


class NativeFunction:
    """A callable worksheet value: ``Y : odesolve(t, 2)`` then ``Y(1.5)``.

    `domain` is the interval it is defined on (used as the default plot range), `labels` names the
    components of a vector result, and `table_fn(n)` returns an (n+1) x (1+m) table of t and the
    components for plotting and export.
    """

    def __init__(self, name: str, fn: Callable[..., Any], params: tuple[str, ...] = ("t",),
                 domain: Optional[tuple[float, float]] = None, labels: Optional[list[str]] = None,
                 table_fn: Optional[Callable[[int], Any]] = None, description: str = ""):
        self.name = name
        self.params = list(params)
        self.domain = domain
        self.labels = labels or []
        self._fn = fn
        self._table_fn = table_fn
        self.description = description

    def __call__(self, *args):
        return self._fn(*args)

    def table(self, n: int = 200):
        if self._table_fn is None:
            raise ValueError(f"{self.name} has no table")
        return self._table_fn(n)

    def display(self) -> dict:
        text = self.description or f"{self.name}({', '.join(self.params)})"
        latex = r"\text{" + text.replace("_", r"\_").replace("%", r"\%") + "}"
        return {"value": None, "unit": "", "display": text, "latex": latex}

    def __str__(self) -> str:
        return self.description or f"{self.name}({', '.join(self.params)})"
