"""Parse embedded air dates from FHS episode titles, e.g. 'Hope (Mar 20, 2024)'."""

from __future__ import annotations

import re
from datetime import datetime

# Trailing parenthetical: (Mar 20, 2024) or (November 13, 2024)
_TITLE_DATE_PATTERN = re.compile(
    r"\(\s*([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})\s*\)\s*$",
)


def parse_episode_title_date(title: str) -> str | None:
    """Return YYYYMMDD if the title ends with (Mon DD, YYYY), else None."""
    if not title or not title.strip():
        return None
    match = _TITLE_DATE_PATTERN.search(title.strip())
    if not match:
        return None
    month_token, day_s, year_s = match.group(1), match.group(2), match.group(3)
    day = int(day_s)
    year = int(year_s)
    for fmt in ("%b %d %Y", "%B %d %Y"):
        try:
            parsed = datetime.strptime(f"{month_token} {day} {year}", fmt)
            return parsed.strftime("%Y%m%d")
        except ValueError:
            continue
    return None


def effective_title_date(stored: str | None, title: str) -> str | None:
    """Prefer manifest field when valid; otherwise parse from title."""
    if stored and isinstance(stored, str) and len(stored.strip()) == 8 and stored.strip().isdigit():
        return stored.strip()
    return parse_episode_title_date(title)
