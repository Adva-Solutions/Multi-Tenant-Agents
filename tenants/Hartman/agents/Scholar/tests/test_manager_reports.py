from __future__ import annotations

from src.agent import manager_reports
from src.common.models import InteractionAuditRecord, OutputArtifactAudit


def test_summarize_inbound_attachments_detects_urls_and_inline_content() -> None:
    attachments = [
        {
            "name": "draft.docx",
            "contentType": "application/vnd.microsoft.teams.file.download.info",
            "contentUrl": "https://files.test/draft.docx",
            "content": {
                "fileDownloadInfo": {"downloadUrl": "https://files.test/draft.docx"},
            },
        },
        {
            "name": "notes.txt",
            "contentType": "text/plain",
            "content": "inline text",
        },
    ]

    summary = manager_reports.summarize_inbound_attachments(attachments)

    assert len(summary) == 2
    assert summary[0].has_content_url is True
    assert summary[0].has_download_url is True
    assert summary[0].file_type == "docx"
    assert summary[1].has_inline_content is True
    assert summary[1].file_type == "txt"


async def test_compile_daily_manager_report_counts_users_failures_and_artifacts(monkeypatch) -> None:
    interactions = [
        InteractionAuditRecord(
            id="conv-1:act-1",
            audit_date="2026-04-12",
            conversation_id="conv-1",
            activity_id="act-1",
            from_user_id="29:user-1",
            user_display_name="User One",
            user_aad_id="user-1",
            tenant_id="tenant-a",
            intent="start",
            user_prompt="Write article",
            assistant_response="Plan ready",
            response_delivery_status="sent",
            output_artifacts=[
                OutputArtifactAudit(
                    artifact_kind="docx",
                    filename="article.docx",
                    delivery_method="email",
                    status="emailed",
                    size_bytes=1024,
                )
            ],
            created_at="2026-04-12T09:00:00+00:00",
        ),
        InteractionAuditRecord(
            id="conv-2:act-2",
            audit_date="2026-04-12",
            conversation_id="conv-2",
            activity_id="act-2",
            from_user_id="29:user-2",
            user_display_name="User Two",
            user_aad_id="user-2",
            tenant_id="tenant-b",
            intent="save",
            user_prompt="Email it again",
            assistant_response="I hit an error",
            response_delivery_status="delivery_failed",
            error_details="SMTP issue",
            created_at="2026-04-12T10:00:00+00:00",
        ),
    ]

    async def fake_query(report_date: str):
        assert report_date == "2026-04-12"
        return interactions

    monkeypatch.setattr(manager_reports, "_query_interactions_for_date", fake_query)
    monkeypatch.setattr(manager_reports.settings, "manager_report_recipient_email", "manager@example.com")

    report = await manager_reports.compile_daily_manager_report("2026-04-12")

    assert report.total_interactions == 2
    assert report.unique_users == 2
    assert report.failure_count == 1
    assert report.recipient_email == "manager@example.com"
    assert "Total interactions: 2" in report.summary_text
    assert "## Interaction 1" in report.detail_markdown
    assert "### Assistant Response" in report.detail_markdown
    assert "article.docx" in report.detail_markdown
    assert "User One" in report.detail_markdown
    assert "tenant-a" in report.detail_markdown
