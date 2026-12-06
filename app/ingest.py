"""Загрузка документов (TXT, DOCX, PDF с текстовым слоем, XLSX) в единое текстовое представление.

Для каждого документа сохраняется полный текст, метаданные шапки, номера пунктов и позиции строк.
Фрагмент (Fragment) = предложение внутри пункта: хранит пункт, номер строки, смещения в полном тексте
и текст абзаца (контекст), чтобы ни одна находка не теряла окружения.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

DOC_TYPE_ALIASES = {
    # уровень 1 — нормативы (ФАП, АП, директивы лётной годности, ГОСТ — по порядку владельца кейса)
    "normative": ("normative", 1), "норматив": ("normative", 1), "нормы": ("normative", 1),
    "фап": ("normative", 1), "ап": ("normative", 1), "directive": ("normative", 1),
    "директива": ("normative", 1), "law": ("normative", 1), "закон": ("normative", 1),
    "гост": ("normative", 1), "regulation_federal": ("normative", 1),
    # уровень 2 — стандарты (ОСТ, СТО)
    "standard": ("standard", 2), "стандарт": ("standard", 2), "ост": ("standard", 2), "сто": ("standard", 2),
    # уровень 3 — внутренние регламенты
    "regulation": ("regulation", 3), "регламент": ("regulation", 3), "internal": ("regulation", 3),
    "внутренний": ("regulation", 3), "положение": ("regulation", 3),
    # уровень 4 — технические документы
    "technical": ("technical", 4), "ту": ("technical", 4), "specification": ("technical", 4),
    "технические условия": ("technical", 4), "program": ("technical", 4), "программа": ("technical", 4),
    "instruction": ("technical", 4), "инструкция": ("technical", 4), "руководство": ("technical", 4),
    "manual": ("technical", 4), "рэ": ("technical", 4), "test_program": ("technical", 4),
    # уровень 5 — научные отчёты
    "report": ("report", 5), "отчёт": ("report", 5), "отчет": ("report", 5), "нто": ("report", 5),
}

DOC_TYPE_LABEL = {
    "normative": "норматив", "standard": "стандарт", "regulation": "регламент (внутр.)",
    "technical": "технический документ", "report": "научный отчёт", "unknown": "не определён",
}

HEADER_KEYS = {
    "doc_id": "doc_id", "id": "doc_id", "код документа": "doc_id",
    "title": "title", "название": "title", "наименование": "title", "документ": "title",
    "doc_type": "doc_type", "type": "doc_type", "тип": "doc_type", "тип документа": "doc_type", "вид документа": "doc_type",
    "version_date": "version_date", "date": "version_date", "дата": "version_date", "дата редакции": "version_date",
    "дата введения": "effective_date", "редакция от": "version_date", "effective_date": "effective_date", "дата вступления": "effective_date",
    "priority_level": "priority_level", "priority": "priority_level", "приоритет": "priority_level",
    "уровень": "priority_level", "уровень иерархии": "priority_level",
    "doc_code": "doc_code", "code": "doc_code", "обозначение": "doc_code", "шифр": "doc_code", "номер": "doc_code",
    "revision": "revision", "version": "revision", "редакция": "revision", "версия": "revision", "изм": "revision",
    "status": "status", "статус": "status",
    "supersedes": "supersedes", "заменяет": "supersedes", "взамен": "supersedes",
    "superseded_by": "superseded_by", "заменён": "superseded_by", "заменен": "superseded_by",
    "basis": "basis", "основание": "basis",
    "source_url": "source_url", "источник": "source_url", "url": "source_url",
    "retrieved": "retrieved", "retrieved_at": "retrieved", "дата получения": "retrieved",
    "created_for_testing": "created_for_testing", "scope": "scope", "область применения": "scope",
    "doc_id_hint": "doc_code",
}

CLAUSE_RE = re.compile(r"^\s*(?:п\.\s*|пункт\s+|раздел\s+|статья\s+)?(\d{1,2}(?:\.\d{1,3}){0,4})\.?(?=\s+\S)", re.IGNORECASE)
SENT_SPLIT_RE = re.compile(r"(?<=[.!?;])(?<!\bред\.)(?<!\bп\.)(?<!\bпп\.)(?<!\bизм\.)(?<!\bрис\.)(?<!\bтабл\.)"
                           r"(?<!\bст\.)(?<!\bгл\.)(?<!\bразд\.)(?<!\bприл\.)(?<!\bсм\.)(?<!\bт\.)(?<!\bд\.)\s+(?=[А-ЯЁA-Z«(])")


# заголовок пункта без точки: «пункт 3. Датчики дыма», «3. Датчики дыма», «Датчики дыма»
HEADING_START_RE = re.compile(r"\s*(?:(?i:пункт|п\.)\s*)?(?:\d+(?:\.\d+)*\.?\s+)?[А-ЯЁ][а-яё]")
HEADING_TAIL_RE = re.compile(r"(?:\b(?:по|для|при|и|или|в|во|на|с|со|к|от|до|из|за|о|об|не|а|но|что|как)|\d)\s*$", re.I)
TABLE_RE = re.compile(r"^\s*(?:Таблица|Табл\.)\s*(?:№\s*)?([А-ЯA-Z]?[\d.]*\d|[А-ЯA-Z])\b", re.IGNORECASE)
ROW_RE = re.compile(r"\S\s*\|\s*\S|\S\t+\S")
LIST_RE = re.compile(r"^\s*(?:[-–—•]\s+|[а-я]\)\s+|\d{1,2}\)\s+)")
SECTION_RE = re.compile(r"^\s*(?:(?:глава|раздел|часть)\s+[\dIVXА-Я]+\.?\s+\S.{0,80}|(?:(?:пункт\s+)?\d+\.?\s+)?"
                        r"(?:термины\s+и\s+определения|определения(?:\s+и\s+сокращения)?|термины|глоссарий)\.?)\s*$", re.I)


@dataclass
class Fragment:
    frag_id: str
    doc_id: str
    clause: str            # номер пункта, например "4.2"
    section: str           # заголовок раздела верхнего уровня
    line_no: int           # номер строки в исходном файле (с 1)
    page: int | None
    start: int             # смещение предложения в полном тексте
    end: int
    text: str              # предложение (буквальная подстрока полного текста)
    paragraph: str         # абзац/пункт целиком — контекст
    is_header: bool = False


@dataclass
class Document:
    doc_id: str
    filename: str
    title: str
    doc_type: str
    priority_level: int
    version_date: str
    effective_date: str = ""
    doc_code: str = ""
    revision: str = ""
    status: str = "действует"
    supersedes: str = ""
    superseded_by: str = ""
    basis: str = ""
    source_url: str = ""
    created_for_testing: bool = False
    text: str = ""
    sha256: str = ""
    fragments: list[Fragment] = field(default_factory=list)
    header: dict = field(default_factory=dict)
    in_force: bool = True
    force_note: str = ""
    path: str = ""
    revision_end: str = ""
    cancellation_fragment: str = ""

    def meta(self) -> dict:
        return {k: getattr(self, k) for k in (
            "doc_id", "filename", "title", "doc_type", "priority_level", "version_date", "doc_code", "revision",
            "effective_date", "status", "supersedes", "superseded_by", "basis", "source_url", "created_for_testing", "sha256",
            "in_force", "force_note")} | {"doc_type_label": DOC_TYPE_LABEL.get(self.doc_type, self.doc_type)}


# ---------------------------------------------------------------- чтение форматов

def read_raw(path: Path) -> tuple[str, list[int]]:
    """Вернуть текст и список номеров страниц по строкам (для PDF), иначе пустой список."""
    suf = path.suffix.lower()
    if suf in (".txt", ".md", ".text"):
        raw = path.read_bytes()
        for enc in ("utf-8-sig", "cp1251", "koi8-r"):
            try:
                return raw.decode(enc), []
            except UnicodeDecodeError:
                continue
        return raw.decode("utf-8", errors="replace"), []
    if suf == ".docx":
        import docx
        d = docx.Document(str(path))
        lines = []
        for block in d.element.body.iterchildren():
            tag = block.tag.split("}")[-1]
            if tag == "p":
                lines.append("".join(t.text or "" for t in block.iter() if t.tag.endswith("}t")))
            elif tag == "tbl":
                for row in block.iter():
                    if row.tag.endswith("}tr"):
                        cells = []
                        for cell in row.iter():
                            if cell.tag.endswith("}tc"):
                                cells.append(" ".join(t.text or "" for t in cell.iter() if t.tag.endswith("}t")).strip())
                        lines.append(" | ".join(cells))
        return "\n".join(lines), []
    if suf == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(str(path))
        lines, pages = [], []
        for pno, page in enumerate(reader.pages, start=1):
            t = page.extract_text() or ""
            for ln in t.splitlines():
                lines.append(ln)
                pages.append(pno)
        return "\n".join(lines), pages
    if suf in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
        lines = []
        for ws in wb.worksheets:
            lines.append(f"Лист {ws.title}")
            headers = None
            for row in ws.iter_rows(values_only=True):
                vals = [str(v).strip() if v is not None else "" for v in row]
                if not any(vals):
                    continue
                names = [v.casefold() for v in vals]
                parameter = {'parameter','indicator','property','показатель','параметр'}
                value = {'value','значение'}
                unit = {'unit','units','единица','ед. изм.'}
                if set(names) & parameter and set(names) & value:
                    headers = names
                    lines.append(" | ".join(vals))
                    continue
                if headers:
                    def cell(keys):
                        return next((vals[i] for i,h in enumerate(headers) if h in keys and i < len(vals)), "")
                    name,number,label=cell(parameter),cell(value),cell(unit)
                    obj=cell({'object','equipment','объект'})
                    # Explicit shared headers only; never guess units from a previous data row.
                    if name and number:
                        subject = name + (" of " + obj if obj else "")
                        rest=[v for i,v in enumerate(vals) if v and i < len(headers) and headers[i] not in parameter | value | unit | {'object','equipment','объект'}]
                        lines.append(" | ".join([subject, number + (" " + label if label else "")] + rest))
                        continue
                if len(vals) == 2 and vals[0] and vals[1] and not re.search(r"[,()]", vals[0]):
                    lines.append(" — ".join(vals))
                else:
                    lines.append(" | ".join(vals))
        wb.close()
        return "\n".join(lines), []
    raise ValueError(f"Неподдерживаемый формат: {path.name}")


def parse_header(text: str) -> tuple[dict, int]:
    """Разобрать шапку «ключ: значение» до строки '---' или первой пустой строки после ключей.
    Возвращает словарь и число строк шапки."""
    lines = text.splitlines()
    hdr: dict = {}
    n = 0
    seen_key = False
    for i, ln in enumerate(lines[:40]):
        s = ln.strip()
        if s in ("---", "***", "==="):
            if seen_key:
                return hdr, i + 1
            continue
        if not s:
            if seen_key:
                n = i + 1
                break
            continue
        m = re.match(r"^([A-Za-zА-Яа-яЁё_ \-]{2,30}?)\s*:\s*(.*)$", s)
        if m and m.group(1).strip().lower() in HEADER_KEYS:
            hdr[HEADER_KEYS[m.group(1).strip().lower()]] = m.group(2).strip()
            seen_key = True
            n = i + 1
        else:
            break
    return hdr, (n if seen_key else 0)


def _norm_doc_type(raw: str, title: str) -> tuple[str, int]:
    r = (raw or "").strip().lower()
    if r in DOC_TYPE_ALIASES:
        return DOC_TYPE_ALIASES[r]
    probe = f"{r} {title.lower()}"
    for kw, val in (("фап", ("normative", 1)), ("директив", ("normative", 1)), ("норм", ("normative", 1)),
                    ("гост", ("normative", 1)), ("стандарт", ("standard", 2)), ("сто ", ("standard", 2)),
                    ("ост ", ("standard", 2)), ("регламент", ("regulation", 3)), ("положени", ("regulation", 3)),
                    ("технические условия", ("technical", 4)), ("ту ", ("technical", 4)),
                    ("программ", ("technical", 4)), ("инструкц", ("technical", 4)), ("руководств", ("technical", 4)),
                    ("отчёт", ("report", 5)), ("отчет", ("report", 5))):
        if kw in probe:
            return val
    return ("unknown", 4)


def _norm_date(s: str) -> str:
    s = (s or "").strip()
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return m.group(0)
    m = re.search(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", s)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    m = re.search(r"(\d{4})", s)
    return f"{m.group(1)}-01-01" if m else ""


def load_document(path: Path, doc_id: str) -> Document:
    try:
        text, pages = read_raw(path)
    except Exception:
        from .privacy import PrivacyError
        raise PrivacyError() from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    hdr, hdr_lines = parse_header(text)
    lines = text.split("\n")
    title = hdr.get("title") or next((l.strip() for l in lines[hdr_lines:] if l.strip()), path.stem)
    dtype, lvl = _norm_doc_type(hdr.get("doc_type", ""), title)
    if hdr.get("priority_level", "").strip().isdigit():
        lvl = int(hdr["priority_level"].strip())
    doc = Document(
        doc_id=hdr.get("doc_id") or doc_id, filename=path.name, title=title, doc_type=dtype,
        priority_level=lvl, version_date=_norm_date(hdr.get("version_date", "")),
        effective_date=_norm_date(hdr.get("effective_date", "")), doc_code=hdr.get("doc_code", ""), revision=hdr.get("revision", ""),
        status=hdr.get("status", "действует") or "действует", supersedes=hdr.get("supersedes", ""),
        superseded_by=hdr.get("superseded_by", ""), basis=hdr.get("basis", ""),
        source_url=hdr.get("source_url", ""),
        created_for_testing=str(hdr.get("created_for_testing", "")).lower() in ("true", "yes", "да", "1"),
        text=text, sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(), header=hdr, path=str(path),
    )
    metadata = read_embedded_metadata(path)
    if metadata:
        doc.header["file_metadata"] = metadata
    doc.fragments = segment(doc, hdr_lines, pages)
    infer_identity(doc, lines[hdr_lines:])
    from .english import infer_easa_metadata
    infer_easa_metadata(doc)
    if not doc.effective_date:
        for fr in doc.fragments:
            if fr.is_header:
                continue
            match = re.search(r"(?i)(?:вступа[ею]т\s+в\s+силу|вводится\s+в\s+действие)\s+(?:с\s+)?(\d{2}\.\d{2}\.\d{4}|\d{4}-\d{2}-\d{2})", fr.paragraph)
            if match:
                normalized = _norm_date(match.group(1))
                try:
                    date.fromisoformat(normalized)
                except ValueError:
                    continue
                doc.effective_date = normalized
                break
    return doc


def read_embedded_metadata(path: Path) -> dict:
    """Read metadata locally and require a successful parse for supported containers."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".docx":
            import docx
            props = docx.Document(path).core_properties
            fields = ("author", "last_modified_by", "title", "subject", "comments", "keywords")
            return {name: getattr(props, name) for name in fields}
        if suffix == ".pdf":
            from pypdf import PdfReader
            return {str(k).lstrip("/").lower(): str(v) for k, v in (PdfReader(path).metadata or {}).items()}
        if suffix == ".xlsx":
            import openpyxl
            book = openpyxl.load_workbook(path, read_only=True, data_only=True)
            try:
                props = book.properties
                return {"author": props.creator or "", "last_modified_by": props.lastModifiedBy or "",
                        "title": props.title or "", "description": props.description or ""}
            finally:
                book.close()
    except Exception:
        from .privacy import PrivacyError
        raise PrivacyError() from None
    return {}


