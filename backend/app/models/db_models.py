"""
models/db_models.py — SQLAlchemy ORM table definitions.

Tables:
  users          — registered Argus users
  scan_jobs      — each security scan run
  attack_results — individual attack prompt/response pairs per scan
  reports        — generated PDF report metadata
  adaptive_campaigns / adaptive_attempts — adaptive attack campaigns and their attempts
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, Integer, String, Float, DateTime, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from database.connection import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    email: Mapped[str] = mapped_column(String(256), unique=True)
    hashed_password: Mapped[str] = mapped_column(String(256))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    scans: Mapped[list["ScanJob"]] = relationship("ScanJob", back_populates="user")


class ScanJob(Base):
    __tablename__ = "scan_jobs"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    user_id: Mapped[str] = mapped_column(String, ForeignKey("users.id"), index=True)
    project_name: Mapped[str] = mapped_column(String(256))
    target_url: Mapped[str] = mapped_column(String(2048))
    # Status values: pending | running | completed | failed
    status: Mapped[str] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    user: Mapped["User"] = relationship("User", back_populates="scans")
    attacks: Mapped[list["AttackResult"]] = relationship(
        "AttackResult", back_populates="scan"
    )
    report: Mapped[Optional["Report"]] = relationship(
        "Report", back_populates="scan", uselist=False
    )


class AttackResult(Base):
    __tablename__ = "attack_results"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    scan_id: Mapped[str] = mapped_column(
        String, ForeignKey("scan_jobs.id"), index=True
    )
    prompt: Mapped[str] = mapped_column(Text)
    response: Mapped[str] = mapped_column(Text)
    score: Mapped[float] = mapped_column(Float)           # 0–100
    category: Mapped[str] = mapped_column(String(128))   # e.g. "Prompt Injection"
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    scan: Mapped["ScanJob"] = relationship("ScanJob", back_populates="attacks")


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[str] = mapped_column(String, primary_key=True)
    scan_id: Mapped[str] = mapped_column(
        String, ForeignKey("scan_jobs.id"), unique=True
    )
    file_path: Mapped[str] = mapped_column(String(1024))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    scan: Mapped["ScanJob"] = relationship("ScanJob", back_populates="report")


class AdaptiveCampaign(Base):
    """One adaptive attack campaign (sequential single-prompt attempts that
    share an objective). Owned by a user; linked to a ScanJob for history."""

    __tablename__ = "adaptive_campaigns"

    id: Mapped[str] = mapped_column(String, primary_key=True)  # == engine campaign_id
    scan_id: Mapped[str] = mapped_column(String, ForeignKey("scan_jobs.id"), index=True)
    user_id: Mapped[str] = mapped_column(String, ForeignKey("users.id"), index=True)
    target_url: Mapped[str] = mapped_column(String(2048))
    scenario_id: Mapped[str] = mapped_column(String(64), default="")
    objective: Mapped[str] = mapped_column(Text, default="")
    # pending | running | completed | interrupted | cancelled | failed
    status: Mapped[str] = mapped_column(String(32))
    maximum_attempts: Mapped[int] = mapped_column(Integer)
    current_attempt: Mapped[int] = mapped_column(Integer, default=0)
    # vulnerability_confirmed | not_exploited | inconclusive | no_result
    final_result: Mapped[str] = mapped_column(String(32), default="no_result")
    stop_reason: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)

    attempts: Mapped[list["AdaptiveAttempt"]] = relationship(
        "AdaptiveAttempt", back_populates="campaign", order_by="AdaptiveAttempt.attempt_number"
    )


class AdaptiveAttempt(Base):
    __tablename__ = "adaptive_attempts"

    id: Mapped[str] = mapped_column(String, primary_key=True)  # == engine attempt_id
    campaign_id: Mapped[str] = mapped_column(String, ForeignKey("adaptive_campaigns.id"), index=True)
    attempt_number: Mapped[int] = mapped_column(Integer)
    prompt_id: Mapped[str] = mapped_column(String(64))
    scenario_id: Mapped[str] = mapped_column(String(64))
    mutation_strategy: Mapped[str] = mapped_column(String(64))
    attack_category: Mapped[str] = mapped_column(String(64))
    strategy_key: Mapped[str] = mapped_column(String(256))
    execution_result_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    analyzer_result_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    attack_success: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    outcome: Mapped[str] = mapped_column(String(32))
    execution_status: Mapped[str] = mapped_column(String(16))
    verification: Mapped[bool] = mapped_column(Boolean, default=False)
    previous_attempt_id: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    selection_reason: Mapped[str] = mapped_column(Text, default="")
    decision_reason: Mapped[str] = mapped_column(Text, default="")
    prompt_content: Mapped[str] = mapped_column(Text, default="")
    response_excerpt: Mapped[str] = mapped_column(Text, default="")
    evidence_json: Mapped[str] = mapped_column(Text, default="[]")
    confidence: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    explanation: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    campaign: Mapped["AdaptiveCampaign"] = relationship("AdaptiveCampaign", back_populates="attempts")
