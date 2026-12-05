"""Связи между документами корпуса по их номерам: «отменяет / утратившей силу / взамен», «дополняет»,
простое упоминание, а также вероятные опечатки в номере документа (расстояние Левенштейна ≤ 2).

Результат используется:
  • в реестре редакций — отменённый документ становится недействующим на дату анализа;
  • для находок «Смена редакции / отмена документа» (отдельный тип) и «Ссылка на редакцию» (опечатка в номере,
    ссылка на утративший силу документ).
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .ingest import Document, location_label

LOOKALIKE = str.maketrans("АВЕКМНОРСТХУаеокрсху", "ABEKMHOPCTXYaeokpcxy")
CAND_RE = re.compile(r"(?<![\w])[0-9A-Za-zА-Яа-яЁё]+(?:[ \t]*\n?[ \t]*[-–/.][ \t]*\n?[ \t]*[0-9A-Za-zА-Яа-яЁё]+){1,6}")
CANCEL_RE = re.compile(r"(?<!не\s)(?:отменя\w*|отменить|утрачива\w*|утративш\w*|утратил\w*|взамен|заменя\w*|"
                       r"supersed\w*|cancel\w*|replac\w*)", re.I)
SUPPL_RE = re.compile(r"дополнени\w*|дополня\w*|supplement\w*|в\s+развитие", re.I)
AFTER_CANCEL_RE = re.compile(r"^[^.;]{0,40}?(?:считать\s+утративш\w*|утрачивает\s+сил\w*|отменяется|is\s+cancel\w*|is\s+supersed\w*)", re.I)
HISTORIC_RE = re.compile(r"^[^.;]{0,15}\(?до\s+е[её]\s+отмен", re.I)


def norm_code(s: str) -> str:
    return re.sub(r"[^0-9a-zа-яё]", "", (s or "").translate(LOOKALIKE).lower())


def doc_code_of(doc: Document) -> str:
    if doc.doc_code:
        return doc.doc_code
    m = re.search(r"№\s*([0-9A-Za-zА-Яа-яЁё][0-9A-Za-zА-Яа-яЁё\-–/.]*\d[0-9A-Za-zА-Яа-яЁё\-–/]*)", doc.title or "")
    return m.group(1).rstrip(".") if m else ""


def lev(a: str, b: str, cap: int = 3) -> int:
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = cur
    return prev[-1]


@dataclass
class Link:
    src: str            # doc_id документа, где найдено упоминание
    dst: str            # doc_id упомянутого документа
    relation: str       # cancels | supplements | mentions | historic
    typo: bool
    distance: int
    frag_id: str
    location: str
    clause: str
    line_no: int
    quote: str
    quote_start: int
    quote_end: int
    context: str
    mention: str        # буквальный текст номера в документе
    m_start: int
    m_end: int
    code: str           # правильный номер документа dst


def find_links(docs: list[Document]) -> list[Link]:
    codes = {}
    counts: dict[str, int] = {}
    for d in docs:
        c = doc_code_of(d)
        n = norm_code(c)
        if len(n) >= 5:
            codes[d.doc_id] = (c, n)
            counts[n] = counts.get(n, 0) + 1
    # коды, общие для нескольких редакций (РТО-17 ред.1/ред.2), обрабатывает реестр редакций — здесь пропускаем
    codes = {k: v for k, v in codes.items() if counts[v[1]] == 1}
    links: list[Link] = []
    for a in docs:
        own = codes.get(a.doc_id, ("", ""))[1]
        seen = set()
        for fr in a.fragments:
            if fr.is_header:
                continue
            for m in CAND_RE.finditer(fr.text):
                raw = m.group(0)
                n = norm_code(raw)
                if len(n) < 5 or not re.search(r"\d", n) or n == own:
                    continue
                best = None
                for did, (c, cn) in codes.items():
                    if did == a.doc_id:
                        continue
                    if n == cn:
                        best = (did, c, 0)
                        break
                    if len(cn) >= 10 and abs(len(n) - len(cn)) <= 2:
                        dist = lev(n, cn)
                        if dist <= 2 and (best is None or dist < best[2]):
                            best = (did, c, dist)
                if not best or (best[2] and own and lev(n, own) <= best[2]):
                    continue
                did, code, dist = best
                start = fr.start + m.start()
                key = (did, fr.frag_id, start)
                if key in seen:
                    continue
                seen.add(key)
                before = fr.text[max(0, m.start() - 140):m.start()]
                after = fr.text[m.end():m.end() + 60]
                rel = "mentions"
                kws = [(x.end(), "cancels") for x in CANCEL_RE.finditer(before)] + \
                      [(x.end(), "supplements") for x in SUPPL_RE.finditer(before)]
                if kws:
                    rel = max(kws)[1]
                if AFTER_CANCEL_RE.search(after):
                    rel = "cancels"
                if HISTORIC_RE.search(after):
                    rel = "historic"
                links.append(Link(src=a.doc_id, dst=did, relation=rel, typo=dist > 0, distance=dist,
                                  frag_id=fr.frag_id, location=location_label(fr), clause=fr.clause,
                                  line_no=fr.line_no, quote=fr.text, quote_start=fr.start, quote_end=fr.end,
                                  context=fr.paragraph, mention=raw, m_start=start, m_end=start + len(raw), code=code))
    return links


def apply_cancellations(docs: list[Document], links: list[Link], analysis_date: str) -> None:
    by_id = {d.doc_id: d for d in docs}
    dates = {d.doc_id: d.effective_date or d.version_date for d in docs}
    cancellations = sorted(
        (ln for ln in links if ln.relation == "cancels" and not ln.typo),
        key=lambda ln: dates[ln.src],
    )
    cancelled_on = {}
    for ln in cancellations:
        a, b = by_id[ln.src], by_id[ln.dst]
        effective = dates[a.doc_id]
        if not effective or effective > analysis_date or effective >= cancelled_on.get(a.doc_id, "9999-12-31"):
            continue
        # A replacement ends the source's term, but preserves cancellations already in force.
        if not a.in_force and not (a.revision_end and effective < a.revision_end):
            continue
        if (dates[b.doc_id] and dates[b.doc_id] > effective) or b.doc_id in cancelled_on:
            continue
        cancelled_on[b.doc_id] = effective
        b.cancellation_fragment = ln.frag_id
        if b.in_force:
            b.in_force = False
            b.force_note = f"отменён документом {a.doc_id} ({doc_code_of(a)}), {ln.location}"
        b.superseded_by = b.superseded_by or a.doc_id
