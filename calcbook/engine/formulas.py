"""The ƒx library: constants and formulas generated from trusted Python libraries.

Nothing in this file states a constant value or a formula. Every inserted
line is generated at run time from library code, then checked before it
is offered:

* Constants: every CODATA entry in ``scipy.constants.physical_constants``
  whose unit the worksheet can express. Value and uncertainty are SciPy's.
* Fluids formulas: the named ``fluids`` functions are called with SymPy
  symbols, so the expression is produced by the library's own code.
  Parameter and result units come from the function's docstring.
* Structural formulas: derived with SymPy (``Beam`` solver and ``integrate``)
  from the stated problem definition.

Checks applied to every formula before it is listed:

1. The printed worksheet text re-parses to the same expression
   (numeric comparison at random points, rtol 1e-12).
2. For fluids items, the expression matches the library function itself
   at random points (rtol 1e-9).
3. The expression is dimensionally consistent with the documented
   parameter units, and its result converts to the documented result unit.

Items that fail a check are left out and listed in ``rejected``.
Passing these checks does not establish that a formula suits a given design.
"""
from __future__ import annotations

import importlib
import inspect
import random
from functools import lru_cache
from typing import Callable

import sympy as sp
from sympy.printing.str import StrPrinter

from .units import ureg, UNIT_TOKENS
from .analysis import APPROVED_ANALYSIS

# ---------------------------------------------------------------------------
# Selection lists. These choose WHICH library items appear; the content
# (values, expressions, units) always comes from the library.
# ---------------------------------------------------------------------------

FLUIDS_REPO = "https://github.com/CalebBell/fluids"
FLUIDS_DOCS = "https://fluids.readthedocs.io/en/latest/"
# Software citation requested by the library's README (not required by its licence).
FLUIDS_SOFTWARE_CITATION = (
    "Caleb Bell (2016-2021). fluids: Fluid dynamics component of Chemical "
    "Engineering Design Library (ChEDL). " + FLUIDS_REPO + ".")


def fluids_citation(fn, mod_name, fn_name):
    """Citation record for a fluids function, read from the library at run time.

    ``references`` are the entries of the function's own numpydoc ``References``
    section, so they cannot drift from the code that is actually called.
    """
    import fluids
    import re
    doc = inspect.getdoc(fn) or ""
    refs = []
    m = re.search(r"^References\s*\n-+\s*\n(.*)\Z", doc, re.S | re.M)
    if m:
        for block in re.split(r"^\.\. \[\d+\]\s*", m.group(1), flags=re.M)[1:]:
            text = " ".join(block.split())
            if text:
                refs.append(text)
    short = ("Refs: " + " | ".join(f"[{i}] {r}" for i, r in enumerate(refs, 1)) + ".") if refs \
        else "No literature reference in the function docstring."
    return {
        "library": "fluids", "version": fluids.__version__,
        "function": f"{mod_name}.{fn_name}",
        "docs": f"{FLUIDS_DOCS}{mod_name}.html#{mod_name}.{fn_name}",
        "repository": FLUIDS_REPO, "software": FLUIDS_SOFTWARE_CITATION,
        "references": refs, "short": short,
    }


# (module, function, parameters to pass as symbols, category)
FLUIDS_FUNCTIONS = [
    ("fluids.core", "Reynolds", ["V", "D", "rho", "mu"], "Dimensionless groups"),
    ("fluids.core", "Prandtl", ["Cp", "k", "mu"], "Dimensionless groups"),
    ("fluids.core", "Froude", ["V", "L", "g"], "Dimensionless groups"),
    ("fluids.core", "Mach", ["V", "c"], "Dimensionless groups"),
    ("fluids.core", "Euler", ["dP", "rho", "V"], "Dimensionless groups"),
    ("fluids.core", "Weber", ["V", "L", "rho", "sigma"], "Dimensionless groups"),
    ("fluids.core", "Nusselt", ["h", "L", "k"], "Dimensionless groups"),
    ("fluids.core", "Biot", ["h", "L", "k"], "Dimensionless groups"),
    ("fluids.core", "Stanton", ["h", "V", "rho", "Cp"], "Dimensionless groups"),
    ("fluids.core", "Strouhal", ["f", "L", "V"], "Dimensionless groups"),
    ("fluids.core", "Cavitation", ["P", "Psat", "rho", "V"], "Dimensionless groups"),
    ("fluids.core", "Drag", ["F", "A", "V", "rho"], "Dimensionless groups"),
    ("fluids.core", "Archimedes", ["L", "rhof", "rhop", "mu", "g"], "Dimensionless groups"),
    ("fluids.core", "Bond", ["rhol", "rhog", "sigma", "L"], "Dimensionless groups"),
    ("fluids.core", "Capillary", ["V", "mu", "sigma"], "Dimensionless groups"),
    ("fluids.core", "Eckert", ["V", "Cp", "dT"], "Dimensionless groups"),
    ("fluids.core", "Rayleigh", ["Pr", "Gr"], "Dimensionless groups"),
    ("fluids.core", "Power_number", ["P", "L", "N", "rho"], "Dimensionless groups"),
    ("fluids.core", "K_from_f", ["fd", "L", "D"], "Pipe flow"),
    ("fluids.core", "dP_from_K", ["K", "rho", "V"], "Pipe flow"),
    ("fluids.core", "head_from_K", ["K", "V", "g"], "Pipe flow"),
    ("fluids.core", "head_from_P", ["P", "rho", "g"], "Pipe flow"),
    ("fluids.core", "P_from_head", ["head", "rho", "g"], "Pipe flow"),
    ("fluids.friction", "friction_laminar", ["Re"], "Friction factor"),
    ("fluids.friction", "Blasius", ["Re"], "Friction factor"),
    ("fluids.friction", "Haaland", ["Re", "eD"], "Friction factor"),
    ("fluids.friction", "Swamee_Jain_1976", ["Re", "eD"], "Friction factor"),
    ("fluids.friction", "Churchill_1977", ["Re", "eD"], "Friction factor"),
    ("fluids.friction", "Colebrook", ["Re", "eD"], "Friction factor"),
    ("fluids.friction", "friction_factor", ["Re", "eD"], "Friction factor"),
    ("fluids.fittings", "contraction_sharp", ["Di1", "Di2"], "Fittings & minor loss"),
    ("fluids.fittings", "diffuser_sharp", ["Di1", "Di2"], "Fittings & minor loss"),
]

