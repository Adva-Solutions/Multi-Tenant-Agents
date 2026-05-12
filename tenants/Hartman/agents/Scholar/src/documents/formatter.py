"""Article output formatting — converts ReshitArticle JSON to .docx.

Also handles saving output back to SharePoint via Graph API.
"""

from __future__ import annotations

import io
import re
import zipfile
from dataclasses import dataclass, field
from xml.etree import ElementTree as ET

import httpx
import structlog
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt

from src.common.models import ReshitArticle

logger = structlog.get_logger()

WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
PACKAGE_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"
OFFICE_REL_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
CONTENT_TYPES_NS = "http://schemas.openxmlformats.org/package/2006/content-types"

NS = {
    "w": WORD_NS,
    "rel": PACKAGE_REL_NS,
    "r": OFFICE_REL_NS,
    "ct": CONTENT_TYPES_NS,
}

HEBREW_RE = re.compile(r"[\u0590-\u05FF]")
FOOTNOTE_MARKER_RE = re.compile(r"\[\^(\d+)\]")
PLACEHOLDER_PREFIX = "__HARTMAN_FOOTNOTE_"
ACKNOWLEDGMENT_KEY = 0

ET.register_namespace("w", WORD_NS)
ET.register_namespace("r", OFFICE_REL_NS)


@dataclass(frozen=True)
class FootnoteSpec:
    """One real Word footnote we need to inject into the OOXML package."""

    key: int
    text: str
    footnote_id: int
    custom_mark: str | None = None


@dataclass
class FootnoteRenderState:
    """Tracks placeholder runs so they can later become Word footnote references."""

    specs: dict[int, FootnoteSpec] = field(default_factory=dict)
    placeholder_to_key: dict[str, int] = field(default_factory=dict)
    counter: int = 1

    def register(self, key: int, text: str, *, custom_mark: str | None = None) -> str:
        if key not in self.specs:
            footnote_id = 1000 if custom_mark else key
            self.specs[key] = FootnoteSpec(
                key=key,
                text=text,
                footnote_id=footnote_id,
                custom_mark=custom_mark,
            )
        token = f"{PLACEHOLDER_PREFIX}{self.counter}__"
        self.placeholder_to_key[token] = key
        self.counter += 1
        return token


def format_docx(article: ReshitArticle) -> bytes:
    """Convert a ReshitArticle to a polished .docx file."""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc = Document()
    footnote_state = FootnoteRenderState()
    footnotes = _build_footnote_lookup(article)

    _configure_document(doc)
    _add_title_block(doc, article, footnote_state, footnotes)
    _add_body(doc, article, footnote_state, footnotes)
    _add_english_abstract(doc, article)

    buffer = io.BytesIO()
    doc.save(buffer)
    docx_bytes = buffer.getvalue()

    if footnote_state.specs:
        docx_bytes = _inject_word_footnotes(docx_bytes, footnote_state)

    logger.info(
        "docx_formatted",
        sections=len(article.body.sections),
        footnotes=len(footnote_state.specs),
        has_acknowledgment=ACKNOWLEDGMENT_KEY in footnote_state.specs,
    )

    return docx_bytes


def _configure_document(doc: object) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    for section in doc.sections:
        section.top_margin = Inches(1.0)
        section.bottom_margin = Inches(1.0)
        section.left_margin = Inches(1.0)
        section.right_margin = Inches(1.0)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "David"
    normal_style.font.size = Pt(12)
    normal_style.paragraph_format.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    normal_style.paragraph_format.line_spacing = 1.15
    normal_style.paragraph_format.space_after = Pt(8)


def _build_footnote_lookup(article: ReshitArticle) -> dict[int, str]:
    footnotes = {note.number: note.text.strip() for note in article.footnotes if note.text.strip()}

    acknowledgment_text = article.acknowledgment.strip()
    if acknowledgment_text:
        footnotes[ACKNOWLEDGMENT_KEY] = acknowledgment_text

    return footnotes


