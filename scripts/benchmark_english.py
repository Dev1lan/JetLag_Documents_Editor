"""Repeat the 20-indicator benchmark on translated EN–EN and RU–EN documents."""

import argparse
import re
from pathlib import Path
from unittest.mock import patch

import benchmark_precision_recall as base


SUBJECTS = (
    "Radial clearance of rotor {id}",
    "Diameter of rod {id}",
    "Length of tube {id}",
    "Mass of pump {id}",
    "Gas pressure in receiver {id}",
    "Fluid temperature in tank {id}",
    "Volume of reservoir {id}",
    "Oil flow rate of pump {id}",
    "Power of motor {id}",
    "Compression force of spring {id}",
    "Tightening torque of bolt {id}",
    "Travel speed of carriage {id}",
    "Rotational speed of rotor {id}",
    "Supply voltage of unit {id}",
    "Current of module {id}",
    "Impurity concentration in mixture {id}",
    "Rotation angle of handle {id}",
    "Warm-up duration of heater {id}",
    "Inspection interval of assembly {id}",
    "Number of cycles of actuator {id}",
)
UNIT_MAP = {
    "мм": "mm", "см": "cm", "м": "m", "кг": "kg", "г": "g",
    "МПа": "MPa", "кПа": "kPa", "л": "L", "мл": "mL",
    "л/мин": "L/min", "мл/мин": "mL/min", "кВт": "kW", "Вт": "W",
    "Н": "N", "кН": "kN", "Н·м": "N·m", "Нм": "N m", "км/ч": "km/h",
    "м/с": "m/s", "об/мин": "rpm", "об / мин": "r/min", "В": "V",
    "А": "A", "градусов": "degrees", "мин": "minutes", "секунд": "seconds",
    "месяцев": "months", "лет": "years", "циклов": "cycles",
}
UNITS = re.compile(r"(?<=\d) (" + "|".join(map(re.escape, sorted(UNIT_MAP, key=len, reverse=True))) + r")$")
CODE = re.compile(r"КВ-(\d{2})([АБ])")
EXTRACT_CLAUSE = re.compile(r"^([46]\.\d+) (.+)$")
TITLES = {
    "title: Учебный стандарт": "title: Training Standard",
    "title: Учебный регламент": "title: Training Procedure",
    "4 Технические требования": "4 Technical Requirements",
    "6 Требования": "6 Requirements",
    "6 Сводка требований": "6 Summary of Requirements",
}


def latin_code(text):
    return CODE.sub(lambda m: f"KV-{m[1]}{'A' if m[2] == 'А' else 'B'}", text)


def translate(text, indicator, scenario):
    identifier = CODE.search(text)
    if identifier is None:
        raise ValueError(f"Missing test object code in {text!r}")
    subject = SUBJECTS[indicator - 1].format(id=latin_code(identifier[0]))
    condition = ""
    if "модификации " in text:
        subject += " modification " + ("A" if "модификации А" in text else "B")
    if scenario == "conditions":
        condition = " during start-up" if "при запуске" in text else " during shutdown"
    if "»:" in text:
        subject = "The " + subject[0].lower() + subject[1:]
    value = re.split(r" — |»: ", text)[-1].removesuffix(".").replace(",", ".")
    value = UNITS.sub(lambda m: " " + UNIT_MAP[m[1]], value)
    for source, target in (("не более ", "no more than "), ("не менее ", "at least "),
                           ("от ", "from "), (" до ", " to ")):
        value = value.replace(source, target)
    return f"{subject} is {value}{condition}."


def run(out, cohort):
    build_original_case = base.build_case

    def build_case(folder, scenario, idx):
        manifest = build_original_case(folder, scenario, idx)
        texts = {}
        for case in manifest:
            indicator = int(case["id"].split("-")[1])
            for side, source in enumerate(case["sources"]):
                source["text"] = (
                    translate(source["text"], indicator, scenario)
                    if cohort == "en-en" or side == 1
                    else latin_code(source["text"])
                )
                texts[base.source_key(source)] = source["text"]
        for path in folder.glob("*.txt"):
            lines = []
            translate_headers = cohort == "en-en" or path.name == "02-instruction.txt"
            for line in path.read_text("utf-8").splitlines():
                clause = EXTRACT_CLAUSE.match(line)
                if clause:
                    line = f"{clause[1]} {texts[(path.name, clause[1])]}"
                elif translate_headers or (scenario == "internal" and line.startswith("6 ")):
                    line = TITLES.get(line, line)
                lines.append(line)
            path.write_text("\n".join(lines), "utf-8")
        return manifest

    with patch.object(base, "build_case", build_case):
        base.run(out)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cohort", required=True, choices=["en-en", "ru-en"])
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    run(args.out.resolve(), args.cohort)
