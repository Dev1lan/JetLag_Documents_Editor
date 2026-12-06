"""Отчёт «Что изменилось после правок»: один проход «до → после».

«До» — коллизии текущей сессии (с решениями), «после» — последняя повторная сверка реальных копий
(app/verification.py). Устранённым считается только то, что перепроверено по копии: решение без
повторной сверки ничего не доказывает, а случаи из непроверенных документов остаются открытыми.
"""
from __future__ import annotations
from collections import defaultdict

KIND = {"numeric": "value", "enum": "value", "unit": "value", "date_term": "deadline",
        "revision": "edition", "revision_superseded": "edition", "supersession": "edition",
        "terminology": "term"}
KIND_LABEL = {"value": "Значение", "deadline": "Срок", "edition": "Редакция", "term": "Термин", "other": "Другое"}


def _clause(claim):
    if not claim:
        return None
    if claim.get("clause"):
        return f"п. {claim['clause']}"
    return claim.get("location") or None


def _loc_key(claim):
    return (claim.get("doc_id"), claim.get("location") or claim.get("clause") or claim.get("quote_start"))


def _claim_key(claim):
    return (_loc_key(claim), claim.get("key_attr") or claim.get("attribute"),
            tuple(sorted(claim.get("key_entity") or ())) or claim.get("entity"),
            claim.get("modification") or "")


def _edited_line_key(claim):
    line = claim.get("line_no")
    if line is None:
        return None
    _, attribute, entity, _ = _claim_key(claim)
    return (claim.get("doc_id"), line, attribute, entity, "edited_line")


def _side(claim, docs, value=None):
    if not claim:
        return None
    return {"value": value if value is not None else claim.get("value_raw"),
            "doc": docs.get(claim.get("doc_id")), "clause": _clause(claim), "quote": claim.get("quote")}


def _pair_key(conflict, claims):
    a, b = claims.get(conflict.get("claim_a")), claims.get(conflict.get("claim_b"))
    if not a or not b:
        return None
    return frozenset((_claim_key(a), _claim_key(b)))


def _target_and_reference(conflict, claims):
    a, b = claims.get(conflict.get("claim_a")), claims.get(conflict.get("claim_b"))
    target = claims.get(conflict.get("target_claim") or "")
    span_claim = ((conflict.get("decision") or {}).get("span") or {}).get("claim_id")
    if span_claim in claims:
        target = claims[span_claim]
    if not target:
        target = b
    reference = a if target is b else b
    return target, reference


def _after_claim(target, after_index, edited_claim_id=None):
    if not target:
        return None
    key = _claim_key(target)
    matches = after_index.get(key, [])
    if not matches and edited_claim_id == target.get("claim_id"):
        # Уточнение модификации может изменить ключ, сохранив требование в том же пункте.
        matches = after_index.get(key[:-1], [])
        if not matches:
            # При замене всей цитаты номер пункта может исчезнуть, но строка и показатель сохраняются.
            matches = after_index.get(_edited_line_key(target), [])
    return matches[0] if len(matches) == 1 else None


def _readable(text, docs):
    """В вопросах заменить служебные DOC-xxx на имена файлов."""
    if not text:
        return text
    for doc_id, name in sorted(docs.items(), key=lambda x: -len(x[0])):
        if name:
            text = text.replace(doc_id, name)
    return text


def _item(conflict, claims, docs, *, after_index=None, question=None, reason=None, reference_doc=None):
    kind = KIND.get(conflict.get("type"), "other")
    target, reference = _target_and_reference(conflict, claims)
    ref_rule = conflict.get("rule_applied") in ("operator_reference",) or (
        reference and conflict.get("winner_claim") == reference.get("claim_id")) or (
        reference and reference_doc and docs.get(reference.get("doc_id")) == reference_doc)
    edited_claim_id = ((conflict.get("decision") or {}).get("span") or {}).get("claim_id")
    after_claim = _after_claim(target, after_index, edited_claim_id) if after_index is not None else None
    return {
        "id": conflict["conflict_id"], "kind": kind, "kind_label": KIND_LABEL[kind],
        "title": conflict.get("indicator_name") or (target or {}).get("name") or conflict.get("type_label")
                 or conflict["conflict_id"],
        "reference": {"doc": docs.get(reference.get("doc_id")), "clause": _clause(reference),
                      "quote": reference.get("quote")} if reference and ref_rule else None,
        "before": _side(target, docs),
        "after": _side(after_claim, docs),
        "question": _readable(question, docs), "reason": reason,
        "open_url": f"#conflict/{conflict['conflict_id']}",
        "status": conflict.get("status"),
    }


def _question(conflict):
    status = conflict.get("status")
    if conflict.get("expert_required"):
        return conflict.get("proposal") or "Нужно решение эксперта"
    if status in ("accepted", "edited"):
        return "Правка записана, но повторная сверка снова нашла расхождение. Проверьте значение в копии."
    if status == "rejected":
        return "Отмечено как «не ошибка», но расхождение в документах осталось. Подтвердите решение или исправьте текст."
    return conflict.get("proposal") or "Решение по коллизии ещё не принято"


