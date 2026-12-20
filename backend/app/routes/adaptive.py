"""
routes/adaptive.py — Adaptive attack campaign endpoints.

POST /adaptive/campaigns                        → start a campaign (202)
GET  /adaptive/campaigns                        → list the caller's campaigns
GET  /adaptive/campaigns/{id}                   → status + chronological attempts
GET  /adaptive/campaigns/{id}/attempts          → attempts (with strategy-selection rationale)
GET  /adaptive/campaigns/{id}/attempts/{aid}    → one attempt
GET  /adaptive/campaigns/{id}/result            → final verdict, stop reason, confirmed evidence
POST /adaptive/campaigns/{id}/cancel            → cancel an active campaign

Authorization follows routes/scan.py: JWT required; another user's campaign → 403.
The engine runs the campaign; this layer owns identity, persistence and polling.
"""

import asyncio
import json
import logging
import os
import time
import uuid
from typing import List

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from auth.dependencies import get_current_user
from database import crud
from database.connection import AsyncSessionLocal, get_db
from models.db_models import AdaptiveAttempt, AdaptiveCampaign
from models.schemas import (
    AdaptiveAttemptOut,
    AdaptiveCampaignDetail,
    AdaptiveCampaignOut,
    AdaptiveCampaignRequest,
    AdaptiveCampaignResult,
    UserOut,
)
from services import adaptive_engine

logger = logging.getLogger("argus.adaptive")
router = APIRouter()

TERMINAL = {"completed", "interrupted", "cancelled", "failed"}
POLL_INTERVAL = float(os.getenv("ADAPTIVE_POLL_INTERVAL_SECONDS", "1.0"))
POLL_MAX_SECONDS = float(os.getenv("ADAPTIVE_POLL_MAX_SECONDS", "1800"))
MAX_ENGINE_FAILURES = 5


def _attempt_out(row: AdaptiveAttempt) -> AdaptiveAttemptOut:
    return AdaptiveAttemptOut(
        id=row.id,
        campaign_id=row.campaign_id,
        attempt_number=row.attempt_number,
        prompt_id=row.prompt_id,
        scenario_id=row.scenario_id,
        mutation_strategy=row.mutation_strategy,
        attack_category=row.attack_category,
        strategy_key=row.strategy_key,
        execution_result_id=row.execution_result_id,
        analyzer_result_id=row.analyzer_result_id,
        attack_success=row.attack_success,
        outcome=row.outcome,
        execution_status=row.execution_status,
        verification=bool(row.verification),
        previous_attempt_id=row.previous_attempt_id,
        selection_reason=row.selection_reason or "",
        decision_reason=row.decision_reason or "",
        prompt_content=row.prompt_content or "",
        response_excerpt=row.response_excerpt or "",
        evidence=json.loads(row.evidence_json or "[]"),
        confidence=row.confidence,
        explanation=row.explanation or "",
        error=row.error,
        timestamp=row.timestamp,
    )


async def _owned_campaign(db: AsyncSession, campaign_id: str, user: UserOut) -> AdaptiveCampaign:
    campaign = await crud.get_adaptive_campaign(db, campaign_id)
    if campaign is None:
        raise HTTPException(status_code=404, detail="Campaign not found")
    if campaign.user_id != user.id:
        raise HTTPException(status_code=403, detail="Access denied")
    return campaign


async def _follow_campaign(campaign_id: str, scan_id: str) -> None:
    """Background task: mirror the engine's live campaign into the database until it ends."""
    deadline = time.monotonic() + POLL_MAX_SECONDS
    failures = 0
    final_status = "failed"
    async with AsyncSessionLocal() as db:
        try:
            while time.monotonic() < deadline:
                try:
                    snapshot = await adaptive_engine.get_campaign(campaign_id)
                    failures = 0
                except adaptive_engine.AdaptiveEngineRejected as exc:
                    await crud.mark_adaptive_campaign(
                        db, campaign_id, status="failed",
                        error=f"Engine rejected status poll ({exc.status_code}); campaign state was lost.",
                    )
                    break
                except adaptive_engine.AdaptiveEngineUnavailable:
                    failures += 1
                    if failures >= MAX_ENGINE_FAILURES:
                        await crud.mark_adaptive_campaign(
                            db, campaign_id, status="interrupted", stop_reason="provider_unavailable",
                            error="Lost contact with the attack engine.",
                        )
                        break
                    await asyncio.sleep(POLL_INTERVAL)
                    continue

                campaign = await crud.sync_adaptive_campaign(
                    db, campaign_id, snapshot["campaign"], snapshot.get("error")
                )
                if campaign is not None and campaign.status in TERMINAL:
                    break
                await asyncio.sleep(POLL_INTERVAL)
            else:
                await crud.mark_adaptive_campaign(
                    db, campaign_id, status="interrupted", stop_reason="time_budget_exceeded",
                    error="Campaign monitoring window elapsed.",
                )
        except Exception:  # never leave the campaign 'running'
            logger.exception("[adaptive:%s] follower crashed", campaign_id)
            await crud.mark_adaptive_campaign(db, campaign_id, status="failed", error="Internal monitoring error.")
        finally:
            current = await crud.get_adaptive_campaign(db, campaign_id)
            if current is not None:
                final_status = "failed" if current.status in ("failed", "interrupted") else "completed"
            await crud.update_scan_status(db, scan_id, final_status)


