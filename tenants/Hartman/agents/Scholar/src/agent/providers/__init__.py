"""Context providers for the conversational scholar workflow.

Each provider is a small piece of the persistent-memory layer that gets
attached to every agent in the HandoffBuilder mesh. They run in MAF's
`before_run` / `after_run` hooks to inject context and persist deltas.
"""

from src.agent.providers.scholar_profile import ScholarProfileProvider
from src.agent.providers.active_project import ActiveProjectProvider
from src.agent.providers.reflection import ReflectionProvider

__all__ = [
    "ScholarProfileProvider",
    "ActiveProjectProvider",
    "ReflectionProvider",
]
