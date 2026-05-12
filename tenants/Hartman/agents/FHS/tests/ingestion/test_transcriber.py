from __future__ import annotations

from pathlib import Path

from src.common.models import TranscriptSegment
from src.ingestion import transcriber


def test_transcribe_audio_file_uses_chunked_path_for_large_files(monkeypatch, tmp_path: Path) -> None:
    audio_path = tmp_path / "large.m4a"
    audio_path.write_bytes(b"audio")

    called: dict[str, bool] = {"single": False, "chunked": False}

    def fake_single(audio_path: str, youtube_id: str, file_size_mb: float) -> list[TranscriptSegment]:
        called["single"] = True
        return []

    def fake_chunked(audio_path: str, youtube_id: str, file_size_mb: float) -> list[TranscriptSegment]:
        called["chunked"] = True
        return [TranscriptSegment(text="chunked", start=0.0, end=1.0, speaker_id=0)]

    monkeypatch.setattr(transcriber, "_transcribe_single_audio_file", fake_single)
    monkeypatch.setattr(transcriber, "_transcribe_chunked_audio_file", fake_chunked)
    monkeypatch.setattr(transcriber.os.path, "getsize", lambda path: int((transcriber.VOXTRAL_INLINE_MAX_MB + 5) * 1024 * 1024))

    result = transcriber.transcribe_audio_file(str(audio_path), "yt123")

    assert [segment.text for segment in result] == ["chunked"]
    assert called["chunked"] is True
    assert called["single"] is False


def test_offset_segments_applies_chunk_offset() -> None:
    segments = [
        TranscriptSegment(text="hello", start=1.0, end=2.0, speaker_id=0),
        TranscriptSegment(text="world", start=2.5, end=4.0, speaker_id=1),
    ]

    shifted = transcriber._offset_segments(segments, offset_seconds=120.0)

    assert [(segment.start, segment.end) for segment in shifted] == [
        (121.0, 122.0),
        (122.5, 124.0),
    ]
