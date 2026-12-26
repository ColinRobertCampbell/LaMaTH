"""Given-form odesolve / stiffsolve: ODEs, systems, higher order, implicit, DAEs."""
import math

import pytest

from helpers import evaluate


def ode(*body, call="Y : odesolve(t, 2)", before=(), after=()):
    """Lines: before..., Given, body..., call, after..."""
    return evaluate(*before, "Given", *body, call, *after)


# --------------------------------------------------------------- accuracy
def test_second_order_harmonic_oscillator():
    r = ode("y''(t) + k*y(t) == 0", "y(0) == 1", "y'(0) == 0", before=("k : 4",), after=("v : Y(2)",))
    assert r.num("v") == pytest.approx(math.cos(4), abs=1e-6)


def test_the_block_may_be_named_like_the_unknown_function():
    r = ode("y'(t) == -y(t)", "y(0) == 1", call="y : odesolve(t, 2)", after=("v : y(1)",))
    assert r.num("v") == pytest.approx(math.exp(-1), abs=1e-7)


def test_forcing_function_and_parameters_from_the_worksheet():
    # y' + y = sin t, y(0) = 0  ->  y = (sin t - cos t + e^-t) / 2
    r = ode("y'(t) + a*y(t) == F(t)", "y(0) == 0", call="Y : odesolve(t, 3)",
            before=("a : 1", "F(t) : sin(t)"), after=("v : Y(3)",))
    assert r.num("v") == pytest.approx((math.sin(3) - math.cos(3) + math.exp(-3)) / 2, abs=1e-7)


def test_a_system_returns_a_vector_function_in_order_of_appearance():
    r = ode("x'(t) == y(t)", "y'(t) == -x(t)", "x(0) == 1", "y(0) == 0", call="Z : odesolve(t, 6)",
            after=("v : Z(1)",))
    assert r.flat("v") == pytest.approx([math.cos(1), -math.sin(1)], abs=1e-7)


def test_nonlinear_logistic():
    r = ode("y'(t) == y(t)*(1 - y(t))", "y(0) == 0.5", after=("v : Y(2)",))
    assert r.num("v") == pytest.approx(1 / (1 + math.exp(-2)), abs=1e-7)


def test_equation_implicit_in_the_derivative():
    r = ode("y'(t)*y(t) == 1", "y(0) == 1", call="Y : odesolve(t, 2)", after=("v : Y(1.5)",))   # y = sqrt(2t+1)
    assert r.num("v") == pytest.approx(2.0, abs=1e-7)


def test_third_order():
    r = ode("y'''(t) == 6", "y(0) == 0", "y'(0) == 0", "y''(0) == 0", after=("v : Y(2)",))        # y = t^3
    assert r.num("v") == pytest.approx(8.0, abs=1e-6)


def test_stiffsolve_on_a_stiff_problem():
    r = ode("y'(t) == -1000*(y(t) - cos(t))", "y(0) == 0", call="Y : stiffsolve(t, 1)", after=("v : Y(1)",))
    assert r.num("v") == pytest.approx(math.cos(1) + 0.001 * math.sin(1), abs=1e-4)


# --------------------------------------------------------------- ordering and time handling
def test_definition_order_does_not_matter():
    r = evaluate("Given", "y'(t) == -k*y(t)", "y(0) == 1", "Y : odesolve(t, T)", "v : Y(1)", "T : 2", "k : 3")
    assert r.num("v") == pytest.approx(math.exp(-3), abs=1e-7)


def test_initial_condition_may_be_written_reversed_and_at_a_later_time():
    r = ode("y'(t) == y(t)", "2 == y(1)", call="Y : odesolve(t, 2)", after=("v : Y(2)",))
    assert r.num("v") == pytest.approx(2 * math.e, abs=1e-6)
    assert "outside the solved range [1, 2]" in evaluate(
        "Given", "y'(t) == y(t)", "y(1) == 2", "Y : odesolve(t, 2)", "v : Y(0.5)").error(4)


