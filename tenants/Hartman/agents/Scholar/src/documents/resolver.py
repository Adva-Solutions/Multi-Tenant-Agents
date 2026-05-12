"""Document resolution for M365 Copilot and direct API.

In delegated mode, Graph reads run with the signed-in user's token so the app
can only access files the user can already open. Legacy app-only Graph access
is retained behind config while the hosted deployment migrates.

For direct API usage, documents can also be provided as raw bytes.
"""

from __future__ import annotations

import base64
import binascii
import io
import re
import zipfile

import httpx
import structlog

from src.common.config import settings

logger = structlog.get_logger()

# Extension pattern reused across regexes
_EXTENSIONS = r"\.(?:docx|pdf|txt|doc|pptx)"

# Instruction boundary patterns — split into groups so overlapping phrases
# are each discovered independently by finditer (which returns non-overlapping
# matches within a single pattern).  "of this" and "this text" share "this",
# so they MUST be in separate groups.
_BOUNDARY_PATTERNS = [
    re.compile(
        r"\b(?:summarize|summary|write|analyze|analyse|review|read|check|edit|"
        r"translate|compare|explain|describe|extract|draft|create|generate|"
        r"please|short|using|or|with|vs|the|my|your|"
        # Nouns that precede filenames but aren't part of them:
        r"documents?|attachments?)\b",
        re.IGNORECASE,
    ),
    # "this X" phrases (start with "this")
    re.compile(
        r"\b(?:this text|this file)\b",
        re.IGNORECASE,
    ),
    # "X this" phrases (end with "this") — separate so they don't steal "this"
    re.compile(
        r"\b(?:of this|about this)\b",
        re.IGNORECASE,
    ),
    # Other multi-word phrases (no overlap)
    re.compile(
        r"\b(?:the following|here is|help me|into article|into an article|from my)\b",
        re.IGNORECASE,
    ),
]


class DocumentInput:
    """A document ready for pipeline processing."""

    def __init__(
        self,
        filename: str,
        file_type: str,
        content_bytes: bytes,
        input_method: str = "",
    ) -> None:
        self.filename = filename
        self.file_type = file_type
        self.content_bytes = content_bytes
        self.input_method = input_method


def extract_file_references(text: str) -> list[str]:
    """Extract file names from Copilot message text.

    Copilot puts referenced filenames directly in the text field.
    Uses two strategies:
      1. Non-space filenames (hyphens/underscores): highest confidence
      2. Walk backward from extension to capture filenames with spaces
    """
    matches: list[str] = []

    # Strategy 1: Contiguous non-whitespace filenames (most common)
    # Handles: Mijal-Bitton_Identity-Politics_Jun-9-2020.pdf
    #          recent_kurtzer_short_transcription.txt
    #          report.docx
    for m in re.finditer(rf"(\S+{_EXTENSIONS})\b", text, re.IGNORECASE):
        fn = m.group(1).strip().strip("\"'")
        if fn and len(fn) > 4:
            matches.append(fn)

    # Strategy 2: Filenames with spaces — walk backward from each extension
    # Handles: Beit Berl Lighthouse Interim Report Feb 26 (1).docx
    for m in re.finditer(rf"(\S+{_EXTENSIONS})", text, re.IGNORECASE):
        nospace_name = m.group(1).strip("\"'")
        ext_start = m.start()

        # Look at text before this non-space match
        prefix = text[:ext_start]
        if not prefix or prefix[-1] != " ":
            continue  # No space before — Strategy 1 already got the full name

        # Find where the filename starts by looking for instruction boundaries
        full_start = _find_filename_start(prefix)
        full_name = text[full_start : m.end()].strip().strip("\"'")

        # Only use if longer than the no-space match and looks like a filename
        if (
            full_name
            and len(full_name) > len(nospace_name) + 2
            and full_name not in matches
            and _looks_like_filename(full_name)
        ):
            # Replace the shorter match with the fuller version
            if nospace_name in matches:
                matches[matches.index(nospace_name)] = full_name
            else:
                matches.append(full_name)

    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for fn in matches:
        key = fn.lower()
        if key not in seen:
            seen.add(key)
            unique.append(fn)

    logger.info(
        "file_references_extracted",
        count=len(unique),
        files=unique,
        text_preview=text[:200],
    )
    return unique


