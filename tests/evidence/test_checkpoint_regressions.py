"""Приёмочные примеры для ветки fix/analysis-and-review-statuses.

Запуск из корня проекта через uv run --locked python -m pytest -q /путь/к/этому/файлу.
Нужен только режим правил. Временные комплекты создаются средствами pytest.
"""
from shutil import copyfile

import pytest
from fastapi.testclient import TestClient

from app.pipeline import ROOT, list_corpus, run_pipeline

DEMO = ROOT / "fixtures" / "demo"
REFERENCE = {"filename": "01-reference.txt", "clause": "3.2", "confirmed": True}


def analyze(files, day="2026-12-05", reference=None):
    return run_pipeline(list(files), backend="rules", analysis_date=day, reference=reference,
                        log=lambda *_: None)


def copy_demo(folder):
    for source in list_corpus(DEMO):
        copyfile(source, folder / source.name)


def test_checkpoint_demo_passes():
    result = analyze(list_corpus(DEMO), reference=REFERENCE)
    claims = {claim["claim_id"]: claim for claim in result["claims"]}
    docs = {doc["doc_id"]: doc for doc in result["documents"]}
    fixes = [c for c in result["conflicts"] if c["rule_applied"] == "operator_reference"]
    assert sorted(claims[c["target_claim"]]["value_num"] for c in fixes) == [18, 24]
    for finding in fixes:
        assert finding["proposed_value"] == "12 месяцев"
        assert claims[finding["winner_claim"]]["clause"] == "3.2"
        for claim_id in [finding["claim_a"], finding["claim_b"]]:
            claim = claims[claim_id]
            text = docs[claim["doc_id"]]["text"]
            assert text[claim["quote_start"]:claim["quote_end"]] == claim["quote"]
    assert sum(c["expert_required"] for c in result["conflicts"]) == 1


def test_reference_keeps_independent_conflict_for_modification_b(tmp_path):
    copy_demo(tmp_path)
    old_b = tmp_path / "04-other-modification.txt"
    new_b = tmp_path / "06-second-b.txt"
    new_b.write_text(old_b.read_text("utf-8").replace("24 месяца", "36 месяцев"), "utf-8")
    files = list_corpus(tmp_path)
    def has_b_pair(result):
        names = {doc["doc_id"]: doc["filename"] for doc in result["documents"]}
        return any({names.get(c["doc_a"]), names.get(c["doc_b"])} == {old_b.name, new_b.name}
                   for c in result["conflicts"] if not c["is_info"])
    assert has_b_pair(analyze(files))
    assert has_b_pair(analyze(files, reference=REFERENCE)), "Эталон А скрыл конфликт 24/36 для Б"


@pytest.mark.xfail(strict=True, raises=ValueError, reason="Эталон учитывает другой пункт для того же показателя")
def test_reference_selects_only_the_confirmed_clause(tmp_path):
    copy_demo(tmp_path)
    with (tmp_path / REFERENCE["filename"]).open("a", encoding="utf-8") as f:
        f.write("\n4.1 Для насоса Н-1 модификации Б в штатном режиме "
                "интервал периодического контроля составляет 24 месяца.\n")
    result = analyze(list_corpus(tmp_path), reference=REFERENCE)
    assert sum(c["rule_applied"] == "operator_reference" for c in result["conflicts"]) == 2


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Недатированная редакция зависит от порядка файлов")
def test_unknown_transition_cannot_rewrite_an_existing_reference(tmp_path):
    old, new, use = [tmp_path / f"{name}.txt" for name in ("old", "new", "use")]
    old.write_text("doc_id: OLD\ndoc_code: РТО-77\nrevision: 1\nversion_date: 2025-01-01"
                   "\n\n1.1 Интервал контроля — 12 месяцев.\n", "utf-8")
    new.write_text("doc_id: NEW\ndoc_code: РТО-77\nrevision: 2\nsupersedes: OLD"
                   "\n\n3.2 Настоящая редакция заменяет РТО-77 ред. 1.\n", "utf-8")
    use.write_text("doc_id: USE\n\n1.1 Контроль выполнять по РТО-77 ред. 1.\n", "utf-8")
    states = []
    for files in ((old, new, use), (new, old, use)):
        result = analyze(files)
        old_state = next(d["in_force"] for d in result["documents"] if d["doc_id"] == "OLD")
        current = result["run"]["registry"]["РТО-77"]["current"]
        false_rewrite = any(c["type"] == "revision" and c["doc_a"] == "USE"
                            and c["proposed_value"] == "РТО-77 ред. 2" for c in result["conflicts"])
        states.append((old_state, current, false_rewrite))
    assert states == [(True, "1", False), (True, "1", False)], states


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Статус заменённой редакции не учитывает дату анализа")
def test_historical_date_in_bundled_synthetic_corpus():
    result = analyze(list_corpus(ROOT / "data/synthetic"), day="2026-02-28")
    status = {d["doc_id"]: d["in_force"] for d in result["documents"]}
    assert (status["DOC-003"], status["DOC-004"]) == (True, False), status


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Карточка недатированной отмены расходится с реестром")
def test_undated_cancellation_keeps_card_consistent_with_document(tmp_path):
    (tmp_path / "old.txt").write_text("doc_id: OLD\ndoc_code: ABC-100\nversion_date: 2025-01-01"
                                      "\n\n1.1 Интервал контроля — 12 месяцев.\n", "utf-8")
    (tmp_path / "new.txt").write_text("doc_id: NEW\ndoc_code: DEF-200\n\n3.2 Отменяет ABC-100.\n", "utf-8")
    result = analyze(list_corpus(tmp_path))
    old = next(d for d in result["documents"] if d["doc_id"] == "OLD")
    assert old["in_force"]
    false_verdicts = [c["explanation"] for c in result["conflicts"] if c["type"] == "supersession"
                      and "на дату анализа old не действует" in c["explanation"].lower()]
    assert not false_verdicts, false_verdicts


