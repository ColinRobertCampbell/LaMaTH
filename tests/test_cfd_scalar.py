import math
import numpy as np
import pytest
pytest.importorskip("skfem")
pytestmark = pytest.mark.cfd
from calcbook.engine.cfd import solve_cfd
from calcbook.engine.errors import EvaluationError
from cfd_mesh import rect


def plug(D, n=10, kind="stokes", **extra):
    """Uniform plug flow U = 1 left to right through slip walls; c = 0 at left, 1 at right."""
    mesh, t = rect(1.0, 1.0, n, 4)
    p = {"kind": kind, "mesh": mesh, "fluid": {"density": 1.0, "viscosity": 1.0},
         "bc": {"inlet": [{"facets": t["left"], "velocity": 1.0}], "slip": t["bottom"] + t["top"],
                "outlet": [{"facets": t["right"]}]},
         "scalar": {"diffusivity": D, "unit": "K",
                    "dirichlet": [{"facets": t["left"], "value": 0.0}, {"facets": t["right"], "value": 1.0}]},
         "integrals": {"j_in": {"type": "scalar_flux", "facets": t["left"]},
                       "j_out": {"type": "scalar_flux", "facets": t["right"]}}}
    p.update(extra)
    return p, t


def exact(x, pe):
    return (math.exp(pe * x) - 1) / (math.exp(pe) - 1)


def profile_along_x(r):
    nodes = np.array(r["nodes"]); c = np.array(r["scalar"])
    sel = np.abs(nodes[:, 1] - 0.5) < 1e-9
    o = np.argsort(nodes[sel, 0])
    return nodes[sel, 0][o], c[sel][o]


def test_moderate_peclet_matches_the_exact_profile():
    D = 0.2                       # Pe = U L / D = 5
    r = solve_cfd(plug(D, n=20)[0])
    x, c = profile_along_x(r)
    assert max(abs(a - exact(b, 5.0)) for a, b in zip(c, x)) < 0.01
    assert r["units"]["scalar"] == "K"


def test_scalar_flux_is_first_order_accurate_and_balances_as_the_mesh_refines():
    # Boundary fluxes use the boundary gradient of a P1 field, so they are O(h): the balance
    # error halves when the mesh is halved. (Documented in the README.)
    exact_in = 1 / (math.e - 1)
    errs = []
    for n in (20, 40):
        j = solve_cfd(plug(1.0, n=n)[0])["integrals"]
        errs.append(abs(j["j_in"]["value"] + j["j_out"]["value"]))
        assert j["j_in"]["value"] == pytest.approx(exact_in, rel=0.04)
        assert j["j_out"]["unit"].startswith("(K)")
    assert errs[1] < 0.6 * errs[0] and errs[1] < 0.035


def test_high_peclet_is_bounded_thanks_to_supg():
    r = solve_cfd(plug(1e-3, n=10)[0])                     # cell Peclet = 50
    c = np.array(r["scalar"])
    assert c.min() > -0.15 and c.max() < 1.15
    x, cx = profile_along_x(r)
    assert np.interp(0.5, x, cx) == pytest.approx(0.0, abs=0.05)


def test_pure_diffusion_in_a_closed_box_is_linear():
    mesh, t = rect(1.0, 1.0, 6, 6)
    p = {"kind": "stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": 1.0},
         "bc": {"wall": t["left"] + t["right"] + t["top"] + t["bottom"]},
         "scalar": {"diffusivity": 2.0, "dirichlet": [{"facets": t["left"], "value": 0.0},
                                                      {"facets": t["right"], "value": 1.0}]}}
    r = solve_cfd(p)
    for n, c in zip(r["nodes"], r["scalar"]):
        assert c == pytest.approx(n[0], abs=1e-9)