def test_backward_integration():
    r = ode("y'(t) == -y(t)", "y(1) == 1", call="Y : odesolve(t, 0)", after=("v : Y(0)",))
    assert r.num("v") == pytest.approx(math.e, abs=1e-6)


def test_outside_the_solved_range_is_an_error():
    r = ode("y'(t) == -y(t)", "y(0) == 1", after=("v : Y(3)",))
    assert "outside the solved range [0, 2]" in r.error(4)


def test_result_block_describes_the_solution():
    r = ode("y'(t) == -y(t)", "y(0) == 1", after=("Y =",))
    assert "solution of 1 differential equation(s) for y on [0, 2]" in r.display(4)


# --------------------------------------------------------------- DAEs
def test_linear_dae():
    r = ode("x'(t) == -z(t)", "z(t) - x(t) == 0", "x(0) == 1", call="W : odesolve(t, 2)", after=("v : W(1)",))
    assert r.flat("v") == pytest.approx([math.exp(-1), math.exp(-1)], abs=1e-6)
    assert "differential-algebraic" in evaluate("Given", "x'(t) == -z(t)", "z(t) - x(t) == 0", "x(0) == 1",
                                                "W : odesolve(t, 2)", "W =").display(5)


def test_nonlinear_algebraic_constraint_against_an_independent_reference():
    from scipy.integrate import solve_ivp
    from scipy.optimize import brentq
    ref = solve_ivp(lambda t, x: [-brentq(lambda z: z**3 + z - x[0], -10, 10)], (0, 3), [2.0],
                    rtol=1e-11, atol=1e-13).y[0, -1]
    r = ode("x'(t) == -z(t)", "z(t)^3 + z(t) == x(t)", "x(0) == 2", call="W : odesolve(t, 3)", after=("v : W(3)",))
    assert r.flat("v")[0] == pytest.approx(ref, abs=1e-6)


def test_algebraic_initial_condition_is_only_a_guess():
    r = ode("x'(t) == -z(t)", "z(t)^3 + z(t) == x(t)", "x(0) == 2", "z(0) == 5", call="W : odesolve(t, 1)",
            after=("v : W(0)",))
    assert r.flat("v") == pytest.approx([2.0, 1.0], abs=1e-9)          # z(0) is recomputed: z^3 + z = 2 -> 1


# --------------------------------------------------------------- errors
@pytest.mark.parametrize("body, call, message", [
    (["y''(t) == -y(t)", "y(0) == 1"], "Y : odesolve(t, 2)", "Missing initial condition: y'(t0)"),
    (["y'(t) == -y(t)", "y(0) == 1", "y'(0) == 0"], "Y : odesolve(t, 2)", "only goes up to order 1"),
    (["y'(t) == -y(t)", "y(0) == 1", "y(0) == 2"], "Y : odesolve(t, 2)", "given twice"),
    (["y'(t) == -y(t) + x(t) + w(t)", "y(0) == 1", "x(t) == 3"], "Y : odesolve(t, 2)", "2 algebraic unknown(s) (x, w) need 2"),
    (["y'(t) == -y(t)", "y'(t) == y(t)", "y(0) == 1"], "Y : odesolve(t, 2)", "need 1 differential equation(s) but 2 found"),
    (["y'(t) <= -y(t)", "y(0) == 1"], "Y : odesolve(t, 2)", "use a single =="),
    (["y'(t) == -y(t)*1 m", "y(0) == 1"], "Y : odesolve(t, 2)", "dimensionless"),
    (["y'(t) == -y(t - 1)", "y(0) == 1"], "Y : odesolve(t, 2)", "delays and shifted arguments"),
    (["y'(t) == -y(t)", "y(0) == 1"], "Y : odesolve(t)", "give the independent variable"),
    (["y'(t) == -y(t)", "y(0) == 1"], "Y : odesolve(t, 2 s)", "dimensionless"),
    (["y(0) == 1"], "Y : odesolve(t, 2)", "no equation"),
    (["y''(t) == -y(t)", "y(0) == 1", "y'(1) == 0"], "Y : odesolve(t, 2)", "same time"),
    (["y'(t) * 0 == 1", "y(0) == 1"], "Y : odesolve(t, 2)", "singular Jacobian"),
    (["y'(t) == -siin(t)", "y(0) == 1"], "Y : odesolve(t, 2)", "Unknown functions detected: y, siin"),
    (["y'(t) == -y(t)", "y(0) == 1"], "Y : odesolve(t, 0)", "equals t_end"),
])
def test_clear_errors(body, call, message):
    r = ode(*body, call=call)
    err = r.error(len(body) + 1)
    assert message.lower() in err.lower(), err


