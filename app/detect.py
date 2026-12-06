"""Этапы 1–3: каталог показателей, сбор упоминаний, поиск смысловых коллизий, ранжирование.

Решение «коллизия / согласовано / совместимо при разных условиях» и выбор приоритетного значения
принимаются здесь правилами. LLM (если подключена) даёт только вспомогательный сигнал для терминов.
"""
from __future__ import annotations

from functools import lru_cache

import itertools
import math
import re
from collections import defaultdict

from . import nlp, units
from .extract import LIGHT_NOUNS, MODALITY_LABEL, Claim
from .rules import (GROUP_WEIGHT, RULE_LABEL, SEV_LABEL, SEV_ORDER, SEV_WEIGHT, pair_rule, severity)

TIME_DIMS = {"calendar", "duration", "flight_hours", "cycles"}
COMPARE_DIM = {"flight_hours": "duration"}

TYPE_LABEL = {
    "enum": "Списковое значение", "numeric": "Числовое значение", "unit": "Единицы измерения", "date_term": "Даты и сроки",
    "terminology": "Терминология", "revision": "Ссылка на редакцию", "modality": "Логика требований",
    "internal": "Внутреннее противоречие документа", "revision_superseded": "Смена редакции (значение изменено)",
    "supersession": "Отмена / дополнение документа",
}

INFO_TYPES = {"revision_superseded", "supersession"}

MODALITY_CONFLICTS = {frozenset({"must", "may_not"}), frozenset({"must", "prohibited"}),
                      frozenset({"prohibited", "may"}), frozenset({"prohibited", "may_not"})}


def group_of(c: Claim) -> str:
    if c.catalog_group:
        return c.catalog_group
    if c.kind == "term":
        return "Термины и определения"
    if c.kind == "reference":
        return "Ссылки на редакции"
    if c.kind == "modality":
        return "Модальность требований"
    a = c.key_attr
    if a in ("ресурс", "наработка"):
        return "Ресурс и наработка"
    if a in ("периодичность", "срок", "время", "продолжительность") or c.dim in ("calendar",):
        return "Сроки и интервалы"
    if c.dim == "mass" or a == "масса":
        return "Масса"
    if c.dim == "length" or a in ("допуск", "зазор", "люфт", "биение", "натяг", "размер", "диаметр", "толщина", "ход"):
        return "Допуски и размеры"
    if c.dim == "pressure":
        return "Давление"
    if c.dim == "temperature":
        return "Температура"
    if c.dim in ("torque", "force"):
        return "Моменты и усилия"
    if c.dim in TIME_DIMS:
        return "Сроки и интервалы"
    return "Прочие параметры"


# ------------------------------------------------------------------ этап 1: каталог показателей


def _attr_canon(c: Claim) -> str:
    """«время уборки шасси» = «продолжительность уборки шасси» (длительность в секундах/минутах)."""
    if c.key_attr == "продолжительность" and c.dim == "duration":
        return "время"
    return c.key_attr


def _ontology_identity(c: Claim):
    if c.kind not in ("numeric", "enum") or not c.ontology_object or not c.key_ids:
        return None
    return (c.kind, _attr_canon(c), c.ontology_object, c.key_ids, tuple(sorted(c.quals)), c.forbid)


def _ontology_equivalent(a: Claim, b: Claim) -> bool:
    identity = _ontology_identity(a)
    if identity is None or identity != _ontology_identity(b):
        return False
    from .ontology import OBJECTS
    from .english import comparison_entity
    # A class and code may bridge "shock absorber / амортизатор", but never erase
    # extra object roles such as inlet/outlet, left/right, backup/main.
    class_words = set()
    for term in OBJECTS[a.ontology_object][1]:
        class_words.update(nlp.content_lemmas(term))
    def residual(claim):
        keys = comparison_entity(claim) - class_words - set(claim.quals)
        return {key for key in keys if re.sub(r"[^\w]", "", key.casefold()) != claim.key_ids}
    return residual(a) == residual(b)


def _same_indicator(a: Claim, b: Claim) -> bool:
    if a.kind != b.kind:
        return False
    if a.kind in ("numeric", "enum", "modality") and a.ontology_system and b.ontology_system and a.ontology_system != b.ontology_system:
        return False
    if a.kind in ("numeric", "enum", "modality") and a.ontology_object and b.ontology_object and a.ontology_object != b.ontology_object:
        return False
    if a.kind in ("numeric", "enum", "modality") and a.key_ids and b.key_ids and a.key_ids != b.key_ids:
        return False
    if _ontology_identity(a) is not None and _ontology_identity(a) == _ontology_identity(b):
        return _ontology_equivalent(a, b)
    if a.catalog_key and b.catalog_key:
        return a.catalog_key == b.catalog_key
    if a.kind == "reference":
        return a.key_entity == b.key_entity
    if a.kind == "term":
        ta, tb = set(a.key_entity), set(b.key_entity)
        small, big = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
        # «время защитного действия (переносного) дымозащитного капюшона» — одно лишнее уточняющее слово
        return ta == tb or (len(small) >= 3 and small <= big and len(big - small) <= 1
                           and all(nlp.morph().parse(word)[0].tag.POS in ("ADJF", "PRTF") for word in big - small))
    from .english import is_english, comparison_attribute, comparison_entity
    bilingual = is_english(a.quote) or is_english(b.quote)
    attr_a,attr_b = (comparison_attribute(a),comparison_attribute(b)) if bilingual else (_attr_canon(a),_attr_canon(b))
    if attr_a != attr_b:
        return False
    ea, eb = (comparison_entity(a),comparison_entity(b)) if bilingual else (set(a.key_entity),set(b.key_entity))
    if a.key_ids and b.key_ids and a.key_ids != b.key_ids:
        return False   # разные обозначения изделий (подшипник 6-3056204 и 6-3056204У — разные объекты)
    if not ea or not eb:
        return False   # объект не распознан — не объединяем
    if a.kind == "numeric" and set(a.quals) != set(b.quals):
        return False   # «рабочее давление» и «давление», «предельный люфт» и «люфт» — разные показатели
    if a.kind == "numeric" and a.forbid != b.forbid:
        return False   # «включать при +5 °C и ниже» / «при температуре выше +10 °C включение запрещается» — разные границы
    if a.doc_id == b.doc_id and a.kind == "numeric":
        # внутри документа — только при явном параметре, разных фрагментах и совпадении объекта
        # (допускается одно лишнее слово: «циклов торможения при испытаниях» / «циклов торможения»)
        # A named bilingual counterpart can corroborate a dimension-derived attribute only
        # when the object code AND canonical object agree. Internal findings still require an expert.
        named = a.attr_known and b.attr_known
        if bilingual and a.key_ids and a.key_ids == b.key_ids and ea == eb:
            named = named or a.attr_known or b.attr_known
        if not named or a.frag_id == b.frag_id or a.multi or b.multi:
            return False
        if ea == eb:
            return len(ea) >= 1
        small, big = (ea, eb) if len(ea) <= len(eb) else (eb, ea)
        return small <= big and len(big - small) <= 1 and len(small) >= 1
    if ea == eb:
        return True
    small, big = (ea, eb) if len(ea) <= len(eb) else (eb, ea)
    if a.kind == "modality":
        # Буксировка с включённым стояночным тормозом — частный случай
        # буксировки с заторможенными колёсами. Синоним относится только
        # к состоянию торможения, а не к произвольным операциям с тормозами.
        if _braked_towing(a) and _braked_towing(b):
            return True
        return modality_similar(a, b)
    if small <= big and len(small) >= 2:
        return True
    if small <= big and len(big - small) <= 1 and a.attr_known and b.attr_known and not (a.key_ids or b.key_ids):
        return True   # «расход масла» / «расход масла двигателем»
    if a.kind == "numeric" and a.wait and b.wait:
        # выдержка перед действием после события: показатель задают действие и событие вместе
        # («повторный запуск ВСУ после трёх неудачных попыток» / «следующая попытка, если запуск не состоялся после трёх попыток»)
        xa, xb = ea | set(a.condition_key), eb | set(b.condition_key)
        if len(xa & xb) >= 3 and len(xa & xb) >= 0.6 * min(len(xa), len(xb)):
            return True
    common = ea & eb
    if any(_is_state(x) for x in ea - eb) and any(_is_state(x) for x in eb - ea):
        return False   # «гидроаккумулятор основной гидросистемы» / «гидроаккумулятор аварийного торможения» — разные объекты
    if a.kind == "numeric" and a.head and a.head == b.head and not (a.key_ids or b.key_ids):
        # одно главное слово («выступ штифта» / «выступ штифта индикатора износа»): объект меньшего упоминания без
        # оценочных определений («допустимый», «остаточный») целиком входит в объект большего
        core = lambda e: {x for x in e if x not in _QUAL_LEMMAS}  # noqa: E731
        cs, cb = (core(ea), eb) if len(core(ea)) <= len(core(eb)) else (core(eb), ea)
        if len(cs) >= 2 and cs <= cb:
            return True
    if a.attr_known and b.attr_known and len(common) >= 3 and len(common) / len(small) >= 0.6 \
            and not (a.key_ids and b.key_ids and a.key_ids != b.key_ids):
        return True   # «время от появления дыма до выдачи сигнала «ДЫМ»» / «время от подачи аэрозоля до появления сигнала «ДЫМ»»
    return nlp.jaccard(ea, eb) >= 0.6


from .extract import GENERIC_COND, LIMIT_MAX, LIMIT_MIN, QUALIFIERS  # noqa: E402

_QUAL_LEMMAS = QUALIFIERS | LIMIT_MAX | LIMIT_MIN | {"фактический"}


def _stem(lemma: str) -> str:
    return lemma[:5] if len(lemma) > 5 else lemma


def modality_similar(a: Claim, b: Claim) -> bool:
    """Два требования с модальностью говорят об одном действии: совпадает главное слово (действие или
    объект: «эксплуатация», «полёт», «контровка»), есть ещё общие значимые слова, и общие слова составляют
    не меньше трети более короткого требования."""
    ea, eb = set(a.key_entity), set(b.key_entity)
    common = ea & eb
    sa, sb = {_stem(x) for x in ea}, {_stem(x) for x in eb}
    if not a.head or not b.head or _stem(a.head[0]) != _stem(b.head[0]):
        return False   # главное слово (действие / предмет) одно и то же: «пломба» / «пломбирование», «полёты» / «выполнение полёта»
    common = sa & sb
    light = {_stem(x) for x in LIGHT_NOUNS}
    if min(len(sa - light), len(sb - light)) <= 1 and common - light:
        return True    # короткая строка таблицы: «Наличие пломбы | не контролируется» / «Пломба на рукоятке | обязательна»
    return len(common) >= 2 and len(common) / max(1, min(len(ea), len(eb))) >= 0.34


