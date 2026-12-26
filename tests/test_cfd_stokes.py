import numpy as np
import pytest
pytest.importorskip("skfem")
pytestmark = pytest.mark.cfd
from calcbook.engine.cfd import solve_cfd
from calcbook.engine.errors import EvaluationError
from cfd_mesh import rect


def poiseuille(L=2.0, H=1.0, mu=2.0, U=0.5, nx=16, ny=8, **over):
    mesh, t = rect(L, H, nx, ny)
    p = {"kind": "stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": mu},
         "bc": {"inlet": [{"facets": t["left"], "velocity": U, "profile": "parabolic"}],
                "wall": t["bottom"] + t["top"], "outlet": [{"facets": t["right"], "pressure": 0.0}]},
         "reynolds_length": H,
         "integrals": {"dp": {"type": "pressure_drop", "from": t["left"], "to": t["right"]},
                       "q_in": {"type": "flow_rate", "facets": t["left"]},
                       "q_out": {"type": "flow_rate", "facets": t["right"]},
                       "f_bottom": {"type": "force", "facets": t["bottom"], "component": "drag"},
                       "f_top": {"type": "force", "facets": t["top"], "component": "drag"}}}
    p.update(over)
    return p, t


def test_poiseuille_is_reproduced_exactly():
    L, H, mu, U = 2.0, 1.0, 2.0, 0.5
    p, _ = poiseuille(L=L, H=H, mu=mu, U=U)
    r = solve_cfd(p)
    # Taylor-Hood represents the parabola exactly.
    for v, n in zip(r["velocity"], r["nodes"]):
        y = n[1]
        assert v[0] == pytest.approx(6 * U * y * (H - y) / H ** 2, abs=1e-9)
        assert abs(v[1]) < 1e-9
    dp = 12 * mu * U * L / H ** 2
    assert r["integrals"]["dp"]["value"] == pytest.approx(dp, rel=1e-6)
    assert r["integrals"]["q_in"]["value"] == pytest.approx(-U * H, rel=1e-9)
    assert r["integrals"]["q_out"]["value"] == pytest.approx(U * H, rel=1e-6)
    # wall shear: each wall carries half of dp*H in the flow direction
    assert r["integrals"]["f_bottom"]["value"] == pytest.approx(dp * H / 2, rel=1e-6)
    assert r["integrals"]["f_top"]["value"] == pytest.approx(dp * H / 2, rel=1e-6)
    assert r["convergence"]["converged"]


def test_pressure_outlet_level_is_set():
    p, t = poiseuille()
    p["bc"]["outlet"][0]["pressure"] = 123.0
    r = solve_cfd(p)
    out = [pr for pr, n in zip(r["pressure"], r["nodes"]) if abs(n[0] - 2.0) < 1e-9]
    assert np.mean(out) == pytest.approx(123.0, rel=1e-6)


def test_depth_scales_forces_and_flow_rate():
    p, _ = poiseuille()
    p["depth"] = "0.25 m"
    r = solve_cfd(p)
    r1 = solve_cfd(poiseuille()[0])
    assert r["integrals"]["q_out"]["value"] == pytest.approx(0.25 * r1["integrals"]["q_out"]["value"], rel=1e-9)
    assert r["integrals"]["f_bottom"]["value"] == pytest.approx(0.25 * r1["integrals"]["f_bottom"]["value"], rel=1e-9)


def test_symmetry_plane_matches_the_full_channel():
    # Half channel (wall at y=0, symmetry at y=h): developed gradient dp/dx = 3 mu U / h^2.
    mu, U, h, L = 1.0, 1.0, 0.5, 8.0
    mesh, t = rect(L, h, 64, 6)
    p = {"kind": "stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": mu},
         "bc": {"inlet": [{"facets": t["left"], "velocity": U}], "wall": t["bottom"],
                "symmetry": t["top"], "outlet": [{"facets": t["right"]}]}}
    r = solve_cfd(p)
    Q = r["inlets"][0]["delivered_flow"]            # uniform inlet is zeroed at the wall corner
    assert Q == pytest.approx(U * h * (1 - 1 / 36), rel=1e-6)
    assert any("delivers" in w for w in r["warnings"])           # 2.8% shortfall is above the 2% warning level
    pr = {round(n[0], 9): r["pressure"][i] for i, n in enumerate(r["nodes"]) if abs(n[1]) < 1e-12}
    xs = sorted(pr)
    x1, x2 = xs[len(xs) // 4], xs[len(xs) // 2]
    grad = (pr[x1] - pr[x2]) / (x2 - x1)
    assert grad == pytest.approx(3 * mu * (Q / h) / h ** 2, rel=0.005)
    # symmetry plane is a streamline: no flow through it
    uy_top = [v[1] for v, n in zip(r["velocity"], r["nodes"]) if abs(n[1] - h) < 1e-12]
    assert max(abs(a) for a in uy_top) < 1e-5


def test_moving_lid_couette():
    # Couette flow between a fixed floor and a lid at speed 2 with no pressure gradient.
    mesh, t = rect(2.0, 1.0, 8, 8)
    p = {"kind": "stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": 1.0},
         "bc": {"wall": [{"facets": t["top"], "velocity": [2.0, 0.0]}, t["bottom"][0]]
                          + t["bottom"][1:],
                "outlet": [{"facets": t["left"] + t["right"]}]}}
    r = solve_cfd(p)
    for v, n in zip(r["velocity"], r["nodes"]):
        if 1e-9 < n[0] < 2 - 1e-9:
            assert v[0] == pytest.approx(2.0 * n[1], abs=2e-3)


def test_closed_domain_needs_balanced_inflow():
    mesh, t = rect(1.0, 1.0, 4, 4)
    p = {"kind": "stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": 1.0},
         "bc": {"inlet": [{"facets": t["left"], "velocity": 1.0}],
                "wall": t["bottom"] + t["top"] + t["right"]}}
    with pytest.raises(EvaluationError, match="closed domain|cannot enter"):
        solve_cfd(p)


def test_lid_driven_cavity_pressure_is_zero_mean():
    mesh, t = rect(1.0, 1.0, 12, 12)
    p = {"kind": "stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": 1.0},
         "bc": {"wall": [{"facets": t["top"], "velocity": [1.0, 0.0]},
                         t["left"] + t["right"] + t["bottom"]]}}
    r = solve_cfd(p)
    assert any("up to a constant" in w for w in r["warnings"])
    import numpy as _np
    tri = _np.array(r["elements"]); pv = _np.array(r["pressure"])
    assert abs(pv[tri].mean()) < 1e-9          # uniform mesh: mean over triangles is the area mean
    assert max(r["speed"]) == pytest.approx(1.0, rel=1e-6)
