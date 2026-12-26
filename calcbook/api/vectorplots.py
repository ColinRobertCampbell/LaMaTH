"""Vector visualisation: ``plot(a, b, kind="vector", mode="dot")``.

One plot kind, three modes (option ``mode``):

``arrows`` (default)
    1-8 two- or three-component vectors drawn from the origin.
``dot``
    Exactly two vectors of the same dimension. Draws a and b, the projection
    of a onto b, the perpendicular remainder, the angle arc, and annotates
    a.b = |a||b|cos(theta).
``cross``
    Exactly two vectors (2-vectors are lifted to z = 0). Draws a, b and
    a x b, the parallelogram they span (its area is |a x b|), and a curl arc
    from a to b that shows the right-hand rule.

Labels are matplotlib mathtext, which gives LaTeX-style typography with no
TeX installation. Vector components are read as numbers in the first
vector's unit (other vectors with a compatible unit are converted); the unit
is shown on the axes and in the annotations. The module is imported lazily
by ``plotkinds.render_kind`` and shares its figure/export plumbing, so SVG
and PDF export, the publication theme and the chart-spec round trip all
work unchanged.
"""
from __future__ import annotations

import re
from typing import Optional

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pint

from .plotkinds import (DPI, FIG_WIDTH_IN, PlotError, _COLOURS, _opt,
                        _save_figure, _to_response)

MODES = ("arrows", "dot", "cross")
MAX_VECTORS = 8
_EPS = 1e-12
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)?")


# ---------------------------------------------------------------------------
# Evaluation
# ---------------------------------------------------------------------------
def _unit_of(value) -> Optional[pint.Unit]:
    if isinstance(value, pint.Quantity) and not value.dimensionless:
        return value.units
    return None


def _numeric_vector(value, expr: str) -> np.ndarray:
    """Return a float array of length 2 or 3 from a row/column vector."""
    m = value.magnitude if isinstance(value, pint.Quantity) else value
    if hasattr(m, "rows") and hasattr(m, "cols"):
        if m.cols == 1:
            items = [m[i, 0] for i in range(m.rows)]
        elif m.rows == 1:
            items = [m[0, j] for j in range(m.cols)]
        else:
            raise PlotError("vector", f"{expr!r} is a {m.rows}x{m.cols} matrix; "
                                      "a vector needs 2 or 3 components in one row or column.")
    elif isinstance(m, (list, tuple, np.ndarray)):
        items = list(np.asarray(m).ravel())
    else:
        raise PlotError("vector", f"{expr!r} is not a vector (got {type(m).__name__}). "
                                  "Use a matrix literal such as [3, 4] or [1, 2, 3].")
    if len(items) not in (2, 3):
        raise PlotError("vector", f"{expr!r} has {len(items)} components; "
                                  "vector plots support 2 or 3.")
    try:
        arr = np.array([float(x) for x in items], dtype=float)
    except (TypeError, ValueError):
        raise PlotError("vector", f"{expr!r} must have real numeric components "
                                  "(it is symbolic or complex).") from None
    if not np.all(np.isfinite(arr)):
        raise PlotError("vector", f"{expr!r} has a non-finite component.")
    return arr


def evaluate_vectors(exprs, scope, eval_node, parse_fn):
    """Evaluate each expression to (vectors, unit) in the first unit."""
    vecs: list[np.ndarray] = []
    unit: Optional[pint.Unit] = None
    for i, e in enumerate(exprs):
        try:
            value = eval_node(parse_fn(e), scope)
        except PlotError:
            raise
        except Exception as exc:
            raise PlotError("vector", f"Could not evaluate {e!r}: {exc}") from exc
        v = _numeric_vector(value, e)
        u = _unit_of(value)
        if i == 0:
            unit = u
        elif (u is None) != (unit is None):
            raise PlotError("vector", f"{e!r} and {exprs[0]!r} must both have units or both be unitless.")
        elif u is not None and u != unit:
            try:
                v = v * float((1.0 * u).to(unit).magnitude)
            except Exception:
                raise PlotError("vector", f"{e!r} has units {u:~P}, which cannot be converted "
                                          f"to {unit:~P}.") from None
        vecs.append(v)
    return vecs, unit


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------
def _vec_label(name: str) -> str:
    name = name.replace("$", "").strip()
    if _NAME.fullmatch(name):
        return rf"$\vec{{{name}}}$"
    return name.replace("_", r"\_") if name else ""


