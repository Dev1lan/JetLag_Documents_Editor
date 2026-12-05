"""Положительные контрольные проверки, одинаковые для обеих веток."""
from itertools import permutations

from app.pipeline import ROOT, list_corpus, run_pipeline


def analyze(files, day, reference=None):
    return run_pipeline(list(files), backend="rules", analysis_date=day, reference=reference, log=lambda *_: None)


def demo_signature(result):
    claims = {c["claim_id"]: c for c in result["claims"]}
    filenames = {d["doc_id"]: d["filename"] for d in result["documents"]}

    def location(claim_id):
        if not claim_id:
            return ()
        c = claims[claim_id]
        return filenames[c["doc_id"]], c["clause"], c["value_raw"], c["quote"]

    def pair(record):
        return tuple(sorted([location(record["claim_a"]), location(record["claim_b"])]))

    findings = sorted((pair(c), c["type"], c["rule_applied"], location(c["winner_claim"]),
                       location(c["target_claim"]), c["proposed_value"] or "", c["expert_required"])
                      for c in result["conflicts"])
    notes = sorted((pair(n), n["kind"], n["rule_applied"], n["note"]) for n in result["notes"])
    return findings, notes


def test_all_120_demo_file_orders():
    paths = list_corpus(ROOT / "fixtures" / "demo")
    reference = {"filename": "01-reference.txt", "clause": "3.2", "confirmed": True}
    expected = demo_signature(analyze(paths, "2026-12-05", reference))
    assert len(paths) == 5
    for order in permutations(paths):
        assert demo_signature(analyze(order, "2026-12-05", reference)) == expected, [p.name for p in order]


def test_dated_revision_updates_reference_on_effective_day(tmp_path):
    old, new, use = (tmp_path / (n + ".txt") for n in ["old", "new", "use"])
    old.write_text("doc_id: OLD\ndoc_code: РТО-77\nrevision: 1\nversion_date: 2025-01-01\n\n"
                   "1.1 Работы выполняют по инструкции.\n", "utf-8")
    new.write_text("doc_id: NEW\ndoc_code: РТО-77\nrevision: 2\nversion_date: 2026-11-01\n"
                   "effective_date: 2026-12-05\nsupersedes: OLD\n\n3.2 Вводится взамен РТО-77 ред. 1.\n", "utf-8")
    use.write_text("doc_id: USE\n\n1.1 Работы выполнять по РТО-77 ред. 1.\n", "utf-8")
    for day, active in [("2026-12-04", False), ("2026-12-05", True), ("2026-12-06", True)]:
        r = analyze([old, new, use], day)
        states = {d["doc_id"]: d["in_force"] for d in r["documents"]}
        outdated_link = any(c["doc_a"] == "USE" and c["type"] == "revision" for c in r["conflicts"])
        assert (states["OLD"], states["NEW"], outdated_link) == (not active, active, active), day


def test_dated_cancellation_points_to_source_clause(tmp_path):
    old, new = tmp_path / "old.txt", tmp_path / "new.txt"
    old.write_text("doc_id: OLD\ndoc_code: ABC-100\nversion_date: 2025-01-01\n\n"
                   "1.1 Интервал контроля — 12 месяцев.\n", "utf-8")
    new.write_text("doc_id: NEW\ndoc_code: DEF-200\nversion_date: 2026-11-01\n"
                   "effective_date: 2026-12-05\n\n3.2 Отменяет ABC-100.\n", "utf-8")
    for day, active in [("2026-12-04", True), ("2026-12-05", False), ("2026-12-06", False)]:
        r = analyze([old, new], day)
        state = next(d for d in r["documents"] if d["doc_id"] == "OLD")
        assert state["in_force"] == active, day
        if not active:
            assert "NEW" in state["force_note"] and "3.2" in state["force_note"]