def _find_filename_start(prefix: str) -> int:
    """Find where a filename with spaces begins in the prefix text.

    Uses two types of boundaries:
    1. File extension followed by space — a previous file ends there
    2. Instruction boundary words — user instructions end there
    The rightmost boundary wins.
    """
    last_boundary = -1

    # Hard boundary: a previous file extension followed by whitespace
    # e.g., "report.pdf FTJ Faith..." → the space after .pdf is a hard stop
    for m in re.finditer(rf"{_EXTENSIONS}\s", prefix, re.IGNORECASE):
        if m.end() > last_boundary:
            last_boundary = m.end()

    # Sentence boundary: Copilot often emits "instruction. Filename.pdf" when
    # work-context files are represented as message text rather than attachments.
    for m in re.finditer(r"[.!?]\s+", prefix):
        if m.end() > last_boundary:
            last_boundary = m.end()

    # Soft boundary: instruction words
    for pattern in _BOUNDARY_PATTERNS:
        for m in pattern.finditer(prefix):
            boundary_end = m.end()
            # Skip whitespace after the boundary word
            while boundary_end < len(prefix) and prefix[boundary_end] in " \t":
                boundary_end += 1
            if boundary_end > last_boundary:
                last_boundary = boundary_end

    if last_boundary >= 0:
        return last_boundary

    # No boundary found — use start of line or last newline
    last_newline = prefix.rfind("\n")
    if last_newline >= 0:
        return last_newline + 1
    return 0


def _looks_like_filename(candidate: str) -> bool:
    """Heuristic: does this string look like a plausible filename?"""
    if len(candidate) > 200:
        return False
    if "\n" in candidate or "\r" in candidate:
        return False
    if re.match(r"^(?:user|assistant|system)\s*:", candidate, re.IGNORECASE):
        return False
    if not re.search(rf"{_EXTENSIONS}$", candidate, re.IGNORECASE):
        return False
    # Reject if it starts with instruction verbs or conjunctions
    if re.match(
        r"^(?:write|please|summarize|can you|analyze|i want|help me|and|or)\s",
        candidate,
        re.IGNORECASE,
    ):
        return False
    # Reject if there's a file extension in the MIDDLE (multiple files merged)
    # e.g. "report.pdf and summary.docx" has ".pdf " mid-string
    return not re.search(rf"{_EXTENSIONS}\s", candidate, re.IGNORECASE)


def classify_file_type(filename: str) -> str | None:
    """Determine file type from filename extension."""
    lower = filename.lower()
    if lower.endswith(".docx"):
        return "docx"
    elif lower.endswith(".pdf"):
        return "pdf"
    elif lower.endswith(".txt"):
        return "txt"
    elif lower.endswith(".pptx"):
        return "pptx"
    return None


def _is_legacy_word_attachment(name: str, content_type: str, content: object) -> bool:
    """Detect classic .doc files, which python-docx cannot parse."""
    normalized_name = name.lower()
    normalized_content_type = content_type.lower()
    nested_file_type = ""
    if isinstance(content, dict):
        nested_file_type = str(content.get("fileType") or "").lower().lstrip(".")

    return (
        normalized_name.endswith(".doc")
        or normalized_content_type == "application/msword"
        or nested_file_type == "doc"
    )


def _classify_attachment_file_type(name: str, content_type: str, content: object) -> str | None:
    """Infer attachment type from name, MIME type, or Teams file metadata."""
    if _is_legacy_word_attachment(name, content_type, content):
        return None

    file_type = classify_file_type(name)
    if file_type:
        return file_type

    nested_file_type = ""
    if isinstance(content, dict):
        nested_file_type = str(content.get("fileType") or "").lower().lstrip(".")
        if nested_file_type in {"docx", "pdf", "txt", "pptx"}:
            return nested_file_type

    normalized_content_type = content_type.lower()
    if "wordprocessingml" in normalized_content_type:
        return "docx"
    if "pdf" in normalized_content_type:
        return "pdf"
    if normalized_content_type.startswith("text/") or normalized_content_type == "text/plain":
        return "txt"
    if "presentationml" in normalized_content_type or "powerpoint" in normalized_content_type:
        return "pptx"
    return None


