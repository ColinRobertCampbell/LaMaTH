"""SUPPORT_SPECS has one source of truth (Phase 1, item 5).

The FBD editor kept a hand-maintained mirror of engine/fbd_equilibrium.SUPPORT_SPECS. The backend now
serves it at /api/fbd/supports and the editor loads it at boot; the literal that remains in
worksheet.html is only the fallback, and this test fails when it drifts from the backend.
"""
import json
import re

import pytest
from fastapi.testclient import TestClient

from calcbook.api.app import app
from calcbook.engine.fbd_equilibrium import SUPPORT_SPECS, _components_for
from frontend_extract import HTML, NODE, run_node

client = TestClient(app)


def test_route_serves_every_registered_support_kind():
    r = client.get("/api/fbd/supports")
    assert r.status_code == 200
    kinds = r.json()["kinds"]
    assert set(kinds) == set(SUPPORT_SPECS)
    for kind, info in kinds.items():
        assert info["components"] == list(_components_for(kind))
        assert info["name"] and set(info) == {"name", "components", "hint", "note"}


def test_component_counts_match_the_statics():
    kinds = client.get("/api/fbd/supports").json()["kinds"]
    assert kinds["pin"]["components"] == ["Rx", "Ry"]
    assert kinds["roller"]["components"] == ["Ry"]
    assert kinds["fixed"]["components"] == ["Rx", "Ry", "M"]
    assert kinds["free"]["components"] == []


def test_the_editor_loads_the_route_at_boot():
    assert '"/api/fbd/supports"' in HTML.read_text(encoding="utf-8")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_the_editor_fallback_literal_equals_the_backend():
    src = HTML.read_text(encoding="utf-8")
    m = re.search(r"const SUPPORTS = (\{.*?\n  \});", src, re.S)
    assert m, "SUPPORTS literal not found in worksheet.html"
    fallback = json.loads(run_node(f"console.log(JSON.stringify({m.group(1)}))"))
    kinds = client.get("/api/fbd/supports").json()["kinds"]
    assert set(fallback) <= set(kinds)
    for kind, spec in fallback.items():
        assert spec == {"name": kinds[kind]["name"], "comps": kinds[kind]["components"],
                        "hint": kinds[kind]["hint"]}, kind
