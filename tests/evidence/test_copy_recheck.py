"""Проверки новой кнопки повторной сверки через публичный API приложения."""
import pytest
from fastapi.testclient import TestClient

from app import main
from app.pipeline import ROOT
from app.store import Store


@pytest.fixture
def client(tmp_path, monkeypatch):
    database = Store(tmp_path / "audit.sqlite")
    monkeypatch.setattr(main, "store", database)
    monkeypatch.setattr(main, "UPLOADS", tmp_path / "uploads")
    monkeypatch.setattr(main, "OUTPUT", tmp_path / "output")
    try:
        with TestClient(main.app) as api:
            yield api
    finally:
        database.conn.close()


def post(client, path, **kwargs):
    response = client.post("/api/" + path, **kwargs)
    response.raise_for_status()
    return response.json()


def run_case(client, scenario):
    demo = ROOT / "fixtures" / "demo"
    names = ["01-reference.txt", "02-regulation.txt", "03-instruction.txt"]
    if scenario == "unknown":
        names.extend(["04-other-modification.txt", "05-unspecified-modification.txt"])
    if scenario == "independent_b":
        names.append("04-other-modification.txt")
    inputs = {name: (demo / name).read_text("utf-8") for name in names}
    b_pair = {"04-other-modification.txt", "06-second-b.txt"}
    if scenario == "independent_b":
        inputs["06-second-b.txt"] = inputs["04-other-modification.txt"].replace("24 месяца", "36 месяцев")
    files = [("files", (name, content.encode("utf-8"), "text/plain")) for name, content in inputs.items()]
    key = post(client, "upload", files=files)["corpus"]
    spec = {"corpus": key, "analysis_date": "2026-12-05", "backend": "rules"}
    post(client, "analyze", json=spec)
    if scenario == "independent_b":
        filenames = {row["doc_id"]: row["filename"] for row in client.get("/api/documents").json()}
        real = [c for c in client.get("/api/conflicts").json() if not c["is_info"]]
        assert any({filenames[c["doc_a"]], filenames[c["doc_b"]]} == b_pair
                   for c in real), "Обычная сверка должна видеть конфликт Б между 24 и 36 месяцами"
    spec["reference"] = {"filename": "01-reference.txt", "clause": "3.2", "confirmed": True}
    post(client, "analyze", json=spec)
    proposals_a = [c for c in client.get("/api/conflicts").json() if c["rule_applied"] == "operator_reference"]
    assert len(proposals_a) == 2
    for proposal in proposals_a:
        post(client, "conflicts/" + proposal["conflict_id"] + "/decision", json={"action": "accept"})
    assert client.post("/api/recheck", json={}).status_code == 409
    saved = post(client, "apply", json={})["results"]
    assert len(saved) == 2
    expected = {"02-regulation.txt": ("24 месяца", "12 месяцев"), "03-instruction.txt": ("18 месяцев", "12 месяцев")}
    filenames = {row["doc_id"]: row["filename"] for row in client.get("/api/documents").json()}
    for row in saved:
        name = row["files"]["txt"]
        source = filenames[row["doc_id"]]
        old, new = expected[source]
        actual = client.get("/api/output/" + name).text.replace("\r\n", "\n")
        assert actual == inputs[source].replace(old, new)
    result = post(client, "recheck", json={})
    assert client.get("/api/dashboard").json()["all_resolved"] == result["verification"]["all_resolved"]
    return result


@pytest.mark.parametrize(("scenario", "remaining"), [("clean", 0), ("unknown", 1), ("independent_b", 1)])
def test_copy_recheck_reports_remaining_issues(client, scenario, remaining):
    result = run_case(client, scenario)
    verification = result["verification"]
    print(scenario, "remaining =", verification["remaining"], "all_resolved =", verification["all_resolved"])
    assert verification["complete"]
    if scenario == "independent_b":
        filenames = {row["doc_id"]: row["filename"] for row in client.get("/api/documents").json()}
        pairs = [{filenames[c["doc_a"]], filenames[c["doc_b"]]} for c in verification["conflicts"]]
        assert {"04-other-modification.txt", "06-second-b.txt"} in pairs, verification["remaining"]
    else:
        assert verification["remaining"] == remaining
    assert verification["all_resolved"] == (remaining == 0)


@pytest.mark.parametrize(("first", "second", "must_detect"), [
    ("Автоматический запуск насоса Н-1: да.", "Автоматический запуск насоса Н-1: нет.", True),
    ("Режим насоса X: автоматический.", "Режим насоса X: ручной.", False),
], ids=["yes-no-conflict", "uncovered-enum"])
def test_empty_catalog_cannot_confirm_resolution(client, first, second, must_detect):
    files = [("files", (f"{tag}.txt", f"doc_id: {tag}\n\n1.1 {sentence}\n".encode(), "text/plain"))
             for tag, sentence in [("ONE", first), ("TWO", second)]]
    key = post(client, "upload", files=files)["corpus"]
    run = post(client, "analyze", json={"corpus": key, "backend": "rules", "analysis_date": "2026-12-05"})["run"]
    result = post(client, "recheck", json={})
    verified = result["verification"]
    print(first, "claims =", run["n_claims"], "remaining =", verified["remaining"],
          "all_resolved =", verified["all_resolved"])
    if must_detect:
        assert verified["remaining"] == 1
    else:
        assert not run["workflow"]["complete"]
        assert not verified["complete"]
        assert {item["filename"] for item in verified["workflow"]["manual_review"]} == {"ONE.txt", "TWO.txt"}
        assert result["dashboard"]["verification_status"] == "incomplete"
        assert not result["dashboard"]["review_complete"]
    assert not verified["all_resolved"], "Два разных явных режима получили подтверждение устранения"
