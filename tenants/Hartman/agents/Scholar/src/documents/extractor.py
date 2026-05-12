"""Text extraction from DOCX, PDF, PPTX, and TXT files.

Preserves heading hierarchy and footnotes for DOCX.
Extracts text with page boundaries for PDF.
Extracts slide text and speaker notes for PPTX.
Falls back to OCR for scanned PDFs (placeholder for Azure AI Document Intelligence).

All sync extraction runs via asyncio.to_thread to avoid blocking the event loop.
"""

from __future__ import annotations

import asyncio
import io
import re

import structlog

logger = structlog.get_logger()


class ExtractedDocument:
    """Result of text extraction from a document."""

    def __init__(
        self,
        raw_text: str,
        sections: list[dict],
        language: str,
        page_count: int,
        footnotes: list[str],
    ) -> None:
        self.raw_text = raw_text
        self.sections = sections
        self.language = language
        self.page_count = page_count
        self.footnotes = footnotes


def detect_language(text: str) -> str:
    """Detect document language by Hebrew character ratio."""
    if not text:
        return "english"
    hebrew_chars = sum(1 for c in text if "\u0590" <= c <= "\u05FF" or "\uFB1D" <= c <= "\uFB4F")
    total = len(text.strip())
    if total == 0:
        return "english"
    ratio = hebrew_chars / total
    if ratio > 0.3:
        return "hebrew"
    elif ratio > 0.05:
        return "mixed"
    return "english"