# Обозначение документа: заглавные буквы (с суффиксами через дефис), необязательная литера, номер с группами
# цифр через «.», «-», «/» или пробел: «ОСТ-С 1 02417-2023», «ГОСТ-С Р 58431-2022», «РТО-АТБ-32-01», «НЛГ-С-25».
CODE_RE = re.compile(r"(?<![\wА-Яа-яЁё])((?:[А-ЯЁA-Z]{2,}(?:[-–][А-ЯЁA-Z]{1,4})*)(?:\s+[А-ЯЁA-Z](?=\s+\d))?"
                     r"[ \t\-–]*№?[ \t]*\d+(?:(?:[.\-–/]|[ \t](?=\d))\d+)*)(?![\wА-Яа-яЁё])")
CODE_STOP = {"ГЛАВА", "РАЗДЕЛ", "ЧАСТЬ", "ТАБЛИЦА", "ПРИЛОЖЕНИЕ", "СТАТЬЯ", "ПУНКТ", "РЕДАКЦИЯ", "ИЗМЕНЕНИЕ", "ИЗДАНИЕ",
             "ФОРМА", "ЛИСТ", "ТОМ", "КНИГА", "ВЫПУСК"}
CODE_PREFIXES = {"ГОСТ", "ОСТ", "СТО", "ТУ", "РД", "АП", "ФАП", "НЛГ", "ОТР", "ДЛГ"}
DOCUMENT_PREFIXES = CODE_PREFIXES | {"РТО", "СТП", "РПО", "ИН", "НТО", "ПИ", "РИ", "РЭ", "ТЗ"}
OWN_REV_HEAD_RE = re.compile(r"(?i)(?<![А-Яа-яЁё])(?:редакци[яи]|ред\.)\s*(?:№\s*)?(\d+)(?!\d)")
SUPERSEDES_HEAD_RE = re.compile(r"(?i)(?<![А-Яа-яЁё])(?:введ[её]н\w*\s+|вводится\s+)?взамен\s+(?P<what>[^;\n]+?)\s*(?:[.;]\s|[.;]?$|\n)")


