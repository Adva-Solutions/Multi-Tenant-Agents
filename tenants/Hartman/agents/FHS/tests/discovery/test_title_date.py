from __future__ import annotations

import pytest

from src.discovery.title_date import effective_title_date, parse_episode_title_date


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Hope (Mar 20, 2024)", "20240320"),
        ("Amsterdam (Nov 13, 2024)", "20241113"),
        ("Faces of the Hostages (Feb 12, 2025)", "20250212"),
        ("Something without a date", None),
        ("Partial (Mar 20)", None),
    ],
)
def test_parse_episode_title_date(title: str, expected: str | None) -> None:
    assert parse_episode_title_date(title) == expected


def test_effective_title_date_prefers_stored() -> None:
    assert effective_title_date("20240101", "Ignored (Mar 1, 2024)") == "20240101"


def test_effective_title_date_falls_back_to_title() -> None:
    assert effective_title_date("", "Hope (Mar 20, 2024)") == "20240320"
    assert effective_title_date(None, "Hope (Mar 20, 2024)") == "20240320"
