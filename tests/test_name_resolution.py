"""Names defined in the worksheet are never free symbols and never fall back to units."""
import pytest

from helpers import evaluate


# --------------------------------------------------------------- unit-symbol shadowing (was order dependent)
@pytest.mark.parametrize("lines", [
    ["t2 : m * 2", "m : 5 kg"],            # used before it is defined
    ["m : 5 kg", "t2 : m * 2"],            # used after it is defined
])
def test_a_variable_named_like_a_unit_wins_regardless_of_line_order(lines):
    r = evaluate(*lines)
    assert r.num("t2", "kg") == pytest.approx(10)


def test_shadowing_applies_when_a_number_is_not_attached_to_the_name():
    # A variable named m wins in `m * 2`, but the UNIT still wins in `2 m`
    # ("a number followed directly by a unit name is always that unit" — Help).
    # To force the variable, write the multiplication explicitly.
    r = evaluate("L : 2 * m", "m : 5 kg", "q : 3 * m")
    assert r.num("L", "kg") == pytest.approx(10) and r.num("q", "kg") == pytest.approx(15)
    r = evaluate("L : 2 m", "m : 5 kg")
    assert r.num("L", "m") == pytest.approx(2)


def test_unit_symbols_still_work_when_not_shadowed():
    r = evaluate("L : 3 m", "t3 : 2 s", "w : 2 * g")
    assert r.num("L", "m") == 3 and r.num("t3", "s") == 2
    assert r.num("w", "m/s**2") == pytest.approx(2 * 9.80665)


def test_constants_can_be_shadowed_too():
    r = evaluate("y : 2 * e", "e : 3")
    assert r.num("y") == pytest.approx(6)


def test_function_parameters_named_like_units_are_unaffected():
    r = evaluate("f(m) : m * 2", "v : f(3)")
    assert r.num("v") == 6


def test_a_failed_unit_named_variable_is_undefined_not_the_unit():
    r = evaluate("m : 1/0", "m =")
    assert "Undefined variable: m" in r.error(1)


# --------------------------------------------------------------- failed definitions no longer leave symbolic dependents
def test_dependents_of_a_failed_definition_report_it():
    r = evaluate("bad : 1/0", "w : bad + 1", "w =")
    assert "Depends on failed variable(s): bad" in r.error(1)


def test_dependency_chains_report_the_first_failure():
    r = evaluate("bad : 1/0", "a1 : bad + 1", "a2 : a1 + 1")
    assert "Depends on failed variable(s): bad" in r.error(1)
    assert "Depends on failed variable(s): a1" in r.error(2)


# --------------------------------------------------------------- ordering
def test_forward_references_resolve_numerically():
    r = evaluate("y : z + 1", "z : 5")
    assert r.num("y") == pytest.approx(6)


def test_forward_references_through_long_chains():
    r = evaluate("a1 : a2 + 1", "a2 : a3 + 1", "a3 : a4 + 1", "a4 : 1")
    assert r.num("a1") == 4


def test_function_calls_before_the_definition_and_before_its_parameters():
    r = evaluate("v : f(2)", "f(a) : a*k", "k : 4")
    assert r.num("v") == 8
    r = evaluate("v : f(2)", "f(a) : a*2")
    assert r.num("v") == 4


def test_function_bodies_may_use_later_variables_and_functions():
    r = evaluate("v : g1(1)", "g1(a) : f1(a) + k", "f1(a) : a*2", "k : 10")
    assert r.num("v") == 12


def test_constraints_may_call_functions_defined_later():
    r = evaluate("x : 1", "Given", "h(x) == 4", "sol : find(x)", "h(a) : a*2")
    assert r.num("sol") == pytest.approx(2)


# --------------------------------------------------------------- genuinely free symbols stay symbolic
def test_names_defined_nowhere_are_still_free_symbols():
    r = evaluate("y : x^2 + 1", "y =", "dy : diff(x^2 + 1, x)", "dy =")
    assert "x" in r.latex(1) and "2" in r.latex(3)


def test_free_symbols_mix_with_defined_values():
    r = evaluate("k : 3", "y : k*x + 1", "y =")
    assert "x" in r.latex(2)


# --------------------------------------------------------------- cycles
def test_cycles_are_reported():
    r = evaluate("a1 : b1 + 1", "b1 : a1 + 1")
    assert "Circular dependency" in r.error(0) and "Circular dependency" in r.error(1)


def test_self_reference_is_a_cycle():
    r = evaluate("x : x + 1")
    assert "Circular dependency" in r.error(0)


def test_unresolvable_function_is_named_in_dependents():
    r = evaluate("D2(t,y) : [y[1], -kk*y[0]]", "S : rkfixed([1,0], 0, 1, 10, D2)")
    assert "kk" in r.error(0) and "D2" in r.error(1)
