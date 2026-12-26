"""HTTP layer: pydantic accepts the new block types and the frontend/backend contract holds."""
import pytest
from fastapi.testclient import TestClient

from calcbook.api.app import app
from tests.frontend_extract import NODE, simulate_evaluate

client = TestClient(app)


def post(blocks, path="/api/evaluate", **extra):
    return client.post(path, json={"worksheet": {"title": "t", "blocks": blocks}, **extra})


def test_given_and_constraint_blocks_are_accepted_and_solved():
    r = post([
        {"id": "b0", "type": "variable", "name": "x", "expr": "1"},
        {"id": "b1", "type": "variable", "name": "y", "expr": "1"},
        {"id": "b2", "type": "given"},
        {"id": "b3", "type": "constraint", "expr": "x^2 + y^2 == 4"},
        {"id": "b4", "type": "constraint", "expr": "x - y == 0"},
        {"id": "b5", "type": "variable", "name": "sol", "expr": "find(x, y)"},
        {"id": "b6", "type": "result", "name": "sol"},
    ])
    assert r.status_code == 200
    res = r.json()["results"]
    assert res["b5"]["status"] == "ok" and res["b6"]["status"] == "ok"
    assert "1.414" in res["b6"]["display"]["display"]
    assert r.json()["errors"] == []


def test_unknown_block_type_is_still_rejected():
    assert post([{"id": "b0", "type": "bogus"}]).status_code == 422


def test_unit_tagged_matrix_serialises_with_unit_in_latex():
    r = post([
        {"id": "b0", "type": "variable", "name": "A", "expr": "[[1,2],[3,4]]"},
        {"id": "b1", "type": "variable", "name": "F", "expr": "A[] * N"},
        {"id": "b2", "type": "result", "name": "F"},
        {"id": "b3", "type": "result", "name": "F[0,1]"},
    ])
    res = r.json()["results"]
    assert res["b2"]["display"]["latex"].endswith(r"\textcolor{#1d4ed8}{\mathrm{N}}")
    assert res["b3"]["status"] == "ok"


def test_sweep_over_a_unit_tagged_matrix_output_no_longer_crashes():
    blocks = [{"id": "a", "type": "variable", "name": "k", "expr": "2 mm"},
              {"id": "b", "type": "variable", "name": "M", "expr": "[[1,0],[0,1]] * k"}]
    r = client.post("/api/sweep", json={
        "worksheet": {"title": "t", "blocks": blocks},
        "inputs": {"k": {"mode": "list", "values": ["1 mm", "2 mm"]}},
        "outputs": ["M"],
    })
    assert r.status_code == 200
    cases = r.json()["cases"]
    assert [c["status"] for c in cases] == ["ok", "ok"]
    assert "mm" in cases[0]["outputs"]["M"]


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_frontend_payload_round_trips_through_the_real_backend():
    out = simulate_evaluate([
        "x : 1", "y : 1", "Given", "x^2 + y^2 == 4", "x - y <= 0.5", "sol : find(x, y)", "sol =",
        "f(a, b) : a^2 + b^2", "p : 0", "q : 0", "Given", "p + q == 1", "mn : minimize(f, p, q)", "mn =",
    ])
    sent = out["sent"]
    r = post(sent)
    assert r.status_code == 200, r.text
    results = r.json()["results"]
    solver_ids = [b["id"] for b in sent if b.get("expr", "").startswith(("find", "minimize"))]
    assert len(solver_ids) == 2
    assert all(results[i]["status"] == "ok" for i in solver_ids)
    assert r.json()["errors"] == []
