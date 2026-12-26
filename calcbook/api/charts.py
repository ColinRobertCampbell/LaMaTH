"""Chart component: styling, annotations, publication theme, and the chart JSON spec.

A chart lives in a worksheet as an ordinary ``plot(...)`` line, so it round-trips
with every saved worksheet. This module adds, on top of the existing options:

    style="publication"        serif fonts, inward ticks, minor ticks, 300 dpi,
                               single-column size (3.5 x 2.6 in) unless size= is given
    size="single|double|WxH"   figure size in inches (1..20 each)
    xscale/yscale="log"        axis scales
    colors="#1d4ed8||green"    per-series styling, one entry per series, "|"-separated,
    linestyles="-|--|:"        an empty entry keeps the default for that series
    linewidths="1.5|1"
    markers="o||s"
    labels="Measured|Model"    legend text per series
    annotate="point:2:4:Peak; hline:5:Limit; vline:3; crossx; crossy:0:y-intercept"

and a canonical JSON representation (``spec_from_request`` / ``request_from_spec`` /
``plot_line``) that converts to and from the plot line without loss, with a JSON
Schema (``CHART_SCHEMA``) for external tools.

Annotation items (separated by ``;``):

    point:X:Y[:text]     marker (and label) at a data point
    hline:Y[:text]       horizontal reference line
    vline:X[:text]       vertical reference line
    crossx[:LEVEL[:text]]  mark where each series crosses y = LEVEL (default 0, the x-axis)
    crossy[:LEVEL[:text]]  mark each series' value at x = LEVEL (default 0, the y-axis)
"""
from __future__ import annotations

import math
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Optional

import matplotlib
from matplotlib import colors as mcolors
import numpy as np

from .plotkinds import (CHART_OPTION_KEYS, KINDS, PlotError, _validate_fit)

SCHEMA_VERSION = 1

MAX_ANNOTATIONS = 50
MAX_CROSSINGS_PER_SERIES = 20
MAX_TEXT = 80
_BAD_TEXT = re.compile(r'[;|"\\\n\r]')

STYLES = ("screen", "publication")
SCALES = ("linear", "log")
TOGGLES = ("auto", "on", "off")
SIZES = {"single": (3.5, 2.6), "double": (7.0, 4.5)}
LINESTYLES = {"-": "-", "solid": "-", "--": "--", "dashed": "--", "-.": "-.",
              "dashdot": "-.", ":": ":", "dotted": ":", "none": "none"}
MARKERS = ("o", "s", "^", "v", "<", ">", "D", "d", "x", "+", "*", ".", "p", "h", "P", "X")
ANNOTATION_TYPES = ("point", "hline", "vline", "crossx", "crossy")

SCREEN_SIZE = (6.0, 4.0)
SCREEN_DPI = 150
PUBLICATION_DPI = 300

PUBLICATION_RC = {
    "font.family": "serif",
    "font.serif": ["Times New Roman", "Times", "STIXGeneral", "DejaVu Serif"],
    "mathtext.fontset": "stix",
    "font.size": 9,
    "axes.labelsize": 9,
    "axes.titlesize": 10,
    "legend.fontsize": 8,
    "xtick.labelsize": 8,
    "ytick.labelsize": 8,
    "axes.linewidth": 0.8,
    "lines.linewidth": 1.2,
    "lines.markersize": 4,
    "xtick.direction": "in",
    "ytick.direction": "in",
    "xtick.top": True,
    "ytick.right": True,
    "xtick.minor.visible": True,
    "ytick.minor.visible": True,
    "grid.color": "#d0d0d0",
    "grid.linewidth": 0.5,
    "legend.frameon": False,
    "svg.fonttype": "none",       # keep text as text in SVG
    "pdf.fonttype": 42,           # embed TrueType, editable in vector tools
}


# ---------------------------------------------------------------------------
# Parsed style
# ---------------------------------------------------------------------------
@dataclass
class SeriesStyle:
    label: Optional[str] = None
    color: Optional[str] = None
    linestyle: Optional[str] = None
    linewidth: Optional[float] = None
    marker: Optional[str] = None

    def as_dict(self) -> dict:
        return {k: v for k, v in (("label", self.label), ("color", self.color),
                                  ("linestyle", self.linestyle), ("linewidth", self.linewidth),
                                  ("marker", self.marker)) if v is not None}


