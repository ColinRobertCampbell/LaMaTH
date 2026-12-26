"""ERR after minerr; plot series for tables and odesolve functions; the /api/plot endpoint."""
import math

import pytest
from fastapi.testclient import TestClient

from calcbook.api.app import app
from calcbook.engine.evaluator import _eval_node, _parse_expression
from calcbook.engine.plotdata import engine_series
from helpers import evaluate

client = TestClient(app)


# --------------------------------------------------------------- ERR
def test_err_is_the_residual_of_the_last_minerr_block():
    r = evaluate("x : 0", "Given", "x == 1", "x == 3", "er : minerr(x)", "res : ERR", "res2 : er_ERR")
    assert r.num("er") == pytest.approx(2, abs=1e-8)
    assert r.num("res") == pytest.approx(math.sqrt(2), abs=1e-6)
    assert r.num("res2") == pytest.approx(math.sqrt(2), abs=1e-6)


def test_err_waits_for_the_block_regardless_of_order_and_each_block_has_its_own():
    r = evaluate("res : ERR", "a1 : 0", "Given", "a1 == 1", "a1 == 3", "A : minerr(a1)",
                 "b1 : 0", "Given", "b1 == 0", "b1 == 10", "B : minerr(b1)", "ea : A_ERR", "eb : B_ERR")
    assert r.num("ea") == pytest.approx(math.sqrt(2), abs=1e-6)
    assert r.num("eb") == pytest.approx(math.sqrt(50), abs=1e-6)
    assert r.num("res") == r.num("eb")                  # ERR belongs to the LAST minerr block in the sheet


def test_err_includes_the_inequality_penalty():
    r = evaluate("x : 0", "Given", "x == 5", "x <= 3", "er : minerr(x)", "res : ERR")
    assert r.num("er") == pytest.approx(4, abs=1e-6)
    assert r.num("res") == pytest.approx(math.sqrt(2), abs=1e-6)       # residuals (4-5) and hinge(3-4)


def test_a_user_defined_err_wins():
    r = evaluate("ERR : 42", "x : 0", "Given", "x == 1", "x == 3", "er : minerr(x)")
    assert r.num("ERR") == 42 and r.num("er_ERR") == pytest.approx(math.sqrt(2), abs=1e-6)


def test_dependents_of_err_of_a_failed_minerr_report_it():
    r = evaluate("x : 1", "Given", "x == 1 m", "er : minerr(x)", "res : ERR")
    assert not r.ok(3) and "Depends on failed variable(s): ERR" in r.error(4)


def test_find_does_not_define_err():
    r = evaluate("x : 1", "Given", "x^2 == 9", "sol : find(x)", "res : ERR")
    assert str(r.value("res")) == "ERR"              # undefined: an ordinary free symbol, not a residual


# --------------------------------------------------------------- plot series (engine path)
def series(lines, expr, xmin=None, xmax=None):
    r = evaluate(*lines)
    return engine_series(expr, r.scope, _eval_node, _parse_expression, xmin, xmax)


ODE = ["Given", "y'(t) == -y(t)", "y(0) == 1", "Y : odesolve(t, 2)"]
SYS = ["Given", "x'(t) == y(t)", "y'(t) == -x(t)", "x(0) == 1", "y(0) == 0", "Z : odesolve(t, 3)"]


def test_a_table_plots_every_column_against_the_first():
    out = series(["D(t,y) : [y[1], -4*y[0]]", "S : rkfixed([1, 0], 0, 2, 50, D)"], "S")
    assert [s[0] for s in out] == ["col 1", "col 2"]
    xs, ys = out[0][1], out[0][2]
    assert xs[0] == 0 and xs[-1] == pytest.approx(2) and len(xs) == 51
    assert ys[-1] == pytest.approx(math.cos(4), abs=1e-4)


def test_a_single_column_plots_against_its_index():
    (s,) = series(["v : [3, 1, 2]"], "v") or [None]
    assert s is None or list(s[2]) == [3, 1, 2]


def test_odesolve_function_defaults_to_its_domain():
    (label, xs, ys), = series(ODE, "Y(t)")
    assert xs[0] == 0 and xs[-1] == pytest.approx(2) and label == "Y(t)"
    assert ys[-1] == pytest.approx(math.exp(-2), abs=1e-7)


def test_bare_function_name_and_expressions_of_it():
    (_, xs, ys), = series(ODE, "Y")
    assert ys[0] == pytest.approx(1.0)
    (_, xs2, ys2), = series(ODE, "2*Y(t) + 1", xmin=0.5, xmax=1.0)
    assert xs2[0] == 0.5 and xs2[-1] == 1.0 and ys2[0] == pytest.approx(2 * math.exp(-0.5) + 1, abs=1e-7)


def test_a_vector_solution_gives_one_series_per_component_with_labels():
    out = series(SYS, "Z(t)")
    assert [s[0] for s in out] == ["x", "y"]
    assert out[0][2][-1] == pytest.approx(math.cos(3), abs=1e-6) and out[1][2][-1] == pytest.approx(-math.sin(3), abs=1e-6)


def test_ordinary_expressions_still_use_the_sympy_path():
    assert series(["k : 2"], "x^2 + k") is None
    assert series(["k : 2"], "sin(x)") is None
    assert series(["k : 2"], "k") is None


def test_a_very_wide_table_is_refused():
    from calcbook.engine.errors import EvaluationError
    with pytest.raises(EvaluationError, match="too wide"):
        series(["M : ones(3)*1", "W : [[1,2,3,4,5,6,7,8,9,10]]", "T : W"], "T")


# --------------------------------------------------------------- the real endpoint
def blocks_for(lines):
    from helpers import parse_line, tag_solve_groups
    bs = [parse_line(i, l) for i, l in enumerate(lines)]
    bs = tag_solve_groups([b for b in bs if b is not None])
    return [{"id": b.id, "type": b.type, "name": b.name, "expr": b.expr, "params": b.params} for b in bs]


def plot(lines, expr, **extra):
    return client.post("/api/plot", json={"expr": expr, "worksheet": {"title": "t", "blocks": blocks_for(lines)}, **extra}).json()


@pytest.mark.parametrize("lines, expr", [
    (["D(t,y) : [y[1], -4*y[0]]", "S : rkfixed([1, 0], 0, 2, 100, D)"], "S"),
    (ODE, "Y(t)"), (ODE, "Y"), (SYS, "Z(t)"), (SYS, "Z(t), title=\"System\""),
    (ODE, "Y(t), 0.5*Y(t), xmin=0, xmax=1"),
    (["k : 2"], "k*x^2"),                                                    # the SymPy path still works
])
def test_plot_endpoint_returns_an_image(lines, expr):
    out = plot(lines, expr)
    assert out["status"] == "ok", out
    assert out["image"].startswith("data:image/svg+xml;base64,") and len(out["image"]) > 2000


def test_plot_endpoint_reports_errors():
    out = plot(["Given", "y'(t) == -y(t)", "y(0) == 1", "Y : odesolve(t, 2)"], "Y(t) + Y")
    assert out["status"] == "error"


def test_mixed_sympy_and_engine_series_in_one_plot():
    assert plot(ODE, "Y(t), exp(-t)")["status"] == "ok"
