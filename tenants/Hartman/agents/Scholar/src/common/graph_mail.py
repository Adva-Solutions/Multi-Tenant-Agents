"""Microsoft Graph email helpers for DOCX delivery."""

from __future__ import annotations

import base64
import time
from dataclasses import dataclass

import httpx
import structlog

from src.common.config import settings

logger = structlog.get_logger()

_token_cache: dict[str, dict[str, float | str]] = {}


def _ensure_app_graph_writes_available() -> None:
    if settings.is_delegated_graph_mode:
        raise RuntimeError(
            "Graph mail and drive write helpers are disabled in delegated read-only mode."
        )


def _normalize_tenant_id(tenant_id: str = "") -> str:
    return tenant_id.strip() or settings.graph_tenant_id or "common"


@dataclass(slots=True)
class GraphMailbox:
    user_id: str
    display_name: str
    email: str


def _normalize_email(value: str) -> str:
    return value.strip()


def _dedupe_emails(*emails: str) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for email in emails:
        normalized = _normalize_email(email)
        if not normalized:
            continue
        lowered = normalized.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        result.append(normalized)
    return result


async def _get_graph_token(tenant_id: str = "") -> str:
    _ensure_app_graph_writes_available()
    resolved_tenant_id = _normalize_tenant_id(tenant_id)
    cached = _token_cache.setdefault(resolved_tenant_id, {"access_token": "", "expires_at": 0.0})
    cached_token = str(cached["access_token"])
    expires_at = float(cached["expires_at"])
    if cached_token and expires_at > time.time() + 60:
        return cached_token

    token_url = f"https://login.microsoftonline.com/{resolved_tenant_id}/oauth2/v2.0/token"

    async with httpx.AsyncClient() as client:
        resp = await client.post(
            token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": settings.bot_app_id,
                "client_secret": settings.bot_app_password,
                "scope": "https://graph.microsoft.com/.default",
            },
        )
        resp.raise_for_status()
        data = resp.json()

    cached["access_token"] = data["access_token"]
    cached["expires_at"] = time.time() + data.get("expires_in", 3600)
    logger.info("graph_mail_token_acquired", expires_in=data.get("expires_in"), tenant_id=resolved_tenant_id)
    return str(data["access_token"])


async def resolve_mailbox(user_aad_id: str, *, tenant_id: str = "") -> GraphMailbox:
    """Resolve the target user's primary email address from Graph."""
    _ensure_app_graph_writes_available()
    token = await _get_graph_token(tenant_id=tenant_id)
    graph_base = "https://graph.microsoft.com/v1.0"
    url = f"{graph_base}/users/{user_aad_id}?$select=id,displayName,mail,userPrincipalName"

    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        resp.raise_for_status()
        data = resp.json()

    email = (data.get("mail") or data.get("userPrincipalName") or "").strip()
    if not email:
        raise ValueError(f"No deliverable email address found for user {user_aad_id}")

    mailbox = GraphMailbox(
        user_id=str(data.get("id") or user_aad_id),
        display_name=str(data.get("displayName") or email),
        email=email,
    )
    logger.info("graph_mailbox_resolved", user_id=mailbox.user_id, recipient_email=mailbox.email)
    return mailbox


async def resolve_mailbox_for_user_token(user_graph_token: str) -> GraphMailbox:
    """Resolve the signed-in user's mailbox from a delegated Graph token."""
    token = user_graph_token.strip()
    if not token:
        raise ValueError("A delegated Graph token is required for user-send email delivery.")

    url = "https://graph.microsoft.com/v1.0/me?$select=id,displayName,mail,userPrincipalName"
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        resp.raise_for_status()
        data = resp.json()

    email = (data.get("mail") or data.get("userPrincipalName") or "").strip()
    if not email:
        raise ValueError("No deliverable email address found for the signed-in user.")

    mailbox = GraphMailbox(
        user_id=str(data.get("id") or ""),
        display_name=str(data.get("displayName") or email),
        email=email,
    )
    logger.info("graph_mailbox_resolved_delegated", user_id=mailbox.user_id, recipient_email=mailbox.email)
    return mailbox


async def send_email(
    *,
    recipient_email: str,
    subject: str,
    body_text: str,
    body_html: str = "",
    tenant_id: str = "",
    sender_user_id: str = "",
) -> None:
    """Send a plain-text email using the configured Graph sender mailbox."""
    _ensure_app_graph_writes_available()
    token = await _get_graph_token(tenant_id=tenant_id)
    graph_base = "https://graph.microsoft.com/v1.0"
    sender_user_id = sender_user_id or (
        settings.graph_mail_sender_user_id
        or settings.manager_report_archive_user_id
        or recipient_email
    )
    url = f"{graph_base}/users/{sender_user_id}/sendMail"
    payload = {
        "message": {
            "subject": subject,
            "body": {
                "contentType": "HTML" if body_html else "Text",
                "content": body_html or body_text,
            },
            "toRecipients": [
                {
                    "emailAddress": {
                        "address": recipient_email,
                    }
                }
            ],
        },
        "saveToSentItems": False,
    }

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
        )
        resp.raise_for_status()

    logger.info(
        "graph_email_sent",
        recipient_email=recipient_email,
        sender_user_id=sender_user_id,
        subject=subject,
    )


