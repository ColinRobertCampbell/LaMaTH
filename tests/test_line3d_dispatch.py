"""kind="line3d" goes through plotkinds.render_kind like every other kind (Phase 1, item 3).

Before: KINDS listed "line3d" but render_kind had no branch, so a caller using render_kind
directly got "Unknown kind 'line3d'"; only app.py's special case worked.
"""
import pytest
from fastapi.testclient import TestClient

from calcbook.api import app as app_module
from calcbook.api import plotkinds
from calcbook.api.plotkinds import KINDS, PlotError, render_kind

client = TestClient(app_module.app)
HELIX = {"kind": "line3d", "exprs": ["[cos(t), sin(t), t]"], "options": {"xmin": 0, "xmax": 6.28}}


def _scope():
    return app_module._build_scope_for_plot({"blocks": []})


def test_line3d_is_a_registered_kind_and_render_kind_has_a_branch_for_it():
    assert "line3d" in KINDS
    scope, eval_node, parse_fn = _scope()
    out = render_kind("line3d", HELIX, scope, eval_node=eval_node, parse_fn=parse_fn)
    assert out["status"] == "ok" and out["image"].startswith("data:image/")


def test_every_registered_kind_except_xy_is_dispatched_by_render_kind():
    scope, eval_node, parse_fn = _scope()
    for kind in KINDS:
        if kind == "xy":
            continue
        try:
            render_kind(kind, {"kind": kind, "exprs": [], "options": {}}, scope,
                        eval_node=eval_node, parse_fn=parse_fn)
        except PlotError as exc:
            assert "Unknown kind" not in str(exc), f"{kind}: {exc}"


def test_http_route_renders_the_helix():
    r = client.post("/api/plot", json=HELIX)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok"


def test_non_curve_expression_is_refused_with_a_named_error():
    scope, eval_node, parse_fn = _scope()
    bad = {"kind": "line3d", "exprs": ["x^2"], "options": {}}
    with pytest.raises(PlotError, match="N x 3"):
        render_kind("line3d", bad, scope, eval_node=eval_node, parse_fn=parse_fn)


def test_the_3d_renderer_no_longer_lives_in_app_py():
    assert not hasattr(app_module, "_render_3d_plot")
    from calcbook.api import plot3d
    assert callable(plot3d.render_line3d) and callable(plot3d._render_3d_plot)
    assert plotkinds.render_kind is not None
