"""Adaptive refinement: marking, BC carry-over, and adaptive vs uniform.

True errors come from the Galerkin identity ||e||^2 = 2 (U_ref - U_h) (fixed
loads, zero prescribed displacement) against a reference energy taken from a
much larger adaptive run, so the reference error is far below the errors tested.
"""
import numpy as np
import pytest

skfem = pytest.importorskip("skfem")
from calcbook.engine.fea import (adaptive_study, dorfler_mark, refine_payload,   # adjust to your package path
                                 refine_payload_adaptive, solve_elasticity)
from calcbook.engine.errors import EvaluationError


def _payload(mesh, **extra):
    P = {"kind": "elasticity",
         "mesh": {"nodes": [[float(x), float(y)] for x, y in mesh.p.T],
                  "elements": [[int(i), int(j), int(k)] for i, j, k in mesh.t.T]},
         "material": {"E": 1000.0, "nu": 0.3, "plane": "plane_stress"}}
    P.update(extra)
    return P


def _facets(m, pred):
    out = []
    for fid in m.boundary_facets():
        pts = m.p[:, m.facets[:, int(fid)]]
        if pred(pts[0].mean(), pts[1].mean()):
            out.append(str(int(fid)))
    return out


def _clamped_square_gravity():                       # smooth load, zero prescribed displacement
    m = skfem.MeshTri().init_tensor(np.linspace(0, 1, 3), np.linspace(0, 1, 3))
    return _payload(m, dirichlet={f: [0.0, 0.0] for f in _facets(m, lambda x, y: True)}, body_force=[0.0, -1.0])


def _cantilever():
    m = skfem.MeshTri().init_tensor(np.linspace(0, 2, 5), np.linspace(0, 1, 3))
    return _payload(m, dirichlet={f: [0.0, 0.0] for f in _facets(m, lambda x, y: x < 1e-12)},
                    neumann={f: [0.0, -1.0] for f in _facets(m, lambda x, y: x > 2 - 1e-12)})


def _lshape():                                       # clamp the left edge, shear the bottom edge
    m = skfem.MeshTri.init_lshaped().refined(1)
    return _payload(m, dirichlet={f: [0.0, 0.0] for f in _facets(m, lambda x, y: x < -1 + 1e-12)},
                    neumann={f: [0.0, -1.0] for f in _facets(m, lambda x, y: y < -1 + 1e-12)})


def _true_err(U_ref, U_h):
    return float(np.sqrt(max(2.0 * (U_ref - U_h), 1e-300)))


def _slope(dofs, errs):
    return float(np.polyfit(np.log(dofs), np.log(errs), 1)[0])


# ---- marking -------------------------------------------------------------
def test_dorfler_marks_on_contribution_and_meets_theta():
    e2 = np.array([5.0, 1.0, 1.0, 0.5, 0.25, 0.25])
    marked = dorfler_mark(e2, 0.5)
    assert marked == [0]                                       # 5.0 alone is already >= 0.5 * 8.0
    marked = dorfler_mark(e2, 0.8)
    assert sum(e2[marked]) >= 0.8 * e2.sum() - 1e-12
    assert marked == [0, 1, 2]                                 # total 8.0 -> need 6.4; 5.0 + 1.0 = 6.0 falls short, so a third is required


def test_dorfler_set_is_minimal():
    rng = np.random.default_rng(0)
    e2 = rng.random(200) ** 3
    for theta in (0.3, 0.5, 0.9):
        m = dorfler_mark(e2, theta)
        assert e2[m].sum() >= theta * e2.sum() * (1 - 1e-12)
        smaller = sorted(e2[m])[1:]                            # drop the least element of the set
        assert sum(smaller) < theta * e2.sum()


# ---- BC carry-over -------------------------------------------------------
def test_bcs_are_carried_by_geometry_and_load_is_conserved():
    P = _cantilever()
    marked = list(range(0, len(P["mesh"]["elements"]), 3))
    Q = refine_payload_adaptive(P, marked)
    assert len(Q["neumann"]) >= len(P["neumann"]) and len(Q["dirichlet"]) >= len(P["dirichlet"])
    r = solve_elasticity(Q)["reactions"]["sum"]
    assert r["fx"] == pytest.approx(0.0, abs=1e-10)
    assert r["fy"] == pytest.approx(1.0, abs=1e-10)            # support carries the unit tip shear
    # nothing marked -> same mesh, same BCs
    Z = refine_payload_adaptive(P, [])
    assert Z["mesh"]["elements"] == P["mesh"]["elements"]


