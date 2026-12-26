"""PythonCDT-based polygon meshing for LaMaTH Phase 2 FEA.

Public entry points:
    triangulate_polygon(poly, holes=None) -> (vertices, triangles)
    refine_mesh(nodes, tris, depth=0, max_area=None, min_angle_deg=None) -> (nodes, tris)

PythonCDT API notes (verified against pythoncdt 2.1.1):
  * the import name is ``pythoncdt`` (not ``cdt``);
  * ``insert_edges`` needs an unsigned-int (np.uintc) (M, 2) array;
  * ``vertices_array()`` / ``triangles_array()`` are methods; the vertex
    array is structured (fields ``x``, ``y``); triangle indices point into
    ``vertices_array()``, NOT into the caller's input array;
  * after ``erase_*`` / ``finalize_triangulation`` the triangulation is frozen,
    so refinement must run BEFORE finalizing.
"""
from __future__ import annotations

import math
from typing import Optional

import numpy as np

__all__ = ["triangulate_polygon", "refine_mesh"]

# Same bound as the API's refine=0..6 request parameter.
_MAX_REFINE_ROUNDS = 6
# Upper bound on Steiner points one quality-refinement pass may insert; stops
# runaway refinement when a threshold is unreachable (e.g. min angle > ~30 deg).
_MAX_STEINER_POINTS = 200_000
_FEA_HINT = 'Install it with: pip install -e ".[fea]"'


def _import_cdt():
    try:
        import pythoncdt as cdt
    except ImportError as exc:
        raise ImportError(f"PythonCDT (pythoncdt) is required for polygon meshing. {_FEA_HINT}") from exc
    return cdt


def _new_triangulation(cdt):
    return cdt.Triangulation(
        cdt.VertexInsertionOrder.AUTO,
        cdt.IntersectingConstraintEdges.TRY_RESOLVE,
        0.0,  # minimum distance to a constraint edge: none
    )


def _insert_edges(t, cdt, edges: np.ndarray) -> None:
    """Insert constraint edges.

    CDT::VertInd is a C ``unsigned int`` (buffer format 'I'). ``np.uintc`` is
    exactly that on every platform; ``np.uint32`` is format 'L' on Windows and
    is rejected ("expected a CDT::VertInd array"). If a build still refuses the
    buffer, fall back to a list of ``cdt.Edge`` objects.
    """
    buf = np.ascontiguousarray(edges, dtype=np.uintc).reshape(-1, 2)
    try:
        t.insert_edges(buf)
    except RuntimeError:
        t.insert_edges([cdt.Edge(int(a), int(b)) for a, b in buf])


def _clean_loop(loop) -> list[tuple[float, float]]:
    """Drop consecutive duplicate points and a repeated closing point."""
    pts: list[tuple[float, float]] = []
    for p in loop:
        q = (float(p[0]), float(p[1]))
        if not pts or q != pts[-1]:
            pts.append(q)
    while len(pts) > 1 and pts[0] == pts[-1]:
        pts.pop()
    return pts


def _build_edge_array(loops) -> tuple[np.ndarray, np.ndarray]:
    """Flatten loops into one (N, 2) float64 vertex array and (M, 2) uintc edges."""
    verts: list[tuple[float, float]] = []
    edges: list[tuple[int, int]] = []
    for loop in loops:
        start = len(verts)
        verts.extend(loop)
        n = len(loop)
        edges.extend((start + i, start + (i + 1) % n) for i in range(n))
    return (np.asarray(verts, dtype=np.float64).reshape(-1, 2),
            np.asarray(edges, dtype=np.uintc).reshape(-1, 2))


def _read_back(t) -> tuple[np.ndarray, np.ndarray]:
    """Read (vertices, triangles) from a triangulation, compacting unused vertices."""
    va = t.vertices_array()
    pts = np.column_stack([va["x"], va["y"]]).astype(np.float64)
    tri = np.asarray(t.triangles_array()["vertices"]).astype(np.int64).reshape(-1, 3)
    used = np.unique(tri)
    remap = np.full(len(pts), -1, dtype=np.int64)
    remap[used] = np.arange(len(used))
    return pts[used], remap[tri].astype(np.int32)


