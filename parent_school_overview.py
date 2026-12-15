"""Read-only school overview and attendance indicators for Portal Părinți."""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, timedelta
from html import escape

from annual_closure_engine import (
    AnnualClosureError,
    CLJ_2026_2027_COURSE_INTERVALS,
    EXCEL_CG_LAYOUT,
    EXCEL_MODULE_LAYOUT,
    IX_TH_2026_2027_CLASS_CDEOS_HOURS,
    official_annual_hours,
)
from manual_absence import AbsenceEntry, read_absence_block
from manual_grade import GradeEntry, read_grade_block


CONDUCT_SOURCE = "https://legislatie.just.ro/Public/DetaliiDocument/286828"
SCHOLARSHIP_SOURCE = "https://legislatie.just.ro/Public/DetaliiDocumentAfis/314165"
YEAR_START = CLJ_2026_2027_COURSE_INTERVALS[0].start_date.year
CONDUCT_LIMIT = 20
SCHOLARSHIP_LIMIT = 10
_MONTHS = (
    "ianuarie", "februarie", "martie", "aprilie", "mai", "iunie", "iulie",
    "august", "septembrie", "octombrie", "noiembrie", "decembrie",
)
_DATE = re.compile(r"([0-9]{1,2})[./-]([0-9]{1,2})(?:[./-]([0-9]{2}|[0-9]{4}))?")
_OFFICIAL_NAME_AT = {
    (sheet, col): name
    for sheet, layout in (("Cultură Generală", EXCEL_CG_LAYOUT), ("Module Tehnologice", EXCEL_MODULE_LAYOUT))
    for name, col in layout
}


@dataclass(frozen=True)
class SubjectOverview:
    category: str
    name: str
    grades: tuple[GradeEntry, ...]
    absences: tuple[AbsenceEntry, ...]
    annual_hours: int | None

    @property
    def average(self):
        values = []
        for grade in self.grades:
            try:
                number = float(grade.grade)
            except ValueError:
                continue
            if math.isfinite(number):
                values.append(number)
        return sum(values) / len(values) if values else None

    @property
    def unmotivated(self):
        return tuple(entry for entry in self.absences if not entry.motivated)

    @property
    def conduct_risk(self):
        if self.annual_hours is None or self.annual_hours <= 0:
            return "gray"
        return indicator_level(5 * len(self.unmotivated), self.annual_hours)


@dataclass(frozen=True)
class Indicator:
    title: str
    level: str
    reading: str
    detail: str


def registered_scholarship(record):
    """Use the existing social scholarship criteria marked in Gestiune elevi."""
    options = (
        ("bursa_medicala", "medicală", "medical"),
        ("bursa_venit", "pe bază de venit", "de venit"),
        ("orfan", "pentru elev orfan", "elev orfan"),
        ("plasament", "pentru elev aflat în plasament", "plasament"),
    )
    selected = [(label, criterion) for key, label, criterion in options if record.get(key) is True]
    if not selected:
        return None
    if len(selected) == 1:
        return f"Bursă socială {selected[0][0]}"
    criteria = [criterion for _, criterion in selected]
    combined = ", ".join(criteria[:-1]) + f" și {criteria[-1]}"
    return f"Bursă socială ({combined})"


def read_subject_overview(wb, row, layout):
    subjects = []
    for sheet, columns in layout:
        for name, start_col in columns:
            canonical = _OFFICIAL_NAME_AT.get((sheet, start_col))
            hours = None
            if canonical:
                try:
                    hours = official_annual_hours(canonical, IX_TH_2026_2027_CLASS_CDEOS_HOURS)
                except AnnualClosureError:
                    pass
            subjects.append(SubjectOverview(
                sheet, name, read_grade_block(wb[sheet], row, start_col),
                read_absence_block(wb[sheet], row, start_col), hours,
            ))
    return tuple(subjects)


def overview_summary(subjects):
    """Keep the portal's at-a-glance average and attendance conventions."""
    category_averages = []
    for category in ("Cultură Generală", "Module Tehnologice"):
        values = [round(mean, 2) for subject in subjects if subject.category == category
                  if (mean := subject.average) is not None]
        category_averages.append(round(sum(values) / len(values), 2) if values else None)
    all_averages = [value for value in category_averages if value is not None]
    general_average = round(sum(all_averages) / len(all_averages), 2) if all_averages else None
    total_absences = sum(len(subject.absences) for subject in subjects)
    unmotivated = sum(len(subject.unmotivated) for subject in subjects)
    return {
        "mcg": category_averages[0], "mth": category_averages[1], "mg": general_average,
        "tot_abs": total_absences, "abs_nem": unmotivated, "abs_mot": total_absences - unmotivated,
    }


