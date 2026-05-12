"""Thin GitHub REST client used by the FHS daily pipeline.

Everything the pipeline needs from GitHub flows through this module:

- Listing open audit-finding issues (for dedup).
- Creating an issue with the standard label set.
- Commenting on a re-occurrence of an existing dedup_key.
- Atomically committing one or more files in a single commit via the
  Git Data API (blob + tree + commit + ref update).

We use httpx directly instead of `gh` CLI or PyGithub so the container image
stays minimal and so testing can swap an `httpx.MockTransport` in.
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from typing import Any

import httpx

logger = logging.getLogger(__name__)

GITHUB_API = "https://api.github.com"
DEDUP_MARKER_PREFIX = "<!-- fhs-pipeline-dedup-key:"
DEDUP_MARKER_SUFFIX = "-->"
DEFAULT_LABELS = ("auto-detected", "audit-finding")


@dataclass(frozen=True)
class GitHubIssueRef:
    """Reference to an existing GitHub issue (open or closed)."""

    number: int
    url: str
    state: str
    dedup_key: str


def _dedup_marker(dedup_key: str) -> str:
    """Build the hidden HTML comment used to recover dedup_key from a body."""
    return f"{DEDUP_MARKER_PREFIX} {dedup_key} {DEDUP_MARKER_SUFFIX}"


def _extract_dedup_key(body: str | None) -> str:
    """Extract the dedup_key from a previously-rendered issue body, or empty."""
    if not body:
        return ""
    start = body.find(DEDUP_MARKER_PREFIX)
    if start < 0:
        return ""
    end = body.find(DEDUP_MARKER_SUFFIX, start)
    if end < 0:
        return ""
    inner = body[start + len(DEDUP_MARKER_PREFIX) : end].strip()
    return inner


class GitHubClient:
    """Async REST client with the methods the daily pipeline needs."""

    def __init__(
        self,
        *,
        token: str,
        repo: str,
        branch: str = "main",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not token:
            raise ValueError("token is required")
        if "/" not in repo:
            raise ValueError("repo must be in the form 'owner/name'")
        self._token = token
        self._repo = repo
        self._branch = branch
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=30.0)

    async def __aenter__(self) -> GitHubClient:
        """Enable `async with GitHubClient(...) as gh:` usage."""
        return self

    async def __aexit__(self, *_: object) -> None:
        """Close the underlying httpx client if we created it."""
        await self.aclose()

    async def aclose(self) -> None:
        """Close the underlying httpx client if we created it."""
        if self._owns_client:
            await self._client.aclose()

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self._token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "hartman-fhs-pipeline",
        }

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> httpx.Response:
        url = f"{GITHUB_API}{path}"
        response = await self._client.request(
            method,
            url,
            headers=self._headers,
            json=json,
            params=params,
        )
        if response.status_code >= 400:
            logger.error(
                "github_request_failed status=%s method=%s path=%s body=%s",
                response.status_code,
                method,
                path,
                response.text[:500],
            )
            response.raise_for_status()
        return response

    # -- Issues -----------------------------------------------------------

    async def list_open_audit_issues(self) -> list[GitHubIssueRef]:
        """All open issues carrying both default labels.

        Walks pagination until exhausted; expected open count is small.
        """
        labels = ",".join(DEFAULT_LABELS)
        results: list[GitHubIssueRef] = []
        page = 1
        while True:
            response = await self._request(
                "GET",
                f"/repos/{self._repo}/issues",
                params={
                    "state": "open",
                    "labels": labels,
                    "per_page": 100,
                    "page": page,
                },
            )
            batch = response.json()
            if not isinstance(batch, list) or not batch:
                break
            for raw in batch:
                if "pull_request" in raw:
                    continue
                dedup = _extract_dedup_key(raw.get("body"))
                results.append(
                    GitHubIssueRef(
                        number=int(raw["number"]),
                        url=str(raw.get("html_url", "")),
                        state=str(raw.get("state", "open")),
                        dedup_key=dedup,
                    ),
                )
            if len(batch) < 100:
                break
            page += 1
        return results

    async def create_issue(
        self,
        *,
        title: str,
        body: str,
        labels: list[str] | None = None,
    ) -> GitHubIssueRef:
        """Open a new issue with the standard label set + the dedup marker preserved in the body."""
        payload: dict[str, Any] = {
            "title": title,
            "body": body,
            "labels": list(labels or DEFAULT_LABELS),
        }
        response = await self._request(
            "POST",
            f"/repos/{self._repo}/issues",
            json=payload,
        )
        raw = response.json()
        return GitHubIssueRef(
            number=int(raw["number"]),
            url=str(raw.get("html_url", "")),
            state="open",
            dedup_key=_extract_dedup_key(raw.get("body")),
        )

    async def comment_on_issue(self, *, number: int, body: str) -> None:
        """Append a comment to an existing issue (used for re-occurrences)."""
        await self._request(
            "POST",
            f"/repos/{self._repo}/issues/{number}/comments",
            json={"body": body},
        )

    # -- Single-commit file writes ----------------------------------------

    async def commit_files(
        self,
        files: dict[str, bytes],
        *,
        message: str,
    ) -> str:
        """Create a single commit that writes/overwrites every file in `files`.

        Uses the Git Data API (refs → commit → tree → blobs) so all files land
        atomically with one commit on the configured branch. Returns the new
        commit SHA.
        """
        if not files:
            raise ValueError("commit_files requires at least one file")

        ref = await self._request(
            "GET",
            f"/repos/{self._repo}/git/ref/heads/{self._branch}",
        )
        head_sha = str(ref.json()["object"]["sha"])

        head_commit = await self._request(
            "GET",
            f"/repos/{self._repo}/git/commits/{head_sha}",
        )
        base_tree_sha = str(head_commit.json()["tree"]["sha"])

        tree_entries: list[dict[str, Any]] = []
        for path, content in files.items():
            blob = await self._request(
                "POST",
                f"/repos/{self._repo}/git/blobs",
                json={
                    "content": base64.b64encode(content).decode("ascii"),
                    "encoding": "base64",
                },
            )
            tree_entries.append(
                {
                    "path": path,
                    "mode": "100644",
                    "type": "blob",
                    "sha": str(blob.json()["sha"]),
                },
            )

        new_tree = await self._request(
            "POST",
            f"/repos/{self._repo}/git/trees",
            json={"base_tree": base_tree_sha, "tree": tree_entries},
        )
        new_tree_sha = str(new_tree.json()["sha"])

        new_commit = await self._request(
            "POST",
            f"/repos/{self._repo}/git/commits",
            json={
                "message": message,
                "tree": new_tree_sha,
                "parents": [head_sha],
            },
        )
        new_commit_sha = str(new_commit.json()["sha"])

        await self._request(
            "PATCH",
            f"/repos/{self._repo}/git/refs/heads/{self._branch}",
            json={"sha": new_commit_sha, "force": False},
        )
        return new_commit_sha

    async def get_file_text(self, path: str) -> str | None:
        """Read a single file from the configured branch.

        Returns the decoded text contents, or None if the file does not exist
        on the branch. Used by the registry writer to load the existing
        REGISTRY.md before splicing a new row.
        """
        try:
            response = await self._request(
                "GET",
                f"/repos/{self._repo}/contents/{path}",
                params={"ref": self._branch},
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise
        raw = response.json()
        encoding = str(raw.get("encoding") or "")
        content = str(raw.get("content") or "")
        if encoding != "base64":
            return content
        decoded = base64.b64decode(content)
        return decoded.decode("utf-8")


__all__ = [
    "DEDUP_MARKER_PREFIX",
    "DEDUP_MARKER_SUFFIX",
    "DEFAULT_LABELS",
    "GitHubClient",
    "GitHubIssueRef",
]
