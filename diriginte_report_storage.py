"""Surse private și arhivă imuabilă pentru raportul dirigintelui.

Citirile sunt fixate la același commit GitHub. Arhiva păstrează PDF-ul exact
și datele raportului în același fișier, scris o singură dată cu protecție SHA.
"""
from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import hashlib
from io import BytesIO
import json
import re
import urllib.parse
import urllib.request

import openpyxl

from diriginte_report import BUCHAREST, YEAR, INTERVALS, INTERVAL_2_EXCLUDED, ReportError, build_report, current_interval
from diriginte_report_pdf import generate_diriginte_pdf
from document_storage import PRIVATE_REPO, DOCUMENT_ROOT, DocumentConflictError, private_read, private_write

SOURCE_PATHS = (
    "catalog_scolar_clasa_IX_TH_Turda-v15.xlsx",
    "gestiune_elevi.json",
    "registru_purtare_2026_2027.json",
    "documente_scolare/registru_motivari_parinte.json",
)
ROOT = f"{DOCUMENT_ROOT}/rapoarte_diriginte/{YEAR}"
MAX_ARCHIVE_BYTES = 950_000


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _get_json(token, suffix):
    if not isinstance(token, str) or not token.strip():
        raise ReportError("Accesul la sursa privată nu este configurat.")
    req = urllib.request.Request(
        f"https://api.github.com/repos/{PRIVATE_REPO}/{suffix}",
        headers={"Authorization": f"Bearer {token.strip()}", "Accept": "application/vnd.github+json",
                 "User-Agent": "CatalogOnlineRaportDiriginte", "Cache-Control": "no-cache"},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as result:
            if result.status != 200:
                raise ReportError("Sursa privată nu a confirmat citirea.")
            return json.loads(result.read().decode("utf-8"))
    except Exception as exc:
        raise ReportError("Datele private nu au putut fi confirmate. Reîncercați.") from exc


def _read_source(token, path, sha):
    if path not in SOURCE_PATHS or not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ReportError("Sursă de raport nepermisă.")
    payload = _get_json(token, f"contents/{urllib.parse.quote(path, safe='/')}?ref={sha}")
    try:
        data = base64.b64decode("".join(payload["content"].split()), validate=True)
        blob = hashlib.sha1(f"blob {len(data)}\0".encode("ascii") + data).hexdigest()
        if payload["sha"] != blob or payload["size"] != len(data):
            raise ValueError()
    except Exception as exc:
        raise ReportError("Integritatea unei surse a raportului nu poate fi confirmată.") from exc
    return data


def prepare_current_report(token, *, now=None):
    """Nu folosește copii locale sau cache, nici date actualizate parțial."""
    captured = now or datetime.now(BUCHAREST)
    if captured.tzinfo is None:
        raise ReportError("Ora raportului nu este confirmată.")
    sha = _get_json(token, "git/ref/heads/main").get("object", {}).get("sha", "")
    if not re.fullmatch(r"[a-f0-9]{40}", sha):
        raise ReportError("Revizia privată nu poate fi confirmată.")
    with ThreadPoolExecutor(max_workers=4) as pool:
        raws = list(pool.map(lambda p: _read_source(token, p, sha), SOURCE_PATHS))
    # Fixăm data capturii imediat după confirmarea citirilor pentru timestamp-uri
    # înregistrate simultan în aceeași revizie a sursei.
    captured = now or datetime.now(BUCHAREST)
    current = current_interval(captured.astimezone(BUCHAREST).date())
    if not current:
        raise ReportError("Anul școlar nu a început.")
    try:
        profiles, conduct, excuses = (json.loads(raw.decode("utf-8")) for raw in raws[1:])
        wb = openpyxl.load_workbook(BytesIO(raws[0]), read_only=False, data_only=False)
    except Exception as exc:
        raise ReportError("Structura surselor raportului nu poate fi citită.") from exc
    try:
        report = build_report(wb, profiles, conduct, excuses, captured=captured,
                              interval_number=current.number, source_commit=sha)
    finally:
        wb.close()
    report["source_sha256"] = {path: _digest(raw) for path,raw in zip(SOURCE_PATHS,raws)}
    return report


def archive_path(interval_number):
    if type(interval_number) is not int or interval_number not in {i.number for i in INTERVALS}:
        raise ReportError("Interval de arhivă invalid.")
    return f"{ROOT}/interval_{interval_number:02}.json"


def interval_2_revision_path(revision=2):
    """Copii corectate, separate de documentul inițial imuabil."""
    if type(revision) is not int or revision not in (2,3,4):
        raise ReportError("Revizie de raport invalidă.")
    return f"{ROOT}/interval_02_revizia_{revision:02d}.json"


def _pack(report, pdf):
    if not report.get("final_ready") or not pdf.startswith(b"%PDF-"):
        raise ReportError("Raportul nu este pregătit pentru arhivare.")
    value = {"schema_version": 1, "report": report, "report_sha256": _digest(_canonical(report)),
             "pdf_base64": base64.b64encode(pdf).decode("ascii"), "pdf_sha256": _digest(pdf)}
    raw = _canonical(value)
    if len(raw) > MAX_ARCHIVE_BYTES:
        raise ReportError("Raportul depășește dimensiunea maximă a arhivei. Nu a fost salvat.")
    return raw


def _unpack(raw, interval_number):
    try:
        if len(raw) > MAX_ARCHIVE_BYTES:
            raise ValueError()
        data = json.loads(raw.decode("utf-8"))
        report = data["report"]
        pdf = base64.b64decode(data["pdf_base64"], validate=True)
        if (data["schema_version"] != 1 or report["schema_version"] != 1 or report["year"] != YEAR
            or report["interval"] != interval_number or not report["final_ready"]
            or _digest(_canonical(report)) != data["report_sha256"]
            or not pdf.startswith(b"%PDF-") or _digest(pdf) != data["pdf_sha256"]):
            raise ValueError()
        return report,pdf
    except Exception as exc:
        raise ReportError("Integritatea arhivei raportului nu poate fi confirmată.") from exc


def _read_archive_file(path, interval_number, reader=None):
    raw,sha = (reader or private_read)(path)
    if raw is None and sha is None:
        return None
    if raw is None or sha is None:
        raise ReportError("Arhiva nu a fost confirmată.")
    return _unpack(raw,interval_number)


def read_archived_report(interval_number, *, reader=None):
    original = _read_archive_file(archive_path(interval_number), interval_number, reader)
    if interval_number != 2:
        return original
    revised = _read_archive_file(interval_2_revision_path(2), interval_number, reader)
    official = _read_archive_file(interval_2_revision_path(3), interval_number, reader)
    streamlined = _read_archive_file(interval_2_revision_path(4), interval_number, reader)
    if revised is None:
        if official is not None or streamlined is not None:
            raise ReportError("Revizia 02 necesară verificării reviziei 03 lipsește.")
        return original
    if original is None:
        raise ReportError("Raportul inițial necesar verificării reviziei lipsește.")
    previous, _ = original
    corrected, _ = revised
    if (corrected.get("revision") != 2
        or corrected.get("supersedes_report_sha256") != _digest(_canonical(previous))
        or corrected.get("excluded_subjects") != list(INTERVAL_2_EXCLUDED)
        or any(corrected.get(key) != previous.get(key) for key in
               ("source_commit","source_sha256","captured_at","cutoff","interval","year"))):
        raise ReportError("Revizia raportului nu corespunde documentului inițial.")
    if official is None:
        if streamlined is not None:
            raise ReportError("Revizia 03 necesară verificării reviziei 04 lipsește.")
        return revised
    confirmed, _ = official
    # Revizia 03 adaugă exclusiv informarea oficială și metadatele sale.
    # Datele/indicatorii, rândurile și analiza reviziei 02 trebuie să fie identice.
    changed_metadata = {"revision", "revised_at", "supersedes_report_sha256", "parent_notice_version"}
    def without_revision_metadata(value):
        return {key: item for key, item in value.items() if key not in changed_metadata}
    if (confirmed.get("revision") != 3
        or confirmed.get("parent_notice_version") != 1
        or confirmed.get("supersedes_report_sha256") != _digest(_canonical(corrected))
        or without_revision_metadata(confirmed) != without_revision_metadata(corrected)):
        raise ReportError("Revizia 03 nu corespunde datelor din revizia 02.")
    if streamlined is None:
        return official
    presentation, _ = streamlined
    if (presentation.get("revision") != 4
        or presentation.get("parent_notice_version") != 1
        or presentation.get("supersedes_report_sha256") != _digest(_canonical(confirmed))
        or without_revision_metadata(presentation) != without_revision_metadata(confirmed)):
        raise ReportError("Revizia 04 nu corespunde datelor din revizia 03.")
    return streamlined


def archive_current_report(token, interval_number, expected_sources, *, now=None):
    """Reverifică sursele înainte de creare; nicio arhivă nu este suprascrisă."""
    existing = read_archived_report(interval_number)
    if existing is not None:
        return existing, False
    report = prepare_current_report(token,now=now)
    if report["interval"] != interval_number or not report["final_ready"]:
        raise ReportError("Intervalul nu este încheiat sau lipsesc note la purtare.")
    if report["source_sha256"] != expected_sources:
        raise ReportError("Datele s-au schimbat după previzualizare. Refaceți raportul înainte de arhivare.")
    pdf = generate_diriginte_pdf(report, archived=True)
    raw = _pack(report,pdf)
    try:
        sha = private_write(archive_path(interval_number),raw,expected_sha=None,
                            message="Arhivare raport cumulativ diriginte")
    except DocumentConflictError:
        existing = read_archived_report(interval_number)
        if existing is not None:
            return existing, False
        raise
    saved, saved_sha = private_read(archive_path(interval_number))
    if not sha or saved_sha != sha or saved != raw:
        raise ReportError("Scrierea raportului nu poate fi confirmată. Verificați arhiva înainte de a reîncerca.")
    return _unpack(saved,interval_number), True
