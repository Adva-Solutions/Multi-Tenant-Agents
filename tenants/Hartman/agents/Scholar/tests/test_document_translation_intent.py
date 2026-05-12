from src.agent.document_translation_intent import detect_document_translation_request


def test_detects_attached_document_translation_to_english():
    request = detect_document_translation_request(
        "Please translate the attached document to English.",
        has_attachments=True,
    )

    assert request is not None
    assert request.target_language == "en"


def test_does_not_detect_pasted_inline_translation_without_attachment():
    request = detect_document_translation_request(
        "Please translate this Hebrew paragraph to English: שלום",
        has_attachments=False,
    )

    assert request is None


def test_detects_hebrew_attachment_translation_to_hebrew():
    request = detect_document_translation_request(
        "תרגם את הקובץ המצורף לעברית",
        has_attachments=True,
    )

    assert request is not None
    assert request.target_language == "he"


def test_explicit_target_language_wins_over_source_metadata():
    request = detect_document_translation_request(
        (
            "Translate Mijal-Bitton_Identity-Politics_iEngage-Global-Online-Class_Jun-9-2020.pdf "
            "to Hebrew and email me the translated document.\n\n"
            "Mijal-Bitton_Identity-Politics_iEngage-Global-Online-Class_Jun-9-2020.pdf "
            "(11pp, english)"
        ),
        has_attachments=True,
    )

    assert request is not None
    assert request.target_language == "he"
