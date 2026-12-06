"""Детерминированный экстрактор утверждений (claims) из фрагментов документа — бэкенд (c) «без LLM».

Извлекаются четыре вида утверждений:
  numeric   — параметр со значением и единицей («Периодичность контроля … — 12 мес.»);
  modality  — требование с модальностью без числа («Проверка … обязательна» / «Допускается не выполнять …»);
  term      — определение термина («Наработка — …»);
  reference — ссылка на документ с указанием редакции («РТО-17 ред. 1», «СТО-ОРГ 45.020-2019»).
Каждое утверждение несёт буквальную цитату (подстроку исходного текста) и смещения для подсветки.
"""
from __future__ import annotations

import re
import math
from dataclasses import asdict, dataclass, field

from . import nlp, units
from .ingest import Document, Fragment, location_label

NUM_RE = re.compile(r"(?<![\w.,\-–/=+])(\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)(?![\w])")
# второе число диапазона «140–150 Н·м» стоит сразу после тире — без проверки символа слева; знак «−3 до −14 °C»
NUM2_RE = re.compile(r"([+−]?(?:\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?))(?![\w])")
# число со знаком «+10 °C», «−40 °C» (знак после пробела / в начале, не «50+5»)
SIGNED_RE = re.compile(r"(?:(?<=[\s(])|^)([+−](?:\d+(?:[.,]\d+)?))(?![\w])")
# граница после значения: «+10 °C и ниже», «30 мин и более»
POST_MAX_RE = re.compile(r"\s*и\s+(?:ниже|менее|меньше)(?![А-Яа-яЁё])", re.I)
POST_MIN_RE = re.compile(r"\s*и\s+(?:выше|более|больше)(?![А-Яа-яЁё])", re.I)
# выдержка времени: «не ранее чем через 15 мин» — нижняя граница интервала ожидания
WAIT_MIN_RE = re.compile(r"(?<![А-Яа-яЁё])не\s+(?:ранее|раньше|менее|меньше)\s*,?\s*(?:чем\s+)?через\s*$", re.I)
WAIT_MAX_RE = re.compile(r"(?<![А-Яа-яЁё])не\s+(?:позднее|позже|более|больше)\s*,?\s*(?:чем\s+)?через\s*$", re.I)
RANGE_SEP_RE = re.compile(r"\s*(?:\.\.\.|…|–|-|—|до)\s*")
BOUND_MAX_RE = re.compile(r"(?<![А-Яа-яЁё])(?:не\s+(?:\w+\s+){0,2}(?:более|больше|выше)|не\s+(?:долж\w+\s+|мо\w+\s+)?превыша\w*|не\s+более|не\s+выше|не\s+превыша\w*|не\s+свыше|максимум|макс\.|до|(?<!не\s)(?:менее|меньше|ниже)|не\s+реже(?:\s+\S+){0,3}\s+раз\w*\s+в|≤|<=?)\s*$", re.I)
# «довести давление до 65 кгс/см²», «зарядить до 6 МПа» — целевое значение, а не верхняя граница
TARGET_RE = re.compile(r"(?:довести|доводить|доведено|дозаправить|заправить|зарядить|подкачать|накачать|затянуть|"
                       r"нагреть|охладить|поднять|снизить|установить)(?:\s+[\w«»№-]+){0,5}\s+до\s*$", re.I)
BOUND_MIN_RE = re.compile(r"(?<![А-Яа-яЁё])(?:не\s+(?:\w+\s+){0,2}(?:менее|меньше|ниже)|не\s+менее|не\s+ниже|не\s+меньше|минимум|мин\.|(?<![А-Яа-яЁё])от|свыше|(?<!не\s)более|(?<!не\s)(?:выше|больше|превыша\w*)|не\s+чаще(?:\s+\S+){0,3}\s+раз\w*\s+в|≥|>=?)\s*$", re.I)
# Preserve source offsets while recognising English bounds and ranges.
BOUND_MAX_RE = re.compile(BOUND_MAX_RE.pattern + r"|\b(?:no\s+(?:more|greater|higher)\s+than|not\s+(?:more|greater|higher)\s+than|not\s+exceed(?:ing)?|not\s+exceed\s+|at\s+most|within|up\s+to|maximum(?:\s+of)?|less\s+than|below)\s*$", re.I)
BOUND_MIN_RE = re.compile(BOUND_MIN_RE.pattern + r"|\b(?:no\s+(?:less|lower)\s+than|not\s+(?:less|lower)\s+than|at\s+least|minimum(?:\s+of)?|more\s+than|above)\s*$", re.I)
RANGE_SEP_RE = re.compile(r"\s*(?:\.\.\.|…|–|-|—|до|to\b|and\b)\s*", re.I)
SUPERSESSION_RE = re.compile(r"замен\w*|взамен|отмен\w*|утрат\w*\s+сил|вместо|предыдущ\w+\s+редакц", re.I)


@dataclass
class Claim:
    claim_id: str
    doc_id: str
    frag_id: str
    kind: str                     # numeric | modality | term | reference
    location: str
    clause: str
    line_no: int
    quote: str                    # точная цитата (предложение)
    quote_start: int
    quote_end: int
    context: str                  # абзац/пункт целиком
    section: str = ""
    attribute: str = ""           # каноническое имя параметра
    attribute_surface: str = ""
    entity: str = ""              # объект (поверхностная форма)
    name: str = ""                # отображаемое имя показателя
    key_attr: str = ""
    key_entity: list = field(default_factory=list)   # леммы объекта
    condition: str = ""
    condition_key: list = field(default_factory=list)
    value_raw: str = ""           # буквальный фрагмент «не более 0,5 мм»
    value_start: int = -1
    value_end: int = -1
    num_start: int = -1           # смещения числа+единицы (для правки)
    num_end: int = -1
    unit_raw: str = ""
    unit_key: str = ""
    unit_label: str = ""
    dim: str = ""
    bound: str = "eq"             # eq | max | min | range | tol
    lo_open: bool = False
    hi_open: bool = False
    lo: float | None = None       # в базовых единицах
    hi: float | None = None
    value_num: float | None = None
    value_display: str = ""
    value_type: str = "number"
    modality: str = ""            # must | may | prohibited | may_not | ""
    definition: str = ""
    ref_code: str = ""
    ref_rev: str = ""
    catalog_key: str = ""
    catalog_group: str = ""
    ontology_system: str = ""
    ontology_object: str = ""
    enum_value: str = ""
    scope_known: bool = True
    modification: str = ""
    source: str = "rules"
    confidence: float = 0.9
    in_force: bool = True
    indicator_id: str = ""
    llm_name: str = ""
    attr_known: bool = True       # параметр назван явно (из словаря), а не выведен из единицы
    key_ids: str = ""             # обозначения изделий в имени (НП-89, 6-3056204У) — должны совпадать
    head: list = field(default_factory=list)   # главные слова требования (для модальности)
    num_raw: float | None = None  # число как записано в тексте (до пересчёта единиц)
    cond_ctx: list = field(default_factory=list)   # условие, повторяющее предмет документа (не сужает область)
    quals: list = field(default_factory=list)      # квалификатор параметра: «рабочее давление», «номинальный …»
    multi: bool = False           # в том же фрагменте несколько значений одной размерности (строка таблицы-«простыни»)
    forbid: bool = False          # значение задаёт запретную область («при температуре выше +10 °C … запрещается»)
    wait: bool = False            # выдержка «не ранее чем через N» перед действием после события (условия)
    cond_parts: list = field(default_factory=list)   # леммы каждого условия отдельно («после взлёта» / «при вентиляторах»)
    trigger: str = ""             # значение — порог условия действия: must («включается при +10 °C и ниже») | may | forbid
    doc_subject: list = field(default_factory=list)   # предмет документа (леммы названия) — для сравнения условий


    def to_dict(self) -> dict:
        d = asdict(self)
        d.pop("doc_subject", None)
        for k in ("lo", "hi"):
            if d[k] is not None and d[k] in (float("inf"), float("-inf")):
                d[k] = None   # открытая граница («не более» / «не менее»)
        return d


MODALITY_PATTERNS = [
    ("may_not", re.compile(r"допуска\w*\s+не\s(?!\s*(?:более|менее|выше|ниже|свыше|превыша|реже|чаще|больше|меньше))|может\s+не\s|не\s+обязательн|необязательн|не\s+требуется|можно\s+не\s|разреша\w*\s+не\s", re.I)),
    ("prohibited", re.compile(r"запреща\w*|запрещен\w*|не\s+допуска\w*|не\s+разреша\w*|не\s+должн\w*|недопустим\w*", re.I)),
    ("must", re.compile(r"^\s*(?:выполнить|провести|произвести|проверить|заменить|обеспечить)\b|обязательн\w*|должн\w*|необходимо|следует|требуется|подлежит|подлежат|обеспечить|выполня\w*ся\s+в\s+обязательном", re.I)),
    ("may", re.compile(r"допуска\w*|разреша\w*|может|могут|возможн(?!ост)\w*", re.I)),
]
MODALITY_LABEL = {"must": "обязательно", "may": "допускается", "prohibited": "запрещено", "may_not": "допускается не выполнять", "": "—"}


