import datetime
import hashlib
import hmac
import os
import openpyxl
import streamlit as st
import urllib.request
import urllib.parse
import json
import base64
from zoneinfo import ZoneInfo

from document_storage import (
    DOCUMENT_CATEGORIES, SCHOLARSHIP_TYPES, DocumentStorageError,
    build_document_record, store_new_document, parent_excuse_usage,
    validate_parent_excuse_hours, register_transmitted_parent_excuse,
    find_parent_excuse_document, get_parent_excuse_for_document, load_parent_excuse_registry,
    list_student_documents, normalize_student_key, read_registered_document,
    register_first_school_document_access, _token,
)
from individual_report_publication import REPORT_TYPE, open_individual_report
from parent_excuse_pdf import generate_parent_excuse_pdf
from notification_storage import RECIPIENT_PARENT, RECIPIENT_TEACHER, ensure_notification, list_notifications, mark_parent_source_read, reconcile_parent_inbox
from whatsapp_delivery import teacher_phone, whatsapp_link
from conduct_view import ConductViewError, CONDUCT_ANNUAL_NOTICE, conduct_interval_rows, fetch_private_conduct_registry
from parent_school_overview import (
    YEAR_START, build_indicators, indicators_html, overview_summary, read_subject_overview,
    registered_scholarship, subjects_html,
)
from nelutu_assistant import QUICK_TOPICS as _NELUTU_BASE_TOPICS
from nelutu_parent_guide import TUTORIAL_TOPIC as NELUTU_TUTORIAL_TOPIC, TUTORIAL_TEXT as NELUTU_TUTORIAL_TEXT, answer_parent as nelutu_answer
from nelutu_dialogue_adapter import answer_parent_dialogue as _nelutu_v2_answer
from nelutu_modern_core import answer as _nelutu_modern_answer
from nelutu_production_gemini import optional_provider as _nelutu_optional_provider, diagnostic_status as _nelutu_diagnostic_status
from nelutu_gemini_optional import is_public_general_chat as _nelutu_public_text
from nelutu_local_dialogue import DialogueState as _NelutuDialogueState

# Comutator de revenire imediată la Neluțu clasic, fără intervenții asupra datelor.
_NELUTU_V2_ENABLED = os.environ.get("NELUTU_V2_ENABLED", "1") == "1"

def _nelutu_answer_compat(question, context, mode='portal'):
    if not _NELUTU_V2_ENABLED:
        return nelutu_answer(question, context)
    if mode not in ("portal", "chat"):
        mode = "portal"
    previous = st.session_state.get("nelutu_v2_dialogue_state")
    from nelutu_free_dialogue_preparation import bounded_public_history
    public_history = bounded_public_history(
        st.session_state.get("nelutu_public_local_archive", ())[-12:], question
    )
    if os.environ.get("NELUTU_MODERN_ENABLED", "1") == "1":
        provider = None
        reserved = False
        if mode == "chat" and _nelutu_public_text(question):
            local, _ = _nelutu_v2_answer(
                question, context=context,
                state=previous if isinstance(previous, _NelutuDialogueState) else _NelutuDialogueState(),
                mode=mode,
            )
            provider, reserved = _nelutu_optional_provider(
                question, local.intent, consent=True, history=public_history,
            )
        result = _nelutu_modern_answer(
            question, context=context,
            state=previous if isinstance(previous, _NelutuDialogueState) else _NelutuDialogueState(),
            history=public_history,
            consent=provider is not None,
            generative_enabled=provider is not None,
            budget_reserved=reserved,
            provider=provider,
            mode=mode,
        )
        st.session_state["nelutu_gemini_diagnostic"] = None
        from nelutu_free_dialogue_preparation import append_local_public_archive
        archive = append_local_public_archive(
            st.session_state.get("nelutu_public_local_archive", ()),
            question, result.answer.text
        )
        st.session_state["nelutu_public_local_archive"] = archive
        st.session_state["nelutu_gemini_public_history"] = bounded_public_history(archive[-12:])
        st.session_state["nelutu_v2_dialogue_state"] = result.state
        return result.answer
    answer, next_state = _nelutu_v2_answer(
        question, context=context,
        state=previous if isinstance(previous, _NelutuDialogueState) else _NelutuDialogueState(),
    )
    st.session_state["nelutu_v2_dialogue_state"] = next_state
    return answer
NELUTU_QUICK_TOPICS = (NELUTU_TUTORIAL_TOPIC, *_NELUTU_BASE_TOPICS)
from nelutu_mascot import render_nelutu_corner, render_nelutu_corner_nudge, render_nelutu_mascot
from leave_pass_storage import (
    REASONS as LEAVE_PASS_REASONS,
    STATUS_APPROVED as LEAVE_STATUS_APPROVED,
    STATUS_EXPIRED as LEAVE_STATUS_EXPIRED,
    STATUS_PENDING as LEAVE_STATUS_PENDING,
    STATUS_REFUSED as LEAVE_STATUS_REFUSED,
    get_leave_request_for_day,
    read_approved_leave_pass,
    submit_or_reformulate_leave_request,
)

def _nelutu_fresh_reply(answered_prompt, answered_reply, current_prompt):
    """Păstrează ultimul răspuns după golirea automată a câmpului de întrebare."""
    if not answered_prompt or answered_reply is None:
        return None, None
    return answered_prompt, answered_reply

def _teacher_whatsapp_link(event):
    """Link WhatsApp gratuit; părintele decide și efectuează manual trimiterea."""
    phone=teacher_phone()
    if not phone:
        return None
    try:
        return whatsapp_link(phone,event.get("message") or "Catalog Online: aveți o solicitare nouă de la un părinte.")
    except ValueError:
        return None

def _register_teacher_alert(**kwargs):
    """Notificarea internă este oficială; WhatsApp este doar alertă manuală opțională."""
    try:
        event,_=ensure_notification(recipient=RECIPIENT_TEACHER,**kwargs)
        return event,_teacher_whatsapp_link(event)
    except (DocumentStorageError,ValueError):
        return None,None

st.set_page_config(
    page_title="Portal Părinți - Catalog IX TH",
    page_icon="👨‍👩‍👧‍👦",
    layout="wide"
)

WEBAPP_URL = "https://script.google.com/macros/s/AKfycbxf-chEeMc6pA02EU0-pwqMTVp8htzzku6TvX5Uhea_nqqCNEcT3D6RYrmke1n0tAwD/exec"

def _atomic_replace_bytes(filename, content, validator):
    base, ext = os.path.splitext(filename)
    temp = base + ".download" + ext
    try:
        with open(temp, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        validator(temp)
        os.replace(temp, filename)
        return filename
    except Exception:
        try:
            if os.path.exists(temp):
                os.remove(temp)
        except Exception:
            pass
        raise

def _validate_excel(path):
    wb = openpyxl.load_workbook(path, read_only=True, data_only=False)
    try:
        required = {"Centralizator Medii", "Cultură Generală", "Module Tehnologice", "Absențe & Purtare"}
        missing = required.difference(wb.sheetnames)
        if missing:
            raise ValueError("Fișier Excel incomplet.")
    finally:
        wb.close()

def _validate_gestiune(path):
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list) or not data:
        raise ValueError("Fișierul de gestiune este gol sau invalid.")
    for row in data:
        if not isinstance(row, dict) or not {"id", "rand_excel", "matricol", "pin"}.issubset(row):
            raise ValueError("Structură invalidă în fișierul de gestiune.")