def test_source_and_flux_conditions():
    mesh, t = rect(1.0, 1.0, 6, 6)
    p = {"kind": "stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": 1.0},
         "bc": {"wall": t["left"] + t["right"] + t["top"] + t["bottom"]},
         "scalar": {"diffusivity": 1.0, "dirichlet": [{"facets": t["left"], "value": 0.0}],
                    "flux_in": [{"facets": t["right"], "value": 3.0}]}}
    r = solve_cfd(p)
    for n, c in zip(r["nodes"], r["scalar"]):
        assert c == pytest.approx(3.0 * n[0], abs=1e-9)                  # -D dc/dn = 3 inward at x=1


def test_scalar_input_checks():
    p, t = plug(0.1)
    p["scalar"]["dirichlet"].append({"facets": t["left"][:1], "value": 2.0})
    p["scalar"]["flux_in"] = [{"facets": t["left"][:1], "value": 1.0}]
    with pytest.raises(EvaluationError, match="both a Dirichlet and a flux"):
        solve_cfd(p)
    p, _ = plug(0.1)
    p["kind"] = "potential"
    with pytest.raises(EvaluationError, match="viscous flow solver"):
        solve_cfd(p)
    p, _ = plug(0.1)
    p["scalar"]["boussinesq"] = {"beta": 1e-3}
    with pytest.raises(EvaluationError, match="needs kind"):
        solve_cfd(p)
    p, _ = plug(0.1)
    p["scalar"]["diffusivity"] = "1 K"
    with pytest.raises(EvaluationError, match="dimensions of diffusivity"):
        solve_cfd(p)


def test_de_vahl_davis_natural_convection_ra1e4():
    """Differentially heated square cavity, Pr = 0.71, Ra = 1e4: Nu = 2.243 (de Vahl Davis, 1983)."""
    n = 28
    mesh, t = rect(1.0, 1.0, n, n)
    pr, ra = 0.71, 1.0e4
    p = {"kind": "navier_stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": pr},
         "reynolds_length": 1.0,
         "bc": {"wall": t["left"] + t["right"] + t["top"] + t["bottom"]},
         "scalar": {"diffusivity": 1.0, "unit": "K", "relax": 0.7,
                    "dirichlet": [{"facets": t["left"], "value": 1.0}, {"facets": t["right"], "value": 0.0}],
                    "boussinesq": {"beta": ra * pr, "reference": 0.5, "gravity": [0.0, -1.0]}},
         "integrals": {"nu_hot": {"type": "scalar_diffusive_flux", "facets": t["left"]},
                       "nu_cold": {"type": "scalar_diffusive_flux", "facets": t["right"]}},
         "options": {"max_iterations": 200, "tolerance": 1e-7}}
    r = solve_cfd(p)
    assert r["convergence"]["converged"]
    assert r["boussinesq"]["rayleigh"] == pytest.approx(ra, rel=1e-9)
    assert r["boussinesq"]["prandtl"] == pytest.approx(pr)
    assert -r["integrals"]["nu_hot"]["value"] == pytest.approx(2.243, rel=0.03)   # heat enters at the hot wall
    assert r["integrals"]["nu_hot"]["value"] + r["integrals"]["nu_cold"]["value"] == pytest.approx(0.0, abs=0.05)
    # hot fluid rises on the left wall: positive u_y there
    nodes = np.array(r["nodes"]); v = np.array(r["velocity"])
    near_left = (np.abs(nodes[:, 0] - 0.1) < 0.04) & (np.abs(nodes[:, 1] - 0.5) < 0.04)
    assert v[near_left, 1].max() > 1.0


def test_transient_scalar_front_advects():
    p, t = plug(1e-3, n=20, kind="transient")
    p["scalar"]["dirichlet"] = [{"facets": t["left"], "value": 1.0}]
    p["scalar"]["initial"] = 0.0
    p["options"] = {"dt": 0.02, "t_end": 0.5, "initial": "stokes"}
    r = solve_cfd(p)
    x, c = profile_along_x(r)
    assert np.interp(0.25, x, c) > 0.8 and np.interp(0.8, x, c) < 0.2
