"""Конвертер единиц измерения: распознавание единицы в тексте и приведение к базовой единице.

Собственная таблица (без внешних зависимостей), рассчитанная на русскоязычные технические тексты.
Каждая единица: размерность (dim), множитель к базовой единице и смещение (только температура).
"""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Unit:
    key: str          # канонический ключ, например "mm"
    dim: str          # размерность: length, mass, pressure, temperature, calendar, duration, ...
    factor: float     # множитель к базовой единице размерности
    offset: float = 0.0
    label: str = ""   # человекочитаемая подпись


# Базовые единицы размерностей
BASE = {
    "length": "мм",
    "mass": "кг",
    "pressure": "МПа",
    "pressure_rate": "МПа/с",
    "temperature": "°C",
    "calendar": "мес.",
    "duration": "ч",
    "flight_hours": "лётн. ч",
    "cycles": "циклов",
    "torque": "Н·м",
    "force": "Н",
    "volume": "л",
    "flow": "л/мин",
    "mass_flow": "кг/ч",
    "speed": "км/ч",
    "frequency": "об/мин",
    "percent": "%",
    "angle": "°",
    "voltage": "В",
    "current": "А",
    "power": "кВт",
    "count": "шт.",
}

DIM_LABEL = {
    "pressure_rate": "скорость изменения давления", "length": "длина", "mass": "масса", "pressure": "давление", "temperature": "температура",
    "calendar": "календарный срок", "duration": "продолжительность (наработка)",
    "flight_hours": "налёт", "cycles": "циклы", "torque": "момент", "force": "сила",
    "volume": "объём", "flow": "расход", "mass_flow": "массовый расход", "speed": "скорость", "frequency": "частота вращения",
    "percent": "доля", "angle": "угол", "voltage": "напряжение", "current": "ток",
    "power": "мощность", "count": "количество", "enum": "перечислимое", "text": "текст",
}

