# ruff: noqa: E402

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

load_dotenv(override=False)

from src.agent.reporting_shared import resolve_window
from src.agent.scholar_reports import compile_scholar_report


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the real Opus scholar analyzer without delivery.")
    parser.add_argument(
        "--window",
        default="last_week",
        choices=["last_week", "this_week", "last_7_days", "today", "yesterday"],
    )
    return parser.parse_args()


async def _main() -> None:
    args = _parse_args()
    start_date, end_date = resolve_window(args.window).as_tuple()
    report = await compile_scholar_report(start_date=start_date, end_date=end_date, schedule_kind="smoke")
    print(report.summary_text)
    print()
    print(report.detail_markdown[:4000])


if __name__ == "__main__":
    asyncio.run(_main())