@dataclass
class Annotation:
    type: str
    x: Optional[float] = None
    y: Optional[float] = None
    level: Optional[float] = None
    text: Optional[str] = None
    dx: Optional[float] = None
    dy: Optional[float] = None

    def as_dict(self) -> dict:
        out: dict[str, Any] = {"type": self.type}
        if self.type == "point":
            out["x"], out["y"] = self.x, self.y
        elif self.type == "hline":
            out["y"] = self.y
        elif self.type == "vline":
            out["x"] = self.x
        else:
            out["level"] = self.level
        if self.text:
            out["text"] = self.text
        if self.dx is not None:
            out["dx"] = self.dx
        if self.dy is not None:
            out["dy"] = self.dy
        return out


@dataclass
class ChartStyle:
    style: str = "screen"
    size: Optional[str] = None            # "single" | "double" | "WxH" (canonical)
    xscale: str = "linear"
    yscale: str = "linear"
    series: list[SeriesStyle] = field(default_factory=list)
    annotations: list[Annotation] = field(default_factory=list)

    @property
    def publication(self) -> bool:
        return self.style == "publication"

    def figure_size(self) -> tuple[float, float]:
        if self.size:
            return _size_tuple(self.size)
        return SIZES["single"] if self.publication else SCREEN_SIZE

    def dpi(self) -> int:
        return PUBLICATION_DPI if self.publication else SCREEN_DPI

    def series_at(self, i: int) -> SeriesStyle:
        return self.series[i] if 0 <= i < len(self.series) else SeriesStyle()


# ---------------------------------------------------------------------------
# Small validators
# ---------------------------------------------------------------------------
def _num(v: Any, key: str) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise PlotError("chart", f"{key} must be a number, got {v!r}.") from None
    if not math.isfinite(x):
        raise PlotError("chart", f"{key} must be finite, got {v!r}.")
    return x


def _text(v: Any, key: str) -> str:
    s = str(v).strip()
    if len(s) > MAX_TEXT:
        raise PlotError("chart", f"{key} is longer than {MAX_TEXT} characters.")
    bad = _BAD_TEXT.search(s)
    if bad:
        raise PlotError("chart", f"{key} may not contain {bad.group(0)!r} "
                                 f"(it is a separator or an escape character).")
    return s


def _size_tuple(canonical: str) -> tuple[float, float]:
    if canonical in SIZES:
        return SIZES[canonical]
    w, h = canonical.split("x")
    return float(w), float(h)


def _canon_size(v: Any) -> str:
    s = str(v).strip().lower()
    if s in SIZES:
        return s
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)", s)
    if not m:
        raise PlotError("chart", f'size must be "single", "double" or "WxH" inches, got {v!r}.')
    w, h = float(m.group(1)), float(m.group(2))
    if not (1 <= w <= 20 and 1 <= h <= 20):
        raise PlotError("chart", f"size {w:g}x{h:g} in is outside 1..20 inches.")
    return f"{w:g}x{h:g}"


def _canon_color(v: Any) -> str:
    if not mcolors.is_color_like(str(v).strip()):
        raise PlotError("chart", f"Unknown colour {v!r}; use a name or a #rrggbb value.")
    return mcolors.to_hex(str(v).strip())


def _canon_linestyle(v: Any) -> str:
    s = str(v).strip()
    key = s if s in LINESTYLES else s.lower()
    if key not in LINESTYLES:
        raise PlotError("chart", f"Unknown linestyle {v!r}; use - -- -. : or none.")
    return LINESTYLES[key]


def _canon_marker(v: Any) -> str:
    s = str(v).strip()
    if s not in MARKERS:
        raise PlotError("chart", f"Unknown marker {v!r}; use one of {' '.join(MARKERS)}.")
    return s


def _canon_linewidth(v: Any) -> float:
    w = _num(v, "linewidth")
    if not 0 < w <= 10:
        raise PlotError("chart", f"linewidth {w:g} must be in (0, 10].")
    return w


def _canon_toggle(v: Any, key: str) -> str:
    s = str(v).strip().lower()
    s = {"true": "on", "1": "on", "yes": "on", "false": "off", "0": "off", "no": "off"}.get(s, s)
    if s not in TOGGLES:
        raise PlotError("chart", f"{key} must be auto, on or off, got {v!r}.")
    return s