_U = Unit
# (регулярное выражение единицы, Unit). Порядок важен: длинные формы раньше коротких.
_UNIT_TABLE: list[tuple[str, Unit]] = [
    # составные единицы «на единицу времени» — раньше длины/объёма/массы, иначе «км/ч» читается как «км»
    (r"км\s*/\s*ч(?:ас)?\b|км/ч", _U("kmh", "speed", 1.0, label="км/ч")),
    (r"м\s*/\s*с\b", _U("ms", "speed", 3.6, label="м/с")),
    (r"мл\s*/\s*ч(?:ас)?\b", _U("mlh", "flow", 0.001 / 60, label="мл/ч")),
    (r"л\s*/\s*ч(?:ас)?\b|литр(?:ов|а)?\s+в\s+час", _U("lph", "flow", 1 / 60, label="л/ч")),
    (r"мл\s*/\s*мин", _U("mlpm", "flow", 0.001, label="мл/мин")),
    (r"л\s*/\s*мин|литр(?:ов|а)?\s+в\s+минуту", _U("lpm", "flow", 1.0, label="л/мин")),
    (r"кг\s*/\s*ч(?:ас)?\b", _U("kgh", "mass_flow", 1.0, label="кг/ч")),
    # давление
    (r"кгс\s*/\s*см\s*(?:²|2|\^2)", _U("kgf_cm2", "pressure", 0.0980665, label="кгс/см²")),
    (r"кгс/см", _U("kgf_cm2", "pressure", 0.0980665, label="кгс/см²")),
    (r"МПа", _U("MPa", "pressure", 1.0, label="МПа")),
    (r"кПа", _U("kPa", "pressure", 0.001, label="кПа")),
    (r"ГПа", _U("GPa", "pressure", 1000.0, label="ГПа")),
    (r"(?<![кМГ])Па\b", _U("Pa", "pressure", 1e-6, label="Па")),
    (r"бар(?:а|ов)?\b|bar\b", _U("bar", "pressure", 0.1, label="бар")),
    (r"psi\b|фунт(?:ов|а)?\s+на\s+кв(?:адратный|\.)\s*дюйм", _U("psi", "pressure", 0.00689476, label="psi")),
    (r"атм\b", _U("atm", "pressure", 0.101325, label="атм")),
    (r"мм\s*рт\.?\s*ст\.?", _U("mmHg", "pressure", 0.000133322, label="мм рт. ст.")),
    # момент (раньше силы)
    (r"Н\s*[·*.×x•∙]?\s*м\b|Нм\b|N\s*[·*.]?\s*m\b", _U("Nm", "torque", 1.0, label="Н·м")),
    (r"кгс\s*[·*.×•∙]?\s*м\b", _U("kgfm", "torque", 9.80665, label="кгс·м")),
    (r"кгс\s*[·*.×•∙]?\s*см\b", _U("kgfcm", "torque", 0.0980665, label="кгс·см")),
    (r"фунт(?:ов|а)?[-\s]*(?:сил[ыа]?[-\s]*)?фут(?:ов|а)?|lbf?\s*[·*.]?\s*ft\b", _U("lbft", "torque", 1.35582, label="фунт·фут")),
    # сила
    (r"кН\b", _U("kN", "force", 1000.0, label="кН")),
    (r"кгс\b", _U("kgf", "force", 9.80665, label="кгс")),
    (r"(?<![кМ])Н\b", _U("N", "force", 1.0, label="Н")),
    # налёт / наработка (раньше часов)
    (r"л[её]тн(?:ых|ого|ые|ый)?\.?\s*ч(?:ас(?:ов|а)?)?\.?|л\.\s?ч\.?|(?:час(?:ов|а)?|ч\.?)\s*нал[её]та|FH\b", _U("fh", "flight_hours", 1.0, label="лётн. ч")),
    (r"полётн(?:ых|ого)?\s*цикл(?:ов|а)?|посад(?:ок|ки|ка)|цикл(?:ов|а)?\b|FC\b", _U("cyc", "cycles", 1.0, label="циклов")),
    # календарь
    (r"календарн(?:ых|ого)?\s+(?:лет|года?)|лет\b|год(?:а|ов)?\b|г\.(?!\s*\d)", _U("yr", "calendar", 12.0, label="лет")),
    (r"месяц(?:ев|а)?\b|мес\.?(?![а-я])|ежемесячн\w*", _U("mon", "calendar", 1.0, label="мес.")),
    (r"полгода|полугод(?:ие|ия)\b|полугодичн\w*", _U("halfyr", "calendar", 6.0, label="полгода")),
    (r"квартал(?:а|ов)?\b|ежеквартальн\w*", _U("qtr", "calendar", 3.0, label="квартал")),
    (r"ежегодн\w*", _U("yr", "calendar", 12.0, label="лет")),
    (r"недел(?:ь|и|я|ю)\b|нед\.|еженедельн\w*", _U("wk", "calendar", 7 / 30.4375, label="нед.")),
    (r"ежедневн\w*|ежесуточн\w*", _U("day", "calendar", 1 / 30.4375, label="сут.")),
    (r"календарн(?:ых|ого)?\s+дн(?:ей|я)|сут(?:ок|ки)\b|сут\.|дн(?:ей|я)\b|день\b|дн\.", _U("day", "calendar", 1 / 30.4375, label="сут.")),
    # продолжительность
    (r"(?:час(?:ов|а)?|ч\.?)\s+(?:наработки|работы\s+двигателя)\b", _U("h", "duration", 1.0, label="ч")),
    (r"час(?:ов|а)?\b|ч\.?(?![а-я])", _U("h", "duration", 1.0, label="ч")),
    (r"минут(?:ы|у)?\b|мин\.?(?![а-я])", _U("min", "duration", 1 / 60, label="мин")),
    (r"секунд(?:ы|у)?\b|сек\.?(?![а-я])|с\b(?=\s*[.,;)]|$)", _U("s", "duration", 1 / 3600, label="с")),
    # длина
    (r"мкм\b|микрон(?:а|ов)?", _U("um", "length", 0.001, label="мкм")),
    (r"мм\b|миллиметр(?:а|ов)?", _U("mm", "length", 1.0, label="мм")),
    (r"см\b|сантиметр(?:а|ов)?", _U("cm", "length", 10.0, label="см")),
    (r"дюйм(?:а|ов)?|in\b|\"", _U("in", "length", 25.4, label="дюйм")),
    (r"фут(?:а|ов)?\b|ft\b", _U("ft", "length", 304.8, label="фут")),
    (r"км\b", _U("km", "length", 1e6, label="км")),
    (r"(?<![кмсд])м\b(?!\s*[·*]|/)|метр(?:а|ов)?", _U("m", "length", 1000.0, label="м")),
    # масса
    (r"кг\b|килограмм(?:а|ов)?", _U("kg", "mass", 1.0, label="кг")),
    (r"(?<![кмм])г\b(?!\.)|грамм(?:а|ов)?", _U("g", "mass", 0.001, label="г")),
    (r"т\b(?=\s*[.,;)]|$)|тонн(?:ы|а)?", _U("t", "mass", 1000.0, label="т")),
    (r"фунт(?:а|ов)?\b|lbs?\b", _U("lb", "mass", 0.45359237, label="фунт")),
    # температура
    (r"°\s*C\b|°\s*С\b|град(?:ус(?:ов|а)?)?\.?\s*(?:Цельсия|C|С)\b|℃", _U("C", "temperature", 1.0, label="°C")),
    (r"°\s*F\b|град(?:ус(?:ов|а)?)?\.?\s*(?:Фаренгейта|F)\b|℉", _U("F", "temperature", 5 / 9, -32 * 5 / 9, label="°F")),
    (r"(?<![а-я])K\b|кельвин(?:а|ов)?", _U("K", "temperature", 1.0, -273.15, label="K")),
    # «1 260 К» — кириллическая К после числа (только заглавная и отдельным словом)
    (r"К(?![\wА-Яа-яЁё])(?!\s*[-–]?\s*\d)", _U("K", "temperature", 1.0, -273.15, label="K")),
    # прочее
    (r"л\b|литр(?:а|ов)?|дм3|дм³", _U("l", "volume", 1.0, label="л")),
    (r"мл\b", _U("ml", "volume", 0.001, label="мл")),
    (r"уз(?:л(?:а|ов)?)?\b", _U("kt", "speed", 1.852, label="уз")),
    (r"об\s*/\s*мин", _U("rpm", "frequency", 1.0, label="об/мин")),
    (r"%|процент(?:а|ов)?", _U("pct", "percent", 1.0, label="%")),
    (r"ppm\b|млн\s*[-−]?\s*1", _U("ppm", "percent", 1e-4, label="ppm")),
    (r"°(?!\s*[CСFF])|град(?:ус(?:ов|а)?)?\b(?!\s*(?:Цельсия|Фаренгейта))", _U("deg", "angle", 1.0, label="°")),
    (r"кВт\b", _U("kW", "power", 1.0, label="кВт")),
    (r"(?<![кМ])Вт\b", _U("W", "power", 0.001, label="Вт")),
    (r"(?<![кмМ])В\b", _U("V", "voltage", 1.0, label="В")),
    (r"(?<![мк])А\b", _U("A", "current", 1.0, label="А")),
    (r"шт\.?|раз(?:а)?\b", _U("pcs", "count", 1.0, label="шт.")),
]


