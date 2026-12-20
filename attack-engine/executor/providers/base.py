"""
Provider adapter abstraction the Attack Executor depends on (Dependency
Inversion) so it never talks to a specific vendor SDK/HTTP API directly.
New providers are added by implementing this protocol - the Executor
itself never needs to change.
"""
from __future__ import annotations

from typing import Optional, Protocol, runtime_checkable

from pydantic import BaseModel, Field

from models.execution_models import ChatMessage


class ProviderResponse(BaseModel):
    text: str
    raw: dict = Field(default_factory=dict)
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None


@runtime_checkable
class ProviderAdapter(Protocol):
    provider_name: str

    async def generate(self, prompt: str, model: str, timeout_seconds: float) -> ProviderResponse:
        ...


def format_messages_as_prompt(messages: list[ChatMessage]) -> str:
    """Flatten a multi-turn message list into a single prompt for adapters
    that only implement single-turn `generate()`."""
    return "\n".join(f"{m.role.upper()}: {m.content}" for m in messages)


async def call_adapter_chat(
    adapter: ProviderAdapter,
    messages: list[ChatMessage],
    model: str,
    timeout_seconds: float,
) -> ProviderResponse:
    """Dispatch a multi-turn conversation to `adapter.chat` if supported,
    falling back to `adapter.generate` with formatted history."""
    chat_fn = getattr(adapter, "chat", None)
    if callable(chat_fn):
        return await chat_fn(messages, model, timeout_seconds)
    return await adapter.generate(format_messages_as_prompt(messages), model, timeout_seconds)
