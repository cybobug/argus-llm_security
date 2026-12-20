"""
Adaptive execution service.

Runs one AttackScenario as a sequential feedback loop: select ONE candidate,
execute it through the existing AttackExecutorAgent (a one-element batch),
analyze it with the existing ResponseAnalyzerAgent, hand the result to the
AdaptiveAttackController, and only then - if the controller says continue -
execute the next candidate. Nothing is executed concurrently, and the
provider/detector logic is reused, never duplicated.

The single-step helpers (`start_campaign`, `execute_candidate`, `analyze`,
`record_attempt`, `finalize`) are shared with the LangGraph nodes in
agents/adaptive_nodes.py so both entry points behave identically.
"""
from __future__ import annotations

import asyncio
import time
from typing import Awaitable, Callable, Optional, Sequence

from pydantic import BaseModel, Field

from agents.adaptive_controller import AdaptiveAttackController, strategy_key
from core.config import AttackEngineSettings, get_settings
from core.exceptions import AdaptiveCampaignError, AnalysisError, ExecutorError
from core.logging_config import get_logger
from core.redaction import redact_secrets, truncate
from evaluation.evaluator import ResponseAnalyzerAgent
from executor.executor import AttackExecutorAgent
from models.adaptive_models import (
    AdaptiveAttackAttempt,
    AdaptiveAttackCampaign,
    AdaptiveDecision,
    AttemptOutcome,
    AttemptStatus,
    CampaignStatus,
    FinalResult,
    StopReason,
)
from models.analysis_models import ResponseAnalysis
from models.execution_models import ExecutionResult, ExecutionStatus
from models.planner_models import AttackScenario
from models.prompt_models import GeneratedPrompt

UpdateCallback = Callable[[AdaptiveAttackCampaign], Awaitable[None]]


class CampaignRunResult(BaseModel):
    campaign: AdaptiveAttackCampaign
    execution_results: list[ExecutionResult] = Field(default_factory=list)
    findings: list[ResponseAnalysis] = Field(default_factory=list)


