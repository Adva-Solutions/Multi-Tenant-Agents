from __future__ import annotations

import pytest

from src.common.models import CorpusEpisodeMetadata, CorpusMetadata
from src.retrieval import response_generator


pytestmark = pytest.mark.asyncio


async def test_generate_response_uses_live_manifest_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_get_completed_corpus_metadata() -> CorpusMetadata:
        return CorpusMetadata(
            total_episodes=42,
            earliest_upload_date="20231001",
            latest_upload_date="20260331",
            latest_episode_youtube_id="latest-episode-id",
            latest_episode_title="Latest Episode",
            episodes_with_title_date=30,
            earliest_title_date="20230901",
            latest_title_date="20260215",
            latest_episode_title_by_title_date="Day 900 (Feb 15, 2026)",
            recent_episodes=[
                CorpusEpisodeMetadata(
                    youtube_id="latest-episode-id",
                    title="Latest Episode",
                    upload_date="20260331",
                ),
            ],
        )

    async def fail_hybrid_search(*args, **kwargs) -> list[dict]:
        raise AssertionError("hybrid_search should not run for corpus metadata questions")

    monkeypatch.setattr(
        response_generator,
        "get_completed_corpus_metadata",
        fake_get_completed_corpus_metadata,
    )
    monkeypatch.setattr(response_generator, "hybrid_search", fail_hybrid_search)

    result = await response_generator.generate_response(
        "How many episodes are there, and what period does the corpus cover?"
    )

    assert not result.answer.startswith("Metadata note:")
    assert result.answer.startswith("There are currently 42 searchable")
    assert "42 searchable episodes" in result.answer
    assert "YouTube upload date" in result.answer
    assert "October 1, 2023" in result.answer
    assert "March 31, 2026" in result.answer
    assert "30 of 42" in result.answer
    assert "September 1, 2023" in result.answer
    assert "February 15, 2026" in result.answer
    assert result.citations == []


async def test_generate_response_keeps_content_questions_on_rag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: dict[str, object] = {}

    async def fake_hybrid_search(
        query: str,
        top: int,
        speaker_filter: str | None = None,
        episode_filter: str | None = None,
    ) -> list[dict]:
        recorded["query"] = query
        recorded["top"] = top
        recorded["episode_filter"] = episode_filter
        return []

    async def fail_get_completed_corpus_metadata() -> CorpusMetadata:
        raise AssertionError("manifest metadata should not run for topical transcript questions")

    monkeypatch.setattr(response_generator, "hybrid_search", fake_hybrid_search)
    monkeypatch.setattr(
        response_generator,
        "get_completed_corpus_metadata",
        fail_get_completed_corpus_metadata,
    )

    result = await response_generator.generate_response(
        "What did Donniel say about Jewish pluralism?"
    )

    assert recorded == {
        "query": "What did Donniel say about Jewish pluralism?",
        "top": 15,
        "episode_filter": None,
    }
    assert "I couldn't find any relevant content" in result.answer


async def test_generate_response_handles_missing_date_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_get_completed_corpus_metadata() -> CorpusMetadata:
        return CorpusMetadata(total_episodes=17)

    async def fail_hybrid_search(*args, **kwargs) -> list[dict]:
        raise AssertionError("hybrid_search should not run for corpus metadata questions")

    monkeypatch.setattr(
        response_generator,
        "get_completed_corpus_metadata",
        fake_get_completed_corpus_metadata,
    )
    monkeypatch.setattr(response_generator, "hybrid_search", fail_hybrid_search)

    result = await response_generator.generate_response(
        "What time period does the searchable corpus cover?"
    )

    assert "don't have enough YouTube upload-date metadata" in result.answer
    assert "None of the indexed episode titles include a parsable parenthetical date" in result.answer
    assert result.citations == []


