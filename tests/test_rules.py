from types import SimpleNamespace as NS

from app.rules import pair_rule, severity


def doc(i, lvl, code="", date="2025-01-01", in_force=True, basis="", text=""):
    return NS(doc_id=i, priority_level=lvl, doc_code=code, version_date=date, in_force=in_force,
              force_note="заменён", basis=basis, text=text, doc_type="x", title=i)


def cl(cid, d):
    return NS(claim_id=cid, doc_id=d)


def test_hierarchy():
    docs = {"A": doc("A", 1), "B": doc("B", 4)}
    rule, w, _ = pair_rule(cl("a", "A"), cl("b", "B"), docs)
    assert rule == "hierarchy" and w.claim_id == "a"


def test_valid_revision_beats_hierarchy():
    docs = {"A": doc("A", 1, in_force=False), "B": doc("B", 4)}
    rule, w, _ = pair_rule(cl("a", "A"), cl("b", "B"), docs)
    assert rule == "valid_revision" and w.claim_id == "b"


def test_newer_version_same_family():
    docs = {"A": doc("A", 3, "РТО-17", "2023-01-01"), "B": doc("B", 3, "РТО-17", "2026-03-01")}
    rule, w, _ = pair_rule(cl("a", "A"), cl("b", "B"), docs)
    assert rule == "newer_version" and w.claim_id == "b"


def test_explicit_link():
    docs = {"A": doc("A", 4, "ТУ 1-1"), "B": doc("B", 4, "ПИ-2", basis="ТУ 1-1")}
    rule, w, _ = pair_rule(cl("a", "A"), cl("b", "B"), docs)
    assert rule == "explicit_link" and w.claim_id == "a"


def test_corroboration_is_advisory():
    docs = {"A": doc("A", 4, "X"), "B": doc("B", 4, "Y")}
    rule, w, explanation = pair_rule(cl("a", "A"), cl("b", "B"), docs, {"a": {"C"}})
    assert rule == "expert_required" and w is None
    assert "Подсказка" in explanation and "(C)" in explanation
    rule, w, _ = pair_rule(cl("a", "A"), cl("b", "B"), docs, {})
    assert rule == "expert_required" and w is None


def test_severity():
    assert severity("modality", "Модальность требований", None, ("must", "may_not")) == "critical"
    assert severity("unit", "Давление", 0.9) == "critical"
    assert severity("numeric", "Масса", 0.03) == "low"
    assert severity("internal", "Масса", 0.01) == "medium"
