"""Raport cumulativ IX TH 2026–2027. Calcule read-only din surse confirmate.

Rezultatele ipotetice sunt semnale pentru analiza dirigintelui. Modulul nu
acordă note, nu clasifică oficial elevii și nu suspendă burse.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo
import re

from annual_closure_engine import (
    CLJ_2026_2027_COURSE_INTERVALS, EXCEL_CG_LAYOUT, EXCEL_MODULE_LAYOUT,
    IX_TH_2026_2027_CLASS_CDEOS_HOURS, WEEKLY_HOURS_IX_TH_2026_2027,
    SubjectInput, calculate_conduct_from_absences, minimum_grade_reference,
    official_annual_hours, round_annual_subject_average,
)
from conduct_view import validate_conduct_registry_for_view
from document_storage import PARENT_EXCUSE_ANNUAL_LIMIT, normalize_student_key, parent_excuse_usage
from manual_absence import read_absence_block
from manual_grade import read_grade_block
from parent_school_overview import (
    SubjectOverview, absence_calendar_date, month_name, overview_summary,
    registered_scholarship, SCHOLARSHIP_LIMIT,
)

YEAR = "2026-2027"
INTERVALS = CLJ_2026_2027_COURSE_INTERVALS
START = INTERVALS[0].start_date
BUCHAREST = ZoneInfo("Europe/Bucharest")
SHEETS = ("Cultură Generală", "Module Tehnologice", "Absențe & Purtare", "Centralizator Medii")
LAYOUT = ((SHEETS[0], EXCEL_CG_LAYOUT), (SHEETS[1], EXCEL_MODULE_LAYOUT))
TIC = "Informatică / TIC"
# Excludere punctuală doar pentru intervalul al II-lea 2026–2027.
# În intervalele următoare M5/M6 revin automat în analiză.
INTERVAL_2_EXCLUDED = (TIC, EXCEL_MODULE_LAYOUT[-2][0], EXCEL_MODULE_LAYOUT[-1][0])
CLASS_NAME = "IX TH · Turism și alimentație"
_DATE = re.compile(r"(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2}|\d{4}))?")


class ReportError(RuntimeError):
    pass


def completed_interval(on):
    return next((i for i in reversed(INTERVALS) if i.end_date <= on), None)


def current_interval(on):
    """În vacanță se afișează ultimul interval; de la reluarea cursurilor, cel nou."""
    return next((i for i in reversed(INTERVALS) if i.start_date <= on), None)


def fmt(value):
    return "—" if value is None else f"{value:.2f}".replace(".", ",")


def label_date(on):
    return on.strftime("%d.%m.%Y")


def _grade_day(value):
    match = _DATE.fullmatch(value)
    try:
        if not match:
            return date.fromisoformat(value)
        d, m, y = match.groups()
        y = int(y) + (2000 if len(y) == 2 else 0) if y else START.year + (int(m) < 9)
        return date(y, int(m), int(d))
    except (ValueError, TypeError):
        return None


def _name(value):
    return " ".join(str(value or "").split())


def _identity_rows(wb, profiles):
    if any(sheet not in wb.sheetnames for sheet in SHEETS):
        raise ReportError("Lipsesc foi obligatorii din catalog.")
    if not isinstance(profiles, list) or not profiles:
        raise ReportError("Registrul elevilor nu este disponibil.")
    maps = {}
    for sheet in SHEETS:
        found = {}
        for row, values in enumerate(wb[sheet].iter_rows(
            min_row=9, min_col=2, max_col=4, values_only=True
        ), 9):
            name, number, key = values
            if not _name(key):
                continue
            key = _name(key).casefold()
            if key in found:
                raise ReportError("Identificator duplicat în catalog.")
            found[key] = (row, _name(name), _name(number))
        maps[sheet] = found

    seen_keys, seen_numbers = set(), set()
    rows = []
    for p in profiles:
        if not isinstance(p, dict):
            raise ReportError("Înregistrare de elev invalidă.")
        key, name, number = (_name(p.get(k)) for k in ("matricol", "nume_complet", "rand_excel"))
        if not key or not name or not number or key.casefold() in seen_keys or number in seen_numbers:
            raise ReportError("Identitate incompletă sau duplicată în registrul elevilor.")
        seen_keys.add(key.casefold())
        seen_numbers.add(number)
        matches = [maps[s].get(key.casefold()) for s in SHEETS]
        if any(m is None or m[1:] != (name, number) for m in matches) or len(set(matches)) != 1:
            raise ReportError("Identitățile din registrul elevilor și din catalog nu coincid.")
        status = _name(p.get("status_scolar", "ACTIV")).upper()
        if status not in {"ACTIV", "TRANSFERAT", "RETRAS"}:
            raise ReportError("Statut școlar necunoscut în registrul elevilor.")
        rows.append((p, matches[0][0], status))
    # Nu acceptăm o listă parțială a clasei.
    if any(set(m) != seen_keys for m in maps.values()):
        raise ReportError("Lista elevilor din catalog nu coincide cu registrul de gestiune.")
    return rows


@dataclass(frozen=True)
class Subject:
    overview: SubjectOverview
    annual: int | None
    reference: int

    @property
    def name(self):
        return self.overview.name

    @property
    def grades(self):
        return self.overview.grades

    @property
    def total(self):
        return len(self.overview.absences)

    @property
    def unmotivated(self):
        return len(self.overview.unmotivated)

    @property
    def annual_hours(self):
        return self.overview.annual_hours

    @property
    def absence_threshold(self):
        return 5 * self.unmotivated >= self.annual_hours

    @property
    def insufficient(self):
        return len(self.grades) < self.reference

    @property
    def deferred(self):
        return not self.grades or (2 * self.total >= self.annual_hours and self.insufficient)


def _subjects(wb, row, cutoff):
    subjects = []
    for sheet, layout in LAYOUT:
        for name, col in layout:
            grades, absences = [], []
            for g in read_grade_block(wb[sheet], row, col):
                try:
                    value = Decimal(g.grade)
                    day = _grade_day(g.date)
                    if (not value.is_finite() or not 1 <= value <= 10 or
                            day is None or not START <= day <= cutoff):
                        raise ValueError()
                except Exception as exc:
                    raise ReportError("Există note cu număr sau dată invalidă pentru perioada raportului.") from exc
                grades.append(g)
            for a in read_absence_block(wb[sheet], row, col):
                day = absence_calendar_date(a)
                if day is None or not START <= day <= cutoff:
                    raise ReportError("Există absențe cu dată invalidă pentru perioada raportului.")
                absences.append(a)
            h = official_annual_hours(name, IX_TH_2026_2027_CLASS_CDEOS_HOURS)
            vals = tuple(Decimal(g.grade) for g in grades)
            annual = round_annual_subject_average(sum(vals) / len(vals)) if vals else None
            inp = SubjectInput(name, vals, sum(not a.motivated for a in absences),
                               sum(a.motivated for a in absences), h,
                               WEEKLY_HOURS_IX_TH_2026_2027.get(name), sheet == SHEETS[1])
            subjects.append(Subject(SubjectOverview(sheet, name, tuple(grades), tuple(absences), h),
                                    annual, minimum_grade_reference(inp)))
    return tuple(subjects)


def _timestamp(value):
    try:
        t = datetime.fromisoformat(value)
        if t.tzinfo is None:
            raise ValueError()
        return t.astimezone(BUCHAREST)
    except (TypeError, ValueError):
        raise ReportError("Dată neconfirmată în registrul motivărilor.") from None


def _excuses(registry, key, cutoff, captured):
    if not isinstance(registry, dict) or registry.get("schema_version") != 1 or not isinstance(registry.get("requests"), list):
        raise ReportError("Registrul motivărilor nu este confirmat.")
    student_key = normalize_student_key(key)
    active = []
    for req in registry["requests"]:
        if req.get("student_key") != student_key or req.get("school_year") != YEAR:
            continue
        status = req.get("status")
        if status not in ("TRANSMIS", "ANULAT"):
            raise ReportError("Stare necunoscută în registrul motivărilor.")
        if status != "TRANSMIS":
            continue
        when = _timestamp(req.get("transmitted_at_utc"))
        if when > captured:
            raise ReportError("Datele motivărilor sunt ulterioare momentului raportului.")
        if not START <= when.date() <= cutoff:
            raise ReportError("O cerere activă se află în afara perioadei raportului.")
        active.append(req)
    usage = parent_excuse_usage(key, YEAR, registry=registry)
    names = sorted({_name(r.get("parent_name")) for r in active if _name(r.get("parent_name"))}, key=str.casefold)
    if active and not names:
        raise ReportError("Cerere activă fără nume de părinte.")
    out_of_year = sum(not START <= date.fromisoformat(r["absence_date"]) <= cutoff for r in active)
    return dict(count=len(active), hours=usage["used_hours"], remaining=usage["remaining_hours"],
                parents=" / ".join(names), out_of_year=out_of_year)


def _section(key, title, columns, rows, note=""):
    return dict(key=key, title=title, columns=list(columns), rows=list(rows), note=note)


def _order(s):
    return s["name"].casefold(), s["key"].casefold()


def _rank(items, column, descending, *, available=lambda s: True, positive=False):
    candidates = [s for s in items if available(s) and s[column] is not None
                  and (not positive or s[column] > 0)]
    return sorted(candidates, key=lambda s: ((-s[column] if descending else s[column]), *_order(s)))[:5]


def _attendance_rows(items):
    return [[i, s["name"], s["total"], s["motivated"], s["unmotivated"]]
            for i, s in enumerate(items, 1)]


def _grade_rows(items):
    return [[i, s["name"], fmt(s["mcg"]), fmt(s["mth"]), fmt(s["mg"])]
            for i, s in enumerate(items, 1)]


def _notes_label(s):
    """Numărul de note este o coloană distinctă, cu mențiunea cerută."""
    return "o singură notă" if len(s.grades) == 1 else len(s.grades)


def _evaluation_row(student, subject):
    return [student, subject.name, _notes_label(subject), subject.reference,
            subject.total, subject.unmotivated]


def _analysis(students, sections, totals, month):
    n = len(students)
    high = sum(s["mg"] is not None and s["mg"] >= 9 for s in students)
    regular = sum(s["total"] == 0 for s in students)
    no_unmotivated = sum(s["unmotivated"] == 0 for s in students)
    at_risk = sum(bool(s["failures"]) for s in students)
    deferred = sum(bool(s["no_class"]) for s in students)
    low_ref = sum(bool(s["below_ref"]) for s in students)
    conduct = len(sections["purtare"]["rows"])
    social = len(sections["burse"]["rows"])
    limited = sum(s["excuses"]["remaining"] <= 7 for s in students)
    weak = []
    strong = [
        f"{high} din {n} elevi au o medie generală curentă de minimum 9,00." if high else
        "Existența mediilor curente permite identificarea elevilor care au nevoie de sprijin diferențiat.",
        f"{no_unmotivated} din {n} elevi nu au absențe nemotivate." if no_unmotivated else
        "Centralizarea frecvenței pe discipline permite intervenții individualizate.",
    ]
    if regular:
        strong.append(f"{regular} elevi au frecvență integrală în perioada analizată.")
    if n and at_risk == 0:
        strong.append("Nicio medie anuală simulată dintre disciplinele cu note nu este sub 5.")
    if n and conduct == 0:
        strong.append("Niciun elev nu atinge pragurile de diminuare a purtării din cauza absențelor.")
    if n and totals["motivated"]:
        strong.append(f"Pentru {totals['motivated']} absențe au fost consemnate justificări în catalog.")

    actions = []
    def issue(observation, action, consequence, indicator, responsibility):
        weak.append(observation)
        actions.append(dict(action=action, consequence=consequence, indicator=indicator, responsibility=responsibility))

    if at_risk:
        issue(f"{at_risk} elevi au cel puțin o disciplină cu medie anuală simulată sub 5.",
              "Plan individual de recuperare cu profesorii disciplinelor, exerciții remediale și reevaluare.",
              "Acumularea lacunelor și posibilitatea corigenței sau a repetenției la încheierea anuală.",
              "Reducerea numărului mediilor simulate sub 5 până la următorul raport.",
              "Diriginte · profesori · elevi")
    if deferred or low_ref:
        issue(f"{deferred} elevi au situații neclasificabile în simulare, iar {low_ref} au cel puțin o disciplină sub reperul orientativ de note cu medie calculabilă.",
              "Confruntarea situației cu planificarea evaluărilor și a practicii, acordarea evaluărilor restante și monitorizarea periodică.",
              "Situații școlare amânate sau imposibilitatea încheierii unor medii, dacă lipsurile persistă.",
              "Evaluări planificate pentru fiecare disciplină fără note sau sub reper.",
              "Diriginte · profesori")
    if totals["total"]:
        subject_top = sections["discipline"]["rows"]
        lead = f" Frecvența trebuie analizată prioritar la {subject_top[0][1]} ({subject_top[0][2]} absențe)." if subject_top else ""
        issue(f"S-au acumulat {totals['total']} absențe, dintre care {totals['unmotivated']} nemotivate." + lead,
              "Monitorizare săptămânală, discuții cu elevii și părinții, identificarea cauzelor absențelor pe discipline.",
              "Reducerea timpului de învățare, dificultăți de recuperare și risc de absenteism persistent.",
              "Numărul săptămânal de absențe și evoluția absențelor nemotivate.",
              "Diriginte · părinți · profesori")
    if conduct:
        issue(f"{conduct} elevi ating cel puțin un prag de diminuare a mediei anuale la purtare din cauza absențelor.",
              "Informare individuală documentată și urmărirea pragurilor de 20 de absențe / 20% pe disciplină.",
              "Diminuarea mediei anuale la purtare și, la valori sub 6, riscul nepromovării.",
              "Limitarea acumulării de noi absențe nemotivate.",
              "Diriginte · elevi · părinți")
    if social:
        issue(f"{social} beneficiari de bursă socială au atins pragul lunar de absențe nemotivate în {month}.",
              "Verificarea justificărilor în termen, informarea familiilor și transmiterea situației către comisia de burse.",
              "Suspendarea bursei pentru luna respectivă, conform deciziei administrative și metodologiei.",
              "Verificarea fiecărui caz înainte de stabilirea listei oficiale.",
              "Diriginte · comisia de burse")
    if limited:
        issue(f"{limited} elevi mai au cel mult 7 ore disponibile în plafonul de motivări la cererea părintelui.",
              "Informarea familiei privind soldul și condițiile de justificare, fără încurajarea absențelor.",
              "Epuizarea plafonului disponibil și dificultăți în justificarea ulterioară a absențelor.",
              "Sold verificat pentru cazurile cu plafon redus.",
              "Diriginte · părinți")
    if not weak:
        weak.append("Nu au fost identificate puncte slabe prin indicatorii analizați la data raportului.")
        actions.append(dict(action="Menținerea monitorizării curente.", consequence="Agravarea neobservată a unor riscuri noi.",
                            indicator="Reevaluarea indicatorilor la următorul interval.", responsibility="Diriginte"))
    return dict(strengths=strong, weaknesses=weak, actions=actions)


def build_report(wb, profiles, conduct_registry, excuse_registry, *, captured, interval_number, source_commit, individual_sink=None):
    """Raport pe situația curentă, cu același reper temporal pentru toate sursele."""
    if not isinstance(captured, datetime) or captured.tzinfo is None:
        raise ReportError("Momentul raportului nu este confirmat.")
    captured = captured.astimezone(BUCHAREST)
    cutoff = captured.date()
    interval = current_interval(cutoff)
    if interval is None or cutoff >= date(2027, 9, 1) or interval.number != interval_number:
        raise ReportError("Raportul nou se poate întocmi pentru intervalul curent al anului 2026–2027.")
    if not re.fullmatch(r"[a-f0-9]{40}", source_commit):
        raise ReportError("Versiunea surselor nu este confirmată.")
    scholarship_month = min(cutoff, interval.end_date)
    identities = _identity_rows(wb, profiles)
    active = [(p, row) for p, row, status in identities if status == "ACTIV"]
    if not active:
        raise ReportError("Nu există elevi activi pentru raport.")
    conduct_data = validate_conduct_registry_for_view(conduct_registry)
    grades = {(r["student_key"].strip(), r["interval_number"]): r for r in conduct_data["grades"]}
    complete_intervals = [i.number for i in INTERVALS if i.end_date <= cutoff]
    missing = 0
    students = []
    excluded_subjects = INTERVAL_2_EXCLUDED if interval.number == 2 else ()
    by_subject = {name: Counter() for _, layout in LAYOUT for name, _ in layout if name not in excluded_subjects}
    excluded_recorded_absences = 0
    outside_excuses = 0
    for p, row in active:
        key, name = _name(p["matricol"]), _name(p["nume_complet"])
        for number in complete_intervals:
            r = grades.get((key, number))
            if r is None or date.fromisoformat(r["awarded_on"]) > cutoff:
                missing += 1
        subjects = _subjects(wb, row, cutoff)
        stats = overview_summary([s.overview for s in subjects])
        eligible = [s for s in subjects if s.name not in excluded_subjects]
        # Mediile și evaluarea disciplinelor au domeniu filtrat; nicio absență
        # consemnată nu se ascunde din totaluri sau pragurile de purtare/bursă.
        grade_stats = overview_summary([s.overview for s in eligible])
        excluded_recorded_absences += sum(s.total for s in subjects if s.name in excluded_subjects)
        thresholds = [s for s in subjects if s.absence_threshold]
        _, penalty, steps_total, steps_subject, _, projected = calculate_conduct_from_absences(
            [Decimal(10)] * 5, stats["abs_nem"], len(thresholds)
        )
        for s in eligible:
            by_subject[s.name].update(total=s.total, motivated=s.total-s.unmotivated, unmotivated=s.unmotivated)
        failures = [s for s in eligible if s.annual is not None and s.annual < 5]
        no_class = [s for s in eligible if s.name != TIC and s.deferred]
        below_ref = [s for s in eligible if s.name != TIC and s.insufficient and not s.deferred]
        scholarship = registered_scholarship(p)
        monthly = sum(a_day is not None and (a_day.year, a_day.month) == (scholarship_month.year, scholarship_month.month)
                      for s in subjects for a in s.overview.unmotivated
                      for a_day in [absence_calendar_date(a)])
        excuses = _excuses(excuse_registry, key, cutoff, captured)
        outside_excuses += excuses["out_of_year"]
        students.append(dict(name=name, key=key, mg=grade_stats["mg"], mcg=grade_stats["mcg"], mth=grade_stats["mth"],
                             total=stats["tot_abs"], unmotivated=stats["abs_nem"], motivated=stats["abs_mot"],
                             failures=failures, no_class=no_class, below_ref=below_ref,
                             projected=int(projected), penalty=penalty, steps_total=steps_total,
                             steps_subject=steps_subject, thresholds=thresholds,
                             scholarship=scholarship, monthly=monthly, excuses=excuses))
        if individual_sink is not None:
            own_conduct = tuple((n, grades[(key,n)]["grade"], grades[(key,n)]["awarded_on"])
                                for n in complete_intervals if (key,n) in grades
                                and date.fromisoformat(grades[(key,n)]["awarded_on"]) <= cutoff)
            individual_sink(students[-1], tuple(subjects), tuple(eligible), own_conduct)
    students.sort(key=_order)
    ranked = [s for s in students if s["mg"] is not None]
    totals = dict(students=len(students), excluded=len(identities)-len(active), averages=len(ranked),
                  average=round(sum(s["mg"] for s in ranked)/len(ranked), 2) if ranked else None,
                  total=sum(s["total"] for s in students), motivated=sum(s["motivated"] for s in students),
                  unmotivated=sum(s["unmotivated"] for s in students))
    sections = {}
    grade_cols = ["Loc", "Elev", "Media CG", "Media TH", "Media generală"]
    abs_cols = ["Loc", "Elev", "Total", "Motivate", "Nemotivate"]
    for k, title, desc in (("top_medii", "Top 5 · cele mai mari medii generale", True),
                           ("ultime_medii", "Top 5 · cele mai mici medii generale", False)):
        sections[k] = _section(k, title, grade_cols, _grade_rows(_rank(students, "mg", desc)))
    for k, title, col, desc in (
        ("frecventa", "Top 5 · cele mai puține absențe", "total", False),
        ("absente", "Top 5 · cele mai multe absențe", "total", True),
        ("nemotivate", "Top 5 · cele mai multe absențe nemotivate", "unmotivated", True),
    ):
        sections[k] = _section(k, title, abs_cols, _attendance_rows(_rank(students, col, desc, positive=desc)))
    ranked_subjects = sorted(by_subject.items(), key=lambda t: (-t[1]["total"], t[0].casefold()))
    sections["discipline"] = _section("discipline", "Top 5 · discipline / module după numărul absențelor",
        ["Loc", "Disciplină / modul", "Total", "Motivate", "Nemotivate"],
        [[i, name, count["total"], count["motivated"], count["unmotivated"]]
         for i, (name, count) in enumerate([(k,v) for k,v in ranked_subjects if v["total"] > 0][:5], 1)])
    failed = []
    for s in students:
        status = "Risc de repetenție" if len(s["failures"]) > 2 else "Risc de corigență"
        for f in s["failures"]:
            failed.append([s["name"], f.name, fmt(f.overview.average), f.annual, _notes_label(f), status])
    sections["corigenti"] = _section("corigenti", "Corigențe / repetenție potențială la discipline",
        ["Elev", "Disciplină / modul", "Media curentă", "Media anuală simulată", "Note", "Interpretare"], failed,
        f"{sum(bool(s['failures']) for s in students)} elevi · {len(failed)} situații elev-disciplină. Rotunjire la întreg, cu 0,50 în favoarea elevului. Peste două discipline cu medie anuală simulată sub 5 indică risc de repetenție. Statutul final depinde și de situațiile neîncheiate și de purtare, prezentate separat.")
    scope_note = ("Intervalul al II-lea: Informatică / TIC, M5 și M6 sunt excluse din evaluarea disciplinelor, "
                  "conform precizării dirigintelui privind lipsa activității/evidenței relevante. "
                  "M5 și M6 revin în analiză în intervalele următoare.")
    evaluation_cols = ["Elev", "Disciplină / modul", "Note actuale", "Reper anual", "Absențe totale", "Abs. nemot."]
    sections["neclasificati"] = _section("neclasificati", "Elevi neclasificabili în simulare (situații amânate)",
        evaluation_cols + ["Motiv"],
        [_evaluation_row(s["name"], f) + ["Fără note" if not f.grades else "≥50% absențe; note insuficiente"]
         for s in students for f in s["no_class"]],
        f"{sum(bool(s['no_class']) for s in students)} elevi · {sum(len(s['no_class']) for s in students)} situații elev-disciplină. Abs. nemot. = absențe nemotivate. " + (scope_note if excluded_subjects else "Informatică / TIC este exclusă doar din această analiză și din tabelul reperelor. Practica și modulele rămân incluse; lipsa notelor poate ține de planificarea lor."))
    sections["repere"] = _section("repere", "Atenționare · note sub reperul anual, cu medie calculabilă",
        evaluation_cols,
        [_evaluation_row(s["name"], f) for s in students for f in s["below_ref"]],
        f"{sum(bool(s['below_ref']) for s in students)} elevi · {sum(len(s['below_ref']) for s in students)} situații elev-disciplină. Abs. nemot. = absențe nemotivate. Reperul de note este orientativ acolo unde regulamentul spune «de regulă». Profesorul confirmă dacă există efectiv o situație amânată. Nu este o clasificare definitivă. Disciplinele cu o singură notă sunt marcate explicit.")
    discipline_thresholds = sorted(students, key=lambda t: (t["projected"], *_order(t)))
    sections["purtare"] = _section("purtare", "Media anuală la purtare · diminuare exclusiv din absențe",
        ["Elev", "Nemotivate", "Trepte de 20 abs.", "Discipline ≥20%", "Reducere", "Media simulată"],
        [[s["name"], s["unmotivated"], s["steps_total"], s["steps_subject"],
          s["penalty"], s["projected"]] for s in discipline_thresholds if s["penalty"] > 0],
        "Bază ipotetică 10 pentru toate cele cinci intervale; se aplică criteriul mai sever dintre treptele totale și numărul disciplinelor care ating 20%. Notele reale la purtare rămân neschimbate.")
    sections["purtare_praguri"] = _section("purtare_praguri", "Detalierea pragului de 20% pe discipline",
        ["Elev", "Disciplină / modul", "Nemotivate", "Ore anuale", "Procent"],
        [[s["name"], f.name, f.unmotivated, f.annual_hours, fmt(100*f.unmotivated/f.annual_hours) + "%"]
         for s in discipline_thresholds for f in s["thresholds"]],
        "Se prezintă numai disciplinele care au atins pragul de 20% din numărul anual de ore.")
    month = month_name(scholarship_month)
    sections["burse"] = _section("burse", f"Burse sociale · {month} · prag lunar atins",
        ["Elev", "Bursă socială înregistrată", "Nemotivate în lună"],
        [[s["name"], s["scholarship"], s["monthly"]]
         for s in sorted(students, key=lambda t: (-t["monthly"], *_order(t)))
         if s["scholarship"] and s["monthly"] >= SCHOLARSHIP_LIMIT],
        f"Cel puțin {SCHOLARSHIP_LIMIT} absențe nemotivate în luna de referință (ultima lună a intervalului la arhivare). Criteriul se aplică tuturor burselor sociale înregistrate; sprijinul CES distinct nu este tratat automat ca bursă socială. Lista este de verificat de comisia de burse; motivările ulterioare admise pot modifica situația.")
    parent_rank = sorted([s for s in students if s["excuses"]["count"]], key=lambda s: (-s["excuses"]["count"], -s["excuses"]["hours"], *_order(s)))[:5]
    sections["parinti"] = _section("parinti", "Top 5 · părinți după numărul cererilor de motivare",
        ["Loc", "Elev", "Părinte(i) care au transmis", "Cereri", "Ore utilizate", "Sold / 40 h"],
        [[i, s["name"], s["excuses"]["parents"], s["excuses"]["count"], s["excuses"]["hours"], s["excuses"]["remaining"]]
         for i, s in enumerate(parent_rank, 1)],
        f"Clasament pe elev/familie, după numărul cererilor transmise; la egalitate, după ore. Plafon unic per elev de {PARENT_EXCUSE_ANNUAL_LIMIT} ore; cererile anulate sunt excluse. Cererile înregistrate nu sunt echivalente cu absențele motivate în catalog.")
    if outside_excuses:
        sections["parinti"]["note"] += f" Registrul conține {outside_excuses} cereri active cu data absenței în afara perioadei; soldurile rămân cele din portal. Verificați datele cererilor."
    analysis = _analysis(students, sections, totals, month)
    return dict(schema_version=1, year=YEAR, interval=interval.number, interval_end=interval.end_date.isoformat(),
                start=START.isoformat(), cutoff=cutoff.isoformat(), captured_at=captured.isoformat(),
                source_commit=source_commit, final_ready=cutoff >= interval.end_date and missing == 0,
                missing_conduct=missing, month=month, totals=totals, sections=sections, analysis=analysis,
                excluded_subjects=list(excluded_subjects), excluded_recorded_absences=excluded_recorded_absences)
