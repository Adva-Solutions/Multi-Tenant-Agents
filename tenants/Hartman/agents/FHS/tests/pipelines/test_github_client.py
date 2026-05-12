"""Tests for `src.pipelines.github_client` against an httpx MockTransport."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
import pytest

from src.pipelines.github_client import (
    DEDUP_MARKER_PREFIX,
    GitHubClient,
    GitHubIssueRef,
)


def _client_with_handler(
    handler: httpx.MockTransport,
    *,
    repo: str = "owner/name",
    branch: str = "main",
) -> GitHubClient:
    """Build a GitHubClient backed by the supplied MockTransport."""
    httpx_client = httpx.AsyncClient(transport=handler, timeout=5.0)
    return GitHubClient(token="t-test", repo=repo, branch=branch, client=httpx_client)


class TestListOpenAuditIssues:
    @pytest.mark.asyncio
    async def test_extracts_dedup_keys_and_skips_pull_requests(self) -> None:
        async def respond(request: httpx.Request) -> httpx.Response:
            assert request.url.path == "/repos/owner/name/issues"
            assert request.url.params["labels"] == "auto-detected,audit-finding"
            return httpx.Response(
                200,
                json=[
                    {
                        "number": 11,
                        "html_url": "https://github.com/owner/name/issues/11",
                        "state": "open",
                        "body": f"Body...\n{DEDUP_MARKER_PREFIX} abc123 -->",
                    },
                    {
                        "number": 12,
                        "html_url": "https://github.com/owner/name/pull/12",
                        "state": "open",
                        "body": "ignored",
                        "pull_request": {"url": "..."},
                    },
                ],
            )

        client = _client_with_handler(httpx.MockTransport(respond))
        try:
            results = await client.list_open_audit_issues()
        finally:
            await client.aclose()

        assert results == [
            GitHubIssueRef(
                number=11,
                url="https://github.com/owner/name/issues/11",
                state="open",
                dedup_key="abc123",
            ),
        ]

    @pytest.mark.asyncio
    async def test_paginates_until_empty(self) -> None:
        pages: dict[str, list[dict[str, Any]]] = {
            "1": [
                {"number": n, "html_url": f"u{n}", "state": "open", "body": ""}
                for n in range(1, 101)
            ],
            "2": [{"number": 101, "html_url": "u101", "state": "open", "body": ""}],
            "3": [],
        }

        async def respond(request: httpx.Request) -> httpx.Response:
            page = request.url.params.get("page", "1")
            return httpx.Response(200, json=pages[page])

        client = _client_with_handler(httpx.MockTransport(respond))
        try:
            results = await client.list_open_audit_issues()
        finally:
            await client.aclose()
        assert len(results) == 101


class TestCreateIssueAndComment:
    @pytest.mark.asyncio
    async def test_create_issue_returns_ref(self) -> None:
        captured: dict[str, Any] = {}

        async def respond(request: httpx.Request) -> httpx.Response:
            assert request.method == "POST"
            assert request.url.path == "/repos/owner/name/issues"
            captured["body"] = json.loads(request.content)
            return httpx.Response(
                201,
                json={
                    "number": 42,
                    "html_url": "https://github.com/owner/name/issues/42",
                    "state": "open",
                    "body": captured["body"]["body"],
                },
            )

        client = _client_with_handler(httpx.MockTransport(respond))
        try:
            ref = await client.create_issue(
                title="t",
                body=f"hello\n{DEDUP_MARKER_PREFIX} key-1 -->",
            )
        finally:
            await client.aclose()

        assert ref.number == 42
        assert ref.dedup_key == "key-1"
        assert captured["body"]["labels"] == ["auto-detected", "audit-finding"]

    @pytest.mark.asyncio
    async def test_comment_on_issue_posts_to_correct_path(self) -> None:
        captured: dict[str, Any] = {}

        async def respond(request: httpx.Request) -> httpx.Response:
            captured["path"] = request.url.path
            captured["body"] = json.loads(request.content)
            return httpx.Response(201, json={"id": 1})

        client = _client_with_handler(httpx.MockTransport(respond))
        try:
            await client.comment_on_issue(number=42, body="re-occurred")
        finally:
            await client.aclose()
        assert captured["path"] == "/repos/owner/name/issues/42/comments"
        assert captured["body"] == {"body": "re-occurred"}


class TestCommitFiles:
    @pytest.mark.asyncio
    async def test_creates_blobs_tree_commit_and_updates_ref(self) -> None:
        seen_methods: list[tuple[str, str]] = []

        async def respond(request: httpx.Request) -> httpx.Response:
            seen_methods.append((request.method, request.url.path))
            if request.url.path == "/repos/owner/name/git/ref/heads/main":
                return httpx.Response(200, json={"object": {"sha": "head-sha"}})
            if request.url.path == "/repos/owner/name/git/commits/head-sha":
                return httpx.Response(200, json={"tree": {"sha": "base-tree-sha"}})
            if request.url.path == "/repos/owner/name/git/blobs":
                payload = json.loads(request.content)
                expected_b64 = base64.b64encode(b"hello").decode("ascii")
                if payload["content"] == expected_b64:
                    return httpx.Response(201, json={"sha": "blob-hello"})
                return httpx.Response(201, json={"sha": "blob-other"})
            if request.url.path == "/repos/owner/name/git/trees":
                payload = json.loads(request.content)
                assert payload["base_tree"] == "base-tree-sha"
                assert {entry["path"] for entry in payload["tree"]} == {
                    "reports/a.txt",
                    "reports/b.json",
                }
                return httpx.Response(201, json={"sha": "new-tree-sha"})
            if request.url.path == "/repos/owner/name/git/commits":
                payload = json.loads(request.content)
                assert payload["tree"] == "new-tree-sha"
                assert payload["parents"] == ["head-sha"]
                return httpx.Response(201, json={"sha": "new-commit-sha"})
            if request.url.path == "/repos/owner/name/git/refs/heads/main":
                payload = json.loads(request.content)
                assert payload == {"sha": "new-commit-sha", "force": False}
                return httpx.Response(200, json={"object": {"sha": "new-commit-sha"}})
            return httpx.Response(404)

        client = _client_with_handler(httpx.MockTransport(respond))
        try:
            sha = await client.commit_files(
                {"reports/a.txt": b"hello", "reports/b.json": b"{}"},
                message="audit: daily",
            )
        finally:
            await client.aclose()

        assert sha == "new-commit-sha"
        observed_paths = [path for _, path in seen_methods]
        assert "/repos/owner/name/git/refs/heads/main" in observed_paths


class TestGetFileText:
    @pytest.mark.asyncio
    async def test_returns_none_on_404(self) -> None:
        async def respond(_: httpx.Request) -> httpx.Response:
            return httpx.Response(404, json={"message": "Not Found"})

        client = _client_with_handler(httpx.MockTransport(respond))
        try:
            content = await client.get_file_text("reports/missing.md")
        finally:
            await client.aclose()
        assert content is None

    @pytest.mark.asyncio
    async def test_decodes_base64_content(self) -> None:
        async def respond(_: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "encoding": "base64",
                    "content": base64.b64encode(b"# REGISTRY\n").decode("ascii"),
                },
            )

        client = _client_with_handler(httpx.MockTransport(respond))
        try:
            content = await client.get_file_text("reports/REGISTRY.md")
        finally:
            await client.aclose()
        assert content == "# REGISTRY\n"