YESNO_RE = re.compile(r"^(?P<subj>[^:—–|\t]{4,}?)\s*(?:[:—–|\t]|\s-\s)\s*(?P<val>да|нет|требуется|не\s+требуется|"
                      r"не\s+(?:контролиру|выполня|проверя|производ|провод)ется|"
                      r"обязательн\w*|не\s+обязательн\w*|необязательн\w*|допускается|не\s+допускается|запрещ\w+|"
                      r"разрешается|не\s+разрешается|предусмотрен\w*|не\s+предусмотрен\w*)\s*\.?\s*$", re.I)
YESNO_MOD = {"да": "must", "нет": "may_not"}
META_RE = re.compile(r"^\s*(?:настоящ\w+|требования\s+настоящ\w+|документ\s+создан|данн\w+\s+(?:документ|инструкц|регламент))", re.I)


LIGHT_NOUNS = {"выполнение", "проведение", "осуществление", "наличие", "производство", "необходимость",
               "возможность", "случай", "требование", "результат", "порядок", "работа", "обеспечение"}


def _heads(text: str) -> list[str]:
    """Первые два значимых существительных требования: действие и/или его объект."""
    out = []
    for w, _, _ in nlp.tokens(text):
        if detect_modality(w) or re.fullmatch(r"\d+(?:[.,]\d+)?", w):
            continue
        p = nlp.morph().parse(w.lower())[0]
        if "NOUN" in p.tag or (w.isupper() and w.lower() in nlp.ABBR):
            for l in nlp.expand_lemmas(w):
                if l not in LIGHT_NOUNS and l not in nlp.STOP and l not in nlp.MODAL_STOP:
                    out.append(l)
            if len(out) >= 2:
                break
    return out[:2]


def _modality_match(text: str):
    for _, rx in MODALITY_PATTERNS:
        m = rx.search(text)
        if m:
            return m
    return None


def detect_modality(text: str) -> str:
    from .english import is_english, modality
    if is_english(text):
        return modality(text)
    for name, rx in MODALITY_PATTERNS:
        if rx.search(text):
            return name
    return ""


def _is_finite_verb(tok: str) -> bool:
    p = nlp.morph().parse(tok.lower())[0]
    return p.tag.POS == "VERB"


REJECT_RE = re.compile(r"(?i)подлеж\w+\s+(?:замен|сняти|снятию|браковк|отбраковк|списани)|бракует|прекраща|прекратить")
SUBORD_RE = re.compile(r"(?i)после\s+того|до\s+того|когда|если")
ACC_PREPS = {"на", "в", "во", "за", "через", "под", "про", "сквозь"}
_OBLIQUE = {"gent", "datv", "ablt", "loct", "gen2", "loc2", "voct"}
BOUND_WORD_RE = re.compile(r"(?i)не\s+(?:более|менее|выше|ниже|больше|меньше|превыша\w*|свыше)\b")


def _nominative_only(tok: str) -> bool:
    """Слово может стоять только в именительном / винительном падеже (подлежащее, а не часть предложного оборота)."""
    if len(tok) < 3 or not re.fullmatch(r"[А-Яа-яЁё\-]+", tok) or tok.isupper():
        return False
    ps = [p for p in nlp.morph().parse(tok.lower()) if {"NOUN", "ADJF", "PRTF"} & {p.tag.POS} and p.score >= 0.05]
    if not ps or "Fixd" in str(ps[0].tag) or ps[0].tag.POS not in ("NOUN", "ADJF", "PRTF"):
        return False
    return all(p.tag.case in ("nomn", "accs") for p in ps)


def condition_spans(sent: str) -> list[tuple[int, int]]:
    """Найти условия применения («при …», «в условиях …», «после …», «для ВС …») в предложении."""
    spans = []
    for m in nlp.COND_MARKERS.finditer(sent):
        if spans and m.start() < spans[-1][1]:
            continue
        i = m.end()
        end = len(sent)
        depth = 0
        n_tok = 0
        prev_tok = ""
        subord = bool(SUBORD_RE.match(m.group(0)))
        prep = not subord and not re.match(r"(?i)имеющ|с\s", m.group(0))
        seen_verb = False
        prev_noun = False
        acc_pp = False
        has_attr = False
        for t in re.finditer(r"\(|\)|,|;|:|\t|\||\s[—–-]\s|[A-Za-zА-Яа-яЁё][\w\-]*|\d+(?:[.,]\d+)?", sent[i:]):
            tok = t.group(0)
            if tok == "," and subord and seen_verb and not depth:
                end = i + t.start()   # «Если запуск не состоялся …, следующую попытку …» — придаточное кончилось
                break
            if (tok[0].isalpha() and not depth and n_tok >= 1 and not has_attr
                    and BOUND_WORD_RE.match(sent, i + t.start())):
                end = i + t.start()   # «при запуске не более 1 260 К» — граница относится к параметру, а не к условию
                break
            if tok == "(":
                depth += 1
                continue
            if tok == ")":
                depth = max(0, depth - 1)
                continue
            if depth:
                continue
            if tok == ",":
                nxt = re.match(r"\s*([А-Яа-яЁё]+)", sent[i + t.end():])
                if nxt and nlp.is_participle(nxt.group(1)):
                    n_tok = 0     # причастный оборот уточняет условие — продолжаем его
                    prev_tok = ""
                    continue
            if tok in (",", ";", ":", "\t", "|") or tok.strip() in ("—", "–", "-"):
                end = i + t.start()
                break
            if tok[0].isalpha():
                lem = nlp.lemma(tok)
                if lem == "момент" and prev_tok == "на":   # «на момент выхода директивы» — не параметр
                    lem = "_"
                if prep and n_tok >= 1 and not acc_pp and _nominative_only(tok):
                    end = i + t.start()   # «После прерванного взлёта … повторный взлёт допускается» — подлежащее вне условия
                    break
                low = tok.lower()
                if low in ACC_PREPS:
                    acc_pp = True
                elif acc_pp and not any(p.tag.POS == "NOUN" for p in nlp.morph().parse(low)[:1]):
                    acc_pp = any(p.tag.POS in ("ADJF", "PRTF", "NUMR") for p in nlp.morph().parse(low)[:1])
                else:
                    acc_pp = False
                if lem in nlp.ATTRIBUTES:
                    has_attr = True
                if subord and _is_finite_verb(tok):
                    seen_verb = True
                prev_tok = tok.lower()
                prev_noun = nlp.morph().parse(low)[0].tag.POS == "NOUN"
                gen_mod = lem in nlp.ATTRIBUTES and _is_gen_only(tok) and prev_noun   # «штифта индикатора износа»
                if n_tok >= 2 and ((lem in nlp.ATTRIBUTES and not subord and not gen_mod) or lem in nlp.ACTIONS
                                   or lem in nlp.MODAL_STOP or detect_modality(tok)):
                    end = i + t.start()
                    break
                if n_tok >= 1 and _is_finite_verb(tok) and not re.match(r"(?i)после\s+того|до\s+того|когда|если", m.group(0)):
                    end = i + t.start()   # «после выхода на режим составило 20,6 МПа» — сказуемое уже вне условия
                    break
                if n_tok == 1 and (lem in nlp.ACTIONS or lem in nlp.MODAL_STOP or detect_modality(tok)
                                   or (lem in nlp.ATTRIBUTES and not re.match(r"(?i)имеющ|с\s", m.group(0)))):
                    end = i + t.start()
                    break
                n_tok += 1
        span = (m.start(), end)
        if re.search(r"(?i)\bа\s+также\s*(?:и\s*)?$", sent[max(0, m.start() - 15):m.start()]):
            continue   # «… один раз в год, а также после замены датчика» — дополнительный повод, а не условие
        if sent[span[0]:span[1]].strip():
            spans.append((span[0], len(sent[:span[1]].rstrip())))
    return spans


def _in_spans(pos: int, spans) -> bool:
    return any(a <= pos < b for a, b in spans)


def _strip_spans(text: str, spans, base: int = 0) -> str:
    out = list(text)
    for a, b in spans:
        for k in range(max(0, a - base), min(len(text), b - base)):
            out[k] = " "
    return "".join(out)


def _clean_name(s: str) -> str:
    s = re.sub(r"\s+", " ", s).strip(" ,;:—–-()")
    s = re.sub(r"\s*[—–:]\s*$", "", s)
    s = re.sub(r"(?i)\b(?:составля\w*|составил\w*|должн\w*(?:\s+быть)?|равн\w*|не\s+более|не\s+менее|не\s+выше|не\s+ниже|"
               r"не\s+реже|не\s+чаще|допуска\w*|обязательн\w*|устанавлива\w*|принима\w*|до)\s*$", "", s).strip(" ,;:—–-")
    s = re.sub(r"(?i)\b(?:не\s+реже|не\s+чаще)(?:\s+\S+){0,2}\s+раз\w*\s+в\s*$", "", s).strip(" ,;:—–-")
    s = re.sub(r"(?i)^(?:фактическ\w+|указанн\w+|данн\w+)\s+", "", s)
    s = re.sub(r"(?i)^(?:выполнить|провести|произвести|проверить|обеспечить)\s+", "", s)
    for _ in range(3):
        s = re.sub(r"(?i)[\s|,;:—–-]*\b(?:выполня\w*|производ\w*|провод\w*|осуществля\w*|подлеж\w*|"
                   r"составля\w*|устанавлива\w*|кажд\w*|через|не\s+реже|не\s+чаще|раз\w*\s+в|один|одного|"
                   r"должн\w*|быть|допуска\w*|в\s+течени\w*)\s*$", "", s).strip(" ,;:—–-|")
    s = s.strip(" ,;:—–-|")
    return s[:1].upper() + s[1:] if s else s