def _attachment_download_url(content_url: str, content: object) -> str:
    """Extract the best download URL from a Bot Framework or Teams attachment."""
    if content_url:
        return content_url
    if not isinstance(content, dict):
        return ""

    download_url = content.get("downloadUrl")
    if isinstance(download_url, str) and download_url:
        return download_url

    file_download_info = content.get("fileDownloadInfo")
    if isinstance(file_download_info, dict):
        nested_url = file_download_info.get("downloadUrl")
        if isinstance(nested_url, str) and nested_url:
            return nested_url

    return ""


def _is_microsoft_cloud_url(url: str) -> bool:
    """Return whether a URL is a SharePoint/OneDrive web URL, not raw bytes."""
    lowered = (url or "").lower()
    return (
        "sharepoint.com/" in lowered
        or "onedrive.live.com/" in lowered
        or "1drv.ms/" in lowered
    )


def _graph_share_url(web_url: str) -> str:
    """Build the Graph shares endpoint URL for a SharePoint/OneDrive sharing URL."""
    encoded = base64.urlsafe_b64encode(web_url.encode("utf-8")).decode("ascii").rstrip("=")
    return f"https://graph.microsoft.com/v1.0/shares/u!{encoded}/driveItem"


async def _download_share_link(
    client: httpx.AsyncClient,
    token: str,
    web_url: str,
    filename: str,
    file_type: str,
) -> DocumentInput | None:
    """Download a SharePoint/OneDrive web URL through Microsoft Graph."""
    if not token:
        logger.warning("share_link_missing_delegated_token", filename=filename)
        return None

    headers = {"Authorization": f"Bearer {token}"}
    item_resp = await client.get(_graph_share_url(web_url), headers=headers)
    if item_resp.status_code != 200:
        logger.warning(
            "share_link_lookup_failed",
            filename=filename,
            status=item_resp.status_code,
            body=_safe_response_body(item_resp),
        )
        return None

    return await _download_drive_item(
        client,
        token,
        "https://graph.microsoft.com/v1.0",
        item_resp.json(),
        filename,
        file_type,
        input_method="graph_share_link",
    )


def _looks_like_docx_bytes(file_bytes: bytes) -> bool:
    """Validate that the payload looks like a DOCX package."""
    if not file_bytes:
        return False
    buffer = io.BytesIO(file_bytes)
    if not zipfile.is_zipfile(buffer):
        return False
    try:
        buffer.seek(0)
        with zipfile.ZipFile(buffer, "r") as archive:
            names = set(archive.namelist())
    except zipfile.BadZipFile:
        return False
    return "[Content_Types].xml" in names and "word/document.xml" in names


def _decode_base64_payload(value: str) -> bytes | None:
    """Decode base64 payloads when attachment content arrives inline."""
    compact = "".join(value.split())
    if len(compact) < 32 or len(compact) % 4 != 0:
        return None
    try:
        return base64.b64decode(compact, validate=True)
    except (ValueError, binascii.Error):
        return None


def _coerce_inline_attachment_bytes(content: object, file_type: str) -> bytes | None:
    """Extract inline attachment bytes from Bot payload content."""
    if isinstance(content, str) and content:
        decoded = _decode_base64_payload(content)
        if decoded is not None:
            return decoded
        if file_type == "txt":
            return content.encode("utf-8")
        return None

    if not isinstance(content, dict):
        return None

    for key in ("contentBytes", "fileBytes", "data"):
        raw_value = content.get(key)
        if isinstance(raw_value, str) and raw_value:
            decoded = _decode_base64_payload(raw_value)
            if decoded is not None:
                return decoded

    text_value = content.get("text")
    if isinstance(text_value, str) and text_value:
        if file_type == "txt":
            return text_value.encode("utf-8")
        decoded = _decode_base64_payload(text_value)
        if decoded is not None:
            return decoded
    return None


