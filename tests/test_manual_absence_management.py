"""Integration and UI tests with a synthetic Excel catalog. No network or school data."""
import ast
import datetime
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import Mock, patch

import openpyxl
from streamlit.testing.v1 import AppTest

import manual_absence as ma


GENERAL, MODULE, TOTALS, GRADES = SHEETS = (
    "Cultură Generală", "Module Tehnologice", "Absențe & Purtare", "Centralizator Medii",
)
STUDENTS = [(1, "Elev Test A", 1, "TEST/1"), (2, "Elev Test B", 2, "TEST/2")]
LAYOUT = {
    GENERAL: [("Română", 8), ("Matematică", 59)],
    MODULE: [("Bazele contabilității", 8), ("Modul fără absențe", 59)],
}
SOURCE = (Path(__file__).resolve().parents[1] / "app_web_catalog.py").read_text(encoding="utf-8")
FUNCTIONS = {node.name: node for node in ast.walk(ast.parse(SOURCE)) if isinstance(node, ast.FunctionDef)}
APP_HELPERS = ("resolve_student_row", "_normalize_manual_ddmm", "_restore_manual_backup", "update_excel_computed_values")


def make_catalog(path, *, students=STUDENTS):
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    for sheet in SHEETS:
        ws = wb.create_sheet(sheet)
        for i, student in enumerate(students, 9):
            ws.cell(row=i, column=4, value=student[3])
    general = wb[GENERAL]
    for col, value in {
        8: 8, 9: "20.09", 10: 10, 11: "21.09",
        29: "21.09", 31: "21.09", 32: "10.10M",
        34: "=1+2", 35: "31.11", 36: datetime.date(2026, 12, 14),
        58: "05.11", 80: "22.10",
    }.items():
        general.cell(row=9, column=col, value=value)
    general.cell(row=10, column=29, value="12.10")
    wb[MODULE].cell(row=9, column=29, value="07.10")
    wb[MODULE].cell(row=10, column=29, value="12.11")
    wb.save(path)
    wb.close()


def cell_values(path, sheet, *columns, row=9):
    wb = openpyxl.load_workbook(path)
    try:
        return tuple(wb[sheet].cell(row=row, column=column).value for column in columns)
    finally:
        wb.close()


def _app_script(path, *, scene="_render_manual_absences", apptest=True):
    setup = f"""
import datetime
import hashlib
import os
import re
import shutil
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import openpyxl
import streamlit as st
from manual_absence import (
    AbsenceConflictError, AbsenceSaveError, apply_absence_change, catalog_revision,
    load_absence_view, publish_absence_catalog, git_blob_sha,
)

selected_file = {str(path)!r}
ELEVI = {STUDENTS!r}
elev_options = [s[1] for s in ELEVI]
DISCIPLINE_CG = {LAYOUT[GENERAL]!r}
MODULE_TH = {LAYOUT[MODULE]!r}


def _measure_catalog_operation(label, fn):
    if label == "absence_list_index":
        st.session_state["index_reads"] = st.session_state.get("index_reads", 0) + 1
    return fn()


def _timed_catalog_call(label):
    return lambda fn: fn


def _publish_manual_absence(sha, content):
    st.session_state["sync_attempts"] = st.session_state.get("sync_attempts", 0) + 1
    if st.session_state.get("remote_ahead"):
        raise AbsenceConflictError("Catalogul a fost actualizat între timp.")
    if not st.session_state.get("sync_ok", True):
        raise AbsenceSaveError("Salvarea nu a fost confirmată.")
    assert sha == git_blob_sha(Path(selected_file).read_bytes())
    st.session_state["published_sha"] = git_blob_sha(content)


def sync_excel_from_private_repo():
    st.session_state["refreshed"] = True
    if st.session_state.get("remote_ahead"):
        wb = openpyxl.load_workbook(selected_file)
        wb["Cultură Generală"].cell(row=9, column=29).value = "09.11"
        wb.save(selected_file)
        wb.close()
    return True


def push_to_github(file_path):
    st.session_state["note_sync_attempts"] = st.session_state.get("note_sync_attempts", 0) + 1
    return True
"""
    names = (*APP_HELPERS, "_get_manual_absence_view", scene)
    functions = "\n\n".join(ast.unparse(FUNCTIONS[name]) for name in names)
    if apptest:
        # AppTest runs full scripts. Browser testing can use the native fragment rerun.
        functions = functions.replace("st.rerun(scope='fragment')", "st.rerun()")
    return f"{setup}\n{functions}\n\n{scene}()\n"


