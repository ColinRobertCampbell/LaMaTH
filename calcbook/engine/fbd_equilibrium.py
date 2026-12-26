"""engine/fbd_equilibrium.py — turn a free-body diagram into ΣF=0 / ΣM=0.

The FBD is the single source of truth for the equilibrium system: the same
geometry that is drawn is the geometry the solver is handed. Nothing here
renders; nothing here reads the worksheet. This module's only inputs are the
FBD JSON payload (as authored in worksheet.html) and the support-type
registry; its only outputs are (i) the symbolic equations the Given block
will be generated from, and (ii) a residual function the quality gate can run
against bound values.

Sign convention (matches the editor): x to the right, y up, moments positive
counter-clockwise, all taken about the origin (0, 0).

What the editor stores, and what this module accepts
----------------------------------------------------
The worksheet editor stores each element with canvas coordinates and
worksheet bindings:

    spec.gridValue / spec.lengthUnit   real length of one 24 px grid square
    spec.forceUnit  / spec.momentUnit  units for numeric (unbound) loads
    spec.ox / spec.oy                  canvas position of the origin (0, 0), px
    force   {x, y, angle | angleVar, var | mag(+unit), xe?, ye?}
    moment  {x, y, var | mag(+unit), cw, xe?, ye?}
    support {kind, x, y, vars:{Rx,Ry,M}, xe?, ye?}

`var`, `angleVar`, `xe`, `ye` are worksheet *expressions* (a variable name or
something like "L/2"), so the generated equations stay live: change `L` in
the worksheet and the Given block follows. The older shape
(`at:{x,y}`, `dir:{x,y}`, numbers used as-is, no units) is still accepted.

Scope (deliberately narrow):
  - single rigid body, planar forces, concurrent or non-concurrent;
  - statically determinate supports only: exactly 3 unknown reaction
    components (ΣFx, ΣFy, ΣM);
  - supports are the sole source of unknown reactions. Applied loads must be
    bound (a worksheet expression or a number) — they are never treated as
    unknowns implicitly, because that hides missing input;
  - a pure moment is a free vector: it contributes its magnitude to ΣM
    wherever it is drawn (a couple has the same moment about every point).

Anything outside that scope raises UnsupportedFBDError with a message that
names the reason, rather than silently fitting a least-squares solution.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from .errors import EvaluationError


class UnsupportedFBDError(EvaluationError):
    """Raised when the FBD geometry falls outside the scope of this module."""


GRID_PX = 24.0     # canvas pixels per grid square; must match FBD grid in worksheet.html


# ---- support-type registry -------------------------------------------------
# Every support type declares the reaction components it provides, in a fixed
# order (Rx, Ry, M). A component is present iff its flag is True. This is the
# single place to add a new support type; the UI mirrors it (see
# FBD_SUPPORTS in worksheet.html), the equilibrium generator reads it, and the
# gate reads it.

@dataclass(frozen=True)
class SupportSpec:
    kind: str
    rx: bool
    ry: bool
    m: bool
    note: str = ""
    label: str = ""      # name shown by the editor
    hint: str = ""       # one-line help shown by the editor

SUPPORT_SPECS: dict[str, SupportSpec] = {
    "pin":     SupportSpec("pin",     rx=True,  ry=True,  m=False,
                           note="Two perpendicular reactions; no moment."),
    "roller":  SupportSpec("roller",  rx=False, ry=True,  m=False,
                           note="One reaction perpendicular to the roller axis "
                                "(this registry models the horizontal-axis roller)."),
    "fixed":   SupportSpec("fixed",   rx=True,  ry=True,  m=True,
                           note="Two reactions and a reaction moment."),
    "free":    SupportSpec("free",    rx=False, ry=False, m=False,
                           note="No reaction; drawn for reference only."),
}

# Editor text. Kept beside the registry so a support kind is defined in exactly one place.
_UI_TEXT = {
    "pin": ("Pin", "Pin: resists force in x and y (2 unknowns)."),
    "roller": ("Roller", "Roller on a horizontal surface: resists force in y only (1 unknown)."),
    "fixed": ("Fixed", "Fixed wall: resists x, y and rotation (3 unknowns)."),
    "free": ("Free", "Free end: no reaction; drawn for reference only."),
}
import dataclasses as _dataclasses  # noqa: E402

SUPPORT_SPECS = {
    k: _dataclasses.replace(v, label=_UI_TEXT[k][0], hint=_UI_TEXT[k][1]) for k, v in SUPPORT_SPECS.items()
}

UNKNOWN_COMPONENTS = ("Rx", "Ry", "M")

_IDENT = re.compile(r"[A-Za-z_]\w*")
_NUMBER = re.compile(r"\d+(?:\.\d+)?")


def _components_for(kind: str) -> tuple[str, ...]:
    spec = SUPPORT_SPECS.get(kind)
    if spec is None:
        raise UnsupportedFBDError(
            f"Unknown support kind '{kind}'. Known kinds: {sorted(SUPPORT_SPECS)}."
        )
    present = []
    if spec.rx: present.append("Rx")
    if spec.ry: present.append("Ry")
    if spec.m:  present.append("M")
    return tuple(present)


# ---- small expression helpers ----------------------------------------------
# Terms are (sign, text) pairs; None means "identically zero, drop it".

def _fmt(v: float) -> str:
    """Compact, deterministic, numeric (the Given block re-parses this)."""
    if v == 0:
        return "0"
    if float(v).is_integer():
        return str(int(v))
    return f"{v:.10g}"


def _atom(s: str) -> str:
    """Parenthesise unless `s` is a bare name/number or already wrapped."""
    s = s.strip()
    if _IDENT.fullmatch(s) or _NUMBER.fullmatch(s):
        return s
    if s == "-1":
        return s
    if s.startswith("(") and s.endswith(")"):
        depth = 0
        for i, ch in enumerate(s):
            depth += (ch == "(") - (ch == ")")
            if depth == 0 and i < len(s) - 1:
                break
        else:
            return s
    return f"({s})"


def _prod(sign: int, *factors: str) -> Optional[tuple[int, str]]:
    out = []
    # Fold every -1 factor into the overall sign. A term like
    # `3 * (-1) * F_2` collapses to `-3*F_2`, not `3*-1*F_2`. A lone -1
    # (with no other factors) is kept literal by _join so bare -F still
    # reads as "-1*F" rather than "-F".
    for f in factors:
        f = str(f).strip()
        if f == "0":
            return None
        if f == "1":
            continue
        if f == "-1":
            sign = -sign
            continue
        out.append(_atom(f))
    if not out:
        return (sign, "1")
    return (sign, "*".join(out))


def _join(terms: list) -> str:
    s = ""
    first = True
    for t in terms:
        if t is None:
            continue
        sign, text = t
        # A negative term whose text starts with a digit folds the sign
        # directly onto that digit ("-3*F_2"). A negative term whose text
        # starts with a letter or symbol gets an explicit "-1*" so the
        # canonical "-1*F_1" form survives a substring search and reads
        # unambiguously.
        if sign < 0:
            body = text if text[:1].isdigit() else "1*" + text
            if first:
                s = "-" + body
            else:
                s += " -" + body
        else:
            if first:
                s = text
            else:
                s += " + " + text
        first = False
    return s or "0"


def _with_unit(value: str, unit: str) -> str:
    unit = (unit or "").strip()
    return f"({value} {unit})" if unit and value != "0" else value


# ---- payload accessors -----------------------------------------------------

@dataclass
class Vec2:
    x: float
    y: float


def _as_vec(d: dict, key: str, where: str) -> Vec2:
    v = d.get(key)
    if not isinstance(v, dict) or "x" not in v or "y" not in v:
        raise UnsupportedFBDError(f"{where}: expected a {{x, y}} for '{key}', got {v!r}.")
    try:
        return Vec2(float(v["x"]), float(v["y"]))
    except (TypeError, ValueError) as exc:
        raise UnsupportedFBDError(f"{where}: non-numeric '{key}': {exc}") from exc


def _float(d: dict, key: str, where: str, default: Optional[float] = None) -> float:
    v = d.get(key, default)
    try:
        return float(v)  # type: ignore[arg-type]  # TypeError is caught below
    except (TypeError, ValueError):
        raise UnsupportedFBDError(f"{where}: '{key}' must be a number, got {v!r}.") from None


def _expr(d: dict, key: str) -> str:
    return str(d.get(key) or "").strip()


@dataclass
class _Units:
    grid: float = 1.0       # real length of one grid square
    length: str = ""
    force: str = ""
    moment: str = ""
    ox: float = 0.0         # canvas position of the origin (0, 0), in px
    oy: float = 0.0

    @classmethod
    def of(cls, fbd: dict) -> "_Units":
        g = fbd.get("gridValue")
        try:
            grid = float(g) if g not in (None, "") else 1.0
        except (TypeError, ValueError):
            grid = 1.0
        if grid <= 0:
            grid = 1.0
        length = str(fbd.get("lengthUnit") or "").strip()
        force = str(fbd.get("forceUnit") or "").strip()
        moment = str(fbd.get("momentUnit") or "").strip()
        if not moment and force and length:
            moment = f"{force}*{length}"
        def px(key: str) -> float:
            try:
                return float(fbd.get(key) or 0.0)
            except (TypeError, ValueError):
                return 0.0
        return cls(grid, length, force, moment, px("ox"), px("oy"))


def _position(el: dict, where: str, u: _Units) -> tuple[str, str]:
    """(x, y) as worksheet expressions. A bound expression (`xe`/`ye`) wins;
    otherwise the canvas position is converted to real length with the
    diagram's grid scale. The legacy `at` shape is used as-is."""
    if isinstance(el.get("at"), dict):
        p = _as_vec(el, "at", where)
        return _fmt(p.x), _fmt(p.y)

    def one(expr_key: str, num_key: str, origin: float) -> str:
        e = _expr(el, expr_key)
        if e:
            return e
        n = _float(el, num_key, where, 0.0) - origin
        return _with_unit(_fmt(round(n / GRID_PX * u.grid, 9)), u.length)

    return one("xe", "x", u.ox), one("ye", "y", u.oy)