def _code_in(text: str) -> str:
    for m in CODE_RE.finditer(text or ""):
        code = re.sub(r"\s+", " ", m.group(1)).strip()
        prefix = re.match(r"[А-ЯЁA-Z]+", code).group(0)
        if prefix in CODE_STOP:
            continue
        if not re.search(r"[-–.]", code) and prefix not in CODE_PREFIXES:
            continue
        return code
    return ""


def split_edition(code: str) -> tuple[str, str]:
    """«ОСТ-С 1 02417-2023» → («ОСТ-С 1 02417», «2023»): год в конце обозначения — это издание документа."""
    m = re.match(r"^(.*\d)\s*[-–]\s*((?:19|20)\d{2})$", code or "")
    if m and re.search(r"[А-ЯЁA-Z]", m.group(1)):
        return m.group(1).strip(), m.group(2)
    return code, ""


def _own_code_in(text: str) -> str:
    """Не принимать обозначение оборудования в названии за код документа."""
    code = _code_in(text)
    if not code:
        return ""
    prefix = re.match(r"[А-ЯЁA-Z]+", code).group(0)
    before = text[:text.find(code)]
    if prefix in DOCUMENT_PREFIXES or re.search(
            r"(?:регламент|инструкция|программа|руководство|отч[её]т|обозначение|шифр|документ)\s*(?:№\s*)?$", before, re.I):
        return code
    return ""


