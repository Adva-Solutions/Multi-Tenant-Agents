"""Generate a combined certification PDF from test notes + RAI assessment."""

from fpdf import FPDF
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sanitize(text: str) -> str:
    return text.encode("latin-1", errors="replace").decode("latin-1")


def write_line(pdf: FPDF, line: str) -> None:
    """Write a single markdown line to the PDF, resetting position first."""
    pdf.set_x(15)
    line = sanitize(line.rstrip())

    if line.startswith("# "):
        pdf.set_font("Helvetica", "B", 14)
        pdf.multi_cell(0, 8, line[2:])
        pdf.set_font("Helvetica", "", 10)
    elif line.startswith("## "):
        pdf.ln(3)
        pdf.set_font("Helvetica", "B", 12)
        pdf.multi_cell(0, 7, line[3:])
        pdf.set_font("Helvetica", "", 10)
    elif line.startswith("### "):
        pdf.set_font("Helvetica", "BI", 11)
        pdf.multi_cell(0, 6, line[4:])
        pdf.set_font("Helvetica", "", 10)
    elif line.startswith("|"):
        clean = line.replace("|", "  ").strip()
        if clean and not all(c in "- " for c in clean):
            pdf.set_font("Helvetica", "", 8)
            # Use cell with truncation for table rows
            pdf.cell(0, 4, clean[:130], new_x="LMARGIN", new_y="NEXT")
            pdf.set_font("Helvetica", "", 10)
    elif line == "---":
        pdf.ln(2)
    elif line == "":
        pdf.ln(2)
    else:
        clean = line.replace("**", "").replace("*", "").replace("`", "")
        pdf.multi_cell(0, 5, clean)


def build_pdf() -> None:
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.set_margins(15, 15, 15)

    for md_file in ["docs/marketplace-test-notes.md", "docs/rai-impact-assessment.md"]:
        content = (ROOT / md_file).read_text(encoding="utf-8")
        pdf.add_page()
        pdf.set_font("Helvetica", "", 10)

        for line in content.split("\n"):
            try:
                write_line(pdf, line)
            except Exception:
                pdf.set_x(15)
                pdf.ln(3)

    out = ROOT / "docs" / "fhs-certification-notes.pdf"
    pdf.output(str(out))
    print(f"Created: {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    build_pdf()
