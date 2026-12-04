"""Вспомогательная проверка пар LLM (app/pairs.py): кандидаты, проверка цитат, правило, кэш. LLM подменена."""
from __future__ import annotations

from pathlib import Path

import pytest

from app import llm, pairs
from app.pipeline import run_pipeline

HDR = """created_for_testing: true
doc_id: {id}
title: {title}
doc_type: {type}
doc_code: {code}
revision: 1
version_date: {date}
priority_level: {lvl}
status: действует
source_url: синтетический документ для теста
---

"""

NORM = ("1. Общие положения\n"
        "1.1 Нормы обязательны для организаций по ТО.\n"
        "2. Топливная система\n"
        "2.1 Запрещается применение уплотнительных паст на силиконовой основе при монтаже топливных штуцеров.\n"
        "2.2 Давление подкачки топлива — не менее 0,2 МПа.\n")
INSTR = ("1. Монтаж\n"
         "1.1 При подтекании топливного штуцера допускается нанесение пасты-герметика ВГО-1 на резьбу штуцера.\n"
         "1.2 Давление подкачки топлива — не менее 0,2 МПа.\n"
         "1.3 Контровка штуцеров после монтажа обязательна.\n")


def _corpus(folder: Path) -> list[Path]:
    (folder / "a.txt").write_text(HDR.format(id="N-1", title="Нормы топливной системы", type="norm", code="НТС-1",
                                             date="2024-01-01", lvl=1) + NORM, "utf-8")
    (folder / "b.txt").write_text(HDR.format(id="I-1", title="Инструкция по монтажу штуцеров", type="instruction",
                                             code="ИМШ-1", date="2024-03-01", lvl=4) + INSTR, "utf-8")
    return sorted(folder.glob("*.txt"))


def _run(folder: Path, checker=None, backend="rules") -> dict:
    return run_pipeline(_corpus(folder), backend=backend, analysis_date="2026-12-01", log=lambda *_: None,
                        pair_checker=checker)


def _yes(p: dict) -> dict:
    return {"contradiction": "yes", "kind": "terminology",
            "reason": "паста ВГО-1 — паста на силиконовой основе", "quote_a": p["a"]["text"][:40],
            "quote_b": p["b"]["text"][:40]}


def _llm(res: dict) -> list[dict]:
    return [c for c in res["conflicts"] if c.get("source") == "llm-pair"]


def test_rules_backend_has_no_pair_stage(tmp_path):
    res = _run(tmp_path)
    assert res["run"]["llm_pairs"] == [] and not _llm(res)
    assert llm.make_pair_checker("rules") is None
    assert all(c["source"] == "rules" and c["needs_confirmation"] is False for c in res["conflicts"])


def test_confirmed_pair_becomes_capped_finding(tmp_path):
    seen = []

    def checker(p):
        seen.append(p)
        return _yes(p)
    res = _run(tmp_path, checker)
    assert seen, "запрет в нормах и разрешение в инструкции должны стать кандидатом"
    assert all({p["a"]["modality"], p["b"]["modality"]} != {"обязательно"} for p in seen)
    found = _llm(res)
    assert len(found) == 1
    f = found[0]
    cm = {c["claim_id"]: c for c in res["claims"]}
    docs = {d["doc_id"]: d for d in res["documents"]}
    assert f["type"] == "modality" and f["needs_confirmation"] and f["confidence"] <= pairs.PAIR_CONF_CAP
    assert f["severity"] != "critical"
    assert f["rule_applied"] == "hierarchy" and cm[f["winner_claim"]]["doc_id"] == "N-1"
    assert f["proposal"].startswith("Подтвердить экспертом")
    for cid in (f["claim_a"], f["claim_b"]):   # цитаты — буквальные подстроки текста документа
        c = cm[cid]
        assert docs[c["doc_id"]]["text"][c["quote_start"]:c["quote_start"] + len(c["quote"])] == c["quote"]
    assert any(f["indicator_id"] == i["indicator_id"] for i in res["indicators"])
    assert res["run"]["llm_pairs"][0]["finding"] is True


def test_invented_quote_is_rejected(tmp_path):
    def checker(p):
        return {**_yes(p), "quote_b": "допускается применение любых паст"}
    res = _run(tmp_path, checker)
    assert not _llm(res)
    assert res["run"]["llm_pairs"] and res["run"]["llm_pairs"][0]["quotes_ok"] is False


@pytest.mark.parametrize("verdict", ["no", "unclear", "maybe"])
def test_no_or_unclear_gives_no_finding(tmp_path, verdict):
    res = _run(tmp_path, lambda p: {**_yes(p), "contradiction": verdict})
    assert not _llm(res)
    assert {r["verdict"] for r in res["run"]["llm_pairs"]} <= {"no", "unclear"}


def test_checker_failure_does_not_break_analysis(tmp_path):
    def boom(p):
        raise RuntimeError("сеть недоступна")
    res = _run(tmp_path, boom)
    assert not _llm(res) and res["run"]["llm_pairs"][0]["verdict"] == "error"


def test_candidates_need_opposed_modality_and_respect_cap(tmp_path):
    from app.ingest import load_document
    docs = {}
    for i, p in enumerate(_corpus(tmp_path), 1):
        d = load_document(p, f"DOC-{i}")
        docs[d.doc_id] = d
    st = pairs.statements(docs, [])
    mods = {s.text.strip(): s.modality for s in st}
    assert any(m == "prohibited" for m in mods.values()) and any(m == "may" for m in mods.values())
    assert not any("Давление" in t for t in mods), "граница значения («не менее») — не требование с модальностью"
    cands = pairs.candidates(st, set())
    assert cands and all(frozenset({a.modality, b.modality}) in pairs.OPPOSED for a, b, _, _ in cands)
    assert pairs.candidates(st, set(), max_pairs=0) == []
    a, b, _, _ = cands[0]
    assert pairs.candidates(st, {frozenset({a.frag.frag_id, b.frag.frag_id})}) == [p for p in cands[1:]]
    assert pairs.candidates(st, set(), flagged={a.frag.frag_id}) == [p for p in cands if a not in p[:2]]


def test_pair_answers_are_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path / "cache")
    calls = []

    def fake_complete(backend, system, user, timeout=600):
        calls.append(user)
        return '{"contradiction": "no", "kind": "scope", "reason": "разные объекты", "quote_a": "", "quote_b": ""}'
    monkeypatch.setattr(llm, "complete", fake_complete)
    check = llm.make_pair_checker("claude_cli")
    side = {"doc": "Д", "clause": "1", "text": "Запрещается X.", "context": "", "modality": "запрещено"}
    p = {"kind": "modality", "a": side, "b": {**side, "text": "Допускается X.", "modality": "допускается"}}
    r1, r2 = check(p), check(p)
    assert len(calls) == 1 and r1["cache_hit"] is False and r2["cache_hit"] is True
    assert r1["contradiction"] == r2["contradiction"] == "no"
    assert list((tmp_path / "cache").glob("pair-claude_cli-*.json"))
