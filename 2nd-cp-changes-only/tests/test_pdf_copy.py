from hashlib import sha256
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from app.edits import write_outputs
from app.ingest import read_raw


def make_pdf(path, *, protected=False, signed=False, scan=False):
    writer = PdfWriter()
    lines = ["Width of unit A: 24 mm.", "Limits near unit A: 24 mm.", "Service schedule unchanged."]
    for text in [lines[:2], lines[2:]]:
        page = writer.add_blank_page(350, 240)
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
        stream = DecodedStreamObject()
        operations = "\n".join(f"1 0 0 1 36 {175 - i * 36} Tm ({line}) Tj" for i, line in enumerate(text))
        stream.set_data((f"BT /F1 14 Tf {operations} ET" if not scan else "").encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    if signed:
        writer.root_object[NameObject("/Perms")] = DictionaryObject()
    if protected:
        writer.encrypt("protected")
    writer.write(path)


def sample(path, text):
    return {"doc_id": "PDF-01", "title": "Training PDF", "filename": path.name, "text": text, "path": str(path)}


def replace(doc, value):
    start = doc["text"].index("24")
    return [{"start": start, "end": start + 5, "new": value, "location": "стр. 1"}]


def test_point_edit_keeps_repeated_neighbor_and_second_page(tmp_path):
    source = tmp_path / "input.pdf"
    make_pdf(source)
    original = sha256(source.read_bytes()).digest()
    text, pages = read_raw(source)
    doc = sample(source, text)
    result = write_outputs(doc, replace(doc, "12 mm"), tmp_path / "output")
    assert "pdf" in result, result.get("manual_review")
    copy = Path(result["pdf"])
    assert read_raw(copy) == (text.replace("24", "12", 1), pages)
    assert len(PdfReader(copy).pages) == 2 and sha256(source.read_bytes()).digest() == original


@pytest.mark.parametrize(("variant", "expected"), [
    ("protected", "защищён"), ("signed", "подписан"), ("scan", "текстового слоя"),
    ("layout", "вёрстка"), ("privacy", "обезличивания"),
])
def test_unsafe_pdf_has_manual_location_quote_and_replacement(tmp_path, variant, expected):
    source = tmp_path / "input.pdf"
    make_pdf(source, **{variant: True} if variant in ("protected", "signed", "scan") else {})
    text = "Width of unit A: 24 mm."
    if variant not in ("protected", "scan"):
        text = read_raw(source)[0]
    if variant == "privacy":
        text += "\nContact: synthetic@example.org"
    doc = sample(source, text)
    replacement = "120 mm" if variant == "layout" else "12 mm"
    result = write_outputs(doc, replace(doc, replacement), tmp_path / "output")
    assert "pdf" not in result, result
    instruction, = result["manual_review"]
    assert instruction["location"] == "стр. 1" and instruction["quote"] == "Width of unit A: 24 mm."
    assert instruction["replacement"] == replacement
    assert expected.lower() in instruction["reason"].lower()
