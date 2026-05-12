"""Compatibility helpers for inconsistent Agent Framework package layouts."""

from __future__ import annotations

from importlib import import_module

_ROOT_EXPORT_FALLBACKS: tuple[tuple[str, str, str], ...] = (
    ("AGENT_FRAMEWORK_USER_AGENT", "agent_framework._telemetry", "AGENT_FRAMEWORK_USER_AGENT"),
    ("Agent", "agent_framework._agents", "Agent"),
    ("AgentResponse", "agent_framework._agents", "AgentResponse"),
    ("AgentSession", "agent_framework._agents", "AgentSession"),
    ("Annotation", "agent_framework._types", "Annotation"),
    ("BaseChatClient", "agent_framework._clients", "BaseChatClient"),
    ("ChatAndFunctionMiddlewareTypes", "agent_framework._middleware", "ChatAndFunctionMiddlewareTypes"),
    ("ChatMiddlewareLayer", "agent_framework._middleware", "ChatMiddlewareLayer"),
    ("ChatOptions", "agent_framework._types", "ChatOptions"),
    ("ChatResponse", "agent_framework._clients", "ChatResponse"),
    ("ChatResponseUpdate", "agent_framework._types", "ChatResponseUpdate"),
    ("Content", "agent_framework._types", "Content"),
    ("FinishReasonLiteral", "agent_framework._types", "FinishReasonLiteral"),
    ("FunctionInvocationConfiguration", "agent_framework._tools", "FunctionInvocationConfiguration"),
    ("FunctionInvocationLayer", "agent_framework._tools", "FunctionInvocationLayer"),
    ("FunctionTool", "agent_framework._tools", "FunctionTool"),
    ("Message", "agent_framework._types", "Message"),
    ("ResponseStream", "agent_framework._types", "ResponseStream"),
    ("TextSpanRegion", "agent_framework._types", "TextSpanRegion"),
    ("UsageDetails", "agent_framework._types", "UsageDetails"),
    ("ContextProvider", "agent_framework._sessions", "ContextProvider"),
    ("HistoryProvider", "agent_framework._sessions", "HistoryProvider"),
    ("SupportsAgentRun", "agent_framework._agents", "SupportsAgentRun"),
    ("tool", "agent_framework._tools", "tool"),
    ("Executor", "agent_framework._workflows._executor", "Executor"),
    ("WorkflowContext", "agent_framework._workflows._workflow_context", "WorkflowContext"),
    ("handler", "agent_framework._workflows._executor", "handler"),
    ("AgentContext", "agent_framework._middleware", "AgentContext"),
    ("AgentMiddleware", "agent_framework._middleware", "AgentMiddleware"),
    ("Case", "agent_framework._workflows._edge", "Case"),
    ("Default", "agent_framework._workflows._edge", "Default"),
    ("InMemoryCheckpointStorage", "agent_framework._workflows._checkpoint", "InMemoryCheckpointStorage"),
    ("WorkflowCheckpoint", "agent_framework._workflows._checkpoint", "WorkflowCheckpoint"),
    ("WorkflowBuilder", "agent_framework._workflows._workflow_builder", "WorkflowBuilder"),
)


def bootstrap_agent_framework_root_exports() -> None:
    """Seed missing root exports used by private-module fallbacks.

    Some published Agent Framework builds expose fewer symbols at the package
    root than the workflow internals expect. Before importing private modules,
    restore the minimal root exports they reach back for.
    """

    import agent_framework as _agent_framework

    if not hasattr(_agent_framework, "__version__"):
        _agent_framework.__version__ = "unknown"

    for public_name, module_name, symbol_name in _ROOT_EXPORT_FALLBACKS:
        if hasattr(_agent_framework, public_name):
            continue
        try:
            module = import_module(module_name)
            setattr(_agent_framework, public_name, getattr(module, symbol_name))
        except Exception:
            # Keep best-effort bootstrapping non-fatal so callers can still
            # fall back to direct private imports where possible.
            continue
