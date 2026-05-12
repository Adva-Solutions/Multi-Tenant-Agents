"""Tests for document text extraction (DOCX and PDF)."""

from __future__ import annotations

import io

import pytest

from src.documents.extractor import detect_language, extract_text, ExtractedDocument


class TestLanguageDetection:
    def test_hebrew_text(self):
        assert detect_language("זהו טקסט בעברית לבדיקה") == "hebrew"

    def test_english_text(self):
        assert detect_language("This is an English text for testing") == "english"

    def test_mixed_text(self):
        result = detect_language("This text contains some עברית words in it")
        assert result in ("mixed", "english")

    def test_empty_text(self):
        assert detect_language("") == "english"

    def test_mostly_hebrew_with_english_citations(self):
        text = "הרמב\"ם כתב בהלכות יסודי התורה (Maimonides, Laws) כי קידוש השם הוא מצוה חשובה"
        assert detect_language(text) == "hebrew"


class TestDocxExtraction:
    def test_extract_simple_docx(self):
        """Test extraction from a programmatically created DOCX."""
        from docx import Document

        doc = Document()
        doc.add_heading("Introduction", level=1)
        doc.add_paragraph("This is the first paragraph.")
        doc.add_heading("Analysis", level=2)
        doc.add_paragraph("This is analysis text.")

        buffer = io.BytesIO()
        doc.save(buffer)
        buffer.seek(0)

        result = extract_text(buffer.getvalue(), "docx")

        assert isinstance(result, ExtractedDocument)
        assert "first paragraph" in result.raw_text
        assert "analysis text" in result.raw_text
        assert result.language == "english"
        assert len(result.sections) >= 2

    def test_extract_hebrew_docx(self):
        """Test extraction from a Hebrew DOCX."""
        from docx import Document

        doc = Document()
        doc.add_heading("מבוא", level=1)
        doc.add_paragraph("זהו פסקה ראשונה בעברית.")
        doc.add_heading("פרק א", level=2)
        doc.add_paragraph("טקסט נוסף בעברית.")

        buffer = io.BytesIO()
        doc.save(buffer)
        buffer.seek(0)

        result = extract_text(buffer.getvalue(), "docx")

        assert result.language == "hebrew"
        assert "פסקה ראשונה" in result.raw_text

    def test_extract_empty_docx(self):
        """Test extraction from an empty DOCX."""
        from docx import Document

        doc = Document()
        buffer = io.BytesIO()
        doc.save(buffer)
        buffer.seek(0)

        result = extract_text(buffer.getvalue(), "docx")
        assert result.raw_text == ""
        assert result.page_count >= 1


class TestPdfExtraction:
    def test_unsupported_file_type(self):
        with pytest.raises(ValueError, match="Unsupported file type"):
            extract_text(b"test", "mp4")


class TestPptxExtraction:
    def test_extract_simple_pptx(self):
        """Test extraction from a programmatically created PPTX with title, body and notes."""
        from pptx import Presentation
        from pptx.util import Inches

        prs = Presentation()
        title_slide_layout = prs.slide_layouts[0]
        slide = prs.slides.add_slide(title_slide_layout)
        slide.shapes.title.text = "Kiddush HaShem"
        slide.placeholders[1].text = "Sanctification of the Name in modern Israel"
        slide.notes_slide.notes_text_frame.text = "Frame the question historically."

        bullet_layout = prs.slide_layouts[1]
        slide2 = prs.slides.add_slide(bullet_layout)
        slide2.shapes.title.text = "Sources"
        body = slide2.placeholders[1]
        body.text = "Mishnah Berurah"
        body.text_frame.add_paragraph().text = "Rambam, Yesodei HaTorah"

        buffer = io.BytesIO()
        prs.save(buffer)
        buffer.seek(0)

        result = extract_text(buffer.getvalue(), "pptx")

        assert isinstance(result, ExtractedDocument)
        assert result.page_count == 2
        assert len(result.sections) == 2
        assert result.sections[0]["heading"] == "Kiddush HaShem"
        assert "Sanctification of the Name" in result.sections[0]["text"]
        assert "[Notes]" in result.sections[0]["text"]
        assert "Frame the question historically" in result.sections[0]["text"]
        assert result.sections[1]["heading"] == "Sources"
        assert "Mishnah Berurah" in result.sections[1]["text"]
        assert "Rambam" in result.sections[1]["text"]
        assert "Kiddush HaShem" in result.raw_text
        assert "Sources" in result.raw_text

    def test_extract_hebrew_pptx(self):
        from pptx import Presentation

        prs = Presentation()
        slide = prs.slides.add_slide(prs.slide_layouts[0])
        slide.shapes.title.text = "קידוש השם"
        slide.placeholders[1].text = "מסה על המושג בעת המודרנית"

        buffer = io.BytesIO()
        prs.save(buffer)
        buffer.seek(0)

        result = extract_text(buffer.getvalue(), "pptx")
        assert result.language == "hebrew"
        assert "קידוש השם" in result.raw_text