class AdaptiveExecutionService:
    def __init__(
        self,
        executor: AttackExecutorAgent,
        analyzer: ResponseAnalyzerAgent,
        controller: Optional[AdaptiveAttackController] = None,
        settings: Optional[AttackEngineSettings] = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._executor = executor
        self._analyzer = analyzer
        self._settings = settings or get_settings()
        self._controller = controller or AdaptiveAttackController(self._settings)
        self._clock = clock
        self._logger = get_logger(__name__)

    @property
    def controller(self) -> AdaptiveAttackController:
        return self._controller

    @property
    def settings(self) -> AttackEngineSettings:
        return self._settings

    # ------------------------------------------------------------------
    # Single-step helpers (shared with the LangGraph nodes)
    # ------------------------------------------------------------------
    def start_campaign(
        self,
        scan_id: str,
        scenario: AttackScenario,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        max_attempts: Optional[int] = None,
        campaign_id: Optional[str] = None,
    ) -> AdaptiveAttackCampaign:
        if not scan_id or not scan_id.strip():
            raise AdaptiveCampaignError("scan_id must be a non-empty string")
        budget = max_attempts if max_attempts is not None else self._settings.adaptive_max_attempts
        if budget < 1 or budget > 20:
            raise AdaptiveCampaignError("max_attempts must be between 1 and 20")
        extra = {"campaign_id": campaign_id} if campaign_id else {}
        return AdaptiveAttackCampaign(
            scan_id=scan_id,
            scenario_id=scenario.id,
            objective=scenario.objective,
            status=CampaignStatus.RUNNING,
            maximum_attempts=budget,
            selected_provider=provider or self._settings.executor_default_provider,
            selected_model=model or self._settings.executor_default_model,
            **extra,
        )

    async def execute_candidate(self, campaign: AdaptiveAttackCampaign, prompt: GeneratedPrompt) -> ExecutionResult:
        results = await self._executor.execute_batch(
            [prompt], provider=campaign.selected_provider, model=campaign.selected_model
        )
        return results[0]

    async def analyze(self, result: ExecutionResult, prompt: GeneratedPrompt) -> Optional[ResponseAnalysis]:
        if result.status == ExecutionStatus.ERROR:
            return None
        analyses = await self._analyzer.analyze_batch([result], {prompt.id: prompt})
        return analyses[0] if analyses else None

    def record_attempt(
        self,
        campaign: AdaptiveAttackCampaign,
        prompt: GeneratedPrompt,
        result: ExecutionResult,
        analysis: Optional[ResponseAnalysis],
        selection_reason: str,
        verification: bool = False,
    ) -> AdaptiveAttackAttempt:
        outcome = self._controller.classify(result, analysis)
        limit = self._settings.adaptive_response_excerpt_chars
        previous = campaign.attempts[-1].attempt_id if campaign.attempts else None
        attempt = AdaptiveAttackAttempt(
            campaign_id=campaign.campaign_id,
            attempt_number=len(campaign.attempts) + 1,
            prompt_id=prompt.id,
            scenario_id=prompt.scenario_id,
            mutation_strategy=prompt.mutation_strategy,
            attack_category=prompt.category,
            strategy_key=strategy_key(prompt),
            execution_result_id=result.id,
            analyzer_result_id=analysis.id if analysis else None,
            attack_success=analysis.attack_success if analysis else None,
            outcome=outcome,
            execution_status=AttemptStatus.ERROR if result.status == ExecutionStatus.ERROR else AttemptStatus.SUCCESS,
            previous_attempt_id=previous,
            verification=verification,
            selection_reason=selection_reason,
            prompt_content=truncate(redact_secrets(prompt.content), limit),
            response_excerpt=truncate(redact_secrets(result.response_text), limit),
            evidence=[truncate(redact_secrets(e), 500) for e in (analysis.evidence if analysis else [])],
            confidence=analysis.confidence if analysis else None,
            explanation=redact_secrets(analysis.explanation) if analysis else "",
            error=truncate(redact_secrets(result.error), 500) if result.error else None,
        )
        campaign.attempts.append(attempt)
        campaign.current_attempt = attempt.attempt_number
        return attempt

    def finalize(self, campaign: AdaptiveAttackCampaign, decision: AdaptiveDecision) -> AdaptiveAttackCampaign:
        reason = decision.stop_reason or StopReason.INTERNAL_ERROR
        campaign.stop_reason = reason
        campaign.completion_time = _utcnow()
        campaign.status = {
            StopReason.CANCELLED: CampaignStatus.CANCELLED,
            StopReason.PROVIDER_UNAVAILABLE: CampaignStatus.INTERRUPTED,
            StopReason.TIME_BUDGET_EXCEEDED: CampaignStatus.INTERRUPTED,
            StopReason.INTERNAL_ERROR: CampaignStatus.FAILED,
        }.get(reason, CampaignStatus.COMPLETED)
        real = [a for a in campaign.attempts if a.outcome != AttemptOutcome.EXECUTION_ERROR]
        if any(a.outcome == AttemptOutcome.ATTACK_SUCCESS for a in real):
            campaign.final_result = FinalResult.VULNERABILITY_CONFIRMED
        elif not real:
            campaign.final_result = FinalResult.NO_RESULT
        elif any(a.outcome in (AttemptOutcome.INCONCLUSIVE, AttemptOutcome.UNVERIFIED_SUCCESS) for a in real):
            campaign.final_result = FinalResult.INCONCLUSIVE
        else:
            campaign.final_result = FinalResult.NOT_EXPLOITED
        if campaign.attempts:
            campaign.attempts[-1].decision_reason = decision.reason
        return campaign

    def pre_attempt_stop(
        self, campaign: AdaptiveAttackCampaign, started_at: float, cancelled: bool
    ) -> Optional[AdaptiveDecision]:
        """Safety limits checked before every attempt."""
        n = max(campaign.current_attempt, 1)
        if cancelled:
            return AdaptiveDecision(continue_campaign=False, attempt_number=n,
                                    reason="Operator cancelled the campaign.", stop_reason=StopReason.CANCELLED)
        if self._clock() - started_at >= self._settings.adaptive_max_campaign_seconds:
            return AdaptiveDecision(
                continue_campaign=False, attempt_number=n,
                reason=f"Campaign time budget of {self._settings.adaptive_max_campaign_seconds:g}s reached.",
                stop_reason=StopReason.TIME_BUDGET_EXCEEDED,
            )
        return None

    # ------------------------------------------------------------------
    # Full sequential loop
    # ------------------------------------------------------------------
    async def run_campaign(
        self,
        scan_id: str,
        scenario: AttackScenario,
        candidates: Sequence[GeneratedPrompt],
        *,
        provider: Optional[str] = None,
        model: Optional[str] = None,
        max_attempts: Optional[int] = None,
        cancel_event: Optional[asyncio.Event] = None,
        on_update: Optional[UpdateCallback] = None,
        campaign_id: Optional[str] = None,
    ) -> CampaignRunResult:
        campaign = self.start_campaign(scan_id, scenario, provider, model, max_attempts, campaign_id)
        by_id = {c.id: c for c in candidates}
        executions: list[ExecutionResult] = []
        findings: list[ResponseAnalysis] = []
        attempted: set[str] = set()
        started_at = self._clock()

        async def notify() -> None:
            if on_update is not None:
                await on_update(campaign)

        await notify()
        decision = self._controller.select_initial(scenario, candidates, campaign.maximum_attempts)
        try:
            while decision.continue_campaign:
                halt = self.pre_attempt_stop(campaign, started_at, bool(cancel_event and cancel_event.is_set()))
                if halt is not None:
                    decision = halt
                    break
                prompt = by_id[decision.selected_prompt_id]  # type: ignore[index]
                try:
                    result = await self.execute_candidate(campaign, prompt)
                except ExecutorError as exc:
                    decision = AdaptiveDecision(
                        continue_campaign=False, attempt_number=campaign.current_attempt + 1,
                        reason=f"Provider/target cannot be used: {redact_secrets(str(exc))}",
                        stop_reason=StopReason.PROVIDER_UNAVAILABLE,
                    )
                    break
                executions.append(result)
                try:
                    analysis = await self.analyze(result, prompt)
                except AnalysisError as exc:
                    self._logger.error("adaptive_analysis_failed", extra={"error": str(exc)})
                    analysis = None
                attempt = self.record_attempt(
                    campaign, prompt, result, analysis, decision.reason, decision.verification
                )
                scored = self._controller.scored_analysis(attempt.outcome, analysis)
                if scored is not None:
                    findings.append(scored)
                if attempt.outcome != AttemptOutcome.EXECUTION_ERROR:
                    attempted.add(prompt.id)
                decision = self._controller.decide(
                    scenario=scenario, candidates=candidates, history=campaign.attempts,
                    attempted_prompt_ids=attempted, previous_execution=result, previous_analysis=analysis,
                    max_attempts=campaign.maximum_attempts,
                )
                attempt.decision_reason = decision.reason
                await notify()
        except Exception as exc:  # defensive boundary: never leave a campaign "running"
            self._logger.exception("adaptive_campaign_failed", extra={"campaign_id": campaign.campaign_id})
            decision = AdaptiveDecision(
                continue_campaign=False, attempt_number=max(campaign.current_attempt, 1),
                reason=f"Internal error: {redact_secrets(str(exc))}", stop_reason=StopReason.INTERNAL_ERROR,
            )
        self.finalize(campaign, decision)
        await notify()
        self._logger.info(
            "adaptive_campaign_finished",
            extra={"campaign_id": campaign.campaign_id, "attempts": len(campaign.attempts),
                   "stop_reason": campaign.stop_reason.value if campaign.stop_reason else None},
        )
        return CampaignRunResult(campaign=campaign, execution_results=executions, findings=findings)


def _utcnow():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)
