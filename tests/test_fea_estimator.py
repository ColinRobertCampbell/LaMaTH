"""ZZ error estimator: identities, and effectivity against a fine reference.

For fixed loads and zero prescribed displacement, Galerkin orthogonality gives
    ||u - u_h||_E^2 = 2 (U_ref - U_h),
so the true energy-norm error is available from a fine-mesh energy without a
closed form. That is what the effectivity checks use.
"""
import numpy as np
import pytest

skfem = pytest.importorskip("skfem")
from calcbook.engine.fea import refine_payload, solve_elasticity   # adjust to your package path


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


def _clamped_square_gravity():
    m = skfem.MeshTri().init_tensor(np.linspace(0, 1, 3), np.linspace(0, 1, 3))
    return _payload(m, dirichlet={f: [0.0, 0.0] for f in _facets(m, lambda x, y: True)},
                    body_force=[0.0, -1.0])


def _cantilever():
    m = skfem.MeshTri().init_tensor(np.linspace(0, 2, 5), np.linspace(0, 1, 3))
    return _payload(m, dirichlet={f: [0.0, 0.0] for f in _facets(m, lambda x, y: x < 1e-12)},
                    neumann={f: [0.0, -1.0] for f in _facets(m, lambda x, y: x > 2 - 1e-12)})


def test_stress_norm_equals_twice_the_energy():
    r = solve_elasticity(_cantilever())
    assert r["estimator"]["stress_norm_sq"] == pytest.approx(2.0 * r["energy"], rel=1e-10)


def test_constant_stress_field_is_recovered_exactly():
    m = skfem.MeshTri().init_tensor(np.linspace(0, 1, 3), np.linspace(0, 1, 3))
    P = _payload(m,
                 dirichlet={**{f: [0.0, None] for f in _facets(m, lambda x, y: x < 1e-12)},
                            **{f: [None, 0.0] for f in _facets(m, lambda x, y: y < 1e-12)}},
                 neumann={f: [1.0, 0.0] for f in _facets(m, lambda x, y: x > 1 - 1e-12)})
    e = solve_elasticity(P)["estimator"]
    assert e["error_norm"] < 1e-12


def test_element_errors_sum_to_the_global_estimate():
    e = solve_elasticity(_cantilever())["estimator"]
    assert np.sqrt(sum(e["element_error_sq"])) == pytest.approx(e["error_norm"], rel=1e-12)


@pytest.mark.parametrize("make", [_clamped_square_gravity, _cantilever])
def test_effectivity_approaches_one_and_never_overshoots_wildly(make):
    P = make()
    U_ref = solve_elasticity(refine_payload(P, 5))["energy"]   # ~16x finer than the finest level tested
    eff = []
    for lv in range(0, 4):
        r = solve_elasticity(P if lv == 0 else refine_payload(P, lv))
        true = np.sqrt(2.0 * (U_ref - r["energy"]))
        eff.append(r["estimator"]["error_norm"] / true)
    assert eff[0] < 0.85                      # under-predicts on the coarsest mesh (measured 0.64-0.70)
    assert 0.9 < eff[-1] < 1.1                # and converges to about 1 (measured 0.96-0.97 at 1100 DOF)
    assert all(b > a for a, b in zip(eff, eff[1:]))
