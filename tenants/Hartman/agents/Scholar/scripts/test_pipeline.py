"""Integration test: run the full pipeline with sample-input.json.

Usage:
    uv run python scripts/test_pipeline.py

Requires either:
  - ANTHROPIC_API_KEY in .env (for direct Anthropic API)
  - FOUNDRY_RESOURCE_NAME in .env (for Azure Foundry)
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

# Add project root to path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv
load_dotenv(override=False)


async def main():
    from src.common.logging import setup_logging
    from src.documents.resolver import DocumentInput
    from src.llm.factory import create_provider
    from src.pipeline.orchestrator import generate_article

    setup_logging()

    # Load sample input
    sample_path = Path(__file__).resolve().parent.parent / "examples" / "sample-input.json"
    if not sample_path.exists():
        print(f"Sample input not found at {sample_path}")
        return

    with open(sample_path, "r", encoding="utf-8") as f:
        sample = json.load(f)

    user_prompt = sample.get("user_prompt", "Write a Reshit article from these sources.")
    documents_data = sample.get("documents", [])

    # Convert sample documents to DocumentInput objects
    documents: list[DocumentInput] = []
    for doc in documents_data:
        # Sample input has text content directly — wrap as mock DocumentInput
        text = doc.get("text", doc.get("content", ""))
        filename = doc.get("filename", f"doc_{len(documents) + 1}.txt")
        documents.append(DocumentInput(
            filename=filename,
            file_type=doc.get("file_type", "docx"),
            content_bytes=text.encode("utf-8") if isinstance(text, str) else text,
            input_method="test",
        ))

    print(f"Loaded {len(documents)} documents from sample input")
    print(f"User prompt: {user_prompt[:100]}...")

    # Create provider
    provider = create_provider()
    print(f"Using LLM provider: {provider.name} (context limit: {provider.context_limit:,})")

    # Run pipeline
    print("\nRunning pipeline...")
    article = await generate_article(documents, user_prompt, provider)

    # Print results
    print("\n" + "=" * 60)
    print("ARTICLE GENERATED SUCCESSFULLY")
    print("=" * 60)
    print(f"Title (HE): {article.title_block.title_he}")
    print(f"Title (EN): {article.title_block.title_en}")
    print(f"Type: {article.title_block.article_type}")
    print(f"Sections: {len(article.body.sections)}")
    print(f"Footnotes: {len(article.footnotes)}")
    print(f"Abstract length: {len(article.abstract_en.text)} chars")

    for i, section in enumerate(article.body.sections):
        print(f"  Section {i + 1}: {section.header} ({section.role}) — {len(section.text)} chars")

    # Save output
    output_path = Path(__file__).resolve().parent.parent / "examples" / "test-output.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(article.model_dump(), f, ensure_ascii=False, indent=2)
    print(f"\nFull output saved to: {output_path}")

    # Validate against schema
    schema_path = Path(__file__).resolve().parent.parent / "schemas" / "article.schema.json"
    try:
        import jsonschema
        with open(schema_path, "r", encoding="utf-8") as f:
            schema = json.load(f)
        jsonschema.validate(article.model_dump(), schema)
        print("Schema validation: PASSED")
    except ImportError:
        print("Schema validation: SKIPPED (jsonschema not installed)")
    except jsonschema.ValidationError as e:
        print(f"Schema validation: FAILED — {e.message}")


if __name__ == "__main__":
    asyncio.run(main())
