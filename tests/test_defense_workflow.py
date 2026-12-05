import io
import json
from urllib.error import HTTPError

import docx
import pytest
from fastapi.testclient import TestClient
from pypdf import PdfReader

from app import llm, main
from app.pipeline import ROOT, list_corpus
from app.store import Store


@pytest.fixture
def client(tmp_path, monkeypatch):
    store = Store(tmp_path / "workflow.db")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "UPLOADS", tmp_path / "uploads")
    monkeypatch.setattr(main, "OUTPUT", tmp_path / "output")
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path / "cache")
    with TestClient(main.app) as test:
        yield test
    main.store.conn.close()


def post(client, route, **kwargs):
    response = client.post(f"/api/{route}", **kwargs)
    assert response.status_code == 200, response.text
    return response.json()


def analyze(client, docs=None, backend="rules", reference=True):
    files = docs if docs is not None else [(p.name, p.read_bytes()) for p in list_corpus(ROOT / "fixtures/demo")]
    upload = post(client, "upload", files=[("files", (name, data, "text/plain")) for name, data in files])
    spec = {"corpus": upload["corpus"], "backend": backend, "analysis_date": "2026-12-05"}
    if reference:
        spec["reference"] = {"filename": "01-reference.txt", "clause": "3.2", "confirmed": True}
    return post(client, "analyze", json=spec)["run"]


