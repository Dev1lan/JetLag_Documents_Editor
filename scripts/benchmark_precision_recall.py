"""Reproduce the 20-indicator detection benchmark against the local FastAPI app."""

from __future__ import annotations

import argparse
import csv
import json
import os
import random
import subprocess
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from itertools import product
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
ANALYSIS_DATE = "2026-12-05"
D = Decimal


def code_revision() -> str:
    """Архив без .git тоже является допустимым способом запуска."""
    try:
        return subprocess.check_output(["git", "describe", "--always", "--dirty"], cwd=ROOT,
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return "source-archive"


@dataclass(frozen=True)
class Indicator:
    title: str
    phrase: str
    base: str
    step: str
    unit: str
    alt_unit: str
    scale: str = "1"
    offset: str = "0"
    divisor: str = "1"
    discrete: bool = False


INDICATORS = (
    Indicator("Радиальный зазор", "Радиальный зазор ротора {id}", "0.5", "0.2", "мм", "см", ".1"),
    Indicator("Диаметр", "Диаметр штока {id}", "40", "5", "мм", "см", ".1"),
    Indicator("Длина", "Длина трубки {id}", "1200", "100", "мм", "м", ".001"),
    Indicator("Масса", "Масса насоса {id}", "9", "2", "кг", "г", "1000"),
    Indicator("Давление", "Давление газа в ресивере {id}", "6", "1", "МПа", "кПа", "1000"),
    Indicator("Температура", "Температура жидкости в баке {id}", "45", "5", "°C", "°F", "1.8", "32"),
    Indicator("Объём", "Объём резервуара {id}", "12", "2", "л", "мл", "1000"),
    Indicator("Расход", "Расход масла насоса {id}", "3", "1", "л/мин", "мл/мин", "1000"),
    Indicator("Мощность", "Мощность двигателя {id}", "4", "1", "кВт", "Вт", "1000"),
    Indicator("Усилие", "Усилие сжатия пружины {id}", "500", "100", "Н", "кН", ".001"),
    Indicator("Момент затяжки", "Момент затяжки болта {id}", "25", "5", "Н·м", "Нм"),
    Indicator("Скорость", "Скорость перемещения каретки {id}", "18", "3.6", "км/ч", "м/с", divisor="3.6"),
    Indicator("Частота вращения", "Частота вращения ротора {id}", "900", "100", "об/мин", "об / мин"),
    Indicator("Напряжение", "Напряжение питания блока {id}", "28", "4", "В", "В"),
    Indicator("Сила тока", "Сила тока модуля {id}", "5", "1", "А", "А"),
    Indicator("Доля примеси", "Доля примеси в смеси {id}", "0.02", "0.01", "%", "ppm", "10000"),
    Indicator("Угол", "Угол поворота рукоятки {id}", "20", "5", "°", "градусов"),
    Indicator("Длительность", "Продолжительность прогрева нагревателя {id}", "10", "2", "мин", "секунд", "60"),
    Indicator("Интервал контроля", "Интервал контроля узла {id}", "24", "12", "месяцев", "лет", divisor="12"),
    Indicator("Число циклов", "Число циклов привода {id}", "300", "20", "циклов", "циклов", discrete=True),
)

SCENARIOS = {
    "values": "Разные точные значения",
    "decimals": "Близкие значения и десятичная запись",
    "units": "Перевод единиц и альтернативная запись",
    "limits": "Верхняя и нижняя границы",
    "point_range": "Значение вне/внутри диапазона",
    "ranges": "Непересекающиеся и совпадающие диапазоны",
    "modifications": "Одинаковые и разные модификации",
    "wording": "Разные формулировки и порядок пунктов",
    "conditions": "Одинаковые и разные условия эксплуатации",
    "internal": "Расхождения внутри одного документа",
}


def number(value, decimal_mark=","):
    string = format(value, "f")
    return (string.rstrip("0").rstrip(".") if "." in string else string).replace(".", decimal_mark)


def measurement(value, unit, decimal_mark=","):
    return f"{number(value, decimal_mark)} {unit}"


def alternate(i, value):
    return value * D(i.scale) / D(i.divisor) + D(i.offset)


def pair(i, scenario, label, ident):
    changed = label == "conflict"
    base, step = D(i.base), D(i.step)
    if not changed:
        base += step * 2
    left = i.phrase.format(id=ident)
    right = left
    separator = " — "
    a = measurement(base, i.unit)
    b = measurement(base + step if changed else base, i.unit)
    if scenario == "decimals":
        a = measurement(base + (0 if i.discrete else step / 10), i.unit)
        change = D("1") if i.discrete else step / 10
        b = measurement(base + (0 if i.discrete else step / 10) + (change if changed else 0), i.unit, ".")
    elif scenario == "units":
        b = measurement(alternate(i, base + (step if changed else 0)), i.alt_unit)
    elif scenario == "limits":
        a = "не более " + a
        b = ("не менее " if changed else "") + measurement(base + step if changed else base - step, i.unit)
    elif scenario == "point_range":
        a = f"от {number(base)} до {measurement(base + 2 * step, i.unit)}"
        b = measurement(base + (3 * step if changed else step), i.unit)
    elif scenario == "ranges":
        a = f"от {number(base)} до {measurement(base + step, i.unit)}"
        offset = 2 * step if changed else 0
        b = f"от {number(base + offset)} до {measurement(base + offset + step, i.unit)}"
    elif scenario == "modifications":
        left += " модификации А"
        right += " модификации " + ("А" if changed else "Б")
        b = measurement(base + step, i.unit)
    elif scenario == "wording":
        separator = ": "
        right = "Значение показателя «" + right[:1].lower() + right[1:] + "»"
    elif scenario == "conditions":
        left += " при запуске"
        right += " при " + ("запуске" if changed else "остановке")
        b = measurement(base + step, i.unit)
    return left + " — " + a + ".", right + separator + b + "."


def header(name, kind):
    return [
        "created_for_testing: true",
        f"title: Учебный {name}",
        f"doc_type: {kind}",
        "version_date: 2026-01-15",
        "---",
    ]


def build_case(folder, scenario, idx):
    folder.mkdir()
    left_name = "01-standard.txt"
    internal = scenario == "internal"
    right_name = left_name if internal else "02-instruction.txt"
    rows = list(product(INDICATORS, ("conflict", "control")))
    random.Random(20261205 + idx).shuffle(rows)
    instances = []
    left_lines = header("стандарт", "standard") + ["4 Технические требования"]
    right_lines = []
    for pos, (ind, label) in enumerate(rows, 1):
        i = INDICATORS.index(ind) + 1
        ident = f"КВ-{i:02d}{'А' if label == 'conflict' else 'Б'}"
        left, right = pair(ind, scenario, label, ident)
        a_clause, b_clause = f"4.{pos}", f"6.{pos}"
        left_lines.append(f"{a_clause} {left}")
        right_lines.append(f"{b_clause} {right}")
        instances.append({
            "id": f"{scenario}-{i:02d}-{label}", "indicator": ind.title, "label": label,
            "sources": [{"file": left_name, "clause": a_clause, "text": left},
                        {"file": right_name, "clause": b_clause, "text": right}],
        })
    if scenario == "wording":
        # A document can present the same indicators in different places.
        right_lines.reverse()
    if internal:
        left_lines += ["", "6 Сводка требований"] + right_lines
    else:
        (folder / right_name).write_text(
            "\n".join(header("регламент", "regulation") + ["6 Требования"] + right_lines), "utf-8"
        )
    (folder / left_name).write_text("\n".join(left_lines), "utf-8")
    return instances


def source_key(s):
    return (s["file"], s["clause"])


def pair_key(sources):
    return tuple(sorted(map(source_key, sources)))


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", "utf-8")


def get_json(response):
    response.raise_for_status()
    return response.json()


def metrics(tp, fp, fn):
    return {
        "tp": tp, "fp": fp, "fn": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn) if tp + fn else None,
        "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None,
    }


