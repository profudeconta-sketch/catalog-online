"""Drive the teacher fragment with a synthetic Excel catalog and no network."""
import ast
import datetime
import tempfile
import unittest
from pathlib import Path

import openpyxl
from streamlit.testing.v1 import AppTest


SHEETS = ("Cultură Generală", "Module Tehnologice", "Absențe & Purtare", "Centralizator Medii")
SOURCE = (Path(__file__).resolve().parents[1] / "app_web_catalog.py").read_text(encoding="utf-8")
FUNCTIONS = {node.name: node for node in ast.walk(ast.parse(SOURCE)) if isinstance(node, ast.FunctionDef)}
APP_HELPERS = (
    "resolve_student_row", "_restore_manual_backup", "_manual_unexcused_date",
    "_manual_motivation_options", "update_excel_computed_values", "_render_manual_motivation",
)


def _test_script(file_path):
    setup = f"""
import datetime
import hashlib
import os
import re
import shutil
import time

import openpyxl
import streamlit as st

selected_file = {str(file_path)!r}
ELEVI = [(1, "Elev Test A", 1, "TEST/1"), (2, "Elev Test B", 2, "TEST/2")]
elev_options = ["Elev Test A", "Elev Test B"]
DISCIPLINE_CG = [("Română", 8), ("Matematică", 59)]
MODULE_TH = [("Bazele contabilității", 8), ("Modul fără absențe", 59)]


def _measure_catalog_operation(label, fn):
    if label == "motivation_workbook_open" and st.session_state.get("replace_on_save"):
        # Simulate a change between rendering the choices and opening for the write.
        wb = openpyxl.load_workbook(selected_file)
        wb["Cultură Generală"].cell(row=9, column=29).value = "09.11"
        wb.save(selected_file)
        wb.close()
    return fn()


def _timed_catalog_call(label):
    return lambda fn: fn


def push_to_github(file_path):
    st.session_state["sync_attempts"] = st.session_state.get("sync_attempts", 0) + 1
    return st.session_state.get("sync_ok", True)
"""
    # AppTest drives full script reruns. Keep the real fragment and substitute
    # a full rerun only for its requests to refresh after a save or conflict.
    functions = "\n\n".join(
        ast.unparse(FUNCTIONS[name]).replace("st.rerun(scope='fragment')", "st.rerun()")
        for name in APP_HELPERS
    )
    return f"{setup}\n{functions}\n\n_render_manual_motivation()\n"


class ManualMotivationSelectorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.file = Path(folder.name) / "catalog-test.xlsx"
        wb = openpyxl.Workbook()
        wb.remove(wb.active)
        for sheet in SHEETS:
            ws = wb.create_sheet(sheet)
            ws.cell(row=9, column=4, value="TEST/1")
            ws.cell(row=10, column=4, value="TEST/2")
        general = wb[SHEETS[0]]
        for col, value in {
            29: "21.09", 30: "06.10m", 31: "21.09", 32: "10.10M",
            33: " ", 34: "=1+2", 35: "31.11", 36: datetime.date(2026, 12, 14),
            58: "05.11", 80: "22.10",
        }.items():
            general.cell(row=9, column=col, value=value)
        general.cell(row=10, column=29, value="12.10")
        wb[SHEETS[1]].cell(row=9, column=29, value="07.10")
        wb[SHEETS[1]].cell(row=10, column=29, value="12.11")
        wb.save(self.file)
        wb.close()
        self.app = AppTest.from_string(_test_script(self.file), default_timeout=10).run()
        self.assertFalse(self.app.exception)

    @property
    def picker(self):
        return self.app.selectbox[2]

    def cell_values(self, sheet, *columns, row=9):
        wb = openpyxl.load_workbook(self.file)
        try:
            return tuple(wb[sheet].cell(row=row, column=column).value for column in columns)
        finally:
            wb.close()

    def test_choices_are_filtered_and_require_explicit_selection(self):
        self.assertEqual(self.picker.options, ["21.09 (A1)", "21.09 (A3)", "14.12 (A8)", "05.11 (A30)"])
        self.assertIsNone(self.picker.value)
        self.assertTrue(self.app.button[0].disabled)
        self.assertFalse(self.app.text_input)
        self.assertFalse(self.file.with_suffix(".xlsx.manual.bak").exists())

    def test_switching_student_subject_or_category_clears_the_selection(self):
        self.picker.select((1, "21.09")).run()
        self.app.selectbox(key="elev_m").select(1).run()
        self.assertEqual(self.picker.options, ["12.10 (A1)"])
        self.assertIsNone(self.picker.value)
        self.app.selectbox(key="elev_m").select(0).run()
        self.picker.select((1, "21.09")).run()
        self.app.selectbox[1].select(1).run()
        self.assertEqual(self.picker.options, ["22.10 (A1)"])
        self.assertIsNone(self.picker.value)
        self.picker.select((1, "22.10")).run()
        self.app.radio(key="cat_m").set_value("Module Tehnologice").run()
        self.assertEqual(self.picker.options, ["07.10 (A1)"])
        self.assertIsNone(self.picker.value)
        self.app.selectbox[1].select(1).run()
        self.assertFalse(self.picker.options)
        self.assertTrue(self.picker.disabled)
        self.assertEqual(self.picker.proto.placeholder, "Nicio absență nemotivată")
        self.assertTrue(self.app.button[0].disabled)
        self.assertFalse(self.app.exception)

    def test_saving_same_day_slot_updates_only_selected_absence_and_calculates_totals(self):
        self.picker.select((3, "21.09")).run()
        self.assertEqual(self.picker.value, (3, "21.09"))
        self.app.button[0].click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.success)
        self.assertEqual(self.app.session_state["sync_attempts"], 1)
        self.assertEqual(self.cell_values(SHEETS[0], 29, 30, 31, 32, 80),
                         ("21.09", "06.10m", "21.09m", "10.10M", "22.10"))
        self.assertEqual(self.cell_values(SHEETS[0], 29, row=10), ("12.10",))
        self.assertEqual(self.cell_values(SHEETS[1], 29), ("07.10",))
        self.assertEqual(self.cell_values(SHEETS[0], 7), (3,))
        self.assertNotIn("21.09 (A3)", self.picker.options)
        self.assertIsNone(self.picker.value)
        self.assertTrue(self.app.button[0].disabled)

    def test_updated_slot_is_rejected_before_backup_and_sync(self):
        self.picker.select((1, "21.09")).run()
        self.app.session_state["replace_on_save"] = True
        self.app.button[0].click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.warning)
        self.assertEqual(self.cell_values(SHEETS[0], 29, 31), ("09.11", "21.09"))
        self.assertIn("09.11 (A1)", self.picker.options)
        self.assertIsNone(self.picker.value)
        self.assertNotIn("sync_attempts", self.app.session_state)
        self.assertFalse(self.file.with_suffix(".xlsx.manual.bak").exists())

    def test_sync_failure_restores_original_workbook(self):
        original = self.file.read_bytes()
        self.picker.select((1, "21.09")).run()
        self.app.session_state["sync_ok"] = False
        self.app.button[0].click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.error)
        self.assertFalse(self.app.success)
        self.assertEqual(self.file.read_bytes(), original)
        self.assertEqual(self.app.session_state["sync_attempts"], 1)
        self.assertIn("21.09 (A1)", self.picker.options)

    def test_unavailable_catalog_cannot_be_modified(self):
        self.file.unlink()
        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.error)
        self.assertTrue(self.picker.disabled)
        self.assertTrue(self.app.button[0].disabled)
        self.assertNotIn("sync_attempts", self.app.session_state)


if __name__ == "__main__":
    unittest.main()
