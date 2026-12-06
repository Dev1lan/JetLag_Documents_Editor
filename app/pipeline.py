"""Оркестрация конвейера: загрузка → реестр редакций → извлечение (правила ± LLM) → каталог → коллизии → БД."""
from __future__ import annotations

import json
from collections import Counter
import os
import re
import time
from contextlib import nullcontext
from datetime import date
from pathlib import Path

from . import llm, privacy
from . import indicator_flow
from .coverage import observed_coverage, review_tasks
from .reference import enrich_scope, apply_reference, attach_bank
from .detect import analyze
from .extract import build_registry, extract_document
from .extract import Claim
from .ingest import Document, load_document, resolve_revisions
from .links import apply_cancellations, find_links, norm_code
from .table_review import TABLE_REVIEW_REASON, overlaps_table, schedule_tables

SUPPORTED = {".txt", ".docx", ".pdf", ".xlsx", ".md"}
ROOT = Path(__file__).resolve().parent.parent


def list_corpus(folder: Path) -> list[Path]:
    return sorted(p for p in Path(folder).iterdir()
                  if p.is_file() and p.suffix.lower() in SUPPORTED and not p.name.startswith((".", "~$"))
                  and p.name.upper() not in ("SOURCES.MD", "README.MD"))


def load_corpus(paths: list[Path], unreadable: list[dict] | None = None) -> list[Document]:
    docs = []
    used = set()
    for i, p in enumerate(paths, 1):
        try:
            d = load_document(p, f"DOC-{i:03d}")
        except privacy.PrivacyError:
            if unreadable is None:
                raise
            unreadable.append({"doc_id": f"UNREADABLE-{i}", "filename": p.name,
                               "reason": "Не удалось прочитать документ или его метаданные. Загрузите исправную копию.",
                               "unreadable": True})
            continue
        privacy.inspect_documents([d])  # immediately after local text/metadata extraction
        if d.doc_id in used:  # дубли doc_id из шапок — переименовываем
            d.doc_id = f"{d.doc_id}-{i}"
            for f in d.fragments:
                f.doc_id = d.doc_id
        used.add(d.doc_id)
        docs.append(d)
    return docs


def fingerprint(c: dict, claims: dict) -> str:
    a = claims.get(c["claim_a"], {})
    b = claims.get(c["claim_b"] or "", {})
    return privacy.local_digest([c["type"], a.get("doc_id", ""), a.get("clause", ""), a.get("value_raw", ""),
                     b.get("doc_id", ""), b.get("clause", ""), b.get("value_raw", ""),
                     a.get("entity", ""), a.get("attribute", ""), b.get("entity", ""), b.get("attribute", "")])


