"""Point edits to simple text PDFs, with extraction and rendering checks."""
from __future__ import annotations

from contextlib import closing
from io import BytesIO
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from pypdf.generic import (ArrayObject, ByteStringObject, ContentStream, DecodedStreamObject,
                           NameObject, TextStringObject, create_string_object)

from . import privacy
from .ingest import read_raw


class ManualPDFEdit(ValueError):
    pass


def _text(page):
    return "\n".join((page.extract_text() or "").splitlines())


def _edit_difference(old, new):
    prefix = 0
    while prefix < min(len(old), len(new)) and old[prefix] == new[prefix]:
        prefix += 1
    suffix = 0
    while suffix < min(len(old), len(new)) - prefix and old[-1-suffix] == new[-1-suffix]:
        suffix += 1
    return prefix, old[prefix:len(old)-suffix], new[prefix:len(new)-suffix]


def _variants(stream, old, new):
    original = stream.get_data()
    patterns = set()
    for encoding in ("ascii", "utf-16-be"):
        find, replace = old.encode(encoding), new.encode(encoding)
        patterns.update({(find, replace), (find.hex().encode(), replace.hex().encode()),
                         (find.hex().upper().encode(), replace.hex().upper().encode())})
    for find, replace in sorted(patterns):
        start = original.find(find)
        while start >= 0:
            yield original[:start] + replace + original[start + len(find):]
            start = original.find(find, start + 1)


def _encoded_variants(stream, old, new):
    for operands, opcode in stream.operations:
        if opcode not in (b"Tj", b"TJ", b"'", b'"'):
            continue
        parts = operands[0] if opcode == b"TJ" else operands
        if not isinstance(parts, (list, ArrayObject)):
            continue
        for i, part in enumerate(parts):
            if not isinstance(part, (TextStringObject, ByteStringObject)):
                continue
            data = part.original_bytes if isinstance(part, TextStringObject) else bytes(part)
            for encoding in ("ascii", "utf-16-be"):
                find, replace = old.encode(encoding), new.encode(encoding)
                start = data.find(find)
                while start >= 0:
                    changed = data[:start] + replace + data[start + len(find):]
                    parts[i] = create_string_object(changed) if isinstance(part, TextStringObject) else ByteStringObject(changed)
                    try:
                        variant = ContentStream(None, stream.pdf)
                        variant.operations = stream.operations
                        yield variant.get_data()
                    finally:
                        parts[i] = part
                    start = data.find(find, start + 1)


def _replace(page, reader, edit):
    before = _text(page)
    start, end = edit["start"], edit["end"]
    expected = before[:start] + edit["new"] + before[end:]
    shift, old, new = _edit_difference(edit["old"], edit["new"])
    if not old and not new:
        return
    if not old or not new or not old.isascii() or not new.isascii() or "\n" in old + new:
        raise ManualPDFEdit("Место замены разбито на строки или требует проверки шрифта.")
    content = NameObject("/Contents")
    original = page.raw_get(content)
    stream = ContentStream(page.get_contents(), reader)
    matches = set()
    try:
        for variants in (_variants, _encoded_variants):
            for attempt, variant in enumerate(variants(stream, old, new)):
                if attempt >= 128:
                    raise ManualPDFEdit("На странице слишком много похожих мест для надёжной замены.")
                candidate = DecodedStreamObject()
                candidate.set_data(variant)
                page[content] = candidate
                if _text(page) == expected:
                    matches.add(variant)
                if len(matches) > 1:
                    break
            if matches:
                break
    finally:
        page[content] = original
    if len(matches) != 1:
        raise ManualPDFEdit("Не удалось однозначно связать замену с глифами в текстовом слое.")
    candidate = DecodedStreamObject()
    candidate.set_data(matches.pop())
    page[content] = candidate
    edit["render_area"] = start + shift, old


def _render_check(original, corrected, by_page, page_texts, corrected_texts):
    from PIL import ImageChops
    import pypdfium2 as pdfium

    scale = 2
    with pdfium.PdfDocument(original) as before, pdfium.PdfDocument(corrected) as after:
        for i, text in enumerate(page_texts):
            a, b = before[i], after[i]
            if a.get_width() * a.get_height() * scale**2 > 24_000_000:
                raise ManualPDFEdit("Размер страницы превышает предел автоматической проверки вёрстки.")
            with closing(a.render(scale=scale, rev_byteorder=True)) as a_bitmap, \
                    closing(b.render(scale=scale, rev_byteorder=True)) as b_bitmap:
                diff = ImageChops.difference(a_bitmap.to_pil().convert("RGB"), b_bitmap.to_pil().convert("RGB"))
            if not diff.getbbox() and not by_page.get(i):
                continue
            with closing(b.get_textpage()) as layer:
                actual = layer.get_text_range(0, layer.count_chars()).replace("\r\n", "\n")
                if actual.rstrip("\n") != corrected_texts[i].rstrip("\n"):
                    raise ManualPDFEdit("После замены текстовый слой расходится с отображением страницы.")
            with closing(a.get_textpage()) as layer:
                visual_text = layer.get_text_range(0, layer.count_chars()).replace("\r\n", "\n")
                if visual_text.rstrip("\n") != text.rstrip("\n"):
                    raise ManualPDFEdit("Текстовый слой и порядок отображения страницы расходятся.")
                for edit in by_page.get(i, []):
                    if "render_area" not in edit:
                        continue
                    start, old = edit["render_area"]
                    pdfium_index = start + text[:start].count("\n")
                    boxes = [layer.get_charbox(j) for j in range(pdfium_index, pdfium_index + len(old))]
                    left = int(min(x[0] for x in boxes) * scale) - 2
                    top = int((a.get_height() - max(x[3] for x in boxes)) * scale) - 2
                    right = int(max(x[2] for x in boxes) * scale) + 3
                    bottom = int((a.get_height() - min(x[1] for x in boxes)) * scale) + 3
                    box = (max(0, left), max(0, top), min(diff.width, right), min(diff.height, bottom))
                    if not diff.crop(box).getbbox():
                        raise ManualPDFEdit("Замена не видна в ожидаемом месте страницы.")
                    diff.paste((0, 0, 0), box)
            if diff.getbbox():
                raise ManualPDFEdit("Изменилась вёрстка или соседний текст за пределами правки.")