def display_name(phrase: str, attr: str = "") -> str:
    """Имя показателя для каталога: регистр как в предложении, начальное слово-группа в именительном падеже
    («Ресурса» → «Ресурс», «Осевого люфта» → «Осевой люфт»), параметр в начале, если фраза начинается не с него
    («для подшипника …» → «Люфт: для подшипника …»)."""
    p = re.sub(r"\s+", " ", phrase or "").strip(" ,;:—–-|«»\"")
    letters = [ch for ch in p if ch.isalpha()]
    if letters and sum(ch.isupper() for ch in letters) > 0.6 * len(letters):
        # строки таблиц ЗАГЛАВНЫМИ: слова — в строчные, обозначения с цифрами не трогаем
        p = re.sub(r"(?<![\w.\-])[А-ЯЁ]{4,}(?![\w.\-])", lambda m: m.group(0).lower(), p)
    words = list(re.finditer(r"[А-Яа-яЁё]+", p))
    starts_with_noun = False
    repl = []
    for w in words[:4]:
        if w.start() > 0 and not p[:w.start()].strip() == "" and not repl and not starts_with_noun:
            break
        par = nlp.morph().parse(w.group(0).lower())[0]
        if not ({"NOUN", "ADJF", "PRTF"} & set(str(par.tag).replace(",", " ").split())):
            break
        if par.tag.case and par.tag.case != "nomn":
            inf = par.inflect({"nomn"})
            if inf:
                repl.append((w.start(), w.end(), inf.word))
        if "NOUN" in par.tag:
            starts_with_noun = True
            break
    for a, b, word in reversed(repl):
        orig = p[a:b]
        word = word.capitalize() if orig[:1].isupper() else word
        p = p[:a] + word + p[b:]
    if attr and not starts_with_noun:
        p = f"{attr.capitalize()}: {p[:1].lower() + p[1:]}" if p else attr.capitalize()
    return p[:1].upper() + p[1:] if p else p


def id_key(phrase: str) -> str:
    """Обозначение изделия — первое обозначение с цифрами во фразе: «насоса НП-89» → «нп89».
    Устойчиво к пробелам OCR: «6-3056204 У» = «6-3056204У», «6 3056204У» = «6-3056204У»;
    уточнения в скобках и вторые обозначения («ЕТУ 100/3») не учитываются — имя может быть обрезано."""
    p = re.sub(r"(\d)\s+([А-ЯЁA-Z])(?![\wА-Яа-яЁё])", r"\1\2", phrase or "")
    p = re.sub(r"(?<![\d\w])(\d)\s+(\d{4,})", r"\1-\2", p)
    ids = re.findall(r"[\w\-/.]*\d[\w\-/.]*", p)
    return re.sub(r"[^0-9a-zа-яё]", "", ids[0].lower()) if ids else ""


# слова-«рамки» перед параметром: «ограничение ресурса», «превышение температуры» — параметр остаётся главным
HEAD_LIGHT = LIGHT_NOUNS | {"ограничение", "предел", "норма", "показатель", "параметр", "назначение", "установление",
                            "изменение", "снижение", "увеличение", "повышение", "превышение", "понижение", "значение"}


def _is_gen_only(word: str) -> bool:
    ps = [p for p in nlp.morph().parse(word.lower()) if p.tag.POS == "NOUN" and p.score >= 0.05]
    return bool(ps) and all(p.tag.case in ("gent", "gen2") for p in ps)


def _is_nounlike(word: str) -> bool:
    if not re.fullmatch(r"[А-Яа-яЁё\-]+", word) or nlp.lemma(word) in nlp.STOP:
        return False
    p = nlp.morph().parse(word.lower())[0]
    return p.tag.POS in ("NOUN", "ADJF", "PRTF")


def _genitive_head(toks: list, k: int) -> int | None:
    """Параметр в родительном падеже после другого существительного — это не параметр, а часть объекта:
    «выступ штифта индикатора износа» — показатель «выступ», а не «износ». Возвращает индекс начала
    именной группы (главного слова с определениями) или None, если слово k само главное."""
    if k == 0 or not _is_gen_only(toks[k][0]):
        return None
    j = k - 1
    while j >= 0 and _is_nounlike(toks[j][0]) and nlp.lemma(toks[j][0]) not in nlp.ACTIONS | HEAD_LIGHT:
        j -= 1
    start = j + 1
    if start == k or not any(nlp.morph().parse(toks[x][0].lower())[0].tag.POS == "NOUN" for x in range(start, k)):
        return None
    return start


def _subject_tail(left: str, dim: str | None = None) -> str:
    """Подлежащее — ближайший к значению фрагмент: обрезаем по переносам строк, колонкам таблиц (3+ пробела)
    и концам предложений, но набираем сегменты, пока не встретится параметр или ≥3 значимых слова."""
    # если параметр назван в пределах предложения — подлежащее начинается с упоминания параметра,
    # совместимого с размерностью значения («проверка давления … раз в 30 сут» — параметр не «давление»)
    toks = nlp.tokens(left)
    for k, (w, a, b) in enumerate(toks):
        lw = nlp.lemma(w)
        if lw in nlp.ATTRIBUTES and nlp.attr_fits(nlp.ATTRIBUTES[lw], dim) \
                and not (lw == "момент" and k and toks[k - 1][0].lower() == "на"):
            seg_start = max((m.end() for m in re.finditer(r"\n|\s{3,}|;\s|\.\s|\||,|:", left[:a])), default=0)
            seg_toks = [t for t in toks if t[1] >= seg_start]
            ks = next((i for i, t in enumerate(seg_toks) if t[1] == a), None)
            g = _genitive_head(seg_toks, ks) if ks is not None else None
            if g is not None:
                a = seg_toks[g][1]   # начинаем с главного слова именной группы
                return " ".join(re.sub(r"\s+", " ", left[a:]).split()[:14])
            words = re.sub(r"\s+", " ", left[a:]).split()[:10]
            if not [x for x in nlp.content_lemmas(left[b:]) if x not in nlp.ATTRIBUTES]:
                # после параметра объекта нет — объект стоит перед ним: «Затянуть гайки крепления колеса моментом …»
                obj = [w for w, _, _ in nlp.tokens(left[seg_start:a])
                       if nlp.morph().parse(w.lower())[0].tag.POS not in ("INFN", "VERB", "NPRO", "PRCL")]
                if len([w for w in obj if nlp.lemma(w) not in nlp.STOP]) >= 2:
                    return " ".join(obj[-8:] + re.sub(r"\s+", " ", left[a:]).split()[:4])
            if True:
                # прихватить определение перед параметром («радиальный зазор», «рабочая температура»)
                pre = re.split(r"\n|\s{3,}|;\s|\.\s|\||,", left[:a])[-1].split()[-2:]
                pre = [x for x in pre if nlp.lemma(x) not in nlp.STOP and re.search(r"[а-яё]", x.lower())
                       and nlp.lemma(x).endswith(("ый", "ий", "ой"))]
                return " ".join(pre + words)
            break
    segs = re.split(r"\n|\s{3,}|;\s|\.\s|\|", left)
    acc = ""
    for seg in reversed(segs[-4:]):
        acc = (seg + " " + acc).strip() if acc else seg.strip()
        lem = nlp.content_lemmas(acc)
        if any(l in nlp.ATTRIBUTES for l in lem) or len(lem) >= 3:
            break
    words = acc.split()
    return " ".join(words[-14:])


def _attr_entity(phrase: str, dim: str | None = None) -> tuple[str, str, list[str]]:
    """Из фразы-подлежащего выделить параметр (атрибут) и леммы объекта."""
    attr = ""
    attr_surface = ""
    ent = []
    prev = ""
    toks = nlp.tokens(phrase)
    compound = next((k for k in range(len(toks)-1)
                     if [nlp.lemma(toks[k][0]), nlp.lemma(toks[k+1][0])] == ["сила", "ток"]), None)
    if compound is not None and nlp.attr_fits("ток", dim):
        attr = "ток"
        attr_surface = phrase[toks[compound][1]:toks[compound+1][2]]
    else:
        compound = None
    for k, (w, _, _) in enumerate(toks):
        if compound is not None and k in (compound, compound+1):
            continue
        l = nlp.lemma(w)
        if l == "момент" and prev == "на":
            l = "момент_"
        prev = w.lower()
        if not attr and l in nlp.ATTRIBUTES and nlp.attr_fits(nlp.ATTRIBUTES[l], dim) \
                and _genitive_head(toks, k) is None:
            attr = nlp.ATTRIBUTES[l]
            attr_surface = w
            continue
        if l in nlp.STOP or re.fullmatch(r"\d+(?:[.,]\d+)?", l):
            continue
        if attr == "момент затяжки" and l == "затяжка":
            continue
        if l == "момент_":
            continue
        ent.extend(x for x in nlp.expand_lemmas(w) if x not in nlp.STOP)
    return attr, attr_surface, ent


# «предельный износ — 1,5 мм» = «износ не более 1,5 мм»: квалификатор задаёт границу, а не другой показатель
QUALIFIERS = {"предельный", "номинальный", "расчётный", "расчетный", "рабочий", "пусковой", "испытательный",
              "аварийный", "критический", "остаточный", "начальный", "конечный"}