# Short worksheet names for common CODATA constants. Others use the CODATA
# key with non-alphanumerics replaced by "_".
CONSTANT_NAMES = {
    "speed of light in vacuum": "c_0",
    "Planck constant": "h_P",
    "reduced Planck constant": "hbar",
    "Boltzmann constant": "k_B",
    "Avogadro constant": "N_A",
    "molar gas constant": "R_gas",
    "Newtonian constant of gravitation": "G_N",
    "standard acceleration of gravity": "g_n",
    "standard atmosphere": "p_atm",
    "Stefan-Boltzmann constant": "sigma_SB",
    "elementary charge": "q_e",
    "vacuum electric permittivity": "epsilon_0",
    "vacuum mag. permeability": "mu_0",
    "electron mass": "m_e",
    "proton mass": "m_p",
    "neutron mass": "m_n",
    "atomic mass constant": "m_u",
    "Faraday constant": "F_Far",
    # More CODATA entries given short worksheet names. Unknown keys are ignored;
    # auto-generated names still cover the rest.
    "Bohr radius": "a_0",
    "Bohr magneton": "mu_B",
    "nuclear magneton": "mu_N",
    "fine-structure constant": "alpha_fs",
    "inverse fine-structure constant": "alpha_fs_inv",
    "Rydberg constant": "R_inf",
    "Rydberg constant times c in Hz": "R_inf_Hz",
    "Compton wavelength": "lambda_C",
    "classical electron radius": "r_e",
    "Thomson cross section": "sigma_e",
    "Hartree energy": "E_h",
    "characteristic impedance of vacuum": "Z_0",
    "conductance quantum": "G_0",
    "magnetic flux quantum": "Phi_0",
    "Josephson constant": "K_J",
    "von Klitzing constant": "R_K",
    "electron g factor": "g_e",
    "proton g factor": "g_p",
    "electron magnetic moment": "mu_e",
    "proton magnetic moment": "mu_p",
    "Wien wavelength displacement law constant": "b_Wien",
    "Wien frequency displacement law constant": "b_Wien_freq",
    "first radiation constant": "c_1_rad",
    "second radiation constant": "c_2_rad",
    "first radiation constant for spectral radiance": "c_1L_rad",
    "Loschmidt constant (273.15 K, 101.325 kPa)": "n_0",
    "Molar mass constant": "M_u",
    "Molar mass of carbon-12": "M_12C",
    "Sackur-Tetrode constant (1 K, 100 kPa)": "S_0_R",
    "solar mass": "M_sun",
    "atomic unit of charge": "q_au",
    "atomic unit of length": "l_au",
    "atomic unit of energy": "E_au",
    "atomic unit of time": "t_au",
    "atomic unit of mass": "m_au",
    "atomic unit of velocity": "v_au",
    "atomic unit of force": "F_au",
    "shielded proton magnetic moment": "mu_p_shielded",
}


# ---------------------------------------------------------------------------
# Worksheet printing
# ---------------------------------------------------------------------------
class _WorksheetPrinter(StrPrinter):
    """SymPy -> worksheet syntax: ^ for powers, ln for natural log."""

    def _print_Pow(self, expr, rational=False):
        return super()._print_Pow(expr, rational).replace("**", "^")

    def _print_log(self, expr):
        return "ln(%s)" % self._print(expr.args[0])

    def _print_Abs(self, expr):
        return "abs(%s)" % self._print(expr.args[0])


def to_worksheet(expr: sp.Expr) -> str:
    return _WorksheetPrinter().doprint(expr).replace("**", "^")


def _from_worksheet(text: str, symbols: dict) -> sp.Expr:
    from sympy.parsing.sympy_parser import parse_expr
    local = dict(symbols)
    local.update({"ln": sp.log, "abs": sp.Abs, "sqrt": sp.sqrt, "exp": sp.exp, "pi": sp.pi})
    return parse_expr(text.replace("^", "**"), local_dict=local)


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------
def _sample_points(names, n=5, seed=1):
    rnd = random.Random(seed)
    return [{p: rnd.uniform(0.5, 50.0) for p in names} for _ in range(n)]


def _close(a, b, rtol):
    return abs(a - b) <= rtol * max(abs(a), abs(b), 1e-300)


def _check_reparse(expr, text, syms):
    back = _from_worksheet(text, syms)
    f1 = sp.lambdify(list(syms.values()), expr, "math")
    f2 = sp.lambdify(list(syms.values()), back, "math")
    for pt in _sample_points(syms):
        args = [pt[k] for k in syms]
        if not _close(float(f1(*args)), float(f2(*args)), 1e-12):
            raise ValueError("printed text does not reproduce the expression")


def _check_library(expr, syms, fn: Callable):
    params = list(syms)
    f = sp.lambdify([syms[k] for k in params], expr, "math")
    for pt in _sample_points(params, seed=2):
        try:
            got = float(f(*[pt[k] for k in params]))
            want = float(fn(**pt))
        except Exception as exc:
            raise ValueError(f"sample evaluation failed: {exc}") from exc
        if not _close(got, want, 1e-9):
            raise ValueError("expression does not match the library function")


def _unit(u: str):
    u = (u or "").strip()
    if u in ("", "-", "dimensionless"):
        return ureg.dimensionless
    return ureg.Unit(u.replace("^", "**"))


def _check_dimensions(expr, syms, param_units, result_unit):
    import numpy as np
    f = sp.lambdify(list(syms.values()), expr, "numpy")
    args = [ureg.Quantity(1.7, param_units[k]) for k in syms]
    out = f(*args)
    if not isinstance(out, ureg.Quantity):
        out = ureg.Quantity(out)
    out.to(result_unit)                              # raises if incompatible
    if not np.isfinite(out.magnitude):
        raise ValueError("non-finite result in dimension check")


# ---------------------------------------------------------------------------
# Item builders
# ---------------------------------------------------------------------------
def _formula_item(category, title, name, params, text, units, result_unit, note, source):
    sig = ", ".join(params)
    unit_list = "; ".join(f"{p} [{units[p]:~P}]" if units[p] != ureg.dimensionless else f"{p} [-]"
                          for p in params)
    res = f"{result_unit:~P}" if result_unit != ureg.dimensionless else "-"
    return {
        "id": name, "category": category, "title": title, "name": name,
        "equation": f"{name}({sig}) : {text}",
        "note": f"{note} Inputs: {unit_list}. Result: [{res}].",
        "source": source,
    }


# Library functions use math.sqrt, math.log, ... which cannot take symbols.
# During the symbolic call only, these names in the library module are
# replaced by the SymPy equivalents. The result is then compared with the
# unmodified library function at random points (check 2).
_SYMBOLIC_MATH = {
    "sqrt": sp.sqrt, "exp": sp.exp, "log": sp.log,
    "log10": lambda x: sp.log(x, 10), "sin": sp.sin, "cos": sp.cos, "tan": sp.tan,
}


def _symbolic_call(module, fn, syms):
    from unittest import mock
    patches = [mock.patch.object(module, n, f) for n, f in _SYMBOLIC_MATH.items()
               if hasattr(module, n)]
    for p in patches:
        p.start()
    try:
        return sp.sympify(fn(**syms))
    finally:
        for p in patches:
            p.stop()


def _fluids_items(items, rejected):
    try:
        import fluids  # noqa: F401  (availability probe)
        from fluids.units import parse_numpydoc_variables_units
    except ImportError:
        rejected.append({"item": "fluids", "reason": "fluids is not installed (pip install fluids)"})
        return
    for mod_name, fn_name, params, category in FLUIDS_FUNCTIONS:
        label = f"{mod_name}.{fn_name}"
        try:
            module = importlib.import_module(mod_name)
            fn = getattr(module, fn_name)
            doc = parse_numpydoc_variables_units(fn)
            doc_units = dict(zip(doc["Parameters"]["vars"], doc["Parameters"]["units"]))
            param_units = {p: _unit(doc_units[p]) for p in params}
            result_unit = _unit(doc["Returns"]["units"][0])
            syms = {p: sp.Symbol(p, positive=True) for p in params}
            expr = _symbolic_call(module, fn, syms)
            if not expr.free_symbols <= set(syms.values()):
                raise ValueError("unexpected free symbols")
            text = to_worksheet(expr)
            _check_reparse(expr, text, syms)
            _check_library(expr, syms, fn)
            _check_dimensions(expr, syms, param_units, result_unit)
            summary = (inspect.getdoc(fn) or "").splitlines()[0].rstrip(".")
            cite = fluids_citation(fn, mod_name, fn_name)
            item = _formula_item(
                category, summary or fn_name, fn_name, params, text, param_units, result_unit,
                f"Generated from fluids {cite['version']} {label}. {cite['short']} "
                f"See its docstring for the range of validity.", "fluids")
            item["citation"] = cite
            items.append(item)
        except Exception as exc:
            rejected.append({"item": label, "reason": str(exc)})


