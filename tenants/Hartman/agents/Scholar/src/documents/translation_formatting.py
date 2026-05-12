"""Post-process Microsoft-translated documents for readable scholarly formatting."""

from __future__ import annotations

import io
import zipfile
from xml.etree import ElementTree as ET

import structlog

WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
NS = {"w": WORD_NS}
HEBREW_RANGE = ("\u0590", "\u05ff")

ET.register_namespace("w", WORD_NS)

logger = structlog.get_logger()


def normalize_translated_document_formatting(
    content_bytes: bytes,
    *,
    file_type: str,
    target_language: str,
) -> bytes:
    """Normalize translated document formatting before delivery.

    Microsoft Document Translation can preserve source alignment/justification in
    ways that make Hebrew output appear stretched or misaligned. For DOCX files,
    normalize paragraph direction and avoid full justification; non-DOCX formats
    are returned unchanged.
    """
    if file_type.strip().lower() != "docx":
        return content_bytes
    try:
        return _normalize_docx(content_bytes, target_language=target_language)
    except Exception as exc:
        logger.warning("translated_docx_formatting_failed", error=str(exc))
        return content_bytes


def _normalize_docx(content_bytes: bytes, *, target_language: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(content_bytes), "r") as source_zip:
        package = {name: source_zip.read(name) for name in source_zip.namelist()}

    changed = 0
    for member_name in list(package):
        if not _is_word_xml_part(member_name):
            continue
        updated, part_changed = _normalize_word_xml_part(
            package[member_name],
            target_language=target_language,
        )
        if part_changed:
            package[member_name] = updated
            changed += part_changed

    if not changed:
        return content_bytes

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as output_zip:
        for name, data in package.items():
            output_zip.writestr(name, data)
    logger.info("translated_docx_formatting_normalized", paragraphs_changed=changed)
    return buffer.getvalue()


def _is_word_xml_part(member_name: str) -> bool:
    if not member_name.startswith("word/") or not member_name.endswith(".xml"):
        return False
    basename = member_name.rsplit("/", 1)[-1]
    return basename in {
        "document.xml",
        "footnotes.xml",
        "endnotes.xml",
        "comments.xml",
    } or basename.startswith(("header", "footer"))


def _normalize_word_xml_part(xml_bytes: bytes, *, target_language: str) -> tuple[bytes, int]:
    root = ET.fromstring(xml_bytes)
    changed = 0
    target_is_hebrew = target_language.strip().lower().startswith(("he", "iw"))

    for paragraph in root.findall(".//w:p", NS):
        text = _paragraph_text(paragraph)
        if not text.strip():
            continue
        normalized_text = text.replace("\u00a0", " ")
        paragraph_is_hebrew = _contains_hebrew(normalized_text) or (
            target_is_hebrew and not _contains_latin(normalized_text)
        )
        if _normalize_paragraph(paragraph, rtl=paragraph_is_hebrew):
            changed += 1
        if normalized_text != text:
            _replace_paragraph_text(paragraph, text, normalized_text)
            changed += 1

    if not changed:
        return xml_bytes, 0
    return ET.tostring(root, encoding="utf-8", xml_declaration=True), changed


def _normalize_paragraph(paragraph: ET.Element, *, rtl: bool) -> bool:
    p_pr = paragraph.find("w:pPr", NS)
    if p_pr is None:
        p_pr = ET.Element(_w("pPr"))
        paragraph.insert(0, p_pr)

    changed = False
    desired_alignment = "right" if rtl else "left"

    jc = p_pr.find("w:jc", NS)
    if jc is None:
        jc = ET.SubElement(p_pr, _w("jc"))
        changed = True
    if jc.get(_w("val")) != desired_alignment:
        jc.set(_w("val"), desired_alignment)
        changed = True

    bidi = p_pr.find("w:bidi", NS)
    if rtl:
        if bidi is None:
            bidi = ET.SubElement(p_pr, _w("bidi"))
            changed = True
        if bidi.get(_w("val")) != "1":
            bidi.set(_w("val"), "1")
            changed = True
    elif bidi is not None:
        p_pr.remove(bidi)
        changed = True

    return changed


def _paragraph_text(paragraph: ET.Element) -> str:
    return "".join(text.text or "" for text in paragraph.findall(".//w:t", NS))


def _replace_paragraph_text(paragraph: ET.Element, old_text: str, new_text: str) -> None:
    if old_text == new_text:
        return
    remaining = new_text
    texts = paragraph.findall(".//w:t", NS)
    for index, text_node in enumerate(texts):
        original = text_node.text or ""
        if index == len(texts) - 1:
            text_node.text = remaining
        else:
            text_node.text = remaining[: len(original)]
            remaining = remaining[len(original) :]


def _contains_hebrew(text: str) -> bool:
    return any(HEBREW_RANGE[0] <= char <= HEBREW_RANGE[1] for char in text)


def _contains_latin(text: str) -> bool:
    return any(("A" <= char <= "Z") or ("a" <= char <= "z") for char in text)


def _w(local_name: str) -> str:
    return f"{{{WORD_NS}}}{local_name}"
