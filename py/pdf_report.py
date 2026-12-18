"""
PDF-Steuerreport
================

Baut den Report als echtes PDF (nicht mehr per window.print()-Umweg):
Seite 1 ist ein Deckblatt mit dem Ergebnis je Steuertopf, danach folgen die
einzelnen Buchungen gruppiert nach Topf (Paragraph 23 / 20 / 22).

reportlab ist reine Bibliothek, kein Systemabhaengigkeit wie bei
weasyprint - laeuft ueberall dort, wo auch python3 selbst laeuft.
"""

from decimal import Decimal
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, PageBreak, HRFlowable
)
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas

import tax as TAX
import ledger as L

# Dieselben Farben wie im Dashboard, damit ein Topf auf jeder Seite
# wiederzuerkennen ist.
COL = {
    "par23": colors.HexColor("#1F9D74"),
    "par20": colors.HexColor("#3D6FD1"),
    "par22": colors.HexColor("#B3811F"),
    "neutral": colors.HexColor("#6B7484"),
    "unknown": colors.HexColor("#C0392B"),
}
INK = colors.HexColor("#151A2B")
DIM = colors.HexColor("#6B7484")
LINE = colors.HexColor("#E1E5EC")
BG = colors.HexColor("#F6F7FA")
DOWN = colors.HexColor("#C0392B")
LOGO_BLUE = colors.HexColor("#4A6CF0")    # wie App (heller Modus) / icons/logo.svg
LOGO_GREEN = colors.HexColor("#18B98A")


def _money(v):
    if v in (None, ""):
        return "–"
    v = Decimal(str(v)).quantize(Decimal("0.01"))
    if v == 0:
        v = Decimal("0.00")          # kein "-0,00 €" bei Rundungsresten
    s = f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{s} €"


def _day(s):
    if not s:
        return "–"
    y, m, d = s[:10].split("-")
    return f"{d}.{m}.{y}"


def _styles():
    ss = getSampleStyleSheet()
    return {
        "eyebrow": ParagraphStyle("eyebrow", parent=ss["Normal"], fontName="Helvetica-Bold",
                                  fontSize=8.5, textColor=DIM, tracking=1, spaceAfter=4),
        "title": ParagraphStyle("title", parent=ss["Normal"], fontName="Helvetica-Bold",
                                fontSize=22, textColor=INK, spaceAfter=2, leading=26),
        "sub": ParagraphStyle("sub", parent=ss["Normal"], fontName="Helvetica",
                              fontSize=9.5, textColor=DIM, spaceAfter=18),
        "h2": ParagraphStyle("h2", parent=ss["Normal"], fontName="Helvetica-Bold",
                             fontSize=12.5, textColor=INK, spaceBefore=4, spaceAfter=8),
        "potlaw": ParagraphStyle("potlaw", parent=ss["Normal"], fontName="Helvetica-Bold",
                                 fontSize=8, textColor=DIM),
        "potname": ParagraphStyle("potname", parent=ss["Normal"], fontName="Helvetica-Bold",
                                  fontSize=11, textColor=INK, spaceAfter=2),
        "potmeta": ParagraphStyle("potmeta", parent=ss["Normal"], fontName="Helvetica",
                                  fontSize=8.5, textColor=DIM),
        "potval": ParagraphStyle("potval", parent=ss["Normal"], fontName="Helvetica-Bold",
                                 fontSize=15, textColor=INK, alignment=2),
        "note": ParagraphStyle("note", parent=ss["Normal"], fontName="Helvetica",
                               fontSize=8, textColor=DIM, leading=11),
        "warn": ParagraphStyle("warn", parent=ss["Normal"], fontName="Helvetica-Bold",
                               fontSize=9, textColor=DOWN, leading=12),
        "cell": ParagraphStyle("cell", parent=ss["Normal"], fontName="Helvetica",
                               fontSize=8.7, textColor=INK, leading=11),
        "cellDim": ParagraphStyle("cellDim", parent=ss["Normal"], fontName="Helvetica",
                                  fontSize=7.5, textColor=DIM, leading=10),
        "cellNum": ParagraphStyle("cellNum", parent=ss["Normal"], fontName="Helvetica-Bold",
                                  fontSize=8.7, textColor=INK, alignment=2),
        "groupHead": ParagraphStyle("groupHead", parent=ss["Normal"], fontName="Helvetica-Bold",
                                    fontSize=11, textColor=colors.white),
    }


def _pot_table(styles, law, name, meta, value, status_text, status_ok, bucket_key):
    bar = Table([[""]], colWidths=[5 * mm], rowHeights=[20 * mm])
    bar.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COL[bucket_key]),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
    ]))

    body = Table([
        [Paragraph(law, styles["potlaw"]), ""],
        [Paragraph(name, styles["potname"]), Paragraph(_money(value), styles["potval"])],
        [Paragraph(meta, styles["potmeta"]),
         Paragraph(status_text, ParagraphStyle(
             "st", parent=styles["potmeta"], alignment=2, textColor=DIM,
             fontName="Helvetica-Bold"))],
    ], colWidths=[95 * mm, 50 * mm])
    body.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("SPAN", (0, 0), (1, 0)),
        ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
        ("TOPPADDING", (0, 1), (-1, 1), 0),
        ("BOTTOMPADDING", (0, 1), (-1, 1), 2),
    ]))

    outer = Table([[bar, body]], colWidths=[5 * mm, 165 * mm])
    outer.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (1, 0), (1, 0), BG),
        ("LEFTPADDING", (1, 0), (1, 0), 8),
        ("RIGHTPADDING", (1, 0), (1, 0), 8),
        ("TOPPADDING", (1, 0), (1, 0), 9),
        ("BOTTOMPADDING", (1, 0), (1, 0), 9),
        ("BOX", (0, 0), (-1, -1), 0.5, LINE),
    ]))
    return outer


