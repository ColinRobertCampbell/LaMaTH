"""rkfixed / rkadapt / stiffr."""
import math
import sys

import pytest

from calcbook.engine import odes
from helpers import evaluate

HARMONIC = ["D(t,y) : [y[1], -4*y[0]]", "y0 : [1, 0]"]     # y'' = -4y, y(0)=1, y'(0)=0  ->  y = cos 2t


def end_state(run, name="S", n=200):
    return run.value(name)[n, 1], run.value(name)[n, 2]


# --------------------------------------------------------------- accuracy
def test_rkfixed_harmonic_oscillator():
    r = evaluate(*HARMONIC, "S : rkfixed(y0, 0, 2, 200, D)")
    y, v = end_state(r)
    assert float(y) == pytest.approx(math.cos(4), abs=1e-6)
    assert float(v) == pytest.approx(-2 * math.sin(4), abs=1e-6)


def test_table_layout_matches_mathcad():
    r = evaluate(*HARMONIC, "S : rkfixed(y0, 0, 2, 200, D)", "e : S[200, 1]", "e =", "a : S[0, 1]")
    S = r.value("S")
    assert S.shape == (201, 3)
    assert [float(S[i, 0]) for i in (0, 100, 200)] == pytest.approx([0, 1, 2])
    assert [float(S[0, j]) for j in (1, 2)] == [1, 0]                # row 0 is the initial state
    assert r.num("e") == pytest.approx(math.cos(4), abs=1e-6) and r.num("a") == 1


def test_rkadapt_matches_the_exact_solution_tightly():
    r = evaluate(*HARMONIC, "S : rkadapt(y0, 0, 2, 200, D)")
    assert float(r.value("S")[200, 1]) == pytest.approx(math.cos(4), abs=1e-7)


def test_stiff_problem_with_stiffr():
    # y' = -1000 (y - cos t), y(0) = 0  ->  y(1) ~ cos(1) + 0.001 sin(1)
    r = evaluate("D(t,y) : [-1000*(y[0] - cos(t))]", "S : stiffr([0], 0, 1, 10, D)")
    assert float(r.value("S")[10, 1]) == pytest.approx(math.cos(1) + 0.001 * math.sin(1), abs=1e-4)


@pytest.mark.parametrize("solver", ["rkfixed", "rkadapt", "stiffr"])
def test_scalar_state_and_plain_number_initial_condition(solver):
    r = evaluate("D(t,y) : -y[0]", f"S : {solver}(1, 0, 1, 20, D)")
    assert float(r.value("S")[20, 1]) == pytest.approx(math.exp(-1), abs=1e-4)


def test_trig_in_the_derivative_and_constants_as_limits():
    r = evaluate("D(t,y) : [cos(t)]", "S : rkadapt([0], 0, pi, 10, D)")
    assert float(r.value("S")[10, 1]) == pytest.approx(0, abs=1e-7)


def test_backward_integration():
    r = evaluate("D(t,y) : -y[0]", "S : rkfixed([1], 1, 0, 100, D)")        # y(t) = exp(1 - t)
    assert float(r.value("S")[100, 1]) == pytest.approx(math.e, abs=1e-6)
    assert float(r.value("S")[100, 0]) == 0


def test_derivative_can_use_a_matrix_from_the_worksheet():
    r = evaluate("M : [[0,1],[-4,0]]", "D(t,y) : M*y", "S : rkfixed([1,0], 0, 2, 200, D)")
    assert float(r.value("S")[200, 1]) == pytest.approx(math.cos(4), abs=1e-6)


# --------------------------------------------------------------- worksheet integration
def test_parameters_are_captured_and_definition_order_does_not_matter():
    r = evaluate("D(t,y) : [y[1], -k*y[0]]", "S : rkfixed([1,0], 0, 2, 200, D)", "k : 4")
    assert float(r.value("S")[200, 1]) == pytest.approx(math.cos(4), abs=1e-6)


