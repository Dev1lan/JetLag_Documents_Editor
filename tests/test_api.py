import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


def test_api_flow(tmp_path, monkeypatch):
    monkeypatch.delenv("LLM_BACKEND", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "unused-test-placeholder")
    monkeypatch.setenv("SBORSHCHIK_WORKSPACE", str(tmp_path))
    import importlib

    import app.main as main
    importlib.reload(main)
    monkeypatch.setattr(main.llm, "complete", lambda *args: pytest.fail("Default mode called an LLM"))
    c = TestClient(main.app)
    assert c.get("/api/status").json()["default_backend"] == "rules"
    r = c.post("/api/analyze", json={"corpus": "synthetic", "analysis_date": "2026-12-04"})
    assert r.status_code == 200
    assert r.json()["run"]["backend"] == "rules"
    confs = c.get("/api/conflicts").json()
    unit = next(x for x in confs if x["type"] == "unit" and x["doc_a"] == "DOC-002")
    r = c.post(f"/api/conflicts/{unit['conflict_id']}/decision", json={"action": "accept"})
    assert r.status_code == 200 and r.json()["conflict"]["status"] == "accepted"
    assert r.json()["siblings"]  # вторая коллизия с тем же фрагментом закрыта той же правкой
    r = c.post("/api/apply", json={"doc_id": "DOC-008"})
    assert r.status_code == 200
    files = r.json()["results"][0]["files"]
    out = Path(tmp_path) / "output" / files["txt"]
    assert "6,0 МПа" in out.read_text("utf-8")
    src = Path(main.ROOT) / "data" / "synthetic" / "DOC-008_ito3.txt"
    assert "6,0 кгс/см²" in src.read_text("utf-8")  # оригинал не изменён
    assert (Path(tmp_path) / "output" / files["docx"]).exists()
    d = c.get("/api/dashboard").json()
    assert d["fixed"] >= 2 and not d["all_resolved"]
    for ep in ("/api/export/json", "/api/export/html", "/api/export/docx", "/api/export/journal.csv", "/api/metrics"):
        assert c.get(ep).status_code == 200


def test_accept_all_then_resolve_experts(tmp_path):
    """Шаг 3 сценария: принять по умолчанию все предложения, эксперт закрывает остальное → «все коллизии устранены»."""
    os.environ["SBORSHCHIK_WORKSPACE"] = str(tmp_path)
    import importlib

    import app.main as main
    importlib.reload(main)
    c = TestClient(main.app)
    assert c.post("/api/analyze", json={"corpus": "synthetic", "backend": "rules", "analysis_date": "2026-12-04"}).status_code == 200
    r = c.post("/api/accept-all", json={}).json()
    assert r["accepted"]
    left = [x for x in c.get("/api/conflicts").json() if x["status"] == "open" and not x.get("is_info")]
    assert {x["conflict_id"] for x in left} == set(r["skipped_expert"])
    for x in left:   # эксперт выбирает одно из утверждений (то, чью пару можно править)
        ok = any(c.post(f"/api/conflicts/{x['conflict_id']}/decision", json={"action": "choose", "claim_id": k}).status_code == 200
                 for k in (x["claim_b"], x["claim_a"]) if k)
        assert ok
    assert c.get("/api/dashboard").json()["review_complete"]
    assert not c.get("/api/dashboard").json()["all_resolved"]
    assert c.post("/api/apply", json={}).status_code == 200
