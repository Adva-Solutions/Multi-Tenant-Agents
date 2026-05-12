"""Pydantic models for all data contracts."""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


# ── Enums ──


class IngestionStatus(str, Enum):
    PENDING = "pending"
    EXTRACTING_AUDIO = "extracting_audio"
    TRANSCRIBING = "transcribing"
    IDENTIFYING_SPEAKERS = "identifying_speakers"
    CHUNKING = "chunking"
    EMBEDDING = "embedding"
    COMPLETED = "completed"
    FAILED = "failed"


# ── Episode Metadata (from yt-dlp JSON) ──


class Episode(BaseModel):
    """Parsed episode metadata from a yt-dlp .info.json file."""

    youtube_id: str
    title: str
    description: str = ""
    upload_date: str = ""  # YYYYMMDD
    duration: int = 0  # seconds
    duration_string: str = ""
    webpage_url: str = ""
    playlist_title: str = ""
    playlist_id: str = ""
    channel: str = ""
    tags: list[str] = Field(default_factory=list)
    thumbnail_url: str = ""
    gcs_uri: str = ""
    metadata_uri: str = ""


# ── Ingestion Models ──


class TranscriptSegment(BaseModel):
    """A single recognized phrase from Azure Speech."""

    text: str
    start: float  # seconds
    end: float  # seconds
    speaker_id: int | None = None
    speaker_name: str | None = None


class SpeakerMapping(BaseModel):
    """Mapping from diarized speaker IDs to real names."""

    mapping: dict[int, str] = Field(default_factory=dict)
    confidence: str = "llm_inferred"  # "llm_inferred" | "manual"
    hosts: list[str] = Field(default_factory=list)
    guests: list[str] = Field(default_factory=list)


class EpisodeProcessingResult(BaseModel):
    """Outcome of processing a single episode in a batch run."""

    episode: Episode
    chunk_count: int | None = None
    error_details: str = ""


class Chunk(BaseModel):
    """A single chunk ready for embedding and indexing."""

    chunk_index: int
    content: str
    start_time_seconds: float
    end_time_seconds: float
    speaker: str | None = None
    speakers_in_chunk: list[str] = Field(default_factory=list)
    content_role: str = "transcript"


class SearchDocument(BaseModel):
    """Document to upsert into Azure AI Search."""

    id: str  # fhs_{youtube_id}_chunk_{chunk_index:04d}
    source_id: str  # fhs_{youtube_id}
    episode_title: str
    youtube_id: str
    youtube_url: str
    episode_description: str = ""
    upload_date: str = ""
    duration_seconds: float = 0
    series_name: str = "For Heaven's Sake"
    content: str
    content_vector: list[float]
    chunk_index: int
    content_role: str = "transcript"
    start_time_seconds: float = 0
    end_time_seconds: float = 0
    speaker: str | None = None
    speakers_in_chunk: list[str] = Field(default_factory=list)
    hosts: list[str] = Field(default_factory=list)
    guests: list[str] = Field(default_factory=list)
    topics: list[str] = Field(default_factory=list)
    thumbnail_url: str = ""


# ── Manifest Models ──


class ManifestEntry(BaseModel):
    """Episode manifest entry stored in Cosmos DB."""

    id: str  # fhs_{youtube_id}
    youtube_id: str
    episode_title: str
    upload_date: str = ""
    episode_title_date: str = ""
    duration_seconds: int = 0
    gcs_uri: str = ""
    blob_url: str = ""
    ingestion_status: IngestionStatus = IngestionStatus.PENDING
    chunk_count: int = 0
    speaker_mapping: SpeakerMapping | None = None
    processing_started_at: datetime | None = None
    processing_completed_at: datetime | None = None
    error_details: str | None = None
    created_at: datetime = Field(default_factory=datetime.utcnow)
    updated_at: datetime = Field(default_factory=datetime.utcnow)


class CorpusEpisodeMetadata(BaseModel):
    """Compact metadata about a completed episode in the searchable corpus."""

    youtube_id: str
    title: str
    upload_date: str | None = None
    title_date: str | None = None


class CorpusMetadata(BaseModel):
    """Aggregate metadata for the currently searchable corpus."""

    total_episodes: int = 0
    earliest_upload_date: str | None = None
    latest_upload_date: str | None = None
    latest_episode_youtube_id: str | None = None
    latest_episode_title: str | None = None
    episodes_with_title_date: int = 0
    earliest_title_date: str | None = None
    latest_title_date: str | None = None
    latest_episode_title_by_title_date: str | None = None
    recent_episodes: list[CorpusEpisodeMetadata] = Field(default_factory=list)


# ── Retrieval / API Models ──


class Citation(BaseModel):
    """A citation pointing to a specific moment in a podcast episode."""

    source_id: str
    episode_title: str
    citation_text: str  # "Episode Title, 14:32-15:10"
    time_range: str | None = None  # "14:32-15:10"
    chunk_id: str = ""  # Full chunk ID for per-segment footnotes
    youtube_url: str = ""  # Full URL with timestamp parameter
    speaker: str | None = None
    thumbnail_url: str = ""


class QueryRequest(BaseModel):
    """Incoming query from the CEA or API."""

    message: str
    conversation_history: list[dict] | None = None


class QueryResponse(BaseModel):
    """RAG response with citations."""

    answer: str
    citations: list[Citation] = Field(default_factory=list)
