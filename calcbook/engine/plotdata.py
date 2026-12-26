"""Plot series that need the worksheet evaluator (tables, odesolve functions) instead of SymPy.

``engine_series`` returns [(label, xs, ys), ...] or None when the expression should take the
regular SymPy plotting path.
"""
from __future__ import annotations

from typing import Callable, Optional

import numpy as np
import pint
import sympy as sp

from .errors import EvaluationError
from .native import NativeFunction
from .parser import collect_variable_refs
from .units import ureg

MAX_TABLE_SERIES = 8


def _is_free(name: str, scope: dict) -> bool:
    value = scope.get(name)
    return value is None or isinstance(value, pint.Unit)


def _called(tree) -> set[str]:
    import ast
    return {n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)}


def _matrix_of(v):
    if isinstance(v, pint.Quantity) and isinstance(v.magnitude, sp.MatrixBase):
        return v.magnitude
    return v if isinstance(v, sp.MatrixBase) else None


def engine_series(expr: str, scope: dict, eval_node: Callable, parse_fn: Callable,
                  xmin: Optional[float], xmax: Optional[float], npts: int = 500):
    try:
        tree = parse_fn(expr)
    except Exception:
        return None
    called = _called(tree)
    natives = [scope[c] for c in called if isinstance(scope.get(c), NativeFunction)]
    # A name is a free (plot) variable when the worksheet does not define it. A bare unit symbol such as
    # `t` (tonne) is not a definition, and `t` is the usual time variable.
    free = {n for n in collect_variable_refs(tree) if _is_free(n, scope)}
    if isinstance(scope.get(expr.strip()), NativeFunction):          # plot(Y): the function over its domain
        natives = [scope[expr.strip()]]
        tree = parse_fn(f"{expr.strip()}({natives[0].params[0]})")
        free = {natives[0].params[0]}

    # -- a table (matrix): first column is x, the others are series ---------------------------------
    if not free and not natives:
        try:
            value = eval_node(tree, scope)
        except Exception:
            return None
        m = _matrix_of(value)
        if m is None:
            return None
        # Complex series plot as magnitude. The worksheet form plot(real(z))
        # / plot(imag(z)) is the documented way to see a component; plotting
        # both automatically would change the series count and surprise
        # callers that index into the returned list.
        raw = np.array([[complex(c) for c in row] for row in m.tolist()], dtype=complex)
        # np.iscomplexobj() is True for every array built with dtype=complex,
        # including purely real tables such as rkfixed output — taking abs()
        # there silently discards the sign of every negative value. Only
        # collapse to magnitude when a value is actually complex.
        if np.any(raw.imag != 0):
            data = np.abs(raw)
        else:
            data = raw.real.astype(float)
        if data.shape[1] == 1:
            return [("values", np.arange(data.shape[0], dtype=float), data[:, 0])]
        if data.shape[1] - 1 > MAX_TABLE_SERIES:
            raise EvaluationError(f"A table with {data.shape[1] - 1} series is too wide to plot "
                                  f"(limit {MAX_TABLE_SERIES}); plot a function of its columns instead")
        return [(f"col {j}", data[:, 0], data[:, j]) for j in range(1, data.shape[1])]

    # -- an expression of one free variable that calls an odesolve function --------------------------
    if natives and len(free) == 1:
        var = next(iter(free))
        lo, hi = xmin, xmax
        dom = next((n.domain for n in natives if n.domain), None)
        if dom is not None:
            lo = dom[0] if lo is None else lo
            hi = dom[1] if hi is None else hi
        lo = -10.0 if lo is None else lo
        hi = 10.0 if hi is None else hi
        xs = np.linspace(lo, hi, npts)
        rows = []
        for x in xs:
            sc = dict(scope)
            sc[var] = ureg.Quantity(float(x))
            v = eval_node(tree, sc)
            m = _matrix_of(v)
            if m is not None:
                # Keep the sign of real components; collapse to magnitude
                # only when the value is genuinely complex (as for fft data).
                row = []
                for c in m:
                    cc = complex(c)
                    row.append(abs(cc) if cc.imag != 0 else cc.real)
                rows.append(row)
            else:
                mv = v.magnitude if isinstance(v, pint.Quantity) else v
                cc = complex(mv)
                rows.append([abs(cc) if cc.imag != 0 else cc.real])
        ys = np.array(rows, dtype=float)
        if ys.shape[1] > MAX_TABLE_SERIES:
            raise EvaluationError(
                f"This function returns {ys.shape[1]} components; plotting more "
                f"than {MAX_TABLE_SERIES} series is not supported. Plot one "
                f"component at a time, e.g. plot(f(t)[0])."
            )
        labels: list[str] = next((n.labels for n in natives if n.labels), [])
        out = []
        for j in range(ys.shape[1]):
            label = labels[j] if ys.shape[1] > 1 and j < len(labels) else (expr if ys.shape[1] == 1 else f"{expr}[{j}]")
            out.append((label, xs, ys[:, j]))
        return out
    return None
