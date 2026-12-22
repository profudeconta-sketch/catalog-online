"""Publicare automată atomică a informărilor individuale și confirmări de primire."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from io import BytesIO

import openpyxl

from diriginte_report import BUCHAREST, YEAR, INTERVALS, build_report, current_interval
from diriginte_report_pdf import generate_diriginte_pdf
from diriginte_report_storage import SOURCE_PATHS, ROOT, archive_path, interval_2_revision_path, _pack, _canonical, _digest, read_archived_report
from individual_diriginte_pdf import generate_individual_diriginte_pdf
from individual_report_git import PrivateReportGit
from document_storage import (DOCUMENT_ROOT, REGISTRY_PATH, DocumentConflictError,
                              DocumentStorageError, normalize_student_key, validate_upload)
from notification_storage import NOTIFICATION_REGISTRY_PATH, RECIPIENT_PARENT, RECIPIENT_TEACHER, _event_id
from school_document_receipt_pdf import generate_school_document_receipt_pdf

REPORT_TYPE="RAPORT_INDIVIDUAL_DIRIGINTE"
RECEIPT_EVENT="CONFIRMARE_RAPORT_INDIVIDUAL"


def _registry(raw, list_key):
    if raw is None:
        raise DocumentStorageError("Registrul privat necesar publicării lipsește.")
    try:
        value=json.loads(raw)
        items=value[list_key]
        ids=[item["id"] for item in items]
        if value["schema_version"]!=1 or not isinstance(items,list) or len(set(ids))!=len(ids):
            raise ValueError()
    except Exception as ex:
        raise DocumentStorageError("Registrul privat nu a putut fi validat.") from ex
    return value


def _notification_registry(raw):
    # Registrul notificărilor poate să nu existe încă într-o instalare nouă.
    return {"schema_version":1,"events":[]} if raw is None else _registry(raw,"events")


def manifest_path(number):
    if type(number) is not int or number not in {i.number for i in INTERVALS}:
        raise DocumentStorageError("Interval invalid.")
    return f"{ROOT}/interval_{number:02d}_publicare_individuala.json"


def _event(*, recipient,event_type,source_id,student_key,title,message,created_at):
    return dict(id=_event_id(recipient,event_type,"DOCUMENT",source_id,""),schema_version=1,
                recipient=recipient,event_type=event_type,source_type="DOCUMENT",source_id=source_id,
                source_revision="",student_key=student_key,title=title,message=message,
                created_at_utc=created_at,read_at_utc=None)


def _add_event(registry,event):
    existing=[v for v in registry["events"] if v["id"]==event["id"]]
    if existing:
        if len(existing)!=1 or any(existing[0].get(k)!=event.get(k) for k in ("recipient","event_type","source_type","source_id","student_key")):
            raise DocumentStorageError("Notificarea existentă nu corespunde documentului.")
        return
    registry["events"].append(event)


def _manifest(raw, registry, number):
    try:
        m=json.loads(raw)
        docs=m["documents"]
        ids=[d["id"] for d in docs]
        keys=[d["student_key"] for d in docs]
        if (m["schema_version"]!=1 or m["year"]!=YEAR or m["interval"]!=number or not docs
            or m["count"]!=len(docs) or len(set(ids))!=len(ids) or len(set(keys))!=len(keys)):
            raise ValueError()
        records={d["id"]:d for d in registry["documents"]}
        for spec in docs:
            r=records[spec["id"]]
            if (r.get("document_type")!=REPORT_TYPE or r.get("direction")!="SCOALA_PARINTE"
                or r.get("school_year")!=YEAR or r.get("report_interval")!=number
                or r.get("report_source_commit")!=m["source_commit"]
                or r.get("report_hash")!=m["report_hash"]
                or any(r.get(k)!=spec[k] for k in ("student_key","sha256","stored_path"))):
                raise ValueError()
    except Exception as ex:
        raise DocumentStorageError("Publicarea individuală nu poate fi confirmată.") from ex
    return m, [records[i] for i in ids]


def _snapshot(client, base, captured, number, archived):
    source_commit=archived[0]["source_commit"] if archived else base
    at=datetime.fromisoformat(archived[0]["captured_at"]) if archived else captured
    raws=[client.read(path,source_commit)[0] for path in SOURCE_PATHS]
    hashes={path:_digest(raw) for path,raw in zip(SOURCE_PATHS,raws)}
    if archived and archived[0].get("source_sha256")!=hashes:
        raise DocumentStorageError("Sursele istorice ale raportului nu corespund.")
    wb=openpyxl.load_workbook(BytesIO(raws[0]),read_only=False,data_only=False)
    individual=[]
    try:
        r=build_report(wb,*[json.loads(raw) for raw in raws[1:]],captured=at,interval_number=number,
                       source_commit=source_commit,individual_sink=lambda s,subjects,eligible,conduct:individual.append((s,subjects,eligible,conduct)))
    finally:
        wb.close()
    r["source_sha256"]=hashes
    if archived:
        a=archived[0]
        if any(r.get(k)!=a.get(k) for k in ("totals","sections","analysis","cutoff","captured_at","final_ready","missing_conduct")):
            raise DocumentStorageError("Indicatorii individuali nu corespund raportului arhivat.")
        r=a
    return r,individual


def plan_publication(client, base, now):
    """Plan fără scrieri. În ultima zi, numai dacă toate notele la purtare sunt confirmate."""
    if now.tzinfo is None:raise DocumentStorageError("Ora publicării nu este validă.")
    local=now.astimezone(BUCHAREST)
    interval=current_interval(local.date())
    if not interval or local.date()!=interval.end_date:
        return {"status":"NOT_DUE","count":0}
    number=interval.number
    registry_raw,_=client.read(REGISTRY_PATH,base)
    registry=_registry(registry_raw,"documents")
    path=manifest_path(number)
    manifest_raw,_=client.read(path,base,optional=True)
    if manifest_raw is not None:
        manifest,_=_manifest(manifest_raw,registry,number)
        return {"status":"ALREADY_PUBLISHED","count":manifest["count"],"interval":number}
    if any(d.get("document_type")==REPORT_TYPE and d.get("school_year")==YEAR and d.get("report_interval")==number for d in registry["documents"]):
        raise DocumentStorageError("Există rapoarte fără manifest de publicare; operația a fost oprită.")
    archived=read_archived_report(number,reader=lambda p:client.read(p,base,optional=True))
    report,individual=_snapshot(client,base,local,number,archived)
    if not report["final_ready"]:
        return {"status":"WAITING_CONDUCT","count":0,"interval":number,"missing":report["missing_conduct"]}
    if report["cutoff"]!=interval.end_date.isoformat() or len(individual)!=report["totals"]["students"]:
        raise DocumentStorageError("Data sau populația raportului nu corespunde publicării.")
    report_hash=_digest(_canonical(report))
    utc=local.astimezone(timezone.utc).isoformat()
    raw_notif,_=client.read(NOTIFICATION_REGISTRY_PATH,base,optional=True)
    notifications=_notification_registry(raw_notif)
    records={d["id"]:d for d in registry["documents"]}
    files={}
    specs=[]
    for student,subjects,eligible,conduct in individual:
        key=normalize_student_key(student["key"])
        doc_id=hashlib.sha256(f"raport-diriginte|{YEAR}|{number}|{key}".encode()).hexdigest()[:32]
        if doc_id in records:raise DocumentConflictError("Identificator de raport individual deja utilizat.")
        pdf=generate_individual_diriginte_pdf(student,subjects,eligible,conduct,report)
        filename=f"Informare_oficiala_individuala_intervalul_{number:02d}_{interval.end_date.isoformat()}.pdf"
        filename,mime,pdf=validate_upload(filename,"application/pdf",pdf)
        stored=f"{DOCUMENT_ROOT}/{YEAR}/{key}/{doc_id}.pdf"
        if stored in files:raise DocumentStorageError("Raport individual duplicat.")
        record=dict(id=doc_id,schema_version=1,student_key=key,school_year=YEAR,direction="SCOALA_PARINTE",
                    category="SCOALA_CATRE_PARINTE",document_type=REPORT_TYPE,scholarship_type=None,
                    original_filename=filename,stored_path=stored,mime_type=mime,size_bytes=len(pdf),sha256=_digest(pdf),
                    sender_role="DIRIGINTE",recipient_role="PARINTE",created_at_utc=utc,status="NECITIT",first_accessed_at_utc=None,
                    report_interval=number,report_cutoff=report["cutoff"],report_source_commit=report["source_commit"],report_hash=report_hash)
        files[stored]=pdf; registry["documents"].append(record); records[doc_id]=record
        specs.append({k:record[k] for k in ("id","student_key","sha256","stored_path")})
        _add_event(notifications,_event(recipient=RECIPIENT_PARENT,event_type="DOCUMENT_SCOALA",source_id=doc_id,
                  student_key=key,title="Informare oficială de la diriginte",message="Raportul individual al intervalului este disponibil în Portalul Părinților.",created_at=utc))
    manifest=dict(schema_version=1,year=YEAR,interval=number,cutoff=report["cutoff"],published_at_utc=utc,
                  source_commit=report["source_commit"],report_hash=report_hash,count=len(specs),documents=specs)
    files[path]=_canonical(manifest)
    _manifest(files[path],registry,number)
    if not archived:
        files[archive_path(number)]=_pack(report,generate_diriginte_pdf(report,archived=True))
    new_paths=set(files)
    files[REGISTRY_PATH]=_canonical(registry)
    files[NOTIFICATION_REGISTRY_PATH]=_canonical(notifications)
    return dict(status="READY",count=len(specs),interval=number,files=files,new_paths=new_paths,manifest=manifest)


def publish_due_report(token, *, now=None, client=None):
    """Publicare idempotentă, reîncercare la conflict; nicio scriere parțială."""
    client=client or PrivateReportGit(token)
    for _ in range(3):
        base=client.head()
        plan=plan_publication(client,base,now or datetime.now(BUCHAREST))
        if plan["status"]!="READY":return plan
        try:
            sha=client.publish(base,plan["files"],new_paths=plan["new_paths"],message="Publicare rapoarte individuale de interval")
            return dict(status="PUBLISHED",count=plan["count"],interval=plan["interval"],commit=sha)
        except DocumentConflictError:
            continue
    raise DocumentConflictError("Datele s-au schimbat repetat; publicarea nu a fost confirmată.")


def publication_status(token, number, *, client=None):
    client=client or PrivateReportGit(token)
    base=client.head()
    raw,_=client.read(manifest_path(number),base,optional=True)
    if raw is None:return None
    records,_=client.read(REGISTRY_PATH,base)
    manifest,docs=_manifest(raw,_registry(records,"documents"),number)
    return {"manifest":manifest,"documents":docs}


def open_individual_report(token, *, student_rm_pg, student_name, document_id, parent_authenticated, client=None, now=None):
    """Dovadă de primă accesare numai pentru contul părintelui, atomic cu notificarea."""
    if parent_authenticated is not True:
        raise DocumentStorageError("Confirmarea necesită autentificarea părintelui.")
    key=normalize_student_key(student_rm_pg)
    client=client or PrivateReportGit(token)
    for _ in range(3):
        base=client.head()
        raw,_=client.read(REGISTRY_PATH,base)
        registry=_registry(raw,"documents")
        matches=[d for d in registry["documents"] if d["id"]==document_id and d.get("student_key")==key]
        if len(matches)!=1:raise DocumentStorageError("Raportul nu aparține elevului autentificat.")
        src=matches[0]
        if src.get("document_type")!=REPORT_TYPE or src.get("direction")!="SCOALA_PARINTE":
            raise DocumentStorageError("Documentul nu este un raport individual transmis.")
        manifest_raw,_=client.read(manifest_path(src["report_interval"]),base)
        _,docs=_manifest(manifest_raw,registry,src["report_interval"])
        if document_id not in {d["id"] for d in docs}:raise DocumentStorageError("Raportul nu a fost publicat.")
        content,_=client.read(src["stored_path"],base)
        if _digest(content)!=src["sha256"] or not content.startswith(b"%PDF-"):
            raise DocumentStorageError("Integritatea raportului nu a fost confirmată.")
        receipt_id=hashlib.sha256(("confirmare-acces|"+document_id).encode()).hexdigest()[:32]
        receipts=[r for r in registry["documents"] if r.get("source_document_id")==document_id or r["id"]==receipt_id]
        if src.get("first_accessed_at_utc"):
            if len(receipts)!=1 or receipts[0]["id"]!=receipt_id or receipts[0].get("student_key")!=key or src.get("confirmation_document_id")!=receipt_id:
                raise DocumentStorageError("Confirmarea existentă nu corespunde raportului.")
            receipt,_=client.read(receipts[0]["stored_path"],base)
            if _digest(receipt)!=receipts[0]["sha256"]:raise DocumentStorageError("Integritatea confirmării nu a fost verificată.")
            return dict(src),content,False
        if receipts:raise DocumentStorageError("Confirmare inconsistentă; operația a fost oprită.")
        t=now or datetime.now(timezone.utc)
        if t.tzinfo is None:raise DocumentStorageError("Momentul accesării nu a fost confirmat.")
        accessed=t.astimezone(timezone.utc).isoformat()
        receipt=generate_school_document_receipt_pdf(student_name=student_name,source_document_name=src["original_filename"],
                    accessed_at_utc=accessed,source_document_id=document_id,access_only=True,source_sha256=src["sha256"])
        path=f"{DOCUMENT_ROOT}/{YEAR}/{key}/{receipt_id}.pdf"
        rec=dict(id=receipt_id,schema_version=1,student_key=key,school_year=YEAR,direction="SISTEM",category="CONFIRMARE_PRIMIRE",
                 document_type="CONFIRMARE_ACCES_DOCUMENT",scholarship_type=None,original_filename=f"Confirmare_primire_raport_interval_{src['report_interval']:02d}.pdf",
                 stored_path=path,mime_type="application/pdf",size_bytes=len(receipt),sha256=_digest(receipt),sender_role="SISTEM",recipient_role="SCOALA",
                 created_at_utc=accessed,status="GENERAT",first_accessed_at_utc=None,source_document_id=document_id,source_document_sha256=src["sha256"],
                 report_interval=src["report_interval"])
        src.update(status="CITIT",first_accessed_at_utc=accessed,confirmation_document_id=receipt_id)
        registry["documents"].append(rec)
        nr,_=client.read(NOTIFICATION_REGISTRY_PATH,base,optional=True)
        notif=_notification_registry(nr)
        _add_event(notif,_event(recipient=RECIPIENT_TEACHER,event_type=RECEIPT_EVENT,source_id=receipt_id,student_key=key,
                  title="Confirmare de primire a raportului individual",message=f"Raportul oficial al intervalului {src['report_interval']} a fost accesat prin contul autentificat al elevului.",created_at=accessed))
        for event in notif["events"]:
            if event.get("recipient")==RECIPIENT_PARENT and event.get("source_id")==document_id and event.get("student_key")==key and not event.get("read_at_utc"):
                event["read_at_utc"]=accessed
        try:
            client.publish(base,{path:receipt,REGISTRY_PATH:_canonical(registry),NOTIFICATION_REGISTRY_PATH:_canonical(notif)},new_paths={path},message="Confirmare prima accesare raport individual")
            return dict(src),content,True
        except DocumentConflictError:continue
    raise DocumentConflictError("Confirmarea nu a fost salvată în siguranță; reîncercați.")


def plan_unopened_presentation_revision(client, base, now):
    """Revizia 04: doar prezentarea, fără schimbarea datelor și fără falsificarea confirmărilor.

    Varianta anterioară și traseul ei rămân imuabile. Identificatorul notificării
    rămâne același numai când nicio confirmare de acces nu a fost înregistrată.
    O accesare concurentă impune revalidare (CAS); nu se pierde nicio confirmare.
    """
    if now.tzinfo is None:
        raise DocumentStorageError("Ora reviziei nu este validă.")
    number=2
    archived=read_archived_report(number,reader=lambda p:client.read(p,base,optional=True))
    if not archived or archived[0].get("revision")!=3:
        raise DocumentStorageError("Este necesară revizia 03 confirmată.")
    report,individual=_snapshot(client,base,now.astimezone(BUCHAREST),number,archived)
    raw_registry,_=client.read(REGISTRY_PATH,base)
    registry=_registry(raw_registry,"documents")
    path=manifest_path(number)
    raw_manifest,_=client.read(path,base)
    manifest,docs=_manifest(raw_manifest,registry,number)
    if manifest["report_hash"]!=_digest(_canonical(report)) or len(individual)!=len(docs):
        raise DocumentStorageError("Raportul publicat nu corespunde reviziei 03.")
    ids={d["id"] for d in docs}
    if any(d.get("first_accessed_at_utc") or d.get("confirmation_document_id") or d.get("status")!="NECITIT" for d in docs) or any(r.get("source_document_id") in ids for r in registry["documents"]):
        raise DocumentStorageError("Există confirmări; versiunea publicată nu se înlocuiește fără un flux distinct de revizie.")
    utc=now.astimezone(timezone.utc).isoformat()
    revised=dict(report,revision=4,revised_at=now.astimezone(BUCHAREST).isoformat(),supersedes_report_sha256=_digest(_canonical(report)))
    report_hash=_digest(_canonical(revised))
    lookup={d["student_key"]:d for d in docs}
    files={}
    specs=[]
    for student,subjects,eligible,conduct in individual:
        key=normalize_student_key(student["key"])
        rec=lookup.pop(key,None)
        if rec is None:
            raise DocumentStorageError("Elevul nu corespunde publicării inițiale.")
        old,_=client.read(rec["stored_path"],base)
        if _digest(old)!=rec["sha256"]:
            raise DocumentStorageError("PDF-ul anterior nu poate fi verificat.")
        pdf=generate_individual_diriginte_pdf(student,subjects,eligible,conduct,revised)
        new_id=hashlib.sha256(f"raport-revizie-04|{rec['id']}".encode()).hexdigest()[:32]
        stored=f"{DOCUMENT_ROOT}/{YEAR}/{key}/{new_id}.pdf"
        filename=f"Informare_oficiala_individuala_intervalul_02_{report['cutoff']}_revizia_04.pdf"
        filename,mime,pdf=validate_upload(filename,"application/pdf",pdf)
        rec.update(previous_pdf_sha256=rec["sha256"],previous_stored_path=rec["stored_path"],presentation_revision=4,
                   revised_at_utc=utc,report_hash=report_hash,original_filename=filename,stored_path=stored,
                   mime_type=mime,size_bytes=len(pdf),sha256=_digest(pdf))
        files[stored]=pdf
        specs.append({k:rec[k] for k in ("id","student_key","sha256","stored_path")})
    if lookup:
        raise DocumentStorageError("Publicarea inițială nu este completă.")
    previous_manifest=f"{ROOT}/interval_02_publicare_individuala_revizia_03.json"
    files[previous_manifest]=raw_manifest
    files[interval_2_revision_path(4)]=_pack(revised,generate_diriginte_pdf(revised,archived=True))
    new_paths=set(files)
    revised_manifest=dict(manifest,report_hash=report_hash,documents=specs,presentation_revision=4,revised_at_utc=utc,
                          supersedes_manifest_sha256=_digest(raw_manifest))
    files[path]=_canonical(revised_manifest)
    files[REGISTRY_PATH]=_canonical(registry)
    _manifest(files[path],registry,number)
    return dict(status="READY",count=len(specs),interval=number,files=files,new_paths=new_paths,manifest=revised_manifest)
