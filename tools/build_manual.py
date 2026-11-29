"""Build the user-manual PDF from README.md, so the two always match.

Usage (needs reportlab: pip install reportlab):
    python tools/build_manual.py README.md Reveal-CLI-User-Manual.pdf

Handles the Markdown the README uses: headings, paragraphs, bullet and
numbered lists, tables, fenced code, block quotes (including GitHub's
> [!WARNING] callout), inline code, bold, italics and links.
"""
import re
import sys
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.platypus import KeepTogether, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

SRC = sys.argv[1] if len(sys.argv) > 1 else "README.md"
OUT = sys.argv[2] if len(sys.argv) > 2 else "Reveal-CLI-User-Manual.pdf"

INK = colors.HexColor("#1F2933")
ACCENT = colors.HexColor("#3D5A40")
MUTED = colors.HexColor("#5F6B76")
CODEBG = colors.HexColor("#F3F4F1")
RULE = colors.HexColor("#D5D9D2")
WARNBG = colors.HexColor("#FBF3E4")
WARNBR = colors.HexColor("#D9A441")
NOTEBG = colors.HexColor("#EEF3EC")

ss = getSampleStyleSheet()
BODY = ParagraphStyle("body", parent=ss["Normal"], fontName="Helvetica", fontSize=10.5, leading=14.5,
                      textColor=INK, spaceAfter=6)
SMALL = ParagraphStyle("small", parent=BODY, fontSize=9.5, leading=12.5, spaceAfter=0)
H1 = ParagraphStyle("h1", parent=BODY, fontName="Helvetica-Bold", fontSize=17, leading=21, textColor=ACCENT,
                    spaceBefore=4, spaceAfter=8, keepWithNext=1)
H2 = ParagraphStyle("h2", parent=BODY, fontName="Helvetica-Bold", fontSize=13, leading=17, spaceBefore=12,
                    spaceAfter=4, keepWithNext=1)
H3 = ParagraphStyle("h3", parent=BODY, fontName="Helvetica-Bold", fontSize=10.5, leading=14, textColor=MUTED,
                    spaceBefore=6, spaceAfter=2, keepWithNext=1)
CODE = ParagraphStyle("code", parent=BODY, fontName="Courier", fontSize=8.4, leading=11, spaceAfter=0,
                      alignment=TA_LEFT)
BULLET = ParagraphStyle("bullet", parent=BODY, leftIndent=14, bulletIndent=3, spaceAfter=3)
TITLE = ParagraphStyle("title", parent=BODY, fontName="Helvetica-Bold", fontSize=28, leading=33, textColor=ACCENT)
SUB = ParagraphStyle("sub", parent=BODY, fontSize=12.5, leading=17, textColor=MUTED)
W = 6.5 * inch


def inline(text: str) -> str:
    """Markdown inline -> ReportLab mini-HTML."""
    parts = re.split(r"(`[^`]+`)", text)
    out = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) > 1:
            out.append(f"<font name='Courier'>{escape(part[1:-1])}</font>")
            continue
        t = escape(part)
        t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", lambda m: m.group(1) if not m.group(2).startswith("http")
                   else f"<link href='{m.group(2)}' color='#3D5A40'>{m.group(1)}</link>", t)
        t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
        t = re.sub(r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])", r"<i>\1</i>", t)
        out.append(t)
    return "".join(out).replace("\\|", "|")


def code_block(lines):
    rows = ["&nbsp;" * (len(ln) - len(ln.lstrip(" "))) + escape(ln.lstrip(" ")) for ln in lines]
    t = Table([[Paragraph("<br/>".join(rows) or "&nbsp;", CODE)]], colWidths=[W])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), CODEBG), ("BOX", (0, 0), (-1, -1), 0.5, RULE),
                           ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                           ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return t


def callout(paras, warn=False):
    cell = [Paragraph(inline(p), SMALL) if not p.startswith("•") else
            Paragraph(inline(p[1:].strip()), ParagraphStyle("cb", parent=SMALL, leftIndent=10, bulletIndent=0),
                      bulletText="•") for p in paras]
    t = Table([[cell]], colWidths=[W])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), WARNBG if warn else NOTEBG),
                           ("LINEBEFORE", (0, 0), (0, -1), 3, WARNBR if warn else ACCENT),
                           ("LEFTPADDING", (0, 0), (-1, -1), 9), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                           ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return t