async def test_generate_response_filters_to_latest_episode_for_last_episode_questions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: dict[str, object] = {}

    async def fake_get_completed_corpus_metadata() -> CorpusMetadata:
        return CorpusMetadata(
            total_episodes=42,
            latest_upload_date="20260331",
            latest_episode_youtube_id="latest-episode-id",
            latest_episode_title="Latest Episode",
            recent_episodes=[
                CorpusEpisodeMetadata(
                    youtube_id="latest-episode-id",
                    title="Latest Episode",
                    upload_date="20260331",
                ),
            ],
        )

    async def fake_hybrid_search(
        query: str,
        top: int,
        speaker_filter: str | None = None,
        episode_filter: str | None = None,
    ) -> list[dict]:
        recorded["query"] = query
        recorded["top"] = top
        recorded["speaker_filter"] = speaker_filter
        recorded["episode_filter"] = episode_filter
        return [
            {
                "id": "fhs_latest-episode-id_chunk_0001",
                "source_id": "fhs_latest-episode-id",
                "episode_title": "Latest Episode",
                "youtube_id": "latest-episode-id",
                "youtube_url": "https://www.youtube.com/watch?v=latest-episode-id",
                "content": "The hosts discuss moral courage.",
                "start_time_seconds": 12,
                "end_time_seconds": 24,
                "speaker": "Donniel Hartman",
                "hosts": ["Donniel Hartman", "Yossi Klein Halevi"],
                "guests": [],
                "upload_date": "20260331",
                "thumbnail_url": "",
            }
        ]

    async def fake_call_claude(
        system: str,
        user_message: str,
        conversation_history: list[dict] | None = None,
    ) -> str:
        recorded["user_message"] = user_message
        return "They discuss moral courage and public responsibility [fhs_latest-episode-id_chunk_0001]."

    monkeypatch.setattr(
        response_generator,
        "get_completed_corpus_metadata",
        fake_get_completed_corpus_metadata,
    )
    monkeypatch.setattr(response_generator, "hybrid_search", fake_hybrid_search)
    monkeypatch.setattr(response_generator, "_call_claude", fake_call_claude)

    result = await response_generator.generate_response(
        "What was discussed in the last episode?"
    )

    assert recorded["episode_filter"] == "latest-episode-id"
    assert "Metadata note:" not in result.answer
    assert "The latest completed indexed episode" in result.answer
    assert "Latest Episode" in result.answer
    assert len(result.citations) == 1
    assert result.citations[0].episode_title == "Latest Episode"


async def test_generate_response_filters_to_latest_episode_for_newest_episode_recaps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: dict[str, object] = {}

    async def fake_get_completed_corpus_metadata() -> CorpusMetadata:
        return CorpusMetadata(
            total_episodes=42,
            latest_upload_date="20260331",
            latest_episode_youtube_id="latest-episode-id",
            latest_episode_title="Latest Episode",
            recent_episodes=[
                CorpusEpisodeMetadata(
                    youtube_id="latest-episode-id",
                    title="Latest Episode",
                    upload_date="20260331",
                ),
            ],
        )

    async def fake_hybrid_search(
        query: str,
        top: int,
        speaker_filter: str | None = None,
        episode_filter: str | None = None,
    ) -> list[dict]:
        recorded["episode_filter"] = episode_filter
        return [
            {
                "id": "fhs_latest-episode-id_chunk_0001",
                "source_id": "fhs_latest-episode-id",
                "episode_title": "Latest Episode",
                "youtube_id": "latest-episode-id",
                "youtube_url": "https://www.youtube.com/watch?v=latest-episode-id",
                "content": "The hosts recap the week.",
                "start_time_seconds": 12,
                "end_time_seconds": 24,
                "speaker": "Donniel Hartman",
                "hosts": ["Donniel Hartman", "Yossi Klein Halevi"],
                "guests": [],
                "upload_date": "20260331",
                "thumbnail_url": "",
            }
        ]

    async def fake_call_claude(
        system: str,
        user_message: str,
        conversation_history: list[dict] | None = None,
    ) -> str:
        return "They recap the week [fhs_latest-episode-id_chunk_0001]."

    monkeypatch.setattr(
        response_generator,
        "get_completed_corpus_metadata",
        fake_get_completed_corpus_metadata,
    )
    monkeypatch.setattr(response_generator, "hybrid_search", fake_hybrid_search)
    monkeypatch.setattr(response_generator, "_call_claude", fake_call_claude)

    result = await response_generator.generate_response("Summarize the newest episode.")

    assert recorded["episode_filter"] == "latest-episode-id"
    assert "Metadata note:" not in result.answer
    assert "The latest completed indexed episode" in result.answer
    assert result.citations[0].episode_title == "Latest Episode"


