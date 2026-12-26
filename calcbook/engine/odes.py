"""ODE solvers: rkfixed, rkadapt, stiffr.

Worksheet syntax::

    D(t, y) : [y[1], -4*y[0]]           derivative function, returns dy/dt as a vector
    y0 : [1, 0]                         initial state
    S : rkfixed(y0, 0, 2, 200, D)       (y0, t0, t1, npoints, D)

A higher-order equation becomes a first-order system: for y'' = -4 y use
y[0] = y and y[1] = y'. A scalar equation still uses a vector:
``D(t, y) : -y[0]`` with ``y0 : [1]`` (or a plain number).

Result
------
An (npoints + 1) x (m + 1) matrix, as in Mathcad: column 0 is t (npoints equal
steps from t0 to t1, inclusive), columns 1..m are the state components.
``S[200, 1]`` is the first state at the final time. ``t1 < t0`` integrates backwards.

* rkfixed   classical fixed-step 4th-order Runge-Kutta, one step per output row.
* rkadapt   adaptive Runge-Kutta 4(5) (SciPy RK45, rtol 1e-8, atol 1e-10); values are
            reported at the npoints + 1 equally spaced times.
* stiffr    implicit Radau IIA (SciPy Radau, same tolerances) for stiff problems.

Limits of this version (also in the in-app help and CHANGES.md)
----------------------------------------------------------------
* The state, the time span and everything D(t, y) returns must be DIMENSIONLESS.
  Normalise units before the call (e.g. divide by a reference length and time).
* Differential-algebraic systems are not supported.
* Each D(t, y) call runs the worksheet evaluator (about 0.1 ms), so the number of
  calls is capped (``MAX_RHS_CALLS``, env ``CALCBOOK_MAX_ODE_CALLS``) and so is
  ``npoints`` (``MAX_POINTS``, env ``CALCBOOK_MAX_ODE_POINTS``).

SciPy is imported lazily: ``rkfixed`` does not need it.
"""
from __future__ import annotations

import os
from typing import Any, Callable

import numpy as np
import pint
import sympy as sp

from .errors import EvaluationError
from .units import ureg

RTOL = 1e-8
ATOL = 1e-10
MAX_POINTS = int(os.environ.get("CALCBOOK_MAX_ODE_POINTS", "100000"))
MAX_RHS_CALLS = int(os.environ.get("CALCBOOK_MAX_ODE_CALLS", "250000"))


def _num(q: Any, label: str) -> float:
    """A dimensionless scalar as a float; anything else is an explained error."""
    if isinstance(q, pint.Quantity):
        if isinstance(q.magnitude, sp.MatrixBase):
            raise EvaluationError(f"{label} must be a scalar, got a matrix")
        if not q.dimensionless:
            raise EvaluationError(
                f"{label} must be dimensionless (got {q.units}); ODE solvers do not support units yet, "
                f"so normalise units before calling")
        return float(q.m_as("dimensionless"))
    if isinstance(q, sp.MatrixBase):
        raise EvaluationError(f"{label} must be a scalar, got a matrix")
    return float(q)


def _state(y0: Any) -> np.ndarray:
    if isinstance(y0, pint.Quantity) and isinstance(y0.magnitude, sp.MatrixBase):
        if not y0.dimensionless:
            raise EvaluationError(
                f"The initial state must be dimensionless (got {y0.units}); ODE solvers do not "
                f"support units yet, so normalise units before calling")
        y0 = y0.m_as("dimensionless")
    if isinstance(y0, sp.MatrixBase):
        return np.array([float(v) for v in y0], dtype=float)
    return np.array([_num(y0, "The initial state")], dtype=float)


