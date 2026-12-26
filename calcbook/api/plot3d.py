"""3-D plots: parametric curves (kind="line3d") and surfaces mixed into one 3-D axes.

Moved out of app.py so every plot kind shares one dispatch path,
plotkinds.render_kind(). Like vectorplots, this module imports plotkinds, so
plotkinds imports it lazily.
"""
from __future__ import annotations

import io

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pint
import sympy as sp

from ..engine.evaluator import _eval_node, _parse_expression
from ..engine.parser import collect_variable_refs
from ..engine.units import ureg
from .plotkinds import PlotError, _as_opt_float, current_format, data_url, save_kwargs


def _as_3col(arr):
    """Return an N×3 float array if *arr* can be read as a 3D curve or point.

    Accepted shapes:
      (N, 3)        → N-point curve, unchanged
      (3, N)        → transposed to (N, 3); a 3×1 column vector therefore
                      becomes a single 3D point
      (1, 3), (3,)  → single 3D point
    Anything else returns None.
    """
    if arr is None:
        return None
    if arr.ndim == 2 and arr.shape[1] == 3:
        return arr
    if arr.ndim == 2 and arr.shape[0] == 3:
        return arr.T
    if arr.ndim == 1 and arr.size == 3:
        return arr.reshape(1, 3)
    if arr.ndim == 2 and arr.size == 3:
        return arr.reshape(1, 3)
    return None


def _classify_one_plot_expr(e_str: str, scope: dict,
                            xmin: float = 0.0, xmax: float = 1.0,
                            samples: int = 200):
    """Classify one expression: 'line3d', 'surface', or '2d'.

    A 3-element vector (``v : [1, 2, 3]``) or an N×3 / 3×N matrix is
    classified as 'line3d'.  A parametric 3-vector of one free variable,
    e.g. ``[cos(t), sin(t), t]``, is sampled over [xmin, xmax] into an
    N×3 matrix and classified as 'line3d' — this is what the demo's
    ``[cos(x), sin(x), x]`` intends.
    """

    # 1. Direct variable lookup (named variable in scope).
    val = scope.get(e_str.strip())
    if isinstance(val, pint.Quantity):
        val = val.magnitude
    if hasattr(val, "tolist"):
        try:
            arr = np.array(val.tolist(), dtype=float)
        except (TypeError, ValueError):
            arr = None
        result = _as_3col(arr)
        if result is not None:
            return ("line3d", result)
        if arr is not None:
            return ("2d", None)

    # 2. Evaluable expression (matrix literal, function call).
    try:
        tree = _parse_expression(e_str)
        value = _eval_node(tree, scope)
        if isinstance(value, pint.Quantity):
            value = value.magnitude
        if hasattr(value, "tolist"):
            arr = np.array(value.tolist(), dtype=float)
            result = _as_3col(arr)
            if result is not None:
                return ("line3d", result)
    except Exception:
        pass

    # 2b. Parametric 3-vector of one free variable: `[f1(t), f2(t), f3(t)]`.
    #     The demo and the help text both intend this form; without it the
    #     matrix-only check rejects a perfectly sensible helix.
    try:
        tree = _parse_expression(e_str)
        refs = {r for r in collect_variable_refs(tree)
                if r not in scope or isinstance(scope.get(r), pint.Unit)}
        if len(refs) == 1:
            t = next(iter(refs))
            ts = np.linspace(xmin, xmax, samples)
            rows = []
            for tv in ts:
                local = dict(scope)
                local[t] = ureg.Quantity(float(tv))
                v = _eval_node(tree, local)
                if isinstance(v, pint.Quantity):
                    v = v.magnitude
                # Expect a 3-element column vector: Matrix([f1, f2, f3]).
                if hasattr(v, "tolist"):
                    try:
                        flat = np.array(v.tolist(), dtype=float).ravel()
                    except (TypeError, ValueError):
                        rows = []
                        break
                    if flat.size == 3:
                        rows.append(flat)
                    else:
                        rows = []
                        break
                else:
                    rows = []
                    break
            if rows:
                return ("line3d", np.array(rows, dtype=float))
    except Exception:
        pass

    # 3. Two free variables → surface.
    try:
        refs = collect_variable_refs(_parse_expression(e_str))
        free = {r for r in refs
                if r not in scope or isinstance(scope.get(r), pint.Unit)}
    except Exception:
        free = set()
    if len(free) == 2:
        return ("surface", None)

    return ("2d", None)


