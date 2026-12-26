"""Planar vector-field plot kinds: ``quiver`` and ``streamline``.

Dispatched from ``plotkinds.render_kind`` (lazily, like ``vector`` and ``line3d``, because this
module imports plotkinds). Both take exactly two expressions, the components u(x, y) and
v(x, y), sampled on an n x n grid over [xmin, xmax] x [ymin, ymax]:

    plot(-y, x, kind="quiver", vars="x,y", xmin=-1, xmax=1, ymin=-1, ymax=1)
    plot(u(x, y), v(x, y), kind="streamline", vars="x,y", samples=100, density=1.5)

Components may use one variable each (``-y`` has only y), so the usual one-expression
sampler, which insists on both, is not used. A point where either component is NaN is left out
(outside the domain of a CFD field sampled with ``cfd_at``); the plot is refused if no point is
defined. Each kind has its OWN sample cap, enforced before any evaluation:

    quiver      samples 4..60   (default 20)   at most 3600 arrows
    streamline  samples 20..160 (default 80),  density 0.3..3 (default 1)
"""
from __future__ import annotations

from typing import Optional

import numpy as np
import pint

from ..engine.units import ureg
from .plotkinds import (
    DPI, FIG_WIDTH_IN, PlotError, _as_float, _as_int, _format_unit, _free_names,
    _grid_legend_flags, _opt, _save_figure, _to_response, _validate_cmap, _bound, plt,
)

# (lowest, default, highest) per kind: the caps named in the module docstring.
QUIVER_SAMPLES = (4, 20, 60)
STREAMLINE_SAMPLES = (20, 80, 160)
STREAMLINE_DENSITY = (0.3, 1.0, 3.0)
_HEIGHT_IN = 4.5


def _capped(kind: str, name: str, raw, limits: tuple, *, integer: bool) -> float:
    lo, default, hi = limits
    if raw is None or str(raw).strip() == "":
        return int(default) if integer else float(default)
    v = _as_int(raw, int(default)) if integer else _as_float(raw, float(default))
    if not (lo <= v <= hi):
        raise PlotError(
            name,
            f"{name}={v:g} is out of range for a {kind} plot; it must be between {lo:g} and {hi:g}.",
            hint=f"Set {name}= to a value in {lo:g}..{hi:g}.",
        )
    return v


def _two_vars(exprs, options: dict, scope: dict, parse_fn, kind: str):
    """(xvar, yvar, tree_u, tree_v): vars= if given, else the two free names the components use."""
    trees = []
    for text in exprs:
        try:
            trees.append(parse_fn(text))
        except Exception as exc:
            raise PlotError(kind, f"Could not parse {text!r}: {exc}") from exc
    explicit = _opt(options, "vars", None)
    free = set()
    for t in trees:
        free |= _free_names(t, scope)
    # a unit written in an expression ("2 m/s") reaches the name collector as unitsym_m, unitsym_s
    free = {n for n in free if not n.startswith("unitsym_")}
    if explicit:
        names = [s.strip() for s in str(explicit).split(",") if s.strip()]
        if len(names) != 2:
            raise PlotError(kind, f"vars= must name exactly two variables; got {len(names)} in {explicit!r}.")
        stray = free - set(names)
        if stray:
            raise PlotError(kind, f"The components use {sorted(stray)}, which are not in vars={explicit!r}.")
        return names[0], names[1], trees[0], trees[1]
    names = sorted(free)
    if len(names) != 2:
        raise PlotError(
            kind, f"Could not infer vars: the components use the free variables {names}. "
                  f'Specify vars="x,y" explicitly.')
    return names[0], names[1], trees[0], trees[1]


def _split(q):
    """(magnitude, units or None); a dimensionless quantity counts as a bare number."""
    if isinstance(q, pint.Quantity):
        if q.dimensionless:
            return float(q.to("").magnitude), None
        return float(q.magnitude), q.units
    return float(q), None


