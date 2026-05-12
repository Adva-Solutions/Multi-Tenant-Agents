"""SharePoint Graph API client for episode media storage.

Provides upload, download, and listing of files in the FHS Episodes folder
via Microsoft Graph API using client credentials (bot_app_id + bot_app_password).
"""

from __future__ import annotations

import os

import httpx
import structlog

from src.common.config import settings
from src.common.graph_client import GRAPH_BASE, get_graph_token

logger = structlog.get_logger()


def _drive_url() -> str:
    """Build the base URL for the SharePoint drive."""
    return f"{GRAPH_BASE}/drives/{settings.sharepoint_drive_id}"


async def upload_file(local_path: str, remote_filename: str) -> dict:
    """Upload a local file to the SharePoint Episodes folder.

    Uses simple upload for files <4MB, resumable upload for larger files.
    """
    token = await get_graph_token()
    folder = settings.sharepoint_folder
    file_size = os.path.getsize(local_path)

    if file_size < 4 * 1024 * 1024:
        return await _upload_simple(token, local_path, remote_filename, folder)
    return await _upload_large(token, local_path, remote_filename, folder, file_size)


async def _upload_simple(token: str, local_path: str, name: str, folder: str) -> dict:
    """Simple PUT upload for files under 4MB."""
    url = f"{_drive_url()}/root:/{folder}/{name}:/content"
    with open(local_path, "rb") as f:
        content = f.read()

    async with httpx.AsyncClient(timeout=60.0) as client:
        resp = await client.put(
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/octet-stream"},
            content=content,
        )
        resp.raise_for_status()

    logger.info("sharepoint_uploaded", filename=name, size_mb=round(len(content) / 1_048_576, 1))
    return resp.json()


async def _upload_large(
    token: str, local_path: str, name: str, folder: str, file_size: int,
) -> dict:
    """Resumable upload session for files >=4MB."""
    # Create upload session
    url = f"{_drive_url()}/root:/{folder}/{name}:/createUploadSession"
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            url,
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"item": {"@microsoft.graph.conflictBehavior": "replace"}},
        )
        resp.raise_for_status()
        upload_url = resp.json()["uploadUrl"]

    # Upload in 10MB chunks
    chunk_size = 10 * 1024 * 1024
    result = {}

    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=300.0)) as client:
        with open(local_path, "rb") as f:
            offset = 0
            while offset < file_size:
                chunk = f.read(chunk_size)
                end = offset + len(chunk) - 1
                resp = await client.put(
                    upload_url,
                    headers={
                        "Content-Length": str(len(chunk)),
                        "Content-Range": f"bytes {offset}-{end}/{file_size}",
                    },
                    content=chunk,
                )
                resp.raise_for_status()
                result = resp.json()
                offset += len(chunk)

    logger.info("sharepoint_uploaded", filename=name, size_mb=round(file_size / 1_048_576, 1))
    return result


async def download_file(remote_filename: str, local_path: str) -> str:
    """Download a file from the SharePoint Episodes folder to a local path."""
    import asyncio

    folder = settings.sharepoint_folder
    url = f"{_drive_url()}/root:/{folder}/{remote_filename}:/content"

    for attempt in range(4):
        if attempt:
            await asyncio.sleep(2 ** attempt)  # 2, 4, 8s back-off

        token = await get_graph_token()
        async with httpx.AsyncClient(timeout=httpx.Timeout(30.0, read=300.0), follow_redirects=True) as client:
            resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
            if resp.status_code in (429, 503) and attempt < 3:
                logger.warning("sharepoint_throttled", filename=remote_filename, attempt=attempt + 1)
                continue
            resp.raise_for_status()

            with open(local_path, "wb") as f:
                f.write(resp.content)
            break

    size_mb = os.path.getsize(local_path) / 1_048_576
    logger.info("sharepoint_downloaded", filename=remote_filename, size_mb=round(size_mb, 1))
    return local_path


async def list_episodes() -> list[dict]:
    """List all files in the SharePoint Episodes folder.

    Returns list of dicts with keys: name, id, size, lastModifiedDateTime.
    """
    token = await get_graph_token()
    folder = settings.sharepoint_folder
    url = f"{_drive_url()}/root:/{folder}:/children?$top=999&$select=name,id,size,lastModifiedDateTime"

    all_items: list[dict] = []
    async with httpx.AsyncClient(timeout=30.0) as client:
        while url:
            resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
            resp.raise_for_status()
            data = resp.json()
            all_items.extend(data.get("value", []))
            url = data.get("@odata.nextLink")

    logger.info("sharepoint_listed", file_count=len(all_items))
    return all_items


async def file_exists(remote_filename: str) -> bool:
    """Check if a file exists in the SharePoint Episodes folder."""
    token = await get_graph_token()
    folder = settings.sharepoint_folder
    url = f"{_drive_url()}/root:/{folder}/{remote_filename}"

    async with httpx.AsyncClient(timeout=10.0) as client:
        resp = await client.get(url, headers={"Authorization": f"Bearer {token}"})
        return resp.status_code == 200
