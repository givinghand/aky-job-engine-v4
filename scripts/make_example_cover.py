"""Draws examples/profile/cover.pdf, the cover page of the invented example candidate. The engine writes the contact lines
and the four specialisation words onto the places left free here."""

from __future__ import annotations

import io

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas

from aky_job_engine.settings import ROOT


def main() -> None:
    for name in ("Inter-Regular", "Inter-Medium", "InterDisplay-ExtraBold"):
        pdfmetrics.registerFont(TTFont(name, str(ROOT / "assets" / "fonts" / f"{name}.ttf")))
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=A4, invariant=1)
    height = A4[1]

    def text(x: float, down: float, words: str, font: str, size: float, colour: str) -> None:
        c.setFont(font, size)
        c.setFillColor(HexColor(colour))
        c.drawString(x, height - down, words)

    c.setFillColor(HexColor("#1B2A41"))
    c.rect(0, 0, *A4, stroke=0, fill=1)
    c.setFillColor(HexColor("#324A5F"))
    c.rect(0, 0, 14, height, stroke=0, fill=1)
    text(51, 180, "Alex Example", "InterDisplay-ExtraBold", 40, "#FFFFFF")
    text(51, 215, "Civil Engineer (BSc)", "Inter-Medium", 15, "#CCD6E0")
    text(51, 420, "Sample cover page. This person does not exist.", "Inter-Regular", 11, "#CCD6E0")
    text(51, 669.8, "Phone", "Inter-Regular", 10, "#94A3B8")
    text(51, 690.0, "E-mail", "Inter-Regular", 10, "#94A3B8")
    c.save()
    (ROOT / "examples" / "profile" / "cover.pdf").write_bytes(buf.getvalue())


if __name__ == "__main__":
    main()
