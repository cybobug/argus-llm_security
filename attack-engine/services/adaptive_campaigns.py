"""
Background campaign manager for adaptive attack execution.

Orchestrates planning, prompt generation, allowlist validation, concurrency
capping, and cancellation around :class:`AdaptiveExecutionService`.
"""
from __future__ import annotations

import asyncio
from typing import Callable, Optional

from agents.adaptive_executor import AdaptiveExecutionService
from agents.planner import PlannerAgent
from core.config import ADAPTIVE_MAX_ATTEMPTS_CEILING, AttackEngineSettings, get_settings
from core.exceptions import AdaptiveCampaignError
from core.logging_config import get_logger
from evaluation.evaluator import ResponseAnalyzerAgent
from executor.executor import AttackExecutorAgent
from executor.providers.base import ProviderAdapter
from executor.providers.chat_endpoint_adapter import ChatEndpointAdapter, validate_target_url
from generator.generator import PromptGeneratorAgent
from models.adaptive_models import AdaptiveAttackCampaign, CampaignStatus, StopReason
from models.graph_models import DigitalTwinGraph
from services.interfaces import GraphRepository


class _StaticGraphRepository(GraphRepository):
    def __init__(self, graph: DigitalTwinGraph) -> None:
        self._graph = graph

    async def get_digital_twin(self, scan_id: str) -> DigitalTwinGraph:
        return self._graph

    async def close(self) -> None:
        return None


class AdaptiveCampaignManager:
    """Manages the lifecycle of asynchronous adaptive attack campaigns."""

    def __init__(
        self,
        graph: DigitalTwinGraph,
        settings: Optional[AttackEngineSettings] = None,
        adapter_factory: Optional[Callable[[str], ProviderAdapter]] = None,
    ) -> None:
        self._graph = graph
        self._settings = settings or get_settings()
        self._allowed_hosts = [
            h.strip()
            for h in (self._settings.adaptive_allowed_target_hosts or "").split(",")
            if h.strip()
        ]
        self._adapter_factory = adapter_factory or (
            lambda url: ChatEndpointAdapter(url, self._allowed_hosts)
        )
        self._campaigns: dict[str, AdaptiveAttackCampaign] = {}
        self._errors: dict[str, Optional[str]] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._cancel_events: dict[str, asyncio.Event] = {}
        self._logger = get_logger(__name__)

    def _active_count(self) -> int:
        return sum(
            1 for c in self._campaigns.values() if c.status == CampaignStatus.RUNNING
        )

    def get(self, campaign_id: str) -> Optional[AdaptiveAttackCampaign]:
        return self._campaigns.get(campaign_id)

    def error(self, campaign_id: str) -> Optional[str]:
        return self._errors.get(campaign_id)

    def cancel(self, campaign_id: str) -> bool:
        if campaign_id not in self._campaigns:
            return False
        ev = self._cancel_events.get(campaign_id)
        if ev is not None:
            ev.set()
        campaign = self._campaigns[campaign_id]
        if campaign.status == CampaignStatus.RUNNING:
            campaign.status = CampaignStatus.CANCELLED
            campaign.stop_reason = StopReason.CANCELLED
        return True

    async def wait(self, campaign_id: str) -> None:
        task = self._tasks.get(campaign_id)
        if task is not None:
            await asyncio.shield(task)

    async def start(
        self,
        *,
        scan_id: str,
        target_url: str,
        target_name: str = "the target system",
        max_attempts: Optional[int] = None,
        scenario_index: int = 0,
        campaign_id: Optional[str] = None,
    ) -> AdaptiveAttackCampaign:
        if not scan_id or not scan_id.strip():
            raise AdaptiveCampaignError("scan_id must be a non-empty string")

        budget = (
            max_attempts
            if max_attempts is not None
            else self._settings.adaptive_max_attempts
        )
        if budget < 1 or budget > ADAPTIVE_MAX_ATTEMPTS_CEILING:
            raise AdaptiveCampaignError(
                f"max_attempts must be between 1 and {ADAPTIVE_MAX_ATTEMPTS_CEILING}"
            )

        validate_target_url(target_url, self._allowed_hosts)

        if self._active_count() >= self._settings.adaptive_max_concurrent_campaigns:
            raise AdaptiveCampaignError(
                f"Maximum concurrent adaptive campaigns reached "
                f"({self._settings.adaptive_max_concurrent_campaigns})"
            )

        planner = PlannerAgent(_StaticGraphRepository(self._graph), settings=self._settings)
        plan = await planner.plan(scan_id=scan_id)
        if not plan.scenarios:
            raise AdaptiveCampaignError("No attack scenarios available for the graph")
        if scenario_index < 0 or scenario_index >= len(plan.scenarios):
            raise AdaptiveCampaignError(
                f"scenario_index {scenario_index} out of range (0..{len(plan.scenarios) - 1})"
            )

        scenario = plan.scenarios[scenario_index]
        generator = PromptGeneratorAgent(settings=self._settings)
        batch = await generator.generate(
            scan_id=scan_id,
            scenarios=[scenario],
        )
        candidates = batch.prompts

        adapter = self._adapter_factory(target_url)
        provider_name = getattr(adapter, "provider_name", "target_http")
        executor = AttackExecutorAgent(
            providers={provider_name: adapter},
            settings=self._settings,
        )
        analyzer = ResponseAnalyzerAgent(self._settings)
        service = AdaptiveExecutionService(executor, analyzer, settings=self._settings)

        campaign = service.start_campaign(
            scan_id=scan_id,
            scenario=scenario,
            provider=provider_name,
            model="target",
            max_attempts=budget,
            campaign_id=campaign_id,
        )
        cancel_event = asyncio.Event()
        cid = campaign.campaign_id
        self._campaigns[cid] = campaign
        self._errors[cid] = None
        self._cancel_events[cid] = cancel_event

        async def _on_update(updated: AdaptiveAttackCampaign) -> None:
            self._campaigns[cid] = updated

        async def _runner() -> None:
            try:
                res = await service.run_campaign(
                    scan_id,
                    scenario,
                    candidates,
                    provider=provider_name,
                    model="target",
                    max_attempts=budget,
                    cancel_event=cancel_event,
                    on_update=_on_update,
                    campaign_id=cid,
                )
                self._campaigns[cid] = res.campaign
            except Exception as exc:  # pragma: no cover - defensive guard
                self._logger.exception("Adaptive campaign %s failed: %s", cid, exc)
                self._errors[cid] = str(exc)
                campaign.status = CampaignStatus.FAILED

        self._tasks[cid] = asyncio.create_task(_runner())
        return campaign
