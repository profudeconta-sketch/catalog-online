import datetime
import hashlib
import re
from zoneinfo import ZoneInfo
import os
import openpyxl
from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
from openpyxl.utils import get_column_letter
import streamlit as st
import urllib.request
import urllib.parse
import json
import base64
import fontpkg
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import inch
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, KeepTogether
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib import colors
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
import io
import shutil
import time
import copy
from document_storage import (
    PARENT_EXCUSE_DAILY_LIMIT, DocumentStorageError, build_document_record,
    get_parent_excuse_for_document, list_student_documents, load_parent_excuse_registry,
    load_registry, normalize_student_key, parent_excuse_usage, read_registered_document,
    read_registered_document_by_student_key, store_new_document,
)
from conduct_storage import ConductStorageError, conduct_grades_for_student, load_conduct_registry, save_conduct_grade
from conduct_view import ConductViewError, CONDUCT_ANNUAL_NOTICE, conduct_interval_rows, fetch_private_conduct_registry
from conduct_council_report_pdf import ConductReportError, generate_conduct_council_pdf
from annual_closure_engine import AnnualClosureError, CLJ_2026_2027_COURSE_INTERVALS, IX_TH_2026_2027_CLASS_CDEOS_HOURS, build_annual_closure_snapshot, build_student_subject_inputs, preview_annual_closure
from annual_closure_storage import AnnualClosureStorageError, load_private_annual_closure_snapshots, persist_private_annual_closure_batch_once
from official_catalog_pdf import (
    OfficialCatalogError,
    generate_official_catalog_current,
    generate_official_catalog_final,
    official_catalog_state_from_records,
    unique_class_council_professors,
)
from final_status_storage import FinalStatusStorageError, load_private_final_status_registry, persist_private_final_status_batch_once
from leave_pass_storage import (
    STATUS_APPROVED as LEAVE_STATUS_APPROVED,
    STATUS_EXPIRED as LEAVE_STATUS_EXPIRED,
    STATUS_PENDING as LEAVE_STATUS_PENDING,
    STATUS_REFUSED as LEAVE_STATUS_REFUSED,
    approve_leave_request,
    get_leave_request_for_day,
    load_leave_pass_registry,
    read_approved_leave_pass,
    refuse_leave_request,
)
from notification_storage import RECIPIENT_PARENT, RECIPIENT_TEACHER, ensure_notification, list_notifications, mark_notification_read, reconcile_teacher_inbox
from whatsapp_delivery import normalize_ro_phone, whatsapp_link
from student_profile_pdf import append_student_profile_pdf, find_student_profile
from manual_absence import (
    AbsenceConflictError, AbsenceSaveError, apply_absence_change,
    load_absence_view, publish_absence_catalog,
)
from manual_catalog_storage import CatalogConflictError, CatalogSaveError, catalog_revision
from manual_grade import GRADE_SLOTS, apply_grade_change, load_grade_view, publish_grade_catalog
from openpyxl.formula.translate import Translator
from catalog_photo_import import (
    PhotoImportError, ImportProposal, safe_zip_images, pair_catalog_images,
    analyze_pair_with_vision, compare_with_workbook, apply_confirmed_import,
)


def _measure_catalog_operation(label, fn):
    """Record elapsed time in Streamlit server logs without exposing student data."""
    started = time.perf_counter()
    try:
        return fn()
    finally:
        elapsed = time.perf_counter() - started
        print(f"[catalog-performance] {label}: {elapsed:.3f}s", flush=True)


def _timed_catalog_call(label):
    """Measure calls without changing return values or error handling."""
    def decorate(fn):
        def wrapped(*args, **kwargs):
            return _measure_catalog_operation(label, lambda: fn(*args, **kwargs))
        return wrapped
    return decorate



