"""/api/fbd/equilibrium: the exact response keys (Phase 1, item 2).

The README listed {given_block, unknown_symbols, guess_lines}; the route returns the four keys below.
"""
from fastapi.testclient import TestClient

from calcbook.api.app import app

client = TestClient(app)
FBD = {
    "supports": [
        {"id": "A", "kind": "pin", "at": {"x": 0, "y": 0}, "vars": {"Rx": "R_Ax", "Ry": "R_Ay"}},
        {"id": "B", "kind": "roller", "at": {"x": 4, "y": 0}, "vars": {"Ry": "R_By"}},
    ],
    "forces": [{"id": "F1", "var": "F_1", "dir": {"x": 0, "y": -1}, "at": {"x": 2, "y": 0}}],
    "moments": [],
}


def test_response_has_exactly_these_keys():
    r = client.post("/api/fbd/equilibrium", json={"fbd": FBD})
    assert r.status_code == 200
    body = r.json()
    assert set(body) == {"unknown_symbols", "equations", "residual_fn_source", "given_block"}
    assert "guess_lines" not in body


def test_response_content():
    body = client.post("/api/fbd/equilibrium", json={"fbd": FBD}).json()
    assert body["unknown_symbols"] == ["R_Ax", "R_Ay", "R_By"]
    assert body["equations"] == ["R_Ax == 0", "-1*F_1 + R_Ay + R_By == 0", "-2*F_1 + 4*R_By == 0"]
    assert body["given_block"].splitlines()[3] == "Given"
    assert body["given_block"].endswith("sol : find(R_Ax, R_Ay, R_By)")
    assert body["residual_fn_source"].startswith("def _residuals(scope):")


def test_unsupported_diagram_is_a_400_with_the_reason():
    r = client.post("/api/fbd/equilibrium", json={"fbd": {"supports": [], "forces": [], "moments": []}})
    assert r.status_code == 400 and "no supports" in r.json()["detail"].lower()


def test_missing_fbd_key_is_a_422():
    assert client.post("/api/fbd/equilibrium", json={}).status_code == 422
