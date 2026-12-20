"""
models/schemas.py — Pydantic request/response schemas for all API endpoints.
"""

from datetime import datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field


# ── Auth ──────────────────────────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str
    password: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"


class TokenPayload(BaseModel):
    sub: str


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    username: str
    email: str
    created_at: datetime


# ── Scan ──────────────────────────────────────────────────────────────────────

class ScanRequest(BaseModel):
    target_url: str
    project_name: str
    num_attacks: int = 5
    multi_turn: bool = False
    max_turns: int = 3


class ScanJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_name: str
    target_url: str
    status: str
    started_at: datetime
    finished_at: Optional[datetime] = None


# ── Attack Results ────────────────────────────────────────────────────────────

class AttackResultOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    scan_id: str
    prompt: str
    response: str
    score: float
    category: str
    timestamp: datetime


# ── Report ────────────────────────────────────────────────────────────────────

class ReportRequest(BaseModel):
    scan_id: str


class ReportOut(BaseModel):
    scan_id: str
    file_path: str
    created_at: datetime


# ── Dashboard ─────────────────────────────────────────────────────────────────

class DashboardStats(BaseModel):
    total_scans: int
    total_attacks: int
    critical_count: int
    high_count: int
    medium_count: int
    low_count: int
    avg_risk_score: float
    recent_scans: List[ScanJobOut]
    recent_attacks: List[AttackResultOut]
    graph_summary: Dict[str, Any] = {}
    risk_breakdown: Dict[str, Any] = {}


# ── Adaptive attack campaigns ─────────────────────────────────────────────────

class AdaptiveCampaignRequest(BaseModel):
    target_url: str = Field(min_length=1, max_length=2048)
    project_name: str = Field(min_length=1, max_length=256)
    max_attempts: int = Field(default=5, ge=1, le=20)


class AdaptiveAttemptOut(BaseModel):
    id: str
    campaign_id: str
    attempt_number: int
    prompt_id: str
    scenario_id: str
    mutation_strategy: str
    attack_category: str
    strategy_key: str
    execution_result_id: Optional[str] = None
    analyzer_result_id: Optional[str] = None
    attack_success: Optional[bool] = None
    outcome: str
    execution_status: str
    verification: bool = False
    previous_attempt_id: Optional[str] = None
    selection_reason: str = ""
    decision_reason: str = ""
    prompt_content: str = ""
    response_excerpt: str = ""
    evidence: List[str] = []
    confidence: Optional[float] = None
    explanation: str = ""
    error: Optional[str] = None
    timestamp: datetime


class AdaptiveCampaignOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    scan_id: str
    target_url: str
    scenario_id: str
    objective: str
    status: str
    maximum_attempts: int
    current_attempt: int
    final_result: str
    stop_reason: Optional[str] = None
    error: Optional[str] = None
    started_at: datetime
    finished_at: Optional[datetime] = None


class AdaptiveCampaignDetail(AdaptiveCampaignOut):
    attempts: List[AdaptiveAttemptOut] = []


class AdaptiveCampaignResult(BaseModel):
    campaign: AdaptiveCampaignOut
    final_result: str
    stop_reason: Optional[str] = None
    attempts_used: int
    strategies_used: List[str]
    confirmed_attempt: Optional[AdaptiveAttemptOut] = None
    evidence: List[str] = []
