"""«Внести правку»: принятые решения применяются к КОПИИ документа (исходные файлы не меняются).

Выход в каталоге output/:
  <имя>_<идентификатор>_правки.txt   — исправленная копия;
  <имя>_<идентификатор>_правки.diff  — unified diff относительно оригинала;
  <имя>_<идентификатор>_правки.docx  — копия с отслеживаемыми исправлениями Word (w:del / w:ins), автор «Сборщик правок».
"""
from __future__ import annotations

import difflib
from datetime import datetime, timezone
from hashlib import file_digest
from pathlib import Path
import os
from . import privacy
from .pdf_copy import ManualPDFEdit, manual_instructions, write_pdf_copy

AUTHOR = "Сборщик правок"
PUBLIC_COPY_VERSION = 2


def edit_span(conflict: dict, target: dict, winner: dict | None, new_value: str, action: str) -> tuple[int, int, str]:
    """Определить заменяемый фрагмент исходного текста и текст замены."""
    kind = target["kind"]
    if kind == "modality" and action in ("accept", "choose") and winner:
        return target["quote_start"], target["quote_end"], winner["quote"]
    if kind in ("term", "reference", "modality", "enum"):
        s, e = target["value_start"], target["value_end"]
        if kind == "modality" and action == "edit":
            s, e = target["quote_start"], target["quote_end"]
    elif winner is not None and winner.get("bound") != target.get("bound") and action != "edit":
        s, e = target["value_start"], target["value_end"]
    else:
        s, e = target["num_start"], target["num_end"]
    return s, e, new_value


def apply_edits(original: str, edits: list[dict]) -> tuple[str, list[dict]]:
    """edits: [{start, end, new, conflict_id}] → (текст, применённые правки с позициями)."""
    applied = []
    taken: list[tuple[int, int]] = []
    for ed in sorted(edits, key=lambda x: (x["start"], x["end"])):
        if any(not (ed["end"] <= a or ed["start"] >= b) for a, b in taken):
            ed = {**ed, "skipped": "пересекается с другой правкой"}
            applied.append(ed)
            continue
        s, e, new = ed["start"], ed["end"], ed["new"]
        if original[s:e].endswith(".") and not new.endswith(".") and (e >= len(original) or original[e] in "\n "):
            e -= 1
        taken.append((s, e))
        applied.append({**ed, "start": s, "end": e, "old": original[s:e]})
    text = original
    for ed in sorted([a for a in applied if "skipped" not in a], key=lambda x: -x["start"]):
        text = text[:ed["start"]] + ed["new"] + text[ed["end"]:]
    return text, applied


def write_outputs(doc: dict, edits: list[dict], out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    original = doc["text"]
    new_text, applied = apply_edits(original, edits)
    g = privacy.guard()
    safe_original, safe_edits = privacy.public_edits(original, applied)
    safe_new = g.redact(new_text)
    private_dir = out_dir.parent / "private" / "copies"
    private_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    revision = [(edit["start"], edit["end"], edit["new"]) for edit in applied if not edit.get("skipped")]
    pdf_source_hash = None
    is_pdf = Path(doc["filename"]).suffix.lower() == ".pdf"
    if is_pdf and doc.get("path"):
        try:
            with Path(doc["path"]).open("rb") as stream:
                pdf_source_hash = file_digest(stream, "sha256").hexdigest()
        except OSError:
            pass
    version_id = privacy.local_digest([PUBLIC_COPY_VERSION, doc["doc_id"], doc["filename"], original, revision,
                                       pdf_source_hash])
    local_txt = private_dir / (version_id[:24] + ".txt")
    with os.fdopen(os.open(local_txt, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as stream:
        stream.write(new_text)
    stem = Path(g.redact(doc["filename"])).stem[:80]
    basename = f"{stem}_{version_id[:16]}_правки"
    txt = out_dir / f"{basename}.txt"
    txt.write_text(safe_new, "utf-8")
    diff = "".join(difflib.unified_diff(safe_original.splitlines(True), safe_new.splitlines(True),
                                        fromfile=f"{g.redact(doc['filename'])} (обезличенный оригинал)", tofile=f"{txt.name} (копия с правками)"))
    dpath = out_dir / f"{basename}.diff"
    dpath.write_text(diff, "utf-8")
    docx_path = out_dir / f"{basename}.docx"
    _tracked_docx(safe_original, safe_edits, docx_path, privacy.public(doc))
    result = {"local_txt": str(local_txt), "txt": str(txt), "diff": str(dpath), "docx": str(docx_path),
              "applied": applied, "diff_text": diff}
    if is_pdf:
        from pypdf.errors import PdfReadError
        import pypdfium2

        pdf = out_dir / f"{basename}.pdf"
        try:
            write_pdf_copy(doc, applied, new_text, pdf)
            result["pdf"] = str(pdf)
        except ManualPDFEdit as exc:
            result["manual_review"] = manual_instructions(doc, applied, str(exc))
        except (PdfReadError, pypdfium2.PdfiumError, OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            result["manual_review"] = manual_instructions(doc, applied, "Не удалось подтвердить точность PDF-копии.")
    return result


def _tracked_docx(original: str, applied: list[dict], path: Path, doc: dict) -> None:
    import docx
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    d = docx.Document()
    d.core_properties.title = (f"{doc['title']}"[:230] + " — копия с правками")[:255]   # ограничение DOCX: 255 символов
    d.core_properties.author = AUTHOR
    note = d.add_paragraph()
    r = note.add_run(f"Копия документа {doc['doc_id']} «{doc['title']}» с предложенными правками (режим исправлений). "
                     f"Исходный файл {doc['filename']} не изменён. Не является официальным экспертным заключением.")
    r.italic = True
    date = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    rev_id = [1]

    def run_el(text: str, deleted: bool = False):
        rr = OxmlElement("w:r")
        t = OxmlElement("w:delText" if deleted else "w:t")
        t.set(qn("xml:space"), "preserve")
        t.text = text
        rr.append(t)
        return rr

    def wrap(tag: str, text: str):
        el = OxmlElement(tag)
        el.set(qn("w:id"), str(rev_id[0]))
        el.set(qn("w:author"), AUTHOR)
        el.set(qn("w:date"), date)
        rev_id[0] += 1
        el.append(run_el(text, deleted=(tag == "w:del")))
        return el

    pos = 0
    for line in original.split("\n"):
        ls, le = pos, pos + len(line)
        pos = le + 1
        p = d.add_paragraph()
        cur = ls
        for ed in sorted([a for a in applied if ls <= a["start"] < le or (a["start"] == le and a["end"] == le and line)],
                         key=lambda x: x["start"]):
            if ed["start"] > cur:
                p._p.append(run_el(original[cur:ed["start"]]))
            if ed["end"] > ed["start"]:
                p._p.append(wrap("w:del", original[ed["start"]:min(ed["end"], le)]))
            p._p.append(wrap("w:ins", ed["new"]))
            cur = min(ed["end"], le)
        if cur < le:
            p._p.append(run_el(original[cur:le]))
    d.save(str(path))
