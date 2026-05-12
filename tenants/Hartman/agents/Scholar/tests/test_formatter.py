from __future__ import annotations

import io
import zipfile
from xml.etree import ElementTree as ET

from src.common.models import AbstractEN, ArticleBody, ArticleSection, AuthorInfo, Footnote, ReshitArticle, TitleBlock
from src.documents.formatter import format_docx

WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": WORD_NS}


def _make_article() -> ReshitArticle:
    return ReshitArticle(
        title_block=TitleBlock(
            title_he="בין אמונה למוסר",
            subtitle_he="עיון בשאלת הסמכות הדתית",
            title_en="Faith and Ethics",
            authors=[
                AuthorInfo(
                    name_he="נועה כהן",
                    name_en="Noa Cohen",
                    affiliation_he="מכון הרטמן",
                    affiliation_en="Shalom Hartman Institute",
                )
            ],
        ),
        acknowledgment="תודה למערכת ולעמיתים על הערותיהם המועילות.",
        body=ArticleBody(
            sectioning_system="hybrid",
            sections=[
                ArticleSection(
                    role="introduction",
                    header="מבוא",
                    text=(
                        "פסקה ראשונה עם הערה [^1].\n\n"
                        "[quote]ציטוט מרכזי עם הערה שנייה [^2].[/quote]\n\n"
                        "פסקה מסכמת ללא הערה."
                    ),
                )
            ],
        ),
        footnotes=[
            Footnote(number=1, text="הערת שוליים בעברית."),
            Footnote(number=2, text="An English citation in the note."),
        ],
        abstract_en=AbstractEN(
            text="This article argues that religious authority should be judged alongside moral responsibility."
        ),
    )


def _read_xml(docx_bytes: bytes, member: str) -> ET.Element:
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as archive:
        return ET.fromstring(archive.read(member))


def test_format_docx_injects_true_word_footnotes() -> None:
    article = _make_article()

    docx_bytes = format_docx(article)

    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as archive:
        names = set(archive.namelist())
        assert "word/footnotes.xml" in names
        assert "[Content_Types].xml" in names
        document_xml = archive.read("word/document.xml").decode("utf-8")

    assert "[^1]" not in document_xml
    assert "[^2]" not in document_xml
    assert "customMarkFollows" in document_xml
    assert "<w:footnoteReference" in document_xml

    footnotes_root = _read_xml(docx_bytes, "word/footnotes.xml")
    note_ids = {note.get(f"{{{WORD_NS}}}id") for note in footnotes_root.findall("w:footnote", NS)}
    note_text = "".join(footnotes_root.itertext())

    assert {"1", "2", "1000"}.issubset(note_ids)
    assert "הערת שוליים בעברית." in note_text
    assert "An English citation in the note." in note_text
    assert "תודה למערכת ולעמיתים על הערותיהם המועילות." in note_text


def test_format_docx_keeps_abstract_and_title_structure() -> None:
    article = _make_article()

    docx_bytes = format_docx(article)
    document_root = _read_xml(docx_bytes, "word/document.xml")
    text_content = " ".join(text for text in document_root.itertext() if text)

    assert "בין אמונה למוסר" in text_content
    assert "Faith and Ethics" in text_content
    assert "Abstract" in text_content
    assert "This article argues that religious authority should be judged" in text_content