class CatalogFixture(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "catalog-test.xlsx"
        make_catalog(self.file)


class ManualAbsenceUITests(CatalogFixture):
    def setUp(self):
        super().setUp()
        self.app = AppTest.from_string(_app_script(self.file), default_timeout=10).run()
        self.assertFalse(self.app.exception)

    @property
    def picker(self):
        return self.app.selectbox[2]

    def select_entry(self, slot):
        view = self.app.session_state["_manual_absence_view"][1]
        student = STUDENTS[self.app.selectbox[0].value]
        category = self.app.radio[0].value
        start_col = LAYOUT[category][self.app.selectbox[1].value][1]
        option = next(entry for entry in view.for_subject(student, category, start_col) if entry.slot == slot)
        self.picker.select(option).run()
        self.assertFalse(self.app.exception)

    def test_one_context_for_all_actions_and_no_selection_by_default(self):
        self.assertEqual(len(self.app.selectbox), 3)
        self.assertEqual(len(self.app.radio), 1)
        self.assertIsNone(self.picker.value)
        self.assertTrue(self.app.button[1].disabled)
        self.assertFalse(self.file.with_suffix(".xlsx.absence.bak").exists())
        self.assertEqual(self.picker.options[:3], [
            "21.09 · nemotivată (A1)", "21.09 · nemotivată (A3)", "10.10 · motivată (A4)",
        ])
        self.select_entry(4)
        self.assertTrue(self.app.button[1].disabled)
        self.assertEqual(self.app.session_state["index_reads"], 1)

    def test_add_excuse_and_delete_use_the_same_student_and_subject(self):
        self.app.text_input[0].set_value("08.10").run()
        self.app.button[0].click().run()
        self.assertFalse(self.app.exception)
        self.assertIn("08.10 · nemotivată (A2)", self.picker.options)
        self.assertEqual(cell_values(self.file, GENERAL, 30), ("08.10",))
        self.select_entry(2)
        self.app.button[1].click().run()
        self.assertFalse(self.app.exception)
        self.assertEqual(cell_values(self.file, GENERAL, 30), ("08.10m",))
        self.assertIn("08.10 · motivată (A2)", self.picker.options)
        self.assertIsNone(self.picker.value)
        self.select_entry(2)
        self.assertTrue(self.app.button[1].disabled)
        self.app.button[2].click().run()
        self.assertFalse(self.app.exception)
        self.assertIn("a fost ștearsă", self.app.success[0].value)
        self.assertEqual(cell_values(self.file, GENERAL, 29, 30, 31, 32, 80),
                         ("21.09", None, "21.09", "10.10M", "22.10"))
        self.assertEqual(cell_values(self.file, GENERAL, 29, row=10), ("12.10",))
        self.assertEqual(cell_values(self.file, MODULE, 29), ("07.10",))
        self.assertEqual(cell_values(self.file, GENERAL, 7), (1,))
        self.assertEqual(self.app.session_state["sync_attempts"], 3)
        self.assertEqual(self.app.session_state["index_reads"], 1)
        self.assertEqual(self.app.selectbox[0].value, 0)
        self.assertEqual(self.app.selectbox[1].value, 0)

    def test_can_add_directly_as_motivated_to_selected_module(self):
        self.app.radio[0].set_value(MODULE).run()
        self.app.text_input[0].set_value("02.11").run()
        self.app.checkbox[0].check().run()
        self.app.button[0].click().run()
        self.assertFalse(self.app.exception)
        self.assertEqual(cell_values(self.file, MODULE, 29, 30), ("07.10", "02.11m"))
        self.assertEqual(cell_values(self.file, GENERAL, 29, 30), ("21.09", None))
        self.assertIn("02.11 · motivată (A2)", self.picker.options)

    def test_selecting_duplicate_date_updates_only_selected_slot(self):
        self.select_entry(3)
        self.app.button[1].click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.success)
        self.assertEqual(cell_values(self.file, GENERAL, 29, 31), ("21.09", "21.09m"))

    def test_cannot_add_duplicate_after_a_free_slot(self):
        original = self.file.read_bytes()
        self.app.text_input[0].set_value("5/11").run()
        self.app.button[0].click().run()
        self.assertIn("există deja", self.app.error[0].value)
        self.assertEqual(self.file.read_bytes(), original)
        self.assertNotIn("sync_attempts", self.app.session_state)

    def test_switching_student_subject_or_category_clears_the_selection_without_reopening_workbook(self):
        self.select_entry(1)
        self.app.selectbox[0].select(1).run()
        self.assertEqual(self.picker.options, ["12.10 · nemotivată (A1)"])
        self.assertIsNone(self.picker.value)
        self.app.selectbox[0].select(0).run()
        self.select_entry(1)
        self.app.selectbox[1].select(1).run()
        self.assertEqual(self.picker.options, ["22.10 · nemotivată (A1)"])
        self.assertIsNone(self.picker.value)
        self.select_entry(1)
        self.app.radio[0].set_value(MODULE).run()
        self.assertEqual(self.picker.options, ["07.10 · nemotivată (A1)"])
        self.assertIsNone(self.picker.value)
        self.app.selectbox[1].select(1).run()
        self.assertFalse(self.picker.options)
        self.assertTrue(self.picker.disabled)
        self.assertTrue(self.app.button[1].disabled)
        self.assertEqual(self.app.session_state["index_reads"], 1)

    def test_sync_failure_does_not_change_live_excel(self):
        original = self.file.read_bytes()
        self.select_entry(1)
        self.app.session_state["sync_ok"] = False
        self.app.button[1].click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.error)
        self.assertFalse(self.app.success)
        self.assertEqual(self.file.read_bytes(), original)
        self.assertEqual(self.file.with_suffix(".xlsx.absence.bak").read_bytes(), original)
        self.assertEqual(self.app.session_state["sync_attempts"], 1)
        self.assertIn("21.09 · nemotivată (A1)", self.picker.options)

    def test_remote_conflict_refreshes_without_retry(self):
        self.select_entry(1)
        self.app.session_state["remote_ahead"] = True
        self.app.button[1].click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.warning)
        self.assertFalse(self.app.success)
        self.assertTrue(self.app.session_state["refreshed"])
        self.assertEqual(self.app.session_state["sync_attempts"], 1)
        self.assertEqual(cell_values(self.file, GENERAL, 29, 31), ("09.11", "21.09"))
        self.assertIn("09.11 · nemotivată (A1)", self.picker.options)
        self.assertIsNone(self.picker.value)

    def test_file_not_available_disallows_operations(self):
        self.file.unlink()
        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.error)
        self.assertFalse(self.app.button)

    def test_grade_deletion_remains_available_and_does_not_delete_absences(self):
        app = AppTest.from_string(_app_script(self.file, scene="_render_manual_delete"), default_timeout=10).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox[2].options, ["Slot N1: Notă 8 din data 20.09", "Slot N2: Notă 10 din data 21.09"])
        self.assertTrue(app.button[0].disabled)
        app.selectbox[2].select((0, 8, "20.09")).run()
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertEqual(cell_values(self.file, GENERAL, 8, 9, 10, 11, 29),
                         (None, None, 10, "21.09", "21.09"))
        self.assertEqual(app.session_state["note_sync_attempts"], 1)


