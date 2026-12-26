"""Unit system wrapper around pint (05_units_and_dimensions_requirements.md)."""
from __future__ import annotations

from typing import Any
import math
import re
import pint
import sympy as sp

ureg = pint.UnitRegistry()
ureg.formatter.default_format = "~P"
pint.set_application_registry(ureg)

_BASE_UNIT_NAMES = [
    "radian", "degree", "percent",
    "meter", "millimeter", "centimeter", "kilometer",
    "inch", "foot", "yard", "mile",
    "kilogram", "gram", "tonne", "pound",
    "second", "millisecond", "minute", "hour", "day",
    "newton", "kilonewton", "meganewton", "pound_force",
    "pascal", "kilopascal", "megapascal", "gigapascal", "bar", "psi",
    "joule", "kilojoule", "watt", "kilowatt",
    "kelvin", "degC", "degF", "delta_degC", "delta_degF",
    "hertz",
]

UNIT_SYMBOLS: dict[str, Any] = {}
for _name in _BASE_UNIT_NAMES:
    UNIT_SYMBOLS[_name] = getattr(ureg, _name)


UNIT_SYMBOLS.update({
    "m":   ureg.meter, "mm":  ureg.millimeter, "cm":  ureg.centimeter,
    "km":  ureg.kilometer, "in":  ureg.inch, "ft":  ureg.foot,
    "yd":  ureg.yard, "mi":  ureg.mile,
    "m^2":  ureg.meter ** 2, "m2":   ureg.meter ** 2,
    "mm^2": ureg.millimeter ** 2, "mm2":  ureg.millimeter ** 2,
    "cm^2": ureg.centimeter ** 2, "cm2":  ureg.centimeter ** 2,
    "in^2": ureg.inch ** 2,
    "m^3":  ureg.meter ** 3, "m3":   ureg.meter ** 3,
    "mm^3": ureg.millimeter ** 3, "mm3":  ureg.millimeter ** 3,
    "cm^3": ureg.centimeter ** 3, "cm3":  ureg.centimeter ** 3,
    "kg":   ureg.kilogram, "g":    ureg.gram, "t":    ureg.tonne,
    "lb":   ureg.pound,
    "s":    ureg.second, "ms":   ureg.millisecond, "min":  ureg.minute,
    "hr":   ureg.hour,
    "N":    ureg.newton, "kN":   ureg.kilonewton, "MN":   ureg.meganewton,
    "lbf":  ureg.pound_force,
    "Pa":   ureg.pascal, "kPa":  ureg.kilopascal,
    "MPa":  ureg.megapascal, "GPa":  ureg.gigapascal,
    "J":    ureg.joule, "kJ":   ureg.kilojoule,
    "W":    ureg.watt, "kW":   ureg.kilowatt,
    "K":    ureg.kelvin,
    "delta_degC": ureg.delta_degC, "delta_degF": ureg.delta_degF,
    "Hz":   ureg.hertz,
    "rad":  ureg.radian, "deg":  ureg.degree,
})

CONSTANTS = {
    "pi":    ureg.Quantity(math.pi),
    "e":     ureg.Quantity(math.e),
    "g":     ureg.Quantity(9.80665, "m/s**2"),
}

# A unit name written directly after a number always means the unit, even if the
# worksheet defines a variable of the same name: with m : 1 kg, "9.81 m/s^2" is
# still metres per second squared. Use * to multiply a number by a variable (2*m).
UNIT_PREFIX = "unitsym_"
_UNIT_NAMES = sorted((k for k in UNIT_SYMBOLS if re.fullmatch(r"[A-Za-z_]\w*", k)),
                     key=len, reverse=True)
UNIT_SYMBOLS.update({UNIT_PREFIX + k: UNIT_SYMBOLS[k] for k in _UNIT_NAMES})


# ---------------------------------------------------------------------------
# Unit tokens accepted directly after a number ("9.81 m/s^2", "200 kN*m").
# Every token is taken from pint's own unit registry. LaMath only applies
# a naming policy: no physical constants, SI prefixes on SI units only,
# and a short list of single letters that may follow a number.
# ---------------------------------------------------------------------------
import re as _re
from importlib.resources import files as _files

# Single-letter symbols allowed after a number. Other single letters
# (D, F, G, P, ...) are pint units too, but collide with common variable
# names, so they must be written in full (2 farad, 3 poise).
_SINGLE_LETTERS = {"m", "g", "s", "t", "h", "N", "J", "W", "K", "V", "A", "L", "l"}

