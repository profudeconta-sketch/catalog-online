"""Raport individual oficial, fără clasamente sau date despre alte persoane."""
from __future__ import annotations

from io import BytesIO
from datetime import date
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Table, TableStyle, KeepTogether, Spacer

from diriginte_report import fmt, month_name, TIC, label_date, SCHOLARSHIP_LIMIT
from diriginte_report_pdf import _fonts, FONT, BOLD, NAVY, TEAL, INK, MUTED, RULE, TEAL_PALE, PAGE_BG


def generate_individual_diriginte_pdf(student, subjects, eligible, conduct, report):
    if not report.get("final_ready"):
        raise ValueError("Raportul individual necesită situația finală confirmată.")
    _fonts()
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, topMargin=22*mm, bottomMargin=20*mm,
                            leftMargin=16*mm, rightMargin=16*mm, invariant=1,
                            title=f"Informare oficială individuală – intervalul {report['interval']}",
                            author="Colegiul Emil Negruțiu Turda · Prof. Ec. Gherman Octavian-Theodor")
    W = 174*mm
    st = {
        "title": ParagraphStyle("it",fontName=BOLD,fontSize=20,leading=24,textColor=NAVY,spaceAfter=7),
        "heading": ParagraphStyle("ih",fontName=BOLD,fontSize=13,leading=17,textColor=TEAL,spaceBefore=10,spaceAfter=5,keepWithNext=True),
        "body": ParagraphStyle("ib",fontName=FONT,fontSize=10.4,leading=15,textColor=INK,spaceAfter=6),
        "note": ParagraphStyle("in",fontName=FONT,fontSize=8.8,leading=12.4,textColor=MUTED,spaceAfter=5),
        "cell": ParagraphStyle("ic",fontName=FONT,fontSize=9,leading=12.1,textColor=INK),
        "num": ParagraphStyle("inum",fontName=FONT,fontSize=9,leading=12.1,textColor=INK,alignment=TA_CENTER),
        "head": ParagraphStyle("ihd",fontName=BOLD,fontSize=8.5,leading=11,textColor=colors.white),
        "kpi": ParagraphStyle("ik",fontName=BOLD,fontSize=16,leading=20,textColor=NAVY),
    }
    story=[]
    def par(v,style):
        return Paragraph(escape(str(v)).replace("\n","<br/>"),st[style])
    def p(v,style="body"):
        story.append(par(v,style))
    def table(headers, rows, widths):
        if not rows:
            p("Niciun caz înregistrat pentru acest criteriu.")
            return
        data=[[par(v,"head") for v in headers]]
        data.extend([[par(v,"num" if isinstance(v,int) or (isinstance(v,str) and v.replace(",","").isdigit()) else "cell") for v in row] for row in rows])
        t=Table(data,colWidths=[W*x/sum(widths) for x in widths],repeatRows=1,hAlign="LEFT",splitByRow=1)
        t.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,0),NAVY),("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,PAGE_BG]),
           ("VALIGN",(0,0),(-1,-1),"TOP"),("LINEBELOW",(0,0),(-1,-1),0.35,RULE),
           ("TOPPADDING",(0,0),(-1,-1),4),("BOTTOMPADDING",(0,0),(-1,-1),4),
           ("LEFTPADDING",(0,0),(-1,-1),5),("RIGHTPADDING",(0,0),(-1,-1),5)]))
        story.append(t)

    start=label_date(date.fromisoformat(report["start"]))
    end=label_date(date.fromisoformat(report["cutoff"]))
    p("INFORMARE OFICIALĂ INDIVIDUALĂ","title")
    p(f"Elev: {student['name']}  ·  Clasa a IX-a TH  ·  An școlar 2026–2027")
    p(f"Intervalul {report['interval']} · Situație cumulată {start} – {end} · Date confirmate la {report['captured_at'][:16].replace('T',' ')} (ora României).","note")
    kpis=[("Media generală",fmt(student["mg"])),("Absențe totale",student["total"]),
          ("Motivate",student["motivated"]),("Nemotivate",student["unmotivated"])]
    metrics=Table([[[par(v,"kpi"),par(k,"note")] for k,v in kpis]],colWidths=[W/4]*4,hAlign="LEFT")
    metrics.setStyle(TableStyle([("BACKGROUND",(0,0),(-1,-1),TEAL_PALE),("VALIGN",(0,0),(-1,-1),"TOP"),("INNERGRID",(0,0),(-1,-1),0.8,colors.white),("TOPPADDING",(0,0),(-1,-1),7),("BOTTOMPADDING",(0,0),(-1,-1),6)]))
    story.append(metrics)
    p("Media generală este calculată pe situația disponibilă, prin metoda catalogului (CG și TH), fără purtare. Mediile anuale și situațiile de corigență/neclasificare sunt simulări, nu încheieri oficiale.","note")
    if report.get("excluded_subjects"):
        p("În intervalul II, TIC, M5 și M6 sunt excluse din evaluarea disciplinelor conform domeniului raportului dirigintelui. Totalurile absențelor consemnate rămân integrale.","note")

    p("Rezultate școlare","heading")
    table(["Disciplină / modul","Note obținute","Nr. note","Medie curentă","Medie simulată"],
          [[s.name,", ".join(str(g.grade) for g in s.grades) or "—", "o singură notă" if len(s.grades)==1 else len(s.grades),fmt(s.overview.average),s.annual if s.annual is not None else "—"] for s in eligible],
          [62,46,22,22,22])
    p("Frecvență pe discipline și module","heading")
    table(["Disciplină / modul","Total","Motivate","Nemotivate","Ore anuale"],
          [[s.name,s.total,s.total-s.unmotivated,s.unmotivated,s.annual_hours] for s in subjects if s in eligible or s.total],
          [82,20,24,24,24])
    p("Situații care necesită intervenție","heading")
    rows=[]
    for s in student["failures"]:
        rows.append([s.name,"Risc de corigență / repetenție",fmt(s.overview.average),s.annual])
    table(["Disciplină / modul","Interpretare","Medie curentă","Anuală simulată"],rows,[65,65,22,22])
    p("Situații școlare potențial neîncheiate","heading")
    rows=[[s.name,"o singură notă" if len(s.grades)==1 else len(s.grades),s.reference,s.total,s.unmotivated,"Fără note" if not s.grades else "≥50% absențe, note insuficiente"] for s in student["no_class"]]
    table(["Disciplină / modul","Note actuale","Reper anual","Abs. totale","Abs. nemot.","Motiv"],rows,[58,23,19,19,19,36])
    p("Discipline sub reperul orientativ al numărului de note","heading")
    table(["Disciplină / modul","Note actuale","Reper anual","Abs. totale","Abs. nemot."],
          [[s.name,"o singură notă" if len(s.grades)==1 else len(s.grades),s.reference,s.total,s.unmotivated] for s in student["below_ref"]],
          [82,25,23,22,22])
    p("Reperul de note este orientativ acolo unde regulamentul spune «de regulă»; cadrul didactic confirmă situația efectivă. TIC este exclusă din analiza neclasificării și a reperului.","note")

    p("Purtare și frecvență","heading")
    table(["Interval","Nota înregistrată","Data acordării"],[[n,g,label_date(date.fromisoformat(day))] for n,g,day in conduct],[38,65,71])
    p(f"Simulare a mediei anuale la purtare exclusiv din absențe, presupunând nota 10 pentru toate cele cinci intervale: {student['projected']}. Diminuare simulată: {student['penalty']} punct(e). Notele reale la purtare nu sunt modificate.")
    if student["thresholds"]:
        table(["Disciplină / modul","Nemotivate","Ore anuale","Procent"],
              [[s.name,s.unmotivated,s.annual_hours,fmt(100*s.unmotivated/s.annual_hours)+"%"] for s in student["thresholds"]],[87,27,30,30])
    p("Bursă socială și motivări la cererea părintelui","heading")
    scholarship=student["scholarship"]
    p(f"Bursă socială înregistrată: {scholarship or '—'}. Absențe nemotivate în {report['month']}: {student['monthly']}.")
    if scholarship:
        p("Pragul lunar de 10 absențe nemotivate a fost atins; situația trebuie verificată de comisia de burse." if student["monthly"]>=SCHOLARSHIP_LIMIT else "Pragul lunar de absențe nemotivate pentru neacordarea bursei nu a fost atins.")
    p("Informarea nu constituie o decizie de suspendare a bursei.","note")
    ex=student["excuses"]
    table(["Cereri transmise","Ore utilizate","Sold din 40 de ore"],[[ex["count"],ex["hours"],ex["remaining"]]],[58,58,58])
    if ex["out_of_year"]:
        p("Există cereri active cu data absenței în afara perioadei analizate; soldul este cel din registru și trebuie verificat.","note")

    p("Analiză individuală și recomandări","heading")
    positives=[]
    high=[s.name for s in eligible if s.overview.average is not None and s.overview.average>=9]
    if high: positives.append("Rezultate curente de minimum 9 la: "+", ".join(high)+".")
    if not student["unmotivated"]: positives.append("Nu sunt înregistrate absențe nemotivate.")
    if not student["failures"]: positives.append("Nicio medie anuală simulată dintre disciplinele cu note nu este sub 5.")
    if student["motivated"]: positives.append(f"Sunt consemnate {student['motivated']} absențe motivate.")
    p("Puncte tari","heading")
    for item in positives or ["Situația școlară este documentată; progresul va fi urmărit individual."]: p("– "+item)
    p("Puncte slabe / măsuri și consecințe posibile","heading")
    issues=[]
    if student["failures"]:
        issues.append(("Medii simulate sub 5","Recuperarea materiei și evaluări remediale împreună cu profesorii.","Risc de corigență sau repetenție."))
    if student["no_class"] or student["below_ref"]:
        issues.append(("Situații de evaluare incomplete","Verificarea planificării și recuperarea evaluărilor restante.","Situație școlară amânată dacă lipsurile persistă."))
    if student["unmotivated"]:
        issues.append(("Absențe nemotivate","Monitorizare săptămânală, discuții cu dirigintele și recuperarea activităților.","Scăderea purtării în condițiile legale și agravarea lacunelor."))
    if scholarship and student["monthly"]>=SCHOLARSHIP_LIMIT:
        issues.append(("Prag lunar de bursă atins","Verificarea justificărilor și a situației cu comisia de burse.","Bursa poate să nu fie acordată pentru luna respectivă, conform metodologiei."))
    if ex["remaining"]<=7:
        issues.append(("Sold redus pentru motivări","Verificarea soldului și monitorizarea frecvenței.","Posibilă epuizare a plafonului."))
    table(["Observație","Măsură propusă","Consecință posibilă"],issues,[45,67,62])
    p("Informare oficială adresată părintelui/reprezentantului legal","heading")
    p("Prezentul document reprezintă informarea oficială a dirigintelui privind situația școlară, disciplinară și absenteismul propriului copil. Accesarea raportului prin contul autentificat în Portalul Părinților înregistrează automat confirmarea primirii și accesării; aceasta nu atestă citirea integrală.")
    p("Conform contractului educațional și ROFUIP, părintele are responsabilitatea activă de a se informa, nu doar de a aștepta să fie informat, și de a menține legătura cu profesorul diriginte cel puțin lunar, prin mijloace convenite. Neconsultarea informațiilor sau lipsa demersurilor de informare nu exonerează, prin ea însăși, elevul de aplicarea măsurilor prevăzute de regulamentele școlare. Prezenta informare nu înlocuiește comunicarea individuală obligatorie a eventualelor sancțiuni și nu restrânge dreptul la apărare sau la contestare.")
    p("Temei: ROFUIP, OME 5.726/2024, art. 153, 157 și anexa 5; Statutul elevului, OME 5.707/2024, art. 16–17 și 28; HG 732/2025, metodologia burselor, art. 19, cu modificările ulterioare.","note")
    p("Diriginte, prof. ec. Gherman Octavian-Theodor")
    def decor(canvas, doc):
        width,height=A4
        canvas.saveState()
        canvas.setFillColor(NAVY); canvas.rect(0,height-5*mm,width,5*mm,fill=1,stroke=0)
        canvas.setFont(BOLD,8.5); canvas.drawString(16*mm,height-12*mm,"COLEGIUL «EMIL NEGRUȚIU» TURDA")
        canvas.setFont(FONT,8); canvas.setFillColor(MUTED); canvas.drawRightString(width-16*mm,height-12*mm,"2026–2027  /  IX TH")
        canvas.setStrokeColor(RULE); canvas.line(16*mm,14*mm,width-16*mm,14*mm)
        canvas.drawString(16*mm,9*mm,"Document confidențial · informare oficială individuală")
        canvas.drawRightString(width-16*mm,9*mm,f"Pagina {doc.page}"); canvas.restoreState()
    doc.build(story,onFirstPage=decor,onLaterPages=decor)
    return out.getvalue()
