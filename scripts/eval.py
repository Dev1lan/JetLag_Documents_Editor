"""Held-out evaluation on the blind control sets (data/blind/setN + answer_key.json): prints per-set metrics.

Usage: uv run python scripts/eval.py [--backend rules|claude_cli|...] [--root data/blind] [--date 2026-12-01] [-v]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.pipeline import list_corpus, run_pipeline  # noqa: E402

# answer-key type -> app types that count as the right type
TYPE_OK = {
    "numeric": {"numeric", "unit"}, "unit": {"unit", "numeric"}, "date": {"date_term"},
    "boolean": {"modality", "numeric", "list"}, "modality": {"modality"}, "internal": {"internal"},
    "revision": {"revision"}, "terminology": {"terminology"},
}
REV_RULES = {"valid_revision", "newer_version"}


def norm(s: str) -> str:
    s = s.lower().replace("ё", "е").replace(" ", " ")
    s = re.sub(r"[«»\"'.,;:—–\-()]", " ", s)
    return re.sub(r"\s+", " ", s).strip()


class Ctx:
    def __init__(self, res: dict):
        self.docs = {d["doc_id"]: d for d in res["documents"]}
        self.file = {d["doc_id"]: Path(d["path"]).name for d in res["documents"]}
        self.claims = {c["claim_id"]: c for c in res["claims"]}
        self.lines = {d["doc_id"]: d["text"].splitlines() for d in res["documents"]}

    def line(self, c: dict) -> str:
        ls = self.lines.get(c["doc_id"], [])
        n = (c.get("line_no") or 0) - 1
        return ls[n] if 0 <= n < len(ls) else c.get("quote", "")

    def side(self, cid: str | None, spec: dict) -> tuple[bool, bool]:
        """(detected, clause_correct) for claim cid against spec {file, clause, quote}."""
        c = self.claims.get(cid or "")
        if not c or self.file.get(c["doc_id"]) != spec["file"]:
            return False, False
        clause_ok = bool(spec["clause"]) and (c.get("clause") or "").rstrip(".") == spec["clause"]
        text_ok = norm(spec["quote"]) in norm(self.line(c)) or norm(spec["quote"]) in norm(c.get("quote", ""))
        if not spec["clause"]:
            return text_ok, text_ok
        return clause_ok or text_ok, clause_ok

    def quote_literal(self, cid: str | None) -> bool | None:
        c = self.claims.get(cid or "")
        if not c or c.get("kind") == "registry" or c["doc_id"] not in self.docs:
            return None
        t = self.docs[c["doc_id"]]["text"]
        q = c.get("quote", "")
        s = c.get("quote_start")
        if not q:
            return False
        return (t[s:s + len(q)] == q) if isinstance(s, int) and s >= 0 else (q in t)


def match(ctx: Ctx, cf: dict, g: dict) -> dict | None:
    a, b = cf["claim_a"], cf.get("claim_b")
    for x, y in ((a, b), (b, a)):
        da, ca = ctx.side(x, g["a"])
        if not da:
            continue
        for spec in g["b_any"]:
            db, cb = ctx.side(y, spec)
            if db:
                return {"clause_ok": ca and cb, "winner": y if False else None}
        if g["type"] == "revision" and cf["type"] == "revision":
            return {"clause_ok": ca}
    return None


def evaluate_set(set_dir: Path, backend: str, date: str, verbose: bool) -> dict:
    key = json.loads((set_dir / "answer_key.json").read_text("utf-8"))
    paths = [p for p in list_corpus(set_dir) if p.suffix == ".txt"]
    res = run_pipeline(paths, backend=backend, analysis_date=date, log=lambda *_: None)
    ctx = Ctx(res)
    preds = [c for c in res["conflicts"] if not c.get("is_info")]
    info = [c for c in res["conflicts"] if c.get("is_info")]
    matched_pred = set()
    rows = []
    for g in key["conflicts"]:
        hits = []
        for c in preds + info:
            m = match(ctx, c, g)
            if m:
                hits.append((c, m))
                if not c.get("is_info"):
                    matched_pred.add(c["conflict_id"])
        real = [(c, m) for c, m in hits if not c.get("is_info")]
        best = real[0] if real else (hits[0] if hits else None)
        row = {"id": g["id"], "type": g["type"], "found": bool(real), "info_only": bool(hits) and not real}
        if best:
            c, m = best
            w = ctx.claims.get(c.get("winner_claim") or "")
            wfile = ctx.file.get(w["doc_id"]) if w else None
            if g["rule"] == "expert":
                rule_ok = c["rule_applied"] == "expert_required"
            elif g["rule"] == "newer_version":
                rule_ok = c["rule_applied"] in REV_RULES | {"hierarchy"} or c["type"] == "revision"
            else:
                rule_ok = wfile in g["winner_any"] or ("expert" in g["winner_any"] and c["rule_applied"] == "expert_required")
            ql = [ctx.quote_literal(c["claim_a"]), ctx.quote_literal(c.get("claim_b"))]
            row.update(conflict=c["conflict_id"], got_type=c["type"], type_ok=c["type"] in TYPE_OK[g["type"]],
                       rule=c["rule_applied"], winner=wfile, rule_ok=rule_ok, clause_ok=m["clause_ok"],
                       quotes_ok=all(q is not False for q in ql), severity=c.get("severity"))
        rows.append(row)
    fps = [c for c in preds if c["conflict_id"] not in matched_pred]
    comp = []
    for k in key["compatible"]:
        bad = [c["conflict_id"] for c in preds
               if (ctx.side(c["claim_a"], k["a"])[0] and ctx.side(c.get("claim_b"), k["b"])[0])
               or (ctx.side(c["claim_a"], k["b"])[0] and ctx.side(c.get("claim_b"), k["a"])[0])]
        comp.append({"id": k["id"], "ok": not bad, "flagged": bad, "why": k["why"]})
    tp = sum(r["found"] for r in rows)
    n_pred = len(preds)
    found = [r for r in rows if r["found"]]
    out = {
        "set": set_dir.name, "backend": res["run"]["backend"], "gt": len(rows), "found": tp,
        "recall": round(tp / len(rows), 3), "pred": n_pred,
        "precision": round(len(matched_pred) / n_pred, 3) if n_pred else 0.0,
        "rule_ok": sum(r.get("rule_ok", False) for r in found), "type_ok": sum(r.get("type_ok", False) for r in found),
        "clause_ok": sum(r.get("clause_ok", False) for r in found), "quotes_ok": sum(r.get("quotes_ok", False) for r in found),
        "compatible_ok": sum(c["ok"] for c in comp), "compatible_total": len(comp),
        "indicators": len(res["indicators"]), "claims": res["run"]["n_claims"], "info": len(info),
        "rows": rows, "fps": [{"id": c["conflict_id"], "type": c["type"],
                               "a": _desc(ctx, c["claim_a"]), "b": _desc(ctx, c.get("claim_b"))} for c in fps],
        "compatible": comp,
    }
    return out


def _desc(ctx: Ctx, cid: str | None) -> str:
    c = ctx.claims.get(cid or "")
    if not c:
        return "-"
    return f"{ctx.file.get(c['doc_id'], c['doc_id'])}:{c.get('clause')} «{c.get('quote', '')[:70]}»"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(ROOT / "data" / "blind"))
    ap.add_argument("--backend", default="rules")
    ap.add_argument("--date", default="2026-12-01")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    sets = sorted(p for p in Path(a.root).iterdir() if (p / "answer_key.json").exists())
    results = [evaluate_set(s, a.backend, a.date, a.verbose) for s in sets]
    if a.json:
        print(json.dumps(results, ensure_ascii=False, indent=1))
        return 0
    hdr = f"{'set':6} {'backend':10} {'P':>5} {'R':>5} {'found':>7} {'pred':>4} {'rule':>5} {'type':>5} {'clause':>6} {'quote':>5} {'compat':>7} {'ind':>4}"
    print(hdr)
    for r in results:
        f = r["found"]
        print(f"{r['set']:6} {r['backend']:10} {r['precision']:5.2f} {r['recall']:5.2f} {f:>3}/{r['gt']:<3} {r['pred']:>4} "
              f"{r['rule_ok']:>2}/{f:<2} {r['type_ok']:>2}/{f:<2} {r['clause_ok']:>3}/{f:<2} {r['quotes_ok']:>2}/{f:<2} "
              f"{r['compatible_ok']:>3}/{r['compatible_total']:<3} {r['indicators']:>4}")
    tot_f = sum(r["found"] for r in results)
    tot_g = sum(r["gt"] for r in results)
    tot_p = sum(r["pred"] for r in results)
    tot_m = sum(round(r["precision"] * r["pred"]) for r in results)
    print(f"TOTAL  P={tot_m / max(1, tot_p):.2f} R={tot_f / max(1, tot_g):.2f} "
          f"rule={sum(r['rule_ok'] for r in results)}/{tot_f} "
          f"compatible={sum(r['compatible_ok'] for r in results)}/{sum(r['compatible_total'] for r in results)}")
    if a.verbose:
        for r in results:
            print(f"\n== {r['set']}")
            for row in r["rows"]:
                if not row["found"] or not (row.get("rule_ok") and row.get("type_ok") and row.get("clause_ok") and row.get("quotes_ok")):
                    print("  GT", json.dumps(row, ensure_ascii=False))
            for fp in r["fps"]:
                print("  FP", fp["id"], fp["type"], fp["a"], "<->", fp["b"])
            for c in r["compatible"]:
                if not c["ok"]:
                    print("  COMPAT-FLAGGED", c["id"], c["why"], c["flagged"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