def configure_qwen(monkeypatch, fail=False):
    monkeypatch.setenv("LLM_ANALYSIS_STRATEGY", "full")
    calls = []

    class Response(io.BytesIO):
        status = 200
        headers = {}

    def request(req, timeout):
        body = json.loads(req.data)
        assert body["model"] == "qwen3.8-27b"
        calls.append(body)
        if fail:
            raise HTTPError(req.full_url, 504, "Timeout", {}, None)
        raw = {"indicators": [], "conflict": False, "reason": "Нет дополнительных находок"}
        return Response(json.dumps({"choices": [{"message": {"content": json.dumps(raw)}}]}).encode())

    monkeypatch.setenv("LLM_BASE_URL", "https://provider.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "qwen3.8-27b")
    monkeypatch.setattr(llm.urllib.request, "urlopen", request)
    return calls


def test_qwen_to_rules_recheck_and_second_edit_keeps_first_session(client, monkeypatch):
    calls = configure_qwen(monkeypatch)
    first = analyze(client, backend="openai_compat")
    assert first["backend"] == "openai_compat" and first["workflow"]["complete"] and calls
    assert len(post(client, "accept-all", json={})["accepted"]) == 2
    assert len(post(client, "apply", json={})["results"]) == 2
    n_calls = len(calls)
    verification = post(client, "recheck", json={"backend": "rules"})["verification"]
    assert len(calls) == n_calls
    assert verification["backend"] == "rules" and verification["complete"] and verification["remaining"] == 1
    # The next pass is created from the persisted checked result, even after reopening SQLite.
    path = main.store.path
    main.store.conn.close()
    monkeypatch.setattr(main, "store", Store(path))
    payload = {"session_id": first["session_id"], "signature": verification["signature"],
               "verification_id": verification["verification_id"]}
    second = post(client, "continue", json=payload)["run"]
    assert second["parent_session_id"] == first["session_id"]
    assert second["backend"] == "rules"
    assert second["analysis_date"] == first["analysis_date"] and second["reference"] == first["reference"]
    assert client.post("/api/continue", json=payload).status_code == 409
    card, = [c for c in client.get("/api/conflicts").json() if not c["is_info"]]
    assert card["status"] == "open"
    target = next(x for x in (card["claim_a_obj"], card["claim_b_obj"]) if "05-unspecified" in x["filename"])
    post(client, f"conflicts/{card['conflict_id']}/decision", json={
        "action": "edit", "claim_id": target["claim_id"], "whole_quote": True,
        "value": target["quote"].replace("Н-1 в", "Н-1 модификации А в").replace("24 месяца", "12 месяцев")})
    assert "12 месяцев".encode() in client.get("/api/output/" + post(client, "apply", json={})["results"][0]["files"]["txt"]).content
    final = post(client, "recheck", json={"backend": "rules"})["verification"]
    assert final["complete"] and final["all_resolved"] and final["remaining"] == 0
    sessions = client.get("/api/sessions").json()
    assert sessions[1]["backend"] == "openai_compat" and sessions[1]["recheck"]["backend"] == "rules"
    archived = client.get(f"/api/sessions/{first['session_id']}").json()
    assert len(archived["decisions"]) == 2 and len(archived["edits"]) == 2
    assert len(calls) == n_calls


def test_qwen_timeout_is_recorded_as_incomplete(client, monkeypatch):
    first = analyze(client)
    calls = configure_qwen(monkeypatch, fail=True)
    reply = post(client, "recheck", json={"backend": "openai_compat"})
    v = reply["verification"]
    assert len(calls) == 1 and v["backend"] == "openai_compat" and not v["complete"]
    assert not v["all_resolved"] and "Сверка неполная" in reply["dashboard"]["resolution_label"]
    assert client.get("/api/sessions").json()[0]["recheck"]["complete"] is False
    assert client.get(f"/api/sessions/{first['session_id']}").json()["dashboard"]["verification"]["backend"] == "openai_compat"
    post(client, "recheck", json={"backend": "rules"})
    assert [r["backend"] for r in client.get("/api/sessions").json()[0]["rechecks"]] == ["openai_compat", "rules"]


def test_download_survives_reload_and_keeps_each_version(client):
    run = analyze(client)
    post(client, "accept-all", json={})
    saved = post(client, "apply", json={})["results"]
    edited = next(d for d in client.get("/api/documents").json() if d["doc_id"] == saved[0]["doc_id"])
    previous_url = "/api/output/" + edited["copy"]["files"]["txt"]
    old_bytes = client.get(previous_url).content
    card = next(c for c in client.get("/api/conflicts").json() if c.get("decision", {}).get("target_doc") == edited["doc_id"])
    post(client, f"conflicts/{card['conflict_id']}/decision", json={"action": "edit", "value": "16 месяцев"})
    assert next(d for d in client.get("/api/documents").json() if d["doc_id"] == edited["doc_id"])["can_apply"]
    post(client, "apply", json={"doc_id": edited["doc_id"]})
    assert client.get("/").status_code == 200
    updated = next(d for d in client.get("/api/documents").json() if d["doc_id"] == edited["doc_id"])
    assert updated["copy"]["files"]["txt"] != edited["copy"]["files"]["txt"]
    assert "local_txt" not in updated["copy"]
    assert client.get(previous_url).content == old_bytes
    versions = [x for x in client.get("/api/journal").json()["edits"] if x["doc_id"] == edited["doc_id"]]
    assert len(versions) == 2 and all(x["filename"] and x["session_id"] == run["session_id"] for x in versions)


def test_compatible_pairs_and_passports_in_json_html_and_docx(client):
    analyze(client)
    report = client.get("/api/export/json").json()
    different = next(n for n in report["compatible"] if n["rule_applied"] == "specific_scope")
    assert {s["modification"] for s in different["passport"]["sources"]} == {"А", "Б"}
    assert all(s["quote_check"] == "verified" and s["quote"] and s["location"] for s in different["passport"]["sources"])
    unknown = next(c for c in report["conflicts"] if c["expert_required"])
    assert unknown["passport"]["question"] and unknown["passport"]["applicability"] == "needs_expert"
    assert "значения не совпадают" not in unknown["passport"]["basis"]
    evidence = client.get("/api/indicators/" + different["indicator_id"]).json()
    assert evidence["compatible"] and evidence["conflicts"][0]["passport"]["rule"]
    assert "Почему это не конфликт" in client.get("/api/export/html").text
    word = docx.Document(io.BytesIO(client.get("/api/export/docx").content))
    assert "Паспорт проверки" in [p.text for p in word.paragraphs]


def test_passport_shows_normalized_equality_and_limit(client):
    docs = [("a.txt", "1.1 Длина штока Н-1 составляет 10 мм.".encode()),
            ("b.txt", "1.2 Длина штока Н-1 составляет 1 см.".encode()),
            ("c.txt", "1.3 Длина штока Н-1 — не более 12 мм.".encode())]
    analyze(client, docs, reference=False)
    notes = client.get("/api/export/json").json()["compatible"]
    equal, = [n for n in notes if n["rule_applied"] == "equal_values"]
    assert [q["normalized"] for q in equal["passport"]["quantities"]] == ["10 мм", "10 мм"]
    limits = [n for n in notes if n["rule_applied"] == "compatible_limits"]
    assert limits and any(q["normalized"] == "≤ 12 мм" for n in limits for q in n["passport"]["quantities"])


def test_pdf_round_trip_through_approval_download_and_recheck(client):
    pdf = ROOT / "tests/fixtures/defense-text-layer.pdf"
    analyze(client, [(pdf.name, pdf.read_bytes()),
        ("rule.txt", "ГОСТ Учебный стандарт\n4.1 Длина штока Н-1 составляет 12 мм.".encode())], reference=False)
    cards = client.get("/api/conflicts").json()
    card = next(c for c in cards if any(x and x["filename"] == pdf.name and "Длина штока" in x["quote"]
                for x in (c["claim_a_obj"], c["claim_b_obj"])))
    target = next(x for x in (card["claim_a_obj"], card["claim_b_obj"]) if x["filename"] == pdf.name)
    post(client, f"conflicts/{card['conflict_id']}/decision", json={
        "action": "edit", "claim_id": target["claim_id"], "value": "12 мм"})
    stored = post(client, "apply", json={})["results"][0]
    assert not stored["manual_review"] and "pdf" in stored["files"]
    response = client.get("/api/output/" + stored["files"]["pdf"])
    text = PdfReader(io.BytesIO(response.content)).pages[0].extract_text()
    assert response.status_code == 200 and "Длина штока Н-1 составляет 12 мм." in text
    assert "Соседний текст и значение 24 мм сохранены." in text
    verification = post(client, "recheck", json={"backend": "rules"})["verification"]
    matching = [c for c in verification["claims"] if c["doc_id"] == target["doc_id"] and "Длина штока" in c["quote"]]
    assert matching and all("стр. 1" in c["location"] and "12 мм" in c["quote"] for c in matching)


def test_reference_saved_separately_and_compares_next_upload(client):
    run = analyze(client, reference=True)
    queue = client.get("/api/file-review").json()["documents"]
    source = next(d for d in queue if d["filename"] == "01-reference.txt")
    target = next(d for d in queue if d["filename"] == "02-regulation.txt")
    review = {"session_id": run["session_id"], "status": "reviewed"}
    assert client.post("/api/file-review/" + target["doc_id"], json=review).status_code == 409
    post(client, "file-review/" + target["doc_id"], json=review | {"status": "deferred"})
    after = client.get("/api/file-review").json()["documents"]
    assert next(d for d in after if d["doc_id"] == target["doc_id"])["status"] == "deferred"
    selected = post(client, "accept-all", json={"doc_id": target["doc_id"]})
    assert len(selected["accepted"]) == 1 and selected["dashboard"]["approved"] == 1
    post(client, "accept-all", json={})
    question = next(c for c in client.get("/api/conflicts").json() if c["expert_required"])
    post(client, f"conflicts/{question['conflict_id']}/decision", json={"action": "reject"})
    post(client, "file-review/" + source["doc_id"], json=review)
    source_doc = client.get("/api/documents/" + source["doc_id"]).json()
    claim, = source_doc["reference_candidates"]
    assert client.get("/api/reference-bank").json() == []
    spec = {"session_id": run["session_id"], "claim_id": claim["claim_id"]}
    assert client.post("/api/reference-bank", json=spec).status_code == 400
    saved = post(client, "reference-bank", json=spec | {"confirmed": True})
    assert post(client, "reference-bank", json=spec | {"confirmed": True}) == saved
    assert len(client.get("/api/reference-bank").json()) == 1
    fixture = ROOT / "fixtures/demo/02-regulation.txt"
    later = analyze(client, [(fixture.name, fixture.read_bytes())], reference=False)
    findings = client.get("/api/conflicts").json()
    assert later["bank_reference_ids"] == [saved["id"]]
    assert any(c["rule_applied"] == "operator_reference" and "12" in c["proposed_value"] for c in findings)
    assert len(client.get("/api/file-review").json()["documents"]) == 1
    unrelated = ROOT / "fixtures/demo/04-other-modification.txt"
    analyze(client, [(unrelated.name, unrelated.read_bytes())], reference=False)
    assert not client.get("/api/conflicts").json()