def _canon_scale(v: Any, key: str) -> str:
    s = str(v).strip().lower()
    if s not in SCALES:
        raise PlotError("chart", f"{key} must be linear or log, got {v!r}.")
    return s


# ---------------------------------------------------------------------------
# options <-> ChartStyle
# ---------------------------------------------------------------------------
def _split_list(raw: Any) -> list[str]:
    return [p.strip() for p in str(raw).split("|")]


def parse_annotations(raw: Any) -> list[Annotation]:
    items = [t.strip() for t in str(raw).split(";") if t.strip()]
    if len(items) > MAX_ANNOTATIONS:
        raise PlotError("annotate", f"At most {MAX_ANNOTATIONS} annotations per chart.")
    out: list[Annotation] = []
    for item in items:
        typ, _, rest = item.partition(":")
        typ = typ.strip().lower()
        if typ not in ANNOTATION_TYPES:
            raise PlotError("annotate", f"Unknown annotation {typ!r}; use {', '.join(ANNOTATION_TYPES)}.")
        if typ == "point":
            # x:y are required. Everything after the second colon is either
            # free-form text (which may itself contain colons, e.g. "t = 3:00")
            # or a pair of numeric dx:dy offsets. Since a numeric tail like
            # ":00" is indistinguishable from text-at-the-end, the rule is:
            # once text has started, it runs to the end of the item; the
            # trailing :dx:dy offsets are only recognised when the text field
            # is empty (e.g. "point:1:2::6:4"). This matches the documented
            # grammar "point:X:Y[:text]" and preserves colons inside text.
            parts = rest.split(":", 2)     # -> [x, y, tail]
            if len(parts) < 2:
                raise PlotError("annotate", "point needs x and y, e.g. point:2:4:Peak.")
            text_field = parts[2] if len(parts) > 2 else ""
            dx = dy = None
            if text_field.startswith(":"):
                # text is empty; the remaining fields are :dx[:dy].
                tail_parts = text_field[1:].split(":")
                if len(tail_parts) > 0 and tail_parts[0].strip():
                    dx = _num(tail_parts[0], "dx")
                if len(tail_parts) > 1 and tail_parts[1].strip():
                    dy = _num(tail_parts[1], "dy")
                text_field = ""
            out.append(Annotation("point", x=_num(parts[0], "point x"), y=_num(parts[1], "point y"),
                                  text=_text(text_field, "annotation text") if text_field and text_field.strip() else None,
                                  dx=dx, dy=dy))
        elif typ in ("hline", "vline"):
            parts = rest.split(":", 3)
            if not parts[0].strip():
                raise PlotError("annotate", f"{typ} needs a value, e.g. {typ}:5:Limit.")
            v = _num(parts[0], f"{typ} value")
            text = _text(parts[1], "annotation text") if len(parts) > 1 and parts[1].strip() else None
            dx = _num(parts[2], "dx") if len(parts) > 2 and parts[2].strip() else None
            dy = _num(parts[3], "dy") if len(parts) > 3 and parts[3].strip() else None
            out.append(Annotation(typ, y=v, text=text, dx=dx, dy=dy) if typ == "hline" else Annotation(typ, x=v, text=text, dx=dx, dy=dy))
        else:  # crossx / crossy
            parts = rest.split(":", 1)
            lvl = _num(parts[0], f"{typ} level") if parts[0].strip() else 0.0
            text = _text(parts[1], "annotation text") if len(parts) > 1 and parts[1].strip() else None
            out.append(Annotation(typ, level=lvl, text=text))
    return out


