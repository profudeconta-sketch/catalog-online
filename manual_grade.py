"""Read and edit only the ten grade/date pairs of a catalog subject."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import NamedTuple

from manual_catalog_storage import (
    CatalogConflictError, CatalogView, apply_catalog_change,
    load_catalog_view, publish_catalog_update,
)


GRADE_SLOTS = 10
_DATE = re.compile(r"([0-9]{1,2})[./-]([0-9]{1,2})(?:[./-]([0-9]{2}|[0-9]{4}))?")


class GradeEntry(NamedTuple):
    slot: int
    grade: str
    date: str
    signature: str
    can_delete: bool


@dataclass(frozen=True)
class GradeResult:
    entry: GradeEntry
    view: CatalogView | None


def _filled(value):
    return value is not None and (not isinstance(value, str) or bool(value.strip()))


def _date_text(value):
    if isinstance(value, dt.date):
        return value.strftime("%d.%m.%Y")
    return str(value).strip() if _filled(value) else ""


def _day_month(value):
    match = _DATE.fullmatch(_date_text(value))
    if not match:
        return None
    day, month, year = match.groups()
    parsed_year = int(year or 2000) + (2000 if year and len(year) == 2 else 0)
    try:
        return dt.date(parsed_year, int(month), int(day)).strftime("%d.%m")
    except ValueError:
        return None


def _grade_entry(grade_cell, date_cell, slot):
    grade, date = grade_cell.value, date_cell.value
    if not _filled(grade):
        return None
    safe_grade = grade_cell.data_type not in ("e", "f")
    safe_date = date_cell.data_type not in ("e", "f")
    signature = repr((grade_cell.data_type, grade, date_cell.data_type, date))
    return GradeEntry(
        slot, str(grade).strip() if safe_grade else "Valoare protejată",
        _date_text(date) if safe_date else "Dată protejată", signature, safe_grade and safe_date,
    )


def _grade_cells(ws, row, start_col, slot):
    col = start_col + (slot - 1) * 2
    return ws.cell(row=row, column=col), ws.cell(row=row, column=col + 1)


def read_grade_block(ws, row, start_col):
    entries = []
    for slot in range(1, GRADE_SLOTS + 1):
        entry = _grade_entry(*_grade_cells(ws, row, start_col, slot), slot)
        if entry is not None:
            entries.append(entry)
    return tuple(entries)


def load_grade_view(path, students, layout, resolve_row):
    return load_catalog_view(path, students, layout, resolve_row, read_grade_block)


def _add_grade(ws, row, start_col, grade, date):
    if type(grade) is not int or not 1 <= grade <= 10:
        raise ValueError("Introdu o notă între 1 și 10.")
    if not isinstance(date, str) or not re.fullmatch(r"[0-9]{2}\.[0-9]{2}", date) or _day_month(date) != date:
        raise ValueError("Introdu o dată validă în format ZZ.LL.")

    free = None
    for slot in range(1, GRADE_SLOTS + 1):
        grade_cell, date_cell = _grade_cells(ws, row, start_col, slot)
        if _day_month(date_cell.value) == date:
            if not _filled(grade_cell.value):
                raise ValueError(f"Data {date} apare deja într-un slot fără notă. Înregistrarea nu a fost suprascrisă.")
            if str(grade_cell.value).strip() == str(grade):
                raise ValueError(f"Nota {grade} din {date} există deja și nu a fost duplicată.")
            raise ValueError(f"Există deja o notă în data {date} la această disciplină. Salvarea a fost blocată.")
        if free is None and not _filled(grade_cell.value) and not _filled(date_cell.value):
            free = (slot, grade_cell, date_cell)
    if free is None:
        raise ValueError("Nu mai există niciun slot liber pentru note la această disciplină.")

    slot, grade_cell, date_cell = free
    grade_cell.value = grade
    date_cell.value = date
    date_cell.number_format = "@"
    return _grade_entry(grade_cell, date_cell, slot)


def _delete_grade(ws, row, start_col, entry):
    if entry is None or not 1 <= entry.slot <= GRADE_SLOTS or not entry.can_delete:
        raise ValueError("Selectează o notă care poate fi ștearsă.")
    grade_cell, date_cell = _grade_cells(ws, row, start_col, entry.slot)
    if _grade_entry(grade_cell, date_cell, entry.slot) != entry:
        raise CatalogConflictError("Nota selectată a fost modificată. Alege din nou din listă.")
    grade_cell.value = None
    date_cell.value = None
    return entry


def publish_grade_catalog(token, expected_sha, content):
    publish_catalog_update(token, expected_sha, content, message="Actualizare din Gestiune Note")


def apply_grade_change(
    path, view, student, sheet, start_col, action, *,
    resolve_row, recalculate, publish, measure, grade=None, date=None, entry=None,
):
    def edit(ws, row, col):
        if action == "add":
            return _add_grade(ws, row, col, grade, date)
        if action == "delete":
            return _delete_grade(ws, row, col, entry)
        raise ValueError("Acțiunea selectată nu este disponibilă.")

    changed, refreshed = apply_catalog_change(
        path, view, student, sheet, start_col, resolve_row=resolve_row,
        recalculate=recalculate, publish=publish, measure=measure,
        edit=edit, read_block=read_grade_block, operation="grade",
    )
    return GradeResult(changed, refreshed)