def test_singular_algebraic_system_is_reported():
    r = ode("x'(t) == -z(t)", "z(t) - z(t) == 0", "x(0) == 1")
    assert "singular Jacobian" in r.error(4)


def test_without_scipy_the_error_says_so(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "scipy.integrate", None)
    r = ode("y'(t) == -y(t)", "y(0) == 1")
    assert "needs SciPy" in r.error(3)


def test_call_budget(monkeypatch):
    from calcbook.engine import odes
    monkeypatch.setattr(odes, "MAX_RHS_CALLS", 50)
    r = ode("y'(t) == -y(t)", "y(0) == 1", call="Y : odesolve(t, 100000)")
    assert "too many times" in r.error(3)


def test_equation_whose_jacobian_vanishes_at_the_zero_start():
    r = ode("y'(t)^2 == 4", "y(0) == 0", after=("v : Y(1)",))      # a root of the implicit equation: +2
    assert r.num("v") == pytest.approx(2.0, abs=1e-6)


def test_an_algebraic_unknown_alone_can_be_pinned_by_a_constant():
    r = ode("x'(t) == -x(t) + z(t)", "z(t) == 1", "x(0) == 0", call="W : odesolve(t, 3)", after=("v : W(3)",))
    assert r.flat("v") == pytest.approx([1 - math.exp(-3), 1.0], abs=1e-7)


def test_vector_components_follow_textual_order_of_appearance():
    r = ode("q'(t) == -r(t)*p(t)", "p'(t) == 0", "q(0) == 1", "p(0) == 2", "r(t) == 3", call="Y : odesolve(t, 1)",
            after=("Y =", "v : Y(0)"))
    assert r.flat("v") == pytest.approx([1.0, 3.0, 2.0])       # q, r, p as written (not breadth-first order)
    assert "for q, r, p" in r.display(7)


# --------------------------------------------------------------- the compiled float path
from calcbook.engine import odesolve as od                      # noqa: E402

EQUIVALENCE = [
    (["y''(t) + 4*y(t) == 0", "y(0) == 1", "y'(0) == 0"], "odesolve(t, 3)", "Y(3)"),
    (["y'(t) == y(t)*(1 - y(t))", "y(0) == 0.5"], "odesolve(t, 4)", "Y(4)"),
    (["x'(t) == y(t)", "y'(t) == -sin(x(t)) - 0.1*y(t)", "x(0) == 1", "y(0) == 0"], "odesolve(t, 5)", "Y(5)"),
    (["y'(t) == -exp(-t)*y(t) + cos(t) + sqrt(abs(t)) - ln(2 + t)", "y(0) == 1"], "odesolve(t, 3)", "Y(3)"),
    (["x'(t) == -z(t)", "z(t)^3 + z(t) == x(t)", "x(0) == 2"], "odesolve(t, 3)", "Y(3)"),
    (["y'(t)*y(t) == 1", "y(0) == 1"], "odesolve(t, 2)", "Y(1.5)"),
    (["y'(t) == -1000*(y(t) - cos(t))", "y(0) == 0"], "stiffsolve(t, 1)", "Y(1)"),
    (["y'(t) == min(1, 2 - y(t)) + max(0, -t) - 10^-2*y(t)^2", "y(0) == 0"], "odesolve(t, 2)", "Y(2)"),
]