def indicator_level(current, limit):
    if current >= limit:
        return "red"
    if 2 * current >= limit:
        return "orange"
    return "green"


def month_name(day):
    return f"{_MONTHS[day.month - 1].capitalize()} {day.year}"


def _in_school_year(day):
    return date(YEAR_START, 9, 1) <= day < date(YEAR_START + 1, 9, 1)


def absence_calendar_date(entry):
    """Resolve the date of a single recorded lesson, using the workbook school year."""
    if entry.day_month is None:
        # Legacy explicit ISO text is not understood by the manual slot reader.
        if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", entry.date):
            return None
        try:
            result = date.fromisoformat(entry.date)
        except ValueError:
            return None
    else:
        match = _DATE.fullmatch(entry.date)
        if not match:
            return None
        day, month, raw_year = match.groups()
        month = int(month)
        year = int(raw_year) if raw_year else YEAR_START + (month < 9)
        if raw_year and len(raw_year) == 2:
            year += 2000
        try:
            result = date(year, month, int(day))
        except ValueError:
            return None
    return result if _in_school_year(result) else None


def build_indicators(subjects, *, today, scholarship, catalog_confirmed, scholarship_confirmed, active=True):
    unmotivated = tuple(entry for subject in subjects for entry in subject.unmotivated)
    total = len(unmotivated)
    conduct_title = "Purtare · total anual"
    subject_title = "Purtare · pe disciplină"
    if not active or not catalog_confirmed:
        message = "Elevul nu are statut activ." if not active else "Datele catalogului nu au putut fi verificate."
        annual = Indicator(conduct_title, "gray", "—", message)
        individual = Indicator(subject_title, "gray", "—", message)
    else:
        annual = Indicator(
            conduct_title, indicator_level(total, CONDUCT_LIMIT), f"{total} / {CONDUCT_LIMIT} nemotivate",
            "Prag atins. Regula prevede −1 punct la media anuală la purtare la fiecare 20."
            if total >= CONDUCT_LIMIT else "Pragul la care se aplică −1 punct la media anuală la purtare este 20.",
        )
        known = [s for s in subjects if s.annual_hours and s.annual_hours > 0]
        if known:
            top = max(known, key=lambda s: len(s.unmotivated) / s.annual_hours)
            ratio = len(top.unmotivated) / top.annual_hours
            reached = [s for s in known if s.conduct_risk == "red"]
            status = top.conduct_risk if reached or len(known) == len(subjects) else "gray"
            percent = f"{100 * ratio:.1f}".replace(".", ",")
            reading = f"{len(top.unmotivated)} / {top.annual_hours} ore · {percent}%"
            others = f" și alte {len(reached) - 1}" if len(reached) > 1 else ""
            if reached:
                detail = f"{top.name}{others}. Pragul de 20% a fost atins. Regula prevede −1 punct la media anuală la purtare."
            elif status == "gray":
                detail = "Nu sunt confirmate orele anuale pentru toate disciplinele."
            elif top.unmotivated:
                detail = f"{top.name} are ponderea cea mai mare. Pragul este 20% din orele anuale."
            else:
                detail = "Nicio absență nemotivată. Pragul este 20% din orele anuale ale fiecărei discipline."
            individual = Indicator(subject_title, status, reading, detail)
        else:
            individual = Indicator(subject_title, "gray", "—", "Orele anuale ale disciplinelor nu sunt disponibile.")

    current = today.replace(day=1)
    previous = current - timedelta(days=1)
    dates = tuple(absence_calendar_date(entry) for entry in unmotivated)
    incomplete = any(day is None for day in dates)
    monthly = []
    for role, month in (("luna anterioară", previous), ("luna curentă", current)):
        name = month_name(month)
        title = f"Bursă · {name}"
        if not active or not catalog_confirmed or not scholarship_confirmed:
            message = "Elevul nu are statut activ." if not active else "Catalogul sau bursa bifată nu au putut fi verificate."
            monthly.append(Indicator(title, "gray", "—", f"{role.capitalize()}. {message}"))
        elif scholarship is None:
            monthly.append(Indicator(title, "gray", "—", f"{role.capitalize()}. Nicio bursă socială bifată în evidența disponibilă."))
        elif not _in_school_year(month):
            monthly.append(Indicator(title, "gray", "—", f"{role.capitalize()}. Luna nu aparține anului școlar afișat."))
        else:
            count = sum(day is not None and day <= today and (day.year, day.month) == (month.year, month.month)
                        for day in dates)
            status = indicator_level(count, SCHOLARSHIP_LIMIT)
            reading = f"{count} / {SCHOLARSHIP_LIMIT} nemotivate"
            if status == "red":
                detail = f"Prag atins. Dacă absențele rămân nemotivate, bursa nu se acordă pentru luna {name.lower()}."
            elif incomplete:
                status = "gray"
                reading = f"{count} / {SCHOLARSHIP_LIMIT} datate"
                detail = "Unele absențe nu au o dată validă, deci situația lunii nu poate fi confirmată."
            else:
                detail = "Pragul lunar al absențelor nemotivate nu a fost atins."
            monthly.append(Indicator(title, status, reading, f"{role.capitalize()}. {scholarship}. {detail}"))
    return annual, individual, *monthly


