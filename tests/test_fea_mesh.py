"""PythonCDT meshing, edge tags and the quality gate (calcbook/engine/fea_mesh.py,
fea_quality.py, and POST /api/fea/mesh). Needs the `fea` extra: pip install -e ".[fea,test]"."""
from __future__ import annotations

import json

import numpy as np
import pytest

pytest.importorskip("pythoncdt")
pytest.importorskip("skfem")

from fastapi.testclient import TestClient

from calcbook.api.app import _classify_polygon_edge, app
from calcbook.engine.fea_mesh import refine_mesh, triangulate_polygon
from calcbook.engine.fea_quality import ASPECT_RATIO_CAP, check_quality, max_aspect_ratio, min_angle_deg

SQUARE = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
HOLE = [(0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75)]


def _areas(p, t):
    a, b, c = p[t[:, 0]], p[t[:, 1]], p[t[:, 2]]
    return 0.5 * np.abs((b[:, 0] - a[:, 0]) * (c[:, 1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (c[:, 0] - a[:, 0]))


def _in_hole(p, t):
    c = p[t].mean(axis=1)
    return int(((c[:, 0] > .25) & (c[:, 0] < .75) & (c[:, 1] > .25) & (c[:, 1] < .75)).sum())


# --- triangulate_polygon --------------------------------------------------
def test_square_with_hole():
    p, t = triangulate_polygon(SQUARE, [HOLE])
    assert t.shape == (8, 3) and p.shape[1] == 2
    assert _areas(p, t).sum() == pytest.approx(0.75)
    assert _in_hole(p, t) == 0


@pytest.mark.parametrize("flip", [False, True])
def test_orientation_irrelevant(flip):
    p, t = triangulate_polygon(SQUARE[::-1] if flip else SQUARE, [HOLE[::-1] if flip else HOLE])
    assert _areas(p, t).sum() == pytest.approx(0.75)


def test_duplicate_points_tolerated():
    p, t = triangulate_polygon(SQUARE + [SQUARE[0]], None)
    assert _areas(p, t).sum() == pytest.approx(1.0)


def test_too_few_vertices():
    with pytest.raises(ValueError):
        triangulate_polygon([(0, 0), (1, 0)])


# --- refine_mesh ----------------------------------------------------------
def test_uniform_refine_quadruples():
    p, t = triangulate_polygon(SQUARE, [HOLE])
    p2, t2 = refine_mesh(p, t, depth=2)
    assert len(t2) == 16 * len(t)
    assert _areas(p2, t2).sum() == pytest.approx(0.75)


def test_no_request_is_identity():
    p, t = triangulate_polygon(SQUARE)
    p2, t2 = refine_mesh(p, t)
    assert np.array_equal(t, t2)


def test_area_then_angle_refinement_respects_hole():
    p, t = triangulate_polygon(SQUARE, [HOLE])
    p2, t2 = refine_mesh(p, t, max_area=0.01, min_angle_deg=25.0)
    assert _areas(p2, t2).max() <= 0.01 + 1e-12
    assert _areas(p2, t2).sum() == pytest.approx(0.75)
    assert _in_hole(p2, t2) == 0
    assert min_angle_deg(p2, t2) >= 25.0 - 1e-9


def test_refine_empty_mesh():
    with pytest.raises(ValueError):
        refine_mesh(np.zeros((0, 2)), np.zeros((0, 3), dtype=int), depth=1)


# --- fea_quality ----------------------------------------------------------
def test_equilateral():
    n = [[0, 0], [1, 0], [0.5, 3 ** 0.5 / 2]]
    assert min_angle_deg(n, [[0, 1, 2]]) == pytest.approx(60.0)
    assert max_aspect_ratio(n, [[0, 1, 2]]) == pytest.approx(1.0)


def test_degenerate_is_json_safe_and_fails():
    q = check_quality([[0, 0], [0, 0], [1, 0]], [[0, 1, 2]])
    assert not q["ok"] and q["max_aspect_ratio"] == ASPECT_RATIO_CAP
    json.dumps(q, allow_nan=False)


def test_empty_mesh_is_vacuously_ok():
    assert check_quality([], []) == {"ok": True, "min_angle_deg": 180.0, "max_aspect_ratio": 0.0, "failures": []}


# --- _classify_polygon_edge ----------------------------------------------
def test_classify_outer_and_hole_indices():
    assert _classify_polygon_edge(0.5, 0.0, SQUARE, [HOLE]) == 0
    assert _classify_polygon_edge(0.0, 0.5, SQUARE, [HOLE]) == 3
    assert _classify_polygon_edge(0.5, 0.25, SQUARE, [HOLE]) == 4
    assert _classify_polygon_edge(0.25, 0.5, SQUARE, [HOLE]) == 7
    assert _classify_polygon_edge(0.5, 0.5, SQUARE, [HOLE]) is None


# --- POST /api/fea/mesh ---------------------------------------------------
client = TestClient(app)


def _post(**body):
    return client.post("/api/fea/mesh", json={"kind": "polygon", **body})


@pytest.mark.parametrize("refine", [0, 1, 3])
def test_endpoint_hole_edge_tags_survive_refinement(refine):
    r = _post(polygon=SQUARE, holes=[HOLE], refine=refine)
    assert r.status_code == 200
    d = r.json()
    facets = d["boundary_facets"]
    assert all(isinstance(f["edge"], int) and f["edge"] >= 0 for f in facets)
    assert {f["edge"] for f in facets} == set(range(8))
    for f in facets:                     # tag agrees with geometry
        mx, my = f["midpoint"]
        assert f["edge"] == _classify_polygon_edge(mx, my, SQUARE, [HOLE])
    assert set(d["mesh_quality"]) == {"min_angle_deg", "max_aspect_ratio"}


def test_endpoint_without_holes_and_rectangle_unchanged():
    d = _post(polygon=SQUARE, refine=1).json()
    assert {f["edge"] for f in d["boundary_facets"]} == {0, 1, 2, 3}
    d = client.post("/api/fea/mesh", json={"kind": "rectangle", "width": 2, "height": 1, "refine": 1}).json()
    assert {f["edge"] for f in d["boundary_facets"]} == {"left", "right", "top", "bottom"}
    assert "mesh_quality" not in d


def test_endpoint_quality_gate_422():
    # A 5-degree input corner cannot be improved by refinement, so it is rejected.
    r = _post(polygon=[(0, 0), (10, 0), (10, 0.87)], refine=0)
    assert r.status_code == 422
    d = r.json()
    assert isinstance(d["detail"], str) and "threshold" in d["detail"]
    assert d["mesh_quality"]["min_angle_deg"] < 15 and d["failures"]


@pytest.mark.parametrize("w,h", [(1, 1), (10, 1), (100, 1), (200, 15)])
@pytest.mark.parametrize("refine", [0, 2])
def test_endpoint_drawn_rectangle_meshes(w, h, refine):
    # The editor sends rectangles as 4-vertex polygons; elongated ones must not 422.
    r = _post(polygon=[(0, 0), (w, 0), (w, h), (0, h)], refine=refine)
    assert r.status_code == 200
    d = r.json()
    assert {f["edge"] for f in d["boundary_facets"]} == {0, 1, 2, 3}
    assert d["mesh_quality"]["min_angle_deg"] >= 15


@pytest.mark.parametrize("holes,msg", [
    ([[(0.5, 0.5), (1.5, 0.5), (1.5, 1.5), (0.5, 1.5)]], "crosses or touches"),
    ([[(2, 2), (3, 2), (3, 3), (2, 3)]], "outside"),
    ([HOLE, [(0.4, 0.4), (0.6, 0.4), (0.6, 0.6), (0.4, 0.6)]], "nested"),
    ([HOLE, [(0.5, 0.5), (0.9, 0.5), (0.9, 0.9), (0.5, 0.9)]], "overlap or touch"),
    ([[(0.2, 0.2), (0.8, 0.8), (0.8, 0.2), (0.2, 0.8)]], "self-intersecting"),
])
def test_endpoint_rejects_bad_holes(holes, msg):
    r = _post(polygon=SQUARE, holes=holes, refine=0)
    assert r.status_code == 400 and msg in r.json()["detail"]


def test_endpoint_still_rejects_self_intersecting_outline():
    assert _post(polygon=[(0, 0), (1, 1), (1, 0), (0, 1)], refine=0).status_code == 400