class AbsenceStorageTests(CatalogFixture):
    @staticmethod
    def resolve(wb, student):
        return {key[3]: i for i, key in enumerate(STUDENTS, 9)}[student[3]]

    def setUp(self):
        super().setUp()
        self.original = self.file.read_bytes()
        self.view = ma.load_absence_view(self.file, STUDENTS, LAYOUT, self.resolve)

    def change(self, action="excuse", **kwargs):
        options = {
            "resolve_row": self.resolve,
            "recalculate": lambda p, workbook: workbook.save(p) is None,
            "measure": lambda _, fn: fn(),
            "publish": Mock(),
            "entry": self.view.for_subject(STUDENTS[0], GENERAL, 8)[0],
        }
        options.update(kwargs)
        return ma.apply_absence_change(self.file, self.view, STUDENTS[0], GENERAL, 8, action, **options)

    def test_changed_local_input_does_not_recalculate_or_publish(self):
        wb = openpyxl.load_workbook(self.file)
        wb[GENERAL].cell(row=9, column=29).value = "04.10"
        wb.save(self.file)
        wb.close()
        recalculate, publish = Mock(), Mock()
        with self.assertRaises(ma.AbsenceConflictError):
            self.change(recalculate=recalculate, publish=publish)
        publish.assert_not_called()
        recalculate.assert_not_called()
        self.assertEqual(cell_values(self.file, GENERAL, 29), ("04.10",))

    def test_recalculation_failure_does_not_publish_or_change_live_bytes(self):
        publish = Mock()
        with self.assertRaises(ma.AbsenceSaveError):
            self.change(recalculate=lambda *args, **kwargs: False, publish=publish)
        publish.assert_not_called()
        self.assertEqual(self.file.read_bytes(), self.original)

    def test_private_ack_precedes_atomic_local_replacement(self):
        def publish(expected_sha, content):
            self.assertEqual(expected_sha, ma.git_blob_sha(self.original))
            self.assertEqual(self.file.read_bytes(), self.original)
            self.assertEqual(self.file.with_suffix(".xlsx.absence.bak").read_bytes(), self.original)
            candidate = openpyxl.load_workbook(io.BytesIO(content))
            try:
                self.assertEqual(candidate[GENERAL].cell(row=9, column=29).value, "21.09m")
            finally:
                candidate.close()

        result = self.change(publish=publish)
        self.assertEqual(result.view.revision, ma.catalog_revision(self.file))
        self.assertEqual(result.view.sha, ma.git_blob_sha(self.file.read_bytes()))
        self.assertEqual(cell_values(self.file, GENERAL, 29), ("21.09m",))

    def test_native_excel_date_keeps_original_year_when_motivated(self):
        native = next(item for item in self.view.for_subject(STUDENTS[0], GENERAL, 8) if item.slot == 8)
        self.change(entry=native)
        self.assertEqual(cell_values(self.file, GENERAL, 36), ("14.12.2026m",))