def _extract_docx_sync(file_bytes: bytes) -> ExtractedDocument:
    """Extract text from a DOCX file (sync — runs in thread)."""
    from docx import Document

    doc = Document(io.BytesIO(file_bytes))

    sections: list[dict] = []
    current_section: dict | None = None
    paragraphs_text: list[str] = []

    for para in doc.paragraphs:
        style_name = (para.style.name or "").lower()
        text = para.text.strip()
        if not text:
            continue

        if "heading" in style_name:
            level = 1
            match = re.search(r"heading\s*(\d)", style_name)
            if match:
                level = int(match.group(1))

            if current_section:
                sections.append(current_section)
            current_section = {"heading": text, "text": "", "level": level}
            paragraphs_text.append(text)
        else:
            if current_section:
                current_section["text"] += text + "\n\n"
            paragraphs_text.append(text)

    if current_section:
        sections.append(current_section)

    table_texts: list[str] = []
    for table in doc.tables:
        for row in table.rows:
            cells = [cell.text.strip() for cell in row.cells if cell.text.strip()]
            if cells:
                table_texts.append(" | ".join(cells))

    raw_text_parts = paragraphs_text + table_texts
    raw_text = "\n\n".join(part for part in raw_text_parts if part)

    footnotes: list[str] = []
    if hasattr(doc, "footnotes") and doc.footnotes:
        for footnote in doc.footnotes:
            fn_text = "".join(p.text for p in footnote.paragraphs).strip()
            if fn_text:
                footnotes.append(fn_text)

    if not sections:
        sections = [{"heading": "", "text": raw_text, "level": 0}]

    language = detect_language(raw_text)
    page_count = max(1, len(raw_text) // 3000)

    logger.info(
        "docx_extracted",
        sections=len(sections),
        chars=len(raw_text),
        footnotes=len(footnotes),
        language=language,
    )

    return ExtractedDocument(
        raw_text=raw_text,
        sections=sections,
        language=language,
        page_count=page_count,
        footnotes=footnotes,
    )


def _extract_pdf_sync(file_bytes: bytes) -> ExtractedDocument:
    """Extract text from a PDF file (sync — runs in thread)."""
    import pdfplumber

    pdf = pdfplumber.open(io.BytesIO(file_bytes))
    pages_text: list[str] = []

    for page in pdf.pages:
        text = page.extract_text() or ""
        pages_text.append(text)

    raw_text = "\n\n".join(pages_text)
    page_count = len(pdf.pages)
    pdf.close()

    stripped = raw_text.strip()
    if len(stripped) < 100 and page_count > 0:
        logger.warning("pdf_low_text", chars=len(stripped), pages=page_count)

    language = detect_language(raw_text)
    sections: list[dict] = [{"heading": "", "text": raw_text, "level": 0}]

    logger.info(
        "pdf_extracted",
        pages=page_count,
        chars=len(raw_text),
        language=language,
    )

    return ExtractedDocument(
        raw_text=raw_text,
        sections=sections,
        language=language,
        page_count=page_count,
        footnotes=[],
    )


def _extract_pptx_sync(file_bytes: bytes) -> ExtractedDocument:
    """Extract text from a PPTX file (sync — runs in thread).

    Each slide becomes its own section. Speaker notes are appended after
    the slide body so the LLM gets the speaker's intent, not just the
    bullet titles. Tables on slides are flattened to pipe-separated rows.
    """
    from pptx import Presentation

    prs = Presentation(io.BytesIO(file_bytes))

    sections: list[dict] = []
    raw_parts: list[str] = []

    for idx, slide in enumerate(prs.slides, start=1):
        title_text = ""
        if slide.shapes.title and slide.shapes.title.has_text_frame:
            title_text = (slide.shapes.title.text or "").strip()

        body_lines: list[str] = []
        for shape in slide.shapes:
            if shape == slide.shapes.title:
                continue
            if shape.has_text_frame:
                for para in shape.text_frame.paragraphs:
                    text = (para.text or "").strip()
                    if text:
                        body_lines.append(text)
            if shape.has_table:
                for row in shape.table.rows:
                    cells = [
                        (cell.text or "").strip()
                        for cell in row.cells
                        if (cell.text or "").strip()
                    ]
                    if cells:
                        body_lines.append(" | ".join(cells))

        notes_text = ""
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame:
            notes_text = (slide.notes_slide.notes_text_frame.text or "").strip()

        heading = title_text or f"Slide {idx}"
        body = "\n".join(body_lines).strip()

        section_text_parts = []
        if body:
            section_text_parts.append(body)
        if notes_text:
            section_text_parts.append(f"[Notes]\n{notes_text}")
        section_text = "\n\n".join(section_text_parts)

        sections.append({"heading": heading, "text": section_text, "level": 1})

        slide_block = [f"# {heading}"]
        if body:
            slide_block.append(body)
        if notes_text:
            slide_block.append(f"[Notes]\n{notes_text}")
        raw_parts.append("\n\n".join(slide_block))

    raw_text = "\n\n".join(raw_parts)
    page_count = max(1, len(prs.slides))
    language = detect_language(raw_text)

    if not sections:
        sections = [{"heading": "", "text": raw_text, "level": 0}]

    logger.info(
        "pptx_extracted",
        slides=page_count,
        chars=len(raw_text),
        language=language,
    )

    return ExtractedDocument(
        raw_text=raw_text,
        sections=sections,
        language=language,
        page_count=page_count,
        footnotes=[],
    )


def _extract_txt_sync(file_bytes: bytes) -> ExtractedDocument:
    """Extract text from a plain text file (sync — runs in thread)."""
    raw_text = file_bytes.decode("utf-8", errors="replace")
    language = detect_language(raw_text)
    page_count = max(1, len(raw_text) // 3000)

    logger.info("txt_extracted", chars=len(raw_text), language=language)

    return ExtractedDocument(
        raw_text=raw_text,
        sections=[{"heading": "", "text": raw_text, "level": 0}],
        language=language,
        page_count=page_count,
        footnotes=[],
    )


def extract_text(file_bytes: bytes, file_type: str) -> ExtractedDocument:
    """Extract text from a document based on file type (sync API for backward compat)."""
    if file_type == "docx":
        return _extract_docx_sync(file_bytes)
    elif file_type == "pdf":
        return _extract_pdf_sync(file_bytes)
    elif file_type == "pptx":
        return _extract_pptx_sync(file_bytes)
    elif file_type == "txt":
        return _extract_txt_sync(file_bytes)
    else:
        raise ValueError(
            f"Unsupported file type: {file_type}. Expected 'docx', 'pdf', 'pptx', or 'txt'."
        )


async def extract_text_async(file_bytes: bytes, file_type: str) -> ExtractedDocument:
    """Extract text from a document without blocking the event loop.

    Runs the CPU-bound parsing (pdfplumber, python-docx, python-pptx) in a
    thread pool via asyncio.to_thread so other async tasks can proceed
    concurrently.
    """
    return await asyncio.to_thread(extract_text, file_bytes, file_type)