def test_results_feed_other_blocks():
    r = evaluate(*HARMONIC, "S : rkfixed(y0, 0, 2, 200, D)", "peak : S[0, 1] * 3 mm", "peak =")
    assert r.num("peak", "mm") == 3


# --------------------------------------------------------------- errors
def test_time_with_units_is_refused_with_guidance():
    r = evaluate(*HARMONIC, "S : rkfixed(y0, 0 s, 2 s, 200, D)")
    assert "dimensionless" in r.error(2) and "normalise" in r.error(2)


def test_state_with_units_is_refused():
    r = evaluate("D(t,y) : [y[1], -y[0]]", "y0 : [1, 0] * m", "S : rkfixed(y0, 0, 1, 10, D)")
    assert "dimensionless" in r.error(2)


def test_derivative_returning_units_is_refused():
    r = evaluate("D(t,y) : y[0] * 1 m", "S : rkfixed([1], 0, 1, 10, D)")
    assert "dimensionless" in r.error(1)


def test_wrong_length_derivative():
    r = evaluate("D(t,y) : [y[1]]", "S : rkfixed([1,0], 0, 2, 200, D)")
    assert "returned 1 value(s) but the initial state has 2" in r.error(1)


def test_last_argument_must_be_a_function():
    r = evaluate("S : rkfixed([1,0], 0, 2, 200, 5)")
    assert "must be a function" in r.error(0)


@pytest.mark.parametrize("args, message", [
    ("[1], 0, 1, 0, D", "npoints must be a whole number"),
    ("[1], 0, 1, 2.5, D", "npoints must be a whole number"),
    ("[1], 0, 0, 10, D", "t0 and t1 must differ"),
    ("[[1,2],[3,4]], 0, 1, 10, D", "initial state"),
])
def test_argument_validation(args, message):
    r = evaluate("D(t,y) : -y[0]", f"S : rkfixed({args})")
    assert message in r.error(1) or message.lower() in r.error(1).lower()


def test_blow_up_is_reported_not_returned():
    r = evaluate("D(t,y) : [y[0]^2]", "S : rkfixed([1], 0, 2, 50, D)")     # y' = y^2 blows up at t = 1
    assert "diverges" in r.error(1)


def test_point_and_call_budgets(monkeypatch):
    monkeypatch.setattr(odes, "MAX_POINTS", 50)
    r = evaluate("D(t,y) : -y[0]", "S : rkfixed([1], 0, 1, 51, D)")
    assert "limited to 50" in r.error(1)
    monkeypatch.setattr(odes, "MAX_POINTS", 100000)
    monkeypatch.setattr(odes, "MAX_RHS_CALLS", 20)
    r = evaluate("D(t,y) : -y[0]", "S : rkfixed([1], 0, 1, 100, D)")
    assert "called more than 20 times" in r.error(1)


def test_rkfixed_works_without_scipy_but_the_others_explain(monkeypatch):
    monkeypatch.setitem(sys.modules, "scipy.integrate", None)
    r = evaluate("D(t,y) : -y[0]", "A1 : rkfixed([1], 0, 1, 10, D)", "A2 : rkadapt([1], 0, 1, 10, D)",
                 "A3 : stiffr([1], 0, 1, 10, D)")
    assert r.ok(1)
    assert "needs SciPy" in r.error(2) and "rkfixed works without it" in r.error(3)


def test_ode_call_waits_for_a_function_that_waits_for_a_parameter():
    # D needs k, S needs D: neither may fall back to a symbolic expression
    r = evaluate("S : rkfixed([1,0], 0, 2, 200, D)", "D(t,y) : [y[1], -k*y[0]]", "k : 4")
    assert float(r.value("S")[200, 1]) == pytest.approx(math.cos(4), abs=1e-6)


def test_typo_in_the_derivative_names_the_missing_variable():
    r = evaluate("D(t,y) : [y[1], -kk*y[0]]", "S : rkfixed([1,0], 0, 2, 200, D)")
    assert "Undefined name(s) in the function body: kk" in r.error(0)
    assert "Depends on function(s) that could not be resolved: D" in r.error(1)
