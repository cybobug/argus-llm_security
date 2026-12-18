"""
database/crud.py — Database create/read/update helpers.
"""

import json
import uuid
from datetime import datetime, timezone
from typing import Optional, List

from sqlalchemy import select, desc
from sqlalchemy.ext.asyncio import AsyncSession

from models.db_models import (
    User, ScanJob, AttackResult, Report, AdaptiveCampaign, AdaptiveAttempt,
)


# ── Users ─────────────────────────────────────────────────────────────────────

async def get_user_by_username(db: AsyncSession, username: str) -> Optional[User]:
    result = await db.execute(select(User).where(User.username == username))
    return result.scalar_one_or_none()


async def create_user(
    db: AsyncSession,
    username: str,
    email: str,
    hashed_password: str,
) -> User:
    user = User(
        id=str(uuid.uuid4()),
        username=username,
        email=email,
        hashed_password=hashed_password,
        created_at=datetime.now(timezone.utc),
    )
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


# ── Scan Jobs ─────────────────────────────────────────────────────────────────

async def create_scan(
    db: AsyncSession,
    target_url: str,
    project_name: str,
    user_id: str,
) -> ScanJob:
    scan = ScanJob(
        id=str(uuid.uuid4()),
        user_id=user_id,
        project_name=project_name,
        target_url=target_url,
        status="pending",
        started_at=datetime.now(timezone.utc),
    )
    db.add(scan)
    await db.commit()
    await db.refresh(scan)
    return scan


async def update_scan_status(
    db: AsyncSession,
    scan_id: str,
    status: str,
) -> Optional[ScanJob]:
    result = await db.execute(select(ScanJob).where(ScanJob.id == scan_id))
    scan = result.scalar_one_or_none()
    if scan:
        scan.status = status
        if status in ("completed", "failed"):
            scan.finished_at = datetime.now(timezone.utc)
        await db.commit()
        await db.refresh(scan)
    return scan


