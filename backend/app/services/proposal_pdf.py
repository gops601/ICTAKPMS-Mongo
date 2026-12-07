"""Project-proposal helpers: fill the proposal fields from the Excel/CSV project template, and render them as a formatted PDF."""
import io
import re
from datetime import datetime, timezone
from html import escape
from html.parser import HTMLParser

from app.services import problem_service
from app.services.import_service import ProblemStatementImporter, _map_columns, read_upload
from app.utils.errors import AppError

DIFFICULTIES = problem_service.DIFFICULTIES
_BULLET = re.compile(r"^\s*(?:[-*•●])\s+(.*)$")
_NUMBER = re.compile(r"^\s*\d+[.)]\s+(.*)$")


# --------------------------------------------------------------- template -> form fields
def _cell_to_html(text):
    """Plain cell text -> simple HTML: blank-line separated paragraphs, '-'/'1.' lines become lists, line breaks are kept."""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return ""
    if "<" in text and re.search(r"</?(p|ul|ol|li|br|strong|b|em|i|h\d)\b", text, re.I):      # already HTML (the shelf allows it)
        return problem_service.sanitize_html(text)
    out = []
    for block in re.split(r"\n\s*\n", text):
        lines = [l for l in block.split("\n") if l.strip()]
        if lines and all(_BULLET.match(l) for l in lines):
            out.append("<ul>" + "".join(f"<li>{escape(_BULLET.match(l).group(1))}</li>" for l in lines) + "</ul>")
        elif lines and all(_NUMBER.match(l) for l in lines):
            out.append("<ol>" + "".join(f"<li>{escape(_NUMBER.match(l).group(1))}</li>" for l in lines) + "</ol>")
        else:
            out.append("<p>" + "<br>".join(escape(l.strip()) for l in lines) + "</p>")
    return problem_service.sanitize_html("".join(out))


def parse_template(filename, content):
    """Read the filled project template (.xlsx / .csv, first filled row) and return the proposal form values."""
    df = read_upload(filename, content)
    columns = ProblemStatementImporter().columns(None)
    mapping, _, ignored = _map_columns(df, columns)
    if not mapping:
        raise AppError("This file does not look like the project template. Download the template, fill it in and upload it again.", 422)
    row = None
    for _, r in df.iterrows():
        if any(str(r.get(h, "")).strip() for h in mapping.values()):
            row = r
            break
    if row is None:
        raise AppError("The template has no filled row. Fill in at least the title and description.", 422)
    get = lambda key: str(row.get(mapping[key], "")).strip() if key in mapping else ""
    difficulty = get("difficulty").lower()
    out = {"title": get("title")[:255], "difficulty": difficulty if difficulty in DIFFICULTIES else "medium",
           "estimated_duration": get("estimated_duration")[:60]}
    for key in problem_service.RICH_FIELDS:
        out[key] = _cell_to_html(get(key))
    filled = [problem_service.FIELD_LABELS[k] for k in problem_service.RICH_FIELDS if out[k]]
    if out["title"]:
        filled.insert(0, "Title")
    return {"values": out, "filled": filled, "ignored_columns": [str(h) for h in ignored]}