def _validate_attachment_payload(filename: str, file_type: str, file_bytes: bytes) -> None:
    """Reject mismatched attachment payloads before downstream extraction."""
    if file_type == "docx" and not _looks_like_docx_bytes(file_bytes):
        raise ValueError(
            f"{filename or 'attachment'} was detected as a DOCX attachment but the payload was not a valid .docx file."
        )


# ── Graph API helpers ──


def _safe_response_body(resp: httpx.Response) -> str:
    """Extract response body text for logging, truncated."""
    try:
        return resp.text[:500]
    except Exception:
        return "<unreadable>"


async def _get_graph_app_token(tenant_id: str = "") -> str:
    """Get an app-only Graph API token using the bot credentials."""
    import time

    if not hasattr(_get_graph_app_token, "_cache"):
        _get_graph_app_token._cache = {}

    resolved_tenant_id = tenant_id.strip() or settings.graph_tenant_id or "common"
    cache = _get_graph_app_token._cache.setdefault(resolved_tenant_id, {"token": "", "expires_at": 0})
    if cache["token"] and cache["expires_at"] > time.time() + 60:
        return cache["token"]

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

    cache["token"] = data["access_token"]
    cache["expires_at"] = time.time() + data.get("expires_in", 3600)
    logger.info("graph_app_token_acquired", tenant_id=resolved_tenant_id)
    return data["access_token"]


async def _get_all_sites(
    client: httpx.AsyncClient,
    headers: dict,
    graph_base: str,
    max_sites: int = 10,
) -> list[dict]:
    """Enumerate SharePoint sites (requires Sites.Read.All)."""
    url = f"{graph_base}/sites/getAllSites?$top={max_sites}&$select=id,displayName,webUrl"
    resp = await client.get(url, headers=headers)
    if resp.status_code != 200:
        logger.warning(
            "get_all_sites_failed",
            status=resp.status_code,
            body=_safe_response_body(resp),
        )
        return []
    return resp.json().get("value", [])


# Common folders where Copilot/Teams upload files in OneDrive
_COPILOT_FOLDERS = [
    "",  # root
    "Microsoft Copilot Chat Files",
    "Microsoft Teams Chat Files",
    "Attachments",
]


async def _lookup_by_path(
    client: httpx.AsyncClient,
    headers: dict,
    drive_url: str,
    filename: str,
) -> dict | None:
    """Try to find a file by exact path in drive root and common subfolders."""
    from urllib.parse import quote

    for folder in _COPILOT_FOLDERS:
        path = f"{folder}/{filename}" if folder else filename
        url = f"{drive_url}/root:/{quote(path)}"
        resp = await client.get(url, headers=headers)
        if resp.status_code == 200:
            logger.info("file_path_hit", path=path)
            return resp.json()
    return None


async def _search_drive(
    client: httpx.AsyncClient,
    headers: dict,
    drive_url: str,
    query: str,
) -> dict | None:
    """Search a drive using Graph search API (depends on search index)."""
    url = f"{drive_url}/root/search(q='{query}')"
    resp = await client.get(url, headers=headers)
    if resp.status_code != 200:
        return None
    for item in resp.json().get("value", []):
        if not item.get("folder"):
            return item
    return None


async def _search_site_drive(
    client: httpx.AsyncClient,
    headers: dict,
    graph_base: str,
    site_id: str,
    filename: str,
) -> dict | None:
    """Find a file in a site's default drive (path lookup first, then search)."""
    drive_url = f"{graph_base}/sites/{site_id}/drive"

    # Fast path: exact filename at drive root (no indexing delay)
    item = await _lookup_by_path(client, headers, drive_url, filename)
    if item:
        logger.info("file_found_by_path", site_id=site_id, filename=filename)
        return item

    # Fallback: search (may fail if index hasn't caught up)
    item = await _search_drive(client, headers, drive_url, filename)
    if item:
        return item

    return None


