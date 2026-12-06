import pytest

from app import units


@pytest.mark.parametrize("text,key,dim", [
    ("мм", "mm", "length"), ("см", "cm", "length"), ("м", "m", "length"), ("дюйма", "in", "length"),
    ("кг", "kg", "mass"), ("lb", "lb", "mass"), ("фунта", "lb", "mass"),
    ("МПа", "MPa", "pressure"), ("кПа", "kPa", "pressure"), ("бар", "bar", "pressure"), ("psi", "psi", "pressure"),
    ("кгс/см²", "kgf_cm2", "pressure"), ("°C", "C", "temperature"), ("°F", "F", "temperature"),
    ("мес.", "mon", "calendar"), ("месяца", "mon", "calendar"), ("года", "yr", "calendar"), ("лет", "yr", "calendar"),
    ("сут.", "day", "calendar"), ("ч", "h", "duration"), ("мин", "min", "duration"),
    ("лётных часов", "fh", "flight_hours"), ("циклов", "cyc", "cycles"), ("Н·м", "Nm", "torque"),
])
def test_unit_recognition(text, key, dim):
    u, n = units.match_unit(text)
    assert u.key == key and u.dim == dim and n > 0


@pytest.mark.parametrize("v,src,dst_v,dst", [
    (1, "м", 1000, "мм"), (2.5, "см", 25, "мм"), (1, "дюйм", 25.4, "мм"),
    (27.6, "фунта", 12.519, "кг"), (10, "бар", 1.0, "МПа"), (6.0, "кгс/см²", 0.5884, "МПа"), (1000, "psi", 6.8948, "МПа"),
    (194, "°F", 90.0, "°C"), (2, "года", 24, "мес."), (90, "сут.", 2.957, "мес."), (30, "мин", 0.5, "ч"),
])
def test_conversion(v, src, dst_v, dst):
    u, _ = units.match_unit(src)
    assert units.to_base(v, u) == pytest.approx(dst_v, rel=1e-3)
    assert units.BASE[u.dim] == dst


def test_same_value_tolerance():
    assert not units.same_value(12.5, 12.519)
    assert units.same_value(0.1 + 0.2, 0.3)
    assert not units.same_value(12.5, 12.8)
    assert units.parse_number("5 000") == 5000
    assert units.parse_number("0,5") == 0.5