# SI prefixes (SI Brochure, 9th ed., Table 7), symbol and name forms used.
_SI_PREFIX_SYMBOLS = ("p", "n", "u", "m", "c", "d", "k", "M", "G", "T")
_SI_PREFIX_NAMES = ("pico", "nano", "micro", "milli", "centi", "deci",
                    "kilo", "mega", "giga", "tera")
# Units that may take a prefix: SI and SI-accepted units, plus calorie
# (kcal), mercury column (mmHg), volt-ampere (kVA), and stokes (cSt).
_SI_PREFIXABLE = ("calorie", "meter_Hg", "volt_ampere", "stokes",
                  "meter", "gram", "second", "ampere", "kelvin", "mole",
                  "candela", "newton", "pascal", "joule", "watt", "coulomb",
                  "volt", "ohm", "farad", "siemens", "weber", "tesla", "henry",
                  "hertz", "liter", "bar", "watt_hour", "electron_volt",
                  "becquerel", "gray", "sievert", "lumen", "lux", "radian")

_IDENT = _re.compile(r"[A-Za-z_]\w*\Z")


# Defined in pint's constants file, but a unit of measure (atm).
_CONSTANTS_USED_AS_UNITS = {"standard_atmosphere"}


def _constant_names() -> set[str]:
    """Names defined in pint's constants file: not accepted as units."""
    text = _files("pint").joinpath("constants_en.txt").read_text(encoding="utf-8")
    names = {m.group(1) for m in _re.finditer(r"(?m)^\s*([A-Za-z_]\w*)\s*=", text)}
    return names - _CONSTANTS_USED_AS_UNITS


def _build_unit_tokens(ureg, existing=None) -> dict[str, str]:
    """token -> canonical pint unit expression (e.g. 'kN' -> 'kilonewton').

    `existing` (name -> pint unit) keeps the worksheet's own short forms,
    such as mm2 and cm3, available after a number.
    """
    constants = _constant_names()
    tokens: dict[str, str] = {}

    def add(tok, canonical):
        if not tok or not _IDENT.match(tok) or tok in tokens:
            return
        if len(tok) == 1 and tok not in _SINGLE_LETTERS:
            return
        tokens[tok] = canonical

    defs = getattr(ureg, "_units", None)
    if defs is None:
        raise RuntimeError(
            "pint changed its internal registry attribute; "
            "_build_unit_tokens needs updating for this pint version."
        )
    for name, d in defs.items():
        if d.name != name or d.name in constants:
            continue
        add(d.name, d.name)
        add(d.name + "s", d.name)                    # pint accepts plural names
        if d.defined_symbol:
            add(d.defined_symbol, d.name)
        for alias in d.aliases:
            add(alias, d.name)

    for base in _SI_PREFIXABLE:
        d = defs[base]
        symbols = [s for s in (d.defined_symbol, *d.aliases) if s and _IDENT.match(s)]
        if not d.defined_symbol:
            symbols.append(d.name)                   # bar has no symbol: mbar, kbar
        for psym, pname in zip(_SI_PREFIX_SYMBOLS, _SI_PREFIX_NAMES):
            for s in symbols:
                add(psym + s, pname + d.name)
            add(pname + d.name, pname + d.name)

    # Keep only tokens pint itself resolves to the intended unit.
    checked = {}
    for tok, canonical in tokens.items():
        try:
            if ureg.Unit(tok) == ureg.Unit(canonical):
                checked[tok] = canonical
        except Exception:
            pass
    for key, unit in (existing or {}).items():
        if _IDENT.match(key):
            checked[key] = format(ureg.Unit(unit), "D")
    return checked


_NUMBER = r"(?<![\w.])((?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)"
_FACTOR = r"([A-Za-z_]\w*)((?:\s*(?:\^|\*\*)\s*-?\d+)?)"
_RUN_START = _re.compile(_NUMBER + r"(\s*)(?=[A-Za-z_])")
_FACTOR_RE = _re.compile(_FACTOR)


