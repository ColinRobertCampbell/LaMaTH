"""tests/test_fbd_equilibrium.py — equilibrium generator.

Covers the scope stated in engine/fbd_equilibrium.py: planar, single body,
statically determinate, exactly three reaction components, pure moments at
the origin only. Anything outside that scope must raise
UnsupportedFBDError with a message naming the reason.

These tests exercise the *generator* only. They do not exercise the
check_fbd evaluator builtin, the FBD editor UI, or the quality-gate wiring.
"""
from __future__ import annotations

import pytest

# Mark every test in this file so `pytest -m fbd` selects it. The
# generator has no dependencies beyond the stdlib, so this marker lets a
# CI job run these tests in a minimal environment without the rest of the
# suite's optional dependencies.
pytestmark = pytest.mark.fbd

from calcbook.engine.fbd_equilibrium import (
    UnsupportedFBDError,
    build_equilibrium_system,
    _components_for,
)


# ---------------------------------------------------------------------------
# Helpers: build the FBD payload shape the frontend actually produces.
# ---------------------------------------------------------------------------
def _pin(id_, x, y, rx, ry):
    return {"id": id_, "kind": "pin", "at": {"x": x, "y": y},
            "vars": {"Rx": rx, "Ry": ry}}

def _roller(id_, x, y, ry):
    return {"id": id_, "kind": "roller", "at": {"x": x, "y": y},
            "vars": {"Ry": ry}}

def _fixed(id_, x, y, rx, ry, m):
    return {"id": id_, "kind": "fixed", "at": {"x": x, "y": y},
            "vars": {"Rx": rx, "Ry": ry, "M": m}}

def _free(id_, x, y):
    return {"id": id_, "kind": "free", "at": {"x": x, "y": y}}

def _force(id_, var, dx, dy, x, y):
    return {"id": id_, "var": var, "dir": {"x": dx, "y": dy},
            "at": {"x": x, "y": y}}

def _moment(id_, var, x=0.0, y=0.0):
    return {"id": id_, "var": var, "at": {"x": x, "y": y}}


# ---------------------------------------------------------------------------
# 1. Simply-supported beam (pin + roller) with two applied loads.
# ---------------------------------------------------------------------------
def test_simply_supported_beam_two_loads():
    """A 4 m beam: pin at x=0, roller at x=4, downward loads at x=1 and x=3.

    Loads point in -y, so their direction vector is (0, -1) and the symbol
    carries the (positive) magnitude. The generated ΣM must have the two
    force moments negative (they act clockwise about the origin).
    """
    fbd = {
        "supports": [_pin("A", 0, 0, "R_Ax", "R_Ay"),
                     _roller("B", 4, 0, "R_By")],
        "forces":   [_force("F1", "F_1", 0, -1, 1, 0),
                     _force("F2", "F_2", 0, -1, 3, 0)],
        "moments":  [],
    }
    eq = build_equilibrium_system(fbd)
    assert eq.unknown_symbols == ["R_Ax", "R_Ay", "R_By"]
    assert len(eq.equations) == 3
    fx, fy, mz = eq.equations
    # ΣFx: only R_Ax.
    assert fx == "R_Ax == 0"
    # ΣFy: R_Ay + R_By + (-1)*F_1 + (-1)*F_2 (in some order).
    assert "R_Ay" in fy and "R_By" in fy
    assert "-1*F_1" in fy and "-1*F_2" in fy
    # ΣM about origin: +0*F_1 + (-1)*F_2 + 0*R_Ax - 0*R_Ay - 4*R_By.
    # The moment arm of F_1 at (1,0) with direction (0,-1) is 1*(-1)-0*0 = -1.
    # The moment arm of F_2 at (3,0) with direction (0,-1) is 3*(-1)-0*0 = -3.
    assert "-1*F_1" in mz
    assert "-3*F_2" in mz
    # R_By is drawn upward at x = 4, so about the origin it produces a
    # counter-clockwise moment of +4·R_By. The two downward loads produce
    # clockwise moments (negative). The residual is:
    #   -1·F_1 − 3·F_2 + 4·R_By = 0
    assert "4*R_By" in mz


# ---------------------------------------------------------------------------
# 2. Cantilever (fixed) — three unknowns, moment equation correct.
# ---------------------------------------------------------------------------
def test_cantilever_fixed_three_unknowns():
    """Fixed at origin with a downward load at the free end."""
    fbd = {
        "supports": [_fixed("A", 0, 0, "R_Ax", "R_Ay", "M_A")],
        "forces":   [_force("F1", "F_1", 0, -1, 3, 0)],
        "moments":  [],
    }
    eq = build_equilibrium_system(fbd)
    assert eq.unknown_symbols == ["R_Ax", "R_Ay", "M_A"]
    fx, fy, mz = eq.equations
    assert fx == "R_Ax == 0"
    assert "R_Ay" in fy and "-1*F_1" in fy
    assert "M_A" in mz
    assert "-3*F_1" in mz


