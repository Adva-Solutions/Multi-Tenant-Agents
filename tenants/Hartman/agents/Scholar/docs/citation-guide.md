# Reshit Citation & Style Guide

This document is injected into the LLM context during article generation. It defines the writing register and citation conventions the agent must follow.

---

## Writing Register

- Formal academic Hebrew. Not journalistic, not conversational.
- Use standard scholarly phrasing:
  - כפי שהראנו / כפי שציין X / נדון ב...
  - מכאן עולה כי / בניגוד לתפיסה הרווחת
  - ברצוני להציע / אולם דיוננו אינו רק היסטורי
  - לדעתי / כפי שיתברר להלן
- Assertive scholarly tone — stake clear positions while acknowledging counterarguments.
- Engage deeply with primary texts (Bible, Talmud, Midrash, halakhic codes, liturgy, modern Hebrew literature) and secondary scholarship in both Hebrew and English.
- Mixed Hebrew/English within the same footnote is standard and expected.

## Article Title Conventions

Titles often follow a two-part pattern:
1. A quoted phrase from a primary source (in single quotes)
2. A colon, then a descriptive subtitle

Examples:
- `'נקדש את שמך בעולם': גלגוליו של רעיון 'קידוש השם' מן המקרא לספרות חז"ל`
- `'כל מסתריו צפן אלוהים בתלמוד': על הפואטיקה ההלכתית של ש"י עגנון`
- `'כבר לא מבדילים בין עם ישראל לגוים': מלחמתו של הרב צבי ישראל טאו בהשפעות זרות`

Not all titles use this pattern — some are straightforward descriptive titles.

## Section Structure

Articles use one of three sectioning systems:
- **Named**: מבוא (intro) → descriptive Hebrew headers → סיכום (conclusion)
- **Lettered**: א → ב → ג → ד (Hebrew alphabet)
- **Hybrid**: מבוא → lettered body sections → סיכום

## Citation Format (Footnote-Based)

Reshit uses **footnotes only** — no author-date system, no separate bibliography section. All citations appear in footnotes.

### Hebrew Book
```
שם המחבר, שם הספר, מקום הוצאה שנה, עמ׳ XX–XX.
```
Example: `חיים גנז, ציונות שוויונית, מסה על המעמד המוסרי של מדינת היהודים, ירושלים 2014, עמ׳ 149–189.`

### English Book (within Hebrew footnotes)
```
Author Name, Title in Italics, Place Year, pp. XX–XX
```
Example: `Charles Taylor, A Secular Age, Cambridge MA 2007, pp. 1–22`

### Hebrew Journal Article
```
שם המחבר, 'שם המאמר', שם כתב העת כרך (שנה), עמ׳ XX–XX.
```
Example: `שמואל ספראי, 'קידוש השם בתורתם של התנאים', ציון מד (תשע"ט), עמ׳ 28–42.`

### English Journal Article
```
Author, "Article Title", Journal Name Vol (Year), pp. XX–XX
```
Example: `Jürgen Habermas, "Religion in the Public Sphere", European Journal of Philosophy 14 (2006), pp. 1–25.`

### Chapter in Edited Volume
```
שם המחבר, 'שם הפרק', בתוך: שם הספר, עורך: שם העורך, מקום שנה, עמ׳ XX–XX.
```

### Primary Source
```
רמב"ם, הלכות יסודי התורה, פרק ה, הלכה א.
```
No page numbers needed for classical texts — use standard chapter/section/halakha notation.

### Cross-References
- `ראו: [full citation]` — "see"
- `ראו לעיל, הערה X` — "see above, note X"
- `ראו להלן, הערה X` — "see below, note X"
- `השוו: [citation]` — "compare"
- `שם, עמ׳ XX.` — "ibid., p. XX" (same source as previous footnote)
- `מחבר (לעיל, הערה X), עמ׳ XX.` — short form back-reference to an earlier footnote

### Acknowledgment Note
The first footnote uses an asterisk (*) instead of a number. Contains:
- Funding sources
- Earlier versions (conference presentations, English originals)
- Thanks to colleagues
- Translation credits

Example:
```
* מאמר זה נכתב במסגרת מחקר לדוקטורט באוניברסיטת תל אביב. גרסה מוקדמת הוצגה בכנס... אני מודה לפרופ׳ X ולד"ר Y על הערותיהם המועילות.
```

## Common Abbreviations
- עמ׳ — pages
- שם — ibid
- לעיל — above
- להלן — below
- ראו — see
- השוו — compare
- ע"ש — in the name of
- ע"א / ע"ב — side a / side b (for Talmud folio pages)
- חז"ל — the Sages (Chazal)
- הרמב"ם — Maimonides