async def _search_user_drive(
    client: httpx.AsyncClient,
    headers: dict,
    graph_base: str,
    user_aad_id: str,
    filename: str,
    *,
    use_me: bool = False,
) -> dict | None:
    """Find a file in a user's OneDrive (path lookup first, then search)."""
    drive_url = f"{graph_base}/me/drive" if use_me else f"{graph_base}/users/{user_aad_id}/drive"

    # Fast path: exact filename at drive root
    item = await _lookup_by_path(client, headers, drive_url, filename)
    if item:
        logger.info("file_found_by_path_user", user_aad_id=user_aad_id, filename=filename)
        return item

    # Fallback: search
    item = await _search_drive(client, headers, drive_url, filename)
    if item:
        return item

    return None


async def _download_drive_item(
    client: httpx.AsyncClient,
    token: str,
    graph_base: str,
    item: dict,
    filename: str,
    file_type: str,
    input_method: str = "graph_search",
) -> DocumentInput | None:
    """Download file content from a Graph drive item."""
    drive_id = item.get("parentReference", {}).get("driveId", "")
    item_id = item.get("id", "")
    item_name = item.get("name", filename)

    if not drive_id or not item_id:
        logger.warning("missing_drive_item_ids", filename=filename)
        return None

    download_url = f"{graph_base}/drives/{drive_id}/items/{item_id}/content"
    dl_resp = await client.get(
        download_url,
        headers={"Authorization": f"Bearer {token}"},
        follow_redirects=True,
    )
    if dl_resp.status_code != 200:
        logger.warning(
            "file_download_failed",
            filename=item_name,
            status=dl_resp.status_code,
            body=_safe_response_body(dl_resp),
        )
        return None

    logger.info("graph_file_fetched", filename=item_name, size=len(dl_resp.content))
    return DocumentInput(
        filename=item_name,
        file_type=file_type,
        content_bytes=dl_resp.content,
        input_method=input_method,
    )


async def _search_one_file(
    client: httpx.AsyncClient,
    headers: dict,
    graph_base: str,
    token: str,
    filename: str,
    known_site_ids: list[str],
    discovered_sites: list[dict],
    user_aad_id: str,
    *,
    use_me: bool = False,
    input_method: str = "graph_search",
) -> DocumentInput | None:
    """Search for a single file across all tiers. Returns DocumentInput or None."""
    import asyncio

    file_type = classify_file_type(filename)
    if not file_type:
        logger.warning("unsupported_file_type", filename=filename)
        return None

    found_item: dict | None = None

    # Tier 1: Search known sites in parallel
    if known_site_ids:
        async def _check_known(site_id: str) -> dict | None:
            return await _search_site_drive(client, headers, graph_base, site_id, filename)

        known_results = await asyncio.gather(
            *[_check_known(sid) for sid in known_site_ids],
            return_exceptions=True,
        )
        for result in known_results:
            if isinstance(result, dict):
                found_item = result
                logger.info("file_found_in_known_site", filename=filename)
                break

    # Tier 2: Search discovered sites in parallel
    if not found_item and discovered_sites:
        unchecked = [s for s in discovered_sites if s.get("id", "") not in known_site_ids]

        async def _check_discovered(site: dict) -> tuple[dict | None, str]:
            sid = site.get("id", "")
            item = await _search_site_drive(client, headers, graph_base, sid, filename)
            return item, site.get("displayName", "")

        disc_results = await asyncio.gather(
            *[_check_discovered(s) for s in unchecked],
            return_exceptions=True,
        )
        for result in disc_results:
            if isinstance(result, tuple) and result[0] is not None:
                found_item, site_name = result
                logger.info("file_found_in_site", filename=filename, site=site_name)
                break

    # Tier 3: User's OneDrive
    if not found_item and (user_aad_id or use_me):
        found_item = await _search_user_drive(
            client,
            headers,
            graph_base,
            user_aad_id,
            filename,
            use_me=use_me,
        )
        if found_item:
            logger.info("file_found_in_user_drive", filename=filename)

    if not found_item:
        logger.warning(
            "file_not_found_in_graph",
            filename=filename,
            sites_checked=len(known_site_ids) + len(discovered_sites),
            checked_user_drive=bool(user_aad_id),
        )
        return None

    return await _download_drive_item(
        client,
        token,
        graph_base,
        found_item,
        filename,
        file_type,
        input_method=input_method,
    )