def run_pipeline(paths: list[Path], backend: str = "rules", analysis_date: str | None = None,
                 registry_extra: list[dict] | None = None, log=print, pair_checker=None, reference: dict | None = None,
                 documents_override: list[Document] | None = None, unreadable_files: list[dict] | None = None,
                 confirmed_references: list[dict] | None = None, additional_review: list[dict] | None = None) -> dict:
    """pair_checker — подмена проверки пар LLM (для тестов); по умолчанию берётся из бэкенда."""
    t0 = time.time()
    analysis_date = analysis_date or date.today().isoformat()
    backend = llm.resolve_backend(backend)
    requested_backend = backend
    unreadable = list(unreadable_files or [])
    docs = load_corpus(paths, unreadable) if documents_override is None else documents_override
    if unreadable and not docs:
        raise privacy.PrivacyError()
    if unreadable:
        backend, pair_checker = "rules", None
    privacy_report = privacy.inspect_documents(docs)
    g = privacy.guard()
    for doc in docs:
        old_id = doc.doc_id
        doc.doc_id = g.redact(old_id)
        doc.filename = g.public({'filename':doc.filename})['filename']
        doc.supersedes = g.redact(doc.supersedes)
        doc.superseded_by = g.redact(doc.superseded_by)
        for fragment in doc.fragments:
            fragment.doc_id = doc.doc_id
            fragment.frag_id = g.redact(fragment.frag_id)
    reference = g.public(reference) if reference else reference
    if reference and reference.get("filename") in {g.public({"filename": d["filename"]})["filename"] for d in unreadable}:
        reference = None
    resolve_revisions(docs, analysis_date)
    links = find_links(docs)
    apply_cancellations(docs, links, analysis_date)
    reg_file = ROOT / "data" / "registry.json"
    extra = registry_extra if registry_extra is not None else (json.loads(reg_file.read_text("utf-8")) if reg_file.exists() else [])
    registry = build_registry(docs, extra)

    rule_claims = []
    for d in docs:
        rule_claims.extend(extract_document(d, registry))
    llm_stats = {}
    claims = rule_claims
    discovered_catalog = []
    workflow_stats = {"mode": "rules", "complete": True, "errors": []}
    if backend != "rules":
        if os.environ.get("LLM_ANALYSIS_STRATEGY") == "full":
            got, discovered_catalog, workflow_stats = indicator_flow.run(docs, backend)
            workflow_stats["mode"] = "llm_two_pass"
            covered = {(c.doc_id, c.value_start, c.value_end) for c in got}
            claims = [c for c in rule_claims if (c.doc_id, c.value_start, c.value_end) not in covered] + got
        else:
            got, discovered_catalog, workflow_stats = indicator_flow.run_uncovered(docs, rule_claims, backend)
            claims = rule_claims + got
        llm_stats = {"workflow": workflow_stats}
    manual_review = unreadable + list(additional_review or []) + [
        {"doc_id": d.doc_id, "filename": d.filename, "location": "Все страницы" if Path(d.filename).suffix.lower() == ".pdf" else "",
         "reason": "В PDF не извлечён текст. Нужна копия с текстовым слоем или ручная сверка."
                   if Path(d.filename).suffix.lower() == ".pdf"
                   else "В документе не извлечён текст. Проверьте исходный файл вручную."}
        for d in docs if not d.text.strip()
    ]
    filenames = {d.doc_id: d.filename for d in docs}
    tables = {d.doc_id: schedule_tables(d.text) for d in docs}
    for doc_id, spans in tables.items():
        manual_review.extend({"doc_id": doc_id, "filename": filenames[doc_id], "location": location, "scope": "table",
                              "reason": TABLE_REVIEW_REASON} for _, _, location in spans)
    claims = [c for c in claims if c.kind != "numeric"
              or not overlaps_table(tables[c.doc_id], c.value_start, c.value_end)]
    for claim in claims:
        if claim.kind == "numeric" and re.search(r"(?i)номинальн\w*\s+диаметр|условн\w*\s+проход|\bDN\s*\d|\bДу\s*\d", claim.quote):
            claim.scope_known = False
            manual_review.append({"doc_id":claim.doc_id, "filename":filenames[claim.doc_id], "location":claim.location,
                "reason":"Номинальное обозначение трубы: нужен критерий по стандарту или ручная проверка; физическое преобразование единиц недостаточно."})
    workflow_stats["manual_review"] = manual_review
    if unreadable:
        workflow_stats["unreadable_files"] = len(unreadable)
        if requested_backend != "rules":
            workflow_stats["errors"].append({"stage": "input", "error": "ИИ отключён: часть комплекта не прошла проверку входа."})
    # упоминания документов корпуса по номеру (отмена / дополнение / ссылка / опечатка в номере)
    link_claims = []
    for ln in links:
        rel_label = {"cancels": "отменяет", "supplements": "дополняет", "mentions": "ссылается на",
                     "historic": "упоминает отменённый"}[ln.relation]
        link_claims.append(Claim(
            claim_id="", doc_id=ln.src, frag_id=ln.frag_id, kind="reference", location=ln.location, clause=ln.clause,
            line_no=ln.line_no, quote=ln.quote, quote_start=ln.quote_start, quote_end=ln.quote_end, context=ln.context,
            attribute="ссылка на документ", entity=ln.code, name=f"Ссылка на {ln.code}", key_attr="ссылка",
            key_entity=["doc:" + norm_code(ln.code)], condition=rel_label, condition_key=["__link__", ln.relation, ln.dst],
            value_raw=ln.mention, value_start=ln.m_start, value_end=ln.m_end, num_start=ln.m_start, num_end=ln.m_end,
            ref_code=ln.code, ref_rev="", value_type="reference", dim="reference",
            value_display=f"{rel_label} {ln.dst}" + (f" (номер записан с отличием в {ln.distance} симв.)" if ln.typo else ""),
            confidence=0.8 if ln.typo else 0.95))
    claims = claims + link_claims
    lang = {}
    for d in docs:
        from .english import language
        lang[d.doc_id] = language('\n'.join(f.text for f in d.fragments if not f.is_header))
        for c in claims:
            if c.doc_id == d.doc_id:
                c.in_force = d.in_force
    enrich_scope(claims)
    bank = attach_bank(docs, claims, confirmed_references or [], analysis_date) if not reference else []
    from .ontology import annotate_claims
    annotate_claims(claims, {d.doc_id: d for d in docs})
    claims.sort(key=lambda c: (c.doc_id, c.quote_start, c.value_start))
    for n, c in enumerate(claims, 1):
        c.claim_id = f"CLM-{n:04d}"

    if workflow_stats.get("provider_stopped"):
        pair_checker = None
    else:
        pair_checker = pair_checker or llm.make_pair_checker(backend)
    transport = workflow_stats.get("transport")
    with llm.request_metrics(transport) if transport is not None else nullcontext():
        res = analyze(claims, {d.doc_id: d for d in docs}, registry, pair_checker=pair_checker,
                      pair_workers=1 if backend == "openai_compat" else 4)
    if transport and transport["stopped"] and not workflow_stats["provider_stopped"]:
        workflow_stats["provider_stopped"] = True
        workflow_stats["complete"] = False
        workflow_stats["errors"].append({"stage": transport["requests"][-1]["stage"] if transport["requests"] else "comparison",
                                         "error": "Проверка остановлена после ошибки провайдера ИИ"})
    if reference:
        apply_reference(res, claims, {d.doc_id: d for d in docs}, reference)
    for selected in bank:
        apply_reference(res, claims, {d.doc_id: d for d in docs}, selected)
    claims = claims + res["pair_claims"]
    workflow_stats["coverage"] = observed_coverage(docs, claims)
    manual_review.extend(review_tasks(workflow_stats["coverage"]))
    covered_docs = {c.doc_id for c in claims if c.in_force}
    manual_review.extend(
        {"doc_id": d.doc_id, "filename": d.filename,
         "reason": "Не найдено утверждений для сверки. Проверьте требования вручную."}
        for d in docs if (d.in_force or not covered_docs) and d.text.strip() and d.doc_id not in covered_docs
    )
    workflow_stats["complete"] = workflow_stats["complete"] and not manual_review
    run_links = [{"src": l.src, "dst": l.dst, "relation": l.relation, "typo": l.typo, "mention": l.mention,
                  "location": l.location} for l in links]
    all_claims = {c.claim_id: c.to_dict() for c in claims + res["registry_claims"]}
    for cf in res["conflicts"]:
        cf["fingerprint"] = fingerprint(cf, all_claims)
    # Keep discovered indicators with zero accepted occurrences visible in the catalog.
    represented = {c.catalog_key for c in claims if c.catalog_key}
    for spec in discovered_catalog:
        if spec["catalog_key"] not in represented:
            res["indicators"].append({"indicator_id": f"IND-{len(res['indicators']) + 1:03d}",
                "name":spec["name"], "entity":spec["entity"], "attribute":spec["attribute"],
                "group":spec["group"], "kind":spec["value_type"], "value_type":spec["value_type"],
                "unit": ", ".join(spec["units"]), "dim_label":"", "aliases":spec["aliases"],
                "enum_values":spec["enum_values"], "docs":[], "claims":[], "n_mentions":0,
                "n_conflicts":0, "n_info":0, "score":0, "rank":len(res['indicators']) + 1,
                "max_severity":None, "warning":"Упоминания не подтверждены; требуется проверка"})
    workflow_stats = privacy.public(workflow_stats)
    run = {
        "model": os.environ.get("LLM_MODEL") if backend == "openai_compat" else None,
        "privacy": privacy_report,
        "reference": reference, "bank_reference_ids": [entry["id"] for entry in confirmed_references or []],
        "backend": backend, "requested_backend": requested_backend,
        "analysis_date": analysis_date, "n_docs": len(docs), "n_claims": len(claims),
        "n_indicators": len(res["indicators"]), "n_conflicts": len(res["conflicts"]),
        "workflow": workflow_stats, "discovered_catalog": discovered_catalog, "llm_stats": llm_stats, "llm_pairs": res["pair_checks"], "duration_s": round(time.time() - t0, 2),
        "files": [str(p) for p in paths], "links": run_links,
        "registry": {v["code"]: {"current": v.get("current"), "revisions": v["revisions"]} for v in registry.values()},
    }
    doc_dicts = []
    review_reasons = {item["doc_id"]: item["reason"] for item in manual_review}
    for d in docs:
        m = d.meta()
        m["title"] = g.redact(m["title"])
        m["text"] = d.text
        m["path"] = d.path
        m["reference_only"] = any(c.source == "reference-bank" and c.doc_id == d.doc_id for c in claims)
        m["revision_end"] = d.revision_end
        m["_file_metadata"] = d.header.get("file_metadata", {})
        m["retrieved"] = d.header.get("retrieved", "")
        m["n_claims"] = sum(1 for c in claims if c.doc_id == d.doc_id)
        m["language"] = lang.get(d.doc_id, "ru")
        m["fragment_languages"] = dict(Counter(
            language(f.text) for f in d.fragments if not f.is_header))
        m["needs_manual_review"] = d.doc_id in review_reasons
        m["warning"] = review_reasons.get(d.doc_id) or (
            "Английский или смешанный текст: проверьте полноту извлечения, условия и применимость требований."
            if m["language"] in ("en", "mixed") else "")
        doc_dicts.append(m)
    for n in res["compatible"]:
        n["kind"] = "compatible"
    for n in res["consistent"]:
        n["kind"] = "consistent"
    return {"documents": doc_dicts, "claims": list(all_claims.values()), "indicators": res["indicators"],
            "conflicts": res["conflicts"], "notes": res["compatible"] + res["consistent"],
            "n_compatible": len(res["compatible"]), "run": privacy.public(run)}