def generate_excel_monitorizare_das(gest_data):
    """Export DAS: numai elevii cu o situație de monitorizare declarată."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Tabel monitorizare DAS"
    ws.sheet_view.showGridLines = False
    ws.merge_cells("A1:M1")
    ws["A1"] = "DENUMIRE UNITATE DE ÎNVĂȚĂMÂNT: ______________________________"
    ws.merge_cells("A2:M2")
    ws["A2"] = ("Monitorizare copii cu părinți plecați la muncă în străinătate sau copii "
                "reveniți în țară după o perioadă de ședere în străinătate alături de părinți "
                "mai mare de 1 an, an școlar 2026-2027")
    for area, label in [("A5:A7", "Nr. Crt."), ("B5:E5", "Date despre copil"),
                        ("F5:H5", "Date despre părinți"),
                        ("I5:K5", "Situație părinți plecați"),
                        ("L5:M5", "Persoana care îngrijește copilul")]:
        ws.merge_cells(area)
        ws[area.split(":")[0]] = label
    headers = {
        "B6:B7": "Nume Prenume", "C6:C7": "CNP",
        "D6:D7": "Adresa unde locuiește efectiv",
        "E6:E7": "Copil revenit în țară după o perioadă de ședere în străinătate mai mare de 1 an — Da/Nu",
        "F6:F7": "TATA — Nume Prenume", "G6:G7": "MAMA — Nume Prenume",
        "H6:H7": "Domiciliu părinți (dacă diferă: întâi tatăl, apoi mama)",
        "I6:I7": "Ambii părinți plecați — Da/Nu",
        "J6:J7": "Părinte unic susținător plecat — Da/Nu",
        "K6:K7": "Un singur părinte plecat — Tata/Mama",
        "L6:L7": "Nume Prenume", "M6:M7": "Tel. contact",
    }
    for area, label in headers.items():
        ws.merge_cells(area)
        ws[area.split(":")[0]] = label
    widths = [11, 32, 19, 43, 32, 28, 28, 40, 20, 24, 23, 30, 20]
    for i, width in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = width
    ws.row_dimensions[2].height = 42
    ws.row_dimensions[5].height = 34
    ws.row_dimensions[6].height = 90
    ws.row_dimensions[7].height = 22
    header_fill = PatternFill("solid", fgColor="DCE9F4")
    edge = Side(style="thin", color="8798A5")
    for row in ws.iter_rows(min_row=5, max_row=7, max_col=13):
        for cell in row:
            cell.fill = header_fill
            cell.border = Border(left=edge, right=edge, top=edge, bottom=edge)
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.font = Font(name="Calibri", size=10, bold=True)
    for cell in (ws["A1"], ws["A2"]):
        cell.font = Font(name="Calibri", size=12, bold=True)
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    def address(d):
        return ", ".join(str(v).strip() for v in [
            d.get("localitate"), d.get("judet"),
            ("str. " + str(d.get("strada", "")).strip()) if d.get("strada") else "",
            ("nr. " + str(d.get("numar_strada", "")).strip()) if d.get("numar_strada") else "",
            ("bl. " + str(d.get("bloc", "")).strip()) if d.get("bloc") else "",
            ("ap. " + str(d.get("apartament", "")).strip()) if d.get("apartament") else "",
        ] if v)
    relevant = [d for d in gest_data if
                d.get("mama_plecata") or d.get("tata_plecat") or
                d.get("revenit_strainatate_peste_un_an") or
                d.get("parinte_unic_sustinator_plecat") or
                d.get("parinte_unic_sustinator_plecat_tip") in ("Mama", "Tata", "Nespecificat")]
    for idx, d in enumerate(relevant, 1):
        mama = bool(d.get("mama_plecata"))
        tata = bool(d.get("tata_plecat"))
        single = "Tata" if tata and not mama else "Mama" if mama and not tata else ""
        unic_tip = d.get("parinte_unic_sustinator_plecat_tip", "")
        unic_plecat = (unic_tip not in ("", "Nu")) if unic_tip else bool(d.get("parinte_unic_sustinator_plecat"))
        domiciliu = address(d)
        locuieste = d.get("locuieste_cu", "Nespecificat")
        if locuieste not in ("", "Nespecificat"):
            domiciliu = f"{domiciliu} ({locuieste})" if domiciliu else f"({locuieste})"
        values = [idx, d.get("nume_complet", ""), d.get("cnp", ""),
                  address(d),
                  "Da" if d.get("revenit_strainatate_peste_un_an") else "Nu",
                  d.get("nume_tata", ""), d.get("nume_mama", ""),
                  domiciliu,
                  "Da" if mama and tata else "Nu",
                  unic_tip if unic_tip in ("Mama", "Tata") else ("Da" if unic_plecat else "Nu"),
                  single, d.get("ingrijitor_nume", ""), d.get("ingrijitor_telefon", "")]
        rowno = idx + 7
        for col, value in enumerate(values, 1):
            cell = ws.cell(rowno, col, value)
            cell.alignment = Alignment(vertical="top", wrap_text=True)
            cell.border = Border(left=edge, right=edge, top=edge, bottom=edge)
        ws.row_dimensions[rowno].height = 42
    ws.freeze_panes = "B8"
    ws.print_options.horizontalCentered = True
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A3
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.print_title_rows = "1:7"
    output = io.BytesIO()
    wb.save(output)
    return output.getvalue()


GESTIUNE_FILE = "gestiune_elevi.json"



def _validate_gestiune_data(data):
    if not isinstance(data, list) or not data:
        raise ValueError("Fișierul de gestiune este gol sau invalid.")

    for row in data:
        if not isinstance(row, dict) or not {"id", "rand_excel", "matricol", "pin"}.issubset(row):
            raise ValueError("Structură invalidă în fișierul de gestiune.")


@_timed_catalog_call("student_registry_sync")
def sync_gestiune_from_private_repo():
    token = os.environ.get("GITHUB_TOKEN") or ""

    try:
        if hasattr(st, "secrets") and "GITHUB_TOKEN" in st.secrets:
            token = token or str(st.secrets["GITHUB_TOKEN"])
    except Exception:
        pass

    if not token:
        print("[student-sync] failed: missing GitHub token", flush=True)
        return False

    url = (
        "https://api.github.com/repos/"
        "profudeconta-sketch/catalog-online-date-private/"
        f"contents/{GESTIUNE_FILE}?ref=main"
    )

    headers = {
        "User-Agent": "StreamlitApp",
        "Cache-Control": "no-cache",
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.v3+json",
    }

    temp_file = GESTIUNE_FILE + ".download.tmp"

    try:
        req = urllib.request.Request(url, headers=headers)

        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status != 200:
                print(f"[student-sync] failed: HTTP {resp.status}", flush=True)
                return False

            payload = json.loads(resp.read().decode("utf-8"))

        content_b64 = payload.get("content", "")

        if not content_b64:
            print("[student-sync] failed: empty GitHub content", flush=True)
            return False

        content = base64.b64decode(content_b64)

        with open(temp_file, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())

        with open(temp_file, "r", encoding="utf-8") as f:
            downloaded_data = json.load(f)

        _validate_gestiune_data(downloaded_data)

        if os.path.exists(GESTIUNE_FILE):
            shutil.copy2(
                GESTIUNE_FILE,
                GESTIUNE_FILE + ".bak"
            )

        os.replace(temp_file, GESTIUNE_FILE)
        return True

    except Exception as exc:
        if isinstance(exc, urllib.error.HTTPError):
            remaining = exc.headers.get("X-RateLimit-Remaining", "unknown")
            limit = exc.headers.get("X-RateLimit-Limit", "unknown")
            retry_after = exc.headers.get("Retry-After", "unknown")
            category = "primary rate limit" if remaining == "0" else "access restriction or secondary rate limit"
            reason = (
                f"HTTP {exc.code}; category={category}; "
                f"rate_remaining={remaining}; rate_limit={limit}; "
                f"retry_after={retry_after}"
            )
        elif isinstance(exc, urllib.error.URLError):
            reason = "network connection error"
        elif isinstance(exc, (ValueError, KeyError, TypeError)):
            reason = "JSON or registry validation error"
        elif isinstance(exc, (OSError, TimeoutError)):
            reason = "local file or network timeout error"
        else:
            reason = type(exc).__name__
        print(f"[student-sync] failed: {reason}", flush=True)
        try:
            if os.path.exists(temp_file):
                os.remove(temp_file)
        except Exception:
            pass

        return False


def sync_conduct_registry_from_private_repo():
    filename = "registru_purtare_2026_2027.json"
    token = os.environ.get("GITHUB_TOKEN") or ""
    try:
        if hasattr(st, "secrets") and "GITHUB_TOKEN" in st.secrets:
            token = token or str(st.secrets["GITHUB_TOKEN"])
    except Exception:
        pass
    if not token:
        return False
    url = (
        "https://api.github.com/repos/profudeconta-sketch/"
        f"catalog-online-date-private/contents/{filename}?ref=main"
    )
    try:
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github.v3+json",
                "User-Agent": "StreamlitApp",
                "Cache-Control": "no-cache",
            },
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        content = base64.b64decode(payload.get("content", ""))
        if not content:
            return False
        temp = filename + ".download.tmp"
        with open(temp, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        with open(temp, "r", encoding="utf-8") as handle:
            candidate = json.load(handle)
        if (
            candidate.get("schema_version") != 1
            or candidate.get("school_year") != "2026-2027"
            or not isinstance(candidate.get("grades"), list)
        ):
            raise ValueError("Registru purtare invalid.")
        if os.path.exists(filename):
            shutil.copy2(filename, filename + ".bak")
        os.replace(temp, filename)
        return True
    except Exception:
        try:
            if os.path.exists(filename + ".download.tmp"):
                os.remove(filename + ".download.tmp")
        except Exception:
            pass
        return False


def load_gestiune_data():
    verified = st.session_state.get("_student_registry_verified")
    fresh = False
    if isinstance(verified, dict) and time.monotonic() - verified.get("at", 0) < 3600:
        try:
            with open(GESTIUNE_FILE, "rb") as f:
                raw = f.read()
            fresh = hashlib.sha256(raw).hexdigest() == verified.get("digest")
            if fresh:
                _validate_gestiune_data(json.loads(raw.decode("utf-8")))
        except (OSError, ValueError, UnicodeError, TypeError):
            fresh = False
    if not fresh and not sync_gestiune_from_private_repo():
        # Read-only fallback for this session: only bytes previously verified
        # against the private repository may be reused. Never trust an
        # unverified local file after restart or after local modifications.
        fallback_ok = False
        if isinstance(verified, dict) and verified.get("digest"):
            try:
                with open(GESTIUNE_FILE, "rb") as f:
                    fallback_raw = f.read()
                if hashlib.sha256(fallback_raw).hexdigest() == verified["digest"]:
                    _validate_gestiune_data(json.loads(fallback_raw.decode("utf-8")))
                    fallback_ok = True
            except (OSError, ValueError, UnicodeError, TypeError):
                pass
        if fallback_ok:
            fresh = True
            st.warning(
                "GitHub nu răspunde la sincronizarea registrului elevilor. "
                "Se utilizează copia validată anterior în această sesiune. "
                "Modificările datelor elevilor necesită reconectare."
            )
        else:
            st.error(
                "Datele elevilor nu au putut fi sincronizate și validate din sursa privată. "
                "Aplicația a fost oprită pentru protejarea integrității datelor."
            )
            st.stop()

    if os.path.exists(GESTIUNE_FILE):
        try:
            with open(
                GESTIUNE_FILE,
                "r",
                encoding="utf-8"
            ) as f:
                data = json.load(f)

            _validate_gestiune_data(data)
            if not fresh:
                with open(GESTIUNE_FILE, "rb") as f:
                    digest = hashlib.sha256(f.read()).hexdigest()
                st.session_state["_student_registry_verified"] = {"digest": digest, "at": time.monotonic()}
            return data

        except Exception:
            pass

    st.error(
        "Datele elevilor nu au putut fi încărcate din sursa privată. "
        "Aplicația a fost oprită pentru protejarea integrității datelor."
    )
    st.stop()

def save_gestiune_data(data):    
    temp_file = GESTIUNE_FILE + ".tmp"
    backup_file = GESTIUNE_FILE + ".bak"
    try:
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        with open(temp_file, "r", encoding="utf-8") as f:
            if json.load(f) != data:
                raise ValueError("Verificarea fișierului temporar a eșuat.")
        if os.path.exists(GESTIUNE_FILE):
            shutil.copy2(GESTIUNE_FILE, backup_file)
        os.replace(temp_file, GESTIUNE_FILE)
        st.session_state.pop("_student_registry_verified", None)
        if not push_to_github(GESTIUNE_FILE):
            st.warning("Datele au fost salvate local, dar sincronizarea GitHub nu a fost confirmată.")
            return False
        return True
    except Exception as ex:
        try:
            if os.path.exists(temp_file):
                os.remove(temp_file)
        except Exception:
            pass
        st.error(f"Eroare la salvarea datelor elevilor: {ex}")
        return False

def _parent_phones_for_rm(student_rm_pg):
    target=str(student_rm_pg or "").strip().casefold()
    phones=[]
    for row in load_gestiune_data():
        if str(row.get("matricol","")).strip().casefold()!=target:
            continue
        for field in ("telefon_mama","telefon_tata"):
            value=str(row.get(field,"")).strip()
            if value:
                try: phones.append(normalize_ro_phone(value))
                except ValueError: pass
        break
    return list(dict.fromkeys(phones))

def _parent_whatsapp_links(student_rm_pg, message):
    """Construiește linkuri WhatsApp gratuite; nu trimite automat și nu confirmă livrarea."""
    links=[]
    for phone in _parent_phones_for_rm(student_rm_pg):
        try:
            links.append(whatsapp_link(phone,message))
        except ValueError:
            pass
    return list(dict.fromkeys(links))

def _register_parent_alert(student_rm_pg, **kwargs):
    """Înregistrează notificarea internă; WhatsApp rămâne doar opțiune manuală gratuită."""
    try:
        event,created=ensure_notification(recipient=RECIPIENT_PARENT,**kwargs)
        links=_parent_whatsapp_links(student_rm_pg,event.get("message") or "Catalog Online: aveți o actualizare nouă în Portalul Părinților.")
        return event,created,links
    except (DocumentStorageError,ValueError):
        return None,False,[]

def get_current_elevi_and_pins():
    g_data = load_gestiune_data()
    elevi_list = []
    pins_list = []
    for d in g_data:
        nume_full = d.get("nume_complet", f"{d.get('nume','')} {d.get('initiala','')} {d.get('prenume','')}".strip())
        nume_full = " ".join(nume_full.split())
        pin_str = str(d.get("pin", "1234"))
        elevi_list.append((
            d["id"],
            nume_full,
            d["rand_excel"],
            d["matricol"],
            pin_str
        ))
        pins_list.append(pin_str)
    return elevi_list, pins_list

def resolve_student_row(wb, elev_info):
    """Identifică sigur rândul elevului în catalogul v15 și validează identitatea între foi."""
    required_sheets = ("Cultură Generală", "Module Tehnologice", "Absențe & Purtare", "Centralizator Medii")
    for sheet_name in required_sheets:
        if sheet_name not in wb.sheetnames:
            raise RuntimeError(f"Lipsește foaia obligatorie: {sheet_name}")

    expected_key = str(elev_info[3]).strip()
    if not expected_key:
        raise RuntimeError("Elevul selectat nu are identificator de catalog valid.")

    resolved_rows = []
    for sheet_name in required_sheets:
        ws = wb[sheet_name]
        matches = []
        for row in range(9, ws.max_row + 1):
            actual_key = str(ws.cell(row=row, column=4).value or "").strip()
            if actual_key == expected_key:
                matches.append(row)
        if len(matches) != 1:
            raise RuntimeError(
                f"Identitatea elevului nu poate fi stabilită univoc în foaia {sheet_name}. "
                "Operația a fost oprită fără salvare."
            )
        resolved_rows.append(matches[0])

    if len(set(resolved_rows)) != 1:
        raise RuntimeError(
            "Identitatea elevului nu corespunde pe același rând în toate foile catalogului. "
            "Operația a fost oprită fără salvare."
        )
    return resolved_rows[0]

def validate_student_identity_consistency(wb, gest_data):
    """Validează corespondența Nume / NR. MATR. / RM/PG între JSON și catalogul v15."""
    sheets = ("Cultură Generală", "Module Tehnologice", "Absențe & Purtare", "Centralizator Medii")
    for sheet_name in sheets:
        if sheet_name not in wb.sheetnames:
            raise RuntimeError(f"Lipsește foaia obligatorie: {sheet_name}")

    seen_nr = set()
    seen_rm = set()
    for d in gest_data:
        expected_name = " ".join(str(d.get("nume_complet", "")).split())
        expected_nr = str(d.get("rand_excel", "")).strip()
        expected_rm = str(d.get("matricol", "")).strip()
        if not expected_name or not expected_nr or not expected_rm:
            raise RuntimeError("Există un elev cu identitate structurală incompletă.")
        if expected_nr in seen_nr or expected_rm.lower() in seen_rm:
            raise RuntimeError("NR. MATR. sau RM/PG nu este unic în datele elevilor.")
        seen_nr.add(expected_nr)
        seen_rm.add(expected_rm.lower())

        resolved_rows = []
        for sheet_name in sheets:
            ws = wb[sheet_name]
            matches = [
                row for row in range(9, ws.max_row + 1)
                if str(ws.cell(row=row, column=4).value or "").strip().lower() == expected_rm.lower()
            ]
            if len(matches) != 1:
                raise RuntimeError(f"RM/PG {expected_rm} nu este unic în {sheet_name}.")
            row = matches[0]
            actual_name = " ".join(str(ws.cell(row=row, column=2).value or "").split())
            actual_nr = str(ws.cell(row=row, column=3).value or "").strip()
            if actual_name != expected_name or actual_nr != expected_nr:
                raise RuntimeError(f"Identitatea cu RM/PG {expected_rm} diferă în {sheet_name}.")
            resolved_rows.append(row)
        if len(set(resolved_rows)) != 1:
            raise RuntimeError(f"RM/PG {expected_rm} nu este pe același rând în toate foile.")
    return True


def prepare_student_identity_edit(file_path, old_elev_info, new_name, new_nr_matr, new_rm_pg):
    """Pregătește local editarea identității elevului și păstrează backup-ul Excel."""
    backup_file = file_path + ".identity.bak"
    wb = None
    try:
        shutil.copy2(file_path, backup_file)
        wb = openpyxl.load_workbook(file_path)
        student_row = resolve_student_row(wb, old_elev_info)
        sheets = ("Cultură Generală", "Module Tehnologice", "Absențe & Purtare", "Centralizator Medii")

        new_name = " ".join(str(new_name).split())
        new_nr_matr = str(new_nr_matr).strip()
        new_rm_pg = str(new_rm_pg).strip()
        if not new_name or not new_nr_matr or not new_rm_pg:
            raise RuntimeError("Numele, NR. MATR. și RM/PG sunt obligatorii.")

        for sheet_name in sheets:
            ws = wb[sheet_name]
            for row in range(9, ws.max_row + 1):
                if row == student_row:
                    continue
                nr_value = str(ws.cell(row=row, column=3).value or "").strip()
                rm_value = str(ws.cell(row=row, column=4).value or "").strip()
                if nr_value == new_nr_matr:
                    raise RuntimeError("NR. MATR. este deja atribuit altui elev.")
                if rm_value.lower() == new_rm_pg.lower():
                    raise RuntimeError("RM/PG este deja atribuit altui elev.")

        for sheet_name in sheets:
            ws = wb[sheet_name]
            ws.cell(row=student_row, column=2).value = new_name
            ws.cell(row=student_row, column=3).value = new_nr_matr
            ws.cell(row=student_row, column=4).value = new_rm_pg

        wb.save(file_path)
        wb.close()
        wb = None
        _validate_excel_catalog(file_path)
        return backup_file
    except Exception:
        try:
            if wb is not None:
                wb.close()
        except Exception:
            pass
        if os.path.exists(backup_file):
            shutil.copy2(backup_file, file_path)
        raise



def prepare_student_addition(file_path, gest_data, new_name, new_nr_matr, new_rm_pg):
    """Pregătește local un rând nou de elev în catalogul v15, cu backup și validare fail-closed."""
    backup_file = file_path + ".student-add.bak"
    wb = None
    try:
        shutil.copy2(file_path, backup_file)
        wb = openpyxl.load_workbook(file_path)
        validate_student_identity_consistency(wb, gest_data)

        sheets = ("Cultură Generală", "Module Tehnologice", "Absențe & Purtare", "Centralizator Medii")
        new_name = " ".join(str(new_name).split())
        new_nr_matr = str(new_nr_matr).strip()
        new_rm_pg = str(new_rm_pg).strip()
        if not new_name or not new_nr_matr or not new_rm_pg:
            raise RuntimeError("Numele, NR. MATR. și RM/PG sunt obligatorii.")

        existing_rows = []
        for d in gest_data:
            elev_info = (
                d.get("id"),
                d.get("nume_complet", ""),
                d.get("rand_excel", ""),
                d.get("matricol", ""),
                str(d.get("pin", "")),
            )
            existing_rows.append(resolve_student_row(wb, elev_info))

        if not existing_rows:
            raise RuntimeError("Catalogul nu conține elevi existenți care să poată servi drept model.")
        if sorted(existing_rows) != list(range(9, 9 + len(existing_rows))):
            raise RuntimeError("Rândurile elevilor existenți nu sunt continue; adăugarea a fost blocată.")

        source_row = max(existing_rows)
        new_row = source_row + 1

        for sheet_name in sheets:
            ws = wb[sheet_name]
            for row in range(9, ws.max_row + 1):
                nr_value = str(ws.cell(row=row, column=3).value or "").strip()
                rm_value = str(ws.cell(row=row, column=4).value or "").strip()
                if nr_value == new_nr_matr:
                    raise RuntimeError(f"NR. MATR. este deja folosit în {sheet_name}.")
                if rm_value.lower() == new_rm_pg.lower():
                    raise RuntimeError(f"RM/PG este deja folosit în {sheet_name}.")

        # Foile de note și centralizatorul folosesc rândul imediat următor,
        # fără inserare globală și fără deplasarea elevilor existenți.
        for sheet_name in ("Cultură Generală", "Module Tehnologice", "Centralizator Medii"):
            ws = wb[sheet_name]
            if any(str(ws.cell(new_row, c).value or "").strip() for c in (2, 3, 4)):
                raise RuntimeError(f"Rândul {new_row} nu este liber în {sheet_name}.")

            ws.row_dimensions[new_row].height = ws.row_dimensions[source_row].height
            for col in range(1, ws.max_column + 1):
                src = ws.cell(source_row, col)
                dst = ws.cell(new_row, col)
                dst._style = copy.copy(src._style)
                if src.has_style:
                    dst.font = copy.copy(src.font)
                    dst.fill = copy.copy(src.fill)
                    dst.border = copy.copy(src.border)
                    dst.alignment = copy.copy(src.alignment)
                    dst.protection = copy.copy(src.protection)
                if isinstance(src.value, str) and src.value.startswith("="):
                    dst.value = Translator(src.value, origin=src.coordinate).translate_formula(dst.coordinate)
                else:
                    dst.value = None

            ws.cell(new_row, 1).value = len(existing_rows) + 1
            ws.cell(new_row, 2).value = new_name
            ws.cell(new_row, 3).value = new_nr_matr
            ws.cell(new_row, 4).value = new_rm_pg

        # În foaia de absențe, rândul următor este TOTAL ABSENȚE CLASĂ.
        ws = wb["Absențe & Purtare"]
        total_label = str(ws.cell(new_row, 1).value or "").strip().upper()
        if total_label != "TOTAL ABSENȚE CLASĂ":
            raise RuntimeError(
                f"Structura foii Absențe & Purtare este neașteptată la rândul {new_row}; "
                "adăugarea a fost blocată."
            )

        total_row = new_row + 1
        total_values = [ws.cell(new_row, c).value for c in range(1, ws.max_column + 1)]
        total_styles = [copy.copy(ws.cell(new_row, c)._style) for c in range(1, ws.max_column + 1)]
        total_height = ws.row_dimensions[new_row].height

        merge_to_move = None
        for merged in list(ws.merged_cells.ranges):
            if merged.min_row == new_row and merged.max_row == new_row and merged.min_col == 1 and merged.max_col == 4:
                merge_to_move = str(merged)
                break
        if merge_to_move:
            ws.unmerge_cells(merge_to_move)

        for c in range(1, ws.max_column + 1):
            dst = ws.cell(total_row, c)
            dst._style = total_styles[c - 1]
            dst.value = total_values[c - 1]
        ws.row_dimensions[total_row].height = total_height
        ws.merge_cells(start_row=total_row, start_column=1, end_row=total_row, end_column=4)
        ws.cell(total_row, 1).value = "TOTAL ABSENȚE CLASĂ"
        for c in (5, 6, 7):
            letter = get_column_letter(c)
            ws.cell(total_row, c).value = f"=SUM({letter}9:{letter}{new_row})"

        ws.row_dimensions[new_row].height = ws.row_dimensions[source_row].height
        for col in range(1, ws.max_column + 1):
            src = ws.cell(source_row, col)
            dst = ws.cell(new_row, col)
            dst._style = copy.copy(src._style)
            if isinstance(src.value, str) and src.value.startswith("="):
                dst.value = Translator(src.value, origin=src.coordinate).translate_formula(dst.coordinate)
            else:
                dst.value = None

        ws.cell(new_row, 1).value = len(existing_rows) + 1
        ws.cell(new_row, 2).value = new_name
        ws.cell(new_row, 3).value = new_nr_matr
        ws.cell(new_row, 4).value = new_rm_pg

        wb.save(file_path)
        wb.close()
        wb = None
        _validate_excel_catalog(file_path)
        return backup_file, new_row
    except Exception:
        try:
            if wb is not None:
                wb.close()
        except Exception:
            pass
        if os.path.exists(backup_file):
            shutil.copy2(backup_file, file_path)
        raise



def prepare_last_student_cancellation(file_path, gest_data, student_index):
    """Anulează local numai ultimul elev adăugat, dacă nu are activitate școlară."""
    backup_file = file_path + ".student-cancel.bak"
    wb = None
    try:
        if not gest_data or student_index != len(gest_data) - 1:
            raise RuntimeError("Poate fi anulată numai ultima înregistrare de elev.")
        student = gest_data[student_index]
        if str(student.get("status_scolar", "ACTIV")).upper() != "ACTIV":
            raise RuntimeError("Un elev transferat/retras nu poate fi șters; istoricul lui trebuie păstrat.")

        shutil.copy2(file_path, backup_file)
        wb = openpyxl.load_workbook(file_path, data_only=False)
        validate_student_identity_consistency(wb, gest_data)
        elev_info = (
            student.get("id"), student.get("nume_complet", ""), student.get("rand_excel", ""),
            student.get("matricol", ""), str(student.get("pin", ""))
        )
        row = resolve_student_row(wb, elev_info)
        if row != 8 + len(gest_data):
            raise RuntimeError("Elevul selectat nu este pe ultimul rând structural al catalogului.")

        # Note/absențe: formulele sunt structurale; orice valoare neidentitară introdusă manual blochează anularea.
        for sheet_name in ("Cultură Generală", "Module Tehnologice"):
            ws = wb[sheet_name]
            for col in range(5, ws.max_column + 1):
                value = ws.cell(row, col).value
                if value not in (None, "") and not (isinstance(value, str) and value.startswith("=")):
                    raise RuntimeError(f"Elevul are deja date școlare în {sheet_name}; anularea este interzisă.")

        ws_abs = wb["Absențe & Purtare"]
        for col in range(5, ws_abs.max_column + 1):
            value = ws_abs.cell(row, col).value
            if value not in (None, "") and not (isinstance(value, str) and value.startswith("=")):
                raise RuntimeError("Elevul are deja date în Absențe & Purtare; anularea este interzisă.")

        total_row = row + 1
        if str(ws_abs.cell(total_row, 1).value or "").strip().upper() != "TOTAL ABSENȚE CLASĂ":
            raise RuntimeError("Rândul TOTAL ABSENȚE CLASĂ nu este în poziția așteptată.")

        # Curăță ultimul rând din foile fără TOTAL; nu deplasează elevii existenți.
        for sheet_name in ("Cultură Generală", "Module Tehnologice", "Centralizator Medii"):
            ws = wb[sheet_name]
            for col in range(1, ws.max_column + 1):
                ws.cell(row, col).value = None

        # În Absențe, mută TOTAL înapoi pe rândul eliberat și curăță vechiul total.
        merge_total = None
        for merged in list(ws_abs.merged_cells.ranges):
            if merged.min_row == total_row and merged.max_row == total_row and merged.min_col == 1 and merged.max_col == 4:
                merge_total = str(merged)
                break
        if merge_total:
            ws_abs.unmerge_cells(merge_total)

        total_values = [ws_abs.cell(total_row, c).value for c in range(1, ws_abs.max_column + 1)]
        total_styles = [copy.copy(ws_abs.cell(total_row, c)._style) for c in range(1, ws_abs.max_column + 1)]
        for c in range(1, ws_abs.max_column + 1):
            ws_abs.cell(row, c)._style = total_styles[c - 1]
            ws_abs.cell(row, c).value = total_values[c - 1]
            ws_abs.cell(total_row, c).value = None
        ws_abs.merge_cells(start_row=row, start_column=1, end_row=row, end_column=4)
        ws_abs.cell(row, 1).value = "TOTAL ABSENȚE CLASĂ"
        previous_student_row = row - 1
        for c in (5, 6, 7):
            letter = get_column_letter(c)
            ws_abs.cell(row, c).value = f"=SUM({letter}9:{letter}{previous_student_row})"

        wb.save(file_path)
        wb.close()
        wb = None
        _validate_excel_catalog(file_path)
        return backup_file
    except Exception:
        try:
            if wb is not None:
                wb.close()
        except Exception:
            pass
        if os.path.exists(backup_file):
            shutil.copy2(backup_file, file_path)
        raise


def parse_cnp(cnp_str):
    cnp = str(cnp_str).strip()
    if len(cnp) == 13 and cnp.isdigit():
        s = int(cnp[0])
        yy = int(cnp[1:3])
        mm = int(cnp[3:5])
        dd = int(cnp[5:7])
        
        sex = "Băiat" if s in [1, 3, 5, 7] else "Fată" if s in [2, 4, 6, 8] else "N/A"
        
        year_prefix = 1900
        if s in [3, 4]: year_prefix = 1800
        elif s in [5, 6]: year_prefix = 2000
        
        birth_year = year_prefix + yy
        curr_year = datetime.datetime.now().year
        age = curr_year - birth_year
        
        return {
            "sex": sex,
            "age": age,
            "birth_date": f"{dd:02d}.{mm:02d}.{birth_year}"
        }
    return None

def get_student_sex(st_dict):
    info = parse_cnp(st_dict.get("cnp", ""))
    if info and info["sex"] != "N/A":
        return info["sex"]
    p = st_dict.get("prenume", "").upper()
    if p:
        p_first = p.split()[0]
        if p_first.endswith("A") and p_first not in ["LUCA", "HOREA", "HOMA", "MIRCEA", "COSTICA", "NICOLAE", "TOMA"]:
            return "Fată"
        return "Băiat"
    return "Băiat"

def get_student_age(st_dict):
    info = parse_cnp(st_dict.get("cnp", ""))
    if info:
        return info["age"]
    return 15

def generate_excel_bytes(rows_data, sheet_name="Raport"):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    
    if not rows_data:
        buffer = io.BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        return buffer.getvalue()
        
    headers = list(rows_data[0].keys())
    ws.append(headers)
    
    header_fill = PatternFill(start_color="1A365D", end_color="1A365D", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    
    for col_num in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_num)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        
    thin_border = Border(
        left=Side(style='thin', color='CBD5E0'),
        right=Side(style='thin', color='CBD5E0'),
        top=Side(style='thin', color='CBD5E0'),
        bottom=Side(style='thin', color='CBD5E0')
    )
    
    for row_idx, r_dict in enumerate(rows_data, start=2):
        row_vals = [r_dict.get(h, "") for h in headers]
        ws.append(row_vals)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.border = thin_border
            if isinstance(cell.value, (int, float)):
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")
                
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val_str = str(cell.value or "")
            if len(val_str) > max_len:
                max_len = len(val_str)
        ws.column_dimensions[col_letter].width = max(max_len + 3, 12)
        
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer.getvalue()

def parse_absence_month(abs_str):
    s = str(abs_str).strip()
    if not s:
        return None, False
    is_mot = False
    if s.endswith('m') or s.endswith('M'):
        is_mot = True
        s = s[:-1].strip()
        
    parts = s.replace('-', '.').replace('/', '.').split('.')
    if len(parts) >= 2:
        try:
            day = int(parts[0])
            m_val = int(parts[1])
            if 1 <= m_val <= 12:
                return m_val, is_mot
        except Exception:
            pass
    return None, is_mot

MONTH_DEFS = [
    (9, "Septembrie 2026"),
    (10, "Octombrie 2026"),
    (11, "Noiembrie 2026"),
    (12, "Decembrie 2026"),
    (1, "Ianuarie 2027"),
    (2, "Februarie 2027"),
    (3, "Martie 2027"),
    (4, "Aprilie 2027"),
    (5, "Mai 2027"),
    (6, "Iunie 2027")
]

def calculate_lunar_student_absences(file_path):
    student_rows = []
    if not os.path.exists(file_path):
        return student_rows
    try:
        wb = openpyxl.load_workbook(file_path, data_only=True)
        ws_cg = wb["Cultură Generală"]
        ws_th = wb["Module Tehnologice"]
        
        for idx, e in enumerate(ELEVI):
            s_row = resolve_student_row(wb, e)
            lunar_counts = {m_code: {'nem': 0, 'mot': 0, 'tot': 0} for m_code, _ in MONTH_DEFS}
            
            for _, col in DISCIPLINE_CG:
                for k in range(30):
                    av = ws_cg.cell(row=s_row, column=col + 21 + k).value
                    if av is not None and str(av).strip() != "":
                        m_code, is_m = parse_absence_month(av)
                        if m_code in lunar_counts:
                            if is_m: lunar_counts[m_code]['mot'] += 1
                            else: lunar_counts[m_code]['nem'] += 1
                            lunar_counts[m_code]['tot'] += 1
                            
            for _, col in MODULE_TH:
                for k in range(30):
                    av = ws_th.cell(row=s_row, column=col + 21 + k).value
                    if av is not None and str(av).strip() != "":
                        m_code, is_m = parse_absence_month(av)
                        if m_code in lunar_counts:
                            if is_m: lunar_counts[m_code]['mot'] += 1
                            else: lunar_counts[m_code]['nem'] += 1
                            lunar_counts[m_code]['tot'] += 1
                            
            row_dict = {
                "Nr.": idx + 1,
                "Nume și Prenume Elev": e[1],
                "Matricol": e[3]
            }
            tot_year_nem = 0
            tot_year_mot = 0
            for m_code, m_name in MONTH_DEFS:
                c = lunar_counts[m_code]
                row_dict[f"{m_name} - Nemotivate"] = c['nem']
                row_dict[f"{m_name} - Motivate"] = c['mot']
                row_dict[f"{m_name} - Total"] = c['tot']
                tot_year_nem += c['nem']
                tot_year_mot += c['mot']
                
            row_dict["TOTAL ANUAL - Nemotivate"] = tot_year_nem
            row_dict["TOTAL ANUAL - Motivate"] = tot_year_mot
            row_dict["TOTAL ANUAL GENERAL"] = tot_year_nem + tot_year_mot
            student_rows.append(row_dict)
            
        class_tot = {"Nr.": "", "Nume și Prenume Elev": "TOTAL GENERAL CLASĂ", "Matricol": "CLASĂ"}
        for k in student_rows[0].keys():
            if k not in ["Nr.", "Nume și Prenume Elev", "Matricol"]:
                class_tot[k] = sum(r[k] for r in student_rows)
        student_rows.append(class_tot)
        wb.close()
    except Exception:
        pass
    return student_rows

def calculate_lunar_subject_absences(file_path):
    sub_rows = []
    if not os.path.exists(file_path):
        return sub_rows
    try:
        wb = openpyxl.load_workbook(file_path, data_only=True)
        ws_cg = wb["Cultură Generală"]
        ws_th = wb["Module Tehnologice"]
        
        for cat_name, ws, sub_list in [("Cultură Generală", ws_cg, DISCIPLINE_CG), ("Module Tehnologice", ws_th, MODULE_TH)]:
            for s_name, col in sub_list:
                lunar_counts = {m_code: {'nem': 0, 'mot': 0, 'tot': 0} for m_code, _ in MONTH_DEFS}
                for idx, e in enumerate(ELEVI):
                    s_row = resolve_student_row(wb, e)
                    for k in range(30):
                        av = ws.cell(row=s_row, column=col + 21 + k).value
                        if av is not None and str(av).strip() != "":
                            m_code, is_m = parse_absence_month(av)
                            if m_code in lunar_counts:
                                if is_m: lunar_counts[m_code]['mot'] += 1
                                else: lunar_counts[m_code]['nem'] += 1
                                lunar_counts[m_code]['tot'] += 1
                                
                row_dict = {
                    "Categorie": cat_name,
                    "Disciplină / Modul": s_name
                }
                tot_year_nem = 0
                tot_year_mot = 0
                for m_code, m_name in MONTH_DEFS:
                    c = lunar_counts[m_code]
                    row_dict[f"{m_name} - Nemotivate Clasă"] = c['nem']
                    row_dict[f"{m_name} - Motivate Clasă"] = c['mot']
                    row_dict[f"{m_name} - Total Clasă"] = c['tot']
                    tot_year_nem += c['nem']
                    tot_year_mot += c['mot']
                    
                row_dict["TOTAL ANUAL - Nemotivate Clasă"] = tot_year_nem
                row_dict["TOTAL ANUAL - Motivate Clasă"] = tot_year_mot
                row_dict["TOTAL ANUAL GENERAL CLASĂ"] = tot_year_nem + tot_year_mot
                sub_rows.append(row_dict)
                
        # Subtotal informativ pentru modulele M1-M6, fara dublare in totalul clasei.
        module_rows = [row for row in sub_rows if row["Categorie"] == "Module Tehnologice"]
        if len(module_rows) == len(MODULE_TH):
            tech_tot = {
                "Categorie": "Module Tehnologice",
                "Disciplină / Modul": "TOTAL ABSENȚE DISCIPLINE TEHNOLOGICE",
            }
            for key in module_rows[0]:
                if key not in ("Categorie", "Disciplină / Modul"):
                    tech_tot[key] = sum(row[key] for row in module_rows)
            sub_rows.append(tech_tot)

        class_tot = {"Categorie": "TOTAL CLASĂ", "Disciplină / Modul": "TOTAL GENERAL CLASĂ"}
        for k in sub_rows[0].keys():
            if k not in ["Categorie", "Disciplină / Modul"]:
                class_tot[k] = sum(r[k] for r in sub_rows if r["Disciplină / Modul"] != "TOTAL ABSENȚE DISCIPLINE TEHNOLOGICE")
        sub_rows.append(class_tot)
        wb.close()
    except Exception:
        pass
    return sub_rows

def generate_excel_registru_elevi(gest_data):
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Registru Date Elevi"
    
    headers = [
        "Nr.", "Nume Completi Elev", "Nume", "Inițiala Tatălui", "Prenume", "Matricol", "CNP",
        "Telefon Elev", "Localitate", "Județ", "Stradă", "Nr. Stradă", "Bloc", "Apt.",
        "Nume Mamă", "Telefon Mamă", "Mamă Plecată", "Țară Mamă",
        "Nume Tată", "Telefon Tată", "Tată Plecat", "Țară Tată",
        "Naționalitate", "Etnie", "CES", "Orfan", "Plasament", "Bursă Medicală", "Bursă Venit"
    ]
    ws.append(headers)
    
    header_fill = PatternFill(start_color="1A365D", end_color="1A365D", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    
    for col_num in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_num)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")
        
    thin_border = Border(
        left=Side(style='thin', color='CBD5E0'),
        right=Side(style='thin', color='CBD5E0'),
        top=Side(style='thin', color='CBD5E0'),
        bottom=Side(style='thin', color='CBD5E0')
    )
    
    for idx, d in enumerate(gest_data, start=1):
        nume_full = d.get("nume_complet", f"{d.get('nume','')} {d.get('initiala','')} {d.get('prenume','')}".strip())
        row_vals = [
            idx,
            nume_full,
            d.get("nume", ""),
            d.get("initiala", ""),
            d.get("prenume", ""),
            d.get("matricol", ""),
            f"'{d.get('cnp','')}" if d.get('cnp') else "",
            d.get("telefon", ""),
            d.get("localitate", ""),
            d.get("judet", ""),
            d.get("strada", ""),
            d.get("numar_strada", ""),
            d.get("bloc", ""),
            d.get("apartament", ""),
            d.get("nume_mama", ""),
            d.get("telefon_mama", ""),
            "DA" if d.get("mama_plecata") else "NU",
            d.get("tara_mama", ""),
            d.get("nume_tata", ""),
            d.get("telefon_tata", ""),
            "DA" if d.get("tata_plecat") else "NU",
            d.get("tara_tata", ""),
            d.get("nationalitate", ""),
            d.get("etnie", ""),
            "DA" if d.get("ces") else "NU",
            "DA" if d.get("orfan") else "NU",
            "DA" if d.get("plasament") else "NU",
            "DA" if d.get("bursa_medicala") else "NU",
            "DA" if d.get("bursa_venit") else "NU"
        ]
        ws.append(row_vals)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=idx + 1, column=col_idx)
            cell.border = thin_border
            cell.alignment = Alignment(horizontal="left", vertical="center")
            
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val_str = str(cell.value or "")
            if len(val_str) > max_len: max_len = len(val_str)
        ws.column_dimensions[col_letter].width = max(max_len + 3, 10)
        
    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)
    return buffer.getvalue()

def generate_excel_statistica_clasa(gest_data):
    """Model ISJ Cluj 2026-2027: un singur A4 landscape; date exclusiv read-only."""
    from isj_cluj_statistica_excel import build_isj_statistica_clasa
    return build_isj_statistica_clasa(gest_data)


st.set_page_config(
    page_title="Catalog Școlar Online IX TH",
    page_icon="🏫",
    layout="wide"
)

# --- SINCRONIZARE AUTOMATĂ PE GITHUB VIA API ---
@_timed_catalog_call("github_write")
@_timed_catalog_call("github_push")
def push_to_github(file_path):
    token = os.environ.get("GITHUB_TOKEN") or ""
    try:
        if hasattr(st, "secrets") and "GITHUB_TOKEN" in st.secrets:
            token = token or st.secrets["GITHUB_TOKEN"]
    except Exception:
        pass
    if not token:
        return False
    try:
        filename = os.path.basename(file_path)
        repo = (
             "profudeconta-sketch/catalog-online-date-private"
              if filename in {
                 GESTIUNE_FILE,
                 "catalog_scolar_clasa_IX_TH_Turda-v15.xlsx",
                 "registru_purtare_2026_2027.json"
              }
              else "profudeconta-sketch/catalog-online"
        )
        url = f"https://api.github.com/repos/{repo}/contents/{filename}"
        
        req_get = urllib.request.Request(
            url, 
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github.v3+json",
                "User-Agent": "StreamlitApp"
            }
        )
        sha = None
        try:
            with urllib.request.urlopen(req_get, timeout=5) as resp:
                data = json.loads(resp.read().decode('utf-8'))
                sha = data.get('sha')
        except Exception:
            pass

        with open(file_path, "rb") as f:
            content_b64 = base64.b64encode(f.read()).decode('utf-8')

        payload = {
            "message": f"Update automat catalog: {datetime.datetime.now().strftime('%d.%m.%Y %H:%M')}",
            "content": content_b64
        }
        if sha:
            payload["sha"] = sha

        req_put = urllib.request.Request(
            url,
            data=json.dumps(payload).encode('utf-8'),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/vnd.github.v3+json",
                "User-Agent": "StreamlitApp"
            },
            method="PUT"
        )
        with urllib.request.urlopen(req_put, timeout=5) as resp:
            if 200 <= resp.status <= 299:
                st.toast("☁️ Modificările s-au sincronizat automat pe GitHub!")
                return True
    except Exception as ex:
        st.warning(f"Sincronizarea GitHub nu a fost confirmată: {ex}")
    return False

# --- CONFIGURARE FONT UNICODE PENTRU DIACRITICE (PDF) ---
def get_pdf_font():
    font_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-Regular.ttf"
    ]
    font_bold_paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/usr/share/fonts/truetype/roboto/unhinted/RobotoTTF/Roboto-Bold.ttf"
    ]
    
    font_name = "Helvetica"
    font_bold_name = "Helvetica-Bold"
    
    for fp in font_paths:
        if os.path.exists(fp):
            try:
                pdfmetrics.registerFont(TTFont("CustomUnicode", fp))
                font_name = "CustomUnicode"
                break
            except Exception:
                pass
                
    for fbp in font_bold_paths:
        if os.path.exists(fbp):
            try:
                pdfmetrics.registerFont(TTFont("CustomUnicodeBold", fbp))
                font_bold_name = "CustomUnicodeBold"
                break
            except Exception:
                pass
                
    return font_name, font_bold_name

PDF_FONT, PDF_FONT_BOLD = get_pdf_font()

def safe_str(val):
    if val is None:
        return ""
    return str(val).strip()

def safe_float_str(val):
    if val is None or val == "":
        return "-"
    try:
        return f"{float(val):.2f}"
    except Exception:
        return str(val)

def clean_pdf_text(text):
    if PDF_FONT == "Helvetica":
        rep = {'ă':'a', 'Ă':'A', 'â':'a', 'Â':'A', 'î':'i', 'Î':'I', 'ș':'s', 'Ș':'S', 'ț':'t', 'Ț':'T'}
        for k, v in rep.items():
            text = text.replace(k, v)
    return text

def render_copyright_footer():
    st.markdown("---")
    st.markdown(
        """
        <div style="text-align: center; color: #4A5568; font-size: 0.83rem; line-height: 1.6; padding: 16px 12px; background-color: #F7FAFC; border-radius: 8px; border: 1px solid #E2E8F0; margin-top: 25px; margin-bottom: 10px;">
            <div style="font-size: 0.95rem; font-weight: bold; color: #1A365D; margin-bottom: 4px;">
                © Software Creat și Deținut de Prof. Ec. Gherman Octavian-Theodor
            </div>
            <div>
                Acest program este protejat de legea privind drepturile de autor (Legea nr. 8/1996) și legislația internațională aplicabilă.<br/>
                Orice descărcare, multiplicare, distribuire sau utilizare neautorizată se pedepsește conform legii.<br/>
                <span style="color: #C53030; font-weight: bold;">🚫 ESTE STRICT INTERZISĂ COMERCIALIZAREA ACESTUI PRODUS!</span><br/>
                Acest produs se utilizează în mod gratuit exclusiv de către persoanele cărora autorul le conferă în mod explicit acest drept.
            </div>
        </div>
        """,
        unsafe_allow_html=True
    )

def render_sidebar_copyright():
    st.sidebar.divider()
    st.sidebar.markdown(
        """
        <div style='font-size: 0.78rem; color: #718096; line-height: 1.4;'>
            <b>© Prof. Ec. Gherman Octavian-Theodor</b><br/>
            Drepturi de autor rezervate.<br/>
            <span style='color: #E53E3E; font-weight: bold;'>Comercializarea interzisă.</span><br/>
            Utilizare gratuită doar cu acordul autorului.
        </div>
        """,
        unsafe_allow_html=True
    )

# AUTENTIFICARE PROFESORI
def get_required_secret(name):
    value = os.environ.get(name, "")
    try:
        if hasattr(st, "secrets") and name in st.secrets:
            value = value or str(st.secrets[name])
    except Exception:
        pass
    if not value:
        st.error(f"Configurare lipsă: secretul {name} nu este definit în Streamlit Secrets.")
        st.stop()
    return value

PAROLA_PROFESORI = get_required_secret("PAROLA_PROFESORI")

if "authenticated" not in st.session_state:
    st.session_state["authenticated"] = False

if not st.session_state["authenticated"]:
    st.title("🔒 Conectare Catalog Profesori")
    st.caption("Colegiul 'Emil Negruțiu' Turda — Clasa a IX-a TH")
    
    with st.form("login_form"):
        pwd_input = st.text_input("🔑 Introduceți Parola de Acces Profesori:", type="password")
        submit_btn = st.form_submit_button("🔓 Conectare", type="primary", use_container_width=True)
        if submit_btn:
            if pwd_input == PAROLA_PROFESORI:
                st.session_state["authenticated"] = True
                st.success("✅ Autentificare reușită!")
                st.rerun()
            else:
                st.error("❌ Parolă incorectă! Vă rugăm să încercați din nou.")
    
    render_copyright_footer()
    st.stop()


# Lista celor 32 de elevi (ID, Nume, RM/PG, Nr. Matr., PIN)


ELEVI, PINS = get_current_elevi_and_pins()

DISCIPLINE_CG = [
    ("Limba și literatura română", 8),
    ("Limba engleză (L1)", 61),
    ("Limba franceză (L2)", 114),
    ("Matematică", 167),
    ("Fizică", 220),
    ("Chimie", 273),
    ("Biologie", 326),
    ("Istorie", 379),
    ("Geografie", 432),
    ("Logică, argumentare și comunicare", 485),
    ("Informatică / TIC", 538),
    ("Educație fizică", 591),
    ("Religie", 644),
    ("Arte vizuale și educație plastică", 697)
]

MODULE_TH = [
    ("M1: Bazele contabilității", 8),
    ("M2: Etică și comunicare", 61),
    ("M3: Structuri de primire turistică", 114),
    ("M4: Procese și calitate în HoReCa", 167),
    ("M5: CDEOȘ (IP) - Instruire Practică", 220),
    ("M6: Curriculum de aprofundare și inserție profesională", 273)
]

# --- RECALCULARE ȘI SCRIERE ÎN EXCEL (PENTRU PERSISTENȚĂ STRUCTURATĂ) ---
@_timed_catalog_call("excel_recalculation")
def update_excel_computed_values(file_path, workbook=None):
    if not os.path.exists(file_path):
        return
    wb = workbook
    owns_workbook = workbook is None
    try:
        if owns_workbook:
            wb = openpyxl.load_workbook(file_path)
        ws_cg = wb['Cultură Generală']
        ws_th = wb['Module Tehnologice']
        ws_abs = wb['Absențe & Purtare']
        ws_cent = wb['Centralizator Medii']
        
        student_stats = []
        
        for idx, e in enumerate(ELEVI):
            s_row = resolve_student_row(wb, e)
            cg_avgs = []
            cg_tot_nem = 0
            cg_tot_mot = 0
            
            for _, col in DISCIPLINE_CG:
                notes = []
                for k in range(10):
                    v = ws_cg.cell(row=s_row, column=col + k*2).value
                    if v is not None and str(v).strip() != '':
                        try: notes.append(float(v))
                        except Exception: pass
                if notes:
                    s_avg = round(sum(notes)/len(notes), 2)
                    ws_cg.cell(row=s_row, column=col+20).value = s_avg
                    cg_avgs.append(s_avg)
                else:
                    ws_cg.cell(row=s_row, column=col+20).value = None
                    
                for k in range(30):
                    av = ws_cg.cell(row=s_row, column=col + 21 + k).value
                    if av is not None and str(av).strip() != '':
                        s = str(av).strip()
                        if s.endswith('m') or s.endswith('M'): cg_tot_mot += 1
                        else: cg_tot_nem += 1
                        
            mcg = round(sum(cg_avgs)/len(cg_avgs), 2) if cg_avgs else None
            ws_cg.cell(row=s_row, column=5).value = mcg
            ws_cg.cell(row=s_row, column=6).value = cg_tot_nem if cg_tot_nem > 0 else None
            ws_cg.cell(row=s_row, column=7).value = cg_tot_mot if cg_tot_mot > 0 else None

            th_avgs = []
            th_tot_nem = 0
            th_tot_mot = 0
            for _, col in MODULE_TH:
                notes = []
                for k in range(10):
                    v = ws_th.cell(row=s_row, column=col + k*2).value
                    if v is not None and str(v).strip() != '':
                        try: notes.append(float(v))
                        except Exception: pass
                if notes:
                    s_avg = round(sum(notes)/len(notes), 2)
                    ws_th.cell(row=s_row, column=col+20).value = s_avg
                    th_avgs.append(s_avg)
                else:
                    ws_th.cell(row=s_row, column=col+20).value = None
                    
                for k in range(30):
                    av = ws_th.cell(row=s_row, column=col + 21 + k).value
                    if av is not None and str(av).strip() != '':
                        s = str(av).strip()
                        if s.endswith('m') or s.endswith('M'): th_tot_mot += 1
                        else: th_tot_nem += 1

            mth = round(sum(th_avgs)/len(th_avgs), 2) if th_avgs else None
            ws_th.cell(row=s_row, column=5).value = mth
            ws_th.cell(row=s_row, column=6).value = th_tot_nem if th_tot_nem > 0 else None
            ws_th.cell(row=s_row, column=7).value = th_tot_mot if th_tot_mot > 0 else None

            tot_nem = cg_tot_nem + th_tot_nem
            tot_mot = cg_tot_mot + th_tot_mot
            tot_abs = tot_nem + tot_mot
            purtare = max(1, 10 - int(tot_nem / 20))

            ws_abs.cell(row=s_row, column=5).value = tot_nem if tot_nem > 0 else None
            ws_abs.cell(row=s_row, column=6).value = tot_mot if tot_mot > 0 else None
            ws_abs.cell(row=s_row, column=7).value = tot_abs if tot_abs > 0 else None
            ws_abs.cell(row=s_row, column=8).value = purtare

            if mcg is not None and mth is not None: mg = round((mcg + mth)/2.0, 2)
            elif mcg is not None: mg = mcg
            elif mth is not None: mg = mth
            else: mg = None

            ws_cent.cell(row=s_row, column=5).value = mcg
            ws_cent.cell(row=s_row, column=6).value = mth
            ws_cent.cell(row=s_row, column=7).value = mg
            ws_cent.cell(row=s_row, column=8).value = purtare
            ws_cent.cell(row=s_row, column=10).value = tot_abs if tot_abs > 0 else None

            statut = '-'
            if mcg is not None or mth is not None:
                if (mcg is None or mcg >= 5) and (mth is None or mth >= 5) and purtare >= 5:
                    statut = 'Promovat'
                else:
                    statut = 'Corigent / Repetent'
            ws_cent.cell(row=s_row, column=9).value = statut

            student_stats.append({
                'idx': idx,
                'row': s_row,
                'mg': mg,
                'tot_abs': tot_abs,
                'statut': statut,
                'purtare': purtare
            })

        valid_mgs = sorted([s['mg'] for s in student_stats if s['mg'] is not None], reverse=True)
        for s in student_stats:
            if s['mg'] is not None:
                rang = valid_mgs.index(s['mg']) + 1
                ws_cent.cell(row=s['row'], column=11).value = rang
                if rang == 1: premiu = 'Premiul I'
                elif rang == 2: premiu = 'Premiul II'
                elif rang == 3: premiu = 'Premiul III'
                elif rang <= 7: premiu = 'Mențiune'
                else: premiu = 'Membru'
                ws_cent.cell(row=s['row'], column=12).value = premiu
            else:
                ws_cent.cell(row=s['row'], column=11).value = None
                ws_cent.cell(row=s['row'], column=12).value = None

        wb.save(file_path)
        if owns_workbook:
            wb.close()
        return True
    except Exception as ex:
        if owns_workbook and wb is not None:
            try:
                wb.close()
            except Exception:
                pass
        st.error(f"Eroare la recalcularea valorilor din catalog: {ex}")
        return False

# --- CALCUL DINAMIC ÎN TIMP REAL PENTRU VIZUALIZĂRI ȘI RAPOARTE ---
def calculate_all_class_stats(file_path):
    students_data = []
    subject_totals = {}
    
    for cat_name, sub_list in [("Cultură Generală", DISCIPLINE_CG), ("Module Tehnologice", MODULE_TH)]:
        for s_name, _ in sub_list:
            subject_totals[(cat_name, s_name)] = {'nem': 0, 'mot': 0, 'tot': 0}
            
    if not os.path.exists(file_path):
        return students_data, subject_totals

    try:
        wb = openpyxl.load_workbook(file_path, data_only=True)
        ws_cg = wb["Cultură Generală"]
        ws_th = wb["Module Tehnologice"]
        
        for idx, e in enumerate(ELEVI):
            s_row = resolve_student_row(wb, e)
            cg_avgs = []
            tot_abs_nem = 0
            tot_abs_mot = 0
            student_subject_abs = {}
            
            for s_name, col in DISCIPLINE_CG:
                notes = []
                for k in range(10):
                    v = ws_cg.cell(row=s_row, column=col + k*2).value
                    if v is not None and str(v).strip() != "":
                        try: notes.append(float(v))
                        except Exception: pass
                if notes:
                    cg_avgs.append(round(sum(notes)/len(notes), 2))
                    
                sub_nem = 0
                sub_mot = 0
                for k in range(30):
                    av = ws_cg.cell(row=s_row, column=col + 21 + k).value
                    if av is not None and str(av).strip() != "":
                        s = str(av).strip()
                        if s.endswith('m') or s.endswith('M'): sub_mot += 1
                        else: sub_nem += 1
                        
                tot_abs_nem += sub_nem
                tot_abs_mot += sub_mot
                sub_tot = sub_nem + sub_mot
                student_subject_abs[s_name] = {'cat': "Cultură Generală", 'nem': sub_nem, 'mot': sub_mot, 'tot': sub_tot}
                
                subject_totals[("Cultură Generală", s_name)]['nem'] += sub_nem
                subject_totals[("Cultură Generală", s_name)]['mot'] += sub_mot
                subject_totals[("Cultură Generală", s_name)]['tot'] += sub_tot

            th_avgs = []
            for s_name, col in MODULE_TH:
                notes = []
                for k in range(10):
                    v = ws_th.cell(row=s_row, column=col + k*2).value
                    if v is not None and str(v).strip() != "":
                        try: notes.append(float(v))
                        except Exception: pass
                if notes:
                    th_avgs.append(round(sum(notes)/len(notes), 2))
                    
                sub_nem = 0
                sub_mot = 0
                for k in range(30):
                    av = ws_th.cell(row=s_row, column=col + 21 + k).value
                    if av is not None and str(av).strip() != "":
                        s = str(av).strip()
                        if s.endswith('m') or s.endswith('M'): sub_mot += 1
                        else: sub_nem += 1
                        
                tot_abs_nem += sub_nem
                tot_abs_mot += sub_mot
                sub_tot = sub_nem + sub_mot
                student_subject_abs[s_name] = {'cat': "Module Tehnologice", 'nem': sub_nem, 'mot': sub_mot, 'tot': sub_tot}
                
                subject_totals[("Module Tehnologice", s_name)]['nem'] += sub_nem
                subject_totals[("Module Tehnologice", s_name)]['mot'] += sub_mot
                subject_totals[("Module Tehnologice", s_name)]['tot'] += sub_tot

            mcg = round(sum(cg_avgs)/len(cg_avgs), 2) if cg_avgs else None
            mth = round(sum(th_avgs)/len(th_avgs), 2) if th_avgs else None
            
            if mcg is not None and mth is not None: mg = round((mcg + mth)/2.0, 2)
            elif mcg is not None: mg = mcg
            elif mth is not None: mg = mth
            else: mg = None
                
            tot_abs = tot_abs_nem + tot_abs_mot
            purtare = max(1, 10 - int(tot_abs_nem / 20))
            
            statut = "-"
            if mcg is not None or mth is not None:
                if (mcg is None or mcg >= 5) and (mth is None or mth >= 5) and purtare >= 5:
                    statut = "Promovat"
                else:
                    statut = "Corigent / Repetent"

            max_sub = "Nicio absență"
            max_sub_info = {'nem': 0, 'mot': 0, 'tot': 0}
            max_val = -1
            for s_name, s_info in student_subject_abs.items():
                if s_info['tot'] > max_val and s_info['tot'] > 0:
                    max_val = s_info['tot']
                    max_sub = s_name
                    max_sub_info = s_info

            students_data.append({
                'idx': idx,
                'nr': idx + 1,
                'nume': e[1],
                'rm_pg': e[2],
                'matr': e[3],
                'mcg': mcg,
                'mth': mth,
                'mg': mg,
                'purtare': purtare,
                'statut': statut,
                'tot_abs': tot_abs,
                'abs_nem': tot_abs_nem,
                'abs_mot': tot_abs_mot,
                'max_sub': max_sub,
                'max_sub_info': max_sub_info,
                'subject_abs': student_subject_abs
            })
            
        wb.close()
        
        valid_mgs = sorted([s['mg'] for s in students_data if s['mg'] is not None], reverse=True)
        for s in students_data:
            if s['mg'] is not None:
                rang = valid_mgs.index(s['mg']) + 1
                s['rang'] = str(rang)
                if rang == 1: s['premiu'] = "Premiul I"
                elif rang == 2: s['premiu'] = "Premiul II"
                elif rang == 3: s['premiu'] = "Premiul III"
                elif rang <= 7: s['premiu'] = "Mențiune"
                else: s['premiu'] = "Membru"
            else:
                s['rang'] = "-"
                s['premiu'] = "-"

        sorted_tot_abs = sorted([s['tot_abs'] for s in students_data], reverse=True)
        sorted_nem_abs = sorted([s['abs_nem'] for s in students_data], reverse=True)
        for s in students_data:
            s['abs_tot_rank'] = sorted_tot_abs.index(s['tot_abs']) + 1
            s['abs_nem_rank'] = sorted_nem_abs.index(s['abs_nem']) + 1

    except Exception:
        pass

    return students_data, subject_totals
def _validate_excel_catalog(path):
    required_sheets = {
        "Centralizator Medii",
        "Cultură Generală",
        "Module Tehnologice",
        "Absențe & Purtare",
    }

    wb = openpyxl.load_workbook(
        path,
        read_only=True,
        data_only=False
    )

    try:
        missing = required_sheets.difference(wb.sheetnames)

        if missing:
            raise ValueError(
                "Lipsesc foi obligatorii din catalog: "
                + ", ".join(sorted(missing))
            )
    finally:
        wb.close()


def sync_excel_from_private_repo():
    filename = "catalog_scolar_clasa_IX_TH_Turda-v15.xlsx"

    token = os.environ.get("GITHUB_TOKEN") or ""

    try:
        if hasattr(st, "secrets") and "GITHUB_TOKEN" in st.secrets:
            token = token or str(st.secrets["GITHUB_TOKEN"])
    except Exception:
        pass

    if not token:
        st.error(
            "GITHUB_TOKEN nu este disponibil pentru "
            "sincronizarea catalogului Excel."
        )
        return False

    url = (
        "https://api.github.com/repos/"
        "profudeconta-sketch/catalog-online-date-private/"
        f"contents/{filename}?ref=main"
    )

    headers = {
        "User-Agent": "StreamlitApp",
        "Cache-Control": "no-cache",
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.v3+json",
    }

    temp_file = filename + ".download.xlsx"
    etag = st.session_state.get("_catalog_etag")
    digest = st.session_state.get("_catalog_digest")
    local_ok = False
    if etag and digest and os.path.isfile(filename):
        with open(filename, "rb") as handle:
            local_ok = hashlib.sha256(handle.read()).hexdigest() == digest
        if local_ok:
            headers["If-None-Match"] = etag

    try:
        req = urllib.request.Request(url, headers=headers)

        try:
            response = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as err:
            if err.code == 304 and local_ok:
                err.close()
                return True
            raise
        with response as resp:
            remote_etag = resp.headers.get("ETag")
            if resp.status != 200:
                raise RuntimeError(
                    f"GitHub a răspuns cu status {resp.status}."
                )

            payload = json.loads(
                resp.read().decode("utf-8")
            )

        content_b64 = payload.get("content", "")

        if not content_b64:
            raise ValueError(
                "Repository-ul privat nu a returnat "
                "conținutul catalogului Excel."
            )

        content = base64.b64decode(content_b64)

        with open(temp_file, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())

        _validate_excel_catalog(temp_file)

        if os.path.exists(filename):
            shutil.copy2(
                filename,
                filename + ".bak"
            )

        os.replace(temp_file, filename)
        st.session_state["_catalog_etag"] = remote_etag
        st.session_state["_catalog_digest"] = hashlib.sha256(content).hexdigest()

        return True

    except Exception as ex:
        try:
            if os.path.exists(temp_file):
                os.remove(temp_file)
        except Exception:
            pass

        st.error(
            "Eroare la sincronizarea catalogului Excel "
            f"din repository-ul privat: {type(ex).__name__}: {ex}"
        )

        return False


if not _measure_catalog_operation("excel_sync", sync_excel_from_private_repo):
    st.error(
        "Catalogul Excel nu a putut fi sincronizat și validat din sursa privată. "
        "Aplicația a fost oprită pentru protejarea integrității datelor."
    )
    st.stop()

def find_excel_file():
    candidates = [
        "catalog_scolar_clasa_IX_TH_Turda-v15.xlsx",
        "CATALOG/catalog_scolar_clasa_IX_TH_Turda-v15.xlsx",
        "/workspace/artifacts/catalog_scolar_clasa_IX_TH_Turda-v15.xlsx",
        "/workspace/out/catalog_scolar_clasa_IX_TH_Turda-v15.xlsx"
    ]
    for c in candidates:
        if os.path.exists(c):
            return c
    return "catalog_scolar_clasa_IX_TH_Turda-v15.xlsx"

excel_path = find_excel_file()
selected_file = excel_path

st.title("🏫 Colegiul 'Emil Negruțiu' Turda — Catalog Școlar Online (IX TH Turism)")
st.caption("Sistem Informatizat de Gestionare Note, Absențe și Generare Documente Oficiale")

with st.sidebar:
    st.header("⚙️ Opțiuni Catalog")
    st.caption(f"📄 Fișier Excel Sursă: {os.path.basename(selected_file)}")
    st.info("💡 Fișierul se salvează automat la fiecare modificare.")
    
    if os.path.exists(selected_file):
        with open(selected_file, "rb") as f_ex:
            st.download_button(
                "📥 Descarcă Catalog Excel (.xlsx)",
                data=f_ex.read(),
                file_name="catalog_scolar_clasa_IX_TH_Turda-v15.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True
            )
            
    st.divider()
    if st.button("🚪 Deconectare (Logout)", use_container_width=True):
        st.session_state["authenticated"] = False
        for _pv_session_key in list(st.session_state):
            if str(_pv_session_key).startswith((
                "pv_conduct_file_", "pv_conduct_hash_", "pv_reason_",
                "pv_registration_", "pv_doc_", "pv_teacher_list_",
            )):
                st.session_state.pop(_pv_session_key, None)
        st.session_state.pop("nelutu_admin_verified", None)
        for _key in ("_teacher_inbox_cache", "_teacher_conduct_view_cache", "_student_profile_pdf_cache", "_inbox_leave_pdf", "_inbox_document_open", "_inbox_leave_open"):
            st.session_state.pop(_key, None)
        st.session_state.pop("parent_history_verified", None)
        st.session_state.pop("parent_history_rows", None)
        st.rerun()
        
    # Istoric autentificări părinți: doar dirigintele, citire fără efecte asupra catalogului.
    with st.expander("🔐 Istoric autentificări părinți"):
        import hmac as _history_hmac
        import requests as _history_requests

        def _history_secret(name):
            try:
                value = st.secrets.get(name, "")
                return str(value) if value else ""
            except Exception:
                return os.environ.get(name, "")

        _history_password = _history_secret("PARENT_PORTAL_TEACHER_PASSWORD")
        _history_api_key = _history_secret("PARENT_LOGIN_HISTORY_API_KEY")
        _history_url = _history_secret("PARENT_LOGIN_HISTORY_URL")
        if not all((_history_password, _history_api_key, _history_url)):
            st.info("Istoricul nu este configurat. Sunt necesare PARENT_PORTAL_TEACHER_PASSWORD, PARENT_LOGIN_HISTORY_API_KEY și PARENT_LOGIN_HISTORY_URL în Secrets.")
        else:
            if not st.session_state.get("parent_history_verified", False):
                with st.form("parent_history_login"):
                    _history_input = st.text_input("Parola dirigintelui", type="password")
                    _history_submit = st.form_submit_button("Deschide istoricul")
                if _history_submit:
                    if _history_hmac.compare_digest(_history_input, _history_password):
                        st.session_state["parent_history_verified"] = True
                        st.rerun()
                    else:
                        st.error("Parolă incorectă.")
            else:
                if st.button("Închide istoricul", key="parent_history_logout"):
                    st.session_state.pop("parent_history_verified", None)
                    st.session_state.pop("parent_history_rows", None)
                    st.rerun()
                if st.button("📋 Afișează / actualizează istoricul", key="parent_history_refresh"):
                    try:
                        if not _history_url.startswith("https://script.google.com/macros/s/"):
                            raise ValueError("Adresa serviciului de istoric nu este validă.")
                        _history_response = _history_requests.post(
                            _history_url,
                            json={"action": "history", "key": _history_api_key},
                            timeout=20,
                            allow_redirects=True,
                        )
                        _history_response.raise_for_status()
                        _history_data = _history_response.json()
                        if not isinstance(_history_data, dict) or _history_data.get("status") != "ok":
                            raise ValueError("Serviciul nu a confirmat citirea istoricului.")
                        _history_rows = _history_data.get("rows")
                        if not isinstance(_history_rows, list) or len(_history_rows) > 10000:
                            raise ValueError("Răspunsul istoricului este invalid sau prea mare.")
                        _history_clean = []
                        for _entry in _history_rows:
                            if not isinstance(_entry, dict):
                                raise ValueError("Înregistrare invalidă în istoric.")
                            _date = str(_entry.get("data_ora", ""))[:32]
                            _name = str(_entry.get("elev", ""))[:160]
                            _matr = str(_entry.get("matricol", ""))[:40]
                            if _date and _name:
                                _history_clean.append({"Data și ora": _date, "Elev": _name, "Nr. matricol": _matr})
                        st.session_state["parent_history_rows"] = _history_clean
                    except (ValueError, _history_requests.RequestException) as _history_error:
                        st.session_state.pop("parent_history_rows", None)
                        st.error("Istoricul nu a putut fi citit în siguranță. Verificați configurația și disponibilitatea serviciului.")
                if "parent_history_rows" in st.session_state:
                    _rows = st.session_state["parent_history_rows"]
                    st.caption(f"Înregistrări disponibile: {len(_rows)}. Afișare: cele mai recente primele.")
                    if _rows:
                        st.dataframe(_rows, use_container_width=True, hide_index=True)
                    else:
                        st.info("Nu există autentificări înregistrate.")

    # Administrare Neluțu: independentă de parola comună a profesorilor.
    with st.expander("🤠 Administrare Neluțu — administrator"):
        import hmac
        from nelutu_postgres_budget import PostgreSQLBudget

        def _nelutu_admin_secret(name):
            try:
                value = st.secrets.get(name, "")
                return value if isinstance(value, str) else ""
            except Exception:
                return ""

        _admin_password = _nelutu_admin_secret("NELUTU_ADMIN_PASSWORD")
        _neon_dsn = _nelutu_admin_secret("NELUTU_NEON_DSN")
        if not _admin_password or hmac.compare_digest(_admin_password, PAROLA_PROFESORI):
            st.warning("Monitorizarea necesită NELUTU_ADMIN_PASSWORD distinctă de parola profesorilor, configurată în Secrets.")
        else:
            if not st.session_state.get("nelutu_admin_verified", False):
                with st.form("nelutu_admin_auth"):
                    _admin_input = st.text_input("Parola administratorului Neluțu", type="password")
                    _admin_submit = st.form_submit_button("Accesează monitorizarea")
                if _admin_submit:
                    if hmac.compare_digest(_admin_input, _admin_password):
                        st.session_state["nelutu_admin_verified"] = True
                        st.rerun()
                    else:
                        st.error("Parolă incorectă.")
            if st.session_state.get("nelutu_admin_verified", False):
                if st.button("Închide accesul administrativ", key="nelutu_admin_logout"):
                    st.session_state["nelutu_admin_verified"] = False
                    st.rerun()
                st.caption("Contorul de rezervări Neon; nu reprezintă neapărat răspunsuri externe reușite.")
                if not _neon_dsn:
                    st.warning("Conexiunea NELUTU_NEON_DSN nu este configurată în această aplicație.")
                else:
                    _quota = PostgreSQLBudget(_neon_dsn).status()
                    if _quota is None:
                        st.warning("Contorul nu poate fi citit în siguranță. Date indisponibile.")
                    else:
                        st.metric("Consumate azi", _quota["used"])
                        st.metric("Rămase azi", _quota["remaining"])
                        st.progress(_quota["used"] / _quota["daily_limit"])
                        st.caption(
                            f'Limita zilnică: {_quota["daily_limit"]} | '
                            f'În minutul curent: {_quota["minute_used"]}/{_quota["minute_limit"]} | '
                            f'Zi de buget (Pacific): {_quota["budget_day"]}'
                        )
                        st.caption("Resetare: miezul nopții în America/Los_Angeles (09:00 sau 10:00 în România, după sezon).")
    render_sidebar_copyright()

if not os.path.exists(selected_file):
    st.warning(f"⚠️ Fișierul catalog '{selected_file}' nu a fost găsit în directorul curent.")

# Inbox global diriginte: un singur instantaneu verificat per 30 de secunde,
# cu actualizare explicită. Schimbarea elevului nu declanșează zeci de accesări GitHub.
try:
    if st.button("🔄 Actualizează Inbox diriginte", key="refresh_teacher_inbox"):
        st.session_state.pop("_teacher_inbox_cache", None)
    _inbox_snapshot = st.session_state.get("_teacher_inbox_cache")
    if not _inbox_snapshot or time.monotonic() - _inbox_snapshot["at"] > 30:
        reconcile_teacher_inbox()
        _teacher_notifications = list_notifications(recipient=RECIPIENT_TEACHER)
        _teacher_unread = list_notifications(recipient=RECIPIENT_TEACHER,unread_only=True)
        _inbox_snapshot = {
            "at": time.monotonic(),
            "notifications": _teacher_notifications,
            "unread": _teacher_unread,
        }
        st.session_state["_teacher_inbox_cache"] = _inbox_snapshot
    else:
        _teacher_notifications = _inbox_snapshot["notifications"]
        _teacher_unread = _inbox_snapshot["unread"]

    _student_name_by_key={normalize_student_key(e[3]): e[1] for e in ELEVI}
    # Registrul notificărilor păstrează cheia anonimă; operațiile de învoire
    # primesc RM/PG original și normalizează o singură dată în backend.
    _student_rm_pg_by_key={normalize_student_key(e[3]): e[3] for e in ELEVI}
    _inbox_panel = st.expander(
        f"🔔 Inbox diriginte — {len(_teacher_unread)} necitite",
        expanded=bool(_teacher_unread),
        key="teacher_inbox_expander",
        on_change="rerun",
    )
    if _inbox_panel.open:
        with _inbox_panel:
            _inbox_message = st.session_state.pop("_inbox_action_message", None)
            if _inbox_message:
                st.success(_inbox_message)
            if not _teacher_notifications:
                st.info("Nu există documente sau solicitări noi de la părinți.")
            for _n in _teacher_notifications[:100]:
                _name=_student_name_by_key.get(_n.get("student_key"),"Elev")
                if _n.get("superseded_at_utc"):
                    _status=f"↪ înlocuită de revizia {_n.get('superseded_by_revision','curentă')}"
                else:
                    _status="🆕 NECITIT" if not _n.get("read_at_utc") else "✓ văzut"
                st.markdown(f"**{_status} — {_n.get('title','Notificare')}**  \nElev: **{_name}**  \n{_n.get('message','')}")
                if _n.get("superseded_at_utc"):
                    st.caption("Această formă rămâne în istoric pentru trasabilitate. Consultați revizia curentă a solicitării.")
                    st.divider()
                    continue
                _source_type=_n.get("source_type")
                _source_id=_n.get("source_id")
                _student_key=_n.get("student_key")
                if _source_type=="DOCUMENT":
                    if st.button("📄 Deschide documentul", key=f"inbox_show_doc_{_n['id']}"):
                        st.session_state["_inbox_document_open"] = _n["id"]
                    if st.session_state.get("_inbox_document_open") == _n["id"]:
                        try:
                            _doc_record,_doc_content=read_registered_document_by_student_key(_student_key,_source_id)
                            if _doc_record.get("category") == "MOTIVARE_PARINTE":
                                _rm = _student_rm_pg_by_key.get(_student_key)
                                _excuse = get_parent_excuse_for_document(_rm, _source_id) if _rm else None
                                if _excuse and _excuse.get("status") == "ANULAT":
                                    st.warning("Cerere anulată. PDF-ul este păstrat doar pentru istoric.")
                                elif not _excuse or _excuse.get("status") != "TRANSMIS":
                                    st.warning("Înregistrarea motivării nu este confirmată. Verificați în Documente.")
                            _mime=_doc_record.get("mime_type") or "application/octet-stream"
                            _filename=_doc_record.get("original_filename") or f"document_{_source_id}"
                            if st.download_button(
                                "📥 Descarcă documentul verificat",
                                data=_doc_content,file_name=_filename,mime=_mime,
                                key=f"inbox_open_doc_{_n['id']}",
                            ):
                                mark_notification_read(_n["id"],RECIPIENT_TEACHER)
                                st.session_state.pop("_teacher_inbox_cache", None)
                                st.rerun()
                        except DocumentStorageError as _source_error:
                            st.error(f"Documentul sursă nu poate fi deschis în siguranță: {_source_error}")
                elif _source_type=="INVOIRE":
                    if st.button("📋 Deschide solicitarea de învoire", key=f"inbox_show_leave_{_n['id']}"):
                        st.session_state["_inbox_leave_open"] = _n["id"]
                        st.session_state.pop("_inbox_leave_pdf", None)
                    if st.session_state.get("_inbox_leave_open") == _n["id"]:
                        try:
                            _leave_registry,_=load_leave_pass_registry()
                            _leave_matches=[
                                item for item in _leave_registry.get("requests",[])
                                if str(item.get("id"))==str(_source_id)
                                and item.get("student_key")==str(_student_key)
                                and str(item.get("revision",1))==str(_n.get("source_revision") or 1)
                            ]
                            if len(_leave_matches)!=1:
                                raise DocumentStorageError("Solicitarea sursă nu există în revizia notificată.")
                            _leave=dict(_leave_matches[0])
                            _leave_rm_pg = _student_rm_pg_by_key.get(_student_key)
                            if not _leave_rm_pg or normalize_student_key(_leave_rm_pg) != _leave.get("student_key"):
                                raise DocumentStorageError(
                                    "Identitatea elevului din solicitare nu poate fi confirmată."
                                )
                            st.write(f"Data: {_leave.get('request_date','-')}")
                            st.write(f"Ora plecării: {_leave.get('departure_time','-')}")
                            st.write(f"Motiv: {_leave.get('reason_label','-')}")
                            st.write(f"Stare: {_leave.get('status','-')}")
                            if not _n.get("read_at_utc") and st.button(
                                "Confirmă vizualizarea solicitării",
                                key=f"inbox_open_leave_{_n['id']}",
                            ):
                                mark_notification_read(_n["id"],RECIPIENT_TEACHER)
                                st.session_state.pop("_teacher_inbox_cache", None)
                                st.rerun()

                            if _leave.get("status") == LEAVE_STATUS_PENDING:
                                _approve_col, _refuse_col = st.columns(2)
                                if _approve_col.button(
                                    "✅ Aprobă și generează biletul PDF", type="primary",
                                    key=f"inbox_approve_leave_{_n['id']}",
                                ):
                                    _result=approve_leave_request(
                                        student_rm_pg=_leave_rm_pg, request_id=_source_id,
                                        expected_revision=_leave["revision"],
                                    )
                                    if _result.get("status")==LEAVE_STATUS_APPROVED:
                                        st.session_state["_inbox_action_message"]="Învoirea a fost aprobată, iar biletul PDF a fost generat automat."
                                    else:
                                        st.session_state["_inbox_action_message"]="Ora solicitată a fost depășită. Învoirea nu a fost aprobată."
                                    st.session_state.pop("_teacher_inbox_cache", None)
                                    st.rerun()
                                if _refuse_col.button(
                                    "❌ Refuză învoirea", key=f"inbox_refuse_leave_{_n['id']}",
                                ):
                                    _result=refuse_leave_request(
                                        student_rm_pg=_leave_rm_pg, request_id=_source_id,
                                        expected_revision=_leave["revision"],
                                    )
                                    st.session_state["_inbox_action_message"]=(
                                        "Învoirea a expirat fără aprobare."
                                        if _result.get("status")==LEAVE_STATUS_EXPIRED
                                        else "Refuzul învoirii a fost înregistrat."
                                    )
                                    st.session_state.pop("_teacher_inbox_cache", None)
                                    st.rerun()
                            elif _leave.get("status") == LEAVE_STATUS_APPROVED:
                                st.success("Învoire aprobată — biletul de voie este disponibil.")
                                if st.button("📄 Pregătește descărcarea biletului", key=f"inbox_prepare_leave_{_n['id']}"):
                                    _, _leave_pdf=read_approved_leave_pass(_leave_rm_pg,_source_id)
                                    st.session_state["_inbox_leave_pdf"]={
                                        "id":_source_id,"revision":_leave["revision"],"data":_leave_pdf,
                                    }
                                _prepared_pdf=st.session_state.get("_inbox_leave_pdf") or {}
                                if _prepared_pdf.get("id")==_source_id and _prepared_pdf.get("revision")==_leave["revision"]:
                                    st.download_button(
                                        "📥 Descarcă biletul de voie aprobat",
                                        data=_prepared_pdf["data"],
                                        file_name=f"Bilet_de_voie_{_leave['request_date']}.pdf",
                                        mime="application/pdf",
                                        key=f"inbox_download_leave_{_n['id']}",
                                    )
                            elif _leave.get("status") == LEAVE_STATUS_EXPIRED:
                                st.warning("Cererea a expirat. Aprobarea retroactivă nu este permisă.")
                            elif _leave.get("status") == LEAVE_STATUS_REFUSED:
                                st.warning("Cererea a fost refuzată. Părintele poate formula o nouă solicitare permisă.")
                        except (DocumentStorageError, ValueError) as _source_error:
                            st.error(f"Solicitarea sursă nu poate fi procesată în siguranță: {_source_error}")
                else:
                    st.warning("Tipul sursei notificării nu este recunoscut; notificarea rămâne necitită.")
                st.divider()
except DocumentStorageError as _inbox_error:
    st.warning(f"Inbox-ul nu a putut fi sincronizat în siguranță: {_inbox_error}")

tab_grades, tab_absences, tab4, tab5, tab6, tab7, tab8, tab9, tab_photo = st.tabs([
    "📝 Gestiune Note",
    "📋 Gestiune absențe",
    "📊 Fișă Elev",
    "📈 Centralizator Clasă",
    "📋 Raport Diriginte",
    "👥 Gestiune Elevi",
    "📁 Documente Elevi",
    "🧭 Purtare pe intervale",
    "📷 Import catalog fizic"
], key="catalog_active_section", on_change="rerun")

elev_options = [f"{e[0]}. {e[1]} (Matr. {e[3]})" for e in ELEVI]

# --- IMPORT FOTO CATALOG FIZIC ---
if tab_photo.open:
    with tab_photo:
        st.subheader("📷 Import note și absențe din catalogul fizic")
        st.caption(
            "Flux protejat: fotografii → analiză → comparație → confirmare → backup → scriere. "
            "Nicio valoare nu este salvată înainte de confirmarea explicită."
        )
        c1, c2 = st.columns(2)
        with c1:
            import_start = st.date_input(
                "Prima zi inclusă", value=datetime.date(2026, 9, 30),
                min_value=datetime.date(2026, 9, 1), max_value=datetime.date(2027, 8, 31),
                key="photo_import_start"
            )
        with c2:
            import_end = st.date_input(
                "Ultima zi inclusă", value=datetime.date(2026, 10, 2),
                min_value=datetime.date(2026, 9, 1), max_value=datetime.date(2027, 8, 31),
                key="photo_import_end"
            )
        if import_start > import_end:
            st.error("Perioada este invalidă: prima zi este după ultima zi.")
        elif (import_end - import_start).days > 6:
            st.warning("Intervalul depășește 7 zile. Pentru verificare mai sigură recomand maximum 7 zile.")
    
        photo_zip = st.file_uploader(
            "Încarcă arhiva ZIP cu fotografiile în ordine: copertă (opțional), apoi stânga/dreapta pentru fiecare 3 elevi",
            type=["zip"], key="photo_catalog_zip"
        )
    
        if photo_zip is not None and import_start <= import_end:
            try:
                images = safe_zip_images(photo_zip.getvalue())
                pairs = pair_catalog_images(images, skip_cover=True)
                expected_pairs = (len(ELEVI) + 2) // 3
                if len(pairs) != expected_pairs:
                    st.warning(
                        f"Au fost găsite {len(pairs)} perechi pentru {len(ELEVI)} elevi; "
                        f"structura curentă a clasei așteaptă {expected_pairs} perechi."
                    )
                else:
                    st.success(f"Structură validată: {len(images)} fotografii, {len(pairs)} perechi stânga/dreapta.")
    
                zoom = st.slider("Zoom pentru verificarea scrisului olograf", 100, 250, 150, 25, key="photo_zoom")
                pair_no = st.selectbox(
                    "Pereche pentru verificare vizuală", range(len(pairs)),
                    format_func=lambda i: f"Perechea {i+1}: elevii {i*3+1}–{min(i*3+3, len(ELEVI))}",
                    key="photo_pair_preview"
                )
                left, right = pairs[pair_no]
                pc1, pc2 = st.columns(2)
                with pc1:
                    st.caption(f"Stânga — {left[0]}")
                    st.image(left[1], width=int(420 * zoom / 100))
                with pc2:
                    st.caption(f"Dreapta — {right[0]}")
                    st.image(right[1], width=int(420 * zoom / 100))
    
                if st.button("🔎 Analizează fotografiile pentru perioada selectată", type="primary", key="photo_analyze"):
                    allowed = [name for name, _ in DISCIPLINE_CG] + [name for name, _ in MODULE_TH]
                    all_proposals = []
                    progress = st.progress(0.0, text="Analizez perechile fără a modifica Excelul...")
                    for pair_idx, (left_img, right_img) in enumerate(pairs):
                        start_idx = pair_idx * 3
                        if start_idx >= len(ELEVI):
                            break
                        names = [ELEVI[i][1] for i in range(start_idx, min(start_idx + 3, len(ELEVI)))]
                        local = analyze_pair_with_vision(
                            left_img, right_img, names, import_start, import_end, allowed
                        )
                        for p in local:
                            all_proposals.append(ImportProposal(
                                student_index=start_idx + p.student_index,
                                category=p.category, subject=p.subject, kind=p.kind,
                                value=p.value, date=p.date, motivated=p.motivated,
                                confidence=p.confidence, source_image=p.source_image,
                            ))
                        progress.progress((pair_idx + 1) / len(pairs))
                    comparison = compare_with_workbook(
                        selected_file, ELEVI, DISCIPLINE_CG, MODULE_TH,
                        resolve_student_row, all_proposals
                    )
                    st.session_state["photo_import_comparison"] = comparison
                    st.session_state["photo_import_period"] = (str(import_start), str(import_end))
                    st.success("Analiza s-a încheiat. Verifică fiecare propunere înainte de salvare.")
    
                comparison = st.session_state.get("photo_import_comparison")
                if comparison:
                    st.markdown("#### Verificare înainte de scriere")
                    approved = []
                    for i, item in enumerate(comparison):
                        p, status, msg = item
                        elev_name = ELEVI[p.student_index][1]
                        value_text = f"nota {p.value}" if p.kind == "grade" else ("absență motivată" if p.motivated else "absență")
                        label = (
                            f"{status} — {elev_name} — {p.subject} — {value_text} — "
                            f"{p.date} — încredere {p.confidence:.0%}"
                        )
                        if status == "NOU":
                            if st.checkbox(label, value=False, key=f"photo_approve_{i}"):
                                approved.append(item)
                        elif status == "DEJA_EXISTENT":
                            st.info(label + " — nu se dublează.")
                        else:
                            st.warning(label + " — " + msg)
    
                    st.warning(
                        "Butonul de mai jos este singurul pas care poate modifica Excelul. "
                        "Se creează backup înainte de scriere și se reverifică datele."
                    )
                    if st.button("✅ Confirmă și actualizează catalogul", disabled=not approved, key="photo_apply"):
                        changed, backup = apply_confirmed_import(
                            selected_file, ELEVI, DISCIPLINE_CG, MODULE_TH,
                            resolve_student_row, approved
                        )
                        if changed:
                            if not update_excel_computed_values(selected_file):
                                if backup and os.path.exists(backup):
                                    shutil.copy2(backup, selected_file)
                                raise PhotoImportError("Recalcularea post-import a eșuat; backup-ul a fost restaurat.")
                            # Reverificare fail-closed: după scriere, aceleași propuneri trebuie să fie deja existente.
                            post = compare_with_workbook(
                                selected_file, ELEVI, DISCIPLINE_CG, MODULE_TH,
                                resolve_student_row, [x[0] for x in approved]
                            )
                            if any(status != "DEJA_EXISTENT" for _, status, _ in post):
                                if backup and os.path.exists(backup):
                                    shutil.copy2(backup, selected_file)
                                raise PhotoImportError("Verificarea post-scriere a eșuat; backup-ul a fost restaurat.")
                            if not push_to_github(selected_file):
                                if backup and os.path.exists(backup):
                                    shutil.copy2(backup, selected_file)
                                raise PhotoImportError("Sincronizarea privată nu a fost confirmată; backup-ul local a fost restaurat.")
                            st.session_state.pop("photo_import_comparison", None)
                            st.success(f"Import confirmat: {changed} înregistrări noi. Suprapunerile nu au fost duplicate.")
                            st.rerun()
                        else:
                            st.info("Nu a fost necesară nicio modificare.")
            except PhotoImportError as ex:
                st.error(str(ex))
            except Exception as ex:
                st.error(f"Importul a fost oprit fără scriere: {type(ex).__name__}: {ex}")
    
    
def _read_conduct_for_student(student_key):
    """Citire verificată, cu reutilizare scurtă în sesiunea profesorului."""
    cached = st.session_state.get("_teacher_conduct_view_cache")
    now = time.monotonic()
    if not cached or now - cached["at"] > 15:
        token = os.environ.get("GITHUB_TOKEN") or ""
        try:
            if hasattr(st, "secrets") and "GITHUB_TOKEN" in st.secrets:
                token = token or str(st.secrets["GITHUB_TOKEN"])
        except Exception:
            pass
        registry = fetch_private_conduct_registry(token)
        cached = {"at": now, "registry": registry}
        st.session_state["_teacher_conduct_view_cache"] = cached
    return conduct_interval_rows(cached["registry"], student_key)


def _refresh_teacher_view():
    """Invalidează doar datele de afișare; autentificarea și datele primare rămân intacte."""
    for key in ("_teacher_conduct_view_cache", "_teacher_inbox_cache", "_catalog_etag", "_student_profile_pdf_cache"):
        st.session_state.pop(key, None)
    st.rerun()


# --- GENERATOARE PDF ---
def generate_pdf_student(student_idx, file_path, conduct_rows=None, student_profile=None):
    # Sursa unică este registrul de gestiune verificat, nu o copie din cache neverificată.
    if student_profile is None:
        raise ValueError("Datele de gestiune ale elevului nu au fost confirmate.")
    student_profile = find_student_profile([student_profile], ELEVI[student_idx])
    if not os.path.isfile(file_path):
        raise FileNotFoundError("Catalogul Excel nu este disponibil pentru fișa completă.")
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=36, leftMargin=36, topMargin=36, bottomMargin=36)
    story = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('TitleStyle', parent=styles['Heading1'], fontName=PDF_FONT_BOLD, fontSize=14, leading=18, alignment=1, textColor=colors.HexColor("#1A365D"))
    subtitle_style = ParagraphStyle('SubtitleStyle', parent=styles['Normal'], fontName=PDF_FONT, fontSize=9, leading=12, alignment=1, textColor=colors.HexColor("#4A5568"))
    heading_style = ParagraphStyle('HeadingStyle', parent=styles['Heading2'], fontName=PDF_FONT_BOLD, fontSize=11, leading=14, textColor=colors.HexColor("#1A365D"), spaceBefore=10, spaceAfter=4)
    cell_style = ParagraphStyle('Cell', parent=styles['Normal'], fontName=PDF_FONT, fontSize=8, leading=11)
    cell_bold = ParagraphStyle('CellBold', parent=styles['Normal'], fontName=PDF_FONT_BOLD, fontSize=8, leading=11)

    e_info = ELEVI[student_idx]
    
    story.append(Paragraph(clean_pdf_text("COLEGIUL 'EMIL NEGRUȚIU' TURDA"), title_style))
    story.append(Paragraph(clean_pdf_text("FIȘĂ INDIVIDUALĂ DE EVALUARE ȘI FRECVENȚĂ ȘCOLARĂ"), title_style))
    story.append(Paragraph(clean_pdf_text("Clasa a IX-a TH — Turism și Alimentație | An școlar 2026-2027"), subtitle_style))
    story.append(Spacer(1, 10))
    
    meta_data = [
        [Paragraph(clean_pdf_text(f"<b>Nume și Prenume:</b> {e_info[1]}"), cell_style), Paragraph(clean_pdf_text(f"<b>Nr. Matricol:</b> {e_info[2]}"), cell_style), Paragraph(clean_pdf_text(f"<b>RM/PG:</b> {e_info[3]}"), cell_style)]
    ]
    t_meta = Table(meta_data, colWidths=[240, 150, 130])
    t_meta.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,-1), colors.HexColor("#EDF2F7")),
        ('PADDING', (0,0), (-1,-1), 6),
        ('BOX', (0,0), (-1,-1), 1, colors.HexColor("#CBD5E0"))
    ]))
    story.append(t_meta)
    story.append(Spacer(1, 7))
    story.append(Paragraph(
        clean_pdf_text("DOCUMENT CU DATE PERSONALE — utilizare exclusiv de către persoanele autorizate."),
        subtitle_style,
    ))
    append_student_profile_pdf(
        story, student_profile,
        heading_style=heading_style, cell_style=cell_style, cell_bold=cell_bold,
        pdf_clean=clean_pdf_text,
    )
    story.append(Spacer(1, 8))
    story.append(Paragraph(clean_pdf_text("SITUAȚIA LA ÎNVĂȚĂTURĂ ȘI A ABSENȚELOR"), heading_style))

    if os.path.exists(file_path):
        wb = openpyxl.load_workbook(file_path, data_only=True)
        s_row = resolve_student_row(wb, ELEVI[student_idx])
        
        for cat_title, sheet_n, sub_list in [("DISCIPLINE CULTURĂ GENERALĂ", "Cultură Generală", DISCIPLINE_CG), ("MODULE TEHNOLOGICE", "Module Tehnologice", MODULE_TH)]:
            story.append(Paragraph(clean_pdf_text(cat_title), heading_style))
            ws = wb[sheet_n]
            
            table_data = [[
                Paragraph(clean_pdf_text("<b>Disciplină / Modul</b>"), cell_bold),
                Paragraph(clean_pdf_text("<b>Note & Date</b>"), cell_bold),
                Paragraph(clean_pdf_text("<b>Medie</b>"), cell_bold),
                Paragraph(clean_pdf_text("<b>Absențe Total (Nem / Mot)</b>"), cell_bold)
            ]]
            
            for s_name, start_col in sub_list:
                notes_list = []
                for k in range(10):
                    n_val = ws.cell(row=s_row, column=start_col + (k * 2)).value
                    d_val = ws.cell(row=s_row, column=start_col + (k * 2) + 1).value
                    if n_val is not None and str(n_val).strip() != "":
                        d_str = f" ({d_val})" if d_val else ""
                        notes_list.append(f"{n_val}{d_str}")
                        
                abs_list = []
                sub_nem = 0
                sub_mot = 0
                for k in range(30):
                    a_val = ws.cell(row=s_row, column=start_col + 21 + k).value
                    if a_val is not None and str(a_val).strip() != "":
                        s_a = str(a_val).strip()
                        abs_list.append(s_a)
                        if s_a.endswith('m') or s_a.endswith('M'): sub_mot += 1
                        else: sub_nem += 1
                        
                sub_tot = sub_nem + sub_mot
                abs_summary = f"{sub_tot} tot ({sub_nem} nem. / {sub_mot} mot.)" if sub_tot > 0 else "-"
                if abs_list:
                    abs_summary += f" — {', '.join(abs_list)}"
                    
                m_val = ws.cell(row=s_row, column=start_col + 20).value
                m_str = safe_float_str(m_val)
                
                table_data.append([
                    Paragraph(clean_pdf_text(s_name), cell_style),
                    Paragraph(clean_pdf_text(", ".join(notes_list) if notes_list else "-"), cell_style),
                    Paragraph(clean_pdf_text(m_str), cell_bold),
                    Paragraph(clean_pdf_text(abs_summary), cell_style)
                ])
                
            t_sub = Table(table_data, colWidths=[150, 180, 45, 145])
            t_sub.setStyle(TableStyle([
                ('BACKGROUND', (0,0), (-1,0), colors.HexColor("#2B6CB0")),
                ('TEXTCOLOR', (0,0), (-1,0), colors.white),
                ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor("#CBD5E0")),
                ('PADDING', (0,0), (-1,-1), 4),
                ('VALIGN', (0,0), (-1,-1), 'MIDDLE')
            ]))
            story.append(t_sub)
            story.append(Spacer(1, 8))
            
        wb.close()

    story.append(Paragraph(clean_pdf_text("PURTARE PE CELE 5 INTERVALE DE CURSURI"), heading_style))
    if conduct_rows is None:
        story.append(Paragraph(clean_pdf_text(
            "Notele la purtare nu pot fi confirmate momentan din registrul privat."
        ), cell_style))
    else:
        rows_pdf = [[
            Paragraph(clean_pdf_text("<b>Interval</b>"), cell_bold),
            Paragraph(clean_pdf_text("<b>Perioada</b>"), cell_bold),
            Paragraph(clean_pdf_text("<b>Notă</b>"), cell_bold),
            Paragraph(clean_pdf_text("<b>Data acordării</b>"), cell_bold),
        ]]
        for record in conduct_rows:
            rows_pdf.append([
                Paragraph(clean_pdf_text(record["Interval de cursuri"]), cell_style),
                Paragraph(clean_pdf_text(record["Perioada"]), cell_style),
                Paragraph(clean_pdf_text(record["Nota la purtare"]), cell_bold),
                Paragraph(clean_pdf_text(record["Data acordării"]), cell_style),
            ])
        table_conduct = Table(rows_pdf, colWidths=[110, 185, 65, 140], repeatRows=1)
        table_conduct.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor("#2B6CB0")),
            ('GRID', (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E0")),
            ('PADDING', (0, 0), (-1, -1), 5),
        ]))
        story.append(table_conduct)
    story.append(Spacer(1, 6))
    story.append(Paragraph(clean_pdf_text(CONDUCT_ANNUAL_NOTICE), cell_style))

    story.append(Spacer(1, 15))
    story.append(Paragraph(clean_pdf_text("<b>Profesor Diriginte:</b> ___________________________   |   <b>Semnătură:</b> ___________"), cell_style))

    doc.build(story)
    buffer.seek(0)
    return buffer

def generate_pdf_centralizator(file_path):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=landscape(A4), rightMargin=20, leftMargin=20, topMargin=20, bottomMargin=20)
    story = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('TitleStyle', parent=styles['Heading1'], fontName=PDF_FONT_BOLD, fontSize=12, leading=15, alignment=1, textColor=colors.HexColor("#1A365D"))
    cell_style = ParagraphStyle('Cell', parent=styles['Normal'], fontName=PDF_FONT, fontSize=7, leading=9)
    cell_bold = ParagraphStyle('CellBold', parent=styles['Normal'], fontName=PDF_FONT_BOLD, fontSize=7, leading=9)

    story.append(Paragraph(clean_pdf_text("COLEGIUL 'EMIL NEGRUȚIU' TURDA — CENTRALIZATOR GENERAL CLASĂ (IX TH)"), title_style))
    story.append(Spacer(1, 8))
    
    table_data = [[
        Paragraph(clean_pdf_text("<b>Nr.</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Nume și Prenume</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Matr.</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Med. CG</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Med. TH</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Med. Gen.</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Purtare</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Statut</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Tot. Abs.</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Rang</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Premiu</b>"), cell_bold)
    ]]
    
    stats, _ = calculate_all_class_stats(file_path)
    for s in stats:
        table_data.append([
            Paragraph(clean_pdf_text(str(s['nr'])), cell_style),
            Paragraph(clean_pdf_text(s['nume']), cell_style),
            Paragraph(clean_pdf_text(s['matr']), cell_style),
            Paragraph(clean_pdf_text(safe_float_str(s['mcg'])), cell_style),
            Paragraph(clean_pdf_text(safe_float_str(s['mth'])), cell_style),
            Paragraph(clean_pdf_text(safe_float_str(s['mg'])), cell_bold),
            Paragraph(clean_pdf_text(str(s['purtare'])), cell_style),
            Paragraph(clean_pdf_text(s['statut']), cell_style),
            Paragraph(clean_pdf_text(str(s['tot_abs'])), cell_style),
            Paragraph(clean_pdf_text(s['rang']), cell_style),
            Paragraph(clean_pdf_text(s['premiu']), cell_style)
        ])

    t_cent = Table(table_data, colWidths=[25, 200, 50, 50, 50, 55, 45, 80, 50, 40, 70])
    t_cent.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor("#1A365D")),
        ('TEXTCOLOR', (0,0), (-1,0), colors.white),
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor("#CBD5E0")),
        ('PADDING', (0,0), (-1,-1), 3),
        ('VALIGN', (0,0), (-1,-1), 'MIDDLE')
    ]))
    story.append(t_cent)
    doc.build(story)
    buffer.seek(0)
    return buffer

def generate_pdf_raport(file_path):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=36, leftMargin=36, topMargin=36, bottomMargin=36)
    story = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('TitleStyle', parent=styles['Heading1'], fontName=PDF_FONT_BOLD, fontSize=13, leading=16, alignment=1, textColor=colors.HexColor("#1A365D"))
    heading_style = ParagraphStyle('HeadingStyle', parent=styles['Heading2'], fontName=PDF_FONT_BOLD, fontSize=10, leading=13, textColor=colors.HexColor("#1A365D"), spaceBefore=10, spaceAfter=4)
    cell_style = ParagraphStyle('Cell', parent=styles['Normal'], fontName=PDF_FONT, fontSize=8, leading=11)
    cell_bold = ParagraphStyle('CellBold', parent=styles['Normal'], fontName=PDF_FONT_BOLD, fontSize=8, leading=11)

    story.append(Paragraph(clean_pdf_text("COLEGIUL 'EMIL NEGRUȚIU' TURDA"), title_style))
    story.append(Paragraph(clean_pdf_text("RAPORT SEMESTRIAL / ANUAL AL DIRIGINTELUI"), title_style))
    story.append(Spacer(1, 10))
    
    stats, _ = calculate_all_class_stats(file_path)
    tot_el = len(stats)
    promovati = [s for s in stats if s['statut'] == "Promovat"]
    promov_str = f"{len(promovati)}/{tot_el} ({(len(promovati)/tot_el*100):.1f}%)" if tot_el else "-"
    
    valid_mgs = [s['mg'] for s in stats if s['mg'] is not None]
    med_clasa = f"{(sum(valid_mgs)/len(valid_mgs)):.2f}" if valid_mgs else "-"
    med_purt = f"{(sum(s['purtare'] for s in stats)/tot_el):.2f}" if tot_el else "10.00"
    tot_abs_sum = sum(s['tot_abs'] for s in stats)
    tot_abs_str = f"{tot_abs_sum}"
    
    kpi_data = [
        [Paragraph(clean_pdf_text("<b>Total Elevi</b>"), cell_bold), Paragraph(clean_pdf_text("<b>Promovabilitate</b>"), cell_bold), Paragraph(clean_pdf_text("<b>Media Clasei</b>"), cell_bold), Paragraph(clean_pdf_text("<b>Media Purtare</b>"), cell_bold), Paragraph(clean_pdf_text("<b>Total Absențe</b>"), cell_bold)],
        [Paragraph(clean_pdf_text(str(tot_el)), cell_style), Paragraph(clean_pdf_text(promov_str), cell_style), Paragraph(clean_pdf_text(med_clasa), cell_style), Paragraph(clean_pdf_text(med_purt), cell_style), Paragraph(clean_pdf_text(tot_abs_str), cell_style)]
    ]
    t_kpi = Table(kpi_data, colWidths=[100, 100, 100, 100, 120])
    t_kpi.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor("#2B6CB0")),
        ('TEXTCOLOR', (0,0), (-1,0), colors.white),
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor("#CBD5E0")),
        ('PADDING', (0,0), (-1,-1), 5),
        ('ALIGN', (0,0), (-1,-1), 'CENTER')
    ]))
    story.append(t_kpi)
    story.append(Spacer(1, 10))
    
    story.append(Paragraph(clean_pdf_text("DISTRIBUȚIA MEDIILOR ȘI FRECVENȚA"), heading_style))
    dist_data = [[Paragraph(clean_pdf_text("<b>Tranșă Medie</b>"), cell_bold), Paragraph(clean_pdf_text("<b>Nr. Elevi</b>"), cell_bold), Paragraph(clean_pdf_text("<b>Pondere</b>"), cell_bold)]]
    
    transe = [
        ("Medii = 10.00", lambda m: m == 10.0),
        ("Medii 9.00 - 9.99", lambda m: 9.0 <= m < 10.0),
        ("Medii 8.00 - 8.99", lambda m: 8.0 <= m < 9.0),
        ("Medii 7.00 - 7.99", lambda m: 7.0 <= m < 8.0),
        ("Medii 6.00 - 6.99", lambda m: 6.0 <= m < 7.0),
        ("Medii 5.00 - 5.99", lambda m: 5.0 <= m < 6.0),
        ("Medii sub 5.00", lambda m: m < 5.0)
    ]
    
    for label, cond in transe:
        cnt = sum(1 for m in valid_mgs if cond(m))
        pond = f"{(cnt/len(valid_mgs)*100):.1f}%" if valid_mgs else "0%"
        dist_data.append([Paragraph(clean_pdf_text(label), cell_style), Paragraph(clean_pdf_text(str(cnt)), cell_style), Paragraph(clean_pdf_text(pond), cell_style)])
        
    t_dist = Table(dist_data, colWidths=[250, 120, 150])
    t_dist.setStyle(TableStyle([
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor("#CBD5E0")),
        ('PADDING', (0,0), (-1,-1), 4)
    ]))
    story.append(t_dist)

    doc.build(story)
    buffer.seek(0)
    return buffer

def generate_pdf_pins(file_path):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, rightMargin=36, leftMargin=36, topMargin=36, bottomMargin=36)
    story = []
    
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle('TitleStyle', parent=styles['Heading1'], fontName=PDF_FONT_BOLD, fontSize=13, leading=16, alignment=1, textColor=colors.HexColor("#1A365D"))
    subtitle_style = ParagraphStyle('SubtitleStyle', parent=styles['Normal'], fontName=PDF_FONT, fontSize=9, leading=12, alignment=1, textColor=colors.HexColor("#4A5568"))
    cell_style = ParagraphStyle('Cell', parent=styles['Normal'], fontName=PDF_FONT, fontSize=8, leading=11)
    cell_bold = ParagraphStyle('CellBold', parent=styles['Normal'], fontName=PDF_FONT_BOLD, fontSize=8, leading=11)

    story.append(Paragraph(clean_pdf_text("COLEGIUL 'EMIL NEGRUȚIU' TURDA"), title_style))
    story.append(Paragraph(clean_pdf_text("LISTA CODURILOR PIN CONFIDENȚIALE PENTRU PORTALUL PĂRINȚILOR"), title_style))
    story.append(Paragraph(clean_pdf_text("Clasa a IX-a TH — Turism și Alimentație | Document Confidențial (Diriginte)"), subtitle_style))
    story.append(Spacer(1, 12))
    
    pin_table_data = [[
        Paragraph(clean_pdf_text("<b>Nr.</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Nume și Prenume Elev</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>Nr. Matricol</b>"), cell_bold),
        Paragraph(clean_pdf_text("<b>COD PIN ACCES PĂRINTE</b>"), cell_bold)
    ]]
    
    for idx, e in enumerate(ELEVI):
        pin_table_data.append([
            Paragraph(clean_pdf_text(str(e[0])), cell_style),
            Paragraph(clean_pdf_text(e[1]), cell_style),
            Paragraph(clean_pdf_text(e[3]), cell_style),
            Paragraph(clean_pdf_text(f"<b>{e[4] if len(e)>4 else '1234'}</b>"), cell_bold)
        ])
        
    t_pin = Table(pin_table_data, colWidths=[30, 240, 100, 150])
    t_pin.setStyle(TableStyle([
        ('BACKGROUND', (0,0), (-1,0), colors.HexColor("#1A365D")),
        ('TEXTCOLOR', (0,0), (-1,0), colors.white),
        ('GRID', (0,0), (-1,-1), 0.5, colors.HexColor("#CBD5E0")),
        ('PADDING', (0,0), (-1,-1), 5),
        ('ALIGN', (3,0), (3,-1), 'CENTER')
    ]))
    story.append(t_pin)
    doc.build(story)
    buffer.seek(0)
    return buffer

def _normalize_manual_ddmm(value):
    value = str(value or "").strip()
    m = re.fullmatch(r"(\d{1,2})[./-](\d{1,2})", value)
    if not m:
        raise ValueError("Data trebuie introdusă în format DD.MM, de exemplu 02.10.")
    day, month = map(int, m.groups())
    datetime.date(2026, month, day)
    return f"{day:02d}.{month:02d}"

def _restore_manual_backup(path, backup):
    if backup and os.path.exists(backup):
        shutil.copy2(backup, path)

def _get_manual_catalog_view(file_path, cache_key, operation, loader):
    revision = catalog_revision(file_path)
    cached = st.session_state.get(cache_key)
    if cached is not None and cached[0] == file_path and cached[1].revision == revision:
        return cached[1]
    layout = {"Cultură Generală": DISCIPLINE_CG, "Module Tehnologice": MODULE_TH}
    view = _measure_catalog_operation(
        f"{operation}_list_index", lambda: loader(file_path, ELEVI, layout, resolve_student_row),
    )
    st.session_state[cache_key] = (file_path, view)
    return view


def _get_manual_absence_view(file_path):
    return _get_manual_catalog_view(file_path, "_manual_absence_view", "absence", load_absence_view)


def _get_manual_grade_view(file_path):
    return _get_manual_catalog_view(file_path, "_manual_grade_view", "grade", load_grade_view)


def _manual_catalog_token():
    token = os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        try:
            token = str(st.secrets["GITHUB_TOKEN"])
        except Exception:
            pass
    return token


def _publish_manual_absence(expected_sha, content):
    publish_absence_catalog(_manual_catalog_token(), expected_sha, content)


def _publish_manual_grade(expected_sha, content):
    publish_grade_catalog(_manual_catalog_token(), expected_sha, content)


def _handle_manual_grade_change(
    file_path, view, student, category, subject, start_col, action, *,
    value_key=None, date_key=None, entry=None,
):
    """Save in the widget callback so the fragment renders the updated list once."""
    cache_key = "_manual_grade_view"

    def feedback(level, message):
        st.session_state["_manual_grade_feedback"] = (category, start_col, level, message)
    try:
        adding = action == "add"
        grade = st.session_state.get(value_key) if adding else None
        date = _normalize_manual_ddmm(st.session_state.get(date_key)) if adding else None
        result = _measure_catalog_operation(
            f"grade_{action}_action",
            lambda: apply_grade_change(
                file_path, view, student, category, start_col, action,
                grade=grade, date=date, entry=entry,
                resolve_row=resolve_student_row, recalculate=update_excel_computed_values,
                publish=_publish_manual_grade, measure=_measure_catalog_operation,
            ),
        )
    except CatalogConflictError as ex:
        st.session_state.pop(cache_key, None)
        refreshed = _measure_catalog_operation("grade_conflict_sync", sync_excel_from_private_repo)
        message = str(ex) if refreshed else "Catalogul s-a schimbat și lista nu a putut fi actualizată. Reîncarcă pagina înainte de a reîncerca."
        feedback("warning", message)
        return
    except (ValueError, CatalogSaveError) as ex:
        feedback("error", str(ex))
        return
    except (OSError, RuntimeError):
        feedback("error", "Salvarea nu a fost confirmată. Reîncarcă pagina înainte de a reîncerca.")
        return

    if adding:
        # A fresh widget clears the browser's form value after a confirmed save.
        st.session_state["_manual_grade_entry_epoch"] = st.session_state.get("_manual_grade_entry_epoch", 0) + 1
    if result.view is None:
        st.session_state.pop(cache_key, None)
        if not _measure_catalog_operation("grade_local_refresh", sync_excel_from_private_repo):
            feedback("success", "Modificarea a fost salvată în catalogul privat. Reîncarcă pagina pentru a actualiza lista.")
            return
    else:
        st.session_state[cache_key] = (file_path, result.view)
    verb = "adăugată" if adding else "ștearsă"
    shown_date = f" din {result.entry.date}" if result.entry.date else ""
    feedback("success", f"Nota {result.entry.grade}{shown_date} a fost {verb} și sincronizată pentru {student[1]} la {subject}.")


def _render_manual_grade_editor(action, row_key, action_context, entries):
    _, _, _, _, subject, _ = action_context
    with st.container(border=True, key=f"grade_editor_{row_key}"):
        if action == "add":
            if len(entries) >= GRADE_SLOTS:
                st.caption(f"Toate cele {GRADE_SLOTS} de sloturi pentru note sunt ocupate.")
                return
            epoch = st.session_state.get("_manual_grade_entry_epoch", 0)
            value_key, date_key = f"grade_value_{row_key}_{epoch}", f"grade_date_{row_key}"
            st.caption(f"Adaugă o notă la {subject}")
            with st.form(key=f"grade_form_{row_key}", border=False):
                note_col, date_col = st.columns(2)
                with note_col:
                    st.number_input("Nota (1–10)", min_value=1, max_value=10, step=1,
                                    value=None, placeholder="Introdu nota", key=value_key)
                with date_col:
                    st.text_input("Data notei (ZZ.LL)",
                                  value=datetime.datetime.now(ZoneInfo("Europe/Bucharest")).strftime("%d.%m"),
                                  key=date_key)
                st.form_submit_button(
                    "Salvează nota", type="primary",
                    on_click=_handle_manual_grade_change, args=(*action_context, "add"),
                    kwargs={"value_key": value_key, "date_key": date_key},
                )
        elif action == "delete":
            options = tuple(item for item in entries if item.can_delete)
            if not options:
                st.caption("Nu mai există note care pot fi șterse la această disciplină sau la acest modul.")
                return

            def label(item):
                return f"Nota {item.grade} · {item.date or 'fără dată'} (N{item.slot})"

            signature = hashlib.sha256(repr(options).encode("utf-8")).hexdigest()
            list_key = f"{row_key}_{signature}"
            entry = st.selectbox(
                f"Alege nota de șters la {subject}", options, index=None,
                format_func=label, placeholder="Selectează nota", key=f"grade_entry_{list_key}",
            )
            st.button(
                "Confirmă ștergerea", type="primary", disabled=entry is None,
                key=f"grade_delete_{list_key}_{entry.slot if entry else 0}",
                on_click=_handle_manual_grade_change, args=(*action_context, "delete"),
                kwargs={"entry": entry},
            )


# --- GESTIUNE NOTE ---
if tab_grades.open:
    with tab_grades:
        @st.fragment
        @_timed_catalog_call("grade_fragment_render")
        def _render_manual_grades():
            st.subheader("Gestiune Note")
            feedback = st.session_state.pop("_manual_grade_feedback", None)

            def show_feedback(message):
                _, _, level, wording = message
                {"success": st.success, "warning": st.warning, "error": st.error}[level](wording)

            def toggle_editor(row_key, action):
                target = (row_key, action)
                if st.session_state.get("_manual_grade_editor") == target:
                    st.session_state.pop("_manual_grade_editor", None)
                else:
                    st.session_state["_manual_grade_editor"] = target

            student_idx = st.selectbox(
                "Selectează elevul", range(len(ELEVI)), format_func=lambda i: elev_options[i],
                key="grade_student", on_change=st.session_state.pop, args=("_manual_grade_editor", None),
            )
            if student_idx is None:
                return
            student = ELEVI[student_idx]
            layout = (("Cultură Generală", DISCIPLINE_CG), ("Module Tehnologice", MODULE_TH))
            try:
                view = _get_manual_grade_view(selected_file)
                rows = [
                    (category, [(subject, col, view.for_subject(student, category, col)) for subject, col in subjects])
                    for category, subjects in layout
                ]
            except Exception:
                if feedback:
                    show_feedback(feedback)
                st.error("Notele nu au putut fi citite sau identitatea elevului nu a putut fi verificată. Salvarea nu este disponibilă.")
                return

            st.caption("Notele sunt afișate cu data între paranteze. Pentru adăugare sau ștergere, folosește butonul din dreptul disciplinei.")
            active_editor = st.session_state.get("_manual_grade_editor")
            for group, (category, subjects) in enumerate(rows):
                st.markdown(f"### {category}")
                for subject, start_col, entries in subjects:
                    context = (student_idx, str(student[3]).strip(), category, start_col)
                    row_key = hashlib.sha256(repr(context).encode("utf-8")).hexdigest()
                    row_id = f"{group}_{start_col}"
                    can_add = len(entries) < GRADE_SLOTS
                    can_delete = any(e.can_delete for e in entries)
                    with st.container(key=f"grade_row_{row_id}"):
                        title_col, grades_col, add_col, delete_col = st.columns(
                            [2.7, 4.7, 1.3, 1.3], gap="small", vertical_alignment="center",
                        )
                        with title_col:
                            st.markdown(f"**{subject}**")
                        with grades_col:
                            if entries:
                                st.text("  ·  ".join(f"{e.grade} ({e.date or 'fără dată'})" for e in entries), width="stretch")
                            else:
                                st.caption("Nicio notă")
                        with add_col:
                            st.button(
                                "➕ Adaugă", key=f"grade_open_add_{row_id}_{row_key}",
                                width="stretch", help=f"Adaugă o notă la {subject}",
                                disabled=not can_add,
                                on_click=toggle_editor, args=(row_key, "add"),
                                type="primary" if active_editor == (row_key, "add") else "secondary",
                            )
                        with delete_col:
                            st.button(
                                "🗑️ Șterge", key=f"grade_open_delete_{row_id}_{row_key}",
                                width="stretch", help=f"Șterge o notă la {subject}",
                                disabled=not can_delete,
                                on_click=toggle_editor, args=(row_key, "delete"),
                                type="primary" if active_editor == (row_key, "delete") else "secondary",
                            )
                        if feedback and feedback[:2] == (category, start_col):
                            show_feedback(feedback)
                        if active_editor and active_editor[0] == row_key:
                            action = active_editor[1]
                            if (action == "add" and can_add) or (action == "delete" and can_delete):
                                action_context = (selected_file, view, student, category, subject, start_col)
                                _render_manual_grade_editor(action, row_key, action_context, entries)

        _render_manual_grades()


def _handle_manual_absence_change(
    file_path, view, student, category, subject, start_col, action, *,
    date_key=None, motivated_key=None, entry=None,
):
    """Apply the exact row/slot shown when the teacher pressed Save."""
    cache_key = "_manual_absence_view"

    def feedback(level, message):
        st.session_state["_manual_absence_row_feedback"] = (category, start_col, level, message)

    try:
        adding = action == "add"
        date = _normalize_manual_ddmm(st.session_state.get(date_key)) if adding else None
        motivated = st.session_state.get(motivated_key, False) if adding else False
        result = _measure_catalog_operation(
            f"absence_{action}_action",
            lambda: apply_absence_change(
                file_path, view, student, category, start_col, action,
                date=date, motivated=motivated, entry=entry,
                resolve_row=resolve_student_row, recalculate=update_excel_computed_values,
                publish=_publish_manual_absence, measure=_measure_catalog_operation,
            ),
        )
    except AbsenceConflictError as ex:
        st.session_state.pop(cache_key, None)
        refreshed = _measure_catalog_operation("absence_conflict_sync", sync_excel_from_private_repo)
        message = str(ex) if refreshed else "Catalogul s-a schimbat și lista nu a putut fi actualizată. Reîncarcă pagina înainte de a reîncerca."
        feedback("warning", message)
        return
    except (ValueError, AbsenceSaveError) as ex:
        feedback("error", str(ex))
        return
    except (OSError, RuntimeError):
        feedback("error", "Salvarea nu a fost confirmată. Reîncarcă pagina înainte de a reîncerca.")
        return

    if result.view is None:
        st.session_state.pop(cache_key, None)
        if not _measure_catalog_operation("absence_local_refresh", sync_excel_from_private_repo):
            feedback("success", "Modificarea a fost salvată în catalogul privat. Reîncarcă pagina pentru a actualiza lista.")
            return
    else:
        st.session_state[cache_key] = (file_path, result.view)
    verb = {"add": "adăugată", "excuse": "motivată", "delete": "ștearsă"}[action]
    feedback("success", f"Absența din {result.date} a fost {verb} și sincronizată pentru {student[1]} la {subject}.")


def _render_manual_absence_editor(action, row_key, action_context, options):
    _, _, _, _, subject, _ = action_context
    with st.container(border=True, key=f"absence_editor_{row_key}"):
        if action == "add":
            date_key, motivated_key = f"absence_date_{row_key}", f"absence_motivated_{row_key}"
            st.caption(f"Adaugă o absență la {subject}")
            with st.form(key=f"absence_form_{row_key}", border=False):
                date_col, status_col = st.columns(2, vertical_alignment="bottom")
                with date_col:
                    st.text_input("Data absenței (ZZ.LL)",
                                  value=datetime.datetime.now(ZoneInfo("Europe/Bucharest")).strftime("%d.%m"),
                                  key=date_key)
                with status_col:
                    st.checkbox("Înregistrează direct ca motivată", key=motivated_key)
                st.form_submit_button(
                    "Salvează absența", type="primary", on_click=_handle_manual_absence_change,
                    args=(*action_context, "add"), kwargs={"date_key": date_key, "motivated_key": motivated_key},
                )
        else:
            def label(item):
                status = "motivată" if item.motivated else "nemotivată"
                if item.day_month is None:
                    status += ", dată neobișnuită"
                return f"{item.date or 'Fără dată'} · {status} (A{item.slot})"

            signature = hashlib.sha256(repr(options).encode("utf-8")).hexdigest()
            list_key = f"{row_key}_{action}_{signature}"
            verb = "motivat" if action == "excuse" else "șters"
            entry = st.selectbox(
                f"Alege absența de {verb} la {subject}", options, index=None, format_func=label,
                placeholder="Selectează absența", key=f"absence_entry_{list_key}",
            )
            st.button(
                "Motivează absența" if action == "excuse" else "Confirmă ștergerea",
                type="primary", disabled=entry is None,
                key=f"absence_apply_{list_key}_{entry.slot if entry else 0}",
                on_click=_handle_manual_absence_change, args=(*action_context, action),
                kwargs={"entry": entry},
            )


# --- GESTIUNE ABSENȚE ---
if tab_absences.open:
    with tab_absences:
        @st.fragment
        @_timed_catalog_call("absence_fragment_render")
        def _render_manual_absences():
            st.subheader("Gestiune absențe")
            feedback = st.session_state.pop("_manual_absence_row_feedback", None)

            def show_feedback(message):
                _, _, level, wording = message
                {"success": st.success, "warning": st.warning, "error": st.error}[level](wording)

            def toggle_editor(row_key, action):
                target = (row_key, action)
                if st.session_state.get("_manual_absence_editor") == target:
                    st.session_state.pop("_manual_absence_editor", None)
                else:
                    st.session_state["_manual_absence_editor"] = target

            student_idx = st.selectbox(
                "Selectează elevul", range(len(ELEVI)), format_func=lambda i: elev_options[i],
                key="absence_student", on_change=st.session_state.pop, args=("_manual_absence_editor", None),
            )
            if student_idx is None:
                return
            student = ELEVI[student_idx]
            layout = (("Cultură Generală", DISCIPLINE_CG), ("Module Tehnologice", MODULE_TH))
            try:
                view = _get_manual_absence_view(selected_file)
                rows = [
                    (category, [(subject, col, view.for_subject(student, category, col)) for subject, col in subjects])
                    for category, subjects in layout
                ]
            except Exception:
                if feedback:
                    show_feedback(feedback)
                st.error("Absențele nu au putut fi citite sau identitatea elevului nu a putut fi verificată. Salvarea nu este disponibilă.")
                return

            st.caption("Datele absențelor sunt grupate după starea lor. Folosește butoanele din dreptul disciplinei sau modulului.")
            active_editor = st.session_state.get("_manual_absence_editor")
            for group, (category, subjects) in enumerate(rows):
                st.markdown(f"### {category}")
                for subject, start_col, entries in subjects:
                    context = (student_idx, str(student[3]).strip(), category, start_col)
                    row_key = hashlib.sha256(repr(context).encode("utf-8")).hexdigest()
                    row_id = f"{group}_{start_col}"
                    unmotivated = tuple(item for item in entries if not item.motivated)
                    motivated = tuple(item for item in entries if item.motivated)
                    excusable = tuple(item for item in unmotivated if item.day_month is not None)
                    availability = {"add": len(entries) < 30, "excuse": bool(excusable), "delete": bool(entries)}
                    with st.container(key=f"absence_row_{row_id}"):
                        title_col, dates_col, add_col, excuse_col, delete_col = st.columns(
                            [2.5, 4.3, 1.25, 1.45, 1.25], gap="small", vertical_alignment="center",
                        )
                        with title_col:
                            st.markdown(f"**{subject}**")
                        with dates_col:
                            if not entries:
                                st.caption("Nicio absență")
                            else:
                                groups = (
                                    f"{label} ({len(items)}) · " + "  ·  ".join(item.date or "fără dată" for item in items)
                                    for label, items in (("Nemotivate", unmotivated), ("Motivate", motivated)) if items
                                )
                                st.text("\n".join(groups), width="stretch")
                        actions = (
                            (add_col, "add", "➕ Adaugă", f"Adaugă o absență la {subject}"),
                            (excuse_col, "excuse", "✅ Motivează", f"Motivează o absență la {subject}"),
                            (delete_col, "delete", "🗑️ Șterge", f"Șterge o absență la {subject}"),
                        )
                        for column, action, label, help_text in actions:
                            column.button(
                                label, key=f"absence_open_{action}_{row_id}_{row_key}",
                                width="stretch", help=help_text, disabled=not availability[action],
                                on_click=toggle_editor, args=(row_key, action),
                                type="primary" if active_editor == (row_key, action) else "secondary",
                            )
                        if feedback and feedback[:2] == (category, start_col):
                            show_feedback(feedback)
                        if active_editor and active_editor[0] == row_key and availability[active_editor[1]]:
                            action = active_editor[1]
                            action_context = (selected_file, view, student, category, subject, start_col)
                            _render_manual_absence_editor(action, row_key, action_context, excusable if action == "excuse" else entries)

        _render_manual_absences()


def generate_parent_access_pdf(elev_idx, file_path):
    """Generează în memorie fișa individuală de acces pentru părintele/reprezentantul legal."""
    elev_info = ELEVI[elev_idx]
    wb = openpyxl.load_workbook(file_path, data_only=True)
    try:
        resolve_student_row(wb, elev_info)
    finally:
        wb.close()

    student_name = str(elev_info[1]).strip()
    nr_matr = str(elev_info[2]).strip()
    rm_pg = str(elev_info[3]).strip()
    pin = str(elev_info[4]).strip() if len(elev_info) > 4 else ""
    if not student_name or not nr_matr or not rm_pg or not pin:
        raise RuntimeError("Datele de acces ale elevului sunt incomplete. PDF-ul nu a fost generat.")

    portal_url = "https://catalog-online-5482kppsbvvl6nffpe332g.streamlit.app/"
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        rightMargin=36,
        leftMargin=36,
        topMargin=32,
        bottomMargin=32,
        invariant=1,
    )
    try:
        font_path = str(fontpkg.path("Noto Sans"))
        if "ParentAccessNoto" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("ParentAccessNoto", font_path))
        if "ParentAccessNotoBold" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("ParentAccessNotoBold", font_path))
        pdfmetrics.registerFontFamily(
            "ParentAccessNoto",
            normal="ParentAccessNoto",
            bold="ParentAccessNotoBold",
            italic="ParentAccessNoto",
            boldItalic="ParentAccessNotoBold",
        )
    except Exception as ex:
        raise RuntimeError("Fontul Unicode necesar pentru fișa de acces nu este disponibil.") from ex

    styles = getSampleStyleSheet()
    body = ParagraphStyle(
        "AccessBody",
        parent=styles["BodyText"],
        fontName="ParentAccessNoto",
        fontSize=10,
        leading=14,
        spaceAfter=8,
    )
    title = ParagraphStyle(
        "AccessTitle",
        parent=styles["Heading2"],
        fontName="ParentAccessNotoBold",
        fontSize=14,
        leading=18,
        alignment=1,
        spaceAfter=14,
    )
    centered = ParagraphStyle(
        "AccessCentered",
        parent=body,
        alignment=1,
    )

    story = [
        Paragraph("COLEGIUL „EMIL NEGRUȚIU” TURDA", centered),
        Paragraph("AN ȘCOLAR 2026–2027 | CLASA a IX-a TH (TURISM ȘI ALIMENTAȚIE)", centered),
        Paragraph("Prof. Diriginte: Prof. Ec. Gherman Octavian-Theodor", centered),
        Spacer(1, 10),
        Paragraph("BILET INDIVIDUAL DE ACCES — PORTAL PĂRINȚI", title),
        Paragraph(f"<b>ELEV / ELEVĂ:</b> {student_name}", body),
        Paragraph(f"<b>NUMĂR MATRICOL (UTILIZATOR):</b> {rm_pg} (sau numărul simplu: {nr_matr})", body),
        Paragraph(f"<b>COD PIN CONFIDENȚIAL (PAROLĂ):</b> {pin}", body),
        Paragraph(f"<b>ADRESĂ WEB PORTAL:</b> {portal_url}", body),
        Spacer(1, 8),
        Paragraph("<b>INSTRUCȚIUNI DE CONECTARE ȘI ADĂUGARE PE ECRANUL TELEFONULUI:</b>", body),
        Paragraph(f"1. <b>Autentificare:</b> Accesați adresa {portal_url} și introduceți Numărul Matricol și Codul PIN de mai sus.", body),
        Paragraph("2. <b>Telefoane Android (Samsung, Xiaomi, Motorola etc.):</b> Deschideți în Google Chrome → apăsați pe cele 3 puncte (dreapta sus) → selectați opțiunea „Adaugă pe ecranul de pornire” (sau „Instalează aplicația”).", body),
        Paragraph("3. <b>Telefoane iPhone (Apple iOS):</b> Deschideți în Safari → apăsați pe butonul Partajare → selectați opțiunea „Adaugă pe ecranul principal”.", body),
        Spacer(1, 18),
        Paragraph("© Software Creat și Deținut de Prof. Ec. Gherman Octavian-Theodor | Protejat de Legea nr. 8/1996 privind drepturile de autor.", centered),
        Paragraph("Comercializarea este interzisă! Produs utilizat gratuit exclusiv de persoanele autorizate de autor.", centered),
    ]
    doc.build(story)
    return buffer.getvalue()


# --- TAB 5: FIȘĂ ELEV ---
if tab4.open:
    with tab4:
        st.subheader("Fișă Elev & Rezumat")
        if st.button("🔄 Actualizează fișa elevului", key="refresh_student_profile"):
            _refresh_teacher_view()
        col_v1, col_v2, col_v3 = st.columns([3, 1, 1])
        with col_v1:
            elev_idx_v = st.selectbox("Alege Elevul:", range(len(ELEVI)), format_func=lambda i: elev_options[i], key="elev_v")
        _student_conduct_rows = None
        try:
            _student_conduct_rows = _read_conduct_for_student(ELEVI[elev_idx_v][3])
        except ConductViewError:
            st.warning("Notele la purtare nu pot fi confirmate momentan din registrul privat. Nu se afișează valori locale posibil învechite.")
        with col_v2:
            st.write("")
            st.write("")
            try:
                # Fără apeluri suplimentare la GitHub: load_gestiune_data refolosește
                # registrul privat validat al sesiunii profesorului.
                _profile_record = find_student_profile(load_gestiune_data(), ELEVI[elev_idx_v])
                with open(selected_file, "rb") as _student_file_handle:
                    _student_catalog_hash = hashlib.sha256(_student_file_handle.read()).hexdigest()
                _student_profile_hash = hashlib.sha256(
                    json.dumps(_profile_record, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
                ).hexdigest()
                _student_conduct_hash = hashlib.sha256(
                    json.dumps(_student_conduct_rows, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
                ).hexdigest()
                _student_pdf_key = (
                    str(ELEVI[elev_idx_v][3]), _student_catalog_hash,
                    _student_profile_hash, _student_conduct_hash,
                )
                _pdf_cached = st.session_state.get("_student_profile_pdf_cache")
                if not isinstance(_pdf_cached, dict) or _pdf_cached.get("key") != _student_pdf_key:
                    _student_pdf_data = _measure_catalog_operation(
                        "student_full_profile_pdf_generate",
                        lambda: generate_pdf_student(
                            elev_idx_v, selected_file,
                            conduct_rows=_student_conduct_rows,
                            student_profile=_profile_record,
                        ).getvalue(),
                    )
                    _pdf_cached = {"key": _student_pdf_key, "data": _student_pdf_data}
                    st.session_state["_student_profile_pdf_cache"] = _pdf_cached
                st.download_button(
                    "🖨️ Descarcă Fișă PDF", data=_pdf_cached["data"],
                    file_name=f"Fisa_Elev_{ELEVI[elev_idx_v][1].replace(' ', '_')}.pdf",
                    mime="application/pdf", use_container_width=True,
                )
            except Exception as ex:
                st.error(f"Eroare PDF: {ex}")
        with col_v3:
            st.write("")
            st.write("")
            try:
                access_pdf_bytes = generate_parent_access_pdf(elev_idx_v, selected_file)
                st.download_button(
                    "🔐 Descarcă Fișa de acces pentru părinte",
                    data=access_pdf_bytes,
                    file_name=f"Fisa_Acces_Parinte_{ELEVI[elev_idx_v][1].replace(' ', '_')}.pdf",
                    mime="application/pdf",
                    use_container_width=True,
                )
            except Exception as ex:
                st.error(f"Eroare fișă acces: {ex}")
    
        if os.path.exists(selected_file):
            try:
                wb = openpyxl.load_workbook(selected_file, data_only=True)
                e_info = ELEVI[elev_idx_v]
                st.markdown(f"### 👤 {e_info[1]} (Matricol {e_info[3]}) | Cod PIN Părinți: `{e_info[4] if len(e_info)>4 else '1234'}`")
                
                _academic_payload=[]
                for cat_title, sheet_n, sub_list in [("Cultură Generală", "Cultură Generală", DISCIPLINE_CG), ("Module Tehnologice", "Module Tehnologice", MODULE_TH)]:
                    st.markdown(f"#### {cat_title}")
                    ws = wb[sheet_n]
                    s_row = resolve_student_row(wb, ELEVI[elev_idx_v])
                    
                    rows_data = []
                    for s_name, start_col in sub_list:
                        notes = []
                        for k in range(10):
                            n_val = ws.cell(row=s_row, column=start_col + (k * 2)).value
                            d_val = ws.cell(row=s_row, column=start_col + (k * 2) + 1).value
                            if n_val is not None and str(n_val).strip() != "":
                                d_str = f" ({d_val})" if d_val else ""
                                notes.append(f"{n_val}{d_str}")
                        
                        absences = []
                        sub_nem = 0
                        sub_mot = 0
                        for k in range(30):
                            a_val = ws.cell(row=s_row, column=start_col + 21 + k).value
                            if a_val is not None and str(a_val).strip() != "":
                                s_a = str(a_val).strip()
                                absences.append(s_a)
                                if s_a.endswith('m') or s_a.endswith('M'): sub_mot += 1
                                else: sub_nem += 1
                                
                        sub_tot = sub_nem + sub_mot
                        abs_str_formatted = f"{sub_tot} total ({sub_nem} nem. / {sub_mot} mot.) — Date: {', '.join(absences)}" if sub_tot > 0 else "Fără absențe (0)"
                        
                        media_val = ws.cell(row=s_row, column=start_col + 20).value
                        media_str = safe_float_str(media_val)
                        
                        rows_data.append({
                            "Disciplină / Modul": s_name,
                            "Note & Date": ", ".join(notes) if notes else "Fără note",
                            "Absențe Detaliate (Total / Nem / Mot)": abs_str_formatted,
                            "Medie": media_str
                        })
                    st.dataframe(rows_data, use_container_width=True, hide_index=True)
                    _academic_payload.extend(rows_data)
                st.markdown("#### 🧭 Purtare pe intervalele de cursuri")
                if _student_conduct_rows is not None:
                    st.dataframe(_student_conduct_rows, use_container_width=True, hide_index=True)
                    _academic_payload.append({"purtare_intervale": _student_conduct_rows})
                else:
                    st.info("Notarea pe intervale nu este disponibilă pentru afișare în acest moment.")
                st.info(CONDUCT_ANNUAL_NOTICE)
                _academic_fingerprint=hashlib.sha256(
                    json.dumps(_academic_payload,ensure_ascii=False,sort_keys=True).encode("utf-8")
                ).hexdigest()
                if st.button(
                    "📱 Informează părintele despre actualizarea situației școlare",
                    type="primary",use_container_width=True,
                    key=f"notify_parent_school_state_{e_info[0]}",
                ):
                    _event,_created=ensure_notification(
                        recipient=RECIPIENT_PARENT,
                        event_type="SITUATIE_SCOLARA_ACTUALIZATA",
                        source_type="CATALOG",
                        source_id=normalize_student_key(e_info[3]),
                        source_revision=_academic_fingerprint,
                        student_key=normalize_student_key(e_info[3]),
                        title="Situația școlară a fost actualizată",
                        message="Situația școlară din Catalog Online a fost verificată și actualizată. Accesați Portalul Părinților pentru detalii.",
                    )
                    if _created:
                        _wa_links=_parent_whatsapp_links(e_info[3],_event.get("message") or "")
                        st.success("✅ Informarea a fost înregistrată în Portalul Părinților.")
                        for _idx,_wa in enumerate(_wa_links):
                            st.link_button(f"📲 Deschide WhatsApp pentru părinte {(_idx+1)}",_wa,use_container_width=True)
                    else:
                        st.info("ℹ️ Părintele a fost deja informat pentru această versiune a situației școlare.")
                wb.close()
            except Exception as ex:
                st.error(f"Eroare la citire fișă: {ex}")
    
    # --- TAB 6: CENTRALIZATOR CLASĂ ---
if tab5.open:
    with tab5:
        st.subheader("📈 Centralizator General Clasă (Situție Școlară & Premii)")
        col_c1, col_c2 = st.columns([2, 1])
        with col_c2:
            try:
                pdf_cent_bytes = generate_pdf_centralizator(selected_file)
                st.download_button("🖨️ Descarcă Centralizator PDF", data=pdf_cent_bytes, file_name="Centralizator_General_IX_TH.pdf", mime="application/pdf", use_container_width=True)
            except Exception as ex:
                st.error(f"Eroare PDF Centralizator: {ex}")
                
        if os.path.exists(selected_file):
            try:
                stats, sub_totals = calculate_all_class_stats(selected_file)
                c_data = []
                for s in stats:
                    c_data.append({
                        "Nr.": str(s['nr']),
                        "Nume și Prenume": s['nume'],
                        "Matricol": s['matr'],
                        "Media CG": safe_float_str(s['mcg']),
                        "Media TH": safe_float_str(s['mth']),
                        "Media Generală": safe_float_str(s['mg']),
                        "Nota Purtare": str(s['purtare']),
                        "Statut Școlar": s['statut'],
                        "Total Absențe": str(s['tot_abs']),
                        "Rang": s['rang'],
                        "Premiu": s['premiu']
                    })
                st.dataframe(c_data, use_container_width=True, hide_index=True)
                
                st.divider()
                col_lun1, col_lun2 = st.columns(2)
                with col_lun1:
                    try:
                        lunar_st_rows = calculate_lunar_student_absences(selected_file)
                        if lunar_st_rows:
                            excel_lun_st_bytes = generate_excel_bytes(lunar_st_rows, sheet_name="Absente Lunare Elevi")
                            st.download_button("📊 Descarcă Absențe Lunare pe Elevi (.xlsx)", data=excel_lun_st_bytes, file_name="Absente_Lunare_Elevi_IX_TH.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True)
                    except Exception as ex:
                        st.error(f"Eroare Excel Absențe Lunare Elevi: {ex}")
    
                with col_lun2:
                    try:
                        lunar_sub_rows = calculate_lunar_subject_absences(selected_file)
                        if lunar_sub_rows:
                            excel_lun_sub_bytes = generate_excel_bytes(lunar_sub_rows, sheet_name="Absente Lunare Discipline")
                            st.download_button("📊 Descarcă Absențe Lunare pe Discipline (.xlsx)", data=excel_lun_sub_bytes, file_name="Absente_Lunare_Discipline_IX_TH.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True)
                    except Exception as ex:
                        st.error(f"Eroare Excel Absențe Lunare Discipline: {ex}")
    
                # Raport separat pentru o singura luna a anului scolar configurat.
                st.markdown("#### 📅 Raport absențe pentru o lună selectată")
                month_options = {name.split(" ")[0]: (code, int(name.split(" ")[1])) for code, name in MONTH_DEFS}
                col_month, col_year = st.columns(2)
                with col_month:
                    selected_month_name = st.selectbox("Selectează luna", list(month_options), key="abs_disc_month")
                with col_year:
                    selected_report_year = st.selectbox(
                        "Selectează anul",
                        sorted({year for _, year in month_options.values()}),
                        key="abs_disc_year",
                    )
                selected_code, expected_year = month_options[selected_month_name]
                valid_month_year = selected_report_year == expected_year
                if not valid_month_year:
                    st.info("Luna și anul selectate nu aparțin anului școlar configurat. Selectează o combinație validă.")
                if st.button("📊 Generează raport absențe lunar", key="generate_abs_disc_single_month", disabled=not valid_month_year):
                    if valid_month_year:
                        try:
                            monthly_rows = calculate_lunar_subject_absences(selected_file)
                            month_label = f"{selected_month_name} {selected_report_year}"
                            monthly_columns = [
                                "Categorie", "Disciplină / Modul",
                                f"{month_label} - Nemotivate Clasă",
                                f"{month_label} - Motivate Clasă",
                                f"{month_label} - Total Clasă",
                            ]
                            if monthly_rows:
                                report_rows = [{key: row[key] for key in monthly_columns} for row in monthly_rows]
                                st.session_state["abs_disc_monthly_download"] = (
                                    generate_excel_bytes(report_rows, sheet_name="Absente Discipline Lunar"),
                                    f"Absente_Discipline_{selected_month_name}_{selected_report_year}_IX_TH.xlsx",
                                    selected_month_name,
                                    selected_report_year,
                                )
                            else:
                                st.error("Raportul nu a putut fi calculat. Nu a fost generat niciun fișier.")
                        except Exception as ex:
                            st.error(f"Eroare la generarea raportului lunar: {ex}")
                if "abs_disc_monthly_download" in st.session_state:
                    monthly_bytes, monthly_filename, generated_month, generated_year = st.session_state["abs_disc_monthly_download"]
                    if valid_month_year and (generated_month, generated_year) == (selected_month_name, selected_report_year):
                        st.download_button(
                            "⬇️ Descarcă raportul lunar (.xlsx)",
                            data=monthly_bytes,
                            file_name=monthly_filename,
                            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                            use_container_width=True,
                        )
    
                st.subheader("📊 Centralizator Absențe pe Discipline și Module")
                st.caption("Generează raportul sintetic al absențelor defalcat pe fiecare disciplină în parte cu totalurile la nivel de clasă.")
                
                show_abs_cent = st.checkbox("Afișează Centralizator Absențe pe Discipline", value=True, key="chk_show_abs_cent")
                
                if show_abs_cent:
                    abs_by_sub_rows = []
                    tot_class_nem = 0
                    tot_class_mot = 0
                    
                    for cat_name, sub_list in [("Cultură Generală", DISCIPLINE_CG), ("Module Tehnologice", MODULE_TH)]:
                        for s_name, _ in sub_list:
                            s_info = sub_totals.get((cat_name, s_name), {'nem': 0, 'mot': 0, 'tot': 0})
                            tot_class_nem += s_info['nem']
                            tot_class_mot += s_info['mot']
                            abs_by_sub_rows.append({
                                "Categorie": cat_name,
                                "Disciplină / Modul": s_name,
                                "Absențe Nemotivate Clasă": s_info['nem'],
                                "Absențe Motivate Clasă": s_info['mot'],
                                "Total Absențe Clasă": s_info['tot']
                            })
                    
                    tot_class_all = tot_class_nem + tot_class_mot
                    abs_by_sub_rows.append({
                        "Categorie": "TOTAL CLASĂ",
                        "Disciplină / Modul": "TOTAL GENERAL CLASĂ",
                        "Absențe Nemotivate Clasă": tot_class_nem,
                        "Absențe Motivate Clasă": tot_class_mot,
                        "Total Absențe Clasă": tot_class_all
                    })
                    
                    st.dataframe(abs_by_sub_rows, use_container_width=True, hide_index=True)
                
                st.divider()
                st.subheader("🔐 Coduri PIN Confidențiale Părinți")
                st.caption("Fișierul cu codurile de acces necesare părinților pentru autentificare în portalul lor.")
                
                col_p1, col_p2 = st.columns([3, 1])
                with col_p2:
                    try:
                        pdf_pins_bytes = generate_pdf_pins(selected_file)
                        st.download_button("🖨️ Descarcă Listă PIN-uri (PDF)", data=pdf_pins_bytes, file_name="Lista_Coduri_PIN_Parinti_IX_TH.pdf", mime="application/pdf", use_container_width=True)
                    except Exception as ex:
                        st.error(f"Eroare PDF PIN-uri: {ex}")
                
                pin_display_data = []
                for idx, e in enumerate(ELEVI):
                    pin_display_data.append({
                        "Nr.": str(e[0]),
                        "Nume și Prenume Elev": e[1],
                        "Număr Matricol": e[3],
                        "COD PIN ACCES PĂRINTE": e[4] if len(e)>4 else "1234"
                    })
                st.dataframe(pin_display_data, use_container_width=True, hide_index=True)
            except Exception as ex:
                st.error(f"Eroare la citire centralizator: {ex}")
    
    # --- TAB 7: RAPORT DIRIGINTE ---
if tab6.open:
    with tab6:
        from diriginte_report_view import render_diriginte_interval_report
        render_diriginte_interval_report(get_required_secret("GITHUB_TOKEN"), student_names={normalize_student_key(e[3]): e[1] for e in ELEVI})
        st.divider()
        st.subheader("📋 Raport Sintetic al Dirigintelui")
        col_r1, col_r2 = st.columns([3, 1])
        with col_r2:
            try:
                pdf_rap_bytes = generate_pdf_raport(selected_file)
                st.download_button("🖨️ Descarcă Raport PDF", data=pdf_rap_bytes, file_name="Raport_Diriginte_IX_TH.pdf", mime="application/pdf", use_container_width=True)
            except Exception as ex:
                st.error(f"Eroare PDF Raport: {ex}")
                
        if os.path.exists(selected_file):
            try:
                stats, sub_totals = calculate_all_class_stats(selected_file)
                tot_el = len(stats)
                promovati = [s for s in stats if s['statut'] == "Promovat"]
                promov_str = f"{len(promovati)}/{tot_el} ({(len(promovati)/tot_el*100):.1f}%)" if tot_el else "-"
                
                valid_mgs = [s['mg'] for s in stats if s['mg'] is not None]
                med_clasa = f"{(sum(valid_mgs)/len(valid_mgs)):.2f}" if valid_mgs else "-"
                med_purt = f"{(sum(s['purtare'] for s in stats)/tot_el):.2f}" if tot_el else "10.00"
                tot_abs_sum = sum(s['tot_abs'] for s in stats)
                tot_abs_str = f"{tot_abs_sum}"
    
                st.markdown("#### 📊 Indicatori Cheie de Performanță Clasă")
                m1, m2, m3, m4, m5 = st.columns(5)
                m1.metric("Total Elevi", str(tot_el))
                m2.metric("Promovabilitate", promov_str)
                m3.metric("Media Clasei", med_clasa)
                m4.metric("Media Purtare", med_purt)
                m5.metric("Total Absențe", tot_abs_str)
                
                st.divider()
                st.markdown("#### 📊 Raport Centralizat al Absențelor pe Discipline (Include Ultimul Rând - Total Clasă)")
                abs_rap_rows = []
                tot_class_nem = 0
                tot_class_mot = 0
                
                for cat_name, sub_list in [("Cultură Generală", DISCIPLINE_CG), ("Module Tehnologice", MODULE_TH)]:
                    for s_name, _ in sub_list:
                        s_info = sub_totals.get((cat_name, s_name), {'nem': 0, 'mot': 0, 'tot': 0})
                        tot_class_nem += s_info['nem']
                        tot_class_mot += s_info['mot']
                        abs_rap_rows.append({
                            "Categorie": cat_name,
                            "Disciplină / Modul": s_name,
                            "Absențe Nemotivate Clasă": s_info['nem'],
                            "Absențe Motivate Clasă": s_info['mot'],
                            "Total Absențe Clasă": s_info['tot']
                        })
                
                tot_class_all = tot_class_nem + tot_class_mot
                abs_rap_rows.append({
                    "Categorie": "TOTAL CLASĂ",
                    "Disciplină / Modul": "TOTAL GENERAL CLASĂ",
                    "Absențe Nemotivate Clasă": tot_class_nem,
                    "Absențe Motivate Clasă": tot_class_mot,
                    "Total Absențe Clasă": tot_class_all
                })
                st.dataframe(abs_rap_rows, use_container_width=True, hide_index=True)
                try:
                    excel_abs_bytes = generate_excel_bytes(abs_rap_rows, sheet_name="Absente Discipline")
                    st.download_button("📊 Descarcă Raport Centralizat Absențe (.xlsx)", data=excel_abs_bytes, file_name="Raport_Centralizat_Absente_Discipline_IX_TH.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True)
                except Exception as ex:
                    st.error(f"Eroare la generare Excel: {ex}")
                
                st.divider()
                st.markdown(f"#### 🏆 Clasament Complet Elevi în Funcție de Absențe ({len(ELEVI)} Elevi)")
                
                sort_criterion = st.radio("Criteriu Sortare Clasament Absențe:", ["După Total Absențe (Descrescător)", "După Absențe Nemotivate (Descrescător)"], horizontal=True, key="sort_crit_abs")
                
                if "Nemotivate" in sort_criterion:
                    sorted_abs_stats = sorted(stats, key=lambda x: (x['abs_nem'], x['tot_abs']), reverse=True)
                else:
                    sorted_abs_stats = sorted(stats, key=lambda x: (x['tot_abs'], x['abs_nem']), reverse=True)
                    
                rank_abs_rows = []
                for r_idx, s in enumerate(sorted_abs_stats):
                    max_sub_str = f"{s['max_sub']}"
                    max_sub_det = f"{s['max_sub_info']['tot']} tot ({s['max_sub_info']['nem']} nem. / {s['max_sub_info']['mot']} mot.)" if s['max_sub_info']['tot'] > 0 else "0 absențe"
                    rank_abs_rows.append({
                        "Loc Absențe": r_idx + 1,
                        "Nume și Prenume Elev": s['nume'],
                        "Matricol": s['matr'],
                        "Total Absențe": s['tot_abs'],
                        "Absențe Nemotivate": s['abs_nem'],
                        "Absențe Motivate": s['abs_mot'],
                        "Disciplina cu Cele Mai Multe Absențe": max_sub_str,
                        "Absențe la Disciplina Maximă": max_sub_det
                    })
                st.dataframe(rank_abs_rows, use_container_width=True, hide_index=True)
                
                sorted_tot_stats = sorted(stats, key=lambda x: (x['tot_abs'], x['abs_nem']), reverse=True)
                rank_tot_rows = []
                for r_idx, s in enumerate(sorted_tot_stats):
                    max_sub_str = f"{s['max_sub']}"
                    max_sub_det = f"{s['max_sub_info']['tot']} tot ({s['max_sub_info']['nem']} nem. / {s['max_sub_info']['mot']} mot.)" if s['max_sub_info']['tot'] > 0 else "0 absențe"
                    rank_tot_rows.append({
                        "Loc Absențe": r_idx + 1,
                        "Nume și Prenume Elev": s['nume'],
                        "Matricol": s['matr'],
                        "Total Absențe": s['tot_abs'],
                        "Absențe Nemotivate": s['abs_nem'],
                        "Absențe Motivate": s['abs_mot'],
                        "Disciplina cu Cele Mai Multe Absențe": max_sub_str,
                        "Absențe la Disciplina Maximă": max_sub_det
                    })
    
                sorted_nem_stats = sorted(stats, key=lambda x: (x['abs_nem'], x['tot_abs']), reverse=True)
                rank_nem_rows = []
                for r_idx, s in enumerate(sorted_nem_stats):
                    max_sub_str = f"{s['max_sub']}"
                    max_sub_det = f"{s['max_sub_info']['tot']} tot ({s['max_sub_info']['nem']} nem. / {s['max_sub_info']['mot']} mot.)" if s['max_sub_info']['tot'] > 0 else "0 absențe"
                    rank_nem_rows.append({
                        "Loc Absențe": r_idx + 1,
                        "Nume și Prenume Elev": s['nume'],
                        "Matricol": s['matr'],
                        "Total Absențe": s['tot_abs'],
                        "Absențe Nemotivate": s['abs_nem'],
                        "Absențe Motivate": s['abs_mot'],
                        "Disciplina cu Cele Mai Multe Absențe": max_sub_str,
                        "Absențe la Disciplina Maximă": max_sub_det
                    })
    
                col_ex1, col_ex2 = st.columns(2)
                with col_ex1:
                    try:
                        excel_tot_bytes = generate_excel_bytes(rank_tot_rows, sheet_name="Clasament Total Absente")
                        st.download_button("📊 Descarcă Clasament după Total Absențe (.xlsx)", data=excel_tot_bytes, file_name="Clasament_Elevi_Dupa_Total_Absente_IX_TH.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True)
                    except Exception as ex:
                        st.error(f"Eroare la generare Excel: {ex}")
    
                with col_ex2:
                    try:
                        excel_nem_bytes = generate_excel_bytes(rank_nem_rows, sheet_name="Clasament Absente Nemotivate")
                        st.download_button("📊 Descarcă Clasament după Absențe Nemotivate (.xlsx)", data=excel_nem_bytes, file_name="Clasament_Elevi_Dupa_Absente_Nemotivate_IX_TH.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", use_container_width=True)
                    except Exception as ex:
                        st.error(f"Eroare la generare Excel: {ex}")
    
                st.divider()
                st.markdown("#### 📈 Distribuția Mediilor Generale")
                transe = [
                    ("Medii = 10.00", lambda m: m == 10.0),
                    ("Medii 9.00 - 9.99", lambda m: 9.0 <= m < 10.0),
                    ("Medii 8.00 - 8.99", lambda m: 8.0 <= m < 9.0),
                    ("Medii 7.00 - 7.99", lambda m: 7.0 <= m < 8.0),
                    ("Medii 6.00 - 6.99", lambda m: 6.0 <= m < 7.0),
                    ("Medii 5.00 - 5.99", lambda m: 5.0 <= m < 6.0),
                    ("Medii sub 5.00", lambda m: m < 5.0)
                ]
                
                d_rows = []
                for label, cond in transe:
                    cnt = sum(1 for m in valid_mgs if cond(m))
                    pond = f"{(cnt/len(valid_mgs)*100):.1f}%" if valid_mgs else "0%"
                    d_rows.append({
                        "Tranșă Medie": label,
                        "Număr Elevi": str(cnt),
                        "Pondere (%)": pond
                    })
                st.dataframe(d_rows, use_container_width=True, hide_index=True)
                
                st.markdown("#### 🏆 Top 5 Elevi ai Clasei")
                top_students = sorted([s for s in stats if s['mg'] is not None], key=lambda x: x['mg'], reverse=True)[:5]
                top_rows = []
                for r_idx, s in enumerate(top_students):
                    top_rows.append({
                        "Loc": r_idx + 1,
                        "Nume și Prenume": s['nume'],
                        "Matricol": s['matr'],
                        "Media CG": safe_float_str(s['mcg']),
                        "Media TH": safe_float_str(s['mth']),
                        "Media Generală": safe_float_str(s['mg']),
                        "Distincție": s['premiu']
                    })
                if top_rows:
                    st.dataframe(top_rows, use_container_width=True, hide_index=True)
                else:
                    st.info("ℹ️ Nu există încă elevi cu medii calculate pentru afișarea clasamentului.")
            except Exception as ex:
                st.error(f"Eroare la citire raport: {ex}")
    
    # --- TAB 8: GESTIUNE ELEVI ---
if tab7.open:
    with tab7:
        st.subheader("👥 GESTIUNE ELEVI — Date Personale, Părinți & Situații Speciale")
        st.caption("Meniu administrativ pentru introducerea, modificarea și exportul datelor generale ale elevilor din clasă.")
        
        gest_data = load_gestiune_data()
        try:
            wb_identity_check = openpyxl.load_workbook(selected_file, data_only=False)
            validate_student_identity_consistency(wb_identity_check, gest_data)
            wb_identity_check.close()
        except Exception as ex:
            try:
                wb_identity_check.close()
            except Exception:
                pass
            st.error(
                "Gestiunea elevilor a fost blocată deoarece JSON și catalogul Excel "
                f"nu sunt perfect aliniate: {ex}"
            )
            st.stop()
        
        op_gest = st.radio(
            "Alegeți operațiunea dorită:",
            ["✏️ Modificare Date Elev Existent", "➕ Adăugare Elev Nou în Clasă", "🔄 Transfer/Retragere Elev", "↩️ Anulare adăugare greșită"],
            horizontal=True,
            key="radio_op_gest"
        )
        
        st.divider()
        
        if op_gest == "✏️ Modificare Date Elev Existent":
            if gest_data:
                sel_st_idx = st.selectbox(
                    "Selectează Elevul de Modificat:",
                    range(len(gest_data)),
                    format_func=lambda i: f"{i+1}. {gest_data[i].get('nume_complet', '')} [{gest_data[i].get('status_scolar', 'ACTIV')}] (RM/PG {gest_data[i].get('matricol', '')})",
                    key="sel_st_mod"
                )
                st_curr = gest_data[sel_st_idx]
                
                with st.form("form_edit_elev"):
                    st.markdown("#### 1. 🆔 Identificare & Școlar")
                    c1, c2, c3 = st.columns(3)
                    with c1:
                        e_nume = st.text_input("Nume de Familie:", value=st_curr.get("nume", ""))
                        e_initiala = st.text_input("Inițiala Tatălui:", value=st_curr.get("initiala", ""))
                        e_prenume = st.text_input("Prenume:", value=st_curr.get("prenume", ""))
                    with c2:
                        e_nr_matr = st.text_input("NR. MATR.:", value=str(st_curr.get("rand_excel", "")))
                        e_rm_pg = st.text_input("RM/PG:", value=st_curr.get("matricol", ""))
                        e_cnp = st.text_input("Cod Numeric Personal (CNP):", value=st_curr.get("cnp", ""))
                        e_tel = st.text_input("Telefon Elev:", value=st_curr.get("telefon", ""))
                    with c3:
                        e_nat = st.text_input("Naționalitate:", value=st_curr.get("nationalitate", "Română"))
                        e_cet = st.text_input(
                            "Cetățenie:", value=st_curr.get("cetatenie") or "Română",
                            help="Distinctă de naționalitate și de etnie; pentru clasa IX TH este precompletată Română.",
                        )
                        e_etn = st.text_input("Etnie:", value=st_curr.get("etnie", "Română"))
                        e_pin = st.text_input("PIN Acces Părinte:", value=st_curr.get("pin", "1234"))
    
                    st.markdown("#### 2. 🏠 Adresă Domiciliu")
                    a1, a2, a3 = st.columns(3)
                    with a1:
                        e_loc = st.text_input("Localitate:", value=st_curr.get("localitate", "Turda"))
                        e_jud = st.text_input("Județ:", value=st_curr.get("judet", "Cluj"))
                    with a2:
                        e_str = st.text_input("Stradă:", value=st_curr.get("strada", ""))
                        e_nr = st.text_input("Număr Stradă:", value=st_curr.get("numar_strada", ""))
                    with a3:
                        e_bl = st.text_input("Bloc:", value=st_curr.get("bloc", ""))
                        e_apt = st.text_input("Apartament:", value=st_curr.get("apartament", ""))
    
                    st.markdown("#### 3. 👨‍👩‍👧 Informații Părinți & Plecări Străinătate")
                    m1, m2 = st.columns(2)
                    with m1:
                        e_nume_m = st.text_input("Nume și Prenume Mamă:", value=st_curr.get("nume_mama", ""))
                        e_tel_m = st.text_input("Telefon Mamă:", value=st_curr.get("telefon_mama", ""))
                        e_m_plec = st.checkbox("Mamă plecată în străinătate", value=st_curr.get("mama_plecata", False))
                        e_tara_m = st.text_input("Țara unde este plecată mama:", value=st_curr.get("tara_mama", ""))
                    with m2:
                        e_nume_t = st.text_input("Nume și Prenume Tată:", value=st_curr.get("nume_tata", ""))
                        e_tel_t = st.text_input("Telefon Tată:", value=st_curr.get("telefon_tata", ""))
                        e_t_plec = st.checkbox("Tată plecat în străinătate", value=st_curr.get("tata_plecat", False))
                        e_tara_t = st.text_input("Țara unde este plecat tatăl:", value=st_curr.get("tara_tata", ""))
    
                    st.markdown("##### 👤 Persoana care îngrijește copilul")
                    p1, p2 = st.columns(2)
                    with p1:
                        e_ingrijitor_nume = st.text_input("Nume și prenume persoană care îngrijește copilul:", value=st_curr.get("ingrijitor_nume", ""))
                    with p2:
                        e_ingrijitor_telefon = st.text_input("Telefon de contact persoană care îngrijește copilul:", value=st_curr.get("ingrijitor_telefon", ""))
    
                    e_revenit_strainatate = st.checkbox("Copil revenit în țară după o ședere în străinătate mai mare de un an", value=st_curr.get("revenit_strainatate_peste_un_an", False))
                    opt_parinte_unic = ["Nu", "Mama", "Tata"]
                    valoare_unic = st_curr.get("parinte_unic_sustinator_plecat_tip", "Nu")
                    if valoare_unic not in opt_parinte_unic:
                        valoare_unic = "Nespecificat" if st_curr.get("parinte_unic_sustinator_plecat") else "Nu"
                    opt_parinte_unic_ui = opt_parinte_unic + (["Nespecificat"] if valoare_unic == "Nespecificat" else [])
                    e_parinte_unic_tip = st.selectbox(
                        "Părinte unic susținător plecat în străinătate:",
                        opt_parinte_unic_ui,
                        index=opt_parinte_unic_ui.index(valoare_unic),
                        help="Nespecificat păstrează o bifă veche până la identificarea părintelui, fără a inventa Mama/Tata.",
                    )
                    opt_stare = ["Căsătoriți", "Divorțați", "Văduvie"]
                    stare_curenta = st_curr.get("stare_civila_parinti", "Căsătoriți")
                    e_stare_civila = st.selectbox(
                        "Starea civilă a părinților:",
                        opt_stare, index=opt_stare.index(stare_curenta) if stare_curenta in opt_stare else 0,
                    )
                    opt_locuire = ["Nespecificat", "Mama", "Tata", "Bunici", "Rude până la gradul IV", "Plasament", "Pe cont propriu"]
                    locuire_curenta = st_curr.get("locuieste_cu", "Nespecificat")
                    e_locuieste_cu = st.selectbox(
                        "În momentul de față copilul locuiește cu:",
                        opt_locuire, index=opt_locuire.index(locuire_curenta) if locuire_curenta in opt_locuire else 0,
                    )
    
                    st.markdown("#### 4. 🩺 Situații Speciale, Burse & CES (Bife)")
                    b1, b2, b3 = st.columns(3)
                    with b1:
                        e_ces = st.checkbox(
                            "Bursă pentru Elev cu Cerințe Educaționale Speciale (CES)",
                            value=st_curr.get("ces", False), help="Apare în portal ca sprijin CES.",
                        )
                        e_orfan = st.checkbox("Bursă pentru Elev Orfan", value=st_curr.get("orfan", False))
                    with b2:
                        e_plas = st.checkbox("Bursă Elev aflat în Plasament", value=st_curr.get("plasament", False))
                        e_bmed = st.checkbox("Bursă Socială Medicală", value=st_curr.get("bursa_medicala", False))
                    with b3:
                        e_bven = st.checkbox("Bursă Socială pe bază de Venit", value=st_curr.get("bursa_venit", False))
    
                    btn_save_edit = st.form_submit_button("💾 Salvează Date Elev", type="primary", use_container_width=True)
                    if btn_save_edit:
                        n_full = f"{e_nume.strip()} {e_initiala.strip()} {e_prenume.strip()}".replace("  ", " ").strip()
                        original_student = dict(st_curr)
                        old_elev_info = (
                            st_curr.get("id"),
                            st_curr.get("nume_complet", ""),
                            st_curr.get("rand_excel", ""),
                            st_curr.get("matricol", ""),
                            str(st_curr.get("pin", ""))
                        )
                        try:
                            excel_backup = prepare_student_identity_edit(
                                selected_file, old_elev_info, n_full, e_nr_matr, e_rm_pg
                            )
                        except Exception as ex:
                            st.error(f"Modificarea a fost oprită înainte de salvare: {ex}")
                            st.stop()
                        st_curr.update({
                            "nume": e_nume.strip(),
                            "initiala": e_initiala.strip(),
                            "prenume": e_prenume.strip(),
                            "nume_complet": n_full,
                            "rand_excel": e_nr_matr.strip(),
                            "matricol": e_rm_pg.strip(),
                            "cnp": e_cnp.strip(),
                            "telefon": e_tel.strip(),
                            "nationalitate": e_nat.strip(),
                            "cetatenie": e_cet.strip() or "Română",
                            "etnie": e_etn.strip(),
                            "pin": e_pin.strip(),
                            "localitate": e_loc.strip(),
                            "judet": e_jud.strip(),
                            "strada": e_str.strip(),
                            "numar_strada": e_nr.strip(),
                            "bloc": e_bl.strip(),
                            "apartament": e_apt.strip(),
                            "nume_mama": e_nume_m.strip(),
                            "telefon_mama": e_tel_m.strip(),
                            "mama_plecata": e_m_plec,
                            "tara_mama": e_tara_m.strip(),
                            "nume_tata": e_nume_t.strip(),
                            "telefon_tata": e_tel_t.strip(),
                            "tata_plecat": e_t_plec,
                            "tara_tata": e_tara_t.strip(),
                            "ingrijitor_nume": e_ingrijitor_nume.strip(),
                            "ingrijitor_telefon": e_ingrijitor_telefon.strip(),
                            "revenit_strainatate_peste_un_an": e_revenit_strainatate,
                            "parinte_unic_sustinator_plecat": e_parinte_unic_tip != "Nu",
                            "parinte_unic_sustinator_plecat_tip": e_parinte_unic_tip,
                            "stare_civila_parinti": e_stare_civila,
                            "locuieste_cu": e_locuieste_cu,
                            "ces": e_ces,
                            "orfan": e_orfan,
                            "plasament": e_plas,
                            "bursa_medicala": e_bmed,
                            "bursa_venit": e_bven
                        })
                        if not push_to_github(selected_file):
                            shutil.copy2(excel_backup, selected_file)
                            st_curr.clear()
                            st_curr.update(original_student)
                            st.warning("⚠️ Excel nu a fost sincronizat. Copia originală a fost restaurată, iar JSON nu a fost modificat.")
                        elif save_gestiune_data(gest_data):
                            try:
                                os.remove(excel_backup)
                            except Exception:
                                pass
                            st.success(f"✅ Datele elevului {n_full} au fost salvate și sincronizate cu succes!")
                            st.rerun()
                        else:
                            st.error("⚠️ Excel a fost sincronizat, dar JSON nu a fost confirmat. Gestiunea elevilor va fi blocată la următoarea verificare de consistență.")
    
        elif op_gest == "➕ Adăugare Elev Nou în Clasă":
            with st.form("form_add_elev"):
                st.markdown("#### Introduceți Datele Noului Elev")
                a1, a2, a3 = st.columns(3)
                with a1:
                    add_nume = st.text_input("Nume de Familie:")
                    add_init = st.text_input("Inițiala Tatălui:")
                    add_prenume = st.text_input("Prenume:")
                with a2:
                    next_id = max([d.get("id", 0) for d in gest_data] or [0]) + 1
                    add_nr_matr = st.text_input("NR. MATR. (atribuit de școală):")
                    add_rm_pg = st.text_input("RM/PG (atribuit de școală):")
                    add_cnp = st.text_input("CNP (13 cifre):")
                    add_tel = st.text_input("Telefon Elev:")
                with a3:
                    add_pin = st.text_input("Cod PIN Acces Părinte:", value=str(1000 + next_id))
                    add_nat = st.text_input("Naționalitate:", value="Română")
                    add_cet = st.text_input(
                        "Cetățenie:", value="Română",
                        help="Precompletată cu Română; modificați numai dacă elevul are altă cetățenie.",
                    )
                    add_etn = st.text_input("Etnie:", value="Română")
                    
                btn_add = st.form_submit_button("➕ Adaugă Elev în Clasă", type="primary", use_container_width=True)
                if btn_add:
                    if not add_nume.strip() or not add_prenume.strip() or not add_nr_matr.strip() or not add_rm_pg.strip():
                        st.error("Numele, prenumele, NR. MATR. și RM/PG sunt obligatorii!")
                    else:
                        n_full = f"{add_nume.strip()} {add_init.strip()} {add_prenume.strip()}".replace("  ", " ").strip()
                        new_item = {
                            "id": next_id,
                            "rand_excel": add_nr_matr.strip(),
                            "matricol": add_rm_pg.strip(),
                            "pin": add_pin.strip(),
                            "nume": add_nume.strip(),
                            "initiala": add_init.strip(),
                            "prenume": add_prenume.strip(),
                            "nume_complet": n_full,
                            "cnp": add_cnp.strip(),
                            "telefon": add_tel.strip(),
                            "localitate": "Turda",
                            "judet": "Cluj",
                            "strada": "",
                            "numar_strada": "",
                            "bloc": "",
                            "apartament": "",
                            "nume_mama": "",
                            "telefon_mama": "",
                            "mama_plecata": False,
                            "tara_mama": "",
                            "nume_tata": "",
                            "telefon_tata": "",
                            "tata_plecat": False,
                            "tara_tata": "",
                            "ingrijitor_nume": "",
                            "ingrijitor_telefon": "",
                            "revenit_strainatate_peste_un_an": False,
                            "parinte_unic_sustinator_plecat": False,
                            "parinte_unic_sustinator_plecat_tip": "Nu",
                            "stare_civila_parinti": "Căsătoriți",
                            "locuieste_cu": "Nespecificat",
                            "nationalitate": add_nat.strip(),
                            "cetatenie": add_cet.strip() or "Română",
                            "etnie": add_etn.strip(),
                            "ces": False,
                            "orfan": False,
                            "plasament": False,
                            "bursa_medicala": False,
                            "bursa_venit": False,
                            "status_scolar": "ACTIV",
                            "istoric_miscare": [{
                                "tip": "ADAUGAT",
                                "data": datetime.datetime.now(
                                    ZoneInfo("Europe/Bucharest")
                                ).strftime("%Y-%m-%d"),
                            }]
                        }
                        excel_backup = None
                        try:
                            excel_backup, _new_row = prepare_student_addition(
                                selected_file,
                                gest_data,
                                n_full,
                                add_nr_matr,
                                add_rm_pg,
                            )
                        except Exception as ex:
                            st.error(f"Adăugarea a fost oprită înainte de salvare: {ex}")
                        else:
                            if not push_to_github(selected_file):
                                shutil.copy2(excel_backup, selected_file)
                                st.warning(
                                    "⚠️ Excel nu a fost sincronizat. Copia originală a fost restaurată, "
                                    "iar JSON nu a fost modificat."
                                )
                            else:
                                gest_data.append(new_item)
                                if save_gestiune_data(gest_data):
                                    try:
                                        os.remove(excel_backup)
                                    except Exception:
                                        pass
                                    st.success(
                                        f"✅ Elevul {n_full} a fost adăugat în catalog și în gestiune "
                                        "și sincronizarea a fost confirmată."
                                    )
                                    st.rerun()
                                else:
                                    gest_data.pop()
                                    st.error(
                                        "⚠️ Excel a fost sincronizat, dar JSON nu a fost confirmat. "
                                        "Gestiunea elevilor va fi blocată la următoarea verificare de consistență."
                                    )
    
        elif op_gest == "🔄 Transfer/Retragere Elev":
            if gest_data:
                sel_status_idx = st.selectbox(
                    "Selectează elevul:",
                    range(len(gest_data)),
                    format_func=lambda i: (
                        f"{i+1}. {gest_data[i].get('nume_complet', '')} "
                        f"[{gest_data[i].get('status_scolar', 'ACTIV')}] "
                        f"(RM/PG {gest_data[i].get('matricol', '')})"
                    ),
                    key="sel_st_status"
                )
                status_item = gest_data[sel_status_idx]
                status_curent = str(status_item.get("status_scolar", "ACTIV")).upper()
                status_options = ["ACTIV", "TRANSFERAT", "RETRAS"]
                status_index = status_options.index(status_curent) if status_curent in status_options else 0
                status_nou = st.selectbox(
                    "Stare școlară:",
                    status_options,
                    index=status_index,
                    key="status_scolar_nou"
                )
                st.info(
                    "Schimbarea stării nu șterge elevul și nu modifică notele, mediile, "
                    "absențele, NR. MATR. sau RM/PG."
                )
                if st.button("💾 Salvează starea școlară", type="primary", use_container_width=True):
                    status_vechi = status_item.get("status_scolar")
                    istoric_vechi = list(status_item.get("istoric_miscare", []))
                    status_item["status_scolar"] = status_nou
                    if status_nou != status_curent:
                        istoric = list(status_item.get("istoric_miscare", []))
                        istoric.append({
                            "tip": status_nou,
                            "data": datetime.datetime.now(
                                ZoneInfo("Europe/Bucharest")
                            ).strftime("%Y-%m-%d"),
                        })
                        status_item["istoric_miscare"] = istoric
                    if save_gestiune_data(gest_data):
                        st.success(
                            f"✅ Starea elevului {status_item.get('nume_complet')} a fost actualizată la {status_nou}. "
                            "Istoricul școlar a rămas neschimbat."
                        )
                        st.rerun()
                    else:
                        if status_vechi is None:
                            status_item.pop("status_scolar", None)
                        else:
                            status_item["status_scolar"] = status_vechi
                        if istoric_vechi:
                            status_item["istoric_miscare"] = istoric_vechi
                        else:
                            status_item.pop("istoric_miscare", None)
                        st.warning(
                            "⚠️ Modificarea stării nu a fost confirmată în repository-ul privat. "
                            "Datele încărcate în sesiunea curentă au fost restaurate."
                        )
    
        elif op_gest == "↩️ Anulare adăugare greșită":
            if gest_data:
                last_index = len(gest_data) - 1
                last_item = gest_data[last_index]
                st.warning(
                    "Această operație este destinată exclusiv anulării ultimei înregistrări introduse din greșeală. "
                    "Este refuzată dacă elevul are deja note, absențe sau alte date școlare."
                )
                st.write(
                    f"Ultima înregistrare: **{last_item.get('nume_complet', '')}** "
                    f"(NR. MATR. {last_item.get('rand_excel', '')}, RM/PG {last_item.get('matricol', '')})"
                )
                confirm_cancel = st.checkbox(
                    "Confirm că această înregistrare a fost introdusă din greșeală și trebuie anulată.",
                    key="confirm_cancel_last_student"
                )
                if st.button(
                    "↩️ Anulează ultima adăugare",
                    type="primary",
                    use_container_width=True,
                    disabled=not confirm_cancel
                ):
                    try:
                        excel_backup = prepare_last_student_cancellation(selected_file, gest_data, last_index)
                    except Exception as ex:
                        st.error(f"Anularea a fost oprită fără modificări: {ex}")
                    else:
                        if not push_to_github(selected_file):
                            shutil.copy2(excel_backup, selected_file)
                            st.warning(
                                "⚠️ Excel nu a fost sincronizat. Copia originală a fost restaurată, "
                                "iar JSON nu a fost modificat."
                            )
                        else:
                            removed = gest_data.pop()
                            if save_gestiune_data(gest_data):
                                try:
                                    os.remove(excel_backup)
                                except Exception:
                                    pass
                                st.success(
                                    f"✅ Adăugarea greșită pentru {removed.get('nume_complet', '')} a fost anulată "
                                    "în catalog și în gestiune."
                                )
                                st.rerun()
                            else:
                                gest_data.append(removed)
                                st.error(
                                    "⚠️ Excel a fost sincronizat, dar JSON nu a fost confirmat. "
                                    "Gestiunea elevilor va fi blocată la următoarea verificare de consistență."
                                )
    
        st.divider()
        st.markdown("#### 📋 Monitorizare copii cu părinți plecați / reveniți din străinătate")
        st.caption("Raport conform structurii modelului DAS 2026–2027. Sunt incluse numai cazurile relevante; informațiile neînregistrate rămân necompletate.")
        try:
            raport_das = generate_excel_monitorizare_das(gest_data)
            st.download_button(
                "📥 Descarcă Tabel monitorizare DAS 2026–2027 (.xlsx)",
                data=raport_das,
                file_name="Tabel_monitorizare_DAS_2026-2027.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
                key="download_monitorizare_das",
            )
        except Exception as ex:
            st.error(f"Eroare la generarea tabelului de monitorizare: {ex}")
    
        st.divider()
        st.markdown("#### 📊 Export Registru & Statistică Clasă (Excel — model ISJ Cluj)")
        col_g1, col_g2 = st.columns(2)
        with col_g1:
            try:
                excel_reg_bytes = generate_excel_registru_elevi(gest_data)
                st.download_button(
                    "📊 Descarcă Registru Date Elevi (.xlsx)",
                    data=excel_reg_bytes,
                    file_name="Registru_Gestiune_Elevi_IX_TH.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True
                )
            except Exception as ex:
                st.error(f"Eroare la generare Registru Excel: {ex}")
    
        with col_g2:
            try:
                excel_stat_bytes = generate_excel_statistica_clasa(gest_data)
                st.download_button(
                    "📊 Descarcă Statistica Clasa (.xlsx)",
                    data=excel_stat_bytes,
                    file_name="Statistica_Clasa_IX_TH_ISJ_Cluj_A4.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True
                )
            except Exception as ex:
                st.error(f"Eroare la generare Statistică Excel: {ex}")
    
    
    # --- TAB 9: DOCUMENTE ELEVI ---
if tab8.open:
    with tab8:
        st.subheader("📁 DOCUMENTE ELEVI — Centru documente")
        if st.button("🔄 Actualizează documentele elevului", key="refresh_student_documents"):
            _refresh_teacher_view()
        doc_student_idx = st.selectbox(
            "Selectează elevul:",
            range(len(ELEVI)),
            format_func=lambda i: elev_options[i],
            key="doc_student_preview",
        )
        doc_student = ELEVI[doc_student_idx]
    
        st.info(
            f"Elev selectat: **{doc_student[1]}** — RM/PG: **{doc_student[3]}**."
        )
    
        _doc_leave_panel=st.expander("🚪 Bilet de voie — verifică solicitarea", expanded=False, key="doc_leave_panel", on_change="rerun")
        if _doc_leave_panel.open:
            with _doc_leave_panel:
                try:
                    leave_request = get_leave_request_for_day(doc_student[3])
                    if not leave_request:
                        st.info("Nu există o solicitare de învoire pentru elevul selectat în ziua curentă.")
                    else:
                        leave_status = leave_request.get("status")
                        leave_status_labels = {
                            LEAVE_STATUS_PENDING: "⏳ ÎN AȘTEPTARE",
                            LEAVE_STATUS_REFUSED: "❌ REFUZATĂ",
                            LEAVE_STATUS_EXPIRED: "❌ EXPIRATĂ — CONSIDERATĂ REFUZATĂ",
                            LEAVE_STATUS_APPROVED: "✅ APROBATĂ",
                        }
                        st.markdown(f"**Stare:** {leave_status_labels.get(leave_status, leave_status)}")
                        st.markdown(
                            f"**Părinte/Reprezentant legal:** {leave_request.get('parent_name')}  \n"
                            f"**Data:** {leave_request.get('request_date')}  \n"
                            f"**Ora solicitată pentru plecare:** {leave_request.get('departure_time')}  \n"
                            f"**Motiv:** {leave_request.get('reason_label')}  \n"
                            f"**Revizia solicitării:** {leave_request.get('revision')}"
                        )
                        transmitted_raw = str(leave_request.get("transmitted_at_utc") or "")
                        if transmitted_raw:
                            try:
                                transmitted_dt = datetime.datetime.fromisoformat(transmitted_raw.replace("Z", "+00:00"))
                                if transmitted_dt.tzinfo is None:
                                    transmitted_dt = transmitted_dt.replace(tzinfo=datetime.timezone.utc)
                                transmitted_display = transmitted_dt.astimezone(
                                    ZoneInfo("Europe/Bucharest")
                                ).strftime("%d.%m.%Y, ora %H:%M")
                            except (ValueError, TypeError):
                                transmitted_display = transmitted_raw
                            st.caption(f"Ultima formulare transmisă: {transmitted_display}")
    
                        st.info(
                            "Biletul de voie permite exclusiv părăsirea unității la data și ora aprobate. "
                            "Nu reprezintă motivare/scutire și nu modifică automat absențele."
                        )
    
                        if leave_status == LEAVE_STATUS_PENDING:
                            col_leave_approve, col_leave_refuse = st.columns(2)
                            if col_leave_approve.button(
                                "✅ Aprobă învoirea",
                                type="primary",
                                use_container_width=True,
                                key=f"approve_leave_{leave_request['id']}_{leave_request['revision']}",
                            ):
                                try:
                                    result = approve_leave_request(
                                        student_rm_pg=doc_student[3],
                                        request_id=leave_request["id"],
                                        expected_revision=leave_request["revision"],
                                    )
                                    if result.get("status") == LEAVE_STATUS_APPROVED:
                                        st.success("Învoirea a fost aprobată și biletul de voie a fost generat.")
                                    elif result.get("status") == LEAVE_STATUS_EXPIRED:
                                        st.error(
                                            "Ora solicitată a fost atinsă sau depășită. Solicitarea este "
                                            "considerată refuzată și nu a fost generat niciun bilet de voie."
                                        )
                                    st.rerun()
                                except (DocumentStorageError, ValueError) as ex:
                                    st.error(f"Învoirea nu a putut fi aprobată: {ex}")
    
                            if col_leave_refuse.button(
                                "❌ Refuză învoirea",
                                use_container_width=True,
                                key=f"refuse_leave_{leave_request['id']}_{leave_request['revision']}",
                            ):
                                try:
                                    result = refuse_leave_request(
                                        student_rm_pg=doc_student[3],
                                        request_id=leave_request["id"],
                                        expected_revision=leave_request["revision"],
                                    )
                                    if result.get("status") == LEAVE_STATUS_EXPIRED:
                                        st.error(
                                            "Ora solicitată a fost atinsă sau depășită; solicitarea este "
                                            "considerată refuzată prin expirare."
                                        )
                                    else:
                                        st.success("Solicitarea de învoire a fost refuzată.")
                                    st.rerun()
                                except (DocumentStorageError, ValueError) as ex:
                                    st.error(f"Refuzul nu a putut fi înregistrat: {ex}")
    
                        elif leave_status == LEAVE_STATUS_REFUSED:
                            st.warning(
                                "Solicitarea a fost refuzată. Părintele o poate reformula în aceeași zi "
                                "pentru o oră viitoare."
                            )
                        elif leave_status == LEAVE_STATUS_EXPIRED:
                            st.warning(
                                "Solicitarea nu a fost aprobată înainte de ora solicitată și este considerată "
                                "refuzată. Nu poate fi aprobată retroactiv."
                            )
                        elif leave_status == LEAVE_STATUS_APPROVED:
                            approved_raw = str(leave_request.get("approved_at_utc") or "")
                            if approved_raw:
                                try:
                                    approved_dt = datetime.datetime.fromisoformat(approved_raw.replace("Z", "+00:00"))
                                    if approved_dt.tzinfo is None:
                                        approved_dt = approved_dt.replace(tzinfo=datetime.timezone.utc)
                                    approved_display = approved_dt.astimezone(
                                        ZoneInfo("Europe/Bucharest")
                                    ).strftime("%d.%m.%Y, ora %H:%M")
                                except (ValueError, TypeError):
                                    approved_display = approved_raw
                                st.success(f"✅ Învoire aprobată — {approved_display}")
                            try:
                                _, leave_pdf = read_approved_leave_pass(
                                    doc_student[3], leave_request["id"]
                                )
                                st.download_button(
                                    "📥 Descarcă biletul de voie aprobat",
                                    data=leave_pdf,
                                    file_name=f"Bilet_de_voie_{leave_request['request_date']}.pdf",
                                    mime="application/pdf",
                                    use_container_width=True,
                                    key=f"teacher_leave_download_{leave_request['id']}",
                                )
                            except DocumentStorageError as ex:
                                st.error(f"Biletul de voie nu poate fi deschis în siguranță: {ex}")
                except (DocumentStorageError, ValueError) as ex:
                    st.error(f"Solicitarea de învoire nu poate fi încărcată în siguranță: {ex}")
    
        st.divider()
    
        st.markdown("#### 📤 Trimite document către părinte/reprezentant legal")
        st.caption(
            "Documentul va fi transmis în contul autentificat aferent elevului selectat. "
            "După prima accesare de către părinte/reprezentant legal, sistemul va putea "
            "înregistra confirmarea de primire și luare la cunoștință."
        )
        teacher_document_type_label = st.selectbox(
            "Tip document transmis:",
            ["Înștiințare", "Document transmis de școală"],
            key="teacher_school_document_type",
        )
        teacher_document_type = (
            "INSTIINTARE"
            if teacher_document_type_label == "Înștiințare"
            else "DOCUMENT_SCOALA"
        )
        teacher_upload = st.file_uploader(
            "Încarcă documentul (PDF, JPG/JPEG sau PNG, maximum 15 MB):",
            type=["pdf", "jpg", "jpeg", "png"],
            key=f"teacher_school_document_upload_{doc_student[0]}",
        )
    
        if teacher_upload is not None:
            st.info(
                f"Destinatar: **{doc_student[1]}** — RM/PG: **{doc_student[3]}**  \n"
                f"Fișier: **{teacher_upload.name}**"
            )
            if st.button(
                "📤 Trimite către părinte",
                type="primary",
                use_container_width=True,
                key=f"teacher_send_school_document_{doc_student[0]}",
            ):
                try:
                    upload_content = teacher_upload.getvalue()
                    record, validated_content = build_document_record(
                        student_rm_pg=doc_student[3],
                        direction="SCOALA_PARINTE",
                        category="SCOALA_CATRE_PARINTE",
                        document_type=teacher_document_type,
                        original_filename=teacher_upload.name,
                        mime_type=teacher_upload.type,
                        content=upload_content,
                        school_year="2026-2027",
                        sender_role="SCOALA",
                        recipient_role="PARINTE",
                    )
                    store_new_document(record, validated_content)
                    _event,_created,_wa_links=_register_parent_alert(
                        doc_student[3],event_type="DOCUMENT_SCOALA",source_type="DOCUMENT",
                        source_id=record["id"],student_key=record["student_key"],
                        title="Comunicare nouă din partea dirigintelui",
                        message="Catalog Online: aveți o nouă comunicare din partea dirigintelui. Accesați Portalul Părinților pentru detalii.",
                        created_at_utc=record.get("created_at_utc"),
                    )
                    for _idx,_wa in enumerate(_wa_links):
                        st.link_button(f"📲 Deschide WhatsApp pentru părinte {(_idx+1)}",_wa,use_container_width=True)
                    st.success(
                        "Documentul a fost transmis și înregistrat în siguranță pentru "
                        "părintele/reprezentantul legal al elevului selectat."
                    )
                    st.rerun()
                except (DocumentStorageError, ValueError) as ex:
                    st.error(f"Documentul nu a fost transmis: {ex}")
    
        st.divider()
    
        _doc_sent_panel=st.expander("📬 Documente trimise către părinte", expanded=False, key="doc_sent_panel", on_change="rerun")
        if _doc_sent_panel.open:
            with _doc_sent_panel:
                try:
                    sent_documents = list_student_documents(
                        doc_student[3],
                        direction="SCOALA_PARINTE",
                    )
                    st.markdown("#### 📬 Documente trimise către părinte/reprezentant legal")
                    if not sent_documents:
                        st.info("Nu există documente transmise de școală pentru elevul selectat.")
                    else:
                        sent_labels = {
                            "INSTIINTARE": "Înștiințare",
                            "DOCUMENT_SCOALA": "Document transmis de școală",
                            "RAPORT_INDIVIDUAL_DIRIGINTE": "Informare oficială individuală",
                        }
                        selected_sent_id = st.selectbox(
                            "Document trimis:",
                            [item["id"] for item in sent_documents],
                            format_func=lambda doc_id: next(
                                (
                                    f"{sent_labels.get(item.get('document_type'), item.get('document_type'))} — "
                                    f"{item.get('original_filename')} — "
                                    f"{item.get('created_at_utc', '')[:10]}"
                                )
                                for item in sent_documents
                                if item["id"] == doc_id
                            ),
                            key="teacher_sent_document",
                        )
                        selected_sent = next(
                            item for item in sent_documents if item["id"] == selected_sent_id
                        )
                        first_accessed = str(selected_sent.get("first_accessed_at_utc") or "")
                        if first_accessed:
                            try:
                                accessed_dt = datetime.datetime.fromisoformat(first_accessed.replace("Z", "+00:00"))
                                if accessed_dt.tzinfo is None:
                                    accessed_dt = accessed_dt.replace(tzinfo=datetime.timezone.utc)
                                accessed_display = accessed_dt.astimezone(
                                    ZoneInfo("Europe/Bucharest")
                                ).strftime("%d.%m.%Y, ora %H:%M")
                            except (ValueError, TypeError):
                                accessed_display = first_accessed
                            st.success(f"✅ Accesat de părinte — {accessed_display}")
                        else:
                            st.warning("🔔 Neaccesat de părinte")
    
                        st.caption(
                            f"Tip: {sent_labels.get(selected_sent.get('document_type'), selected_sent.get('document_type'))} | "
                            f"An școlar: {selected_sent.get('school_year')} | "
                            f"Dimensiune: {selected_sent.get('size_bytes', 0)} bytes"
                        )
                        try:
                            sent_meta, sent_content = read_registered_document(
                                doc_student[3],
                                selected_sent_id,
                            )
                            st.download_button(
                                "📥 Descarcă documentul trimis",
                                data=sent_content,
                                file_name=sent_meta.get("original_filename", "document"),
                                mime=sent_meta.get("mime_type", "application/octet-stream"),
                                use_container_width=True,
                                key="teacher_download_sent_document",
                            )
                            _sent_wa_links = _parent_whatsapp_links(
                                doc_student[3],
                                "Catalog Online: aveți un document transmis de școală disponibil în Portalul Părinților.",
                            )
                            for _idx, _wa in enumerate(_sent_wa_links):
                                st.link_button(
                                    f"📲 Deschide WhatsApp pentru părinte {(_idx + 1)}",
                                    _wa,
                                    use_container_width=True,
                                    key=f"teacher_sent_document_wa_{selected_sent_id}_{_idx}",
                                )
                        except DocumentStorageError as ex:
                            st.error(f"Documentul trimis nu poate fi deschis în siguranță: {ex}")
    
                        confirmation_id = selected_sent.get("confirmation_document_id")
                        if confirmation_id:
                            try:
                                confirmation_meta, confirmation_content = read_registered_document(
                                    doc_student[3],
                                    confirmation_id,
                                )
                                st.download_button(
                                    "📄 Descarcă confirmarea de primire",
                                    data=confirmation_content,
                                    file_name=confirmation_meta.get("original_filename", "confirmare_primire.pdf"),
                                    mime="application/pdf",
                                    use_container_width=True,
                                    key="teacher_download_receipt",
                                )
                            except DocumentStorageError as ex:
                                st.error(f"Confirmarea de primire nu poate fi deschisă în siguranță: {ex}")
                except DocumentStorageError as ex:
                    st.error(f"Documentele trimise nu pot fi încărcate în siguranță: {ex}")
    
        st.divider()
    
        _doc_received_panel=st.expander("📨 Documente primite de la părinte", expanded=False, key="doc_received_panel", on_change="rerun")
        if _doc_received_panel.open:
            with _doc_received_panel:
                try:
                    received_documents = list_student_documents(
                        doc_student[3],
                        direction="PARINTE_SCOALA",
                    )
                    col_doc1, col_doc2 = st.columns(2)
                    col_doc1.metric("Documente de la părinte", len(received_documents))
                    col_doc2.metric(
                        "Documente primite în anul curent",
                        sum(1 for item in received_documents if item.get("school_year") == "2026-2027"),
                    )
    
                    excuse_registry = None
                    try:
                        excuse_registry, _ = load_parent_excuse_registry()
                        excuse_usage = parent_excuse_usage(doc_student[3], "2026-2027", registry=excuse_registry)
                        st.markdown("#### 📝 Scutiri / Motivări întocmite de părinte — anul școlar 2026–2027")
                        col_exc1, col_exc2, col_exc3, col_exc4 = st.columns(4)
                        col_exc1.metric("Ore utilizate", excuse_usage["used_hours"])
                        col_exc2.metric("Ore rămase", excuse_usage["remaining_hours"])
                        col_exc3.metric("Limită anuală", excuse_usage["annual_limit"])
                        col_exc4.metric("Limită zilnică", PARENT_EXCUSE_DAILY_LIMIT)
                    except DocumentStorageError as ex:
                        st.error(f"Contorul anual al motivărilor nu poate fi încărcat în siguranță: {ex}")
    
                    if not received_documents:
                        st.info("Nu există documente transmise de părinte pentru elevul selectat.")
                    else:
                        labels = {
                            "DOSAR_PERSONAL": "Dosar personal",
                            "SCUTIRE_MEDICALA": "Scutire / document medical",
                            "DOSAR_BURSA": "Dosar bursă",
                            "MOTIVARE_PARINTE": "Scutire / Motivare absențe — Părinte",
                        }
                        selected_doc_id = st.selectbox(
                            "Document primit:",
                            [item["id"] for item in received_documents],
                            format_func=lambda doc_id: next(
                                (
                                    f"{labels.get(item.get('category'), item.get('category'))} — "
                                    f"{item.get('original_filename')} — "
                                    f"{item.get('created_at_utc', '')[:10]}"
                                )
                                for item in received_documents
                                if item["id"] == doc_id
                            ),
                            key="teacher_received_document",
                        )
                        selected_meta = next(
                            item for item in received_documents if item["id"] == selected_doc_id
                        )
                        st.caption(
                            f"Tip: {selected_meta.get('document_type')} | "
                            f"An școlar: {selected_meta.get('school_year')} | "
                            f"Dimensiune: {selected_meta.get('size_bytes', 0)} bytes"
                        )
    
                        if selected_meta.get("category") == "MOTIVARE_PARINTE":
                            try:
                                excuse_meta = get_parent_excuse_for_document(
                                    doc_student[3],
                                    selected_doc_id,
                                    registry=excuse_registry,
                                )
                                if excuse_meta is None:
                                    st.warning(
                                        "Documentul există în registrul general, dar înregistrarea administrativă "
                                        "a motivării nu a fost găsită. Situația trebuie verificată înainte de prelucrare."
                                    )
                                else:
                                    absence_date = str(excuse_meta.get("absence_date", ""))
                                    try:
                                        absence_date_display = datetime.date.fromisoformat(absence_date).strftime("%d.%m.%Y")
                                    except ValueError:
                                        absence_date_display = absence_date or "—"
                                    transmitted_at = str(excuse_meta.get("transmitted_at_utc", ""))
                                    try:
                                        transmitted_display = datetime.datetime.fromisoformat(transmitted_at).strftime("%d.%m.%Y %H:%M")
                                    except ValueError:
                                        transmitted_display = transmitted_at or "—"
                                    st.markdown(
                                        f"**Data absenței:** {absence_date_display}  \n"
                                        f"**Număr ore:** {excuse_meta.get('hours', '—')}  \n"
                                        f"**Transmis de:** {excuse_meta.get('parent_name') or '—'}  \n"
                                        f"**Stare:** {excuse_meta.get('status') or '—'}  \n"
                                        f"**Înregistrat la:** {transmitted_display} UTC"
                                    )
                                    if excuse_meta.get("status") == "ANULAT":
                                        st.warning(
                                            "Cerere anulată. Orele nu sunt incluse în plafonul zilnic sau anual. "
                                            "PDF-ul este păstrat doar pentru istoric."
                                        )
                                        if excuse_meta.get("cancellation_reason"):
                                            st.caption(excuse_meta["cancellation_reason"])
                                    elif excuse_meta.get("status") == "TRANSMIS":
                                        st.info(
                                            "Cererea a fost transmisă prin contul autentificat al părintelui/reprezentantului "
                                            "legal și este considerată depusă. Dacă sunt necesare clarificări sau documente "
                                            "suplimentare, părintele va fi contactat."
                                        )
                                    else:
                                        st.warning("Starea motivării necesită verificare înainte de prelucrare.")
                            except DocumentStorageError as ex:
                                st.error(f"Datele administrative ale motivării nu pot fi încărcate în siguranță: {ex}")
    
                        try:
                            verified_meta, verified_content = read_registered_document(
                                doc_student[3],
                                selected_doc_id,
                            )
                            st.download_button(
                                "📥 Descarcă documentul selectat",
                                data=verified_content,
                                file_name=verified_meta.get("original_filename", "document"),
                                mime=verified_meta.get("mime_type", "application/octet-stream"),
                                use_container_width=True,
                                key="teacher_download_received_document",
                            )
                        except DocumentStorageError as ex:
                            st.error(f"Documentul nu poate fi deschis în siguranță: {ex}")
                except DocumentStorageError as ex:
                    st.error(f"Registrul documentelor nu poate fi încărcat în siguranță: {ex}")
    
    
render_copyright_footer()


# --- TAB 9: PURTARE PE INTERVALE ---
if tab9.open:
    with tab9:
        @st.fragment
        @_timed_catalog_call("conduct_fragment_render")
        def _render_conduct_grades():
            st.subheader("Purtare pe intervalele de cursuri")
            if not _measure_catalog_operation("conduct_private_sync", sync_conduct_registry_from_private_repo):
                st.error(
                    "Registrul notelor la purtare nu a putut fi sincronizat din sursa privată. "
                    "Acordarea notelor este blocată pentru protejarea datelor."
                )
                st.stop()
            st.caption(
                "Nota este acordată de diriginte după consultarea consiliului clasei. "
                "Absențele nu generează automat nota pe interval; diminuarea pentru "
                "nefrecventare se aplică mediei anuale la închiderea anului."
            )
            elev_idx_p = st.selectbox(
                "Selectează elevul:",
                range(len(ELEVI)),
                format_func=lambda i: elev_options[i],
                key="elev_purtare_interval",
            )
            today_ro = datetime.datetime.now(ZoneInfo("Europe/Bucharest")).date()
            registry = load_conduct_registry()
            student_key = str(ELEVI[elev_idx_p][3]).strip()
            existing = {
                int(item["interval_number"]): item
                for item in registry.get("grades", [])
                if str(item.get("student_key", "")).strip() == student_key
            }
    
            st.divider()
            st.markdown("#### 📄 Procese-verbale pe intervale — documente pentru conducere / ISJ")
            st.caption(
                "Modelul atașat: tabel nominal, propuneri sub 7 și semnături. "
                "PDF-ul este doar un proiect până la verificarea datelor și semnarea lui. "
                "Data de referință se completează automat cu ultima zi a intervalului."
            )
            # O singură sursă: dict-ul PROFESSORS din catalogul oficial printabil.
            # Păstrăm fiecare profesor o singură dată, chiar dacă predă mai multe module.
            try:
                _pv_teacher_names = list(unique_class_council_professors())
                st.caption(
                    f"Colectiv profesoral preluat automat din catalogul oficial printabil: "
                    f"{len(_pv_teacher_names)} profesori distincți. "
                    "Numele nu se introduc manual și nu se salvează separat."
                )
                with st.expander("👥 Verifică numele profesorilor preluați automat"):
                    st.text("\n".join(
                        f"{i}. {name}" for i, name in enumerate(_pv_teacher_names, 1)
                    ))
            except OfficialCatalogError as _pv_teacher_error:
                _pv_teacher_names = []
                st.error(
                    "Lista profesorilor din catalogul oficial nu poate fi validată. "
                    f"Generarea procesului-verbal este blocată: {_pv_teacher_error}"
                )
    
            _pv_document_registry = None
            _pv_document_registry_error = None
            if any(st.session_state.get(f"pv_show_sources_{i.number}", False) for i in CLJ_2026_2027_COURSE_INTERVALS):
                try:
                    _pv_document_registry, _ = load_registry()
                except DocumentStorageError:
                    _pv_document_registry_error = (
                        "Registrul documentelor private nu a putut fi citit. "
                        "Asocierea documentelor este blocată."
                    )
            _pv_confirmations = {}
            if _pv_document_registry is not None:
                for _pv_doc in _pv_document_registry.get("documents", []):
                    if _pv_doc.get("category") == "CONFIRMARE_PRIMIRE":
                        _pv_key = (_pv_doc.get("source_document_id"), _pv_doc.get("student_key"))
                        if _pv_key in _pv_confirmations:
                            _pv_document_registry_error = "Au fost identificate confirmări duplicate."
                        else:
                            _pv_confirmations[_pv_key] = _pv_doc
    
            for interval in CLJ_2026_2027_COURSE_INTERVALS:
                st.markdown(
                    f"**Intervalul {interval.number}** — "
                    f"{interval.start_date.strftime('%d.%m.%Y')} – {interval.end_date.strftime('%d.%m.%Y')}"
                )
                _pv_details = {}
                _pv_select_sources = st.checkbox(
                    f"Completează motivarea scăderii și asociază înștiințările — intervalul {interval.number}",
                    key=f"pv_show_sources_{interval.number}",
                )
                if _pv_select_sources:
                    if _pv_document_registry_error:
                        st.error(_pv_document_registry_error)
                    elif _pv_document_registry is None:
                        st.info("Deschide din nou secțiunea pentru încărcarea documentelor private.")
                    else:
                        for _pv_student in ELEVI:
                            _pv_student_key = str(_pv_student[3]).strip()
                            _pv_grade = next(
                                (
                                    record.get("grade")
                                    for record in registry.get("grades", [])
                                    if str(record.get("student_key", "")).strip() == _pv_student_key
                                    and record.get("interval_number") == interval.number
                                ),
                                None,
                            )
                            if type(_pv_grade) is not int or _pv_grade >= 10:
                                continue
                            with st.expander(f"{_pv_student[1]} — nota {_pv_grade}", expanded=False):
                                _pv_reason = st.text_input(
                                    "Motivul scăderii (exact cum apare în PV-ul consiliului clasei)",
                                    key=f"pv_reason_{interval.number}_{_pv_student[0]}",
                                )
                                _pv_registration = st.text_input(
                                    "Numărul oficial al înștiințării (dacă există în document)",
                                    key=f"pv_registration_{interval.number}_{_pv_student[0]}",
                                )
                                _pv_hash = normalize_student_key(_pv_student[3])
                                _pv_sent = [
                                    doc for doc in _pv_document_registry.get("documents", [])
                                    if doc.get("student_key") == _pv_hash
                                    and doc.get("school_year") == "2026-2027"
                                    and doc.get("direction") == "SCOALA_PARINTE"
                                    and doc.get("document_type") in ("INSTIINTARE", "DOCUMENT_SCOALA")
                                ]
                                _pv_by_id = {doc["id"]: doc for doc in _pv_sent}
                                _pv_choice = st.selectbox(
                                    "Document transmis asociat acestei note",
                                    [""] + [doc["id"] for doc in _pv_sent],
                                    format_func=lambda did: (
                                        "— neasociat —" if not did else
                                        f"{_pv_by_id[did].get('original_filename', '')} | "
                                        f"{str(_pv_by_id[did].get('created_at_utc') or '')[:10]} | ID {did}"
                                    ),
                                    key=f"pv_doc_{interval.number}_{_pv_student[0]}",
                                )
                                _pv_item = {"reason": _pv_reason, "registration_number": _pv_registration}
                                if _pv_choice:
                                    _pv_source = _pv_by_id[_pv_choice]
                                    _pv_item["document_id"] = _pv_choice
                                    _pv_item["sent_at_utc"] = _pv_source.get("created_at_utc")
                                    _pv_item["received_at_utc"] = _pv_source.get("first_accessed_at_utc")
                                    _pv_receipt_id = _pv_source.get("confirmation_document_id")
                                    _pv_confirmation = _pv_confirmations.get((_pv_choice, _pv_hash))
                                    if _pv_receipt_id and (
                                        _pv_confirmation is None or _pv_confirmation.get("id") != _pv_receipt_id
                                    ):
                                        _pv_document_registry_error = (
                                            "Confirmarea de primire nu corespunde înștiințării."
                                        )
                                    if _pv_receipt_id and _pv_confirmation is not None:
                                        _pv_item["confirmation_id"] = _pv_receipt_id
                                _pv_details[_pv_student_key] = _pv_item
                _pv_fingerprint_inputs = {
                    "interval": interval.number,
                    "students": [[str(e[1]), str(e[3])] for e in ELEVI],
                    "grades": [
                        [str(record.get("student_key")), record.get("interval_number"), record.get("grade"),
                         str(record.get("awarded_on"))]
                        for record in registry.get("grades", [])
                        if record.get("interval_number") == interval.number
                    ],
                    "teachers": _pv_teacher_names,
                    "details": _pv_details,
                }
                _pv_fingerprint = hashlib.sha256(
                    json.dumps(_pv_fingerprint_inputs, ensure_ascii=False, sort_keys=True).encode("utf-8")
                ).hexdigest()
                _pv_filename = (
                    f"PV_note_purtare_IX_TH_interval_{interval.number}_"
                    f"{interval.end_date.strftime('%Y-%m-%d')}.pdf"
                )
                if st.button(
                    "📄 Generare Raport",
                    key=f"generate_pv_conduct_{interval.number}",
                    use_container_width=True,
                ):
                    try:
                        if _pv_document_registry_error:
                            raise ConductReportError(_pv_document_registry_error)
                        if not _pv_teacher_names:
                            raise ConductReportError(
                                "Numele profesorilor nu sunt validate din catalogul oficial."
                            )
                        _pv_bytes = generate_conduct_council_pdf(
                            interval_number=interval.number,
                            students=ELEVI,
                            conduct_records=registry.get("grades", []),
                            details_by_student=_pv_details,
                            teacher_names=_pv_teacher_names,
                        )
                        st.session_state[f"pv_conduct_file_{interval.number}"] = _pv_bytes
                        st.session_state[f"pv_conduct_hash_{interval.number}"] = _pv_fingerprint
                        st.success(
                            f"PDF pentru intervalul {interval.number} a fost generat. "
                            "Verifică rubricile incomplete înainte de semnare."
                        )
                    except (ConductReportError, ValueError) as ex:
                        st.session_state.pop(f"pv_conduct_file_{interval.number}", None)
                        st.session_state.pop(f"pv_conduct_hash_{interval.number}", None)
                        st.error(f"Raportul nu poate fi generat: {ex}")
                _pv_ready = st.session_state.get(f"pv_conduct_file_{interval.number}")
                _pv_same_input = st.session_state.get(f"pv_conduct_hash_{interval.number}") == _pv_fingerprint
                if _pv_ready and _pv_same_input:
                    st.download_button(
                        f"⬇️ Descarcă Raport PDF — intervalul {interval.number}",
                        data=_pv_ready,
                        file_name=_pv_filename,
                        mime="application/pdf",
                        key=f"download_pv_conduct_{interval.number}",
                        use_container_width=True,
                    )
                elif _pv_ready and not _pv_same_input:
                    st.info("Datele raportului s-au schimbat. Apasă din nou Generare Raport pentru o versiune actualizată.")
                st.divider()
                current = existing.get(interval.number)
                label = (
                    f"Intervalul {interval.number}: "
                    f"{interval.start_date.strftime('%d.%m.%Y')}–{interval.end_date.strftime('%d.%m.%Y')}"
                )
                if current:
                    st.success(
                        f"{label} — nota {current['grade']}, acordată la {current['awarded_on']}."
                    )
                    continue
                if today_ro < interval.end_date:
                    st.info(f"{label} — nota poate fi acordată după încheierea intervalului.")
                    continue
    
                with st.expander(f"{label} — acordă nota"):
                    nota_p = st.number_input(
                        "Nota la purtare",
                        min_value=1,
                        max_value=10,
                        value=10,
                        step=1,
                        key=f"nota_purtare_{interval.number}_{student_key}",
                    )
                    if st.button(
                        f"💾 Salvează nota pentru intervalul {interval.number}",
                        key=f"save_purtare_{interval.number}_{student_key}",
                        use_container_width=True,
                    ):
                        _manual_action_started = time.perf_counter()
                        wb_check = None
                        try:
                            # Normal mode avoids costly repeated random reads in a large read_only workbook.
                            wb_check = _measure_catalog_operation(
                                "conduct_workbook_open",
                                lambda: openpyxl.load_workbook(selected_file, read_only=False, data_only=False),
                            )
                            resolve_student_row(wb_check, ELEVI[elev_idx_p])
                            wb_check.close()
                            wb_check = None
                            _measure_catalog_operation(
                                "conduct_registry_save",
                                lambda: save_conduct_grade(
                                    student_key=student_key,
                                    interval_number=interval.number,
                                    grade=int(nota_p),
                                    awarded_on=today_ro.isoformat(),
                                ),
                            )
                            registry_path = "registru_purtare_2026_2027.json"
                            if not push_to_github(registry_path):
                                _restore_manual_backup(registry_path, registry_path + ".bak")
                                raise RuntimeError(
                                    "Sincronizarea privată nu a fost confirmată; "
                                    "registrul local a fost readus la versiunea anterioară."
                                )
                            st.session_state.pop("_teacher_conduct_view_cache", None)
                            st.session_state.pop(f"pv_conduct_file_{interval.number}", None)
                            st.session_state.pop(f"pv_conduct_hash_{interval.number}", None)
                            st.success("Nota la purtare a fost salvată și sincronizată.")
                            print(f"[catalog-performance] conduct_action_before_rerun: {time.perf_counter() - _manual_action_started:.3f}s", flush=True)
                            st.rerun(scope="fragment")
                        except Exception as ex:
                            st.error(f"Nota la purtare nu a fost salvată: {ex}")
                        finally:
                            if wb_check is not None:
                                wb_check.close()
    
        _render_conduct_grades()
    
    
def build_class_annual_closure_previews(file_path):
    """Construiește read-only situația anuală pentru întreaga clasă.

    Nu scrie în Excel, gestiune sau registrul de purtare. Identitatea elevilor
    este indexată o singură dată, secvențial, pentru a evita accesul aleatoriu
    repetat foarte lent al openpyxl în modul read_only.
    """
    results = []
    wb = openpyxl.load_workbook(file_path, read_only=False, data_only=True)
    try:
        required_sheets = ("Cultură Generală", "Module Tehnologice", "Absențe & Purtare", "Centralizator Medii")
        for sheet_name in required_sheets:
            if sheet_name not in wb.sheetnames:
                raise RuntimeError(f"Lipsește foaia obligatorie: {sheet_name}")

        row_maps = {}
        for sheet_name in required_sheets:
            ws = wb[sheet_name]
            key_rows = {}
            for row_number, values in enumerate(
                ws.iter_rows(min_row=9, min_col=4, max_col=4, values_only=True),
                start=9,
            ):
                key = str(values[0] or "").strip()
                if not key:
                    continue
                if key in key_rows:
                    raise RuntimeError(
                        f"Identificatorul {key!r} apare de mai multe ori în foaia {sheet_name}."
                    )
                key_rows[key] = row_number
            row_maps[sheet_name] = key_rows

        def indexed_row_resolver(_wb, elev_info):
            key = str(elev_info[3]).strip()
            if not key:
                raise RuntimeError("Elevul nu are identificator de catalog valid.")
            rows = []
            for sheet_name in required_sheets:
                row = row_maps[sheet_name].get(key)
                if row is None:
                    raise RuntimeError(
                        f"Identitatea elevului nu există în foaia {sheet_name}. "
                        "Operația a fost oprită fără salvare."
                    )
                rows.append(row)
            if len(set(rows)) != 1:
                raise RuntimeError(
                    "Identitatea elevului nu corespunde pe același rând în toate foile catalogului. "
                    "Operația a fost oprită fără salvare."
                )
            return rows[0]

        for elev_info in ELEVI:
            student_key = str(elev_info[3]).strip()
            try:
                subjects = build_student_subject_inputs(
                    wb,
                    elev_info,
                    indexed_row_resolver,
                    IX_TH_2026_2027_CLASS_CDEOS_HOURS,
                )
                conduct_values = conduct_grades_for_student(student_key)
                preview = preview_annual_closure(
                    subjects,
                    sum(item.motivated_absences for item in subjects),
                    conduct_values,
                )
                results.append({
                    "student_key": student_key,
                    "name": str(elev_info[1]).strip(),
                    "preview": preview,
                    "conduct_values": tuple(conduct_values),
                    "error": None,
                })
            except (ConductStorageError, AnnualClosureError, RuntimeError, ValueError) as ex:
                results.append({
                    "student_key": student_key,
                    "name": str(elev_info[1]).strip(),
                    "preview": None,
                    "conduct_values": None,
                    "error": str(ex),
                })
    finally:
        wb.close()
    return tuple(results)


# Catalogul la zi este complet separat de închiderea anuală și nu persistă nimic.
if tab9.open:
    with tab9:
        st.divider()
        st.subheader("Catalog oficial la zi")
        st.caption(
            "Generează situația existentă în acest moment: note și absențe curente. "
            "Rubricile anuale/finale care nu există încă rămân necompletate. "
            "Operația este strict read-only și nu modifică Excelul, gestiunea elevilor "
            "sau registrele private."
        )
        if st.button(
            "📘 Generează catalogul la zi",
            key="generate_current_official_catalog_pdf",
            use_container_width=True,
        ):
            try:
                with st.spinner("Generez catalogul oficial la zi, fără nicio scriere..."):
                    current_catalog_pdf = generate_official_catalog_current(
                        selected_file,
                        load_gestiune_data(),
                    )
                st.session_state["current_official_catalog_pdf"] = current_catalog_pdf
                st.success(
                    "Catalogul la zi a fost generat read-only. "
                    "Nu s-a modificat nicio dată din catalog."
                )
            except (OfficialCatalogError, RuntimeError, OSError, ValueError) as ex:
                st.session_state.pop("current_official_catalog_pdf", None)
                st.error(f"Catalogul la zi nu a putut fi generat în siguranță: {ex}")
    
        current_pdf = st.session_state.get("current_official_catalog_pdf")
        if current_pdf:
            st.download_button(
                "⬇️ Descarcă catalogul oficial la zi",
                data=current_pdf,
                file_name="catalog_oficial_la_zi.pdf",
                mime="application/pdf",
                use_container_width=True,
                key="download_current_official_catalog_pdf",
            )
    
    
    # Validarea clasei este numai informativă/read-only. Nu închide și nu persistă situații.
if tab9.open:
    with tab9:
        st.divider()
        st.subheader("Validare clasă înainte de închiderea situației școlare")
        st.caption(
            "Verificarea citește situația tuturor elevilor și indică blocajele. "
            "Nu modifică Excelul, registrul de purtare sau gestiunea elevilor."
        )
        if st.button(
            "🔎 Verifică întreaga clasă pentru închidere",
            key="annual_class_validation_readonly",
            use_container_width=True,
        ):
            try:
                validation_status = st.status(
                    "Diagnostic validare: pornesc citirea catalogului...",
                    expanded=True,
                )
                validation_started = time.perf_counter()
                validation_status.write("Etapa 1/2 — deschid și citesc catalogul Excel.")
                class_results = build_class_annual_closure_previews(selected_file)
                validation_status.write(
                    f"Etapa 1/2 finalizată în {time.perf_counter() - validation_started:.2f} s."
                )
                validation_status.write("Etapa 2/2 — sintetizez rezultatele clasei.")
                ready_count = 0
                blocked_count = 0
                error_count = 0
                for item in class_results:
                    preview = item["preview"]
                    if item["error"] is not None:
                        error_count += 1
                    elif preview.ready_for_final_closure:
                        ready_count += 1
                    else:
                        blocked_count += 1
    
                validation_elapsed = time.perf_counter() - validation_started
                validation_status.update(
                    label=f"Diagnostic finalizat în {validation_elapsed:.2f} s.",
                    state="complete",
                    expanded=True,
                )
                st.session_state["annual_class_validation_summary"] = {
                    "ready_count": ready_count,
                    "blocked_count": blocked_count,
                    "error_count": error_count,
                    "elapsed": validation_elapsed,
                }
    
                col_ready, col_blocked, col_error = st.columns(3)
                col_ready.metric("Pregătiți", ready_count)
                col_blocked.metric("Cu blocaje", blocked_count)
                col_error.metric("Date incomplete/incoerente", error_count)
    
                if blocked_count == 0 and error_count == 0:
                    st.success(
                        "Toți elevii au trecut validarea read-only. "
                        "Această verificare NU a închis încă situația școlară."
                    )
                else:
                    st.warning(
                        "Clasa nu este încă pregătită integral pentru închidere. "
                        "Problemele de mai jos trebuie analizate înainte de orice persistență."
                    )
    
                for item in class_results:
                    preview = item["preview"]
                    if item["error"] is not None:
                        with st.expander(f"❌ {item['name']} — calcul indisponibil"):
                            st.error(item["error"])
                        continue
                    if preview.ready_for_final_closure:
                        st.success(
                            f"✅ {item['name']} — {preview.final_status}; "
                            f"purtare {preview.conduct_annual_average}; "
                            f"absențe {preview.total_absences}."
                        )
                        continue
                    with st.expander(f"⚠️ {item['name']} — necesită verificare"):
                        st.write(
                            f"Situație calculată: **{preview.final_status}** | "
                            f"Purtare: **{preview.conduct_annual_average}** | "
                            f"Absențe: **{preview.total_absences}**"
                        )
                        for blocker in preview.readiness_blockers:
                            st.warning(blocker)
            except (AnnualClosureError, ConductStorageError, RuntimeError, OSError) as ex:
                st.session_state["annual_class_validation_summary"] = {
                    "error": str(ex),
                }
                st.error(f"Validarea clasei nu a putut fi finalizată: {ex}")
    
        persisted_validation = st.session_state.get("annual_class_validation_summary")
        if persisted_validation:
            st.caption("Ultimul rezultat al verificării read-only (păstrat în această sesiune):")
            if persisted_validation.get("error"):
                st.error(
                    "Ultima verificare nu a putut fi finalizată: "
                    + persisted_validation["error"]
                )
            else:
                p_ready, p_blocked, p_error = st.columns(3)
                p_ready.metric("Pregătiți", persisted_validation["ready_count"])
                p_blocked.metric("Cu blocaje", persisted_validation["blocked_count"])
                p_error.metric(
                    "Date incomplete/incoerente",
                    persisted_validation["error_count"],
                )
                st.caption(
                    f"Timpul ultimei verificări: {persisted_validation['elapsed']:.2f} s. "
                    "Rezultatul este numai informativ; nu s-a efectuat nicio scriere."
                )
    
    
    # Închiderea situației școlare persistă numai snapshoturi validate în registrul privat separat.
if tab9.open:
    with tab9:
        st.divider()
        st.subheader("Închiderea situației școlare")
        st.warning(
            "Operația fixează snapshotul de la încheierea cursurilor. Nu modifică Excelul. "
            "Snapshoturile existente nu sunt suprascrise; orice conflict blochează operația."
        )
        closure_confirmed = st.checkbox(
            "Confirm că am verificat situația clasei și doresc închiderea situației școlare.",
            key="confirm_annual_class_closure",
        )
        if st.button(
            "🔒 Închiderea situației școlare",
            key="persist_annual_class_closure",
            type="primary",
            use_container_width=True,
            disabled=not closure_confirmed,
        ):
            try:
                class_results = build_class_annual_closure_previews(selected_file)
                invalid = [item for item in class_results if item["error"] is not None]
                blocked = [
                    item for item in class_results
                    if item["error"] is None
                    and not item["preview"].ready_for_final_closure
                    and item["preview"].final_status != "AMANAT"
                ]
                if invalid or blocked:
                    st.error(
                        "Închiderea a fost blocată înainte de orice scriere: "
                        "cel puțin un elev are date incomplete/incoerente sau blocaje nerezolvate."
                    )
                    for item in invalid:
                        st.error(f"{item['name']}: {item['error']}")
                    for item in blocked:
                        for reason in item["preview"].readiness_blockers:
                            st.warning(f"{item['name']}: {reason}")
                else:
                    snapshots = []
                    for item in class_results:
                        snapshots.append(
                            build_annual_closure_snapshot(
                                student_key=item["student_key"],
                                preview=item["preview"],
                                interval_conduct_grades=item["conduct_values"],
                            )
                        )
    
                    # Revalidăm toate snapshoturile înainte de prima publicare.
                    if len(snapshots) != len(class_results):
                        raise AnnualClosureError("Numărul snapshoturilor nu corespunde clasei validate.")
    
                    persist_private_annual_closure_batch_once(tuple(snapshots))
                    persisted = len(snapshots)
                    st.success(
                        f"Închiderea situației școlare a fost înregistrată pentru {persisted} elevi. "
                        "Datele primare din Excel nu au fost modificate."
                    )
            except (AnnualClosureError, AnnualClosureStorageError, ConductStorageError, RuntimeError, OSError) as ex:
                st.error(
                    "Închiderea situației școlare nu a fost finalizată în siguranță. "
                    f"Motiv: {ex}"
                )
    
    
    # Situația definitivă este o etapă separată de snapshotul de la încheierea cursurilor.
    # Nu rescrie snapshoturile și nu modifică datele primare.
if tab9.open:
    with tab9:
        st.divider()
        st.subheader("Situație definitivă")
        st.caption(
            "Această etapă poate fi înregistrată numai după închiderea situației școlare pentru "
            "întreaga clasă. PROMOVAT și REPETENT pot deveni definitive direct; CORIGENT și "
            "AMÂNAT necesită mai întâi rezultatul/actul ulterior auditabil."
        )
        try:
            definitive_closed_snapshots = load_private_annual_closure_snapshots()
            definitive_expected_keys = {str(elev[3]).strip() for elev in ELEVI}
            definitive_missing = definitive_expected_keys - set(definitive_closed_snapshots)
            definitive_extra = set(definitive_closed_snapshots) - definitive_expected_keys
            definitive_pending = {
                key: snapshot.final_status
                for key, snapshot in definitive_closed_snapshots.items()
                if str(snapshot.final_status).strip().upper() in {"CORIGENT", "AMANAT", "AMÂNAT"}
            }
            definitive_unknown = {
                key: snapshot.final_status
                for key, snapshot in definitive_closed_snapshots.items()
                if str(snapshot.final_status).strip().upper()
                not in {"PROMOVAT", "REPETENT", "CORIGENT", "AMANAT", "AMÂNAT"}
            }
    
            final_registry, _final_registry_sha = load_private_final_status_registry()
            final_existing = set(final_registry["students"])
            already_final = final_existing == definitive_expected_keys
    
            if definitive_missing or definitive_extra:
                st.warning(
                    "Situația definitivă este blocată: registrul de închidere nu corespunde exact clasei."
                )
            elif definitive_pending:
                st.warning(
                    f"Situația definitivă nu poate fi încă înregistrată pentru clasă: "
                    f"{len(definitive_pending)} elev(i) au CORIGENT/AMÂNAT și necesită act ulterior auditabil."
                )
            elif definitive_unknown:
                st.error("Situația definitivă este blocată de statute anuale necunoscute.")
            elif already_final:
                st.success("Situația școlară definitivă a întregii clase este deja înregistrată.")
            else:
                definitive_confirmed = st.checkbox(
                    "Confirm că am verificat situația definitivă a întregii clase.",
                    key="confirm_definitive_class_status",
                )
                if st.button(
                    "🔐 Situație definitivă",
                    key="persist_definitive_class_status",
                    type="primary",
                    use_container_width=True,
                    disabled=not definitive_confirmed,
                ):
                    persist_private_final_status_batch_once(
                        definitive_closed_snapshots,
                        definitive_expected_keys,
                    )
                    st.success(
                        "Situația școlară definitivă a clasei a fost înregistrată în registrul privat. "
                        "Excelul, gestiunea elevilor și snapshoturile de la încheierea cursurilor "
                        "nu au fost modificate."
                    )
                    st.rerun()
        except (AnnualClosureStorageError, FinalStatusStorageError, RuntimeError, OSError, ValueError) as ex:
            st.error(f"Situația definitivă nu poate fi înregistrată în siguranță: {ex}")
    
    
    # PDF-ul de după închidere folosește exclusiv snapshoturile private validate pentru situația anuală.
if tab9.open:
    with tab9:
        st.divider()
        st.subheader("Catalog PDF după închiderea situației școlare")
        try:
            closed_snapshots = load_private_annual_closure_snapshots()
            expected_keys = {str(elev[3]).strip() for elev in ELEVI}
            if set(closed_snapshots) == expected_keys:
                annual_states = {
                    key: official_catalog_state_from_records(snapshot)
                    for key, snapshot in closed_snapshots.items()
                }
                closed_catalog_pdf = generate_official_catalog_final(
                    selected_file,
                    load_gestiune_data(),
                    annual_states,
                )
                st.download_button(
                    "📘 Descarcă catalogul PDF din situația închisă",
                    data=closed_catalog_pdf,
                    file_name="catalog_situatie_inchisa.pdf",
                    mime="application/pdf",
                    use_container_width=True,
                    key="download_closed_official_catalog_pdf",
                )
                st.caption(
                    "Mediile anuale, purtarea și statutul școlar provin din snapshoturile "
                    "private verificate SHA-256; notele și absențele curente sunt citite "
                    "read-only pentru rubricile de evidență ale catalogului."
                )
            elif closed_snapshots:
                st.info(
                    "Registrul privat conține numai o parte din elevii clasei. "
                    "Catalogul din situația închisă nu este generat până când setul nu este complet."
                )
            else:
                st.info(
                    "Catalogul din situația închisă va deveni disponibil după înregistrarea "
                    "snapshoturilor pentru întreaga clasă."
                )
        except (AnnualClosureStorageError, OfficialCatalogError, RuntimeError, OSError, ValueError) as ex:
            st.error(f"Catalogul PDF din situația închisă nu poate fi generat: {ex}")
    
    
    # Preview-ul anual rămâne read-only; este disponibil doar când registrul are toate cele 5 note.
if tab9.open:
    with tab9:
        st.divider()
        st.subheader("Simulare închidere anuală")
        if st.button("🧮 Simulează situația anuală", key="annual_preview_readonly", use_container_width=True):
            try:
                conduct_values = conduct_grades_for_student(student_key)
                wb_preview = openpyxl.load_workbook(selected_file, read_only=True, data_only=True)
                try:
                    subjects = build_student_subject_inputs(
                        wb_preview, ELEVI[elev_idx_p], resolve_student_row, IX_TH_2026_2027_CLASS_CDEOS_HOURS
                    )
                finally:
                    wb_preview.close()
                preview = preview_annual_closure(
                    subjects,
                    sum(item.motivated_absences for item in subjects),
                    conduct_values,
                )
                st.success(
                    f"Situație preliminară: {preview.final_status}; "
                    f"purtare anuală: {preview.conduct_annual_average}; "
                    f"absențe totale: {preview.total_absences}."
                )
                if preview.general_average is not None:
                    st.info(f"Media generală anuală preliminară: {preview.general_average}")
                if preview.ready_for_final_closure:
                    st.success(
                        "Validarea preliminară nu a identificat blocaje pentru închiderea situației școlare. "
                        "Nu s-a efectuat nicio scriere."
                    )
                else:
                    st.warning(
                        "Situația poate fi simulată, dar NU este pregătită pentru închiderea situației școlare."
                    )
                    for blocker in preview.readiness_blockers:
                        st.warning(blocker)
            except (ConductStorageError, AnnualClosureError, RuntimeError) as ex:
                st.warning(f"Simularea anuală nu poate fi finalizată încă: {ex}")
    