def _try_combine_as_3vector(expressions, scope, xmin, xmax, samples):
    """Combine three scalar expressions of one shared free variable into
    an N×3 parametric curve.  Returns the array, or None if not applicable.

    This is what makes ``plot(cos(t), sin(t), t, kind="line3d")`` work: the
    three expressions are sampled together over [xmin, xmax].
    """
    try:
        trees = [_parse_expression(e) for e in expressions]
        free_list = []
        for tree in trees:
            refs = {r for r in collect_variable_refs(tree)
                    if r not in scope or isinstance(scope.get(r), pint.Unit)}
            free_list.append(refs)
        if not all(len(f) == 1 for f in free_list):
            return None
        vars_set = [next(iter(f)) for f in free_list]
        if len(set(vars_set)) != 1:
            return None
        t = vars_set[0]
        ts = np.linspace(xmin, xmax, samples)
        rows = []
        for tv in ts:
            local = dict(scope)
            local[t] = ureg.Quantity(float(tv))
            vals = []
            for tree in trees:
                v = _eval_node(tree, local)
                if isinstance(v, pint.Quantity):
                    v = v.magnitude
                try:
                    vals.append(float(v))
                except (TypeError, ValueError):
                    return None
            rows.append(vals)
        if rows:
            return np.array(rows, dtype=float)
    except Exception:
        return None
    return None


def _classify_plot_expressions(expressions, scope, xmin=0.0, xmax=1.0, samples=200):
    # If exactly three expressions share one free variable, combine them
    # into a single parametric 3-vector (helix, spiral, …).
    if len(expressions) == 3:
        combined = _try_combine_as_3vector(
            expressions, scope, xmin, xmax, samples)
        if combined is not None:
            return [("line3d", ", ".join(expressions), combined)]
    out = []
    for e in expressions:
        kind, data = _classify_one_plot_expr(
            e, scope, xmin=xmin, xmax=xmax, samples=samples)
        out.append((kind, e, data))
    return out


def _surface_grid(e_str, scope, xmin, xmax, ymin, ymax, sp, np):
    """Sample z = f(x, y) on a 60×60 grid and return (X, Y, Z) as numpy arrays."""
    import re
    from sympy.parsing.sympy_parser import parse_expr

    local_dict = {
        "sin": sp.sin, "cos": sp.cos, "tan": sp.tan,
        "exp": sp.exp, "log": sp.log, "sqrt": sp.sqrt,
    }
    for s in ("E", "I", "N", "O", "Q", "S"):
        local_dict[s] = sp.Symbol(s)

    expr_str = e_str.replace("^", "**")

    # User functions
    for fname, func in scope.items():
        if hasattr(func, "raw_str") and hasattr(func, "params"):
            pattern = re.compile(r"\b" + fname + r"\((.*?)\)")
            def repl(m, _f=func):
                res = _f.raw_str.replace("^", "**")
                for p, a in zip(_f.params, [x.strip() for x in m.group(1).split(",")]):
                    res = re.sub(r"\b" + p + r"\b", f"({a})", res)
                return f"({res})"
            expr_str = pattern.sub(repl, expr_str)

    # Scalar variables
    for var_name, val in scope.items():
        if isinstance(val, pint.Quantity) and not isinstance(val.magnitude, sp.MatrixBase):
            expr_str = re.sub(r"\b" + var_name + r"\b", str(val.magnitude), expr_str)
        elif isinstance(val, (int, float)):
            expr_str = re.sub(r"\b" + var_name + r"\b", str(val), expr_str)

    expr = parse_expr(expr_str, local_dict=local_dict)
    syms = sorted(expr.free_symbols, key=str)
    if len(syms) != 2:
        raise ValueError(
            f"Surface expression '{e_str}' must have exactly two free "
            f"variables; found {len(syms)}"
        )
    xs, ys = syms
    f = sp.lambdify((xs, ys), expr, "numpy")
    X, Y = np.meshgrid(np.linspace(xmin, xmax, 60), np.linspace(ymin, ymax, 60))
    with np.errstate(divide="ignore", invalid="ignore"):
        Z = f(X, Y)
    Z = np.asarray(Z, dtype=float)
    if np.iscomplexobj(Z):
        Z = np.real(Z)
    return X, Y, Z


