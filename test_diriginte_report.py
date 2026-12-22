"""Raport diriginte: teste sintetice, fără date reale și fără acces GitHub."""
import base64
from datetime import datetime
import hashlib
from io import BytesIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch

import openpyxl
from pypdf import PdfReader

import diriginte_report as dr
import diriginte_report_storage as storage
from diriginte_report_pdf import generate_diriginte_pdf
from document_storage import DocumentConflictError, normalize_student_key


NOW = datetime(2026,12,22,12,0,tzinfo=dr.BUCHAREST)
SHA = "a"*40


def synthetic():
    wb=openpyxl.Workbook()
    wb.remove(wb.active)
    profiles=[]
    for sheet in dr.SHEETS:
        wb.create_sheet(sheet)
    for i in range(1,8):
        name=f"Elev Test {i}"
        key=f"TEST/{i}"
        profiles.append(dict(nume_complet=name,matricol=key,rand_excel=str(i),status_scolar="ACTIV",
                             bursa_venit=i==1,orfan=i==2,plasament=i==3,bursa_medicala=i==4,ces=i==5))
        for sheet in dr.SHEETS:
            ws=wb[sheet]
            for col,value in ((2,name),(3,i),(4,key)):
                ws.cell(8+i,col,value)
        for sheet,layout in dr.LAYOUT:
            for n,col in layout:
                if n == dr.TIC:
                    continue
                ws=wb[sheet]
                for index,g in enumerate([i+3]*4):
                    ws.cell(8+i,col+index*2,g)
                    ws.cell(8+i,col+index*2+1,"10.12")
    # Elev 1: media anuală 4 la matematică și 4,50 la fizică (aprox. 5).
    ws=wb[dr.SHEETS[0]]
    ws.cell(9,220,4); ws.cell(9,222,5); ws.cell(9,224,4); ws.cell(9,226,5)
    for k in range(12):
        ws.cell(9,167+21+k,"12.12")
    for k in range(6):
        ws.cell(9,220+21+k,"15.11")
    for k in range(2):
        ws.cell(9,8+22+k,"15.11")
    # 12 nemotivate în decembrie, 20 anual. Alte absențe motivate.
    ws.cell(9,8+21,"11.12m")
    # Elev 2: 10 în decembrie (orfan). Pragul 20% se aplică unei discipline fără note.
    for k in range(4):
        ws.cell(10,273+k*2).value=None; ws.cell(10,273+k*2+1).value=None
    for k in range(10):
        ws.cell(10,273+21+k,"10.12")
    # Elev 3: 9 decembrie, 1 noiembrie, 2 motivate - în afara pragului lunar.
    for k in range(9):
        ws.cell(11,326+21+k,"10.12")
    ws.cell(11,326+30,"20.11"); ws.cell(11,326+31,"10.12m"); ws.cell(11,326+32,"10.12m")
    # Elev 5: numai CES, 10 nemotivate, fără bursă socială înregistrată.
    for k in range(10):
        ws.cell(13,379+21+k,"10.12")
    # Elev 7 retras - exclus din toate totalurile.
    profiles[-1]["status_scolar"]="RETRAS"
    ws.cell(15,8+21,"10.12")
    conduct={"schema_version":1,"school_year":dr.YEAR,"grades":[
        dict(student_key=d["matricol"],interval_number=i,grade=8 if d==profiles[0] else 10,
             awarded_on=dr.INTERVALS[i-1].end_date.isoformat()) for d in profiles for i in (1,2)]}
    requests=[]
    for idx,(student,parent,hours,status) in enumerate([(1,"Test Mama",4,"TRANSMIS"),(1,"Test Tata",3,"TRANSMIS"),
          (1,"Test Mama",20,"ANULAT"),(2,"Test Mama 2",7,"TRANSMIS")]):
        requests.append(dict(id=str(idx),student_key=normalize_student_key(f"TEST/{student}"),school_year=dr.YEAR,
             hours=hours,status=status,parent_name=parent,absence_date="2026-12-10",transmitted_at_utc="2026-12-11T08:00:00+00:00"))
    return wb,profiles,conduct,dict(schema_version=1,requests=requests)


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.wb,self.profiles,self.conduct,self.excuses=synthetic()
        self.addCleanup(self.wb.close)

    def report(self,now=NOW):
        return dr.build_report(self.wb,self.profiles,self.conduct,self.excuses,captured=now,
                               interval_number=dr.current_interval(now.date()).number,source_commit=SHA)

    def test_all_indicators_match_and_active_population(self):
        r=self.report()
        self.assertTrue(r["final_ready"])
        self.assertEqual(r["totals"]["students"],6)
        self.assertEqual(r["totals"]["excluded"],1)
        self.assertEqual(r["totals"]["total"],53)
        self.assertEqual(r["totals"]["motivated"],3)
        self.assertEqual(r["totals"]["unmotivated"],50)
        self.assertEqual(len(r["sections"]),13)
        top=r["sections"]["top_medii"]["rows"]; bottom=r["sections"]["ultime_medii"]["rows"]
        self.assertEqual(top[0][1],"Elev Test 6")
        self.assertEqual(bottom[0][1],"Elev Test 1")
        self.assertTrue(all(len(r["sections"][key]["rows"])<=5 for key in ("top_medii","ultime_medii","frecventa","absente","nemotivate","discipline","parinti")))
        least=r["sections"]["frecventa"]["rows"]
        self.assertEqual(least[0][2],0)
        self.assertEqual(r["sections"]["absente"]["rows"][0], [1,"Elev Test 1",21,1,20])
        self.assertEqual(r["sections"]["nemotivate"]["rows"][0][4],20)
        self.assertEqual(r["sections"]["discipline"]["rows"][0][2],12)

    def test_simulations_are_distinct_and_tick_exact_thresholds(self):
        r=self.report()["sections"]
        rows=r["corigenti"]["rows"]
        self.assertIn("Matematică",[r[1] for r in rows if r[0]=="Elev Test 1"])
        self.assertNotIn("Fizică",[r[1] for r in rows if r[0]=="Elev Test 1"]) # 4,50 rounds to 5.
        unclassified=r["neclasificati"]["rows"]
        self.assertEqual(len(unclassified),1)
        self.assertEqual(unclassified[0][1:6],["Chimie",0,4,10,10])
        self.assertTrue(all("TIC" not in str(row) for row in unclassified+r["repere"]["rows"]))
        conduct={row[0]:row for row in r["purtare"]["rows"]}
        self.assertEqual(conduct["Elev Test 1"][-1],8) # two subject thresholds vs 1 total step
        self.assertEqual(conduct["Elev Test 2"][-1],9) # threshold with no grades
        self.assertEqual([x[0] for x in r["burse"]["rows"]],["Elev Test 1","Elev Test 2"])
        self.assertEqual(r["burse"]["rows"][0][-1],12)
        self.assertEqual(r["burse"]["rows"][1][-1],10)
        self.assertIn("Decembrie 2026",r["burse"]["title"])
        self.assertEqual(r["parinti"]["rows"][0][3:],[2,7,33])
        self.assertIn("Test Tata",r["parinti"]["rows"][0][2])

    def test_interval_two_scope_and_one_grade_annotation(self):
        # Două discipline cu o singură notă, una sub 5.
        for col in (167,220):
            for idx in range(1,4):
                self.wb[dr.SHEETS[0]].cell(9,col+2*idx).value=None
                self.wb[dr.SHEETS[0]].cell(9,col+2*idx+1).value=None
        # M5 și M6 nu se iau în calcul în intervalul II, chiar dacă ar avea
        # note; absențele eventual consemnate rămân în totalul integral.
        for col in (220,273):
            for i in range(4):
                self.wb[dr.SHEETS[1]].cell(9,col+2*i,1)
                self.wb[dr.SHEETS[1]].cell(9,col+2*i+1,"10.12")
        self.wb[dr.SHEETS[1]].cell(9,220+21,"11.12")
        r=self.report()
        self.assertEqual(r["excluded_subjects"],list(dr.INTERVAL_2_EXCLUDED))
        self.assertEqual(r["excluded_recorded_absences"],1)
        self.assertEqual(r["totals"]["total"],54)
        for key in ("corigenti","neclasificati","repere","discipline"):
            for row in r["sections"][key]["rows"]:
                self.assertNotIn("M5",str(row))
                self.assertNotIn("M6",str(row))
                self.assertNotIn("TIC",str(row))
        self.assertIn("o singură notă",str(r["sections"]["corigenti"]["rows"]))
        self.assertIn("o singură notă",str(r["sections"]["repere"]["rows"]))
        pdf=generate_diriginte_pdf(r,archived=True)
        body=" ".join(page.extract_text() for page in PdfReader(BytesIO(pdf)).pages)
        self.assertIn("o singură notă"," ".join(body.split()))
        self.assertNotIn("Atenționare · note sub reperul anual", " ".join(body.split()))
        self.assertIn("M5 și M6",body)
        future=self.report(datetime(2027,1,12,12,tzinfo=dr.BUCHAREST))
        self.assertEqual(future["excluded_subjects"],[])
        self.assertIn("M5",str(future["sections"]["corigenti"]["rows"]))
        self.assertIn("M6",str(future["sections"]["corigenti"]["rows"]))
        self.assertEqual(future["totals"]["total"],54)

    def test_official_notice_in_final_and_preview(self):
        r=self.report()
        final=PdfReader(BytesIO(generate_diriginte_pdf(r,archived=True)))
        last=final.pages[-1].extract_text().replace("\n"," ")
        for phrase in ("Informare oficială adresată părinților și reprezentanților legali",
                       "transmiterea oficială spre luare la cunoștință",
                       "cel puțin lunar", "nu exonerează", "contractul educațional",
                       "nu înlocuiește comunicările individuale obligatorii",
                       "propriul copil", "art. 157"):
            self.assertIn(phrase,last)
        preview=PdfReader(BytesIO(generate_diriginte_pdf(r))).pages[-1].extract_text().replace("\n"," ")
        self.assertIn("nu constituie o informare oficială transmisă",preview)
        self.assertNotIn("Prezentul document reprezintă informarea oficială",preview)

    def test_revision_three_requires_exact_same_report_data(self):
        original=self.report()
        original["source_sha256"]={"test":"x"}
        revision=dict(original,revision=2,revised_at=NOW.isoformat(),
                      supersedes_report_sha256=storage._digest(storage._canonical(original)))
        notice=dict(revision,revision=3,parent_notice_version=1,revised_at=NOW.isoformat(),
                    supersedes_report_sha256=storage._digest(storage._canonical(revision)))
        def pack(r):
            return storage._pack(r,generate_diriginte_pdf(r,archived=True))
        raw1,raw2,raw3=map(pack,(original,revision,notice))
        files={storage.archive_path(2):(raw1,"original"),
               storage.interval_2_revision_path(2):(raw2,"revision2"),
               storage.interval_2_revision_path(3):(raw3,"revision3")}
        with patch.object(storage,"private_read",side_effect=lambda path:files.get(path,(None,None))):
            self.assertEqual(storage.read_archived_report(2),storage._unpack(raw3,2))
            altered=dict(notice,totals=dict(notice["totals"],total=999))
            files[storage.interval_2_revision_path(3)]=(pack(altered),"bad")
            with self.assertRaises(dr.ReportError):
                storage.read_archived_report(2)
            files[storage.interval_2_revision_path(3)]=(raw3,"revision3")
            del files[storage.interval_2_revision_path(2)]
            with self.assertRaises(dr.ReportError):
                storage.read_archived_report(2)
        self.assertEqual(files[storage.archive_path(2)][0],raw1)

    def test_revision_preferred_only_if_original_matches(self):
        original=self.report()
        original["source_sha256"]={"test":"x"}
        original_pdf=generate_diriginte_pdf(original,archived=True)
        original_raw=storage._pack(original,original_pdf)
        revision=dict(original,revision=2,revised_at=NOW.isoformat(),
                      supersedes_report_sha256=storage._digest(storage._canonical(original)))
        revision_pdf=generate_diriginte_pdf(revision,archived=True)
        revised_raw=storage._pack(revision,revision_pdf)
        files={storage.archive_path(2):(original_raw,"original"),
               storage.interval_2_revision_path():(revised_raw,"revised")}
        with patch.object(storage,"private_read",side_effect=lambda path:files.get(path,(None,None))):
            self.assertEqual(storage.read_archived_report(2),(revision,revision_pdf))
            self.assertEqual(files[storage.archive_path(2)][0],original_raw)
            bad=dict(revision,supersedes_report_sha256="b"*64)
            files[storage.interval_2_revision_path()]=(storage._pack(bad,revision_pdf),"bad")
            with self.assertRaises(dr.ReportError):
                storage.read_archived_report(2)
            del files[storage.interval_2_revision_path()]
            self.assertEqual(storage.read_archived_report(2),(original,original_pdf))

    def test_final_requires_last_day_and_each_conduct_grade(self):
        self.conduct["grades"].pop(0)
        r=self.report()
        self.assertFalse(r["final_ready"])
        self.assertEqual(r["missing_conduct"],1)
        with self.assertRaises(ValueError):
            generate_diriginte_pdf(r,archived=True)
        self.assertEqual(dr.current_interval(datetime(2027,1,5).date()).number,2)
        self.assertEqual(dr.current_interval(datetime(2027,1,12).date()).number,3)

    def test_fails_closed_for_wrong_identity_or_invalid_absence_date(self):
        self.wb[dr.SHEETS[1]].cell(9,4,"wrong")
        with self.assertRaises(dr.ReportError):
            self.report()
        self.wb[dr.SHEETS[1]].cell(9,4,"TEST/1")
        self.wb[dr.SHEETS[0]].cell(9,29,"31.02")
        with self.assertRaises(dr.ReportError):
            self.report()

    def test_late_archive_keeps_interval_final_month_for_scholarships(self):
        r=self.report(datetime(2027,1,2,12,tzinfo=dr.BUCHAREST))
        self.assertTrue(r["final_ready"])
        self.assertEqual(r["interval"],2)
        self.assertEqual(r["month"].lower(),"decembrie 2026")
        self.assertTrue(r["sections"]["burse"]["rows"])

    def test_pdf_contents_and_no_private_fields(self):
        r=self.report()
        pdf=generate_diriginte_pdf(r,archived=True)
        body=" ".join(page.extract_text() for page in PdfReader(BytesIO(pdf)).pages)
        for title in ("Raport de analiză al dirigintelui","cele mai mari medii generale",
                      "cele mai mici medii generale","neclasificabili","diminuare exclusiv din absențe",
                      "Burse sociale","Puncte tari","Puncte slabe","Consecințe posibile","Test Tata","Pagina"):
            self.assertIn(title,body)
        self.assertNotIn("TEST/1",body)
        self.assertNotIn("cnp",json.dumps(r))
        self.assertEqual(r["totals"]["average"],6.50)

    def test_sources_pinned_and_sha_verified_then_archive_once(self):
        buf=BytesIO(); self.wb.save(buf)
        raw_files=dict(zip(storage.SOURCE_PATHS,[buf.getvalue()]+[json.dumps(x).encode() for x in (self.profiles,self.conduct,self.excuses)]))
        paths=[]
        def get(token,suffix):
            if suffix=="git/ref/heads/main":
                return {"object":{"sha":SHA}}
            path,ref=suffix.removeprefix("contents/").split("?ref=")
            self.assertEqual(ref,SHA)
            paths.append(path)
            raw=raw_files[path]
            return dict(content=base64.b64encode(raw).decode(),size=len(raw),
                        sha=hashlib.sha1(f"blob {len(raw)}\0".encode()+raw).hexdigest())
        fake_db={}
        def read(path):
            return fake_db.get(path,(None,None))
        def write(path,content,expected_sha,message):
            self.assertIsNone(expected_sha)
            if path in fake_db:
                raise DocumentConflictError("duplicate")
            fake_db[path]=(content,"blob")
            return "blob"
        with patch.object(storage,"_get_json",side_effect=get),patch.object(storage,"private_read",side_effect=read),patch.object(storage,"private_write",side_effect=write) as writer:
            r=storage.prepare_current_report("fake",now=NOW)
            self.assertEqual(set(paths),set(storage.SOURCE_PATHS))
            self.assertEqual(set(r["source_sha256"]),set(storage.SOURCE_PATHS))
            with self.assertRaises(dr.ReportError):
                storage.archive_current_report("fake",2,{},now=NOW)
            self.assertEqual(writer.call_count,0)
            item,created=storage.archive_current_report("fake",2,r["source_sha256"],now=NOW)
            self.assertTrue(created)
            self.assertEqual(writer.call_count,1)
            again,created=storage.archive_current_report("fake",2,{},now=NOW)
            self.assertFalse(created)
            self.assertEqual(item,again)
            self.assertEqual(writer.call_count,1)
            path=storage.archive_path(2)
            doc=json.loads(fake_db[path][0]); doc["report"]["totals"]["total"]=99
            fake_db[path]=(json.dumps(doc).encode(),"blob")
            with self.assertRaises(dr.ReportError):
                storage.read_archived_report(2)

    def test_first_in_existing_teacher_tab(self):
        source=Path("app_web_catalog.py").read_text()
        start=source.index("if tab6.open:")
        stop=source.index("if tab7.open:",start)
        area=source[start:stop]
        self.assertLess(area.index("render_diriginte_interval_report(get_required_secret"),area.index("generate_pdf_raport(selected_file)"))
        self.assertNotIn("diriginte_report_view",Path("app_parinti.py").read_text())

    def test_streamlit_preview_download_and_archive(self):
        try:
            from streamlit.testing.v1 import AppTest
            import diriginte_report_view as view
        except ModuleNotFoundError as ex:
            if ex.name == "streamlit":
                self.skipTest("Streamlit not installed in local test environment; CI installs requirements.")
            raise
        r=self.report()
        r["source_sha256"]={"test":"x"}
        pdf=generate_diriginte_pdf(r,archived=True)
        with patch.object(view,"datetime") as clock, patch.object(view,"prepare_current_report",return_value=r), \
             patch.object(view,"archive_current_report",return_value=((r,pdf),True)) as archive, \
             patch.object(view,"read_archived_report",return_value=None):
            clock.now.return_value=NOW
            app=AppTest.from_string('from diriginte_report_view import render_diriginte_interval_report\nrender_diriginte_interval_report("fake")',default_timeout=20).run()
            self.assertFalse(app.exception)
            self.assertEqual(app.selectbox(key="diriginte_report_interval").value,2)
            app.button(key="diriginte_prepare_report").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            self.assertTrue(app.get("download_button"))
            app.button(key="diriginte_save_report").click().run()
            self.assertFalse(app.exception)
            self.assertFalse(app.error)
            self.assertTrue(app.session_state[view.STATE_KEY]["archived"])
            archive.assert_called_once_with("fake",2,r["source_sha256"])
            app.selectbox(key="diriginte_report_interval").set_value(1).run()
            self.assertFalse(app.exception)
            self.assertFalse(app.get("download_button"))


if __name__=="__main__":
    unittest.main()
