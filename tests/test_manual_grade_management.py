"""Verification of the unified teacher grade list and targeted writes."""
import datetime
import io
import json
from unittest.mock import Mock, patch

import openpyxl
from streamlit.testing.v1 import AppTest

import manual_absence as absence
import manual_catalog_storage as storage
import manual_grade as grades
import test_manual_absence_management as fixture


GESTIUNE_NOTE = "_render_manual_grades"
GENERAL, MODULE, TOTALS, GRADES = fixture.SHEETS
STUDENTS, LAYOUT = fixture.STUDENTS, fixture.LAYOUT


class GradeUITests(fixture.CatalogFixture):
    def setUp(self):
        super().setUp()
        self.app = AppTest.from_string(fixture._app_script(self.file, scene=GESTIUNE_NOTE), default_timeout=10).run()
        self.assertFalse(self.app.exception)

    @property
    def picker(self):
        return self.app.selectbox[1]

    def _row_button(self, action, group=0, col=8):
        prefix = f"grade_open_{action}_{group}_{col}_"
        return next(button for button in self.app.button if (button.key or "").startswith(prefix))

    def _button(self, label):
        return next(button for button in self.app.button if button.label == label)

    def _open(self, action, group=0, col=8):
        self._row_button(action, group, col).click().run()
        self.assertFalse(self.app.exception)

    def _select_entry(self, slot, category=GENERAL, start_col=8):
        view = self.app.session_state["_manual_grade_view"][1]
        student = STUDENTS[self.app.selectbox[0].value]
        entry = next(item for item in view.for_subject(student, category, start_col) if item.slot == slot)
        self.picker.select(entry).run()
        self.assertFalse(self.app.exception)

    def _add(self, grade, date):
        self.app.number_input[0].set_value(grade)
        self.app.text_input[0].set_value(date)
        self._button("Salvează nota").click().run()
        self.assertFalse(self.app.exception)

    def test_all_subjects_and_dates_visible_with_just_student_selector(self):
        wb = openpyxl.load_workbook(self.file)
        try:
            wb[GENERAL].cell(row=9, column=59, value=6)
            wb[GENERAL].cell(row=9, column=60, value="22.10")
            wb[MODULE].cell(row=9, column=8, value=7)
            wb[MODULE].cell(row=9, column=9, value="03.11")
            wb.save(self.file)
        finally:
            wb.close()
        self.app.run()
        self.assertFalse(self.app.exception)
        self.assertEqual([x.label for x in self.app.selectbox], ["Selectează elevul"])
        self.assertFalse(self.app.radio)
        labels = [x.value for x in self.app.markdown]
        for name in ("Română", "Matematică", "Bazele contabilității", "Modul fără absențe"):
            self.assertIn(f"**{name}**", labels)
        lines = [text.value for text in self.app.text]
        self.assertIn("8 (20.09)  ·  10 (21.09)", lines)
        self.assertIn("6 (22.10)", lines)
        self.assertIn("7 (03.11)", lines)
        self.assertFalse(self.app.number_input)
        self.assertEqual(len(self.app.button), 8)
        self.assertFalse(self._row_button("add", group=1, col=59).disabled)
        self.assertTrue(self._row_button("delete", group=1, col=59).disabled)
        self.assertNotIn("sync_attempts", self.app.session_state)

    def test_add_and_confirm_delete_on_one_row_refreshes_grades_and_averages(self):
        self._open("add")
        self.assertIsNone(self.app.number_input[0].value)
        self._add(9, "5/10")
        self.assertIn("Nota 9 din 05.10 a fost adăugată", self.app.success[0].value)
        self.assertIsNone(self.app.number_input[0].value)
        self.assertIn("9 (05.10)", self.app.text[0].value)
        self.assertEqual(fixture.cell_values(self.file, GENERAL, 8, 9, 10, 11, 12, 13, 28, 29),
                         (8, "20.09", 10, "21.09", 9, "05.10", 9, "21.09"))
        self._open("delete")
        self.assertIsNone(self.picker.value)
        self.assertTrue(self._button("Confirmă ștergerea").disabled)
        self._select_entry(1)
        self._button("Confirmă ștergerea").click().run()
        self.assertFalse(self.app.exception)
        self.assertIn("Nota 8 din 20.09 a fost ștearsă", self.app.success[0].value)
        self.assertEqual(self.picker.options, ["Nota 10 · 21.09 (N2)", "Nota 9 · 05.10 (N3)"])
        self.assertIsNone(self.picker.value)
        self.assertEqual(self.app.text[0].value, "10 (21.09)  ·  9 (05.10)")
        self.assertEqual(fixture.cell_values(self.file, GENERAL, 8, 9, 10, 11, 12, 13, 28, 29),
                         (None, None, 10, "21.09", 9, "05.10", 9.5, "21.09"))
        self.assertEqual(fixture.cell_values(self.file, GRADES, 5, 7), (9.5, 9.5))
        self.assertEqual(self.app.selectbox[0].value, 0)
        self.assertEqual(self.app.session_state["sync_attempts"], 2)
        self.assertEqual(self.app.session_state["grade_index_reads"], 1)

    def test_switching_student_closes_editor_and_module_button_targets_its_own_row(self):
        self._open("delete")
        self._select_entry(1)
        self.app.selectbox[0].select(1).run()
        self.assertEqual(len(self.app.selectbox), 1)
        self.assertIsNone(self.app.session_state.get("_manual_grade_editor"))
        self.assertFalse(self.app.text)
        self.assertTrue(self._row_button("delete").disabled)
        self._open("add", group=1)
        self._add(7, "04.11")
        self.assertIn("Bazele contabilității", self.app.success[0].value)
        self.assertEqual(self.app.text[0].value, "7 (04.11)")
        self.assertEqual(fixture.cell_values(self.file, MODULE, 8, 9, row=10), (7, "04.11"))
        self.assertEqual(fixture.cell_values(self.file, MODULE, 8, 9, row=9), (None, None))
        self.assertEqual(fixture.cell_values(self.file, GENERAL, 8, 9, row=10), (None, None))
        self.assertTrue(self._row_button("delete").disabled)
        self.assertFalse(self._row_button("delete", group=1).disabled)
        self.assertEqual(len(self.app.selectbox), 1)
        self.assertEqual(self.app.session_state["grade_index_reads"], 1)

    def test_only_one_editor_stays_open_and_no_action_is_sent_by_opening_it(self):
        self._open("add")
        self._open("add", group=1)
        self.assertEqual(len(self.app.number_input), 1)
        self.assertIn("Adaugă o notă la Bazele contabilității", [c.value for c in self.app.caption])
        self._open("add", group=1)
        self.assertFalse(self.app.number_input)
        self.assertNotIn("sync_attempts", self.app.session_state)

    def test_invalid_grade_or_same_day_do_not_publish(self):
        original = self.file.read_bytes()
        self._open("add")
        self._add(None, "03.12")
        self.assertIn("notă între 1 și 10", self.app.error[0].value)
        self._add(9, "20/9")
        self.assertIn("Există deja o notă", self.app.error[0].value)
        self.assertNotIn("sync_attempts", self.app.session_state)
        self.assertEqual(self.file.read_bytes(), original)

    def test_save_failure_keeps_original_pairs_and_backup(self):
        original = self.file.read_bytes()
        self.app.session_state["sync_ok"] = False
        self._open("add")
        self._add(9, "05.10")
        self.assertTrue(self.app.error)
        self.assertFalse(self.app.success)
        self.assertEqual(self.file.read_bytes(), original)
        self.assertEqual(self.file.with_suffix(".xlsx.grade.bak").read_bytes(), original)
        self.assertEqual(self.app.session_state["sync_attempts"], 1)

    def test_remote_conflict_refreshes_list_without_retrying_deletion(self):
        self._open("delete")
        self._select_entry(1)
        self.app.session_state["remote_ahead"] = True
        self._button("Confirmă ștergerea").click().run()
        self.assertFalse(self.app.exception)
        self.assertTrue(self.app.warning)
        self.assertFalse(self.app.success)
        self.assertEqual(self.picker.options[0], "Nota 7 · 20.09 (N1)")
        self.assertIsNone(self.picker.value)
        self.assertEqual(fixture.cell_values(self.file, GENERAL, 8, 9, 10, 11), (7, "20.09", 10, "21.09"))
        self.assertEqual(self.app.session_state["sync_attempts"], 1)


