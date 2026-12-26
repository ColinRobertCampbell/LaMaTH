import math
import numpy as np
import pytest
pytest.importorskip("skfem")
pytestmark = pytest.mark.cfd
from calcbook.engine.cfd import solve_cfd
from calcbook.engine.errors import EvaluationError
from cfd_mesh import rect
from test_cfd_steady import cavity


def channel(mu=1.0, U=0.5, L=2.0, H=1.0, **opts):
    mesh, t = rect(L, H, 12, 6)
    return {"kind": "transient", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": mu},
            "reynolds_length": H,
            "bc": {"inlet": [{"facets": t["left"], "velocity": U, "profile": "parabolic"}],
                   "wall": t["bottom"] + t["top"], "outlet": [{"facets": t["right"]}]},
            "integrals": {"dp": {"type": "pressure_drop", "from": t["left"], "to": t["right"]},
                          "q_out": {"type": "flow_rate", "facets": t["right"]}},
            "options": opts}, t


def test_startup_converges_to_poiseuille():
    p, _ = channel(dt=0.1, t_end=8.0)
    r = solve_cfd(p)
    assert r["status"] == "ok" and r["transient"]["completed"] and r["transient"]["steps"] == 80
    assert r["integrals"]["dp"]["value"] == pytest.approx(12 * 1.0 * 0.5 * 2.0, rel=5e-3)
    assert r["integrals"]["q_out"]["value"] == pytest.approx(0.5, rel=1e-3)
    s = r["series"]
    assert len(s["t"]) == 80 and len(s["integrals"]["dp"]) == 80
    assert s["integrals"]["dp"][-1] == pytest.approx(r["integrals"]["dp"]["value"])


def test_transient_reaches_the_steady_cavity_solution():
    ps = cavity(10)
    steady = solve_cfd(ps)
    pt = cavity(10)
    pt["kind"] = "transient"
    pt["options"] = {"dt": 0.5, "t_end": 40.0, "scheme": "bdf2"}
    tr = solve_cfd(pt)
    assert np.max(np.abs(np.array(tr["velocity"]) - np.array(steady["velocity"]))) < 5e-3


def couette_exact(y, t, U=1.0, H=1.0, nu=1.0, terms=60):
    u = U * y / H
    for n in range(1, terms):
        u += 2 * U / (n * math.pi) * (-1) ** n * math.sin(n * math.pi * y / H) * math.exp(-n * n * math.pi ** 2 * nu * t / H ** 2)
    return u


def couette(scheme, dt):
    mesh, t = rect(2.0, 1.0, 6, 16)
    p = {"kind": "transient", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": 1.0},
         "bc": {"wall": [{"facets": t["top"], "velocity": [1.0, 0.0]}, t["bottom"]],
                "outlet": [{"facets": t["left"] + t["right"]}]},
         "options": {"dt": dt, "t_end": 0.2, "scheme": scheme, "inlet_ramp": 0.0}}
    r = solve_cfd(p)
    nodes = np.array(r["nodes"]); v = np.array(r["velocity"])
    sel = np.abs(nodes[:, 0] - 1.0) < 1e-9
    y, u = nodes[sel, 1], v[sel, 0]
    return max(abs(a - couette_exact(b, 0.2)) for a, b in zip(u, y) if 0.2 < b < 0.95)


def test_bdf2_is_more_accurate_than_implicit_euler_on_start_up_couette():
    e_be = couette("implicit_euler", 0.02)
    e_b2 = couette("bdf2", 0.02)
    assert e_be < 0.05 and e_b2 < 0.05
    assert e_b2 < e_be


def test_step_cap_returns_incomplete_never_finished():
    p, _ = channel(dt=0.1, t_end=10.0, max_steps=5)
    r = solve_cfd(p)
    assert r["status"] == "incomplete" and r["transient"]["completed"] is False
    assert r["transient"]["steps"] == 5 and r["transient"]["t_reached"] == pytest.approx(0.5)
    assert any("INCOMPLETE" in w for w in r["warnings"])


def test_wall_clock_cap():
    p, _ = channel(dt=0.01, t_end=50.0, max_steps=100000, max_seconds=0.3)
    r = solve_cfd(p)
    assert r["status"] == "incomplete" and "wall-clock" in r["transient"]["reason"]
    assert 0 < r["transient"]["steps"] < 5000


def test_input_validation():
    p, _ = channel()
    with pytest.raises(EvaluationError, match="dt and options.t_end"):
        solve_cfd(p)
    p, _ = channel(dt=0.1, t_end=1.0, scheme="rk4")
    with pytest.raises(EvaluationError, match="scheme"):
        solve_cfd(p)
    p, _ = channel(dt="0.1 m", t_end=1.0)
    with pytest.raises(EvaluationError, match="dimensions of time"):
        solve_cfd(p)
    p, _ = channel(dt=0.1, t_end=1.0, max_seconds=1e6)
    with pytest.raises(EvaluationError, match="max_seconds"):
        solve_cfd(p)


def test_snapshots_are_capped():
    p, _ = channel(dt=0.1, t_end=2.0, snapshot_every=5)
    assert len(solve_cfd(p)["snapshots"]) == 4
    p, _ = channel(dt=0.01, t_end=20.0, snapshot_every=1, max_steps=100000)
    with pytest.raises(EvaluationError, match="snapshots"):
        solve_cfd(p)