async def search_files_via_graph(
    file_names: list[str],
    user_graph_token: str = "",
    user_aad_id: str = "",
    tenant_id: str = "",
) -> list[DocumentInput]:
    """Search for files by name using Microsoft Graph drive-based search.

    Parallelizes search across sites within each tier, and searches
    multiple files concurrently for lower latency.
    """
    import asyncio

    can_discover_sites = bool(settings.graph_site_id_list)
    if settings.is_delegated_graph_mode:
        token = user_graph_token.strip()
        if not token:
            raise ValueError(
                "Delegated Graph access is required before I can open referenced "
                "SharePoint or OneDrive files. Please attach the files directly, "
                "or sign in again once tenant SSO is configured."
            )
        discovered_sites: list[dict] = []
        use_me = True
        input_method = "graph_delegated_search"
        can_discover_sites = can_discover_sites or "sites.read.all" in settings.graph_delegated_scope_set
    else:
        token = await _get_graph_app_token(tenant_id=tenant_id)
        discovered_sites = []
        use_me = False
        input_method = "graph_search"
        can_discover_sites = True

    headers = {"Authorization": f"Bearer {token}"}
    graph_base = "https://graph.microsoft.com/v1.0"
    known_site_ids = settings.graph_site_id_list

    async with httpx.AsyncClient(timeout=60.0) as client:
        if can_discover_sites:
            discovered_sites = await _get_all_sites(client, headers, graph_base, max_sites=10)
            logger.info("sites_discovered", count=len(discovered_sites))

        results = await asyncio.gather(
            *[
                _search_one_file(
                    client, headers, graph_base, token,
                    filename,
                    known_site_ids,
                    discovered_sites,
                    user_aad_id,
                    use_me=use_me,
                    input_method=input_method,
                )
                for filename in file_names
            ],
            return_exceptions=True,
        )

    documents: list[DocumentInput] = []
    for result in results:
        if isinstance(result, DocumentInput):
            documents.append(result)
        elif isinstance(result, Exception):
            logger.warning("file_search_error", error=str(result))

    return documents


def deduplicate_by_filename(documents: list[DocumentInput]) -> list[DocumentInput]:
    """Remove duplicate documents (same file from multiple methods)."""
    seen: dict[str, DocumentInput] = {}
    for doc in documents:
        key = doc.filename.lower()
        if key not in seen:
            seen[key] = doc
    return list(seen.values())