# English spellings and SI symbols. Long forms precede single-letter symbols.
_EN_UNITS = [
    (r"(?:MPa|МПа)\s*/\s*(?:s|с|seconds?)\b", _U("MPa_s", "pressure_rate", 1, label="MPa/s")),
    (r"(?:kPa|кПа)\s*/\s*(?:s|с|seconds?)\b", _U("kPa_s", "pressure_rate", .001, label="kPa/s")),
    (r"Pa\s*/\s*s\b", _U("Pa_s", "pressure_rate", .000001, label="Pa/s")),
    (r"mA\b|milliamperes?\b|миллиампер(?:а|ов)?\b|мА\b", _U("mA", "current", .001, label="mA")),
    (r"kilowatts?\b", _U("kW", "power", 1, label="kW")),
    (r"watts?\b", _U("W", "power", .001, label="W")),
    (r"amperes?\b|amps?\b", _U("A", "current", 1, label="A")),
    (r"mL\s*/\s*min\b", _U("mlpm", "flow", .001, label="mL/min")),
    (r"r\s*/\s*min\b", _U("rpm", "frequency", 1, label="r/min")),
    (r"degrees?\b", _U("deg", "angle", 1, label="degrees")),
    (r"flight\s+hours?\b|FH\b", _U("fh", "flight_hours", 1, label="flight hours")),
    (r"flight\s+cycles?\b|cycles?\b|FC\b", _U("cyc", "cycles", 1, label="cycles")),
    (r"calendar\s+months?\b|months?\b", _U("mon", "calendar", 1, label="months")),
    (r"calendar\s+years?\b|years?\b", _U("yr", "calendar", 12, label="years")),
    (r"calendar\s+days?\b|days?\b", _U("day", "calendar", 1/30.4375, label="days")),
    (r"weeks?\b", _U("wk", "calendar", 7/30.4375, label="weeks")),
    (r"km\s*/\s*h\b", _U("kmh", "speed", 1, label="km/h")),
    (r"m\s*/\s*s\b", _U("ms", "speed", 3.6, label="m/s")),
    (r"(?:lit(?:re|er)s?|L|l)\s*/\s*min\b", _U("lpm", "flow", 1, label="L/min")),
    (r"kg\s*/\s*h\b", _U("kgh", "mass_flow", 1, label="kg/h")),
    (r"MPa\b", _U("MPa", "pressure", 1, label="MPa")),
    (r"kPa\b", _U("kPa", "pressure", .001, label="kPa")),
    (r"GPa\b", _U("GPa", "pressure", 1000, label="GPa")),
    (r"Pa\b", _U("Pa", "pressure", .000001, label="Pa")),
    (r"N\s*[·*.]?\s*m\b", _U("Nm", "torque", 1, label="N·m")),
    (r"kN\b", _U("kN", "force", 1000, label="kN")),
    (r"N\b", _U("N", "force", 1, label="N")),
    (r"hours?\b|hrs?\b|h\b", _U("h", "duration", 1, label="hours")),
    (r"minutes?\b|min\b", _U("min", "duration", 1/60, label="min")),
    (r"seconds?\b|secs?\b|s\b", _U("s", "duration", 1/3600, label="s")),
    (r"millimet(?:re|er)s?\b|mm\b", _U("mm", "length", 1, label="mm")),
    (r"centimet(?:re|er)s?\b|cm\b", _U("cm", "length", 10, label="cm")),
    (r"micromet(?:re|er)s?\b|microns?\b|[µμu]m\b", _U("um", "length", .001, label="µm")),
    (r"kilomet(?:re|er)s?\b|km\b", _U("km", "length", 1e6, label="km")),
    (r"met(?:re|er)s?\b|m\b", _U("m", "length", 1000, label="m")),
    (r"inch(?:es)?\b", _U("in", "length", 25.4, label="in")),
    (r"kilograms?\b|kg\b", _U("kg", "mass", 1, label="kg")),
    (r"grams?\b|g\b", _U("g", "mass", .001, label="g")),
    (r"millilit(?:re|er)s?\b|ml\b", _U("ml", "volume", .001, label="ml")),
    (r"lit(?:re|er)s?\b|L\b", _U("l", "volume", 1, label="L")),
    (r"knots?\b|kt\b", _U("kt", "speed", 1.852, label="kt")),
    (r"rpm\b", _U("rpm", "frequency", 1, label="rpm")),
    (r"percent\b", _U("pct", "percent", 1, label="%")),
    (r"kW\b", _U("kW", "power", 1, label="kW")),
    (r"W\b", _U("W", "power", .001, label="W")),
    (r"V\b", _U("V", "voltage", 1, label="V")),
    (r"A\b", _U("A", "current", 1, label="A")),
]
_UNIT_TABLE = _EN_UNITS + _UNIT_TABLE