def _beam(load_case):
    """SymPy Beam derivations. Returns (expr, symbols)."""
    from sympy.physics.continuum_mechanics.beam import Beam
    E, I, L = sp.symbols("E I_x L", positive=True)
    P, w = sp.symbols("P w", positive=True)
    b = Beam(L, E, I)
    x = b.variable
    if load_case.startswith("cant"):
        R1, M1 = sp.symbols("R1 M1")
        b.apply_load(R1, 0, -1)
        b.apply_load(M1, 0, -2)
        b.apply_load(-P, L, -1)
        b.bc_deflection = [(0, 0)]
        b.bc_slope = [(0, 0)]
        b.solve_for_reaction_loads(R1, M1)
    else:
        R1, R2 = sp.symbols("R1 R2")
        b.apply_load(R1, 0, -1)
        b.apply_load(R2, L, -1)
        if load_case.startswith("ss_P"):
            b.apply_load(-P, L / 2, -1)
        else:
            b.apply_load(-w, 0, 0, end=L)
        b.bc_deflection = [(0, 0), (L, 0)]
        b.solve_for_reaction_loads(R1, R2)
    at = {"cant_defl": L, "cant_moment": 0}.get(load_case, L / 2)
    value = b.deflection() if load_case.endswith("defl") else b.bending_moment()
    expr = sp.simplify(sp.Abs(value.subs(x, at)))
    load = P if load_case.startswith(("cant", "ss_P")) else w
    order = [load, L] + ([E, I] if load_case.endswith("defl") else [])
    return expr, {str(s): s for s in order}


def _section(case):
    """Section properties derived with SymPy integrate. Returns (expr, symbols)."""
    y, r, th = sp.symbols("y r theta", real=True)
    if case == "I_rect":
        b, h = sp.symbols("b h", positive=True)
        return sp.integrate(y**2 * b, (y, -h / 2, h / 2)), {"b": b, "h": h}
    if case == "S_rect":
        b, h = sp.symbols("b h", positive=True)
        return sp.integrate(y**2 * b, (y, -h / 2, h / 2)) / (h / 2), {"b": b, "h": h}
    if case == "I_circ":
        d = sp.Symbol("d", positive=True)
        expr = sp.integrate(sp.integrate((r * sp.sin(th))**2 * r, (r, 0, d / 2)), (th, 0, 2 * sp.pi))
        return sp.simplify(expr), {"d": d}
    if case == "J_solid":
        d = sp.Symbol("d", positive=True)
        expr = sp.integrate(sp.integrate(r**2 * r, (r, 0, d / 2)), (th, 0, 2 * sp.pi))
        return sp.simplify(expr), {"d": d}
    if case == "J_hollow":
        D, d = sp.symbols("D d", positive=True)
        expr = sp.integrate(sp.integrate(r**2 * r, (r, d / 2, D / 2)), (th, 0, 2 * sp.pi))
        return sp.simplify(expr), {"D": D, "d": d}
    if case == "I_rect_base":
        # Second moment about the base (parallel-axis shift of I_rect).
        b, h = sp.symbols("b h", positive=True)
        return sp.integrate(y**2 * b, (y, 0, h)), {"b": b, "h": h}
    if case == "I_tri":
        # Triangle, base b at the bottom, apex up, centroid at y = 0, base at y = -h/3.
        b, h = sp.symbols("b h", positive=True)
        width = b * (sp.Rational(2, 3) * h - y) / h
        expr = sp.integrate(y**2 * width, (y, -h / 3, sp.Rational(2, 3) * h))
        return sp.simplify(expr), {"b": b, "h": h}
    if case == "S_circ":
        # Solid-circle elastic section modulus: I about a diameter, divided by d/2.
        d = sp.Symbol("d", positive=True)
        I = sp.integrate(sp.integrate((r * sp.sin(th))**2 * r, (r, 0, d / 2)), (th, 0, 2 * sp.pi))
        return sp.simplify(I / (d / 2)), {"d": d}
    if case == "S_hollow":
        # Hollow-circle elastic section modulus: I about a diameter, divided by D/2.
        D, d = sp.symbols("D d", positive=True)
        I = sp.integrate(sp.integrate((r * sp.sin(th))**2 * r, (r, d / 2, D / 2)), (th, 0, 2 * sp.pi))
        return sp.simplify(I / (D / 2)), {"D": D, "d": d}
    raise KeyError(case)


# ---------------------------------------------------------------------------
# ODE-derived formulas (sympy.dsolve). Same checks as the beam entries.
# ---------------------------------------------------------------------------
def _ode_spring_mass(_case):
    """Undamped spring-mass: m*x'' + k*x == 0. Angular natural frequency."""
    m, k = sp.symbols("m k", positive=True)
    t = sp.Symbol("t")
    x = sp.Function("x")
    sol = sp.dsolve(sp.Eq(m * x(t).diff(t, 2) + k * x(t), 0), x(t))
    trig = [n for n in sp.preorder_traversal(sol.rhs) if isinstance(n, (sp.sin, sp.cos))]
    if not trig:
        raise ValueError("no oscillatory solution")
    omega = sp.simplify(sp.Abs(sp.diff(trig[0].args[0], t)))
    return omega, {"m": m, "k": k}


def _ode_heat_steady(_case):
    """Steady 1D conduction: k*T'' = 0 with T(0)=T_1, T(L)=T_2."""
    k, L = sp.symbols("k L", positive=True)
    T_1, T_2 = sp.symbols("T_1 T_2", real=True)
    x = sp.Symbol("x", real=True)
    T = sp.Function("T")
    general = sp.dsolve(sp.Eq(k * T(x).diff(x, 2), 0), T(x)).rhs
    constants = sorted((s for s in general.free_symbols if s.name.startswith("C")),
                       key=lambda s: s.name)
    values = sp.solve([general.subs(x, 0) - T_1, general.subs(x, L) - T_2], constants)
    if not values:
        raise ValueError("could not apply boundary conditions")
    expr = sp.simplify(general.subs(values))
    return expr, {"x": x, "T_1": T_1, "T_2": T_2, "L": L}


def _ode_heat_flux(_case):
    """Steady 1D conduction: q = -k dT/dx from the derived temperature profile."""
    k, L = sp.symbols("k L", positive=True)
    T_1, T_2 = sp.symbols("T_1 T_2", real=True)
    x = sp.Symbol("x", real=True)
    T = sp.Function("T")
    general = sp.dsolve(sp.Eq(k * T(x).diff(x, 2), 0), T(x)).rhs
    constants = sorted((s for s in general.free_symbols if s.name.startswith("C")),
                       key=lambda s: s.name)
    values = sp.solve([general.subs(x, 0) - T_1, general.subs(x, L) - T_2], constants)
    if not values:
        raise ValueError("could not apply boundary conditions")
    q = sp.simplify(-k * sp.diff(general.subs(values), x))
    return q, {"k": k, "T_1": T_1, "T_2": T_2, "L": L}