def _bar(pct, fill_color, width_mm=165, height_mm=2.2, bg=LINE):
    """Schmaler Fortschrittsbalken (z.B. genutzter Verlustvortrag), passend
    zur Breite der Pot-Tabelle."""
    pct = max(0, min(100, pct))
    fw = width_mm * pct / 100
    cells = [[""]] if fw <= 0 else [["", ""]]
    widths = [width_mm] if fw <= 0 else [fw, width_mm - fw]
    t = Table(cells, colWidths=[w * mm for w in widths], rowHeights=[height_mm * mm])
    style = [
        ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]
    if fw <= 0:
        style.append(("BACKGROUND", (0, 0), (0, 0), bg))
    else:
        style.append(("BACKGROUND", (0, 0), (0, 0), fill_color))
        style.append(("BACKGROUND", (1, 0), (1, 0), bg))
    t.setStyle(TableStyle(style))
    return t


def _cover(report, year, meta_text, styles):
    y = next(v for v in report["years"] if v["year"] == year)
    flow = [
        Paragraph("STEUERREPORT · DECKBLATT", styles["eyebrow"]),
        Paragraph(f"Jahresergebnis {year}", styles["title"]),
        Paragraph(meta_text, styles["sub"]),
    ]

    blockers = []
    if report.get("unknownCount"):
        blockers.append(f"{report['unknownCount']} Vorgänge sind keinem Steuertopf zugeordnet.")
    if report.get("missingRatesCount"):
        blockers.append(f"Für {report['missingRatesCount']} Positionen fehlt ein EUR-Kurs.")
    blockers.extend(report.get("warnings") or [])
    if blockers:
        flow.append(Paragraph(
            "REPORT NOCH NICHT BELASTBAR: " + escape(" ".join(blockers)), styles["warn"]))
        flow.append(Spacer(1, 10))

    p23, p20, p22 = y["par23"], y["par20"], y["par22"]
    p23_gain = Decimal(str(p23["gain"]))
    p23_carry_in = Decimal(str(p23["lossCarryIn"]))
    p23_fg = Decimal(str(p23["freigrenze"]))
    p23_taxable = Decimal(str(p23["taxable"]))
    p23_loss = p23_gain < 0
    p23_status = "Jahresverlust" if p23_loss else (
        "unter Freigrenze" if not p23["exceeded"] else "Freigrenze erreicht/überschritten")
    flow.append(_pot_table(
        styles, "§ 23 EStG", "Private Veräußerungsgeschäfte",
        f"{p23['count']} steuerpflichtig · {p23['countTaxFree']} steuerfrei",
        p23["gain"], p23_status, not p23_loss, "par23"))

    # Freigrenze ist Alles-oder-Nichts (anders als der Sparerpauschbetrag bei
    # §20): unter der Grenze komplett steuerfrei, drueber der GESAMTE Betrag
    # steuerpflichtig, nicht nur der Ueberschuss. Deshalb hier kein Abzugs-
    # Balken wie bei §20, sondern nur "wie nah an der Grenze".
    if p23_carry_in or (not p23_loss and p23_gain > 0):
        indent23 = ParagraphStyle("indent23", parent=styles["potmeta"], leftIndent=13)
        # Freigrenze vor Verlustvortrag (BFH IX R 27/04) - Wert aus tax.py
        carry_used = Decimal(str(p23.get("carryUsed", 0)))
        carry_remaining = p23_carry_in - carry_used
        if p23_carry_in:
            flow.append(Spacer(1, 4))
            flow.append(Paragraph(
                f"Verlustvortrag: {_money(carry_used)} von {_money(p23_carry_in)} "
                f"verrechnet" + (f" · {_money(carry_remaining)} übrig" if carry_remaining else ""),
                indent23))
            flow.append(Spacer(1, 2))
            pct_carry = float(carry_used / p23_carry_in * 100) if p23_carry_in else 0
            flow.append(Table([[_bar(pct_carry, COL["par23"], width_mm=152)]],
                              colWidths=[165 * mm],
                              style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 13),
                                                ("TOPPADDING", (0, 0), (-1, -1), 0),
                                                ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])))
        if not p23_loss and p23_gain > 0:
            flow.append(Spacer(1, 6))
            flow.append(Paragraph(
                f"Freigrenze: {_money(p23_gain)} von {_money(p23_fg)} - "
                + ("darunter, komplett steuerfrei" if not p23["exceeded"] else
                   f"erreicht/überschritten, GESAMTER Betrag steuerpflichtig: {_money(p23_taxable)}"),
                indent23))
            flow.append(Spacer(1, 2))
            pct_fg = float(min(p23_gain, p23_fg) / p23_fg * 100) if p23_fg else 0
            flow.append(Table([[_bar(pct_fg, COL["par23"], width_mm=152)]],
                              colWidths=[165 * mm],
                              style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 13),
                                                ("TOPPADDING", (0, 0), (-1, -1), 0),
                                                ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])))
    flow.append(Spacer(1, 8))
    p20_result = Decimal(str(p20["result"]))
    p20_carry_in = Decimal(str(p20["lossCarryIn"]))
    p20_pausch = Decimal(str(p20["sparerpauschbetrag"]))
    p20_taxable = Decimal(str(p20["taxable"]))
    p20_loss = p20_result < 0
    p20_status = "Jahresverlust" if p20_loss else "Jahresgewinn"
    flow.append(_pot_table(
        styles, "§ 20 EStG · Anlage KAP", "Termingeschäfte",
        f"{p20['count']} Buchungen",
        p20["result"], p20_status, True, "par20"))

    # Verlustvortrag/Sparerpauschbetrag mindern nur, was in der
    # Steuererklärung als Ertrag landet - das tatsächliche Jahresergebnis
    # oben bleibt davon unberührt. Hier nur als Zusatzinfo mit Balken, damit
    # nachvollziehbar ist, wie sich der steuerpflichtige Betrag ergibt.
    if p20_carry_in or (not p20_loss and p20_result > 0):
        carry_used = min(p20_carry_in, p20_result) if not p20_loss else Decimal(0)
        carry_remaining = p20_carry_in - carry_used
        indent = ParagraphStyle("indent20", parent=styles["potmeta"], leftIndent=13)
        if p20_carry_in:
            flow.append(Spacer(1, 4))
            flow.append(Paragraph(
                f"Verlustvortrag: {_money(carry_used)} von {_money(p20_carry_in)} "
                f"verrechnet" + (f" · {_money(carry_remaining)} übrig" if carry_remaining else ""),
                indent))
            flow.append(Spacer(1, 2))
            pct_carry = float(carry_used / p20_carry_in * 100) if p20_carry_in else 0
            flow.append(Table([[_bar(pct_carry, COL["par20"], width_mm=152)]],
                              colWidths=[165 * mm],
                              style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 13),
                                                ("TOPPADDING", (0, 0), (-1, -1), 0),
                                                ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])))
        if not p20_loss and p20_result > 0:
            after_carry = max(p20_result - carry_used, Decimal(0))
            pausch_used = min(after_carry, p20_pausch)
            flow.append(Spacer(1, 6))
            flow.append(Paragraph(
                f"Sparerpauschbetrag: {_money(pausch_used)} von {_money(p20_pausch)} "
                f"genutzt · steuerpflichtig lt. Steuererklärung: {_money(p20_taxable)}",
                indent))
            flow.append(Spacer(1, 2))
            pct_pausch = float(pausch_used / p20_pausch * 100) if p20_pausch else 0
            flow.append(Table([[_bar(pct_pausch, COL["par20"], width_mm=152)]],
                              colWidths=[165 * mm],
                              style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 13),
                                                ("TOPPADDING", (0, 0), (-1, -1), 0),
                                                ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])))
    flow.append(Spacer(1, 8))
    p22_result = Decimal(str(p22["result"]))
    p22_carry_in = Decimal(str(p22["lossCarryIn"]))
    p22_fg = Decimal(str(p22["freigrenze"])) if "freigrenze" in p22 else Decimal(256)
    p22_taxable = Decimal(str(p22["taxable"]))
    p22_loss = p22_result < 0
    p22_status = "Jahresverlust" if p22_loss else (
        "unter Freigrenze" if not p22["exceeded"] else "Freigrenze erreicht/überschritten")
    flow.append(_pot_table(
        styles, "§ 22 Nr. 3 EStG", "Sonstige Einkünfte",
        f"{p22['count']} Buchungen",
        p22["result"], p22_status, not p22_loss, "par22"))

    if p22_carry_in or (not p22_loss and p22_result > 0):
        indent22 = ParagraphStyle("indent22", parent=styles["potmeta"], leftIndent=13)
        # Freigrenze vor Verlustvortrag (BFH IX R 27/04) - Wert aus tax.py
        carry_used = Decimal(str(p22.get("carryUsed", 0)))
        carry_remaining = p22_carry_in - carry_used
        if p22_carry_in:
            flow.append(Spacer(1, 4))
            flow.append(Paragraph(
                f"Verlustvortrag: {_money(carry_used)} von {_money(p22_carry_in)} "
                f"verrechnet" + (f" · {_money(carry_remaining)} übrig" if carry_remaining else ""),
                indent22))
            flow.append(Spacer(1, 2))
            pct_carry = float(carry_used / p22_carry_in * 100) if p22_carry_in else 0
            flow.append(Table([[_bar(pct_carry, COL["par22"], width_mm=152)]],
                              colWidths=[165 * mm],
                              style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 13),
                                                ("TOPPADDING", (0, 0), (-1, -1), 0),
                                                ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])))
        if not p22_loss and p22_result > 0:
            flow.append(Spacer(1, 6))
            flow.append(Paragraph(
                f"Freigrenze: {_money(p22_result)} von {_money(p22_fg)} - "
                + ("darunter, komplett steuerfrei" if not p22["exceeded"] else
                   f"erreicht/überschritten, GESAMTER Betrag steuerpflichtig: {_money(p22_taxable)}"),
                indent22))
            flow.append(Spacer(1, 2))
            pct_fg = float(min(p22_result, p22_fg) / p22_fg * 100) if p22_fg else 0
            flow.append(Table([[_bar(pct_fg, COL["par22"], width_mm=152)]],
                              colWidths=[165 * mm],
                              style=TableStyle([("LEFTPADDING", (0, 0), (-1, -1), 13),
                                                ("TOPPADDING", (0, 0), (-1, -1), 0),
                                                ("BOTTOMPADDING", (0, 0), (-1, -1), 0)])))

    flow.append(Spacer(1, 16))
    flow.append(HRFlowable(width="100%", color=LINE, thickness=0.7))
    flow.append(Spacer(1, 8))
    flow.append(Paragraph(
        "Die Zuordnung zu den Steuertöpfen bildet eine Auffassung ab, keine gesicherte "
        "Rechtslage – insbesondere die Einordnung von Krypto-Perpetuals als Termingeschäft "
        "nach § 20 EStG ist nicht abschließend geklärt. Vor Verwendung in einer "
        "Steuererklärung fachlich prüfen lassen. Dies ist keine Steuerberatung.",
        styles["note"]))
    return flow


