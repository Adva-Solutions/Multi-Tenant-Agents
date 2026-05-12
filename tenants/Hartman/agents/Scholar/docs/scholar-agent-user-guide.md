# Scholar Agent User Guide

## What The Scholar Agent Is

The Scholar Agent is a writing and research assistant for scholars working on *Reshit* articles and related scholarly pieces. It can help you organize projects, read your working materials, propose article plans, draft sections, revise arguments, translate documents, and prepare finished drafts for delivery.

The agent is not meant to replace your judgment. It works best as a scholarly partner: you bring the questions, sources, draft materials, and intellectual direction; the agent helps structure, translate, draft, and revise.

## What You Can Use It For

You can ask the agent to help with:

- creating and managing separate writing projects
- sharpening a thesis or research question
- organizing source materials and reference materials
- proposing a *Reshit*-style article plan
- drafting a full article after you approve the plan
- drafting or revising individual sections
- translating attached documents while preserving document format
- translating short pasted passages
- improving academic Hebrew or English prose
- preparing a DOCX draft and emailing it to you

## Projects

The agent supports persistent projects for each scholar. Use projects when you are working on more than one article, lecture, translation, or research note.

Examples:

> Create a new project called "Kiddush HaShem in Israeli Secular Public." It is an English full article.

> Create a new project called "Yom Kippur in Antiquity." It is a Hebrew researchers' desk piece.

> List my projects.

> Switch to the Yom Kippur project.

> What do you remember about the active project?

Projects help the agent keep separate topics from bleeding into each other. If you are switching between pieces, explicitly ask the agent to switch projects before giving new instructions.

## Source Documents And Reference Documents

The agent distinguishes between two kinds of materials.

**Source documents** are your own working materials: notes, outlines, drafts, lectures, conference papers, teaching materials, or pasted excerpts. These are the materials the agent should synthesize from.

**Reference documents** are published scholarship or supporting works you want the agent to cite, engage, summarize, or use for framing.

When you upload files, tell the agent which are which:

> The DOCX draft and lecture outline are my source documents. The PDF articles are reference documents.

If you do not explain the difference, the agent will try to infer it, but explicit instructions are more reliable.

## Adding Materials

You can provide materials in several ways:

- attach a `DOCX`, `PDF`, `PPTX`, or `TXT` file in the chat
- refer to a file in SharePoint or OneDrive if the bot has access
- paste an excerpt directly into the conversation
- ask the agent to suggest possible web sources for a topic or debate
- add more materials later in the project

If file lookup fails, attach the file directly or paste the relevant passage. For long documents, attachment is better than pasting.

Web source suggestions are candidates only. The agent will show titles, links, and short snippets, but it will not add web results to your project inventory unless you explicitly ask it to log a specific source.

## Recommended Workflow For A Full Article

### 1. Start With The Project

Tell the agent what project you want to work on.

> Switch to my project "Yom Kippur in Antiquity."

If the project does not exist yet:

> Create a project called "Yom Kippur in Antiquity." It should be a Hebrew researchers' desk piece.

### 2. Give The Agent Your Materials

Attach or paste the relevant source material, and describe how it should be used.

> Use the attached lecture outline and draft as my source documents. Use the attached article PDFs as reference documents.

### 3. Ask For A Plan First

For full article generation, ask for a plan before drafting.

> First ingest the materials and propose a *Reshit*-style article plan. Do not draft yet.

The agent will read the materials, summarize what it finds, and propose an article structure.

### 4. Review And Approve The Plan

Read the plan carefully. You can ask for changes:

> Move the section on ritual grammar earlier.

> Make the thesis more cautious.

> Add a section on Megillat Taanit.

When the plan is right, approve it:

> This plan works. Proceed to draft the full article.

### 5. Let Long Drafting Run In The Background

Full article drafting can take time. When the agent queues a long job, it may post progress updates and then email a DOCX when the draft is ready.

You can continue the conversation, but avoid repeatedly submitting the same long generation request while one is already running.

## Translation

The agent supports two kinds of translation.

### Full Document Translation

For long files, attach the document and ask for document translation:

> Translate the attached document to English.

> Please translate this attached DOCX into Hebrew.

Full document translation uses Microsoft document translation and is designed to preserve the original file format when possible. The translated document is processed in the background and emailed to you when ready.

Use this for long documents, polished drafts, articles, lecture files, and files where formatting matters.

### Short Passage Translation

For a paragraph or short excerpt, paste the text directly:

> Translate the following Hebrew passage into careful academic English.

This is useful for short passages, but it is not the recommended path for full documents.

## Revision And Editing

After the agent drafts something, give specific feedback. The more concrete you are, the better the revision will be.

Useful revision requests:

> Shorten the introduction and state the thesis earlier.

> Keep the argument, but make the tone less certain.

> Add a footnote engaging Mishnah Yoma.

> Rewrite this section in more formal academic Hebrew.

> Turn this into a shorter researchers' desk piece.

Avoid vague requests like "make it better" unless you also explain what kind of improvement you want.

## Saving And Delivery

When a draft is ready, ask the agent to prepare or email the DOCX:

> Email me the completed DOCX.

> Save or deliver the current article draft.

For long article generation, DOCX delivery may happen automatically after the background job finishes.

## Good Prompts

### Starting A New Article

> I am working on a *Reshit* article about Kiddush HaShem in contemporary Israeli secular discourse. Create a project for it, then help me organize the materials before drafting.

### Planning From Documents

> I am attaching my draft and two reference articles. The draft is my source document; the PDFs are reference documents. Please ingest them and propose a plan for a Hebrew *Reshit* article. Do not draft yet.

### Producing A Full Draft

> The plan is approved. Draft the full article in formal academic Hebrew, with section headings, footnotes, and an English abstract.

### Translating A Full File

> Translate the attached DOCX to English and email me the translated file.

### Asking What The Agent Remembers

> What is the current state of this project? Please list the title, language, type, thesis, sources, and open questions you have stored.

## What To Check Carefully

Always review:

- whether the thesis is actually yours
- whether the article structure reflects your intended argument
- whether the agent has confused source documents and reference documents
- whether citations and footnotes are accurate
- whether Hebrew and English translations preserve the scholarly register
- whether any claim is stated too strongly
- whether important primary sources or secondary literature are missing

The agent can draft quickly, but scholarly responsibility remains with the author.

## Common Problems And What To Do

### The Agent Cannot Find A File

Attach the file directly in chat, or paste the relevant passage. If the file is in SharePoint or OneDrive, make sure your account has permission to open it.

### The Agent Starts Planning When You Wanted Translation

For full document translation, be explicit:

> Translate the attached document to English.

Mention both "translate" and "attached document" or "file."

### The Agent Says A Long Job Is Still Running

Wait for the completion message or email. Long drafting and document translation are background jobs.

### The Draft Is Too Generic

Give more of your own material and clarify the argument:

> Use my lecture outline as the conceptual anchor. Do not invent a new thesis. Build from this working claim...

### Two Projects Are Getting Mixed

Ask the agent to list projects and switch explicitly:

> List my projects, then switch to "Yom Kippur in Antiquity."

## Best Practices

- Create a separate project for each article or major piece.
- Tell the agent what kind of piece you want: full article, researchers' desk piece, abstract, translation, revision, or outline.
- Distinguish source documents from reference documents.
- Approve the plan before asking for a full draft.
- Use full document translation for attached files, not pasted long text.
- Give specific revision instructions.
- Treat the output as a strong first draft, not as a final scholarly submission.