_STATUS = {
    "green": "Sub 50% din prag",
    "orange": "De la 50% până la prag",
    "red": "Prag atins",
    "gray": "Neconfirmat / neaplicabil",
}


def _badge(level):
    return f'<span class="po-badge po-{level}"><span class="po-led" aria-hidden="true"></span>{_STATUS[level]}</span>'


def indicators_html(indicators, *, ces_support=False):
    cards = []
    for item in indicators:
        cards.append(
            f'<article class="po-panel po-indicator"><h4>{escape(item.title)}</h4>{_badge(item.level)}'
            f'<strong class="po-reading">{escape(item.reading)}</strong><p>{escape(item.detail)}</p></article>'
        )
    ces_info = (
        '<p class="po-note"><strong>Sprijin CES înregistrat.</strong> Drepturile CES au reguli proprii de acordare.</p>'
        if ces_support else ""
    )
    return (
        _STYLE + '<section class="po" aria-label="Avertizări pentru absențe">'
        '<h3>Avertizări pentru absențe</h3>' + ces_info + '<div class="po-indicators">' + "".join(cards) + '</div>'
        '<p class="po-note">Semafoarele folosesc numai absențele nemotivate. Cele două criterii de purtare '
        'sunt alternative. Tipul bursei este cel bifat în evidența curentă din Gestiune elevi. '
        'Motivarea poate schimba situația unei luni. Portalul nu modifică nota la purtare și nu confirmă '
        'deciziile sau plățile școlii. '
        f'<a href="{CONDUCT_SOURCE}" target="_blank" rel="noopener noreferrer">Statutul elevului, art. 28</a>'
        ' · '
        f'<a href="{SCHOLARSHIP_SOURCE}" target="_blank" rel="noopener noreferrer">Metodologia burselor, art. 19</a>'
        '</p></section>'
    )


def _absence_line(items, label, style):
    if not items:
        return ""
    dates = " · ".join(escape(entry.date or "fără dată") for entry in items)
    return f'<p class="po-absence po-{style}"><strong>{label} ({len(items)})</strong><span>{dates}</span></p>'


def subjects_html(subjects, *, show_indicators):
    sections = []
    for category in dict.fromkeys(s.category for s in subjects):
        cards = []
        for subject in (s for s in subjects if s.category == category):
            marks = "".join(
                f'<span class="po-mark"><strong>{escape(mark.grade)}</strong>'
                f'<small>{escape(mark.date or "fără dată")}</small></span>' for mark in subject.grades
            ) or '<span class="po-empty">Fără note înregistrate</span>'
            absences = (
                _absence_line(subject.unmotivated, "Nemotivate", "unexcused")
                + _absence_line(tuple(e for e in subject.absences if e.motivated), "Motivate", "excused")
            ) or '<span class="po-empty">Nicio absență</span>'
            value = subject.average
            average = f"{value:.2f}".replace(".", ",") if value is not None else "—"
            annual_hours = f"<small>{subject.annual_hours} ore/an</small>" if subject.annual_hours else ""
            risk = ""
            if show_indicators and subject.conduct_risk in ("red", "orange"):
                risk = (
                    f'<div class="po-subject-risk">{_badge(subject.conduct_risk)} '
                    '<small>Pragul de 20% la disciplină</small></div>'
                )
            cards.append(
                '<article class="po-panel po-subject">'
                f'<div class="po-subject-name"><h4>{escape(subject.name)}</h4>{annual_hours}{risk}</div>'
                f'<div class="po-grades"><span class="po-field">Note și date</span><div class="po-marks">{marks}</div></div>'
                f'<div class="po-absences"><span class="po-field">Absențe</span>{absences}</div>'
                f'<div class="po-average"><span class="po-field">Media la zi</span><strong>{average}</strong></div>'
                '</article>'
            )
        sections.append(f'<section><h3>{escape(category)}</h3><div class="po-subjects">{"".join(cards)}</div></section>')
    return '<div class="po" aria-label="Situația școlară pe discipline">' + "".join(sections) + '</div>'