LIMIT_MAX = {"предельный", "допустимый", "максимальный", "наибольший", "предельно", "допускаемый"}
LIMIT_MIN = {"минимальный", "наименьший"}
PERIOD_CUE_RE = re.compile(r"кажд\w+|через|раз\w*\s+в|не\s+реже|не\s+чаще|периодичн|ежегодн|ежемесячн|ежедневн|"
                           r"ежеквартальн|еженедельн", re.I)
DEADLINE_RE = re.compile(r"в\s+течени\w+|не\s+позднее|в\s+срок|за\s*$", re.I)
# родовое слово, с которого начинается определение («X — совокупность / устройство / время от … до …»)
GENUS_RE = re.compile(r"(?:совокупность|комплекс|устройство|время\s+от|период\s+(?:от|времени)|промежуток|процесс|"
                      r"состояние|способность|свойство|часть|документ|величина|наработка\s+(?:от|между|до))\b", re.I)
REF_COND_RE = re.compile(r"(?i)при\s+(?:нормальн\w+\s+)?температур\w*(?:\s+(?!ниже|выше|более|менее|свыше|до|от|не\b|минус)[а-яё]+){0,3}"
                         r"\s+[+]?\d+(?:[.,]\d+)?\s*°\s*[CС]")
GENERIC_COND = {"период", "время", "ход", "проведение", "условие", "выполнение", "достижение"}


DOC_KIND_WORDS = {"программа", "инструкция", "регламент", "стандарт", "норма", "правило", "отчёт", "отчет", "протокол",
                  "технический", "технологический", "методика", "руководство", "требование", "условие", "директива",
                  "лётный", "летный", "годность", "организация", "общий", "положение", "синтетический"}


def doc_title_obj(doc: Document) -> list:
    """Предмет документа из названия: «Программа проверки датчиков дыма ДДО-4» → проверка, датчик, дым."""
    return [l for l in nlp.content_lemmas(doc.title) if l not in DOC_KIND_WORDS and not re.search(r"\d", l)][:4]


def _title_lemmas(doc: Document) -> set:
    tl = getattr(doc, "_title_lemmas", None)
    if tl is None:
        body_title = next((f.text for f in doc.fragments if not f.is_header), "")
        tl = set(nlp.content_lemmas(f"{doc.title} {body_title[:200]}"))
        doc._title_lemmas = tl
    return tl


DIM_DEFAULT_ATTR = {
    "length": "размер", "mass": "масса", "pressure": "давление", "temperature": "температура",
    "calendar": "срок", "duration": "продолжительность", "flight_hours": "наработка", "cycles": "наработка",
    "torque": "момент затяжки", "force": "усилие", "volume": "объём", "flow": "расход", "speed": "скорость",
    "frequency": "частота", "percent": "доля", "angle": "угол", "voltage": "напряжение", "current": "ток",
    "power": "мощность", "count": "количество",
}


WORD_NUM_RE = re.compile(r"(?<![\wА-Яа-яЁё])(" + "|".join(sorted(units.NUM_WORDS, key=len, reverse=True))
                         + r")(?![\wА-Яа-яЁё])", re.I)
# «один раз в год», «раз в полгода» — число 1 подразумевается; «ежегодно» — единица с подразумеваемым числом
IMPLIED_RE = re.compile(r"(?<![\wА-Яа-яЁё])(?:(?P<cnt>один|одного|1|два|две|двух|2|три|трёх|трех|3|четыре|4)\s+)?раз(?:а)?\s+в\s+"
                        r"(?=(?:год|месяц|сутки|неделю|квартал|полгода|полугодие)(?![\wА-Яа-яЁё]))"
                        r"|(?<![\wА-Яа-яЁё])(?=(?:ежегодн|ежемесячн|ежедневн|ежесуточн|ежеквартальн|еженедельн))", re.I)


class _Num:
    """Найденное число: цифрами, словом («шесть») или подразумеваемое («раз в год»)."""

    def __init__(self, start: int, end: int, text: str, implied: bool = False, prefix: int | None = None):
        self._s, self._e, self._t = start, end, text
        self.implied = implied
        self.prefix = start if prefix is None else prefix

    def start(self):
        return self._s

    def end(self):
        return self._e

    def group(self, _=0):
        return self._t


PERIOD_PREFIX_RE = re.compile(r"(?:(?:(?:один|одного|1)\s+)?раз(?:а)?\s+в|(?:через\s+)?кажд\w+|через)\s+$", re.I)


def _numbers(sent: str) -> list[_Num]:
    found = []
    from .english import is_english
    english_numbers = is_english(sent)
    # Consume the whole literal, including exponent/fraction. Never recover its tail.
    decimal = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?|\.\d+)"
    literal = rf"[+−-]?(?:\d+\s*/\s*[1-9]\d*|{decimal}(?:[eE][+−-]?\d+)?)"
    number_re = re.compile(rf"(?<![\w.,/\-+])({literal})(?![\w.,/]|[eE][+−-])") if english_numbers else NUM_RE
    for m in number_re.finditer(sent):
        pm = PERIOD_PREFIX_RE.search(sent[max(0, m.start() - 30):m.start()])
        prefix = m.start() - (len(sent[max(0, m.start() - 30):m.start()]) - pm.start()) if pm else None
        number = m.group(1)
        if english_numbers and re.fullmatch(r"[+−-]?\d{1,3}(?:,\d{3})+(?:\.\d+)?", number):
            number = number.replace(',', '')
        found.append(_Num(m.start(), m.end(), number, prefix=prefix))
    for m in ([] if english_numbers else SIGNED_RE.finditer(sent)):
        found.append(_Num(m.start(), m.end(), m.group(1)))
    for m in WORD_NUM_RE.finditer(sent):
        u = units.match_unit(sent[m.end():].lstrip())
        if u and u[0].dim != "count" and sent[m.end():m.end() + 1].isspace():
            found.append(_Num(m.start(), m.end(), m.group(1)))
    for m in IMPLIED_RE.finditer(sent):
        cnt = units.parse_number(m.group("cnt")) if m.group("cnt") else 1.0
        found.append(_Num(m.end(), m.end(), f"{1 / cnt:.6g}", implied=True, prefix=m.start()))
    found.sort(key=lambda n: n.start())
    return found


