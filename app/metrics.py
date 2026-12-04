"""Метрики качества на размеченном корпусе: precision / recall / F1 по коллизиям, доля верных правил,
доля верно распознанных «совместимых» случаев (не помеченных как коллизия)."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path


def _loc(claims: dict, cid: str | None) -> str:
    if not cid or cid not in claims:
        return ""
    c = claims[cid]
    return f"{c['doc_id']}:{c['clause']}"


def _match(spec: str, loc: str) -> bool:
    if not loc:
        return False
    d, cl = spec.split(":", 1)
    ld, lcl = loc.split(":", 1)
    return d == ld and (cl == "*" or cl == lcl)


def evaluate(gt_path: Path, documents: list[dict], claims: list[dict], conflicts: list[dict]) -> dict | None:
    if not Path(gt_path).exists():
        return None
    gt = json.loads(Path(gt_path).read_text("utf-8"))
    doc_ids = {d["doc_id"] for d in documents}
    needed = {g["a"].split(":")[0] for g in gt["conflicts"]} | {g["b"].split(":")[0] for g in gt["conflicts"]}
    if not needed <= doc_ids or not all(d.get("created_for_testing") for d in documents if d["doc_id"] in needed):
        return {"applicable": False, "reason": "Загруженный корпус не совпадает с размеченным синтетическим корпусом"}
    cm = {c["claim_id"]: c for c in claims}
    preds = [(c, _loc(cm, c["claim_a"]), _loc(cm, c["claim_b"])) for c in conflicts]
    matched_pred = set()
    rows = []
    per_type = defaultdict(lambda: {"tp": 0, "fn": 0, "fp": 0})
    rule_ok = 0
    for g in gt["conflicts"]:
        hit = None
        for i, (c, la, lb) in enumerate(preds):
            if i in matched_pred:
                continue
            if c["type"] not in g["types"]:
                continue
            if (_match(g["a"], la) and _match(g["b"], lb)) or (_match(g["a"], lb) and _match(g["b"], la)):
                hit = i
                break
        t = g["types"][0]
        if hit is not None:
            matched_pred.add(hit)
            per_type[t]["tp"] += 1
            ok = preds[hit][0]["rule_applied"] == g.get("expect_rule", preds[hit][0]["rule_applied"])
            rule_ok += ok
            rows.append({"gt": g["id"], "desc": g["desc"], "found": preds[hit][0]["conflict_id"],
                         "type": preds[hit][0]["type"], "rule": preds[hit][0]["rule_applied"],
                         "expect_rule": g.get("expect_rule"), "rule_ok": ok})
        else:
            per_type[t]["fn"] += 1
            rows.append({"gt": g["id"], "desc": g["desc"], "found": None, "type": t, "rule": None,
                         "expect_rule": g.get("expect_rule"), "rule_ok": False})
    fps = []
    for i, (c, la, lb) in enumerate(preds):
        if i not in matched_pred:
            per_type[c["type"]]["fp"] += 1
            fps.append({"conflict_id": c["conflict_id"], "type": c["type"], "a": la, "b": lb})
    tp = sum(v["tp"] for v in per_type.values())
    fp = sum(v["fp"] for v in per_type.values())
    fn = sum(v["fn"] for v in per_type.values())
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f1 = 2 * p * r / (p + r) if p + r else 0.0
    # совместимые случаи не должны стать коллизиями
    comp_rows = []
    for g in gt.get("compatible", []):
        flagged = [c["conflict_id"] for c, la, lb in preds
                   if (_match(g["a"], la) and _match(g["b"], lb)) or (_match(g["a"], lb) and _match(g["b"], la))]
        comp_rows.append({"gt": g["id"], "desc": g["desc"], "ok": not flagged, "flagged_as": flagged})
    comp_ok = sum(1 for r_ in comp_rows if r_["ok"])
    pt = {}
    for t, v in per_type.items():
        pp = v["tp"] / (v["tp"] + v["fp"]) if v["tp"] + v["fp"] else None
        rr = v["tp"] / (v["tp"] + v["fn"]) if v["tp"] + v["fn"] else None
        pt[t] = {**v, "precision": pp, "recall": rr}
    return {"applicable": True, "tp": tp, "fp": fp, "fn": fn, "precision": round(p, 3), "recall": round(r, 3),
            "f1": round(f1, 3), "rule_accuracy": round(rule_ok / max(1, tp), 3), "per_type": pt, "rows": rows,
            "false_positives": fps, "compatible_ok": comp_ok, "compatible_total": len(comp_rows),
            "compatible_rows": comp_rows}