def score(instances, cards, claims, filenames):
    actual = defaultdict(list)
    for card in cards:
        if card.get("is_info"):
            continue
        sides = [card.get(f"claim_{side}_obj") for side in ("a", "b")]
        if all(s and s.get("filename") and s.get("clause") for s in sides):
            key = pair_key([{"file": s["filename"], "clause": s["clause"]} for s in sides])
        else:
            key = ("unmatched", card["conflict_id"])
        actual[key].append(card)

    extracted = defaultdict(list)
    for c in claims:
        if c["kind"] == "numeric":
            fields = (
                "quote", "value_raw", "dim", "value_num", "lo", "hi", "bound", "attr_known",
                "key_attr", "key_entity", "key_ids", "modification", "condition_key",
            )
            extracted[(filenames.get(c["doc_id"]), c["clause"])].append({k: c.get(k) for k in fields})

    cases = []
    for item in instances:
        key = pair_key(item["sources"])
        hits = actual.pop(key, [])
        positive = item["label"] == "conflict"
        verdict = ("TP" if positive else "FP") if hits else ("FN" if positive else "TN")
        observed = [extracted[source_key(s)] for s in item["sources"]]
        cases.append({
            **item, "verdict": verdict,
            "parsed_values": [[c["value_raw"] for c in side] for side in observed],
            "numeric_claims": observed,
            "card_ids": [card["conflict_id"] for card in hits],
            "expert_required": bool(hits) and all(c.get("expert_required") or c.get("needs_confirmation") for c in hits),
        })
    counts = Counter(c["verdict"] for c in cases)
    unexpected = [card for findings in actual.values() for card in findings]
    return {
        **metrics(counts["TP"], counts["FP"] + len(actual), counts["FN"]),
        "tn": counts["TN"], "control_fp": counts["FP"], "unexpected_pairs": len(actual),
        "duplicates": sum(max(0, len(c["card_ids"]) - 1) for c in cases) + len(unexpected) - len(actual),
        "expert_tp": sum(c["verdict"] == "TP" and c["expert_required"] for c in cases),
        "fn_missing_numeric_claim": sum(c["verdict"] == "FN" and not all(c["parsed_values"]) for c in cases),
        "controls_with_both_sides_extracted": sum(c["label"] == "control" and all(c["parsed_values"]) for c in cases),
        "cases": cases, "unexpected_cards": unexpected,
    }


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=list(rows[0]), delimiter=";")
        writer.writeheader()
        writer.writerows(rows)


