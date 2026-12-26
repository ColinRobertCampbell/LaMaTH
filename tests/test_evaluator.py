import pytest
from calcbook.engine.blocks import Block
from calcbook.engine.evaluator import evaluate_worksheet


def _v(id, name, expr, unit=None):
    return Block(id=id, type="variable", name=name, expr=expr, unit=unit)


def _r(id, name, unit=None):
    return Block(id=id, type="result", name=name, unit=unit)


def _c(id, expr, label=None):
    return Block(id=id, type="check", expr=expr, label=label)


def test_basic_variable():
    blocks = [_v("b1", "x", "5", "m")]
    per_block, scope = evaluate_worksheet(blocks)
    assert per_block["b1"].status == "ok"
    assert scope["x"].to("m").magnitude == pytest.approx(5)


def test_dependency_chain():
    blocks = [
        _v("b1", "a", "2"),
        _v("b2", "b", "a * 3"),
        _v("b3", "c", "b + 4"),
    ]
    _, scope = evaluate_worksheet(blocks)
    assert scope["c"].magnitude == pytest.approx(10)


def test_reverse_order_dependency():
    # c defined first, but the resolver must not care.
    blocks = [
        _v("b3", "c", "b + 4"),
        _v("b2", "b", "a * 3"),
        _v("b1", "a", "2"),
    ]
    _, scope = evaluate_worksheet(blocks)
    assert scope["c"].magnitude == pytest.approx(10)


def test_cycle_detected():
    blocks = [
        _v("b1", "a", "b + 1"),
        _v("b2", "b", "a + 1"),
    ]
    per_block, _ = evaluate_worksheet(blocks)
    assert per_block["b1"].status == "error"
    assert per_block["b2"].status == "error"


def test_undefined_variable_becomes_symbolic():
    blocks = [_v("b1", "x", "y + 1")]
    per_block, _ = evaluate_worksheet(blocks)
    # Post-patch rule (CHANGES.md section 6): a name defined nowhere in the
    # worksheet is a free symbol, so `x : y + 1` becomes a symbolic expression.
    assert per_block["b1"].status == "ok"


def test_duplicate_name():
    blocks = [
        _v("b1", "x", "1"),
        _v("b2", "x", "2"),
    ]
    per_block, _ = evaluate_worksheet(blocks)
    assert any(r.status == "error" for r in per_block.values())


def test_unit_conversion_in_check():
    blocks = [
        _v("b1", "L", "2000", "mm"),
        _v("b2", "dmax", "L / 250", "mm"),
        _c("b3", "dmax < 10 mm"),
    ]
    per_block, scope = evaluate_worksheet(blocks)
    assert per_block["b3"].status == "ok"
    assert per_block["b3"].pass_ is True


def test_division_by_zero():
    blocks = [_v("b1", "x", "1/0")]
    per_block, _ = evaluate_worksheet(blocks)
    assert per_block["b1"].status == "error"


def test_dimensional_mismatch_in_add():
    blocks = [
        _v("b1", "a", "1 m"),
        _v("b2", "b", "a + 1 kg"),
    ]
    per_block, _ = evaluate_worksheet(blocks)
    assert per_block["b2"].status == "error"


def test_result_block_reads_scope():
    blocks = [
        _v("b1", "a", "2 m"),
        _r("b2", "a", "mm"),
    ]
    per_block, _ = evaluate_worksheet(blocks)
    assert per_block["b2"].status == "ok"
    assert per_block["b2"].display["value"] == pytest.approx(2000)


def test_temperature_offset_units_follow_pints_rules():
    # pint 0.26 rules for degC (an offset unit):
    #   absolute + delta     -> absolute      (300 degC + 5 delta_degC = 305 degC)
    #   absolute - absolute  -> delta         (300 degC - 200 degC = 100 delta_degC)
    #   absolute + absolute  -> EvaluationError "Cannot add two absolute temperatures"
    #                           (ambiguous; _add() rewrites pint's raw
    #                           OffsetUnitCalculusError into worksheet wording)
    #   number * absolute    -> OffsetUnitCalculusError, built directly by _mul()
    blocks = [
        _v("b1", "T", "300 degC"),
        _v("b2", "dT", "5 delta_degC"),
        _v("b3", "T2", "T + dT"),               # ok: 305 degC
        _v("b4", "T3", "200 degC"),
        _v("b5", "dTot", "T - T3"),             # ok: 100 delta_degC
        _v("b6", "sumAbs", "T + T3"),           # error: absolute + absolute
    ]
    per_block, scope = evaluate_worksheet(blocks)
    assert per_block["b1"].status == "ok"
    assert per_block["b3"].status == "ok"
    assert scope["T2"].to("K").magnitude == pytest.approx(305 + 273.15)
    assert per_block["b5"].status == "ok"
    assert scope["dTot"].to("delta_degC").magnitude == pytest.approx(100)
    assert per_block["b6"].status == "error"
    assert "Cannot add two absolute temperatures" in per_block["b6"].error
    assert "delta_degC" in per_block["b6"].error
    assert per_block["b6"].error_type == "EvaluationError"