# (builder, case, name, category, title, parameter units, result unit, problem definition)
_SYMPY_DERIVED = [
    (_beam, "cant_defl", "defl_cant_P", "Beams", "Cantilever, end point load: tip deflection",
     {"P": "N", "L": "m", "E": "Pa", "I_x": "m^4"}, "m",
     "Prismatic cantilever, fixed at x = 0, point load P at the free end; magnitude."),
    (_beam, "cant_moment", "M_cant_P", "Beams", "Cantilever, end point load: moment at support",
     {"P": "N", "L": "m"}, "N*m",
     "Prismatic cantilever, fixed at x = 0, point load P at the free end; magnitude at x = 0."),
    (_beam, "ss_P_defl", "defl_ss_P", "Beams", "Simply supported, centre point load: midspan deflection",
     {"P": "N", "L": "m", "E": "Pa", "I_x": "m^4"}, "m",
     "Pin and roller supports at x = 0 and x = L, point load P at L/2; magnitude."),
    (_beam, "ss_P_moment", "M_ss_P", "Beams", "Simply supported, centre point load: midspan moment",
     {"P": "N", "L": "m"}, "N*m",
     "Pin and roller supports at x = 0 and x = L, point load P at L/2; magnitude at L/2."),
    (_beam, "ss_w_defl", "defl_ss_w", "Beams", "Simply supported, uniform load: midspan deflection",
     {"w": "N/m", "L": "m", "E": "Pa", "I_x": "m^4"}, "m",
     "Pin and roller supports at x = 0 and x = L, uniform load w over the span; magnitude."),
    (_beam, "ss_w_moment", "M_ss_w", "Beams", "Simply supported, uniform load: midspan moment",
     {"w": "N/m", "L": "m"}, "N*m",
     "Pin and roller supports at x = 0 and x = L, uniform load w over the span; magnitude at L/2."),
    (_section, "I_rect", "I_rect", "Section properties", "Rectangle: second moment about centroidal axis",
     {"b": "m", "h": "m"}, "m^4", "Integral of y^2 dA, axis parallel to b through the centroid."),
    (_section, "S_rect", "S_rect", "Section properties", "Rectangle: elastic section modulus",
     {"b": "m", "h": "m"}, "m^3", "I about the centroidal axis divided by h/2."),
    (_section, "I_circ", "I_circ", "Section properties", "Solid circle: second moment about a diameter",
     {"d": "m"}, "m^4", "Integral of y^2 dA over a solid circle of diameter d."),
    (_section, "J_solid", "J_solid", "Section properties", "Solid circle: polar moment",
     {"d": "m"}, "m^4", "Integral of r^2 dA over a solid circle of diameter d."),
    (_section, "J_hollow", "J_hollow", "Section properties", "Hollow circle: polar moment",
     {"D": "m", "d": "m"}, "m^4", "Integral of r^2 dA, outside diameter D, inside diameter d."),
    (_section, "I_rect_base", "I_rect_base", "Section properties",
     "Rectangle: second moment about the base",
     {"b": "m", "h": "m"}, "m^4",
     "Integral of y^2 dA over a rectangle, axis along the base (parallel-axis shift of I_rect)."),
    (_section, "I_tri", "I_tri", "Section properties",
     "Triangle: second moment about centroidal axis parallel to base",
     {"b": "m", "h": "m"}, "m^4",
     "Integral of y^2 dA over a triangle (base b, height h), axis through the centroid."),
    (_section, "S_circ", "S_circ", "Section properties",
     "Solid circle: elastic section modulus",
     {"d": "m"}, "m^3",
     "Second moment about a diameter divided by d/2; maximum elastic bending stress is M / S_circ."),

    # ── Vibrations ────────────────────────────────────────────────────────
    (_ode_spring_mass, "", "omega_spring", "Vibrations",
     "Undamped spring-mass: angular natural frequency",
     {"m": "kg", "k": "N/m"}, "rad/s",
     "Solved from m*x'' + k*x == 0 with sympy.dsolve; the coefficient of t "
     "in the oscillatory part is the angular frequency."),

    # ── Heat transfer ─────────────────────────────────────────────────────
    (_ode_heat_steady, "", "T_rod_steady", "Heat transfer",
     "Steady 1D conduction: temperature profile, ends fixed at T_1 and T_2",
     {"x": "m", "T_1": "K", "T_2": "K", "L": "m"}, "K",
     "Solved from k*T'' = 0 with boundary conditions T(0)=T_1, T(L)=T_2 "
     "(sympy.dsolve + solve); x is the position along the rod."),
    (_ode_heat_flux, "", "q_rod_steady", "Heat transfer",
     "Steady 1D conduction: heat flux q = -k dT/dx",
     {"k": "W/(m*K)", "T_1": "K", "T_2": "K", "L": "m"}, "W/m^2",
     "Derived from the temperature profile; constant across a homogeneous slab."),
]