def _sample(exprs, options: dict, scope: dict, eval_node, parse_fn, kind: str, n: int):
    """xs, ys, U, V (masked where undefined, shape (ny, nx)), and the shared unit or None."""
    xvar, yvar, tu, tv = _two_vars(exprs, options, scope, parse_fn, kind)
    xmin, xmax = _bound(options, "xmin", -2.0), _bound(options, "xmax", 2.0)
    ymin, ymax = _bound(options, "ymin", -2.0), _bound(options, "ymax", 2.0)
    if not (xmax > xmin and ymax > ymin):
        raise PlotError(kind, "xmin/xmax and ymin/ymax must each give a non-empty range.")
    xs, ys = np.linspace(xmin, xmax, n), np.linspace(ymin, ymax, n)
    U = np.full((n, n), np.nan)
    V = np.full((n, n), np.nan)
    unit: Optional[pint.Unit] = None
    for iy, y in enumerate(ys):
        for ix, x in enumerate(xs):
            local = dict(scope)
            local[xvar] = ureg.Quantity(float(x))
            local[yvar] = ureg.Quantity(float(y))
            try:
                u, v = eval_node(tu, local), eval_node(tv, local)
            except Exception as exc:
                raise PlotError(kind, f"Evaluation failed at ({xvar}={x:g}, {yvar}={y:g}): {exc}") from exc
            uval, uu = _split(u)
            vval, vu = _split(v)
            if uu is not None and vu is not None:
                unit = uu if unit is None else unit
                try:
                    uval = float(u.to(unit).magnitude)
                    vval = float(v.to(unit).magnitude)
                except pint.DimensionalityError:
                    raise PlotError(kind, f"The two components must have the same units; got {uu} and {vu}.") from None
            elif uu is not None or vu is not None:
                # one component carries a unit, the other is a bare number: only a bare zero is compatible
                bare = vval if uu is not None else uval
                if bare != 0.0 and np.isfinite(bare):
                    raise PlotError(kind, "The two components must have the same units; "
                                          f"got {uu or 'dimensionless'} and {vu or 'dimensionless'}.")
                unit = unit if unit is not None else (uu if uu is not None else vu)
                if uu is None:
                    uval = float(u.magnitude) if isinstance(u, pint.Quantity) else float(u)
                    vval = float(v.to(unit).magnitude)
                else:
                    uval = float(u.to(unit).magnitude)
            U[iy, ix], V[iy, ix] = uval, vval
    bad = ~(np.isfinite(U) & np.isfinite(V))
    if bad.all():
        raise PlotError(kind, "The field is undefined at every grid point (all values are NaN or infinite). "
                              "Check xmin/xmax/ymin/ymax against the field's domain.")
    return xs, ys, np.ma.masked_array(U, bad), np.ma.masked_array(V, bad), unit


def _decorate(fig, ax, options: dict, xvar_default="x", yvar_default="y"):
    if _opt(options, "title", None):
        ax.set_title(options["title"])
    ax.set_xlabel(_opt(options, "xlabel", xvar_default))
    ax.set_ylabel(_opt(options, "ylabel", yvar_default))
    show_grid, _ = _grid_legend_flags(options, 1, False, "quiver")
    ax.grid(show_grid, alpha=0.3)
    ax.set_aspect("equal", adjustable="box")


def _colourbar(fig, mappable, ax, options: dict, unit):
    cb = fig.colorbar(mappable, ax=ax)
    label = _opt(options, "zlabel", None) or "speed"
    cb.set_label(f"{label} {_format_unit(unit)}".strip())


def render_quiver(request: dict, scope: dict, eval_node, parse_fn) -> dict:
    exprs = request.get("exprs") or []
    if len(exprs) != 2:
        raise PlotError("quiver", "Quiver plots take exactly two expressions: the u and v components.",
                        hint='e.g. plot(-y, x, kind="quiver", vars="x,y")')
    options = request.get("options") or {}
    n = int(_capped("quiver", "samples", _opt(options, "samples", None), QUIVER_SAMPLES, integer=True))
    cmap = _validate_cmap(_opt(options, "cmap", "viridis"))
    xs, ys, U, V, unit = _sample(exprs, options, scope, eval_node, parse_fn, "quiver", n)
    X, Y = np.meshgrid(xs, ys)
    speed = np.ma.hypot(U, V)
    fig, ax = plt.subplots(figsize=(FIG_WIDTH_IN, _HEIGHT_IN), dpi=DPI)
    q = ax.quiver(X, Y, U, V, speed, cmap=cmap, pivot="mid")
    _colourbar(fig, q, ax, options, unit)
    xvar, yvar = _two_vars(exprs, options, scope, parse_fn, "quiver")[:2]
    _decorate(fig, ax, options, xvar, yvar)
    return _to_response("quiver", _save_figure(fig), caption=f"quiver {n}×{n} samples")


def render_streamline(request: dict, scope: dict, eval_node, parse_fn) -> dict:
    exprs = request.get("exprs") or []
    if len(exprs) != 2:
        raise PlotError("streamline", "Streamline plots take exactly two expressions: the u and v components.",
                        hint='e.g. plot(-y, x, kind="streamline", vars="x,y")')
    options = request.get("options") or {}
    n = int(_capped("streamline", "samples", _opt(options, "samples", None), STREAMLINE_SAMPLES, integer=True))
    density = float(_capped("streamline", "density", _opt(options, "density", None),
                            STREAMLINE_DENSITY, integer=False))
    cmap = _validate_cmap(_opt(options, "cmap", "viridis"))
    xs, ys, U, V, unit = _sample(exprs, options, scope, eval_node, parse_fn, "streamline", n)
    speed = np.ma.hypot(U, V)
    fig, ax = plt.subplots(figsize=(FIG_WIDTH_IN, _HEIGHT_IN), dpi=DPI)
    sp = ax.streamplot(xs, ys, U, V, color=speed, cmap=cmap, density=density, linewidth=1.0,
                       arrowsize=0.9, maxlength=20.0)
    _colourbar(fig, sp.lines, ax, options, unit)
    xvar, yvar = _two_vars(exprs, options, scope, parse_fn, "streamline")[:2]
    _decorate(fig, ax, options, xvar, yvar)
    ax.set_xlim(xs[0], xs[-1])
    ax.set_ylim(ys[0], ys[-1])
    return _to_response("streamline", _save_figure(fig),
                        caption=f"streamline {n}×{n} samples; density {density:g}")