@pytest.mark.parametrize("legacy", [False, True], ids=["persisted", "legacy"])
def test_accepted_edits_can_still_be_written_after_same_analysis(tmp_path, monkeypatch, legacy):
    monkeypatch.setenv("SBORSHCHIK_WORKSPACE", str(tmp_path))
    from app import main
    from app.store import Store

    db = Store(tmp_path / "checkpoint.sqlite")
    monkeypatch.setattr(main, "store", db)
    monkeypatch.setattr(main, "UPLOADS", tmp_path / "uploads")
    monkeypatch.setattr(main, "OUTPUT", tmp_path / "output")
    try:
        with TestClient(main.app) as client:
            files = [("files", (p.name, p.read_bytes(), "text/plain")) for p in list_corpus(DEMO)]
            uploaded = client.post("/api/upload", files=files)
            uploaded.raise_for_status()
            spec = {"corpus": uploaded.json()["corpus"], "backend": "rules",
                    "analysis_date": "2026-12-05", "reference": REFERENCE}
            client.post("/api/analyze", json=spec).raise_for_status()
            response = client.post("/api/accept-all", json={})
            response.raise_for_status()
            assert len(response.json()["accepted"]) == 2
            if legacy:
                # Old databases kept the span only in the current conflict row.
                with db.conn:
                    db.conn.execute("UPDATE decisions SET binding=NULL")
            client.post("/api/analyze", json=spec).raise_for_status()
            assert client.get("/api/dashboard").json()["approved"] == 2
            saved = client.post("/api/apply", json={})
            assert saved.status_code == 200, saved.text
            assert len(saved.json()["results"]) == 2
            checked = client.post("/api/recheck").json()["verification"]
            assert checked["remaining"] == 1
            assert checked["conflicts"][0]["expert_required"]
            changed = [
                (name, (filename, content + b"\nChanged\n", kind))
                if filename == "02-regulation.txt" else (name, (filename, content, kind))
                for name, (filename, content, kind) in files
            ]
            changed_key = client.post("/api/upload", files=changed).json()["corpus"]
            other = client.post("/api/analyze", json={**spec, "corpus": changed_key})
            assert other.status_code == 200 and other.json()["dashboard"]["approved"] == 1
            client.post("/api/analyze", json=spec).raise_for_status()
            assert client.get("/api/dashboard").json()["approved"] == 2
    finally:
        db.conn.close()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Дата вступления из текста пункта пока не используется")
def test_explicit_effective_date_and_evidence_in_document_body(tmp_path):
    old, new, use = [tmp_path / f"{name}.txt" for name in ("old", "new", "use")]
    old.write_text("doc_id: OLD\ndoc_code: РТО-77\nrevision: 1\nversion_date: 2025-01-01"
                   "\n\n1.1 Работы выполнять по инструкции.\n", "utf-8")
    new.write_text("doc_id: NEW\ndoc_code: РТО-77\nrevision: 2\nversion_date: 2026-11-01"
                   "\nsupersedes: OLD\n\n3.2 Настоящая редакция заменяет РТО-77 ред. 1 "
                   "и вступает в силу с 05.12.2026.\n", "utf-8")
    use.write_text("doc_id: USE\n\n1.1 Работы выполнять по РТО-77 ред. 1.\n", "utf-8")
    before = analyze([old, new, use], day="2026-12-04")
    after = analyze([old, new, use], day="2026-12-05")
    assert next(d["in_force"] for d in before["documents"] if d["doc_id"] == "OLD")
    assert not next(d["in_force"] for d in after["documents"] if d["doc_id"] == "OLD")
    finding = next(c for c in after["conflicts"] if c["type"] == "revision" and c["doc_a"] == "USE")
    evidence = [c for c in after["claims"] if c["claim_id"] in (finding["claim_a"], finding["claim_b"])]
    assert any(c["doc_id"] == "NEW" and c["clause"] == "3.2" and "05.12.2026" in c["quote"]
               for c in evidence)