def _group_header(styles, bucket_key, title, count):
    t = Table([[Paragraph(title, styles["groupHead"]),
                Paragraph(f"{count} Vorgänge",
                         ParagraphStyle("c", parent=styles["groupHead"], alignment=2,
                                       fontName="Helvetica", fontSize=8.5))]],
              colWidths=[133 * mm, 37 * mm])
    t.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), COL[bucket_key]),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (0, 0), 10),
        ("RIGHTPADDING", (1, 0), (1, 0), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 7),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
    ]))
    return t


def _rows_table(styles, rows_data):
    """rows_data: list of (date, desc, sub, value_str, taxable_bool_or_None)"""
    header = [Paragraph("Datum", styles["cellDim"]), Paragraph("Vorgang", styles["cellDim"]),
              Paragraph("Betrag", ParagraphStyle("h", parent=styles["cellDim"], alignment=2))]
    data = [header]
    for date, desc, sub, val in rows_data:
        cell = Paragraph(f"{desc}<br/><font color='#6B7484' size=7>{sub}</font>"
                         if sub else desc, styles["cell"])
        data.append([Paragraph(date, styles["cellDim"]), cell,
                     Paragraph(val, styles["cellNum"])])
    t = Table(data, colWidths=[18 * mm, 118 * mm, 34 * mm], repeatRows=1)
    t.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, LINE),
        ("LINEBELOW", (0, 1), (-1, -2), 0.4, LINE),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return t


