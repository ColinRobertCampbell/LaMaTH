import math
import pytest
pytest.importorskip("skfem")
pytestmark = pytest.mark.cfd
from calcbook.engine.cfd import solve_cfd
from calcbook.engine.errors import EvaluationError
from cfd_mesh import rect

WATER = {"density": 1000.0, "viscosity": 1e-3}


def channel_payload(**over):
    mesh, t = rect(2.0, 1.0, 16, 8)
    p = {"kind": "potential", "mesh": mesh, "fluid": WATER,
         "bc": {"inlet": [{"facets": t["left"], "velocity": 2.0}],
                "outlet": [{"facets": t["right"], "pressure": 0.0}],
                "slip": t["bottom"] + t["top"]},
         "integrals": {"q_in": {"type": "flow_rate", "facets": t["left"]},
                       "q_out": {"type": "flow_rate", "facets": t["right"]},
                       "dp": {"type": "pressure_drop", "from": t["left"], "to": t["right"]}}}
    p.update(over)
    return p, t


def test_uniform_channel_is_exact():
    p, _ = channel_payload()
    r = solve_cfd(p)
    ux = [v[0] for v in r["velocity"]]
    uy = [v[1] for v in r["velocity"]]
    assert max(abs(a - 2.0) for a in ux) < 1e-9 and max(abs(a) for a in uy) < 1e-9
    assert r["integrals"]["q_in"]["value"] == pytest.approx(-2.0, rel=1e-9)     # entering
    assert r["integrals"]["q_out"]["value"] == pytest.approx(2.0, rel=1e-9)
    assert abs(r["integrals"]["dp"]["value"]) < 1e-6                             # Bernoulli, no change
    assert r["reynolds"]["value"] > 0 and r["convergence"]["converged"]


def test_stream_function_difference_is_the_flow_rate():
    p, t = channel_payload()
    r = solve_cfd(p)
    nodes = r["nodes"]
    psi = r["stream_function"]
    ys = {round(n[1], 9): psi[i] for i, n in enumerate(nodes) if abs(n[0] - 1.0) < 1e-9}
    assert abs(ys[1.0] - ys[0.0]) == pytest.approx(2.0, rel=1e-6)                # Q = U H


def test_parabolic_inlet_conserves_mass_and_develops_to_uniform():
    mesh, t = rect(6.0, 1.0, 36, 8)
    p = {"kind": "potential", "mesh": mesh, "fluid": WATER,
         "bc": {"inlet": [{"facets": t["left"], "velocity": 1.0, "profile": "parabolic"}],
                "outlet": [{"facets": t["right"]}], "slip": t["bottom"] + t["top"]},
         "integrals": {"q_in": {"type": "flow_rate", "facets": t["left"]},
                       "q_out": {"type": "flow_rate", "facets": t["right"]}}}
    r = solve_cfd(p)
    assert r["integrals"]["q_in"]["value"] == pytest.approx(-1.0, rel=2e-3)    # mean speed * H
    assert r["integrals"]["q_out"]["value"] == pytest.approx(1.0, rel=2e-2)
    # far downstream the profile is uniform at the mean speed
    far = [v[0] for v, n in zip(r["velocity"], r["nodes"]) if n[0] > 5.99]
    assert max(far) - min(far) < 0.1 and sum(far) / len(far) == pytest.approx(1.0, rel=0.05)


def test_unassigned_facets_are_refused():
    p, t = channel_payload()
    p["bc"]["slip"] = t["bottom"]            # top left unassigned
    with pytest.raises(EvaluationError, match="no boundary condition"):
        solve_cfd(p)


def test_facet_in_two_groups_is_refused():
    p, t = channel_payload()
    p["bc"]["wall"] = [t["bottom"][0]]
    with pytest.raises(EvaluationError, match="assigned to both"):
        solve_cfd(p)


def test_units_are_checked_and_converted():
    p, _ = channel_payload()
    p["fluid"] = {"density": "1 g/cm^3", "viscosity": "1 mPa*s"}
    p["bc"]["inlet"][0]["velocity"] = "200 cm/s"
    r = solve_cfd(p)
    assert r["reynolds"]["velocity_ms"] == pytest.approx(2.0)
    p["fluid"]["density"] = "1000 Pa"
    with pytest.raises(EvaluationError, match="dimensions of density"):
        solve_cfd(p)


def test_potential_needs_an_outlet_for_net_inflow():
    p, t = channel_payload()
    p["bc"]["outlet"] = []
    p["bc"]["slip"] = t["bottom"] + t["top"] + t["right"]
    with pytest.raises(EvaluationError, match="needs an outlet"):
        solve_cfd(p)