def find_values(sent: str) -> list[dict]:
    """Найти в предложении числа с единицами измерения (и диапазоны, допуски ±)."""
    out = []
    for m in _numbers(sent):
        if out and m.start() < out[-1]["end"]:
            continue
        a = m.start()
        # номер документа/изделия: «НП-89», «4143-005», «45.020-2024»
        if not m.implied and a > 0 and sent[a - 1] in "-–/" and a > 1 and sent[a - 2].isalnum():
            continue
        try:
            num1 = units.parse_number(m.group(1))
        except (ValueError, ZeroDivisionError, OverflowError):
            continue
        if not math.isfinite(num1):
            continue
        j = m.end()
        num2 = None
        rm = RANGE_SEP_RE.match(sent, j)
        if rm:
            from .english import is_english
            offset = 0
            if is_english(sent):
                m2 = next(iter(_numbers(sent[rm.end():])), None)
                if m2 and m2.start() != 0:
                    m2 = None
                offset = rm.end()
            else:
                m2 = NUM2_RE.match(sent, rm.end())
            if m2:
                rest = sent[offset + m2.end():]
                u2 = units.match_unit(rest.lstrip())
                if u2:
                    num2 = units.parse_number(m2.group(1))
                    j = offset + m2.end()
        tol = None
        pre_tol = re.match(r"\s*[±+]\s*(\d+(?:[.,]\d+)?)(?=\s*[^\d\s])", sent[j:])
        if pre_tol and num2 is None:   # «12,0 ± 0,1 мм»
            tol = units.parse_number(pre_tol.group(1))
            j += pre_tol.end()
        rest = sent[j:]
        # Literal table separators may stand between a value and its unit cell.
        gap = re.match(r"\s*(?:[|\t]\s*)?", rest).group()
        ws = len(gap)
        u = units.match_unit(rest[ws:])
        if not u:
            continue
        unit, ulen = u
        if unit.key == "yr" and not m.implied and 1900 <= num1 <= 2100 and num2 is None:
            continue   # «2019 года», «от 20.10.2021 г.» — дата, а не срок
        if unit.key == "yr" and re.fullmatch(r"г\.?", rest[ws:ws + ulen]) and \
                re.search(r"(?i)масс|вес|заряд|навеск", sent[max(0, a - 80):a]):
            unit = units.match_unit("г")[0]   # «масса заряда — 9500 г.» — граммы, а не годы
        if unit.dim == "count" and re.match(r"\s+в\s", rest[ws + ulen:]):
            continue   # «2 раза в год» — кратность, а не количество
        if unit.key == "yr" and not m.implied and 1900 <= num1 <= 2100 and num2 is None:
            continue   # «2019 года», «от 20.10.2021 г.» — дата, а не срок
        if unit.key == "l" and re.search(r"(?i)(?:\bна|приложени\w*:?)\s*$", sent[max(0, a - 15):a]):
            continue   # «Приложение: … на 17 л.» — листы, а не литры
        if "\n" in rest[:ws] and (ulen < 4 or not re.match(r"[а-яё]", rest.lstrip())):
            continue   # короткая единица на другой строке — скорее колонка таблицы или инициалы; «300\nчасов» — перенос
        after = rest[ws:][ulen:]
        if ulen == 1 and re.match(r"\.\s?[А-ЯЁA-Z]", after):
            continue   # «А.Н.» — инициалы, а не ампер
        uend = j + ws + ulen
        tm = None if tol is not None else re.match(r"\s*±\s*(\d+(?:[.,]\d+)?)", sent[uend:])
        if tm:
            tol = units.parse_number(tm.group(1))
            um2 = units.match_unit(sent[uend + tm.end():].lstrip())
            uend += tm.end() + ((len(sent[uend + tm.end():]) - len(sent[uend + tm.end():].lstrip())) + um2[1] if um2 else 0)
        left = sent[max(0, a - 40):a]
        bound = "eq"
        bstart = a
        bm = BOUND_MAX_RE.search(left)
        bn = BOUND_MIN_RE.search(left)
        wait = WAIT_MIN_RE.search(left) or WAIT_MAX_RE.search(left)
        post = None if num2 is not None or tol is not None else (POST_MAX_RE.match(sent, uend) or POST_MIN_RE.match(sent, uend))
        if wait and num2 is None:
            bound = "min" if wait.re is WAIT_MIN_RE else "max"
            bstart = a - (len(left) - wait.start())
        elif post:
            bound = "max" if post.re is POST_MAX_RE else "min"
            uend = post.end()
        elif num2 is not None:
            bound = "range"
            fm = re.search(r"(?:от|from|between)\s*$", left)
            if fm:
                bstart = a - (len(left) - fm.start())
        elif bm and (not bn or bm.start() <= bn.start()) and not TARGET_RE.search(left):
            bound = "max"
            bstart = a - (len(left) - bm.start())
        elif bn:
            bound = "min"
            bstart = a - (len(left) - bn.start())
        if tol is not None:
            bound = "tol"
        if bound == "eq" and m.prefix < a:
            bstart = m.prefix   # «один раз в год» — значение целиком
        delta = bool(re.search(r"(?i)(?<![А-Яа-яЁё])на\s*$", sent[max(0, a - 6):a])
                     and re.match(r"(?i)\s*(?:выше|ниже|больше|меньше|превыша|короче|длиннее|раньше|позже)", sent[uend:]))
        if out and out[-1]["unit"].dim == unit.dim and re.fullmatch(r"\s*\(\s*", sent[out[-1]["end"]:bstart]):
            continue   # «18...20 Н·м (1,8...2,0 кгс·м)» — то же значение в других единицах, а не второе требование
        out.append(dict(start=a, end=uend, bstart=bstart, n1=num1, n2=num2, tol=tol, unit=unit,
                        unit_raw=sent[j + ws:j + ws + ulen], bound=bound, wait=bool(wait), delta=delta,
                        lo_open=bound == "min" and bool(re.search(r"(?<!no )(?<!not )\b(?:more than|above)\s*$|(?<![=])>\s*$", left, re.I)),
                        hi_open=bound == "max" and bool(re.search(r"(?<!no )(?<!not )\b(?:less than|below)\s*$|(?<![=])<\s*$", left, re.I))))
    # A conjunction may share its unit: "more than 1 and less than 5 MPa".
    # Reuse the fully parsed final measurement and preserve the literal whole span.
    from .english import is_english
    if is_english(sent):
        shared = re.compile(r"\b(?P<low>more than|above|at least|no less than)\s+(?P<num>[+−-]?(?:\d+(?:[.,]\d+)?|\.\d+)(?:[eE][+−-]?\d+)?)\s+and\s+(?=less than|below|at most|no more than)", re.I)
        for match in shared.finditer(sent):
            for v in out:
                if v['bstart'] == match.end() and v['bound'] == 'max':
                    low=units.parse_number(match['num'])
                    if math.isfinite(low) and low <= v['n1']:
                        v.update(start=match.start('num'),bstart=match.start(),n2=v['n1'],n1=low,bound='range',
                                 lo_open=match['low'].lower() in {'more than','above'})
    return out


ROW_UNIT_RE = re.compile(r"^(?P<name>[^|\t]+?)\s*(?:,\s*|\(\s*)(?P<unit>[^,()|\t\d]{1,14}?)\s*\)?\s*(?:\||\t+)\s*"
                         r"(?P<num>\d{1,3}(?:[   ]\d{3})+(?:[.,]\d+)?|\d+(?:[.,]\d+)?)\s*(?:\||\t|$)")


def _header_unit_values(sent: str) -> list[dict]:
    """Строка таблицы, где единица стоит в названии параметра: «Наработка ВСУ, ч | 1 420»."""
    if "|" not in sent and "\t" not in sent:
        return []   # без разделителя ячеек шаблон не совпадёт, а на длинном предложении он перебирает O(n²)
    m = ROW_UNIT_RE.match(sent)
    if not m:
        return []
    u = units.match_unit(m.group("unit"))
    if not u or u[1] < len(m.group("unit").rstrip(". ")) or u[0].dim == "count":
        return []
    return [dict(start=m.start("num"), end=m.end("num"), bstart=m.start("num"), n1=units.parse_number(m.group("num")),
                 n2=None, tol=None, unit=u[0], unit_raw=m.group("unit"), bound="eq")]


def _interval(v: dict) -> tuple[float, float, float]:
    u = v["unit"]
    b1 = units.to_base(v["n1"], u)
    if v["bound"] == "range":
        b2 = units.to_base(v["n2"], u)
        return min(b1, b2), max(b1, b2), b1
    if v["bound"] == "tol":
        t = v["tol"] * u.factor
        return b1 - t, b1 + t, b1
    if v["bound"] == "max":
        return float("-inf"), b1, b1
    if v["bound"] == "min":
        return b1, float("inf"), b1
    return b1, b1, b1


BOUND_LABEL = {"eq": "", "max": "не более ", "min": "не менее ", "range": "", "tol": ""}


def value_display(c: Claim) -> str:
    base = units.BASE.get(c.dim, "")
    if c.bound == "range":
        body = f"{units.fmt(c.lo)}…{units.fmt(c.hi)}"
        if c.lo_open or c.hi_open:
            body = ('(' if c.lo_open else '[') + body + (')' if c.hi_open else ']')
        return f"{body} {base}"
    if c.bound == "tol":
        return f"{units.fmt(c.value_num)} ± {units.fmt((c.hi - c.lo) / 2)} {base}"
    label = "менее " if c.hi_open else "более " if c.lo_open else BOUND_LABEL[c.bound]
    return f"{label}{units.fmt(c.value_num)} {base}".strip()


def extract_document(doc: Document, registry: dict | None = None, start_id: int = 1) -> list[Claim]:
    claims: list[Claim] = []
    n = start_id
    for fr in doc.fragments:
        if fr.is_header:
            continue
        new = extract_fragment(doc, fr, registry or {})
        subj = sorted(_title_lemmas(doc) - DOC_KIND_WORDS)
        for c in new:
            c.doc_subject = subj
            c.claim_id = f"CLM-{n:04d}"
            n += 1
            c.in_force = doc.in_force
        claims.extend(new)
    return claims