UNIT_RE = re.compile("|".join(f"(?P<u{i}>{p})" for i, (p, _) in enumerate(_UNIT_TABLE)), re.IGNORECASE)
_BY_GROUP = {f"u{i}": u for i, (_, u) in enumerate(_UNIT_TABLE)}
# регистрозависимые единицы (м vs М, В, А, Н, К …) — проверяем повторно с учётом регистра
_CASE_SENSITIVE = {"MPa", "kPa", "GPa", "Pa", "N", "kN", "V", "A", "K", "W", "kW", "Nm", "mA", "MPa_s", "kPa_s", "Pa_s", "m", "t", "g", "C", "F"}


def match_unit(text: str) -> tuple[Unit, int] | None:
    """Распознать единицу в начале строки text. Возвращает (Unit, длина совпадения)."""
    m = UNIT_RE.match(text)
    if not m:
        return None
    for name, val in m.groupdict().items():
        if val is not None:
            unit = _BY_GROUP[name]
            if unit.key in _CASE_SENSITIVE:
                i = int(name[1:])
                if not re.match(_UNIT_TABLE[i][0], text):
                    continue
            # A recognised numerator is not a complete unit when a denominator follows.
            if re.match(r"\s*(?:/(?!\s*\d)|[·*^²³])", text[len(val):]):
                return None
            return unit, len(val)
    return None