def _add_title_block(
    doc: object,
    article: ReshitArticle,
    footnote_state: FootnoteRenderState,
    footnotes: dict[int, str],
) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    title_paragraph = doc.add_paragraph()
    title_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_paragraph_direction(title_paragraph, rtl=True)
    _set_paragraph_spacing(title_paragraph, line_spacing=1.0, space_after=Pt(6))

    title_run = title_paragraph.add_run(article.title_block.title_he or article.title_block.title_en)
    _apply_run_format(title_run, font_name="David", size=Pt(18), bold=True, rtl=True)

    if ACKNOWLEDGMENT_KEY in footnotes:
        token = footnote_state.register(
            ACKNOWLEDGMENT_KEY,
            footnotes[ACKNOWLEDGMENT_KEY],
            custom_mark="*",
        )
        title_paragraph.add_run(token)

    if article.title_block.subtitle_he:
        subtitle = doc.add_paragraph()
        subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_paragraph_direction(subtitle, rtl=True)
        _set_paragraph_spacing(subtitle, line_spacing=1.0, space_after=Pt(10))
        run = subtitle.add_run(article.title_block.subtitle_he)
        _apply_run_format(run, font_name="David", size=Pt(14), rtl=True)

    for author in article.title_block.authors:
        author_paragraph = doc.add_paragraph()
        author_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_paragraph_direction(author_paragraph, rtl=True)
        _set_paragraph_spacing(author_paragraph, line_spacing=1.0, space_after=Pt(3))
        author_run = author_paragraph.add_run(author.name_he or author.name_en)
        _apply_run_format(author_run, font_name="David", size=Pt(12), rtl=bool(author.name_he))

        if author.affiliation_he:
            author_paragraph.add_run("\n")
            affiliation_run = author_paragraph.add_run(author.affiliation_he)
            _apply_run_format(affiliation_run, font_name="David", size=Pt(11), italic=True, rtl=True)

    spacer = doc.add_paragraph()
    _set_paragraph_spacing(spacer, line_spacing=1.0, space_after=Pt(4))


def _add_body(
    doc: object,
    article: ReshitArticle,
    footnote_state: FootnoteRenderState,
    footnotes: dict[int, str],
) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    for section in article.body.sections:
        if section.header:
            heading = doc.add_paragraph()
            heading.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            _set_paragraph_direction(heading, rtl=True)
            _set_paragraph_spacing(heading, line_spacing=1.0, space_before=Pt(8), space_after=Pt(6))
            run = heading.add_run(section.header)
            _apply_run_format(run, font_name="David", size=Pt(14), bold=True, rtl=True)

        for paragraph_text in _split_paragraphs(section.text):
            if paragraph_text.startswith("[quote]") and paragraph_text.endswith("[/quote]"):
                quote = paragraph_text[7:-8].strip()
                paragraph = doc.add_paragraph()
                paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                _set_paragraph_direction(paragraph, rtl=_contains_hebrew(quote))
                _set_paragraph_spacing(paragraph, line_spacing=1.1, space_after=Pt(8))
                paragraph.paragraph_format.left_indent = Inches(0.35)
                paragraph.paragraph_format.right_indent = Inches(0.35)
                _append_text_with_footnotes(
                    paragraph,
                    quote,
                    footnote_state,
                    footnotes,
                    font_name="David",
                    size=Pt(11),
                    rtl=_contains_hebrew(quote),
                )
                continue

            paragraph = doc.add_paragraph()
            paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            _set_paragraph_direction(paragraph, rtl=True)
            _set_paragraph_spacing(paragraph, line_spacing=1.18, space_after=Pt(8))
            _append_text_with_footnotes(
                paragraph,
                paragraph_text,
                footnote_state,
                footnotes,
                font_name="David",
                size=Pt(12),
                rtl=True,
            )


def _add_english_abstract(doc: object, article: ReshitArticle) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    doc.add_page_break()

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_paragraph_direction(title, rtl=False)
    _set_paragraph_spacing(title, line_spacing=1.0, space_after=Pt(6))
    title_run = title.add_run(article.title_block.title_en or article.title_block.title_he)
    _apply_run_format(title_run, font_name="Times New Roman", size=Pt(16), bold=True, rtl=False)

    for author in article.title_block.authors:
        if not author.name_en and not author.affiliation_en:
            continue

        author_paragraph = doc.add_paragraph()
        author_paragraph.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _set_paragraph_direction(author_paragraph, rtl=False)
        _set_paragraph_spacing(author_paragraph, line_spacing=1.0, space_after=Pt(3))

        if author.name_en:
            author_run = author_paragraph.add_run(author.name_en)
            _apply_run_format(
                author_run,
                font_name="Times New Roman",
                size=Pt(11),
                small_caps=True,
                rtl=False,
            )
        if author.affiliation_en:
            if author.name_en:
                author_paragraph.add_run("\n")
            affiliation_run = author_paragraph.add_run(author.affiliation_en)
            _apply_run_format(
                affiliation_run,
                font_name="Times New Roman",
                size=Pt(10.5),
                italic=True,
                rtl=False,
            )

    heading = doc.add_paragraph()
    heading.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _set_paragraph_direction(heading, rtl=False)
    _set_paragraph_spacing(heading, line_spacing=1.0, space_before=Pt(8), space_after=Pt(6))
    heading_run = heading.add_run("Abstract")
    _apply_run_format(heading_run, font_name="Times New Roman", size=Pt(12), bold=True, rtl=False)

    abstract_paragraph = doc.add_paragraph()
    abstract_paragraph.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    _set_paragraph_direction(abstract_paragraph, rtl=False)
    _set_paragraph_spacing(abstract_paragraph, line_spacing=1.15, space_after=Pt(0))
    abstract_run = abstract_paragraph.add_run(article.abstract_en.text.strip())
    _apply_run_format(abstract_run, font_name="Times New Roman", size=Pt(11), rtl=False)


