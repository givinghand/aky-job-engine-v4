"""CV and letter files in the look of the master CV (V18): its own cover page plus the two inner pages.

`cover.pdf` of the profile is page 1 of the master without the phone, the e-mail and the four specialisation words, which
are drawn back here at the master's positions. The master files are never opened for writing."""

from __future__ import annotations

import copy
import io
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape  # nosec B406

from docx import Document
from docx.enum.text import WD_TAB_ALIGNMENT
from docx.opc.constants import RELATIONSHIP_TYPE
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ContentStream
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import HRFlowable, KeepTogether, Paragraph, SimpleDocTemplate, Spacer

from ..models import CvDoc, Line, Role
from ..pipelines.compose import FOCUS_HEADING, upper
from ..settings import ROOT, data, profile_dir

INK, TEXT, TEAL, MUTED, RULE, ACCENT = "#071320", "#1F2937", "#137A6B", "#526273", "#D6E0E8", "#B88454"
LEFT = 38.25
COVER_COLOURS = (("#5EEAD4", "#94B9D6"), ("#CBD5E1", "#94B9D6"))  # word and slash, first and second row
BAR = f'&nbsp; <font color="{ACCENT}">|</font> &nbsp;'


def cover_file() -> Path:
    return profile_dir() / "cover.pdf"


@lru_cache
def _fonts() -> None:
    for name in (
        "Inter-Regular",
        "Inter-Medium",
        "Inter-SemiBold",
        "Inter-Bold",
        "InterDisplay-Bold",
        "InterDisplay-ExtraBold",
    ):
        pdfmetrics.registerFont(TTFont(name, str(ROOT / "assets" / "fonts" / f"{name}.ttf")))


def _style(
    size: float, font: str = "Inter-Regular", color: str = INK, lead: float = 1.36, **kw: float
) -> ParagraphStyle:
    return ParagraphStyle(
        f"s{size}{font}{color}{sorted(kw.items())}",
        fontName=font,
        fontSize=size,
        leading=size * lead,
        textColor=HexColor(color),
        **kw,
    )


def _semi(text: str) -> str:
    return f'<font name="Inter-Bold" color="{INK}">{escape(text)}</font>'


class _Bullet(Paragraph):
    """A drawn dot instead of a bullet character, so text extraction returns only words."""

    def draw(self) -> None:
        super().draw()
        self.canv.setFillColor(HexColor(TEAL))
        self.canv.circle(3, self.height - self.style.fontSize * 0.72, 1.5, stroke=0, fill=1)


def _linked(text: str, links: dict[str, str]) -> str:
    out = escape(text)
    for shown, url in links.items():
        out = re.sub(
            rf"(?<![\w/]){re.escape(shown)}",
            f'<link href="{escape(url)}"><font color="{TEAL}">{shown}</font></link>',
            out,
        )
    return out