# ------------------------------------------------------------------------ HTML -> PDF
class _Markup(HTMLParser):
    """Turns the sanitised rich text into reportlab blocks: ('p'|'li'|'h'|'quote'|'code', markup, number-or-None)."""
    INLINE = {"strong": "b", "b": "b", "em": "i", "i": "i", "u": "u"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks, self.buf, self.lists, self.kind, self.in_a, self.pre = [], [], [], "p", False, False

    def _flush(self, kind=None, number=None):
        text = "".join(self.buf).strip()
        self.buf = []
        if text:
            self.blocks.append((kind or self.kind, text, number))

    def handle_starttag(self, tag, attrs):
        if tag in self.INLINE:
            self.buf.append(f"<{self.INLINE[tag]}>")
        elif tag == "a":
            href = dict(attrs).get("href") or ""
            self.in_a = True
            self.buf.append(f'<a href="{escape(href, quote=True)}" color="#0a819f">' if href else "<u>")
        elif tag == "br":
            self.buf.append("<br/>")
        elif tag in ("ul", "ol"):
            self._flush()
            self.lists.append([tag, 0])
        elif tag == "li":
            self._flush()
            self.kind = "li"
            if self.lists:
                self.lists[-1][1] += 1
        elif tag in ("h1", "h2", "h3", "h4"):
            self._flush()
            self.kind = "h"
        elif tag == "blockquote":
            self._flush()
            self.kind = "quote"
        elif tag == "pre":
            self._flush()
            self.kind, self.pre = "code", True
        elif tag in ("p", "tr", "table", "hr"):
            self._flush()
            self.kind = "li" if self.lists and tag == "p" else "p"

    def handle_endtag(self, tag):
        if tag in self.INLINE:
            self.buf.append(f"</{self.INLINE[tag]}>")
        elif tag == "a":
            self.buf.append("</a>" if self.in_a and any("<a " in b for b in self.buf) else "</u>")
            self.in_a = False
        elif tag in ("p", "li", "h1", "h2", "h3", "h4", "blockquote", "pre", "tr"):
            number = None
            if tag == "li" and self.lists:
                number = self.lists[-1][1] if self.lists[-1][0] == "ol" else 0
            self._flush(number=number)
            self.kind, self.pre = ("li" if self.lists else "p"), False
        elif tag in ("ul", "ol"):
            self._flush()
            if self.lists:
                self.lists.pop()
            self.kind = "li" if self.lists else "p"
        elif tag in ("td", "th"):
            self.buf.append(" &nbsp;|&nbsp; ")

    def handle_data(self, data):
        self.buf.append(escape(data if self.pre else re.sub(r"\s+", " ", data)))

    def result(self):
        self._flush()
        return self.blocks


def html_blocks(html):
    parser = _Markup()
    parser.feed(html or "")
    parser.close()
    return parser.result()


def proposal_pdf(title, difficulty, duration, fields, meta=None):
    """Formatted PDF of a project proposal. `fields` maps field key -> sanitised HTML; `meta` is a list of (label, value)."""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import HRFlowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    teal = colors.HexColor("#0a819f")
    base = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=base["BodyText"], fontSize=10, leading=14, spaceAfter=4)
    li = ParagraphStyle("li", parent=body, leftIndent=14, bulletIndent=2, spaceAfter=2)
    quote = ParagraphStyle("quote", parent=body, leftIndent=12, textColor=colors.HexColor("#475569"))
    code = ParagraphStyle("code", parent=body, fontName="Courier", fontSize=8.5, leading=11, backColor=colors.HexColor("#f1f5f9"))
    sub = ParagraphStyle("sub", parent=body, fontName="Helvetica-Bold", textColor=colors.HexColor("#0f172a"))
    h_title = ParagraphStyle("title", parent=base["Title"], fontSize=20, leading=25, alignment=0, textColor=colors.HexColor("#0f172a"))
    h_sec = ParagraphStyle("sec", parent=base["Heading2"], fontSize=12.5, leading=16, textColor=teal, spaceBefore=10, spaceAfter=3)
    small = ParagraphStyle("small", parent=body, fontSize=9, leading=12)
    label = ParagraphStyle("label", parent=small, fontName="Helvetica-Bold", textColor=colors.HexColor("#334155"))

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=20 * mm, rightMargin=20 * mm, topMargin=18 * mm, bottomMargin=18 * mm,
                            title=f"Project proposal - {title}", author="ICT Academy of Kerala")
    story = [Paragraph("PROJECT PROPOSAL", ParagraphStyle("kicker", parent=small, textColor=teal, fontName="Helvetica-Bold", letterSpacing=1)),
             Paragraph(escape(title or "Untitled project"), h_title),
             HRFlowable(width="100%", thickness=1.2, color=teal, spaceBefore=2, spaceAfter=8)]
    rows = [("Difficulty", (difficulty or "medium").title()), ("Estimated duration", duration or "-")] + [(k, v) for k, v in (meta or []) if v]
    cells = [[Paragraph(escape(str(k)), label), Paragraph(escape(str(v)), small)] for k, v in rows]
    pairs = [cells[i] + (cells[i + 1] if i + 1 < len(cells) else [Paragraph("", small)] * 2) for i in range(0, len(cells), 2)]
    table = Table(pairs, colWidths=[30 * mm, 55 * mm, 30 * mm, 55 * mm])
    table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cbd5e1")), ("BACKGROUND", (0, 0), (0, -1), colors.HexColor("#eef8fb")),
                               ("BACKGROUND", (2, 0), (2, -1), colors.HexColor("#eef8fb")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)]))
    story += [table, Spacer(1, 4 * mm)]

    any_section = False
    for key in problem_service.RICH_FIELDS:
        blocks = html_blocks(fields.get(key))
        if not blocks:
            continue
        any_section = True
        parts = [Paragraph(escape(problem_service.FIELD_LABELS[key]), h_sec)]
        for kind, markup, number in blocks[:1]:
            parts.append(_flowable(kind, markup, number, body, li, quote, code, sub))
        story.append(KeepTogether(parts))
        for kind, markup, number in blocks[1:]:
            story.append(_flowable(kind, markup, number, body, li, quote, code, sub))
    if not any_section:
        story.append(Paragraph("No details have been entered yet.", body))

    stamp = datetime.now(timezone.utc).strftime("%d %b %Y")

    def footer(canvas, d):
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(colors.grey)
        canvas.drawString(20 * mm, 10 * mm, f"ICT Academy of Kerala  |  Generated {stamp}")
        canvas.drawRightString(A4[0] - 20 * mm, 10 * mm, f"Page {d.page}")

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def _flowable(kind, markup, number, body, li, quote, code, sub):
    from reportlab.platypus import Paragraph, Preformatted
    if kind == "li":
        return Paragraph(markup, li, bulletText=f"{number}." if number else "•")
    if kind == "h":
        return Paragraph(markup, sub)
    if kind == "quote":
        return Paragraph(markup, quote)
    if kind == "code":
        return Paragraph(markup.replace("<br/>", "\n").replace("\n", "<br/>"), code)
    return Paragraph(markup, body)
