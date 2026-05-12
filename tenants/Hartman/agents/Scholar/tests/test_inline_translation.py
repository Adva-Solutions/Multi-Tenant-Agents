from __future__ import annotations

from src.agent.inline_translation import detect_inline_translation_request


def test_detect_inline_hebrew_translation_with_project_hint() -> None:
    request = detect_inline_translation_request(
        'Switch to the persistent project "Yom Kippur in Antiquity". '
        "Translate this Hebrew into careful English and give one thesis sentence: "
        "אנחנו מכירים את יום הכיפורים כיום שמתרחש בי׳ בתשרי."
    )

    assert request is not None
    assert request.project_hint == "Yom Kippur in Antiquity"
    assert request.target_language == "english"
    assert request.source_text.startswith("אנחנו מכירים")
    assert request.include_thesis is True


def test_non_translation_turn_is_ignored() -> None:
    assert detect_inline_translation_request("Please list my saved projects.") is None
