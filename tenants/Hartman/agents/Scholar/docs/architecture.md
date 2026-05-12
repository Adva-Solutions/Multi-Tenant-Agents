# Reshit Co-Pilot — Document Handling Architecture

## 1. The Problem

The agent receives a variable number of Word/PDF documents from SharePoint (could be 3 research notes or 30 reference articles) and must synthesize them into a single Reshit-format article. The architecture must:

- Work whether total source material is 20 pages or 500 pages
- Handle both structured inputs (research drafts with clear arguments) and unstructured inputs (reference PDFs the user wants cited)
- Be LLM-platform-agnostic (no assumption about context window size)
- Preserve the agent's ability to make intellectual connections across sources — this is critical for scholarly writing

## 2. Architecture: Three-Stage Pipeline

```
┌─────────────────────────────────────────────────────────┐
│  STAGE 0: INGEST                                        │
│  SharePoint docs → extract text → classify → summarize  │
└──────────────────────┬──────────────────────────────────┘
                       │
                       ▼
┌─────────────────────────────────────────────────────────┐
│  STAGE 1: PLAN                                          │
│  All summaries + user prompt → article plan + source map│
└──────────────────────┬──────────────────────────────────┘
                       │
                       ▼
┌─────────────────────────────────────────────────────────┐
│  STAGE 2: GENERATE                                      │
│  For each section: plan + relevant full docs → write    │
└─────────────────────────────────────────────────────────┘
```

---

## 3. Stage 0 — Ingest

### 3.1 Text Extraction

For each SharePoint document:

```
IF .docx:
    Extract text using pandoc or python-docx
    Preserve heading structure (H1/H2/H3 → section markers)
    Preserve footnotes/endnotes as inline references

IF .pdf:
    Attempt text extraction (pdftotext / pdfplumber)
    IF text is empty or garbled → OCR fallback (rasterize + vision)
    IF document has structured sections → preserve them
    Extract bibliographic references from footnotes
```

### 3.2 Document Classification

Each document gets classified into one of two roles — this determines how the agent uses it later:

| Role | Description | How it's used |
|------|-------------|---------------|
| **Source** | The user's own research: drafts, notes, outlines, arguments | Primary material — the agent synthesizes FROM these |
| **Reference** | Published articles, books the user wants cited or engaged with | Supporting material — the agent cites and responds TO these |

