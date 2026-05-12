"""Create the fhs-podcast-index schema in Azure AI Search."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from dotenv import load_dotenv
load_dotenv(override=True)

from azure.search.documents.indexes.models import (
    HnswAlgorithmConfiguration,
    SearchableField,
    SearchField,
    SearchFieldDataType,
    SearchIndex,
    SemanticConfiguration,
    SemanticField,
    SemanticPrioritizedFields,
    SemanticSearch,
    SimpleField,
    VectorSearch,
    VectorSearchProfile,
)

from src.common.azure_clients import get_search_index_client
from src.common.config import settings


def build_index() -> SearchIndex:
    """Build the FHS podcast search index definition."""
    fields = [
        # Core identification
        SimpleField(name="id", type=SearchFieldDataType.String, key=True, filterable=True),
        SimpleField(name="source_id", type=SearchFieldDataType.String, filterable=True),

        # Episode metadata
        SearchableField(name="episode_title", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="youtube_id", type=SearchFieldDataType.String, filterable=True),
        SimpleField(name="youtube_url", type=SearchFieldDataType.String),
        SearchableField(name="episode_description", type=SearchFieldDataType.String),
        SimpleField(name="upload_date", type=SearchFieldDataType.String, filterable=True, sortable=True),
        SimpleField(name="duration_seconds", type=SearchFieldDataType.Double),
        SimpleField(name="series_name", type=SearchFieldDataType.String, filterable=True),

        # Content
        SearchableField(name="content", type=SearchFieldDataType.String, analyzer_name="en.microsoft"),
        SearchField(
            name="content_vector",
            type=SearchFieldDataType.Collection(SearchFieldDataType.Single),
            searchable=True,
            vector_search_dimensions=3072,
            vector_search_profile_name="fhs-vector-profile",
        ),
        SimpleField(name="chunk_index", type=SearchFieldDataType.Int32),
        SimpleField(name="content_role", type=SearchFieldDataType.String, filterable=True),

        # Timestamps
        SimpleField(name="start_time_seconds", type=SearchFieldDataType.Double, filterable=True),
        SimpleField(name="end_time_seconds", type=SearchFieldDataType.Double, filterable=True),

        # Speakers
        SimpleField(name="speaker", type=SearchFieldDataType.String, filterable=True, facetable=True),
        SearchField(
            name="speakers_in_chunk",
            type=SearchFieldDataType.Collection(SearchFieldDataType.String),
            filterable=True,
        ),
        SearchField(
            name="hosts",
            type=SearchFieldDataType.Collection(SearchFieldDataType.String),
            filterable=True,
        ),
        SearchField(
            name="guests",
            type=SearchFieldDataType.Collection(SearchFieldDataType.String),
            filterable=True,
        ),

        # Topics
        SearchField(
            name="topics",
            type=SearchFieldDataType.Collection(SearchFieldDataType.String),
            filterable=True,
            facetable=True,
        ),

        # Thumbnail
        SimpleField(name="thumbnail_url", type=SearchFieldDataType.String),
    ]

    vector_search = VectorSearch(
        algorithms=[
            HnswAlgorithmConfiguration(
                name="fhs-hnsw",
                parameters={"m": 4, "efConstruction": 400, "efSearch": 500, "metric": "cosine"},
            ),
        ],
        profiles=[
            VectorSearchProfile(name="fhs-vector-profile", algorithm_configuration_name="fhs-hnsw"),
        ],
    )

    semantic_config = SemanticConfiguration(
        name="fhs-semantic-config",
        prioritized_fields=SemanticPrioritizedFields(
            title_field=SemanticField(field_name="episode_title"),
            content_fields=[SemanticField(field_name="content")],
        ),
    )

    return SearchIndex(
        name=settings.azure_search_index_name,
        fields=fields,
        vector_search=vector_search,
        semantic_search=SemanticSearch(configurations=[semantic_config]),
    )


async def create_or_update_index() -> None:
    """Create or update the search index."""
    index = build_index()
    client = get_search_index_client()

    async with client:
        result = await client.create_or_update_index(index)
        print(f"Index '{result.name}' created/updated successfully.")


if __name__ == "__main__":
    asyncio.run(create_or_update_index())
