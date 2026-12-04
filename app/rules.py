"""Правила выбора приоритетного значения (решение принимает код, не LLM).

Цепочка правил (порядок применения):
  1. valid_revision  — значение/ссылка из действующей на дату анализа редакции;
  2. hierarchy       — уровень документа: норматив(1) > стандарт(2) > внутренний регламент(3) >
                       технический документ: ТУ, программа, инструкция(4) > научный отчёт(5);
  3. newer_version   — при равном уровне в одном семействе документов — более поздняя редакция;
  4. specific_scope  — частное требование действует в своей области применения (условия) — это не конфликт;
  5. explicit_link   — при равном уровне: документ, явно названный основанием другого, приоритетнее;
  6. corroboration   — при равном уровне: значение, подтверждённое бо́льшим числом других документов;
  7. expert_required — правила не дают однозначного ответа.
"""
from __future__ import annotations

import re

RULE_LABEL = {
    "operator_reference": "подтверждённый оператором эталон",
    "valid_revision": "действующая редакция",
    "hierarchy": "иерархия документов",
    "newer_version": "более поздняя редакция",
    "specific_scope": "частное требование в своей области применения",
    "explicit_link": "явная ссылка-основание",
    "corroboration": "подтверждение другими документами",
    "expert_required": "требуется решение эксперта",
}

LEVEL_LABEL = {1: "норматив", 2: "стандарт", 3: "внутренний регламент", 4: "технический документ", 5: "научный отчёт"}


def _code_key(s: str) -> str:
    return re.sub(r"[\s\-_.–]+", "", (s or "").lower().replace("ё", "е"))


def links_to(doc_a, doc_b) -> bool:
    """Документ A явно опирается на документ B (поле basis или упоминание кода B в тексте A)."""
    if not doc_b.doc_code:
        return False
    kb = _code_key(doc_b.doc_code)
    if doc_a.basis and kb in _code_key(doc_a.basis):
        return True
    return kb in _code_key(doc_a.text) and doc_a.doc_id != doc_b.doc_id


def pair_rule(ca, cb, docs: dict, support: dict | None = None) -> tuple[str, object | None, str]:
    """Определить победителя пары утверждений. Возвращает (rule, winner_claim|None, объяснение)."""
    da, db = docs[ca.doc_id], docs[cb.doc_id]
    if da.in_force != db.in_force:
        w = ca if da.in_force else cb
        l = cb if w is ca else ca
        return "valid_revision", w, (f"{docs[l.doc_id].doc_id} утратил силу ({docs[l.doc_id].force_note}); "
                                     f"действует {docs[w.doc_id].doc_id}.")
    if ca.doc_id != cb.doc_id and da.priority_level != db.priority_level:
        w, l = (ca, cb) if da.priority_level < db.priority_level else (cb, ca)
        dw, dl = docs[w.doc_id], docs[l.doc_id]
        return "hierarchy", w, (f"{dw.doc_id} — {LEVEL_LABEL.get(dw.priority_level, dw.doc_type)} (уровень {dw.priority_level}) "
                                f"выше, чем {dl.doc_id} — {LEVEL_LABEL.get(dl.priority_level, dl.doc_type)} (уровень {dl.priority_level}).")
    if ca.doc_id != cb.doc_id and da.doc_code and _code_key(da.doc_code) == _code_key(db.doc_code) \
            and da.version_date != db.version_date:
        w, l = (ca, cb) if da.version_date > db.version_date else (cb, ca)
        return "newer_version", w, (f"Обе редакции одного документа {da.doc_code}; {w.doc_id} от "
                                    f"{docs[w.doc_id].version_date} новее {l.doc_id} от {docs[l.doc_id].version_date}.")
    if ca.doc_id != cb.doc_id:
        la, lb = links_to(da, db), links_to(db, da)
        if la != lb:
            w = cb if la else ca
            l = ca if w is cb else cb
            return "explicit_link", w, (f"{l.doc_id} ссылается на {w.doc_id} ({docs[w.doc_id].doc_code}) как на исходный "
                                        f"документ; при равном уровне иерархии приоритет у первоисточника.")
    if support and ca.doc_id == cb.doc_id:
        # Подтверждение другими документами не говорит, какое из двух мест одного документа ошибочно
        # (отчёт фиксирует факт, таблица могла быть набрана с ошибкой) — это подсказка эксперту, не правило.
        sa, sb = support.get(ca.claim_id, set()), support.get(cb.claim_id, set())
        hint = ""
        if bool(sa) != bool(sb):
            w = ca if sa else cb
            hint = (f" Подсказка: значение {w.location} совпадает с документами {', '.join(sorted(sa or sb))}, "
                    f"но внутри одного документа это не основание для выбора.")
        return "expert_required", None, ("Внутреннее противоречие документа: правила иерархии и редакций к нему "
                                         "не применимы. Нужна сверка с первичными данными (какое из двух мест верно)."
                                         + hint)
    if support:
        sa, sb = len(support.get(ca.claim_id, ())), len(support.get(cb.claim_id, ()))
        if sa != sb:
            w, l = (ca, cb) if sa > sb else (cb, ca)
            who = ", ".join(sorted(support.get(w.claim_id, ())))
            return "corroboration", w, (f"Уровень иерархии одинаковый; значение {w.doc_id} подтверждено другими "
                                        f"документами ({who}), значение {l.doc_id} — нет. Уверенность понижена.")
    same = "внутри одного документа" if ca.doc_id == cb.doc_id else "у документов одного уровня"
    return "expert_required", None, (f"Расхождение {same}; правила иерархии, редакций, ссылок и подтверждения "
                                     f"не дают однозначного выбора. Нужна дополнительная информация: какой документ "
                                     f"является первоисточником значения или действующее изменение.")


SEV_ORDER = {"info": 0, "low": 1, "medium": 2, "high": 3, "critical": 4}
SEV_LABEL = {"info": "инфо", "low": "низкая", "medium": "средняя", "high": "высокая", "critical": "критическая"}
SEV_WEIGHT = {"info": 0.2, "low": 1, "medium": 2, "high": 4, "critical": 8}

CRITICAL_GROUPS = {"Ресурс и наработка", "Сроки и интервалы", "Допуски и размеры", "Давление",
                   "Моменты и усилия", "Модальность требований"}
GROUP_WEIGHT = {"Ресурс и наработка": 1.0, "Модальность требований": 1.0, "Сроки и интервалы": 0.9,
                "Допуски и размеры": 0.9, "Давление": 0.9, "Моменты и усилия": 0.8, "Температура": 0.8,
                "Ссылки на редакции": 0.7, "Масса": 0.6, "Термины и определения": 0.5, "Прочие параметры": 0.5}


def severity(ctype: str, group: str, rel_diff: float | None, modality_pair: tuple[str, str] | None = None) -> str:
    crit = group in CRITICAL_GROUPS
    if ctype in ("revision_superseded", "supersession"):
        return "info"
    if ctype == "modality":
        return "critical" if modality_pair and "must" in modality_pair else "high"
    if ctype == "revision":
        return "high"
    if ctype == "terminology":
        return "medium"
    if ctype == "unit":
        return "critical" if crit else "high"
    r = rel_diff or 0.0
    if r >= 0.5:
        s = "critical" if crit else "high"
    elif r >= 0.2:
        s = "high" if crit else "medium"
    elif r >= 0.05:
        s = "medium"
    else:
        s = "low"
    if ctype == "internal" and SEV_ORDER[s] < SEV_ORDER["medium"]:
        s = "medium"
    return s
