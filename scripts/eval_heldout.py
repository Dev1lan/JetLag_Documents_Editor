"""Scoring adapter for the held-out sets data/heldout/set8..10 (independent answer_key format: docs + clauses + quote_a/quote_b, traps).

Usage: uv run python scripts/eval_heldout.py [--backend rules|claude_cli] [--date 2026-12-01] [--json out.json] [-v]

Matching (as suggested in data/heldout/README.md): an app finding matches a key conflict when it names the same pair
of documents (one document for `internal`) and on each side the app quote/line overlaps the key quote or the clause
numbers match. For `revision` key entries the side pointing at the referenced document may be a registry/header claim.
Scope exceptions (`scope_exception: true`) are scored separately: handled = the pair is kept as compatible with rule
`specific_scope`, or flagged with the specific (lower-level) document as winner; wrong = the higher-level document wins.
Traps: a non-informational finding that matches a trap pair is a false positive.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.pipeline import list_corpus, run_pipeline  # noqa: E402
from scripts.benchmark_precision_recall import code_revision  # noqa: E402

TYPE_OK = {
    "numeric": {"numeric", "unit"}, "unit": {"unit", "numeric"}, "date": {"date_term"},
    "modality": {"modality"}, "internal": {"internal"}, "terminology": {"terminology"},
    "revision": {"revision", "revision_superseded"},
}
RULE_OK = {
    "hierarchy": {"hierarchy"}, "newer_version": {"newer_version", "valid_revision"},
    "specific_scope": {"specific_scope"}, "expert": {"expert_required"},
}


def norm(s: str) -> str:
    s = (s or "").lower().replace("ё", "е").replace(" ", " ")
    s = re.sub(r"[«»\"'.,;:—–\-()±/]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def overlap(key_quote: str, text: str) -> bool:
    """Containment either way, or >=60 % of the key quote's content words appear in the app quote/line/context."""
    k, t = norm(key_quote), norm(text)
    if not k or not t:
        return False
    if k in t or t in k:
        return True
    kw = [w for w in k.split() if len(w) > 2 or w.isdigit()]
    tw = set(t.split())
    return bool(kw) and sum(w in tw for w in kw) / len(kw) >= 0.6


def clause_set(c: str) -> set[str]:
    out = set()
    for part in re.split(r"/", c or ""):
        p = part.strip()
        m = re.match(r"(\d+(?:\.\d+)*)", p)
        if m:
            out.add(m.group(1))
        if "титул" in p:
            out.add("титул")
    return out


class Ctx:
    def __init__(self, res: dict):
        self.docs = {d["doc_id"]: d for d in res["documents"]}
        self.claims = {c["claim_id"]: c for c in res["claims"]}
        self.lines = {d["doc_id"]: d["text"].splitlines() for d in res["documents"]}

    def text(self, c: dict) -> str:
        ls = self.lines.get(c.get("doc_id"), [])
        n = (c.get("line_no") or 0) - 1
        line = ls[n] if 0 <= n < len(ls) else ""
        return " ".join([c.get("quote", ""), line, c.get("context", "") or ""])

    def side_ok(self, cid: str | None, doc: str, clause: str, quote: str, allow_header: bool = False) -> bool:
        c = self.claims.get(cid or "")
        if not c:
            return False
        if c.get("doc_id") != doc:
            # revision: the other side is a registry/header claim of the referenced document
            return allow_header and doc in (c.get("doc_id", ""), str(c.get("entity", "")), str(c.get("value_display", "")),
                                            str(c.get("name", "")))
        if allow_header and c.get("kind") in ("registry", "header"):
            return True
        cl = (c.get("clause") or "").rstrip(".")
        want = clause_set(clause)
        if cl and any(cl == w or cl.startswith(w + ".") for w in want if w != "титул"):
            return True
        return overlap(quote, self.text(c))


def match_pair(ctx: Ctx, cf: dict, docs: list[str], clauses: list[str] | None, qa: str, qb: str, is_rev=False,
               b_doc_only=False) -> bool:
    a, b = cf["claim_a"], cf.get("claim_b")
    clauses = clauses or ["", ""]
    for x, y in ((a, b), (b, a)):
        if not ctx.side_ok(x, docs[0], clauses[0], qa):
            continue
        if b_doc_only and ctx.claims.get(y or "", {}).get("doc_id") == docs[1]:
            return True
        if ctx.side_ok(y, docs[1], clauses[1], qb, allow_header=is_rev):
            return True
    return False


def docs_of(ctx: Ctx, cf: dict) -> list[str]:
    return [ctx.claims.get(k or "", {}).get("doc_id", "?") for k in (cf["claim_a"], cf.get("claim_b"))]