def test_pressure_load_is_conserved_through_refinement():
    m = skfem.MeshTri().init_tensor(np.linspace(0, 1, 3), np.linspace(0, 1, 3))
    P = _payload(m, dirichlet={f: [0.0, None] for f in _facets(m, lambda x, y: x < 1e-12)} |
                 {f: [None, 0.0] for f in _facets(m, lambda x, y: y < 1e-12)},
                 pressure={f: 10.0 for f in _facets(m, lambda x, y: x > 1 - 1e-12)})
    Q = refine_payload_adaptive(P, [0, 1, 2, 3])
    assert solve_elasticity(Q)["reactions"]["sum"]["fx"] == pytest.approx(10.0, abs=1e-9)    # compressive p=10 on the right edge (length 1) pushes toward -x; the support reacts +10


def test_interior_facet_bc_is_rejected():
    P = _cantilever()
    m = skfem.MeshTri(np.asarray(P["mesh"]["nodes"]).T, np.asarray(P["mesh"]["elements"]).T)
    interior = sorted(set(range(m.facets.shape[1])) - {int(f) for f in m.boundary_facets()})[0]
    P["neumann"] = {str(interior): [0.0, -1.0]}
    with pytest.raises(EvaluationError):
        refine_payload_adaptive(P, [0])


# ---- adaptive vs uniform -------------------------------------------------
def _compare(P, n_uniform=4, ref_dof=25000):
    ref = adaptive_study(P, theta=0.5, max_steps=40, max_dof=ref_dof)
    U_ref = ref["levels"][-1]["energy"]
    ud, ue = [], []
    for lv in range(n_uniform + 1):
        pl = P if lv == 0 else refine_payload(P, lv)
        r = solve_elasticity(pl)
        ud.append(2 * len(pl["mesh"]["nodes"])); ue.append(_true_err(U_ref, r["energy"]))
    ada = adaptive_study(P, theta=0.5, target_dof=ud[-1], max_steps=30)
    ad = [r["dof"] for r in ada["levels"]]
    ae = [_true_err(U_ref, r["energy"]) for r in ada["levels"]]
    a_at = float(np.exp(np.interp(np.log(ud[-1]), np.log(ad), np.log(ae))))
    return np.array(ud, float), np.array(ue), np.array(ad, float), np.array(ae), a_at, ada


def test_smooth_problem_adaptive_preserves_the_rate():
    ud, ue, ad, ae, a_at, _ = _compare(_clamped_square_gravity(), n_uniform=3, ref_dof=15000)
    assert abs(_slope(ad[-4:], ae[-4:]) - _slope(ud[-3:], ue[-3:])) < 0.1     # measured -0.52 vs -0.52
    assert a_at <= 1.05 * ue[-1]                                               # and never worse at equal DOF


def test_lshape_adaptive_clearly_beats_uniform():
    ud, ue, ad, ae, a_at, _ = _compare(_lshape(), n_uniform=3, ref_dof=20000)
    assert ue[-1] / a_at > 1.3                      # measured 1.57x lower true error at 1.7k DOF (2.1x at 6.4k, 40k reference)
    assert _slope(ad[-4:], ae[-4:]) < _slope(ud[-3:], ue[-3:]) - 0.1   # restores the optimal rate: -0.50 vs -0.34 (measured)


def test_lshape_hotspot_is_at_the_clamp_load_corner_not_the_reentrant_corner():
    P = _lshape()
    est = solve_elasticity(P)["estimator"]
    tri = np.asarray(P["mesh"]["elements"]); xy = np.asarray(P["mesh"]["nodes"])
    cen = xy[tri].mean(axis=1)[int(np.argmax(est["element_error_sq"]))]
    assert np.linalg.norm(cen - np.array([-1.0, -1.0])) < np.linalg.norm(cen - np.array([0.0, 0.0]))


def test_bisection_does_not_degrade_the_smallest_angle():
    ada = adaptive_study(_lshape(), theta=0.5, max_steps=6)
    angles = [r["min_angle"] for r in ada["levels"]]
    assert min(angles) >= angles[0] - 1e-9


def test_contribution_is_more_even_than_density_on_the_final_mesh():
    ada = adaptive_study(_lshape(), theta=0.5, max_steps=8)
    fm = ada["final_mesh"]
    e2 = np.asarray(fm["element_error_sq"]); dens = e2 / np.asarray(fm["element_area"])
    cv = lambda v: float(np.std(np.log10(v)))
    assert cv(e2) < cv(dens)       # adaptation equidistributes the contribution; density stays peaked on tiny elements
