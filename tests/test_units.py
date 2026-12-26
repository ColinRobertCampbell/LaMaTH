import pytest
import pint
from calcbook.engine.units import ureg, format_quantity, coerce_to_unit
from calcbook.engine.errors import DimensionalError


def test_mm_has_length_dimension():
    q = ureg.Quantity(12, "mm")
    assert q.check("[length]")
    assert not q.check("[mass]")


def test_add_compatible():
    a = ureg.Quantity(1, "m")
    b = ureg.Quantity(50, "cm")
    assert (a + b).to("m").magnitude == pytest.approx(1.5)


def test_add_incompatible_raises():
    a = ureg.Quantity(1, "m")
    b = ureg.Quantity(1, "kg")
    with pytest.raises(pint.DimensionalityError):
        a + b


def test_mass_plus_force_raises():
    # 05 section 3 -- must not silently convert between mass and force.
    a = ureg.Quantity(1, "kg")
    b = ureg.Quantity(1, "N")
    with pytest.raises(pint.DimensionalityError):
        a + b


def test_compound_unit_power():
    area = ureg.Quantity(2, "m") ** 2
    assert area.check("[length]**2")


def test_format_prefers_compact():
    q = ureg.Quantity(0.012, "m")
    d = format_quantity(q)
    assert d["value"] == pytest.approx(12.0)
    assert d["unit"] == "mm"


def test_coerce_mismatched_unit():
    q = ureg.Quantity(1, "m")
    with pytest.raises(DimensionalError):
        coerce_to_unit(q, "s")