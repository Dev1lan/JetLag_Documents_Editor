"""Submission regressions: precision, authority, definitions and explicit arithmetic.

New examples and negative controls accompany the already inspected regression sets.
These tests are not an independent estimate of production quality.
"""
from pathlib import Path
from types import SimpleNamespace
import importlib.util

import pytest

from app.pipeline import run_pipeline
from app.detect import condition_relation

ROOT = Path(__file__).resolve().parents[1]


def corpus(tmp_path, *texts):
    paths = []
    for i, text in enumerate(texts):
        p = tmp_path / f"{i}.txt"
        p.write_text(f"doc_id: D{i}\ncreated_for_testing: true\n---\n{text}\n", "utf-8")
        paths.append(p)
    result = run_pipeline(paths, backend="rules", analysis_date="2026-12-05")
    docs = {d["doc_id"]: d["text"] for d in result["documents"]}
    for claim in result["claims"]:
        assert docs[claim["doc_id"]][claim["quote_start"]:claim["quote_end"]] == claim["quote"]
        assert docs[claim["doc_id"]][claim["value_start"]:claim["value_end"]] == claim["value_raw"]
    return result


@pytest.mark.parametrize("value", ["100,5", "100,01", "99,99"])
def test_same_units_have_no_invented_one_percent_tolerance(tmp_path, value):
    result = corpus(tmp_path, "1.1 Масса насоса PX-9 — 100 кг.", f"1.1 Масса насоса PX-9 — {value} кг.")
    assert len(result["conflicts"]) == 1


@pytest.mark.parametrize("a,b,verdict", [
    ("1 МПа", "10 бар", "consistent"),
    ("9,8 МПа", "100 кгс/см²", "compatible"),
    ("9,8 МПа", "101 кгс/см²", "conflict"),
    ("1,00 МПа", "10,1 бар", "conflict"),
])
def test_unit_conversion_distinguishes_exact_rounded_and_different(tmp_path, a, b, verdict):
    result = corpus(tmp_path, f"1.1 Давление насоса PX-9 — {a}.", f"1.1 Давление насоса PX-9 — {b}.")
    if verdict == "conflict":
        assert result["conflicts"]
    else:
        assert not result["conflicts"]
        assert any(n["kind"] == verdict for n in result["notes"])
        if verdict == "compatible":
            assert "округлённый" in result["notes"][0]["note"]


def test_newer_instruction_cannot_establish_external_revision(tmp_path):
    paths = []
    for ident, kind, year, edition in [("N", "normative", 2024, 1), ("I", "instruction", 2026, 2)]:
        p = tmp_path / (ident + ".txt")
        p.write_text(f"doc_id: {ident}\ndoc_type: {kind}\nversion_date: {year}-01-01\n"
                     f"created_for_testing: true\n---\n1.1 Применить техническое решение № ТР-98-765 издание {edition}.", "utf-8")
        paths.append(p)
    result = run_pipeline(paths, analysis_date="2026-12-05")
    assert len(result["conflicts"]) == 1
    c = result["conflicts"][0]
    assert c["expert_required"] and c["winner_claim"] is None and c["proposed_value"] is None


@pytest.mark.parametrize("a,b,conflict", [
    ("Температурный порог — температура выше 120 °C.", "Температурный порог — температура выше 140 °C.", True),
    ("Температурный порог — температура выше 100 °C.", "Температурный порог — температура выше 212 °F.", False),
    ("Время защиты (ВЗ) — период от начала последнего этапа обработки.",
     "В настоящем отчёте время защиты отсчитывается от окончания последнего этапа обработки.", True),
])
def test_definition_criteria_survive_high_lexical_similarity(tmp_path, a, b, conflict):
    result = corpus(tmp_path, "2 Термины\n2.1 " + a, "2 Термины\n2.1 " + b)
    assert len([c for c in result["claims"] if c["kind"] == "term"]) == 2
    assert bool(result["conflicts"]) is conflict


def test_term_prefix_and_abbreviation_do_not_merge_an_action_with_equipment(tmp_path):
    result = corpus(tmp_path, "2 Термины\n2.1 Силовая установка (СУ) — комплекс оборудования.\n"
                    "2.2 Термин: работа силовой установки — проверка на земле.")
    assert len([c for c in result["claims"] if c["kind"] == "term"]) == 2
    assert not result["conflicts"]


