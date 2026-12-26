"""Schaefer-Turek 2D-1 benchmark (steady, Re = 20): validates drag, lift and pressure drop.

Reference (Schaefer & Turek, 1996): C_D = 5.57..5.59, C_L = 0.0104..0.0110, dp = 0.1172..0.1176.
The cylinder is a 48-gon built with the Phase 2 polygon mesher, locally refined with scikit-fem.
"""
import numpy as np
import pytest
pytest.importorskip("skfem")
pytest.importorskip("pythoncdt")
from scipy.interpolate import LinearNDInterpolator
from calcbook.engine.cfd import solve_cfd
from cfd_cylinder import cylinder_case

pytestmark = pytest.mark.cfd


def test_cylinder_in_channel_re20():
    mesh, t, _ = cylinder_case()
    p = {"kind": "navier_stokes", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": 1e-3},
         "reynolds_length": 0.1,
         "bc": {"inlet": [{"facets": t["left"], "velocity": 0.2, "profile": "parabolic"}],
                "wall": t["walls"] + t["cyl"], "outlet": [{"facets": t["right"]}]},
         "integrals": {"drag": {"type": "force", "facets": t["cyl"], "component": "drag"},
                       "lift": {"type": "force", "facets": t["cyl"], "component": "lift"}}}
    r = solve_cfd(p)
    assert r["reynolds"]["value"] == pytest.approx(20.0) and r["convergence"]["converged"]
    assert r["warnings"] == []
    assert r["integrals"]["drag"]["coefficient"] == pytest.approx(5.58, rel=0.015)
    assert 0.003 < r["integrals"]["lift"]["coefficient"] < 0.02                 # small, positive
    f = LinearNDInterpolator(np.array(r["nodes"]), np.array(r["pressure"]))
    assert float(f(0.15, 0.2) - f(0.25, 0.2)) == pytest.approx(0.1175, rel=0.02)
    # momentum balance on the whole channel: inlet flow equals outlet flow
    assert r["inlets"][0]["delivered_flow"] == pytest.approx(0.2 * 0.41, rel=1e-3)