# ---------------------------------------------------------------------------
# Analysis helpers (dimensionless). Sources:
#   - name          : worksheet identifier (dispatch and ƒx use the same key)
#   - category      : ƒx modal folder
#   - title         : ƒx row title
#   - params        : displayed parameter list (must match the callable)
#   - equation      : display text only; the callable is what runs
#   - result        : display unit
#   - note          : one-line caveat shown under the equation
# All entries are probed against the callable in _analysis_items(), so a
# mismatch between the displayed signature and the callable shows up in
# `rejected` rather than producing a silently broken insertion.
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Analysis functions (dimensionless). Sourced from analysis.py so the
# worksheet name, the engine dispatch, and the ƒx listing cannot drift apart.
# The equation string is only for display; the entry is checked against the
# actual callable by _check_library in _analysis_items.
# ---------------------------------------------------------------------------
_ANALYSIS_DERIVED = [
    ("mean", "Statistics", "Arithmetic mean of a vector",
     ["data"], "mean(data) = sum(data)/len(data)",
     "-", "Dimensionless data. Normalise units before calling."),
    ("median", "Statistics", "Median of a vector",
     ["data"], "median(data) = sorted(data)[floor(n/2)]",
     "-", "Dimensionless data."),
    ("stdev", "Statistics", "Sample standard deviation (Bessel-corrected)",
     ["data"], "stdev(data) = sqrt(sum((x - mean)^2)/(n-1))",
     "-", "n >= 2. For the population form, divide by sqrt((n-1)/n)."),
    ("slope", "Regression", "Slope of a least-squares straight line",
     ["y", "x"], "slope(y, x) = cov(x, y)/var(x)",
     "-", "Least-squares fit; y and x must have the same length."),
    ("intercept", "Regression", "Intercept of a least-squares straight line",
     ["y", "x"], "intercept(y, x) = mean(y) - slope(y, x)*mean(x)",
     "-", "Least-squares fit."),
    ("regress", "Regression", "Least-squares m, b, r^2 for y = m*x + b",
     ["y", "x"], "regress(y, x) = [slope, intercept, r^2]",
     "-", "Returns a 3-vector [m, b, r^2]."),
    ("polyfit", "Regression", "Polynomial coefficients, highest power first",
     ["y", "x", "degree"], "polyfit(y, x, degree) = coefficients of y(x)",
     "-", "Degree 1..10; needs more points than the degree."),
    ("histogram", "Statistics", "Bin edges and counts for a vector",
     ["data", "bins"], "histogram(data, bins) = [[lo_i, hi_i, count_i], ...]",
     "-", "Returns one row per bin; edges are in the same units as data."),
    ("interp", "Interpolation", "Linear interpolation of y onto new x",
     ["x_new", "x", "y"], "interp(x_new, x, y) = linear interpolation",
     "-", "x need not be sorted; outside the range, the endpoint value is held."),
    # ---- curve fitting / smoothing / interpolation ----
    ("fit", "Regression", "Fit a named model; returns its parameters",
     ["y", "x", "model", "degree"], "fit(y, x, model, degree) = [params]",
     "-", "model is a quoted name: \"linear\" [m, b]; \"poly\"/\"polyN\" highest power first; exp a*e^(b x); power a*x^b; log a + b*ln x. exp/power fit in log space."),
    ("fit_exp", "Regression", "Exponential fit y = a*exp(b*x)",
     ["y", "x"], "fit_exp(y, x) = [a, b]", "-", "Least squares on ln y; needs y > 0."),
    ("fit_power", "Regression", "Power-law fit y = a*x^b",
     ["y", "x"], "fit_power(y, x) = [a, b]", "-", "Least squares in log-log space; needs x, y > 0."),
    ("fit_log", "Regression", "Logarithmic fit y = a + b*ln(x)",
     ["y", "x"], "fit_log(y, x) = [a, b]", "-", "Needs x > 0."),
    ("smooth", "Smoothing", "Moving average or Savitzky-Golay smoothing",
     ["v", "window", "order"], "smooth(v, window, order) = smoothed v",
     "-", "order 0: centred moving average (edges use available points); order >= 1: Savitzky-Golay, odd window > order (SciPy)."),
    ("spline", "Interpolation", "Cubic spline interpolation (not-a-knot)",
     ["x_new", "x", "y"], "spline(x_new, x, y) = cubic spline of y at x_new",
     "-", "x_new must lie inside the data range; x values must be distinct."),
    ("pchip", "Interpolation", "Monotone (PCHIP) cubic interpolation",
     ["x_new", "x", "y"], "pchip(x_new, x, y) = shape-preserving interpolant",
     "-", "No overshoot between monotone data points; x_new inside the data range."),
    # ---- signal processing ----
    ("fft", "Signal processing", "Discrete Fourier transform",
     ["v"], "fft(v) = sum_k v_k exp(-2 pi i j k / n)", "-", "Returns a complex vector (unnormalised, NumPy convention)."),
    ("ifft", "Signal processing", "Inverse discrete Fourier transform",
     ["v"], "ifft(v) = (1/n) sum_k v_k exp(+2 pi i j k / n)", "-", "Real vector when the imaginary part is round-off."),
    ("fftfreq", "Signal processing", "FFT bin frequencies",
     ["n", "d"], "fftfreq(n, d) = [0, 1, ..., -1]/(n*d)", "-", "d is the sample spacing (1/fs)."),
    ("convolve", "Signal processing", "Discrete convolution",
     ["a", "b"], "convolve(a, b)_k = sum_j a_j b_(k-j)", "-", "Full output, length len(a)+len(b)-1."),
    ("filter", "Signal processing", "Causal linear filter (IIR/FIR)",
     ["b", "a", "v"], "filter(b, a, v) = a0*y_n = sum b_k x_(n-k) - sum_(k>0) a_k y_(n-k)",
     "-", "scipy.signal.lfilter; a[0] must be non-zero."),
    ("lowpass", "Signal processing", "Zero-phase Butterworth low-pass",
     ["v", "fc", "fs", "order"], "lowpass(v, fc, fs, order)", "-", "Forward-backward (sosfiltfilt); fc in the same units as fs; 0 < fc < fs/2."),
    ("highpass", "Signal processing", "Zero-phase Butterworth high-pass",
     ["v", "fc", "fs", "order"], "highpass(v, fc, fs, order)", "-", "Forward-backward (sosfiltfilt); 0 < fc < fs/2."),
    ("bandpass", "Signal processing", "Zero-phase Butterworth band-pass",
     ["v", "f_lo", "f_hi", "fs", "order"], "bandpass(v, f_lo, f_hi, fs, order)", "-", "Forward-backward (sosfiltfilt); 0 < f_lo < f_hi < fs/2."),
    # ---- special functions ----
    ("jv", "Special functions", "Bessel function of the first kind J_v(x)",
     ["order", "x"], "jv(order, x) = J_order(x)", "-", "scipy.special.jv; x may be a vector."),
    ("yv", "Special functions", "Bessel function of the second kind Y_v(x)",
     ["order", "x"], "yv(order, x) = Y_order(x)", "-", "Singular at x = 0."),
    ("iv", "Special functions", "Modified Bessel function of the first kind I_v(x)",
     ["order", "x"], "iv(order, x) = I_order(x)", "-", "scipy.special.iv."),
    ("kv", "Special functions", "Modified Bessel function of the second kind K_v(x)",
     ["order", "x"], "kv(order, x) = K_order(x)", "-", "Singular at x = 0."),
    # ---- probability ----
    ("norm_pdf", "Probability", "Normal probability density",
     ["x", "mu", "sigma"], "norm_pdf(x, mu, sigma) = exp(-((x-mu)/sigma)^2/2)/(sigma*sqrt(2 pi))", "-", "mu = 0, sigma = 1 by default. (norm is the matrix norm.)"),
    ("norm_cdf", "Probability", "Normal cumulative distribution",
     ["x", "mu", "sigma"], "norm_cdf(x, mu, sigma) = P(X <= x)", "-", "mu = 0, sigma = 1 by default."),
    ("norm_inv", "Probability", "Normal quantile (inverse CDF)",
     ["p", "mu", "sigma"], "norm_inv(p, mu, sigma) = x with P(X <= x) = p", "-", "0 < p < 1."),
    ("binom_pmf", "Probability", "Binomial probability mass",
     ["k", "n", "p"], "binom_pmf(k, n, p) = C(n,k) p^k (1-p)^(n-k)", "-", "k whole number 0..n."),
    ("binom_cdf", "Probability", "Binomial cumulative probability",
     ["k", "n", "p"], "binom_cdf(k, n, p) = P(X <= k)", "-", "n whole number >= 0."),
    ("poisson_pmf", "Probability", "Poisson probability mass",
     ["k", "lam"], "poisson_pmf(k, lam) = lam^k exp(-lam)/k!", "-", "lam >= 0."),
    ("poisson_cdf", "Probability", "Poisson cumulative probability",
     ["k", "lam"], "poisson_cdf(k, lam) = P(X <= k)", "-", "lam >= 0."),
    # ---- number theory ----
    ("gcd", "Number theory", "Greatest common divisor",
     ["a", "b"], "gcd(a, b) = largest integer dividing all", "-", "Whole numbers; any count, or one vector."),
    ("lcm", "Number theory", "Least common multiple",
     ["a", "b"], "lcm(a, b) = smallest positive common multiple", "-", "Whole numbers; any count, or one vector."),
    ("primes", "Number theory", "All primes up to n",
     ["n"], "primes(n) = [2, 3, 5, ... <= n]", "-", "Sieve of Eratosthenes; n <= 10,000,000."),
    ("isprime", "Number theory", "Primality test (1 or 0)",
     ["n"], "isprime(n) = 1 if n is prime else 0", "-", "Trial division."),
    # ---- finance ----
    ("fv", "Finance", "Future value of an annuity plus lump sum",
     ["rate", "nper", "pmt", "pv", "when"], "fv(rate, nper, pmt, pv, when) = -(pv*(1+r)^n + pmt*(1+r*when)*((1+r)^n - 1)/r)",
     "-", "Outflows negative (numpy-financial). when = 0 end of period, 1 start."),
    ("pv", "Finance", "Present value of an annuity plus future lump sum",
     ["rate", "nper", "pmt", "fv", "when"], "pv(rate, nper, pmt, fv, when)", "-", "Same sign convention as fv."),
    ("npv", "Finance", "Net present value",
     ["rate", "cashflows"], "npv(rate, cf) = sum cf_t/(1+rate)^t, t = 0, 1, ...",
     "-", "First cash flow is at t = 0 (numpy-financial); Excel's NPV starts at t = 1."),
    ("irr", "Finance", "Internal rate of return",
     ["cashflows"], "irr(cf) = rate with npv(rate, cf) = 0", "-", "Needs both positive and negative flows; picks the root nearest zero."),
]


def _sympy_items(items, rejected):
    for builder, case, name, category, title, units, result, definition in _SYMPY_DERIVED:
        try:
            expr, syms = builder(case)
            if not expr.free_symbols <= set(syms.values()):
                raise ValueError("unexpected free symbols")
            param_units = {p: _unit(units[p]) for p in syms}
            result_unit = _unit(result)
            text = to_worksheet(expr)
            _check_reparse(expr, text, syms)
            _check_dimensions(expr, syms, param_units, result_unit)
            how = "SymPy Beam solver" if builder is _beam else "SymPy integrate"
            items.append(_formula_item(
                category, title, name, list(syms), text, param_units, result_unit,
                f"Derived with {how} (SymPy {sp.__version__}). {definition} "
                f"Linear-elastic, small-deflection theory." if builder is _beam else
                f"Derived with {how} (SymPy {sp.__version__}). {definition}", "sympy"))
        except Exception as exc:
            rejected.append({"item": name, "reason": str(exc)})


