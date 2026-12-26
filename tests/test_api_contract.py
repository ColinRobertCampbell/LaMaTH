"""Route contract: every endpoint in the README API table exists and answers.

Phase 1, item 1. The README is the public contract, so the test reads the table
out of README.md itself instead of keeping a second list that can drift.

Three guarantees:
  1. Every (method, path) row in the README table is registered in the app.
  2. A minimal valid request to every route that has a sample answers with a
     non-error status (never 404, 405 or 5xx).
  3. Every route the app registers is either documented in the README table or
     listed in UNDOCUMENTED_UNTIL_README_UPDATE below. The list may only shrink
     (Phase 4 documents the rest); a route that gets documented but stays in the
     list fails the test, so the list cannot go stale.
"""
from __future__ import annotations

import pathlib
import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from calcbook.api.app import app

ROOT = pathlib.Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
ROW = re.compile(r"^\|\s*`(/[^`\s]*)`\s*\|\s*(GET|POST|PUT|PATCH|DELETE)\s*\|", re.M)

client = TestClient(app)

_WS = {"title": "t", "blocks": [{"id": "b0", "type": "variable", "name": "x", "expr": "1"}]}
_FBD = {
    "supports": [
        {"id": "A", "kind": "pin", "at": {"x": 0, "y": 0}, "vars": {"Rx": "R_Ax", "Ry": "R_Ay"}},
        {"id": "B", "kind": "roller", "at": {"x": 4, "y": 0}, "vars": {"Ry": "R_By"}},
    ],
    "forces": [{"id": "F1", "var": "F_1", "dir": {"x": 0, "y": -1}, "at": {"x": 2, "y": 0}}],
    "moments": [],
}
_PLOT = {"kind": "xy", "exprs": ["x^2"], "options": {"xmin": -1, "xmax": 1}}



def _cfd_solve_payload() -> dict:
    """A tiny Stokes channel: parabolic inlet on the left, wall top and bottom, outlet on the right.
    Facet ids are scikit-fem's own, as the CFD solver expects."""
    import numpy as np
    from skfem import MeshTri

    m = MeshTri.init_tensor(np.linspace(0.0, 2.0, 5), np.linspace(0.0, 1.0, 3))
    mid = m.p[:, m.facets].mean(axis=1)
    boundary = [int(f) for f in m.boundary_facets()]
    left = [f for f in boundary if abs(mid[0, f]) < 1e-9]
    right = [f for f in boundary if abs(mid[0, f] - 2.0) < 1e-9]
    walls = [f for f in boundary if f not in left and f not in right]
    return {
        "kind": "stokes",
        "mesh": {"nodes": m.p.T.tolist(), "elements": m.t.T.tolist()},
        "fluid": {"density": 1000.0, "viscosity": 1.0},
        "bc": {"inlet": [{"facets": left, "velocity": 0.01, "profile": "parabolic"}],
               "wall": walls, "outlet": [{"facets": right}]},
        "integrals": {"q_out": {"type": "flow_rate", "facets": right}},
    }


def _fea_payload() -> dict:
    """A small elasticity block built the way fea-editor.js builds it: a mesh from /api/fea/mesh,
    the left edge pinned, a traction on the right edge. Facet ids are scikit-fem's own."""
    m = client.post("/api/fea/mesh", json={"kind": "rectangle", "width": 2, "height": 1, "refine": 1}).json()
    facets = m["boundary_facets"]
    return {
        "kind": "elasticity",
        "mesh": {"nodes": m["nodes"], "elements": m["elements"], "boundary_facets": facets},
        "material": {"E": 1000.0, "nu": 0.3, "plane": "plane_stress"},
        "dirichlet": {str(f["id"]): [0.0, 0.0] for f in facets if f["edge"] == "left"},
        "neumann": {str(f["id"]): [1.0, 0.0] for f in facets if f["edge"] == "right"},
    }


# a hand-made one-triangle CFD result: just enough for POST /api/cfd/plot to draw a contour
_CFD_RESULT = {
    "nodes": [[0.0, 0.0], [1.0, 0.0], [0.0, 1.0]], "elements": [[0, 1, 2]],
    "velocity": [[1.0, 0.0], [1.0, 0.5], [1.0, 1.0]], "speed": [1.0, 1.1, 1.4],
    "pressure": [0.0, 1.0, 2.0], "vorticity": [0.0, 0.1, 0.2], "stream_function": [0.0, 0.5, 1.0],
    "units": {"speed": "m/s", "velocity": "m/s", "pressure": "Pa", "vorticity": "1/s",
              "stream_function": "m**2/s"},
    "length_unit": "m",
}

