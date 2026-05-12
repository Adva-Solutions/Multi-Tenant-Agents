# Reshit Article Co-Pilot — Article Generation Spec

## 1. What the Agent Produces

The co-pilot receives source documents (from SharePoint) and a user prompt, and outputs **a single formatted academic article** conforming to the conventions of *Reshit* (ראשית — עיונים ביהדות), a peer-reviewed journal of Jewish studies published by the Shalom Hartman Institute.

The output is one article, not a journal issue.

---

## 2. Article Anatomy (Derived from Analysis of Volumes 3, 4, 5, 7)

Every Reshit article consists of the following components, in order:

### 2.1 Title Block
- **Title** (Hebrew) — bold, large, centered. Often structured as a quotation from a primary source followed by a colon and a descriptive phrase. Examples:
  - `'נקדש את שמך בעולם': גלגוליו של רעיון 'קידוש השם' מן המקרא לספרות חז"ל`
  - `ציונות שוויונית וליברליזם פוליטי: על הזכות להגדרה עצמית של לאומים פזורים`
  - `לעזרת ה' או בעזרת ה'? שירת דבורה: גבורה אנושית מול ישועה אלוהית`
- **Author name** — centered, regular weight, below title
- For English articles: title in ALL CAPS or Title Case, author in SMALL CAPS, affiliation in italics

### 2.2 Body
- Opens with a section header: either `מבוא` (Introduction) or a Hebrew letter `א`
- Body text: justified, RTL, formal academic Hebrew
- Sections divided by one of three systems:
  - **Named** — descriptive Hebrew headers (מבוא, then topical headers, then סיכום)
  - **Lettered** — Hebrew alphabet (א, ב, ג, ד...)
  - **Hybrid** — מבוא opening, lettered body, סיכום closing
- Subsections appear occasionally as bold inline headers
- Block quotations from primary sources: indented, sometimes in smaller font
- Closes with a conclusion section: `סיכום` or the final lettered section

### 2.3 Footnotes
- Sequential numbering (1, 2, 3...) throughout the article
- First note often marked with **asterisk (*)** for acknowledgments/provenance — funding, earlier versions, conference presentations, translation credits
- **Mixed Hebrew and English** within the same footnote is standard
- Typical density: **30–60 footnotes** per article
- No separate bibliography section — all citations live in footnotes

