"""Регрессии, найденные на слепых контрольных наборах (data/blind): единицы, формулировки, таблицы, иерархия."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app import units
from app.extract import detect_modality, find_values
from app.pipeline import run_pipeline

ROOT = Path(__file__).resolve().parent.parent


# ---------- единицы и значения ----------

@pytest.mark.parametrize("text,key,dim", [
    ("л/ч", "l_h", "flow"), ("мл/ч", "ml_h", "flow"), ("км/ч", "km_h", "speed"),
])
def test_compound_units(text, key, dim):
    u, n = units.match_unit(text)
    assert u.dim == dim and n == len(text)


def test_compound_units_convert():
    a = find_values("Расход масла — не более 0,3 л/ч.")[0]
    b = find_values("Расход масла — не более 300 мл/ч.")[0]
    assert units.same_value(units.to_base(a["n1"], a["unit"]), units.to_base(b["n1"], b["unit"]))


def test_word_numbers_and_implied_periods():
    v = find_values("Проверку выполнять один раз в год.")
    assert v and v[0]["unit"].dim == "calendar" and units.to_base(v[0]["n1"], v[0]["unit"]) == units.to_base(12, units.match_unit("мес")[0])
    v = find_values("Осмотр — каждые шесть месяцев.")
    assert v and v[0]["n1"] == 6


def test_bound_phrasings():
    assert find_values("Температура масла не должна превышать 125 °C.")[0]["bound"] == "max"
    assert find_values("Давление не должно быть менее 0,3 МПа.")[0]["bound"] == "min"


def test_dates_and_page_counts_are_not_values():
    assert find_values("Утверждено 12 марта 2016 г.") == []
    assert find_values("Документ на 17 л.") == []


def test_yes_no_and_imperative_modality():
    assert detect_modality("Контровка гайки | обязательна") == "must"
    assert detect_modality("Защитная сетка воздухозаборника | не требуется") == "may_not"
    assert detect_modality("Выполнить проверку герметичности.") == "must"
    assert detect_modality("Допускается не более 3 запусков подряд.") != "may_not"


# ---------- сквозные проверки на маленьких корпусах ----------

HDR = """created_for_testing: true
doc_id: {id}
title: {title}
doc_type: {type}
doc_code: {code}
revision: {rev}
version_date: {date}
priority_level: {lvl}
status: действует
{extra}source_url: синтетический документ для теста
---