# (method, path) -> JSON body (None for GET). Routes absent from this table are
# only checked for registration. /api/shutdown is deliberately never called.
SAMPLES: dict[tuple[str, str], dict | None] = {
    ("GET", "/api/health"): None,
    ("GET", "/api/profiles"): None,
    ("GET", "/api/formulas"): None,
    ("GET", "/api/templates"): None,
    ("GET", "/api/audit/verify"): None,
    ("POST", "/api/audit/checkpoint"): {},
    ("POST", "/api/evaluate"): {"worksheet": _WS},
    ("POST", "/api/plot"): {**_PLOT, "worksheet": _WS},
    ("POST", "/api/plot/export"): {**_PLOT, "worksheet": _WS},
    ("POST", "/api/sweep"): {
        "worksheet": _WS,
        "inputs": {"x": {"mode": "list", "values": ["1", "2"]}},
        "outputs": ["x"],
    },
    ("POST", "/api/spellcheck"): {"words": ["teh"]},
    ("GET", "/api/plot/option-keys"): None,
    ("GET", "/api/chart/schema"): None,
    ("POST", "/api/chart/validate"): {"spec": {"kind": "xy", "exprs": ["x"]}},
    ("POST", "/api/chart/from-plot"): {"raw": "plot(x)"},
    ("POST", "/api/fea/mesh"): {"kind": "rectangle", "width": 1, "height": 1, "refine": 0},
    ("POST", "/api/fbd/equilibrium"): {"fbd": _FBD},
    ("GET", "/api/fbd/supports"): None,
    ("GET", "/"): None,
    ("GET", "/fea"): None,
    ("GET", "/fea-core.js"): None,
    ("GET", "/fea-editor.js"): None,
    ("GET", "/fea-modal.html"): None,
    ("POST", "/api/fea/run"): {"payload": _fea_payload()},
    ("POST", "/api/fea/convergence"): {"payload": _fea_payload(), "levels": 2},
    ("POST", "/api/fea/adaptive"): {"payload": _fea_payload(), "levels": 2},
    ("GET", "/cfd-core.js"): None,
    ("POST", "/api/cfd/solve"): {"payload": _cfd_solve_payload()},
    ("POST", "/api/cfd/plot"): {"result": _CFD_RESULT, "kind": "contour", "options": {"field": "pressure"}},
    ("GET", "/api/cfd/limits"): None,
    ("GET", "/cfd"): None,
}

# Registered by the app but not yet in the README API table (Phase 4 documents them).
# Remove an entry as soon as it is documented; the test enforces that.
UNDOCUMENTED_UNTIL_README_UPDATE = {
    ("POST", "/api/shutdown"),
    ("POST", "/api/plot/export"),
    ("GET", "/api/plot/option-keys"),
    ("GET", "/api/chart/schema"),
    ("POST", "/api/chart/validate"),
    ("POST", "/api/chart/from-plot"),
    ("POST", "/api/fbd/closure"),
    ("GET", "/LICENSE"),
    ("GET", "/COMMERCIAL.md"),
    ("GET", "/CLA.md"),
    ("GET", "/LEGAL-NOTICES.md"),
    ("GET", "/README.md"),
}

_FRAMEWORK = {"/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc"}


def _readme_rows() -> list[tuple[str, str]]:
    text = README.read_text(encoding="utf-8")
    return sorted({(m.group(2), m.group(1)) for m in ROW.finditer(text)})


def _app_routes() -> set[tuple[str, str]]:
    out = set()
    for r in app.routes:
        if isinstance(r, APIRoute) and r.path not in _FRAMEWORK:
            for method in r.methods - {"HEAD", "OPTIONS"}:
                out.add((method, r.path))
    return out


def test_readme_api_table_is_found_and_parsed():
    rows = _readme_rows()
    assert len(rows) >= 10, f"expected the README API table, parsed only {rows}"


@pytest.mark.parametrize("method,path", _readme_rows(), ids=lambda v: str(v))
def test_every_readme_route_is_registered(method, path):
    assert (method, path) in _app_routes(), f"{method} {path} is in the README but not in the app"


@pytest.mark.parametrize("method,path", sorted(SAMPLES), ids=lambda v: str(v))
def test_sample_request_never_404_405_or_5xx(method, path):
    body = SAMPLES[(method, path)]
    r = client.request(method, path, json=body) if body is not None else client.request(method, path)
    assert r.status_code not in (404, 405), f"{method} {path} -> {r.status_code}: {r.text[:200]}"
    assert r.status_code < 500, f"{method} {path} -> {r.status_code}: {r.text[:200]}"
    assert r.status_code == 200, f"{method} {path} -> {r.status_code}: {r.text[:200]}"


def test_every_readme_route_has_a_sample_request():
    missing = [r for r in _readme_rows() if r not in SAMPLES and r != ("POST", "/api/shutdown")]
    assert not missing, f"add a sample request to SAMPLES for: {missing}"


def test_every_app_route_is_documented_or_on_the_shrinking_list():
    documented = set(_readme_rows())
    undocumented = _app_routes() - documented
    unexpected = undocumented - UNDOCUMENTED_UNTIL_README_UPDATE
    assert not unexpected, f"routes missing from the README API table: {sorted(unexpected)}"
    stale = UNDOCUMENTED_UNTIL_README_UPDATE - undocumented
    assert not stale, f"now documented (or removed); delete from the list: {sorted(stale)}"


def test_plot_without_a_worksheet_is_not_a_server_error():
    """The legacy request shape carries no worksheet; it used to raise a pydantic
    ValidationError (HTTP 500) because the default {} lacked the required `blocks`."""
    r = client.post("/api/plot", json=_PLOT)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"
