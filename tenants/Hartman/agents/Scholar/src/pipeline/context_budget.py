"""Token budget management for Stage 2 section generation.

Calculates how much context budget is available for each section,
and decides whether documents need relevance-extraction (trimming)
to fit within the budget.
"""

from __future__ import annotations

from dataclasses import dataclass

from src.llm.base import LLMProvider


# Fixed overhead tokens (schema + plan + style guide + instructions)
FIXED_OVERHEAD_TOKENS = 5500

# Budget allocation ratios for the remaining context after fixed overhead
PREVIOUS_SECTIONS_RATIO = 0.3
SOURCE_DOCS_RATIO = 0.5
REFERENCE_DOCS_RATIO = 0.2


@dataclass
class ContextBudget:
    """Token budget breakdown for a single section generation call."""
    total_available: int
    fixed_overhead: int
    previous_sections_budget: int
    source_docs_budget: int
    reference_docs_budget: int
    output_reserve: int

    @property
    def remaining_for_docs(self) -> int:
        return self.source_docs_budget + self.reference_docs_budget


def calculate_budget(
    provider: LLMProvider,
    previous_sections_tokens: int,
    max_output_tokens: int = 4096,
) -> ContextBudget:
    """Calculate context budget for a section generation call.

    Args:
        provider: The LLM provider (for context_limit).
        previous_sections_tokens: Token count of already-generated sections.
        max_output_tokens: Reserved tokens for the model's response.

    Returns:
        ContextBudget with per-component token allocations.
    """
    total = provider.context_limit
    remaining = total - FIXED_OVERHEAD_TOKENS - max_output_tokens

    # Previous sections get their actual size, capped at 30% of remaining
    prev_budget = min(previous_sections_tokens, int(remaining * PREVIOUS_SECTIONS_RATIO))

    # Remaining after previous sections
    after_prev = remaining - prev_budget

    # Split between source and reference docs
    source_budget = int(after_prev * (SOURCE_DOCS_RATIO / (SOURCE_DOCS_RATIO + REFERENCE_DOCS_RATIO)))
    ref_budget = after_prev - source_budget

    return ContextBudget(
        total_available=total,
        fixed_overhead=FIXED_OVERHEAD_TOKENS,
        previous_sections_budget=prev_budget,
        source_docs_budget=source_budget,
        reference_docs_budget=ref_budget,
        output_reserve=max_output_tokens,
    )


def trim_documents_to_budget(
    doc_texts: dict[str, str],
    budget_tokens: int,
    provider: LLMProvider,
) -> dict[str, str]:
    """Trim a set of documents to fit within a token budget.

    Distributes budget evenly across documents. If any document is smaller
    than its share, the surplus is redistributed.

    Args:
        doc_texts: {doc_id: full_text} for documents to include.
        budget_tokens: Total token budget for these documents.
        provider: LLM provider for token counting.

    Returns:
        {doc_id: text} — possibly truncated to fit budget.
    """
    if not doc_texts:
        return {}

    # Count tokens for each document
    doc_tokens = {doc_id: provider.count_tokens(text) for doc_id, text in doc_texts.items()}
    total_tokens = sum(doc_tokens.values())

    # If everything fits, return as-is
    if total_tokens <= budget_tokens:
        return dict(doc_texts)

    # Proportional allocation — larger docs get proportionally more budget
    result: dict[str, str] = {}
    for doc_id, text in doc_texts.items():
        doc_token_count = doc_tokens[doc_id]
        if total_tokens > 0:
            share = int(budget_tokens * (doc_token_count / total_tokens))
        else:
            share = budget_tokens // len(doc_texts)

        if doc_token_count <= share:
            result[doc_id] = text
        else:
            # Truncate — rough estimate: chars_per_token * share
            hebrew_chars = sum(1 for c in text if "\u0590" <= c <= "\u05FF")
            chars_per_token = 2.0 if hebrew_chars / max(len(text), 1) > 0.3 else 3.5
            max_chars = int(share * chars_per_token)
            result[doc_id] = text[:max_chars] + "\n\n[... truncated to fit context budget ...]"

    return result
