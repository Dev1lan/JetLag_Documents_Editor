"""Вспомогательная проверка пар утверждений LLM («Проверка пары утверждений на смысловое противоречие как
вспомогательный сигнал» — допустимое применение LLM по ТЗ).

Правила модальности связывают требования, только если совпадает объект («контровка гаек» / «контровка гаек»).
Противоречия, которые видны лишь со знанием предметной области («технический вазелин» — это смазка на
нефтяной основе; «доливка жидкостью другой марки» — это смешивание марок), правилами не находятся.

Этап устроен так, чтобы LLM не принимала решений:
  1. КОД предлагает пары-кандидаты: требования с исключающими друг друга модальностями (обязательно /
     запрещено против допускается / допускается не выполнять) и определения похожих терминов, которые ещё не
     сравнивались правилами. Сходство — TF-IDF по леммам предложения и заголовка пункта/таблицы (без
     эмбеддингов), число пар ограничено.
  2. LLM отвечает JSON {contradiction: yes|no|unclear, kind, reason, quote_a, quote_b}.
  3. КОД проверяет, что quote_a / quote_b — буквальные подстроки своих мест; иначе ответ отбрасывается.
  4. ПРАВИЛО: только «yes» с проверенными цитатами даёт находку; тип — modality (для требований) или
     terminology (для определений); уверенность не выше PAIR_CONF_CAP, критичность не выше «высокой»;
     приоритет — та же цепочка правил (rules.pair_rule), но предложение помечено «подтвердить экспертом»
     и не принимается пакетно.
Ответы кэшируются по хэшу пары (llm.cached_json), поэтому повторный прогон воспроизводим.
"""
from __future__ import annotations

import math
import os
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import nlp
from .extract import META_RE, MODALITY_LABEL, YESNO_MOD, YESNO_RE, Claim, _modality_match, detect_modality
from .table_review import overlaps_table, schedule_tables

MAX_PAIRS = int(os.environ.get("LLM_PAIR_MAX", "30"))   # не больше стольких вызовов LLM на корпус
PER_STATEMENT = 3                                         # не больше стольких пар на одно требование
MIN_SIM = 0.12                                            # порог TF-IDF-косинуса
MIN_SHARED = 2                                            # общих значимых лемм не меньше
PAIR_CONF_CAP = 0.6
SOURCE = "llm-pair"

STRICT = {"must", "prohibited"}
RELAXED = {"may", "may_not"}
OPPOSED = {frozenset({"must", "may_not"}), frozenset({"prohibited", "may"}), frozenset({"prohibited", "may_not"})}

# модальное слово относится к границе значения («не должно превышать 12 с», «должно быть не менее двух») —
# это числовое требование, его сравнивают правила
_BOUND_AFTER = re.compile(r"\s*(?:не\s+)?(?:более|менее|выше|ниже|до\s+\d|свыше|больше|меньше|превыша|"
                          r"быть|составля|выходить|\d)", re.I)


@dataclass
class Statement:
    doc_id: str
    frag: object
    kind: str                 # modality | term
    modality: str
    text: str                 # предложение / строка таблицы (буквальная подстрока текста)
    context: str              # заголовок таблицы / пункта — для LLM и для сходства
    claim: Claim | None
    tf: Counter = field(default_factory=Counter)


def _table_header(fr) -> str:
    """Для строки таблицы — шапка таблицы (первая строка с «|» в абзаце), для остальных — пусто."""
    if "|" not in fr.text and "\t" not in fr.text:
        return ""
    lines = [ln for ln in (fr.paragraph or "").split("\n") if ln.strip()]
    heads = [ln for ln in lines if ("|" in ln or "\t" in ln) and ln.strip() != fr.text.strip()]
    pre = [ln for ln in lines if "|" not in ln and "\t" not in ln]
    return " ".join((pre[:1] + heads[:1]))


