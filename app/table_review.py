"""Handle inspection schedules whose layout was flattened into plain text."""

import re
from functools import lru_cache


TABLE_REVIEW_REASON = (
    "В таблице есть отдельные колонки «Порог начала работ» и «Интервал работ». "
    "Сверьте значения по заголовкам и применимости в оригинале."
)
TABLE_EDIT_ERROR = "Правка затрагивает таблицу с неподтверждёнными колонками. " + TABLE_REVIEW_REASON
_PAGE = re.compile(r"(?im)^[^\S\n]*\[(?:стр\.|страница|page)\s*(\d+)\][^\S\n]*$")
_THRESHOLD = re.compile(r"\bпорог\b", re.I)
_HEADER = re.compile(r"\bинтервал\b", re.I)
_START = re.compile(r"\bначала\b", re.I)
_SCOPE = re.compile(r"зав\.\s*№\s*вс|\bприменимость\b", re.I)
_CYCLES = re.compile(r"\b\d+\s*(?:FC|FH|YE)\b", re.I)


@lru_cache(maxsize=8)
def schedule_tables(text: str) -> tuple[tuple[int, int, str], ...]:
    """Return original offsets of schedules where column and row scope require manual review."""
    pages = list(_PAGE.finditer(text))
    boundaries = [(0, "")] + [(m.start(), f"стр. {m[1]}") for m in pages] + [(len(text), "")]
    tables = []
    for (start, page), (end, _) in zip(boundaries, boundaries[1:]):
        section = text[start:end]
        for heading in _THRESHOLD.finditer(section):
            line_start = section.rfind("\n", 0, heading.start()) + 1
            lines = section[line_start:].splitlines(keepends=True)
            header = "".join(lines[:7])
            if not (_HEADER.search(header) and _START.search(header) and _SCOPE.search(header)):
                continue
            region_end = end
            if not page:
                values = list(_CYCLES.finditer(section, heading.end()))
                if not values:
                    continue
                last_line_end = section.find("\n", values[-1].end())
                if last_line_end != -1:
                    region_end = start + last_line_end
            offset = start + line_start
            line = text.count("\n", 0, offset) + 1
            tables.append((offset, region_end, page or f"строка {line}"))
            break
    return tuple(tables)


def overlaps_table(tables, start: int, end: int) -> bool:
    return any(start < table_end and table_start < end for table_start, table_end, _ in tables)


def has_unverified_table_value(conflict, claims, documents) -> bool:
    for key in ("claim_a", "claim_b"):
        claim = claims.get(conflict.get(key))
        if claim and claim.get("kind") == "numeric":
            doc = documents.get(claim["doc_id"], {})
            if overlaps_table(schedule_tables(doc.get("text", "")), claim["value_start"], claim["value_end"]):
                return True
    return False