class AbsencePrivateApiTests(unittest.TestCase):
    def test_one_put_to_private_repo_with_exact_expected_blob_sha(self):
        with patch.object(ma.urllib.request, "urlopen") as request:
            request.return_value.__enter__.return_value.status = 200
            ma.publish_absence_catalog("fake-token", "old-sha", b"workbook")
        request.assert_called_once()
        req = request.call_args.args[0]
        self.assertEqual(req.get_method(), "PUT")
        self.assertEqual(req.full_url, ma.CATALOG_URL)
        self.assertIn("/catalog-online-date-private/", req.full_url)
        body = json.loads(req.data)
        self.assertEqual((body["sha"], body["branch"], body["content"]), ("old-sha", "main", "d29ya2Jvb2s="))

    def test_conflict_timeout_and_rejection_are_not_retried(self):
        for raised, expected in (
            (urllib.error.HTTPError(ma.CATALOG_URL, 409, "conflict", {}, None), ma.AbsenceConflictError),
            (urllib.error.HTTPError(ma.CATALOG_URL, 403, "forbidden", {}, None), ma.AbsenceSaveError),
            (TimeoutError(), ma.AbsenceSaveError),
        ):
            with self.subTest(raised=raised), patch.object(ma.urllib.request, "urlopen", side_effect=raised) as request:
                with self.assertRaises(expected):
                    ma.publish_absence_catalog("fake-token", "old-sha", b"workbook")
                request.assert_called_once()


if __name__ == "__main__":
    unittest.main()