async def resolve_documents(
    user_message: str,
    user_graph_token: str = "",
    user_aad_id: str = "",
    tenant_id: str = "",
    attachments: list[dict] | None = None,
) -> list[DocumentInput]:
    """Resolve documents from Copilot message text and/or attachments.

    In M365 Copilot, files are referenced by name in the text.
    We extract those names and fetch via Graph API.

    For Bot Framework attachments (if any), we process those too.
    """
    documents: list[DocumentInput] = []
    skipped_files: list[str] = []

    # Method 1: Bot Framework attachments (if present)
    if attachments:
        for att in attachments:
            name = att.get("name", "")
            content_type = att.get("contentType", "")
            content_url = att.get("contentUrl", "")
            content = att.get("content", "")
            download_url = _attachment_download_url(content_url, content)

            logger.info(
                "attachment_processing",
                name=name,
                content_type=content_type,
                has_url=bool(content_url),
                has_download_url=bool(download_url),
                has_content=bool(content),
                nested_keys=sorted(content.keys()) if isinstance(content, dict) else [],
            )

            if _is_legacy_word_attachment(name, content_type, content):
                skipped_files.append(f"{name or 'Word document'} (.doc is not supported; resave it as .docx)")
                logger.warning("unsupported_attachment", name=name, content_type=content_type, reason="legacy_doc")
                continue

            file_type = _classify_attachment_file_type(name, content_type, content)
            if not file_type:
                skipped_files.append(name or content_type)
                logger.warning("unsupported_attachment", name=name, content_type=content_type)
                continue

            try:
                if download_url:
                    async with httpx.AsyncClient(timeout=60.0) as client:
                        if _is_microsoft_cloud_url(download_url):
                            share_doc = await _download_share_link(
                                client,
                                user_graph_token,
                                download_url,
                                name or f"attachment.{file_type}",
                                file_type,
                            )
                            if share_doc is None:
                                skipped_files.append(
                                    f"{name or f'attachment.{file_type}'} "
                                    "(could not open the SharePoint/OneDrive link)"
                                )
                                continue
                            documents.append(share_doc)
                            logger.info("attachment_fetched_via_graph_share", filename=share_doc.filename)
                            continue
                        resp = await client.get(
                            download_url,
                            headers=(
                                {"Authorization": f"Bearer {user_graph_token}"}
                                if user_graph_token
                                else {}
                            ),
                        )
                        resp.raise_for_status()
                        file_bytes = resp.content
                else:
                    file_bytes = _coerce_inline_attachment_bytes(content, file_type)
                    if file_bytes is None:
                        skipped_files.append(
                            f"{name or f'attachment.{file_type}'} (no downloadable file payload was found)"
                        )
                        logger.warning(
                            "attachment_missing_bytes",
                            name=name,
                            content_type=content_type,
                            file_type=file_type,
                        )
                        continue

                _validate_attachment_payload(name or f"attachment.{file_type}", file_type, file_bytes)

                documents.append(
                    DocumentInput(
                        filename=name or f"attachment.{file_type}",
                        file_type=file_type,
                        content_bytes=file_bytes,
                        input_method="attachment",
                    )
                )
                logger.info("attachment_fetched", filename=name, size=len(file_bytes))
            except Exception as e:
                skipped_files.append(f"{name or f'attachment.{file_type}'} ({str(e)[:120]})")
                logger.warning("attachment_fetch_failed", name=name, error=str(e))

    # Method 2: Extract file references from Copilot message text → fetch via Graph
    file_refs = extract_file_references(user_message)
    if file_refs and settings.is_delegated_graph_mode and not user_graph_token:
        raise ValueError(
            "I found referenced SharePoint or OneDrive files, but delegated Microsoft 365 "
            "access is not available for this turn yet. Please attach the files directly in "
            "chat, or complete the tenant SSO setup and try again."
        )
    if file_refs and (
        settings.is_delegated_graph_mode
        or (settings.bot_app_id and settings.bot_app_password)
    ):
        graph_docs = await search_files_via_graph(
            file_refs,
            user_graph_token=user_graph_token,
            user_aad_id=user_aad_id,
            tenant_id=tenant_id,
        )
        documents.extend(graph_docs)

    # Deduplicate
    documents = deduplicate_by_filename(documents)

    accepted_types_hint = (
        "\n\n**Accepted file types:** PDF, Word (.docx), "
        "PowerPoint (.pptx), and plain text (.txt)."
    )

    if not documents:
        if skipped_files:
            bad = ", ".join(skipped_files)
            raise ValueError(
                f"I couldn't process these files: {bad}\n\n"
                f"The file type is not supported."
                f"{accepted_types_hint}"
            )
        if file_refs:
            unfound = ", ".join(file_refs)
            raise ValueError(
                f"I found references to these files but couldn't locate them "
                f"in SharePoint or OneDrive:\n{unfound}\n\n"
                f"Please make sure the files are uploaded to a SharePoint site "
                f"or OneDrive, then try again."
                f"{accepted_types_hint}"
            )
        raise ValueError(
            "I don't see any documents yet. You can:\n"
            "- Reference a file by name (it must be in SharePoint/OneDrive)\n"
            "- Or attach files directly in the chat"
            f"{accepted_types_hint}"
        )

    if skipped_files:
        logger.info("skipped_unsupported_files", skipped=skipped_files)

    logger.info(
        "documents_resolved",
        count=len(documents),
        methods=[d.input_method for d in documents],
        filenames=[d.filename for d in documents],
    )
    return documents
