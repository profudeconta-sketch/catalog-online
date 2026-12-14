"""Scoped Excel operations for the teachers' unified absence screen."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import NamedTuple

from manual_catalog_storage import (
    CatalogConflictError as AbsenceConflictError,
    CatalogSaveError as AbsenceSaveError,
    CatalogView, apply_catalog_change, load_catalog_view, publish_catalog_update,
)


_DATE = re.compile(r"([0-9]{1,2})[./-]([0-9]{1,2})(?:[./-]([0-9]{2}|[0-9]{4}))?")


class AbsenceEntry(NamedTuple):
    slot: int
    signature: str
    date: str
    day_month: str | None
    motivated: bool


@dataclass(frozen=True)
class AbsenceResult:
    date: str
    slot: int
    view: CatalogView | None


def _absence_entry(cell, slot):
    raw = cell.value
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    text = str(raw).strip()
    if isinstance(raw, dt.date):
        text = raw.strftime("%d.%m.%Y")
    motivated = cell.data_type not in ("e", "f") and text.lower().endswith("m")
    date = text[:-1].strip() if motivated else text
    day_month = None
    match = _DATE.fullmatch(date) if cell.data_type not in ("e", "f") else None
    if match:
        day, month, year = match.groups()
        try:
            number_year = int(year or 2000) + (2000 if year and len(year) == 2 else 0)
            valid_date = dt.date(number_year, int(month), int(day))
            day_month = valid_date.strftime("%d.%m")
        except ValueError:
            pass
    return AbsenceEntry(slot, repr((cell.data_type, raw)), date, day_month, motivated)


def read_absence_block(sheet, row, start_col):
    entries = []
    for slot in range(1, 31):
        entry = _absence_entry(sheet.cell(row=row, column=start_col + 20 + slot), slot)
        if entry is not None:
            entries.append(entry)
    return tuple(entries)


def load_absence_view(path, students, layout, resolve_row):
    return load_catalog_view(path, students, layout, resolve_row, read_absence_block)


def _mutate(sheet, row, start_col, action, *, date, motivated, entry):
    if action == "add":
        if not isinstance(date, str) or not re.fullmatch(r"[0-9]{2}\.[0-9]{2}", date):
            raise ValueError("Introdu o dată validă în format ZZ.LL.")
        try:
            dt.date(2000, int(date[3:]), int(date[:2]))
        except ValueError as ex:
            raise ValueError("Introdu o dată validă în format ZZ.LL.") from ex
        entries = read_absence_block(sheet, row, start_col)
        if any(item.day_month == date for item in entries):
            raise ValueError(f"Absența din {date} există deja și nu a fost adăugată din nou.")
        occupied = {item.slot for item in entries}
        slot = next((i for i in range(1, 31) if i not in occupied), None)
        if slot is None:
            raise ValueError("Toate cele 30 de sloturi de absențe sunt pline pentru această disciplină.")
        cell = sheet.cell(row=row, column=start_col + 20 + slot)
        cell.value = f"{date}m" if motivated else date
        cell.number_format = "@"
        return date, slot

    if action not in ("excuse", "delete") or entry is None or not 1 <= entry.slot <= 30:
        raise ValueError("Alegeți o absență înregistrată.")
    cell = sheet.cell(row=row, column=start_col + 20 + entry.slot)
    if _absence_entry(cell, entry.slot) != entry:
        raise AbsenceConflictError("Absența selectată a fost modificată. Alegeți din nou din listă.")
    if action == "excuse":
        if entry.motivated or entry.day_month is None:
            raise ValueError("Se pot motiva doar absențe nemotivate cu o dată validă.")
        cell.value = f"{entry.date}m"
        cell.number_format = "@"
    else:
        cell.value = None
    return entry.date, entry.slot


def publish_absence_catalog(token, expected_sha, content):
    publish_catalog_update(token, expected_sha, content, message="Actualizare din Gestiune absențe")


def apply_absence_change(
    path, view, student, sheet, start_col, action, *,
    resolve_row, recalculate, publish, measure, date=None, motivated=False, entry=None,
):
    def edit(ws, row, col):
        return _mutate(ws, row, col, action, date=date, motivated=motivated, entry=entry)

    (saved_date, slot), refreshed = apply_catalog_change(
        path, view, student, sheet, start_col, resolve_row=resolve_row,
        recalculate=recalculate, publish=publish, measure=measure,
        edit=edit, read_block=read_absence_block, operation="absence",
    )
    return AbsenceResult(saved_date, slot, refreshed)