def _values(run):
    """The value of `v` as a list of floats, whether it is a scalar or a vector."""
    import sympy as sp
    v = run.value("v")
    return run.flat("v") if isinstance(getattr(v, "magnitude", v), sp.MatrixBase) else [run.num("v")]


def _run(body, call, query, fast, monkeypatch):
    monkeypatch.setattr(od, "FAST", fast)
    od.STATS.update(fast=0, slow=0)
    r = evaluate("Given", *body, f"Y : {call}", f"v : {query}")
    return r, dict(od.STATS)


@pytest.mark.parametrize("body, call, query", EQUIVALENCE)
def test_compiled_path_agrees_with_the_general_evaluator(body, call, query, monkeypatch):
    fast, fstats = _run(body, call, query, True, monkeypatch)
    slow, sstats = _run(body, call, query, False, monkeypatch)
    assert fstats["fast"] > 0 and fstats["slow"] == 0                 # pure arithmetic: compiled
    assert sstats["fast"] == 0 and sstats["slow"] > 0
    assert _values(fast) == pytest.approx(_values(slow), rel=1e-9, abs=1e-12)


def test_user_functions_and_units_fall_back_to_the_general_evaluator(monkeypatch):
    od.STATS.update(fast=0, slow=0)
    r = evaluate("F(t) : sin(t)", "Given", "y'(t) + y(t) == F(t)", "y(0) == 0", "Y : odesolve(t, 3)", "v : Y(3)")
    assert od.STATS["slow"] > 0 and od.STATS["fast"] == 0
    assert r.num("v") == pytest.approx((math.sin(3) - math.cos(3) + math.exp(-3)) / 2, abs=1e-7)
    od.STATS.update(fast=0, slow=0)
    r = evaluate("M : [[0, 1], [-4, 0]]", "Given", "x'(t) == x(t)", "x(0) == 1", "Y : odesolve(t, 1)", "v : Y(1)")
    assert r.num("v") == pytest.approx(math.e, abs=1e-6)             # matrices elsewhere in the sheet do not matter


def test_parameters_are_embedded_as_constants_and_stay_on_the_fast_path():
    od.STATS.update(fast=0, slow=0)
    r = evaluate("k : 3", "Given", "y'(t) == -k*y(t)", "y(0) == 1", "Y : odesolve(t, 1)", "v : Y(1)")
    assert od.STATS["slow"] == 0 and r.num("v") == pytest.approx(math.exp(-3), abs=1e-7)


@pytest.mark.parametrize("fast", [True, False])
def test_math_errors_are_reported_on_both_paths(fast, monkeypatch):
    monkeypatch.setattr(od, "FAST", fast)
    r = evaluate("Given", "y'(t) == ln(y(t) - 5)", "y(0) == 1", "Y : odesolve(t, 1)")
    assert not r.ok(3)
    r = evaluate("Given", "y'(t) == y(t)^2", "y(0) == 1", "Y : odesolve(t, 2)")
    assert not r.ok(3)                                                # blows up at t = 1


def test_time_limit(monkeypatch):
    monkeypatch.setattr(od, "MAX_SECONDS", -1.0)
    r = evaluate("Given", "y'(t) == -y(t)", "y(0) == 1", "Y : odesolve(t, 5)")
    assert "took longer than -1 s" in r.error(3)


def test_a_long_oscillation_is_fast_enough_for_a_web_request():
    import time
    t0 = time.perf_counter()
    r = evaluate("Given", "y''(t) + 4*y(t) == 0", "y(0) == 1", "y'(0) == 0", "Y : odesolve(t, 100)", "v : Y(100)")
    assert r.num("v") == pytest.approx(math.cos(200), abs=1e-4)
    assert time.perf_counter() - t0 < 10
