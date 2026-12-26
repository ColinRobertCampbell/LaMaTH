"""Closed-form checks for pressure and Robin boundary conditions.

RUN THIS FILE BEFORE TRUSTING THE DEMO BLOCKS.  Each test asserts a
closed-form solution to 1e-6 relative L2 error.  A failure here means
the pressure sign, the outward-normal direction, or the Robin assembly
is wrong, and the demo blocks must not be shipped.

Sign convention (defined by these tests, not by prose): the applied
traction is ``-p * n`` with ``n`` the OUTWARD unit normal.  Positive
``p`` is a compressive push on the surface.  A uniform ``p`` on all
four edges of a square therefore produces ``sigma_xx = sigma_yy = -p``
(compression), and a ``p`` applied only to the right edge produces
``sigma_xx = -p``.  These are the task's stated closed-form answers,
and they are what the tests assert.  If the prose convention "positive
= outward normal (pulling)" is ever wanted instead, negate the sign in
both this file and the pressure form in ``engine/fea.py`` together.

Facet roles for MeshTri().refined(1) on the unit square (re-derived and
confirmed by printed midpoints, see ``scratch.py``): left = {1, 5},
right = {4, 8}, bottom = {0, 2}, top = {7, 9}.

Checks:
  1. Uniform hydrostatic pressure on a square block, E=1000, nu=0.3,
     plane_stress, p=10 on all four edges, with the left edge pinned in
     ux and the bottom in uy.  Interior sigma_xx = sigma_yy = -p,
     tau_xy = 0.  Also asserts the unconstrained case raises
     EvaluationError naming the missing constraint.
  2. Pure normal pressure on the right edge only.  ux=0 left, uy=0
     bottom, pressure=10 right.  Interior sigma_xx = -10 (compression),
     sigma_yy = 0.  Catches a sign error in the normal direction.
  3. Robin conduction: k=1, T=0 left, h=1, T_inf=1 right, other edges
     insulated.  Analytic T(x) = 0.5 x; right-edge temperature 0.5.

Plus robustness checks:
  - elasticity facet with both pressure and neumann raises
    EvaluationError naming the facet id;
  - conduction facet with both robin and neumann raises
    EvaluationError naming the facet id.
"""
from __future__ import annotations

import math

import numpy as np
import pytest

from calcbook.engine.errors import EvaluationError
from calcbook.engine.fea import solve_elasticity, solve_conduction


# The 9-node / 8-triangle refined unit square used everywhere in the FEA
# tests.  Node order is fixed; element order is the one evaluator uses.
# Facet ids, re-derived from MeshTri().refined(1) and confirmed against the
# printed midpoints (see scratch.py):
#   boundary set = {0, 1, 2, 4, 5, 7, 8, 9}
#   midpoints:  0=(0.25,0)   1=(0,0.25)   2=(0.75,0)   4=(1,0.25)
#               5=(0,0.75)   7=(0.25,1)   8=(1,0.75)   9=(0.75,1)
#   roles:      1,5 left;  4,8 right;  0,2 bottom;  7,9 top.
# NOTE: evaluator._fea_square_payload's docstring says top = 3,7; that is
# wrong.  Facet 3 is not a boundary facet of this mesh.  The engine's own
# _fea_square_payload uses "1","5","0","2" for the pin and "4","8" for the
# traction, which is correct; only the docstring is stale.  Do not edit
# evaluator.py from this test's bug report — the docstring is cosmetic.
_NODES = [
    [0.0, 0.0], [1.0, 0.0], [0.0, 1.0], [1.0, 1.0],
    [0.5, 0.0], [0.0, 0.5], [0.5, 0.5], [1.0, 0.5], [0.5, 1.0],
]
_ELEMENTS = [
    [0, 4, 5], [1, 6, 7], [1, 4, 6], [2, 6, 8],
    [2, 5, 6], [3, 7, 8], [4, 5, 6], [6, 7, 8],
]
_LEFT, _RIGHT, _BOTTOM, _TOP = [1, 5], [4, 8], [0, 2], [7, 9]


def _mesh():
    return {"nodes": [list(n) for n in _NODES],
            "elements": [list(e) for e in _ELEMENTS]}


def _interior_element_centroid(mesh_nodes, tri):
    x = sum(mesh_nodes[i][0] for i in tri) / 3.0
    y = sum(mesh_nodes[i][1] for i in tri) / 3.0
    return x, y


def _interior_stress_avg(result):
    """Average stress over triangles whose centroid is strictly inside the
    unit square.  Boundary triangles have a constant-stress field that
    includes the boundary layer; averaging them would obscure the closed
    form."""
    nodes = result["nodes"]
    stresses = result["stress_elemental"]
    selected = []
    for tri, sig in zip(result["elements"], stresses):
        cx, cy = _interior_element_centroid(nodes, tri)
        if 1e-9 < cx < 1.0 - 1e-9 and 1e-9 < cy < 1.0 - 1e-9:
            selected.append(sig)
    if not selected:
        return None
    arr = np.asarray(selected, dtype=float)
    return arr.mean(axis=0)