def body_pdf(doc: CvDoc, size: float = 10, squeeze: float = 1.0) -> bytes:
    _fonts()
    lead = 1.335 * squeeze
    body, story = _style(size, color=TEXT, lead=lead), []
    rule = lambda before, after: HRFlowable(  # noqa: E731
        width="100%", thickness=0.75, color=HexColor(RULE), spaceBefore=before * squeeze, spaceAfter=after * squeeze
    )

    def section(title: str) -> None:
        head = f'<font name="Inter-Bold" color="{TEAL}">{escape(title.upper())}</font>'
        story.append(Spacer(1, 7 * squeeze))
        story.append(Paragraph(head, _style(size, lead=lead, letterSpacing=0.6, keepWithNext=1)))
        story.append(rule(2.5, 3))

    def bullet(b: Line) -> Paragraph:
        text = f"{_semi(b.heading + ':')} {escape(b.text)}"
        return _Bullet(text, _style(size, color=TEXT, lead=lead, leftIndent=12.4, spaceAfter=1))

    def pair(p: tuple[str, str], after: float = 1.6) -> Paragraph:
        return Paragraph(
            f"{_semi(p[0] + ':')} {_linked(p[1], doc.links)}", _style(size, color=TEXT, lead=lead, spaceAfter=after)
        )

    def role(r: Role) -> list:  # type: ignore[type-arg]
        head = Paragraph(
            f'<font name="InterDisplay-Bold">{escape(r.title)}</font>{BAR}<font name="Inter-SemiBold" color="{TEAL}">{escape(r.dates)}</font>',
            _style(size, lead=lead, spaceBefore=4 * squeeze),
        )
        return [
            KeepTogether(
                [
                    head,
                    Paragraph(escape(r.line), _style(size, color=MUTED, lead=lead, spaceAfter=1.2)),
                    bullet(r.bullets[0]),
                ]
            ),
            *(bullet(b) for b in r.bullets[1:]),
        ]

    headline = " | ".join(x for x in (upper(doc.target), doc.headline) if x)
    contact = BAR.join(
        f'<link href="{escape(u)}"><font color="{TEXT}">{escape(t)}</font></link>' if u else escape(t)
        for t, u in doc.contact
    )
    story += [
        Paragraph(escape(doc.name), _style(18.5, "InterDisplay-ExtraBold", lead=1.3, leftIndent=10)),
        Paragraph(escape(headline), _style(size, "Inter-Bold", TEAL, lead=1.45 * squeeze)),
        Paragraph(contact, _style(size, color=MUTED, lead=1.5 * squeeze)),
        rule(5, 0),
    ]
    section("Summary")
    summary = re.sub(r"\*\*(.+?)\*\*", lambda m: _semi(m[1]), escape(doc.summary))
    target = f"Target role: {_semi(doc.target)}. " if doc.target else ""
    if doc.role_note:
        note = " ".join(escape(x.text) for x in doc.role_note)
        story.append(Paragraph(target + note, _style(size, color=TEXT, lead=lead, spaceAfter=3 * squeeze)))
        target = ""
    story.append(Paragraph(target + summary, body))
    section("Core Competencies & Skills")
    for name, items in doc.competencies:
        story.append(pair((name, ", ".join([*items, *doc.added.get(name, [])]) + ".")))
    if doc.focus_terms:
        story.append(pair((FOCUS_HEADING, ", ".join(doc.focus_terms) + ".")))
    section("Selected Commercial & Project Controls Impact")
    story.extend(bullet(b) for b in doc.impacts)
    section("Work Experience")
    for r in doc.roles:
        story.extend(role(r))
    section("Education & Certifications")
    story.extend(
        Paragraph(
            BAR.join(
                [
                    re.sub(r"^([^—]+)", lambda m: _semi(m[1].rstrip()) + " ", escape(e.split(" | ")[0])),
                    escape(e.split(" | ")[1]),
                ]
            ),
            _style(size, color=TEXT, lead=lead, spaceAfter=1.6),
        )
        for e in doc.education
    )
    story.append(pair(doc.credentials))
    section("Systems, Languages & Product Initiatives")
    story += [pair(doc.systems), pair(doc.languages), pair(doc.initiative)]
    return _build(story, doc.name, "CV", tailored_footer(doc.footer), first_page=2, bar=True)


def tailored_footer(footer: str) -> str:
    """A CV made for one posting does not call itself the master."""
    return re.sub(r"\bMASTER\s+", "", footer)


FOOT_BAND = 30.0  # points from the bottom of the cover where V18 prints "MASTER CURRICULUM VITAE · month year"


def _mul(a: list[float], b: list[float]) -> list[float]:
    return [
        a[0] * b[0] + a[1] * b[2],
        a[0] * b[1] + a[1] * b[3],
        a[2] * b[0] + a[3] * b[2],
        a[2] * b[1] + a[3] * b[3],
        a[4] * b[0] + a[5] * b[2] + b[4],
        a[4] * b[1] + a[5] * b[3] + b[5],
    ]


