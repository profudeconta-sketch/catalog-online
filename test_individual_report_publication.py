"""Publicare, izolare pe elev, confirmare şi tranzacţii – numai date fictive."""
import copy
import hashlib
import json
from datetime import datetime
from io import BytesIO
from pathlib import Path
import unittest
from unittest.mock import patch

from pypdf import PdfReader

from test_diriginte_report import synthetic, NOW
from document_storage import REGISTRY_PATH, DocumentConflictError, DocumentStorageError, normalize_student_key
from notification_storage import NOTIFICATION_REGISTRY_PATH, RECIPIENT_TEACHER
from diriginte_report import BUCHAREST
from diriginte_report_pdf import generate_diriginte_pdf
from diriginte_report_storage import SOURCE_PATHS, archive_path, interval_2_revision_path, read_archived_report, _pack, _unpack, _digest, _canonical
from individual_report_publication import (plan_publication, publish_due_report, publication_status,
                                            open_individual_report, REPORT_TYPE, RECEIPT_EVENT, manifest_path, plan_unopened_presentation_revision)


class FakeGit:
    """Snapshot-uri private simulate; CAS și mutații strict atomice."""
    def __init__(self, initial):
        self.revision="a"*40
        self.snapshots={self.revision:dict(initial)}
        self.writes=0
        self.conflict_once=False
    def head(self):return self.revision
    def read(self,path,revision,optional=False):
        data=self.snapshots[revision].get(path)
        if data is None and not optional:raise DocumentStorageError("missing")
        return (None,None) if data is None else (data,_digest(data))
    def publish(self,expected,files,*,new_paths,message):
        if self.conflict_once:
            self.conflict_once=False
            raise DocumentConflictError("simulated conflict")
        if expected!=self.revision or any(p in self.snapshots[expected] for p in new_paths):
            raise DocumentConflictError("conflict")
        next=copy.copy(self.snapshots[expected]);next.update(files)
        self.writes+=1
        self.revision=f"{self.writes:040x}"
        self.snapshots[self.revision]=next
        return self.revision


def fake():
    wb,profiles,conduct,excuses=synthetic()
    stream=BytesIO();wb.save(stream);wb.close()
    sources=dict(zip(SOURCE_PATHS,[stream.getvalue()]+[json.dumps(x).encode() for x in (profiles,conduct,excuses)]))
    sources[REGISTRY_PATH]=b'{"schema_version":1,"documents":[]}'
    sources[NOTIFICATION_REGISTRY_PATH]=b'{"schema_version":1,"events":[]}'
    return FakeGit(sources)