def _render_3d_plot(plan, scope, kwargs):
    """Render 3D polylines and/or surfaces on a single axes."""
    fig = None
    try:
        xmin = kwargs.get("xmin", -10.0)
        xmax = kwargs.get("xmax", 10.0)
        ymin = kwargs.get("ymin", xmin)
        ymax = kwargs.get("ymax", xmax)
        zmin = _as_opt_float(kwargs.get("zmin"))
        zmax = _as_opt_float(kwargs.get("zmax"))

        colours = ["#1d4ed8", "#b91c1c", "#047857", "#f59e0b", "#7c3aed", "#0f766e"]

        fig = plt.figure(figsize=(7, 5.5), dpi=150)
        ax = fig.add_subplot(111, projection="3d")

        n_lines = 0
        n_surfaces = 0
        last_surf = None

        for kind, e_str, data in plan:
            colour = colours[(n_lines + n_surfaces) % len(colours)]
            if kind == "line3d":
                ax.plot(data[:, 0], data[:, 1], data[:, 2],
                        color=colour, linewidth=2, label=e_str)
                n_lines += 1
            elif kind == "surface":
                X, Y, Z = _surface_grid(e_str, scope, xmin, xmax, ymin, ymax, sp, np)
                last_surf = ax.plot_surface(X, Y, Z, cmap="viridis", alpha=0.85,
                                            linewidth=0, antialiased=True)
                n_surfaces += 1

        ax.set_xlabel(kwargs.get("xlabel", "x"))
        ax.set_ylabel(kwargs.get("ylabel", "y"))
        ax.set_zlabel(kwargs.get("zlabel", "z"))
        if kwargs.get("title"):
            ax.set_title(kwargs["title"], fontsize=10, pad=10)
        if zmin is not None and zmax is not None:
            ax.set_zlim(zmin, zmax)
        ax.grid(True, color="#a3b8a3", linestyle="--", alpha=0.6)
        if n_lines > 0:
            ax.legend(loc="upper left", fontsize=8)
        if n_surfaces == 1 and n_lines == 0 and last_surf is not None:
            try:
                fig.colorbar(last_surf, ax=ax, shrink=0.6, aspect=12)
            except Exception:
                pass
        try:
            fig.tight_layout()
        except Exception:
            pass

        fmt = current_format()
        buf = io.BytesIO()
        fig.savefig(buf, format=fmt, bbox_inches="tight", transparent=False, **save_kwargs(fmt))
        return {"status": "ok", "image": data_url(buf.getvalue(), fmt)}
    finally:
        if fig is not None:
            plt.close(fig)


def render_line3d(request: dict, scope: dict, *, eval_node, parse_fn) -> dict:
    """kind="line3d": every expression must evaluate to an N x 3 matrix (or a 3-vector of one
    free variable); surfaces may be mixed in by the classifier."""
    options = dict(request.get("options") or {})
    expressions = list(request.get("exprs") or [])
    xmin = float(options.get("xmin", 0.0))
    xmax = float(options.get("xmax", 1.0))
    plan = _classify_plot_expressions(expressions, scope, xmin=xmin, xmax=xmax, samples=200)
    invalid = [expression for plot_kind, expression, _ in plan if plot_kind != "line3d"]
    if invalid:
        raise PlotError(
            "line3d",
            "Every line3d expression must evaluate to an N x 3 matrix. "
            f"Invalid expressions: {', '.join(invalid)}",
        )
    return _render_3d_plot(plan, scope, options)
