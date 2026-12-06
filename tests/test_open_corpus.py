"""Реальный открытый корпус data/open (директивы лётной годности): связи документов, опечатка в номере,
совместимость формулировок и артефакт распознавания."""
from pathlib import Path

import pytest

from app.pipeline import list_corpus, run_pipeline

OPEN = Path(__file__).resolve().parents[1] / "data" / "open"
pytestmark = pytest.mark.skipif(not OPEN.exists(), reason="нет data/open")


@pytest.fixture(scope="module")
def res():
    return run_pipeline(list_corpus(OPEN), backend="rules", analysis_date="2026-12-04")


def _docs(res):
    return {d["doc_id"]: d for d in res["documents"]}


def test_cancellations_make_docs_not_in_force(res):
    d = _docs(res)
    assert d["OPEN-001"]["in_force"] is False and "OPEN-002" in d["OPEN-001"]["force_note"]
    assert d["OPEN-005"]["in_force"] is False and "OPEN-006" in d["OPEN-005"]["force_note"]
    assert d["OPEN-004"]["in_force"] is True


def test_supersession_findings_are_info(res):
    sup = {(c["doc_a"], c["doc_b"]): c for c in res["conflicts"] if c["type"] == "supersession"}
    assert ("OPEN-002", "OPEN-001") in sup
    assert ("OPEN-006", "OPEN-005") in sup
    assert ("OPEN-006", "OPEN-004") in sup and "дополняет" in sup[("OPEN-006", "OPEN-004")]["explanation"]
    assert all(c["is_info"] and c["status"] == "info" for c in sup.values())


def test_typo_in_document_number(res):
    typos = [c for c in res["conflicts"] if c["type"] == "revision" and "опечатка" in c["explanation"]]
    assert typos and all(c["doc_a"] == "OPEN-004" and c["proposed_value"] == "2020-FATA-01020A-03" for c in typos)
    assert all("\n" not in c["proposal"] for c in typos)


def test_cancelling_doc_mention_is_not_stale_reference(res):
    bad = [c for c in res["conflicts"] if c["type"] == "revision" and c["doc_a"] == "OPEN-006"]
    assert not bad


def test_ps90a_300_hours_compatible(res):
    notes = [n for n in res["notes"] if set(n["docs"]) == {"OPEN-007", "OPEN-008"}]
    assert notes, "«в течении 300 часов» и «не более 300 часов» должны быть совместимы"
    assert not [c for c in res["conflicts"] if {c["doc_a"], c["doc_b"]} == {"OPEN-007", "OPEN-008"} and not c["is_info"]]


def test_ocr_artifact_flagged_low_confidence(res):
    ocr = [c for c in res["conflicts"] if c.get("ocr_suspect")]
    cm = {c["claim_id"]: c for c in res["claims"]}
    assert ocr
    for c in ocr:   # «5015 л.ч.» (OCR) против «50+5 л.ч.» в соседних пунктах
        vals = {cm[c["claim_a"]]["value_raw"], cm[c["claim_b"]]["value_raw"]}
        assert any(v.endswith("5015 л.ч.") for v in vals) and "50+5 л.ч." in vals  # «каждые 5015 л.ч.» — значение с формулировкой периодичности
        assert c["severity"] == "low" and c["confidence"] < 0.5 and "сверить с оригиналом" in c["proposal"]
    # других «настоящих» числовых коллизий в согласованных директивах Ансат нет
    real = [x for x in res["conflicts"] if x["type"] in ("numeric", "date_term", "unit") and not x.get("ocr_suspect")]
    assert not real


def test_ansat_resource_consistent(res):
    cm = {c["claim_id"]: c for c in res["claims"]}
    pairs = [n for n in res["notes"] if n["kind"] == "consistent" and set(n["docs"]) == {"OPEN-009", "OPEN-010"}]
    vals = {cm[n["claim_a"]]["value_raw"] for n in pairs}
    assert "300 л.ч." in vals and "не более 0,014 мм" in vals


def test_english_doc_does_not_crash(res):
    d = _docs(res)["OPEN-005"]
    assert d["language"] == "en" and d["warning"]


def _cite_findings(res):
    cm = {c["claim_id"]: c for c in res["claims"]}
    return {(c["doc_a"], c["doc_b"]): c for c in res["conflicts"]
            if c["type"] == "revision" and str((cm[c["claim_a"]]["key_entity"] or [""])[0]).startswith("cite:")}


def test_changed_revisions_of_attached_technical_decisions(res):
    """Одно и то же техническое решение в разных директивах приложено в разных редакциях."""
    f = _cite_findings(res)
    assert set(f) == {("OPEN-003", "OPEN-004"), ("OPEN-009", "OPEN-010"), ("OPEN-001", "OPEN-002"), ("OPEN-005", "OPEN-006")}
    assert all(f[k]["rule_applied"] == "newer_version" for k in
               (("OPEN-001", "OPEN-002"), ("OPEN-005", "OPEN-006")))
    assert all(f[k]["expert_required"] and f[k]["proposed_value"] is None for k in
               (("OPEN-003", "OPEN-004"), ("OPEN-009", "OPEN-010")))
    ed = f[("OPEN-009", "OPEN-010")]
    assert not ed["is_info"] and "издание 2 / 3" in ed["explanation"]
    for k in (("OPEN-001", "OPEN-002"), ("OPEN-005", "OPEN-006")):   # старая ссылка — в отменённой директиве
        assert f[k]["is_info"] and "листов" in f[k]["explanation"]
    cm = {c["claim_id"]: c for c in res["claims"]}
    docs = _docs(res)
    for c in f.values():
        for cid in (c["claim_a"], c["claim_b"]):
            x = cm[cid]
            assert docs[x["doc_id"]]["text"][x["value_start"]:x["value_end"]] == x["value_raw"]