def _magnitude(el: dict, where: str, default_unit: str) -> str:
    var = _expr(el, "var")
    if var:
        return var
    if el.get("mag") in (None, ""):
        raise UnsupportedFBDError(
            f"{where} has no value. It must bind to a worksheet variable "
            f"(e.g. P) or give a number."
        )
    mag = _float(el, "mag", where)
    return _with_unit(_fmt(mag), str(el.get("unit") or default_unit))


def _direction(f: dict, where: str) -> tuple[str, str]:
    """Direction cosines (cx, cy) of a force as expressions."""
    if isinstance(f.get("dir"), dict):               # legacy
        d = _as_vec(f, "dir", where)
        return _fmt(d.x), _fmt(d.y)
    av = _expr(f, "angleVar")
    if av:
        return f"cos({av})", f"sin({av})"
    a = _float(f, "angle", where, 0.0) % 360.0
    table = {0.0: ("1", "0"), 90.0: ("0", "1"), 180.0: ("-1", "0"), 270.0: ("0", "-1")}
    if a in table:
        return table[a]
    return f"cos({_fmt(a)} deg)", f"sin({_fmt(a)} deg)"


# ---- the generator ---------------------------------------------------------

@dataclass
class SupportSlot:
    support_id: str
    kind: str
    x: str
    y: str
    components: tuple[str, ...]
    symbols: dict[str, str] = field(default_factory=dict)  # component -> worksheet symbol