def _lemmas(text: str) -> list[str]:
    return [l for l in nlp.content_lemmas(text) if l not in nlp.MODAL_STOP and len(l) > 2 and not detect_modality(l)]


def statements(docs: dict, claims: list[Claim]) -> list[Statement]:
    by_frag: dict[str, list[Claim]] = {}
    for c in claims:
        by_frag.setdefault(c.frag_id, []).append(c)
    out: list[Statement] = []
    for d in docs.values():
        if not d.in_force:
            continue
        tables = schedule_tables(d.text)
        for fr in d.fragments:
            if fr.is_header or overlaps_table(tables, fr.start, fr.end):
                continue
            s = fr.text
            mine = by_frag.get(fr.frag_id, [])
            for t in (c for c in mine if c.kind == "term"):
                st = Statement(d.doc_id, fr, "term", "", s, t.context if t.context != s else "", t)
                st.tf = Counter(_lemmas(t.attribute_surface or t.entity) * 2 + _lemmas(t.definition))
                out.append(st)
            if META_RE.match(s):
                continue
            mc = next((c for c in mine if c.kind == "modality" and c.modality in STRICT | RELAXED), None)
            if mc is not None:
                mod = mc.modality
            else:
                yn = YESNO_RE.match(s)
                mod = YESNO_MOD.get(yn.group("val").lower(), "") if yn else ""
                if yn and not mod:
                    mod = "may_not" if re.match(r"(?i)не\s+\w+ется$", yn.group("val")) else detect_modality(yn.group("val"))
                if not yn:
                    mm = _modality_match(s)
                    if not mm or _BOUND_AFTER.match(s[mm.end():]):
                        continue
                    mod = detect_modality(s)
            if mod not in STRICT | RELAXED:
                continue
            ctx = _table_header(fr)
            st = Statement(d.doc_id, fr, "modality", mod, s, ctx, mc)
            st.tf = Counter(_lemmas(s))
            for l in _lemmas(ctx):
                st.tf[l] += 0.5
            out.append(st)
    return out


def _cosine(a: Counter, b: Counter, idf: dict) -> float:
    num = sum(a[k] * b[k] * idf[k] ** 2 for k in a.keys() & b.keys())
    na = math.sqrt(sum((v * idf[k]) ** 2 for k, v in a.items()))
    nb = math.sqrt(sum((v * idf[k]) ** 2 for k, v in b.items()))
    return num / (na * nb) if na and nb else 0.0


def candidates(stmts: list[Statement], linked: set[frozenset], flagged: set | None = None,
               max_pairs: int = MAX_PAIRS) -> list[tuple]:
    """Пары-кандидаты (a, b, сходство, общие леммы), лучшие сначала, не больше max_pairs.
    linked — пары мест, которые правила уже сравнили; flagged — места, уже входящие в коллизию правил
    (их и так смотрит эксперт; LLM ищет только то, что правила пропустили)."""
    flagged = flagged or set()
    df = Counter()
    for s in stmts:
        df.update(set(s.tf))
    n = max(1, len(stmts))
    idf = {k: math.log((1 + n) / (1 + v)) + 1 for k, v in df.items()}
    pairs = []
    for i, a in enumerate(stmts):
        for b in stmts[i + 1:]:
            if a.kind != b.kind or a.frag.frag_id == b.frag.frag_id:
                continue
            if a.kind == "modality" and frozenset({a.modality, b.modality}) not in OPPOSED:
                continue
            if a.kind == "term" and (a.doc_id == b.doc_id or a.claim.indicator_id == b.claim.indicator_id):
                continue   # один и тот же термин уже сравнили правила (сходство определений + проверка LLM)
            if a.frag.frag_id in flagged or b.frag.frag_id in flagged:
                continue
            if frozenset({a.frag.frag_id, b.frag.frag_id}) in linked:
                continue   # пара уже связана правилами (коллизия, совместимо или согласовано)
            shared = {k for k in a.tf.keys() & b.tf.keys() if df[k] < n}   # слово во всех требованиях — не признак
            if len(shared) < MIN_SHARED:
                continue
            sim = _cosine(a.tf, b.tf, idf)
            if sim >= MIN_SIM:
                pairs.append((a, b, sim, sorted(shared)))
    pairs.sort(key=lambda p: (-p[2], p[0].doc_id, p[0].frag.start, p[1].doc_id, p[1].frag.start))
    used: Counter = Counter()
    out = []
    for p in pairs:
        if len(out) >= max_pairs:
            break
        ka, kb = p[0].frag.frag_id, p[1].frag.frag_id
        if used[ka] >= PER_STATEMENT or used[kb] >= PER_STATEMENT:
            continue
        used[ka] += 1
        used[kb] += 1
        out.append(p)
    return out