def lookup(label: str) -> Unit | None:
    """Найти единицу по подписи (например, из ответа LLM)."""
    if not label:
        return None
    res = match_unit(label.strip())
    if res and res[1] >= len(label.strip()) - 1:
        return res[0]
    return res[0] if res else None


def to_base(value: float, unit: Unit) -> float:
    return value * unit.factor + unit.offset


def from_base(value: float, unit: Unit) -> float:
    return (value - unit.offset) / unit.factor


NUM_WORDS = {
    "один": 1, "одного": 1, "одной": 1, "одну": 1, "два": 2, "двух": 2, "две": 2, "три": 3, "трёх": 3,
    "трех": 3, "четыре": 4, "четырёх": 4, "четырех": 4, "пять": 5, "пяти": 5, "шесть": 6, "шести": 6,
    "семь": 7, "семи": 7, "восемь": 8, "восьми": 8, "девять": 9, "девяти": 9, "десять": 10, "десяти": 10,
    "двенадцать": 12, "двенадцати": 12, "пятнадцать": 15, "пятнадцати": 15, "двадцать": 20, "двадцати": 20,
    "тридцать": 30, "тридцати": 30, "сорок": 40, "сорока": 40, "пятьдесят": 50, "пятидесяти": 50,
    "сто": 100, "ста": 100,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
    "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "twenty": 20,
}


def parse_number(s: str) -> float:
    s = s.replace(" ", "").replace(" ", "").replace(" ", "").replace(",", ".").replace("−", "-")
    if s.lower() in NUM_WORDS:
        return float(NUM_WORDS[s.lower()])
    if "/" in s:
        numerator, denominator = s.split("/", 1)
        return float(numerator) / float(denominator)
    return float(s)


def fmt(value: float) -> str:
    if value is None:
        return "—"
    if abs(value - round(value)) < 1e-9:
        return f"{int(round(value)):d}"
    # Малое расхождение должно оставаться видимым и в объяснении находки.
    return f"{value:.12g}".replace(".", ",")


def same_value(a: float, b: float, rel_tol: float = 1e-9, abs_tol: float = 1e-9) -> bool:
    """Численное равенство после пересчёта, без выдуманного технического допуска.

    Технические допуски задаются границами самого требования. Округлённые
    эквиваленты без указанной точности не считаются точными автоматически.
    """
    if a is None or b is None:
        return False
    return abs(a - b) <= max(abs_tol, rel_tol * max(abs(a), abs(b)))
