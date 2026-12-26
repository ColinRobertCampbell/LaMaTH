"""Schaefer-Turek 2D-1 cylinder-in-channel mesh, built with the Phase 2 polygon mesher."""
import math
import numpy as np
from skfem import MeshTri
from calcbook.engine.fea_mesh import triangulate_polygon, refine_mesh


def cylinder_case(local_levels=2, max_area=4e-3, n_circle=48):
    L, H, cx, cy, r = 2.2, 0.41, 0.2, 0.2, 0.05
    outer = [(0, 0), (L, 0), (L, H), (0, H)]
    hole = [(cx + r * math.cos(2 * math.pi * k / n_circle), cy + r * math.sin(2 * math.pi * k / n_circle))
            for k in range(n_circle)]
    nodes, tris = triangulate_polygon(outer, [hole])
    nodes, tris = refine_mesh(nodes, tris, max_area=max_area, min_angle_deg=25.0)
    m = MeshTri(nodes.T.copy(), tris.T.copy())
    for _ in range(local_levels):
        c = m.p[:, m.t].mean(axis=1)
        d = np.hypot(c[0] - cx, c[1] - cy)
        m = m.refined(np.where(d < 0.18)[0])
    mid = m.p[:, m.facets].mean(axis=1)
    bf = [int(f) for f in m.boundary_facets()]
    tol = 1e-9
    tags = {
        "left": [f for f in bf if abs(mid[0, f]) < tol],
        "right": [f for f in bf if abs(mid[0, f] - L) < tol],
        "walls": [f for f in bf if abs(mid[1, f]) < tol or abs(mid[1, f] - H) < tol],
        "cyl": [f for f in bf if abs(math.hypot(mid[0, f] - cx, mid[1, f] - cy) - r) < 2e-3],
    }
    assert sum(len(v) for v in tags.values()) == len(bf)
    return {"nodes": m.p.T.tolist(), "elements": m.t.T.tolist()}, tags, m