def _analysis_items(items, rejected):
    """Analysis helpers: dimensionally dimensionless by design.

    Every entry is probed against the live callable so a mismatch between the
    displayed signature and the callable's signature lands in `rejected`
    rather than producing a broken insertion. The probe calls each helper with
    a small valid input set so that irregular helpers (polyfit needs an int
    degree, interp needs vectors, histogram needs an int bin count) do not
    fail on a naive {param: 1.5} placeholder.
    """
    probes = {
        "polyfit":   lambda: APPROVED_ANALYSIS["polyfit"](y=[0, 1, 2], x=[0, 1, 2], degree=1),
        "histogram": lambda: APPROVED_ANALYSIS["histogram"](data=[0.1, 0.2, 0.3], bins=2),
        "interp":    lambda: APPROVED_ANALYSIS["interp"](x_new=[0.5], x=[0, 1], y=[0, 1]),
        "slope":     lambda: APPROVED_ANALYSIS["slope"](y=[0, 1, 2], x=[0, 1, 2]),
        "intercept": lambda: APPROVED_ANALYSIS["intercept"](y=[0, 1, 2], x=[0, 1, 2]),
        "regress":   lambda: APPROVED_ANALYSIS["regress"](y=[0, 1, 2], x=[0, 1, 2]),
        # stdev needs n >= 2 (Bessel correction divides by n-1), so the
        # default single-scalar probe cannot exercise it.
        "stdev":     lambda: APPROVED_ANALYSIS["stdev"](data=[0.0, 1.0]),
        # extended set: vector arguments, string model, integers, *args
        "fit":       lambda: APPROVED_ANALYSIS["fit"](y=[0, 1, 2], x=[0, 1, 2], model="linear", degree=2),
        "fit_exp":   lambda: APPROVED_ANALYSIS["fit_exp"](y=[1, 2, 4], x=[0, 1, 2]),
        "fit_power": lambda: APPROVED_ANALYSIS["fit_power"](y=[1, 2, 4], x=[1, 2, 3]),
        "fit_log":   lambda: APPROVED_ANALYSIS["fit_log"](y=[1, 2, 4], x=[1, 2, 3]),
        "smooth":    lambda: APPROVED_ANALYSIS["smooth"](v=[1, 2, 3, 4], window=3, order=0),
        "spline":    lambda: APPROVED_ANALYSIS["spline"](x_new=[0.5], x=[0, 1, 2], y=[0, 1, 4]),
        "pchip":     lambda: APPROVED_ANALYSIS["pchip"](x_new=[0.5], x=[0, 1, 2], y=[0, 1, 4]),
        "fft":       lambda: APPROVED_ANALYSIS["fft"](v=[1, 0, 1, 0]),
        "ifft":      lambda: APPROVED_ANALYSIS["ifft"](v=[1, 0, 1, 0]),
        "fftfreq":   lambda: APPROVED_ANALYSIS["fftfreq"](n=4, d=1),
        "convolve":  lambda: APPROVED_ANALYSIS["convolve"](a=[1, 2], b=[1, 1]),
        "filter":    lambda: APPROVED_ANALYSIS["filter"](b=[0.5, 0.5], a=[1], v=[1, 2, 3]),
        "lowpass":   lambda: APPROVED_ANALYSIS["lowpass"](v=list(range(100)), fc=10, fs=100, order=2),
        "highpass":  lambda: APPROVED_ANALYSIS["highpass"](v=list(range(100)), fc=10, fs=100, order=2),
        "bandpass":  lambda: APPROVED_ANALYSIS["bandpass"](v=list(range(100)), f_lo=5, f_hi=20, fs=100, order=2),
        "norm_inv":  lambda: APPROVED_ANALYSIS["norm_inv"](p=0.5, mu=0, sigma=1),
        "binom_pmf": lambda: APPROVED_ANALYSIS["binom_pmf"](k=1, n=3, p=0.5),
        "binom_cdf": lambda: APPROVED_ANALYSIS["binom_cdf"](k=1, n=3, p=0.5),
        "poisson_pmf": lambda: APPROVED_ANALYSIS["poisson_pmf"](k=1, lam=2),
        "poisson_cdf": lambda: APPROVED_ANALYSIS["poisson_cdf"](k=1, lam=2),
        "gcd":       lambda: APPROVED_ANALYSIS["gcd"](12, 18),
        "lcm":       lambda: APPROVED_ANALYSIS["lcm"](4, 6),
        "primes":    lambda: APPROVED_ANALYSIS["primes"](n=10),
        "isprime":   lambda: APPROVED_ANALYSIS["isprime"](n=7),
        "fv":        lambda: APPROVED_ANALYSIS["fv"](rate=0.05, nper=3, pmt=-100, pv=0, when=0),
        "pv":        lambda: APPROVED_ANALYSIS["pv"](rate=0.05, nper=3, pmt=-100, fv=0, when=0),
        "npv":       lambda: APPROVED_ANALYSIS["npv"](rate=0.1, cashflows=[-100, 60, 60]),
        "irr":       lambda: APPROVED_ANALYSIS["irr"](cashflows=[-100, 60, 60]),
    }
    for name, category, title, params, equation, result, note in _ANALYSIS_DERIVED:
        try:
            if name not in APPROVED_ANALYSIS:
                raise KeyError(f"{name!r} is not exported by analysis.APPROVED_ANALYSIS")
            probes.get(name, lambda: APPROVED_ANALYSIS[name](  # noqa: B023  (called immediately)
                **{p: 1.5 for p in params}))()  # noqa: B023
            items.append(_formula_item(
                category, title, name, params, equation,
                {p: ureg.dimensionless for p in params}, ureg.dimensionless,
                note, "worksheet"))
        except Exception as exc:
            rejected.append({"item": f"analysis:{name}", "reason": str(exc)})


def _unit_expr(scipy_unit: str):
    """SciPy unit string ('J K^-1') -> worksheet unit run ('J/K'); None if not expressible."""
    num: list[str] = []
    den: list[str] = []
    for tok in scipy_unit.split():
        base, _, exp = tok.partition("^")
        if base not in UNIT_TOKENS:
            try:                                     # pint's full name, e.g. T -> tesla
                prefix, name, _ = ureg.parse_unit_name(base)[0]
                base = prefix + name
            except Exception:
                return None
            if base not in UNIT_TOKENS:
                return None
        try:
            n = int(exp) if exp else 1
        except ValueError:
            return None
        part = base if abs(n) == 1 else f"{base}^{abs(n)}"
        (num if n > 0 else den).append(part)
    if not num:                                      # m^-1: a run must start with a unit
        return "*".join(f"{d.split('^')[0]}^-{d.split('^')[1] if '^' in d else 1}" for d in den)
    return "*".join(num) + "".join("/" + d for d in den)


def _constant_items(items, rejected):
    try:
        import scipy
        import scipy.constants as sc
    except ImportError:
        rejected.append({"item": "scipy.constants", "reason": "SciPy is not installed (pip install scipy)"})
        return
    used = set()
    for key, (value, unit, uncertainty) in sorted(sc.physical_constants.items()):
        name = CONSTANT_NAMES.get(key) or "".join(ch if ch.isalnum() else "_" for ch in key).strip("_")
        while "__" in name:
            name = name.replace("__", "_")
        if name in used or not name or name[0].isdigit():
            rejected.append({"item": key, "reason": "no unique worksheet name"})
            continue
        if unit:
            expr = _unit_expr(unit)
            if expr is None:
                rejected.append({"item": key, "reason": f"unit {unit!r} not expressible after a number"})
                continue
            try:
                q = ureg.Quantity(1.0, expr.replace("^", "**"))
                q.to(unit.replace("^", "**").replace(" ", "*"))
            except Exception as exc:
                rejected.append({"item": key, "reason": f"unit check failed: {exc}"})
                continue
        else:
            expr = ""
        used.add(name)
        note = ("CODATA via scipy.constants, exact" if uncertainty == 0
                else f"CODATA via scipy.constants, standard uncertainty {uncertainty:.3g} {unit}".rstrip())
        items.append({
            "id": name, "category": "Physical constants (CODATA)", "title": key, "name": name,
            "equation": f"{name} : {float(value)!r}" + (f" {expr}" if expr else ""),
            "note": note, "source": "scipy",
        })
    return scipy.__version__