def run(out):
    out.mkdir(parents=True, exist_ok=False)
    fixtures = out / "fixtures"
    fixtures.mkdir()
    manifest = {slug: build_case(fixtures / slug, slug, idx) for idx, slug in enumerate(SCENARIOS, 1)}
    for cases in manifest.values():
        assert Counter(c["label"] for c in cases) == {"conflict": 20, "control": 20}
        assert len({pair_key(c["sources"]) for c in cases}) == 40
    write_json(out / "ground_truth.json", manifest)
    results = []
    with TemporaryDirectory(prefix="sborshchik-pr-") as scratch:
        os.environ["SBORSHCHIK_WORKSPACE"] = scratch
        from fastapi.testclient import TestClient

        from app import main

        with TestClient(main.app) as client:
            for slug, instances in manifest.items():
                docs = sorted((fixtures / slug).glob("*.txt"))
                upload = get_json(client.post(
                    "/api/upload", data={"name": SCENARIOS[slug]},
                    files=[("files", (p.name, p.read_bytes(), "text/plain")) for p in docs],
                ))
                response = get_json(client.post(
                    "/api/analyze",
                    json={"corpus": upload["corpus"], "backend": "rules", "analysis_date": ANALYSIS_DATE},
                ))
                run_info = response["run"]
                if run_info["backend"] != "rules" or run_info["n_docs"] != len(docs):
                    raise RuntimeError(f"Incomplete input or unexpected analysis mode: {slug}")
                cards = get_json(client.get("/api/conflicts"))
                claims = main.store.all("claims")
                filenames = {d["doc_id"]: d["filename"] for d in main.store.all("documents")}
                scored = score(instances, cards, claims, filenames)
                write_json(out / f"{slug}-details.json", {
                    **scored, "cards": cards, "workflow": run_info["workflow"],
                })
                results.append({
                    "scenario": slug, "description": SCENARIOS[slug], "documents": len(docs),
                    "expected_conflicts": 20, "expected_controls": 20,
                    "analysis_s": run_info["duration_s"], "complete": run_info["workflow"]["complete"],
                    **{k: v for k, v in scored.items() if k not in ("cases", "unexpected_cards")},
                })
                print(slug, {k: scored[k] for k in ("tp", "fp", "fn", "tn", "expert_tp")}, flush=True)
        main.store.conn.close()
    write_csv(out / "runs.csv", results)
    rows = []
    for slug in manifest:
        detail = json.loads((out / f"{slug}-details.json").read_text("utf-8"))
        for case in detail["cases"]:
            a, b = case["sources"]
            rows.append({
                "scenario": slug, "case": case["id"], "indicator": case["indicator"],
                "expected": case["label"], "verdict": case["verdict"], "requires_expert": case["expert_required"],
                "file_a": a["file"], "clause_a": a["clause"], "text_a": a["text"],
                "file_b": b["file"], "clause_b": b["clause"], "text_b": b["text"],
                "parsed_a": " / ".join(case["parsed_values"][0]), "parsed_b": " / ".join(case["parsed_values"][1]),
                "cards": ", ".join(case["card_ids"]),
            })
    write_csv(out / "cases.csv", rows)
    totals = {k: sum(row[k] for row in results) for k in (
        "tp", "fp", "fn", "tn", "control_fp", "unexpected_pairs", "duplicates",
        "expert_tp", "fn_missing_numeric_claim", "controls_with_both_sides_extracted", "expected_conflicts", "expected_controls",
    )}
    summary = {
        "commit": code_revision(),
        "backend": "rules", "analysis_date": ANALYSIS_DATE, "number_of_runs": len(results),
        **totals, **metrics(totals["tp"], totals["fp"], totals["fn"]),
        "analysis_s": round(sum(row["analysis_s"] for row in results), 2),
        "complete_runs": sum(row["complete"] for row in results), "runs": results,
    }
    write_json(out / "summary.json", summary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="New directory for inputs and measurement results")
    run(parser.parse_args().out.resolve())
