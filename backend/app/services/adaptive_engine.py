"""
services/adaptive_engine.py — client for the attack-engine's adaptive campaign API.

There is deliberately NO mock/simulated implementation: adaptive campaigns
only ever reflect a real engine run. With MOCK_SERVICES=true the engine is
treated as unavailable and callers surface that honestly.

Engine contract (attack-engine/adaptive_api.py):
    POST /adaptive/campaigns                {scan_id, target_url, target_name, max_attempts, campaign_id}
    GET  /adaptive/campaigns/{id}           -> {"campaign": {...}, "error": str|null}
    POST /adaptive/campaigns/{id}/cancel
"""

import logging
import os
from typing import Any, Dict, Optional

import httpx
from dotenv import load_dotenv

load_dotenv()

ATTACK_ENGINE_URL: str = os.getenv("ATTACK_ENGINE_URL", "http://attack-engine:7002")
TIMEOUT = httpx.Timeout(30.0)
logger = logging.getLogger("argus.services.adaptive_engine")


def mock_mode() -> bool:
    return os.getenv("MOCK_SERVICES", "true").lower() == "true"


class AdaptiveEngineUnavailable(Exception):
    """Engine unreachable, or MOCK_SERVICES=true (no simulation is offered)."""


class AdaptiveEngineRejected(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _require_engine() -> None:
    if mock_mode():
        raise AdaptiveEngineUnavailable(
            "Adaptive campaigns require the attack engine. Set MOCK_SERVICES=false and ATTACK_ENGINE_URL."
        )


async def _request(method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
    _require_engine()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            resp = await client.request(method, f"{ATTACK_ENGINE_URL}{path}", **kwargs)
    except httpx.HTTPError as exc:
        logger.warning("Attack engine unreachable: %s", type(exc).__name__)
        raise AdaptiveEngineUnavailable("Attack engine is unreachable") from exc
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail", resp.text)
        except ValueError:
            detail = resp.text
        raise AdaptiveEngineRejected(resp.status_code, str(detail)[:300])
    return resp.json()


async def start_campaign(
    *, campaign_id: str, scan_id: str, target_url: str, target_name: str, max_attempts: int
) -> Dict[str, Any]:
    return await _request(
        "POST",
        "/adaptive/campaigns",
        json={
            "campaign_id": campaign_id,
            "scan_id": scan_id,
            "target_url": target_url,
            "target_name": target_name,
            "max_attempts": max_attempts,
        },
    )


async def get_campaign(campaign_id: str) -> Dict[str, Any]:
    return await _request("GET", f"/adaptive/campaigns/{campaign_id}")


async def cancel_campaign(campaign_id: str) -> Optional[Dict[str, Any]]:
    return await _request("POST", f"/adaptive/campaigns/{campaign_id}/cancel")
