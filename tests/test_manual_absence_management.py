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
import manual_catalog_storage as storage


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
    AbsenceConflictError, AbsenceSaveError, apply_absence_change,
    load_absence_view, publish_absence_catalog,
)
from manual_catalog_storage import CatalogConflictError, CatalogSaveError, catalog_revision, git_blob_sha
from manual_grade import GRADE_SLOTS, apply_grade_change, load_grade_view

selected_file = {str(path)!r}
ELEVI = {STUDENTS!r}
elev_options = [s[1] for s in ELEVI]
DISCIPLINE_CG = {LAYOUT[GENERAL]!r}
MODULE_TH = {LAYOUT[MODULE]!r}


def _measure_catalog_operation(label, fn):
    if label == "absence_list_index":
        st.session_state["index_reads"] = st.session_state.get("index_reads", 0) + 1
    if label == "grade_list_index":
        st.session_state["grade_index_reads"] = st.session_state.get("grade_index_reads", 0) + 1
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


def _publish_manual_grade(sha, content):
    _publish_manual_absence(sha, content)


def sync_excel_from_private_repo():
    st.session_state["refreshed"] = True
    if st.session_state.get("remote_ahead"):
        wb = openpyxl.load_workbook(selected_file)
        if {scene!r} == "_render_manual_grades":
            wb["Cultură Generală"].cell(row=9, column=8).value = 7
        else:
            wb["Cultură Generală"].cell(row=9, column=29).value = "09.11"
        wb.save(selected_file)
        wb.close()
    return True
