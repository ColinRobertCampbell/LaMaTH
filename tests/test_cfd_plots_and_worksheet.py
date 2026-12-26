import json
import pytest
pytest.importorskip("skfem")
pytest.importorskip("matplotlib")
pytestmark = pytest.mark.cfd
from calcbook.engine import cfd, cfd_plots
from calcbook.engine.errors import EvaluationError
from cfd_mesh import rect
from test_cfd_stokes import poiseuille


@pytest.fixture(scope="module")
def result():
    return cfd.solve_cfd(poiseuille()[0])


@pytest.mark.parametrize("kind,opts", [
    ("contour", {"field": "pressure"}), ("contour", {"field": "stream_function", "nlevels": 8}),
    ("contour", {"field": "ux"}), ("quiver", {}), ("quiver", {"samples": 8}),
    ("streamline", {}), ("streamline", {"samples": 40, "density": 1.5}),
])
def test_every_plot_kind_renders_a_png(result, kind, opts):
    png = cfd_plots.render_png(result, kind, **opts)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 2000


@pytest.mark.parametrize("kind,opts,msg", [
    ("quiver", {"samples": 61}, "samples must be in"), ("quiver", {"samples": 3}, "samples must be in"),
    ("streamline", {"samples": 500}, "samples must be in"), ("streamline", {"density": 9}, "density must be in"),
    ("contour", {"nlevels": 100}, "nlevels must be in"), ("contour", {"field": "bogus"}, "unknown field"),
    ("contour", {"field": "scalar"}, "no 'scalar' field"), ("wireframe", {}, "unknown CFD plot kind"),
])
def test_sample_caps_and_field_names_are_enforced(result, kind, opts, msg):
    with pytest.raises(cfd_plots.PlotLimitError, match=msg):
        cfd_plots.figure(result, kind, **opts)


def payload_json(**extra):
    p, t = poiseuille()
    p["integrals"]["re_check"] = {"type": "flow_rate", "facets": t["right"]}
    p.update(extra)
    return json.dumps(p)


def test_worksheet_values_carry_units_and_cache_one_solve(monkeypatch):
    cfd._CACHE.clear()
    calls = []
    real = cfd.solve_cfd
    monkeypatch.setattr(cfd, "solve_cfd", lambda p: (calls.append(1), real(p))[1])
    r1, out = cfd.solve_cached(payload_json(output="dp"), "cfd_value")
    v, unit = cfd.output_value(r1, out)
    assert unit == "Pa" and v == pytest.approx(12 * 2.0 * 0.5 * 2.0, rel=1e-6)
    r2, out2 = cfd.solve_cached(payload_json(output="f_bottom"), "cfd_value")
    assert cfd.output_value(r2, out2)[1] == "N" and len(calls) == 1           # one solve, two values
    assert cfd.output_value(r2, "f_bottom.coefficient")[1] is None
    assert cfd.output_value(r2, "reynolds")[1] is None
    assert cfd.output_value(r2, "q_out")[1] == "m**3/s"


def test_worksheet_errors_are_clear():
    with pytest.raises(EvaluationError, match="add \"output\""):
        cfd.output_value(cfd.solve_cached(payload_json(), "cfd_value")[0], None)
    r, _ = cfd.solve_cached(payload_json(), "cfd_value")
    with pytest.raises(EvaluationError, match="no integral named"):
        cfd.output_value(r, "nope")
    with pytest.raises(EvaluationError, match="invalid JSON"):
        cfd.solve_cached("{bad", "cfd_value")
    with pytest.raises(EvaluationError, match="expects a JSON string"):
        cfd.solve_cached(3, "cfd_value")


def test_incomplete_transient_is_never_given_to_a_worksheet():
    mesh, t = rect(2.0, 1.0, 8, 4)
    p = {"kind": "transient", "mesh": mesh, "fluid": {"density": 1.0, "viscosity": 1.0},
         "bc": {"inlet": [{"facets": t["left"], "velocity": 1.0, "profile": "parabolic"}],
                "wall": t["bottom"] + t["top"], "outlet": [{"facets": t["right"]}]},
         "options": {"dt": 0.1, "t_end": 10.0, "max_steps": 2},
         "integrals": {"q": {"type": "flow_rate", "facets": t["right"]}}, "output": "q"}
    with pytest.raises(EvaluationError, match="incomplete"):
        cfd.solve_cached(json.dumps(p), "cfd_value")


def test_limits_manifest():
    lim = cfd.limits()
    assert lim["re_warn_default"] < lim["re_max_default"] <= lim["re_max_ceiling"]
    assert any("laminar" in s for s in lim["scope"])
