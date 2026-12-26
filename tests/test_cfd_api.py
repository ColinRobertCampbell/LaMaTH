import pytest
pytest.importorskip("skfem")
pytestmark = pytest.mark.cfd
from fastapi.testclient import TestClient
from calcbook.api.app import app
from cfd_mesh import rect
from test_cfd_stokes import poiseuille
from test_cfd_steady import cavity

client = TestClient(app)


def test_solve_ok_returns_fields_scope_and_integrals():
    p, _ = poiseuille()
    r = client.post("/api/cfd/solve", json={"payload": p})
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "ok" and d["kind"] == "stokes" and len(d["velocity"]) == len(d["nodes"])
    assert d["integrals"]["dp"]["unit"] == "Pa" and d["scope"] and d["reynolds"]["value"] > 0


def test_unconverged_steady_solve_is_refused_with_history():
    r = client.post("/api/cfd/solve", json={"payload": cavity(8, max_iterations=2, tolerance=1e-12)})
    assert r.status_code == 422
    d = r.json()
    assert d["status"] == "error" and "No result is reported" in d["detail"]
    assert d["convergence"]["converged"] is False and len(d["convergence"]["history"]) == 3
    assert "velocity" not in d


def test_bad_input_is_400_with_the_engine_message():
    p, _ = poiseuille()
    p["fluid"]["density"] = "1 m"
    r = client.post("/api/cfd/solve", json={"payload": p})
    assert r.status_code == 400 and "dimensions of density" in r.json()["detail"]
    r = client.post("/api/cfd/solve", json={"payload": {"kind": "rans"}})
    assert r.status_code == 400 and "Unknown CFD kind" in r.json()["detail"]


def test_re_over_the_hard_cap_is_400():
    r = client.post("/api/cfd/solve", json={"payload": cavity(8, mu=1e-4)})
    assert r.status_code == 400 and "hard cap" in r.json()["detail"]


def test_plot_endpoint():
    p, _ = poiseuille()
    res = client.post("/api/cfd/solve", json={"payload": p}).json()
    ok = client.post("/api/cfd/plot", json={"result": res, "kind": "quiver", "options": {"samples": 10}})
    assert ok.status_code == 200 and ok.json()["image"].startswith("data:image/png;base64,")
    bad = client.post("/api/cfd/plot", json={"result": res, "kind": "quiver", "options": {"samples": 999}})
    assert bad.status_code == 400 and "samples must be in" in bad.json()["detail"]
    assert client.post("/api/cfd/plot", json={"result": {}, "kind": "contour"}).status_code == 400


def test_limits_endpoint_states_the_scope():
    d = client.get("/api/cfd/limits").json()
    assert any("laminar" in s for s in d["scope"]) and d["plot_limits"]["quiver"]["samples"] == [4, 24, 60]
