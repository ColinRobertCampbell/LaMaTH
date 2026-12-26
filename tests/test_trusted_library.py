"""Checks for the ƒx library and unit tokens (generated from trusted libraries)."""
import math
import re

import pytest

from calcbook.engine.units import UNIT_SYMBOLS, UNIT_TOKENS, mark_units, ureg
from calcbook.engine.formulas import list_formulas
from helpers import evaluate

sc = pytest.importorskip("scipy.constants")
fluids = pytest.importorskip("fluids")


class _Scope(dict):
    def __missing__(self, key):
        if key in UNIT_SYMBOLS:
            return UNIT_SYMBOLS[key]
        raise KeyError(key)


def _ev(expr, values=None):
    """Evaluate worksheet text with Python (stand-in for the worksheet parser)."""
    py = mark_units(expr).replace("^", "**")
    py = re.sub(r"(\d)\s+(unitsym_)", r"\1*\2", py)
    env = {"__builtins__": {}, "sqrt": lambda x: x ** 0.5,
           "ln": lambda x: math.log(float(x)), "pi": math.pi}
    return eval(py, env, _Scope(values or {}))


def _items():
    return {i["name"]: i for i in list_formulas()["items"]}


def test_unit_after_number_is_a_unit_even_if_variable_shadows():
    s = _Scope(m=_ev("1 kg"))
    s["a"] = _ev("9.81 m/s^2")
    assert eval("m*a", {}, s).to("N").magnitude == pytest.approx(9.81)


@pytest.mark.parametrize("text, units", [
    ("9.81 m/s^2", ["m", "s"]), ("200 kN*m", ["kN", "m"]), ("100 m / t", ["m"]),
    ("2 m*a", ["m"]), ("2 D", []), ("3 F", []), ("2 mu", []), ("5mm", ["mm"]),
    ("12 ksi", ["ksi"]), ("1 atm", ["atm"]), ("250 mm2", ["mm2"]),
])
def test_mark_units(text, units):
    assert re.findall(r"unitsym_(\w+)", mark_units(text)) == units


def test_every_token_resolves_through_pint():
    for tok in UNIT_TOKENS:
        assert isinstance(UNIT_SYMBOLS["unitsym_" + tok], ureg.Unit)


def test_constants_match_scipy():
    n = 0
    for it in list_formulas()["items"]:
        if it["source"] != "scipy":
            continue
        rhs = it["equation"].split(" : ", 1)[1]
        value, unit, _ = sc.physical_constants[it["title"]]
        ref = ureg.Quantity(value, unit.replace("^", "**").replace(" ", "*")) if unit else ureg.Quantity(value)
        q = ureg.Quantity(_ev(rhs))
        assert q.to(ref.units).magnitude == pytest.approx(ref.magnitude, rel=1e-12), it["equation"]
        n += 1
    assert n > 400


def _call(item, **values):
    body = item["equation"].split(" : ", 1)[1]
    return _ev(body, values)


@pytest.mark.parametrize("name, args", [
    ("Reynolds", dict(V=2.0, D=0.1, rho=1000.0, mu=1e-3)),
    ("Haaland", dict(Re=1e5, eD=1e-4)),
    ("Swamee_Jain_1976", dict(Re=1e5, eD=1e-4)),
    ("Churchill_1977", dict(Re=1e5, eD=1e-4)),
    ("Blasius", dict(Re=1e5)),
    ("dP_from_K", dict(K=0.5, rho=1000.0, V=2.0)),
])
def test_fluids_text_matches_library(name, args):
    import fluids.core, fluids.friction
    fn = getattr(fluids.core, name, None) or getattr(fluids.friction, name)
    assert float(_call(_items()[name], **args)) == pytest.approx(fn(**args), rel=1e-12)


def test_beam_formula_with_units():
    d = _call(_items()["defl_ss_w"], w=_ev("5 kN/m"), L=_ev("4 m"),
              E=_ev("200 GPa"), I_x=_ev("8e-6 m^4"))
    assert d.to("mm").magnitude == pytest.approx(5 * 5000 * 4**4 / (384 * 200e9 * 8e-6) * 1000)