### 2.4 English Abstract
- Appears at the end (in the journal it's collected in a separate section, but the agent produces it as part of the article output)
- Structure: English title (ALL CAPS or Title Case) → Author name (SMALL CAPS) → Affiliation (italic) → "Abstract" header → 150–300 word summary
- Must cover: central question, methodology, main findings, scholarly contribution

### 2.5 Footer/Citation Line
- First page footer: `ראשית X (תשפ״X): page_start–page_end` (populated by editor, but the agent should leave a placeholder)
- Running header on subsequent pages: `page_number | short_title — author_name`

---

## 3. Citation Style

Reshit uses **footnote-only citations** (no author-date, no separate bibliography). Patterns:

| Type | Hebrew Format | English Format |
|------|--------------|----------------|
| Book | `שם מחבר, *שם הספר*, מקום שנה, עמ׳ XX–XX.` | `Author, *Title*, Place Year, pp. XX–XX` |
| Journal article | `שם מחבר, 'שם המאמר', *שם כתב העת* כרך (שנה), עמ׳ XX–XX.` | `Author, "Title", *Journal* Vol (Year), pp. XX–XX` |
| Chapter in book | `שם מחבר, 'שם הפרק', בתוך: *שם הספר*, עורך: שם עורך, מקום שנה, עמ׳ XX–XX.` | `Author, "Chapter", in: *Book*, ed. Editor, Place Year, pp. XX–XX` |
| Primary source | `רמב"ם, הלכות יסודי התורה, פרק ה, הלכה א.` | Direct reference to classical texts |
| Cross-reference | `ראו: [reference]` / `ראו לעיל, הערה X` | `See: [reference]` / `See above, n. X` |
| Ibid | `שם, עמ׳ XX.` | `Ibid., p. XX` |

**Common abbreviations:** עמ׳ (pages), שם (ibid), לעיל (above), להלן (below), ראו (see), השוו (compare)

---

## 4. Writing Register & Style

Based on analysis of ~20 articles across 4 volumes:

- **Register**: Formal academic Hebrew. Not journalistic, not conversational.
- **Characteristic phrases**: כפי שהראנו / נדון ב... / מכאן עולה כי / בניגוד לתפיסה הרווחת / ברצוני להציע / כפי שציין X / אולם דיוננו אינו רק הסטורי
- **Argumentation pattern**: Clear thesis stated in the introduction → developed through close reading of primary texts and engagement with secondary scholarship → implications drawn in conclusion
- **Source engagement**: Heavy — articles typically engage with primary texts (Bible, Talmud, Midrash, halakhic codes, liturgy, modern Hebrew literature) alongside secondary scholarship in both Hebrew and English
- **Interdisciplinary reach**: Articles regularly bridge Jewish text study with philosophy, political theory, literary criticism, gender studies, history, sociology
- **Tone**: Assertive scholarly argument, not tentative. Authors stake clear positions while acknowledging counterarguments.
- **Length**: 20–35 pages for research articles; 10–15 pages for "researchers' desk" pieces

---

## 5. Agent Workflow

```
INPUT:
  ├── SharePoint documents (source material: research notes, drafts, data, references)
  └── User prompt (topic, angle, desired structure, article type)

PROCESSING:
  │
  ├── 1. EXTRACT — Pull key content from source documents:
  │      thesis/argument, evidence, source references, data
  │
  ├── 2. STRUCTURE — Decide sectioning system (named/lettered/hybrid),
  │      map extracted content to sections, determine argument flow
  │
  ├── 3. DRAFT — Write each section in Reshit academic Hebrew register:
  │      title block → מבוא → body sections → סיכום
  │
  ├── 4. ANNOTATE — Generate footnotes from source material:
  │      format per Reshit citation style, insert [^N] markers in body
  │
  ├── 5. ABSTRACT — Write 150–300 word English abstract
  │
  └── 6. VALIDATE — Check completeness against schema

OUTPUT:
  └── Single article (structured JSON conforming to schema + formatted document)
```

---

## 6. Article Types

The agent should handle four article types, each with slightly different conventions:

| Type | Hebrew Name | Typical Length | Notes |
|------|------------|---------------|-------|
| Research article | מאמר | 20–35 pages, 30–60 footnotes | Standard scholarly article |
| Thematic article | מאמר במדור מוקדש | Same as research | Part of a themed cluster; may reference the theme introduction |
| Researchers' desk | משולחנם של חוקרים | 10–15 pages, 15–30 footnotes | Shorter, exploratory; often a preview of forthcoming work |
| English article | מאמר באנגלית | 20–30 pages | Full English article; needs Hebrew abstract instead |

---

## 7. Quality Checklist

Before emitting the article, the agent should verify:

- [ ] Title follows the quotation-colon-description pattern (when appropriate)
- [ ] Author name and affiliation present in both Hebrew and English
- [ ] Introduction (מבוא) states the thesis clearly within the first two paragraphs
- [ ] Sections follow a logical argument progression
- [ ] Conclusion (סיכום) synthesizes findings and states scholarly contribution
- [ ] Footnotes are sequential, with * acknowledgment as the first
- [ ] Citation format matches Reshit conventions (see §3)
- [ ] Mixed Hebrew/English references in footnotes are handled correctly
- [ ] English abstract covers: question, method, findings, contribution (150–300 words)
- [ ] Academic Hebrew register is consistent (no colloquialisms, proper scholarly phrasing)
- [ ] Primary source engagement is present (not just secondary literature)
- [ ] Footnote density is appropriate for article type (30–60 for research, 15–30 for desk pieces)