def extract_fragment(doc: Document, fr: Fragment, registry: dict) -> list[Claim]:
    s = fr.text
    base = fr.start
    loc = location_label(fr)
    common = dict(doc_id=doc.doc_id, frag_id=fr.frag_id, location=loc, clause=fr.clause, line_no=fr.line_no,
                  quote=s, quote_start=fr.start, quote_end=fr.end, context=fr.paragraph, section=fr.section)
    out: list[Claim] = []

    # 1) термины
    is_terms_section = bool(re.search(r"термин|определени|глоссари", fr.section, re.I))
    tm = re.match(r"^(?:Термин:\s*)?([А-ЯЁа-яёA-Z][А-ЯЁа-яёA-Za-z0-9\-]*(?:\s+[а-яёa-zА-ЯЁA-Z0-9\-]+){0,6}(?:\s*\([А-ЯЁA-Z]{2,8}\))?)\s+[—–]\s+(.{8,})$", s)
    if tm and s.startswith("Термин:"):
        is_terms_section = True
    if tm and not is_terms_section and GENUS_RE.match(tm.group(2)) and not re.search(r"\d", tm.group(1)):
        is_terms_section = True   # «Основная гидросистема — совокупность …» — определение вне раздела терминов
    if not tm and is_terms_section:
        tm = re.match(r"^([А-ЯЁа-яёA-Za-z][А-ЯЁа-яёA-Za-z0-9\-]*(?:\s+[а-яёa-zА-ЯЁA-Z0-9\-]+){0,4})\s*(?:[—–]|:)\s+(.{8,})$", s)
    pm = re.search(r"(?i)под\s+(?:термином\s+)?[«\"]?([^«»\"]{3,60}?)[»\"]?\s+понима\w+\s+(.{8,})$", s)
    om = re.search(r"(?i)термин\s+[«\"]([^«»\"]{3,60})[»\"][^.]{0,60}?\s(?:означает|обозначает|понимается\s+как)\s+(.{8,})$", s)
    if om and not pm:
        pm = om
    if not tm and not pm and is_terms_section:
        # Определение в повествовательной форме, с буквальными координатами.
        pm = re.match(r"(?i)^(?:в\s+настоящем\s+(?:отчёте|отчете|документе)\s+)?"
                      r"(.{3,70}?)\s+((?:отсчитывается|означает|представляет\s+собой|определяется\s+как)\s+.{8,})$", s)
    if (tm and is_terms_section) or pm:
        term, definition = (tm.group(1), tm.group(2)) if (tm and is_terms_section) else (pm.group(1), pm.group(2))
        key = nlp.content_lemmas(re.sub(r"\s*\([А-ЯЁA-Z]{2,8}\)", "", term))
        out.append(Claim(claim_id="", kind="term", attribute="определение термина", attribute_surface=term,
                         entity=term, name=f"Термин «{term.strip()}»", key_attr="термин", key_entity=key,
                         definition=definition.strip().rstrip("."), value_raw=definition.strip(),
                         value_start=base + s.find(definition), value_end=base + s.find(definition) + len(definition),
                         value_type="text", dim="text", value_display=definition.strip().rstrip("."),
                         confidence=0.85, **common))
        return out

    # 2) ссылки на редакции
    supersession = bool(SUPERSESSION_RE.search(s))
    own_key = _code_key(doc.doc_code) if doc.doc_code else None
    for code_key, info in registry.items():
        for rm in info["regex"].finditer(s):
            rev = rm.group("y") or rm.group("r") or ""
            if not rev and info.get("cancelled_by") and info["cancelled_by"] != doc.doc_id:
                # упоминание документа, отменённого другим документом корпуса («Основание: ДЛГ-2023-11»)
                out.append(Claim(claim_id="", kind="reference", attribute="ссылка на документ",
                                 entity=info["code"], name=f"Ссылка на {info['code']}", key_attr="ссылка",
                                 key_entity=[code_key], value_raw=rm.group(0), value_start=base + rm.start(),
                                 value_end=base + rm.end(), num_start=base + rm.start(), num_end=base + rm.end(),
                                 ref_code=info["code"], ref_rev="", value_type="reference", dim="reference",
                                 value_display=f"{info['code']} (отменён)",
                                 condition="упоминание в контексте замены/отмены" if supersession else "",
                                 condition_key=["__supersession__"] if supersession else [],
                                 confidence=0.9, **common))
                continue
            if not rev:
                continue
            out.append(Claim(claim_id="", kind="reference", attribute="ссылка на редакцию",
                             entity=info["code"], name=f"Ссылка на {info['code']}", key_attr="ссылка",
                             key_entity=[code_key], value_raw=rm.group(0), value_start=base + rm.start(),
                             value_end=base + rm.end(), num_start=base + rm.start(), num_end=base + rm.end(),
                             ref_code=info["code"], ref_rev=rev, value_type="reference", dim="reference",
                             value_display=f"{info['code']} ред. {rev}",
                             condition="упоминание в контексте замены/отмены редакции" if supersession else "",
                             condition_key=["__supersession__"] if supersession else [],
                             confidence=0.95, **common))

    # 2б) ссылка по названию документа корпуса: «… на основании Регламента технического обслуживания шасси, редакция 2»
    for rm in REV_MENTION_RE.finditer(s):
        if any(c.kind == "reference" and c.value_start <= base + rm.start() < c.value_end for c in out):
            continue
        left = set(nlp.content_lemmas(s[max(0, rm.start() - 200):rm.start()]))
        best = None
        for code_key, info in registry.items():
            if code_key == own_key:
                continue
            for did, tl in info.get("titles", []):
                if did == doc.doc_id:
                    continue
                score = len(tl & left) / len(tl)
                if score >= 0.75 and (best is None or score > best[0]):
                    best = (score, code_key, info)
        if best:
            _, code_key, info = best
            rev = rm.group(1)
            out.append(Claim(claim_id="", kind="reference", attribute="ссылка на редакцию",
                             entity=info["code"], name=f"Ссылка на {info['code']}", key_attr="ссылка",
                             key_entity=[code_key], value_raw=rm.group(0), value_start=base + rm.start(),
                             value_end=base + rm.end(), num_start=base + rm.start(), num_end=base + rm.end(),
                             ref_code=info["code"], ref_rev=rev, value_type="reference", dim="reference",
                             value_display=f"{info['code']} ред. {rev} (по названию документа)",
                             condition="упоминание в контексте замены/отмены редакции" if supersession else "",
                             condition_key=["__supersession__"] if supersession else [],
                             confidence=round(0.85 * best[0], 2), **common))

    from .english import extract_english, is_english
    if is_english(s):
        return out + extract_english(doc, fr)

    # 3) числовые параметры
    cspans = condition_spans(s)
    all_vals = find_values(s)
    # «через 45 минут после остановки самолёта» — событие, от которого отсчитывается срок, а не условие применения
    time_ends = [v["end"] for v in all_vals if v["unit"].dim in ("duration", "calendar")]
    cspans = [(a, b) for a, b in cspans
              if not (re.match(r"(?i)после|с\s+момента", s[a:b]) and any(0 <= a - e <= 2 for e in time_ends))]
    vals = [v for v in all_vals if not _in_spans(v["start"], cspans)]
    if not vals:
        vals = _header_unit_values(s)
    forbid = False
    trigger = ""
    if not vals and all_vals:
        # единственное значение предложения стоит в условии с параметром — это и есть требуемое значение:
        # «Допускается работа … при температуре жидкости до 105 °C», «выброс масок … при высоте не более 4 300 м»,
        # «Тормоз допускается к эксплуатации, если выступ штифта … не менее 0,5 мм» (придаточное со своим сказуемым)
        own = [(a, b) for a, b in cspans if any(a <= v["start"] < b for v in all_vals)
               and (any(nlp.lemma(w) in nlp.ATTRIBUTES for w, _, _ in nlp.tokens(s[a:b])) or SUBORD_RE.match(s[a:b]))]
        if own:
            cspans = [sp for sp in cspans if sp not in own]
            vals = [v for v in all_vals if any(a <= v["start"] < b for a, b in own)]
            # «при температуре выше +10 °C включение запрещается», «подлежит замене, если выступ менее 1,0 мм» —
            # значение задаёт запретную область, а не допустимую
            main = _strip_spans(s, own)
            forbid = detect_modality(main) == "prohibited" or bool(REJECT_RE.search(main))
            trigger = "forbid" if forbid else ("may" if detect_modality(main) in ("may", "may_not") else "must")
    prev_end = 0
    prev_attr = None
    sent_mod = detect_modality(s)
    prev_ent = None
    for idx, v in enumerate(vals):
        unit = v["unit"]
        left = s[prev_end:v["bstart"]]
        left_clean = _strip_spans(left, [(a - prev_end, b - prev_end) for a, b in cspans if b > prev_end])
        phrase = _clean_name(_subject_tail(left_clean, unit.dim))
        attr, attr_surface, ent = _attr_entity(phrase, unit.dim)
        if not attr and prev_attr and nlp.attr_fits(nlp.ATTRIBUTES.get(prev_attr[0], prev_attr[0]), unit.dim):
            # «… люфта для подшипника A — не более 0,014 мм, для подшипника B не более 0,035 мм»
            attr, attr_surface = prev_attr
        if not ent and prev_ent and not nlp.content_lemmas(left_clean):
            # «замена … каждые 1000 ч, но не реже одного раза в 2 года» — тот же объект
            ent, phrase = prev_ent
        if not ent and not attr:
            # подлежащее справа: «12 мес. — периодичность …»
            right_end = vals[idx + 1]["bstart"] if idx + 1 < len(vals) else len(s)
            phrase = _clean_name(_strip_spans(s[v["end"]:right_end], [(a - v["end"], b - v["end"]) for a, b in cspans]))
            attr, attr_surface, ent = _attr_entity(phrase, unit.dim)
        if not ent and any(b <= v["bstart"] and len(s[b:v["bstart"]].split()) <= 2 for a, b in cspans):
            prev_end = v["end"]
            continue   # значение уточняет условие, а не задаёт показатель
        if ent and set(ent) <= nlp.ACTIONS and doc_title_obj(doc) and attr in ("", "периодичность", "срок", "наработка", "продолжительность"):
            ent = ent + [l for l in doc_title_obj(doc) if l not in ent]   # объект — предмет документа
        attr_known = bool(attr)
        if not attr_known and not any(re.search(r"[а-яё]{3,}", l) for l in ent):
            prev_end = v["end"]
            continue   # ни параметра, ни объекта (обрывки таблиц, номера) — не показатель
        if not attr:
            attr = DIM_DEFAULT_ATTR.get(unit.dim, "значение")
        if v.get("wait") and unit.dim in ("duration", "calendar") and attr in ("", "продолжительность", "периодичность",
                                                                              "срок", "время"):
            attr, attr_known = "время", True   # «повторный запуск — не ранее чем через 15 мин»: выдержка перед действием
        # срок/наработка при действии над объектом («осмотр … каждые 500 циклов», «срок замены масла — 24 мес.»)
        # — это периодичность работы
        if unit.dim in ("calendar", "duration", "flight_hours", "cycles") and attr in (
                "срок", "периодичность", "наработка", "продолжительность") and (attr == "срок" or not attr_known):
            cue = s[max(0, v["bstart"] - 40):v["start"] + 1]
            if (any(l in nlp.ACTIONS for l in ent) or PERIOD_CUE_RE.search(cue)) and not DEADLINE_RE.search(cue):
                attr, attr_known = "периодичность", True
        bound_override = None
        plem = {nlp.lemma(w) for w, _, _ in nlp.tokens(phrase)} | \
            {nlp.lemma(w) for w, _, _ in nlp.tokens(re.sub(r"\s+", " ", left_clean)[-80:]) if nlp.lemma(w) in LIMIT_MAX | LIMIT_MIN}
        if plem & LIMIT_MAX or plem & LIMIT_MIN:
            # «допустимый / максимальный» — это граница того же показателя; «предельный» остаётся отдельным
            # показателем (предельное значение ≠ эксплуатационный допуск), но тоже задаёт границу
            ent = [l for l in ent if l not in (LIMIT_MAX | LIMIT_MIN) - {"предельный"}]
            if v["bound"] == "eq":
                bound_override = "max" if plem & LIMIT_MAX else "min"
        # единица в шапке таблицы («Наработка ВСУ, ч | 1 420», «Объём, мл») — не часть названия показателя
        unit_words = {nlp.lemma(w) for w, _, _ in nlp.tokens(v.get("unit_raw") or "")}
        if unit_words:
            ent = [l for l in ent if l not in unit_words]
        cond_text = "; ".join(s[a:b].strip().rstrip(".") for a, b in cspans)
        cond_key = sorted(set(nlp.content_lemmas(cond_text)))
        cond_ctx = []
        if cond_key and set(cond_key) - GENERIC_COND and set(cond_key) - GENERIC_COND <= _title_lemmas(doc):
            cond_ctx, cond_key = cond_key, []   # условие повторяет предмет документа («при запуске» в инструкции по запуску)
        if REF_COND_RE.fullmatch(cond_text.strip()):
            cond_key = []   # «при температуре окружающего воздуха 20 °C» — нормальные условия измерения, а не область применения
        if cond_key and set(cond_key) <= {"достижение"}:
            cond_key = []   # «при достижении высоты 15 000 футов» — само значение и есть порог, отдельного условия нет
        if bound_override:
            v = dict(v, bound=bound_override)
        lo, hi, center = _interval(v)
        value_raw = s[v["bstart"]:v["end"]]
        c = Claim(claim_id="", kind="numeric", attribute=attr, attribute_surface=attr_surface,
                  entity=phrase, name=display_name(phrase, attr), key_attr=attr, key_entity=ent,
                  condition=cond_text, condition_key=cond_key, cond_ctx=cond_ctx, value_raw=value_raw,
                  value_start=base + v["bstart"], value_end=base + v["end"],
                  num_start=base + v["start"], num_end=base + v["end"], unit_raw=v["unit_raw"],
                  unit_key=unit.key, unit_label=unit.label, dim=unit.dim, bound=v["bound"], lo=lo, hi=hi,
                  value_num=center, modality=sent_mod,
                  value_type={"range": "range", "tol": "range"}.get(v["bound"], "duration" if unit.dim in ("calendar", "duration", "flight_hours", "cycles") else "number"),
                  confidence=(0.92 if attr_known else 0.8) if ent else 0.6, attr_known=attr_known, **common)
        c.value_display = value_display(c)
        c.key_ids = id_key(phrase)
        c.multi = sum(1 for w in vals if w["unit"].dim == unit.dim) > 1
        c.num_raw = v["n1"]
        c.forbid = forbid
        c.trigger = trigger
        c.wait = bool(v.get("wait"))
        c.cond_parts = [p for p in (sorted(set(nlp.content_lemmas(s[a:b]))) for a, b in cspans) if p] if cond_key else []
        if v.get("delta"):
            c.quals = sorted(set(c.quals) | {"разность"})   # «не менее чем на 10 °C выше температуры замерзания» — запас
        c.head = _heads(phrase)[:1]
        if attr_surface:
            toks = [nlp.lemma(w) for w, _, _ in nlp.tokens(phrase)]
            k = next((i for i, (w, _, _) in enumerate(nlp.tokens(phrase)) if w == attr_surface.split()[0]), None)
            if k is not None:
                c.quals = sorted(set(c.quals) | {l for l in toks[max(0, k - 2):k] if l in QUALIFIERS})
        out.append(c)
        prev_end = v["end"]
        if attr_known:
            prev_attr = (attr, attr_surface)
        if ent:
            prev_ent = (ent, phrase)

    # 4) модальность требований и списковые значения (да / нет, обязательно / не требуется)
    yn = YESNO_RE.match(s) if not vals else None
    mod = YESNO_MOD.get(yn.group("val").lower(), "") if yn else ""
    if yn and not mod:
        mod = "may_not" if re.match(r"(?i)не\s+\w+ется$", yn.group("val")) else detect_modality(yn.group("val"))
    use = bool(yn and mod)
    if not use and sent_mod and not META_RE.match(s) and not any(c.kind == "reference" for c in out):
        if not vals:
            use = True
            mod = sent_mod
        elif sent_mod in ("prohibited", "may", "may_not"):
            # «Допускается продолжить эксплуатацию … при трещине длиной не более 5 мм» — разрешение действия,
            # а не граница значения («допускается не более 1800 мкм»)
            mm = _modality_match(s)
            if mm and not re.match(r"\s*(?:не\s+)?(?:более|менее|выше|ниже|до\b|свыше|больше|меньше|превыша|"
                                   r"быть|составля|выходить|\d)", s[mm.end():]):
                use = True
                mod = sent_mod
    if use:
        val_spans = [(v["bstart"], v["end"]) for v in vals]
        subj = yn.group("subj") if yn else s
        stripped = _strip_spans(subj, [sp for sp in cspans + val_spans if sp[0] < len(subj)])
        lem = [(w, a, b, l) for w, a, b in nlp.tokens(stripped) for l in nlp.expand_lemmas(w)]
        key = [l for w, a, b, l in lem if l not in nlp.STOP and l not in nlp.MODAL_STOP and not detect_modality(w)
               and not re.fullmatch(r"\d+", l) and not units.match_unit(w)]
        cond_text = "; ".join(s[a:b].strip().rstrip(".") for a, b in cspans)
        cond_key = sorted(set(nlp.content_lemmas(cond_text)))
        cond_ctx = []
        if cond_key and set(cond_key) - GENERIC_COND and set(cond_key) - GENERIC_COND <= _title_lemmas(doc):
            cond_ctx, cond_key = cond_key, []
        if len(set(key) | set(cond_key)) >= 2:
            kept = [(a, b) for w, a, b, l in lem if l in key]
            first_action = next((a for w, a, b, l in lem if l in nlp.ACTIONS), kept[0][0] if kept else 0)
            name_span = stripped[min(first_action, kept[0][0]) if kept else 0:kept[-1][1]] if kept else stripped
            name = display_name(_clean_name(name_span))
            if yn:
                vs, ve = yn.start("val"), yn.end("val")
            else:
                mm = _modality_match(s)
                vs, ve = (mm.start(), mm.start() + len(mm.group(0).rstrip())) if mm else (0, 0)
            heads = _heads(stripped[:len(subj)])
            out.append(Claim(claim_id="", kind="modality", attribute="модальность требования", head=heads,
                             entity=name, name=name, key_attr="требование",
                             key_entity=sorted(set(key) | set(cond_key)),
                             condition=cond_text, condition_key=cond_key, cond_ctx=cond_ctx,
                             value_raw=s[vs:ve].strip(), value_start=base + vs, value_end=base + ve,
                             num_start=base + vs, num_end=base + ve,
                             modality=mod, value_type="enum", dim="enum",
                             value_display=MODALITY_LABEL[mod] + (f" («{s[vs:ve].strip()}»)" if yn else ""),
                             confidence=0.85, **common))
    return out


