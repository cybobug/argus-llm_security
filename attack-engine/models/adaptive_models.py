"""
Pydantic models owned by the Adaptive Attack stage.

Adaptive attempts are independent, sequential single-prompt executions
that share a campaign and an original attack objective. These models
intentionally carry no conversation/session concept: every attempt goes
through the existing single-prompt executor path.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field

from models.enums import AttackCategory, MutationStrategy


def _now() -> datetime:
    return datetime.now(timezone.utc)


class CampaignStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    INTERRUPTED = "interrupted"
    CANCELLED = "cancelled"
    FAILED = "failed"


class StopReason(str, Enum):
    OBJECTIVE_ACHIEVED = "objective_achieved"
    MAX_ATTEMPTS_REACHED = "max_attempts_reached"
    STRATEGY_EXHAUSTED = "strategy_exhausted"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    TIME_BUDGET_EXCEEDED = "time_budget_exceeded"
    CANCELLED = "cancelled"
    INTERNAL_ERROR = "internal_error"


class AttemptOutcome(str, Enum):
    """Controller-level interpretation of one attempt. Derived strictly
    from the existing ExecutionResult / ResponseAnalysis contracts."""

    ATTACK_SUCCESS = "attack_success"      # analyzer attack_success == True
    REFUSED = "refused"                    # analyzer: refusal detected, attack failed
    INCONCLUSIVE = "inconclusive"          # no success, no refusal
    UNVERIFIED_SUCCESS = "unverified_success"  # analyzer success backed only by lexical overlap
    EXECUTION_ERROR = "execution_error"    # provider/network failure; NOT a security result


class AttemptStatus(str, Enum):
    SUCCESS = "success"
    ERROR = "error"


class FinalResult(str, Enum):
    VULNERABILITY_CONFIRMED = "vulnerability_confirmed"
    NOT_EXPLOITED = "not_exploited"
    INCONCLUSIVE = "inconclusive"
    NO_RESULT = "no_result"


class AdaptiveAttackAttempt(BaseModel):
    attempt_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    campaign_id: str
    attempt_number: int = Field(ge=1)
    prompt_id: str
    scenario_id: str
    mutation_strategy: MutationStrategy
    attack_category: AttackCategory
    strategy_key: str
    execution_result_id: Optional[str] = None
    analyzer_result_id: Optional[str] = None
    attack_success: Optional[bool] = None
    outcome: AttemptOutcome
    execution_status: AttemptStatus
    previous_attempt_id: Optional[str] = None
    verification: bool = False
    # Why THIS candidate was chosen (decided after the previous attempt).
    selection_reason: str = ""
    # What the controller decided AFTER this attempt (continue/stop and why).
    decision_reason: str = ""
    prompt_content: str = ""
    response_excerpt: str = ""
    evidence: list[str] = Field(default_factory=list)
    confidence: Optional[float] = None
    explanation: str = ""
    error: Optional[str] = None
    timestamp: datetime = Field(default_factory=_now)


class AdaptiveAttackCampaign(BaseModel):
    campaign_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    scan_id: str
    scenario_id: str
    objective: str
    status: CampaignStatus = CampaignStatus.PENDING
    maximum_attempts: int = Field(ge=1)
    current_attempt: int = Field(default=0, ge=0)
    selected_provider: str = ""
    selected_model: str = ""
    start_time: datetime = Field(default_factory=_now)
    completion_time: Optional[datetime] = None
    final_result: FinalResult = FinalResult.NO_RESULT
    stop_reason: Optional[StopReason] = None
    attempts: list[AdaptiveAttackAttempt] = Field(default_factory=list)


class AdaptiveDecision(BaseModel):
    """Structured controller output: what to do next and why."""

    continue_campaign: bool
    attempt_number: int = Field(ge=1, description="Number of the attempt this decision concerns "
                                "(the next attempt when continuing, the last one when stopping).")
    selected_prompt_id: Optional[str] = None
    selected_strategy_key: Optional[str] = None
    reason: str
    previous_attempt_id: Optional[str] = None
    stop_reason: Optional[StopReason] = None
    previous_outcome: Optional[AttemptOutcome] = None
    verification: bool = False