def _rhs(D: Any, m: int) -> Callable[[float, np.ndarray], np.ndarray]:
    if not callable(D) or not hasattr(D, "params"):
        raise EvaluationError("The last argument must be a function defined like  D(t, y) : [y[1], -4*y[0]]")
    calls = 0

    def f(t: float, y: np.ndarray) -> np.ndarray:
        nonlocal calls
        calls += 1
        if calls > MAX_RHS_CALLS:
            raise EvaluationError(
                f"D(t, y) was called more than {MAX_RHS_CALLS} times; reduce npoints or the time span")
        try:
            out = D(ureg.Quantity(float(t)), sp.Matrix([float(v) for v in y]))
        except OverflowError:
            raise EvaluationError(f"Numerical overflow evaluating D(t, y) at t = {float(t):.6g}: "
                                  f"the solution diverges") from None
        if isinstance(out, pint.Quantity) and isinstance(out.magnitude, sp.MatrixBase):
            if not out.dimensionless:
                raise EvaluationError(f"D(t, y) must be dimensionless (got {out.units})")
            out = out.m_as("dimensionless")
        if isinstance(out, sp.MatrixBase):
            vals = [float(v) for v in out]
        else:
            vals = [_num(out, "D(t, y)")]
        if len(vals) != m:
            raise EvaluationError(f"D(t, y) returned {len(vals)} value(s) but the initial state has {m}")
        return np.array(vals, dtype=float)

    return f


def _prepare(y0, t0, t1, n, D):
    y = _state(y0)
    t0, t1 = _num(t0, "t0"), _num(t1, "t1")
    npts = _num(n, "npoints")
    if npts != int(npts) or npts < 1:
        raise EvaluationError("npoints must be a whole number >= 1")
    npts = int(npts)
    if npts > MAX_POINTS:
        raise EvaluationError(f"npoints is limited to {MAX_POINTS} (set CALCBOOK_MAX_ODE_POINTS to change)")
    if t0 == t1:
        raise EvaluationError("t0 and t1 must differ")
    return y, t0, t1, npts, _rhs(D, y.size), np.linspace(t0, t1, npts + 1)


def _table(ts: np.ndarray, ys: np.ndarray) -> sp.Matrix:
    if not np.all(np.isfinite(ys)):
        bad = int(np.argmax(~np.all(np.isfinite(ys), axis=1)))
        raise EvaluationError(f"The solution became non-finite at t = {ts[bad]:.6g}")
    return sp.Matrix(np.column_stack([ts, ys]).tolist())


def rkfixed(y0, t0, t1, npoints, D):
    y, t0, t1, n, f, ts = _prepare(y0, t0, t1, npoints, D)
    h = (t1 - t0) / n
    ys = np.empty((n + 1, y.size))
    ys[0] = y
    for i in range(n):
        t = ts[i]
        k1 = f(t, y)
        k2 = f(t + h / 2, y + h / 2 * k1)
        k3 = f(t + h / 2, y + h / 2 * k2)
        k4 = f(t + h, y + h * k3)
        y = y + h / 6 * (k1 + 2 * k2 + 2 * k3 + k4)
        ys[i + 1] = y
    return _table(ts, ys)


def _scipy_ivp(method: str) -> Callable[..., sp.Matrix]:
    def solve(y0, t0, t1, npoints, D):
        try:
            from scipy.integrate import solve_ivp
        except ImportError:
            raise EvaluationError("This ODE solver needs SciPy (pip install scipy); rkfixed works without it") from None
        y, t0, t1, n, f, ts = _prepare(y0, t0, t1, npoints, D)
        sol = solve_ivp(f, (t0, t1), y, method=method, t_eval=ts, rtol=RTOL, atol=ATOL)
        if not sol.success:
            raise EvaluationError(f"ODE solver failed: {sol.message}")
        return _table(sol.t, sol.y.T)
    solve.__name__ = method.lower()
    return solve


rkadapt = _scipy_ivp("RK45")
stiffr = _scipy_ivp("Radau")

ODE_FUNCS: dict[str, Callable[..., sp.Matrix]] = {
    "rkfixed": rkfixed,
    "rkadapt": rkadapt,
    "stiffr": stiffr,
}
