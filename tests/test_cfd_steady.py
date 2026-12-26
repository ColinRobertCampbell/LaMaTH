import numpy as np
import pytest
pytest.importorskip("skfem")
pytestmark = pytest.mark.cfd
from calcbook.engine.cfd import solve_cfd, ConvergenceError
from calcbook.engine.errors import EvaluationError
from cfd_mesh import rect


def cavity(n=24, mu=0.01, **opts):
    mesh, t = rect(1.0, 1.0, n, n)
    return {"kind": "navier_stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": mu},
            "reynolds_length": 1.0,
            "bc": {"wall": [{"facets": t["top"], "velocity": [1.0, 0.0]},
                            t["left"] + t["right"] + t["bottom"]]},
            "options": opts}


def centerline_u(r, n):
    nodes = np.array(r["nodes"]); v = np.array(r["velocity"])
    sel = np.abs(nodes[:, 0] - 0.5) < 1e-9
    o = np.argsort(nodes[sel, 1])
    return nodes[sel, 1][o], v[sel, 0][o]


def test_lid_driven_cavity_re100_matches_ghia():
    r = solve_cfd(cavity(32))
    assert r["reynolds"]["value"] == pytest.approx(100.0)
    y, u = centerline_u(r, 32)
    assert u.min() == pytest.approx(-0.21090, rel=0.03)                  # Ghia et al. 1982
    assert np.interp(0.5, y, u) == pytest.approx(-0.20581, rel=0.03)
    assert np.interp(0.7344, y, u) == pytest.approx(0.00332, abs=0.01)
    assert min(r["stream_function"]) == pytest.approx(-0.103423, rel=0.03)  # primary vortex
    c = r["convergence"]
    assert c["converged"] and c["iterations"] == len(c["history"]) - 1 and c["residual"] < 1e-8
    res = [h["residual"] for h in c["history"]]
    assert res[0] > res[-1] and all("iter" in h for h in c["history"])


def test_newton_matches_picard_in_fewer_iterations():
    rp = solve_cfd(cavity(16))
    rn = solve_cfd(cavity(16, method="newton", picard_warmup=3))
    assert rn["convergence"]["method"] == "picard+newton"
    assert rn["convergence"]["iterations"] < rp["convergence"]["iterations"]
    assert np.allclose(rp["velocity"], rn["velocity"], atol=1e-6)
    assert any(h.get("step_length") for h in rn["convergence"]["history"])


def test_poiseuille_is_unchanged_by_convection():
    L, H, mu, U, rho = 2.0, 1.0, 0.05, 0.5, 1.0
    mesh, t = rect(L, H, 12, 6)
    p = {"kind": "navier_stokes", "mesh": mesh, "fluid": {"density": rho, "viscosity": mu},
         "reynolds_length": H,
         "bc": {"inlet": [{"facets": t["left"], "velocity": U, "profile": "parabolic"}],
                "wall": t["bottom"] + t["top"], "outlet": [{"facets": t["right"]}]},
         "integrals": {"dp": {"type": "pressure_drop", "from": t["left"], "to": t["right"]}}}
    r = solve_cfd(p)
    assert r["reynolds"]["value"] == pytest.approx(rho * U * H / mu)
    assert r["integrals"]["dp"]["value"] == pytest.approx(12 * mu * U * L / H ** 2, rel=1e-4)
    assert r["convergence"]["iterations"] <= 3


def test_non_convergence_is_refused_with_history():
    with pytest.raises(ConvergenceError) as e:
        solve_cfd(cavity(12, max_iterations=2, tolerance=1e-12))
    assert "No result is reported" in str(e.value)
    assert len(e.value.history) == 3 and e.value.history[-1]["residual"] > 1e-12


def test_reynolds_warning_and_hard_cap():
    r = solve_cfd(cavity(10, mu=1 / 150.0))
    assert any("exceeds the stated limit" in w for w in r["warnings"])
    with pytest.raises(EvaluationError, match="hard cap"):
        solve_cfd(cavity(10, mu=1e-4))                                   # Re = 10000
    r = solve_cfd(cavity(10, mu=1 / 150.0, re_warn=200.0))
    assert not any("exceeds the stated limit" in w for w in r["warnings"])
    with pytest.raises(EvaluationError, match="re_max may not exceed"):
        solve_cfd(cavity(10, re_max=1e6))


def test_defaulted_length_scale_is_flagged():
    p = cavity(8)
    del p["reynolds_length"]
    mesh, t = rect(2.0, 1.0, 8, 4)
    p = {"kind": "navier_stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": 0.1},
         "bc": {"inlet": [{"facets": t["left"], "velocity": 0.1, "profile": "parabolic"}],
                "wall": t["bottom"] + t["top"], "outlet": [{"facets": t["right"]}]}}
    r = solve_cfd(p)
    assert r["reynolds"]["length_m"] == pytest.approx(1.0)
    assert "defaulted" in r["reynolds"]["length_source"]
    assert any("reynolds_length was not stated" in w for w in r["warnings"])