def parse_style(options: dict) -> ChartStyle:
    """Validate the chart options of a plot request."""
    def get(k):
        v = options.get(k)
        return None if v is None or str(v).strip() == "" else v

    cs = ChartStyle()
    if get("style") is not None:
        s = str(get("style")).strip().lower()
        if s not in STYLES:
            raise PlotError("chart", f'style must be "screen" or "publication", got {get("style")!r}.')
        cs.style = s
    if get("size") is not None:
        cs.size = _canon_size(get("size"))
    if get("xscale") is not None:
        cs.xscale = _canon_scale(get("xscale"), "xscale")
    if get("yscale") is not None:
        cs.yscale = _canon_scale(get("yscale"), "yscale")

    lists = {
        "colors": (get("colors"), _canon_color, "color"),
        "linestyles": (get("linestyles"), _canon_linestyle, "linestyle"),
        "linewidths": (get("linewidths"), _canon_linewidth, "linewidth"),
        "markers": (get("markers"), _canon_marker, "marker"),
        "labels": (get("labels"), lambda v: _text(v, "label"), "label"),
    }
    series: list[SeriesStyle] = []
    for _, (raw, canon, attr) in lists.items():
        if raw is None:
            continue
        for i, part in enumerate(_split_list(raw)):
            if i >= 40:
                raise PlotError("chart", "At most 40 per-series style entries.")
            while len(series) <= i:
                series.append(SeriesStyle())
            if part:
                setattr(series[i], attr, canon(part))
    while series and not series[-1].as_dict():
        series.pop()
    cs.series = series
    if get("annotate") is not None:
        cs.annotations = parse_annotations(get("annotate"))
    return cs


def _fmt(x: float) -> str:
    return repr(float(x))


def style_to_options(cs: ChartStyle) -> dict[str, str]:
    """Inverse of parse_style, in canonical form (defaults omitted)."""
    out: dict[str, str] = {}
    if cs.style != "screen":
        out["style"] = cs.style
    if cs.size:
        out["size"] = cs.size
    if cs.xscale != "linear":
        out["xscale"] = cs.xscale
    if cs.yscale != "linear":
        out["yscale"] = cs.yscale
    for key, attr, fmt in (("colors", "color", str), ("linestyles", "linestyle", str),
                           ("linewidths", "linewidth", _fmt), ("markers", "marker", str),
                           ("labels", "label", str)):
        vals = [getattr(s, attr) for s in cs.series]
        if any(v is not None for v in vals):
            out[key] = "|".join("" if v is None else fmt(v) for v in vals)
    if cs.annotations:
        parts = []
        for a in cs.annotations:
            if a.type == "point":
                head = f"point:{_fmt(a.x)}:{_fmt(a.y)}"
            elif a.type == "hline":
                head = f"hline:{_fmt(a.y)}"
            elif a.type == "vline":
                head = f"vline:{_fmt(a.x)}"
            else:
                head = f"{a.type}:{_fmt(a.level)}"
            if a.text or a.dx is not None or a.dy is not None:
                head += f":{a.text or ''}"
            if a.dx is not None or a.dy is not None:
                head += f":{_fmt(a.dx) if a.dx is not None else ''}"
                head += f":{_fmt(a.dy) if a.dy is not None else ''}"
            parts.append(head)
        out["annotate"] = "; ".join(parts)
    return out


# ---------------------------------------------------------------------------
# Theme (applies to every plot kind)
# ---------------------------------------------------------------------------
@contextmanager
def theme(options: dict):
    """rc_context for the requested style. Only ``style`` is read here."""
    raw = options.get("style")
    s = "screen" if raw is None or str(raw).strip() == "" else str(raw).strip().lower()
    if s not in STYLES:
        raise PlotError("chart", f'style must be "screen" or "publication", got {raw!r}.')
    if s == "publication":
        with matplotlib.rc_context(PUBLICATION_RC):
            yield
    else:
        yield


# ---------------------------------------------------------------------------
# Drawing
# ---------------------------------------------------------------------------
def line_kwargs(cs: ChartStyle, i: int, default_color: Optional[str]) -> dict:
    """matplotlib plot() kwargs for series i."""
    st = cs.series_at(i)
    kw: dict[str, Any] = {}
    color = st.color or default_color
    if color:
        kw["color"] = color
    if st.linestyle:
        kw["linestyle"] = "None" if st.linestyle == "none" else st.linestyle
    if st.linewidth:
        kw["linewidth"] = st.linewidth
    if st.marker:
        kw["marker"] = st.marker
    return kw


def label_for(cs: ChartStyle, i: int, default: str) -> str:
    return cs.series_at(i).label or default


def restyle_line(line, cs: ChartStyle, i: int) -> None:
    """Apply series i's explicit style to an already-drawn line (SymPy path)."""
    st = cs.series_at(i)
    if st.color:
        line.set_color(st.color)
    if st.linestyle:
        line.set_linestyle("None" if st.linestyle == "none" else st.linestyle)
    if st.linewidth:
        line.set_linewidth(st.linewidth)
    if st.marker:
        line.set_marker(st.marker)
    if st.label:
        line.set_label(st.label)