def drop_foot_text(writer: PdfWriter) -> int:
    """Takes the text of the footer line out of page 1 (glyphs and all, so no reader finds it). Returns how many."""
    page = writer.pages[0]
    contents = page.get_contents()
    if contents is None:
        return 0
    stream = ContentStream(contents, writer)
    unit = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    ctm, saved, line, at, lead = unit, [], unit, unit, 0.0
    keep, dropped = [], 0
    for args, op in stream.operations:
        if op == b"q":
            saved.append(ctm)
        elif op == b"Q" and saved:
            ctm = saved.pop()
        elif op == b"cm":
            ctm = _mul([float(x) for x in args], ctm)
        elif op == b"BT":
            line = at = unit
        elif op == b"Tm":
            line = at = [float(x) for x in args]
        elif op in (b"Td", b"TD"):
            line = at = _mul([1, 0, 0, 1, float(args[0]), float(args[1])], line)
            lead = -float(args[1]) if op == b"TD" else lead
        elif op == b"TL":
            lead = float(args[0])
        elif op in (b"T*", b"'", b'"'):
            line = at = _mul([1, 0, 0, 1, 0, -lead], line)
        if op in (b"Tj", b"TJ", b"'", b'"') and _mul(at, ctm)[5] < FOOT_BAND:
            dropped += 1
            continue
        keep.append((args, op))
    if dropped:
        stream.operations = keep
        page.replace_contents(stream)
    return dropped


def cover_pdf(doc: CvDoc, foot: str = "") -> bytes:
    """The V18 cover with the contact lines and the specialisation words drawn back in place."""
    _fonts()
    height = float(PdfReader(cover_file()).pages[0].mediabox.height)
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=(A4[0], height), invariant=1)
    for row, (word, slash) in enumerate(COVER_COLOURS):
        x, y = 51.0, height - (282.8 + 18 * row)
        for i, term in enumerate(doc.cover_focus[row]):
            if i:
                c.setFont("Inter-Regular", 10)
                c.setFillColor(HexColor(slash), alpha=0.6)
                c.drawString(x + 7.5, y, "/")
                x += 18.9
            c.setFont("Inter-Bold", 10)
            c.setFillColor(HexColor(word), alpha=1)
            c.drawString(x, y, term, charSpace=1.3)
            x += c.stringWidth(term, "Inter-Bold", 10) + 1.3 * len(term)
    c.setFont("Inter-Medium", 10)
    c.setFillColor(HexColor("#8DE0D6"), alpha=1)
    for prefix, y in (("tel:", 669.8), ("mailto:", 690.0)):
        for text, url in doc.contact:
            if url.startswith(prefix):
                c.drawString(130.4, height - y, text)
                c.linkURL(url, (130.4, height - y - 3, 130.4 + c.stringWidth(text, "Inter-Medium", 10), height - y + 9))
    if foot:
        c.setFont("Inter-Regular", 8)
        c.setFillColor(HexColor("#6B7C90"), alpha=1)
        c.drawString(51.0, 18.4, foot, charSpace=1.5)
    c.save()
    return buf.getvalue()


def cv_pdf(doc: CvDoc, size: float = 10, squeeze: float = 1.0) -> bytes:
    """Cover plus body. The cover is part of every CV."""
    out = PdfWriter(clone_from=PdfReader(cover_file()))
    foot = ""
    if drop_foot_text(out):
        date = doc.footer.rsplit("|", 1)[-1].strip()
        foot = f"CURRICULUM VITAE  ·  {date}"
    overlay = PdfReader(io.BytesIO(cover_pdf(doc, foot))).pages[0]
    out.pages[0].merge_page(overlay)
    for page in PdfReader(io.BytesIO(body_pdf(doc, size, squeeze))).pages:
        out.add_page(page)
    out.compress_identical_objects()
    out.metadata = {"/Title": f"{doc.name} CV", "/Author": doc.name}
    buf = io.BytesIO()
    out.write(buf)
    return buf.getvalue()


