import pytest
import sympy as sp

from calcbook.engine.blocks import Block
from calcbook.engine.evaluator import (
    evaluate_worksheet,
    _eval_node,
    _parse_expression,
)
from calcbook.engine.units import ureg


def _ws(*specs):
    return [
        Block(id=f"b{i}", type=typ, name=name, expr=expr)
        for i, (typ, name, expr) in enumerate(specs, 1)
    ]
def test_auto_append_integrate_does_not_substitute_x_before_appending():
    per, scope = evaluate_worksheet(_ws(
        ("variable", "x", "1"),
        ("variable", "z", "integrate(x^2)"),
    ))
    assert per["b2"].status == "ok"
    x = sp.Symbol("x")
    assert sp.simplify(scope["z"] - x**3 / 3) == 0


def test_auto_append_diff_does_not_return_zero():
    per, scope = evaluate_worksheet(_ws(
        ("variable", "x", "1"),
        ("variable", "z", "diff(x^2)"),
    ))
    assert per["b2"].status == "ok"
    x = sp.Symbol("x")
    assert sp.simplify(scope["z"] - 2 * x) == 0

def test_formal_x_ignores_unit_on_worksheet_x():
    per, scope = evaluate_worksheet(_ws(
        ("variable", "x", "1 kg"),
        ("variable", "z", "integrate(x^2)"),
    ))
    assert per["b2"].status == "ok"
    x = sp.Symbol("x")
    assert sp.simplify(scope["z"] - x**3 / 3) == 0


def test_dimensionless_coefficient_is_substituted():
    per, scope = evaluate_worksheet(_ws(
        ("variable", "a", "2"),
        ("variable", "x", "1"),
        ("variable", "z", "integrate(a*x^2, x)"),
    ))
    assert per["b3"].status == "ok"
    x = sp.Symbol("x")
    assert sp.simplify(scope["z"] - 2 * x**3 / 3) == 0


def test_unit_carrying_coefficient_is_rejected_not_stripped():
    per, scope = evaluate_worksheet(_ws(
        ("variable", "a", "2 kg"),
        ("variable", "x", "1"),
        ("variable", "z", "integrate(a*x^2, x)"),
    ))
    assert per["b3"].status == "error"
    assert "unit-carrying" in per["b3"].error.lower()


def test_unit_literal_inside_calculus_is_rejected():
    per, scope = evaluate_worksheet(_ws(
        ("variable", "x", "1"),
        ("variable", "z", "integrate(2 kg * x^2, x)"),
    ))
    assert per["b2"].status == "error"
    assert "unit-carrying" in per["b2"].error.lower()

def test_nested_diff_inside_integrate_keeps_all_formal_vars_symbolic():
    per, scope = evaluate_worksheet(_ws(
        ("variable", "x", "1"),
        ("variable", "z", "integrate(diff(x^3))"),
    ))
    assert per["b2"].status == "ok"
    x = sp.Symbol("x")
    assert sp.simplify(scope["z"] - x**3) == 0

def test_eval_node_integrate_keeps_formal_x_symbolic():
    scope = {"x": ureg.Quantity(1)}
    expr = _eval_node(_parse_expression("integrate(x^2, x)"), scope)
    assert sp.simplify(expr - sp.Symbol("x")**3 / 3) == 0


def test_eval_node_diff_keeps_formal_x_symbolic():
    scope = {"x": ureg.Quantity(1)}
    expr = _eval_node(_parse_expression("diff(x^2)"), scope)
    assert sp.simplify(expr - 2 * sp.Symbol("x")) == 0


def test_result_block_calculus_no_longer_sympifies_pint_quantities():
    per, scope = evaluate_worksheet(_ws(
        ("variable", "x", "1"),
        ("result", "integrate(x^2, x)", None),
    ))
    assert per["b2"].status == "ok"
    # Current result-block semantics substitute the now-free x with x = 1.
    assert per["b2"].value == pytest.approx(1 / 3)


def test_genuinely_free_x_still_works_without_worksheet_binding():
    per, scope = evaluate_worksheet(_ws(
        ("variable", "z", "diff(x^2)"),
        ("variable", "w", "integrate(x^2)"),
    ))
    assert per["b1"].status == "ok"
    assert per["b2"].status == "ok"
    x = sp.Symbol("x")
    assert sp.simplify(scope["z"] - 2 * x) == 0
    assert sp.simplify(scope["w"] - x**3 / 3) == 0