def _literal(quote: str, st: Statement) -> bool:
    q = (quote or "").strip().strip("«»\"")
    if len(q) < 5:
        return False
    return q in st.text or (bool(st.context) and q in st.context)


def pair_payload(a: Statement, b: Statement, docs: dict) -> dict:
    def side(s: Statement) -> dict:
        d = docs[s.doc_id]
        return {"doc": f"{d.title}", "clause": s.frag.clause, "text": s.text, "context": s.context[:600],
                "modality": MODALITY_LABEL.get(s.modality, "") if s.kind == "modality" else "определение термина"}
    return {"kind": a.kind, "a": side(a), "b": side(b)}


def _claim_for(st: Statement, new_id) -> Claim:
    """Утверждение для места без модального утверждения правил (например, разрешение внутри числового пункта)."""
    if st.claim is not None:
        return st.claim
    from .ingest import location_label
    fr = st.frag
    mm = _modality_match(st.text)
    yn = YESNO_RE.match(st.text)
    vs, ve = (yn.start("val"), yn.end("val")) if yn else ((mm.start(), mm.end()) if mm else (0, 0))
    words = _lemmas(st.text)
    name = st.text[:80].strip()
    c = Claim(claim_id=new_id(), doc_id=st.doc_id, frag_id=fr.frag_id, kind="modality", location=location_label(fr),
              clause=fr.clause, line_no=fr.line_no, quote=fr.text, quote_start=fr.start, quote_end=fr.end,
              context=fr.paragraph, section=fr.section, attribute="модальность требования", entity=name, name=name,
              key_attr="требование", key_entity=sorted(set(words)), value_raw=st.text[vs:ve].strip(),
              value_start=fr.start + vs, value_end=fr.start + ve, num_start=fr.start + vs, num_end=fr.start + ve,
              modality=st.modality, value_type="enum", dim="enum", value_display=MODALITY_LABEL[st.modality],
              source="rules", confidence=0.8)
    st.claim = c
    return c


def run_pair_checks(stmts_pairs: list[tuple], docs: dict, checker, workers: int = 4) -> list[dict]:
    """Вызвать checker(payload) для каждой пары. Возвращает проверенные ответы (по одному на пару)."""
    def one(p):
        a, b, sim, shared = p
        try:
            r = checker(pair_payload(a, b, docs))
        except Exception as e:  # noqa: BLE001 — вспомогательный сигнал не должен ломать анализ
            r = {"error": str(e)[:200]}
        r = r if isinstance(r, dict) else {"error": "пустой ответ"}
        verdict = str(r.get("contradiction", "")).strip().lower()
        verdict = {"true": "yes", "да": "yes", "false": "no", "нет": "no"}.get(verdict, verdict)
        if verdict not in ("yes", "no", "unclear"):
            verdict = "unclear" if not r.get("error") else "error"
        qa, qb = str(r.get("quote_a", "")).strip().strip("«»\""), str(r.get("quote_b", "")).strip().strip("«»\"")
        ok = _literal(qa, a) and _literal(qb, b)
        if not ok and verdict == "yes" and _literal(qa, b) and _literal(qb, a):
            qa, qb, ok = qb, qa, True   # модель перепутала стороны — цитаты всё равно буквальные
        return {"a": a, "b": b, "sim": round(sim, 3), "shared": shared, "verdict": verdict,
                "kind": str(r.get("kind", ""))[:40], "reason": str(r.get("reason", ""))[:400],
                "quote_a": qa, "quote_b": qb, "quotes_ok": ok, "error": r.get("error", "")}
    if workers == 1 or not stmts_pairs:
        return [one(pair) for pair in stmts_pairs]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        return list(ex.map(one, stmts_pairs))


