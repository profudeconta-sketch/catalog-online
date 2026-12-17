import hashlib
import datetime as dt
import json
import unittest
from unittest.mock import patch

import document_storage as ds
from parent_excuse_pdf import generate_parent_excuse_pdf


class SchoolDocumentAccessTests(unittest.TestCase):
    def setUp(self):
        self.student_rm="RM-TEST-1"
        self.student_key=ds.normalize_student_key(self.student_rm)
        self.source_id="a"*32
        self.source={
            "id":self.source_id,
            "schema_version":1,
            "student_key":self.student_key,
            "school_year":"2026-2027",
            "direction":"SCOALA_PARINTE",
            "category":"SCOALA_CATRE_PARINTE",
            "document_type":"INSTIINTARE",
            "original_filename":"instiintare.pdf",
            "stored_path":"documente_scolare/2026-2027/x/source.pdf",
            "mime_type":"application/pdf",
            "size_bytes":10,
            "sha256":"x",
            "sender_role":"SCOALA",
            "recipient_role":"PARINTE",
            "created_at_utc":"2026-10-06T10:00:00+00:00",
            "status":"NECITIT",
            "first_accessed_at_utc":None,
        }
        self.registry={"schema_version":1,"documents":[dict(self.source)]}
        self.registry_sha="registry-0"
        self.files={}

    def private_read(self,path):
        if path==ds.REGISTRY_PATH:
            return json.dumps(self.registry).encode("utf-8"),self.registry_sha
        value=self.files.get(path)
        if value is None:
            return None,None
        return value,hashlib.sha256(value).hexdigest()

    def private_write(self,path,content,expected_sha=None,message=""):
        if path==ds.REGISTRY_PATH:
            if expected_sha!=self.registry_sha:
                raise ds.DocumentConflictError("conflict")
            self.registry=json.loads(bytes(content).decode("utf-8"))
            self.registry_sha="registry-1"
            return self.registry_sha
        if expected_sha is None and path in self.files:
            raise ds.DocumentConflictError("exists")
        self.files[path]=bytes(content)
        return hashlib.sha256(bytes(content)).hexdigest()

    def _run_access(self,rm=None):
        fake_pdf=b"%PDF-1.4\nreceipt\n%%EOF"
        with patch.object(ds,"private_read",self.private_read), \
             patch.object(ds,"private_write",self.private_write), \
             patch.object(ds,"generate_school_document_receipt_pdf",return_value=fake_pdf):
            return ds.register_first_school_document_access(
                student_rm_pg=rm or self.student_rm,
                student_name="Elev Test",
                document_id=self.source_id,
            )

    def test_read_registered_document_by_student_key_does_not_rehash_key(self):
        content=b"%PDF-1.4\ninbox\n%%EOF"
        self.registry["documents"][0]["direction"]="PARINTE_SCOALA"
        self.registry["documents"][0]["stored_path"]="documente_scolare/2026-2027/x/inbox.pdf"
        self.registry["documents"][0]["sha256"]=hashlib.sha256(content).hexdigest()
        self.files[self.registry["documents"][0]["stored_path"]]=content
        with patch.object(ds,"private_read",self.private_read):
            record,loaded=ds.read_registered_document_by_student_key(
                self.student_key,self.source_id
            )
        self.assertEqual(record["id"],self.source_id)
        self.assertEqual(loaded,content)

    def test_read_registered_document_by_student_key_rejects_other_student(self):
        content=b"%PDF-1.4\ninbox\n%%EOF"
        self.registry["documents"][0]["stored_path"]="documente_scolare/2026-2027/x/inbox.pdf"
        self.registry["documents"][0]["sha256"]=hashlib.sha256(content).hexdigest()
        self.files[self.registry["documents"][0]["stored_path"]]=content
        other_key=ds.normalize_student_key("RM-OTHER")
        with patch.object(ds,"private_read",self.private_read):
            with self.assertRaises(ds.DocumentStorageError):
                ds.read_registered_document_by_student_key(other_key,self.source_id)

    def test_first_access_marks_source_and_creates_one_confirmation(self):
        result=self._run_access()
        self.assertTrue(result["created"])
        source=[x for x in self.registry["documents"] if x["id"]==self.source_id][0]
        confirmations=[x for x in self.registry["documents"] if x.get("category")=="CONFIRMARE_PRIMIRE"]
        self.assertEqual(source["status"],"CITIT")
        self.assertIsNotNone(source["first_accessed_at_utc"])
        self.assertEqual(len(confirmations),1)
        self.assertEqual(source["confirmation_document_id"],confirmations[0]["id"])
        self.assertEqual(confirmations[0]["source_document_id"],self.source_id)

    def test_second_access_is_idempotent_and_does_not_duplicate_receipt(self):
        first=self._run_access()
        second=self._run_access()
        confirmations=[x for x in self.registry["documents"] if x.get("category")=="CONFIRMARE_PRIMIRE"]
        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(len(confirmations),1)
        self.assertEqual(
            first["confirmation_document"]["id"],
            second["confirmation_document"]["id"],
        )

    def test_registry_conflict_retries_without_duplicate_or_different_receipt(self):
        fake_pdf=b"%PDF-1.4\nreceipt\n%%EOF"
        writes={"registry":0}

        def conflict_once(path,content,expected_sha=None,message=""):
            if path==ds.REGISTRY_PATH:
                writes["registry"]+=1
                if writes["registry"]==1:
                    self.registry_sha="registry-concurrent"
                    raise ds.DocumentConflictError("simulated concurrent update")
            return self.private_write(path,content,expected_sha,message)

        with patch.object(ds,"private_read",self.private_read), \
             patch.object(ds,"private_write",conflict_once), \
             patch.object(ds,"generate_school_document_receipt_pdf",return_value=fake_pdf):
            result=ds.register_first_school_document_access(
                student_rm_pg=self.student_rm,
                student_name="Elev Test",
                document_id=self.source_id,
            )

        confirmations=[x for x in self.registry["documents"] if x.get("category")=="CONFIRMARE_PRIMIRE"]
        self.assertTrue(result["created"])
        self.assertEqual(writes["registry"],2)
        self.assertEqual(len(confirmations),1)
        self.assertEqual(len(self.files),1)
        self.assertEqual(confirmations[0]["source_document_id"],self.source_id)

    def test_access_is_rejected_for_parent_to_school_document(self):
        self.registry["documents"][0]["direction"]="PARINTE_SCOALA"
        with self.assertRaises(ds.DocumentStorageError):
            self._run_access()
        self.assertEqual(len(self.registry["documents"]),1)
        self.assertIsNone(self.registry["documents"][0]["first_accessed_at_utc"])
        self.assertEqual(self.files,{})

    def test_accessed_source_without_confirmation_fails_closed(self):
        self.registry["documents"][0]["status"]="CITIT"
        self.registry["documents"][0]["first_accessed_at_utc"]="2026-10-06T10:05:00+00:00"
        with self.assertRaises(ds.DocumentConflictError):
            self._run_access()
        self.assertEqual(len(self.registry["documents"]),1)
        self.assertEqual(
            self.registry["documents"][0]["first_accessed_at_utc"],
            "2026-10-06T10:05:00+00:00",
        )
        self.assertEqual(self.files,{})

    def test_access_is_rejected_for_another_authenticated_student(self):
        with self.assertRaises(ds.DocumentStorageError):
            self._run_access("RM-OTHER")
        self.assertEqual(len(self.registry["documents"]),1)
        self.assertIsNone(self.registry["documents"][0]["first_accessed_at_utc"])
        self.assertEqual(self.files,{})


