"""The ƒx library: every item must be a line the engine accepts, with its source's value."""
import keyword
import sys

import pytest
from fastapi.testclient import TestClient

from calcbook.api.app import app
from calcbook.engine.formulas import list_formulas, _list_formulas_cached
from calcbook.engine.units import UNIT_SYMBOLS
from helpers import evaluate, parse_line

scipy_constants = pytest.importorskip("scipy.constants")
LIB = list_formulas()
ITEMS = LIB["items"]


def test_the_library_is_populated_and_has_no_duplicates():
    assert LIB["available"] and LIB["source"] and LIB["scipy"]
    names = [i["name"] for i in ITEMS]
    assert len(names) == len(set(names))


def test_names_are_valid_identifiers_that_do_not_shadow_units():
    for n in (i["name"] for i in ITEMS):
        assert n.isidentifier() and not keyword.iskeyword(n), n
        assert n not in UNIT_SYMBOLS, n


def test_expected_base_categories_are_present():
    """These categories come from SciPy + SymPy alone and must always appear."""
    categories = {i["category"] for i in ITEMS}
    expected = {"Physical constants (CODATA)", "Section properties", "Beams"}
    assert expected <= categories


@pytest.mark.parametrize("item", ITEMS, ids=lambda i: i["name"])
def test_every_equation_is_parseable_as_a_definition_or_function(item):
    line = parse_line(0, item["equation"])
    assert line is not None and line.type in ("variable", "function"), item["equation"]


@pytest.mark.parametrize(
    "item",
    [i for i in ITEMS if i["source"] == "scipy"],
    ids=lambda i: i["name"],
)
def test_scipy_constants_evaluate_to_scipys_value(item):
    value, unit, _ = scipy_constants.physical_constants[item["title"]]
    ref = (ureg_q(unit) if unit else 1.0)
    r = evaluate(item["equation"], f"{item['name']} =")
    assert r.ok(0) and r.ok(1), r.result(0).error
    q = r.value(item["name"])
    assert float(q.to_base_units().magnitude) == pytest.approx(
        float((_ureg().Quantity(value) * ref).to_base_units().magnitude), rel=1e-12)


def _ureg():
    from calcbook.engine.units import ureg
    return ureg


def ureg_q(unit_str):
    from calcbook.engine.units import ureg
    return ureg.Quantity(1, unit_str.replace("^", "**").replace(" ", "*"))


def test_endpoint_serves_the_library():
    out = TestClient(app).get("/api/formulas").json()
    assert out["available"] and out["items"] == ITEMS


def test_without_scipy_the_library_still_has_non_scipy_items(monkeypatch):
    """fluids/sympy/curated entries are independent of SciPy availability."""
    monkeypatch.setitem(sys.modules, "scipy.constants", None)
    _list_formulas_cached.cache_clear()
    try:
        out = list_formulas()
        assert out["available"]  # fluids/sympy/curated survive
        assert all(i["source"] != "scipy" for i in out["items"])
    finally:
        _list_formulas_cached.cache_clear()

def test_every_analysis_function_is_listed_in_the_library():
    """Guard against drift: a function added to analysis.APPROVED_ANALYSIS needs a library row."""
    from calcbook.engine.analysis import APPROVED_ANALYSIS
    listed = {i["name"] for i in ITEMS if i["source"] == "worksheet"}
    assert set(APPROVED_ANALYSIS) <= listed, sorted(set(APPROVED_ANALYSIS) - listed)
    assert not [r for r in LIB["rejected"] if str(r["item"]).startswith("analysis:")], LIB["rejected"]