@pytest.mark.parametrize("total,explicit,conflict", [("450", True, True), ("500", True, False), ("450", False, False)])
def test_sum_requires_explicit_elements_and_never_selects_a_correction(tmp_path, total, explicit, conflict):
    elements = " (левый + правый)" if explicit else ""
    result = corpus(tmp_path, "1.1 Полная ёмкость каждого резервного бака — 250 л.\n"
                    f"1.2 Суммарная ёмкость резервных баков{elements} — {total} л.")
    assert bool(result["conflicts"]) is conflict
    if conflict:
        c = result["conflicts"][0]
        assert c["type"] == "internal" and c["expert_required"] and c["proposed_value"] is None
        assert "2 × 250 л" in c["explanation"]


def test_braked_towing_is_compared_but_unbraked_towing_is_not(tmp_path):
    result = corpus(tmp_path, "1.1 Буксировка самолёта с заторможенными колёсами запрещается.",
                    "1.1 Допускается буксировка при включённом стояночном тормозе со скоростью не более 4 км/ч.")
    assert any(c["type"] == "modality" for c in result["conflicts"])
    result = corpus(tmp_path, "1.1 Буксировка самолёта с заторможенными колёсами запрещается.",
                    "1.1 Допускается буксировка при выключенном стояночном тормозе.")
    assert not result["conflicts"]


def test_braked_towing_keeps_separately_extracted_scope_conditions():
    a = SimpleNamespace(
        kind="modality", modification="", cond_ctx=[], cond_parts=[],
        quote="При обледенении запрещается буксировка с заторможенными колёсами.",
        condition_key=["обледенение"],
    )
    b = SimpleNamespace(
        kind="modality", modification="", cond_ctx=[], cond_parts=[],
        quote="При сухом покрытии допускается буксировка при включённом стояночном тормозе.",
        condition_key=["сухой", "покрытие"],
    )
    assert condition_relation(a, b) == "different"


def test_braked_towing_with_uncertain_overlap_never_suggests_automatic_edit(tmp_path):
    a = tmp_path / "normative.txt"
    b = tmp_path / "instruction.txt"
    a.write_text("doc_id: A\npriority_level: 1\n\n"
                 "1.1 При обледенении запрещается буксировка воздушного судна с заторможенными колёсами.", "utf-8")
    b.write_text("doc_id: B\npriority_level: 3\n\n"
                 "1.1 При сухом покрытии допускается буксировка воздушного судна при включённом стояночном тормозе.", "utf-8")

    result = run_pipeline([a, b], backend="rules", analysis_date="2026-12-05")

    conflict, = result["conflicts"]
    assert conflict["expert_required"]
    assert conflict["target_claim"] is None and conflict["proposed_value"] is None


def test_benchmark_has_a_revision_label_without_git(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("submission_benchmark", ROOT / "scripts/benchmark_precision_recall.py")
    import sys
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    assert module.code_revision() == "source-archive"


@pytest.mark.parametrize("analysis_date,new_active", [("2026-12-04", False), ("2026-12-05", True)])
def test_plain_txt_revision_and_effective_date_without_machine_headers(tmp_path, analysis_date, new_active):
    old = tmp_path / "old.txt"
    new = tmp_path / "new.txt"
    old.write_text("Регламент РТО-72\nРедакция 1 от 01.01.2024\n1 Требования\n1.1 Масса насоса — 10 кг.", "utf-8")
    new.write_text("Регламент РТО-72\nРедакция 2 от 01.11.2026\nВводится взамен редакции 1.\n"
                   "Вступает в силу с 05.12.2026.\n1 Требования\n1.1 Масса насоса — 12 кг.", "utf-8")
    result = run_pipeline([old, new], analysis_date=analysis_date)
    a, b = result["documents"]
    assert b["version_date"] == "2026-11-01" and b["effective_date"] == "2026-12-05"
    assert b["in_force"] is new_active and a["in_force"] is not new_active


def test_equipment_code_is_not_a_document_family(tmp_path):
    result = corpus(tmp_path, "Нормы обслуживания насосов ZZ-47\nРедакция 1 от 01.01.2024\n1.1 Масса насоса ZZ-47 — 100 кг.",
                    "Инструкция по обслуживанию насосов ZZ-47\nРедакция 2 от 01.01.2025\n1.1 Масса насоса ZZ-47 — 110 кг.")
    assert all(d["in_force"] and not d["doc_code"] for d in result["documents"])
    assert all(c["type"] != "revision_superseded" for c in result["conflicts"])


def test_five_file_upload_rehearsal_uses_actual_api(tmp_path):
    from scripts.submission_smoke import exercise
    result = exercise(tmp_path / "rehearsal")
    assert result["passed"] and result["input_files"] == 5 and not result["operator_reference"]