def _build(story: list, name: str, kind: str, footer: str, first_page: int = 0, bar: bool = False) -> bytes:  # type: ignore[type-arg]
    """`first_page` numbers the pages as V18 does ("2 / 3"); 0 leaves the number out."""

    def render(total: int) -> tuple[bytes, int]:
        buf = io.BytesIO()

        def foot(c, d) -> None:  # type: ignore[no-untyped-def]
            c.saveState()
            c.setStrokeColor(HexColor(RULE))
            c.setLineWidth(0.75)
            c.line(LEFT, 34.5, A4[0] - 38, 34.5)
            c.setFont("Inter-Regular", 10)
            c.setFillColor(HexColor("#64748B"))
            c.drawString(LEFT, 20.7, footer, charSpace=0.8)
            if first_page:
                c.drawRightString(A4[0] - 38, 20.7, f"{d.page + first_page - 1} / {total}")
            if bar and d.page == 1:
                for i in range(15):
                    mix = i / 14
                    c.setFillColorRGB(*(a + (b - a) * mix for a, b in ((0.07, 0.79), (0.48, 0.54), (0.42, 0.29))))
                    c.rect(LEFT, 812.5 - i, 3, 1.05, stroke=0, fill=1)
            c.restoreState()

        doc = SimpleDocTemplate(
            buf,
            pagesize=A4,
            leftMargin=LEFT - 6,  # the frame adds 6 points of its own
            rightMargin=32,
            topMargin=20,
            bottomMargin=32,
            title=f"{name} {kind}",
            author=name,
            invariant=1,
        )
        doc.build(copy.deepcopy(story), onFirstPage=foot, onLaterPages=foot)
        return buf.getvalue(), doc.page

    raw, pages = render(first_page + 1)
    total = pages + first_page - 1
    return raw if not first_page or total == first_page + 1 else render(total)[0]


def letter_pdf(doc: CvDoc, lines: list[Line]) -> bytes:
    _fonts()
    body = _style(10, lead=1.5, spaceAfter=9)
    story = [
        Paragraph(f'<font color="{TEAL}">|</font> {escape(doc.name)}', _style(17, "InterDisplay-ExtraBold", lead=1.25)),
        Paragraph(
            BAR.join(f'<link href="{escape(u)}">{escape(t)}</link>' if u else escape(t) for t, u in doc.contact),
            _style(9),
        ),
        HRFlowable(width="100%", thickness=0.6, color=HexColor(RULE), spaceBefore=6, spaceAfter=16),
    ]
    story += [Paragraph(escape(x.text).replace("\n", "<br/>"), body) for x in lines]
    return _build(story, doc.name, "Cover Letter", f"{data('writing')['footer_name']} | COVER LETTER")