def evaluate_set(set_dir: Path, backend: str, date: str) -> dict:
    key = json.loads((set_dir / "answer_key.json").read_text("utf-8"))
    paths = [p for p in list_corpus(set_dir) if p.suffix == ".txt"]
    res = run_pipeline(paths, backend=backend, analysis_date=date, log=lambda *_: None)
    ctx = Ctx(res)
    findings = res["conflicts"]
    notes = res["notes"]
    matched: set[str] = set()
    rows, scope_rows = [], []
    for g in key["conflicts"]:
        is_rev = g["type"] == "revision"
        if g.get("scope_exception"):
            # the specific side (docs[0]) must match its quote/clause; the general side may be any mention of the
            # indicator in docs[1] (the key note names the general value, e.g. 4.3.1, while quote_b is the delegation)
            hits = [c for c in findings if not c.get("is_info")
                    and match_pair(ctx, c, g["docs"], g.get("clauses"), g["quote_a"], g["quote_b"], b_doc_only=True)]
            nh = [n for n in notes if match_pair(ctx, n, g["docs"], g.get("clauses"), g["quote_a"], g["quote_b"], b_doc_only=True)]
            for c in hits:
                matched.add(c["conflict_id"])
            w = [ctx.claims.get(c.get("winner_claim") or "", {}).get("doc_id") for c in hits]
            if hits and all(x == g["expected_winner_doc"] for x in w):
                verdict = "handled (flagged, specific doc wins)"
            elif hits:
                verdict = "WRONG (higher-level doc overrides: " + ", ".join(f"{c['conflict_id']} {c['rule_applied']} winner {x}" for c, x in zip(hits, w)) + ")"
            elif any(n.get("rule_applied") == "specific_scope" for n in nh):
                verdict = "handled (kept compatible, specific_scope)"
            elif nh:
                verdict = "not flagged (compatible, other reason: " + nh[0]["note"][:80] + ")"
            else:
                verdict = "not seen (no finding, no note)"
            scope_rows.append({"id": g["id"], "ok": verdict.startswith("handled"), "verdict": verdict})
            continue
        hits = [c for c in findings if match_pair(ctx, c, g["docs"], g.get("clauses"), g["quote_a"], g["quote_b"], is_rev)]
        real = [c for c in hits if not c.get("is_info")]
        best = (real or hits or [None])[0]
        for c in hits:
            matched.add(c["conflict_id"])
        row = {"id": g["id"], "type": g["type"], "docs": g["docs"], "found": bool(hits), "info_only": bool(hits) and not real}
        if best:
            wdoc = ctx.claims.get(best.get("winner_claim") or "", {}).get("doc_id")
            if g["expected_rule"] == "expert":
                win_ok = best["rule_applied"] == "expert_required"
            else:
                win_ok = wdoc == g["expected_winner_doc"]
            row.update(conflict=best["conflict_id"], got_type=best["type"], type_ok=best["type"] in TYPE_OK[g["type"]],
                       rule=best["rule_applied"], winner=wdoc, winner_ok=win_ok,
                       rule_ok=win_ok and best["rule_applied"] in RULE_OK[g["expected_rule"]],
                       source=best.get("source", "rules"))
        rows.append(row)
    trap_rows = []
    for t in key["traps"]:
        bad = [c["conflict_id"] for c in findings if not c.get("is_info")
               and match_pair(ctx, c, t["docs"], None, t["quote_a"], t["quote_b"])]
        trap_rows.append({"id": t["id"], "ok": not bad, "flagged": bad, "why": t["why_compatible"]})
    trap_hits = {x for t in trap_rows for x in t["flagged"]}
    preds = [c for c in findings if not c.get("is_info")]
    counted = preds + [c for c in findings if c.get("is_info") and c["conflict_id"] in matched]
    extra = [c for c in preds if c["conflict_id"] not in matched]
    info_extra = [c for c in findings if c.get("is_info") and c["conflict_id"] not in matched]

    def desc(cid):
        c = ctx.claims.get(cid or "")
        if not c:
            return "-"
        return f"{c.get('doc_id')}:{c.get('clause') or c.get('location')} «{(c.get('quote') or '')[:160]}»"

    def fdesc(c):
        return {"id": c["conflict_id"], "type": c["type"], "rule": c["rule_applied"], "source": c.get("source", "rules"),
                "is_info": c.get("is_info"), "trap": c["conflict_id"] in trap_hits,
                "winner": ctx.claims.get(c.get("winner_claim") or "", {}).get("doc_id"),
                "a": desc(c["claim_a"]), "b": desc(c.get("claim_b")), "explanation": c.get("explanation", "")[:300]}

    found = [r for r in rows if r["found"]]
    return {
        "set": set_dir.name, "backend": res["run"]["backend"], "n_conflicts": len(rows), "found": len(found),
        "found_info_only": sum(r["info_only"] for r in rows),
        "recall": round(len(found) / len(rows), 3) if rows else 0.0,
        "pred": len(counted), "pred_matched": sum(c["conflict_id"] in matched for c in counted),
        "precision": round(sum(c["conflict_id"] in matched for c in counted) / len(counted), 3) if counted else 0.0,
        "winner_ok": sum(r.get("winner_ok", False) for r in found), "rule_ok": sum(r.get("rule_ok", False) for r in found),
        "type_ok": sum(r.get("type_ok", False) for r in found),
        "traps_ok": sum(t["ok"] for t in trap_rows), "traps": len(trap_rows),
        "scope_ok": sum(s["ok"] for s in scope_rows), "scope": len(scope_rows),
        "llm_pair_findings": sum(c.get("source") == "llm-pair" for c in findings),
        "rows": rows, "scope_rows": scope_rows, "trap_rows": trap_rows,
        "extra": [fdesc(c) for c in extra], "info_extra": [fdesc(c) for c in info_extra],
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT / "data" / "heldout"))
    ap.add_argument("--backend", default="rules")
    ap.add_argument("--date", default="2026-12-01")
    ap.add_argument("--json", help="write full results to this file")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    sets = sorted((p for p in Path(a.root).iterdir() if (p / "answer_key.json").exists()),
                  key=lambda p: int(re.sub(r"\D", "", p.name) or 0))
    commit = code_revision()
    results = [evaluate_set(s, a.backend, a.date) for s in sets]
    if a.json:
        role = ("regression on inspected development sets; not independent" if Path(a.root).resolve() == ROOT / "data/heldout"
                else "supplied data; independence not established")
        Path(a.json).write_text(json.dumps({"commit": commit, "backend": a.backend, "date": a.date,
                                           "evaluation_role": role, "sets": results},
                                           ensure_ascii=False, indent=1), "utf-8")
    print(f"commit {commit}  backend {a.backend}  date {a.date}")
    print(f"{'set':6} {'P':>5} {'R':>5} {'found':>6} {'pred':>5} {'winner':>7} {'rule':>6} {'type':>6} {'traps':>6} {'scope':>6} {'llm':>4}")
    for r in results:
        f = r["found"]
        print(f"{r['set']:6} {r['precision']:5.2f} {r['recall']:5.2f} {f:>3}/{r['n_conflicts']:<2} {r['pred_matched']:>2}/{r['pred']:<2} "
              f"{r['winner_ok']:>3}/{f:<3} {r['rule_ok']:>2}/{f:<3} {r['type_ok']:>2}/{f:<3} {r['traps_ok']:>2}/{r['traps']:<3} "
              f"{r['scope_ok']:>2}/{r['scope']:<3} {r['llm_pair_findings']:>4}")
    S = lambda k: sum(r[k] for r in results)  # noqa: E731
    print(f"TOTAL  P={S('pred_matched') / max(1, S('pred')):.2f} R={S('found') / max(1, S('n_conflicts')):.2f} "
          f"found={S('found')}/{S('n_conflicts')} pred={S('pred_matched')}/{S('pred')} winner={S('winner_ok')}/{S('found')} "
          f"rule={S('rule_ok')}/{S('found')} type={S('type_ok')}/{S('found')} traps={S('traps_ok')}/{S('traps')} "
          f"scope={S('scope_ok')}/{S('scope')}")
    if a.verbose:
        for r in results:
            print(f"\n== {r['set']}")
            for row in r["rows"]:
                if not row["found"] or not (row.get("winner_ok") and row.get("type_ok") and row.get("rule_ok")) or row["info_only"]:
                    print("  KEY", json.dumps(row, ensure_ascii=False))
            for s in r["scope_rows"]:
                print("  SCOPE", s["id"], s["verdict"])
            for t in r["trap_rows"]:
                if not t["ok"]:
                    print("  TRAP-FLAGGED", t["id"], t["flagged"], t["why"])
            for x in r["extra"]:
                print("  EXTRA", x["id"], x["type"], x["rule"], x["source"], "trap" if x["trap"] else "", "\n     A", x["a"], "\n     B", x["b"])
            for x in r["info_extra"]:
                print("  INFO", x["id"], x["type"], x["a"], "<->", x["b"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
