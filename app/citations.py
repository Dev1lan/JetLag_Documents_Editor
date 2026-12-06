"""Смена редакции внешнего документа, на который ссылаются документы корпуса.

Директивы корпуса прикладывают технические решения, бюллетени и т. п., которых в корпусе нет. Когда два
документа корпуса ссылаются на один и тот же внешний документ в разных редакциях («ТР № …-2581» и
«ТР № …-2581/A», «издание 2» и «издание 3», другая дата или число листов приложения), устаревшая ссылка —
находка типа «Ссылка на редакцию».

Как работает:
  1. Ссылка = ключевое слово вида документа («техническое решение», «бюллетень», «Technical decision» …),
     необязательный «№» и номер с цифрами. Сразу после номера (до «;» или 90 символов) читаются признаки
     редакции: буквенный суффикс «/A», «издание N» / «ред. N» / «Issue N», «от ДД.ММ.ГГГГ», «на N л.» / «N pages».
  2. Номер нормализуется: кириллица → похожая латиница, пробелы и знаки убираются, O/Q → 0 (шум
     распознавания). Две ссылки — на один документ, если совпадает последняя группа из ≥3 цифр, а ключи
     отличаются не более чем на 3 символа (Левенштейн).
  3. В одном документе берётся самая поздняя из упомянутых редакций (прежняя упоминается как история).
  4. Разные издания показываются с обеими цитатами. Более поздняя дата цитирующего документа сама
     по себе не устанавливает актуальность внешнего издания. Автоматическое предложение допустимо
     только при установленной замене источника или в редакциях одного документа. В остальных случаях
     нужен эксперт. Недействующий источник получает информационную находку, без правки оригинала.
Номера документов самого корпуса (реестр версий) здесь не рассматриваются: их проверяет реестр.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .extract import Claim
from .ingest import location_label
from .links import LOOKALIKE, lev

KIND_RE = (r"(?:техническ\w*\s+решени\w*|сервисн\w*\s+бюллетен\w*|бюллетен\w*|извещени\w*(?:\s+об\s+изменении)?|"
           r"technical\s+decision|service\s+bulletin)")
CITE_RE = re.compile(KIND_RE + r"[\s,]*(?:(?:№|N[°ºo]|No\.?)\s*)?"
                     r"(?P<id>[0-9A-Za-zА-Яа-яЁё][0-9A-Za-zА-Яа-яЁё()]*(?:[ \t]?[-–/.][ \t]?[0-9A-Za-zА-Яа-яЁё()]+)+)", re.I)
SUFFIX_RE = re.compile(r"/(?P<s>[A-Za-zА-Яа-я])$")
EDITION_RE = re.compile(r"(?:издани\w*|изд\.|редакци\w*|ред\.|issue|edition|revision|rev\.)\s*(?:№\s*)?(?P<n>\d+|[IVXЗ]+)\b", re.I)
DATE_RE = re.compile(r"\bот\s+(?P<d>\d{2})\.(?P<m>\d{2})\.(?P<y>\d{4})|\bdated\s+(?P<d2>\d{2})\.(?P<m2>\d{2})\.(?P<y2>\d{4})", re.I)
SHEETS_RE = re.compile(r"\bна\s*(?P<n>\d+)\s*л(?:ист\w*)?\.?|\bon\s+(?P<n2>\d+)\s+(?:pages|sheets)\b", re.I)
ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10, "З": 3}
SUFFIX_ORDER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
SUFFIX_LAT = str.maketrans("АБВГДЕ", "ABCDEF")   # /А = /A, /Б — вторая буква


@dataclass
class Cite:
    doc_id: str
    start: int          # смещение номера в тексте
    end: int            # конец фрагмента «номер + признаки редакции» в той же строке
    raw: str            # буквальный текст номера (с суффиксом)
    key: str
    num: str            # последняя группа из ≥3 цифр
    suffix: str
    edition: int | None
    date: str
    sheets: int | None
    span_ed: bool = False   # «издание N» входит в правимый фрагмент (та же строка)

    def rev(self) -> tuple:
        return (SUFFIX_ORDER.index(self.suffix) + 1 if self.suffix else 0, self.edition or 0, self.date)

    def label(self) -> str:
        parts = [self.base_text() + (f"/{self.suffix}" if self.suffix else "")]
        if self.edition:
            parts.append(f"издание {self.edition}")
        if self.date:
            parts.append(f"от {self.date[8:10]}.{self.date[5:7]}.{self.date[:4]}")
        if self.sheets:
            parts.append(f"на {self.sheets} л.")
        return " ".join(parts)

    def base_text(self) -> str:
        return re.sub(r"\s+", "", SUFFIX_RE.sub("", self.raw))


def _key(code: str) -> str:
    k = re.sub(r"[^0-9A-Z]", "", code.translate(LOOKALIKE).upper().replace("З", "3"))
    return k.replace("O", "0").replace("Q", "0")


def _num(key: str) -> str:
    groups = re.findall(r"\d{3,}", key)
    return groups[-1] if groups else ""


def find_cites(doc) -> list[Cite]:
    text = doc.text
    out = []
    for m in CITE_RE.finditer(text):
        raw = m.group("id").rstrip(".,;)")
        if sum(ch.isdigit() for ch in raw) < 3:
            continue
        sm = SUFFIX_RE.search(raw)
        suffix = sm.group("s").upper().translate(SUFFIX_LAT) if sm else ""
        if suffix and suffix not in SUFFIX_ORDER:
            suffix = ""
        tail_end = m.start("id") + len(raw)
        win = text[tail_end:tail_end + 90].split(";")[0]
        nxt = CITE_RE.search(win)
        if nxt:
            win = win[:nxt.start()]
        ed = EDITION_RE.search(win)
        edition = None
        if ed and ed.start() < 15:
            n = ed.group("n").upper()
            edition = int(n) if n.isdigit() else ROMAN.get(n)
        dm = DATE_RE.search(win)
        date = ""
        if dm and dm.start() < 40:
            d, mo, y = (dm.group("d"), dm.group("m"), dm.group("y")) if dm.group("d") else (dm.group("d2"), dm.group("m2"), dm.group("y2"))
            date = f"{y}-{mo}-{d}"
        sh = SHEETS_RE.search(win)
        sheets = int(sh.group("n") or sh.group("n2")) if sh else None
        line_end = text.find("\n", tail_end)
        line_end = len(text) if line_end < 0 else line_end
        end, span_ed = tail_end, False
        if ed and ed.start() < 15 and tail_end + ed.end() <= line_end:
            end, span_ed = tail_end + ed.end(), True
        key = _key(SUFFIX_RE.sub("", raw))
        out.append(Cite(doc.doc_id, m.start("id"), end, raw, key, _num(key), suffix, edition, date, sheets, span_ed))
    return out


def _same(a: Cite, b: Cite) -> bool:
    return bool(a.num) and a.num == b.num and lev(a.key, b.key, cap=3) <= 3


def _frag_at(doc, pos: int):
    best = None
    for fr in doc.fragments:
        if fr.is_header:
            continue
        if fr.start <= pos < fr.end:
            return fr
        if fr.start <= pos:
            best = fr
    return best


def _claim(doc, c: Cite, new_id, best: Cite | None = None) -> Claim | None:
    fr = _frag_at(doc, c.start)
    if fr is None:
        return None
    end = min(c.end, fr.end) if c.start < fr.end else c.end
    return Claim(claim_id=new_id(), doc_id=doc.doc_id, frag_id=fr.frag_id, kind="reference", location=location_label(fr),
                 clause=fr.clause, line_no=fr.line_no, quote=fr.text, quote_start=fr.start, quote_end=fr.end,
                 context=fr.paragraph, attribute="ссылка на редакцию документа", entity=c.base_text(),
                 name=f"Ссылка на {c.base_text()}", key_attr="ссылка", key_entity=["cite:" + c.key],
                 value_raw=doc.text[c.start:end], value_start=c.start, value_end=end, num_start=c.start, num_end=end,
                 ref_code=c.base_text(), ref_rev=c.label(), value_type="reference", dim="reference",
                 value_display=c.label(), source="rules", confidence=0.9, in_force=doc.in_force)


def _ru(iso: str) -> str:
    return f"{iso[8:10]}.{iso[5:7]}.{iso[:4]}"


def _differs(a: Cite, b: Cite) -> list[str]:
    diff = []
    if a.suffix != b.suffix:
        diff.append(f"суффикс редакции «{('/' + a.suffix) if a.suffix else 'нет'}» / «{('/' + b.suffix) if b.suffix else 'нет'}»")
    if a.edition and b.edition and a.edition != b.edition:
        diff.append(f"издание {a.edition} / {b.edition}")
    if a.date and b.date and a.date != b.date:
        diff.append(f"дата {_ru(a.date)} / {_ru(b.date)}")
    if a.sheets and b.sheets and a.sheets != b.sheets:
        diff.append(f"число листов {a.sheets} / {b.sheets}")
    return diff


def revision_findings(docs: dict, registry: dict, mk_conflict, new_id) -> tuple[list[dict], list[Claim]]:
    """Находки «ссылка на прежнюю редакцию внешнего документа». mk_conflict — detect._mk_conflict."""
    from .extract import _code_key
    corpus = {_key(v["code"]) for v in registry.values()}
    cites = []
    for d in docs.values():
        for c in find_cites(d):
            if any(_same(c, Cite("", 0, 0, "", k, _num(k), "", None, "", None)) for k in corpus) \
                    or any(_code_key(c.raw) == k for k in registry):
                continue
            cites.append(c)
    groups: list[list[Cite]] = []
    for c in cites:
        for g in groups:
            if _same(c, g[0]):
                g.append(c)
                break
        else:
            groups.append([c])
    out, claims = [], []
    for g in groups:
        per_doc: dict[str, Cite] = {}
        for c in g:   # в документе — самая поздняя упомянутая редакция; признаки берём с полной ссылки
            cur = per_doc.get(c.doc_id)
            if cur is None or c.rev() > cur.rev():
                per_doc[c.doc_id] = c
            elif c.rev() == cur.rev():
                cur.edition = cur.edition or c.edition
                cur.date = cur.date or c.date
                cur.sheets = cur.sheets or c.sheets
        for c in g:
            best = per_doc[c.doc_id]
            if c is not best and c.rev()[0] == best.rev()[0] and (c.edition in (None, best.edition)):
                best.edition = best.edition or c.edition
                best.date = best.date or c.date
                best.sheets = best.sheets or c.sheets
        if len(per_doc) < 2:
            continue
        active = [c for c in per_doc.values() if docs[c.doc_id].in_force]
        if not active:
            continue
        ref = max(active, key=lambda c: (docs[c.doc_id].version_date, c.rev()))
        for c in sorted(per_doc.values(), key=lambda x: x.doc_id):
            if c is ref:
                continue
            diff = _differs(c, ref)
            if not diff:
                continue
            older = docs[c.doc_id].version_date < docs[ref.doc_id].version_date
            ca, cb = _claim(docs[c.doc_id], c, new_id), _claim(docs[ref.doc_id], ref, new_id)
            if ca is None or cb is None:
                continue
            claims += [ca, cb]
            stale_doc = docs[c.doc_id]
            backwards = c.rev() > ref.rev()
            # Дата документа, цитирующего ТР, не устанавливает актуальность самого ТР.
            # Нужна установленная смена редакции/замена источника; разные документы
            # (и разные области применения) могут правомерно ссылаться на разные издания.
            current_doc = docs[ref.doc_id]
            same_family = bool(stale_doc.doc_code and current_doc.doc_code
                               and _code_key(stale_doc.doc_code) == _code_key(current_doc.doc_code))
            replaces = stale_doc.superseded_by == ref.doc_id
            rule = "newer_version" if older and not backwards and (same_family or replaces) else "expert_required"
            expl = (f"{c.doc_id} ({ca.location}) ссылается на «{c.label()}», а {ref.doc_id} ({cb.location}) от "
                    f"{docs[ref.doc_id].version_date} — на «{ref.label()}»: {'; '.join(diff)}. ")
            if rule == "newer_version":
                expl += (f"Действует более поздний документ {ref.doc_id}; ссылка в {c.doc_id} "
                         f"(от {stale_doc.version_date}) указывает на прежнюю редакцию.")
            else:
                expl += ("Дата другого документа сама по себе не определяет действующую редакцию внешнего источника. "
                         "Подтвердите применимость и замену издания по реестру или самому источнику.")
            info = not stale_doc.in_force
            if info:
                expl += f" {c.doc_id} уже не действует ({stale_doc.force_note}), править его не нужно."
            cf = mk_conflict(ca, cb, "revision", "Ссылки на редакции", docs, rule=rule,
                             winner=cb if rule == "newer_version" else None, explanation=expl,
                             proposal_value=ref.label() if rule == "newer_version" and not info else None,
                             sev_override="low" if info else "medium",
                             info_proposal=(f"Учесть: {c.doc_id} не действует; актуальная ссылка — «{ref.label()}» ({ref.doc_id})."
                                            if info else None))
            if rule == "newer_version" and not info:
                cf["proposal"] = (f"Обновить ссылку в {c.doc_id} ({ca.location}): «{c.label()}» → «{ref.label()}» "
                                  f"(как в {ref.doc_id}).")
                new = c.base_text() + (f"/{ref.suffix}" if ref.suffix else "")
                if c.span_ed:
                    new += f" издание {ref.edition or c.edition}"
                cf["proposed_value"] = new
            if info:
                cf["status"], cf["is_info"] = "info", True
            out.append(cf)
    return out, claims
