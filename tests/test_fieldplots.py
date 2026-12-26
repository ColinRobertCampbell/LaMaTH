"""quiver and streamline plot kinds (calcbook/api/fieldplots.py), through POST /api/plot."""
import pytest
from fastapi.testclient import TestClient

from calcbook.api.app import app
from calcbook.api.plotkinds import KINDS, PLOT_OPTION_KEYS

client = TestClient(app)
BOX = {"vars": "x,y", "xmin": -1, "xmax": 1, "ymin": -1, "ymax": 1}


def plot(kind, exprs, **options):
    return client.post("/api/plot", json={"kind": kind, "exprs": exprs, "options": options}).json()


def test_kinds_and_the_density_option_are_registered():
    assert "quiver" in KINDS and "streamline" in KINDS and "density" in PLOT_OPTION_KEYS
    keys = client.get("/api/plot/option-keys").json()
    assert "density" in keys["option"]


@pytest.mark.parametrize("kind,extra", [("quiver", {}), ("quiver", {"samples": 8}),
                                        ("streamline", {}), ("streamline", {"samples": 40, "density": 1.5})])
def test_a_rotation_field_renders(kind, extra):
    r = plot(kind, ["-y", "x"], **BOX, **extra)
    assert r["status"] == "ok" and r["kind"] == kind and r["image"].startswith("data:image/")


@pytest.mark.parametrize("kind,opts,msg", [
    ("quiver", {"samples": 61}, "between 4 and 60"), ("quiver", {"samples": 3}, "between 4 and 60"),
    ("streamline", {"samples": 161}, "between 20 and 160"), ("streamline", {"samples": 19}, "between 20 and 160"),
    ("streamline", {"density": 3.5}, "between 0.3 and 3"),
])
def test_each_kind_has_its_own_sample_cap(kind, opts, msg):
    r = plot(kind, ["-y", "x"], **BOX, **opts)
    assert r["status"] == "error" and msg in r["error"]


def test_the_caps_are_not_shared():
    assert plot("streamline", ["-y", "x"], **BOX, samples=100)["status"] == "ok"
    assert plot("quiver", ["-y", "x"], **BOX, samples=100)["status"] == "error"


def test_two_expressions_are_required_and_units_must_agree():
    assert "exactly two" in plot("quiver", ["x"], **BOX)["error"]
    r = plot("quiver", ["x * 1 m/s", "y * 1 m"], **BOX)
    assert r["status"] == "error" and "same units" in r["error"]
    assert plot("quiver", ["x * 1 m/s", "y * 1 m/s"], **BOX)["status"] == "ok"


def test_the_plot_text_form_carries_density():
    from calcbook.api.app import _split_plot_request
    req = _split_plot_request('-y, x, kind="streamline", vars="x,y", density=1.5, samples=60')
    assert req["kind"] == "streamline" and req["exprs"] == ["-y", "x"]
    assert req["options"]["density"] == "1.5" and req["options"]["samples"] == "60"