def _crossings_x(xs: np.ndarray, ys: np.ndarray, level: float) -> list[tuple[float, float]]:
    """Points where the polyline crosses y = level (linear interpolation)."""
    d = ys - level
    pts: list[tuple[float, float]] = []
    for i in range(len(xs) - 1):
        a, b = d[i], d[i + 1]
        if not (np.isfinite(a) and np.isfinite(b)):
            continue
        if a == 0:
            pts.append((float(xs[i]), level))
        elif a * b < 0:
            t = a / (a - b)
            pts.append((float(xs[i] + t * (xs[i + 1] - xs[i])), level))
    if len(d) and np.isfinite(d[-1]) and d[-1] == 0:
        pts.append((float(xs[-1]), level))
    return pts[:MAX_CROSSINGS_PER_SERIES]


def _value_at(xs: np.ndarray, ys: np.ndarray, x0: float) -> Optional[float]:
    m = np.isfinite(xs) & np.isfinite(ys)
    xs, ys = xs[m], ys[m]
    if xs.size < 2:
        return None
    order = np.argsort(xs)
    xs, ys = xs[order], ys[order]
    if x0 < xs[0] or x0 > xs[-1]:
        return None
    return float(np.interp(x0, xs, ys))


def draw_annotations(ax, cs: ChartStyle, plotted: list) -> None:
    """plotted: [(label, xs, ys), ...] of the data series, in plotting order."""
    fs = matplotlib.rcParams["legend.fontsize"]
    ref = dict(color="#444444", linewidth=0.9, linestyle="--", zorder=1)
    for a in cs.annotations:
        if a.type == "point":
            ax.plot([a.x], [a.y], marker="o", markersize=4, color="#111111", zorder=5, linestyle="None")
            if a.text:
                ax.annotate(a.text, (a.x, a.y),
                            xytext=(a.dx if a.dx is not None else 6, a.dy if a.dy is not None else 6),
                            textcoords="offset points",
                            fontsize=fs, arrowprops=dict(arrowstyle="-", lw=0.6, color="#444444"))
        elif a.type == "hline":
            ax.axhline(a.y, **ref)
            if a.text:
                ax.annotate(a.text, xy=(0, a.y), xycoords=("axes fraction", "data"),
                            xytext=(a.dx if a.dx is not None else -20, a.dy if a.dy is not None else 0),
                            textcoords="offset points",
                            ha="right", va="center", fontsize=fs, color="#222222",
                            annotation_clip=False, clip_on=False)
        elif a.type == "vline":
            ax.axvline(a.x, **ref)
            if a.text:
                ax.annotate(a.text, xy=(a.x, 1), xycoords=("data", "axes fraction"),
                            xytext=(a.dx if a.dx is not None else 0, a.dy if a.dy is not None else 6),
                            textcoords="offset points",
                            ha="center", va="bottom", fontsize=fs, color="#222222",
                            annotation_clip=False, clip_on=False)
        elif a.type == "crossx":
            all_crossings = []
            for _, xs, ys in plotted:
                for (cx, cy) in _crossings_x(np.asarray(xs, float), np.asarray(ys, float), a.level):
                    ax.plot([cx], [cy], marker="o", markersize=4, markerfacecolor="white",
                            markeredgecolor="#111111", zorder=5, linestyle="None")
                    all_crossings.append((cx, cy))

            # Sort crossings by x so we annotate from left to right
            all_crossings.sort(key=lambda p: p[0])
            last_labeled_x = -float('inf')

            for cx, cy in all_crossings:
                # Only label if it's at least 0.5 x-units away from the last labeled crossing
                if cx - last_labeled_x > 0.5:
                    ax.annotate(a.text or f"x = {cx:.4g}", (cx, cy),
                                xytext=(a.dx if a.dx is not None else 5, a.dy if a.dy is not None else -11),
                                textcoords="offset points", fontsize=fs)
                    last_labeled_x = cx
        elif a.type == "crossy":
            for _, xs, ys in plotted:
                v = _value_at(np.asarray(xs, float), np.asarray(ys, float), a.level)
                if v is None:
                    continue
                ax.plot([a.level], [v], marker="o", markersize=4, markerfacecolor="white",
                        markeredgecolor="#111111", zorder=5, linestyle="None")
                ax.annotate(a.text or f"y = {v:.4g}", (a.level, v),
                            xytext=(a.dx if a.dx is not None else 6, a.dy if a.dy is not None else 5),
                            textcoords="offset points", fontsize=fs)

