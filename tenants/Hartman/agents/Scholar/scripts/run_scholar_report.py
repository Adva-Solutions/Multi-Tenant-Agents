# ruff: noqa: E402

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(override=False)

from src.agent.reporting_shared import resolve_window
from src.agent.scholar_reports import compile_scholar_report, deliver_scholar_report


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a Hartman Scholar report.")
    parser.add_argument("--window", default="", choices=["last_week", "this_week", "last_7_days", "today", "yesterday"])
    parser.add_argument("--start", default="")
    parser.add_argument("--end", default="")
    parser.add_argument(
        "--user",
        default="",
        help="Exact user_display_name or user_aad_id from interaction audit rows.",
    )
    parser.add_argument("--deliver", action="store_true", help="Email and archive the report.")
    parser.add_argument("--out", default="", help="Optional markdown output path.")
    return parser.parse_args()


async def _main() -> None:
    args = _parse_args()
    if args.start and args.end:
        start_date, end_date = args.start, args.end
    elif args.window:
        start_date, end_date = resolve_window(args.window).as_tuple()
    else:
        raise SystemExit("Provide --window or --start/--end.")

    user_aad_id = args.user if args.user and "-" in args.user else ""
    user_display_name = "" if user_aad_id else args.user
    report = await compile_scholar_report(
        start_date=start_date,
        end_date=end_date,
        schedule_kind="custom",
        user_aad_id=user_aad_id,
        user_display_name=user_display_name,
    )
    if args.deliver:
        report = await deliver_scholar_report(report)

    if args.out:
        out_path = Path(args.out)
        out_path.write_text(report.detail_markdown, encoding="utf-8")
    else:
        with NamedTemporaryFile("w", suffix=".md", prefix="scholar-report-", delete=False, encoding="utf-8") as handle:
            handle.write(report.detail_markdown)
            out_path = Path(handle.name)

    print(report.summary_text)
    print()
    print(f"Markdown written to: {out_path}")
    if report.archived_report_url:
        print(f"Archived report URL: {report.archived_report_url}")


if __name__ == "__main__":
    asyncio.run(_main())