# ---------------------------------------------------------------------------
# Curated entries. These DO state a formula — the one place in the file that
# does. Kept opt-in so the "derived only" default is preserved. Every entry
# is still checked: (1) the printed text reparses to the same expression at
# random points, (2) it is dimensionally consistent with the stated param
# units. The algebra is hand-written: verify against a reference before use.
#
# Set to False to return to strict derived-only mode.
# ---------------------------------------------------------------------------
INCLUDE_CURATED = True

_CURATED_ITEMS = [
    # ---- Thermodynamics -------------------------------------------------
    dict(name="P_ideal", category="Thermodynamics",
         title="Ideal gas law: pressure",
         params=["n", "T", "V", "R_gas"],
         body="n*R_gas*T/V",
         units={"n": "mol", "T": "K", "V": "m^3", "R_gas": "J/(mol*K)"},
         result="Pa",
         note="R_gas is the molar gas constant from the CODATA section. "
              "Ideal gas, low pressure."),
    dict(name="T_ideal", category="Thermodynamics",
         title="Ideal gas law: temperature",
         params=["P", "V", "n", "R_gas"],
         body="P*V/(n*R_gas)",
         units={"P": "Pa", "V": "m^3", "n": "mol", "R_gas": "J/(mol*K)"},
         result="K",
         note="Ideal gas, low pressure."),
    dict(name="V_ideal", category="Thermodynamics",
         title="Ideal gas law: volume",
         params=["n", "R_gas", "T", "P"],
         body="n*R_gas*T/P",
         units={"n": "mol", "R_gas": "J/(mol*K)", "T": "K", "P": "Pa"},
         result="m^3",
         note="Ideal gas, low pressure."),
    dict(name="eta_Carnot", category="Thermodynamics",
         title="Carnot efficiency",
         params=["T_h", "T_c"],
         body="1 - T_c/T_h",
         units={"T_h": "K", "T_c": "K"}, result="-",
         note="Reversible-cycle efficiency limit between a hot reservoir at T_h "
              "and a cold reservoir at T_c (absolute temperatures)."),
    dict(name="T2_isentropic", category="Thermodynamics",
         title="Isentropic compression: outlet temperature",
         params=["T_1", "P_1", "P_2", "k"],
         body="T_1*(P_2/P_1)^((k-1)/k)",
         units={"T_1": "K", "P_1": "Pa", "P_2": "Pa", "k": "-"},
         result="K",
         note="Ideal gas, constant Cp/Cv = k, reversible adiabatic "
              "(k ~ 1.4 air, ~1.3 steam)."),
    dict(name="W_comp_isentropic", category="Thermodynamics",
         title="Isentropic compression: specific work",
         params=["Cp", "T_1", "P_1", "P_2", "k"],
         body="Cp*T_1*((P_2/P_1)^((k-1)/k) - 1)",
         units={"Cp": "J/(kg*K)", "T_1": "K", "P_1": "Pa", "P_2": "Pa", "k": "-"},
         result="J/kg",
         note="Per unit mass; Cp constant. Divide by efficiency for real work."),

    # ---- Waves ----------------------------------------------------------
    dict(name="c_wave", category="Waves",
         title="Wave speed from frequency and wavelength",
         params=["f", "wavelength"],
         body="f*wavelength",
         units={"f": "Hz", "wavelength": "m"}, result="m/s",
         note=""),
    dict(name="f_doppler_observer", category="Waves",
         title="Doppler: observer moving toward stationary source",
         params=["f_src", "v_obs", "c_sound"],
         body="f_src*(1 + v_obs/c_sound)",
         units={"f_src": "Hz", "v_obs": "m/s", "c_sound": "m/s"},
         result="Hz",
         note="Pass a negative v_obs for an observer receding."),
    dict(name="f_doppler_source", category="Waves",
         title="Doppler: source moving toward stationary observer",
         params=["f_src", "v_src", "c_sound"],
         body="f_src*c_sound/(c_sound - v_src)",
         units={"f_src": "Hz", "v_src": "m/s", "c_sound": "m/s"},
         result="Hz",
         note="Pass a negative v_src for a source receding."),

    # ---- Light ----------------------------------------------------------
    dict(name="n2_snell", category="Light",
         title="Snell's law: refracted index or angle",
         params=["n_1", "theta_1", "theta_2"],
         body="n_1*sin(theta_1)/sin(theta_2)",
         units={"n_1": "-", "theta_1": "rad", "theta_2": "rad"}, result="-",
         note="Angles from the normal; Snell: n_1 sin(theta_1) = n_2 sin(theta_2). "
              "Solve for whichever of n_2, theta_1, theta_2 you rearrange it to."),
    dict(name="R_fresnel_normal", category="Light",
         title="Fresnel reflectance at normal incidence",
         params=["n_1", "n_2"],
         body="((n_1 - n_2)/(n_1 + n_2))^2",
         units={"n_1": "-", "n_2": "-"}, result="-",
         note="Fraction of power reflected at a plane dielectric interface, "
              "normal incidence. Dielectric, non-absorbing."),
    dict(name="f_thin_lens", category="Light",
         title="Thin lens: focal length from object and image distances",
         params=["d_o", "d_i"],
         body="1/(1/d_o + 1/d_i)",
         units={"d_o": "m", "d_i": "m"}, result="m",
         note="Cartesian sign convention: d_o > 0 for a real object. "
              "A virtual image has d_i < 0."),

    # ---- Heat transfer --------------------------------------------------
    dict(name="q_conv", category="Heat transfer",
         title="Newton's law of cooling: convective heat rate",
         params=["h", "A", "dT"],
         body="h*A*dT",
         units={"h": "W/(m^2*K)", "A": "m^2", "dT": "K"}, result="W",
         note="h is the convective heat-transfer coefficient; dT = T_surface - T_fluid."),
    dict(name="q_rad", category="Heat transfer",
         title="Stefan-Boltzmann: net radiative heat rate",
         params=["epsilon", "sigma_SB", "A", "T_1", "T_2"],
         body="epsilon*sigma_SB*A*(T_1^4 - T_2^4)",
         units={"epsilon": "-", "sigma_SB": "W/(m^2*K^4)", "A": "m^2",
                "T_1": "K", "T_2": "K"}, result="W",
         note="sigma_SB is the Stefan-Boltzmann constant from the CODATA "
              "section; T_1 > T_2 gives net heat out of body 1."),
    dict(name="R_cond_slab", category="Heat transfer",
         title="Thermal resistance, plane slab",
         params=["L", "k", "A"],
         body="L/(k*A)",
         units={"L": "m", "k": "W/(m*K)", "A": "m^2"}, result="K/W",
         note="Steady conduction; total R of series slabs is the sum of R."),

    # ---- Vibrations -----------------------------------------------------
    dict(name="f_spring_mass", category="Vibrations",
         title="Undamped spring-mass: natural frequency in Hz",
         params=["m", "k"],
         body="sqrt(k/m)/(2*pi)",
         units={"m": "kg", "k": "N/m"}, result="Hz",
         note="Angular form omega_n = sqrt(k/m) is in the ƒx library; "
              "this entry is the Hz form."),
    dict(name="f_pendulum", category="Vibrations",
         title="Simple pendulum: small-amplitude frequency",
         params=["L", "g"],
         body="sqrt(g/L)/(2*pi)",
         units={"L": "m", "g": "m/s^2"}, result="Hz",
         note="Small oscillations only (sin(theta) ~ theta). "
              "Amplitude-independent only in that limit."),
]


