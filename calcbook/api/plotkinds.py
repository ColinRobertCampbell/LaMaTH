"""Non-xy plot kinds (polar, contour, surface, vector, quiver, streamline) and the fit overlay.

This module is imported by ``calcbook.api.app``. The two helpers it exports,
``_grid_legend_flags`` and ``PlotError``, are also consumed by the 2-D
SymPy rendering path in ``app.py``.
"""
from __future__ import annotations

import base64
import contextvars
import io
from typing import Any, Optional

import matplotlib
# Agg is idempotent; setting it here keeps headless imports safe when this
# module is exercised without app.py's top-of-file backend setup (e.g. tests).
matplotlib.use("Agg")
matplotlib.rcParams["svg.hashsalt"] = "lamath"  # reproducible SVG element ids
import matplotlib.pyplot as plt
import numpy as np
import pint

from ..engine.parser import collect_variable_refs
from ..engine.units import ureg


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_COLOURS = [
    "#1d4ed8",  # blue
    "#b91c1c",  # red
    "#047857",  # green
    "#f59e0b",  # amber
    "#7c3aed",  # violet
    "#0f766e",  # teal
    "#be185d",  # pink
    "#4d7c0f",  # olive
]

DPI = 150
FIG_WIDTH_IN = 6.0

HEIGHTS = {
    "polar":   4.5,
    "contour": 4.5,
    "surface": 5.0,
}

KINDS = ("xy", "polar", "contour", "surface", "line3d", "vector", "quiver", "streamline")


# ---------------------------------------------------------------------------
# Output format (png by default; the export endpoint selects svg / pdf)
# ---------------------------------------------------------------------------
OUTPUT_FORMATS = ("png", "svg", "pdf")
_MIME = {"png": "image/png", "svg": "image/svg+xml", "pdf": "application/pdf"}
OUTPUT_FORMAT: contextvars.ContextVar[str] = contextvars.ContextVar(
    "plot_output_format", default="svg"
)


def current_format() -> str:
    return OUTPUT_FORMAT.get()


def mime_for(fmt: str) -> str:
    return _MIME[fmt]


def save_kwargs(fmt: str | None = None) -> dict:
    """savefig metadata that keeps output deterministic (no timestamps / versions)."""
    fmt = fmt or current_format()
    if fmt == "svg":
        return {"metadata": {"Date": None}}
    if fmt == "pdf":
        return {"metadata": {"Creator": "LaMaTH", "Producer": "LaMaTH", "CreationDate": None}}
    return {"metadata": {"Software": None}}


def data_url(raw: bytes, fmt: str | None = None) -> str:
    fmt = fmt or current_format()
    return f"data:{_MIME[fmt]};base64," + base64.b64encode(raw).decode("ascii")


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------
class PlotError(Exception):
    """A plot-rendering error with a ``kind`` and optional ``hint``."""

    def __init__(self, kind: str, message: str, hint: Optional[str] = None):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.hint = hint

    def to_response(self) -> dict:
        out = {"status": "error", "kind": self.kind, "error": self.message}
        if self.hint:
            out["hint"] = self.hint
        return out


# ---------------------------------------------------------------------------
# Option parsing helpers
# ---------------------------------------------------------------------------
def _opt(options: dict, key: str, default=None):
    v = options.get(key, default)
    return default if v is None else v