# --- FUNCTIE DE SINCRONIZARE SI DESCARCARE AUTOMATA EXCEL DIN GITHUB ---
def sync_excel_from_github():
    filename = "catalog_scolar_clasa_IX_TH_Turda-v15.xlsx"

    token = os.environ.get("GITHUB_TOKEN") or ""

    try:
        if hasattr(st, "secrets") and "GITHUB_TOKEN" in st.secrets:
            token = token or str(st.secrets["GITHUB_TOKEN"])
    except Exception:
        pass

    if not token:
        return False

    api_url = (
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

    try:
        req = urllib.request.Request(api_url, headers=headers)

        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status != 200:
                return False

            payload = json.loads(resp.read().decode("utf-8"))

        content_b64 = payload.get("content", "")

        if not content_b64:
            return False

        content = base64.b64decode(content_b64)

        return _atomic_replace_bytes(
            filename,
            content,
            _validate_excel
        )

    except Exception:
        return False

# Pentru avertizări distingem o citire confirmată de o copie locală anterioară.
_catalog_snapshot_confirmed = bool(sync_excel_from_github())

GESTIUNE_FILE = "gestiune_elevi.json"

def sync_gestiune_from_github():
    filename = GESTIUNE_FILE

    token = os.environ.get("GITHUB_TOKEN") or ""

    try:
        if hasattr(st, "secrets") and "GITHUB_TOKEN" in st.secrets:
            token = token or str(st.secrets["GITHUB_TOKEN"])
    except Exception:
        pass

    if not token:
        return False

    api_url = (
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

    temp_file = filename + ".download.tmp"

    try:
        req = urllib.request.Request(api_url, headers=headers)

        with urllib.request.urlopen(req, timeout=5) as resp:
            if resp.status != 200:
                return False

            payload = json.loads(resp.read().decode("utf-8"))

        content_b64 = payload.get("content", "")

        if not content_b64:
            return False

        content = base64.b64decode(content_b64)

        with open(temp_file, "wb") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())

        _validate_gestiune(temp_file)

        os.replace(temp_file, filename)
        return True

    except Exception:
        try:
            if os.path.exists(temp_file):
                os.remove(temp_file)
        except Exception:
            pass

        return False
        
try:
    _scholarship_snapshot_confirmed = sync_gestiune_from_github()
except Exception:
    _scholarship_snapshot_confirmed = False

def get_current_elevi_parinti():
    if os.path.exists(GESTIUNE_FILE):
        try:
            with open(GESTIUNE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list) and len(data) > 0:
                    elevi_list = []
                    for d in data:
                        nume_full = d.get("nume_complet", f"{d.get('nume','')} {d.get('initiala','')} {d.get('prenume','')}".strip())
                        nume_full = " ".join(nume_full.split())
                        elevi_list.append((
                            d["id"],
                            nume_full,
                            d["rand_excel"],
                            d["matricol"],
                            str(d.get("pin", "1234")),
                            str(d.get("status_scolar", "ACTIV")).upper(),
                            registered_scholarship(d),
                            d.get("ces") is True,
                        ))
                    return elevi_list
        except Exception:
            pass
    st.error(
        "Datele elevilor nu au putut fi încărcate din sursa privată. "
        "Portalul părinților a fost oprit pentru protejarea datelor."
    )
    st.stop()


def get_authenticated_student_details(student_rm_pg):
    target = str(student_rm_pg or "").strip().casefold()
    if not target:
        raise ValueError("RM/PG lipseste pentru elevul autentificat.")
    if not os.path.exists(GESTIUNE_FILE):
        raise ValueError("Datele administrative ale elevului nu sunt disponibile.")
    with open(GESTIUNE_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)
    matches = [
        d for d in data
        if str(d.get("matricol", "")).strip().casefold() == target
    ]
    if len(matches) != 1:
        raise ValueError("Datele administrative ale elevului nu pot fi identificate unic.")
    d = matches[0]
    address_parts = [
        d.get("strada", ""),
        d.get("numar_strada", ""),
        d.get("bloc", ""),
        d.get("apartament", ""),
        d.get("localitate", ""),
        d.get("judet", ""),
    ]
    return {
        "nume_complet": str(d.get("nume_complet", "")).strip(),
        "nr_matr": str(d.get("rand_excel", "")).strip(),
        "rm_pg": str(d.get("matricol", "")).strip(),
        "nume_mama": str(d.get("nume_mama", "")).strip(),
        "nume_tata": str(d.get("nume_tata", "")).strip(),
        "adresa": ", ".join(str(value).strip() for value in address_parts if str(value).strip()),
    }


# Lista celor 32 de elevi (ID, Nume, RM/PG, Nr. Matr., PIN)


ELEVI = get_current_elevi_parinti()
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

# Tutorial Neluțu: randat structural sus, înaintea autentificării, ca să fie mereu vizibil.
with st.container(key="nelutu_tutorial_top"):
    with st.popover("📖 GHID COMPLET — întregul sistem informatic + Neluțu 🤠", use_container_width=True):
        st.markdown(NELUTU_TUTORIAL_TEXT)

st.title("🏫 Colegiul 'Emil Negruțiu' Turda")
st.subheader("👨‍👩‍👧‍👦 Portal Părinți — Vizualizare Fișă Școlară Elev (IX TH)")
st.info("🔒 Acces securizat pentru părinți. Vă rugăm să vă autentificați mai jos cu Numărul Matricol și Codul PIN confidențial primit de la diriginte.")

auth_mode = st.radio(
    "Tip acces:",
    ("👨‍👩‍👧‍👦 Părinte / reprezentant legal", "🧑‍🏫 Diriginte — verificare portal"),
    horizontal=True,
    key="parent_portal_auth_mode",
)
teacher_mode = auth_mode.startswith("🧑‍🏫")

nr_matricol_input = ""
pin_input = ""
teacher_password_input = ""
teacher_selected_student = None

if teacher_mode:
    st.caption(
        "Mod de verificare pentru diriginte. Autentificarea părinților și PIN-urile elevilor "
        "rămân neschimbate."
    )
    teacher_password_input = st.text_input(
        "🔐 Parola dirigintelui:",
        value="",
        type="password",
        placeholder="Introduceți parola de acces",
        key="teacher_portal_password",
    ).strip()
else:
    col_auth1, col_auth2 = st.columns(2)

    with col_auth1:
        nr_matricol_input = st.text_input(
            "🔑 Introduceți Numărul Matricol:",
            value="",
            placeholder="Introduceți numărul matricol",
            help="Numărul matricol se găsește pe carnetul de elev sau adeverința de înscriere."
        ).strip()

    with col_auth2:
        pin_input = st.text_input(
            "🔒 Introduceți Codul PIN Confidențial (4 cifre):",
            value="",
            type="password",
            placeholder="Introduceți codul PIN",
            help="Codul PIN confidențial individual eliberat de către diriginte."
        ).strip()

def safe_str(val):
    if val is None:
        return ""
    return str(val).strip()


def resolve_student_row(wb, elev_info):
    """Rezolvă rândul elevului exclusiv prin RM/PG și verifică toate foile sursă."""
    required = ("Cultură Generală", "Module Tehnologice", "Absențe & Purtare", "Centralizator Medii")
    missing = [name for name in required if name not in wb.sheetnames]
    if missing:
        raise RuntimeError("Catalog incompatibil v15: lipsesc foi obligatorii.")

    expected_rm = str(elev_info[3]).strip()
    if not expected_rm:
        raise RuntimeError("RM/PG lipsește pentru elevul selectat.")

    rows = []
    for sheet_name in required:
        ws = wb[sheet_name]
        matches = [
            row for row in range(9, ws.max_row + 1)
            if str(ws.cell(row=row, column=4).value or "").strip().lower() == expected_rm.lower()
        ]
        if len(matches) != 1:
            raise RuntimeError(
                f"RM/PG trebuie să apară exact o dată în foaia {sheet_name}; "
                "afișarea a fost blocată pentru protecția datelor."
            )
        rows.append(matches[0])

    if len(set(rows)) != 1:
        raise RuntimeError("Rândul elevului nu este consistent între foile catalogului.")
    return rows[0]


def safe_float_str(val):
    if val is None or val == "":
        return "-"
    try:
        return f"{float(val):.2f}"
    except Exception:
        return str(val)

def _render_parent_school_situation(wb, student, *, status, catalog_confirmed, scholarship_confirmed, today):
    layout = (("Cultură Generală", DISCIPLINE_CG), ("Module Tehnologice", MODULE_TH))
    row = resolve_student_row(wb, student)
    subjects = read_subject_overview(wb, row, layout)
    summary = overview_summary(subjects)
    target_key = str(student[3]).strip().casefold()

    # Class aggregates keep the existing rankings. No other pupil's rows are rendered.
    means, absences = [], []
    for item in ELEVI:
        if str(item[3]).strip().casefold() == target_key:
            other_summary = summary
        else:
            other_row = resolve_student_row(wb, item)
            other_summary = overview_summary(read_subject_overview(wb, other_row, layout))
        means.append(other_summary["mg"])
        absences.append(other_summary["tot_abs"])
    valid_means = sorted((value for value in means if value is not None), reverse=True)
    rank_mg = f"Locul {valid_means.index(summary['mg']) + 1} din {len(ELEVI)}" if summary["mg"] is not None else "Fără medie generală"
    rank_abs = f"Locul {sorted(absences, reverse=True).index(summary['tot_abs']) + 1} din {len(ELEVI)}"

    st.subheader("Situația școlară")
    st.caption(f"Anul școlar {YEAR_START}–{YEAR_START + 1}")
    if not catalog_confirmed:
        st.warning("Catalogul nu a putut fi sincronizat. Situația afișată poate fi din ultima copie disponibilă.")
    col_kpi1, col_kpi2, col_kpi3, col_kpi4, col_kpi5 = st.columns(5)
    col_kpi1.metric("Media Cultură Gen.", safe_float_str(summary["mcg"]))
    col_kpi2.metric("Media Module TH.", safe_float_str(summary["mth"]))
    col_kpi3.metric("Media Generală", safe_float_str(summary["mg"]), help=rank_mg)
    col_kpi4.metric(
        "Media anuală la purtare", "Neîncheiată",
        help="Se stabilește la finalul anului școlar din cele 5 note pe intervale, apoi se aplică regulile privind absențele nemotivate.",
    )
    col_kpi5.metric("Total Absențe", f"{summary['tot_abs']} ({summary['abs_nem']} nem. / {summary['abs_mot']} mot.)", help=rank_abs)
    st.info(f"🏆 **Poziție în clasă** · Medii: **{rank_mg}** · Absențe: **{rank_abs}**")

    active = status not in ("TRANSFERAT", "RETRAS")
    scholarship = student[6] if len(student) > 6 else None
    ces_support = scholarship_confirmed and active and len(student) > 7 and student[7]
    indicators = build_indicators(
        subjects, today=today, scholarship=scholarship, catalog_confirmed=catalog_confirmed,
        scholarship_confirmed=scholarship_confirmed, active=active,
    )
    st.html(indicators_html(indicators, ces_support=ces_support))
    st.html(subjects_html(subjects, show_indicators=catalog_confirmed and active))

    st.markdown("#### 🧭 Note la purtare — cele 5 intervale de cursuri")
    try:
        token = os.environ.get("GITHUB_TOKEN") or ""
        try:
            if hasattr(st, "secrets") and "GITHUB_TOKEN" in st.secrets:
                token = token or str(st.secrets["GITHUB_TOKEN"])
        except Exception:
            pass
        registry = fetch_private_conduct_registry(token)
        conduct_rows = conduct_interval_rows(registry, student[3])
        st.dataframe(conduct_rows, use_container_width=True, hide_index=True)
    except ConductViewError:
        st.warning(
            "Notele la purtare nu pot fi confirmate momentan din sursa privată. "
            "Pentru protecția datelor nu afișăm note locale posibil învechite."
        )
    st.info(CONDUCT_ANNUAL_NOTICE)


student_found = None
pin_correct = False
teacher_authenticated = False

if teacher_mode:
    teacher_secret = os.environ.get("PARENT_PORTAL_TEACHER_PASSWORD") or ""
    try:
        if hasattr(st, "secrets") and "PARENT_PORTAL_TEACHER_PASSWORD" in st.secrets:
            teacher_secret = teacher_secret or str(st.secrets["PARENT_PORTAL_TEACHER_PASSWORD"])
    except Exception:
        pass

    if not teacher_secret:
        st.error(
            "❌ Accesul dirigintelui nu este configurat. "
            "Adăugați PARENT_PORTAL_TEACHER_PASSWORD în Streamlit Secrets."
        )
    elif not teacher_password_input:
        st.warning("👈 Introduceți parola dirigintelui.")
    elif not hmac.compare_digest(teacher_password_input, teacher_secret):
        st.error("❌ Parola dirigintelui este incorectă.")
    else:
        teacher_authenticated = True
        teacher_selected_student = st.selectbox(
            "👤 Selectați elevul pentru verificarea portalului:",
            ELEVI,
            format_func=lambda e: f"{e[1]} — Nr. matr. {e[2]}",
            key="teacher_portal_student",
        )
        student_found = teacher_selected_student
        pin_correct = True
else:
    if nr_matricol_input:
        for e in ELEVI:
            if nr_matricol_input == str(e[2]) or nr_matricol_input == str(e[3]) or nr_matricol_input.lower() == str(e[3]).lower():
                student_found = e
                if pin_input and pin_input == str(e[4]):
                    pin_correct = True
                break

if teacher_mode and not teacher_authenticated:
    pass
elif not teacher_mode and (not nr_matricol_input or not pin_input):
    st.warning("👈 Vă rugăm să completați atât Numărul Matricol, cât și Codul PIN confidențial de mai sus.")
elif not teacher_mode and not student_found:
    st.error("❌ Nu s-a găsit niciun elev cu acest Număr Matricol. Verificați carnetul elevului și încercați din nou.")
elif not teacher_mode and not pin_correct:
    st.error("❌ Cod PIN incorect pentru acest elev! Vă rugăm să verificați biletul confidențial primit de la diriginte.")
else:
    status_scolar = str(student_found[5] if len(student_found) > 5 else "ACTIV").upper()
    if status_scolar in ("TRANSFERAT", "RETRAS"):
        st.warning(
            f"ℹ️ Elev {status_scolar}. Situația școlară afișată este păstrată pentru consultarea "
            "istoricului existent."
        )

    col_hdr1, col_hdr2 = st.columns([3, 1])
    with col_hdr1:
       if teacher_mode:
           st.success(
               f"✅ Acces diriginte reușit — verificare portal pentru:"
               f" **{student_found[1]}** (Matricol {student_found[3]})"
           )
       else:
           st.success(
               f"✅ Autentificare securizată reușită pentru elevul:"
               f" **{student_found[1]}** (Matricol {student_found[3]})"
           )

    # --- ÎNREGISTRARE CONECTARE ÎN GOOGLE SHEETS (O SINGURĂ DATĂ PER SESIUNE) ---
    if "logged_to_sheet" not in st.session_state:
      st.session_state["logged_to_sheet"] = False

    if not teacher_mode and not st.session_state["logged_to_sheet"]:
      import requests

      try:
        nume_e = requests.utils.quote(str(student_found[1]))
        matr_e = requests.utils.quote(str(student_found[3]))
        url_call = f"{WEBAPP_URL}?elev={nume_e}&matricol={matr_e}"

        res = requests.get(url_call, timeout=8)

        if "SUCCESS_LOGGED" in res.text:
          st.session_state["logged_to_sheet"] = True
          st.toast(
              "✅ Autentificarea a fost înregistrată în Google Sheet!", icon="📊"
          )
        else:
          st.warning(
              "⚠️ Răspuns Google: "
              + (res.text[:100] if res.text else "Niciun răspuns")
          )
      except Exception as err:
        st.warning(f"⚠️ Eroare conectare Google Sheet: {err}")

    with col_hdr2:
      if st.button(
          "🔄 Actualizează Datele", use_container_width=True, type="primary"
      ):
        sync_excel_from_github()
        st.rerun()

    st.divider()


    # Neluțu: mic, discret și la un clic distanță. Asistentul se deschide doar la cerere.
    st.markdown(render_nelutu_corner("idle"), unsafe_allow_html=True)
    st.markdown(render_nelutu_corner_nudge(), unsafe_allow_html=True)
    if "nelutu_greeted" not in st.session_state:
        st.session_state["nelutu_greeted"] = True
        st.toast("🤠 Servus! Eu-s Neluțu. Te-ajut io pe unde-i baiu.")

    st.markdown("""
    <style>
    /* Tutorial: control Streamlit real, vizibil și fix pe toată lățimea. */
    .nelutu-corner .nelutu-corner-brau,.nelutu-corner .nelutu-bottom-brau{display:none!important}
    .st-key-nelutu_tutorial_top{position:sticky!important;top:0!important;z-index:10030!important}
    .st-key-nelutu_tutorial_top button{width:100%!important;min-height:46px!important;border-radius:0!important;border:0!important;background:#8a2f2a!important;color:#fff8df!important;font-weight:900!important;box-shadow:0 3px 12px rgba(55,38,20,.18)!important}
    /* Q&A: întreg trigger-ul Streamlit este invizibil, dar rămâne clickabil exact peste Neluțu. */
    .st-key-nelutu_qa_trigger div[data-testid="stPopover"]{position:fixed!important;right:24px!important;bottom:42px!important;z-index:10031!important;width:112px!important;height:132px!important;opacity:0!important;cursor:pointer!important}
    .st-key-nelutu_qa_trigger button{width:112px!important;height:132px!important;min-height:132px!important;border:0!important;padding:0!important;cursor:pointer!important}
    @media(max-width:640px){
      .st-key-nelutu_tutorial_top button{min-height:42px!important;font-size:11px!important}
      .st-key-nelutu_qa_trigger div[data-testid="stPopover"]{right:12px!important;bottom:38px!important;width:88px!important;height:104px!important}
      .st-key-nelutu_qa_trigger button{width:88px!important;height:104px!important;min-height:104px!important}
    }
    </style>
    """, unsafe_allow_html=True)


    with st.container(key="nelutu_qa_trigger"):
        with st.popover("🤠 Întreabă-l pe Neluțu", use_container_width=False):
            st.markdown("**🤠 Neluțu**")
            _nelutu_context = {"facts": [
                {"keywords": ("portal", "cum folosesc portalul"), "answer": "Ești autentificat în Portalul Părinților; pot explica orice zonă vizibilă aici, fără să modific date."}
            ]}
            _nelutu_mode = st.radio(
                "Ce dorești să facem?",
                ("Ghidul portalului", "Stăm la povești"),
                horizontal=True,
                key="nelutu_conversation_mode",
            )
            st.caption(
                "1. **Ghidul portalului** – Te ajut să descoperi și să folosești funcționalitățile portalului școlar.\n\n"
                "2. **Stăm la povești** – Putem vorbi despre orice! Îți răspund la întrebări, îți explic lucruri interesante și îți dau o mână de ajutor la temele pentru a doua zi. No, întreabă-mă ce vrei! 🤠"
            )
            _nelutu_mode_code = "portal" if _nelutu_mode == "Ghidul portalului" else "chat"
            # Formularul trimite întrebarea direct la Enter, fără al doilea clic.
            with st.form(key="nelutu_question_form", clear_on_submit=True):
                _nelutu_question = st.text_input(
                    "No, zâ ce vrei, ce-ți dorești ori ce vrei să afli:",
                    placeholder="Scrie-i lu’ Neluțu și apasă Enter...",
                    key="nelutu_question",
                )
                _nelutu_ask = st.form_submit_button("💬 Întreabă-l pe Neluțu", use_container_width=True)
            _nelutu_current_prompt = _nelutu_question.strip()
            if _nelutu_ask and _nelutu_current_prompt:
                with st.spinner("No, amu lasă-mă o țâră să cuget..."):
                    st.session_state["nelutu_answered_prompt"] = _nelutu_current_prompt
                    st.session_state["nelutu_answered_reply"] = _nelutu_answer_compat(_nelutu_current_prompt, _nelutu_context, _nelutu_mode_code)
            _kept_prompt, _nelutu_reply = _nelutu_fresh_reply(
                st.session_state.get("nelutu_answered_prompt"),
                st.session_state.get("nelutu_answered_reply"),
                _nelutu_current_prompt,
            )
            if _kept_prompt is None:
                st.session_state.pop("nelutu_answered_prompt", None)
                st.session_state.pop("nelutu_answered_reply", None)
            if _nelutu_reply is not None:
                st.markdown("**Neluțu:**")
                st.markdown(_nelutu_reply.text)
                if _nelutu_reply.source_label and _nelutu_reply.source_url:
                    st.caption("📚 Bază oficială:")
                    st.link_button(
                        _nelutu_reply.source_label,
                        _nelutu_reply.source_url,
                        use_container_width=True,
                        key=f"nelutu_source_{_nelutu_reply.intent}",
                    )

    try:
        _parent_student_key=normalize_student_key(student_found[3])
        reconcile_parent_inbox(_parent_student_key)
        _parent_notifications=list_notifications(
            recipient=RECIPIENT_PARENT,student_key=_parent_student_key
        )
        _parent_unread=list_notifications(
            recipient=RECIPIENT_PARENT,student_key=_parent_student_key,unread_only=True
        )
        if _parent_unread:
            st.info(f"🔔 Aveți {len(_parent_unread)} comunicare/comunicări noi de la școală.")
    except DocumentStorageError as _notification_error:
        st.warning(f"Notificările nu au putut fi sincronizate: {_notification_error}")

    parent_tab_school, parent_tab_leave, parent_tab_documents = st.tabs(
        ["🔔 Școală", "🚪 Învoire", "📁 Documente"]
    )

    try:
        school_documents = list_student_documents(
            student_found[3],
            direction="SCOALA_PARINTE",
        )
        unread_school_documents = [
            item for item in school_documents
            if not item.get("first_accessed_at_utc")
        ]

        if unread_school_documents:
            st.markdown(
                """
                <style>
                @keyframes schoolNoticePulse {
                    0% { box-shadow: 0 0 0 0 rgba(255, 75, 75, 0.55); }
                    70% { box-shadow: 0 0 0 12px rgba(255, 75, 75, 0); }
                    100% { box-shadow: 0 0 0 0 rgba(255, 75, 75, 0); }
                }
                div[data-testid="stExpander"]:has(.school-notice-marker) {
                    border: 2px solid #ff4b4b;
                    border-radius: 0.5rem;
                    animation: schoolNoticePulse 1.8s infinite;
                }
                </style>
                """,
                unsafe_allow_html=True,
            )

        notice_title = (
            f"🔔 Înștiințări de la școală — {len(unread_school_documents)} document(e) nou(i)"
            if unread_school_documents
            else "🔔 Înștiințări de la școală"
        )
        with parent_tab_school:
            if unread_school_documents:
                st.markdown(
                    '<span class="school-notice-marker"></span>',
                    unsafe_allow_html=True,
                )
            if not school_documents:
                st.info("Nu există înștiințări sau documente transmise de școală.")
            else:
                school_type_labels = {
                    "INSTIINTARE": "Înștiințare",
                    "DOCUMENT_SCOALA": "Document transmis de școală",
                    REPORT_TYPE: "Informare oficială individuală – raport diriginte",
                }
                selected_school_document_id = st.selectbox(
                    "Selectați documentul:",
                    [item["id"] for item in school_documents],
                    format_func=lambda doc_id: next(
                        (
                            f"{'🔔 NOU — ' if not item.get('first_accessed_at_utc') else '✅ '}"
                            f"{school_type_labels.get(item.get('document_type'), item.get('document_type'))} — "
                            f"{item.get('original_filename')}"
                        )
                        for item in school_documents
                        if item["id"] == doc_id
                    ),
                    key="parent_school_document_select",
                )
                selected_school_document = next(
                    item for item in school_documents
                    if item["id"] == selected_school_document_id
                )

                individual_report = selected_school_document.get("document_type") == REPORT_TYPE
                if teacher_mode:
                    st.caption("Mod de verificare: accesul dirigintelui nu generează confirmarea de primire a părintelui.")
                elif selected_school_document.get("first_accessed_at_utc"):
                    st.success("✅ Acest document a fost deja accesat prin contul autentificat aferent elevului.")
                elif individual_report:
                    st.warning("🔔 Informare oficială nouă. La deschidere se înregistrează automat confirmarea primirii în Catalog Online.")
                else:
                    st.warning("🔔 Document nou de la școală. Confirmarea de primire și luare la cunoștință va fi înregistrată numai când apăsați butonul de mai jos.")

                role_key = "teacher" if teacher_mode else "parent"
                access_key = f"school_document_access_{role_key}_{student_found[3]}_{selected_school_document_id}_{selected_school_document.get('sha256', '')}"
                open_label = ("📄 Verifică documentul (fără confirmare)" if teacher_mode else
                              "📄 Deschide raportul individual și confirmă primirea" if individual_report else
                              "📄 Deschide documentul și confirmă luarea la cunoștință")
                if st.button(open_label,
                    type="primary" if not selected_school_document.get("first_accessed_at_utc") else "secondary",
                    use_container_width=True,key=f"open_{access_key}"):
                    try:
                        access_was_new = False
                        if individual_report and not teacher_mode:
                            verified_meta, verified_content, access_was_new = open_individual_report(
                                _token(),student_rm_pg=student_found[3],student_name=student_found[1],
                                document_id=selected_school_document_id,parent_authenticated=bool(pin_correct and not teacher_mode))
                        else:
                            # Verifică PDF-ul înainte de orice confirmare.
                            verified_meta, verified_content = read_registered_document(student_found[3],selected_school_document_id)
                            if not teacher_mode and not selected_school_document.get("first_accessed_at_utc"):
                                access_result = register_first_school_document_access(
                                    student_rm_pg=student_found[3],student_name=student_found[1],document_id=selected_school_document_id)
                                access_was_new = bool(access_result.get("created"))
                                mark_parent_source_read(_parent_student_key, selected_school_document_id)
                        st.session_state[access_key] = {
                            "document_id": selected_school_document_id,
                            "filename": verified_meta.get("original_filename", "document"),
                            "mime_type": verified_meta.get("mime_type", "application/octet-stream"),
                            "content": verified_content,
                        }
                        if access_was_new:
                            st.success("✅ Confirmarea primirii a fost transmisă automat dirigintelui." if individual_report else
                                       "✅ Documentul a fost accesat. Confirmarea de primire și luare la cunoștință a fost înregistrată automat.")
                        elif not teacher_mode and not selected_school_document.get("first_accessed_at_utc"):
                            st.info("ℹ️ Prima accesare era deja înregistrată în sistem. Documentul poate fi consultat în continuare.")
                    except DocumentStorageError as ex:
                        st.session_state.pop(access_key,None)
                        st.error(f"Documentul nu poate fi accesat sau confirmat în siguranță: {ex}")

                opened_document = st.session_state.get(access_key)
                if (
                    opened_document
                    and opened_document.get("document_id") == selected_school_document_id
                ):
                    st.download_button(
                        "📥 Descarcă documentul de la școală",
                        data=opened_document["content"],
                        file_name=opened_document["filename"],
                        mime=opened_document["mime_type"],
                        use_container_width=True,
                        key=f"download_{access_key}",
                    )
    except DocumentStorageError as ex:
        st.error(f"Înștiințările de la școală nu pot fi încărcate în siguranță: {ex}")

    with parent_tab_leave:
        try:
            leave_student = get_authenticated_student_details(student_found[3])
            leave_parent_options = []
            if leave_student["nume_mama"]:
                leave_parent_options.append((leave_student["nume_mama"], "Părinte"))
            if leave_student["nume_tata"]:
                leave_parent_options.append((leave_student["nume_tata"], "Părinte"))

            current_leave_request = get_leave_request_for_day(student_found[3])
            leave_status = current_leave_request.get("status") if current_leave_request else None

            if current_leave_request:
                _persistent_leave_event = {
                    "message": "Catalog Online: a fost transmisă o cerere de învoire care poate fi verificată în Inbox-ul dirigintelui."
                }
                _persistent_leave_wa = _teacher_whatsapp_link(_persistent_leave_event)
                if _persistent_leave_wa:
                    st.link_button(
                        "📲 Deschide WhatsApp către diriginte",
                        _persistent_leave_wa,
                        use_container_width=True,
                        key=f"leave_existing_wa_{current_leave_request.get('id')}_{current_leave_request.get('revision', 1)}",
                    )

            if leave_status == LEAVE_STATUS_APPROVED:
                st.success("✅ ÎNVOIRE APROBATĂ")
                st.markdown(
                    f"**Data:** {current_leave_request.get('request_date')}  \n"
                    f"**Ora plecării:** {current_leave_request.get('departure_time')}  \n"
                    f"**Motiv:** {current_leave_request.get('reason_label')}"
                )
                st.info(
                    "Biletul de voie reprezintă acordul părintelui/reprezentantului legal și "
                    "aprobarea dirigintelui pentru părăsirea unității. Nu reprezintă o "
                    "motivare/scutire și nu modifică automat absențele."
                )
                try:
                    _, leave_pdf = read_approved_leave_pass(
                        student_found[3], current_leave_request["id"]
                    )
                    st.download_button(
                        "📥 Descarcă biletul de voie aprobat",
                        data=leave_pdf,
                        file_name=f"Bilet_de_voie_{current_leave_request['request_date']}.pdf",
                        mime="application/pdf",
                        use_container_width=True,
                        key="leave_pass_download",
                    )
                except DocumentStorageError as ex:
                    st.error(f"Biletul aprobat nu poate fi descărcat în siguranță: {ex}")
            else:
                if leave_status == LEAVE_STATUS_PENDING:
                    st.warning(
                        "⏳ Solicitarea este în așteptarea aprobării dirigintelui. Elevul poate "
                        "părăsi unitatea de învățământ numai după aprobarea solicitării și "
                        "emiterea biletului de voie."
                    )
                elif leave_status == LEAVE_STATUS_REFUSED:
                    st.error("❌ Solicitarea de învoire a fost refuzată de profesorul diriginte.")
                    st.info("Puteți reformula solicitarea pentru astăzi, alegând o nouă oră viitoare și/sau motivul.")
                elif leave_status == LEAVE_STATUS_EXPIRED:
                    st.error(
                        "❌ Solicitarea nu a fost aprobată până la ora de plecare solicitată și "
                        "este considerată refuzată. Elevul nu poate părăsi unitatea de învățământ "
                        "în baza acestei solicitări."
                    )
                    st.info("Puteți reformula solicitarea pentru astăzi, alegând o nouă oră viitoare.")

                if not leave_parent_options:
                    st.warning(
                        "Nu există încă un părinte/reprezentant legal înregistrat pentru acest elev. "
                        "Contactați dirigintele pentru actualizarea datelor."
                    )
                else:
                    existing_parent = current_leave_request.get("parent_name") if current_leave_request else None
                    parent_index = next(
                        (idx for idx, item in enumerate(leave_parent_options) if item[0] == existing_parent), 0
                    )
                    selected_leave_parent = st.selectbox(
                        "Persoana care transmite solicitarea:",
                        leave_parent_options,
                        index=parent_index,
                        format_func=lambda item: f"{item[0]} — {item[1]}",
                        key="leave_parent",
                    )
                    st.text_input(
                        "Elev:",
                        value=leave_student["nume_complet"] or student_found[1],
                        disabled=True,
                        key="leave_student_name",
                    )
                    st.date_input(
                        "Data învoirii:",
                        value=datetime.date.today(),
                        min_value=datetime.date.today(),
                        max_value=datetime.date.today(),
                        disabled=True,
                        key="leave_date",
                    )
                    default_time = (
                        datetime.time.fromisoformat(current_leave_request["departure_time"])
                        if current_leave_request and current_leave_request.get("departure_time")
                        else (datetime.datetime.now() + datetime.timedelta(minutes=30)).time().replace(second=0, microsecond=0)
                    )
                    departure_time = st.time_input(
                        "Ora solicitată pentru plecare:",
                        value=default_time,
                        step=300,
                        key="leave_departure_time",
                    )
                    reason_codes = list(LEAVE_PASS_REASONS.keys())
                    existing_reason = current_leave_request.get("reason_code") if current_leave_request else None
                    reason_index = reason_codes.index(existing_reason) if existing_reason in reason_codes else 0
                    reason_code = st.selectbox(
                        "Motivul învoirii:",
                        reason_codes,
                        index=reason_index,
                        format_func=lambda code: LEAVE_PASS_REASONS[code],
                        key="leave_reason",
                    )
                    st.warning(
                        "Biletul de voie nu reprezintă o motivare/scutire. Pentru absențele "
                        "consemnate în catalog ca urmare a învoirii trebuie prezentată o "
                        "motivare/scutire valabilă, conform procedurilor aplicabile."
                    )
                    st.caption(
                        "Prin transmitere vă exprimați acordul pentru ca elevul să părăsească "
                        "unitatea la ora solicitată. Solicitarea nu constituie însă permisiune "
                        "de plecare până la aprobarea dirigintelui."
                    )
                    button_label = (
                        "✏️ Reformulează și transmite solicitarea"
                        if current_leave_request else "📨 Transmite solicitarea de învoire"
                    )
                    if st.button(button_label, type="primary", use_container_width=True, key="leave_submit"):
                        try:
                            _leave_record=submit_or_reformulate_leave_request(
                                student_rm_pg=student_found[3],
                                school_year="2026-2027",
                                parent_name=selected_leave_parent[0],
                                student_name=leave_student["nume_complet"] or student_found[1],
                                departure_time=departure_time.strftime("%H:%M"),
                                reason_code=reason_code,
                                expected_revision=current_leave_request.get("revision") if current_leave_request else None,
                            )
                            _event,_wa_link=_register_teacher_alert(
                                event_type="CERERE_INVOIRE",source_type="INVOIRE",
                                source_id=_leave_record["id"],source_revision=_leave_record.get("revision",1),
                                student_key=_leave_record["student_key"],title="Cerere de învoire nouă",
                                message="Catalog Online: a fost primită o cerere de învoire care necesită verificare.",
                                created_at_utc=_leave_record.get("transmitted_at_utc"),
                            )
                            if _wa_link:
                                st.link_button("📲 Deschide WhatsApp către diriginte",_wa_link,use_container_width=True)
                            st.success(
                                "✅ Solicitarea a fost transmisă profesorului diriginte și este în "
                                "așteptarea aprobării. Elevul poate părăsi unitatea de învățământ "
                                "numai după aprobarea solicitării și emiterea biletului de voie."
                            )
                            st.rerun()
                        except (ValueError, DocumentStorageError) as ex:
                            st.error(f"❌ Solicitarea nu a fost transmisă: {ex}")
                        except Exception:
                            st.error("❌ Eroare neașteptată. Solicitarea nu este considerată transmisă.")
        except (ValueError, DocumentStorageError) as ex:
            st.error(f"Solicitarea de învoire nu poate fi încărcată în siguranță: {ex}")

    with parent_tab_documents:
        st.caption(
            "Selectați secțiunea corespunzătoare documentului sau solicitării pe care doriți "
            "să o transmiteți către școală pentru elevul autentificat."
        )

        type_labels = {
            "CARTE_IDENTITATE": "Carte de identitate",
            "DOVADA_ADRESA": "Dovadă adresă",
            "CERTIFICAT_NASTERE": "Certificat de naștere",
            "DIVERSE": "Diverse",
            "SCUTIRE_MEDICALA": "Scutire medicală",
            "CERERE_BURSA": "Cerere bursă",
            "ACORD_PRELUCRARE_DATE": "Acord prelucrare date",
            "DECLARATIE_VENITURI_NETE_IMPOZABILE": "Declarație venituri nete impozabile",
            "DOCUMENTE_MEDICALE": "Documente medicale",
            "CI_PARINTE_TUTORE": "CI părinte / tutore",
            "CERTIFICATE_NASTERE_FRATI_SURORI": "Certificate naștere frați / surori",
            "CERTIFICAT_CASATORIE_PARINTI": "Certificat căsătorie părinți",
            "HOTARARE_SENTINTA_DIVORT": "Hotărâre / sentință divorț",
            "CERTIFICAT_DECES_PARINTE": "Certificat deces părinte",
            "ALTE_DOCUMENTE_JUSTIFICATIVE": "Alte documente justificative",
        }

        def render_document_upload(category, key_prefix, scholarship_type=None):
            document_types = sorted(DOCUMENT_CATEGORIES[category])
            document_type = st.selectbox(
                "Tipul documentului",
                document_types,
                format_func=lambda value: type_labels.get(value, value),
                key=f"{key_prefix}_type",
            )
            uploaded_document = st.file_uploader(
                "Selectează documentul (PDF, JPG/JPEG sau PNG)",
                type=["pdf", "jpg", "jpeg", "png"],
                accept_multiple_files=False,
                key=f"{key_prefix}_upload",
            )
            send_document = st.button(
                "📤 Salvează și trimite",
                use_container_width=True,
                key=f"{key_prefix}_send",
            )
            if send_document and uploaded_document is None:
                st.warning("Selectați mai întâi documentul care trebuie transmis.")
            elif send_document:
                try:
                    record, validated_bytes = build_document_record(
                        student_rm_pg=student_found[3],
                        direction="PARINTE_SCOALA",
                        category=category,
                        document_type=document_type,
                        original_filename=uploaded_document.name,
                        mime_type=uploaded_document.type,
                        content=uploaded_document.getvalue(),
                        school_year="2026-2027",
                        scholarship_type=scholarship_type,
                        sender_role="PARINTE_REPREZENTANT",
                        recipient_role="DIRIGINTE",
                    )
                    store_new_document(record, validated_bytes)
                    _event,_wa_link=_register_teacher_alert(
                        event_type="DOCUMENT_PARINTE",source_type="DOCUMENT",
                        source_id=record["id"],student_key=record["student_key"],
                        title="Document nou de la părinte/reprezentant legal",
                        message="Catalog Online: a fost primit un document nou de la un părinte. Accesați Inbox-ul dirigintelui.",
                        created_at_utc=record.get("created_at_utc"),
                    )
                    if _wa_link:
                        st.link_button("📲 Deschide WhatsApp către diriginte",_wa_link,use_container_width=True)
                    st.success(
                        "✅ Documentul a fost salvat și înregistrat. Transmiterea a fost confirmată."
                    )
                except (ValueError, DocumentStorageError) as ex:
                    st.error(f"❌ Documentul nu a fost transmis: {ex}")
                except Exception:
                    st.error("❌ Eroare neașteptată. Documentul nu este considerat transmis.")

        # Refolosim registrul doar în această afișare, niciodată la salvare.
        excuse_registry = None
        try:
            _sent_parent_documents = list_student_documents(
                student_found[3],
                direction="PARINTE_SCOALA",
            )
            st.markdown("#### 📬 Documente deja transmise dirigintelui")
            if not _sent_parent_documents:
                st.info("Nu există încă documente transmise dirigintelui pentru elevul autentificat.")
            else:
                _sent_parent_id = st.selectbox(
                    "Document transmis:",
                    [item["id"] for item in _sent_parent_documents],
                    format_func=lambda doc_id: next(
                        (
                            f"{type_labels.get(item.get('document_type'), item.get('document_type'))} — "
                            f"{item.get('original_filename')} — {item.get('created_at_utc', '')[:10]}"
                        )
                        for item in _sent_parent_documents
                        if item["id"] == doc_id
                    ),
                    key="parent_sent_document_select",
                )
                _sent_parent_record = next(
                    item for item in _sent_parent_documents if item["id"] == _sent_parent_id
                )
                _sent_confirmed = True
                if _sent_parent_record.get("category") == "MOTIVARE_PARINTE":
                    excuse_registry, _ = load_parent_excuse_registry()
                    _sent_excuse = get_parent_excuse_for_document(
                        student_found[3], _sent_parent_id, registry=excuse_registry
                    )
                    if not _sent_excuse or _sent_excuse.get("status") != "TRANSMIS":
                        _sent_confirmed = False
                        if _sent_excuse and _sent_excuse.get("status") == "ANULAT":
                            st.warning("Cerere anulată. Orele nu se scad din plafon. Puteți depune o cerere corectă.")
                        else:
                            st.warning("Înregistrarea cererii nu este confirmată. Contactați dirigintele.")
                _sent_status = "Document transmis și înregistrat" if _sent_confirmed else "Document în istoric"
                st.caption(
                    f"{_sent_status} | An școlar: {_sent_parent_record.get('school_year')} | "
                    f"Dimensiune: {_sent_parent_record.get('size_bytes', 0)} bytes"
                )
                try:
                    _sent_meta, _sent_content = read_registered_document(
                        student_found[3], _sent_parent_id
                    )
                    st.download_button(
                        "📥 Descarcă documentul transmis",
                        data=_sent_content,
                        file_name=_sent_meta.get("original_filename", "document"),
                        mime=_sent_meta.get("mime_type", "application/octet-stream"),
                        use_container_width=True,
                        key="parent_download_sent_document",
                    )
                except DocumentStorageError as ex:
                    st.error(f"Documentul transmis nu poate fi deschis în siguranță: {ex}")
                _persistent_doc_wa = _teacher_whatsapp_link(
                    {"message": "Catalog Online: aveți un document transmis de un părinte/reprezentant legal. Accesați Inbox-ul dirigintelui."}
                )
                if _sent_confirmed and _persistent_doc_wa:
                    st.link_button(
                        "📲 Deschide WhatsApp către diriginte",
                        _persistent_doc_wa,
                        use_container_width=True,
                        key=f"parent_sent_document_wa_{_sent_parent_id}",
                    )
        except DocumentStorageError as ex:
            st.error(f"Documentele deja transmise nu pot fi încărcate în siguranță: {ex}")

        tab_personal, tab_medical, tab_scholarship, tab_excuse = st.tabs(
            [
                "👤 Dosar personal",
                "🏥 Scutiri medicale",
                "🎓 Dosar bursă",
                "📝 Motivare absențe părinte",
            ]
        )

        with tab_personal:
            st.markdown("#### Dosar personal")
            st.caption("Selectați tipul documentului pe care doriți să îl încărcați.")
            render_document_upload("DOSAR_PERSONAL", "doc_personal")

        with tab_medical:
            st.markdown("#### Scutiri medicale")
            st.caption("Încărcați scutirea medicală pe care doriți să o transmiteți dirigintelui.")
            render_document_upload("SCUTIRE_MEDICALA", "doc_medical")

        with tab_scholarship:
            st.markdown("#### Dosar bursă")
            st.caption(
                "Selectați tipul bursei, apoi tipul documentului pe care doriți să îl încărcați."
            )
            scholarship_tabs = st.tabs(
                [
                    "🏅 Merit",
                    "💰 Socială – venit",
                    "👨‍👩‍👧 Socială – orfan",
                    "🏥 Socială – medicală",
                    "👩‍🍼 Mame minore",
                    "♿ CES",
                ]
            )
            scholarship_types = [
                "MERIT",
                "SOCIALA_VENIT",
                "SOCIALA_ORFAN",
                "SOCIALA_MEDICALA",
                "SOCIALA_MAME_MINORE",
                "CES",
            ]
            scholarship_keys = [
                "merit",
                "sociala_venit",
                "sociala_orfan",
                "sociala_medicala",
                "mame_minore",
                "ces",
            ]
            for scholarship_tab, scholarship_type, scholarship_key in zip(
                scholarship_tabs, scholarship_types, scholarship_keys
            ):
                with scholarship_tab:
                    render_document_upload(
                        "DOSAR_BURSA",
                        f"doc_bursa_{scholarship_key}",
                        scholarship_type=scholarship_type,
                    )

        with tab_excuse:
            try:
                excuse_student = get_authenticated_student_details(student_found[3])
                sent = st.session_state.pop("excuse_sent", None)
                if sent and sent[0] == student_found[3]:
                    st.success(
                        "✅ Cererea a fost transmisă cu succes dirigintelui și este considerată depusă. "
                        "Nu este necesar să prezentați la școală aceeași cerere în format tipărit."
                    )
                    if sent[1]:
                        st.link_button("📲 Deschide WhatsApp către diriginte", sent[1], use_container_width=True)
                selected_day = st.session_state.get("excuse_absence_date", datetime.date.today())
                excuse_usage = parent_excuse_usage(
                    student_found[3], "2026-2027", selected_day, registry=excuse_registry
                )
                st.metric(
                    "Ore disponibile pentru cereri în anul școlar 2026-2027",
                    f"{excuse_usage['remaining_hours']} / {excuse_usage['annual_limit']}",
                )

                parent_options = []
                if excuse_student["nume_mama"]:
                    parent_options.append((excuse_student["nume_mama"], "Părinte"))
                if excuse_student["nume_tata"]:
                    parent_options.append((excuse_student["nume_tata"], "Părinte"))

                if not parent_options:
                    st.warning(
                        "Nu există încă un părinte/reprezentant legal înregistrat pentru acest elev. "
                        "Contactați dirigintele pentru actualizarea datelor."
                    )
                else:
                    selected_parent = st.selectbox(
                        "Persoana care transmite cererea:",
                        parent_options,
                        format_func=lambda item: f"{item[0]} — {item[1]}",
                        key="excuse_parent",
                    )

                    st.text_input(
                        "Elev:",
                        value=excuse_student["nume_complet"] or student_found[1],
                        disabled=True,
                        key="excuse_student_name",
                    )
                    st.text_input(
                        "Adresa elevului:",
                        value=excuse_student["adresa"],
                        disabled=True,
                        key="excuse_address",
                    )
                    st.text_input(
                        "NR. MATR.:",
                        value=excuse_student["nr_matr"],
                        disabled=True,
                        key="excuse_nr_matr",
                    )
                    absence_date = st.date_input(
                        "Data absenței:",
                        value=datetime.date.today(),
                        max_value=datetime.date.today(),
                        key="excuse_absence_date",
                    )
                    if absence_date is None:
                        raise ValueError("Selectați data absenței.")
                    if absence_date != selected_day:
                        st.rerun()
                    max_hours = min(excuse_usage["daily_remaining_hours"], excuse_usage["remaining_hours"])
                    st.caption(
                        f"Maximum {excuse_usage['daily_limit']} ore pe zi pentru fiecare elev, "
                        f"cumulat pentru ambii părinți. Ore disponibile pentru {absence_date:%d.%m.%Y}: {max_hours}."
                    )
                    if not excuse_usage["remaining_hours"]:
                        st.warning("Plafonul anual a fost atins.")
                    elif not max_hours:
                        st.warning("Plafonul zilnic a fost atins pentru această dată.")
                    previous_hours = st.session_state.get("excuse_hours")
                    requested_hours = st.number_input(
                        "Numărul de ore absente în ziua selectată:",
                        min_value=1 if max_hours else 0,
                        max_value=max_hours,
                        value=1 if max_hours else 0,
                        step=1,
                        disabled=not max_hours,
                        key="excuse_hours",
                    )
                    # Streamlit poate reseta câmpul când altă cerere schimbă maximul.
                    hours_reset = previous_hours is not None and previous_hours != requested_hours
                    preview_fields = (student_found[3], selected_parent, absence_date, requested_hours)
                    if not max_hours or st.session_state.get("excuse_preview_fields") != preview_fields:
                        st.session_state.pop("excuse_preview_pdf", None)

                    st.caption(
                        "Cererea va fi considerată depusă la diriginte numai după confirmarea "
                        "generării, salvării și transmiterii documentului."
                    )
                    preview_excuse = st.button(
                        "📄 Generează previzualizare PDF",
                        use_container_width=True,
                        disabled=not max_hours,
                        key="excuse_generate_preview",
                    )
                    if preview_excuse and max_hours and not hours_reset:
                        try:
                            preview_pdf = generate_parent_excuse_pdf(
                                parent_name=selected_parent[0],
                                parent_role=selected_parent[1],
                                student_name=excuse_student["nume_complet"] or student_found[1],
                                student_address=excuse_student["adresa"],
                                nr_matr=excuse_student["nr_matr"],
                                absence_date=absence_date,
                                hours=requested_hours,
                            )
                            st.session_state["excuse_preview_fields"] = preview_fields
                            st.session_state["excuse_preview_pdf"] = preview_pdf
                        except ValueError as ex:
                            st.error(f"PDF-ul nu poate fi generat: {ex}")

                    if st.session_state.get("excuse_preview_pdf"):
                        st.download_button(
                            "📥 Descarcă previzualizarea PDF",
                            data=st.session_state["excuse_preview_pdf"],
                            file_name="Scutire_Motivare_Absente_PREVIZUALIZARE.pdf",
                            mime="application/pdf",
                            use_container_width=True,
                            key="excuse_download_preview",
                        )
                        st.info(
                            "Previzualizarea nu este transmisă dirigintelui și nu consumă ore "
                            "din plafonul anual."
                        )

                    send_excuse = st.button(
                        "📨 Generează, salvează și trimite",
                        use_container_width=True,
                        type="primary",
                        disabled=not max_hours,
                        key="excuse_send_preview",
                    )
                    if (preview_excuse or send_excuse) and hours_reset and max_hours:
                        st.warning("Disponibilul s-a schimbat. Verificați numărul de ore și încercați din nou.")
                    elif send_excuse and max_hours:
                        try:
                            validate_parent_excuse_hours(student_found[3], "2026-2027", requested_hours, absence_date)
                            final_pdf = generate_parent_excuse_pdf(
                                parent_name=selected_parent[0],
                                parent_role=selected_parent[1],
                                student_name=excuse_student["nume_complet"] or student_found[1],
                                student_address=excuse_student["adresa"],
                                nr_matr=excuse_student["nr_matr"],
                                absence_date=absence_date,
                                hours=requested_hours,
                            )
                            record, validated_pdf = build_document_record(
                                student_rm_pg=student_found[3],
                                direction="PARINTE_SCOALA",
                                category="MOTIVARE_PARINTE",
                                document_type="MOTIVARE_ABSENTE_PARINTE",
                                original_filename=f"Scutire_Motivare_Absente_{absence_date.isoformat()}.pdf",
                                mime_type="application/pdf",
                                content=final_pdf,
                                school_year="2026-2027",
                                sender_role="PARINTE_REPREZENTANT",
                                recipient_role="DIRIGINTE",
                            )
                            existing_record = find_parent_excuse_document(
                                student_found[3], "2026-2027", record["sha256"]
                            )
                            if existing_record is None:
                                store_new_document(record, validated_pdf)
                            else:
                                record = existing_record
                            register_transmitted_parent_excuse(
                                student_rm_pg=student_found[3],
                                school_year="2026-2027",
                                absence_date=absence_date.isoformat(),
                                hours=requested_hours,
                                document_id=record["id"],
                                parent_name=selected_parent[0],
                            )
                            _event,_wa_link=_register_teacher_alert(
                                event_type="DOCUMENT_PARINTE",source_type="DOCUMENT",
                                source_id=record["id"],student_key=record["student_key"],
                                title="Motivare/Scutire transmisă de părinte",
                                message="Catalog Online: a fost primită o motivare/scutire de la un părinte. Accesați Inbox-ul dirigintelui.",
                                created_at_utc=record.get("created_at_utc"),
                            )
                            st.session_state.pop("excuse_preview_pdf", None)
                            st.session_state.pop("excuse_preview_fields", None)
                            st.session_state["excuse_sent"] = (student_found[3], _wa_link)
                            st.rerun()
                        except (ValueError, DocumentStorageError) as ex:
                            st.error(f"❌ Cererea nu este considerată transmisă: {ex}")
                        except Exception:
                            st.error("❌ Eroare neașteptată. Cererea nu este considerată transmisă.")
            except (ValueError, DocumentStorageError) as ex:
                st.error(f"Formularul de motivare nu poate fi încărcat: {ex}")

    if not os.path.exists(excel_path):
        st.error(f"Fișierul catalog '{excel_path}' nu a fost găsit.")
    else:
        wb = None
        try:
            wb = openpyxl.load_workbook(excel_path, data_only=True)
            _render_parent_school_situation(
                wb, student_found, status=status_scolar, catalog_confirmed=_catalog_snapshot_confirmed,
                scholarship_confirmed=_scholarship_snapshot_confirmed,
                today=datetime.datetime.now(ZoneInfo("Europe/Bucharest")).date(),
            )
        except Exception:
            st.error("Situația școlară nu a putut fi citită sau identitatea elevului nu a putut fi confirmată.")
        finally:
            if wb is not None:
                wb.close()

st.markdown("---")
st.caption("© 2026 Prof. Ec. Gherman Octavian-Theodor. Toate drepturile de autor rezervate.")
st.caption("🏫 Colegiul 'Emil Negruțiu' Turda — Sistem Școlar Securizat pentru Părinți | Date actualizate în timp real.")
