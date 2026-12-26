"""Unicode Greek canonicalisation (Phase 1, item 7).

A worksheet identity is the ASCII name. Before this change `σ` and `sigma` were
different identifiers; because an undefined name is a free symbol, mixing them
quietly produced a symbolic result instead of an error. These tests pin that
every spelling resolves to one variable, that string literals are untouched, and
that sweeps accept either spelling.
"""
import pytest
from fastapi.testclient import TestClient

from calcbook.api.app import app
from calcbook.engine.parser import canonicalise_greek, parse
from helpers import evaluate

client = TestClient(app)


@pytest.mark.parametrize(
    "def_name,use",
    [("σ", "σ"), ("sigma", "σ"), ("σ", "sigma"), ("σ_x", "sigma_x"), ("sigma_x", "σ_x")],
)
def test_every_spelling_resolves_to_the_same_variable(def_name, use):
    r = evaluate(f"{def_name} : 5 MPa", f"y : 2*{use}", "y =")
    assert r.ok(0) and r.ok(1) and r.ok(2)
    assert r.num("y", "MPa") == pytest.approx(10)


def test_greek_pi_is_the_constant_not_a_free_symbol():
    r = evaluate("a : 2π", "a =")
    assert r.num("a") == pytest.approx(6.283185307179586)


def test_lowercase_and_uppercase_stay_distinct():
    r = evaluate("δ : 1", "Δ : 2", "s : δ + Δ", "s =")
    assert r.num("s") == pytest.approx(3)


def test_greek_in_function_parameters_and_calls():
    r = evaluate("f(θ) : sin(θ)", "v : f(0)", "v =")
    assert r.num("v") == pytest.approx(0)


def test_string_literals_are_not_rewritten():
    assert canonicalise_greek('H("σ", σ)') == 'H("σ", sigma)'
    assert canonicalise_greek("2*σ + 'Ω'") == "2*sigma + 'Ω'"


def test_parse_accepts_greek_and_yields_ascii_names():
    tree = parse("σ + Δ")
    from calcbook.engine.parser import collect_names
    assert collect_names(tree) == {"sigma", "Delta"}


def test_text_without_greek_is_returned_unchanged():
    s = "a + b*c"
    assert canonicalise_greek(s) is s


def test_sweep_accepts_greek_input_and_output_names():
    ws = {"title": "t", "blocks": [
        {"id": "a", "type": "variable", "name": "σ", "expr": "1 MPa"},
        {"id": "b", "type": "variable", "name": "y", "expr": "2*sigma"},
    ]}
    for spelling in ("σ", "sigma"):
        r = client.post("/api/sweep", json={
            "worksheet": ws,
            "inputs": {spelling: {"mode": "list", "values": ["3 MPa", "4 MPa"]}},
            "outputs": ["y"],
        })
        assert r.status_code == 200, r.text
        assert [c["status"] for c in r.json()["cases"]] == ["ok", "ok"]
        assert [c["outputs"]["y"] for c in r.json()["cases"]] == ["6 MPa", "8 MPa"]


def test_evaluate_endpoint_resolves_mixed_spellings():
    r = client.post("/api/evaluate", json={"worksheet": {"title": "t", "blocks": [
        {"id": "a", "type": "variable", "name": "sigma", "expr": "5 MPa"},
        {"id": "b", "type": "variable", "name": "y", "expr": "2*σ"},
    ]}})
    assert r.status_code == 200
    assert r.json()["results"]["b"]["display"]["display"] == "10 MPa"
