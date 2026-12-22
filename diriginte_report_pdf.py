"""PDF academic al raportului cumulativ; datele provin dintr-un singur raport."""
from __future__ import annotations

from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

import fontpkg
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Table, TableStyle, Spacer, PageBreak, KeepTogether,
)
from reportlab.graphics.shapes import Drawing, Rect, String

from diriginte_report import CLASS_NAME, fmt, label_date, date

NAVY = colors.HexColor("#183451")
TEAL = colors.HexColor("#087F81")
TEAL_PALE = colors.HexColor("#E8F4F3")
RUST = colors.HexColor("#A74732")
RUST_PALE = colors.HexColor("#FCF0EB")
INK = colors.HexColor("#202D39")
MUTED = colors.HexColor("#546777")
RULE = colors.HexColor("#D7E1E5")
PAGE_BG = colors.HexColor("#F4F7F9")
FONT = "DiriginteNoto"
BOLD = "DiriginteNotoBold"
BODY = 174 * mm


def _fonts():
    installed = Path("/usr/share/fonts/truetype/noto")
    regular = installed / "NotoSans-Regular.ttf"
    bold = installed / "NotoSans-Bold.ttf"
    regular = str(regular) if regular.is_file() else str(fontpkg.path("Noto Sans"))
    bold = str(bold) if bold.is_file() else regular
    if FONT not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(FONT, regular))
    if BOLD not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont(BOLD, bold))
    pdfmetrics.registerFontFamily(FONT, normal=FONT, bold=BOLD, italic=FONT, boldItalic=BOLD)


def _paragraph(value, style):
    return Paragraph(escape(str(value)).replace("\n", "<br/>"), style)


