"""Проверки повторной загрузки, покрытия сверки, истории отмен и копий."""
from datetime import datetime
import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.pipeline import ROOT, run_pipeline

REFERENCE = {"filename": "01-reference.txt", "clause": "3.2", "confirmed": True}


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("SBORSHCHIK_WORKSPACE", str(tmp_path / "work"))
    from app import main
    importlib.reload(main)

    class Clock:
        value = datetime(2026, 12, 5, 10, 0, 0)

        @classmethod
        def now(cls):
            return cls.value

    monkeypatch.setattr(main, "datetime", Clock)
    with TestClient(main.app) as client:
        yield client, Clock


def post(client, route, **kwargs):
    response = client.post("/api/" + route, **kwargs)
    assert response.status_code == 200, (route, response.status_code, response.text)
    return response.json()


def upload(client, inputs):
    return post(client, "upload", files=[
        ("files", (name, value.encode("utf-8"), "text/plain")) for name, value in inputs.items()
    ])["corpus"]


def analyze(client, corpus, reference=None):
    return post(client, "analyze", json={"corpus": corpus, "backend": "rules",
                                        "analysis_date": "2026-12-05", "reference": reference})


def demo():
    return {path.name: path.read_text("utf-8") for path in sorted((ROOT / "fixtures" / "demo").glob("*.txt"))}


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("same_second", [False, True], ids=["separate-seconds", "same-second"])
def test_upload_keeps_original_corpus_and_its_decisions(api, legacy, same_second):
    from app import main

    client, clock = api
    inputs = demo()
    original = upload(client, inputs)
    analyze(client, original, REFERENCE)
    assert len(post(client, "accept-all", json={})["accepted"]) == 2
    if legacy:
        with main.store.conn:
            main.store.conn.execute("UPDATE decisions SET binding=NULL")
    initial = analyze(client, original, REFERENCE)["dashboard"]
    assert initial["approved"] == 2
    assert len(post(client, "apply", json={})["results"]) == 2

    if not same_second:
        clock.value = clock.value.replace(second=1)
    changed_inputs = {**inputs, "02-regulation.txt": inputs["02-regulation.txt"] + "\nИзменённый документ.\n"}
    changed = upload(client, changed_inputs)
    assert analyze(client, changed, REFERENCE)["dashboard"]["approved"] == 1
    restored = analyze(client, original, REFERENCE)["dashboard"]
    print(f"legacy={legacy} same_second={same_second}: same_key={original == changed}, "
          f"approved={restored['approved']}, applied={restored['applied']}")
    assert original != changed, "Второй импорт перезаписал исходный комплект"
    assert (restored["approved"], restored["applied"]) == (2, 2)


def test_partial_catalog_should_not_confirm_resolution(api):
    client, _ = api
    inputs = {
        "one.txt": "doc_id: ONE\n\n1.1 Режим насоса X: автоматический.\n",
        "two.txt": "doc_id: TWO\n\n1.1 Режим насоса X: ручной.\n",
        "three.txt": "doc_id: THREE\n\n1.1 Масса изделия Р-3: 12 кг.\n",
    }
    analysis = analyze(client, upload(client, inputs))
    docs = client.get("/api/documents").json()
    checked = post(client, "recheck", json={})["verification"]
    print(analysis["run"]["n_claims"],
          [(d["filename"], d["n_claims"], d.get("needs_manual_review")) for d in docs],
          checked["complete"], checked["remaining"], checked["all_resolved"])
    assert not checked["all_resolved"], "Одно распознанное утверждение скрыло отсутствие сверки остальных документов"


@pytest.mark.parametrize("header_status", [False, True], ids=["clean-header", "superseded-header"])
def test_cancellation_of_an_earlier_document_stays_effective(tmp_path, header_status):
    status = "status: заменён редакцией 2\n" if header_status else ""
    contents = {
        "a.txt": "doc_id: A\ndoc_code: ABC-100\nversion_date: 2025-01-01\n\n1.1 Требование действует.\n",
        "b.txt": "doc_id: B\ndoc_code: DEF-200\nrevision: 1\neffective_date: 2026-01-01\n"
                 + status + "\n3.2 Отменяет ABC-100.\n",
        "c.txt": "doc_id: C\ndoc_code: DEF-200\nrevision: 2\neffective_date: 2026-12-05\n"
                 "supersedes: B\n\n1.1 Новая редакция.\n",
    }
    paths = []
    for name, text in contents.items():
        path = tmp_path / name
        path.write_text(text, "utf-8")
        paths.append(path)
    after = run_pipeline(paths, backend="rules", analysis_date="2026-12-06", log=lambda *_: None)
    states = {d["doc_id"]: (d["in_force"], d["force_note"]) for d in after["documents"]}
    print(header_status, states)
    assert not states["A"][0], "Замена издавшего отмену документа неожиданно восстановила уже отменённый документ"
    assert "3.2" in states["A"][1]


def test_applied_copy_in_journal_matches_selected_revision_of_edit(api):
    client, _ = api
    analyze(client, upload(client, demo()), REFERENCE)
    finding = next(c for c in client.get("/api/conflicts").json()
                   if c["rule_applied"] == "operator_reference" and c.get("target_claim"))
    decision = "conflicts/" + finding["conflict_id"] + "/decision"
    post(client, decision, json={"action": "accept"})
    first = post(client, "apply", json={})["results"][0]["files"]["txt"]
    before = client.get("/api/output/" + first).text
    post(client, decision, json={"action": "edit", "claim_id": finding["target_claim"], "value": "15 месяцев"})
    second = post(client, "apply", json={})["results"][0]["files"]["txt"]
    journal = client.get("/api/journal").json()["edits"]
    after = client.get("/api/output/" + journal[0]["files"]["txt"]).text
    assert len(journal) == 2 and "12 месяцев" in before and "15 месяцев" in after
    print(first, second, journal[0]["files"]["txt"] == journal[1]["files"]["txt"])
    assert after == before, "Первая запись журнала теперь скачивает вторую версию копии"
