"""Mesh-refinement study: BC carry-over and series diagnostics."""
import numpy as np
import pytest

skfem = pytest.importorskip("skfem")
from calcbook.engine.fea import (convergence_study, refine_payload,   # adjust to your package path
                                 solve_elasticity)
from calcbook.engine.errors import EvaluationError


def _rect(kind, L=2.0, H=1.0, nx=4, ny=2):
    m = skfem.MeshTri().init_tensor(np.linspace(0, L, nx + 1), np.linspace(0, H, ny + 1))
    nodes = [[float(x), float(y)] for x, y in m.p.T]
    tris = [[int(i), int(j), int(k)] for i, j, k in m.t.T]
    sides = {"left": [], "right": [], "bottom": [], "top": []}
    for fid in m.boundary_facets():
        pts = m.p[:, m.facets[:, int(fid)]]
        mx, my = pts[0].mean(), pts[1].mean()
        sides["left" if mx < 1e-12 else "right" if mx > L - 1e-12 else "bottom" if my < 1e-12 else "top"].append(int(fid))
    return {"kind": kind, "mesh": {"nodes": nodes, "elements": tris}}, sides


def _cantilever():
    P, f = _rect("elasticity")
    P["material"] = {"E": 1000.0, "nu": 0.3, "plane": "plane_stress"}
    P["dirichlet"] = {str(i): [0.0, 0.0] for i in f["left"]}
    P["neumann"] = {str(i): [0.0, -1.0] for i in f["right"]}
    return P


def _tension():
    P, f = _rect("elasticity", L=1.0, H=1.0, nx=2, ny=2)
    P["material"] = {"E": 1000.0, "nu": 0.3, "plane": "plane_stress"}
    P["dirichlet"] = {**{str(i): [0.0, None] for i in f["left"]}, **{str(i): [None, 0.0] for i in f["bottom"]}}
    P["neumann"] = {str(i): [1.0, 0.0] for i in f["right"]}
    return P


def test_bcs_carry_to_child_facets():
    P = _tension()
    r0, r2 = solve_elasticity(P), solve_elasticity(refine_payload(P, 2))
    assert r2["reactions"]["sum"]["fx"] == pytest.approx(r0["reactions"]["sum"]["fx"], abs=1e-10)
    assert r2["energy"] == pytest.approx(r0["energy"], rel=1e-10)


def test_uniaxial_tension_is_invariant_under_refinement():
    st = convergence_study(_tension(), 2)
    assert all(s["status"] == "invariant" for s in st["series"].values())


def test_cantilever_energy_converges_monotonically_from_below():
    st = convergence_study(_cantilever(), 4)
    e = st["series"]["energy"]
    assert e["status"] == "converging"
    assert all(b > a for a, b in zip(e["values"], e["values"][1:]))
    assert 1.0 < e["order"] < 2.5
    assert e["extrapolated"] > e["values"][-1]


def test_dof_cap_truncates_instead_of_solving():
    st = convergence_study(_cantilever(), 5, max_dof=3000)
    assert st["truncated"] and st["levels"][-1]["dof"] <= 3000


def test_non_boundary_facet_is_rejected():
    P = _cantilever()
    m = skfem.MeshTri(np.asarray(P["mesh"]["nodes"]).T, np.asarray(P["mesh"]["elements"]).T)
    interior = int(sorted(set(range(m.facets.shape[1])) - {int(f) for f in m.boundary_facets()})[0])
    P["neumann"] = {str(interior): [0.0, -1.0]}
    with pytest.raises(EvaluationError):
        refine_payload(P, 1)