def finish_axes(ax, cs: ChartStyle, plotted: list, n_series: int) -> list[str]:
    """Scales and annotations. Returns warnings (never raises for cosmetic problems)."""
    warnings: list[str] = []
    if cs.xscale == "log":
        ax.set_xscale("log")
    if cs.yscale == "log":
        ax.set_yscale("log")
    if len(cs.series) > n_series:
        warnings.append(f"{len(cs.series)} per-series style entries given but only "
                        f"{n_series} series plotted; the extra entries were ignored.")
    draw_annotations(ax, cs, plotted)
    return warnings


# ---------------------------------------------------------------------------
# Chart JSON spec
# ---------------------------------------------------------------------------
_MODELED = {"title", "xlabel", "ylabel", "xmin", "xmax", "ymin", "ymax",
            "grid", "legend", "fit", "fitdegree", "kind"} | set(CHART_OPTION_KEYS)

_SPEC_KEYS = {"schemaVersion", "kind", "exprs", "title", "axes", "grid", "legend", "style",
              "size", "series", "annotations", "fit", "extra"}
_AXIS_KEYS = {"label", "min", "max", "scale"}
_SERIES_KEYS = {"label", "color", "linestyle", "linewidth", "marker"}
_ANN_KEYS = {"type", "x", "y", "level", "text", "dx", "dy"}


def spec_from_request(request: dict) -> dict:
    """{kind, exprs, options} -> canonical chart spec (validated)."""
    kind = str(request.get("kind") or "xy").lower()
    if kind not in KINDS:
        raise PlotError("chart", f"Unknown kind {kind!r}. Valid kinds: {', '.join(KINDS)}.")
    options = {k: v for k, v in (request.get("options") or {}).items() if v is not None and str(v) != ""}
    exprs = [str(e).strip() for e in (request.get("exprs") or []) if str(e).strip()]
    cs = parse_style(options)

    spec: dict[str, Any] = {"schemaVersion": SCHEMA_VERSION, "kind": kind, "exprs": exprs}
    if options.get("title") is not None:
        spec["title"] = str(options["title"])
    axes: dict[str, dict] = {}
    for ax_name in ("x", "y"):
        a: dict[str, Any] = {}
        if options.get(f"{ax_name}label") is not None:
            a["label"] = str(options[f"{ax_name}label"])
        for lim in ("min", "max"):
            v = options.get(f"{ax_name}{lim}")
            if v is not None:
                a[lim] = _num(v, f"{ax_name}{lim}")
        scale = cs.xscale if ax_name == "x" else cs.yscale
        if scale != "linear":
            a["scale"] = scale
        if a:
            axes[ax_name] = a
    if axes:
        spec["axes"] = axes
    for key in ("grid", "legend"):
        if options.get(key) is not None:
            v = _canon_toggle(options[key], key)
            if v != "auto":
                spec[key] = v
    if cs.style != "screen":
        spec["style"] = cs.style
    if cs.size:
        spec["size"] = cs.size
    if cs.series:
        spec["series"] = [s.as_dict() for s in cs.series]
    if cs.annotations:
        spec["annotations"] = [a.as_dict() for a in cs.annotations]
    if options.get("fit") is not None:
        model, degree = _validate_fit(options)
        if model:
            spec["fit"] = {"model": model, **({"degree": degree} if model == "poly" else {})}
    extra = {k: str(v) for k, v in options.items() if k not in _MODELED}
    if extra:
        spec["extra"] = dict(sorted(extra.items()))
    return spec


def _check_keys(d: Any, allowed: set, where: str) -> dict:
    if not isinstance(d, dict):
        raise PlotError("chart", f"{where} must be an object.")
    extra = sorted(set(d) - allowed)
    if extra:
        raise PlotError("chart", f"Unknown key(s) in {where}: {', '.join(extra)}.")
    return d