@dataclass
class AppliedLoad:
    load_id: str
    symbol: str            # worksheet expression that carries the magnitude
    cx: str = "0"          # direction cosines (forces)
    cy: str = "0"
    px: str = "0"          # application point
    py: str = "0"
    moment: int = 0        # +1 / -1 for a pure moment (CCW / CW); 0 for a force


@dataclass
class EquilibriumSystem:
    """The generated system, ready to be emitted into a Given block."""
    unknown_symbols: list[str]           # e.g. ["R_Ay", "R_By", "M_C"]
    equations: list[str]                 # three evaluable strings: "<lhs> == 0"
    residual_fn_source: str              # for the gate to eval with bound values
    guess_lines: list[str] = field(default_factory=list)   # "R_Ay : 1 kN"

    def given_block(self) -> str:
        guesses = self.guess_lines or [f"{s} : 1" for s in self.unknown_symbols]
        return "\n".join(
            guesses + ["Given"] + self.equations
            + [f"sol : find({', '.join(self.unknown_symbols)})"]
        )


def build_equilibrium_system(fbd: dict) -> EquilibriumSystem:
    """Turn an FBD payload into ΣFx=0, ΣFy=0, ΣM=0 in the support symbols.

    Each support's `vars` maps a component to the worksheet symbol the user
    wants the reaction to bind to. A component present in the support spec
    but absent from `vars` is an error: an unnamed component cannot silently
    vanish from the system.
    """
    supports_raw = fbd.get("supports") or []
    forces_raw   = fbd.get("forces")   or []
    moments_raw  = fbd.get("moments")  or []
    u = _Units.of(fbd)

    if not supports_raw:
        raise UnsupportedFBDError(
            "FBD has no supports — cannot generate an equilibrium system. "
            "Add at least one support (pin / roller / fixed)."
        )

    slots: list[SupportSlot] = []
    unknown_symbols: list[str] = []
    comp_of: dict[str, str] = {}
    for s in supports_raw:
        sid = str(s.get("id") or "").strip()
        if not sid:
            raise UnsupportedFBDError("Every support needs a non-empty 'id'.")
        kind = str(s.get("kind") or "").strip().lower()
        comps = _components_for(kind)
        sx, sy = _position(s, f"support '{sid}'", u)
        vars_map = s.get("vars") or {}
        symbols: dict[str, str] = {}
        for comp in comps:
            sym = str(vars_map.get(comp) or "").strip()
            if not sym:
                raise UnsupportedFBDError(
                    f"Support '{sid}' ({kind}) provides '{comp}' but no worksheet "
                    f"symbol is bound to it. Open the support and name the symbol "
                    f"(e.g. R_{sid}{comp.lower()}) so the solver has something to "
                    f"solve for."
                )
            if not _IDENT.fullmatch(sym):
                raise UnsupportedFBDError(
                    f"Reaction symbol '{sym}' on support '{sid}' is not a valid "
                    f"worksheet name. Use letters, digits and underscores, "
                    f"starting with a letter."
                )
            if sym in comp_of:
                raise UnsupportedFBDError(
                    f"Reaction symbol '{sym}' is used twice ({comp_of[sym]} and "
                    f"{sid}.{comp}). Each unknown needs its own name."
                )
            comp_of[sym] = f"{sid}.{comp}"
            symbols[comp] = sym
            unknown_symbols.append(sym)
        slots.append(SupportSlot(sid, kind, sx, sy, comps, symbols))

    loads: list[AppliedLoad] = []
    for f in forces_raw:
        fid = str(f.get("id") or "").strip() or "?"
        where = f"Force '{fid}'"
        sym = _magnitude(f, where, u.force)
        cx, cy = _direction(f, where)
        px, py = _position(f, where, u)
        loads.append(AppliedLoad(fid, sym, cx, cy, px, py, 0))
    for m in moments_raw:
        mid = str(m.get("id") or "").strip() or "?"
        where = f"Moment '{mid}'"
        # A pure moment is a free vector. Drawing it off the origin has no
        # effect on the equations, so refuse it rather than confuse the
        # reader into thinking the position matters.
        if isinstance(m.get("at"), dict):
            at = _as_vec(m, "at", where)
            if at.x != 0 or at.y != 0:
                raise UnsupportedFBDError(
                    f"{where} is drawn at ({at.x:g}, {at.y:g}). A pure moment "
                    f"is a free vector; its position does not enter the "
                    f"equilibrium equations. Draw it at the origin (0, 0)."
                )
        elif _float(m, "x", where, 0.0) != 0.0 or _float(m, "y", where, 0.0) != 0.0:
            raise UnsupportedFBDError(
                f"{where} is drawn away from the origin. A pure moment is a "
                f"free vector; draw it at the origin (0, 0)."
            )
        sym = _magnitude(m, where, u.moment)
        loads.append(AppliedLoad(mid, sym, moment=-1 if m.get("cw") else 1))

    n_unknown = len(unknown_symbols)
    if n_unknown != 3:
        raise UnsupportedFBDError(
            f"This FBD has {n_unknown} unknown reaction component(s) "
            f"({', '.join(unknown_symbols) or 'none'}), but planar equilibrium supplies "
            f"exactly 3 equations (ΣFx=0, ΣFy=0, ΣM=0). "
            + ("Indeterminate supports are not supported in this version."
               if n_unknown > 3 else
               "Add the missing support or reaction slots.")
        )

    # ΣFx, ΣFy -------------------------------------------------------------
    fx_terms, fy_terms = [], []
    for ld in loads:
        if ld.moment:
            continue
        fx_terms.append(_prod(1, ld.cx, ld.symbol))
        fy_terms.append(_prod(1, ld.cy, ld.symbol))
    for sl in slots:
        if "Rx" in sl.symbols: fx_terms.append((1, sl.symbols["Rx"]))
        if "Ry" in sl.symbols: fy_terms.append((1, sl.symbols["Ry"]))

    # ΣM about the origin, counter-clockwise positive ---------------------
    #   force at (px, py) with direction (cx, cy):  M = (px*cy - py*cx) * F
    #   reaction Rx at (sx, sy):  -sy*Rx        reaction Ry:  +sx*Ry
    #   reaction moment M: +M   pure moment: ±magnitude, wherever it is drawn
    m_terms = []
    for ld in loads:
        if ld.moment:
            m_terms.append(_prod(ld.moment, ld.symbol))
        else:
            m_terms.append(_prod(1, ld.px, ld.cy, ld.symbol))
            m_terms.append(_prod(-1, ld.py, ld.cx, ld.symbol))
    for sl in slots:
        if "M" in sl.symbols:  m_terms.append((1, sl.symbols["M"]))
        if "Rx" in sl.symbols: m_terms.append(_prod(-1, sl.y, sl.symbols["Rx"]))
        if "Ry" in sl.symbols: m_terms.append(_prod(1, sl.x, sl.symbols["Ry"]))

    lhs = [_join(fx_terms), _join(fy_terms), _join(m_terms)]
    equations = [f"{e} == 0" for e in lhs]

    # Guess lines carry the unknowns' units so the solver sees consistent dimensions.
    guesses = []
    for sym in unknown_symbols:
        unit = u.moment if comp_of[sym].endswith(".M") else u.force
        guesses.append(f"{sym} : 1 {unit}" if unit else f"{sym} : 1")

    residual_src = (
        "def _residuals(scope):\n"
        "    import math\n"
        "    from collections import defaultdict\n"
        "    ns = defaultdict(float, {'cos': math.cos, 'sin': math.sin})\n"
        "    ns.update(scope or {})\n"
        "    env = {'__builtins__': {}}\n"
        f"    _fx = eval({lhs[0]!r}, env, ns)\n"
        f"    _fy = eval({lhs[1]!r}, env, ns)\n"
        f"    _m  = eval({lhs[2]!r}, env, ns)\n"
        "    return _fx, _fy, _m\n"
    )

    return EquilibriumSystem(
        unknown_symbols=unknown_symbols,
        equations=equations,
        residual_fn_source=residual_src,
        guess_lines=guesses,
    )
