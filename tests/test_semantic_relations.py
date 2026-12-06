"""Semantic inclusions, bounded classifications and their source provenance."""
from pathlib import Path

import pytest

from app.pipeline import list_corpus, run_pipeline
from app.export import export_json, export_html, export_docx

ROOT = Path(__file__).resolve().parents[1]


def run_pair(tmp_path, a, b, title="Инструкция по обслуживанию гидросистемы"):
    paths = []
    for name, text, kind, heading in [("N", a, "normative", "Нормы гидросистемы"),
                                      ("I", b, "instruction", title)]:
        p = tmp_path / (name + ".txt")
        p.write_text(f"doc_id: {name}\ndoc_type: {kind}\ntitle: {heading}\ncreated_for_testing: true\n---\n{text}\n", "utf-8")
        paths.append(p)
    return run_pipeline(paths, backend="rules", analysis_date="2026-12-05")


def semantic(result):
    return [c for c in result["conflicts"] if c.get("source") == "semantic-rule"]


def state(result):
    return {**result, "decisions": [], "edits": [], "metrics": None, "dashboard": {}}


@pytest.mark.parametrize("percent", [1, 5, 12])
def test_small_topup_is_still_mixing_and_not_auto_rewritten(tmp_path, percent):
    result = run_pair(tmp_path,
        "1.1 Запрещается смешивание гидравлических жидкостей разных марок, в том числе при доливке.",
        f"2.1 При отсутствии жидкости допускается доливка жидкостью другой марки в объёме не более {percent} % вместимости гидробака.")
    c, = semantic(result)
    assert c["semantic_rule_id"] == "different_brand_topup"
    assert c["rule_applied"] == "hierarchy" and c["needs_confirmation"] and c["expert_required"]
    assert c["proposed_value"] is None and c["target_claim"] is None
    cm = {c["claim_id"]: c for c in result["claims"]}
    assert cm[c["winner_claim"]]["doc_id"] == "N"


@pytest.mark.parametrize("operation", [
    "доливка жидкостью той же марки",
    "доливка жидкостью другой марки после полного слива",
    "заправка новой жидкостью после полного слива",
])
def test_same_brand_and_full_replacement_are_not_inferred_mixing(tmp_path, operation):
    result = run_pair(tmp_path, "1.1 Запрещается смешивание гидравлических жидкостей разных марок.",
        f"2.1 Допускается {operation} в объёме не более 5 % вместимости гидробака.")
    assert not semantic(result)


def test_numeric_bound_does_not_become_a_permission_to_act(tmp_path):
    result = run_pair(tmp_path, "1.1 Масса жидкости — 10 кг.", "2.1 Допускается до 5 кг жидкости.")
    assert not any(c["kind"] == "modality" for c in result["claims"])


LEAK = "2.3 После замены любого агрегата или трубопровода гидросистемы проверка герметичности под рабочим давлением обязательна."


def test_table_header_is_a_literal_third_source(tmp_path):
    result = run_pair(tmp_path, LEAK,
        "5 Контроль после работ\nВид работ | Проверка герметичности\n"
        "Замена гидроаккумулятора | выполняется\nЗамена гибкого шланга | не выполняется\nДозаправка без разборки | не выполняется")
    c, = semantic(result)
    assert c["semantic_rule_id"] == "hose_replacement_leak_test"
    claims = {c["claim_id"]: c for c in result["claims"]}
    docs = {d["doc_id"]: d for d in result["documents"]}
    header, = [claims[x] for x in c["supporting_claims"]]
    assert header["quote"] == "Вид работ | Проверка герметичности"
    assert docs[header["doc_id"]]["text"][header["quote_start"]:header["quote_end"]] == header["quote"]
    assert claims[c["claim_b"]]["quote"] == "Замена гибкого шланга | не выполняется"
    finding, = [x for x in export_json(state(result))["findings"] if x.get("semantic_rule_id")]
    assert any(x["quote"] == header["quote"] for x in finding["supporting_sources"])


@pytest.mark.parametrize("header,row,title", [
    ("Вид работ | Промывка", "Замена гибкого шланга | не выполняется", "Инструкция гидросистемы"),
    ("Вид работ | Проверка герметичности", "Дозаправка без разборки | не выполняется", "Инструкция гидросистемы"),
    ("Вид работ | Проверка герметичности", "Замена гибкого шланга | выполняется", "Инструкция гидросистемы"),
    ("Вид работ | Проверка герметичности", "Замена гибкого шланга | не выполняется", "Инструкция топливной системы"),
])
def test_table_operation_action_and_system_must_agree(tmp_path, header, row, title):
    result = run_pair(tmp_path, LEAK, f"5 Контроль\n{header}\n{row}", title=title)
    assert not semantic(result)