def build_registry(docs: list[Document], extra: list[dict] | None = None) -> dict:
    """Реестр версий: коды документов корпуса (+ внешний реестр) → действующая редакция и история."""
    reg: dict = {}

    def add(code: str, rev: str, status: str, doc_id: str = "", date: str = ""):
        code = code.strip()
        if not code:
            return
        k = _code_key(code)
        if k not in reg:
            parts = re.findall(r"[A-Za-zА-Яа-яЁё]+|\d+", code)
            pat = r"[\s\-–.]*".join(re.escape(p) for p in parts)
            rx = re.compile(r"(?<![\w])" + pat + r"(?:\s*[-–]\s*(?P<y>(?:19|20)\d{2})(?!\d)|\s*,?\s*(?:ред(?:\.|акци[ияю]|акции)|изм(?:\.|енени[ея])|верс(?:\.|ия|ии))\s*(?:№\s*)?(?P<r>\d+))?", re.I)
            reg[k] = {"code": code, "regex": rx, "revisions": {}}
        prev = reg[k]["revisions"].get(rev)
        if prev and prev.get("doc_id") and not doc_id:
            return   # редакция уже известна как документ корпуса — упоминание «взамен» её не перезаписывает
        reg[k]["revisions"][rev] = {**(prev or {}), "status": status, "doc_id": doc_id, "date": date}

    for d in docs:
        if d.doc_code:
            add(d.doc_code, d.revision or "", ("дата перехода не установлена" if d.supersedes and not (d.effective_date or d.version_date)
                                               else "действует" if d.in_force else "заменена"), d.doc_id, d.effective_date or d.version_date)
            # название документа — для ссылок вида «Регламент технического обслуживания шасси, редакция 2»
            tl = set(nlp.content_lemmas(re.sub(r"(?i)\bред(?:\.|акци\w*)\s*№?\s*\d+", " ", d.title))) - TITLE_STOP
            body_title = next((f.text for f in d.fragments if not f.is_header), "")
            bl = set(nlp.content_lemmas(re.sub(r"(?i)\bред(?:\.|акци\w*)\s*№?\s*\d+", " ", body_title[:200]))) - TITLE_STOP
            reg[_code_key(d.doc_code)].setdefault("titles", []).extend(
                (d.doc_id, t) for t in (tl, bl) if len(t) >= 2)
            # «Редакция 3. Вводится взамен редакции 2» — прежняя редакция заменена
            for fr in d.fragments:
                if fr.is_header or not d.in_force or not (d.effective_date or d.version_date):
                    continue
                for m in OWN_REV_RE.finditer(fr.text):
                    rev = m.group(1)
                    if rev != (d.revision or ""):
                        add(d.doc_code, rev, "заменена")
                        r = reg[_code_key(d.doc_code)]["revisions"][rev]
                        r.setdefault("replaced_by", d.doc_id)
                        r.setdefault("replaced_frag", fr.frag_id)
            if d.supersedes and d.in_force and (d.effective_date or d.version_date):
                m = re.match(r"(.+?)(?:\s*[-–]\s*((?:19|20)\d{2})|\s*,?\s*ред\w*\.?\s*(\d+))$", d.supersedes.strip())
                if m:
                    rev = m.group(2) or m.group(3)
                    add(m.group(1), rev, "заменена", "", "")
                    r = reg[_code_key(m.group(1))]["revisions"][rev]
                    r["replaced_by"] = d.doc_id
                    # строка «Введён взамен …» — доказательство замены для находки по устаревшей ссылке
                    fr = next((f for f in d.fragments if not f.is_header and re.search(r"(?i)взамен|вместо|замен", f.text)
                               and rev in f.text), None)
                    if fr is not None:
                        r.setdefault("replaced_frag", fr.frag_id)
    for e in extra or []:
        add(e["code"], e.get("revision", ""), e.get("status", "действует"), e.get("doc_id", ""), e.get("date", ""))
    # документы вне корпуса, отменённые документом корпуса: «вводится взамен ДЛГ-2023-11, которая утрачивает силу»
    corpus_keys = {_code_key(d.doc_code) for d in docs if d.doc_code}
    for d in docs:
        if not d.in_force or not (d.effective_date or d.version_date):
            continue
        for fr in d.fragments:
            if fr.is_header:
                continue
            for rx, cue in ((CANCEL_BEFORE_RE, CANCEL_BEFORE_CUE), (CANCEL_AFTER_RE, CANCEL_AFTER_CUE)):
                if not cue.search(fr.text):
                    continue   # дешёвая проверка ключевого слова: полный шаблон начинается с кода и медленный
                for m in rx.finditer(fr.text):
                    code = re.sub(r"\s+", " ", m.group("code")).strip(" .,;")
                    k = _code_key(code)
                    if k in corpus_keys or (d.doc_code and k == _code_key(d.doc_code)) or k in reg:
                        continue
                    add(code, "", "отменён", "", "")
                    reg[k].update(cancelled_by=d.doc_id, cancel_frag=fr.frag_id)
    for k, info in reg.items():
        cur = [r for r, v in info["revisions"].items() if v["status"] == "действует"]
        info["current"] = max(cur, key=lambda r: (info["revisions"][r].get("date", ""), r)) if cur else ""
    return reg


