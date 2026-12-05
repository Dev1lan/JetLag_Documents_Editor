"""Verify English model assisted extraction through a controlled local HTTP provider."""

import argparse
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from benchmark_precision_recall import get_json, write_json


EMAIL = "qa-model-control@example.org"
INDICATORS = {
    "4.1": {"name": "Pump P-01 operating pressure", "entity": "pump P-01",
            "attribute": "pressure", "units": ["MPa"]},
    "4.2": {"name": "Pump P-01 mass", "entity": "pump P-01",
            "attribute": "mass", "units": ["kg", "g"]},
    "4.3": {"name": "Backup relay enabled", "entity": "backup relay R-01",
            "attribute": "enabled", "value_type": "enum", "enum_values": ["yes", "no", "да", "нет"]},
}
LEFT = (
    ("Operating pressure of pump P-01 shall not exceed 5 MPa.", "not exceed 5 MPa"),
    ("Mass of pump P-01 is 1 kg.", "1 kg"),
    ("Backup relay R-01 enabled: Yes.", "Yes"),
)
RIGHT_EN = (
    ("Operating pressure of pump P-01 shall be at least 8 MPa.", "at least 8 MPa"),
    ("Mass of pump P-01 is 1000 g.", "1000 g"),
    ("Backup relay R-01 enabled: No.", "No"),
)
RIGHT_RU = (
    ("Давление насоса P-01 — не менее 8 МПа.", "не менее 8 МПа"),
    ("Масса насоса P-01 — 1000 г.", "1000 г"),
    ("Резервное реле R-01 включено: Нет.", "Нет"),
)
VALUES = dict(LEFT + RIGHT_EN + RIGHT_RU)


def document(title, rows):
    header = f"title: {title}\ndoc_type: standard\nversion_date: 2026-01-15\n---\n4 Requirements\n"
    return header + "\n".join(f"4.{i} {quote}" for i, (quote, _) in enumerate(rows, 1)) + f"\nContact: {EMAIL}\n"


