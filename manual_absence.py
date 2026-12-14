"""Scoped Excel operations for the teachers' unified absence screen."""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import openpyxl


CATALOG_FILENAME = "catalog_scolar_clasa_IX_TH_Turda-v15.xlsx"
CATALOG_URL = (
    "https://api.github.com/repos/profudeconta-sketch/catalog-online-date-private/"
    f"contents/{CATALOG_FILENAME}"
)
_WRITE_LOCK = threading.Lock()
_DATE = re.compile(r"([0-9]{1,2})[./-]([0-9]{1,2})(?:[./-]([0-9]{2}|[0-9]{4}))?")


class AbsenceConflictError(RuntimeError):
    """The source changed. Do not retry the same edit against a new version."""


class AbsenceSaveError(RuntimeError):
    """The operation could not be completed or confirmed."""


class AbsenceEntry(NamedTuple):
    slot: int
    signature: str
    date: str
    day_month: str | None
    motivated: bool


@dataclass(frozen=True)
class AbsenceView:
    revision: tuple
    sha: str
    entries: dict

    def for_subject(self, student, sheet, start_col):
        return self.entries[(str(student[3]).strip(), sheet, start_col)]


@dataclass(frozen=True)
class AbsenceResult:
    date: str
    slot: int
    view: AbsenceView | None


def _revision(stat):
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def catalog_revision(path):
    return _revision(os.stat(path))


def git_blob_sha(content):
    # This is GitHub's file-version identifier, not a cryptographic security check.
    header = f"blob {len(content)}\0".encode("ascii")
    return hashlib.sha1(header + content, usedforsecurity=False).hexdigest()


def _read_catalog(path):
    with open(path, "rb") as source:
        revision = _revision(os.fstat(source.fileno()))
        content = source.read()
    if revision != catalog_revision(path):
        raise AbsenceConflictError("Catalogul s-a schimbat în timpul citirii. Încercați din nou.")
    return revision, content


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
    revision, content = _read_catalog(path)
    wb = openpyxl.load_workbook(io.BytesIO(content))
    try:
        index = {}
        for student in students:
            # A bad identity prevents edits to this student. Other valid students
            # can still open their lists, and the write path revalidates identity.
            try:
                row = resolve_row(wb, student)
            except RuntimeError:
                continue
            student_id = str(student[3]).strip()
            for sheet, subjects in layout.items():
                for _, start_col in subjects:
                    index[(student_id, sheet, start_col)] = read_absence_block(wb[sheet], row, start_col)
        return AbsenceView(revision, git_blob_sha(content), index)
    finally:
        wb.close()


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
    """One conditional PUT to the private catalog. Never fetch a newer SHA to retry."""
    if not token:
        raise AbsenceSaveError("Sincronizarea privată nu este disponibilă.")
    payload = {
        "message": "Actualizare din Gestiune absențe",
        "content": base64.b64encode(content).decode("ascii"),
        "sha": expected_sha,
        "branch": "main",
    }
    request = urllib.request.Request(
        CATALOG_URL, data=json.dumps(payload).encode("utf-8"), method="PUT",
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            "Accept": "application/vnd.github+json",
            "User-Agent": "StreamlitApp",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            if response.status != 200:
                raise AbsenceSaveError("Salvarea nu a fost confirmată. Reîncărcați catalogul înainte de a reîncerca.")
    except urllib.error.HTTPError as error:
        with error:
            if error.code == 409:  # Existing file differs from the submitted SHA.
                raise AbsenceConflictError("Catalogul a fost actualizat între timp. Verificați lista și încercați din nou.") from error
            raise AbsenceSaveError("Sincronizarea a fost respinsă. Reîncărcați catalogul înainte de a reîncerca.") from error
    except OSError as error:
        raise AbsenceSaveError("Salvarea nu a fost confirmată. Reîncărcați catalogul înainte de a reîncerca.") from error


def apply_absence_change(
    path, view, student, sheet, start_col, action, *,
    resolve_row, recalculate, publish, measure, date=None, motivated=False, entry=None,
):
    """Stage locally, commit by expected SHA, then refresh the local copy atomically."""
    target = Path(path)
    with _WRITE_LOCK:
        revision, original = _read_catalog(target)
        if git_blob_sha(original) != view.sha:
            raise AbsenceConflictError("Catalogul s-a schimbat de la afișarea listei. Verificați absențele și încercați din nou.")
        wb = measure("absence_write_workbook_open", lambda: openpyxl.load_workbook(io.BytesIO(original)))
        try:
            row = resolve_row(wb, student)
            ws = wb[sheet]
            saved_date, slot = _mutate(
                ws, row, start_col, action, date=date, motivated=motivated, entry=entry,
            )
            updated_entries = read_absence_block(ws, row, start_col)
            with tempfile.TemporaryDirectory(prefix=".absence-", dir=target.parent) as temp:
                staging = Path(temp, "candidate.xlsx")
                staging.touch()
                if not recalculate(str(staging), workbook=wb):
                    raise AbsenceSaveError("Recalcularea a eșuat. Catalogul nu a fost modificat.")
                candidate = staging.read_bytes()
                if catalog_revision(target) != revision:
                    raise AbsenceConflictError("Catalogul local s-a schimbat. Verificați lista și încercați din nou.")
                backup = Path(temp, "backup.xlsx")
                backup.write_bytes(original)
                os.replace(backup, target.with_name(target.name + ".absence.bak"))
                measure("absence_private_put", lambda: publish(view.sha, candidate))
                # After the PUT, the remote version is authoritative. Do not
                # overwrite a different local revision on a successful remote write.
                try:
                    if catalog_revision(target) != revision:
                        return AbsenceResult(saved_date, slot, None)
                    os.replace(staging, target)
                    new_revision = catalog_revision(target)
                except OSError:
                    return AbsenceResult(saved_date, slot, None)
        finally:
            wb.close()
    index = dict(view.entries)
    index[(str(student[3]).strip(), sheet, start_col)] = updated_entries
    return AbsenceResult(saved_date, slot, AbsenceView(new_revision, git_blob_sha(candidate), index))
