"""Versioned reads and staged private saves shared by manual catalog editors."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import tempfile
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import openpyxl


CATALOG_FILENAME = "catalog_scolar_clasa_IX_TH_Turda-v15.xlsx"
CATALOG_URL = (
    "https://api.github.com/repos/profudeconta-sketch/catalog-online-date-private/"
    f"contents/{CATALOG_FILENAME}"
)
_WRITE_LOCK = threading.Lock()


class CatalogConflictError(RuntimeError):
    """The source changed. Do not retry the same edit against a new version."""


class CatalogSaveError(RuntimeError):
    """The operation could not be completed or confirmed."""


@dataclass(frozen=True)
class CatalogView:
    revision: tuple
    sha: str
    entries: dict

    def for_subject(self, student, sheet, start_col):
        return self.entries[(str(student[3]).strip(), sheet, start_col)]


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
        raise CatalogConflictError("Catalogul s-a schimbat în timpul citirii. Încercați din nou.")
    return revision, content


def load_catalog_view(path, students, layout, resolve_row, read_block):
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
                    index[(student_id, sheet, start_col)] = read_block(wb[sheet], row, start_col)
        return CatalogView(revision, git_blob_sha(content), index)
    finally:
        wb.close()


def publish_catalog_update(token, expected_sha, content, *, message):
    """One conditional PUT to the private catalog. Never fetch a newer SHA to retry."""
    if not token:
        raise CatalogSaveError("Sincronizarea privată nu este disponibilă.")
    payload = {
        "message": message,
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
                raise CatalogSaveError("Salvarea nu a fost confirmată. Reîncărcați catalogul înainte de a reîncerca.")
    except urllib.error.HTTPError as error:
        with error:
            if error.code == 409:  # Existing file differs from the submitted SHA.
                raise CatalogConflictError("Catalogul a fost actualizat între timp. Verificați lista și încercați din nou.") from error
            raise CatalogSaveError("Sincronizarea a fost respinsă. Reîncărcați catalogul înainte de a reîncerca.") from error
    except OSError as error:
        raise CatalogSaveError("Salvarea nu a fost confirmată. Reîncărcați catalogul înainte de a reîncerca.") from error


def apply_catalog_change(
    path, view, student, sheet, start_col, *,
    resolve_row, recalculate, publish, measure, edit, read_block, operation,
):
    """Stage locally, commit by expected SHA, then refresh the local copy atomically."""
    target = Path(path)
    with _WRITE_LOCK:
        revision, original = _read_catalog(target)
        if git_blob_sha(original) != view.sha:
            raise CatalogConflictError("Catalogul s-a schimbat de la afișarea listei. Verificați lista și încercați din nou.")
        wb = measure(f"{operation}_write_workbook_open", lambda: openpyxl.load_workbook(io.BytesIO(original)))
        try:
            row = resolve_row(wb, student)
            ws = wb[sheet]
            result = edit(ws, row, start_col)
            updated_entries = read_block(ws, row, start_col)
            with tempfile.TemporaryDirectory(prefix=f".{operation}-", dir=target.parent) as temp:
                staging = Path(temp, "candidate.xlsx")
                staging.touch()
                if not recalculate(str(staging), workbook=wb):
                    raise CatalogSaveError("Recalcularea a eșuat. Catalogul nu a fost modificat.")
                candidate = staging.read_bytes()
                if catalog_revision(target) != revision:
                    raise CatalogConflictError("Catalogul local s-a schimbat. Verificați lista și încercați din nou.")
                backup = Path(temp, "backup.xlsx")
                backup.write_bytes(original)
                os.replace(backup, target.with_name(f"{target.name}.{operation}.bak"))
                measure(f"{operation}_private_put", lambda: publish(view.sha, candidate))
                # After the PUT, the remote version is authoritative. Do not
                # overwrite a different local revision on a successful remote write.
                try:
                    if catalog_revision(target) != revision:
                        return result, None
                    os.replace(staging, target)
                    new_revision = catalog_revision(target)
                except OSError:
                    return result, None
        finally:
            wb.close()
    index = dict(view.entries)
    index[(str(student[3]).strip(), sheet, start_col)] = updated_entries
    return result, CatalogView(new_revision, git_blob_sha(candidate), index)