def _plural(n, one, few, many):
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def build_report(conflicts, claims, documents, verification, *, current_signature=None, reference_doc=None):
    """Сопоставить коллизии до правок с результатом повторной сверки."""
    if not verification:
        return {"available": False, "reason": "Повторная сверка ещё не выполнялась"}
    if current_signature is not None and verification.get("signature") != current_signature:
        return {"available": False,
                "reason": "Документы, решения или копии изменились после повторной сверки. Сверьте копии заново."}
    docs = {d["doc_id"]: d.get("filename") or d.get("title") for d in documents}
    before_claims = {c["claim_id"]: c for c in claims}
    after_claims = verification.get("claims") or []
    after_by_id = {c["claim_id"]: c for c in after_claims}
    after_index = defaultdict(list)
    for c in after_claims:
        key = _claim_key(c)
        after_index[key].append(c)
        after_index[key[:-1]].append(c)
        if (line_key := _edited_line_key(c)) is not None:
            after_index[line_key].append(c)
    workflow = verification.get("workflow") or {}
    complete = bool(verification.get("complete"))
    unchecked_docs = {}
    manual = workflow.get("manual_review") or []
    for entry in manual:
        if entry.get("doc_id") and entry.get("scope") != "table":
            unchecked_docs.setdefault(entry["doc_id"], entry.get("reason") or "Документ не перепроверен")
    errors = [e.get("error") for e in workflow.get("errors") or [] if e.get("error")]
    # Сбой этапа может затронуть весь комплект одновременно с пофайловой ручной проверкой.
    blanket = "; ".join(errors) if errors and not complete else None
    if not complete and not unchecked_docs and not blanket and not (
        manual and all(entry.get("scope") == "table" for entry in manual)
    ):
        blanket = "Повторная сверка прошла не полностью"

    real_before = [c for c in conflicts if not c.get("is_info")]
    after = [c for c in verification.get("conflicts") or [] if not c.get("is_info")]
    after_keys = {}
    for c in after:
        key = _pair_key(c, after_by_id)
        if key is not None:
            after_keys.setdefault(key, []).append(c)
    compared_pairs = {_pair_key(pair, after_by_id) for pair in verification.get("compared_pairs") or []}
    compared_pairs.discard(None)
    after_fps = {}
    for c in after:
        if c.get("fingerprint"):
            after_fps.setdefault(c["fingerprint"], []).append(c)

    out = {"fixed": [], "remaining": [], "new": [], "unchecked": []}
    matched = set()
    for c in real_before:
        key = _pair_key(c, before_claims)
        edited_claim_id = ((c.get("decision") or {}).get("span") or {}).get("claim_id")
        a = _after_claim(before_claims.get(c.get("claim_a")), after_index, edited_claim_id)
        b = _after_claim(before_claims.get(c.get("claim_b")), after_index, edited_claim_id)
        rechecked_key = frozenset((_claim_key(a), _claim_key(b))) if a and b else None
        hit = after_fps.get(c.get("fingerprint")) or after_keys.get(key) or after_keys.get(rechecked_key)
        involved = {c.get("doc_a"), c.get("doc_b")}
        skipped = next((unchecked_docs[d] for d in involved if d in unchecked_docs), None)
        if hit:
            matched.update(id(x) for x in hit)
            item = _item(c, before_claims, docs, after_index=after_index, question=_question(c),
                         reference_doc=reference_doc)
            item["open_url"] = f"#recheck-conflict/{hit[0]['conflict_id']}"
            out["remaining"].append(item)
        elif skipped or blanket or rechecked_key not in compared_pairs:
            reason = skipped or blanket or "Не удалось повторно найти и сравнить оба требования"
            out["unchecked"].append(_item(c, before_claims, docs, question=_question(c)
                                          if c.get("status") not in ("accepted", "edited")
                                          else "Правка записана, но не перепроверена по копии",
                                          reason=f"Копия не перепроверена: {reason}",
                                          reference_doc=reference_doc))
        else:
            out["fixed"].append(_item(c, before_claims, docs, after_index=after_index, reference_doc=reference_doc))
    edited_docs = {((c.get("decision") or {}).get("span") or {}).get("doc_id") for c in real_before}
    for c in after:
        if id(c) in matched:
            continue
        item = _item(c, after_by_id, docs, reference_doc=reference_doc)
        pair = [after_by_id.get(c.get(k)) for k in ("claim_a", "claim_b")]
        pair = [x for x in pair if x]
        edited = next((x for x in pair if x.get("doc_id") in edited_docs), pair[0] if pair else None)
        # Новая коллизия: «до» её не было; показываем место в исправленной копии и обе стороны.
        item["before"], item["after"] = None, _side(edited, docs)
        item["sides"] = [_side(x, docs) for x in pair]
        item["question"] = _readable(c.get("proposal"), docs)
        item["open_url"] = f"#recheck-conflict/{c['conflict_id']}"
        out["new"].append(item)
    mode = "full" if complete and not out["unchecked"] else "partial"
    n = len(out["unchecked"])
    if mode == "full":
        label = "Сверка прошла по всем случаям"
    elif n:
        label = f"Сверка прошла частично: {n} {_plural(n, 'случай не проверен', 'случая не проверены', 'случаев не проверено')}"
    else:
        label = "Сверка прошла частично: " + ("; ".join(errors) or "часть комплекта не перепроверена")
    return {
        "available": True, "mode": mode, "mode_label": label,
        "checked_at": verification.get("checked_at"),
        "verification_id": verification.get("verification_id"),
        "backend": verification.get("backend"),
        "summary": {k: len(v) for k, v in out.items()},
        **out,
    }