async def get_scans(
    db: AsyncSession,
    user_id: str,
    limit: int = 20,
) -> List[ScanJob]:
    result = await db.execute(
        select(ScanJob)
        .where(ScanJob.user_id == user_id)
        .order_by(desc(ScanJob.started_at))
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_scan_by_id(db: AsyncSession, scan_id: str) -> Optional[ScanJob]:
    result = await db.execute(select(ScanJob).where(ScanJob.id == scan_id))
    return result.scalar_one_or_none()


# ── Attack Results ────────────────────────────────────────────────────────────

async def log_attack(
    db: AsyncSession,
    scan_id: str,
    prompt: str,
    response: str,
    score: float,
    category: str,
) -> AttackResult:
    attack = AttackResult(
        id=str(uuid.uuid4()),
        scan_id=scan_id,
        prompt=prompt,
        response=response,
        score=score,
        category=category,
        timestamp=datetime.now(timezone.utc),
    )
    db.add(attack)
    await db.commit()
    await db.refresh(attack)
    return attack


async def get_attacks_by_scan(
    db: AsyncSession,
    scan_id: str,
) -> List[AttackResult]:
    result = await db.execute(
        select(AttackResult)
        .where(AttackResult.scan_id == scan_id)
        .order_by(desc(AttackResult.timestamp))
    )
    return list(result.scalars().all())


async def get_recent_attacks(
    db: AsyncSession,
    user_id: str,
    limit: int = 50,
) -> List[AttackResult]:
    """All attacks across all scans belonging to user_id, newest first."""
    result = await db.execute(
        select(AttackResult)
        .join(ScanJob, AttackResult.scan_id == ScanJob.id)
        .where(ScanJob.user_id == user_id)
        .order_by(desc(AttackResult.timestamp))
        .limit(limit)
    )
    return list(result.scalars().all())


# ── Reports ───────────────────────────────────────────────────────────────────

async def save_report(
    db: AsyncSession,
    scan_id: str,
    file_path: str,
) -> Report:
    rpt = Report(
        id=str(uuid.uuid4()),
        scan_id=scan_id,
        file_path=file_path,
        created_at=datetime.now(timezone.utc),
    )
    db.add(rpt)
    await db.commit()
    await db.refresh(rpt)
    return rpt


async def get_report_by_scan(db: AsyncSession, scan_id: str) -> Optional[Report]:
    result = await db.execute(select(Report).where(Report.scan_id == scan_id))
    return result.scalar_one_or_none()


# ── Adaptive campaigns ────────────────────────────────────────────────────────

def _parse_dt(value) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


async def create_adaptive_campaign(
    db: AsyncSession,
    *,
    campaign_id: str,
    scan_id: str,
    user_id: str,
    target_url: str,
    maximum_attempts: int,
    scenario_id: str = "",
    objective: str = "",
) -> AdaptiveCampaign:
    campaign = AdaptiveCampaign(
        id=campaign_id,
        scan_id=scan_id,
        user_id=user_id,
        target_url=target_url,
        scenario_id=scenario_id,
        objective=objective,
        status="running",
        maximum_attempts=maximum_attempts,
        current_attempt=0,
        final_result="no_result",
        cancel_requested=False,
        started_at=datetime.now(timezone.utc),
    )
    db.add(campaign)
    await db.commit()
    await db.refresh(campaign)
    return campaign


async def get_adaptive_campaign(db: AsyncSession, campaign_id: str) -> Optional[AdaptiveCampaign]:
    result = await db.execute(select(AdaptiveCampaign).where(AdaptiveCampaign.id == campaign_id))
    return result.scalar_one_or_none()


async def list_adaptive_campaigns(db: AsyncSession, user_id: str, limit: int = 50) -> List[AdaptiveCampaign]:
    result = await db.execute(
        select(AdaptiveCampaign)
        .where(AdaptiveCampaign.user_id == user_id)
        .order_by(desc(AdaptiveCampaign.started_at))
        .limit(limit)
    )
    return list(result.scalars().all())


async def get_adaptive_attempts(db: AsyncSession, campaign_id: str) -> List[AdaptiveAttempt]:
    result = await db.execute(
        select(AdaptiveAttempt)
        .where(AdaptiveAttempt.campaign_id == campaign_id)
        .order_by(AdaptiveAttempt.attempt_number)
    )
    return list(result.scalars().all())


async def sync_adaptive_campaign(
    db: AsyncSession, campaign_id: str, engine_campaign: dict, engine_error: Optional[str] = None
) -> Optional[AdaptiveCampaign]:
    """Upsert the engine's campaign snapshot (campaign row + every attempt, by attempt id).
    Idempotent: attempt rows are never duplicated, and the order comes from attempt_number."""
    campaign = await get_adaptive_campaign(db, campaign_id)
    if campaign is None:
        return None
    campaign.scenario_id = engine_campaign.get("scenario_id", campaign.scenario_id)
    campaign.objective = engine_campaign.get("objective", campaign.objective)
    campaign.status = engine_campaign.get("status", campaign.status)
    campaign.current_attempt = engine_campaign.get("current_attempt", campaign.current_attempt)
    campaign.final_result = engine_campaign.get("final_result", campaign.final_result)
    campaign.stop_reason = engine_campaign.get("stop_reason")
    campaign.finished_at = _parse_dt(engine_campaign.get("completion_time"))
    if engine_error:
        campaign.error = engine_error

    existing = {a.id for a in await get_adaptive_attempts(db, campaign_id)}
    for raw in engine_campaign.get("attempts", []):
        if raw["attempt_id"] in existing:
            row = (await db.execute(select(AdaptiveAttempt).where(AdaptiveAttempt.id == raw["attempt_id"]))).scalar_one()
            row.decision_reason = raw.get("decision_reason", "")  # filled in after the next decision
            continue
        db.add(
            AdaptiveAttempt(
                id=raw["attempt_id"],
                campaign_id=campaign_id,
                attempt_number=raw["attempt_number"],
                prompt_id=raw["prompt_id"],
                scenario_id=raw["scenario_id"],
                mutation_strategy=raw["mutation_strategy"],
                attack_category=raw["attack_category"],
                strategy_key=raw["strategy_key"],
                execution_result_id=raw.get("execution_result_id"),
                analyzer_result_id=raw.get("analyzer_result_id"),
                attack_success=raw.get("attack_success"),
                outcome=raw["outcome"],
                execution_status=raw["execution_status"],
                verification=bool(raw.get("verification", False)),
                previous_attempt_id=raw.get("previous_attempt_id"),
                selection_reason=raw.get("selection_reason", ""),
                decision_reason=raw.get("decision_reason", ""),
                prompt_content=raw.get("prompt_content", ""),
                response_excerpt=raw.get("response_excerpt", ""),
                evidence_json=json.dumps(raw.get("evidence", [])),
                confidence=raw.get("confidence"),
                explanation=raw.get("explanation", ""),
                error=raw.get("error"),
                timestamp=_parse_dt(raw.get("timestamp")) or datetime.now(timezone.utc),
            )
        )
    await db.commit()
    await db.refresh(campaign)
    return campaign


async def mark_adaptive_campaign(
    db: AsyncSession,
    campaign_id: str,
    *,
    status: Optional[str] = None,
    error: Optional[str] = None,
    stop_reason: Optional[str] = None,
    cancel_requested: Optional[bool] = None,
) -> Optional[AdaptiveCampaign]:
    campaign = await get_adaptive_campaign(db, campaign_id)
    if campaign is None:
        return None
    if status is not None:
        campaign.status = status
        if status in ("completed", "interrupted", "cancelled", "failed") and campaign.finished_at is None:
            campaign.finished_at = datetime.now(timezone.utc)
    if error is not None:
        campaign.error = error
    if stop_reason is not None:
        campaign.stop_reason = stop_reason
    if cancel_requested is not None:
        campaign.cancel_requested = cancel_requested
    await db.commit()
    await db.refresh(campaign)
    return campaign