def write_pdf_copy(doc, edits, expected, target):
    source = Path(doc.get("path") or "")
    if not source.is_file() or source.suffix.lower() != ".pdf":
        raise ManualPDFEdit("Исходный PDF недоступен.")
    original = source.read_bytes()
    reader = PdfReader(BytesIO(original))
    if reader.is_encrypted:
        raise ManualPDFEdit("PDF защищён или зашифрован.")
    if any(key in reader.root_object for key in ("/Perms", "/AcroForm", "/DSS")) or b"/ByteRange" in original:
        raise ManualPDFEdit("PDF подписан, содержит форму или ограничения редактирования.")
    if any(key in reader.root_object for key in ("/Names", "/OCProperties", "/OpenAction", "/AA", "/StructTreeRoot")):
        raise ManualPDFEdit("PDF содержит вложения, дополнительные слои или сложную структуру.")
    guard = privacy.guard()
    if guard.redact(doc["text"]) != doc["text"] or guard.redact(expected) != expected:
        raise ManualPDFEdit("Публичная PDF-копия требует ручного обезличивания.")
    page_texts = [_text(page) for page in reader.pages]
    if not page_texts or any(not text.strip() for text in page_texts):
        raise ManualPDFEdit("В документе есть страницы без надёжного текстового слоя.")
    if "\n".join(page_texts) != doc["text"]:
        raise ManualPDFEdit("Исходный PDF изменился после анализа.")
    by_page = {}
    offset = 0
    ranges = []
    for text in page_texts:
        ranges.append((offset, offset + len(text)))
        offset += len(text) + 1
    for edit in edits:
        if edit.get("skipped"):
            if any(other["start"] == edit["start"] and other["new"] == edit["new"] and not other.get("skipped")
                   for other in edits):
                continue
            raise ManualPDFEdit("Принятые правки пересекаются.")
        page_no = next((i for i, (start, end) in enumerate(ranges)
                        if start <= edit["start"] < edit["end"] <= end), None)
        if page_no is None:
            raise ManualPDFEdit("Границы замены выходят за пределы одной страницы.")
        offset = ranges[page_no][0]
        by_page.setdefault(page_no, []).append({**edit, "start": edit["start"] - offset, "end": edit["end"] - offset})
    writer = PdfWriter()
    for i, page in enumerate(reader.pages):
        if (page.rotation or page.cropbox != page.mediabox or any(float(p) for p in page.mediabox[:2])
                or set(page) - {"/Type", "/Parent", "/Resources", "/Contents", "/MediaBox", "/CropBox", "/Rotate", "/Trans"}
                or set(page["/Resources"]) - {"/Font", "/ProcSet"}):
            raise ManualPDFEdit("Вёрстка содержит изображения, аннотации или нестандартные границы страницы.")
        for edit in sorted(by_page.get(i, []), key=lambda x: -x["start"]):
            _replace(page, reader, edit)
        writer.add_page(page)
    buffer = BytesIO()
    writer.write(buffer)
    corrected = buffer.getvalue()
    corrected_texts = [_text(page) for page in PdfReader(BytesIO(corrected)).pages]
    if "\n".join(corrected_texts) != expected:
        raise ManualPDFEdit("Повторное извлечение показало расхождение в правке или соседнем тексте.")
    _render_check(original, corrected, by_page, page_texts, corrected_texts)
    target.write_bytes(corrected)


def manual_instructions(doc, edits, reason):
    try:
        text, pages = read_raw(Path(doc["path"]))
        if text != doc["text"]:
            pages = []
    except Exception:
        pages = []
    lines = doc["text"].split("\n")
    instructions = []
    for edit in edits:
        line = doc["text"].count("\n", 0, edit["start"])
        instructions.append({"doc_id": doc["doc_id"], "filename": doc["filename"],
            "location": f"стр. {pages[line]}" if line < len(pages) else edit.get("location") or "страница не определена",
            "quote": lines[line] if line < len(lines) else edit.get("old", ""),
            "replacement": edit["new"], "old_value": edit.get("old", ""),
            "reason": reason + " Откройте исходник и согласуйте замену вручную."})
    return instructions