def _disposal_reason(d):
    """Warum ist das eine Veraeusserung? Bei USDC meist kein Verkauf, sondern
    die Hingabe fuer Funding oder Gebuehren der Futures."""
    kind, tx = d.get("kind"), d.get("txType")
    if kind == "funding" or tx == "funding_fee":
        return "für Funding hingegeben"
    if kind == "fee":
        return "für Gebühr hingegeben"
    if tx == "withdrawal":
        return "an Dritte übertragen"
    if kind == "pnl":
        return "für Futures-Verlust hingegeben"
    return "verkauft/getauscht"


def _par23_rows(disposals):
    out = []
    for d in disposals:
        qty = TAX.native_text({"amount": d["qty"], "asset": d["asset"], "kind": "principal"})
        tage = "1 Tag" if d["held_days"] == 1 else f"{d['held_days']} Tage"
        sub = (f"Anschaffung {_day(d['acquired'])} · {tage} gehalten · "
               + ("steuerpflichtig" if d["taxable"] else "steuerfrei")
               + f"<br/>Anschaffungskosten {_money(d['cost_eur'])} · "
               f"Veräußerungspreis {_money(d['proceeds_eur'])}")
        if d.get("note"):
            from xml.sax.saxutils import escape
            sub += f" · {escape(d['note'])}"
        out.append((_day(d["sold"]), f"{qty} {_disposal_reason(d)}", sub,
                    _money(d["gain_eur"])))
    return out


def _native_str(native):
    # Jeder Teil beschriftet: "254,53305 USDC realisierter Gewinn ·
    # -6,87728496 USDC Gebühr" (siehe TAX.native_text)
    return " · ".join(TAX.native_text(n) for n in native)


def _all_rows(rows, tx_labels):
    out = []
    for r in rows:
        desc = tx_labels.get(r["txType"], r["txType"])
        sub = (r["note"] + " · " if r["note"] else "") + _native_str(r["native"])
        out.append((_day(r["date"]), desc, sub, _money(r["eur"])))
    return out