def _labels(exprs, options) -> list[str]:
    raw = str(_opt(options, "labels", "") or "")
    given = [s.strip() for s in raw.split("|")] if raw else []
    out = []
    for i, e in enumerate(exprs):
        name = given[i] if i < len(given) and given[i] else (e.strip() if _NAME.fullmatch(e.strip()) else f"v{i + 1}")
        out.append(_vec_label(name))
    return out


def _fmt(x: float) -> str:
    return f"{x:.4g}"


def _unit_str(unit) -> str:
    return f" {unit:~P}" if unit is not None else ""


# ---------------------------------------------------------------------------
# Geometry (dimension-agnostic)
# ---------------------------------------------------------------------------
def _angle(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    c = float(np.dot(a, b) / (na * nb))
    return float(np.arccos(np.clip(c, -1.0, 1.0)))


def _arc(a: np.ndarray, b: np.ndarray, radius: float, n: int = 40) -> Optional[np.ndarray]:
    """Points on the circular arc of the given radius from a's to b's direction."""
    th = _angle(a, b)
    if th < 1e-6 or abs(np.pi - th) < 1e-6:
        return None
    ah, bh = a / np.linalg.norm(a), b / np.linalg.norm(b)
    t = np.linspace(0.0, 1.0, n)[:, None]
    return radius * (np.sin((1 - t) * th) * ah + np.sin(t * th) * bh) / np.sin(th)


# ---------------------------------------------------------------------------
# Drawing primitives
# ---------------------------------------------------------------------------
class _Canvas:
    """A 2-D or 3-D axes with one set of drawing calls."""

    def __init__(self, dim: int, options: dict):
        self.dim = dim
        height = 5.0 if dim == 3 else 4.5
        self.fig = plt.figure(figsize=(FIG_WIDTH_IN, height), dpi=DPI)
        self.ax = self.fig.add_subplot(projection="3d") if dim == 3 else self.fig.add_subplot()
        self.points: list[np.ndarray] = [np.zeros(dim)]
        self.legend: list = []

    def arrow(self, v, color, label=None, lw=2.0, ls="-", alpha=1.0, origin=None):
        o = np.zeros(self.dim) if origin is None else np.asarray(origin, float)
        v = np.asarray(v, float)
        self.points += [o, o + v]
        if self.dim == 2:
            self.ax.annotate("", xy=o + v, xytext=o,
                             arrowprops=dict(arrowstyle="-|>", color=color, lw=lw, ls=ls,
                                             alpha=alpha, shrinkA=0, shrinkB=0, mutation_scale=14))
        else:
            self.ax.quiver(*o, *v, color=color, linewidth=lw, linestyle=ls, alpha=alpha,
                           arrow_length_ratio=0.12)
        if label:
            self.text(o + v, label, color)

    def line(self, p, q, color, ls="--", lw=1.4, alpha=0.9):
        p, q = np.asarray(p, float), np.asarray(q, float)
        self.points += [p, q]
        self.ax.plot(*zip(p, q), color=color, linestyle=ls, linewidth=lw, alpha=alpha)

    def polyline(self, pts, color, lw=1.4, alpha=1.0):
        self.points += list(pts)
        self.ax.plot(*np.asarray(pts).T, color=color, linewidth=lw, alpha=alpha)

    def text(self, p, s, color="#0f172a", dx=0.02):
        p = np.asarray(p, float)
        off = dx * self._span()
        q = p + (off if self.dim == 2 else off)
        if self.dim == 2:
            self.ax.text(q[0], q[1], s, color=color, fontsize=11, ha="left", va="bottom")
        else:
            self.ax.text(q[0], q[1], q[2], s, color=color, fontsize=10)

    def polygon(self, pts, color, alpha=0.18):
        self.points += list(pts)
        if self.dim == 2:
            self.ax.fill(*np.asarray(pts).T, color=color, alpha=alpha, linewidth=0)
        else:
            from mpl_toolkits.mplot3d.art3d import Poly3DCollection
            self.ax.add_collection3d(Poly3DCollection([np.asarray(pts)], facecolor=color,
                                                      alpha=alpha, edgecolor=color, linewidth=0.8))

    def _span(self) -> float:
        P = np.array(self.points)
        s = float(np.max(np.ptp(P, axis=0))) if len(P) else 1.0
        return s if s > _EPS else 1.0

    def finish(self, options: dict, unit, default_title: str):
        P = np.array(self.points)
        lo, hi = P.min(axis=0), P.max(axis=0)
        c = (lo + hi) / 2
        half = max(float(np.max(hi - lo)) / 2, 1e-9) * 1.18
        u = f" [{unit:~P}]" if unit is not None else ""
        ax = self.ax
        if self.dim == 2:
            ax.set_xlim(c[0] - half, c[0] + half)
            ax.set_ylim(c[1] - half, c[1] + half)
            ax.set_aspect("equal", adjustable="box")
            ax.set_anchor("N")          # keep the axes at the top; the note below gets its own space
            ax.axhline(0, color="#94a3b8", linewidth=0.8, zorder=0)
            ax.axvline(0, color="#94a3b8", linewidth=0.8, zorder=0)
            ax.grid(True, color="#a3b8a3", linestyle="--", alpha=0.5)
            ax.set_xlabel(str(_opt(options, "xlabel", "x")) + u)
            ax.set_ylabel(str(_opt(options, "ylabel", "y")) + u)
        else:
            ax.set_xlim(c[0] - half, c[0] + half)
            ax.set_ylim(c[1] - half, c[1] + half)
            ax.set_zlim(c[2] - half, c[2] + half)
            ax.set_box_aspect((1, 1, 1))
            ax.view_init(float(_opt(options, "elev", 22)), float(_opt(options, "azim", -58)))
            ax.set_xlabel(str(_opt(options, "xlabel", "x")) + u)
            ax.set_ylabel(str(_opt(options, "ylabel", "y")) + u)
            ax.set_zlabel(str(_opt(options, "zlabel", "z")) + u)
        title = _opt(options, "title", None) or default_title
        if title:
            ax.set_title(str(title), fontsize=10)


# ---------------------------------------------------------------------------
# Modes
# ---------------------------------------------------------------------------
def _draw_arrows(cv: _Canvas, vecs, labels):
    for i, v in enumerate(vecs):
        cv.arrow(v, _COLOURS[i % len(_COLOURS)], labels[i])
    return "vectors from the origin"


def _draw_dot(cv: _Canvas, vecs, labels, unit):
    a, b = vecs
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na < _EPS or nb < _EPS:
        raise PlotError("vector", "The dot-product picture needs two non-zero vectors "
                                  "(the angle and projection are undefined for a zero vector).")
    ca, cb, cp = _COLOURS[0], _COLOURS[1], _COLOURS[2]
    dot = float(np.dot(a, b))
    bh = b / nb
    proj = dot / nb * bh                      # component of a along b
    th = _angle(a, b)
    cv.arrow(a, ca, labels[0])
    cv.arrow(b, cb, labels[1])
    cv.arrow(proj, cp, r"$\mathrm{proj}_{\vec{b}}\,\vec{a}$", lw=2.4, alpha=0.9)
    if np.linalg.norm(a - proj) > _EPS * max(na, 1.0):
        cv.line(proj, a, "#64748b", ls=":")  # perpendicular remainder
    arc = _arc(a, b, 0.28 * min(na, nb))
    if arc is not None:
        cv.polyline(arc, "#475569", lw=1.2)
        mid = arc[len(arc) // 2]
        cv.text(mid, r"$\theta$", "#475569", dx=0.01)
    u = _unit_str(unit)
    uu = f" {unit * unit:~P}" if unit is not None else ""
    note = (rf"$\vec{{a}}\cdot\vec{{b}} = {_fmt(dot)}${uu}" "\n"
            rf"$\theta = {_fmt(np.degrees(th))}^\circ$" "\n"
            rf"$\mathrm{{comp}}_{{b}}\,a = {_fmt(dot / nb)}${u}")
    return note, dict(dot=dot, angle_deg=float(np.degrees(th)), proj_scalar=dot / nb)


def _draw_cross(cv: _Canvas, vecs, labels, unit):
    a, b = (np.pad(v, (0, 3 - len(v))) for v in vecs)
    c = np.cross(a, b)
    area = float(np.linalg.norm(c))
    ca, cb, cc = _COLOURS[0], _COLOURS[1], _COLOURS[2]
    cv.polygon([np.zeros(3), a, a + b, b], "#f59e0b", alpha=0.18)
    cv.arrow(a, ca, labels[0])
    cv.arrow(b, cb, labels[1])
    if area < _EPS:
        note = r"$\vec{a}\times\vec{b} = \vec{0}$ (parallel vectors)"
        return note, dict(area=0.0)
    cv.arrow(c, cc, r"$\vec{a}\times\vec{b}$", lw=2.4)
    arc = _arc(a, b, 0.35 * min(np.linalg.norm(a), np.linalg.norm(b)))
    if arc is not None:
        cv.polyline(arc, "#475569", lw=1.4)
        # arrow head on the arc end shows the curl direction a -> b
        cv.arrow(arc[-1] - arc[-3], "#475569", lw=1.4, origin=arc[-3])
    uu = f" {unit * unit:~P}" if unit is not None else ""
    note = (rf"$|\vec{{a}}\times\vec{{b}}| = {_fmt(area)}${uu}  (parallelogram area)" "\n"
            "right-hand rule: curl fingers a \u2192 b, thumb points along a \u00d7 b")
    return note, dict(area=area, cross=[float(x) for x in c])


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------
def render_vector(request: dict, scope: dict, eval_node, parse_fn) -> dict:
    exprs = [e.strip() for e in (request.get("exprs") or []) if (e or "").strip()]
    options = request.get("options") or {}
    mode = str(_opt(options, "mode", "arrows")).strip().lower()
    if mode not in MODES:
        raise PlotError("vector", f"mode must be one of {', '.join(MODES)}; got {mode!r}.")
    if not exprs:
        raise PlotError("vector", "Give at least one vector expression, e.g. plot(a, b, kind=\"vector\").")
    if mode == "arrows" and len(exprs) > MAX_VECTORS:
        raise PlotError("vector", f"At most {MAX_VECTORS} vectors per plot.")
    if mode in ("dot", "cross") and len(exprs) != 2:
        raise PlotError("vector", f'mode="{mode}" takes exactly two vectors, got {len(exprs)}.')

    vecs, unit = evaluate_vectors(exprs, scope, eval_node, parse_fn)
    dims = {len(v) for v in vecs}
    if mode == "cross":
        dim = 3
    elif len(dims) == 1:
        dim = dims.pop()
    elif mode == "arrows":
        dim = 3
        vecs = [np.pad(v, (0, 3 - len(v))) for v in vecs]        # mixed 2/3: lift to 3-D
    else:
        raise PlotError("vector", 'mode="dot" needs two vectors with the same number of components.')

    labels = _labels(exprs, options)
    cv = _Canvas(dim, options)
    stats: dict = {}
    try:
        if mode == "arrows":
            caption = _draw_arrows(cv, vecs, labels)
            note = None
        elif mode == "dot":
            note, stats = _draw_dot(cv, vecs, labels, unit)
            caption = "dot product and projection"
        else:
            note, stats = _draw_cross(cv, vecs, labels, unit)
            caption = "cross product and right-hand rule"
        default_title = {"arrows": "", "dot": "Dot product and projection",
                         "cross": "Cross product (right-hand rule)"}[mode]
        cv.finish(options, unit, default_title)
        if note:
            cv.fig.text(0.5, 0.01, note, ha="center", va="bottom", fontsize=9, color="#0f172a")
            cv.fig.subplots_adjust(bottom=0.26 if dim == 2 else 0.18)
        raw = _save_figure(cv.fig)
    except Exception:
        plt.close(cv.fig)
        raise
    out = _to_response("vector", raw, caption=f"{caption} ({dim}-D)")
    if stats:
        out["vector"] = stats
    return out
