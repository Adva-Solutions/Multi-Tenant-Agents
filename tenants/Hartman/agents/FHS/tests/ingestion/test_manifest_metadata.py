from __future__ import annotations

import pytest

from src.ingestion import manifest


class _AsyncItems:
    def __init__(self, items: list[dict[str, str]]) -> None:
        self._items = items
        self._index = 0

    def __aiter__(self) -> "_AsyncItems":
        return self

    async def __anext__(self) -> dict[str, str]:
        if self._index >= len(self._items):
            raise StopAsyncIteration
        item = self._items[self._index]
        self._index += 1
        return item


class _FakeContainer:
    def __init__(self, items: list[dict[str, str]]) -> None:
        self._items = items

    def query_items(self, query: str, parameters: list[dict[str, str]]) -> _AsyncItems:
        return _AsyncItems(self._items)


@pytest.mark.asyncio
async def test_get_completed_corpus_metadata_tracks_latest_episode_identity_and_recent_episodes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = [
        {
            "youtube_id": "older-id",
            "episode_title": "Older Episode",
            "upload_date": "20260301",
            "episode_title_date": "20260228",
        },
        {
            "youtube_id": "latest-id",
            "episode_title": "Latest Episode",
            "upload_date": "20260331",
            "episode_title_date": "20260330",
        },
        {
            "youtube_id": "middle-id",
            "episode_title": "Middle Episode",
            "upload_date": "20260315",
            "episode_title_date": "20260310",
        },
    ]

    async def fake_get_manifest_container() -> _FakeContainer:
        return _FakeContainer(items)

    monkeypatch.setattr(manifest, "get_manifest_container", fake_get_manifest_container)

    metadata = await manifest.get_completed_corpus_metadata()

    assert metadata.latest_episode_youtube_id == "latest-id"
    assert metadata.latest_episode_title == "Latest Episode"
    assert [episode.youtube_id for episode in metadata.recent_episodes] == [
        "latest-id",
        "middle-id",
        "older-id",
    ]


@pytest.mark.asyncio
async def test_get_completed_corpus_metadata_falls_back_to_title_date_when_upload_date_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    items = [
        {
            "youtube_id": "title-date-only-id",
            "episode_title": "Title Date Only Episode",
            "upload_date": "",
            "episode_title_date": "20260401",
        },
        {
            "youtube_id": "older-upload-id",
            "episode_title": "Older Upload Episode",
            "upload_date": "20260315",
            "episode_title_date": "20260314",
        },
    ]

    async def fake_get_manifest_container() -> _FakeContainer:
        return _FakeContainer(items)

    monkeypatch.setattr(manifest, "get_manifest_container", fake_get_manifest_container)

    metadata = await manifest.get_completed_corpus_metadata()

    assert metadata.latest_episode_youtube_id == "title-date-only-id"
    assert metadata.latest_episode_title == "Title Date Only Episode"
    assert metadata.recent_episodes[0].youtube_id == "title-date-only-id"