def _link(par, text: str, url: str) -> None:  # type: ignore[no-untyped-def]
    rid = par.part.relate_to(url, RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
    link, run, t = OxmlElement("w:hyperlink"), OxmlElement("w:r"), OxmlElement("w:t")
    link.set(qn("r:id"), rid)
    t.text = text
    run.append(t)
    link.append(run)
    par._p.append(link)


def _docx(doc: CvDoc) -> tuple:  # type: ignore[type-arg]
    d = Document()
    sec = d.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(1.6)
    sec.top_margin = sec.bottom_margin = Cm(1.4)
    normal = d.styles["Normal"]
    normal.font.name, normal.font.size = "Calibri", Pt(10)
    normal.paragraph_format.space_after = Pt(2)
    d.core_properties.author = d.core_properties.title = doc.name
    p = d.add_paragraph()
    r = p.add_run(doc.name)
    r.bold, r.font.size = True, Pt(18)
    c = d.add_paragraph()
    for i, (text, url) in enumerate(doc.contact):
        if i:
            c.add_run(" | ")
        if url:
            _link(c, text, url)
        else:
            c.add_run(text)
    return d, p


def _bytes(d) -> bytes:  # type: ignore[no-untyped-def]
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def cv_docx(doc: CvDoc) -> bytes:
    d, _ = _docx(doc)
    teal = RGBColor.from_string(TEAL[1:])

    def section(title: str) -> None:
        h = d.add_heading(title, level=2)
        h.paragraph_format.space_before, h.paragraph_format.space_after = Pt(7), Pt(2)
        for run in h.runs:
            run.font.color.rgb, run.font.size, run.font.name = teal, Pt(11), "Calibri"

    def rich(head: str, text: str, style: str | None = None) -> None:
        par = d.add_paragraph(style=style)
        par.add_run(f"{head}: ").bold = True
        par.add_run(text)
        par.paragraph_format.space_after = Pt(1)

    line = d.add_paragraph()
    run = line.add_run(" | ".join(x for x in (upper(doc.target), doc.headline) if x))
    run.bold, run.font.color.rgb = True, teal
    section("Summary")
    par = d.add_paragraph()
    if doc.target:
        par.add_run("Target role: ")
        par.add_run(doc.target).bold = True
        par.add_run(". ")
    if doc.role_note:
        par.add_run(" ".join(x.text for x in doc.role_note))
        par = d.add_paragraph()
    for i, part in enumerate(doc.summary.split("**")):
        par.add_run(part).bold = bool(i % 2)
    section("Core Competencies & Skills")
    for name, items in doc.competencies:
        rich(name, ", ".join([*items, *doc.added.get(name, [])]) + ".")
    if doc.focus_terms:
        rich(FOCUS_HEADING, ", ".join(doc.focus_terms) + ".")
    section("Selected Commercial & Project Controls Impact")
    for b in doc.impacts:
        rich(b.heading, b.text, "List Bullet")
    section("Work Experience")
    for r in doc.roles:
        par = d.add_paragraph()
        par.paragraph_format.tab_stops.add_tab_stop(Cm(17.8), WD_TAB_ALIGNMENT.RIGHT)
        par.paragraph_format.keep_with_next = True
        par.add_run(r.title).bold = True
        par.add_run(f"\t{r.dates}")
        d.add_paragraph(r.line).paragraph_format.keep_with_next = True
        for b in r.bullets:
            rich(b.heading, b.text, "List Bullet")
    section("Education & Certifications")
    for e in doc.education:
        d.add_paragraph(e)
    rich(*doc.credentials)
    section("Systems, Languages & Product Initiatives")
    for pair in (doc.systems, doc.languages, doc.initiative):
        rich(*pair)
    return _bytes(d)


def letter_docx(doc: CvDoc, lines: list[Line]) -> bytes:
    d, _ = _docx(doc)
    for x in lines:
        d.add_paragraph(x.text).paragraph_format.space_after = Pt(9)
    return _bytes(d)


def _norm(text: str) -> str:
    return re.sub(r"[\s\u00ad-]+", "", unicodedata.normalize("NFC", text))


def pdf_text(raw: bytes) -> str:
    return _norm(" ".join(p.extract_text() or "" for p in PdfReader(io.BytesIO(raw)).pages))


def names(raw: bytes, words: list[str]) -> bool:
    """Does the finished file itself say these? Spacing and letter case do not matter."""
    text = pdf_text(raw).casefold()
    return all(_norm(w).casefold() in text for w in words)


def check_pdf(raw: bytes, expected: list[str], max_pages: int) -> list[str]:
    reader = PdfReader(io.BytesIO(raw))
    pages = [p.extract_text() or "" for p in reader.pages]
    # Drop the footer so a sentence that crosses the page break still reads as one.
    foot = re.escape(data("writing")["footer_name"]) + r" \|[^\n]*\n?(\d ?/ ?\d)?"
    text = _norm(" ".join(re.sub(foot, "", p) for p in pages))
    errors = [] if len(pages) <= max_pages else ["TOO_MANY_PAGES"]
    if any(_norm(x) not in text for x in expected):
        errors.append("TEXT_LOST")
    if "\ufffd" in text or "■" in text:
        errors.append("GLYPH_LOST")
    return errors


def check_docx(raw: bytes, expected: list[str]) -> list[str]:
    d = Document(io.BytesIO(raw))
    text = _norm(" ".join("".join(t.text or "" for t in p._p.iter(qn("w:t"))) for p in d.paragraphs))
    return [] if all(_norm(x) in text for x in expected) else ["DOCX_TEXT_LOST"]


def links(raw: bytes) -> set[str]:
    out = set()
    for page in PdfReader(io.BytesIO(raw)).pages:
        for a in page.get("/Annots") or []:
            uri = (a.get_object().get("/A") or {}).get("/URI")
            if uri:
                out.add(str(uri))
    return out
