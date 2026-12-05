from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app import main
from app.store import Store


FILES = [("files", ("control.txt", "1.1 Длина штока Н-1 составляет 12 мм.".encode(), "text/plain"))]


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "store", Store(tmp_path / "sessions.db"))
    monkeypatch.setattr(main, "UPLOADS", tmp_path / "uploads")
    monkeypatch.setattr(main, "OUTPUT", tmp_path / "output")
    with TestClient(main.app) as test:
        yield test
    main.store.conn.close()


def upload(client, name=None):
    data = {"name": name} if name is not None else {}
    response = client.post("/api/upload", data=data, files=FILES)
    assert response.status_code == 200, response.text
    return response.json()


def analyze(client, corpus):
    response = client.post("/api/analyze", json={"corpus": corpus, "backend": "rules"})
    assert response.status_code == 200, response.text
    return response.json()["run"]


def test_same_files_under_two_names_survive_reload_and_have_separate_sessions(client, monkeypatch):
    first = upload(client, " RRJ‑95 · исходный ")
    second = upload(client, "RRJ‑95 · исправленный")
    assert first["files"] == second["files"]
    assert first["corpus"] != second["corpus"]
    assert first["corpus_name"] == "RRJ‑95 · исходный"
    original_run = analyze(client, first["corpus"])
    corrected_run = analyze(client, second["corpus"])
    assert original_run["input_files"] == corrected_run["input_files"]
    assert original_run["session_id"] != corrected_run["session_id"]

    path = main.store.path
    main.store.conn.close()
    monkeypatch.setattr(main, "store", Store(path))
    state = client.get("/api/status").json()
    assert state["last_run"]["corpus_name"] == second["corpus_name"]
    for uploaded in (first, second):
        assert state["corpora"][uploaded["corpus"]]["name"] == uploaded["corpus_name"]
        assert state["corpora"][uploaded["corpus"]]["files"] == ["control.txt"]
    sessions = client.get("/api/sessions").json()
    assert [(s["corpus"], s["corpus_name"]) for s in sessions] == [
        (second["corpus"], second["corpus_name"]), (first["corpus"], first["corpus_name"])
    ]
    assert client.get(f"/api/sessions/{original_run['session_id']}").json()["run"]["corpus_name"] == first["corpus_name"]


def test_blank_names_get_a_saved_default_and_can_be_identical(client, monkeypatch):
    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 5, 16, 30, tzinfo=tz)

    monkeypatch.setattr(main, "datetime", FixedClock)
    first, second = upload(client), upload(client, "  ")
    assert first["corpus"] != second["corpus"]
    assert first["corpus_name"] == second["corpus_name"] == "Загрузка от 05.12, 16:30"
    corpora = client.get("/api/status").json()["corpora"]
    assert corpora[first["corpus"]]["name"] == corpora[second["corpus"]]["name"] == first["corpus_name"]


def test_failed_upload_does_not_create_a_corpus_and_old_folders_still_work(client):
    too_long = client.post("/api/upload", data={"name": "а" * 121}, files=FILES)
    assert too_long.status_code == 400
    bad_files = client.post("/api/upload", data={"name": "Черновик"}, files={"files": ("bad.png", b"sample")})
    assert bad_files.status_code == 400
    assert list(main.UPLOADS.iterdir()) == []

    old = main.UPLOADS / "legacy"
    old.mkdir()
    (old / "control.txt").write_bytes(FILES[0][1][1])
    state = client.get("/api/status").json()
    assert state["corpora"]["uploads/legacy"]["name"].startswith("Загрузка от ")
    assert analyze(client, "uploads/legacy")["corpus_name"] == state["corpora"]["uploads/legacy"]["name"]


def test_upload_retries_a_transient_windows_rename_error(client, monkeypatch):
    rename = main.Path.rename
    attempts = []

    def temporarily_locked(path, destination):
        attempts.append(destination)
        if len(attempts) == 1:
            error = PermissionError("Temporary directory lock")
            error.winerror = 32
            raise error
        return rename(path, destination)

    monkeypatch.setattr(main.Path, "rename", temporarily_locked)
    saved = upload(client, "Комплект")
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert client.get("/api/status").json()["corpora"][saved["corpus"]]["name"] == "Комплект"


def test_continuation_keeps_corpus_name(client):
    files = [("files", (p.name, p.read_bytes(), "text/plain")) for p in sorted((main.ROOT / "fixtures/demo").glob("*.txt"))]
    saved = client.post("/api/upload", data={"name": "Комплект для повторной сверки"}, files=files).json()
    first = client.post("/api/analyze", json={"corpus": saved["corpus"], "backend": "rules",
        "reference": {"filename": "01-reference.txt", "clause": "3.2", "confirmed": True}}).json()["run"]
    assert client.post("/api/accept-all", json={}).status_code == 200
    assert client.post("/api/apply", json={}).status_code == 200
    checked = client.post("/api/recheck", json={"backend": "rules"}).json()["verification"]
    assert checked["remaining"] > 0
    next_pass = client.post("/api/continue", json={"session_id": first["session_id"],
        "signature": checked["signature"], "verification_id": checked["verification_id"]})
    assert next_pass.status_code == 200, next_pass.text
    run = next_pass.json()["run"]
    assert (run["corpus"], run["corpus_name"]) == (saved["corpus"], saved["corpus_name"])
    assert client.get("/api/sessions").json()[0]["corpus_name"] == saved["corpus_name"]
