"""Given / find / minerr / minimize / maximize."""
import math

import pytest

from calcbook.engine.units import ureg
from helpers import evaluate

SQRT2 = math.sqrt(2)


# --------------------------------------------------------------- find
def test_find_two_equations_two_unknowns():
    r = evaluate("x : 1", "y : 1", "Given", "x^2 + y^2 == 4", "x - y == 0", "sol : find(x, y)",
                 "s0 : sol[0]", "sol =")
    assert r.flat("sol") == pytest.approx([SQRT2, SQRT2], abs=1e-9)
    assert r.num("s0") == pytest.approx(SQRT2, abs=1e-9)
    assert r.ok(5) and r.ok(7)


def test_guesses_keep_their_value_and_solution_is_a_separate_name():
    r = evaluate("x : 1", "Given", "x^2 == 9", "sol : find(x)")
    assert r.num("x") == 1 and r.num("sol") == pytest.approx(3)


def test_given_and_constraint_lines_report_ok_and_render_nothing():
    r = evaluate("x : 1", "Given", "x^2 == 9", "x > 0", "sol : find(x)")
    for i in (1, 2, 3):
        assert r.ok(i) and r.display(i) == ""


def test_find_scalar_unit_follows_the_guess_unit():
    r = evaluate("L : 1 m", "Given", "2*L == 3 m", "sol : find(L)")
    assert r.num("sol", "m") == pytest.approx(1.5)
    r = evaluate("L : 1 mm", "Given", "2*L == 3 m", "sol : find(L)")
    assert r.value("sol").units == ureg.millimeter
    assert r.num("sol") == pytest.approx(1500)


def test_dimension_mismatch_in_a_constraint_is_reported():
    r = evaluate("L : 1 m", "Given", "2*L == 3 kg", "sol : find(L)")
    assert r.error_type(3) == "DimensionalError" and "not compatible" in r.error(3)


def test_tolerance_is_relative_so_large_magnitudes_converge():
    # plain digits on purpose: scientific notation is mis-parsed by the (pre-existing) preprocessor, see CHANGES.md
    r = evaluate("x : 1000000000", "Given", "x^2 == 4000000000000000000", "sol : find(x)")
    assert r.num("sol") == pytest.approx(2e9, rel=1e-8)


def test_find_vector_unknown():
    r = evaluate("A : [[2,1],[1,3]]", "b : [3,5]", "u : [0,0]", "Given", "A*u == b", "sol : find(u)")
    assert r.flat("sol") == pytest.approx([0.8, 1.4], abs=1e-9)


def test_find_vector_unknown_with_units_returns_a_unit_tagged_vector():
    r = evaluate("A : [[2,1],[1,3]]", "b : [3,5] * m", "u : [0,0] * m", "Given", "A*u == b", "sol : find(u)")
    assert r.flat("sol", "m") == pytest.approx([0.8, 1.4], abs=1e-9)
    assert r.value("sol").units == ureg.meter


def test_several_unknowns_with_the_same_unit_return_a_tagged_vector():
    r = evaluate("a : 1 m", "b : 1 m", "Given", "a + b == 5 m", "a - b == 1 m", "sol : find(a, b)")
    assert r.flat("sol", "m") == pytest.approx([3, 2], abs=1e-9)
    assert r.value("sol").units == ureg.meter


def test_mixed_unit_unknowns_are_refused_with_guidance():
    r = evaluate("a : 1 m", "b : 1 kg", "Given", "a == 2 m", "b == 3 kg", "sol : find(a, b)")
    msg = r.error(5)
    assert "share the same unit" in msg and "kg" in msg and "m" in msg


def test_find_with_only_inequalities_returns_a_feasible_point():
    r = evaluate("x : 5", "Given", "x <= 3", "x >= 1", "sol : find(x)")
    assert 1 - 1e-8 <= r.num("sol") <= 3 + 1e-8


def test_find_infeasible_reports_failure_and_suggests_minerr():
    r = evaluate("x : 1", "Given", "x^2 == -1", "sol : find(x)")
    assert "no solution found" in r.error(3) and "minerr" in r.error(3)


def test_order_of_definitions_does_not_matter():
    r = evaluate("x : 1", "Given", "x == k*2", "sol : find(x)", "k : 5")
    assert r.num("sol") == pytest.approx(10)


def test_solution_can_be_used_downstream_and_a_failed_solve_defines_nothing():
    r = evaluate("x : 1", "Given", "x == 4", "sol : find(x)", "d : sol + 1")
    assert r.num("d") == pytest.approx(5)
    r = evaluate("x : 1", "Given", "x^2 == -1", "sol : find(x)")
    assert not r.ok(3) and "sol" not in r.scope


# --------------------------------------------------------------- minerr
def test_minerr_overdetermined_gives_least_squares():
    r = evaluate("x : 0", "Given", "x == 1", "x == 3", "er : minerr(x)")
    assert r.num("er") == pytest.approx(2, abs=1e-8)


def test_minerr_with_an_inequality_penalty():
    r = evaluate("x : 0", "Given", "x == 5", "x <= 3", "er : minerr(x)")
    assert r.num("er") == pytest.approx(4, abs=1e-6)


# --------------------------------------------------------------- minimize / maximize
def test_minimize_with_equality_constraint():
    r = evaluate("x : 0", "y : 0", "f(x,y) : x^2 + y^2", "Given", "x + y == 1", "mn : minimize(f, x, y)")
    assert r.flat("mn") == pytest.approx([0.5, 0.5], abs=1e-6)


def test_minimize_accepts_an_expression_objective_and_unconstrained_blocks():
    r = evaluate("x : 0", "y : 0", "Given", "x + y == 1", "mn : minimize(x^2 + y^2, x, y)")
    assert r.flat("mn") == pytest.approx([0.5, 0.5], abs=1e-6)
    r = evaluate("k : 3", "x : 0", "f(x) : (x - k)^2", "mn : minimize(f, x)")
    assert "must follow a Given block" in r.error(3)   # explained, not guessed
