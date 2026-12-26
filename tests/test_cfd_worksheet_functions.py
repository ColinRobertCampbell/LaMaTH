import json
import pytest
pytest.importorskip("skfem")
pytest.importorskip("sympy")
from calcbook.engine import cfd, cfd_worksheet
from calcbook.engine.errors import EvaluationError
from test_cfd_stokes import poiseuille


def pj(output, **extra):
    p, _ = poiseuille()
    p["output"] = output
    p.update(extra)
    return json.dumps(p)


def test_registration_adds_the_selector_functions():
    funcs, sel = {}, []
    cfd_worksheet.register_cfd_functions(funcs, sel.extend)
    assert set(funcs) == {"cfd_solve", "cfd_value", "cfd_at"} and sel == ["cfd_solve", "cfd_value", "cfd_at"]


def test_cfd_at_samples_a_solved_field_with_units():
    from calcbook.engine.units import ureg
    # Poiseuille, U = 0.5, H = 1: u_x = 6 U y (H - y) / H^2, peak 1.5 U at mid-height
    ux = cfd_worksheet._f_cfd_at(pj("dp"), "ux", 1.0, 0.5)
    assert ux.check("[length] / [time]") and ux.to("m/s").magnitude == pytest.approx(0.75, rel=1e-6)
    y = 0.125                                                       # a mesh vertex row (16x8 mesh): exact
    near_wall = cfd_worksheet._f_cfd_at(pj("dp"), "ux", ureg.Quantity(100, "cm"), ureg.Quantity(y, "m"))
    assert near_wall.to("m/s").magnitude == pytest.approx(6 * 0.5 * y * (1 - y), rel=1e-6)    # lengths convert
    between = cfd_worksheet._f_cfd_at(pj("dp"), "ux", 1.0, 0.1).to("m/s").magnitude
    assert between == pytest.approx(6 * 0.5 * 0.1 * 0.9, rel=0.05)                            # linear between vertices
    p = cfd_worksheet._f_cfd_at(pj("dp"), "pressure", 1.0, 0.5)
    assert p.check("[pressure]") and p.to("Pa").magnitude == pytest.approx(12.0, rel=1e-3)     # half the 24 Pa drop
    import math
    assert math.isnan(cfd_worksheet._f_cfd_at(pj("dp"), "ux", 5.0, 0.5).magnitude)             # outside the channel
    assert cfd_worksheet._f_cfd_at(pj("dp"), "vorticity", 1.0, 0.5).check("1/[time]")
    with pytest.raises(EvaluationError, match="unknown field"):
        cfd_worksheet._f_cfd_at(pj("dp"), "temperature", 1.0, 0.5)
    with pytest.raises(EvaluationError, match="no scalar"):
        cfd_worksheet._f_cfd_at(pj("dp"), "scalar", 1.0, 0.5)
    with pytest.raises(EvaluationError, match="in quotes"):
        cfd_worksheet._f_cfd_at(pj("dp"), 3, 1.0, 0.5)
    with pytest.raises(EvaluationError, match="must be a length"):
        cfd_worksheet._f_cfd_at(pj("dp"), "ux", ureg.Quantity(1, "s"), 0.5)


def test_cfd_value_returns_unit_carrying_quantities():
    dp = cfd_worksheet._f_cfd_value(pj("dp"))
    assert dp.check("[pressure]") and dp.to("kPa").magnitude == pytest.approx(0.024, rel=1e-5)     # 12 mu U L / H^2 = 24 Pa
    f = cfd_worksheet._f_cfd_value(pj("f_bottom"))
    assert f.check("[force]") and f.to("N").magnitude == pytest.approx(12.0, rel=1e-5)   # dp H / 2 per wall
    q = cfd_worksheet._f_cfd_value(pj("q_out"))
    assert q.check("[length] ** 3 / [time]")
    cd = cfd_worksheet._f_cfd_value(pj("f_bottom.coefficient"))
    assert cd.dimensionless
    re = cfd_worksheet._f_cfd_value(pj("reynolds"))
    assert re.dimensionless and re.magnitude == pytest.approx(0.25)    # rho U H / mu = 1*0.5*1/2


def test_cfd_solve_matrix_shape():
    m = cfd_worksheet._f_cfd_solve(pj("dp"))
    assert m.shape[1] == 2 and m.shape[0] > 10


def test_errors_surface_as_evaluation_errors():
    with pytest.raises(EvaluationError):
        cfd_worksheet._f_cfd_value(pj(None))
    with pytest.raises(EvaluationError, match="no integral"):
        cfd_worksheet._f_cfd_value(pj("zzz"))
