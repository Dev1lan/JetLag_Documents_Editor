"""Rehearse five uploaded TXT files without an operator reference or a live model.

Uses a disposable database and uploads, checks sources and exports, never changes
the active analysis. The generated exercise is synthetic, not an independent benchmark.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from app import main
from app.store import Store

TEXTS = {
    "01-norm.txt": """created_for_testing: true
Нормы технического обслуживания насосов ZK-47
1 Требования
1.1 Масса насоса ZK-47 — 100 кг.
1.2 Давление насоса ZK-47 — 1 МПа.
1.3 Интервал контроля насоса ZK-47 — 12 месяцев.
1.4 Проверка герметичности насоса ZK-47 обязательна.
2 Термины
2.1 Горячий корпус — корпус насоса с температурой выше 80 °C.
""",
    "02-standard.txt": """created_for_testing: true
Стандарт обслуживания насосов ZK-47
1 Требования
1.1 Масса насоса ZK-47 — 100,5 кг.
1.2 Давление насоса ZK-47 — 10 бар.
1.3 Интервал контроля насоса ZK-47 — 24 месяца.
2 Термины
2.1 Горячий корпус — корпус насоса с температурой выше 100 °C.
""",
    "03-instruction.txt": """created_for_testing: true
Инструкция по обслуживанию насоса ZK-47
1 Требования
1.1 Проверка герметичности насоса ZK-47 не требуется.
1.2 Давление насоса ZK-47 — 12 бар.
1.3 Использовать Регламент РТО-ZK-47 ред. 1.
""",
    "04-regulation-old.txt": """created_for_testing: true
Регламент РТО-ZK-47
Редакция 1 от 01.01.2024
1 Требования
1.1 Температура корпуса насоса ZK-47 — не более 90 °C.
""",
    "05-regulation-new.txt": """created_for_testing: true
Регламент РТО-ZK-47
Редакция 2 от 01.01.2025
Вводится взамен редакции 1.
1 Требования
1.1 Температура корпуса насоса ZK-47 — не более 95 °C.
""",
}


def exercise(out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    for name, text in TEXTS.items():
        (out / name).write_text(text, "utf-8")
    original = {name: hashlib.sha256(text.encode()).hexdigest() for name, text in TEXTS.items()}
    saved = main.store, main.UPLOADS, main.OUTPUT, main.CORPORA
    try:
        with TemporaryDirectory(prefix="t1-submission-") as temp:
            root = Path(temp)
            main.store = Store(root / "test.db")
            main.UPLOADS, main.OUTPUT, main.CORPORA = root / "uploads", root / "output", {}
            try:
                with TestClient(main.app) as client:
                    uploaded = client.post("/api/upload", files=[
                        ("files", (name, text.encode(), "text/plain")) for name, text in TEXTS.items()
                    ])
                    uploaded.raise_for_status()
                    analyzed = client.post("/api/analyze", json={"corpus": uploaded.json()["corpus"],
                        "backend": "rules", "analysis_date": "2026-12-05"})
                    analyzed.raise_for_status()
                    run = analyzed.json()["run"]
                    assert run["n_docs"] == 5 and not run.get("reference")
                    state = main._state()
                    claims = {c["claim_id"]: c for c in state["claims"]}
                    docs = {d["doc_id"]: d for d in state["documents"]}
                    types = {c["type"] for c in state["conflicts"]}
                    assert {"numeric", "unit", "date_term", "modality", "terminology", "revision", "revision_superseded"} <= types, types
                    assert any("округл" not in n["note"] and "после приведения" in n["note"] for n in state["notes"])
                    for c in state["conflicts"]:
                        for key in ("claim_a", "claim_b"):
                            claim = claims[c[key]]
                            assert docs[claim["doc_id"]]["text"][claim["quote_start"]:claim["quote_end"]] == claim["quote"]
                    for endpoint, name in [("json", "report.json"), ("html", "report.html"), ("docx", "report.docx")]:
                        response = client.get("/api/export/" + endpoint)
                        response.raise_for_status()
                        (out / name).write_bytes(response.content)
                    for folder in main.UPLOADS.iterdir():
                        for name, digest in original.items():
                            assert hashlib.sha256((folder / name).read_bytes()).hexdigest() == digest
                    result = {"passed": True, "input_files": 5, "operator_reference": False,
                        "live_llm": False, "types": sorted(types), "literal_quotes": True,
                        "unit_equivalence_explained": True, "originals_unchanged": True,
                        "exports": ["JSON", "HTML", "DOCX"], "evaluation_role": "synthetic rehearsal"}
                    (out / "acceptance.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", "utf-8")
                    return result
            finally:
                main.store.conn.close()
    finally:
        main.store, main.UPLOADS, main.OUTPUT, main.CORPORA = saved


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "workspace/submission-smoke")
    print(json.dumps(exercise(parser.parse_args().out), ensure_ascii=False))