def infer_identity(doc: Document, body_lines: list[str]) -> None:
    """Обозначение, редакция и «взамен» — из названия и начала текста, если в шапке их нет.

    Реальные документы не несут машинной шапки с doc_code / revision / supersedes: обозначение стоит в названии
    («ОСТ-С 1 02417-2023 Колёса и тормоза …»), редакция — в титуле («РД-АТБ-07, редакция 3»), замена — строкой
    «Введён взамен ОСТ-С 1 02417-2016» / «Вводится взамен редакции 2 от 12.04.2021». Значения из шапки не меняются."""
    head = []
    for ln in body_lines:
        if CLAUSE_RE.match(ln) or SECTION_RE.match(ln):
            break
        if ln.strip():
            head.append(ln.strip())
        if len(head) >= 12:
            break
    head_text = "\n".join(head)
    if not doc.version_date:
        # Собственная дата редакции из титула. Дата заменяемого документа
        # и произвольные даты в требованиях не являются датой этой редакции.
        date_token = r"(?:\d{1,2}\.\d{1,2}\.\d{4}|\d{4}-\d{2}-\d{2})"
        for line in head:
            match = re.search(r"(?:редакци[яи]|ред\.)\s*(?:№?\s*\d+\s*)?(?:от|:)\s*(" + date_token + r")", line, re.I)
            if match and not re.search(r"взамен|замен", line[:match.start()], re.I):
                candidate = _norm_date(match.group(1))
                try:
                    date.fromisoformat(candidate)
                except ValueError:
                    continue
                doc.version_date = candidate
                break
    if not doc.doc_code:
        if re.search(r"№\s*[0-9A-Za-zА-Яа-яЁё][0-9A-Za-zА-Яа-яЁё\-–/.]*\d", doc.title or ""):
            return   # «ДЛГ № 2020-FATA-01020A-03 от …» — номер берёт реестр связей (links.doc_code_of)
        code = _own_code_in(doc.title) or _own_code_in(head_text)
        if code:
            base, year = split_edition(code)
            doc.doc_code = base
            if not doc.revision and year:
                doc.revision = year
    if not doc.revision and doc.doc_code:
        m = OWN_REV_HEAD_RE.search(doc.title) or OWN_REV_HEAD_RE.search(head_text)
        if m:
            doc.revision = m.group(1)
    if not doc.supersedes:
        m = SUPERSEDES_HEAD_RE.search(head_text)
        if m:
            what = m.group("what").strip()
            rm = re.match(r"(?i)(?:редакци\w+|ред\.)\s*(?:№\s*)?(\d+)", what)
            if rm and doc.doc_code:
                doc.supersedes = f"{doc.doc_code} ред. {rm.group(1)}"
            else:
                code = _code_in(what)
                if code:
                    doc.supersedes = code