class _NumberedCanvas(Canvas):
    """Sammelt alle Seiten, bevor sie geschrieben werden - erst dann steht
    die Gesamtseitenzahl fest ('Seite X von Y' statt nur 'Seite X')."""

    def __init__(self, *args, footer_text="", **kwargs):
        Canvas.__init__(self, *args, **kwargs)
        self._saved_states = []
        self._footer_text = footer_text

    def showPage(self):
        self._saved_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._saved_states)
        for state in self._saved_states:
            self.__dict__.update(state)
            self._draw_footer(total)
            Canvas.showPage(self)
        Canvas.save(self)

    def _draw_logo(self, x, y, size):
        """App-Logo (Sechseck mit steigenden Balken) als Vektorgrafik.
        x/y = linke untere Ecke, size = Kantenlaenge in Punkt. Koordinaten
        wie in icons/logo.svg (64er-Raster, y nach unten)."""
        k = size / 64.0
        P = lambda px, py: (x + px * k, y + (64 - py) * k)
        self.saveState()
        self.setStrokeColor(LOGO_BLUE)
        self.setLineWidth(4.5 * k)
        self.setLineJoin(1)
        path = self.beginPath()
        pts = [(32, 8), (52, 20), (52, 44), (32, 56), (12, 44), (12, 20)]
        path.moveTo(*P(*pts[0]))
        for pt in pts[1:]:
            path.lineTo(*P(*pt))
        path.close()
        self.drawPath(path, stroke=1, fill=0)
        self.setFillColor(LOGO_GREEN)
        for bx, top, h in ((21, 36, 9), (29, 29, 16), (37, 22, 23)):
            x0, y0 = P(bx, top + h)
            self.roundRect(x0, y0, 6 * k, h * k, 1 * k, stroke=0, fill=1)
        self.restoreState()

    def _draw_header(self):
        w, h = A4
        size = 7.5 * mm
        x = w - 18 * mm - size
        self._draw_logo(x, h - 9.5 * mm - size, size)
        self.setFont("Helvetica-Bold", 8)
        self.setFillColor(INK)
        self.drawRightString(x - 2 * mm, h - 9.5 * mm - size / 2 - 1, "Krypto-Tracker")

    def _draw_footer(self, total):
        self._draw_header()
        page = self._pageNumber
        w, _h = A4
        self.setFont("Helvetica", 7.5)
        self.setFillColor(DIM)
        self.drawString(18 * mm, 10 * mm, self._footer_text)
        self.drawRightString(w - 18 * mm, 10 * mm, f"Seite {page} von {total}")
        self.setStrokeColor(LINE)
        self.setLineWidth(0.5)
        self.line(18 * mm, 13.5 * mm, w - 18 * mm, 13.5 * mm)


def _kv_table(styles, lines):
    t = Table([[Paragraph(l, styles["cell"]), Paragraph(v, styles["cellNum"])] for l, v in lines],
              colWidths=[125 * mm, 45 * mm])
    t.setStyle(TableStyle([
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, LINE),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
    ]))
    return t


def build_pdf(report, year, meta_text) -> bytes:
    styles = _styles()
    buf = BytesIO()
    footer_text = f"Krypto-Tracker · Steuerreport {year} · erstellt {report['generatedAt'][:16].replace('T',' ')}"
    doc = SimpleDocTemplate(buf, pagesize=A4,
                            leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=18 * mm, bottomMargin=22 * mm,
                            title=f"Steuerreport {year}")

    flow = _cover(report, year, meta_text, styles)
    flow.append(PageBreak())

    y = next(v for v in report["years"] if v["year"] == year)

    # Werte fuer die Steuererklaerung und Rechenweg (BMF 6.3.2025:
    # Verwendungsreihenfolge, Kurse und Zeitpunkte offenlegen).
    dc = y.get("declaration")
    if dc:
        flow.append(Paragraph(f"Werte für die Steuererklärung {year}", styles["h2"]))
        flow.append(Spacer(1, 4))
        def block(title, lines, hint=None):
            flow.append(Paragraph(title, styles["potname"]))
            flow.append(Spacer(1, 3))
            flow.append(_kv_table(styles, lines))
            if hint:
                flow.append(Spacer(1, 2))
                flow.append(Paragraph(hint, styles["note"]))
            flow.append(Spacer(1, 10))
        so = dc["so23"]
        block(so["label"], [
            (f"Veräußerungspreis ({so['count']} steuerpflichtige Abgänge)", _money(so["proceeds"])),
            ("Anschaffungskosten", _money(so["cost"])),
            ("Werbungskosten", _money(so["werbungskosten"])),
            ("Gewinn/Verlust", _money(so["gain"])),
            ("Freigrenze", "überschritten" if so["freigrenzeExceeded"] else "nicht überschritten"),
        ], so["hint"])
        s22 = dc["so22"]
        block(s22["label"], [
            ("Einnahmen", _money(s22["income"])),
            ("Werbungskosten", _money(s22["werbungskosten"])),
            ("Einkünfte", _money(s22["result"])),
            ("Freigrenze 256 €", "überschritten" if s22["freigrenzeExceeded"] else "nicht überschritten"),
        ])
        k = dc["kap20"]
        block(k["label"], [
            ("Gewinne aus Termingeschäften", _money(k["gains"])),
            ("Verluste aus Termingeschäften", _money(k["losses"])),
            ("Saldo", _money(k["result"])),
        ], k["hint"])
    if report.get("methodology"):
        flow.append(Paragraph("Rechenweg und Methoden", styles["h2"]))
        flow.append(Spacer(1, 4))
        for m in report["methodology"]:
            flow.append(Paragraph("• " + m, styles["note"]))
            flow.append(Spacer(1, 2))
    flow.append(PageBreak())

    # Eine einzige Buchungsliste je Steuertopf (vorher gab es die Liste
    # zweimal: einmal "gruppiert" und nochmal als "Anhang" - identischer
    # Inhalt bei §20/§22, nur bei §23 kam eine andere Sicht (nur die reinen
    # Veraeusserungen) dazu. Jetzt: eine Liste mit allen Buchungen je Topf,
    # bei §23 zusaetzlich eine kompakte FIFO-Detailtabelle direkt darunter -
    # das ist die einzige Stelle, an der eine zweite Tabelle echten
    # Mehrwert hat (berechneter Gewinn/Verlust statt nur Rohdaten).
    flow.append(Paragraph(f"Buchungen {year}, nach Steuertopf", styles["h2"]))
    flow.append(Spacer(1, 4))

    all_by_bucket = y.get("allByBucket", {})
    for bucket in TAX.ALL_BUCKETS:
        rows = all_by_bucket.get(bucket, [])
        flow.append(_group_header(styles, bucket, TAX.BUCKET_LABELS[bucket], len(rows)))
        if rows:
            flow.append(_rows_table(styles, _all_rows(rows, TAX.TX_TYPE_LABELS)))
        else:
            flow.append(Spacer(1, 4))
            flow.append(Paragraph("Keine Buchungen in diesem Jahr.", styles["note"]))

        if bucket == "par23":
            disposals = y["par23"]["disposals"]
            n = y["par23"]["count"] + y["par23"]["countTaxFree"]
            flow.append(Spacer(1, 8))
            flow.append(Paragraph(
                f"davon als Veräußerung erkannt (FIFO-Zuordnung Anschaffung → "
                f"Abgang): {n}", styles["potmeta"]))
            flow.append(Spacer(1, 4))
            if disposals:
                flow.append(_rows_table(styles, _par23_rows(disposals)))
            else:
                flow.append(Paragraph(
                    "Keine erkannten Veräußerungen - bisher wurde in diesem "
                    "Jahr nur angeschafft, nichts abgegeben.", styles["note"]))

        flow.append(Spacer(1, 14))

    def _canvasmaker(*args, **kwargs):
        return _NumberedCanvas(*args, footer_text=footer_text, **kwargs)

    doc.build(flow, canvasmaker=_canvasmaker)
    return buf.getvalue()