"""


def _doc(folder: Path, name: str, body: str, **h) -> None:
    h.setdefault("extra", "")
    (folder / name).write_text(HDR.format(**h) + body, "utf-8")


def _run(folder: Path) -> dict:
    return run_pipeline(sorted(folder.glob("*.txt")), backend="rules", analysis_date="2026-12-01", log=lambda *_: None)


def _real(res: dict) -> list[dict]:
    return [c for c in res["conflicts"] if not c.get("is_info")]


def test_table_row_vs_text_internal(tmp_path):
    _doc(tmp_path, "r.txt", "1. Общие сведения\n"
         "2. Наработка ВСУ на момент проверки составила 1 240 ч.\n\n"
         "Таблица 1 — Результаты\nПараметр | Значение\nНаработка ВСУ, ч | 1 420\n",
         id="R-1", title="Отчёт о проверке ВСУ", type="report", code="ОТЧ-1", rev="1", date="2025-01-10", lvl=5)
    res = _run(tmp_path)
    cm = {c["claim_id"]: c for c in res["claims"]}
    hit = [c for c in _real(res) if c["type"] == "internal"]
    assert hit, "текст и собственная таблица документа расходятся"
    assert {cm[hit[0]["claim_a"]]["clause"], cm[hit[0]["claim_b"]]["clause"]} == {"2", "Таблица 1"}
    assert hit[0]["rule_applied"] == "expert_required"


def test_unit_conversion_compatible_and_conflict(tmp_path):
    _doc(tmp_path, "a.txt", "3.1 Давление зарядки амортстойки — 9,8 МПа.\n3.2 Глубина износа диска не более 1,5 мм.\n",
         id="A", title="Нормы шасси", type="norm", code="НШ-1", rev="1", date="2024-01-01", lvl=1)
    _doc(tmp_path, "b.txt", "2.1 Давление зарядки амортстойки — 100 кгс/см².\n2.2 Глубина износа диска не более 1800 мкм.\n",
         id="B", title="Инструкция по осмотру шасси", type="instruction", code="ИШ-1", rev="1", date="2024-02-01", lvl=4)
    res = _run(tmp_path)
    conf = _real(res)
    assert len(conf) == 1, [c["explanation"] for c in conf]
    assert conf[0]["rule_applied"] == "hierarchy" and "1,5 мм" in conf[0]["proposal"]


def test_lower_level_cannot_relax_prohibition(tmp_path):
    _doc(tmp_path, "a.txt", "4.1 Выпуск ВС в рейс при неисправности хотя бы одного датчика дыма запрещается.\n",
         id="A", title="Нормы пожарной защиты", type="norm", code="НПЗ-1", rev="1", date="2024-01-01", lvl=1)
    _doc(tmp_path, "b.txt", "3. Допускается выпуск ВС в рейс с одним неисправным датчиком дыма при условии записи в журнал.\n"
         "4. Допускается запуск двигателя во время заправки при условии присутствия пожарного автомобиля.\n",
         id="B", title="Инструкция по обслуживанию", type="instruction", code="ИО-1", rev="1", date="2024-02-01", lvl=4)
    res = _run(tmp_path)
    conf = [c for c in _real(res) if c["type"] == "modality"]
    assert len(conf) == 1 and conf[0]["rule_applied"] == "hierarchy"


def test_title_based_and_cancelled_references(tmp_path):
    _doc(tmp_path, "a1.txt", "1. Ресурс колеса — 300 посадок.\n",
         id="A1", title="Регламент ТО шасси", type="manual", code="РТО-7", rev="2", date="2022-01-01", lvl=3)
    _doc(tmp_path, "a2.txt", "1. Ресурс колеса — 300 посадок.\n",
         id="A2", title="Регламент ТО шасси", type="manual", code="РТО-7", rev="3", date="2025-01-01", lvl=3,
         extra="supersedes: A1\n")
    _doc(tmp_path, "b.txt", "1. Работы выполнять по Регламенту ТО шасси редакции 2.\n"
         "2. Осмотр выполнять по ДЛГ-2023-11.\n",
         id="B", title="Инструкция", type="instruction", code="ИН-1", rev="1", date="2025-03-01", lvl=4)
    _doc(tmp_path, "c.txt", "1.3 Настоящая директива вводится взамен ДЛГ-2023-11, которая утрачивает силу.\n",
         id="C", title="Директива лётной годности", type="directive", code="ДЛГ-2025-07", rev="1", date="2025-06-01", lvl=1)
    res = _run(tmp_path)
    revs = [c for c in _real(res) if c["type"] == "revision"]
    txt = " ".join(c["explanation"] + c.get("proposal", "") for c in revs)
    assert len(revs) >= 2 and "ДЛГ-2023-11" in txt


def test_negated_term_definition_conflicts(tmp_path):
    _doc(tmp_path, "a.txt", "Термины и определения\n"
         "1.1 межремонтный ресурс: наработка изделия между двумя ремонтами с полной разборкой изделия.\n",
         id="A", title="Стандарт", type="standard", code="СТ-1", rev="1", date="2024-01-01", lvl=2)
    _doc(tmp_path, "b.txt", "Термины и определения\n"
         "1.1 межремонтный ресурс: наработка изделия между двумя ремонтами без разборки изделия.\n",
         id="B", title="Инструкция", type="instruction", code="ИН-1", rev="1", date="2024-02-01", lvl=4)
    res = _run(tmp_path)
    assert [c for c in _real(res) if c["type"] == "terminology"]


def test_implied_condition_in_same_document(tmp_path):
    _doc(tmp_path, "p.txt", "3.1 Подать питание на систему и выдержать время прогрева датчиков — 30 с.\n\n"
         "Таблица 2 — Параметры\nВремя прогрева датчика после подачи питания\t45 с\n",
         id="P", title="Программа проверки датчиков", type="technical", code="ПП-1", rev="1", date="2024-01-01", lvl=4)
    assert [c for c in _real(_run(tmp_path)) if c["type"] == "internal"]


# ---------- слепые контрольные наборы ----------

def test_blind_sets_metrics():
    sys.path.insert(0, str(ROOT / "scripts"))
    import eval as ev  # noqa: E402
    sets = sorted(p for p in (ROOT / "data" / "blind").iterdir() if (p / "answer_key.json").exists())
    assert sets
    rs = [ev.evaluate_set(s, "rules", "2026-12-01", False) for s in sets]
    found = sum(r["found"] for r in rs)
    gt = sum(r["gt"] for r in rs)
    pred = sum(r["pred"] for r in rs)
    tp = sum(round(r["precision"] * r["pred"]) for r in rs)
    assert found / gt >= 0.9 and tp / pred >= 0.95  # 3 смысловых пропуска (S6-C4, S6-C5, S7-C4) требуют знаний предметной области
    assert all(r["compatible_ok"] == r["compatible_total"] for r in rs), "ложная коллизия на совместимой паре"
    assert all(r["quotes_ok"] == r["found"] for r in rs), "цитата не совпадает с текстом документа"


def test_duration_cycles_and_periods_types(tmp_path):
    """«Даты и сроки» — срок / периодичность во времени; длительность процесса и счёт циклов — числовые."""
    _doc(tmp_path, "a.txt", "3.1 Время уборки шасси не должно превышать 12 с.\n"
         "3.2 Осмотр тормозных колодок выполняется каждые 300 циклов.\n"
         "3.3 Проверка давления в шинах выполняется один раз в 6 месяцев.\n",
         id="A", title="Нормы шасси", type="norm", code="НШ-1", rev="1", date="2024-01-01", lvl=1)
    _doc(tmp_path, "b.txt", "2.1 Время уборки шасси — не более 0,25 мин.\n"
         "2.2 Осмотр тормозных колодок выполняется каждые 400 циклов.\n"
         "2.3 Проверка давления в шинах выполняется один раз в год.\n",
         id="B", title="Руководство по ТО шасси", type="instruction", code="РШ-1", rev="1", date="2024-02-01", lvl=4)
    res = _run(tmp_path)
    cm = {c["claim_id"]: c for c in res["claims"]}
    got = {cm[c["claim_a"]]["dim"]: c["type"] for c in _real(res)}
    assert got == {"duration": "unit", "cycles": "numeric", "calendar": "date_term"}, got


def test_internal_conflict_is_expert_even_if_corroborated(tmp_path):
    _doc(tmp_path, "i.txt", "2.1 Замена масла выполняется каждые 1000 ч наработки.\n",
         id="I", title="Инструкция по замене масла", type="instruction", code="ИЗМ-1", rev="1", date="2024-01-01", lvl=4)
    _doc(tmp_path, "r.txt", "1. Общие сведения\n2. В период наблюдений замена масла выполнялась каждые 1000 ч наработки.\n\n"
         "Таблица 1 — Сводка\nПараметр | Значение\nМежзаменный интервал масла | 1200 ч\n",
         id="R", title="Отчёт об эксплуатации", type="report", code="ОТЧ-2", rev="1", date="2025-01-10", lvl=5)
    res = _run(tmp_path)
    internal = [c for c in _real(res) if c["type"] == "internal"]
    assert internal and all(c["rule_applied"] == "expert_required" for c in internal)
    assert "не основание" in internal[0]["explanation"]


def test_external_document_cited_in_different_revisions(tmp_path):
    """Номер внешнего документа: кириллица / латиница и шум распознавания (O вместо 0) не мешают сопоставлению."""
    _doc(tmp_path, "a.txt", "1. В соответствии с техническим решением № ТР-0010-OR-470-7731 на 9 л. выполнить осмотр.\n"
         "2. Сервисный бюллетень № СБ-52-00117 издание 1 выполнить до 01.06.2026.\n",
         id="A", title="Директива 1", type="norm", code="ДЛГ-1", rev="1", date="2024-01-01", lvl=1)
    _doc(tmp_path, "b.txt", "1. В соответствии с техническим решением № TP-OO10-OR-470-7731/А на 10 л. выполнить осмотр.\n"
         "2. Сервисный бюллетень № СБ-52-00117 издание 1 выполнить до 01.06.2026.\n",
         id="B", title="Директива 2", type="norm", code="ДЛГ-2", rev="1", date="2025-01-01", lvl=1)
    res = _run(tmp_path)
    rev = [c for c in _real(res) if c["type"] == "revision"]
    assert len(rev) == 1, [c["explanation"] for c in rev]
    c = rev[0]
    assert (c["doc_a"], c["doc_b"]) == ("A", "B") and c["rule_applied"] == "newer_version"
    assert c["proposed_value"] == "ТР-0010-OR-470-7731/A" and "Обновить ссылку в A" in c["proposal"]


def test_same_external_revision_and_corpus_codes_are_not_flagged(tmp_path):
    _doc(tmp_path, "a.txt", "1. Техническое решение № ТР-77-1234 издание 2 применяется.\n",
         id="A", title="Директива 1", type="norm", code="ДЛГ-1", rev="1", date="2024-01-01", lvl=1)
    _doc(tmp_path, "b.txt", "1. Техническое решение № ТР-77-1234 издание 2 от 01.02.2024 применяется.\n",
         id="B", title="Директива 2", type="norm", code="ДЛГ-2", rev="1", date="2025-01-01", lvl=1)
    assert not [c for c in _real(_run(tmp_path)) if c["type"] == "revision"]