def generate_diriginte_pdf(report, *, archived=False):
    """Generează în memorie un PDF cu tabele paginate și antet/subsol."""
    _fonts()
    source = report["source_commit"]
    stamp = report["captured_at"][:16].replace("T", " ")
    end = label_date(date.fromisoformat(report["interval_end"]))
    start = label_date(date.fromisoformat(report["start"]))
    cutoff = label_date(date.fromisoformat(report["cutoff"]))
    kind = "RAPORT DE INTERVAL" if archived else "PREVIZUALIZARE · NEARHIVATĂ"
    if archived and not report["final_ready"]:
        raise ValueError("Raportul final nu este pregătit pentru arhivare.")
    styles = {
        "eyebrow": ParagraphStyle("eyebrow", fontName=BOLD, fontSize=9, leading=13, textColor=TEAL, spaceAfter=6),
        "title": ParagraphStyle("title", fontName=BOLD, fontSize=23, leading=28, textColor=NAVY, spaceAfter=9),
        "subtitle": ParagraphStyle("subtitle", fontName=FONT, fontSize=11, leading=16, textColor=MUTED, spaceAfter=8),
        "h1": ParagraphStyle("section", fontName=BOLD, fontSize=17, leading=22, textColor=NAVY, spaceBefore=9, spaceAfter=9, keepWithNext=True),
        "h2": ParagraphStyle("table_title", fontName=BOLD, fontSize=12, leading=16, textColor=TEAL, spaceBefore=11, spaceAfter=5, keepWithNext=True),
        "body": ParagraphStyle("body", fontName=FONT, fontSize=10.4, leading=15, textColor=INK, spaceAfter=7),
        "note": ParagraphStyle("note", fontName=FONT, fontSize=8.7, leading=12.4, textColor=MUTED, spaceAfter=7),
        "cell": ParagraphStyle("cell", fontName=FONT, fontSize=9, leading=12.6, textColor=INK, splitLongWords=True),
        "head": ParagraphStyle("head", fontName=BOLD, fontSize=8.4, leading=11.2, textColor=colors.white, splitLongWords=True),
        "num": ParagraphStyle("num", fontName=FONT, fontSize=9, leading=12.5, textColor=INK, alignment=TA_CENTER),
        "kpi": ParagraphStyle("kpi", fontName=BOLD, fontSize=21, leading=25, textColor=NAVY),
        "klabel": ParagraphStyle("klabel", fontName=BOLD, fontSize=8.6, leading=12.1, textColor=MUTED),
        "bullet": ParagraphStyle("bullet", fontName=FONT, fontSize=10.1, leading=14.5, textColor=INK, leftIndent=9, firstLineIndent=-9, spaceAfter=6),
    }
    out = BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=18*mm, rightMargin=18*mm,
                            topMargin=23*mm, bottomMargin=20*mm,
                            title=f"Raport diriginte IX TH — intervalul {report['interval']}",
                            author="Colegiul Emil Negruțiu Turda · Prof. Ec. Gherman Octavian-Theodor",
                            subject="Analiză cumulativă a situației școlare și a frecvenței")
    story = []
    def p(value, kind="body"):
        story.append(_paragraph(value, styles[kind]))
    def heading(value, intro=None):
        p(value,"h1")
        if intro:
            p(intro,"body")
    def table_for(key, widths):
        s = report["sections"][key]
        p(s["title"], "h2")
        if s["note"]:
            p(s["note"], "note")
        if not s["rows"]:
            p("Niciun caz înregistrat pentru criteriul urmărit.", "body")
            return
        data = [[_paragraph(c, styles["head"]) for c in s["columns"]]]
        for row in s["rows"]:
            data.append([_paragraph(v, styles["num"] if isinstance(v, int) or (isinstance(v,str) and v.replace(",", "").isdigit() and len(v)<7) else styles["cell"]) for v in row])
        w = [BODY*x/sum(widths) for x in widths]
        t = Table(data, colWidths=w, repeatRows=1, splitByRow=1, hAlign="LEFT")
        pad = 3 if key in {"frecventa","absente","nemotivate","discipline","corigenti","neclasificati","repere","purtare_praguri"} else 5
        t.setStyle(TableStyle([
            ("BACKGROUND",(0,0),(-1,0),NAVY),
            ("ROWBACKGROUNDS",(0,1),(-1,-1),[colors.white,PAGE_BG]),
            ("LINEBELOW",(0,0),(-1,0),1.2,TEAL),
            ("LINEBELOW",(0,1),(-1,-1),0.35,RULE),
            ("VALIGN",(0,0),(-1,-1),"TOP"),
            ("LEFTPADDING",(0,0),(-1,-1),6), ("RIGHTPADDING",(0,0),(-1,-1),6),
            ("TOPPADDING",(0,0),(-1,-1),pad), ("BOTTOMPADDING",(0,0),(-1,-1),pad),
        ]))
        story.append(t)

    totals = report["totals"]
    p("ANUL ȘCOLAR 2026–2027  /  INTERVALUL "+str(report["interval"]), "eyebrow")
    p("Raport de analiză al dirigintelui", "title")
    p(f"{CLASS_NAME}  |  Situație cumulativă {start} – {cutoff}", "subtitle")
    p(f"Întocmit de prof. ec. Gherman Octavian-Theodor · Data încheierii intervalului: {end}", "body")
    p(f"{kind}  |  Date confirmate la {stamp} (ora României)", "note")
    if report.get("revision") in (2, 3):
        p(f"Revizia {report['revision']:02d} · raport revizuit la " + report["revised_at"][:16].replace("T", " ") +
          " · păstrează momentul de referință al documentului inițial.", "note")
    if not report["final_ready"]:
        p(f"Raportul final devine disponibil după ultima zi a intervalului și înregistrarea notelor la purtare. Note lipsă pentru intervalele încheiate: {report['missing_conduct']}.", "note")

    cards = [
        ("Elevi activi",totals["students"]), ("Media generală a clasei",fmt(totals["average"])),
        ("Total absențe",totals["total"]), ("Absențe motivate",totals["motivated"]),
        ("Absențe nemotivate",totals["unmotivated"]), ("Elevi cu medie calculabilă",totals["averages"]),
    ]
    content = [[[_paragraph(v,styles["kpi"]), _paragraph(k,styles["klabel"])] for k,v in cards[i:i+3]] for i in (0,3)]
    kpi = Table(content,colWidths=[BODY/3]*3,hAlign="LEFT")
    kpi.setStyle(TableStyle([
        ("BACKGROUND",(0,0),(-1,-1),TEAL_PALE), ("BOX",(0,0),(-1,-1),0.7,RULE),
        ("INNERGRID",(0,0),(-1,-1),0.9,colors.white), ("VALIGN",(0,0),(-1,-1),"TOP"),
        ("TOPPADDING",(0,0),(-1,-1),8), ("BOTTOMPADDING",(0,0),(-1,-1),8),
        ("LEFTPADDING",(0,0),(-1,-1),9),
    ]))
    story.append(kpi)
    story.append(Spacer(1,9))
    if totals["total"]:
        h=34; bar=Drawing(BODY,h)
        ratio=totals["motivated"]/totals["total"]
        bar.add(Rect(0,14,BODY,11,fillColor=colors.HexColor("#E2E9EC"),strokeColor=None))
        bar.add(Rect(0,14,BODY*ratio,11,fillColor=TEAL,strokeColor=None))
        bar.add(Rect(BODY*ratio,14,BODY*(1-ratio),11,fillColor=RUST,strokeColor=None))
        bar.add(String(0,1,f"Motivate {ratio:.1%}".replace(".",","),fontName=FONT,fontSize=9,fillColor=TEAL))
        bar.add(String(BODY,1,f"Nemotivate {1-ratio:.1%}".replace(".",","),fontName=FONT,fontSize=9,fillColor=RUST,textAnchor="end"))
        story.append(bar)
    p(f"Populație analizată: {totals['students']} elevi activi; {totals['excluded']} transferați/retrași excluși. Media generală curentă utilizează metoda de calcul a catalogului pentru disciplinele analizate: media aritmetică a mediilor de cultură generală (CG) și module tehnologice (TH) disponibile, fără purtare. Media clasei este media mediilor generale calculabile. Clasamentele au cel mult cinci poziții; egalitățile se departajează alfabetic (la părinți, mai întâi prin ore).","note")
    if report.get("excluded_subjects"):
        p("Domeniu de analiză al intervalului II: Informatică / TIC, M5 și M6 nu intră în evaluarea disciplinelor "
          "și clasamentele aferente. Totalul absențelor consemnate rămâne integral; "
          "absențe în disciplinele excluse: " + str(report.get("excluded_recorded_absences", 0)) + ".", "note")
    table_for("top_medii",[11,54,23,23,27])
    table_for("ultime_medii",[11,54,23,23,27])

    story.append(PageBreak())
    heading("Frecvență și distribuția absențelor","Absențele sunt numărate pe ore de curs, cumulat de la începutul anului școlar.")
    for key in ("frecventa","absente","nemotivate","discipline"):
        table_for(key,[12,76,19,24,28])

    story.append(PageBreak())
    heading("Situații școlare care necesită intervenție",
            "Situațiile sunt simulări pentru data raportului. Încheierea oficială a mediilor are loc potrivit regulamentului și evaluărilor cadrelor didactice.")
    table_for("corigenti",[43,43,20,22,22,24])
    table_for("neclasificati",[37,39,19,17,18,17,27])
    table_for("repere",[45,53,21,17,20,18])

    heading("Purtare, burse și motivări")
    table_for("purtare",[50,24,26,26,23,25])
    if "purtare_praguri" in report["sections"]:
        table_for("purtare_praguri",[47,61,23,22,21])
    table_for("burse",[58,85,31])
    table_for("parinti",[10,45,51,19,24,25])

    heading("Analiză sintetică și plan de acțiune","Concluziile sunt generate din indicatorii efectiv calculați pentru clasă, fără atribuirea automată a unor cauze personale.")
    p("Puncte tari","h2")
    for item in report["analysis"]["strengths"]:
        p("– "+item,"bullet")
    p("Puncte slabe / riscuri","h2")
    for item in report["analysis"]["weaknesses"]:
        p("– "+item,"bullet")
    p("Măsuri propuse și consecințe în lipsa intervenției","h2")
    for i, item in enumerate(report["analysis"]["actions"], 1):
        block = [
            Paragraph(f"<b>{i}. {escape(item['action'])}</b>",styles["body"]),
            Paragraph(f"<b>Responsabili:</b> {escape(item['responsibility'])}<br/><b>Monitorizare:</b> {escape(item['indicator'])}<br/><b>Consecințe posibile:</b> {escape(item['consequence'])}",styles["note"]),
        ]
        story.append(KeepTogether(block))
    p("Metodologie și limite de interpretare","h2")
    p("ROFUIP (OME 5726/2024, cu modificările ulterioare), art. 107–109 și 117–119; Statutul elevului, art. 28; HG 732/04.09.2025, cu modificările ulterioare, metodologia burselor, art. 19. Calculul purtării reutilizează regula deja implementată în Catalog Online. Raportul are rol de analiză și fundamentare a măsurilor educaționale; nu finalizează situația școlară și nu suspendă automat burse.","note")
    p("Sursă: catalogul Excel, registrul de gestiune a elevilor, registrul purtării și registrul motivărilor, verificate din aceeași revizie privată. Identificator revizie: "+source,"note")
    story.append(PageBreak())
    heading("Informare oficială adresată părinților și reprezentanților legali")
    if archived:
        p("Prezentul document reprezintă informarea oficială întocmită de profesorul diriginte cu privire la rezultatele și evoluția școlară, situația disciplinară și frecvența elevilor.", "body")
    else:
        p("Text destinat raportului final arhivat. Această previzualizare nu constituie o informare oficială transmisă părinților.", "body")
    p("Comunicarea individuală a informării către părinte/reprezentantul legal, prin mijloace electronice convenite de comun acord, reprezintă transmiterea oficială spre luare la cunoștință a situației școlare, disciplinare și a absenteismului propriului copil. Confirmarea primirii sau accesării permite documentarea comunicării, iar confirmarea expresă a luării la cunoștință atestă aceasta. Simpla expediere a unui mesaj nu dovedește, prin ea însăși, citirea lui.", "body")
    p("Responsabilitatea părintelui de a se informa", "h2")
    p("În conformitate cu contractul educațional și cu ROFUIP, obligația unității de învățământ de a informa periodic părintele este însoțită de obligația activă a acestuia de a urmări situația propriului copil, de a consulta periodic informațiile școlare disponibile și de a menține legătura cu profesorul diriginte cel puțin lunar, prin mijloace agreate reciproc. Responsabilitatea părintelui nu se limitează, așadar, la a aștepta să fie informat, ci presupune și demersuri proprii de informare și colaborare în interesul elevului.", "body")
    p("Aplicarea regulamentelor școlare", "h2")
    p("Măsurile prevăzute de regulamentele școlare se aplică potrivit condițiilor și procedurilor legale, având în vedere atât obligația școlii de a informa, cât și obligația părintelui de a se informa. Neconsultarea informațiilor puse la dispoziție sau lipsa demersurilor de informare din partea părintelui nu exonerează, prin ea însăși, elevul de aplicarea măsurilor prevăzute de regulamentele școlare. Prezenta informare nu înlocuiește comunicările individuale obligatorii ale eventualelor sancțiuni și nu restrânge dreptul la apărare sau la contestare.", "body")
    p("Confidențialitate: fiecărui părinte îi sunt comunicate informații nominale numai despre propriul copil; situațiile colective destinate părinților se comunică în formă anonimizată.", "note")
    p("Temei: ROFUIP, aprobat prin OME nr. 5.726/2024, art. 153 alin. (1)–(2), art. 157 alin. (4) și anexa nr. 5 (modelul contractului educațional), cu modificările ulterioare; Statutul elevului, aprobat prin OME nr. 5.707/2024, art. 16–17.", "note")
    story.append(Spacer(1,10))
    p("Diriginte, prof. ec. Gherman Octavian-Theodor","body")

    def decoration(canvas, doc):
        width,height=A4
        canvas.saveState()
        canvas.setFillColor(NAVY)
        canvas.rect(0,height-5*mm,width,5*mm,fill=1,stroke=0)
        canvas.setFont(BOLD,8.5)
        canvas.drawString(18*mm,height-12*mm,"COLEGIUL «EMIL NEGRUȚIU» TURDA")
        canvas.setFont(FONT,8)
        canvas.setFillColor(MUTED)
        canvas.drawRightString(width-18*mm,height-12*mm,"CLASA IX TH  /  2026–2027")
        canvas.setStrokeColor(RULE); canvas.line(18*mm,height-16*mm,width-18*mm,height-16*mm)
        canvas.line(18*mm,14*mm,width-18*mm,14*mm)
        canvas.setFont(FONT,7.8)
        canvas.drawString(18*mm,9*mm,f"Document confidențial · {kind.lower()} · {cutoff}")
        canvas.drawRightString(width-18*mm,9*mm,f"Pagina {doc.page}")
        canvas.restoreState()
    doc.build(story,onFirstPage=decoration,onLaterPages=decoration)
    return out.getvalue()
