"""Экран «Что изменилось после правок»: отчёт по одному проходу «до → после»."""
import pytest

from test_defense_workflow import analyze, client, configure_qwen, post  # noqa: F401
from app.recheck_report import build_report

ITEM_KEYS = {"id", "kind", "kind_label", "title", "reference", "before", "after", "question", "reason", "open_url"}


def test_distinct_indicators_in_the_same_sections_are_matched_separately():
    claims = [
        {"claim_id": cid, "doc_id": doc, "location": "п. 1.1", "attribute": attr, "value_raw": value}
        for cid, doc, attr, value in (
            ("a", "A", "масса", "12 кг"), ("b", "B", "масса", "24 кг"),
            ("c", "A", "длина", "12 мм"), ("d", "B", "длина", "24 мм"),
        )
    ]
    mass = {"conflict_id": "mass", "claim_a": "a", "claim_b": "b"}
    length = {"conflict_id": "length", "claim_a": "c", "claim_b": "d"}
    checked = {"complete": True, "claims": [*claims[:3], {**claims[3], "value_raw": "12 мм"}],
               "conflicts": [mass], "compared_pairs": [{"claim_a": "c", "claim_b": "d"}]}

    report = build_report([mass, length], claims, [], checked)

    assert [row["id"] for row in report["remaining"]] == ["mass"]
    assert [row["id"] for row in report["fixed"]] == ["length"]
    assert report["fixed"][0]["after"]["value"] == "12 мм"


@pytest.mark.parametrize("both_extracted", [False, True])
def test_missing_comparison_is_not_a_confirmed_fix(both_extracted):
    claims = [{"claim_id": cid, "doc_id": doc, "location": "п. 1.1", "attribute": "длина"}
              for cid, doc in (("a", "A"), ("b", "B"))]
    conflict = {"conflict_id": "original", "claim_a": "a", "claim_b": "b"}
    checked = {"complete": True, "claims": claims if both_extracted else claims[:1],
               "conflicts": [], "compared_pairs": []}

    report = build_report([conflict], claims, [], checked)

    assert report["summary"] == {"fixed": 0, "remaining": 0, "new": 0, "unchecked": 1}
    assert report["mode"] == "partial"
    assert "сравнить оба требования" in report["unchecked"][0]["reason"]


def test_provider_failure_with_manual_review_cannot_mark_other_pairs_fixed():
    conflicts = [
        {"conflict_id": "other", "doc_a": "A", "doc_b": "B"},
        {"conflict_id": "manual", "doc_a": "B", "doc_b": "C"},
    ]
    workflow = {"errors": [{"stage": "collection", "error": "HTTP 504"}],
                "manual_review": [{"doc_id": "C", "reason": "Нет текстового слоя"}]}

    report = build_report(conflicts, [], [], {"complete": False, "workflow": workflow})

    assert report["summary"] == {"fixed": 0, "remaining": 0, "new": 0, "unchecked": 2}
    assert "HTTP 504" in report["unchecked"][0]["reason"]


def _cards(client):
    return [c for c in client.get("/api/conflicts").json() if not c["is_info"]]


def _by_doc(cards, filename):
    return next(c for c in cards if any(x and x["filename"] == filename for x in (c["claim_a_obj"], c["claim_b_obj"]))
                and not c["expert_required"])


def _report(client):
    response = client.get("/api/recheck/report")
    assert response.status_code == 200, response.text
    return response.json()


def test_report_unavailable_before_recheck(client):
    analyze(client)
    report = _report(client)
    assert report["available"] is False and report["reason"]


def test_two_fixed_one_remaining(client):
    analyze(client)
    assert len(post(client, "accept-all", json={})["accepted"]) == 2
    post(client, "apply", json={})
    post(client, "recheck", json={"backend": "rules"})
    report = _report(client)
    assert report["available"] and report["mode"] == "full" and report["checked_at"]
    assert report["summary"] == {"fixed": 2, "remaining": 1, "new": 0, "unchecked": 0}
    for group in ("fixed", "remaining"):
        assert all(ITEM_KEYS <= set(item) for item in report[group])
    pairs = sorted((i["before"]["value"], i["after"]["value"]) for i in report["fixed"])
    assert pairs == [("24 месяца", "12 месяцев"), ("каждые 18 месяцев", "каждые 12 месяцев")]
    for item in report["fixed"]:
        assert "12 месяцев" in item["after"]["quote"] and "12 месяцев" not in item["before"]["quote"]
        assert item["before"]["doc"] in ("02-regulation.txt", "03-instruction.txt")
        assert item["after"]["doc"] == item["before"]["doc"] and item["before"]["clause"]
        assert item["reference"] == {"doc": "01-reference.txt", "clause": "п. 3.2",
                                     "quote": item["reference"]["quote"]}
        assert "12 месяцев" in item["reference"]["quote"]
        assert item["kind"] == "deadline" and item["question"] is None and item["reason"] is None
    remaining, = report["remaining"]
    assert remaining["reference"]["doc"] == "01-reference.txt" and remaining["after"]["value"] == "24 месяца"
    assert "05-unspecified-modification.txt" in remaining["question"] and "DOC-" not in remaining["question"]
    assert "модификации" in remaining["question"] and remaining["open_url"].startswith("#recheck-conflict/")


