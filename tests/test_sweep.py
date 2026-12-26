"""Parametric sweeps: override values must round-trip through the parser."""
import pytest

from calcbook.engine.blocks import Block
from calcbook.studies.sweep import SweepSpec, _quantity_to_expr, run_sweep
from calcbook.engine.units import ureg


def sweep(blocks, inputs, outputs):
    return run_sweep(SweepSpec(inputs=inputs, outputs=outputs), blocks)["cases"]


def test_sweep_over_plain_numbers_gives_numeric_results():
    blocks = [Block(id="a", type="variable", name="k", expr="2"),
              Block(id="b", type="variable", name="p", expr="k*2")]
    cases = sweep(blocks, {"k": {"mode": "list", "values": [1, 2]}}, ["p"])
    assert [c["outputs"]["p"] for c in cases] == ["2", "4"]
    assert all(c["status"] == "ok" for c in cases)


def test_sweep_over_quantities_still_works():
    blocks = [Block(id="a", type="variable", name="k", expr="2 mm"),
              Block(id="b", type="variable", name="p", expr="k*2")]
    cases = sweep(blocks, {"k": {"mode": "list", "values": ["1 mm", "2 mm"]}}, ["p"])
    assert [c["outputs"]["p"] for c in cases] == ["2 mm", "4 mm"]


@pytest.mark.parametrize("value", [0.00001, 1e-12, 123456789012.0, 2.5, 3.0])
def test_values_round_trip_without_exponent_notation(value):
    text = _quantity_to_expr(ureg.Quantity(value))
    assert "e" not in text.lower()
    blocks = [Block(id="a", type="variable", name="k", expr="1"),
              Block(id="b", type="variable", name="p", expr="k*1")]
    (case,) = sweep(blocks, {"k": {"mode": "fixed", "value": value}}, ["p"])
    assert case["status"] == "ok" and "k" not in case["outputs"]["p"]


def test_range_sweep_with_units():
    blocks = [Block(id="a", type="variable", name="L", expr="1 m"),
              Block(id="b", type="variable", name="A", expr="L*L")]
    cases = sweep(blocks, {"L": {"mode": "range", "start": "1 m", "stop": "3 m", "step": "1 m"}}, ["A"])
    assert [c["status"] for c in cases] == ["ok"] * 3