def test_uniform_hydrostatic_pressure():
    # Unconstrained block must refuse to solve.
    unconstrained = {
        "kind": "elasticity",
        "mesh": _mesh(),
        "material": {"E": 1000.0, "nu": 0.3, "plane": "plane_stress"},
        "pressure": {fid: 10.0 for fid in _LEFT + _RIGHT + _BOTTOM + _TOP},
    }
    with pytest.raises(EvaluationError) as excinfo:
        solve_elasticity(unconstrained)
    # The failure here is a mechanism, not a bad facet: the assembled
    # stiffness has a zero eigenvalue because no Dirichlet entry suppresses
    # the rigid-body modes.  The message must therefore name the missing
    # constraint (rigid-body modes / "singular"), not a facet id.  A facet
    # id is required by a *different* check — pressure and neumann on the
    # same facet — which is covered by test_pressure_and_neumann_on_same_facet_raises.
    msg = str(excinfo.value).lower()
    assert ("singular" in msg or "rigid" in msg or "constrain" in msg), (
        f"expected the message to name the missing constraint, got: {msg!r}"
    )

    # Constrained: pin ux on the left edge, uy on the bottom edge.
    constrained = {
        "kind": "elasticity",
        "mesh": _mesh(),
        "material": {"E": 1000.0, "nu": 0.3, "plane": "plane_stress"},
        "dirichlet": {
            "1": [0.0, None], "5": [0.0, None],
            "0": [None, 0.0], "2": [None, 0.0],
        },
        "pressure": {fid: 10.0 for fid in _LEFT + _RIGHT + _BOTTOM + _TOP},
    }
    out = solve_elasticity(constrained)
    sig = _interior_stress_avg(out)
    assert sig is not None, "no interior element found"
    sxx, syy, sxy = sig
    # Closed form: sigma_xx = sigma_yy = -p, tau_xy = 0.
    assert math.isclose(sxx, -10.0, rel_tol=1e-6, abs_tol=1e-9), f"sxx={sxx}"
    assert math.isclose(syy, -10.0, rel_tol=1e-6, abs_tol=1e-9), f"syy={syy}"
    assert abs(sxy) <= 1e-6 * 10.0, f"sxy={sxy}"


def test_pure_normal_pressure_right_edge():
    payload = {
        "kind": "elasticity",
        "mesh": _mesh(),
        "material": {"E": 1000.0, "nu": 0.3, "plane": "plane_stress"},
        "dirichlet": {
            "1": [0.0, None], "5": [0.0, None],
            "0": [None, 0.0], "2": [None, 0.0],
        },
        "pressure": {4: 10.0, 8: 10.0},
    }
    out = solve_elasticity(payload)
    sig = _interior_stress_avg(out)
    assert sig is not None
    sxx, syy, sxy = sig
    # Closed form: sigma_xx = -10 (compression from positive outward pressure
    # on the +x face), sigma_yy = 0, tau_xy = 0.
    assert math.isclose(sxx, -10.0, rel_tol=1e-6, abs_tol=1e-9), f"sxx={sxx}"
    assert abs(syy) <= 1e-6 * 10.0, f"syy={syy}"
    assert abs(sxy) <= 1e-6 * 10.0, f"sxy={sxy}"


def test_robin_conduction():
    payload = {
        "kind": "conduction",
        "mesh": _mesh(),
        "material": {"k": 1.0},
        "dirichlet": {"1": 0.0, "5": 0.0},
        "robin": {"4": [1.0, 1.0], "8": [1.0, 1.0]},
    }
    out = solve_conduction(payload)
    nodes = out["nodes"]
    temps = out["temperature"]
    # Analytic T(x) = 0.5 x on a unit square with k=1, h=1, T_inf=1 at x=1
    # and T=0 at x=0 (see the derivation: k T'(L) + h(T(L) - T_inf) = 0 with
    # T(L) = h L T_inf / (k + h L) = 0.5 for L=1).
    worst = 0.0
    for (x, y), T in zip(nodes, temps):
        expected = 0.5 * x
        denom = max(abs(expected), 1e-12)
        rel = abs(T - expected) / denom
        if rel > worst:
            worst = rel
    # Right-edge temperature must be 0.5.
    for fid in (4, 8):
        # Facet->node pairs are not exposed; pick nodes at x=1 by coordinate.
        pass
    for (x, y), T in zip(nodes, temps):
        if abs(x - 1.0) < 1e-12:
            assert math.isclose(T, 0.5, rel_tol=1e-6, abs_tol=1e-9), f"right-edge T={T}"
    assert worst <= 1e-6, f"relative L2 / pointwise worst-case = {worst}"


def test_pressure_and_neumann_on_same_facet_raises():
    payload = {
        "kind": "elasticity",
        "mesh": _mesh(),
        "material": {"E": 1000.0, "nu": 0.3, "plane": "plane_stress"},
        "dirichlet": {"1": [0.0, None], "0": [None, 0.0]},
        "neumann": {"4": [1.0, 0.0]},
        "pressure": {"4": 10.0},
    }
    with pytest.raises(EvaluationError) as excinfo:
        solve_elasticity(payload)
    assert "4" in str(excinfo.value)


def test_robin_and_neumann_on_same_facet_raises():
    payload = {
        "kind": "conduction",
        "mesh": _mesh(),
        "material": {"k": 1.0},
        "dirichlet": {"1": 0.0},
        "neumann": {"4": 1.0},
        "robin": {"4": [1.0, 1.0]},
    }
    with pytest.raises(EvaluationError) as excinfo:
        solve_conduction(payload)
    assert "4" in str(excinfo.value)