def segment(doc: Document, hdr_lines: int, pages: list[int]) -> list[Fragment]:
    """Разбить текст на пункты и предложения с сохранением позиций."""
    frags: list[Fragment] = []
    text = doc.text
    lines = text.split("\n")
    offsets = []
    pos = 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln) + 1
    clause = ""
    section = ""
    # сначала собираем пункты: пункт = строка с номером + последующие строки без номера
    blocks: list[tuple[int, int, str]] = []  # (line_idx_start, line_idx_end, clause)
    cur_start = None
    section_marks: dict[int, str] = {}
    before_table = None     # номер пункта до таблицы: после таблицы текст снова относится к нему
    for i, ln in enumerate(lines):
        if i < hdr_lines:
            if ln.strip() and ":" in ln:
                frags.append(Fragment(f"{doc.doc_id}-H{i+1}", doc.doc_id, "шапка", "шапка", i + 1, None,
                                      offsets[i], offsets[i] + len(ln), ln, ln, is_header=True))
            continue
        m = CLAUSE_RE.match(ln) or re.search(r"\bпункт\s+(\d+(?:\.\d+)*)\s*$", ln, re.I)
        t = TABLE_RE.match(ln)
        if not m and SECTION_RE.match(ln):
            if cur_start is not None:
                blocks.append((cur_start, i - 1, clause))
                cur_start = None
            section_marks[i] = ln.strip()
            continue
        if t:
            # «Таблица 3 — …»: строки таблицы ссылаются на таблицу, а не на предыдущий пункт
            if cur_start is not None:
                blocks.append((cur_start, i - 1, clause))
            if before_table is None:
                before_table = clause
            clause = f"Таблица {t.group(1)}"
            cur_start = i
            continue
        if m or not ln.strip():
            if cur_start is not None:
                blocks.append((cur_start, i - 1, clause))
                cur_start = None
            if not ln.strip() and before_table is not None and clause.startswith("Таблица"):
                clause, before_table = before_table, None
            if m:
                clause = m.group(1)
                before_table = None
                cur_start = i
        else:
            if cur_start is None:
                cur_start = i
    if cur_start is not None:
        blocks.append((cur_start, len(lines) - 1, clause))

    if not pages:   # маркеры страниц «[стр. N]» в текстовых копиях PDF
        cur, pages_tmp, seen = None, [], False
        for ln in lines:
            m = re.match(r"^\s*\[(?:стр\.|страница|page)\s*(\d+)\]", ln, re.I)
            if m:
                cur, seen = int(m.group(1)), True
            pages_tmp.append(cur)
        if seen:
            pages = pages_tmp
    n = 0
    section_line = -1
    for (a, b, cl) in blocks:
        heads = [ln_i for ln_i in section_marks if ln_i < a]
        if heads and max(heads) > section_line:
            section_line = max(heads)
            section = section_marks[section_line]
        para_start = offsets[a]
        para_end = offsets[b] + len(lines[b])
        para = text[para_start:para_end]
        m = CLAUSE_RE.match(lines[a]) if not cl.startswith("Таблица") else None
        body_off = para_start + (m.end() if m else 0)
        # заголовок раздела: короткая строка «N Текст» без точки на конце
        first = lines[a].strip()
        if m and "." not in m.group(1) and len(first) < 90 and not first.endswith("."):
            section = first
            section_line = a
        body = text[body_off:para_end]
        lead = len(body) - len(body.lstrip())
        body_off += lead
        body = body.strip()
        if not body:
            continue
        # предложения; строки таблицы («A | B», табуляция) — каждая отдельным фрагментом
        blines = body.split("\n")
        # пункт перечисления — строка с маркером после строки, закончившейся «:», «;» или «.»
        # (в OCR-тексте «- не более 0,014 мм» бывает просто переносом строки)
        is_item = [bool(LIST_RE.match(x)) and k > 0 and blines[k - 1].rstrip().endswith((":", ";", "."))
                   for k, x in enumerate(blines)]
        # строки таблиц и пункты перечислений («- взвешивание баллонов — каждые 12 месяцев;») — отдельными
        # фрагментами; остальной текст между ними — по предложениям (с переносами строк внутри предложения)
        parts, buf = [], []
        for k, x in enumerate(blines):
            # короткая строка-заголовок без точки перед строкой с заглавной буквы («пункт 3. Датчики дыма»)
            heading = (k + 1 < len(blines) and 0 < len(x.split()) <= 8 and not re.search(r"[.,;:!?…\-–—/]\s*$", x)
                       and HEADING_START_RE.match(x) and not HEADING_TAIL_RE.search(x)
                       and re.match(r"\s*[А-ЯЁA-Z«]", blines[k + 1]) and not ROW_RE.search(x))
            if cl.startswith("Таблица") or ROW_RE.search(x) or is_item[k] or heading:
                if buf:
                    parts.extend(SENT_SPLIT_RE.split("\n".join(buf)))
                    buf = []
                parts.append(x)
            else:
                buf.append(x)
        if buf:
            parts.extend(SENT_SPLIT_RE.split("\n".join(buf)))
        parts = [p for p in parts if p.strip()]
        idx = 0
        for part in parts:
            k = body.find(part, idx)
            if k < 0:
                continue
            idx = k + len(part)
            s_start = body_off + k
            s_end = s_start + len(part)
            line_no = text.count("\n", 0, s_start) + 1
            n += 1
            frags.append(Fragment(
                frag_id=f"{doc.doc_id}-F{n:03d}", doc_id=doc.doc_id, clause=cl or "—", section=section,
                line_no=line_no, page=(pages[line_no - 1] if pages and line_no - 1 < len(pages) else None),
                start=s_start, end=s_end, text=text[s_start:s_end], paragraph=para.strip(),
            ))
    return frags


