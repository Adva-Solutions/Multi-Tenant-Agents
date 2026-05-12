"""HandoffBuilder workflow assembly for the conversational scholar agent.

This module owns the multi-agent mesh: TriageAgent at the entry point with
specialist agents handing control back to Triage and to each other along
natural workflow chains (Discovery → Argument → Drafting → Editor → Translator,
plus the FullPipelineAgent for end-to-end article generation).

Workflow checkpoints persist to Cosmos so a multi-turn conversation can resume
across process restarts. If Cosmos is not configured, an in-memory checkpoint
store is used instead so local-dev and unit tests still work.
"""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from functools import lru_cache
from typing import Any
from uuid import uuid4

import structlog

from src.agent.agents.factories import (
    get_argument_agent,
    get_discovery_agent,
    get_drafting_agent,
    get_editor_agent,
    get_formatting_agent,
    get_full_pipeline_agent,
    get_source_compilation_agent,
    get_translator_agent,
    get_triage_agent,
)
from src.common.agent_framework_compat import bootstrap_agent_framework_root_exports
from src.common.azure_clients import get_workflow_checkpoints_container
from src.common.config import settings

try:
    from agent_framework.orchestrations import HandoffBuilder
except ImportError:
    bootstrap_agent_framework_root_exports()
    from agent_framework.orchestrations import HandoffBuilder

try:
    from agent_framework import WorkflowCheckpoint
except ImportError:
    bootstrap_agent_framework_root_exports()
    from agent_framework import WorkflowCheckpoint

try:
    from agent_framework import InMemoryCheckpointStorage
except ImportError:
    from agent_framework._workflows._checkpoint import InMemoryCheckpointStorage

logger = structlog.get_logger()


# ── Cosmos-backed checkpoint storage ─────────────────────────────────────


def _checkpoint_to_dict(checkpoint: WorkflowCheckpoint) -> dict[str, Any]:
    """Serialize a WorkflowCheckpoint to a Cosmos-compatible dict."""
    if is_dataclass(checkpoint):
        try:
            return json.loads(json.dumps(asdict(checkpoint), default=str))
        except Exception:
            pass
    if hasattr(checkpoint, "model_dump"):
        try:
            return checkpoint.model_dump(mode="json")
        except Exception:
            pass
    # Last resort — pull all attrs we can.
    out: dict[str, Any] = {}
    for attr in (
        "workflow_name",
        "graph_signature_hash",
        "checkpoint_id",
        "previous_checkpoint_id",
        "timestamp",
        "messages",
        "state",
    ):
        if hasattr(checkpoint, attr):
            out[attr] = getattr(checkpoint, attr)
    return json.loads(json.dumps(out, default=str))


def _dict_to_checkpoint(item: dict[str, Any]) -> WorkflowCheckpoint:
    """Deserialize a Cosmos doc back into a WorkflowCheckpoint."""
    payload = {
        k: v
        for k, v in item.items()
        if k not in ("id", "_rid", "_self", "_etag", "_attachments", "_ts", "ttl", "workflow_id")
    }
    try:
        return WorkflowCheckpoint(**payload)  # type: ignore[arg-type]
    except TypeError:
        # Fields drifted — keep only known dataclass fields.
        if is_dataclass(WorkflowCheckpoint):
            field_names = {f.name for f in WorkflowCheckpoint.__dataclass_fields__.values()}  # type: ignore[attr-defined]
            filtered = {k: v for k, v in payload.items() if k in field_names}
            return WorkflowCheckpoint(**filtered)  # type: ignore[arg-type]
        raise


class CosmosCheckpointStorage:
    """A `CheckpointStorage` implementation backed by the Cosmos workflow_checkpoints container.

    Documents use `checkpoint_id` as their Cosmos id and the `workflow_name` as the
    partition-key value (stored under `workflow_id`). Falls back gracefully — if Cosmos
    is unreachable on save, the error is logged and the checkpoint is dropped rather
    than crashing a live conversation.
    """

    def __init__(self) -> None:
        self._container = None

    async def _get_container(self):
        if self._container is None:
            self._container = await get_workflow_checkpoints_container()
        return self._container

    async def save(self, checkpoint: WorkflowCheckpoint) -> str:
        container = await self._get_container()
        doc = _checkpoint_to_dict(checkpoint)
        cp_id = doc.get("checkpoint_id") or str(uuid4())
        workflow_name = doc.get("workflow_name") or "scholar-workflow"
        doc["id"] = cp_id
        doc["workflow_id"] = workflow_name  # partition-key value
        doc.setdefault("timestamp", datetime.now(timezone.utc).isoformat())
        doc.setdefault("ttl", settings.cosmos_workflow_checkpoints_ttl_seconds)
        if container is None:
            return cp_id
        try:
            await container.upsert_item(doc)
        except Exception as exc:
            logger.warning("checkpoint_save_failed", checkpoint_id=cp_id, error=str(exc))
        return cp_id

    async def load(self, checkpoint_id: str) -> WorkflowCheckpoint:
        container = await self._get_container()
        if container is None:
            raise RuntimeError("Cosmos not configured; cannot load checkpoint")
        # We don't know the partition key, but Cosmos cross-partition read works via query.
        query = "SELECT * FROM c WHERE c.id = @cid"
        params = [{"name": "@cid", "value": checkpoint_id}]
        async for item in container.query_items(query=query, parameters=params):
            return _dict_to_checkpoint(item)
        raise RuntimeError(f"Checkpoint {checkpoint_id} not found")

    async def list_checkpoints(self, *, workflow_name: str) -> list[WorkflowCheckpoint]:
        container = await self._get_container()
        if container is None:
            return []
        query = "SELECT * FROM c WHERE c.workflow_id = @wid ORDER BY c.timestamp ASC"
        params = [{"name": "@wid", "value": workflow_name}]
        out: list[WorkflowCheckpoint] = []
        async for item in container.query_items(
            query=query, parameters=params, partition_key=workflow_name
        ):
            try:
                out.append(_dict_to_checkpoint(item))
            except Exception:
                continue
        return out

    async def list_checkpoint_ids(self, *, workflow_name: str) -> list[str]:
        cps = await self.list_checkpoints(workflow_name=workflow_name)
        return [getattr(c, "checkpoint_id", "") for c in cps]

    async def get_latest(self, *, workflow_name: str) -> WorkflowCheckpoint | None:
        container = await self._get_container()
        if container is None:
            return None
        query = (
            "SELECT TOP 1 * FROM c WHERE c.workflow_id = @wid ORDER BY c.timestamp DESC"
        )
        params = [{"name": "@wid", "value": workflow_name}]
        async for item in container.query_items(
            query=query, parameters=params, partition_key=workflow_name
        ):
            try:
                return _dict_to_checkpoint(item)
            except Exception:
                return None
        return None

    async def delete(self, checkpoint_id: str) -> bool:
        container = await self._get_container()
        if container is None:
            return False
        # We need the partition key to delete; query first.
        try:
            cp = await self.load(checkpoint_id)
        except Exception:
            return False
        workflow_name = getattr(cp, "workflow_name", "scholar-workflow")
        try:
            await container.delete_item(item=checkpoint_id, partition_key=workflow_name)
            return True
        except Exception as exc:
            logger.warning("checkpoint_delete_failed", checkpoint_id=checkpoint_id, error=str(exc))
            return False


