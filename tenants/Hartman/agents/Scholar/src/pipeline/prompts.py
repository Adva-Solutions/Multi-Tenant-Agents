"""Prompt loading — reads markdown prompt templates from the prompts/ directory."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

# Resolve prompts directory relative to project root
_PROMPTS_DIR = Path(__file__).resolve().parent.parent.parent / "prompts"
_DOCS_DIR = Path(__file__).resolve().parent.parent.parent / "docs"
_SCHEMAS_DIR = Path(__file__).resolve().parent.parent.parent / "schemas"


@lru_cache(maxsize=20)
def _read_file(path: str) -> str:
    """Read and cache a file's contents."""
    with open(path, "r", encoding="utf-8") as f:
        return f.read()


def _extract_system_prompt(markdown: str) -> str:
    """Extract the system prompt from a markdown file.

    Looks for content between ```...``` in the ## System Prompt section.
    """
    in_prompt = False
    lines: list[str] = []
    for line in markdown.split("\n"):
        if line.strip().startswith("```") and not in_prompt and not lines:
            in_prompt = True
            continue
        elif line.strip() == "```" and in_prompt:
            break
        elif in_prompt:
            lines.append(line)
    return "\n".join(lines) if lines else markdown


def load_stage0_prompt() -> str:
    """Load the Stage 0 summarization system prompt."""
    content = _read_file(str(_PROMPTS_DIR / "stage0-summarize.md"))
    return _extract_system_prompt(content)


def load_stage1_prompt() -> str:
    """Load the Stage 1 planning system prompt."""
    content = _read_file(str(_PROMPTS_DIR / "stage1-plan.md"))
    prompt = _extract_system_prompt(content)
    # Inject shared contract and the article plan schema
    contract = _read_file(str(_DOCS_DIR / "reshit-writing-contract.md"))
    schema = _read_file(str(_SCHEMAS_DIR / "article-plan.schema.json"))
    return prompt.replace("{reshit_contract}", contract).replace("{article_plan_schema}", schema)


def load_stage2_prompt() -> str:
    """Load the Stage 2 section generation system prompt."""
    content = _read_file(str(_PROMPTS_DIR / "stage2-generate.md"))
    prompt = _extract_system_prompt(content)
    # Inject the citation guide and shared contract
    contract = _read_file(str(_DOCS_DIR / "reshit-writing-contract.md"))
    citation_guide = _read_file(str(_DOCS_DIR / "citation-guide.md"))
    return (
        prompt.replace("{reshit_contract}", contract)
        .replace("{citation_guide_content}", citation_guide)
    )


def load_abstract_prompt() -> str:
    """Load the abstract generation system prompt."""
    content = _read_file(str(_PROMPTS_DIR / "stage2-abstract.md"))
    prompt = _extract_system_prompt(content)
    contract = _read_file(str(_DOCS_DIR / "reshit-writing-contract.md"))
    return prompt.replace("{reshit_contract}", contract)


def load_fast_path_prompt() -> str:
    """Load the fast path (single-call) system prompt."""
    content = _read_file(str(_PROMPTS_DIR / "fast-path.md"))
    prompt = _extract_system_prompt(content)
    # Inject contract, schema, and citation guide
    contract = _read_file(str(_DOCS_DIR / "reshit-writing-contract.md"))
    article_schema = _read_file(str(_SCHEMAS_DIR / "article.schema.json"))
    citation_guide = _read_file(str(_DOCS_DIR / "citation-guide.md"))
    return (
        prompt.replace("{reshit_contract}", contract)
        .replace("{article_schema}", article_schema)
        .replace("{citation_guide_content}", citation_guide)
    )


def load_article_spec() -> str:
    """Load the Reshit article specification (for context in prompts)."""
    return _read_file(str(_DOCS_DIR / "article-spec.md"))


def load_reshit_contract() -> str:
    """Load the shared Reshit writing contract."""
    return _read_file(str(_DOCS_DIR / "reshit-writing-contract.md"))


def load_citation_guide() -> str:
    """Load the Reshit citation format guide."""
    return _read_file(str(_DOCS_DIR / "citation-guide.md"))


def load_conversation_prompt() -> str:
    """Load the conversational system prompt for scholarly chat (legacy single-agent path)."""
    content = _read_file(str(_PROMPTS_DIR / "conversation.md"))
    return _extract_system_prompt(content)


def load_agent_persona() -> str:
    """Load the shared Reshit persona block injected into every specialized agent prompt."""
    return _read_file(str(_PROMPTS_DIR / "agents" / "_persona.md")).strip()


def load_agent_prompt(agent_name: str) -> str:
    """Load a specialized agent's system prompt and inject the shared persona.

    `agent_name` is the bare slug (e.g. "triage", "discovery", "source-compilation").
    The on-disk file lives at prompts/agents/{agent_name}.md and is parsed for the
    fenced system-prompt block, then has `{reshit_persona}` substituted. The
    `{scholar_profile_block}` and `{active_project_block}` placeholders are kept
    intact — those are filled at runtime by the context providers, not at load time.
    """
    path = _PROMPTS_DIR / "agents" / f"{agent_name}.md"
    content = _read_file(str(path))
    prompt = _extract_system_prompt(content)
    persona = load_agent_persona()
    return prompt.replace("{reshit_persona}", persona)