OXYGEN = "3.4 Запрещается применение масел и смазок на нефтяной основе при монтаже и обслуживании кислородной арматуры."


def test_petrolatum_has_external_evidence_and_requires_product_verification(tmp_path):
    result = run_pair(tmp_path, OXYGEN,
        "2.1 При заедании резьбовых соединений кислородной арматуры допускается смазка резьбы техническим вазелином.")
    c, = semantic(result)
    assert c["semantic_rule_id"] == "petrolatum_oxygen_fitting"
    assert c["needs_confirmation"] and c["proposed_value"] is None
    source, = c["knowledge_sources"]
    assert source["retrieved"] == "2026-12-06" and source["source_url"].startswith("https://viland.by/")
    assert "любой марки" in source["limitation"]
    report = export_json(state(result))
    assert any(s["source_url"] == source["source_url"] for s in report["findings"][0]["supporting_sources"])
    html = export_html(state(result))
    assert source["source_url"] in html and "Смысловое сопоставление по правилам" in html
    assert "LLM-пара: подтвердить экспертом" not in html
    path = tmp_path / "report.docx"
    export_docx(state(result), path)
    import docx
    text = "\n".join(p.text for p in docx.Document(path).paragraphs)
    assert source["source_url"] in text and "Смысловое сопоставление" in text
    assert "проверка пары LLM" not in text


@pytest.mark.parametrize("material,object_name", [
    ("силиконовой смазкой", "кислородной арматуры"),
    ("смазкой неизвестного состава", "кислородной арматуры"),
    ("техническим вазелином без нефтяных компонентов", "кислородной арматуры"),
    ("синтетическим техническим вазелином", "кислородной арматуры"),
    ("не техническим вазелином, а графитовой смазкой", "кислородной арматуры"),
    ("техническим вазелином", "топливной арматуры"),
])
def test_unknown_oil_free_or_different_object_has_no_petrolatum_inference(tmp_path, material, object_name):
    result = run_pair(tmp_path, OXYGEN,
        f"2.1 При заедании резьбовых соединений {object_name} допускается смазка резьбы {material}.")
    assert not semantic(result)


@pytest.mark.parametrize("set_name,rule", [
    ("set6", "different_brand_topup"), ("set6", "hose_replacement_leak_test"),
    ("set7", "petrolatum_oxygen_fitting"),
])
def test_original_misses_are_visible_with_real_source_positions(set_name, rule):
    result = run_pipeline(list_corpus(ROOT / "data/blind" / set_name), backend="rules", analysis_date="2026-12-01")
    selected = [c for c in semantic(result) if c["semantic_rule_id"] == rule]
    assert len(selected) == 1
    docs = {d["doc_id"]: d["text"] for d in result["documents"]}
    for c in result["claims"]:
        assert docs[c["doc_id"]][c["quote_start"]:c["quote_end"]] == c["quote"]


def test_api_keeps_semantic_cards_out_of_bulk_accept(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from app.store import Store
    result = run_pipeline(list_corpus(ROOT / "data/blind/set6"), backend="rules", analysis_date="2026-12-01")
    database = Store(tmp_path / "review.db")
    try:
        monkeypatch.setattr(main, "store", database)
        database.replace_analysis(result["documents"], result["claims"], result["indicators"],
                                  result["conflicts"], result["notes"], result["run"])
        ids = {c["conflict_id"] for c in semantic(result)}
        assert len(ids) == 2
        with TestClient(main.app) as client:
            response = client.post("/api/accept-all", json={"conflict_ids": sorted(ids)})
            assert response.status_code == 200
            assert response.json()["accepted"] == []
            assert set(response.json()["skipped_expert"]) == ids
            for ident in ids:
                assert client.post(f"/api/conflicts/{ident}/decision", json={"action": "accept"}).status_code == 400
            cards = [c for c in client.get("/api/conflicts").json() if c["conflict_id"] in ids]
            assert all(c["source"] == "semantic-rule" and c["status"] == "open" for c in cards)
            leak = next(c for c in cards if c["semantic_rule_id"] == "hose_replacement_leak_test")
            assert leak["supporting_sources"][0]["quote"] == "Вид работ | Проверка герметичности"
    finally:
        database.conn.close()