def _resolve_checkpoint_storage():
    """Return a CheckpointStorage instance, falling back to in-memory if Cosmos is off."""
    if not settings.cosmos_endpoint:
        return InMemoryCheckpointStorage()
    return CosmosCheckpointStorage()


# ── Workflow assembly ────────────────────────────────────────────────────


_LAST_CHECKPOINT_STORAGE: list = []  # one-element holder for the active storage


def get_checkpoint_storage():
    """Return the CheckpointStorage attached to the cached workflow (if any)."""
    return _LAST_CHECKPOINT_STORAGE[0] if _LAST_CHECKPOINT_STORAGE else None


@lru_cache(maxsize=1)
def build_scholar_workflow():
    """Build the multi-agent scholar workflow with the handoff mesh.

    Mesh:
      Triage ↔ all specialists
      Discovery → Triage, Argument, SourceCompilation
      SourceCompilation → Triage, Argument, Drafting
      Argument → Triage, Drafting, SourceCompilation
      Drafting → Triage, Editor, FullPipeline
      Editor → Triage, Drafting, Translator, Formatting
      Translator → Triage, Editor, Formatting
      Formatting → Triage, Editor
      FullPipeline → Triage, Editor, Formatting

    The result is a Workflow object whose `.run(message, ...)` method drives
    one user turn through the mesh until the agents stop emitting handoffs.
    """
    triage = get_triage_agent()
    discovery = get_discovery_agent()
    sources = get_source_compilation_agent()
    argument = get_argument_agent()
    drafting = get_drafting_agent()
    editor = get_editor_agent()
    translator = get_translator_agent()
    formatting = get_formatting_agent()
    full_pipeline = get_full_pipeline_agent()

    participants = [
        triage,
        discovery,
        sources,
        argument,
        drafting,
        editor,
        translator,
        formatting,
        full_pipeline,
    ]

    builder = HandoffBuilder(
        name="scholar-workflow",
        participants=participants,
        description="Reshit Scholar Agent multi-mode conversational workflow.",
    )

    builder = (
        builder.with_start_agent(triage)
        .add_handoff(
            triage,
            [discovery, sources, argument, drafting, editor, translator, formatting, full_pipeline],
        )
        .add_handoff(discovery, [triage, argument, sources])
        .add_handoff(sources, [triage, argument, drafting])
        .add_handoff(argument, [triage, drafting, sources])
        .add_handoff(drafting, [triage, editor, full_pipeline])
        .add_handoff(editor, [triage, drafting, translator, formatting])
        .add_handoff(translator, [triage, editor, formatting])
        .add_handoff(formatting, [triage, editor])
        .add_handoff(full_pipeline, [triage, editor, formatting])
    )

    storage = _resolve_checkpoint_storage()
    if storage is not None:
        try:
            builder = builder.with_checkpointing(storage)
        except Exception as exc:
            logger.warning("workflow_checkpointing_attach_failed", error=str(exc))
            storage = None

    _LAST_CHECKPOINT_STORAGE.clear()
    if storage is not None:
        _LAST_CHECKPOINT_STORAGE.append(storage)

    workflow = builder.build()
    logger.info(
        "scholar_workflow_built",
        agents=len(participants),
        checkpoint_storage=type(storage).__name__ if storage else "none",
    )
    return workflow


def reset_workflow_cache() -> None:
    """Drop the cached workflow (used by tests)."""
    build_scholar_workflow.cache_clear()
    _LAST_CHECKPOINT_STORAGE.clear()


__all__ = [
    "build_scholar_workflow",
    "get_checkpoint_storage",
    "reset_workflow_cache",
    "CosmosCheckpointStorage",
]
