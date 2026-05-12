"""Interactive RAG query testing against the FHS podcast index."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv
load_dotenv(override=True)

from src.common.logging import setup_logging
from src.retrieval.response_generator import generate_response

setup_logging()


async def main() -> None:
    query = " ".join(sys.argv[1:]) if len(sys.argv) > 1 else None

    if query:
        # Single query mode
        await _run_query(query)
    else:
        # Interactive mode
        print("FHS Podcast RAG — Interactive Query Mode")
        print("Type 'quit' to exit\n")

        while True:
            try:
                query = input("Question: ").strip()
            except (EOFError, KeyboardInterrupt):
                break

            if not query or query.lower() in ("quit", "exit", "q"):
                break

            await _run_query(query)
            print()


async def _run_query(query: str) -> None:
    print(f"\nSearching for: {query}\n")
    result = await generate_response(query)

    print(result.answer)

    if result.citations:
        print(f"\n{'─' * 60}")
        print("Sources:")
        for i, cite in enumerate(result.citations, 1):
            if cite.youtube_url:
                print(f"  {i}. [{cite.citation_text}]({cite.youtube_url})")
            else:
                print(f"  {i}. {cite.citation_text}")


if __name__ == "__main__":
    asyncio.run(main())