def request_from_spec(spec: dict) -> dict:
    """Chart spec -> {kind, exprs, options}. Validates every field."""
    _check_keys(spec, _SPEC_KEYS, "chart")
    ver = spec.get("schemaVersion", SCHEMA_VERSION)
    if ver != SCHEMA_VERSION:
        raise PlotError("chart", f"Unsupported chart schemaVersion {ver!r}; this build reads {SCHEMA_VERSION}.")
    kind = str(spec.get("kind") or "xy").lower()
    if kind not in KINDS:
        raise PlotError("chart", f"Unknown kind {kind!r}. Valid kinds: {', '.join(KINDS)}.")
    exprs = spec.get("exprs", [])
    if not isinstance(exprs, list) or not all(isinstance(e, str) for e in exprs):
        raise PlotError("chart", "exprs must be a list of strings.")
    options: dict[str, str] = {}
    if "title" in spec:
        options["title"] = str(spec["title"])
    axes = _check_keys(spec.get("axes", {}), {"x", "y"}, "axes")
    cs = ChartStyle()
    for name in ("x", "y"):
        if name not in axes:
            continue
        a = _check_keys(axes[name], _AXIS_KEYS, f"axes.{name}")
        if "label" in a:
            options[f"{name}label"] = str(a["label"])
        for lim in ("min", "max"):
            if lim in a:
                options[f"{name}{lim}"] = _fmt(_num(a[lim], f"axes.{name}.{lim}"))
        if "scale" in a:
            setattr(cs, f"{name}scale", _canon_scale(a["scale"], f"axes.{name}.scale"))
    for key in ("grid", "legend"):
        if key in spec:
            v = _canon_toggle(spec[key], key)
            if v != "auto":
                options[key] = v
    if "style" in spec:
        s = str(spec["style"]).lower()
        if s not in STYLES:
            raise PlotError("chart", f'style must be "screen" or "publication", got {spec["style"]!r}.')
        cs.style = s
    if "size" in spec and spec["size"] is not None:
        cs.size = _canon_size(spec["size"])
    series = spec.get("series", [])
    if not isinstance(series, list):
        raise PlotError("chart", "series must be a list.")
    for i, s in enumerate(series):
        d = _check_keys(s, _SERIES_KEYS, f"series[{i}]")
        st = SeriesStyle()
        if "label" in d:
            st.label = _text(d["label"], f"series[{i}].label")
        if "color" in d:
            st.color = _canon_color(d["color"])
        if "linestyle" in d:
            st.linestyle = _canon_linestyle(d["linestyle"])
        if "linewidth" in d:
            st.linewidth = _canon_linewidth(d["linewidth"])
        if "marker" in d:
            st.marker = _canon_marker(d["marker"])
        cs.series.append(st)
    while cs.series and not cs.series[-1].as_dict():
        cs.series.pop()
    anns = spec.get("annotations", [])
    if not isinstance(anns, list) or len(anns) > MAX_ANNOTATIONS:
        raise PlotError("chart", f"annotations must be a list of at most {MAX_ANNOTATIONS}.")
    for i, a in enumerate(anns):
        d = _check_keys(a, _ANN_KEYS, f"annotations[{i}]")
        typ = str(d.get("type", "")).lower()
        if typ not in ANNOTATION_TYPES:
            raise PlotError("chart", f"annotations[{i}].type must be one of {', '.join(ANNOTATION_TYPES)}.")
        text = _text(d["text"], f"annotations[{i}].text") if d.get("text") else None
        need = {"point": ("x", "y"), "hline": ("y",), "vline": ("x",), "crossx": (), "crossy": ()}[typ]
        for k in need:
            if k not in d:
                raise PlotError("chart", f"annotations[{i}] ({typ}) needs {k}.")
        dx = _num(d["dx"], "dx") if "dx" in d else None
        dy = _num(d["dy"], "dy") if "dy" in d else None
        if typ == "point":
            cs.annotations.append(Annotation(typ, x=_num(d["x"], "x"), y=_num(d["y"], "y"), text=text, dx=dx, dy=dy))
        elif typ == "hline":
            cs.annotations.append(Annotation(typ, y=_num(d["y"], "y"), text=text, dx=dx, dy=dy))
        elif typ == "vline":
            cs.annotations.append(Annotation(typ, x=_num(d["x"], "x"), text=text, dx=dx, dy=dy))
        else:
            cs.annotations.append(Annotation(typ, level=_num(d.get("level", 0.0), "level"), text=text))
    options.update(style_to_options(cs))
    fit = spec.get("fit")
    if fit:
        f = _check_keys(fit, {"model", "degree"}, "fit")
        fo = {"fit": str(f.get("model", ""))}
        if "degree" in f:
            fo["fitdegree"] = str(int(f["degree"]))
        _validate_fit(fo)
        options.update(fo)
    extra = spec.get("extra", {})
    _check_keys(extra, set(extra), "extra")
    for k, v in extra.items():
        if k in _MODELED:
            raise PlotError("chart", f"extra.{k} duplicates a modelled field.")
        options[k] = str(v)
    return {"kind": kind, "exprs": list(exprs), "options": options}


