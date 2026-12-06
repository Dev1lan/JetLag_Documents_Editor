"""Directed requirement relations, separate from indicator identity.

An operation can be included in a prohibition without becoming a synonym for it.
Relations never silently merge catalogs or authorize replacement of a whole procedure.
External classifications are explicit review evidence, not document priority rules.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from . import nlp


def norm(text):
    return text.casefold().replace("ё", "е")


def lemmas(text):
    return set(nlp.content_lemmas(text))


@lru_cache(maxsize=1)
def sources():
    path = Path(__file__).resolve().parents[1] / "data/knowledge/semantic-relations.json"
    return json.loads(path.read_text("utf-8"))["sources"]


def table_header(claim, doc):
    """Bind a yes/no cell only to its actual nearby column header, with source span."""
    if not re.fullmatch(r"\s*[^|\n]+\|\s*не\s+выполняется\.?\s*", claim.quote, re.I):
        return None
    # A previous table in another paragraph cannot supply the operation.
    for line in reversed(claim.context.splitlines()):
        match = re.fullmatch(r"\s*Вид\s+работ\s*\|\s*(Проверка\s+герметичности)\s*", line, re.I)
        if not match:
            continue
        start = doc.text.rfind(line, max(0, claim.quote_start - len(claim.context) - 1), claim.quote_start)
        if start >= 0:
            return {"quote": line, "start": start, "end": start + len(line),
                    "operation": match.group(1), "subject": claim.quote.split("|", 1)[0].strip()}
    return None


def relation(broad, narrow, docs):
    """Return evidence for broad → narrower operation, or None. Russian rules only."""
    if broad.kind != "modality" or narrow.kind != "modality":
        return None
    if not broad.in_force or not narrow.in_force or not broad.scope_known or not narrow.scope_known:
        return None
    if broad.modification != narrow.modification:
        return None  # unknown variant is not permission to infer applicability
    if broad.ontology_system and narrow.ontology_system and broad.ontology_system != narrow.ontology_system:
        return None
    if broad.key_ids and narrow.key_ids and broad.key_ids != narrow.key_ids:
        return None
    a, b = norm(broad.quote), norm(narrow.quote)

    if broad.modality == "prohibited" and narrow.modality == "may":
        hydraulic = lambda c: bool(re.search(r"гидравл|гидросистем|гидробак", c.quote + " " + docs[c.doc_id].title, re.I))
        different = r"(?:разн\w*|друг\w*|ин\w*)\s+мар(?:к|ок)"
        if (re.search(r"смешиван", a) and re.search(r"жидкост", a) and re.search(different, a)
                and re.search(r"доливк", b) and re.search(r"жидкост", b) and re.search(different, b)
                and hydraulic(broad) and hydraulic(narrow)):
            if not re.search(r"без\s+смешиван|после\s+(?:полного\s+)?слива", b):
                return {"id": "different_brand_topup", "reason":
                    "Доливка жидкости другой марки в оставшуюся рабочую жидкость относится к смешиванию марок. "
                    "Ограничение доливки по объёму не отменяет общий запрет.", "sources": []}

        # Only explicitly named technical petrolatum; unknown or expressly oil-free
        # compositions must not inherit this manufacturer's product classification.
        if ({"смазка", "нефтяной"} <= lemmas(a) and {"кислородный", "арматура"} <= lemmas(a)
                and {"кислородный", "арматура", "смазка", "технический", "вазелин"} <= lemmas(b)
                and not re.search(r"без\s+нефт|безнефт|не\s+на\s+нефт|не\s+содерж\w*\s+нефт|силикон|синтетич|"
                                  r"не\s+(?:техническ\w*\s+)?вазелин|без\s+(?:применения\s+)?(?:техническ\w*\s+)?вазелин", b)):
            return {"id": "petrolatum_oxygen_fitting", "reason":
                "Назван технический вазелин при запрете нефтяных смазок на той же кислородной арматуре. "
                "Справочное описание указывает нефтяную основу конкретного продукта. "
                "Это требует проверки паспорта фактически применяемой марки; состав любой марки не предполагается.",
                "sources": [sources()["technical-petrolatum"]]}

    if broad.modality == "must" and narrow.modality == "may_not":
        header = table_header(narrow, docs[narrow.doc_id])
        if (header and {"проверка", "герметичность", "замена", "трубопровод"} <= lemmas(a)
                and re.search(r"после\s+замены\s+люб", a)
                and {"замена", "гибкий", "шланг"} <= lemmas(header["subject"])
                and re.search(r"гидросистем", a)
                and re.search(r"гидросистем", docs[narrow.doc_id].title + " " + narrow.section, re.I)):
            return {"id": "hose_replacement_leak_test", "reason":
                "Значение «не выполняется» относится к проверке герметичности из заголовка столбца. "
                "Замена гибкого шланга рассматривается как частный случай замены гибкого трубопровода. "
                "Подтвердите принадлежность шланга к указанной гидросистеме и применимость требования.",
                "header": header, "sources": [sources()["hydraulic-hose"]]}
    return None
