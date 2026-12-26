"""Implicit multiplication must not split numbers or exponents."""
import math

import pytest

from calcbook.engine.parser import _preprocess
from helpers import evaluate


@pytest.mark.parametrize("src, expected", [
    ("2e-3", "2e-3"), ("1e3", "1e3"), ("4e18", "4e18"), ("3.5e4", "3.5e4"), ("2.5E-4*x", "2.5E-4*x"),
    ("x**2 == 4e18", "x**2 == 4e18"), ("(1e3)", "(1e3)"), (".5e-2", ".5e-2"), ("1.5E+3", "1.5E+3"),
])
def test_scientific_notation_is_left_alone(src, expected):
    assert _preprocess(src) == expected


@pytest.mark.parametrize("src, expected", [
    ("2e-3 MPa", "2e-3* MPa"), ("5e2 m", "5e2* m"), ("250 MPa", "250* MPa"), ("2x", "2*x"),
    ("3 (x)", "3* (x)"), ("(2)(3)", "(2)*(3)"), ("(a)(b)", "(a)*(b)"), ("2 e", "2* e"), ("3ex", "3*ex"),
    ("2(x+1)", "2*(x+1)"),
])
def test_implicit_multiplication_is_unchanged(src, expected):
    assert _preprocess(src) == expected


@pytest.mark.parametrize("expr, expected", [
    ("2e-3", 0.002), ("4e18", 4e18), ("2e-3 + 1", 1.002), ("1e3 * 2", 2000.0), ("2.5E-4 * 4", 0.001),
    ("(1e3)", 1000.0), ("2*e", 2 * math.e), ("2 e", 2 * math.e),
])
def test_values(expr, expected):
    r = evaluate(f"z : {expr}")
    assert r.num("z") == pytest.approx(expected)


def test_scientific_notation_with_units_and_in_constraints():
    r = evaluate("p : 2e-3 MPa", "x : 1000000000", "Given", "x^2 == 4e18", "sol : find(x)")
    assert r.num("p", "Pa") == pytest.approx(2000)
    assert r.num("sol") == pytest.approx(2e9, rel=1e-8)


def test_pint_default_format_does_not_warn():
    """Reloading units must not raise a DeprecationWarning (pint 0.26) — and must
    not leave pint's global application registry pointing at an orphaned UnitRegistry.

    importlib.reload() creates a NEW UnitRegistry and installs it as pint's
    application registry. Every module that already imported `ureg` still holds the
    old one, so a later test that mixes the two (e.g. test_templates.py running
    compute()) fails with 'Cannot operate with Quantity and Quantity of different
    registries'. Restore the original in a finally block.
    """
    import warnings
    import pint
    from calcbook.engine.units import ureg as original_ureg
    import calcbook.engine.units as units
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", DeprecationWarning)
            import importlib
            importlib.reload(units)
        assert str(units.ureg.meter) == "m"
    finally:
        units.ureg = original_ureg
        pint.set_application_registry(original_ureg)


@pytest.mark.parametrize("src, expected", [
    ("y'(t)", "y__d1(t)"), ("y''(t) + 4*y(t)", "y__d2(t) + 4*y(t)"), ("y'''(0) == 6", "y__d3(0) == 6"),
    ("x1'(t) == y_2'(t)", "x1__d1(t) == y_2__d1(t)"), ("y'(t) ^ 2", "y__d1(t) ** 2"), ("2*y'(t)", "2*y__d1(t)"),
])
def test_derivative_notation(src, expected):
    assert _preprocess(src) == expected


def test_derivative_notation_leaves_ordinary_expressions_alone():
    for src in ("f(x) + g(y)", "a*(b+c)", "A[0,1]", "x**2 == 4"):
        assert _preprocess(src) == src.replace("^", "**")


# --------------------------------------------------------------- string literals
from calcbook.engine.parser import parse as _parse
from calcbook.engine.errors import ParseError


def _ok(src):
    _parse(src)


def _bad(src):
    with pytest.raises(ParseError):
        _parse(src)


def test_preprocess_leaves_string_literals_untouched():
    assert _preprocess('H("a^b", 1)') == 'H("a^b", 1)'
    assert _preprocess("H('y''(t)', 1)") == "H('y''(t)', 1)"
    assert _preprocess('2 "m^2"') == '2 "m^2"'      # implicit multiplication stops at the quote


def test_bare_strings_and_arithmetic_are_rejected():
    _bad('"hello"')
    _bad('x + "hello"')
    _bad('H("Wa" + "ter", 1)')
    _bad('f("x")')                                    # f not a selector


def test_strings_are_allowed_only_inside_registered_selectors(monkeypatch):
    from calcbook.engine import parser as _p
    monkeypatch.setattr(_p, "SELECTOR_FUNCS", set())  # isolate from evaluator's registrations
    _bad('H("Water", 1)')                             # before registration
    _p.register_selector_functions({"H"})
    _ok('H("Water", 1)')
    _ok('f(H("Water", 1))')                           # as an argument to a regular call
    _bad('H(fluid="Water")')                          # keyword arg is not allowed
    _bad('H("Wa" + "ter")')                           # concat is not a bare literal


def test_strings_do_not_break_the_derivative_or_caret_rewrites():
    assert _preprocess("y'(t)") == "y__d1(t)"
    assert _preprocess('H("y\'(t)", 1)') == 'H("y\'(t)", 1)'

@pytest.mark.parametrize("src, expected", [
    ("3j", "3j"), ("1j", "1j"), (".5j", ".5j"), ("2 + 3j", "2 + 3j"),
    ("(2 + 3j) * (1 - 1j)", "(2 + 3j) * (1 - 1j)"),
    ("3jm", "3*jm"),            # j followed by a letter is still implicit multiplication
    ("2j", "2j"),
])
def test_complex_literals_are_not_split(src, expected):
    assert _preprocess(src) == expected


def test_complex_literal_multiplication_still_works():
    r = evaluate("w : (2 + 3j) * (1 - 1j)", "re_w : re(w)", "im_w : im(w)")
    assert r.num("re_w") == pytest.approx(5.0)
    assert r.num("im_w") == pytest.approx(1.0)