def md_table(rows):
    cells = [[c.strip() for c in re.split(r"(?<!\\)\|", r.strip().strip("|"))] for r in rows]
    cells = [r for r in cells if not all(re.fullmatch(r":?-{2,}:?", c) for c in r)]
    n = max(len(r) for r in cells)
    if n == 2:
        longest = max(len(re.sub(r"[`*]", "", r[0])) for r in cells[1:]) if len(cells) > 1 else 0
        first = 3.0 * inch if longest > 34 else 2.2 * inch
        widths = [first, W - first]
    else:
        widths = [W / n] * n
    data = []
    for i, r in enumerate(cells):
        r = r + [""] * (n - len(r))
        data.append([Paragraph(("<b>%s</b>" % inline(c)) if i == 0 else inline(c), SMALL) for c in r])
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, 0), 0.8, INK), ("LINEBELOW", (0, 1), (-1, -1), 0.3, RULE),
                           ("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (-1, -1), 4),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 4),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]))
    return t


def build():
    lines = open(SRC, encoding="utf-8").read().splitlines()
    story, i = [], 0
    intro, title_done = None, False
    cover_done = False

    def heading_with(next_flowable):
        """Keep a run of headings on the same page as the block after them."""
        heads = []
        while story and isinstance(story[-1], Paragraph) and story[-1].style.name in ("h1", "h2", "h3"):
            heads.insert(0, story.pop())
        story.append(KeepTogether(heads + [next_flowable]))

    while i < len(lines):
        ln = lines[i]
        s = ln.strip()
        if not title_done and s.startswith("# "):
            title_done = True
            i += 1
            continue
        if title_done and intro is None and s and not s.startswith(("#", ">", "-", "|", "```")):
            intro = s
            story += [Spacer(1, 0.55 * inch), Paragraph("Reveal CLI", TITLE),
                      Paragraph("User manual for <font name='Courier'>reveal</font>, an unofficial command-line tool "
                                "for Tactacam Reveal cellular trail cameras", SUB), Spacer(1, 0.15 * inch),
                      Paragraph(inline(intro), SMALL), Spacer(1, 0.2 * inch)]
            i += 1
            continue
        if s.startswith("```"):
            buf = []
            i += 1
            while i < len(lines) and not lines[i].strip().startswith("```"):
                buf.append(lines[i])
                i += 1
            i += 1
            heading_with(code_block(buf))
            story.append(Spacer(1, 7))
            continue
        if s.startswith(">"):
            buf = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip()[1:].strip())
                i += 1
            warn = bool(buf) and buf[0].upper().startswith("[!WARNING]")
            if warn:
                buf = buf[1:]
            paras, cur = [], []
            for b in buf:
                if not b:
                    if cur:
                        paras.append(" ".join(cur))
                        cur = []
                elif b.startswith("- "):
                    if cur:
                        paras.append(" ".join(cur))
                        cur = []
                    paras.append("• " + b[2:])
                else:
                    cur.append(b)
            if cur:
                paras.append(" ".join(cur))
            story.append(callout(paras, warn=warn or any("careful" in p.lower() for p in paras[:1])))
            story.append(Spacer(1, 8))
            continue
        if s.startswith("|"):
            buf = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                buf.append(lines[i])
                i += 1
            heading_with(md_table(buf))
            story.append(Spacer(1, 8))
            continue
        if s.startswith("## "):
            text = s[3:]
            if text == "Contents":
                story.append(Paragraph("Contents", H3))
                i += 1
                while i < len(lines) and not lines[i].strip().startswith("---"):
                    m = re.match(r"\d+\.\s+\[(.+?)\]", lines[i].strip())
                    if m:
                        num = lines[i].strip().split(".")[0]
                        story.append(Paragraph(f"{num}. {escape(m.group(1))}", SMALL))
                    i += 1
                story.append(PageBreak())
                cover_done = True
                continue
            story.append(Paragraph(inline(text), H1))
            i += 1
            continue
        if s.startswith("### "):
            t = s[4:]
            t = re.sub(r"`([^`]+)`", r"<font name='Courier-Bold'>\1</font>", escape(t).replace("&lt;", "<")
                       if False else t)
            story.append(Paragraph(inline(s[4:]).replace("name='Courier'", "name='Courier-Bold'"), H2))
            i += 1
            continue
        if s.startswith("#### "):
            story.append(Paragraph(inline(s[5:]), H3))
            i += 1
            continue
        if re.match(r"^(-|\d+\.)\s", s):
            while i < len(lines) and re.match(r"^\s*(-|\d+\.)\s", lines[i]):
                item = re.sub(r"^\s*(-|\d+\.)\s+", "", lines[i])
                bullet = "•" if lines[i].strip().startswith("-") else lines[i].strip().split(".")[0] + "."
                i += 1
                while i < len(lines) and lines[i].startswith("  ") and lines[i].strip() and \
                        not re.match(r"^\s*(-|\d+\.)\s", lines[i]):
                    item += " " + lines[i].strip()
                    i += 1
                story.append(Paragraph(inline(item), BULLET, bulletText=bullet))
            story.append(Spacer(1, 3))
            continue
        if s in ("---", "") :
            i += 1
            continue
        buf = [s]
        i += 1
        while i < len(lines) and lines[i].strip() and not re.match(r"^(#|>|\||```|-\s|\d+\.\s|---)", lines[i].strip()):
            buf.append(lines[i].strip())
            i += 1
        story.append(Paragraph(inline(" ".join(buf)), BODY))
    return story


def decorate(canvas, doc):
    canvas.saveState()
    if doc.page > 1:
        canvas.setFont("Helvetica", 8)
        canvas.setFillColor(MUTED)
        canvas.drawString(inch, 0.55 * inch, "Reveal CLI — User Manual")
        canvas.drawRightString(7.5 * inch, 0.55 * inch, f"Page {doc.page}")
        canvas.setStrokeColor(RULE)
        canvas.setLineWidth(0.5)
        canvas.line(inch, 0.7 * inch, 7.5 * inch, 0.7 * inch)
    canvas.restoreState()


doc = SimpleDocTemplate(OUT, pagesize=letter, leftMargin=inch, rightMargin=inch, topMargin=0.85 * inch,
                        bottomMargin=0.9 * inch, title="Reveal CLI User Manual", author="reveal_cli",
                        subject="User manual for the unofficial Tactacam Reveal command-line tool")
doc.build(build(), onFirstPage=decorate, onLaterPages=decorate)
print("wrote", OUT)
