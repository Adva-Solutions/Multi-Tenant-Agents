# Scholar Agent Quick Start

## What This Agent Is For

The Scholar Agent helps researchers turn work-in-progress materials into a scholarly article in the style of *Reshit*.

You can use it to:

- sharpen a thesis
- organize an argument
- draft or revise sections
- format references into footnotes
- produce a full draft when your materials are ready

Think of it as a research and writing partner. It works best when you provide your own draft material, your main sources, and clear instructions.

## Before You Begin

Prepare three things:

1. **Your own draft material**
   This may include notes, outlines, rough prose, conference papers, earlier drafts, or teaching materials. These are your **source documents**: the materials that contain your own developing argument.

2. **Published scholarship or supporting texts**
   These may include journal articles, book chapters, and other secondary material you want the article to engage or cite. These are your **reference documents**.

3. **A short statement of what you want**
   For example: the topic, the main question, the claim you want to test, and whether you want a full article or help with one section.

The agent accepts `PDF`, `DOCX`, and `TXT` files.

If you write to the agent in Hebrew, it should respond in Hebrew. If you write in English, it should respond in English.

## The Basic Workflow

### 1. Start the conversation

Begin by telling the agent what you are working on. For example:

- "I am drafting an article on Kiddush HaShem in modern Hebrew thought."
- "I have a rough conference paper and several secondary sources. Help me turn them into a journal article."
- "I want to test whether my current thesis is strong enough for a full draft."

You do not need perfect instructions at the start. A rough scholarly aim is enough.

### 2. Add your materials

- attach files directly in chat
- refer to a SharePoint or OneDrive folder that contains the relevant materials

You can mix these methods in the same conversation.

### 3. Help the agent distinguish between your writing and published scholarship

- **Source documents**: your own draft, notes, outline, or unfinished research writing
- **Reference documents**: published scholarship, articles, book chapters, or other texts you want cited or discussed

If your files are not self-explanatory, tell the agent plainly which are which. For example:

> "My conference draft and notes are the source materials. The PDF articles are reference materials."

### 4. The agent prepares a plan

Once the files are available, the agent works through them in stages:

1. **Ingest**: it reads the documents, identifies what each one is, and extracts the main claims, structure, and bibliographic details.
2. **Plan**: it proposes an argument structure, section flow, and use of sources.
3. **Approve**: you review the plan and confirm that the agent should continue.
4. **Generate**: only after your approval, it drafts the article or requested section in *Reshit* style, including footnotes and an English abstract when appropriate.

The plan stage always happens. The agent should not continue to full drafting until you approve the plan.

### 5. Review the result as a scholar, not as a passive reader

The first draft is a working draft. Review it for:

- whether the thesis is really yours
- whether the structure reflects your argument
- whether important primary sources are missing
- whether the secondary scholarship is represented accurately
- whether the tone, emphasis, and claims match your scholarly judgment

Specific feedback works best. For example:

- "Shorten the introduction and state the thesis earlier."
- "Section three should focus more on Maimonides and less on modern reception."
- "Add a footnote engaging Taylor and another one engaging Leibowitz."
- "This sounds too certain. Make the claim more cautious."

### 6. Continue in rounds

You can:

- add more documents later in the conversation
- ask for a revised outline before generating again
- regenerate only one section
- ask for stronger engagement with a particular scholar
- ask for a shorter or longer version
- turn a full article into a shorter exploratory piece, or the reverse

### 7. Finalize and save

When the draft is in good shape, you can ask the agent to help with final cleanup:

- tighten language
- improve section transitions
- check whether the footnotes are doing enough scholarly work
- write or revise the English abstract
- prepare the article for saving as a final draft

Depending on how the workflow is configured, the agent may also be able to save the output back to the relevant SharePoint location.

## What To Tell The Agent

Useful instructions include:

- what kind of piece you want
- what your central question is
- what claim you think you are making
- which texts are central and which are secondary
- whether you want a full draft or only help with part of the article
- whether the tone should be exploratory, assertive, or highly cautious

Helpful examples:

- "Use my draft as the main source of argument, and use the attached PDFs mainly for footnotes and scholarly framing."
- "Please preserve my current basic claim, but improve the structure."
- "I am not ready for a full article yet. First help me sharpen the thesis and outline."
- "Write this as a shorter researchers' desk piece rather than a full-length article."

## Common Mistakes To Avoid

- uploading only secondary sources and expecting the agent to invent your argument
- giving many files but no indication of which ones matter most
- failing to distinguish your own draft material from published scholarship
- accepting citations or summaries without checking them against the original text
- asking for final polish before the argument and structure are settled

## Example Prompts

### If you are just beginning

> "I am working on an article about sanctification of the divine name in modern Israeli secular discourse. I am attaching a rough draft and two published articles. First, help me identify the strongest thesis and propose an outline."

### If you want a full draft

> "Use my attached conference paper and notes as the main source documents. Use the attached PDFs as reference documents. Draft a *Reshit*-style article in Hebrew with footnotes and an English abstract."

### If you want revision help

> "Revise the introduction so that the thesis appears in the first two paragraphs. Keep the overall argument, but make the tone more precise and add one footnote engaging the main secondary literature."

## Final Advice

Bring the agent into your process when you already have real material, even if it is messy. What matters most is scholarly clarity: what question you are asking, what materials you want the article to rely on, and whether the proposed plan reflects the article you actually want to write.

## Accessing Scholar Reports

Operators can use weekly scholar reports to monitor app health and user interactions. The scheduled report runs Sunday morning for the prior Sunday-Saturday window when `SCHOLAR_REPORT_ENABLED=true`.

For manual or per-user reports, see `docs/scholar-reports.md`.
