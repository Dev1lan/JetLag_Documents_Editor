"""Source checks shared by review cards and exported reports."""
from .units import BASE, fmt


def _quantity(claim):
    unit = BASE.get(claim.get("dim"), "")
    bound = claim.get("bound")
    if bound in ("range", "tol"):
        return f"[{fmt(claim['lo'])}; {fmt(claim['hi'])}] {unit}"
    sign = {"min": "≥ ", "max": "≤ "}.get(bound, "")
    value = claim.get("value_num")
    return f"{sign}{fmt(value)} {unit}" if value is not None else claim.get("value_raw", "")


def describe(row, claims, documents):
    sides = [claims.get(row.get(key)) for key in ("claim_a", "claim_b")]
    sources = []
    for claim in sides:
        if not claim:
            continue
        doc = documents.get(claim["doc_id"], {})
        start, end = claim.get("quote_start", -1), claim.get("quote_end", -1)
        quote = claim["quote"]
        location = claim.get("location") or claim.get("clause")
        sources.append({
            "doc_id": claim["doc_id"], "claim_id": claim["claim_id"], "filename": doc.get("filename"),
            "clause": claim.get("clause"), "location": location, "quote": quote,
            "quote_check": "verified" if 0 <= start < end and doc.get("text", "")[start:end] == quote
            else "unverified",
            "condition": claim.get("condition"), "modification": claim.get("modification"),
        })
    pair = all(sides)
    a, b = sides
    numeric = pair and a["kind"] == b["kind"] == "numeric"
    quantities = []
    units = "not_applicable"
    if numeric:
        units = "comparable" if a["dim"] == b["dim"] and bool(BASE.get(a["dim"])) else "needs_expert"
        if units == "comparable":
            quantities = [{"original": c["value_raw"], "normalized": _quantity(c)} for c in sides]
    rule = row.get("rule_applied")
    unknown_scope = pair and (not all(c.get("scope_known", True) for c in sides)
                              or bool(a.get("modification")) != bool(b.get("modification")))
    question = ""
    if unknown_scope:
        question = row.get("proposal") or "Для каких модификаций и условий действуют оба требования?"
    elif units == "needs_expert":
        question = "Как соотносятся единицы или основания этих требований для данного объекта?"
    elif row.get("expert_required"):
        question = row.get("proposal") or "Какое требование действует и на каком основании?"
    return {"sources": sources, "units": units, "quantities": quantities,
            "applicability": ("needs_expert" if unknown_scope else "different" if rule == "specific_scope"
                              else "assessed" if pair else "not_applicable"),
            "rule": rule, "basis": row.get("note") if "note_id" in row else row.get("explanation"),
            "question": question}
