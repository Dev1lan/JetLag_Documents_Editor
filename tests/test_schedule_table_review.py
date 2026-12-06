from app import main, pipeline
from app.table_review import overlaps_table, schedule_tables
from test_defense_workflow import analyze, client, post  # noqa: F401


def rrj_documents():
    folder = pipeline.ROOT / "data" / "open"
    return [(path.name, path.read_bytes()) for path in sorted(folder.glob("OPEN-*_rrj95_*.txt"))]


def test_rrj_schedule_does_not_compare_threshold_with_interval(client):
    run = analyze(client, docs=rrj_documents(), reference=False)
    tasks = [item for item in run["workflow"]["manual_review"] if item.get("scope") == "table"]
    assert {item["location"] for item in tasks if item["doc_id"] == "OPEN-002"} == {
        "стр. 18", "стр. 19", "стр. 20", "стр. 21",
    }
    assert not run["workflow"]["complete"]
    for doc in main.store.all("documents"):
        tables = schedule_tables(doc["text"])
        assert not any(claim["kind"] == "numeric" and claim["doc_id"] == doc["doc_id"]
                       and overlaps_table(tables, claim["value_start"], claim["value_end"])
                       for claim in main.store.all("claims"))
    findings = client.get("/api/conflicts").json()
    assert not any(card["type"] == "internal" and card["doc_a"] == "OPEN-002" for card in findings)
    assert any(card["doc_a"] == "OPEN-004" and card["rule_applied"] == "valid_revision" for card in findings)


def test_legacy_table_decision_cannot_write_or_validate_a_copy(client, monkeypatch):
    with monkeypatch.context() as legacy:
        legacy.setattr(pipeline, "schedule_tables", lambda text: ())
        analyze(client, docs=rrj_documents(), reference=False)

    card = next(card for card in client.get("/api/conflicts").json() if card.get("edit_block_reason"))
    url = f"/api/conflicts/{card['conflict_id']}/decision"
    for payload in ({"action": "choose", "claim_id": card["claim_a"]},
                    {"action": "edit", "value": "6000 FC"}, {"action": "accept"}):
        assert client.post(url, json=payload).status_code == 409

    target = card["claim_b_obj"]
    span = {"doc_id": target["doc_id"], "claim_id": target["claim_id"], "location": target["location"],
            "start": target["value_start"], "end": target["value_end"], "new": "6000 FC"}
    main.store.add_decision(card, "choose", card["claim_a"], "", "test", target["doc_id"],
                            target["value_raw"], "6000 FC", span)
    assert client.post("/api/apply", json={}).status_code == 409
    assert client.post("/api/recheck", json={"backend": "rules"}).status_code == 409
    doc = main.store.get("documents", "doc_id", target["doc_id"])
    main.store.add_edit(doc["doc_id"], {"privacy_version": main.PUBLIC_COPY_VERSION, "applied": [span],
                                        "source_sha256": doc["sha256"], "files": {"txt": "unsafe.txt"}})
    assert not client.get("/api/journal").json()["edits"][-1]["downloadable"]
    assert client.get("/api/output/unsafe.txt").status_code == 409
    dashboard = client.get("/api/dashboard").json()
    assert dashboard["edits"] == 0
    assert not dashboard["analysis_complete"]
    assert "Запустите анализ исходных файлов заново" in dashboard["resolution_label"]


def test_dashboard_counts_only_current_documents_with_applied_edits(client):
    analyze(client)
    post(client, "accept-all", json={})
    post(client, "apply", json={})
    assert client.get("/api/dashboard").json()["edits"] == 2
    post(client, "apply", json={})
    assert client.get("/api/dashboard").json()["edits"] == 2
    verification = post(client, "recheck", json={"backend": "rules"})
    assert verification["dashboard"]["recheck_summary"] == {"fixed": 2, "remaining": 1, "new": 0, "unchecked": 0}
    analyze(client, docs=[("other.txt", "Давление насоса P-1 — 5 МПа.".encode())], reference=False)
    assert client.get("/api/dashboard").json()["edits"] == 0