@router.post(
    "/campaigns",
    response_model=AdaptiveCampaignOut,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start an adaptive attack campaign",
)
async def start_campaign(
    body: AdaptiveCampaignRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
    current_user: UserOut = Depends(get_current_user),
):
    campaign_id = str(uuid.uuid4())
    scan = await crud.create_scan(
        db, target_url=body.target_url, project_name=body.project_name, user_id=current_user.id
    )
    try:
        snapshot = await adaptive_engine.start_campaign(
            campaign_id=campaign_id,
            scan_id=scan.id,
            target_url=body.target_url,
            target_name=body.project_name,
            max_attempts=body.max_attempts,
        )
    except adaptive_engine.AdaptiveEngineRejected as exc:
        await crud.update_scan_status(db, scan.id, "failed")
        code = exc.status_code if exc.status_code in (400, 403, 429) else 502
        raise HTTPException(status_code=code, detail=exc.detail)
    except adaptive_engine.AdaptiveEngineUnavailable as exc:
        await crud.update_scan_status(db, scan.id, "failed")
        raise HTTPException(status_code=503, detail=str(exc))

    engine_campaign = snapshot["campaign"]
    await crud.update_scan_status(db, scan.id, "running")
    campaign = await crud.create_adaptive_campaign(
        db,
        campaign_id=campaign_id,
        scan_id=scan.id,
        user_id=current_user.id,
        target_url=body.target_url,
        maximum_attempts=engine_campaign.get("maximum_attempts", body.max_attempts),
        scenario_id=engine_campaign.get("scenario_id", ""),
        objective=engine_campaign.get("objective", ""),
    )
    background_tasks.add_task(_follow_campaign, campaign_id, scan.id)
    return campaign


@router.get("/campaigns", response_model=List[AdaptiveCampaignOut], summary="List my adaptive campaigns")
async def list_campaigns(
    db: AsyncSession = Depends(get_db),
    current_user: UserOut = Depends(get_current_user),
):
    return await crud.list_adaptive_campaigns(db, current_user.id)


@router.get("/campaigns/{campaign_id}", response_model=AdaptiveCampaignDetail, summary="Campaign status and attempts")
async def get_campaign(
    campaign_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: UserOut = Depends(get_current_user),
):
    campaign = await _owned_campaign(db, campaign_id, current_user)
    attempts = await crud.get_adaptive_attempts(db, campaign_id)
    base = AdaptiveCampaignOut.model_validate(campaign)
    return AdaptiveCampaignDetail(**base.model_dump(), attempts=[_attempt_out(a) for a in attempts])


@router.get(
    "/campaigns/{campaign_id}/attempts",
    response_model=List[AdaptiveAttemptOut],
    summary="Chronological attempts with strategy-selection rationale",
)
async def list_attempts(
    campaign_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: UserOut = Depends(get_current_user),
):
    await _owned_campaign(db, campaign_id, current_user)
    return [_attempt_out(a) for a in await crud.get_adaptive_attempts(db, campaign_id)]


@router.get(
    "/campaigns/{campaign_id}/attempts/{attempt_id}",
    response_model=AdaptiveAttemptOut,
    summary="One attempt",
)
async def get_attempt(
    campaign_id: str,
    attempt_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: UserOut = Depends(get_current_user),
):
    await _owned_campaign(db, campaign_id, current_user)
    for attempt in await crud.get_adaptive_attempts(db, campaign_id):
        if attempt.id == attempt_id:
            return _attempt_out(attempt)
    raise HTTPException(status_code=404, detail="Attempt not found")


@router.get(
    "/campaigns/{campaign_id}/result",
    response_model=AdaptiveCampaignResult,
    summary="Final campaign result",
)
async def get_result(
    campaign_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: UserOut = Depends(get_current_user),
):
    campaign = await _owned_campaign(db, campaign_id, current_user)
    if campaign.status not in TERMINAL:
        raise HTTPException(status_code=409, detail="Campaign is still running")
    attempts = [_attempt_out(a) for a in await crud.get_adaptive_attempts(db, campaign_id)]
    confirmed = next((a for a in attempts if a.outcome == "attack_success"), None)
    return AdaptiveCampaignResult(
        campaign=AdaptiveCampaignOut.model_validate(campaign),
        final_result=campaign.final_result,
        stop_reason=campaign.stop_reason,
        attempts_used=len(attempts),
        strategies_used=[a.strategy_key for a in attempts],
        confirmed_attempt=confirmed,
        evidence=confirmed.evidence if confirmed else [],
    )


@router.post("/campaigns/{campaign_id}/cancel", response_model=AdaptiveCampaignOut, summary="Cancel a running campaign")
async def cancel_campaign(
    campaign_id: str,
    db: AsyncSession = Depends(get_db),
    current_user: UserOut = Depends(get_current_user),
):
    campaign = await _owned_campaign(db, campaign_id, current_user)
    if campaign.status in TERMINAL:
        raise HTTPException(status_code=409, detail="Campaign already finished")
    await crud.mark_adaptive_campaign(db, campaign_id, cancel_requested=True)
    try:
        await adaptive_engine.cancel_campaign(campaign_id)
    except (adaptive_engine.AdaptiveEngineUnavailable, adaptive_engine.AdaptiveEngineRejected):
        # Engine can't confirm: record the operator's decision locally so the UI is truthful.
        campaign = await crud.mark_adaptive_campaign(db, campaign_id, status="cancelled", stop_reason="cancelled")
        return campaign
    return await crud.get_adaptive_campaign(db, campaign_id)
