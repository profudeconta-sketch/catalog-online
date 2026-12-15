"""Read-only portal tests using synthetic grades and attendance."""
import ast
import datetime as dt
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import openpyxl

from manual_absence import AbsenceEntry
from manual_grade import GradeEntry
import parent_school_overview as po


GENERAL, MODULE = "Cultură Generală", "Module Tehnologice"
SHEETS = (GENERAL, MODULE, "Absențe & Purtare", "Centralizator Medii")
TODAY = dt.date(2026, 12, 14)
ABS_DATE = "09.11"


def subject(name="Matematică", dates=(), *, hours=60, motivated=(), category=GENERAL, grades=()):
    entries = [
        AbsenceEntry(i, str(i), date, date[:5] if date != "dată invalidă" else None, mot)
        for i, (date, mot) in enumerate([(d, False) for d in dates] + [(d, True) for d in motivated], 1)
    ]
    return po.SubjectOverview(category, name, tuple(grades), tuple(entries), hours)


def indicators(subjects, **kwargs):
    config = dict(today=TODAY, scholarship="Bursă socială medicală",
                  catalog_confirmed=True, scholarship_confirmed=True)
    config.update(kwargs)
    return po.build_indicators(subjects, **config)


class IndicatorTests(unittest.TestCase):
    def test_exact_half_is_orange_and_exact_threshold_is_red(self):
        for limit in (10, 20):
            with self.subTest(limit=limit):
                self.assertEqual(po.indicator_level(limit // 2 - 1, limit), "green")
                self.assertEqual(po.indicator_level(limit // 2, limit), "orange")
                self.assertEqual(po.indicator_level(limit - 1, limit), "orange")
                self.assertEqual(po.indicator_level(limit, limit), "red")
                self.assertEqual(po.indicator_level(limit + 1, limit), "red")
        year, *_ = indicators([subject(dates=[ABS_DATE] * 20, motivated=[ABS_DATE] * 4)])
        self.assertEqual((year.level, year.reading), ("red", "20 / 20 nemotivate"))

    def test_exact_twenty_percent_and_annual_hours_by_subject(self):
        subjects = [subject("Matematică", [ABS_DATE] * 11, hours=60),
                    subject("Fizică", [ABS_DATE] * 6, hours=30, motivated=[ABS_DATE] * 5)]
        year, most_exposed, *_ = indicators(subjects)
        self.assertEqual(year.level, "orange")
        self.assertEqual(most_exposed.level, "red")
        self.assertIn("Fizică", most_exposed.detail)
        self.assertIn("6 / 30 ore · 20,0%", most_exposed.reading)
        self.assertEqual(subject("Fizică", [ABS_DATE] * 3, hours=30).conduct_risk, "orange")
        self.assertEqual(subject("Fizică", [ABS_DATE] * 2, hours=30).conduct_risk, "green")
        self.assertEqual(subject(hours=None).conduct_risk, "gray")

    def test_months_report_independent_thresholds_and_todays_data(self):
        dates = [ABS_DATE] * 10 + ["08.12"] * 5 + ["23.12"] * 5
        _, _, last, current = indicators([subject(dates=dates, motivated=["08.12"] * 10)])
        self.assertEqual((last.level, last.title, last.reading),
                         ("red", "Bursă · Noiembrie 2026", "10 / 10 nemotivate"))
        self.assertEqual((current.level, current.title, current.reading),
                         ("orange", "Bursă · Decembrie 2026", "5 / 10 nemotivate"))
        self.assertIn("nu se acordă pentru luna noiembrie 2026", last.detail)
        self.assertIn("Dacă absențele rămân nemotivate", last.detail)

    def test_january_rollover_and_multiple_hours_same_day(self):
        subjects = [subject("A", ["10.12"] * 4 + ["11.01"] * 5),
                    subject("B", ["10.12.2026"] * 6 + ["11.01.27"] * 4)]
        _, _, last, current = indicators(subjects, today=dt.date(2027, 1, 15))
        self.assertEqual((last.title, last.level), ("Bursă · Decembrie 2026", "red"))
        self.assertEqual((current.title, current.reading), ("Bursă · Ianuarie 2027", "9 / 10 nemotivate"))

    def test_existing_flags_identify_social_scholarships(self):
        self.assertIsNone(po.registered_scholarship({"ces": True}))
        self.assertIsNone(po.registered_scholarship({"bursa_medicala": "False", "orfan": "False", "plasament": False}))
        self.assertEqual(po.registered_scholarship({"bursa_venit": True}), "Bursă socială pe bază de venit")
        self.assertEqual(po.registered_scholarship({"bursa_medicala": True}), "Bursă socială medicală")
        self.assertIn("medical și de venit", po.registered_scholarship({"bursa_medicala": True, "bursa_venit": True}))
        for key, label in (("orfan", "pentru elev orfan"), ("plasament", "pentru elev aflat în plasament")):
            with self.subTest(key=key):
                scholarship = po.registered_scholarship({key: True})
                self.assertEqual(scholarship, f"Bursă socială {label}")
                _, _, previous, current = indicators(
                    [subject(dates=[ABS_DATE] * 10 + ["08.12"] * 9)], scholarship=scholarship,
                )
                self.assertIn(label, previous.detail)
                self.assertEqual((previous.level, current.level), ("red", "orange"))
        combined = po.registered_scholarship({"orfan": True, "plasament": True, "ces": True})
        self.assertEqual(combined, "Bursă socială (elev orfan și plasament)")

    def test_ces_support_displays_without_monthly_social_scholarship_cutoff(self):
        year, individual, last, current = indicators([subject(dates=[ABS_DATE] * 20)], scholarship=None)
        self.assertEqual(year.level, "red")
        self.assertEqual((last.level, current.level), ("gray", "gray"))
        self.assertNotIn("nu se acordă", last.detail)
        html = po.indicators_html((year, individual, last, current), ces_support=True)
        self.assertIn("Sprijin CES înregistrat", html)
        self.assertNotIn("Sprijin CES înregistrat", po.indicators_html((year, individual, last, current)))

    def test_unverified_or_archived_data_cannot_report_actionable_outcomes(self):
        subjects = [subject(dates=[ABS_DATE] * 20)]
        for opts in ({"catalog_confirmed": False}, {"active": False}):
            self.assertTrue(all(x.level == "gray" for x in indicators(subjects, **opts)))
        year, _, last, current = indicators(subjects, scholarship_confirmed=False)
        self.assertEqual(year.level, "red")
        self.assertEqual((last.level, current.level), ("gray", "gray"))

    def test_unknown_dates_are_not_reported_as_monthly_zero_but_known_red_still_holds(self):
        _, _, last, current = indicators([subject(dates=[ABS_DATE] * 10 + ["dată invalidă"])])
        self.assertEqual(last.level, "red")
        self.assertEqual((current.level, current.reading), ("gray", "0 / 10 datate"))
        _, _, out_of_range, _ = indicators([], today=dt.date(2026, 9, 7))
        self.assertIn("nu aparține anului școlar", out_of_range.detail)

    def test_invalid_annual_denominator_cannot_suggest_clearance(self):
        _, individual, *_ = indicators([subject("Fizică", [ABS_DATE], hours=30), subject("Lipsește", hours=None)])
        self.assertEqual(individual.level, "gray")


class ViewTests(unittest.TestCase):
    def setUp(self):
        self.wb = openpyxl.Workbook()
        self.wb.remove(self.wb.active)
        self.addCleanup(self.wb.close)
        for sheet in SHEETS:
            ws = self.wb.create_sheet(sheet)
            ws.cell(9, 4, "FAKE/A")
            ws.cell(10, 4, "FAKE/B")
        ws = self.wb[GENERAL]
        ws.cell(9, 8, 8)
        ws.cell(9, 9, dt.date(2026, 9, 20))
        ws.cell(9, 10, 10)
        ws.cell(9, 11, "02.10")
        ws.cell(9, 29, "10.11m")
        ws.cell(9, 30, "10.11")
        ws.cell(10, 8, 3)
        ws.cell(10, 9, "31.10")
        self.wb[MODULE].cell(9, 241, dt.date(2026, 11, 12))
        self.layout = ((GENERAL, [("Limba și literatura română", 8)]),
                       (MODULE, [("M5: CDEOȘ (IP) - Instruire Practică", 220)]))

    def test_native_dates_and_approved_module_hours_on_read_only_view(self):
        romanian, module = po.read_subject_overview(self.wb, 9, self.layout)
        self.assertEqual((romanian.average, romanian.annual_hours, module.annual_hours), (9, 90, 60))
        self.assertEqual([(g.grade, g.date) for g in romanian.grades], [("8", "20.09.2026"), ("10", "02.10")])
        self.assertEqual(len(romanian.unmotivated), 1)
        self.assertEqual(po.absence_calendar_date(module.absences[0]), dt.date(2026, 11, 12))
        self.assertEqual(po.overview_summary((romanian, module)),
                         {"mcg": 9.0, "mth": None, "mg": 9.0, "tot_abs": 3, "abs_nem": 2, "abs_mot": 1})
        self.assertEqual(self.wb[GENERAL].cell(9, 29).value, "10.11m")

    def test_html_escapes_catalog_data_and_keeps_dates_and_state_text(self):
        malformed = subject("<script>bad()</script>", ["<img src=x>"],
                            grades=[GradeEntry(1, "<script>", "20.09", "", True)])
        html = po.subjects_html([malformed], show_indicators=True)
        self.assertNotIn("<script>", html)
        self.assertNotIn("<img", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("20.09", html)
        self.assertIn("Media la zi", html)
        alerts = po.indicators_html(indicators([subject(dates=[ABS_DATE] * 20)]))
        self.assertIn("Prag atins", alerts)
        self.assertIn("po-led", alerts)
        self.assertIn("art. 19", alerts)
        hidden = po.subjects_html([subject(dates=[ABS_DATE] * 20)], show_indicators=False)
        self.assertNotIn("po-subject-risk", hidden)

    def test_portal_renders_only_authenticated_student_and_passes_through_confirmed_flags(self):
        source = (Path(__file__).resolve().parents[1] / "app_parinti.py").read_text(encoding="utf-8")
        parsed = ast.parse(source)
        extracts = [node for node in parsed.body if isinstance(node, ast.FunctionDef)
                    and node.name in ("resolve_student_row", "safe_float_str", "_render_parent_school_situation")]
        portal = Mock()
        student = (1, "FAKE A", 1, "FAKE/A", "0000", "ACTIV", "Bursă socială pentru elev orfan", True)
        other = (2, "FAKE B", 2, "FAKE/B", "0000", "ACTIV", "Bursă socială pe bază de venit", False)
        ns = {
            "st": portal, "YEAR_START": po.YEAR_START, "ELEVI": [student, other], "DISCIPLINE_CG": self.layout[0][1],
            "MODULE_TH": self.layout[1][1], "read_subject_overview": po.read_subject_overview,
            "overview_summary": po.overview_summary, "build_indicators": po.build_indicators,
            "indicators_html": po.indicators_html, "subjects_html": po.subjects_html,
            "fetch_private_conduct_registry": Mock(), "conduct_interval_rows": Mock(return_value=[]),
            "CONDUCT_ANNUAL_NOTICE": "Informare la purtare", "ConductViewError": RuntimeError, "os": __import__("os"),
        }
        portal.columns.return_value = [Mock() for _ in range(5)]
        portal.secrets = {}
        exec(compile(ast.Module(body=extracts, type_ignores=[]), "app_parinti.py", "exec"), ns)
        with patch.object(self.wb, "save", side_effect=AssertionError("Must remain read-only")):
            ns["_render_parent_school_situation"](self.wb, student, status="ACTIV", catalog_confirmed=True,
                                                 scholarship_confirmed=True, today=TODAY)
        alerts, details = [call.args[0] for call in portal.html.call_args_list]
        self.assertIn("Bursă socială pentru elev orfan", alerts)
        self.assertIn("Sprijin CES înregistrat", alerts)
        self.assertNotIn("pe bază de venit", alerts)
        self.assertIn("20.09.2026", details)
        self.assertNotIn("31.10", details)
        self.assertNotIn("FAKE B", alerts + details)
        ns["conduct_interval_rows"].assert_called_once_with(ns["fetch_private_conduct_registry"].return_value, "FAKE/A")
        portal.html.reset_mock()
        ns["_render_parent_school_situation"](self.wb, other, status="ACTIV", catalog_confirmed=True,
                                              scholarship_confirmed=True, today=TODAY)
        other_alerts = portal.html.call_args_list[0].args[0]
        self.assertNotIn("Sprijin CES înregistrat", other_alerts)
        self.assertNotIn("pentru elev orfan", other_alerts)


if __name__ == "__main__":
    unittest.main()
