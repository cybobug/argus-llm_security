"""
HTTP routes for adaptive campaigns, mounted by main.py.

Like the engine's existing /generate, /execute and /pipeline endpoints, these
are internal service endpoints: the authenticated, user-scoped API is the
backend gateway, which is the only caller on the Docker network.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from core.config import ADAPTIVE_MAX_ATTEMPTS_CEILING
from core.exceptions import AdaptiveCampaignError
from services.adaptive_campaigns import AdaptiveCampaignManager


class StartCampaignRequest(BaseModel):
    scan_id: str = Field(min_length=1, max_length=128)
    target_url: str = Field(min_length=1, max_length=2048)
    target_name: str = Field(default="the target system", max_length=256)
    max_attempts: Optional[int] = Field(default=None, ge=1, le=ADAPTIVE_MAX_ATTEMPTS_CEILING)
    scenario_index: int = Field(default=0, ge=0, le=500)
    campaign_id: Optional[str] = Field(default=None, max_length=64)


def build_adaptive_router(manager: AdaptiveCampaignManager) -> APIRouter:
    router = APIRouter(prefix="/adaptive", tags=["Adaptive Attacks"])

    def _view(campaign_id: str) -> dict[str, Any]:
        campaign = manager.get(campaign_id)
        if campaign is None:
            raise HTTPException(status_code=404, detail="Campaign not found")
        return {"campaign": campaign.model_dump(mode="json"), "error": manager.error(campaign_id)}

    @router.post("/campaigns", status_code=202)
    async def start_campaign(req: StartCampaignRequest) -> dict[str, Any]:
        try:
            campaign = await manager.start(**req.model_dump())
        except AdaptiveCampaignError as exc:
            message = str(exc)
            code = 429 if "concurrent" in message else 403 if "allowlist" in message else 400
            raise HTTPException(status_code=code, detail=message)
        return _view(campaign.campaign_id)

    @router.get("/campaigns/{campaign_id}")
    async def get_campaign(campaign_id: str) -> dict[str, Any]:
        return _view(campaign_id)

    @router.post("/campaigns/{campaign_id}/cancel")
    async def cancel_campaign(campaign_id: str) -> dict[str, Any]:
        if not manager.cancel(campaign_id):
            raise HTTPException(status_code=404, detail="Campaign not found")
        return _view(campaign_id)

    return router