def normalize_spec(spec: dict) -> dict:
    """Canonical form: normalize(normalize(s)) == normalize(s)."""
    return spec_from_request(request_from_spec(spec))


_QUOTED = {"title", "xlabel", "ylabel", "zlabel", "vars", "cmap", "kind", "fit", "legend",
           "grid", "xvar", "mode"} | set(CHART_OPTION_KEYS)
_OPTION_ORDER = ["kind", "mode", "title", "xlabel", "ylabel", "xmin", "xmax", "ymin", "ymax", "zlabel", "zmin", "zmax",
                 "grid", "legend", "fit", "fitdegree", "style", "size", "xscale", "yscale",
                 "colors", "linestyles", "linewidths", "markers", "labels", "annotate"]


def plot_line(spec: dict) -> str:
    """The ``plot(...)`` text for a spec (same quoting as the UI's serialisePlotRaw)."""
    req = request_from_spec(spec)
    options = dict(req["options"])
    if req["kind"] != "xy":
        options["kind"] = req["kind"]
    keys = [k for k in _OPTION_ORDER if k in options] + sorted(k for k in options if k not in _OPTION_ORDER)
    parts = [e for e in req["exprs"]]
    for k in keys:
        v = str(options[k])
        if k in _QUOTED:
            parts.append(f'{k}="' + v.replace("\\", "\\\\").replace('"', '\\"') + '"')
        else:
            parts.append(f"{k}={v}")
    return f"plot({', '.join(parts)})"


# ---------------------------------------------------------------------------
# JSON Schema (draft 2020-12) for external tools / editors
# ---------------------------------------------------------------------------
_num_s = {"type": "number"}
CHART_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "$id": "https://lamath.local/schemas/chart-1.json",
    "title": "LaMaTH chart",
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "schemaVersion": {"const": SCHEMA_VERSION},
        "kind": {"enum": list(KINDS), "default": "xy"},
        "exprs": {"type": "array", "items": {"type": "string"}},
        "title": {"type": "string"},
        "axes": {
            "type": "object", "additionalProperties": False,
            "properties": {a: {"type": "object", "additionalProperties": False,
                               "properties": {"label": {"type": "string"}, "min": _num_s, "max": _num_s,
                                              "scale": {"enum": list(SCALES)}}}
                           for a in ("x", "y")},
        },
        "grid": {"enum": ["on", "off"]},
        "legend": {"enum": ["on", "off"]},
        "style": {"enum": list(STYLES)},
        "size": {"type": "string", "pattern": r"^(single|double|\d+(\.\d+)?x\d+(\.\d+)?)$"},
        "series": {"type": "array", "maxItems": 40, "items": {
            "type": "object", "additionalProperties": False,
            "properties": {
                "label": {"type": "string", "maxLength": MAX_TEXT},
                "color": {"type": "string"},
                "linestyle": {"enum": ["-", "--", "-.", ":", "none"]},
                "linewidth": {"type": "number", "exclusiveMinimum": 0, "maximum": 10},
                "marker": {"enum": list(MARKERS)},
            }}},
        "annotations": {"type": "array", "maxItems": MAX_ANNOTATIONS, "items": {
            "type": "object", "additionalProperties": False,
            "required": ["type"],
            "properties": {"type": {"enum": list(ANNOTATION_TYPES)}, "x": _num_s, "y": _num_s,
                           "level": _num_s,
                           "text": {"type": "string", "maxLength": MAX_TEXT},
                           "dx": _num_s, "dy": _num_s}}},
        "fit": {"type": "object", "additionalProperties": False, "required": ["model"],
                "properties": {"model": {"enum": ["linear", "poly", "exp", "power", "log"]},
                               "degree": {"type": "integer", "minimum": 1, "maximum": 6}}},
        "extra": {"type": "object", "additionalProperties": {"type": "string"}},
    },
    "required": ["schemaVersion", "kind", "exprs"],
}