class GradeStorageTests(fixture.CatalogFixture):
    @staticmethod
    def _resolve(wb, student):
        return {key[3]: i for i, key in enumerate(STUDENTS, 9)}[student[3]]

    def edit_cells(self, values):
        wb = openpyxl.load_workbook(self.file)
        try:
            for column, value in values.items():
                wb[GENERAL].cell(row=9, column=column).value = value
            wb.save(self.file)
        finally:
            wb.close()

    def view(self):
        return grades.load_grade_view(self.file, STUDENTS, LAYOUT, self._resolve)

    def change(self, action, *, view=None, **options):
        arguments = {
            "resolve_row": self._resolve,
            "recalculate": lambda p, workbook: workbook.save(p) is None,
            "publish": Mock(),
            "measure": lambda _, fn: fn(),
        }
        arguments.update(options)
        return grades.apply_grade_change(self.file, view or self.view(), STUDENTS[0], GENERAL, 8, action, **arguments)

    def test_duplicate_after_blank_pair_and_excel_date_is_rejected(self):
        self.edit_cells({8: None, 9: None, 11: datetime.date(2026, 9, 21)})
        original = self.file.read_bytes()
        publish = Mock()
        with self.assertRaisesRegex(ValueError, "există deja"):
            self.change("add", grade=10, date="21.09", publish=publish)
        publish.assert_not_called()
        self.assertEqual(self.file.read_bytes(), original)

    def test_delete_chooses_exact_slot_for_preexisting_identical_notes(self):
        self.edit_cells({10: 8, 11: "20.09"})
        view = self.view()
        first, second = view.for_subject(STUDENTS[0], GENERAL, 8)
        self.assertEqual((first.grade, first.date), (second.grade, second.date))
        self.change("delete", view=view, entry=second)
        self.assertEqual(fixture.cell_values(self.file, GENERAL, 8, 9, 10, 11), (8, "20.09", None, None))

    def test_orphan_date_is_not_overwritten(self):
        self.edit_cells({8: None})
        result = self.change("add", grade=6, date="22.09")
        self.assertEqual(result.entry.slot, 3)
        self.assertEqual(fixture.cell_values(self.file, GENERAL, 8, 9, 12, 13), (None, "20.09", 6, "22.09"))

    def test_protected_formula_is_not_deleted(self):
        self.edit_cells({8: "=4+4"})
        view = self.view()
        selected = view.for_subject(STUDENTS[0], GENERAL, 8)[0]
        self.assertEqual(selected.grade, "Valoare protejată")
        self.assertFalse(selected.can_delete)
        with self.assertRaises(ValueError):
            self.change("delete", view=view, entry=selected)
        self.assertEqual(fixture.cell_values(self.file, GENERAL, 8, 9), ("=4+4", "20.09"))

    def test_full_subject_does_not_publish(self):
        self.edit_cells({8 + i * 2: 8 for i in range(10)})
        original = self.file.read_bytes()
        publish = Mock()
        with self.assertRaisesRegex(ValueError, "slot liber"):
            self.change("add", grade=9, date="30.11", publish=publish)
        publish.assert_not_called()
        self.assertEqual(self.file.read_bytes(), original)

    def test_staged_candidate_preserves_absence_cells_and_live_copy_until_ack(self):
        original = self.file.read_bytes()
        view = self.view()

        def publish(expected_sha, content):
            self.assertEqual(expected_sha, storage.git_blob_sha(original))
            self.assertEqual(self.file.read_bytes(), original)
            self.assertEqual(self.file.with_suffix(".xlsx.grade.bak").read_bytes(), original)
            wb = openpyxl.load_workbook(io.BytesIO(content))
            try:
                self.assertEqual(wb[GENERAL].cell(row=9, column=29).value, "21.09")
                self.assertEqual(wb[GENERAL].cell(row=9, column=12).value, 9)
            finally:
                wb.close()

        result = self.change("add", view=view, grade=9, date="14.12", publish=publish)
        self.assertEqual(result.view.sha, storage.git_blob_sha(self.file.read_bytes()))

    def test_old_absence_view_cannot_overwrite_a_saved_grade(self):
        old = absence.load_absence_view(self.file, STUDENTS, LAYOUT, self._resolve)
        self.change("add", grade=9, date="14.12")
        publish = Mock()
        with self.assertRaises(storage.CatalogConflictError):
            absence.apply_absence_change(
                self.file, old, STUDENTS[0], GENERAL, 8, "excuse",
                resolve_row=self._resolve, recalculate=Mock(), publish=publish,
                measure=lambda _, fn: fn(), entry=old.for_subject(STUDENTS[0], GENERAL, 8)[0],
            )
        publish.assert_not_called()
        self.assertEqual(fixture.cell_values(self.file, GENERAL, 12, 29), (9, "21.09"))

    def test_grade_publisher_uses_same_conditional_private_endpoint_with_one_put(self):
        with patch.object(storage.urllib.request, "urlopen") as request:
            request.return_value.__enter__.return_value.status = 200
            grades.publish_grade_catalog("fake-token", "old-sha", b"workbook")
        request.assert_called_once()
        req = request.call_args.args[0]
        self.assertEqual(req.get_method(), "PUT")
        self.assertEqual(req.full_url, storage.CATALOG_URL)
        self.assertEqual(json.loads(req.data)["sha"], "old-sha")