def _as_int(v, default: int) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _as_float(v, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def _as_opt_float(v) -> Optional[float]:
    if v is None:
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _bound(options: dict, key: str, default: float) -> float:
    """A numeric option, or the default only when it is absent or not a number (0 is valid)."""
    v = _as_opt_float(_opt(options, key, None))
    return default if v is None else v


def _as_bool(v) -> bool:
    if isinstance(v, bool):
        return v
    if v is None:
        return False
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _validate_samples(v) -> int:
    n = _as_int(v, 120)
    if n < 16 or n > 400:
        raise PlotError(
            "samples",
            f"samples={n} is out of range; it must be between 16 and 400.",
        )
    return n


def _grid_legend_flags(
    options: dict, n_series: int, has_fit: bool, kind: str
) -> tuple[bool, bool]:
    """Resolve the grid/legend toggles. ``auto`` picks per-kind defaults."""
    grid_opt = str(_opt(options, "grid", "auto")).strip().lower()
    legend_opt = str(_opt(options, "legend", "auto")).strip().lower()

    if grid_opt == "auto":
        show_grid = True
    else:
        show_grid = _as_bool(grid_opt)

    if legend_opt == "auto":
        show_legend = (n_series > 1) or has_fit
    else:
        show_legend = _as_bool(legend_opt)

    return show_grid, show_legend


def _validate_nlevels(v) -> int:
    n = _as_int(v, 12)
    if n < 2 or n > 64:
        raise PlotError(
            "nlevels",
            f"nlevels={n} is out of range; it must be between 2 and 64.",
            hint="Set nlevels= to a value in 2..64.",
        )
    return n


def _validate_cmap(v) -> str:
    name = str(_opt({"cmap": v}, "cmap", "viridis")).strip() or "viridis"
    try:
        matplotlib.colormaps[name]  # KeyError if unknown
    except KeyError:
        raise PlotError(
            "cmap",
            f"Unknown colormap {name!r}.",
            hint='Use a name from matplotlib.colormaps, e.g. cmap="viridis".',
        )
    return name


def _free_names(tree, scope: dict) -> set:
    return {n for n in collect_variable_refs(tree)
            if scope.get(n) is None or isinstance(scope.get(n), pint.Unit)}


def _resolve_vars(
    expr_text: str, options: dict, parse_fn, kind: str,
    scope: Optional[dict] = None,
) -> tuple[str, str]:
    explicit = _opt(options, "vars", None)
    if explicit:
        names = [s.strip() for s in str(explicit).split(",") if s.strip()]
        if len(names) != 2:
            raise PlotError(
                kind,
                f'vars= must name exactly two variables; got {len(names)} in {explicit!r}.',
            )
        return names[0], names[1]
    try:
        tree = parse_fn(expr_text)
    except Exception as exc:
        raise PlotError(kind, f"Could not parse the expression: {exc}") from exc
    free = sorted(_free_names(tree, scope) if scope is not None else collect_variable_refs(tree))
    if len(free) != 2:
        raise PlotError(
            kind,
            f"Could not infer vars: {expr_text!r} has free variables {free}. "
            f'Specify vars="a,b" explicitly.',
        )
    return free[0], free[1]


# ---------------------------------------------------------------------------
# Numeric sampler
# ---------------------------------------------------------------------------
def sample_field(
    expr_text: str, var_names: list[str], axes: list[tuple],
    scope: dict, eval_node, parse_fn, *, kind: str = "field"
):
    text = (expr_text or "").strip()
    if not text:
        raise PlotError(kind, "The plot expression is empty.")

    try:
        tree = parse_fn(text)
    except Exception as exc:
        raise PlotError(kind, f"Could not parse the expression: {exc}") from exc

    free = _free_names(tree, scope)
    want = set(var_names)
    if free != want:
        raise PlotError(
            kind,
            f"The expression's free variables {sorted(free)} do not match "
            f"vars={sorted(want)}.",
        )

    grids = np.meshgrid(
        *[np.linspace(float(lo), float(hi), int(n)) for (_, lo, hi, n) in axes],
        indexing="ij",
    )
    shape = grids[0].shape
    out = np.empty(shape, dtype=float)
    unit: Optional[pint.Unit] = None

    for idx in np.ndindex(shape):
        local = dict(scope)
        for k, (name, _, _, _) in enumerate(axes):
            local[name] = ureg.Quantity(float(grids[k][idx]))
        try:
            v = eval_node(tree, local)
        except Exception as exc:
            raise PlotError(
                kind,
                f"Evaluation failed at grid point {idx}: {exc}",
            ) from exc
        if isinstance(v, pint.Quantity):
            if not v.dimensionless and unit is not None and unit != v.units:
                raise PlotError(
                    kind,
                    f"Inconsistent units across the grid for {text!r}: "
                    f"{unit} vs {v.units}.",
                )
            if not v.dimensionless:
                unit = v.units
            out[idx] = float(v.magnitude)
        else:
            out[idx] = float(v)
    return out, unit


# ---------------------------------------------------------------------------
# Figure helpers
# ---------------------------------------------------------------------------
def _save_figure(fig) -> bytes:
    buf = io.BytesIO()
    try:
        fig.savefig(buf, format=current_format(), dpi=DPI, **save_kwargs())
    finally:
        plt.close(fig)
    return buf.getvalue()


def _to_response(
    kind: str, png: bytes, *, caption: str | None = None,
    fit: dict | None = None, warnings: list[str] | None = None,
) -> dict:
    out: dict[str, Any] = {
        "status": "ok",
        "kind": kind,
        "image": data_url(png),
    }
    if caption:
        out["caption"] = caption
    if fit:
        out["fit"] = fit
    if warnings:
        out["warnings"] = warnings
    return out


def _format_unit(unit) -> str:
    return f"[{unit:~P}]" if unit is not None else ""


# ---------------------------------------------------------------------------
# Polar
# ---------------------------------------------------------------------------
def _render_polar(request: dict, scope: dict, eval_node, parse_fn) -> dict:
    exprs = request.get("exprs") or []
    if len(exprs) != 1:
        raise PlotError("polar", "Polar plots take exactly one expression.")
    expr = exprs[0].strip()
    options = request.get("options") or {}

    deg = _as_bool(_opt(options, "deg", "false"))
    lo = _as_opt_float(_opt(options, "xmin", None))
    hi = _as_opt_float(_opt(options, "xmax", None))
    lo = 0.0 if lo is None else lo
    hi = (360.0 if deg else 2 * np.pi) if hi is None else hi
    if deg:
        lo, hi = np.deg2rad(lo), np.deg2rad(hi)
    if not np.isfinite(lo) or not np.isfinite(hi) or hi <= lo:
        raise PlotError("polar", f"xmin={lo} must be less than xmax={hi}.")

    try:
        tree = parse_fn(expr)
    except Exception as exc:
        raise PlotError("polar", f"Could not parse {expr!r}: {exc}") from exc
    free = _free_names(tree, scope)
    xvar = _opt(options, "xvar", None)
    if xvar is None:
        if len(free) != 1:
            raise PlotError(
                "polar",
                f"Polar plot needs exactly one free variable; found {sorted(free)}.",
            )
        xvar = next(iter(free))
    elif xvar not in free:
        raise PlotError("polar", f"xvar={xvar!r} is not a free variable of {expr!r}.")

    n = 500
    r, unit = sample_field(expr, [xvar],
                           [(xvar, lo, hi, n)], scope, eval_node, parse_fn,
                           kind="polar")
    theta = np.linspace(lo, hi, n)

    fig = plt.figure(figsize=(FIG_WIDTH_IN, HEIGHTS["polar"]), dpi=DPI)
    ax = fig.add_subplot(projection="polar")
    ax.plot(theta, r, color=_COLOURS[0], linewidth=1.2)

    label = "r" + (" " + _format_unit(unit) if unit is not None else "")
    ax.set_ylabel(label, labelpad=20)
    title = _opt(options, "title", None)
    if title:
        ax.set_title(title)

    show_grid, _ = _grid_legend_flags(options, 1, False, "polar")
    ax.grid(show_grid)

    return _to_response("polar", _save_figure(fig))


# ---------------------------------------------------------------------------
# Contour
# ---------------------------------------------------------------------------
def _render_contour(request: dict, scope: dict, eval_node, parse_fn) -> dict:
    exprs = request.get("exprs") or []
    if len(exprs) != 1:
        raise PlotError("contour", "Contour plots take exactly one expression.")
    expr = exprs[0].strip()
    options = request.get("options") or {}

    xvar, yvar = _resolve_vars(expr, options, parse_fn, "contour", scope)
    xmin = _bound(options, "xmin", -2.0)
    xmax = _bound(options, "xmax", 2.0)
    ymin = _bound(options, "ymin", -2.0)
    ymax = _bound(options, "ymax", 2.0)
    n = _validate_samples(_opt(options, "samples", 120))
    nlevels = _validate_nlevels(_opt(options, "nlevels", 12))
    cmap = _validate_cmap(_opt(options, "cmap", "viridis"))
    zmin = _as_opt_float(_opt(options, "zmin", None))
    zmax = _as_opt_float(_opt(options, "zmax", None))

    Z, unit = sample_field(expr, [xvar, yvar],
                           [(xvar, xmin, xmax, n), (yvar, ymin, ymax, n)],
                           scope, eval_node, parse_fn, kind="contour")
    xs = np.linspace(xmin, xmax, n)
    ys = np.linspace(ymin, ymax, n)
    X, Y = np.meshgrid(xs, ys, indexing="ij")

    if zmin is not None or zmax is not None:
        lo = zmin if zmin is not None else float(np.nanmin(Z))
        hi = zmax if zmax is not None else float(np.nanmax(Z))
        if hi <= lo:
            raise PlotError("contour", f"zmin={lo} must be less than zmax={hi}.")
        levels = np.linspace(lo, hi, nlevels)
        Z = np.ma.masked_outside(Z, lo, hi)
    else:
        levels = nlevels

    fig, ax = plt.subplots(figsize=(FIG_WIDTH_IN, HEIGHTS["contour"]), dpi=DPI)
    cf = ax.contourf(X, Y, Z, levels=levels, cmap=cmap)
    ax.contour(X, Y, Z, levels=levels, colors="k", linewidths=0.4)
    cb = fig.colorbar(cf, ax=ax)

    zlabel = _opt(options, "zlabel", None)
    if zlabel and unit is not None:
        cb.set_label(f"{zlabel} {_format_unit(unit)}")
    elif zlabel:
        cb.set_label(zlabel)
    elif unit is not None:
        cb.set_label(_format_unit(unit))

    if _opt(options, "title", None):
        ax.set_title(options["title"])
    ax.set_xlabel(_opt(options, "xlabel", xvar))
    ax.set_ylabel(_opt(options, "ylabel", yvar))

    show_grid, _ = _grid_legend_flags(options, 1, False, "contour")
    ax.grid(show_grid)

    caption = f"contour {n}×{n} samples; {nlevels} levels"
    return _to_response("contour", _save_figure(fig), caption=caption)


# ---------------------------------------------------------------------------
# Surface
# ---------------------------------------------------------------------------
def _render_surface(request: dict, scope: dict, eval_node, parse_fn) -> dict:
    exprs = request.get("exprs") or []
    if len(exprs) != 1:
        raise PlotError("surface", "Surface plots take exactly one expression.")
    expr = exprs[0].strip()
    options = request.get("options") or {}

    xvar, yvar = _resolve_vars(expr, options, parse_fn, "surface", scope)
    xmin = _bound(options, "xmin", -3.0)
    xmax = _bound(options, "xmax", 3.0)
    ymin = _bound(options, "ymin", -3.0)
    ymax = _bound(options, "ymax", 3.0)
    n = _validate_samples(_opt(options, "samples", 120))
    cmap = _validate_cmap(_opt(options, "cmap", "viridis"))
    elev = _as_float(_opt(options, "elev", 30), 30.0)
    azim = _as_float(_opt(options, "azim", -60), -60.0)
    zmin = _as_opt_float(_opt(options, "zmin", None))
    zmax = _as_opt_float(_opt(options, "zmax", None))

    Z, unit = sample_field(expr, [xvar, yvar],
                           [(xvar, xmin, xmax, n), (yvar, ymin, ymax, n)],
                           scope, eval_node, parse_fn, kind="surface")
    xs = np.linspace(xmin, xmax, n)
    ys = np.linspace(ymin, ymax, n)
    X, Y = np.meshgrid(xs, ys, indexing="ij")

    fig = plt.figure(figsize=(FIG_WIDTH_IN, HEIGHTS["surface"]), dpi=DPI)
    ax = fig.add_subplot(projection="3d")
    surf = ax.plot_surface(X, Y, Z, cmap=cmap, linewidth=0, antialiased=True)
    ax.view_init(elev, azim)

    if zmin is not None or zmax is not None:
        ax.set_zlim(zmin, zmax)

    cb = fig.colorbar(surf, ax=ax, shrink=0.7, pad=0.1)
    zlabel = _opt(options, "zlabel", None)
    if zlabel and unit is not None:
        cb.set_label(f"{zlabel} {_format_unit(unit)}")
    elif zlabel:
        cb.set_label(zlabel)
    elif unit is not None:
        cb.set_label(_format_unit(unit))

    if _opt(options, "title", None):
        ax.set_title(options["title"])
    ax.set_xlabel(_opt(options, "xlabel", xvar))
    ax.set_ylabel(_opt(options, "ylabel", yvar))

    caption = f"surface {n}×{n} samples; view elev={elev:g}, azim={azim:g}"
    return _to_response("surface", _save_figure(fig), caption=caption)


# ---------------------------------------------------------------------------
# Fit overlay
# ---------------------------------------------------------------------------
def _validate_fit(
    options: dict, kind: str = "fit"
) -> tuple[Optional[str], Optional[int]]:
    raw = _opt(options, "fit", None)
    if raw is None:
        return None, None
    s = str(raw).strip().lower()
    if not s:
        return None, None
    if s.startswith("poly"):
        suffix = s[4:]
        if suffix:
            try:
                d = int(suffix)
            except ValueError:
                raise PlotError(kind, f"Unknown fit model {raw!r}.")
        else:
            d = _as_int(_opt(options, "fitdegree", 2), 2)
        if d < 1 or d > 6:
            raise PlotError(kind, f"fitdegree={d} is out of range; must be 1..6.")
        return "poly", d
    if s in ("linear", "exp", "power", "log"):
        return s, None
    raise PlotError(kind, f"Unknown fit model {raw!r}; valid: linear, poly, exp, power, log.")


def _fit_arrays(xs, ys, model: str, degree: Optional[int]):
    xs = np.asarray(xs, dtype=float)
    ys = np.asarray(ys, dtype=float)
    mask = np.isfinite(xs) & np.isfinite(ys)
    xs, ys = xs[mask], ys[mask]
    if xs.size < 2:
        raise PlotError("fit", "Not enough data points to fit.")

    if model == "linear":
        coef = np.polyfit(xs, ys, 1)
        pred = lambda x: np.polyval(coef, x)
        yhat = pred(xs)
        params = {"slope": float(coef[0]), "intercept": float(coef[1])}
        label = "linear"
    elif model == "poly":
        coef = np.polyfit(xs, ys, degree)
        pred = lambda x: np.polyval(coef, x)
        yhat = pred(xs)
        params = {f"c{k}": float(coef[degree - k]) for k in range(degree + 1)}
        label = f"poly{degree}"
    elif model == "exp":
        if np.any(ys <= 0):
            raise PlotError("fit", "exp fit requires all y > 0.")
        A = np.column_stack([np.ones_like(xs), xs])
        sol, *_ = np.linalg.lstsq(A, np.log(ys), rcond=None)
        a, b = float(sol[0]), float(sol[1])
        pred = lambda x: np.exp(a) * np.exp(b * x)
        yhat = pred(xs)
        params = {"a": float(np.exp(a)), "b": b}
        label = "exp"
    elif model == "power":
        if np.any(xs <= 0) or np.any(ys <= 0):
            raise PlotError("fit", "power fit requires all x > 0 and y > 0.")
        A = np.column_stack([np.ones_like(xs), np.log(xs)])
        sol, *_ = np.linalg.lstsq(A, np.log(ys), rcond=None)
        a, b = float(sol[0]), float(sol[1])
        pred = lambda x: np.exp(a) * np.power(x, b)
        yhat = pred(xs)
        params = {"a": float(np.exp(a)), "b": b}
        label = "power"
    elif model == "log":
        if np.any(xs <= 0):
            raise PlotError("fit", "log fit requires all x > 0.")
        A = np.column_stack([np.ones_like(xs), np.log(xs)])
        sol, *_ = np.linalg.lstsq(A, ys, rcond=None)
        a, b = float(sol[0]), float(sol[1])
        pred = lambda x: a + b * np.log(x)
        yhat = pred(xs)
        params = {"a": a, "b": b}
        label = "log"
    else:  # pragma: no cover
        raise PlotError("fit", f"Unknown fit model {model!r}.")

    ss_res = float(np.sum((ys - yhat) ** 2))
    ss_tot = float(np.sum((ys - np.mean(ys)) ** 2))
    if ss_tot > 0:
        r2 = 1.0 - ss_res / ss_tot
    else:
        r2 = 1.0 if ss_res == 0 else 0.0
    return pred, params, r2, int(xs.size), label


def _matrix_from_value(value):
    m = value.magnitude if isinstance(value, pint.Quantity) else value
    if not hasattr(m, "rows") or not hasattr(m, "cols"):
        return None
    return m


def _vector_of(value):
    """Flatten a 1-D quantity, list, tuple, or 1×N / N×1 matrix to a list of
    floats. Rejects anything else with a clear PlotError."""
    m = value.magnitude if isinstance(value, pint.Quantity) else value
    if hasattr(m, "rows") and hasattr(m, "cols"):
        if m.cols == 1:
            return [float(v) for v in (m[i, 0] for i in range(m.rows))]
        if m.rows == 1:
            return [float(v) for v in (m[0, j] for j in range(m.cols))]
        raise PlotError("fit", "Expected a vector, got a 2-D matrix.")
    if isinstance(m, (list, tuple)):
        return [float(v) for v in m]
    raise PlotError(
        "fit", f"Expected a vector, got {type(m).__name__}.")


def fit_overlay(
    ax, expr_text: str, scope: dict, eval_node, parse_fn,
    options: dict, second_expr: str | None = None,
):
    model, degree = _validate_fit(options)
    if model is None:
        return None, None

    try:
        tree = parse_fn(expr_text)
    except Exception as exc:
        raise PlotError("fit", f"Could not parse {expr_text!r}: {exc}") from exc
    try:
        value = eval_node(tree, scope)
    except Exception as exc:
        raise PlotError("fit", f"Could not evaluate {expr_text!r}: {exc}") from exc

    m = _matrix_from_value(value)
    # A 1-column matrix (a bare vector like [1, 2, 3]) can still be paired
    # with second_expr to form (xs, ys). Treat it the same as m is None.
    is_bare_vector = (m is not None and m.cols < 2)

    if (m is None or is_bare_vector) and second_expr is not None:
        # Two separate vectors: xs and ys. Pair them elementwise.
        try:
            ytree = parse_fn(second_expr)
            yvalue = eval_node(ytree, scope)
        except Exception as exc:
            raise PlotError(
                "fit", f"Could not evaluate {second_expr!r}: {exc}") from exc
        xarr = np.array(_vector_of(value), dtype=float)
        yarr = np.array(_vector_of(yvalue), dtype=float)
        if xarr.size != yarr.size:
            raise PlotError(
                "fit",
                f"{expr_text!r} has {xarr.size} points but "
                f"{second_expr!r} has {yarr.size}; a fit needs equal lengths.",
                hint='fit= with two vectors: plot(x, y, fit="linear")',
            )
        if xarr.size < 2:
            raise PlotError(
                "fit",
                f"fit= needs at least two points; got {xarr.size}.",
            )
        xs, ys = xarr, yarr
    elif m is None or m.cols < 2:
        raise PlotError(
            "fit",
            f"{expr_text!r} is not a table with at least two columns, and no "
            f"second vector was given.",
            hint='fit= needs a table variable, e.g. plot(S, fit="linear"), '
                 'or two equal-length vectors, e.g. plot(xs, ys, fit="linear").',
        )
    else:
        data = np.array([[float(c) for c in row] for row in m.tolist()],
                        dtype=float)
        xs, ys = data[:, 0], data[:, 1]

    pred, params, r2, n, label = _fit_arrays(xs, ys, model, degree)

    ax.scatter(xs, ys, s=14, color=_COLOURS[0], zorder=3, label="data")
    grid_x = np.linspace(float(np.nanmin(xs)), float(np.nanmax(xs)), 200)
    ax.plot(grid_x, pred(grid_x), "--", color=_COLOURS[1], linewidth=1.4,
            label=f"fit: {label} (R²={r2:.4g})")

    caption = (f"fit: {label} (R²={r2:.4g}, n={n}); "
               + ", ".join(f"{k}={v:.4g}" for k, v in params.items()))
    return caption, {"model": label, "params": params, "r2": r2, "n": n}


# ---------------------------------------------------------------------------
# Public dispatcher for the new kinds
# ---------------------------------------------------------------------------
def render_kind(
    kind: str, request: dict, scope: dict, *, eval_node, parse_fn
) -> dict:
    if kind not in KINDS:
        raise PlotError(kind, f"Unknown kind {kind!r}. Valid kinds: {', '.join(KINDS)}.")
    if kind == "xy":
        raise PlotError("xy", "render_kind handles non-xy kinds only; "
                              "call _render_2d_plot directly for kind='xy'.")
    if kind == "polar":
        return _render_polar(request, scope, eval_node, parse_fn)
    if kind == "contour":
        return _render_contour(request, scope, eval_node, parse_fn)
    if kind == "surface":
        return _render_surface(request, scope, eval_node, parse_fn)
    if kind == "vector":
        from .vectorplots import render_vector  # lazy import
        return render_vector(request, scope, eval_node, parse_fn)
    if kind in ("quiver", "streamline"):
        # planar vector fields (u, v components); own sample caps live in fieldplots
        from .fieldplots import render_quiver, render_streamline  # lazy import
        return (render_quiver if kind == "quiver" else render_streamline)(
            request, scope, eval_node, parse_fn)
    if kind == "line3d":
        from .plot3d import render_line3d  # lazy import
        return render_line3d(request, scope, eval_node=eval_node, parse_fn=parse_fn)
    raise PlotError(kind, f"Unknown kind {kind!r}.")  # pragma: no cover


# ---------------------------------------------------------------------------
# Backend-side argument keys (re-exported by app.py)
# ---------------------------------------------------------------------------
# Chart-component options (see charts.py). Per-series lists use "|" as separator.
CHART_OPTION_KEYS = frozenset({
    "style", "size", "xscale", "yscale",
    "colors", "linestyles", "linewidths", "markers", "labels",
    "annotate",
})

PLOT_OPTION_KEYS = CHART_OPTION_KEYS | frozenset({
    "title", "xlabel", "ylabel", "xmin", "xmax", "ymin", "ymax",
    "zlabel", "zmin", "zmax",
    "kind", "vars", "nlevels", "cmap", "elev", "azim", "samples",
    "fit", "fitdegree", "legend", "grid", "deg", "xvar", "mode",
    "density",  # streamline seed density
})

PLOT_EXPR_KEYS = frozenset(
    {f"fn{i}" for i in range(1, 6)}
    | {f"f{i}" for i in range(1, 6)}
    | {f"expr{i}" for i in range(1, 6)}
)

# Keys whose values must be quoted when a spec is serialised back to a
# `plot(...)` line. Mirrors charts._QUOTED; kept here so the /api endpoint
# can serve it without importing the chart module at route-definition time.
PLOT_QUOTED_KEYS = frozenset({
    "title", "xlabel", "ylabel", "zlabel", "vars", "cmap", "kind",
    "fit", "legend", "grid", "xvar", "mode",
}) | CHART_OPTION_KEYS


def plot_key_manifest() -> dict[str, list[str]]:
    """The single authoritative list of plot() argument names.

    Served at GET /api/plot/option-keys and consumed by worksheet.html at
    boot, so the frontend never has to hand-maintain a copy. Adding a new
    plot option in one place (this module) makes it usable everywhere.
    """
    return {
        "option": sorted(PLOT_OPTION_KEYS),
        "quoted": sorted(PLOT_QUOTED_KEYS),
        "expr":   sorted(PLOT_EXPR_KEYS),
    }
