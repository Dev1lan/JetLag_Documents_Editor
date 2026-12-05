"""Сжатие пакета LLM: окно для числовых показателей не теряет значений и правильно переводит смещения."""
from app import indicator_flow as f


def test_numeric_window_keeps_values_and_maps_offsets():
    filler = "\n".join(f"Общее положение без значений номер {'а' * 40}" for _ in range(20))
    text = (filler + "\nКонтроль фильтроэлемента:\n— не реже одного раза в пять мес.\n" + filler
            + "\n4.2 Давление в системе не более 21 МПа.\n" + filler)
    window = f.numeric_window(text)
    assert window is not None
    compact, segments = window
    assert len(compact) < len(text) / 2
    assert "Контроль фильтроэлемента:" in compact and "пять мес." in compact and "21 МПа" in compact
    quote = "4.2 Давление в системе не более 21 МПа."
    row = f.map_row({"quote": quote, "offset": compact.index(quote)}, compact, segments, text)
    assert text[row["offset"]:row["offset"] + len(quote)] == quote
    bad = f.map_row({"quote": quote, "offset": 3}, compact, segments, text)
    assert text[bad["offset"]:bad["offset"] + len(quote)] == quote


def test_numeric_window_empty_without_values_and_none_when_dense():
    assert f.numeric_window("\n".join(["Общее положение без чисел." * 3] * 30)) == ("", [])
    assert f.numeric_window("Давление 5 МПа.\nМасса 3 кг.") is None


def test_spec_payload_drops_empty_fields():
    spec = f.IndicatorSpec(name="масса", entity="изделие", attribute="масса", units=["кг"])
    assert f.spec_payload(spec, collect=True) == {"name": "масса", "entity": "изделие", "attribute": "масса",
                                                  "value_type": "numeric", "units": ["кг"]}