def split_unit_run(text: str, start: int, tokens=None) -> list[tuple[int, int]]:
    """Spans of the unit names in the run starting at `start`.

    A run is unit factors joined by * or / with no spaces, e.g. kN*m or m/s^2.
    It stops at the first name that is not a unit token.
    """
    tokens = UNIT_TOKENS if tokens is None else tokens
    spans = []
    pos = start
    while True:
        m = _FACTOR_RE.match(text, pos)
        if not m or m.group(1) not in tokens:
            break
        spans.append((m.start(1), m.end(1)))
        pos = m.end()
        if pos < len(text) and text[pos] in "*/" and not text.startswith("**", pos):
            pos += 1
            continue
        break
    return spans


def mark_units(expr: str, tokens=None) -> str:
    """Prefix unit names that follow a number with UNIT_PREFIX (strings untouched)."""
    if not expr:
        return expr
    parts = _re.split(r'("[^"]*")', expr)
    for i in range(0, len(parts), 2):
        text = parts[i]
        out, last = [], 0
        for m in _RUN_START.finditer(text):
            spans = split_unit_run(text, m.end(), tokens)
            for k, (a, b) in enumerate(spans):
                if a < last:
                    continue
                out.append(text[last:a])
                if k == 0 and not m.group(2):
                    out.append(" ")                  # 5mm -> 5 unitsym_mm
                out.append(UNIT_PREFIX + text[a:b])
                last = b
        out.append(text[last:])
        parts[i] = "".join(out)
    return "".join(parts)


UNIT_TOKENS: dict[str, str] = _build_unit_tokens(ureg, UNIT_SYMBOLS)
# ---------------------------------------------------------------------------
# Custom units, registered by `unit NAME : definition` blocks.
#
# A custom unit is a first-class pint unit: `5 NAME` is accepted after any
# number, and `NAME` resolves through the existing `_UnitTable` machinery
# (no changes needed to `mark_units` or `_eval_node`). The definitions are
# kept in a process-level registry so a name once registered retains the
# same meaning across worksheets. Redefining a name with a *different*
# expression is refused: two worksheets that disagree on what "kip" means
# would silently produce different numbers.
# ---------------------------------------------------------------------------
# Process-level registry. Under `uvicorn --workers > 1`, each worker has its own
# copy, so a worksheet that defines a custom unit may evaluate differently on a
# later request handled by a different worker. The CLI enforces workers == 1; if
# you embed `app` yourself, keep it single-worker or move this registry to shared
# storage.
_CUSTOM_UNIT_DEFS: dict[str, str] = {}


def register_custom_unit(name: str, definition: str) -> None:
    """Register `NAME = definition` with pint; raise on conflict or failure."""
    name       = (name or "").strip()
    definition = (definition or "").strip()
    if not _IDENT.match(name):
        raise ValueError(f"Invalid custom unit name {name!r}")
    if not definition:
        raise ValueError(f"Custom unit {name!r} has an empty definition")
    existing = _CUSTOM_UNIT_DEFS.get(name)
    if existing == definition:
        return                                  # idempotent re-registration
    if existing is not None:
        raise ValueError(
            f"Custom unit {name!r} is already defined as {existing!r}; "
            f"cannot redefine to {definition!r} in the same session"
        )
    try:
        ureg.define(f"{name} = {definition}")
    except Exception as exc:
        raise ValueError(
            f"Could not define custom unit {name!r} = {definition!r}: {exc}"
        ) from None
    _CUSTOM_UNIT_DEFS[name] = definition
    UNIT_TOKENS[name] = name                    # so `5 NAME` parses as a unit


def list_custom_units() -> dict[str, str]:
    return dict(_CUSTOM_UNIT_DEFS)

class _UnitTable(dict):
    """UNIT_SYMBOLS plus every UNIT_PREFIX + token, resolved through pint on first use."""

    def __contains__(self, key):
        return dict.__contains__(self, key) or (
            isinstance(key, str) and key.startswith(UNIT_PREFIX)
            and key[len(UNIT_PREFIX):] in UNIT_TOKENS)

    def __missing__(self, key):
        if isinstance(key, str) and key.startswith(UNIT_PREFIX):
            tok = key[len(UNIT_PREFIX):]
            if tok in UNIT_TOKENS:
                unit = ureg.Unit(UNIT_TOKENS[tok])
                dict.__setitem__(self, key, unit)
                return unit
        raise KeyError(key)

    def get(self, key, default=None):
        return self[key] if key in self else default


UNIT_SYMBOLS = _UnitTable(UNIT_SYMBOLS)