def location_label(fr: Fragment) -> str:
    if fr.clause.startswith("Таблица"):
        loc = fr.clause
    else:
        loc = f"п. {fr.clause}" if fr.clause not in ("—", "шапка") else ("шапка" if fr.clause == "шапка" else "б/н")
    loc += f", строка {fr.line_no}" if fr.page is None else f", стр. {fr.page}, строка {fr.line_no}"
    return loc


def resolve_revisions(docs: list[Document], analysis_date: str | None = None) -> None:
    """Определить, какая редакция действует на дату анализа (реестр версий корпуса)."""
    ad = analysis_date or date.today().isoformat()
    replacement_words = ("заменён", "заменен", "superseded")
    inactive_words = ("отменён", "отменен", "утратил", "недейств", "cancel", "withdrawn")
    for d in docs:
        d.in_force, d.force_note, d.revision_end, d.cancellation_fragment = True, "", "", ""
        successors = [n for n in docs if n is not d and (
            (d.doc_code and _code_key(n.doc_code) == _code_key(d.doc_code) and _rev_num(n.revision) > _rev_num(d.revision))
            or (n.supersedes and _code_key(n.supersedes) in (_code_key(d.doc_id), _code_key(f"{d.doc_code} ред. {d.revision}"))))]
        status = d.status.lower()
        start = d.effective_date or d.version_date
        replacement_dates = [n.effective_date or n.version_date for n in successors
                             if (n.effective_date or n.version_date) > start]
        if any(w in status for w in inactive_words):
            d.in_force = False
            d.force_note = f"статус в шапке: «{d.status}»"
        elif any(w in status for w in replacement_words):
            transition = min(replacement_dates, default="")
            if not transition or transition <= ad:
                d.in_force = False
                d.revision_end = transition
                d.force_note = f"статус в шапке: «{d.status}»" + (f" с {transition}" if transition else "")
        if start > ad:
            d.in_force = False
            d.force_note = f"редакция вступает в силу {start} (после даты анализа {ad})"
    by_code: dict[str, list[Document]] = {}
    for d in docs:
        if d.doc_code:
            by_code.setdefault(_code_key(d.doc_code), []).append(d)
    for code, group in by_code.items():
        valid = [d for d in group if d.in_force and (d.effective_date or d.version_date) and (d.effective_date or d.version_date) <= ad]
        if len(valid) < 2:
            continue
        valid.sort(key=lambda d: ((d.effective_date or d.version_date) or "", _rev_num(d.revision)))
        latest = valid[-1]
        for d, successor in zip(valid, valid[1:]):
            if d.in_force:
                d.in_force = False
                d.revision_end = successor.effective_date or successor.version_date
                d.force_note = f"заменена редакцией {successor.doc_code} ред. {successor.revision} с {d.revision_end} ({successor.doc_id})"
            if not d.superseded_by:
                d.superseded_by = latest.doc_id
    for d in docs:
        if d.supersedes and not (d.effective_date or d.version_date):
            d.force_note = f"Дата замены {d.supersedes} не установлена: требуется подтверждение эксперта; переход не применён."
    # явные ссылки «заменяет» в шапке
    for d in docs:
        if d.supersedes and d.in_force and (d.effective_date or d.version_date) and (d.effective_date or d.version_date) <= ad:
            for o in docs:
                if o is d:
                    continue
                if _code_key(d.supersedes) in (_code_key(f"{o.doc_code} ред. {o.revision}"), _code_key(f"{o.doc_code}-{o.revision}"), _code_key(o.doc_id)):
                    if o.in_force:
                        o.in_force = False
                        o.revision_end = d.effective_date or d.version_date
                        o.force_note = f"заменён документом {d.doc_id} с {(d.effective_date or d.version_date)} (поле «заменяет»: {d.supersedes})"
                    o.superseded_by = o.superseded_by or d.doc_id


def _code_key(s: str) -> str:
    return re.sub(r"[\s\-_.]+", "", s.lower().replace("ё", "е"))


def _rev_num(s: str) -> float:
    m = re.search(r"\d+(?:\.\d+)?", s or "")
    return float(m.group(0)) if m else 0.0