def _append_text_with_footnotes(
    paragraph: object,
    text: str,
    footnote_state: FootnoteRenderState,
    footnotes: dict[int, str],
    *,
    font_name: str,
    size: Pt,
    rtl: bool,
) -> None:
    last_index = 0
    for match in FOOTNOTE_MARKER_RE.finditer(text):
        start, end = match.span()
        note_number = int(match.group(1))

        if start > last_index:
            plain_text = text[last_index:start]
            run = paragraph.add_run(plain_text)
            _apply_run_format(run, font_name=font_name, size=size, rtl=rtl and _contains_hebrew(plain_text or text))

        footnote_text = footnotes.get(note_number, "").strip()
        if footnote_text:
            token = footnote_state.register(note_number, footnote_text)
            placeholder_run = paragraph.add_run(token)
            _apply_run_format(placeholder_run, font_name=font_name, size=size, rtl=False)
        else:
            run = paragraph.add_run(match.group(0))
            _apply_run_format(run, font_name=font_name, size=size, rtl=rtl)

        last_index = end

    if last_index < len(text):
        tail_run = paragraph.add_run(text[last_index:])
        _apply_run_format(
            tail_run,
            font_name=font_name,
            size=size,
            rtl=rtl and _contains_hebrew(text[last_index:] or text),
        )


def _split_paragraphs(text: str) -> list[str]:
    return [paragraph.strip() for paragraph in text.split("\n\n") if paragraph.strip()]


def _apply_run_format(
    run: object,
    *,
    font_name: str,
    size: Pt,
    bold: bool = False,
    italic: bool = False,
    small_caps: bool = False,
    rtl: bool,
) -> None:
    run.bold = bold
    run.italic = italic
    run.font.name = font_name
    run.font.size = size
    run.font.small_caps = small_caps
    _set_run_font_family(run, font_name)
    _set_run_rtl(run, rtl)


def _set_paragraph_spacing(
    paragraph: object,
    *,
    line_spacing: float,
    space_before: Pt = Pt(0),
    space_after: Pt = Pt(0),
) -> None:
    paragraph.paragraph_format.line_spacing = line_spacing
    paragraph.paragraph_format.space_before = space_before
    paragraph.paragraph_format.space_after = space_after


def _set_paragraph_direction(paragraph: object, *, rtl: bool) -> None:
    p_pr = paragraph._element.get_or_add_pPr()
    bidi = p_pr.find(qn("w:bidi"))
    if rtl:
        if bidi is None:
            bidi = OxmlElement("w:bidi")
            p_pr.append(bidi)
        bidi.set(qn("w:val"), "1")
    elif bidi is not None:
        p_pr.remove(bidi)


def _set_run_rtl(run: object, rtl: bool) -> None:
    r_pr = run._element.get_or_add_rPr()
    rtl_element = r_pr.find(qn("w:rtl"))
    if rtl:
        if rtl_element is None:
            rtl_element = OxmlElement("w:rtl")
            r_pr.append(rtl_element)
        rtl_element.set(qn("w:val"), "1")
    elif rtl_element is not None:
        r_pr.remove(rtl_element)


def _set_run_font_family(run: object, font_name: str) -> None:
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.find(qn("w:rFonts"))
    if r_fonts is None:
        r_fonts = OxmlElement("w:rFonts")
        r_pr.append(r_fonts)
    for attr in ("ascii", "hAnsi", "cs", "eastAsia"):
        r_fonts.set(qn(f"w:{attr}"), font_name)


def _contains_hebrew(text: str) -> bool:
    return bool(HEBREW_RE.search(text))