def test_dimensionally_inconsistent_library_function_is_rejected():
    # fluids.core.Bond hard-codes g, so its symbolic form is not homogeneous.
    assert any(r["item"] == "fluids.core.Bond" for r in list_formulas()["rejected"])


# --------------------------------------------------------------- CoolProp (optional)
CoolProp = pytest.importorskip("CoolProp")


@pytest.mark.parametrize("prop, unit, ref", [
    # IAPWS-95 reference: h = 0 at the triple point (273.16 K), so at 300 K
    # compressed-liquid enthalpy is ~112.65 kJ/kg. (104.9 kJ/kg would be the
    # value at 298.15 K; that reference mismatch is what failed before.)
    ("cp_H",   "J/kg",      112650.0),
    ("cp_D",   "kg/m^3",     996.0),
    ("cp_Cp",  "J/(kg*K)",  4180.0),
])
def test_coolprop_water_at_300K_101325Pa(prop, unit, ref):
    from helpers import evaluate
    r = evaluate(f'v : {prop}("Water", 300 K, 101325 Pa)')
    assert r.ok(0), r.result(0).error
    assert r.num("v", unit) == pytest.approx(ref, rel=0.02)


def test_coolprop_saturation_and_rankine():
    from helpers import evaluate
    r = evaluate('Ts : cp_T_sat("Water", 101325 Pa)',
                 'Ps : cp_P_sat("Water", 373.124 K)',
                 'eta : cp_eta_rankine("Water", 10 MPa, 10 kPa, 500 degC, 0.9, 0.9)')
    assert r.num("Ts", "K") == pytest.approx(373.124, abs=1e-2)
    assert r.num("Ps", "Pa") == pytest.approx(101325, rel=1e-3)
    assert 0.25 < r.num("eta") < 0.45


def test_unknown_fluid_is_rejected_with_a_list():
    from helpers import evaluate
    r = evaluate('v : cp_H("Unobtainium", 300 K, 101325 Pa)')
    assert "Unknown fluid" in r.error(0)

def test_for_loop_result_feeds_analysis_functions():
    """A for(...) result is Quantity(Matrix); analysis helpers must accept it."""
    r = evaluate(
        "v : for(i, 0, 99, sin(2*pi*5*i/100))",
        "lp : lowpass(v, 10, 100, 4)",
        "hp : highpass(v, 10, 100, 4)",
        "bp : bandpass(v, 4, 15, 100, 4)",
        "sm : smooth(v, 5, 0)",
        "fq : fftfreq(100, 0.01)",
    )
    for i in range(5):
        assert r.ok(i), f"line {i}: {r.result(i).error}"


def test_analysis_vector_functions_round_trip_through_the_loop_wrapper():
    """lowpass(for(...)) must return the same type for(...) returns,
    so the output can be fed back into another analysis helper."""
    r = evaluate(
        "v : for(i, 0, 99, sin(2*pi*5*i/100))",
        "lp : lowpass(v, 10, 100, 4)",
        "mean_lp : mean(lp)",
    )
    assert r.ok(0) and r.ok(1) and r.ok(2), r.result(2).error


def test_carr_unwraps_dimensionless_quantity_matrix():
    from calcbook.engine.analysis import _carr
    import sympy as sp
    from calcbook.engine.units import ureg
    q = ureg.Quantity(sp.Matrix([1.0, 2.0, 3.0]), ureg.dimensionless)
    assert list(_carr(q, "v")) == [1 + 0j, 2 + 0j, 3 + 0j]

def test_fluids_functions_are_callable_by_name():
    """ƒx inserts `Reynolds(...)`; the evaluator must know that name."""
    from helpers import evaluate
    r = evaluate(
        "Re : Reynolds(2 m/s, 100 mm, 1000 kg/m^3, 0.001 Pa*s)",
        "Re =",
        "f : Blasius(1e5)",
        "f =",
        "fw : Haaland(1e5, 1e-4)",
        "fw =",
    )
    assert r.ok(0), r.result(0).error
    assert r.num("Re") == pytest.approx(200000, rel=1e-6)
    assert r.ok(2), r.result(2).error
    assert 0 < r.num("f") < 0.1
    assert r.ok(4), r.result(4).error
    assert 0 < r.num("fw") < 0.1