"""
    names = (*APP_HELPERS, "_get_manual_catalog_view", "_get_manual_absence_view", "_get_manual_grade_view", "_handle_manual_grade_change", "_render_manual_grade_editor", "_handle_manual_absence_change",
             "_render_manual_absence_editor", scene)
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
        return self.app.selectbox[1]

    def _row_button(self, action, group=0, col=8):
        prefix = f"absence_open_{action}_{group}_{col}_"
        return next(button for button in self.app.button if (button.key or "").startswith(prefix))

    def _button(self, label):
        return next(button for button in self.app.button if button.label == label)

    def _open(self, action, group=0, col=8):
        self._row_button(action, group, col).click().run()
        self.assertFalse(self.app.exception)

    def _select_entry(self, slot, category=GENERAL, start_col=8):
        view = self.app.session_state["_manual_absence_view"][1]
        student = STUDENTS[self.app.selectbox[0].value]
        option = next(entry for entry in view.for_subject(student, category, start_col) if entry.slot == slot)
        self.picker.select(option).run()
        self.assertFalse(self.app.exception)

    def _add(self, date, motivated=False):
        self.app.text_input[0].set_value(date)
        self.app.checkbox[0].set_value(motivated)
        self._button("Salvează absența").click().run()
        self.assertFalse(self.app.exception)

    def test_all_subjects_and_statuses_visible_with_student_selector_only(self):
        self.assertEqual([x.label for x in self.app.selectbox], ["Selectează elevul"])
        self.assertFalse(self.app.radio)
        labels = [x.value for x in self.app.markdown]
        for name in ("Română", "Matematică", "Bazele contabilității", "Modul fără absențe"):
            self.assertIn(f"**{name}**", labels)
        lines = [text.value for text in self.app.text]
        self.assertIn("21.09  ·  21.09", lines[0])
        self.assertIn("Motivate (1) · 10.10", lines[0])
        self.assertIn("Nemotivate (1) · 22.10", lines)
        self.assertIn("Nemotivate (1) · 07.10", lines)
        self.assertIn("Nicio absență", [x.value for x in self.app.caption])
        self.assertEqual(len(self.app.button), 12)
        self.assertFalse(self._row_button("add", group=1, col=59).disabled)
        self.assertTrue(self._row_button("excuse", group=1, col=59).disabled)
        self.assertTrue(self._row_button("delete", group=1, col=59).disabled)
        self.assertNotIn("sync_attempts", self.app.session_state)
        self.assertFalse(self.file.with_suffix(".xlsx.absence.bak").exists())

    def test_motivation_picker_contains_only_valid_unmotivated_absences(self):
        self._open("excuse")
        self.assertIsNone(self.picker.value)
        self.assertTrue(self._button("Motivează absența").disabled)
        self.assertEqual(self.picker.options, [
            "21.09 · nemotivată (A1)", "21.09 · nemotivată (A3)",
            "14.12.2026 · nemotivată (A8)", "05.11 · nemotivată (A30)",
        ])
        self._open("delete")
        self.assertIn("10.10 · motivată (A4)", self.picker.options)
        self.assertIn("31.11 · nemotivată, dată neobișnuită (A7)", self.picker.options)
        self.assertIsNone(self.picker.value)
        self.assertTrue(self._button("Confirmă ștergerea").disabled)
        self.assertEqual(self.app.session_state["index_reads"], 1)
        self.assertNotIn("sync_attempts", self.app.session_state)

    def test_add_excuse_and_delete_use_the_same_student_and_subject(self):
        self._open("add")
        self._add("08.10")
        self.assertIn("08.10", self.app.text[0].value.splitlines()[0])
        self.assertEqual(cell_values(self.file, GENERAL, 30), ("08.10",))
        self._open("excuse")
        self._select_entry(2)
        self._button("Motivează absența").click().run()
        self.assertFalse(self.app.exception)
        self.assertEqual(cell_values(self.file, GENERAL, 30), ("08.10m",))
        self.assertNotIn("08.10 · nemotivată (A2)", self.picker.options)
        self.assertIn("Motivate (2) · 08.10  ·  10.10", self.app.text[0].value)
        self.assertIsNone(self.picker.value)
        self._open("delete")
        self._select_entry(2)
        self._button("Confirmă ștergerea").click().run()
        self.assertFalse(self.app.exception)
        self.assertIn("a fost ștearsă", self.app.success[0].value)
        self.assertNotIn("08.10", self.app.text[0].value)
        self.assertEqual(cell_values(self.file, GENERAL, 29, 30, 31, 32, 80),
                         ("21.09", None, "21.09", "10.10M", "22.10"))
        self.assertEqual(cell_values(self.file, GENERAL, 29, row=10), ("12.10",))
        self.assertEqual(cell_values(self.file, MODULE, 29), ("07.10",))
        self.assertEqual(cell_values(self.file, GENERAL, 7), (1,))
        self.assertEqual(self.app.session_state["sync_attempts"], 3)
        self.assertEqual(self.app.session_state["index_reads"], 1)
        self.assertEqual(self.app.selectbox[0].value, 0)

    def test_can_add_directly_as_motivated_to_module_row(self):
        self._open("add", group=1)
        self._add("02.11", motivated=True)
        self.assertEqual(cell_values(self.file, MODULE, 29, 30), ("07.10", "02.11m"))
        self.assertEqual(cell_values(self.file, GENERAL, 29, 30), ("21.09", None))
        self.assertIn("Motivate (1) · 02.11", self.app.text[-1].value)
        self.assertEqual(len(self.app.selectbox), 1)

    def test_selecting_duplicate_date_updates_only_selected_slot(self):
        self._open("excuse")
        self._select_entry(3)
        self._button("Motivează absența").click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.success)
        self.assertEqual(cell_values(self.file, GENERAL, 29, 31), ("21.09", "21.09m"))

    def test_cannot_add_duplicate_after_a_free_slot(self):
        original = self.file.read_bytes()
        self._open("add")
        self._add("5/11")
        self.assertIn("există deja", self.app.error[0].value)
        self.assertEqual(self.file.read_bytes(), original)
        self.assertNotIn("sync_attempts", self.app.session_state)

    def test_switching_student_or_opening_another_row_clears_the_editor(self):
        self._open("delete")
        self._select_entry(1)
        self._open("delete", col=59)
        self.assertEqual(self.picker.options, ["22.10 · nemotivată (A1)"])
        self.assertIsNone(self.picker.value)
        self._select_entry(1, start_col=59)
        self.app.selectbox[0].select(1).run()
        self.assertEqual(len(self.app.selectbox), 1)
        self.assertNotIn("_manual_absence_editor", self.app.session_state)
        self.assertEqual([x.value for x in self.app.text], ["Nemotivate (1) · 12.10", "Nemotivate (1) · 12.11"])
        self._open("delete", group=1)
        self.assertEqual(self.picker.options, ["12.11 · nemotivată (A1)"])
        self.assertIsNone(self.picker.value)
        self._open("delete", group=1)
        self.assertEqual(len(self.app.selectbox), 1)
        self.assertEqual(self.app.session_state["index_reads"], 1)
        self.assertNotIn("sync_attempts", self.app.session_state)

    def test_sync_failure_does_not_change_live_excel(self):
        original = self.file.read_bytes()
        self._open("excuse")
        self._select_entry(1)
        self.app.session_state["sync_ok"] = False
        self._button("Motivează absența").click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.error)
        self.assertFalse(self.app.success)
        self.assertEqual(self.file.read_bytes(), original)
        self.assertEqual(self.file.with_suffix(".xlsx.absence.bak").read_bytes(), original)
        self.assertEqual(self.app.session_state["sync_attempts"], 1)
        self.assertIn("21.09 · nemotivată (A1)", self.picker.options)

    def test_remote_conflict_refreshes_without_retry(self):
        self._open("excuse")
        self._select_entry(1)
        self.app.session_state["remote_ahead"] = True
        self._button("Motivează absența").click().run()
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
            self.assertEqual(expected_sha, storage.git_blob_sha(self.original))
            self.assertEqual(self.file.read_bytes(), self.original)
            self.assertEqual(self.file.with_suffix(".xlsx.absence.bak").read_bytes(), self.original)
            candidate = openpyxl.load_workbook(io.BytesIO(content))
            try:
                self.assertEqual(candidate[GENERAL].cell(row=9, column=29).value, "21.09m")
            finally:
                candidate.close()

        result = self.change(publish=publish)
        self.assertEqual(result.view.revision, storage.catalog_revision(self.file))
        self.assertEqual(result.view.sha, storage.git_blob_sha(self.file.read_bytes()))
        self.assertEqual(cell_values(self.file, GENERAL, 29), ("21.09m",))

    def test_native_excel_date_keeps_original_year_when_motivated(self):
        native = next(item for item in self.view.for_subject(STUDENTS[0], GENERAL, 8) if item.slot == 8)
        self.change(entry=native)
        self.assertEqual(cell_values(self.file, GENERAL, 36), ("14.12.2026m",))


class AbsencePrivateApiTests(unittest.TestCase):
    def test_one_put_to_private_repo_with_exact_expected_blob_sha(self):
        with patch.object(storage.urllib.request, "urlopen") as request:
            request.return_value.__enter__.return_value.status = 200
            ma.publish_absence_catalog("fake-token", "old-sha", b"workbook")
        request.assert_called_once()
        req = request.call_args.args[0]
        self.assertEqual(req.get_method(), "PUT")
        self.assertEqual(req.full_url, storage.CATALOG_URL)
        self.assertIn("/catalog-online-date-private/", req.full_url)
        body = json.loads(req.data)
        self.assertEqual((body["sha"], body["branch"], body["content"]), ("old-sha", "main", "d29ya2Jvb2s="))

    def test_conflict_timeout_and_rejection_are_not_retried(self):
        for raised, expected in (
            (urllib.error.HTTPError(storage.CATALOG_URL, 409, "conflict", {}, None), ma.AbsenceConflictError),
            (urllib.error.HTTPError(storage.CATALOG_URL, 403, "forbidden", {}, None), ma.AbsenceSaveError),
            (TimeoutError(), ma.AbsenceSaveError),
        ):
            with self.subTest(raised=raised), patch.object(storage.urllib.request, "urlopen", side_effect=raised) as request:
                with self.assertRaises(expected):
                    ma.publish_absence_catalog("fake-token", "old-sha", b"workbook")
                request.assert_called_once()


if __name__ == "__main__":
    unittest.main()