class IndividualReportTests(unittest.TestCase):
    def test_due_atomic_private_individual_publication_and_repeat(self):
        client=fake()
        initial=client.head()
        client.conflict_once=True
        result=publish_due_report("fake",now=NOW,client=client)
        self.assertEqual(result["status"],"PUBLISHED")
        self.assertEqual(result["count"],6)
        self.assertEqual(client.writes,1)
        status=publication_status("fake",2,client=client)
        self.assertEqual(len(status["documents"]),6)
        self.assertEqual(len({d["student_key"] for d in status["documents"]}),6)
        self.assertTrue(all(d["document_type"]==REPORT_TYPE and not d["first_accessed_at_utc"] for d in status["documents"]))
        class_report,_=_unpack(client.read(archive_path(2),client.head())[0],2)
        self.assertEqual(class_report["totals"]["students"],6)
        allowed=set(SOURCE_PATHS)
        self.assertTrue(all(client.read(p,client.head())[0]==client.read(p,initial)[0] for p in allowed))
        for d in status["documents"]:
            raw,_=client.read(d["stored_path"],client.head())
            self.assertEqual(d["sha256"],_digest(raw))
            text=" ".join(page.extract_text() for page in PdfReader(BytesIO(raw)).pages).replace("\n"," ")
            n=next(n for n in range(1,7) if normalize_student_key(f"TEST/{n}")==d["student_key"])
            self.assertIn(f"Elev Test {n}",text)
            self.assertTrue(all(f"Elev Test {i}" not in text for i in range(1,8) if i!=n))
            self.assertTrue(all(x in text for x in ("INFORMARE OFICIALĂ INDIVIDUALĂ","Purtare și frecvență","contractului educațional")))
            self.assertNotIn("TEST/",text)
            self.assertNotIn("Discipline sub reperul orientativ al numărului de note",text)
        notif=json.loads(client.read(NOTIFICATION_REGISTRY_PATH,client.head())[0])
        self.assertEqual(len(notif["events"]),6)
        self.assertEqual(publish_due_report("fake",now=NOW,client=client)["status"],"ALREADY_PUBLISHED")
        self.assertEqual(client.writes,1)

    def test_not_due_waiting_conduct_and_confidentiality_fail_closed(self):
        client=fake()
        before=client.head()
        self.assertEqual(publish_due_report("fake",now=datetime(2026,12,21,12,tzinfo=BUCHAREST),client=client)["status"],"NOT_DUE")
        data=json.loads(client.snapshots[before][SOURCE_PATHS[2]])
        data["grades"].pop(0)
        client.snapshots[before][SOURCE_PATHS[2]]=json.dumps(data).encode()
        self.assertEqual(publish_due_report("fake",now=NOW,client=client)["status"],"WAITING_CONDUCT")
        self.assertEqual(client.writes,0)

    def test_receipt_atomic_owner_only_teacher_preview_and_immutable_first_time(self):
        client=fake()
        publish_due_report("fake",now=NOW,client=client)
        item=next(d for d in publication_status("fake",2,client=client)["documents"] if d["student_key"]==normalize_student_key("TEST/1"))
        with self.assertRaises(DocumentStorageError):
            open_individual_report("fake",student_rm_pg="TEST/2",student_name="Elev Test 2",document_id=item["id"],parent_authenticated=True,client=client,now=NOW)
        with self.assertRaises(DocumentStorageError):
            open_individual_report("fake",student_rm_pg="TEST/1",student_name="Elev Test 1",document_id=item["id"],parent_authenticated=False,client=client,now=NOW)
        self.assertEqual(client.writes,1)
        client.conflict_once=True
        meta,pdf,created=open_individual_report("fake",student_rm_pg="TEST/1",student_name="Elev Test 1",document_id=item["id"],parent_authenticated=True,client=client,now=NOW)
        self.assertTrue(created)
        self.assertEqual(meta["sha256"],_digest(pdf))
        self.assertEqual(client.writes,2)
        first=meta["first_accessed_at_utc"]
        events=json.loads(client.read(NOTIFICATION_REGISTRY_PATH,client.head())[0])["events"]
        teacher=[e for e in events if e["recipient"]==RECIPIENT_TEACHER]
        self.assertEqual(len(teacher),1)
        self.assertEqual(teacher[0]["event_type"],RECEIPT_EVENT)
        self.assertEqual(teacher[0]["source_id"],meta["confirmation_document_id"])
        rec=next(d for d in json.loads(client.read(REGISTRY_PATH,client.head())[0])["documents"] if d["id"]==teacher[0]["source_id"])
        rtext=" ".join(p.extract_text() for p in PdfReader(BytesIO(client.read(rec["stored_path"],client.head())[0])).pages).replace("\n"," ")
        self.assertIn("nu citirea integrală",rtext)
        self.assertIn(item["sha256"],rtext.replace(" ",""))
        new,_,created=open_individual_report("fake",student_rm_pg="TEST/1",student_name="Elev Test 1",document_id=item["id"],parent_authenticated=True,client=client,now=NOW)
        self.assertFalse(created)
        self.assertEqual(new["first_accessed_at_utc"],first)
        self.assertEqual(client.writes,2)
        self.assertEqual(sum(bool(x["first_accessed_at_utc"]) for x in publication_status("fake",2,client=client)["documents"]),1)

    def test_existing_archived_snapshot_is_used_not_new_grades(self):
        client=fake()
        # Prepare class archive without publishing individuals.
        plan=plan_publication(client,client.head(),NOW)
        raw=plan["files"][archive_path(2)]
        base=client.head()
        client.publish(base,{archive_path(2):raw},new_paths={archive_path(2)},message="archive")
        archived,_=_unpack(raw,2)
        client.snapshots[client.head()][SOURCE_PATHS[0]]=b"later-invalid"
        result=publish_due_report("fake",now=NOW,client=client)
        self.assertEqual(result["status"],"PUBLISHED")
        m=publication_status("fake",2,client=client)["manifest"]
        self.assertEqual(m["source_commit"],archived["source_commit"])
        self.assertEqual(m["report_hash"],_digest(_canonical(archived)))
        self.assertEqual(client.read(archive_path(2),client.head())[0],raw)

    def test_corrupted_pdf_no_receipt(self):
        client=fake();publish_due_report("fake",now=NOW,client=client)
        d=next(x for x in publication_status("fake",2,client=client)["documents"] if x["student_key"]==normalize_student_key("TEST/1"))
        client.snapshots[client.head()][d["stored_path"]]=b"%PDF-corrupt"
        with self.assertRaises(DocumentStorageError):
            open_individual_report("fake",student_rm_pg="TEST/1",student_name="Elev Test 1",document_id=d["id"],parent_authenticated=True,client=client)
        self.assertEqual(client.writes,1)

    def test_unopened_revision_preserves_data_and_refuses_confirmed_access(self):
        client=fake()
        original_plan=plan_publication(client,client.head(),NOW)
        raw=original_plan["files"][archive_path(2)]
        original,_=_unpack(raw,2)
        rev2=dict(original,revision=2,revised_at=NOW.isoformat(),supersedes_report_sha256=_digest(_canonical(original)))
        rev3=dict(rev2,revision=3,parent_notice_version=1,supersedes_report_sha256=_digest(_canonical(rev2)))
        archives={archive_path(2):raw,interval_2_revision_path(2):_pack(rev2,generate_diriginte_pdf(rev2,archived=True)),interval_2_revision_path(3):_pack(rev3,generate_diriginte_pdf(rev3,archived=True))}
        client.publish(client.head(),archives,new_paths=set(archives),message="archives")
        publish_due_report("fake",now=NOW,client=client)
        base=client.head(); old=publication_status("fake",2,client=client)
        plan=plan_unopened_presentation_revision(client,base,NOW)
        self.assertEqual(plan["count"],6)
        self.assertNotIn(NOTIFICATION_REGISTRY_PATH,plan["files"])
        client.publish(base,plan["files"],new_paths=plan["new_paths"],message="rev04")
        new=publication_status("fake",2,client=client)
        self.assertEqual({d["id"] for d in old["documents"]},{d["id"] for d in new["documents"]})
        for d in old["documents"]:
            self.assertEqual(client.read(d["stored_path"],client.head())[0],client.read(d["stored_path"],base)[0])
        for d in new["documents"]:
            body=" ".join(p.extract_text() for p in PdfReader(BytesIO(client.read(d["stored_path"],client.head())[0])).pages)
            self.assertNotIn("Discipline sub reperul orientativ",body)
        rev4,pdf=read_archived_report(2,reader=lambda p:client.read(p,client.head(),optional=True))
        self.assertEqual(rev4["revision"],4)
        self.assertEqual(rev4["sections"],rev3["sections"])
        self.assertNotIn("Atenționare · note sub reperul anual"," ".join(p.extract_text() for p in PdfReader(BytesIO(pdf)).pages))
        # Un raport deja accesat nu poate fi înlocuit sub același ID.
        client.revision=base
        d=next(x for x in old["documents"] if x["student_key"]==normalize_student_key("TEST/1"))
        open_individual_report("fake",student_rm_pg="TEST/1",student_name="Elev Test 1",document_id=d["id"],parent_authenticated=True,client=client,now=NOW)
        with self.assertRaises(DocumentStorageError):
            plan_unopened_presentation_revision(client,client.head(),NOW)

    def test_workflow_private_no_secret_new_token_and_scope(self):
        template=Path("private_report_workflow_template.yml").read_text()
        self.assertIn("contents: write",template)
        self.assertIn("github.token",template)
        self.assertIn("PUBLIC_APPROVED_SHA",template)
        self.assertIn("persist-credentials: false",template)
        parent=Path("app_parinti.py").read_text()
        self.assertIn("parent_authenticated=bool(pin_correct and not teacher_mode)",parent)
        self.assertIn('role_key = "teacher" if teacher_mode else "parent"',parent)
        self.assertIn("individual_report and not teacher_mode",parent)


if __name__=="__main__":unittest.main()