# --- Nachweise: Bestand zum Stichtag, Herkunftsnachweis ---------------------

def _num(v, places=8):
    """Menge im deutschen Format ohne ueberfluessige Nullen."""
    return TAX.native_text({"amount": v, "asset": "", "kind": "principal"}, places).strip()


def _grid(styles, header, rows, widths, num_cols=()):
    """Einfache Tabelle; Spalten in num_cols rechtsbuendig."""
    right = ParagraphStyle("r", parent=styles["cell"], alignment=2)
    head_r = ParagraphStyle("hr", parent=styles["cellDim"], alignment=2)
    data = [[Paragraph(h, head_r if i in num_cols else styles["cellDim"])
             for i, h in enumerate(header)]]
    for r in rows:
        data.append([Paragraph(str(c), right if i in num_cols else styles["cell"])
                     for i, c in enumerate(r)])
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
    t.setStyle(TableStyle([
        ("LINEBELOW", (0, 0), (-1, 0), 0.6, LINE),
        ("LINEBELOW", (0, 1), (-1, -1), 0.3, LINE),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 2), ("RIGHTPADDING", (0, 0), (-1, -1), 2),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return t


def _doc(title, footer):
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm,
                            topMargin=18 * mm, bottomMargin=22 * mm, title=title)

    def maker(*a, **k):
        return _NumberedCanvas(*a, footer_text=footer, **k)
    return buf, doc, maker


def build_holdings_pdf(h, meta_text="") -> bytes:
    """Bestandsnachweis zum Stichtag (z. B. 31.12.)."""
    styles = _styles()
    day = _day(h["date"])
    buf, doc, maker = _doc(f"Bestand Kryptowerte {day}",
                           f"Krypto-Tracker · Bestand zum {day} · erstellt "
                           f"{h['generatedAt'][:16].replace('T', ' ')}")
    f = [Paragraph("KRYPTOWERTE · BESTANDSNACHWEIS", styles["eyebrow"]),
         Paragraph(f"Bestand zum {day}", styles["title"]),
         Paragraph(meta_text or "Stand jeweils zum Tagesende (deutsche Zeit).", styles["sub"])]

    if h.get("blocked"):
        f.append(Paragraph("NACHWEIS NOCH NICHT BELASTBAR: Kurs- oder FIFO-Daten fehlen.", styles["warn"]))
        for warning in h.get("warnings", []):
            f.append(Paragraph(escape(warning), styles["warn"]))
    f.append(Paragraph("Bestand je Verwahrort", styles["h2"]))
    f.append(Spacer(1, 4))
    f.append(_grid(styles, ["Verwahrort", "Kryptowert", "Menge", "Kurs (EUR)", "Wert (EUR)"],
                   [(r["place"], r["asset"], _num(r["qty"]),
                     "–" if r["asset"] == "EUR" else (_money(r["rate"]) if r["rate"] else "–"),
                     _money(r["value"])) for r in h["rows"]],
                   [30, 30, 40, 32, 38], num_cols=(2, 3, 4)))
    f.append(Spacer(1, 6))
    f.append(_kv_table(styles, [("Gesamtwert zum Stichtag", _money(h["totalValue"]))]))
    unpriced = [a["asset"] for a in h["assets"] if not a.get("priced", True)]
    if unpriced:
        f.append(Spacer(1, 4))
        f.append(Paragraph(
            f"Achtung: Für {', '.join(unpriced)} lag kein EUR-Kurs vor – im Gesamtwert nicht "
            "enthalten. Bericht mit Internetverbindung erneut erzeugen.", styles["warn"]))
    f.append(Spacer(1, 12))

    f.append(Paragraph("Je Kryptowert mit Anschaffungskosten (FIFO)", styles["h2"]))
    f.append(Spacer(1, 4))
    rows = []
    for a in h["assets"]:
        if a["asset"] == "EUR":
            continue
        cost = a.get("cost")
        diff = (L.D(a["value"]) - L.D(cost)) if (cost not in (None, "") and a["priced"]) else None
        rows.append((a["asset"], _num(a["qty"]), _money(cost), _money(a["value"]),
                     _money(diff)))
    f.append(_grid(styles, ["Kryptowert", "Menge", "Anschaffungskosten", "Wert",
                            "nicht realisiert"], rows, [28, 40, 36, 33, 33], num_cols=(1, 2, 3, 4)))
    f.append(Spacer(1, 12))

    lots = [l for l in h["openLots"] if l["asset"] != "EUR"]
    if lots:
        f.append(Paragraph("Offene Anschaffungen (FIFO-Lots) zum Stichtag", styles["h2"]))
        f.append(Spacer(1, 4))
        f.append(_grid(styles, ["Anschaffung", "Kryptowert", "Menge", "Anschaffungskosten",
                                "Haltefrist endet"],
                       [(_day(l["acquired"]), l["asset"], _num(l["qty"]), _money(l["cost_eur"]),
                         ("abgelaufen" if l.get("tax_free") else _day(l["free_on"])))
                        for l in lots],
                       [28, 28, 40, 38, 36], num_cols=(2, 3)))
        f.append(Spacer(1, 10))

    notes = ["Bewertung zum EUR-Tageskurs des Stichtags (OKX). Anschaffungskosten nach FIFO "
             "je Wallet (OKX und Trezor), Gebühren eingerechnet.",
             "Offene Futures-Positionen: die hinterlegte Marge ist im USDC-Bestand enthalten, "
             "nicht realisierte Gewinne/Verluste der Positionen nicht."]
    if h.get("missingRates"):
        notes.append("Ohne Kurs: " + ", ".join(h["missingRates"]) + ".")
    for n in notes:
        f.append(Paragraph(n, styles["note"]))
        f.append(Spacer(1, 2))
    doc.build(f, canvasmaker=maker)
    return buf.getvalue()


def build_origin_pdf(o, meta_text="") -> bytes:
    """Herkunftsnachweis (Mittelherkunft) fuer Bank/Finanzamt."""
    styles = _styles()
    day = _day(o["until"])
    buf, doc, maker = _doc("Herkunftsnachweis Kryptowerte",
                           f"Krypto-Tracker · Herkunftsnachweis bis {day} · erstellt "
                           f"{o['generatedAt'][:16].replace('T', ' ')}")
    f = [Paragraph("KRYPTOWERTE · HERKUNFTSNACHWEIS", styles["eyebrow"]),
         Paragraph("Herkunft der Mittel", styles["title"]),
         Paragraph((meta_text + " · " if meta_text else "") + f"Zeitraum bis {day}", styles["sub"])]

    if o.get("blocked"):
        f.append(Paragraph("NACHWEIS NOCH NICHT BELASTBAR: Kurs-, Zuordnungs- oder FIFO-Daten fehlen.", styles["warn"]))
        for warning in o.get("warnings", []):
            f.append(Paragraph(escape(warning), styles["warn"]))
    # 1. Zusammenfassung / Abstimmung
    f.append(Paragraph("1. Zusammenfassung", styles["h2"]))
    f.append(Spacer(1, 4))
    lines = [("Eingezahlt in EUR (Bankkonto → OKX)", _money(o["sumIn"])),
             ("Außerhalb von OKX gekaufte Kryptowerte (auf Trezor übertragen, Kaufpreis)", _money(o["sumWallet"])),
             ("Ausgezahlt in EUR (OKX → Bankkonto)", _money(-L.D(o["sumOut"]))),
             ("Realisiertes Ergebnis (alle Jahre, siehe 4.)", _money(o["realized"])),
             ("Nicht realisiertes Ergebnis und Rundung", _money(o["unrealizedAndOther"])),
             (f"Wert am {day}", _money(o["valueNow"]))]
    f.append(_kv_table(styles, lines))
    f.append(Spacer(1, 4))
    unpriced = [a["asset"] for a in o["holdings"]["assets"] if not a.get("priced", True)]
    if unpriced:
        f.append(Paragraph(
            f"Achtung: Für {', '.join(unpriced)} lag zum {day} kein EUR-Kurs vor. Diese "
            "Bestände sind im Wert nicht enthalten, die Abstimmung ist daher unvollständig. "
            "Bericht mit Internetverbindung erneut erzeugen.", styles["warn"]))
        f.append(Spacer(1, 4))
    f.append(Paragraph(
        "Abstimmung: Eingezahlt + außerhalb von OKX gekaufte Kryptowerte − Ausgezahlt + realisiertes und "
        "nicht realisiertes Ergebnis = heutiger Wert. Die Mittel stammen damit aus den "
        "unter 2. aufgeführten Einzahlungen von eigenem Bankkonto, den unter 3. "
        "aufgeführten, außerhalb von OKX gekauften Kryptowerten sowie den Ergebnissen "
        "unter 4.", styles["note"]))
    f.append(Spacer(1, 12))

    # 2. Einzahlungen / Auszahlungen EUR
    f.append(Paragraph("2. Ein- und Auszahlungen in EUR", styles["h2"]))
    f.append(Spacer(1, 4))
    ein = [(_day(r["ts_utc"][:10]), "Einzahlung", r.get("note") or "OKX Funding",
            _money(r["amount"])) for r in o["eurIn"]]
    aus = [(_day(r["ts_utc"][:10]), "Auszahlung", r.get("note") or "OKX Funding",
            _money(r["amount"])) for r in o["eurOut"]]
    rows = sorted(ein + aus, key=lambda r: r[0][6:] + r[0][3:5] + r[0][:2])
    if rows:
        f.append(_grid(styles, ["Datum", "Vorgang", "Konto / Hinweis", "Betrag"], rows,
                       [26, 28, 80, 36], num_cols=(3,)))
    else:
        f.append(Paragraph("Keine EUR-Ein- oder Auszahlungen erfasst.", styles["note"]))
    f.append(Spacer(1, 12))

    # 3. Kryptowerte von außen
    f.append(Paragraph("3. Außerhalb von OKX gekaufte und übertragene Kryptowerte", styles["h2"]))
    f.append(Spacer(1, 4))
    def _origin(r):
        n = (r.get("note") or "").strip()
        src = f"Kauf bei {n}" if n and n != "Wallet-Bestand" else "Kauf außerhalb von OKX"
        return f"{src}, auf Trezor übertragen"
    rows = [(_day(r["ts_utc"][:10]), _origin(r), f"{_num(r['amount'])} {r['asset']}",
             _money(r["eur_value"])) for r in o["walletLots"]]
    rows += [(_day(r["ts_utc"][:10]), "Einzahlung zu OKX", f"{_num(r['amount'])} {r['asset']}", "–")
             for r in o["cryptoIn"]]
    rows += [(_day(r["ts_utc"][:10]), "Auszahlung von OKX", f"{_num(r['amount'])} {r['asset']}", "–")
             for r in o["cryptoOut"]]
    if rows:
        f.append(_grid(styles, ["Kaufdatum", "Vorgang", "Menge", "Kaufpreis"], rows,
                       [24, 64, 46, 36], num_cols=(2, 3)))
        f.append(Spacer(1, 3))
        f.append(Paragraph("Kaufdatum und Kaufpreis der außerhalb von OKX erworbenen Kryptowerte "
                           "laut eigener Aufstellung; die Kaufbelege der jeweiligen Börse können "
                           "auf Anfrage vorgelegt werden.", styles["note"]))
    else:
        f.append(Paragraph("Keine Kryptowerte von außen eingebracht oder abgezogen.", styles["note"]))
    f.append(Spacer(1, 12))

    # 4. Ergebnisse je Jahr
    f.append(Paragraph("4. Realisierte Ergebnisse je Jahr", styles["h2"]))
    f.append(Spacer(1, 4))
    f.append(_grid(styles, ["Jahr", "§ 23 EStG", "§ 20 EStG (Futures)", "§ 22 Nr. 3 EStG", "Summe"],
                   [(str(y["year"]), _money(y["par23"]), _money(y["par20"]), _money(y["par22"]),
                     _money(L.D(y["par23"]) + L.D(y["par20"]) + L.D(y["par22"])))
                    for y in o["years"]],
                   [20, 36, 40, 38, 36], num_cols=(1, 2, 3, 4)))
    f.append(Spacer(1, 3))
    f.append(Paragraph("§ 23 hier nur steuerpflichtige Veräußerungen; steuerfreie (nach Ablauf "
                       "der Haltefrist) sind im nicht realisierten Ergebnis bzw. im Bestand "
                       "enthalten. Details je Vorgang: Steuerreport des jeweiligen Jahres.",
                       styles["note"]))
    f.append(Spacer(1, 12))

    # 5. Bestand heute
    h = o["holdings"]
    f.append(Paragraph(f"5. Bestand am {day}", styles["h2"]))
    f.append(Spacer(1, 4))
    rows = [(r["place"], r["asset"], _num(r["qty"]), _money(r["value"])) for r in h["rows"]]
    for p in o.get("openPositions") or []:
        rows.append(("OKX", f"offene Position {p['instrument']}",
                     f"nicht realisiert {_num(p['upnlUsdc'], 2)} USDC"
                     + (" (geschätzt)" if p.get("estimate") else ""), _money(p["upnlEur"])))
    f.append(_grid(styles, ["Verwahrort", "Kryptowert", "Menge", "Wert (EUR)"], rows,
                   [30, 56, 48, 36], num_cols=(2, 3)))
    f.append(Spacer(1, 12))
    f.append(Paragraph(
        "Erstellt aus den Kontoauszügen (Exporte) der Börse OKX und dem dokumentierten "
        "Bestand der Hardware-Wallet. Die zugrunde liegenden Exportdateien können auf "
        "Anfrage vorgelegt werden.", styles["note"]))
    doc.build(f, canvasmaker=maker)
    return buf.getvalue()