def triangulate_polygon(poly, holes=None) -> tuple[np.ndarray, np.ndarray]:
    """Constrained Delaunay triangulation of a simple polygon with optional holes.

    Orientation of each loop does not matter. Callers must reject self-
    intersecting or mutually crossing loops first: ``TRY_RESOLVE`` would
    otherwise silently split crossing constraint edges.

    Returns (vertices (N, 2) float64, triangles (T, 3) int32).
    Raises ValueError (degenerate input) or ImportError (names the ``fea`` extra).
    """
    loops = [_clean_loop(poly)] + [_clean_loop(h) for h in (holes or [])]
    if any(len(loop) < 3 for loop in loops):
        raise ValueError("every loop (outline and holes) needs at least 3 distinct vertices")

    cdt = _import_cdt()
    vertices, edges = _build_edge_array(loops)
    t = _new_triangulation(cdt)
    t.insert_vertices(vertices)
    _insert_edges(t, cdt, edges)
    t.erase_outer_triangles_and_holes()
    nodes, tris = _read_back(t)
    if len(tris) == 0:
        raise ValueError("triangulation produced no triangles (zero-area polygon?)")
    return nodes, tris


def _boundary_loops(tris: np.ndarray) -> np.ndarray:
    """Edges used by exactly one triangle (the mesh boundary, holes included)."""
    e = np.vstack([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    e.sort(axis=1)
    uniq, counts = np.unique(e, axis=0, return_counts=True)
    return uniq[counts == 1]


def refine_mesh(nodes, tris, depth: int = 0,
                max_area: Optional[float] = None,
                min_angle_deg: Optional[float] = None) -> tuple[np.ndarray, np.ndarray]:
    """Refine a triangle mesh.

    * Uniform (``depth > 0``, no quality criteria): scikit-fem 4-way midpoint
      subdivision ``depth`` times (capped at 6). Boundary facets stay on the
      original edges, which is what keeps polygon edge tags stable.
    * Quality (``max_area`` and/or ``min_angle_deg``): the mesh boundary is
      re-inserted into PythonCDT as constraints and refined. Criterion
      priority: **area first, then angle**, each in one pass of at most
      ``_MAX_STEINER_POINTS`` inserted points. Quality criteria take
      precedence over ``depth`` when both are given. Interior edges of the
      input are not preserved; boundary edges may be split (never moved).

    With nothing requested the input is returned unchanged.
    """
    nodes = np.asarray(nodes, dtype=np.float64).reshape(-1, 2)
    tris = np.asarray(tris, dtype=np.int32).reshape(-1, 3)
    if len(tris) == 0:
        raise ValueError("cannot refine an empty mesh")
    depth = max(0, min(int(depth), _MAX_REFINE_ROUNDS))

    if max_area is None and min_angle_deg is None:
        if depth == 0:
            return nodes, tris
        try:
            import skfem
        except ImportError as exc:
            raise ImportError(f"scikit-fem is required for uniform refinement. {_FEA_HINT}") from exc
        mesh = skfem.MeshTri(nodes.T.copy(), tris.T.copy())
        for _ in range(depth):
            mesh = mesh.refined(1)
        return np.asarray(mesh.p).T.copy(), np.asarray(mesh.t).T.astype(np.int32)

    if max_area is not None and not (max_area > 0):
        raise ValueError("max_area must be positive")
    if min_angle_deg is not None and not (0 < min_angle_deg < 60):
        raise ValueError("min_angle_deg must be in (0, 60)")

    cdt = _import_cdt()
    t = _new_triangulation(cdt)
    t.insert_vertices(nodes)
    _insert_edges(t, cdt, _boundary_loops(tris))
    skip = t.collect_outer_triangles_and_holes()   # never refine outside the domain
    if max_area is not None:
        t.refine_triangles(_MAX_STEINER_POINTS, cdt.RefinementCriterion.LARGEST_AREA,
                           float(max_area), skip)
    if min_angle_deg is not None:
        t.refine_triangles(_MAX_STEINER_POINTS, cdt.RefinementCriterion.SMALLEST_ANGLE,
                           math.radians(float(min_angle_deg)), skip)
    t.finalize_triangulation(skip)
    return _read_back(t)
