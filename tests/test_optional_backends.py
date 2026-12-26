"""The optional ƒx backends degrade with a message that names the fix (Phase 1, item 8)."""
import sys

import pytest

from helpers import evaluate


def test_missing_coolprop_gives_an_install_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, "CoolProp", None)
    monkeypatch.setitem(sys.modules, "CoolProp.CoolProp", None)
    r = evaluate('T : cp_T_sat("Water", 101325 Pa)', "T =")
    assert not r.ok(0)
    assert "pip install CoolProp" in r.error(0)
    assert r.error_type(0) == "EvaluationError"


def test_worksheets_without_fluids_or_coolprop_still_evaluate(monkeypatch):
    monkeypatch.setitem(sys.modules, "CoolProp", None)
    monkeypatch.setitem(sys.modules, "CoolProp.CoolProp", None)
    r = evaluate("a : 2 m", "b : 3 m", "c : a + b", "c =")
    assert r.ok(2) and r.num("c", "m") == pytest.approx(5)