**Classification heuristic:**
- Word docs (.docx) → likely **Source** (user's own writing)
- PDFs that match known journal formats → likely **Reference**
- User can override via prompt (e.g., "use X as a reference, Y is my draft")
- If ambiguous → ask the user

### 3.3 Per-Document Summary

Every document gets a structured summary, regardless of size. This is what Stage 1 sees.

```json
{
  "doc_id": "doc_001",
  "filename": "research_notes_kiddush_hashem.docx",
  "role": "source",
  "page_count": 12,
  "token_count": 8500,
  "language": "hebrew",
  "summary": {
    "main_argument": "Argues that Kiddush HaShem underwent functional translation in modern Israeli public discourse...",
    "key_claims": [
      "Maimonides' three-part framework remains structurally relevant",
      "Religious Zionism reinterpreted the concept for national contexts",
      "Taylor's secularity framework applies to the Israeli case"
    ],
    "sources_cited": [
      "Maimonides, Hilkhot Yesodei HaTorah ch. 5",
      "Charles Taylor, A Secular Age (2007)",
      "Chaim Gans, A Political Theory for the Jewish People (2016)"
    ],
    "sections": ["Introduction", "Historical background", "Modern transformations", "Conclusion"],
    "potential_contribution": "Proposes 'functional translation' model for sacred concepts in secular public sphere"
  }
}
```

**How to generate these summaries:**
- For small documents (< 8K tokens): single LLM call with the full text + a structured extraction prompt
- For large documents (> 8K tokens): chunk into sections, summarize each, then consolidate
- The summary prompt should specifically extract: thesis/argument, key claims, sources cited, section structure — because these map directly to what Stage 1 needs

### 3.4 Output of Stage 0

A **document registry** — an array of all ingested documents with their metadata, role, token count, and structured summary. Full extracted text is stored separately (not in the registry) for retrieval in Stage 2.

---

## 4. Stage 1 — Plan

### 4.1 Input

The LLM receives:
- The **document registry** (all summaries — this always fits in context)
- The **user prompt** (topic, angle, specific instructions)
- The **article schema** (structural requirements)
- The **Reshit style guide** (register, conventions, citation format)

### 4.2 Output: Article Plan

```json
{
  "title_proposal": {
    "title_he": "'ולא תחללו את שם קדשי': גבולות חילון במרחב הציבורי",
    "title_en": "Do Not Profane My Holy Name: The Limits of Secularization"
  },
  "thesis": "Kiddush HaShem was not abandoned by secularization but functionally translated into democratic civic categories",
  "sectioning_system": "hybrid",
  "sections": [
    {
      "header": "מבוא",
      "role": "introduction",
      "intent": "State the thesis, situate within existing scholarship, outline article structure",
      "source_docs": ["doc_001", "doc_003"],
      "reference_docs": ["doc_007", "doc_012"],
      "key_points": [
        "Define Kiddush HaShem as central but under-examined in secularization literature",
        "Preview the 'functional translation' framework"
      ]
    },
    {
      "header": "א",
      "role": "body",
      "intent": "Maimonides' tripartite framework — close reading of Hilkhot Yesodei HaTorah ch. 5",
      "source_docs": ["doc_001"],
      "reference_docs": ["doc_005", "doc_008"],
      "key_points": [
        "Three contexts for Kiddush HaShem in Maimonides",
        "The third (behavioral) category as the most portable"
      ]
    }
  ],
  "estimated_footnote_sources": {
    "primary": ["Maimonides", "Talmud Sanhedrin", "Shulchan Arukh"],
    "secondary_he": ["Lubin 2011", "Schwartz 2019", "Schermer 2020"],
    "secondary_en": ["Taylor 2007", "Gans 2016", "Habermas 2006"]
  }
}
```

### 4.3 Why This Stage Matters

The plan is the intellectual spine of the article. It determines:
- **Argument flow** — what goes where, how sections build on each other
- **Source allocation** — which documents are relevant to which sections (so Stage 2 doesn't need to load everything at once)
- **Citation planning** — which sources will be footnoted, avoiding gaps or redundancy

Without this stage, the generation step would either need all documents in context (doesn't scale) or would miss cross-document connections (doesn't produce good scholarship).

---

## 5. Stage 2 — Generate

### 5.1 Section-by-Section Generation

For each section in the plan, the agent makes one LLM call with:

| Context component | Size | Purpose |
|-------------------|------|---------|
| Article schema + style guide | ~2K tokens (fixed) | Formatting rules |
| Article plan (full) | ~1-2K tokens | Overall structure and argument |
| Previously generated sections | Variable | Continuity and cross-references |
| Source docs for this section (FULL TEXT) | Variable | Material to synthesize from |
| Reference docs for this section (FULL TEXT or relevant excerpts) | Variable | Material to cite and engage with |
| Section-specific instructions | ~200 tokens | What this section should accomplish |

### 5.2 Context Budget Management

This is where the architecture adapts to document volume:

```
available_context = MODEL_CONTEXT_LIMIT - FIXED_OVERHEAD

FIXED_OVERHEAD = schema (~2K) + plan (~2K) + style_guide (~1K) + instructions (~500)
                ≈ 5.5K tokens

remaining = available_context - FIXED_OVERHEAD

# Budget allocation per section:
previous_sections_budget = min(token_count(previous_sections), remaining * 0.3)
source_docs_budget = remaining * 0.5
reference_docs_budget = remaining * 0.2
```

**When source docs for a section FIT in budget:**
→ Inject full text. This is the best case — the model sees everything.

**When source docs for a section EXCEED budget:**
→ Use a **relevance extraction** sub-call:
  1. Send the full document + the section's `intent` and `key_points` from the plan
  2. Ask the model to extract only the passages relevant to this section
  3. Inject the extracted passages (not the full doc) into the generation call

This is NOT the same as RAG/embedding retrieval — it's a targeted, plan-aware extraction done by the same LLM, which preserves intellectual judgment about what's relevant.

### 5.3 Footnote Generation

Footnotes are generated inline during section writing (not as a separate pass), because in Reshit style the footnotes are integral to the argument. The generation prompt for each section includes:

- The citation format rules from the style guide
- The `estimated_footnote_sources` from the plan
- The full text of reference documents (so the agent can cite specific pages)
- A running footnote counter (continuing from previous sections)

### 5.4 Assembly

After all sections are generated:

1. Concatenate sections in order
2. Verify footnote numbering is sequential (renumber if needed)
3. Generate the English abstract (one final LLM call with the complete article text)
4. Populate the JSON schema
5. Optionally: format as .docx following Reshit layout conventions

---

## 6. Decision Flowchart: When to Use What

```
Total source material arrives from SharePoint
            │
            ▼
    ┌───────────────────┐
    │  INGEST all docs  │  (always — extract text, classify, summarize)
    │  (Stage 0)        │
    └───────┬───────────┘
            │
            ▼
    Total tokens across all docs?
            │
    ┌───────┴────────┐
    │                │
  ≤ 60% of         > 60% of
  context limit     context limit
    │                │
    ▼                ▼
  FAST PATH        STAGED PATH
  (skip Stage 1,   (full Stage 1 → Stage 2
   put everything   section-by-section)
   in one call)
    │                │
    ▼                ▼
  Single LLM call:  Stage 1: Plan with summaries
  schema + guide +  Stage 2: Per-section generation
  ALL full docs +     with relevant docs loaded
  user prompt →       per section
  complete article
```

**The fast path** is important — when someone provides 3 short documents (say 25 pages total, ~15K tokens), there's no reason to run the multi-stage pipeline. Just put everything in context and generate the article in one shot. The staged path kicks in when the material exceeds what fits comfortably.

---

## 7. Handling Document Types

### 7.1 Research Drafts (.docx)

These are the user's own writing — the richest input. The agent should:
- Preserve the author's argument structure and terminology
- Extract and reuse any source citations the author already has
- Identify the author's thesis even if it's not yet clearly stated
- Treat the draft's section structure as a starting point for the article plan

### 7.2 Published Reference Articles (.pdf)

These are supporting literature. The agent should:
- Extract the article's thesis, methodology, and key findings for the summary
- Identify specific claims and page numbers for footnote citations
- Note the bibliographic details (author, title, journal, year, pages) for proper citation formatting
- Flag where the user's argument agrees with, extends, or contradicts this reference

### 7.3 Mixed-Language Documents

Common in Jewish studies — a Hebrew draft citing English scholarship, or vice versa. The agent should:
- Detect language per-section within a document
- Preserve English citations within Hebrew footnotes (standard Reshit convention)
- Not translate citations — keep them in their original language

---

## 8. Error Handling & Edge Cases

| Scenario | Agent behavior |
|----------|---------------|
| Source docs have no clear thesis | Ask user to specify the main argument |
| Source docs contradict each other | Flag the contradiction in the plan, ask user which position to take |
| Reference PDF is scanned/no extractable text | Fall back to OCR; if OCR quality is poor, ask user for a text version |
| User provides only references, no drafts | Agent can still generate, but should confirm: "I'll synthesize an article arguing X based on these sources — is that right?" |
| Total material is enormous (500+ pages) | Run Stage 0 summaries, then present the plan to the user for approval before generating |
| User prompt is vague | Use document summaries to propose a specific thesis and structure, ask for confirmation |

---

## 9. Platform Considerations

Since the LLM platform isn't decided yet, the architecture is designed to be portable:

| Component | Platform dependency |
|-----------|-------------------|
| Stage 0 (ingest) | Text extraction is pure infra (pdftotext, python-docx) — no LLM dependency. Summarization works with any LLM. |
| Stage 1 (plan) | Single LLM call with structured output. Works with any model that handles JSON output. |
| Stage 2 (generate) | Multiple LLM calls. Needs a model with strong Hebrew and strong instruction-following. |
| Context budget | Must be parameterized per platform: Claude (200K), GPT-4o (128K), smaller models (32K). The staged path handles any window size. |

**Key parameter to configure per platform:**

```
MODEL_CONTEXT_LIMIT = 200000  # Claude
# MODEL_CONTEXT_LIMIT = 128000  # GPT-4o
# MODEL_CONTEXT_LIMIT = 32000   # Smaller models

# The fast path threshold (skip staging if total material fits)
FAST_PATH_THRESHOLD = MODEL_CONTEXT_LIMIT * 0.6
```

The smaller the context window, the more the agent relies on the staged path with per-section document loading. The architecture handles this gracefully — it just means more LLM calls, not different logic.
