"""/api/sweep honours the worksheet's unit profile (Phase 1, item 6).

The README said sweep output ignored the toolbar profile. The route reads
worksheet.settings.unitProfile and run_sweep passes it to format_quantity; these
tests pin that so a regression is caught. (worksheet.html has no sweep UI call,
so the toolbar value reaches the route only through the posted worksheet.)
"""
import pytest
from fastapi.testclient import TestClient

from calcbook.api.app import app

client = TestClient(app)


def _sweep(profile):
    settings = {"unitProfile": profile} if profile else {}
    ws = {"title": "t", "settings": settings, "blocks": [
        {"id": "a", "type": "variable", "name": "L", "expr": "2000 mm"},
        {"id": "b", "type": "variable", "name": "F", "expr": "5 kN"},
        {"id": "c", "type": "variable", "name": "M", "expr": "F*L"},
    ]}
    r = client.post("/api/sweep", json={
        "worksheet": ws,
        "inputs": {"L": {"mode": "list", "values": ["2 m", "3 m"]}},
        "outputs": ["M", "L"],
    })
    assert r.status_code == 200, r.text
    return [c["outputs"] for c in r.json()["cases"]]


def test_default_profile_is_engineering_metric():
    assert _sweep(None) == _sweep("engineering-metric")
    assert _sweep(None)[0]["L"] == "2000 mm"


@pytest.mark.parametrize("profile,length", [("si-base", "2 m"), ("uscs", "78.74 in"), ("cgs", "200 cm")])
def test_sweep_output_follows_the_profile(profile, length):
    cases = _sweep(profile)
    assert cases[0]["L"] == length


def test_profiles_differ_from_each_other():
    assert _sweep("uscs") != _sweep("si-base") != _sweep("cgs")
