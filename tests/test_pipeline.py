"""Сквозной прогон на синтетическом корпусе: все внесённые противоречия найдены, совместимые — не помечены."""
import json
from pathlib import Path

import pytest

from app.metrics import evaluate
from app.pipeline import list_corpus, run_pipeline

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def result():
    return run_pipeline(list_corpus(ROOT / "data" / "synthetic"), backend="rules", analysis_date="2026-12-04", log=lambda *_: None)


def test_metrics(result):
    m = evaluate(ROOT / "data" / "ground_truth.json", result["documents"], result["claims"], result["conflicts"])
    assert m["applicable"]
    assert m["recall"] == 1.0, m["rows"]
    assert m["precision"] >= 0.9, m["false_positives"]
    assert m["compatible_ok"] == m["compatible_total"], m["compatible_rows"]
    assert m["rule_accuracy"] == 1.0


def test_all_types_present(result):
    types = {c["type"] for c in result["conflicts"]}
    assert {"numeric", "unit", "date_term", "terminology", "revision", "modality", "internal"} <= types


def test_quotes_are_literal(result):
    texts = {d["doc_id"]: d["text"] for d in result["documents"]}
    for c in result["claims"]:
        t = texts[c["doc_id"]]
        assert t[c["quote_start"]:c["quote_end"]] == c["quote"]
        if c["value_start"] >= 0 and c["source"] != "registry":
            assert t[c["value_start"]:c["value_end"]] == c["value_raw"]


def test_superseded_revision(result):
    d3 = next(d for d in result["documents"] if d["doc_id"] == "DOC-003")
    assert not d3["in_force"]
    assert any(c["type"] == "revision_superseded" for c in result["conflicts"])


def test_every_conflict_explained(result):
    for c in result["conflicts"]:
        assert c["rule_applied"] and c["explanation"] and c["proposal"]
        assert 0 < c["confidence"] <= 1


def test_analysis_date_changes_revision(result):
    # на дату до выхода ред. 2 (2026-03-01) действует ред. 1 — ссылка DOC-008 на ред. 1 не коллизия
    early = run_pipeline(list_corpus(ROOT / "data" / "synthetic"), backend="rules", analysis_date="2025-12-31", log=lambda *_: None)
    d4 = next(d for d in early["documents"] if d["doc_id"] == "DOC-004")
    assert not d4["in_force"]
    cm = {c["claim_id"]: c for c in early["claims"]}
    assert not any(c["type"] == "revision" and cm[c["claim_a"]]["doc_id"] == "DOC-008" for c in early["conflicts"])
