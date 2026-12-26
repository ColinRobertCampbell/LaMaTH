"""Regression: reactions must be counted once per constrained DOF.

Before the fix, a node shared by two pinned facets (every interior node of a
pinned edge, and a corner where two pinned edges meet) was added once per
facet, so a unit tension rig reported sum Fx = -1.875 instead of -1.000.
"""
import numpy as np
import pytest

skfem = pytest.importorskip("skfem")
from calcbook.engine.fea import solve_elasticity   # adjust to your package path


def _unit_square_tension(n=4, tx=1.0, E=1000.0, nu=0.3):
    nodes = [[i / n, j / n] for j in range(n + 1) for i in range(n + 1)]
    tris = []
    for j in range(n):
        for i in range(n):
            a = j * (n + 1) + i; b = a + 1; c = a + n + 1; d = c + 1
            tris += [[a, b, d], [a, d, c]]
    m = skfem.MeshTri(np.array(nodes).T, np.array(tris).T)
    dirichlet, neumann = {}, {}
    for fid in m.boundary_facets():
        a, b = (int(v) for v in m.facets[:, fid])
        x = (nodes[a][0] + nodes[b][0]) / 2
        y = (nodes[a][1] + nodes[b][1]) / 2
        if x < 1e-9:
            dirichlet[int(fid)] = [0.0, None]
        elif y < 1e-9:
            dirichlet[int(fid)] = [None, 0.0]
        elif x > 1 - 1e-9:
            neumann[int(fid)] = [tx, 0.0]
    return {"kind": "elasticity", "mesh": {"nodes": nodes, "elements": tris},
            "material": {"E": E, "nu": nu, "plane": "plane_stress"},
            "dirichlet": dirichlet, "neumann": neumann}


def test_reaction_sum_balances_applied_load():
    res = solve_elasticity(_unit_square_tension())
    s = res["reactions"]["sum"]
    assert s["fx"] == pytest.approx(-1.0, abs=1e-12)       # applied tx * edge length
    assert s["fy"] == pytest.approx(0.0, abs=1e-12)
    assert s["mz"] == pytest.approx(0.5, abs=1e-12)        # moment about origin balances the load's -0.5


def test_by_facet_sums_to_total():
    res = solve_elasticity(_unit_square_tension())
    bf = res["reactions"]["by_facet"]
    assert sum(v["fx"] for v in bf.values()) == pytest.approx(res["reactions"]["sum"]["fx"], abs=1e-12)
    assert sum(v["fy"] for v in bf.values()) == pytest.approx(res["reactions"]["sum"]["fy"], abs=1e-12)


def test_uniaxial_closed_form():
    res = solve_elasticity(_unit_square_tension(tx=1.0, E=1000.0, nu=0.3))
    umax = max(np.hypot(*d) for d in res["displacement"])
    assert umax == pytest.approx(np.hypot(1.0 / 1000.0, 0.3 / 1000.0), rel=1e-9)
