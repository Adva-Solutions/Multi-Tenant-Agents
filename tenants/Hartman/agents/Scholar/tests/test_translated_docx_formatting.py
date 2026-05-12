from __future__ import annotations

import io
import zipfile
from xml.etree import ElementTree as ET

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH

from src.documents.translation_formatting import normalize_translated_document_formatting

WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": WORD_NS}


def _w(local_name: str) -> str:
    return f"{{{WORD_NS}}}{local_name}"


def _make_docx() -> bytes:
    doc = Document()
    hebrew = doc.add_paragraph("שלום\u00a0עולם")
    hebrew.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    english = doc.add_paragraph("Citation in English")
    english.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    buffer = io.BytesIO()
    doc.save(buffer)
    return buffer.getvalue()


def _document_root(docx_bytes: bytes) -> ET.Element:
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as archive:
        return ET.fromstring(archive.read("word/document.xml"))


def test_normalize_translated_docx_formatting_removes_justification_and_sets_direction() -> None:
    normalized = normalize_translated_document_formatting(
        _make_docx(),
        file_type="docx",
        target_language="he",
    )

    paragraphs = _document_root(normalized).findall(".//w:p", NS)
    assert len(paragraphs) == 2

    hebrew_properties = paragraphs[0].find("w:pPr", NS)
    assert hebrew_properties is not None
    assert hebrew_properties.find("w:jc", NS).get(_w("val")) == "right"
    assert hebrew_properties.find("w:bidi", NS).get(_w("val")) == "1"
    assert "שלום עולם" in "".join(paragraphs[0].itertext())

    english_properties = paragraphs[1].find("w:pPr", NS)
    assert english_properties is not None
    assert english_properties.find("w:jc", NS).get(_w("val")) == "left"
    assert english_properties.find("w:bidi", NS) is None


def test_normalize_translated_document_formatting_leaves_non_docx_bytes_unchanged() -> None:
    pdf_bytes = b"%PDF translated output"

    assert (
        normalize_translated_document_formatting(
            pdf_bytes,
            file_type="pdf",
            target_language="he",
        )
        == pdf_bytes
    )