def parse_unit(s: str) -> pint.Unit:
    """Parse a user-facing unit string. Normalises ^ to ** for pint.

    Examples: "mm" -> mm; "mm^2" -> mm**2; "kg/m^3" -> kg/m**3.
    Raises pint.UndefinedUnitError on unknown units.
    """
    if not s:
        return ureg.dimensionless
    return ureg.Unit(s.replace("^", "**"))


_DELTA_UNIT_LATEX = {
    "delta_degC":              "\\Delta{}^{\\circ}\\mathrm{C}",
    "delta_degF":              "\\Delta{}^{\\circ}\\mathrm{F}",
    "delta_degree_Celsius":    "\\Delta{}^{\\circ}\\mathrm{C}",
    "delta_degree_Fahrenheit": "\\Delta{}^{\\circ}\\mathrm{F}",
    "delta_K":                 "\\Delta\\mathrm{K}",
    "delta_kelvin":            "\\Delta\\mathrm{K}",
}

# Keyed by the pint Unit object, not its string. str(unit) depends on the pint
# version and on ureg.formatter.default_format ("~P" prints "Δ°C", "D" prints
# "delta_degree_Celsius", older versions print "delta_degC"), so string keys
# silently miss. Unit equality resolves every alias to the same registered unit.
_DELTA_BY_UNIT = {
    ureg.delta_degC: ("Δ°C", "\\Delta{}^{\\circ}\\mathrm{C}"),
    ureg.delta_degF: ("Δ°F", "\\Delta{}^{\\circ}\\mathrm{F}"),
}


def _delta_entry(units):
    try:
        return _DELTA_BY_UNIT.get(units)
    except TypeError:          # unhashable / not a Unit
        return None


_ABBREV = {
    "meter": "m", "millimeter": "mm", "centimeter": "cm", "kilometer": "km",
    "inch": "in", "foot": "ft", "yard": "yd", "mile": "mi",
    "kilogram": "kg", "gram": "g", "tonne": "t", "pound": "lb",
    "second": "s", "millisecond": "ms", "minute": "min", "hour": "hr",
    "day": "day",
    "newton": "N", "kilonewton": "kN", "meganewton": "MN",
    "pound_force": "lbf",
    "pascal": "Pa", "kilopascal": "kPa", "megapascal": "MPa",
    "gigapascal": "GPa", "bar": "bar", "psi": "psi",
    "joule": "J", "kilojoule": "kJ", "watt": "W", "kilowatt": "kW",
    "kelvin": "K", "degree_Celsius": "degC", "degree_Fahrenheit": "degF",
    "delta_degC": "Δ°C", "delta_degF": "Δ°F",
    "delta_degree_Celsius": "Δ°C", "delta_degree_Fahrenheit": "Δ°F",
    "radian": "rad", "degree": "deg", "percent": "%",
    "hertz": "Hz",
    "meter ** 2": "m^2", "millimeter ** 2": "mm^2",
    "centimeter ** 2": "cm^2", "inch ** 2": "in^2",
    "meter ** 3": "m^3", "millimeter ** 3": "mm^3",
    "centimeter ** 3": "cm^3",
    "kilogram / meter ** 3": "kg/m^3",
    "meter / second": "m/s",
    "meter / second ** 2": "m/s^2",
    "newton * meter": "N*m",
    "kilogram * meter / second ** 2": "kg*m/s^2",
    "kilonewton * meter": "kN*m",
    "newton / meter": "N/m",
    "kilonewton / meter": "kN/m",
    "pound_force * inch": "lbf*in",
    "foot * pound_force": "ft*lbf",
    "horsepower": "hp",
    "dyne * centimeter": "dyne*cm",
    "erg": "erg",
    "erg / second": "erg/s",
    "dyne / centimeter ** 2": "dyne/cm^2",
    "dyne / centimeter": "dyne/cm",
    "pound / inch ** 3": "lb/in^3",
    "pound_force / inch": "lbf/in",
    "meter ** 4": "m^4",
    "millimeter ** 4": "mm^4",
    "centimeter ** 4": "cm^4",
    "inch ** 4": "in^4",
    "inch / second": "in/s",
    "inch / second ** 2": "in/s^2",
    "centimeter / second": "cm/s",
    "centimeter / second ** 2": "cm/s^2",
    "gram / centimeter ** 3": "g/cm^3",
    "dimensionless": "",
}