class ParentExcuseLimitTests(unittest.TestCase):
    """Numai date fictive. Niciun acces la depozitul privat."""

    def setUp(self):
        self.student = "TEST-A"
        self.year = "2026-2027"
        self.day = dt.date(2026, 9, 15)
        self.registry = {"schema_version": 1, "requests": []}
        self.load = self.enterContext(patch.object(
            ds, "load_parent_excuse_registry", return_value=(self.registry, "versiune")
        ))
        self.save = self.enterContext(patch.object(ds, "save_parent_excuse_registry"))

    def submit(self, hours, *, day=None, parent="A", student=None, year=None):
        return ds.register_transmitted_parent_excuse(
            student_rm_pg=student or self.student, school_year=year or self.year,
            absence_date=day or self.day, hours=hours, parent_name=parent,
            document_id=f"doc-{len(self.registry['requests'])}",
        )

    def test_limit_is_cumulative_across_parents_and_checked_on_saved_version(self):
        self.submit(4)
        self.load.assert_called_once_with()
        self.save.assert_called_once_with(self.registry, "versiune")
        self.assertEqual(ds.parent_excuse_usage(self.student, self.year, self.day)["daily_remaining_hours"], 3)
        with self.assertRaises(ValueError):
            self.submit(4, parent="B")
        self.submit(3, day=self.day.isoformat(), parent="B")
        with self.assertRaises(ValueError):
            self.submit(1)
        self.assertEqual(self.save.call_count, 2)
        self.assertEqual(len(self.registry["requests"]), 2)

    def test_separate_students_dates_and_years(self):
        self.submit(7)
        self.submit(7, student="TEST-B")
        self.submit(7, year="2025-2026")
        self.submit(7, day=self.day + dt.timedelta(days=1))
        usage = ds.parent_excuse_usage(self.student, self.year, self.day)
        self.assertEqual((usage["used_hours"], usage["daily_remaining_hours"]), (14, 0))

    def test_annual_cap_still_applies(self):
        for offset in range(5):
            self.submit(7, day=self.day - dt.timedelta(days=offset + 1))
        with self.assertRaises(ValueError):
            self.submit(6)
        self.submit(5)
        with self.assertRaises(ValueError):
            self.submit(1)
        self.assertEqual(ds.parent_excuse_usage(self.student, self.year)["remaining_hours"], 0)

    def test_cancellation_keeps_history_and_frees_both_limits(self):
        original = self.submit(7)
        original["hours"] = 12  # înregistrare istorică peste limita nouă
        self.assertEqual(ds.parent_excuse_usage(self.student, self.year, self.day)["daily_remaining_hours"], 0)
        original["status"] = "ANULAT"
        self.assertEqual(ds.parent_excuse_usage(self.student, self.year)["remaining_hours"], 40)
        self.submit(7)
        self.assertEqual(ds.get_parent_excuse_for_document(self.student, "doc-0")["status"], "ANULAT")
        self.assertEqual(ds.parent_excuse_usage(self.student, self.year)["used_hours"], 7)

    def test_invalid_values_rejected_before_save_or_pdf(self):
        for value in (8, 24, 0, -1, True, 1.5, "2.5", None):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.submit(value)
                with self.assertRaises(ValueError):
                    generate_parent_excuse_pdf(
                        parent_name="A", parent_role="Părinte", student_name="Test",
                        student_address="", nr_matr=self.student, absence_date=self.day, hours=value,
                    )
        with self.assertRaises(ValueError):
            self.submit(1, day="dată invalidă")
        self.save.assert_not_called()

    def test_corrupt_record_and_concurrent_write_fail_closed(self):
        row = self.submit(3)
        row["hours"] = -1
        with self.assertRaises(ds.DocumentStorageError):
            self.submit(1)
        self.assertEqual(self.save.call_count, 1)
        row["hours"] = 3
        self.save.side_effect = ds.DocumentConflictError("conflict")
        with self.assertRaises(ds.DocumentConflictError):
            self.submit(4)
        self.assertEqual(self.save.call_count, 2)


if __name__=="__main__":
    unittest.main()
