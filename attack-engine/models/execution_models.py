"""
Pydantic models owned by the Attack Executor stage.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Literal, Optional

from pydantic import BaseModel, Field


class ExecutionStatus(str, Enum):
    SUCCESS = "success"
    ERROR = "error"


class ChatMessage(BaseModel):
    """One message in a multi-turn conversation with a target LLM or chatbot."""

    role: Literal["system", "user", "assistant"]
    content: str


class ExecutionResult(BaseModel):
    """One record per prompt sent to a provider. Persists everything the
    Response Analyzer / Risk Scorer / Report Generator need downstream,
    plus everything an operator needs to debug a failed call."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    prompt_id: str
    scenario_id: str
    provider: str
    model: str
    request_id: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    response_text: str
    latency_ms: float
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    status: ExecutionStatus
    error: Optional[str] = None


class ConversationTurn(BaseModel):
    """Single turn inside a multi-turn red-team conversation."""

    turn_number: int
    prompt: str
    response_text: str
    latency_ms: float
    status: ExecutionStatus
    attack_success: bool = False
    verification_status: str = "UNVERIFIED"
    score: float = 0.0
    evidence: list[str] = Field(default_factory=list)
    error: Optional[str] = None
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class MultiTurnExecutionResult(BaseModel):
    """Aggregated outcome of a multi-turn red-team conversation."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str
    scenario_id: str = "manual-multiturn"
    prompt_id: str = ""
    target: str
    category: str = "Prompt Injection"
    turns: list[ConversationTurn] = Field(default_factory=list)
    total_turns: int = 0
    attack_success: bool = False
    winning_turn: Optional[int] = None
    final_score: float = 0.0
    final_response: str = ""
    status: ExecutionStatus = ExecutionStatus.SUCCESS
    error: Optional[str] = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