def _inject_word_footnotes(docx_bytes: bytes, footnote_state: FootnoteRenderState) -> bytes:
    with zipfile.ZipFile(io.BytesIO(docx_bytes), "r") as source_zip:
        package = {name: source_zip.read(name) for name in source_zip.namelist()}

    package["word/document.xml"] = _rewrite_document_xml(
        package["word/document.xml"],
        footnote_state,
    )
    package["word/_rels/document.xml.rels"] = _rewrite_document_relationships(
        package["word/_rels/document.xml.rels"],
    )
    package["[Content_Types].xml"] = _rewrite_content_types(package["[Content_Types].xml"])
    package["word/settings.xml"] = _rewrite_settings_xml(package["word/settings.xml"])
    package["word/footnotes.xml"] = _build_footnotes_xml(footnote_state)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as output_zip:
        for name, data in package.items():
            output_zip.writestr(name, data)
    return buffer.getvalue()


def _rewrite_document_xml(document_xml: bytes, footnote_state: FootnoteRenderState) -> bytes:
    root = ET.fromstring(document_xml)

    for paragraph in root.findall(".//w:p", NS):
        runs = list(paragraph.findall("w:r", NS))
        for run in runs:
            token = _run_token(run)
            if token not in footnote_state.placeholder_to_key:
                continue
            spec = footnote_state.specs[footnote_state.placeholder_to_key[token]]
            replacement_runs = _build_reference_runs(spec)
            index = list(paragraph).index(run)
            paragraph.remove(run)
            for replacement in reversed(replacement_runs):
                paragraph.insert(index, replacement)

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _run_token(run: ET.Element) -> str:
    texts = [text.text or "" for text in run.findall("w:t", NS)]
    return "".join(texts)


def _build_reference_runs(spec: FootnoteSpec) -> list[ET.Element]:
    if spec.custom_mark:
        return [
            _make_footnote_reference_run(spec.footnote_id, custom_mark_follows=True),
            _make_custom_mark_run(spec.custom_mark),
        ]
    return [_make_footnote_reference_run(spec.footnote_id)]


def _make_footnote_reference_run(footnote_id: int, *, custom_mark_follows: bool = False) -> ET.Element:
    run = ET.Element(_w("r"))
    run_properties = ET.SubElement(run, _w("rPr"))
    ET.SubElement(run_properties, _w("vertAlign"), {_w("val"): "superscript"})
    reference = ET.SubElement(run, _w("footnoteReference"), {_w("id"): str(footnote_id)})
    if custom_mark_follows:
        reference.set(_w("customMarkFollows"), "1")
    return run


def _make_custom_mark_run(mark: str) -> ET.Element:
    run = ET.Element(_w("r"))
    run_properties = ET.SubElement(run, _w("rPr"))
    ET.SubElement(run_properties, _w("vertAlign"), {_w("val"): "superscript"})
    ET.SubElement(run_properties, _w("rtl"), {_w("val"): "0"})
    text = ET.SubElement(run, _w("t"))
    text.text = mark
    return run