def accepted(res: dict) -> bool:
    """Правило: находка — только при ответе «yes» и буквальных цитатах обеих сторон."""
    return res["verdict"] == "yes" and res["quotes_ok"]


def findings(checked: list[dict], docs: dict, mk_conflict, pair_rule, new_id) -> tuple[list[tuple], list[Claim]]:
    """Находки по проверенным парам: [(conflict, claim_a, claim_b)], новые утверждения.
    mk_conflict / pair_rule — из detect / rules (решение — правилами); new_id() — следующий код утверждения."""
    out, new_claims = [], []
    for r in checked:
        if not accepted(r):
            continue
        a, b = r["a"], r["b"]
        had_a, had_b = a.claim is not None, b.claim is not None
        ca, cb = _claim_for(a, new_id), _claim_for(b, new_id)
        for c, had in ((ca, had_a), (cb, had_b)):
            if not had and c not in new_claims:
                new_claims.append(c)
        ctype = "terminology" if a.kind == "term" else "modality"
        group = "Термины и определения" if ctype == "terminology" else "Модальность требований"
        rule, winner, expl = pair_rule(ca, cb, docs, None)
        reason = r["reason"].rstrip(".")
        lead = (f"Вспомогательная проверка пары LLM (правила эти места не связали: объект назван по-разному). "
                f"Довод модели: {reason}. Цитаты сверены с текстом: A — «{r['quote_a']}», B — «{r['quote_b']}». "
                f"Это сигнал, а не вердикт: нужно подтверждение эксперта. ")
        mp = (ca.modality, cb.modality) if ctype == "modality" else None
        cf = mk_conflict(ca, cb, ctype, group, docs, rule=rule, winner=winner, explanation=expl,
                         modality_pair=mp, note=f"сходство пары {r['sim']:.2f}; общие слова: {', '.join(r['shared'][:8])}")
        cf["explanation"] = lead + cf["explanation"]
        cf["llm_reason"] = r["reason"]
        cf["llm_quotes"] = [r["quote_a"], r["quote_b"]]
        cf["source"] = SOURCE
        cf["needs_confirmation"] = True
        cf["llm_kind"] = r["kind"]
        cf["confidence"] = round(min(PAIR_CONF_CAP, cf["confidence"] * 0.7), 2)
        if cf["severity"] == "critical":
            cf["severity"] = "high"
        if cf["proposal"]:
            cf["proposal"] = "Подтвердить экспертом: " + cf["proposal"][0].lower() + cf["proposal"][1:]
        out.append((cf, ca, cb))
    return out, new_claims


def summary(checked: list[dict]) -> list[dict]:
    """Журнал проверок для отчёта о запуске (все кандидаты, включая отклонённые)."""
    rows = []
    for r in checked:
        a, b = r["a"], r["b"]
        rows.append({"a": f"{a.doc_id} {a.frag.clause} стр. {a.frag.line_no}", "b": f"{b.doc_id} {b.frag.clause} стр. {b.frag.line_no}",
                     "sim": r["sim"], "verdict": r["verdict"], "quotes_ok": r["quotes_ok"], "kind": r["kind"],
                     "reason": r["reason"][:200], "error": r["error"], "finding": accepted(r)})
    return rows