@pytest.mark.parametrize("target_group", ["remaining", "new"])
def test_fix_that_introduces_new_collision(client, target_group):
    """24 → 12 и 18 → 12 устранены, вопрос по модификации остался, правка добавила новую коллизию."""
    analyze(client)
    cards = _cards(client)
    regulation = _by_doc(cards, "02-regulation.txt")
    target = next(x for x in (regulation["claim_a_obj"], regulation["claim_b_obj"]) if x["filename"] == "02-regulation.txt")
    post(client, "accept-all", json={})
    post(client, f"conflicts/{regulation['conflict_id']}/decision", json={
        "action": "edit", "claim_id": target["claim_id"], "whole_quote": True,
        "value": target["quote"].replace("24 месяца.", "12 месяцев. Для насоса Н-1 модификации Б в штатном режиме "
                                                      "интервал периодического контроля составляет 36 месяцев.")})
    post(client, "apply", json={})
    verification = post(client, "recheck", json={"backend": "rules"})
    report = _report(client)
    assert report["summary"] == {"fixed": 2, "remaining": 1, "new": 1, "unchecked": 0}, report["summary"]
    new, = report["new"]
    assert new["before"] is None and "36 месяцев" in str(new["after"]) + str(report["new"])
    assert new["open_url"].startswith("#recheck-conflict/")
    target, = report[target_group]
    conflict_id = target["open_url"].split("/")[-1]
    parent = verification["dashboard"]["run"]["session_id"]
    payload = {"session_id": parent, "signature": verification["verification"]["signature"],
               "verification_id": verification["verification"]["verification_id"]}
    assert client.post("/api/continue", json={**payload, "conflict_id": "missing"}).status_code == 404
    next_pass = post(client, "continue", json={**payload, "conflict_id": conflict_id})
    assert next_pass["run"]["parent_session_id"] == parent
    assert next_pass["run"]["session_id"] != parent
    assert next_pass["conflict_id"] == conflict_id
    card = next(c for c in _cards(client) if c["conflict_id"] == conflict_id)
    assert card["indicator_id"] == next_pass["indicator_id"]
    assert card["status"] == "open"


def test_partial_recheck_keeps_cases_open(client, monkeypatch):
    analyze(client)
    post(client, "accept-all", json={})
    post(client, "apply", json={})
    configure_qwen(monkeypatch, fail=True)
    verification = post(client, "recheck", json={"backend": "openai_compat"})["verification"]
    assert not verification["complete"]
    report = _report(client)
    assert report["mode"] == "partial" and "частично" in report["mode_label"]
    assert report["summary"]["fixed"] == 0, "непроверенная правка не может считаться устранённой"
    assert report["summary"]["unchecked"] >= 2
    for item in report["unchecked"]:
        assert item["reason"].startswith("Копия не перепроверена") and item["after"] is None
        assert item["question"]


def test_report_goes_stale_after_new_decision(client):
    analyze(client)
    post(client, "accept-all", json={})
    post(client, "apply", json={})
    post(client, "recheck", json={"backend": "rules"})
    card = _by_doc(_cards(client), "02-regulation.txt")
    post(client, f"conflicts/{card['conflict_id']}/decision", json={"action": "edit", "value": "16 месяцев"})
    assert _report(client)["available"] is False


def test_report_in_json_html_and_docx(client):
    import io
    import docx
    analyze(client)
    post(client, "accept-all", json={})
    post(client, "apply", json={})
    post(client, "recheck", json={"backend": "rules"})
    data = client.get("/api/export/json").json()["recheck_report"]
    assert data["summary"] == {"fixed": 2, "remaining": 1, "new": 0, "unchecked": 0}
    html = client.get("/api/export/html").text
    assert "Что изменилось после правок" in html and "Устранено: 2" in html and "24 месяца → 12 месяцев" in html
    assert "Осталось: 1" in html and "Нужно решить" in html
    text = "\n".join(p.text for p in docx.Document(io.BytesIO(client.get("/api/export/docx").content)).paragraphs)
    assert "Что изменилось после правок" in text and "Устранено: 2" in text and "Эталон: 01-reference.txt" in text