# ---------------------------------------------------------------------------
# Preferred-unit profiles
#
# A profile maps a *role* (length, force, moment, …) to the display unit that
# engineering worksheets expect. format_quantity() consults this only when
# the caller did not pass an explicit preferred_unit.
#
# Dimensionality alone cannot distinguish moment (N*m) from energy (J); the
# resolver picks the candidate whose converted magnitude is closest to 1.
# A caller can force a role via format_quantity(q, role="energy").
# ---------------------------------------------------------------------------
_ROLE_DIM = {
    "length":         "meter",
    "area":           "meter**2",
    "volume":         "meter**3",
    "second_moment":  "meter**4",
    "mass":           "kilogram",
    "time":           "second",
    "temperature":         "kelvin",
    "delta_temperature":   "delta_degC",
    "velocity":            "meter/second",
    "acceleration":   "meter/second**2",
    "force":          "newton",
    "moment":         "newton*meter",
    "energy":         "joule",
    "power":          "watt",
    "pressure":       "pascal",
    "stress":         "pascal",      # same dimension as pressure, log-score disambiguates
    "density":        "kilogram/meter**3",
    "lineLoad":       "newton/meter",
}

_ROLE_DIM_STR = {
    role: str(ureg.Unit(expr).dimensionality) for role, expr in _ROLE_DIM.items()
}

_DIM_TO_ROLES: dict[str, list[str]] = {}
for _role, _dim in _ROLE_DIM_STR.items():
    _DIM_TO_ROLES.setdefault(_dim, []).append(_role)

_PROFILE_ENGINEERING_METRIC = {
    "length":        "mm",
    "area":          "mm**2",
    "volume":        "mm**3",
    "second_moment": "mm**4",
    "mass":          "kg",
    "time":                "s",
    "temperature":         "K",
    "delta_temperature":   "delta_degC",
    "velocity":            "m/s",
    "acceleration":  "m/s**2",
    "force":         "kN",
    "moment":        "kN*m",
    "energy":        "J",
    "power":         "kW",
    "pressure":      "Pa",
    "stress":        "MPa",
    "density":       "kg/m**3",
    "lineLoad":      "kN/m",
}

_PROFILE_SI_BASE = {
    "length":        "m",
    "area":          "m**2",
    "volume":        "m**3",
    "second_moment": "m**4",
    "mass":          "kg",
    "time":                "s",
    "temperature":         "K",
    "delta_temperature":   "delta_degC",
    "velocity":            "m/s",
    "acceleration":  "m/s**2",
    "force":         "N",
    "moment":        "N*m",
    "energy":        "J",
    "power":         "W",
    "pressure":      "Pa",
    "stress":        "Pa",
    "density":       "kg/m**3",
    "lineLoad":      "N/m",
}

_PROFILE_USCS = {
    "length":        "in",
    "area":          "in**2",
    "volume":        "in**3",
    "second_moment": "in**4",
    "mass":          "lb",
    "time":                "s",
    "temperature":         "degF",
    "delta_temperature":   "delta_degF",
    "velocity":            "in/s",
    "acceleration":  "in/s**2",
    "force":         "lbf",
    "moment":        "lbf*in",
    "energy":        "ft*lbf",
    "power":         "hp",
    "pressure":      "psi",
    "stress":        "psi",
    "density":       "lb/in**3",
    "lineLoad":      "lbf/in",
}

_PROFILE_CGS = {
    "length":        "cm",
    "area":          "cm**2",
    "volume":        "cm**3",
    "second_moment": "cm**4",
    "mass":          "g",
    "time":                "s",
    "temperature":         "K",
    "delta_temperature":   "delta_degC",
    "velocity":            "cm/s",
    "acceleration":  "cm/s**2",
    "force":         "dyne",
    "moment":        "dyne*cm",
    "energy":        "erg",
    "power":         "erg/s",
    "pressure":      "dyne/cm**2",
    "stress":        "dyne/cm**2",
    "density":       "g/cm**3",
    "lineLoad":      "dyne/cm",
}

_PROFILES = {
    "engineering-metric": _PROFILE_ENGINEERING_METRIC,
    "si-base":            _PROFILE_SI_BASE,
    "uscs":               _PROFILE_USCS,
    "cgs":                _PROFILE_CGS,
}


def list_profiles() -> list[str]:
    """Names accepted in settings.unitProfile (order is stable for the toolbar)."""
    return ["engineering-metric", "si-base", "uscs", "cgs"]


