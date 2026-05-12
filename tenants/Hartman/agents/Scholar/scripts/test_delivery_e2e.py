"""End-to-end: same Kiddush HaShem scenario as examples/sample-input.json (condensed source text),
run real pipeline (fast path when under token budget), render DOCX, send via Microsoft Graph.

Usage:
  set DELIVERY_E2E_USER_AAD_ID=<Entra object id of mailbox that should receive the email>
  uv run python scripts/test_delivery_e2e.py

Optional:
  uv run python scripts/test_delivery_e2e.py --email-only
    Skips LLM; emails examples/sample-output.json as DOCX (validates Graph + formatter only).

Requires .env: LLM (Foundry or Anthropic), GRAPH_TENANT_ID, BOT_APP_ID, BOT_APP_PASSWORD
(same as graph_mail client credentials).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv

load_dotenv(override=False)

# Condensed “same source” as sample-input.json: research notes + reference stubs (Hebrew / English mix).
_E2E_SOURCE_NOTES = """מקורות מחקר (תמצית):
קידוש השם במסורת: רמב\"ם הלכות יסודי התורה — מסירות נפש, מניעת חילול בשעת אונס, והתנהגות מכבדת.
בשיח הציבורי בישראל המודרני המושג לא נעלם אלא עובר \"תרגום פונקציונלי\" לשפה אזרחית-ערכית.
טיילור (Secular Age): חילון כשינוי תנאי האמונה, לא כמחיקת מילים.
גנז: ציונות שוויונית ומרחב ציבורי משותף.
לובין: קידוש השם במחשבה הציונית-דתית.
"""

_E2E_REF_TAYLOR = """[Taylor, A Secular Age — תמצית] חילון מובן כמעבר בתנאי האפשרות של אמונה,
לא כהיעלמות מוחלטת של קטגוריות מוסריות."""

_E2E_REF_GANS = """[Gans — תמצית] מסגרת פוליטית שוויונית וזכויות מיעוטים; מתח בין הלכה למרחב משותף."""

_USER_PROMPT = (
    "Write a research article examining the concept of Kiddush HaShem and its transformation in "
    "modern Israeli secular public discourse. Use my research notes as the main source, and cite "
    "the Taylor and Gans references. Argue that secularization did not eliminate the concept but "
    "'functionally translated' it. Target a standard Reshit research article in Hebrew. "
    "Keep the article compact: intro, two body sections, conclusion; footnotes but not excessive."
)


async def _run_email_only(user_aad_id: str) -> None:
    from src.common.graph_mail import send_docx_email
    from src.common.logging import setup_logging
    from src.common.models import ReshitArticle
    from src.documents.formatter import format_docx

    setup_logging()
    root = Path(__file__).resolve().parent.parent
    out_path = root / "examples" / "sample-output.json"
    if not out_path.exists():
        raise SystemExit(f"Missing {out_path}")
    with open(out_path, encoding="utf-8") as f:
        article = ReshitArticle.model_validate(json.load(f))
    docx_bytes = format_docx(article)
    subject = f"E2E (email-only): {article.title_block.title_en or article.title_block.title_he}"
    recipient = await send_docx_email(
        recipient_user_id=user_aad_id,
        filename="reshit-e2e-sample-output.docx",
        docx_bytes=docx_bytes,
        subject=subject,
        body_text="Automated test: sample-output.json rendered to DOCX and sent via Graph.",
    )
    print(f"email_ok recipient={recipient} bytes={len(docx_bytes)}")


async def _run_full_pipeline(user_aad_id: str) -> None:
    from src.common.graph_mail import send_docx_email
    from src.common.logging import setup_logging
    from src.documents.formatter import format_docx
    from src.documents.resolver import DocumentInput
    from src.llm.factory import create_provider
    from src.pipeline.orchestrator import generate_article

    setup_logging()

    # Use file_type txt for in-memory UTF-8 (same filenames as sample-input.json for parity).
    documents: list[DocumentInput] = [
        DocumentInput(
            filename="research_notes_kiddush_hashem.docx",
            file_type="txt",
            content_bytes=_E2E_SOURCE_NOTES.encode("utf-8"),
            input_method="e2e",
        ),
        DocumentInput(
            filename="Taylor_Secular_Age_ch1.pdf",
            file_type="txt",
            content_bytes=_E2E_REF_TAYLOR.encode("utf-8"),
            input_method="e2e",
        ),
        DocumentInput(
            filename="Gans_Political_Theory_Jewish_People.pdf",
            file_type="txt",
            content_bytes=_E2E_REF_GANS.encode("utf-8"),
            input_method="e2e",
        ),
    ]

    provider = create_provider()
    print(f"pipeline_start provider={provider.name} model={provider.model}")
    article = await generate_article(documents, _USER_PROMPT, provider)
    title = article.title_block.title_en or article.title_block.title_he
    print(f"pipeline_ok title={title[:80]!r} sections={len(article.body.sections)}")

    docx_bytes = format_docx(article)
    safe = "".join(c if c.isalnum() or c in " -_" else "_" for c in title)[:72].strip() or "reshit-e2e"
    filename = f"{safe}.docx"
    subject = f"E2E: Your Reshit article is ready: {title}"
    recipient = await send_docx_email(
        recipient_user_id=user_aad_id,
        filename=filename,
        docx_bytes=docx_bytes,
        subject=subject,
        body_text=(
            "Automated end-to-end test: pipeline generated this article from the Kiddush HaShem "
            "fixture and attached the DOCX."
        ),
    )
    print(f"email_ok recipient={recipient} bytes={len(docx_bytes)} file={filename}")


async def main() -> None:
    parser = argparse.ArgumentParser(description="E2E pipeline + Graph email delivery")
    parser.add_argument(
        "--email-only",
        action="store_true",
        help="Skip LLM; email examples/sample-output.json as DOCX",
    )
    args = parser.parse_args()

    user_aad_id = (os.environ.get("DELIVERY_E2E_USER_AAD_ID") or "").strip()
    if not user_aad_id:
        raise SystemExit(
            "Set DELIVERY_E2E_USER_AAD_ID to the Entra object ID of the user who should receive the test email."
        )

    if args.email_only:
        await _run_email_only(user_aad_id)
    else:
        await _run_full_pipeline(user_aad_id)


if __name__ == "__main__":
    asyncio.run(main())
