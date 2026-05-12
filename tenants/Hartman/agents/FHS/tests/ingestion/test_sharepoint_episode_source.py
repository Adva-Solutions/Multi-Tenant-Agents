from __future__ import annotations

import json

from src.ingestion.sharepoint_episode_source import load_sharepoint_episodes


async def test_load_sharepoint_episodes_records_failed_metadata(monkeypatch, tmp_path) -> None:
    async def fake_list_episodes() -> list[dict]:
        return [
            {"name": "good.info.json"},
            {"name": "bad.info.json"},
        ]

    async def fake_download_file(remote_filename: str, local_path: str) -> str:
        payload = (
            {"id": "good", "title": "Good Episode", "upload_date": "20240102"}
            if remote_filename == "good.info.json"
            else "{not-json"
        )
        with open(local_path, "w", encoding="utf-8") as handle:
            if isinstance(payload, dict):
                handle.write(json.dumps(payload))
            else:
                handle.write(payload)
        return local_path

    monkeypatch.setattr("src.ingestion.sharepoint_episode_source.list_episodes", fake_list_episodes)
    monkeypatch.setattr("src.ingestion.sharepoint_episode_source.download_file", fake_download_file)

    result = await load_sharepoint_episodes()

    assert result.metadata_file_count == 2
    assert [episode.youtube_id for episode in result.episodes] == ["good"]
    assert result.failed_files == ["bad.info.json"]