class Fixture(BaseHTTPRequestHandler):
    mode = "valid"
    requests = []

    def log_message(self, *_):
        pass

    def do_POST(self):
        assert self.path == "/v1/chat/completions"
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert body["model"] == "qwen3.8-27b"
        user = body["messages"][-1]["content"]
        row = {"plain_test_email": EMAIL in user,
               "labels": re.findall(r"\[PII_EMAIL_[a-f0-9]{24}\]", user)}
        self.requests.append(row)
        if self.mode == "http_failure":
            row["stage"], row["status"] = "discovery", 504
            self.send_response(504)
            self.end_headers()
            return
        if user.startswith("Составь каталог"):
            row["stage"] = "discovery"
            result = {"indicators": list(INDICATORS.values())}
        elif user.startswith("Объедини только синонимы"):
            row["stage"] = "normalization"
            specs = json.loads(user.split("\n", 1)[1])
            result = {"groups": [[key] for key in specs]}
        else:
            row["stage"] = "collection"
            before, source = user.split("\nТекст:\n", 1)
            assert "\nПоказатели:\n" in before
            specs = json.loads(before.split("\nПоказатели:\n", 1)[1])
            keys = {spec["name"]: key for key, spec in specs.items()}
            claims = []
            for clause, quote in re.findall(r"^(4\.\d) (.+)$", source, re.M):
                value = VALUES[quote]
                claim = {"indicator_id": keys[INDICATORS[clause]["name"]], "quote": quote,
                         "offset": source.index(quote), "value_text": value,
                         "value_offset": quote.index(value), "condition_known": True}
                if self.mode == "invalid" and quote == LEFT[0][0]:
                    claims.append({**claim, "quote": "The pressure is 999 MPa.", "value_text": "999 MPa"})
                    claims.append({**claim, "value_text": "5 MPa", "value_offset": quote.index("5 MPa")})
                claims.append(claim)
            result = {"claims": claims}
        raw = json.dumps({"choices": [{"message": {"content": json.dumps(result, ensure_ascii=False)}}]}).encode()
        row["status"] = 200
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def run(out):
    with TemporaryDirectory(prefix="jetlag-english-model-") as work, ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as model:
        os.environ.update(
            SBORSHCHIK_WORKSPACE=work, LLM_MODEL="qwen3.8-27b",
            LLM_BASE_URL=f"http://127.0.0.1:{model.server_port}/v1", LLM_API_KEY="",
            LLM_CACHE_DIR=str(Path(work) / "cache"), LLM_COLLECTION_BATCH_SIZE="3",
            LLM_COLLECTION_NUMERIC_WINDOW="0",
        )
        from fastapi.testclient import TestClient

        from app import main, llm

        server = Thread(target=model.serve_forever, daemon=True)
        server.start()
        evidence = []
        try:
            with TestClient(main.app) as client:
                for cohort, mode, right in (
                    ("en-en", "valid", RIGHT_EN), ("ru-en", "valid", RIGHT_RU),
                    ("en-invalid-response", "invalid", RIGHT_EN),
                    ("en-http-504", "http_failure", RIGHT_EN),
                ):
                    Fixture.mode = mode
                    Fixture.requests.clear()
                    llm.CACHE_DIR = Path(work) / cohort
                    llm.CACHE_DIR.mkdir()
                    docs = {"standard.txt": document("Training Standard", LEFT),
                            "procedure.txt": document("Training Procedure", right)}
                    upload = get_json(client.post(
                        "/api/upload", data={"name": cohort},
                        files=[("files", (name, value.encode(), "text/plain")) for name, value in docs.items()],
                    ))
                    analysis = get_json(client.post(
                        "/api/analyze", json={"corpus": upload["corpus"], "backend": "openai_compat",
                                              "analysis_date": "2026-12-05"},
                    ))["run"]
                    workflow = analysis["workflow"]
                    requests = Fixture.requests.copy()
                    cards = [c for c in get_json(client.get("/api/conflicts")) if not c.get("is_info")]
                    claims = [c for c in main.store.all("claims") if c["source"] == "llm-catalog"]
                    public_report = client.get("/api/export/json")
                    public_report.raise_for_status()
                    findings = public_report.json()["findings"]
                    assert len(findings) == len(cards) == 2
                    for finding in findings:
                        assert all(finding[key] for key in ("doc_a", "doc_b", "section_a", "section_b",
                                                            "quote_a", "quote_b", "object", "type",
                                                            "rule_applied", "basis", "unification"))
                        assert finding["rule_applied"] == "expert_required"
                        for side in ("a", "b"):
                            assert finding[f"quote_{side}"] in docs[finding[f"doc_{side}"]]
                    cache = list(llm.CACHE_DIR.glob("*.json"))
                    assert not any(r["plain_test_email"] for r in requests)
                    assert len({marker for r in requests for marker in r["labels"]}) == 1
                    assert EMAIL not in public_report.text
                    assert all(EMAIL not in path.read_text("utf-8") for path in cache)
                    assert [r["status"] for r in requests] == [r["status"] for r in workflow["transport"]["requests"]]
                    if mode == "http_failure":
                        assert not workflow["complete"] and workflow["provider_stopped"] and not claims
                        assert [r["status"] for r in requests] == [504]
                    else:
                        assert len(claims) == 6 and {c["quote"] for c in claims} == {q for q, _ in LEFT + right}
                        assert workflow["complete"] == (mode == "valid")
                        assert workflow["dropped"] == (2 if mode == "invalid" else 0)
                        assert [r["stage"] for r in requests] == [
                            "discovery", "discovery", "normalization", "collection", "collection",
                        ]
                        assert {tuple(c[f"claim_{side}_obj"]["clause"] for side in ("a", "b")) for c in cards} == {
                            ("4.1", "4.1"), ("4.3", "4.3"),
                        }
                        assert len(cards) == 2
                    evidence.append({"case": cohort, "backend": analysis["backend"], "requests": requests,
                                     "workflow": workflow, "model_claims": claims, "cards": cards,
                                     "export_findings": findings, "cache_entries": len(cache),
                                     "privacy_checks_passed": True})
                    print(cohort, f"{len(requests)} HTTP, {len(claims)} model claims, {len(cards)} cards, "
                          f"complete={workflow['complete']}", flush=True)
                main.store.conn.close()
        finally:
            model.shutdown()
            server.join()
    write_json(out, {"provider": "deterministic localhost fixture, no real model", "runs": evidence})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    run(parser.parse_args().out)