def _rewrite_document_relationships(relationships_xml: bytes) -> bytes:
    root = ET.fromstring(relationships_xml)
    relationship_type = f"{OFFICE_REL_NS}/footnotes"

    for relationship in root.findall("rel:Relationship", NS):
        if relationship.get("Type") == relationship_type:
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    existing_ids = [relationship.get("Id", "") for relationship in root.findall("rel:Relationship", NS)]
    next_id = _next_relationship_id(existing_ids)
    ET.SubElement(
        root,
        f"{{{PACKAGE_REL_NS}}}Relationship",
        {
            "Id": next_id,
            "Type": relationship_type,
            "Target": "footnotes.xml",
        },
    )
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _rewrite_content_types(content_types_xml: bytes) -> bytes:
    root = ET.fromstring(content_types_xml)
    part_name = "/word/footnotes.xml"
    content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.footnotes+xml"

    for override in root.findall("ct:Override", NS):
        if override.get("PartName") == part_name:
            return ET.tostring(root, encoding="utf-8", xml_declaration=True)

    ET.SubElement(
        root,
        f"{{{CONTENT_TYPES_NS}}}Override",
        {"PartName": part_name, "ContentType": content_type},
    )
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _rewrite_settings_xml(settings_xml: bytes) -> bytes:
    root = ET.fromstring(settings_xml)
    footnote_properties = root.find("w:footnotePr", NS)
    if footnote_properties is None:
        footnote_properties = ET.SubElement(root, _w("footnotePr"))

    if footnote_properties.find("w:numFmt", NS) is None:
        ET.SubElement(footnote_properties, _w("numFmt"), {_w("val"): "decimal"})
    if footnote_properties.find("w:numRestart", NS) is None:
        ET.SubElement(footnote_properties, _w("numRestart"), {_w("val"): "continuous"})
    if footnote_properties.find("w:pos", NS) is None:
        ET.SubElement(footnote_properties, _w("pos"), {_w("val"): "pageBottom"})

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _build_footnotes_xml(footnote_state: FootnoteRenderState) -> bytes:
    root = ET.Element(_w("footnotes"))
    root.append(_special_footnote(-1, "separator"))
    root.append(_special_footnote(0, "continuationSeparator"))

    for spec in sorted(footnote_state.specs.values(), key=lambda item: item.footnote_id):
        footnote = ET.SubElement(root, _w("footnote"), {_w("id"): str(spec.footnote_id)})
        paragraph = ET.SubElement(footnote, _w("p"))
        paragraph_properties = ET.SubElement(paragraph, _w("pPr"))
        ET.SubElement(paragraph_properties, _w("jc"), {_w("val"): "both" if _contains_hebrew(spec.text) else "left"})
        if _contains_hebrew(spec.text):
            ET.SubElement(paragraph_properties, _w("bidi"), {_w("val"): "1"})

        if spec.custom_mark:
            paragraph.append(_make_custom_mark_run(spec.custom_mark))
        else:
            footnote_reference_run = ET.Element(_w("r"))
            reference_properties = ET.SubElement(footnote_reference_run, _w("rPr"))
            ET.SubElement(reference_properties, _w("vertAlign"), {_w("val"): "superscript"})
            ET.SubElement(footnote_reference_run, _w("footnoteRef"))
            paragraph.append(footnote_reference_run)

        spacer_run = ET.Element(_w("r"))
        spacer_text = ET.SubElement(spacer_run, _w("t"))
        spacer_text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        spacer_text.text = " "
        paragraph.append(spacer_run)
        paragraph.append(_make_text_run(spec.text, font_name="David" if _contains_hebrew(spec.text) else "Times New Roman"))

    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def _special_footnote(footnote_id: int, note_type: str) -> ET.Element:
    footnote = ET.Element(_w("footnote"), {_w("id"): str(footnote_id), _w("type"): note_type})
    paragraph = ET.SubElement(footnote, _w("p"))
    run = ET.SubElement(paragraph, _w("r"))
    ET.SubElement(run, _w(note_type))
    return footnote


def _make_text_run(text: str, *, font_name: str) -> ET.Element:
    run = ET.Element(_w("r"))
    run_properties = ET.SubElement(run, _w("rPr"))
    ET.SubElement(
        run_properties,
        _w("rFonts"),
        {
            _w("ascii"): font_name,
            _w("hAnsi"): font_name,
            _w("cs"): font_name,
            _w("eastAsia"): font_name,
        },
    )
    ET.SubElement(run_properties, _w("sz"), {_w("val"): "20"})
    if _contains_hebrew(text):
        ET.SubElement(run_properties, _w("rtl"), {_w("val"): "1"})
    body_text = ET.SubElement(run, _w("t"))
    body_text.text = text
    return run


def _next_relationship_id(existing_ids: list[str]) -> str:
    numeric_ids = []
    for rel_id in existing_ids:
        if rel_id.startswith("rId") and rel_id[3:].isdigit():
            numeric_ids.append(int(rel_id[3:]))
    next_number = (max(numeric_ids) + 1) if numeric_ids else 1
    return f"rId{next_number}"


def _w(tag: str) -> str:
    return f"{{{WORD_NS}}}{tag}"


async def save_to_sharepoint(
    user_token: str,
    folder_path: str,
    filename: str,
    content: bytes,
) -> str:
    """Save a file to the scholar's OneDrive/SharePoint via Graph API.

    Returns the web URL of the saved file.
    """
    graph_base = "https://graph.microsoft.com/v1.0"

    # Ensure folder_path doesn't start/end with slashes
    folder_path = folder_path.strip("/")
    upload_path = f"{folder_path}/{filename}" if folder_path else filename

    url = f"{graph_base}/me/drive/root:/{upload_path}:/content"

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.put(
            url,
            headers={
                "Authorization": f"Bearer {user_token}",
                "Content-Type": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            },
            content=content,
        )
        resp.raise_for_status()
        data = resp.json()

    web_url = data.get("webUrl", "")
    logger.info("file_saved_to_sharepoint", filename=filename, url=web_url)
    return web_url