def _code_key(s: str) -> str:
    return re.sub(r"[\s\-_.–]+", "", s.lower().replace("ё", "е"))


TITLE_STOP = {"синтетический", "документ", "редакция", "ред", "условный", "тестирование"}
OWN_REV_RE = re.compile(r"(?:взамен|вместо|замен\w*)\s+(?:редакци\w+|ред\.)\s*(?:№\s*)?(\d+)", re.I)
REV_MENTION_RE = re.compile(r"(?:редакци[яиюей]|ред\.)\s*(?:№\s*)?(\d+)", re.I)
# код документа — заглавные буквы + цифры («ДЛГ-2023-11», «СТО-ОРГ 45.020-2019»); регистр важен, иначе
# «подшипника 6-3056204» тоже станет «кодом»
DOC_CODE = r"(?P<code>(?-i:[А-ЯЁA-Z]{2,}(?:[-–][А-ЯЁA-Z]+)?)[\s\-–]*№?\s*\d[\d\-–./]*\d)"
CANCEL_BEFORE_RE = re.compile(r"(?:взамен|вместо|отменя\w*|заменя\w*)\s+(?:действи\w+\s+)?(?:(?:директив\w*|документ\w*|"
                              r"стандарт\w*|регламент\w*|инструкци\w*)\s+)?" + DOC_CODE, re.I)
CANCEL_AFTER_RE = re.compile(DOC_CODE + r"\s*,?\s*(?:котор\w+\s+)?(?:утрачива\w+\s+сил\w*|утратил\w*\s+сил\w*|"
                             r"считать\s+утративш\w*|отменя\w*ся|отмен(?:ена|ён|ен|ено)\b|признан\w*\s+утративш\w*)", re.I)
CANCEL_BEFORE_CUE = re.compile(r"взамен|вместо|отменя|заменя", re.I)
CANCEL_AFTER_CUE = re.compile(r"утрачива|утратил|утративш|отмен", re.I)


# ------------------------------------------------------------------ утверждения от LLM

def claims_from_llm(doc: Document, raw: list[dict], registry: dict) -> tuple[list[Claim], dict]:
    """Преобразовать ответ LLM в Claim. Цитата, значение и условие должны быть буквальными подстроками
    исходного текста — иначе утверждение отбрасывается (запрет на выдуманные цитаты)."""
    out: list[Claim] = []
    stats = {"accepted": 0, "dropped_quote": 0, "dropped_value": 0, "dropped_other": 0}
    frags = [f for f in doc.fragments if not f.is_header]
    for r in raw:
        if not isinstance(r, dict):
            stats["dropped_other"] += 1
            continue
        quote = (r.get("quote") or "").strip()
        pos = doc.text.find(quote) if quote else -1
        if pos < 0 or len(quote) < 5:
            stats["dropped_quote"] += 1
            continue
        fr = next((f for f in frags if f.start <= pos < f.end + 1), None) or \
             next((f for f in frags if f.start <= pos + len(quote) // 2 <= f.end), None)
        if fr is None:
            stats["dropped_quote"] += 1
            continue
        kind = r.get("kind")
        # повторно разбираем фрагмент детерминированным парсером, чтобы получить нормированные значения
        parsed = extract_fragment(doc, fr, registry)
        cand = [c for c in parsed if c.kind == kind]
        vt = (r.get("value_text") or "").strip()
        chosen = None
        if kind == "numeric":
            if not vt or vt not in fr.text:
                stats["dropped_value"] += 1
                continue
            vpos = fr.start + fr.text.find(vt)
            chosen = next((c for c in cand if c.value_start <= vpos + len(vt) and vpos <= c.value_end), None)
            if chosen is None:
                stats["dropped_value"] += 1
                continue
            ent_text = f"{r.get('attribute', '')} {r.get('entity', '')}"
            attr, attr_surface, ent = _attr_entity(ent_text)
            if attr:
                chosen.key_attr = attr
                chosen.attribute = attr
            if ent:
                chosen.key_entity = ent
            name = _clean_name(ent_text)
            if name:
                chosen.name = name
            cond = (r.get("condition") or "").strip()
            if cond and cond in fr.text:
                chosen.condition = cond
                chosen.condition_key = sorted(set(nlp.content_lemmas(cond)))
        elif kind in ("modality", "term", "reference"):
            chosen = cand[0] if cand else None
            if chosen is None:
                stats["dropped_other"] += 1
                continue
            if kind == "modality" and r.get("entity"):
                ent = [l for l in nlp.content_lemmas(r["entity"]) if l not in nlp.MODAL_STOP]
                if ent:
                    chosen.key_entity = ent
        else:
            stats["dropped_other"] += 1
            continue
        chosen.source = "llm"
        chosen.doc_subject = sorted(_title_lemmas(doc) - DOC_KIND_WORDS)
        chosen.confidence = min(chosen.confidence, 0.88)
        out.append(chosen)
        stats["accepted"] += 1
    return out, stats


def merge_claims(rule_claims: list[Claim], llm_claims: list[Claim]) -> list[Claim]:
    """Объединить: утверждение LLM, совпадающее по месту с утверждением правил, уточняет его (источник rules+llm);
    новое утверждение LLM добавляется. Решение о противоречиях всё равно принимает код."""
    merged = list(rule_claims)
    for lc in llm_claims:
        twin = next((c for c in merged if c.doc_id == lc.doc_id and c.kind == lc.kind and c.frag_id == lc.frag_id
                     and c.value_start == lc.value_start), None)
        if twin is not None:
            if twin.source == "rules":
                twin.source = "rules+llm"
                if lc.name and lc.name != twin.name:
                    twin.entity = twin.entity or lc.entity
                    twin.name = twin.name or lc.name
                    twin.llm_name = lc.name
            continue
        merged.append(lc)
    return merged
