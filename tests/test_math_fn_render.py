"""calculus notation in worksheet.html's exprToLatex(): integrate, diff, limit (the MATH_FN table).

Engine forms (engine/evaluator.py): integrate(expr[, var]), diff(expr[, var]), limit(expr, var, point);
the variable defaults to x. Wrong arities fall back to the typed text instead of throwing.
"""
import json

import pytest

from frontend_extract import NODE, js_source, run_node

pytestmark = pytest.mark.skipif(NODE is None, reason="node is not installed")


def latex(*exprs: str) -> list[str]:
    script = js_source("exprToLatex") + \
        f"\nfor (const e of {json.dumps(list(exprs))}) console.log(JSON.stringify(exprToLatex(e)));"
    return [json.loads(line) for line in run_node(script).strip().splitlines()]


def test_the_page_script_parses_and_the_calculus_entries_exist():
    # a typo in MATH_FN once left an unclosed string that stopped the whole script from loading
    tex = latex("integrate(x^2)")[0]
    assert "\\int" in tex


@pytest.mark.parametrize("expr, must, must_not", [
    ("integrate(x^2)", ["\\int", "x^{2}", "\\mathrm{d}x"], []),
    ("integrate(sin(t), t)", ["\\int", "\\sin", "\\,\\mathrm{d}t"], ["\\mathrm{d}x"]),
    ("diff(x^3)", ["\\frac{\\mathrm{d}}{\\mathrm{d}x}", "x^{3}"], []),
    ("diff(y^2, y)", ["\\frac{\\mathrm{d}}{\\mathrm{d}y}", "y^{2}"], ["\\mathrm{d}x"]),
    ("limit(sin(x)/x, x, 0)", ["\\lim_{x\\to 0}", "\\sin"], []),
    ("limit(1/n, n, oo)", ["\\lim_{n\\to ", "n"], []),
])
def test_calculus_functions_render_as_notation(expr, must, must_not):
    (tex,) = latex(expr)
    for piece in must:
        assert piece in tex, (expr, piece, tex)
    for piece in must_not:
        assert piece not in tex, (expr, piece, tex)


def test_the_integrand_comes_first_and_the_variable_last():
    (tex,) = latex("integrate(x^2, t)")
    assert tex.index("x^{2}") < tex.index("\\mathrm{d}t")
    assert tex.count("\\mathrm{d}") == 1                      # the variable is not repeated


@pytest.mark.parametrize("expr", ["integrate(x, y, z)", "diff(x, y, z)", "limit(x)", "limit(x, x)", "integrate()"])
def test_wrong_arity_falls_back_to_the_typed_form_without_throwing(expr):
    (tex,) = latex(expr)
    assert "\\int" not in tex and "\\lim" not in tex and "\\frac{\\mathrm{d}}" not in tex
    assert tex                                                # something is still shown