async def test_generate_response_filters_to_latest_episode_when_only_title_date_is_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: dict[str, object] = {}

    async def fake_get_completed_corpus_metadata() -> CorpusMetadata:
        return CorpusMetadata(
            total_episodes=42,
            latest_episode_youtube_id="title-date-only-id",
            latest_episode_title="Title Date Only Episode",
            latest_title_date="20260401",
            latest_episode_title_by_title_date="Title Date Only Episode",
            recent_episodes=[
                CorpusEpisodeMetadata(
                    youtube_id="title-date-only-id",
                    title="Title Date Only Episode",
                    title_date="20260401",
                ),
            ],
        )

    async def fake_hybrid_search(
        query: str,
        top: int,
        speaker_filter: str | None = None,
        episode_filter: str | None = None,
    ) -> list[dict]:
        recorded["episode_filter"] = episode_filter
        return [
            {
                "id": "fhs_title-date-only-id_chunk_0001",
                "source_id": "fhs_title-date-only-id",
                "episode_title": "Title Date Only Episode",
                "youtube_id": "title-date-only-id",
                "youtube_url": "https://www.youtube.com/watch?v=title-date-only-id",
                "content": "They discuss moral courage.",
                "start_time_seconds": 12,
                "end_time_seconds": 24,
                "speaker": "Donniel Hartman",
                "hosts": ["Donniel Hartman", "Yossi Klein Halevi"],
                "guests": [],
                "upload_date": "",
                "thumbnail_url": "",
            }
        ]

    async def fake_call_claude(
        system: str,
        user_message: str,
        conversation_history: list[dict] | None = None,
    ) -> str:
        return "They discuss moral courage [fhs_title-date-only-id_chunk_0001]."

    monkeypatch.setattr(
        response_generator,
        "get_completed_corpus_metadata",
        fake_get_completed_corpus_metadata,
    )
    monkeypatch.setattr(response_generator, "hybrid_search", fake_hybrid_search)
    monkeypatch.setattr(response_generator, "_call_claude", fake_call_claude)

    result = await response_generator.generate_response("Summarize the latest episode.")

    assert recorded["episode_filter"] == "title-date-only-id"
    assert "Title Date Only Episode" in result.answer
    assert result.citations[0].episode_title == "Title Date Only Episode"


async def test_generate_response_injects_recent_episode_metadata_into_rag_prompt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded: dict[str, object] = {}

    async def fake_get_completed_corpus_metadata() -> CorpusMetadata:
        return CorpusMetadata(
            total_episodes=42,
            latest_upload_date="20260331",
            latest_episode_youtube_id="latest-episode-id",
            latest_episode_title="Latest Episode",
            recent_episodes=[
                CorpusEpisodeMetadata(
                    youtube_id="latest-episode-id",
                    title="Latest Episode",
                    upload_date="20260331",
                ),
                CorpusEpisodeMetadata(
                    youtube_id="second-latest-id",
                    title="Second Latest Episode",
                    upload_date="20260325",
                ),
            ],
        )

    async def fake_hybrid_search(
        query: str,
        top: int,
        speaker_filter: str | None = None,
        episode_filter: str | None = None,
    ) -> list[dict]:
        recorded["query"] = query
        recorded["top"] = top
        recorded["episode_filter"] = episode_filter
        return [
            {
                "id": "fhs_second-latest-id_chunk_0002",
                "source_id": "fhs_second-latest-id",
                "episode_title": "Second Latest Episode",
                "youtube_id": "second-latest-id",
                "youtube_url": "https://www.youtube.com/watch?v=second-latest-id",
                "content": "They revisit democratic disagreement.",
                "chunk_index": 2,
                "start_time_seconds": 60,
                "end_time_seconds": 90,
                "speaker": "Yossi Klein Halevi",
                "hosts": ["Donniel Hartman", "Yossi Klein Halevi"],
                "guests": [],
                "upload_date": "20260325",
                "thumbnail_url": "",
            }
        ]

    async def fake_call_claude(
        system: str,
        user_message: str,
        conversation_history: list[dict] | None = None,
    ) -> str:
        recorded["user_message"] = user_message
        return "Recent episodes revisit democratic disagreement [fhs_second-latest-id_chunk_0002]."

    monkeypatch.setattr(
        response_generator,
        "get_completed_corpus_metadata",
        fake_get_completed_corpus_metadata,
    )
    monkeypatch.setattr(response_generator, "hybrid_search", fake_hybrid_search)
    monkeypatch.setattr(response_generator, "_call_claude", fake_call_claude)

    result = await response_generator.generate_response(
        "What topics have been covered in the most recent episodes?"
    )

    assert recorded["episode_filter"] is None
    assert "Manifest metadata context" in str(recorded["user_message"])
    assert "Latest Episode" in str(recorded["user_message"])
    assert "Second Latest Episode" in str(recorded["user_message"])
    assert "Metadata note:" not in result.answer
    assert "Manifest metadata about recent indexed episodes" in result.answer
    assert result.citations[0].episode_title == "Second Latest Episode"