def _preferred_for(q: pint.Quantity, profile: str = "engineering-metric",
                   role: str | None = None) -> str | None:
    """Choose a display unit from the profile, or None to fall back to compaction."""
    pmap = _PROFILES.get(profile)
    if pmap is None:
        return None
    if role and role in pmap:
        return pmap[role]

    dim = str(q.dimensionality)
    roles = [r for r in _DIM_TO_ROLES.get(dim, []) if r in pmap]
    if not roles:
        return None
    if len(roles) == 1:
        return pmap[roles[0]]

    # Temperature and delta-temperature share dimensionality. The magnitude
    # cannot distinguish "5 K" from "5 delta_degC", so the only reliable
    # signal is the unit the quantity already carries: a value that arrives
    # as a delta stays a delta, and a value that arrives as an absolute
    # temperature stays absolute. Do not silently promote a delta to K.
    if set(roles) == {"temperature", "delta_temperature"}:
        if _delta_entry(q.units):
            return pmap["delta_temperature"]
        return pmap["temperature"]

    # Ambiguous (e.g. moment vs energy): pick the unit whose converted
    # magnitude is closest to 1 on a log10 scale.
    best, best_score = None, float("inf")
    for r in roles:
        try:
            m = abs(float(q.to(parse_unit(pmap[r])).magnitude))
        except Exception:
            continue
        score = 0.0 if m == 0 else abs(math.log10(m))
        if score < best_score:
            best, best_score = r, score
    return pmap[best] if best else None


def _coerce_display(q: pint.Quantity, target: str | None) -> pint.Quantity:
    """Convert q to target when possible; otherwise fall back to compaction."""
    if target:
        try:
            return q.to(parse_unit(target))
        except pint.DimensionalityError:
            # Absolute→delta or delta→absolute conversions are not defined.
            # Fall through to compaction, but do not hide other errors.
            pass
    try:
        return q.to_base_units().to_compact()  # type: ignore[return-value]
    except Exception:
        return q


def _abbrev_for(units) -> str:
    entry = _delta_entry(units)
    if entry:
        return entry[0]
    return _ABBREV.get(str(units)) or _ABBREV.get(format(units, "D"), str(units))


def _latex_unit(units) -> str:
    entry = _delta_entry(units)
    if entry:
        return entry[1]
    s = str(units)
    if s in ("", "dimensionless"):
        return ""

    def _render_part(part: str) -> str:
        part = part.strip()
        if part in _DELTA_UNIT_LATEX:
            return _DELTA_UNIT_LATEX[part]
        if " ** " in part:
            base, exp = part.split(" ** ", 1)
            base = _ABBREV.get(base.strip(), base.strip())
            return "\\mathrm{" + base + "}^{" + exp.strip() + "}"
        abbr = _ABBREV.get(part, part)
        return "\\mathrm{" + abbr + "}"

    parts = s.split(" / ")
    if len(parts) == 1:
        return _render_part(parts[0])
    num = _render_part(parts[0])
    den = " \\cdot ".join(_render_part(p) for p in parts[1:])
    return "\\frac{" + num + "}{" + den + "}"


def _round_matrix(M):
    """Display only: Float entries to 4 significant digits (exact entries untouched)."""
    return M.applyfunc(lambda e: sp.Float(e, 4) if isinstance(e, sp.Float) else e)


def _format_matrix(q, preferred_unit: str | None = None) -> dict:
    """Format a plain Matrix or a unit-tagged Matrix (pint.Quantity wrapping a Matrix)."""
    if isinstance(q, pint.Quantity):
        if preferred_unit:
            try:
                q = q.to(parse_unit(preferred_unit))
            except Exception:
                pass
        mag, units = q.magnitude, q.units
        abbrev = _abbrev_for(units)
        latex_unit = _latex_unit(units)
    else:
        mag, abbrev, latex_unit = q, "", ""
    shown = _round_matrix(mag)
    if hasattr(mag, "has") and mag.has(sp.I):
        # Complex matrix: render each entry as a+bi in LaTeX, and in the
        # plain-text form fall back to SymPy's own pretty-printer.
        latex = sp.latex(shown) + ("\\ \\textcolor{#1d4ed8}{" + latex_unit + "}" if latex_unit else "")
        return {"value": None, "unit": abbrev,
                "display": (str(shown) + " " + abbrev).strip(), "latex": latex}
    latex = sp.latex(shown) + ("\\ \\textcolor{#1d4ed8}{" + latex_unit + "}" if latex_unit else "")
    return {"value": None, "unit": abbrev, "display": (str(shown) + " " + abbrev).strip(), "latex": latex}