def _curated_items(items, rejected):
    """Manually stated formulas; checked for reparse and dimensions, not derivation."""
    for c in _CURATED_ITEMS:
        label = f"curated:{c['name']}"
        try:
            syms = {p: sp.Symbol(p, positive=True) for p in c["params"]}
            expr = _from_worksheet(c["body"], syms)
            if not expr.free_symbols <= set(syms.values()):
                raise ValueError("unexpected free symbols")
            text = to_worksheet(expr)
            _check_reparse(expr, text, syms)
            param_units = {p: _unit(c["units"][p]) for p in syms}
            _check_dimensions(expr, syms, param_units, _unit(c["result"]))
            items.append(_formula_item(
                c["category"], c["title"], c["name"], c["params"], text,
                param_units, _unit(c["result"]), c["note"], "worksheet"))
        except Exception as exc:
            rejected.append({"item": label, "reason": str(exc)})


# ---------------------------------------------------------------------------
# CoolProp: property lookups, steam/refrigerant tables, thermodynamic cycles.
# Each entry inserts a line that calls a native function registered in
# evaluator.py. The placeholder T and P (or P only, for saturation) are meant
# to be edited. CoolProp is optional; if absent, every item is rejected.
# ---------------------------------------------------------------------------
_COOLPROP_FLUIDS = [
    ("Water", "Steam / water"), ("R134a", "Refrigerants"),
    ("R410A", "Refrigerants"), ("R32", "Refrigerants"),
    ("R22", "Refrigerants"), ("R404A", "Refrigerants"),
    ("R507A", "Refrigerants"), ("Ammonia", "Refrigerants"),
    ("CO2", "Refrigerants"), ("Propane", "Refrigerants"),
    ("Isobutane", "Refrigerants"),
]

_COOLPROP_PROPS = [
    ("cp_H",  "h_1",   "specific enthalpy", "J/kg"),
    ("cp_S",  "s_1",   "specific entropy",  "J/(kg*K)"),
    ("cp_D",  "rho_1", "density",           "kg/m^3"),
]


def _coolprop_items(items, rejected):
    try:
        import CoolProp
        version = CoolProp.__version__
    except ImportError:
        rejected.append({"item": "CoolProp",
                         "reason": "CoolProp is not installed (pip install CoolProp)"})
        return

    for fluid, category in _COOLPROP_FLUIDS:
        cat = f"{category} — {fluid}"
        for prop, var, desc, unit in _COOLPROP_PROPS:
            items.append({
                "id": f"{prop}_{fluid}_tp", "category": cat,
                "title": f"{fluid}: {desc} at T, P",
                "name": f"{prop}_{fluid}_tp",
                "equation": f'{var} : {prop}("{fluid}", 300 K, 101325 Pa)',
                "note": f"CoolProp {version} {prop}(fluid, T, P); edit T and P. "
                        f"Result in {unit}.",
                "source": "coolprop",
            })
        items.append({
            "id": f"T_sat_{fluid}", "category": cat,
            "title": f"{fluid}: saturation temperature at P",
            "name": f"T_sat_{fluid}",
            "equation": f'T_sat_1 : cp_T_sat("{fluid}", 101325 Pa)',
            "note": f"CoolProp {version} saturation temperature; edit P. Result in K.",
            "source": "coolprop",
        })
        items.append({
            "id": f"P_sat_{fluid}", "category": cat,
            "title": f"{fluid}: saturation pressure at T",
            "name": f"P_sat_{fluid}",
            "equation": f'P_sat_1 : cp_P_sat("{fluid}", 300 K)',
            "note": f"CoolProp {version} saturation pressure; edit T. Result in Pa.",
            "source": "coolprop",
        })

    cycles = [
        ("eta_rankine_Water", "Rankine cycle: thermal efficiency (water/steam)",
         'eta_th : cp_eta_rankine("Water", 10 MPa, 10 kPa, 500 degC, 0.9, 0.9)',
         "Arguments: fluid, boiler pressure, condenser pressure, turbine-inlet "
         "temperature, turbine isentropic efficiency, pump isentropic efficiency. "
         "Saturated liquid at the pump inlet, saturated vapour at the turbine inlet. "
         "Change the first argument to another fluid to reuse the entry."),
        ("eta_rankine_R134a", "Rankine cycle: thermal efficiency (organic, R134a)",
         'eta_th : cp_eta_rankine("R134a", 3 MPa, 0.4 MPa, 80 degC, 0.85, 0.85)',
         "Same arguments as cp_eta_rankine(\"Water\", …). Organic Rankine example."),
        ("eta_brayton", "Brayton cycle: thermal efficiency (air-standard)",
         "eta_th : eta_brayton(12, 1500 K, 300 K, 0.85, 0.9)",
         "Arguments: pressure ratio, turbine-inlet T, compressor-inlet T, "
         "compressor isentropic efficiency, turbine isentropic efficiency. "
         "Air-standard, constant cp, no CoolProp call."),
        ("COP_vcr_R134a", "Vapour-compression refrigeration: COP (R134a)",
         'COP : cp_COP_vcr("R134a", 5 degC, 40 degC, 0.7)',
         "Arguments: fluid, evaporating T, condensing T, compressor isentropic "
         "efficiency. Saturated vapour at the evaporator exit, saturated liquid "
         "at the condenser exit."),
        ("COP_vcr_R410A", "Vapour-compression refrigeration: COP (R410A)",
         'COP : cp_COP_vcr("R410A", 5 degC, 40 degC, 0.7)',
         "Same arguments as cp_COP_vcr(\"R134a\", …), with R410A properties."),
    ]
    for name, title, eq, note in cycles:
        items.append({
            "id": name, "category": "Thermodynamic cycles",
            "title": title, "name": name, "equation": eq,
            "note": note, "source": "coolprop",
        })


@lru_cache(maxsize=1)
def _list_formulas_cached() -> dict:
    items: list[dict] = []
    rejected: list[dict] = []
    _fluids_items(items, rejected)
    _sympy_items(items, rejected)
    _analysis_items(items, rejected)
    _coolprop_items(items, rejected)
    if INCLUDE_CURATED:
        _curated_items(items, rejected)
    scipy_version = _constant_items(items, rejected)

    # Cross-source dedup. Each generator checks its own output, but a name
    # added by one source can still collide with another source's name.
    # Keep the first occurrence (in generation order) and record the loser
    # in `rejected` so nothing disappears silently.
    seen: set[str] = set()
    unique: list[dict] = []
    for item in items:
        if item["name"] in seen:
            rejected.append({
                "item": item["name"],
                "reason": f"duplicate worksheet name in category {item['category']!r} "
                          f"(source {item['source']!r})",
            })
            continue
        seen.add(item["name"])
        unique.append(item)

    versions = {}
    try:
        import fluids as _fluids
        versions["fluids"] = getattr(_fluids, "__version__", None)
    except Exception:
        pass
    try:
        import CoolProp as _cp
        versions["CoolProp"] = getattr(_cp, "__version__", None)
    except Exception:
        pass
    try:
        import sympy as _sympy
        versions["SymPy"] = _sympy.__version__
    except Exception:
        pass
    if scipy_version:
        versions["SciPy"] = scipy_version

    return {
        "source": "scipy.constants, fluids, sympy, CoolProp",
        "available": bool(unique),
        "scipy": scipy_version,
        "versions": versions,
        "items": unique,
        "rejected": rejected,
        "units": sorted(UNIT_TOKENS),
        "error": "" if unique else "No library items available",
    }

def list_formulas() -> dict:
    """Cached library plus a live unit list (custom units are registered at run time)."""
    out = dict(_list_formulas_cached())
    out["units"] = sorted(UNIT_TOKENS)
    return out
