"""Test meshes with facet ids grouped by position (scikit-fem's own facet numbering)."""
import numpy as np
from skfem import MeshTri


def rect(L=2.0, H=1.0, nx=16, ny=8, refine=0, x0=0.0, y0=0.0):
    m = MeshTri.init_tensor(np.linspace(x0, x0 + L, nx + 1), np.linspace(y0, y0 + H, ny + 1))
    for _ in range(refine):
        m = m.refined()
    mid = m.p[:, m.facets].mean(axis=1)
    bf = [int(f) for f in m.boundary_facets()]
    tol = 1e-9
    tags = {
        "left": [f for f in bf if abs(mid[0, f] - x0) < tol],
        "right": [f for f in bf if abs(mid[0, f] - (x0 + L)) < tol],
        "bottom": [f for f in bf if abs(mid[1, f] - y0) < tol],
        "top": [f for f in bf if abs(mid[1, f] - (y0 + H)) < tol],
    }
    return {"nodes": m.p.T.tolist(), "elements": m.t.T.tolist()}, tags
