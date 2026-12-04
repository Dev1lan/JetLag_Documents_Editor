from app.extract import condition_spans, detect_modality, find_values


def test_values_and_bounds():
    v = find_values("Радиальный зазор ротора — не более 0,5 мм.")
    assert len(v) == 1 and v[0]["bound"] == "max" and v[0]["n1"] == 0.5
    v = find_values("Давление — от 18 до 21 МПа.")
    assert v[0]["bound"] == "range" and (v[0]["n1"], v[0]["n2"]) == (18, 21)
    v = find_values("Периодичность — не реже одного раза в 2 года.")
    assert v[0]["bound"] == "max" and v[0]["unit"].dim == "calendar"
    v = find_values("Допуск 12,0 ± 0,1 мм.")
    assert v[0]["bound"] == "tol" and v[0]["tol"] == 0.1


def test_codes_are_not_values():
    assert find_values("Насос НП-89 по ТУ 4143-005 и РТО-17 ред. 1.") == []


def test_conditions():
    s = "При эксплуатации в условиях повышенной запылённости периодичность осмотра насоса — 300 лётных часов."
    sp = condition_spans(s)
    assert sp and s[sp[0][0]:sp[0][1]] == "При эксплуатации в условиях повышенной запылённости"
    s2 = "При кратковременной работе (не более 5 мин) температура жидкости допускается до 105 °C."
    a, b = condition_spans(s2)[0]
    assert "(не более 5 мин)" in s2[a:b]


def test_modality():
    assert detect_modality("Проверка герметичности обязательна.") == "must"
    assert detect_modality("Допускается не выполнять проверку.") == "may_not"
    assert detect_modality("Запрещается эксплуатация.") == "prohibited"
    assert detect_modality("Допускается замена аналогом.") == "may"
