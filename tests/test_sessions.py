from hashlib import sha256

from fastapi.testclient import TestClient

from app import main, llm
from app.pipeline import ROOT, list_corpus
from app.store import Store


def test_archived_session_keeps_review_copies_and_recheck_after_later_analysis(tmp_path, monkeypatch):
    store = Store(tmp_path / "audit.sqlite")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "UPLOADS", tmp_path / "uploads")
    monkeypatch.setattr(main, "OUTPUT", tmp_path / "output")
    paths = list_corpus(ROOT / "fixtures/demo")
    files = [("files", (path.name, path.read_bytes(), "text/plain")) for path in paths]
    with TestClient(main.app) as client:
        upload = client.post("/api/upload", files=files).json()
        spec = {"corpus": upload["corpus"], "backend": "rules", "analysis_date": "2026-12-05",
                "reference": {"filename": "01-reference.txt", "clause": "3.2", "confirmed": True}}
        first = client.post("/api/analyze", json=spec).json()["run"]["session_id"]
        assert client.post("/api/accept-all", json={}).status_code == 200
        assert client.post("/api/apply", json={}).status_code == 200
        assert client.post("/api/recheck", json={}).status_code == 200
        second = client.post("/api/analyze", json={"corpus": "synthetic", "backend": "rules"}).json()["run"]["session_id"]
        assert client.post("/api/journal/reset", json={}).status_code == 200
        ids = [row["session_id"] for row in client.get("/api/sessions").json()]
        assert ids == [second, first]
        old = client.get(f"/api/sessions/{first}").json()
        assert len(old["documents"]) == 5 and len(old["decisions"]) == 2 and len(old["edits"]) == 2
        assert old["run"]["input_files"][0]["file_sha256"] == sha256(paths[0].read_bytes()).hexdigest()
        assert old["run"]["code_version"]
        assert old["dashboard"]["verification"]["remaining"] == 1
        report = client.get(f"/api/sessions/{first}/html")
        assert "Повторная сверка" in report.text and "Сохранённые копии" in report.text
        assert client.get("/api/output/" + old["edits"][0]["files"]["txt"]).status_code == 200
        latest = client.get(f"/api/sessions/{second}").json()
        assert latest["dashboard"]["verification"] is None
    store.conn.close()


def test_damaged_file_keeps_readable_results_without_outbound_calls(tmp_path, monkeypatch):
    store = Store(tmp_path / "audit.sqlite")
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "UPLOADS", tmp_path / "uploads")
    monkeypatch.setattr(main, "OUTPUT", tmp_path / "output")
    monkeypatch.setenv("LLM_BASE_URL", "https://provider.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "test-model")

    def unexpected_request(*args, **kwargs):
        raise AssertionError("Broken input must block every outbound request")

    monkeypatch.setattr(llm.urllib.request, "urlopen", unexpected_request)
    with TestClient(main.app) as client:
        files = [("files", ("broken.docx", b"invalid", "application/octet-stream")),
                 ("files", ("good.txt", "1.1 Масса изделия X: 12 кг.".encode(), "text/plain"))]
        upload = client.post("/api/upload", files=files).json()
        response = client.post("/api/analyze", json={"corpus": upload["corpus"], "backend": "openai_compat"})
        assert response.status_code == 200, response.text
        run = response.json()["run"]
        assert run["requested_backend"] == "openai_compat" and run["backend"] == "rules"
        assert run["n_claims"] and not run["workflow"]["complete"]
        result = client.post("/api/recheck", json={}).json()["verification"]
        assert not result["all_resolved"] and not result["complete"]
        assert any(row["filename"] == "broken.docx" and row["unreadable"]
                   for row in result["workflow"]["manual_review"])
    store.conn.close()