async def send_docx_email(
    *,
    recipient_user_id: str,
    filename: str,
    docx_bytes: bytes,
    subject: str,
    body_text: str,
    body_html: str = "",
    graph_tenant_id: str = "",
    sender_user_id: str = "",
    user_graph_token: str = "",
    additional_recipient_email: str = "",
) -> str:
    """Send a DOCX email attachment to the specified Entra user."""
    return await send_file_email(
        recipient_user_id=recipient_user_id,
        filename=filename,
        content_bytes=docx_bytes,
        content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        subject=subject,
        body_text=body_text,
        body_html=body_html,
        graph_tenant_id=graph_tenant_id,
        sender_user_id=sender_user_id,
        user_graph_token=user_graph_token,
        additional_recipient_email=additional_recipient_email,
    )


async def send_file_email(
    *,
    recipient_user_id: str,
    filename: str,
    content_bytes: bytes,
    content_type: str,
    subject: str,
    body_text: str,
    body_html: str = "",
    graph_tenant_id: str = "",
    sender_user_id: str = "",
    user_graph_token: str = "",
    additional_recipient_email: str = "",
) -> str:
    """Send one file attachment to the specified Entra user."""
    if len(content_bytes) > settings.delivery_email_attachment_max_bytes:
        raise ValueError(
            f"Email attachment exceeds configured limit ({len(content_bytes)} bytes)"
        )
    extra_recipient = additional_recipient_email or settings.docx_email_additional_recipient
    graph_base = "https://graph.microsoft.com/v1.0"

    if settings.is_delegated_graph_mode:
        mailbox = await resolve_mailbox_for_user_token(user_graph_token)
        token = user_graph_token.strip()
        if not token:
            raise ValueError("A delegated Graph token is required for DOCX email delivery.")
        url = f"{graph_base}/me/sendMail"
        recipients = _dedupe_emails(mailbox.email, extra_recipient)
        if not recipients:
            raise ValueError("No recipient email address is available for DOCX delivery.")
        sender_user_id = mailbox.user_id or sender_user_id or "me"
    else:
        _ensure_app_graph_writes_available()
        mailbox = await resolve_mailbox(recipient_user_id, tenant_id=graph_tenant_id)
        token = await _get_graph_token(tenant_id=graph_tenant_id)
        resolved_tenant_id = _normalize_tenant_id(graph_tenant_id)
        sender_user_id = sender_user_id or (
            settings.graph_mail_sender_user_id if resolved_tenant_id == _normalize_tenant_id() else ""
        ) or mailbox.user_id
        url = f"{graph_base}/users/{sender_user_id}/sendMail"
        recipients = _dedupe_emails(mailbox.email, extra_recipient)

    payload = {
        "message": {
            "subject": subject,
            "body": {
                "contentType": "HTML" if body_html else "Text",
                "content": body_html or body_text,
            },
            "toRecipients": [
                {
                    "emailAddress": {
                        "address": recipient,
                        "name": mailbox.display_name if recipient.lower() == mailbox.email.lower() else recipient,
                    }
                }
                for recipient in recipients
            ],
            "attachments": [
                {
                    "@odata.type": "#microsoft.graph.fileAttachment",
                    "name": filename,
                    "contentType": content_type,
                    "contentBytes": base64.b64encode(content_bytes).decode("ascii"),
                }
            ],
        },
        "saveToSentItems": False,
    }

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {token}"},
            json=payload,
        )
        resp.raise_for_status()

    logger.info(
        "graph_mail_sent",
        recipient_user_id=recipient_user_id,
        recipient_email=",".join(recipients),
        sender_user_id=sender_user_id,
        filename=filename,
        attachment_bytes=len(content_bytes),
        content_type=content_type,
        delegated=settings.is_delegated_graph_mode,
    )
    return ",".join(recipients)


async def upload_file_to_drive(
    *,
    drive_user_id: str,
    folder_path: str,
    filename: str,
    content_bytes: bytes,
    content_type: str,
    tenant_id: str = "",
) -> str:
    """Upload a file into a user's OneDrive/SharePoint path with app credentials."""
    _ensure_app_graph_writes_available()
    token = await _get_graph_token(tenant_id=tenant_id)
    graph_base = "https://graph.microsoft.com/v1.0"
    normalized_folder = folder_path.strip("/")
    upload_path = f"{normalized_folder}/{filename}" if normalized_folder else filename
    url = f"{graph_base}/users/{drive_user_id}/drive/root:/{upload_path}:/content"

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.put(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": content_type,
            },
            content=content_bytes,
        )
        resp.raise_for_status()
        data = resp.json()

    web_url = str(data.get("webUrl") or "")
    logger.info(
        "graph_drive_file_uploaded",
        drive_user_id=drive_user_id,
        filename=filename,
        folder_path=normalized_folder,
        web_url=web_url,
        bytes_len=len(content_bytes),
    )
    return web_url