_STYLE = """
<style>
.po {--po-border:rgba(127,127,127,.32);--po-panel:rgba(127,127,127,.055);margin:.35rem 0 1.25rem}
.po h3 {font-size:1.2rem;margin:.75rem 0 .65rem}
.po h4 {font-size:1rem;margin:0 0 .28rem;padding:0;line-height:1.33}
.po p {margin:0}
.po small,.po-empty,.po-note {font-size:.84rem;opacity:.82}
.po-indicators,.po-subjects {display:grid;gap:.65rem}
.po-indicators {grid-template-columns:repeat(4,minmax(0,1fr))}
.po-panel {border:1px solid var(--po-border);border-radius:.7rem;background:var(--po-panel);padding:.8rem;min-width:0;overflow-wrap:anywhere}
.po-indicator p {font-size:.85rem;line-height:1.35;margin-top:.35rem}
.po-reading {display:block;font-size:1.04rem;margin:.38rem 0 .1rem;font-variant-numeric:tabular-nums}
.po-note {line-height:1.45;margin:.65rem 0!important}
.po-badge {display:inline-flex;align-items:center;gap:.38em;font-size:.75rem;font-weight:650;
  border-radius:1rem;padding:.19rem .49rem;color:var(--po-ink);background:var(--po-bg);line-height:1.3}
.po-led {display:inline-block;width:.62rem;height:.62rem;border-radius:50%;background:var(--po-dot);flex:none}
.po-green {--po-bg:#e1f4eb;--po-ink:#174b36;--po-dot:#13814b}
.po-orange {--po-bg:#fff0d6;--po-ink:#754106;--po-dot:#c26900}
.po-red {--po-bg:#ffe8e5;--po-ink:#861e14;--po-dot:#ca3a27}
.po-gray {--po-bg:#eceff2;--po-ink:#485361;--po-dot:#728091}
.po-subject {display:grid;grid-template-columns:minmax(0,1.3fr) minmax(0,2fr) minmax(0,2.1fr) minmax(4.5rem,.6fr);gap:.8rem}
.po-subject-risk {margin-top:.34rem}
.po-field {display:block;font-size:.73rem;font-weight:650;letter-spacing:.025em;opacity:.8;margin-bottom:.3rem}
.po-average {text-align:right}
.po-average strong {font-variant-numeric:tabular-nums;font-size:1.4rem;line-height:1.15}
.po-marks {display:flex;flex-wrap:wrap;gap:.25rem}
.po-mark {display:inline-flex;align-items:baseline;gap:.28rem;border:1px solid var(--po-border);border-radius:.42rem;padding:.14rem .35rem}
.po-mark small {font-size:.76rem}
.po-absence {font-size:.82rem;line-height:1.45}
.po-absence strong {display:block;font-size:.8rem}
.po-absence strong:before {display:inline-block;content:"";width:.47rem;height:.47rem;border-radius:50%;margin-right:.31rem;background:#b36609;vertical-align:.04rem}
.po-excused strong:before {background:#238a58}
.po-excused {margin-top:.26rem!important}
@media (max-width:900px) {.po-indicators {grid-template-columns:repeat(2,minmax(0,1fr))}}
@media (max-width:760px) {
  .po-subject {grid-template-columns:minmax(0,1fr) minmax(4rem,auto);gap:.52rem .7rem}
  .po-average {grid-column:2;grid-row:1}
  .po-grades,.po-absences {grid-column:1/-1}
}
@media (max-width:450px) {.po-indicators {grid-template-columns:minmax(0,1fr)}}
</style>
"""
