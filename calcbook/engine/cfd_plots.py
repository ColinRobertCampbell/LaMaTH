"""Server-side renderers for 2-D CFD results: filled contours, quiver, streamlines.

``plotkinds.render_kind`` dispatches the plot kinds ``quiver`` and ``streamline`` (and the
CFD field kinds of ``contour``) here. Each kind has its own sample cap, enforced by
``_validate`` and returned as ``PlotLimitError`` (a ValueError the dispatcher maps to its own
PlotError). Rendering uses the non-interactive Agg backend.

    figure(result, kind, field="speed", samples=None, density=None, nlevels=16) -> Figure
    render_png(result, kind, **opts) -> bytes
"""
from __future__ import annotations

import io
from typing import Any, Optional

import numpy as np

__all__ = ["figure", "render_png", "CFD_FIELDS", "PLOT_LIMITS", "PlotLimitError"]

# Own caps per kind: (lowest, default, highest). quiver/streamline `samples` is the number of
# grid points per axis the field is resampled to; `density` is streamplot's seed density.
PLOT_LIMITS = {
    "quiver": {"samples": (4, 24, 60)},                       # <= 3600 arrows
    "streamline": {"samples": (20, 100, 200), "density": (0.3, 1.0, 3.0)},
    "contour": {"nlevels": (2, 16, 64)},
}
CFD_FIELDS = ("speed", "ux", "uy", "pressure", "vorticity", "stream_function", "scalar")
_UNIT_KEY = {"speed": "speed", "ux": "velocity", "uy": "velocity", "pressure": "pressure",
             "vorticity": "vorticity", "stream_function": "stream_function", "scalar": "scalar"}


class PlotLimitError(ValueError):
    pass


def _validate(kind: str, name: str, value: Optional[float]) -> float:
    lo, default, hi = PLOT_LIMITS[kind][name]
    if value is None:
        return default
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise PlotLimitError(f"{kind}: {name} must be a number, got {value!r}") from None
    if not (lo <= v <= hi):
        raise PlotLimitError(f"{kind}: {name} must be in [{lo:g}, {hi:g}], got {v:g}")
    return v


def _field(result: dict, field: str) -> np.ndarray:
    if field not in CFD_FIELDS:
        raise PlotLimitError(f"unknown field {field!r}; choose one of {', '.join(CFD_FIELDS)}")
    if field in ("ux", "uy"):
        return np.asarray(result["velocity"], dtype=float)[:, 0 if field == "ux" else 1]
    if field not in result:
        raise PlotLimitError(f"this result has no {field!r} field")
    return np.asarray(result[field], dtype=float)


def _label(result: dict, field: str) -> str:
    unit = (result.get("units") or {}).get(_UNIT_KEY[field], "")
    return f"{field} [{unit}]" if unit and unit != "1" else field


def _triangulation(result: dict):
    import matplotlib.tri as mtri
    nodes = np.asarray(result["nodes"], dtype=float)
    return mtri.Triangulation(nodes[:, 0], nodes[:, 1], np.asarray(result["elements"], dtype=int))


def figure(result: dict, kind: str, *, field: str = "speed", samples: Optional[float] = None,
           density: Optional[float] = None, nlevels: Optional[float] = None,
           title: Optional[str] = None, figsize=(7.0, 4.4)):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.tri as mtri

    if kind not in ("contour", "quiver", "streamline"):
        raise PlotLimitError(f"unknown CFD plot kind {kind!r}")
    tri = _triangulation(result)
    vel = np.asarray(result["velocity"], dtype=float)
    fig, ax = plt.subplots(figsize=figsize)
    ax.set_aspect("equal")
    unit = (result.get("length_unit") or "m")
    ax_names = result.get("axis_names") or ("x", "y")          # 3-D slices lie in other planes
    ax.set_xlabel(f"{ax_names[0]} [{unit}]")
    ax.set_ylabel(f"{ax_names[1]} [{unit}]")

    if kind == "contour":
        n = int(_validate("contour", "nlevels", nlevels))
        z = _field(result, field)
        cs = ax.tricontourf(tri, z, levels=n, cmap="viridis")
        fig.colorbar(cs, ax=ax, label=_label(result, field), shrink=0.85)
    elif kind == "quiver":
        n = int(_validate("quiver", "samples", samples))
        x, y = tri.x, tri.y
        gx = np.linspace(x.min(), x.max(), n)
        gy = np.linspace(y.min(), y.max(), max(2, int(round(n * (np.ptp(y) / max(np.ptp(x), 1e-300))))))
        X, Y = np.meshgrid(gx, gy)
        ux = mtri.LinearTriInterpolator(tri, vel[:, 0])(X, Y)
        uy = mtri.LinearTriInterpolator(tri, vel[:, 1])(X, Y)
        mag = np.ma.hypot(ux, uy)
        q = ax.quiver(X, Y, ux, uy, mag, cmap="viridis", pivot="mid")
        fig.colorbar(q, ax=ax, label=_label(result, "speed"), shrink=0.85)
    else:
        n = int(_validate("streamline", "samples", samples))
        d = _validate("streamline", "density", density)
        x, y = tri.x, tri.y
        gx = np.linspace(x.min(), x.max(), n)
        gy = np.linspace(y.min(), y.max(), max(20, int(round(n * (np.ptp(y) / max(np.ptp(x), 1e-300))))))
        X, Y = np.meshgrid(gx, gy)
        ux = mtri.LinearTriInterpolator(tri, vel[:, 0])(X, Y)
        uy = mtri.LinearTriInterpolator(tri, vel[:, 1])(X, Y)
        mag = np.ma.hypot(ux, uy)
        ax.streamplot(gx, gy, ux, uy, color=mag, cmap="viridis", density=d, linewidth=1.0,
                      arrowsize=0.9, maxlength=20.0)
    ax.triplot(tri, color="0.7", lw=0.15) if len(tri.triangles) <= 400 else None
    ax.set_title(title or f"{kind}: {_label(result, field) if kind == 'contour' else 'velocity'}")
    fig.tight_layout()
    return fig


def render_png(result: dict, kind: str, **opts: Any) -> bytes:
    import matplotlib.pyplot as plt
    fig = figure(result, kind, **opts)
    try:
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=110)
        return buf.getvalue()
    finally:
        plt.close(fig)