def build_catalog(claims: list[Claim], docs: dict) -> list[dict]:
    parent = list(range(len(claims)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    root_systems = [{c.ontology_system} if c.kind in ("numeric", "enum", "modality") and c.ontology_system else set() for c in claims]
    root_objects = [{c.ontology_object} if c.kind in ("numeric", "enum", "modality") and c.ontology_object else set() for c in claims]
    root_keys = [{c.catalog_key} if c.catalog_key else set() for c in claims]
    for i, j in itertools.combinations(range(len(claims)), 2):
        if _same_indicator(claims[i], claims[j]):
            a, b = find(i), find(j)
            keys = root_keys[a] | root_keys[b]
            if len(root_systems[a] | root_systems[b]) > 1 or len(root_objects[a] | root_objects[b]) > 1:
                continue
            if len(keys) > 1 and not _ontology_equivalent(claims[i], claims[j]):
                continue  # a rule-only bridge must not merge different catalog indicators
            parent[a] = b
            root_keys[b] = keys
            root_systems[b] |= root_systems[a]
            root_objects[b] |= root_objects[a]
    groups: dict[int, list[Claim]] = defaultdict(list)
    for i, c in enumerate(claims):
        groups[find(i)].append(c)

    inds = []
    for members in groups.values():
        members.sort(key=lambda c: (docs[c.doc_id].priority_level, not c.in_force, c.doc_id, c.line_no))
        head = members[0]
        names = []
        for c in members:
            if c.name and c.name not in names:
                names.append(c.name)
        dims = sorted({c.dim for c in members})
        main_dim = max(dims, key=lambda d: sum(1 for c in members if c.dim == d))
        vt = sorted({c.value_type for c in members})
        inds.append({
            "indicator_id": "", "name": head.name, "aliases": names[1:], "attribute": head.key_attr if head.kind == "numeric" else head.attribute,
            "entity": head.entity, "kind": head.kind, "group": group_of(head),
            "unit": units.BASE.get(main_dim, "") if head.kind == "numeric" else ("перечисление" if head.kind in ("modality", "enum") else ""),
            "dim": main_dim, "dim_label": units.DIM_LABEL.get(main_dim, main_dim), "dims": dims,
            "value_type": vt[0] if len(vt) == 1 else "/".join(vt),
            "enum_values": ["обязательно", "допускается", "запрещено", "допускается не выполнять"] if head.kind == "modality" else sorted({c.value_raw for c in members}) if head.kind == "enum" else [],
            "docs": sorted({c.doc_id for c in members}),
            "claims": [c.claim_id for c in members],
            "_members": members,
        })
    inds.sort(key=lambda d: (d["group"], d["name"].lower()))
    for n, ind in enumerate(inds, 1):
        ind["indicator_id"] = f"IND-{n:03d}"
        for c in ind["_members"]:
            c.indicator_id = ind["indicator_id"]
    return inds


# ------------------------------------------------------------------ этап 2: сравнение упоминаний

COND_PREPS = {"после", "перед", "до", "при", "в", "во", "течение", "время", "момент"}


def condition_relation(a: Claim, b: Claim) -> str:
    """same | specific (одно общее, другое частное) | different"""
    if a.modification and b.modification and a.modification != b.modification:
        return "different"
    from .english import is_english, condition_phases
    if is_english(a.quote) or is_english(b.quote):
        pa,pb = condition_phases(a),condition_phases(b)
        if any(pa[event] != pb[event] for event in pa.keys() & pb.keys()):
            return "different"
    ka, kb = set(a.condition_key), set(b.condition_key)
    if not ka and not kb:
        return "same"
    # условие-контекст документа («при запуске» в инструкции по запуску) сравниваем с явным условием другого
    ka = ka or set(a.cond_ctx)
    kb = kb or set(b.cond_ctx)
    if not ka or not kb:
        # условие уже подразумевается формулировкой другого места («время прогрева после подачи питания» /
        # «подать питание и выдержать время прогрева — 30 с») — это не частный случай
        cond, other = (ka, b) if ka else (kb, a)
        stem = lambda w: w[:4] if len(w) > 4 else w  # noqa: E731  «подача питания» ~ «подать питание»
        if other.doc_subject and cond - GENERIC_COND and cond - GENERIC_COND <= set(other.doc_subject):
            return "same"   # «тонкость фильтрации при заправке» / документ целиком о заправке («Регламент заправки ВС»)
        if cond <= set(nlp.content_lemmas(other.quote)) or (
                a.doc_id == b.doc_id and {stem(w) for w in cond - COND_PREPS}
                <= {stem(w) for w in nlp.content_lemmas(other.quote)}):
            return "same"
        return "specific"
    if ka <= kb or kb <= ka or nlp.jaccard(ka, kb) >= 0.6:
        return "same"
    ua, ub = _unmatched_parts(a, b), _unmatched_parts(b, a)
    if ua is not None and ub is not None and not (ua and ub):
        return "same" if not ua and not ub else "specific"
    return "different"


def _part_match(p: set, q: set) -> bool:
    return bool(p and q) and (p <= q or q <= p or len(p & q) >= max(2, 0.6 * min(len(p), len(q))))


def _unmatched_parts(a: Claim, b: Claim):
    """Условия a, которых нет среди условий b (по отдельным оборотам: «после прерванного взлёта» совпадает с
    «после прерванного взлёта с применением максимального торможения»). None — условия не разобраны по оборотам."""
    if not a.cond_parts or not b.cond_parts:
        return None
    return [p for p in a.cond_parts if not any(_part_match(set(p), set(q)) for q in b.cond_parts)]


def _more_specific(a: Claim, b: Claim) -> Claim:
    """Какое из двух упоминаний несёт дополнительное условие (частный случай)."""
    if a.condition_key and not b.condition_key:
        return a
    if b.condition_key and not a.condition_key:
        return b
    ua, ub = _unmatched_parts(a, b), _unmatched_parts(b, a)
    if ua is not None and ub is not None:
        if ua and not ub:
            return a
        if ub and not ua:
            return b
    return a if len(a.condition_key) >= len(b.condition_key) else b


def _close(x: float, y: float) -> bool:
    if math.isinf(x) or math.isinf(y):
        return x == y
    return units.same_value(x, y)


def _rounded_conversion(a: Claim, b: Claim) -> bool:
    if getattr(a, "value_num", None) is None or getattr(b, "value_num", None) is None:
        return False
    if units.same_value(a.value_num, b.value_num):
        return False
    for source, other in ((a, b), (b, a)):
        # Только явно десятичная запись, а не догадка о точности целого числа.
        text = source.value_raw
        m = re.search(r"(?<!\d)(\d+[.,](\d+))(?!\d)", text)
        if not m:
            continue
        unit, _ = units.match_unit(source.unit_raw)
        if unit is None or source.num_raw is None:
            continue
        half = 0.5 * 10 ** -len(m.group(2))
        low, high = sorted((units.to_base(source.num_raw - half, unit), units.to_base(source.num_raw + half, unit)))
        if low < other.value_num < high:
            return True
    return False


def compare_numeric(a: Claim, b: Claim) -> tuple[str, str]:
    """Сравнить два числовых утверждения. → (verdict, note); verdict ∈ equal | compatible | conflict."""
    # Явное округление при записи в других единицах не является техническим допуском.
    # Сравниваем с половиной последнего десятичного разряда исходной записи.
    if a.bound == b.bound == "eq" and a.unit_key != b.unit_key and _rounded_conversion(a, b):
        return "compatible", ("значения совместимы с точностью десятичной записи после перевода единиц; "
                              "это округлённый эквивалент, а не точное равенство и не технический допуск")
    # Строгие границы сравниваются без допуска.
    if any(getattr(c, k, False) for c in (a,b) for k in ('lo_open','hi_open')):
        lo,hi=max(a.lo,b.lo),min(a.hi,b.hi)
        low_open=(a.lo == lo and a.lo_open) or (b.lo == lo and b.lo_open)
        high_open=(a.hi == hi and a.hi_open) or (b.hi == hi and b.hi_open)
        if lo > hi or (lo == hi and (low_open or high_open)):
            return "conflict", "строгая граница исключает значение другого документа"
        if a.lo == b.lo and a.hi == b.hi and a.lo_open == b.lo_open and a.hi_open == b.hi_open:
            return "equal", "ограничения совпадают"
        if a.bound == b.bound:
            return "conflict", "границы ограничений различаются"
        return "compatible", "значение укладывается в ограничение другого документа"
    if a.bound == b.bound or {a.bound, b.bound} <= {"eq"}:
        if _close(a.lo, b.lo) and _close(a.hi, b.hi):
            conv = " (совпадает после приведения единиц)" if a.unit_key != b.unit_key else ""
            return "equal", "значения совпадают" + conv
        return "conflict", ""
    # разные виды ограничений: «не более 24 мес.» и «12 мес.» — совместимы, если интервалы пересекаются
    lo, hi = max(a.lo, b.lo), min(a.hi, b.hi)
    if lo <= hi or _close(lo, hi):
        return "compatible", "значение укладывается в ограничение другого документа"
    return "conflict", ""


def rel_diff(a: Claim, b: Claim) -> float:
    x, y = a.value_num, b.value_num
    if x is None or y is None:
        return 0.0
    if a.dim == "temperature":
        x, y = x + 273.15, y + 273.15
    m = max(abs(x), abs(y))
    return abs(x - y) / m if m else 0.0


def _ctype(a: Claim, b: Claim) -> str:
    if a.doc_id == b.doc_id:
        return "internal"
    if a.kind == "enum":
        return "enum"
    if a.kind == "modality":
        return "modality"
    if a.kind == "term":
        return "terminology"
    if a.kind == "reference":
        return "revision"
    num_a = a.num_raw if a.num_raw is not None else units.parse_number(a.value_raw and _num_text(a) or "0")
    num_b = b.num_raw if b.num_raw is not None else units.parse_number(b.value_raw and _num_text(b) or "0")
    term = (_is_term(a) or _is_term(b)) and a.dim in TIME_DIMS and b.dim in TIME_DIMS
    if a.unit_key != b.unit_key and (not term or abs(num_a - num_b) < 1e-9):
        return "unit"
    if term:
        return "date_term"
    return "numeric"


TERM_ATTRS = {"периодичность", "срок", "ресурс", "наработка"}


def _is_term(c: Claim) -> bool:
    """«Даты и сроки» — срок, периодичность, ресурс во времени: календарь или часы наработки («12 мес.»,
    «каждые 500 ч»). Длительность процесса («время уборки — 12 с», «подача кислорода — 15 мин») — это
    измеряемая величина, а счёт циклов / посадок — количество, а не время: оба сравниваются как числовые."""
    if c.dim == "calendar":
        return True
    return c.dim in ("duration", "flight_hours") and (c.key_attr in TERM_ATTRS or c.wait or bool(
        re.search(r"не\s+(?:ранее|позднее)\s+(?:чем\s+)?через", c.quote, re.I)))


def _num_text(c: Claim) -> str:
    import re
    m = re.search(r"\d[\d\s ]*(?:[.,]\d+)?", c.value_raw)
    return m.group(0).strip() if m else "0"


def analyze(claims: list[Claim], docs: dict, registry: dict, term_checker=None, pair_checker=None, pair_workers=4) -> dict:
    """Построить каталог и все коллизии. term_checker(a_def, b_def) -> (bool conflict, str note) | None;
    pair_checker(payload) -> dict — вспомогательная проверка пар LLM (app/pairs.py), None — этап выключен."""
    indicators = build_catalog(claims, docs)
    by_id = {c.claim_id: c for c in claims}
    conflicts: list[dict] = []
    compatibles: list[dict] = []
    consistent: list[dict] = []
    registry_claims: list[Claim] = []

    for ind in indicators:
        members: list[Claim] = ind["_members"]
        active = [c for c in members if c.in_force]
        group = ind["group"]

        # --- смена редакции: значения из заменённой редакции против действующей
        for old in [c for c in members if not c.in_force]:
            succ = docs[old.doc_id].superseded_by
            for new in [c for c in active if c.doc_id == succ]:
                if old.kind == "modality" and new.kind == "modality" and _same_indicator(old, new) \
                        and old.modality != new.modality and condition_relation(old, new) == "same" \
                        and (frozenset({old.modality, new.modality}) in MODALITY_CONFLICTS or STRICT & {old.modality, new.modality}):
                    conflicts.append(_mk_conflict(old, new, "revision_superseded", group, docs, rule="valid_revision",
                                                  winner=new, modality_pair=(old.modality, new.modality),
                                                  explanation=(f"{old.doc_id} заменён редакцией {new.doc_id} "
                                                  f"({docs[old.doc_id].force_note}). Требование изменено: «{MODALITY_LABEL[old.modality]}» → "
                                                  f"«{MODALITY_LABEL[new.modality]}». Применяется действующая редакция; документы, "
                                                  f"ссылающиеся на прежнюю, следует сверить.")))
                    continue
                if old.kind == "numeric" and new.kind == "numeric" and COMPARE_DIM.get(old.dim, old.dim) == COMPARE_DIM.get(new.dim, new.dim):
                    v, _ = compare_numeric(old, new)
                    if v == "conflict":
                        conflicts.append(_mk_conflict(old, new, "revision_superseded", group, docs, rule="valid_revision",
                                                      winner=new, explanation=(f"{old.doc_id} заменён редакцией {new.doc_id} "
                                                      f"({docs[old.doc_id].force_note}). Значение изменено: «{old.value_raw}» → «{new.value_raw}». "
                                                      f"Применяется действующая редакция; ссылки других документов следует сверить."),
                                                      rd=rel_diff(old, new)))

        if ind["kind"] == "reference":
            historical_cancellations = [
                c for c in members if not c.in_force and c.condition_key[:2] == ["__link__", "cancels"]
                and docs[c.condition_key[2]].cancellation_fragment == c.frag_id
            ]
            for c in active + historical_cancellations:
                if "__link__" in c.condition_key:
                    lf = _link_finding(c, docs, group)
                    if lf:
                        conflicts.append(lf)
                        hid = lf["claim_b"]
                        if hid and not any(r.claim_id == hid for r in registry_claims):
                            registry_claims.append(_doc_header_claim(docs[c.condition_key[2]], c))
                    continue
                if "__supersession__" in c.condition_key:
                    compatibles.append(_mk_note(c, None, ind, "Упоминание прежней редакции в контексте её замены — не является ссылкой на отменённую редакцию"))
                    continue
                info = registry.get(c.key_entity[0]) if c.key_entity else None
                if info and info.get("cancelled_by") and not c.ref_rev and c.doc_id != info["cancelled_by"]:
                    canc = docs.get(info["cancelled_by"])
                    rclaim = _cancel_claim(info, canc, c)
                    if rclaim and not any(r.claim_id == rclaim.claim_id for r in registry_claims):
                        registry_claims.append(rclaim)
                    conflicts.append(_mk_conflict(
                        c, rclaim, "revision", group, docs, rule="valid_revision", winner=rclaim,
                        explanation=(f"{c.doc_id} ({c.location}) ссылается на {info['code']}, который отменён документом "
                                     f"{canc.doc_id if canc else info['cancelled_by']}"
                                     + (f" ({rclaim.location}: «{rclaim.quote.strip()}»)" if rclaim else "") + "."),
                        sev_override="high",
                        info_proposal=(f"Заменить ссылку на {info['code']} ссылкой на действующий документ "
                                       f"{canc.doc_code if canc and canc.doc_code else info['cancelled_by']}; "
                                       f"проверить, что требования ссылки соответствуют новому документу.")))
                    continue
                if not info or not info.get("current") or c.ref_rev == info["current"]:
                    continue
                cur = info["current"]
                cur_doc_id = info["revisions"][cur].get("doc_id")
                rclaim = _registry_claim(info, cur, docs.get(cur_doc_id), c)
                if rclaim:
                    registry_claims.append(rclaim)
                status = info["revisions"].get(c.ref_rev, {}).get("status", "не найдена в реестре")
                conflicts.append(_mk_conflict(c, rclaim, "revision", group, docs, rule="valid_revision", winner=rclaim,
                                              explanation=(f"Ссылка на {info['code']} ред. {c.ref_rev} (статус в реестре версий: {status}); "
                                                           f"на дату анализа действует ред. {cur}"
                                                           + (f" ({cur_doc_id})." if cur_doc_id else ".")),
                                              proposal_value=_ref_text(c, cur)))
            continue

        # --- попарное сравнение действующих упоминаний
        support: dict[str, set] = defaultdict(set)
        pairs = []
        for a, b in itertools.combinations(active, 2):
            if a.kind != b.kind:
                continue
            if a.kind in ("numeric", "modality") and not _same_indicator(a, b):
                continue   # в показатель попали через цепочку похожих упоминаний — напрямую не сравниваем
            if bool(a.modification) != bool(b.modification):
                conflicts.append(_mk_conflict(a, b, "date_term", ind["group"], docs,
                    "expert_required", None, "Не указана модификация одного из объектов: уточните применимость."))
                continue
            if a.kind == "numeric" and COMPARE_DIM.get(a.dim, a.dim) != COMPARE_DIM.get(b.dim, b.dim):
                compatibles.append(_mk_note(a, b, ind, f"Разные основания показателя ({units.DIM_LABEL.get(a.dim)} / {units.DIM_LABEL.get(b.dim)}) — "
                                                       f"сравнение невозможно без правила «что наступит раньше»", "different_basis"))
                continue
            if not a.scope_known or not b.scope_known:
                conflicts.append(_mk_conflict(a, b, _ctype(a, b), ind["group"], docs,
                    "expert_required", None, "Область применения не установлена; требуется проверка эксперта."))
                continue
            rel = condition_relation(a, b)
            verdict, note = _compare(a, b, term_checker)
            if verdict == "conflict" and a.kind == "modality" and _braked_towing(a) and _braked_towing(b):
                if rel == "different":
                    compatibles.append(_mk_note(a, b, ind, "Разные условия буксировки: "
                                                f"«{a.condition}» / «{b.condition}».", "specific_scope"))
                else:
                    conflicts.append(_mk_conflict(a, b, "modality", group, docs, "expert_required", None,
                        "Уточните, совпадают ли состояние торможения и остальные условия буксировки. "
                        "Приоритет документа не подтверждает применимость запрета к этой операции.",
                        modality_pair=(a.modality, b.modality)))
                continue
            if verdict == "conflict" and a.kind == "numeric" and _nested_stricter(a, b, docs):
                verdict, note = "compatible", "диапазон документа нижнего уровня целиком внутри диапазона документа верхнего уровня (более строгий допуск)"
            if verdict == "conflict" and a.kind == "numeric" and rel == "same" and a.doc_id != b.doc_id \
                    and docs[a.doc_id].priority_level != docs[b.doc_id].priority_level and a.bound != "eq" and b.bound != "eq":
                lo_c, hi_c = (a, b) if docs[a.doc_id].priority_level > docs[b.doc_id].priority_level else (b, a)
                if _stricter_or_equal(lo_c, hi_c):
                    verdict, note = "compatible", (f"требование {lo_c.doc_id} строже требования {hi_c.doc_id} и укладывается в него "
                                                   f"(документ нижнего уровня может ужесточать, но не ослаблять)")
            if verdict in ("equal", "compatible"):
                if a.doc_id != b.doc_id:
                    support[a.claim_id].add(b.doc_id)
                    support[b.claim_id].add(a.doc_id)
                rule = "equal_values" if verdict == "equal" else "compatible_limits" if a.kind == "numeric" else "compatible_modalities"
                (consistent if verdict == "equal" else compatibles).append(_mk_note(a, b, ind, note, rule))
                continue
            if rel != "same" and a.kind == "modality" and _relaxes_higher(a, b, docs) and (
                    rel == "specific" or _cond_covered(a, b)):
                # частное разрешение в документе более низкого уровня не может ослаблять запрет/обязанность
                # документа более высокого уровня — это коллизия, а не исключение
                pairs.append((a, b, (note + "; " if note else "") + "частное исключение установлено документом более "
                              "низкого уровня и ослабляет требование документа более высокого уровня"))
                continue
            if rel == "specific" and a.doc_id == b.doc_id and docs[a.doc_id].doc_type == "report":
                pairs.append((a, b, note))   # отчёт об одном испытании: текст и сводная таблица описывают одно измерение
                continue
            if rel == "specific" and a.kind == "numeric" and a.doc_id != b.doc_id \
                    and docs[a.doc_id].priority_level != docs[b.doc_id].priority_level:
                lo_c, hi_c = (a, b) if docs[a.doc_id].priority_level > docs[b.doc_id].priority_level else (b, a)
                spec = _more_specific(a, b)
                gen = b if spec is a else a
                # частное условие в документе нижнего уровня, ослабляющее общее требование верхнего; исключение,
                # которое установил сам документ верхнего уровня, — его область применения (совместимо)
                weaker = spec is lo_c and _less_strict(lo_c, hi_c)
                if weaker and not _delegated(spec, gen, docs):
                    # общее требование документа верхнего уровня действует и в частной области; нижестоящий документ
                    # не может ослаблять его без прямого разрешения (делегирования) в самом документе верхнего уровня
                    pairs.append((a, b, (note + "; " if note else "") + f"частное условие не снимает требование {hi_c.doc_id}: "
                                  f"значение {lo_c.doc_id} менее строгое, а {hi_c.doc_id} исключения не делает"))
                    continue
                if weaker:
                    compatibles.append(_mk_note(a, b, ind, f"Совместимо: {gen.doc_id} сам передаёт частный случай документу "
                                                           f"{spec.doc_id} («{spec.condition}») — частное требование действует "
                                                           f"в своей области применения.", rule="specific_scope"))
                    continue
            if rel != "same":
                why = ("частное требование действует в своей области применения" if rel == "specific"
                       else "разные условия применения")
                compatibles.append(_mk_note(a, b, ind, f"Совместимо, разные условия: {why}. "
                                                       f"«{a.condition or 'без условий'}» / «{b.condition or 'без условий'}»",
                                            rule="specific_scope"))
                continue
            pairs.append((a, b, note))

        ref_claim, ref_rule, ref_expl = _indicator_reference(active, docs, support)
        for a, b, note in pairs:
            ctype = _ctype(a, b)
            rule, winner, expl = None, None, ""
            if ref_claim is not None and ctype != "internal" and _ref_applies(ref_claim, a, b):
                agree_a = a is ref_claim or _agrees(a, ref_claim)
                agree_b = b is ref_claim or _agrees(b, ref_claim)
                if agree_a != agree_b:
                    winner = a if agree_a else b
                    r, w, e = pair_rule(a, b, docs, support)
                    rule, expl = (r, e) if w is winner else (ref_rule, ref_expl)
                    if ref_claim is not a and ref_claim is not b:
                        expl += (f" Значение {winner.doc_id} совпадает с опорным: {ref_claim.doc_id}, "
                                 f"{ref_claim.location}: «{ref_claim.value_raw}».")
            if rule is None:
                rule, winner, expl = pair_rule(a, b, docs, support)
            authority_dispute = []
            if rule == "hierarchy" and winner is not None and ref_claim is None:
                other = b if winner is a else a
                authority_dispute = [
                    peer for peer in active
                    if peer.doc_id not in {a.doc_id, b.doc_id}
                    and docs[peer.doc_id].priority_level == docs[winner.doc_id].priority_level
                    and condition_relation(peer, winner) == "same"
                    and _ref_applies(peer, a, b)
                    and _agrees(peer, other) and not _agrees(peer, winner)
                ]
                if authority_dispute:
                    authority = authority_dispute[0]
                    rule, winner = "expert_required", None
                    expl = (f"Источники одного приоритетного уровня расходятся: "
                            f"требование {authority.doc_id}, {authority.location}, подтверждает другую сторону пары. "
                            "Уточните применимый первоисточник.")
            mp = (a.modality, b.modality) if a.kind == "modality" else None
            value_from = None
            if (winner is not None and ref_claim is not None and ref_claim is not winner and a.kind == "numeric"
                    and compare_numeric(winner, ref_claim)[0] == "equal"):
                value_from = ref_claim
            conflicts.append(_mk_conflict(a, b, ctype, group, docs, rule=rule, winner=winner, explanation=expl,
                                          rd=rel_diff(a, b) if a.kind == "numeric" else None, modality_pair=mp, note=note,
                                          value_from=value_from))
            if ref_claim is not None and ref_claim not in (a, b) and _ref_applies(ref_claim, a, b):
                conflicts[-1]["supporting_claims"] = [ref_claim.claim_id]
            if rule == "expert_required":
                evidence = [candidate.claim_id for candidate in active if candidate.doc_id not in {a.doc_id, b.doc_id}
                            and any(candidate.doc_id in support.get(side.claim_id, set())
                                    and _agrees(candidate, side) for side in (a, b))]
                evidence.extend(peer.claim_id for peer in authority_dispute)
                conflicts[-1]["supporting_claims"] = sorted(set(conflicts[-1].get("supporting_claims", []) + evidence))

    _arithmetic_stage(claims, docs, indicators, conflicts, consistent)
    pair_claims = _semantic_stage(claims, docs, indicators, conflicts, compatibles, consistent)
    pair_claims += _exception_stage(claims + pair_claims, docs, indicators, compatibles)
    pair_claims += _citation_stage(docs, registry, indicators, conflicts, len(claims) + len(pair_claims))
    pair_log = []
    if pair_checker is not None:
        more, pair_log = _pair_stage(claims + pair_claims, docs, indicators, conflicts, compatibles + consistent, pair_checker, pair_workers)
        pair_claims += more

    # нумерация и ранжирование
    sev_sort = sorted(conflicts, key=lambda c: (-SEV_ORDER[c["severity"]], c["indicator_id"], c["claim_a"]))
    for n, c in enumerate(sev_sort, 1):
        c["conflict_id"] = f"CNF-{n:04d}"
    for n, c in enumerate(compatibles + consistent, 1):
        c["note_id"] = f"CMP-{n:04d}"
    rank_indicators(indicators, sev_sort)
    for ind in indicators:
        ind.pop("_members", None)
    return {"indicators": indicators, "conflicts": sev_sort, "compatible": compatibles, "consistent": consistent,
            "registry_claims": registry_claims, "pair_claims": pair_claims, "pair_checks": pair_log}


def _semantic_stage(claims, docs, indicators, conflicts, compatible, consistent):
    """Directed inclusions generate review cards, without globally merging objects."""
    from .semantic_rules import relation
    by_ind = {i["indicator_id"]: i for i in indicators}
    known = {frozenset((c["claim_a"], c.get("claim_b"))) for c in conflicts}
    added, headers = [], {}
    modalities = [c for c in claims if c.kind == "modality" and c.in_force]
    for a, b in itertools.permutations(modalities, 2):
        if a.doc_id == b.doc_id:
            continue
        key = frozenset((a.claim_id, b.claim_id))
        if key in known:
            continue
        evidence = relation(a, b, docs)
        if not evidence or _delegated(b, a, docs):
            continue
        rule, winner, explanation = pair_rule(a, b, docs)
        cf = _mk_conflict(a, b, "modality", "Модальность требований", docs, rule, winner,
            evidence["reason"] + " " + explanation, modality_pair=(a.modality, b.modality))
        cf.update(source="semantic-rule", semantic_rule_id=evidence["id"], needs_confirmation=True,
                  confirmation_reason="Смысловое сопоставление по правилам: подтвердить применимость экспертом.",
                  expert_required=True, proposed_value=None, target_claim=None,
                  knowledge_sources=evidence["sources"], confidence=min(cf["confidence"], 0.75))
        cf["proposal"] = ("Подтвердите связь операций, область применения и справочную классификацию, "
                          "затем согласуйте формулировку требования. Автоматическая замена всей процедуры не предлагается.")
        header = evidence.get("header")
        if header:
            hkey = (b.doc_id, header["start"], header["end"])
            if hkey not in headers:
                start, end = header["start"], header["end"]
                hc = Claim(claim_id=f"CLM-{len(claims) + len(added) + 1:04d}",
                    doc_id=b.doc_id, frag_id=f"{b.frag_id}-HEADER", kind="reference",
                    location=f"Заголовок таблицы перед {b.location}", clause=b.clause,
                    line_no=docs[b.doc_id].text[:start].count("\n") + 1,
                    quote=header["quote"], quote_start=start, quote_end=end, context=b.context,
                    attribute="заголовок столбца", entity=header["operation"], key_attr="заголовок",
                    value_raw=header["quote"], value_start=start, value_end=end,
                    value_type="text", dim="reference", source="rules-table-header", indicator_id=a.indicator_id)
                headers[hkey] = hc
                added.append(hc)
            cf["supporting_claims"] = [headers[hkey].claim_id]
        ind = by_ind[a.indicator_id]
        for side in (a, b):
            if side.claim_id not in ind["claims"]:
                ind["claims"].append(side.claim_id)
            ind["docs"] = sorted(set(ind["docs"]) | {side.doc_id})
        conflicts.append(cf)
        known.add(key)
        for notes in (compatible, consistent):
            notes[:] = [n for n in notes if frozenset((n["claim_a"], n.get("claim_b"))) != key]
    return added


def _arithmetic_stage(claims, docs, indicators, conflicts, consistent):
    """Проверка явно указанной суммы левого и правого одинаковых элементов.

    Число элементов не угадывается по предметной области. Расчёт остаётся
    в объяснении, обе цитаты и значения сохраняются дословно; правку решает эксперт.
    """
    by_ind = {i["indicator_id"]: i for i in indicators}
    for total in claims:
        if total.kind != "numeric" or not total.in_force or total.bound != "eq":
            continue
        if not (re.search(r"суммарн", total.entity, re.I) and
                re.search(r"лев\w*\s*\+\s*прав\w*", total.quote, re.I)):
            continue
        for each in claims:
            if (each.doc_id != total.doc_id or each.kind != "numeric" or not each.in_force
                    or each.bound != "eq" or each.dim != total.dim or each.key_attr != total.key_attr
                    or not re.search(r"каждого", each.entity, re.I)):
                continue
            drop = {"каждый", "полный", "суммарный", "левый", "правый"}
            if set(each.key_entity) - drop != set(total.key_entity) - drop:
                continue
            if each.modification != total.modification or condition_relation(each, total) != "same":
                continue
            ind = by_ind[total.indicator_id]
            calc = f"2 × {each.value_raw} = {units.fmt(2 * each.value_num)} {units.BASE.get(each.dim, '')}"
            if units.same_value(2 * each.value_num, total.value_num):
                consistent.append(_mk_note(each, total, ind, "Явная сумма левого и правого элементов совпадает: " + calc, "arithmetic_sum"))
            else:
                cf = _mk_conflict(each, total, "internal", ind["group"], docs,
                    "expert_required", None,
                    f"Указаны левый и правый элементы и значение каждого. {calc}, но суммарно записано {total.value_raw}. "
                    "Уточните, ошибочно ли значение каждого элемента или сумма; совпадение с таблицей не выбирает правку.")
                cf["indicator_id"] = total.indicator_id
                conflicts.append(cf)


def _exception_stage(claims, docs, indicators, compatible):
    """Явная ссылка на пункт, разрешающий исключение: показать обе цитаты.

    Это свидетельство основания частного требования, а не автоматическая
    проверка всех технических условий применимости исключения.
    """
    from .extract import _code_key
    from .ingest import location_label
    by_ind = {i["indicator_id"]: i for i in indicators}
    added, seen = [], set()
    for ref in claims:
        if not ref.in_force:
            continue
        link = re.search(r"на\s+основании\s+п\.\s*(\d+(?:\.\d+)*)", ref.quote, re.I)
        if not link:
            continue
        for doc in docs.values():
            if not doc.in_force or doc.doc_id == ref.doc_id or not doc.doc_code:
                continue
            parts = re.findall(r"[A-Za-zА-Яа-яЁё]+|\d+", doc.doc_code)
            code_rx = r"(?<!\w)" + r"[\s\-–.]*".join(map(re.escape, parts)) + r"(?!\w)"
            if _code_key(doc.doc_code) not in ref.key_entity and not re.search(code_rx, ref.quote, re.I):
                continue
            for fr in doc.fragments:
                if fr.is_header or fr.clause != link.group(1):
                    continue
                if not re.search(r"допускается|не\s+применяется|по\s+согласованию|исключени\w*.*устанавлива", fr.paragraph, re.I):
                    continue
                identity = (ref.doc_id, ref.frag_id, doc.doc_id, fr.clause)
                if identity in seen:
                    continue
                seen.add(identity)
                grant = next((c for c in claims if c.doc_id == doc.doc_id and c.frag_id == fr.frag_id), None)
                if grant is None:
                    grant = Claim(claim_id=f"CLM-{len(claims) + len(added) + 1:04d}", doc_id=doc.doc_id,
                        frag_id=fr.frag_id, kind="reference", location=location_label(fr), clause=fr.clause,
                        line_no=fr.line_no, quote=fr.text, quote_start=fr.start, quote_end=fr.end,
                        context=fr.paragraph, attribute="основание исключения", entity=doc.doc_code,
                        value_raw=fr.text, value_start=fr.start, value_end=fr.end,
                        indicator_id=ref.indicator_id, value_type="text", dim="reference")
                    added.append(grant)
                compatible.append(_mk_note(ref, grant, by_ind[ref.indicator_id],
                    "Установлено основание частного требования: явная ссылка на пункт, допускающий исключение. "
                    "Оно действует только при выполнении условий этого пункта; проверить их должен эксперт. "
                    f"{doc.doc_id}, {grant.location}: «{grant.quote}»", "specific_scope"))
                break
    return added


def _citation_stage(docs: dict, registry: dict, indicators: list[dict], conflicts: list[dict], n_claims: int) -> list[Claim]:
    """Ссылки документов корпуса на разные редакции одного внешнего документа (app/citations.py)."""
    from . import citations
    n = [n_claims]

    def new_id() -> str:
        n[0] += 1
        return f"CLM-{n[0]:04d}"
    found, new_claims = citations.revision_findings(docs, registry, _mk_conflict, new_id)
    by_key: dict[str, dict] = {}
    cm = {c.claim_id: c for c in new_claims}
    for cf in found:
        a, b = cm[cf["claim_a"]], cm[cf["claim_b"]]
        key = b.key_entity[0]
        ind = by_key.get(key)
        if ind is None:
            ind = {"indicator_id": f"IND-{len(indicators) + 1:03d}", "name": f"Ссылка на {b.ref_code}", "aliases": [],
                   "attribute": "ссылка", "entity": b.ref_code, "kind": "reference", "group": "Ссылки на редакции",
                   "unit": "", "dim": "reference", "dim_label": "ссылка", "dims": ["reference"], "value_type": "reference",
                   "enum_values": [], "docs": [], "claims": [], "_members": []}
            indicators.append(ind)
            by_key[key] = ind
        for c in (a, b):
            c.indicator_id = ind["indicator_id"]
            if c.claim_id not in ind["claims"]:
                ind["claims"].append(c.claim_id)
            ind["docs"] = sorted(set(ind["docs"]) | {c.doc_id})
        cf["indicator_id"] = ind["indicator_id"]
        conflicts.append(cf)
    used = {x for cf in found for x in (cf["claim_a"], cf["claim_b"])}
    return [c for c in new_claims if c.claim_id in used]


def _pair_stage(claims: list[Claim], docs: dict, indicators: list[dict], conflicts: list[dict], notes: list[dict],
                checker, workers=4) -> tuple[list[Claim], list[dict]]:
    """Кандидаты пар (код) → LLM → проверка цитат и правило (код). Новые находки добавляются в conflicts."""
    from . import pairs
    frag = {c.claim_id: c.frag_id for c in claims}
    linked = {frozenset({frag.get(x["claim_a"]), frag.get(x["claim_b"])}) for x in conflicts + notes if x.get("claim_b")}
    stmts = pairs.statements(docs, claims)
    flagged = {frag.get(x[k]) for x in conflicts if not x.get("is_info") for k in ("claim_a", "claim_b") if x.get(k)}
    checked = pairs.run_pair_checks(pairs.candidates(stmts, linked, flagged), docs, checker, workers=workers)
    n_claim = [len(claims)]

    def new_id() -> str:
        n_claim[0] += 1
        return f"CLM-{n_claim[0]:04d}"
    found, new_claims = pairs.findings(checked, docs, _mk_conflict, pair_rule, new_id)
    by_id = {i["indicator_id"]: i for i in indicators}
    for cf, a, b in found:
        ind_id = a.indicator_id or b.indicator_id
        if not ind_id:
            ind_id = f"IND-{len(indicators) + 1:03d}"
            indicators.append({"indicator_id": ind_id, "name": a.name, "aliases": [b.name], "attribute": "требование",
                               "entity": a.entity, "kind": "modality", "group": "Модальность требований",
                               "unit": "перечисление", "dim": "enum", "dim_label": "перечисление", "dims": ["enum"],
                               "value_type": "enum", "enum_values": [], "docs": [], "claims": [], "_members": []})
            by_id[ind_id] = indicators[-1]
        for c in (a, b):
            if not c.indicator_id:
                c.indicator_id = ind_id
                by_id[ind_id]["claims"].append(c.claim_id)
                by_id[ind_id]["docs"] = sorted(set(by_id[ind_id]["docs"]) | {c.doc_id})
        cf["indicator_id"] = ind_id
        conflicts.append(cf)
    return new_claims, pairs.summary(checked)


STRICT = {"must", "prohibited"}
RELAXED = {"may", "may_not"}


def _ref_applies(ref: Claim, a: Claim, b: Claim) -> bool:
    """Опорное значение показателя решает пару, только если оно о том же самом (тот же объект и те же условия);
    иначе — правило пары («запуск ВСУ в полёте допускается» не опора для «запуск во время заправки запрещён»)."""
    for c in (a, b):
        if c is ref:
            continue
        if c.kind in ("numeric", "modality") and not _same_indicator(ref, c):
            return False
        if condition_relation(ref, c) == "different" or (c.kind == "modality" and condition_relation(ref, c) != "same"):
            return False
    return True


def _allowed(c: Claim) -> tuple[float, float]:
    return c.lo, c.hi


def _within(x: Claim, y: Claim) -> bool:
    """Допустимая область x целиком внутри допустимой области y (с погрешностью пересчёта единиц)."""
    xl, xh = _allowed(x)
    yl, yh = _allowed(y)
    ok_lo = yl == float("-inf") or (xl != float("-inf") and (xl >= yl or _close(xl, yl)))
    ok_hi = yh == float("inf") or (xh != float("inf") and (xh <= yh or _close(xh, yh)))
    if any(getattr(c,k,False) for c in (x,y) for k in ('lo_open','hi_open')):
        ok_lo = xl > yl or (xl == yl and (not y.lo_open or x.lo_open))
        ok_hi = xh < yh or (xh == yh and (not y.hi_open or x.hi_open))
    return ok_lo and ok_hi


SMALLER_STRICTER = {"периодичность", "срок", "ресурс", "наработка"}


def _less_strict(lower: Claim, higher: Claim) -> bool:
    """Значение документа нижнего уровня допускает то, что запрещает значение документа верхнего уровня.
    Для точных значений направление «строже» известно только для сроков и ресурсов (меньше — строже);
    для остальных точных значений направление неизвестно — не считаем ослаблением."""
    if lower.lo is None or higher.lo is None:
        return False
    if higher.bound == "eq" and lower.bound == "eq":
        if higher.key_attr in SMALLER_STRICTER or _is_term(higher):
            return lower.value_num > higher.value_num and not _close(lower.value_num, higher.value_num)
        return False
    if higher.bound == "eq" and higher.key_attr not in SMALLER_STRICTER and not _is_term(higher):
        return False
    if higher.bound == "eq":
        return lower.hi > higher.hi and not _close(lower.hi, higher.hi)
    return not _stricter_or_equal(lower, higher)


def _stricter_or_equal(lower: Claim, higher: Claim) -> bool:
    """Требование документа нижнего уровня не шире требования верхнего. Для порога условия обязательного действия
    или запрета («включается при +10 °C и ниже», «выше +10 °C — запрещается») строже — более широкая область."""
    if lower.lo is None or higher.lo is None:
        return False
    if higher.trigger in ("must", "forbid") or lower.trigger in ("must", "forbid"):
        return _within(higher, lower)
    return _within(lower, higher)


def _nested_stricter(a: Claim, b: Claim, docs: dict) -> bool:
    """Два диапазона / допуска: диапазон документа нижнего (или того же) уровня вложен в диапазон верхнего."""
    if a.bound not in ("range", "tol") or b.bound not in ("range", "tol") or a.doc_id == b.doc_id:
        return False
    la, lb = docs[a.doc_id].priority_level, docs[b.doc_id].priority_level
    narrow, wide = (a, b) if _within(a, b) else ((b, a) if _within(b, a) else (None, None))
    if narrow is None:
        return False
    return docs[narrow.doc_id].priority_level >= docs[wide.doc_id].priority_level


DELEGATE_RE = re.compile(r"(?i)не\s+применя\w*|определя\w*\s+(?:регламент|эксплуатант|документ|руководств)|"
                         r"устанавлива\w*\s+(?:регламент|эксплуатант|документ|руководств)|исключени\w*|по\s+согласовани\w*")


def _delegated(spec: Claim, gen: Claim, docs: dict) -> bool:
    """Документ общего требования сам разрешает частный случай: в нём есть пункт с разрешением / передачей
    («допускается устанавливать пониженное давление …, значение определяет регламент эксплуатанта», «исключения
    … устанавливаются регламентом»), который говорит о той же области (условие частного требования) и о том же
    показателе."""
    from .extract import detect_modality
    cond = set(spec.condition_key)
    obj = set(spec.key_entity) | {x for x in nlp.content_lemmas(spec.key_attr)}
    if not cond:
        return False
    for fr in docs[gen.doc_id].fragments:
        if fr.is_header or fr.frag_id == gen.frag_id:
            continue
        if detect_modality(fr.text) not in ("may", "may_not") and not DELEGATE_RE.search(fr.text):
            continue
        lem = set(nlp.content_lemmas(fr.text))
        if len(lem & cond) >= min(2, len(cond)) and len(lem & obj) >= 2:
            return True
    return False


def _relaxes_higher(a: Claim, b: Claim, docs: dict) -> bool:
    """Одно требование строгое (обязательно / запрещено), другое ослабляет его (допускается / допускается не
    выполнять) и стоит в документе более низкого уровня иерархии."""
    for strict, relax in ((a, b), (b, a)):
        if strict.modality in STRICT and relax.modality in RELAXED \
                and docs[relax.doc_id].priority_level > docs[strict.doc_id].priority_level:
            return True
    return False


def _cond_covered(a: Claim, b: Claim) -> bool:
    """Ситуация из условия строгого требования описана и в ослабляющем требовании (условия сформулированы по-разному,
    но речь об одном: «при неисправности датчика дыма» / «с одним неисправным датчиком дыма … при условии …»)."""
    strict, relax = (a, b) if a.modality in STRICT else (b, a)
    cs = {_stem(x) for x in strict.condition_key}
    if not cs:
        return True
    rs = {_stem(x) for x in list(relax.key_entity) + list(relax.condition_key)}
    # признак состояния («неисправной», «закрытой») определяет ситуацию — он обязан совпасть
    states = {_stem(x) for x in strict.condition_key if _is_state(x)}
    if states - rs:
        return False
    return len(cs & rs) / len(cs) >= 0.6


@lru_cache(maxsize=50000)
def _is_state(lemma: str) -> bool:
    p = nlp.morph().parse(lemma)[0]
    return p.tag.POS in ("ADJF", "PRTF") and lemma not in _ABBR_LEMMAS


_ABBR_LEMMAS = {nlp.lemma(w) for v in nlp.ABBR.values() for w in v.split()}


def _braked_towing(c: Claim) -> bool:
    text = c.quote.casefold().replace("ё", "е")
    return bool(re.search(r"буксиров", text) and (
        re.search(r"заторможенн\w*\s+колес", text) or
        re.search(r"включенн\w*\s+стояночн\w*\s+тормоз", text)))


def _definition_difference(a: str, b: str) -> str:
    """Явные различия, которые лексическое сходство не должно скрывать."""
    from .extract import find_values
    va, vb = find_values(a), find_values(b)
    if len(va) == len(vb) == 1 and va[0]["unit"].dim == vb[0]["unit"].dim:
        x, y = va[0], vb[0]
        if not units.same_value(units.to_base(x["n1"], x["unit"]), units.to_base(y["n1"], y["unit"])):
            return "в определениях различаются числовые критерии"
    start = r"от\s+начал\w*\s+(?:последнего\s+)?этапа"
    end = r"от\s+окончани\w*\s+(?:последнего\s+)?этапа"
    if (re.search(start, a, re.I) and re.search(end, b, re.I)) or (re.search(start, b, re.I) and re.search(end, a, re.I)):
        return "различается начало отсчёта: начало этапа / окончание этапа"
    # Явная независимость от источника и определение через конкретный источник
    # задают разный объём термина, даже при большом числе общих слов.
    for general, specific in ((a, b), (b, a)):
        if re.search(r"независимо\s+от\s+источника", general, re.I) and re.search(r"от\s+гидрантн\w*\s+систем", specific, re.I):
            return "общее определение не зависит от источника, другое ограничено гидрантной системой"
    return ""


def _compare(a: Claim, b: Claim, term_checker) -> tuple[str, str]:
    if a.kind == "enum":
        return ("equal", "списковые значения совпадают") if a.enum_value == b.enum_value else ("conflict", "разные значения одного спискового показателя")
    if a.kind == "numeric":
        return compare_numeric(a, b)
    if a.kind == "modality":
        if a.modality == b.modality:
            return "equal", "одинаковая модальность"
        if frozenset({a.modality, b.modality}) in MODALITY_CONFLICTS:
            return "conflict", f"«{MODALITY_LABEL[a.modality]}» против «{MODALITY_LABEL[b.modality]}»"
        return "compatible", f"модальности «{MODALITY_LABEL[a.modality]}» и «{MODALITY_LABEL[b.modality]}» не исключают друг друга"
    if a.kind == "term":
        detail = _definition_difference(a.definition, b.definition)
        sim = nlp.definition_similarity(a.definition, b.definition)
        llm_note = ""
        verdict = "equal" if sim >= 0.45 else "conflict"
        if detail:
            verdict, llm_note = "conflict", "; " + detail
        flip = _polarity_flip(a.definition, b.definition)
        if flip:
            verdict = "conflict"
            llm_note = f"; признак «{flip}» в одном определении утверждается, в другом отрицается"
        if term_checker:
            res = term_checker(a.definition, b.definition)
            if res is not None:
                llm_conf, llm_txt = res
                llm_note = f"; вспомогательная проверка LLM: {'противоречие' if llm_conf else 'нет противоречия'} — {llm_txt}"
        return verdict, f"сходство определений {sim:.2f} (порог 0,45){llm_note}"
    return "equal", ""


def _polarity(text: str) -> tuple[set, set]:
    """Значимые слова определения: утверждаемые и отрицаемые («не доступный», «без встроенной системы»)."""
    pos, neg = set(), set()
    toks = [w.lower() for w, _, _ in nlp.tokens(text)]
    for i, w in enumerate(toks):
        l = nlp.lemma(w)
        if l in nlp.STOP or len(l) < 4:
            continue
        negated = (i > 0 and toks[i - 1] in ("не", "без")) or (i > 1 and toks[i - 2] == "без")
        (neg if negated else pos).add(l)
    return pos, neg


def _polarity_flip(a: str, b: str) -> str:
    """Признак, который одно определение утверждает, а другое отрицает («доступный» / «не доступный»,
    «со встроенной системой» / «без встроенной системы»)."""
    pa, na = _polarity(a)
    pb, nb = _polarity(b)
    both = (na & pb) | (nb & pa)
    both -= (pa & na) | (pb & nb)
    return sorted(both)[0] if both else ""


def _agrees(c: Claim, ref: Claim) -> bool:
    if c.kind != ref.kind:
        return False
    if c.kind == "enum":
        return c.enum_value == ref.enum_value
    if c.kind == "numeric":
        if COMPARE_DIM.get(c.dim, c.dim) != COMPARE_DIM.get(ref.dim, ref.dim):
            return False
        return compare_numeric(c, ref)[0] in ("equal", "compatible")
    if c.kind == "modality":
        return frozenset({c.modality, ref.modality}) not in MODALITY_CONFLICTS
    if c.kind == "term":
        return not _definition_difference(c.definition, ref.definition) and nlp.definition_similarity(c.definition, ref.definition) >= 0.45
    return True


def _indicator_reference(active: list[Claim], docs: dict, support: dict):
    """Опорное значение показателя: значение верхнего уровня иерархии (с учётом редакций и подтверждений)."""
    general = [c for c in active if not c.condition_key]
    top_all = min((docs[c.doc_id].priority_level for c in active), default=0)
    # общий случай берём за опору, только если он есть на верхнем уровне иерархии
    pool = general if any(docs[c.doc_id].priority_level == top_all for c in general) else active
    if not pool:
        return None, None, ""
    top = min(docs[c.doc_id].priority_level for c in pool)
    tops = [c for c in pool if docs[c.doc_id].priority_level == top]
    clusters: list[list[Claim]] = []
    for c in tops:
        for cl in clusters:
            if _agrees(c, cl[0]):
                cl.append(c)
                break
        else:
            clusters.append([c])
    lower = [c for c in pool if docs[c.doc_id].priority_level > top]
    if len(clusters) == 1:
        ref = clusters[0][0]
        d = docs[ref.doc_id]
        return ref, "hierarchy", (f"Опорное значение — из документа высшего уровня: {d.doc_id} ({d.title[:70]}), "
                                  f"уровень {d.priority_level}, {ref.location}: «{ref.value_raw}».")
    reps = [cl[0] for cl in clusters]
    best = None
    for a, b in itertools.combinations(reps, 2):
        rule, w, expl = pair_rule(a, b, docs, support)
        if rule == "expert_required":
            return None, None, ""
        if best is None:
            best = (w, rule, expl)
        elif w is not best[0]:
            return None, None, ""
    if best:
        return best[0], best[1], best[2]
    return None, None, ""


def _doc_header_claim(doc, ref: Claim) -> Claim | None:
    line = next((f for f in doc.fragments if f.is_header and f.text.lower().startswith(("title", "название", "наименование"))), None)
    line = line or next((f for f in doc.fragments if f.is_header), None) or next((f for f in doc.fragments), None)
    if line is None:
        return None
    return Claim(claim_id=f"HDR-{doc.doc_id}", doc_id=doc.doc_id, frag_id=line.frag_id, kind="reference",
                 location="шапка документа", clause="шапка", line_no=line.line_no, quote=line.text,
                 quote_start=line.start, quote_end=line.end, context=line.text, attribute="документ корпуса",
                 entity=ref.ref_code, name=ref.name, key_attr="ссылка", key_entity=list(ref.key_entity),
                 value_raw=ref.ref_code, ref_code=ref.ref_code, value_type="reference", dim="reference",
                 value_display=f"{doc.doc_id}: {doc.title[:80]}" + ("" if doc.in_force else " (не действует)"),
                 source="registry", confidence=0.95, in_force=doc.in_force, indicator_id=ref.indicator_id)


def _link_finding(c: Claim, docs: dict, group: str) -> dict | None:
    """Находка по упоминанию документа корпуса: отмена/дополнение (информационно), опечатка в номере,
    ссылка на утративший силу документ."""
    rel, dst_id = c.condition_key[1], c.condition_key[2]
    dst, src = docs[dst_id], docs[c.doc_id]
    hdr = _doc_header_claim(dst, c)
    typo = c.value_raw and _norm_code(c.value_raw) != _norm_code(c.ref_code)
    if typo:
        return _mk_conflict(c, hdr, "revision", group, docs, rule="valid_revision", winner=hdr,
                            explanation=(f"Номер «{_flat(c.value_raw)}» в {c.doc_id} ({c.location}) не совпадает ни с одним "
                                         f"документом корпуса; ближайший — {dst_id} № {c.ref_code}. Вероятная опечатка в номере "
                                         f"документа (реестр версий корпуса)."),
                            proposal_value=c.ref_code, sev_override="medium")
    if rel in ("cancels", "supplements"):
        if (rel == "cancels" and dst.cancellation_fragment != c.frag_id) or (rel == "supplements" and not src.in_force):
            return _mk_conflict(c, hdr, "supersession", group, docs, rule="expert_required", winner=None,
                explanation=f"{c.doc_id} содержит указание об изменении статуса {dst_id}, но переход на дату анализа не подтверждён. {dst.force_note}",
                info_proposal="Уточнить дату вступления изменения в силу и подтвердить его применимость.")
        verb = "отменяет (утратил силу)" if rel == "cancels" else "дополняет"
        return _mk_conflict(c, hdr, "supersession", group, docs, rule="valid_revision", winner=c if rel == "cancels" else None,
                            explanation=(f"{c.doc_id} от {src.effective_date or src.version_date} {verb} {dst_id} № {c.ref_code} от {dst.version_date}. "
                                         + (f"На дату анализа {dst_id} не действует; его требования не применяются, ссылки на него "
                                            f"в других документах проверяются как ссылки на отменённую редакцию."
                                            if rel == "cancels" else "Оба документа действуют совместно.")),
                            info_proposal=(f"Учесть: {dst_id} отменён документом {c.doc_id}." if rel == "cancels"
                                           else f"Учесть: требования {dst_id} действуют вместе с {c.doc_id}."))
    if rel == "mentions" and not dst.in_force and src.in_force and dst.superseded_by != c.doc_id:
        return _mk_conflict(c, hdr, "revision", group, docs, rule="valid_revision", winner=hdr,
                            explanation=(f"{c.doc_id} ({c.location}) ссылается на {dst_id} № {c.ref_code}, который не действует "
                                         f"на дату анализа: {dst.force_note}."),
                            proposal_value=None, sev_override="high",
                            info_proposal=f"Заменить ссылку на действующий документ ({dst.superseded_by or 'см. реестр'}) — требуется решение эксперта.")
    return None


def _flat(s: str) -> str:
    """Убрать перенос строки внутри номера/значения («2020-\nFATA» → «2020-FATA»)."""
    import re
    return re.sub(r"\s*\n\s*", "", s or "").strip()


def ocr_suspect(a: Claim, b: Claim | None) -> bool:
    """Вероятный артефакт распознавания: «50+5» против «5015» — в одном значении есть знак (+, ±, =, /),
    в другом нет, а цифры отличаются не более чем одним символом при той же единице."""
    import re
    if b is None or a.kind != "numeric" or b.kind != "numeric" or a.unit_key != b.unit_key:
        return False
    ra, rb = _flat(a.value_raw), _flat(b.value_raw)
    sa, sb = bool(re.search(r"[+±=/]", ra)), bool(re.search(r"[+±=/]", rb))
    if sa == sb:
        return False
    da, db = re.sub(r"\D", "", ra), re.sub(r"\D", "", rb)
    if not da or not db or da == db:
        return False
    from .links import lev
    return lev(da, db, cap=2) <= 1


def _norm_code(s: str) -> str:
    from .links import norm_code
    return norm_code(s)


def _ref_text(c: Claim, cur: str) -> str:
    import re
    raw = c.value_raw
    m = re.search(r"((?:19|20)\d{2})$", raw)
    if m and c.ref_rev == m.group(1):
        return raw[:m.start()] + cur
    m = re.search(r"(\d+)$", raw)
    if m:
        return raw[:m.start()] + cur
    return f"{raw} (ред. {cur})"


def _registry_claim(info: dict, cur: str, doc, ref: Claim) -> Claim | None:
    if doc is None:
        return None
    import re as _re
    old = info["revisions"].get(ref.ref_rev, {})
    line = next((f for f in doc.fragments if not f.is_header and doc.effective_date and
                 re.search(r"(?i)вступа[ею]т\s+в\s+силу|вводится\s+в\s+действие", f.paragraph)), None)
    if line is None and old.get("replaced_by") == doc.doc_id and old.get("replaced_frag"):
        # «Введён взамен ОСТ-С 1 02417-2016» — сама запись о замене цитируемой редакции
        line = next((f for f in doc.fragments if f.frag_id == old["replaced_frag"]), None)
    line = line or next((f for f in doc.fragments if not f.is_header
                 and _re.search(r"(?i)(?:редакци\w*|ред\.)\s*(?:№\s*)?" + _re.escape(str(cur)) + r"(?!\d)", f.text)), None)
    line = line or next((f for f in doc.fragments if not f.is_header and any(
        (m.group("y") or m.group("r")) == str(cur) for m in info["regex"].finditer(f.text))), None)
    line = line or next((f for f in doc.fragments if f.is_header and f.text.lower().startswith(("revision", "редакция", "версия"))), None)
    line = line or next((f for f in doc.fragments if f.is_header), None)
    if line is None:
        return None
    from .ingest import location_label
    return Claim(claim_id=f"REG-{doc.doc_id}", doc_id=doc.doc_id, frag_id=line.frag_id, kind="reference",
                 location="шапка (реестр версий)" if line.is_header else location_label(line), clause=line.clause, line_no=line.line_no, quote=line.text,
                 quote_start=line.start, quote_end=line.end, context=line.text, attribute="действующая редакция",
                 entity=info["code"], name=f"Ссылка на {info['code']}", key_attr="ссылка", key_entity=[ref.key_entity[0]],
                 value_raw=f"{info['code']} ред. {cur}", ref_code=info["code"], ref_rev=cur, value_type="reference",
                 dim="reference", value_display=f"{info['code']} ред. {cur} (действует)", source="registry",
                 confidence=0.95, in_force=True, indicator_id=ref.indicator_id)


def _cancel_claim(info: dict, doc, ref: Claim) -> Claim | None:
    """Место в документе корпуса, где сказано об отмене документа вне корпуса."""
    if doc is None:
        return None
    fr = next((f for f in doc.fragments if f.frag_id == info.get("cancel_frag")), None)
    if fr is None:
        return None
    from .ingest import location_label
    return Claim(claim_id=f"CAN-{doc.doc_id}-{fr.frag_id}", doc_id=doc.doc_id, frag_id=fr.frag_id, kind="reference",
                 location=location_label(fr), clause=fr.clause, line_no=fr.line_no, quote=fr.text,
                 quote_start=fr.start, quote_end=fr.end, context=fr.paragraph, attribute="отмена документа",
                 entity=info["code"], name=ref.name, key_attr="ссылка", key_entity=list(ref.key_entity),
                 value_raw=info["code"], ref_code=info["code"], value_type="reference", dim="reference",
                 value_display=f"{info['code']} отменён документом {doc.doc_id}", source="registry",
                 confidence=0.95, in_force=True, indicator_id=ref.indicator_id)


def _mk_note(a: Claim, b: Claim | None, ind: dict, note: str, rule: str = "") -> dict:
    return {"note_id": "", "indicator_id": ind["indicator_id"], "claim_a": a.claim_id, "claim_b": b.claim_id if b else None,
            "docs": sorted({a.doc_id} | ({b.doc_id} if b else set())), "note": note, "rule_applied": rule}


def _mk_conflict(a: Claim, b: Claim | None, ctype: str, group: str, docs: dict, rule: str, winner: Claim | None,
                 explanation: str, rd: float | None = None, modality_pair=None, proposal_value: str | None = None,
                 note: str = "", value_from: Claim | None = None, sev_override: str | None = None,
                 info_proposal: str | None = None, expert_question: str | None = None) -> dict:
    # A translated concentration/fraction can share units while its denominator remains unspecified.
    # Surface the discrepancy, but do not auto-unify a mass/volume basis by document priority.
    if b and a.kind == b.kind == "numeric" and a.dim == b.dim == "percent" and a.key_attr != b.key_attr:
        from .english import is_english, comparison_attribute
        if (is_english(a.quote) or is_english(b.quote)) and comparison_attribute(a) == comparison_attribute(b):
            rule,winner = "expert_required",None
            expert_question = "По какой основе рассчитаны доля и концентрация: масса, объём или другой показатель? Подтвердите сопоставимость."
            explanation = "Для сопоставления доли и концентрации требуется подтвердить основу расчёта. " + explanation
    sev = sev_override or severity(ctype, group, rd, modality_pair)
    uncertain_scope = b and rule == "expert_required" and (
        not a.scope_known or not b.scope_known or bool(a.modification) != bool(b.modification)
        or explanation.startswith(("Условия применения различаются", "Не установлено правило приведения")))
    cmp_text = "" if uncertain_scope else _comparison_text(a, b, ctype, note)
    if cmp_text:
        explanation = cmp_text + " Правило: " + explanation
    loser = None
    if winner is not None:
        loser = b if winner is a else a
    if ctype == "revision":
        loser = a
    conf = {"enum": 0.85, "numeric": 0.95, "unit": 0.92, "date_term": 0.94, "internal": 0.93, "modality": 0.85,
            "terminology": 0.7, "revision": 0.95, "revision_superseded": 0.97, "supersession": 0.9}[ctype]
    conf *= min(1.0, min(c.confidence for c in (a, b) if c is not None) / 0.92)
    if rule == "corroboration":
        conf *= 0.85
    if "LLM: противоречие" in note:
        conf = min(0.95, conf + 0.15)
    if "LLM: нет противоречия" in note:
        conf *= 0.7
    # Cross-language prose/unknown enums require human wording, even when the source has priority.
    if winner is not None and loser is not None and winner.kind in ("modality", "term", "enum"):
        from .english import language, enum_replacement
        if language(winner.quote) != language(loser.quote) and (
                winner.kind != "enum" or enum_replacement(winner, loser) is None):
            rule, winner, loser = "expert_required", None, None
            explanation += " Для правки между языками требуется согласовать формулировку на языке документа."
    if winner is not None and loser is not None and winner.kind == loser.kind == "numeric":
        # A single-number edit cannot safely rewrite a compound interval or change strictness.
        if ((winner.lo_open,winner.hi_open) != (loser.lo_open,loser.hi_open) or
                any(c.bound == "range" and (c.lo_open or c.hi_open or
                    re.search(r"\band\b", c.value_raw, re.I)) for c in (winner,loser))):
            rule,winner,loser = "expert_required",None,None
            explanation += " Требуется согласовать составное ограничение или строгость границ; автоматическая замена заблокирована."
    proposal, new_value = "", None
    ocr = ctype in ("numeric", "date_term", "unit", "internal") and ocr_suspect(a, b)
    if ocr:
        sev = "low"
        conf *= 0.35
        explanation = ("Вероятная ошибка распознавания/опечатка: значения «" + _flat(a.value_raw) + "» и «"
                       + _flat(b.value_raw) + "» отличаются одним символом там, где в одном из них стоит знак (+, ±). "
                       "Скорее всего это одно и то же значение, искажённое при извлечении текста. " + explanation)
        rule = "expert_required"
        winner = loser = None
        info_proposal = "Вероятная ошибка распознавания/опечатка — сверить с оригиналом документа (скан/PDF)."
    if info_proposal and not proposal_value:
        proposal = info_proposal
    elif rule == "expert_required" or winner is None and ctype != "revision":
        proposal = expert_question or (f"Какой источник задаёт действующее требование для «{a.name or a.attribute}» "
                                       f"в этих условиях?")
    elif ctype == "revision" and loser is not None and proposal_value:
        new_value = proposal_value
        proposal = f"Заменить ссылку «{_flat(loser.value_raw)}» на «{new_value}» в {loser.doc_id}, {loser.location}."
    elif loser is not None:
        src = value_from or winner
        new_value = winner_value_text(src, loser)
        shown_old, shown_new = loser.value_raw, new_value
        if loser.kind == "numeric" and src.bound == loser.bound and loser.num_start >= loser.value_start >= 0:
            # та же граница — заменяется только число с единицей, формулировка ограничения сохраняется
            a0, a1 = loser.num_start - loser.value_start, loser.num_end - loser.value_start
            shown_new = loser.value_raw[:a0] + new_value + loser.value_raw[a1:]
        proposal = (f"Привести {loser.doc_id} ({loser.location}) к значению {src.doc_id} ({src.location}): "
                    f"«{_flat(shown_old).rstrip('.')}» → «{_flat(shown_new).rstrip('.')}».")
        if ctype == "modality":
            proposal = (f"Привести требование {loser.doc_id} ({loser.location}) в соответствие с {winner.doc_id}: "
                        f"«{MODALITY_LABEL[winner.modality]}». Формулировка: «{winner.quote}»")
        if ctype == "terminology":
            proposal = (f"Унифицировать определение термина в {loser.doc_id} ({loser.location}) по {winner.doc_id}: "
                        f"«{winner.quote}»")
        if ctype == "revision_superseded":
            proposal = f"Значение заменённой редакции не применяется; действует {winner.doc_id}: «{winner.value_raw}»."
    return {
        "conflict_id": "", "indicator_id": a.indicator_id, "claim_a": a.claim_id, "claim_b": b.claim_id if b else None,
        "type": ctype, "type_label": TYPE_LABEL[ctype], "severity": sev, "severity_label": SEV_LABEL[sev],
        "rule_applied": rule, "rule_label": RULE_LABEL.get(rule, rule), "explanation": explanation,
        "winner_claim": winner.claim_id if winner else None, "target_claim": loser.claim_id if loser else None,
        "proposal": proposal, "proposed_value": new_value, "confidence": round(conf, 2),
        "rel_diff": round(rd, 3) if rd is not None else None, "note": note,
        "doc_a": a.doc_id, "doc_b": b.doc_id if b else None,
        "priority_a": docs[a.doc_id].priority_level, "priority_b": docs[b.doc_id].priority_level if b else None,
        "status": "info" if ctype in INFO_TYPES else "open", "is_info": ctype in INFO_TYPES,
        "expert_required": rule == "expert_required", "ocr_suspect": ocr,
        "source": "rules", "needs_confirmation": False,
    }


BOUND_SIGN = {"eq": "=", "max": "≤", "min": "≥"}


def _interval_text(c: Claim) -> str:
    base = units.BASE.get(c.dim, "")
    if c.bound == "range" or c.bound == "tol":
        body = f"{units.fmt(c.lo)}…{units.fmt(c.hi)}"
        if c.lo_open or c.hi_open:
            body = ('(' if c.lo_open else '[') + body + (')' if c.hi_open else ']')
        return f"{body} {base}"
    sign = '<' if c.hi_open else '>' if c.lo_open else BOUND_SIGN.get(c.bound, '=')
    return f"{sign} {units.fmt(c.value_num)} {base}"


def _comparison_text(a: Claim, b: Claim | None, ctype: str, note: str = "") -> str:
    """Что именно сравнивалось и какое условие решило вывод — для объяснения находки."""
    if b is None:
        return ""
    if a.kind == "enum" and b.kind == "enum":
        return f"Списковые значения: «{a.value_raw}» и «{b.value_raw}»."
    if a.kind == "numeric" and b.kind == "numeric":
        conv = a.unit_key != b.unit_key
        txt = (f"Сравнение: {a.doc_id} ({a.location}) «{_flat(a.value_raw)}» и {b.doc_id} ({b.location}) "
               f"«{_flat(b.value_raw)}»" + (f"; в единицах «{units.BASE.get(a.dim, '')}»: {_interval_text(a)} "
                                            f"против {_interval_text(b)}" if conv or a.bound != b.bound else "")
               + " — значения не совпадают и одно не укладывается в ограничение другого.")
        if conv and a.num_raw is not None and a.num_raw == b.num_raw:
            txt += f" Число одно и то же ({units.fmt(a.num_raw)}), а единицы разные — вероятна ошибка в единице измерения."
        conds = {a.condition_key and a.condition or "", b.condition_key and b.condition or ""}
        txt += (" Условия применения одинаковые" + (f": «{a.condition}»." if a.condition and a.condition_key else
                                                     " (общий случай, без оговорок).")
                if len(conds) == 1 else " Условия применения пересекаются.")
        return txt
    if a.kind == "modality":
        txt = (f"Требования: {a.doc_id} ({a.location}) — «{MODALITY_LABEL[a.modality]}», {b.doc_id} ({b.location}) — "
               f"«{MODALITY_LABEL[b.modality]}»; эти модальности исключают друг друга.")
        if "ослабляет требование" in note:
            txt += (" Одно из требований оговорено частным условием, но оно установлено документом более низкого "
                    "уровня и ослабляет запрет / обязанность документа более высокого уровня, поэтому исключением не считается.")
        return txt
    if a.kind == "term":
        return f"Разные определения одного термина «{a.attribute_surface or a.entity}» ({note})."
    return ""


def winner_value_text(w: Claim, l: Claim) -> str:
    """Текст замены для проигравшего утверждения: значение победителя (с ограничением, если оно есть)."""
    from .english import numeric_replacement, enum_replacement
    rendered = numeric_replacement(w, l) or enum_replacement(w, l)
    if rendered is not None:
        return rendered
    if w.kind != "numeric":
        return w.value_raw
    import re
    num_unit = w.quote[w.num_start - w.quote_start:w.num_end - w.quote_start] if w.num_start >= 0 else w.value_raw
    num_unit = re.sub(r"[.\s]+$", "", num_unit) if not num_unit.endswith("мес.") else num_unit
    if w.bound == l.bound:
        return num_unit
    return re.sub(r"[.\s]+$", "", w.value_raw) if not w.value_raw.endswith("мес.") else w.value_raw


# ------------------------------------------------------------------ этап 3: ранжирование

def rank_indicators(indicators: list[dict], conflicts: list[dict]) -> None:
    by_ind = defaultdict(list)
    for c in conflicts:
        by_ind[c["indicator_id"]].append(c)
    for ind in indicators:
        cs = by_ind.get(ind["indicator_id"], [])
        score = 0.0
        for c in cs:
            gap = abs((c["priority_a"] or 0) - (c["priority_b"] or c["priority_a"] or 0))
            score += SEV_WEIGHT[c["severity"]] * (1 + gap / 2) * c["confidence"]
        score *= GROUP_WEIGHT.get(ind["group"], 0.5)
        ind["score"] = round(score, 2)
        ind["n_conflicts"] = sum(1 for c in cs if not c.get("is_info"))
        ind["n_info"] = sum(1 for c in cs if c.get("is_info"))
        ind["max_severity"] = max((c["severity"] for c in cs), key=lambda s: SEV_ORDER[s], default=None)
        ind["n_mentions"] = len(ind["claims"])
    order = sorted(indicators, key=lambda d: (-d["score"], d["indicator_id"]))
    for r, ind in enumerate(order, 1):
        ind["rank"] = r