# ---------------------------------------------------------------------------
# 3. Missing vars.Rx — raises with the slot name in the message.
# ---------------------------------------------------------------------------
def test_missing_reaction_slot_raises():
    fbd = {
        "supports": [
            {"id": "A", "kind": "pin", "at": {"x": 0, "y": 0},
             "vars": {"Ry": "R_Ay"}},              # Rx missing
            _roller("B", 4, 0, "R_By"),
        ],
        "forces":   [],
        "moments":  [],
    }
    with pytest.raises(UnsupportedFBDError) as exc:
        build_equilibrium_system(fbd)
    msg = str(exc.value)
    assert "'A'" in msg
    assert "'Rx'" in msg


# ---------------------------------------------------------------------------
# 4. Statically indeterminate (two pins) — raises with "indeterminate".
# ---------------------------------------------------------------------------
def test_indeterminate_raises():
    fbd = {
        "supports": [_pin("A", 0, 0, "R_Ax", "R_Ay"),
                     _pin("B", 4, 0, "R_Bx", "R_By")],
        "forces":   [],
        "moments":  [],
    }
    with pytest.raises(UnsupportedFBDError) as exc:
        build_equilibrium_system(fbd)
    assert "indeterminate" in str(exc.value).lower()


# ---------------------------------------------------------------------------
# 5. Free support — zero unknowns, not an error by itself.
# ---------------------------------------------------------------------------
def test_free_support_alone_is_zero_unknowns_error():
    """A free support contributes nothing, so the total is 0 unknowns and
    the generator raises (0 != 3). The *support parsing* must not raise."""
    fbd = {"supports": [_free("A", 0, 0)], "forces": [], "moments": []}
    # _components_for('free') is empty; the failure is the count check.
    assert _components_for("free") == ()
    with pytest.raises(UnsupportedFBDError) as exc:
        build_equilibrium_system(fbd)
    assert "0 unknown" in str(exc.value) or "0 unknowns" in str(exc.value)


def test_free_support_with_pin_and_roller_reduces_to_three():
    """A free support alongside a pin and a roller still totals 3 unknowns."""
    fbd = {
        "supports": [_free("X", 2, 0),
                     _pin("A", 0, 0, "R_Ax", "R_Ay"),
                     _roller("B", 4, 0, "R_By")],
        "forces":   [],
        "moments":  [],
    }
    eq = build_equilibrium_system(fbd)
    assert eq.unknown_symbols == ["R_Ax", "R_Ay", "R_By"]


# ---------------------------------------------------------------------------
# 6. Force with no var — raises with "must bind".
# ---------------------------------------------------------------------------
def test_force_without_var_raises():
    fbd = {
        "supports": [_pin("A", 0, 0, "R_Ax", "R_Ay"),
                     _roller("B", 4, 0, "R_By")],
        "forces":   [{"id": "F1", "dir": {"x": 1, "y": 0}, "at": {"x": 1, "y": 0}}],
        "moments":  [],
    }
    with pytest.raises(UnsupportedFBDError) as exc:
        build_equilibrium_system(fbd)
    assert "must bind" in str(exc.value)


# ---------------------------------------------------------------------------
# 7. Off-origin pure moment is refused (scope: origin only in v1).
# ---------------------------------------------------------------------------
def test_off_origin_pure_moment_raises():
    fbd = {
        "supports": [_pin("A", 0, 0, "R_Ax", "R_Ay"),
                     _roller("B", 4, 0, "R_By")],
        "forces":   [],
        "moments":  [_moment("M1", "M_1", x=2, y=0)],
    }
    with pytest.raises(UnsupportedFBDError) as exc:
        build_equilibrium_system(fbd)
    assert "origin" in str(exc.value)


# ---------------------------------------------------------------------------
# 8. Residual function source is present and executable.
# ---------------------------------------------------------------------------
def test_residual_source_is_executable():
    fbd = {
        "supports": [_pin("A", 0, 0, "R_Ax", "R_Ay"),
                     _roller("B", 4, 0, "R_By")],
        "forces":   [_force("F1", "F_1", 0, -1, 2, 0)],
        "moments":  [],
    }
    eq = build_equilibrium_system(fbd)
    ns: dict = {}
    exec(eq.residual_fn_source, ns)
    residuals = ns["_residuals"]({})
    assert len(residuals) == 3
    # At symbol value 0 the residuals are identically zero.
    assert residuals == (0, 0, 0)


# ---------------------------------------------------------------------------
# 9. SUPPORT_SPECS registry invariants.
# ---------------------------------------------------------------------------
def test_support_registry_components():
    assert _components_for("pin")     == ("Rx", "Ry")
    assert _components_for("roller")  == ("Ry",)
    assert _components_for("fixed")   == ("Rx", "Ry", "M")
    assert _components_for("free")    == ()
    with pytest.raises(UnsupportedFBDError):
        _components_for("welded")


# ---------------------------------------------------------------------------
# 10. Empty supports raises with a "no supports" message.
# ---------------------------------------------------------------------------
def test_no_supports_raises():
    with pytest.raises(UnsupportedFBDError) as exc:
        build_equilibrium_system({"supports": [], "forces": [], "moments": []})
    assert "no supports" in str(exc.value).lower()