def _format_complex(q: pint.Quantity) -> dict:
    """a+bi display. Comparison against a complex is refused by pint elsewhere,
    so this value is presentational only. A component whose magnitude is below
    1e-12 * max(1, |z|) is snapped to exactly 0 so cmath's residues do not
    leak into the display."""
    mag = q.magnitude
    if not isinstance(mag, complex):
        return {"value": mag, "unit": "", "display": str(mag), "latex": str(mag)}
    scale = max(1.0, abs(mag))
    re_ = mag.real if abs(mag.real) > 1e-12 * scale else 0.0
    im_ = mag.imag if abs(mag.imag) > 1e-12 * scale else 0.0
    unit = "" if q.dimensionless else _abbrev_for(q.units)
    body = f"{re_:.4g}{im_:+.4g}i"
    tex  = f"{re_:.4g}{im_:+.4g}i"
    if unit:
        tex += "\\ \\textcolor{#1d4ed8}{" + _latex_unit(q.units) + "}"
    return {"value": complex(re_, im_), "unit": unit,
            "display": (body + " " + unit).strip(), "latex": tex}


def format_quantity(q, preferred_unit: str | None = None, *,
                    profile: str = "engineering-metric",
                    role: str | None = None) -> dict:
    if isinstance(q, sp.MatrixBase) or (isinstance(q, pint.Quantity) and isinstance(q.magnitude, sp.MatrixBase)):
        return _format_matrix(q, preferred_unit)
    if isinstance(q, pint.Quantity) and isinstance(q.magnitude, complex):
        return _format_complex(q)
    if isinstance(q, pint.Quantity) and isinstance(q.magnitude, sp.Basic) and not q.magnitude.is_number:
        raise ValueError(
            f"Cannot format a quantity with a symbolic magnitude "
            f"({q.magnitude!r}, {type(q.magnitude).__name__}); "
            f"the block should have failed in evaluation, not here."
        )
    if not isinstance(q, pint.Quantity):
        return {"value": None, "unit": "", "display": str(q),
                "latex": sp.latex(q) if isinstance(q, sp.Basic) else str(q)}
    try:
        if preferred_unit:
            q_disp = _coerce_display(q, preferred_unit)
        else:
            q_disp = _coerce_display(q, _preferred_for(q, profile, role))
    except Exception:
        q_disp = q

    magnitude = float(q_disp.magnitude)
    abbrev = _abbrev_for(q_disp.units)
    latex_unit = _latex_unit(q_disp.units)

    if magnitude == 0:
        value_str = "0"
    elif 1e-3 <= abs(magnitude) < 1e6:
        value_str = f"{magnitude:.4g}"
    else:
        value_str = f"{magnitude:.3e}"

    display = f"{value_str} {abbrev}".strip()
    latex = value_str + ("\\ \\textcolor{#1d4ed8}{" + latex_unit + "}" if latex_unit else "")
    return {"value": magnitude, "unit": abbrev, "display": display, "latex": latex}


def apply_unit(q, unit_name: str):
    """Attach or convert a unit.

    - dimensionless q, non-empty unit -> multiply (2000 * mm = 2000 mm)
    - dimensionless q, empty unit     -> return as-is
    - dimensioned q, non-empty unit   -> convert (.to(unit))
    - dimensioned q, incompatible     -> DimensionalError
    """
    if not unit_name:
        return q
    from .errors import DimensionalError
    try:
        u = parse_unit(unit_name)
    except Exception as exc:
        raise DimensionalError(f"Invalid unit {unit_name!r}: {exc}") from None
    if q.dimensionless:
        return q * u
    try:
        return q.to(u)
    except pint.DimensionalityError as exc:
        raise DimensionalError(
            f"Cannot convert {exc.units1} to {exc.units2}"
        ) from None


def coerce_to_unit(q, unit_str: str):
    """Force a Quantity to a specific unit, raising DimensionalError on mismatch."""
    if not unit_str:
        return q
    from .errors import DimensionalError
    try:
        u = parse_unit(unit_str)
        return q.to(u)
    except pint.DimensionalityError as exc:
        raise DimensionalError(
            f"Cannot convert {exc.units1} to {exc.units2}"
        ) from None
    except Exception as exc:
        raise DimensionalError(f"Invalid unit {unit_str!r}: {exc}") from None
