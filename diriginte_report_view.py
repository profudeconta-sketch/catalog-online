"""Interfață Streamlit pentru raportul cumulativ. Exclusiv zona profesorilor."""
from datetime import datetime, date
import streamlit as st

from diriginte_report import BUCHAREST, INTERVALS, YEAR, current_interval, fmt, label_date
from diriginte_report_storage import archive_current_report, prepare_current_report, read_archived_report
from diriginte_report_pdf import generate_diriginte_pdf
from individual_report_publication import publication_status, publish_due_report
from document_storage import DocumentStorageError

STATE_KEY = "_diriginte_interval_report_v3"


def render_diriginte_interval_report(token, student_names=None):
    st.subheader("📑 Raport cumulativ al dirigintelui — pe intervale de cursuri")
    st.caption("Situația de la începutul anului școlar până la data întocmirii. "
               "Raportul final poate fi arhivat din ultima zi a intervalului, după înregistrarea notelor la purtare. "
               "Arhiva păstrează PDF-ul exact pentru consultare ulterioară.")
    today = datetime.now(BUCHAREST).date()
    current = current_interval(today)
    if current is None or today >= date(2027,9,1):
        st.info("Perioada configurată pentru raport este anul școlar 2026–2027.")
    default = current.number if current else 1
    options = [i.number for i in INTERVALS]
    interval = st.selectbox("Interval de cursuri", options, index=options.index(default),
                            format_func=lambda n: f"Intervalul {n} · {label_date(INTERVALS[n-1].start_date)} – {label_date(INTERVALS[n-1].end_date)}",
                            key="diriginte_report_interval")
    state = st.session_state.get(STATE_KEY)
    if state is not None and state["interval"] != interval:
        st.session_state.pop(STATE_KEY,None)
        state = None
    live = bool(current and current.number == interval and today < date(2027,9,1))
    # Consultăm automat arhiva o singură dată la selectarea intervalului.
    # Nu relansăm analiza catalogului și nu scriem nimic la simpla deschidere.
    auto_open = st.session_state.get("_diriginte_archive_checked_interval_v3") != interval
    if auto_open:
        st.session_state["_diriginte_archive_checked_interval_v3"] = interval
    first, second = st.columns(2)
    if first.button("📊 Calculează situația la zi", key="diriginte_prepare_report", disabled=not live, use_container_width=True):
        st.session_state.pop(STATE_KEY,None)
        state = None
        try:
            with st.spinner("Se verifică sursele private și se calculează indicatorii…"):
                report = prepare_current_report(token)
                if report["interval"] != interval:
                    raise RuntimeError("Intervalul s-a schimbat. Selectați din nou.")
                pdf = generate_diriginte_pdf(report)
                state = dict(interval=interval,report=report,pdf=pdf,archived=False)
                st.session_state[STATE_KEY] = state
        except Exception as ex:
            st.error(f"Raportul nu a putut fi pregătit în siguranță: {ex}")
    manual_open = second.button("📁 Deschide raportul arhivat", key="diriginte_open_archive", use_container_width=True)
    if manual_open or (auto_open and state is None):
        try:
            with st.spinner("Se verifică integritatea arhivei…"):
                item = read_archived_report(interval)
            if item is None and manual_open:
                st.info("Nu există încă un raport arhivat pentru acest interval.")
            elif item is not None:
                report,pdf = item
                state = dict(interval=interval,report=report,pdf=pdf,archived=True)
                st.session_state[STATE_KEY] = state
        except Exception as ex:
            st.error(f"Arhiva nu a putut fi deschisă în siguranță: {ex}")
    if not live:
        st.caption("Pentru intervalele anterioare se consultă raportul arhivat. "
                   "Datele de astăzi nu sunt prezentate retroactiv ca situație istorică.")
    publication_panel = st.expander("📬 Publicarea individuală și confirmările părinților", expanded=False,
                                    key="individual_report_publication", on_change="rerun")
    if publication_panel.open:
        with publication_panel:
            try:
                status_key=f"_individual_report_status_{interval}"
                if st.button("🔄 Actualizează confirmările",key=f"individual_report_refresh_{interval}"):
                    st.session_state.pop(status_key,None)
                if status_key not in st.session_state:
                    st.session_state[status_key]=publication_status(token,interval)
                status=st.session_state[status_key]
                if status is None:
                    st.info("Rapoartele individuale nu sunt încă publicate. Publicarea automată se efectuează în ultima zi a intervalului după completarea notelor la purtare.")
                    if today==INTERVALS[interval-1].end_date and st.button("Verifică și publică acum (rezervă)",key=f"individual_report_publish_{interval}"):
                        with st.spinner("Se validează toate sursele și se publică atomic…"):
                            result=publish_due_report(token)
                        st.session_state.pop(status_key,None)
                        if result["status"] in ("PUBLISHED","ALREADY_PUBLISHED"):
                            st.success(f"{result['count']} rapoarte individuale publicate.")
                            st.rerun()
                        elif result["status"]=="WAITING_CONDUCT":
                            st.warning("Lipsesc note la purtare; publicarea este blocată în siguranță.")
                else:
                    docs=status["documents"]
                    received=sum(bool(d.get("first_accessed_at_utc")) for d in docs)
                    c1,c2,c3=st.columns(3)
                    c1.metric("Publicate",len(docs)); c2.metric("Accesate",received); c3.metric("Neaccesate",len(docs)-received)
                    st.caption("Confirmările provin din prima deschidere prin contul părintelui, nu din modul de verificare al dirigintelui.")
                    names=student_names or {}
                    records=[]
                    for d in docs:
                        timestamp=d.get("first_accessed_at_utc")
                        time_local=datetime.fromisoformat(timestamp).astimezone(BUCHAREST).strftime("%d.%m.%Y %H:%M:%S") if timestamp else "—"
                        records.append({"Elev":names.get(d["student_key"],"Elev"),"Stare":"Accesat" if timestamp else "Neaccesat","Prima accesare (ora României)":time_local})
                    st.dataframe(records,hide_index=True,use_container_width=True)
            except (DocumentStorageError, ValueError, RuntimeError) as ex:
                st.error(f"Starea publicării nu poate fi confirmată: {ex}")
    if state is None:
        return
    report = state["report"]
    archived = state["archived"]
    if archived:
        label = f"Raport revizuit (revizia {report['revision']:02d})" if report.get("revision") in (2, 3, 4) else "Raport de interval"
        st.success(f"{label} arhivat; situația la {report['cutoff']}.")
        if report.get("revision") in (2, 3, 4):
            st.caption("Versiunile anterioare sunt păstrate separat în arhiva privată.")

    else:
        st.caption(f"Previzualizare · date confirmate la {report['captured_at'][:16].replace('T',' ')}. "
                   "Actualizați înainte de arhivare dacă au fost înregistrate date noi.")
        if report["final_ready"] and live:
            st.success("Interval încheiat și toate notele la purtare necesare sunt înregistrate. Raportul poate fi arhivat.")
            if st.button("🔒 Întocmește și arhivează raportul de interval", type="primary",
                         key="diriginte_save_report", use_container_width=True):
                try:
                    with st.spinner("Reverificare surse și arhivare privată…"):
                        (report,pdf), created = archive_current_report(token,interval,report["source_sha256"])
                    state = dict(interval=interval,report=report,pdf=pdf,archived=True)
                    st.session_state[STATE_KEY] = state
                    archived = True
                    st.success("Raport arhivat și verificat." if created else "Raportul era deja arhivat. A fost deschis documentul existent.")
                except Exception as ex:
                    st.error(f"Arhivarea a fost oprită: {ex}")
        elif report["missing_conduct"]:
            st.warning(f"Mai lipsesc {report['missing_conduct']} note la purtare pentru intervalele încheiate. "
                       "Raportul rămâne în stadiu de previzualizare.")
        else:
            st.info("Raportul final se poate întocmi din ultima zi a intervalului.")

    if report.get("excluded_subjects"):
        st.caption("Intervalul II: TIC, M5 și M6 sunt excluse din evaluarea disciplinelor. "
                   "Totalurile absențelor consemnate rămân integrale.")
    totals=report["totals"]
    c1,c2,c3=st.columns(3)
    c1.metric("Elevi activi",totals["students"])
    c2.metric("Media generală a clasei",fmt(totals["average"]))
    c3.metric("Total absențe",totals["total"])
    a,b=st.columns(2)
    a.metric("Motivate",totals["motivated"])
    b.metric("Nemotivate",totals["unmotivated"])
    kind="Raport" if archived else "Previzualizare"
    suffix = f"_revizia_{report['revision']:02d}" if report.get("revision") in (2, 3, 4) else ""
    st.download_button(f"📥 Descarcă {kind.lower()} PDF",state["pdf"],
                       file_name=f"{kind}_Diriginte_IX_TH_{YEAR}_I{interval}_{report['cutoff']}{suffix}.pdf",
                       mime="application/pdf",key="diriginte_interval_pdf",use_container_width=True)
    with st.expander("Indicatori detaliați și măsuri propuse", expanded=False):
        for key in ("top_medii", "ultime_medii", "frecventa", "absente", "nemotivate", "discipline",
                    "corigenti", "neclasificati", "purtare", "purtare_praguri", "burse", "parinti"):
            if key not in report["sections"]:
                continue
            section = report["sections"][key]
            st.markdown("#### "+section["title"])
            if section["note"]:
                st.caption(section["note"].replace(" și din tabelul reperelor", ""))
            if section["rows"]:
                st.dataframe([dict(zip(section["columns"],row)) for row in section["rows"]],
                             hide_index=True,use_container_width=True)
            else:
                st.info("Niciun caz pentru acest criteriu.")
        for title, key in (("Puncte tari","strengths"),("Puncte slabe / riscuri","weaknesses")):
            st.markdown("#### "+title)
            for item in report["analysis"][key]:
                st.write("– "+item)
        st.markdown("#### Măsuri și consecințe posibile")
        for item in report["analysis"]["actions"]:
            st.write("– "+item["action"])
            st.caption("Responsabili: "+item["responsibility"]+" · Monitorizare: "+item["indicator"]+
                       " · Consecințe posibile: "+item["consequence"])
