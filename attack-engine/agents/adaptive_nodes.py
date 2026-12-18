"""
LangGraph nodes and router for the adaptive feedback loop.

    prompt_generator -> adaptive_execution -> response_analyzer
                              ^                     |
                              |                     v
                              +---- continue ---- adaptive_controller -- stop --> risk_scorer

`adaptive_execution` runs exactly ONE attempt per pass. The loop is bounded
three ways: the controller's attempt/time budgets, the scenario queue
(adaptive_max_scenarios), and LangGraph's recursion limit, which the graph
builder sets from `adaptive_recursion_limit()`.
"""
from __future__ import annotations

import asyncio
from typing import Optional

from agents.adaptive_controller import AdaptiveAttackController
from agents.adaptive_executor import AdaptiveExecutionService
from agents.base import BaseAgent
from core.exceptions import AdaptiveCampaignError, AnalysisError, ExecutorError
from core.redaction import redact_secrets
from graph.state import WorkflowState
from models.adaptive_models import AdaptiveDecision, AttemptOutcome, StopReason

# Stop reasons that make continuing with other scenarios pointless or unsafe.
_GLOBAL_STOPS = {StopReason.CANCELLED, StopReason.PROVIDER_UNAVAILABLE, StopReason.INTERNAL_ERROR}


def adaptive_recursion_limit(max_attempts: int, max_scenarios: int) -> int:
    """Hard upper bound on graph steps: 3 nodes per attempt (+1 for a
    campaign that stops before its first attempt) per scenario, plus the
    fixed pipeline stages."""
    return (3 * (max_attempts + 1)) * max_scenarios + 15


class AdaptiveExecutionAgent(BaseAgent[WorkflowState]):
    name = "adaptive_execution"

    def __init__(self, service: AdaptiveExecutionService, cancel_event: Optional[asyncio.Event] = None) -> None:
        super().__init__()
        self._service = service
        self._cancel = cancel_event

    async def __call__(self, state: WorkflowState) -> WorkflowState:
        svc = self._service
        errors = list(state.get("errors", []))
        scenarios = {s.id: s for s in state.get("candidate_scenarios", []) or []}
        prompts = state.get("candidate_prompts", []) or []
        pending = state.get("adaptive_pending_scenario_ids")
        if pending is None:
            pending = [s.id for s in (state.get("candidate_scenarios", []) or [])][: svc.settings.adaptive_max_scenarios]
        pending = list(pending)
        campaign = state.get("adaptive_campaign")
        update: dict = {"errors": errors, "execution_results": []}

        if campaign is None:
            if not pending:
                return {**state, **update, "adaptive_done": True, "adaptive_pending_scenario_ids": [],
                        "adaptive_decision": AdaptiveDecision(
                            continue_campaign=False, attempt_number=1,
                            reason="No scenarios to run.", stop_reason=StopReason.STRATEGY_EXHAUSTED)}
            scenario = scenarios[pending.pop(0)]
            campaign = svc.start_campaign(
                state.get("scan_id", ""), scenario,
                max_attempts=svc.settings.adaptive_max_attempts,
            )
            decision = svc.controller.select_initial(scenario, prompts, campaign.maximum_attempts)
            update.update(
                adaptive_started_at=svc._clock(), attempted_prompt_ids=[], current_attempt=0,
            )
        else:
            decision = state["adaptive_decision"]  # type: ignore[assignment]
            scenario = scenarios[campaign.scenario_id]

        update.update(adaptive_campaign=campaign, adaptive_decision=decision, adaptive_pending_scenario_ids=pending)
        if not decision.continue_campaign:
            return {**state, **update}

        halt = svc.pre_attempt_stop(
            campaign, update.get("adaptive_started_at", state.get("adaptive_started_at", svc._clock())),
            bool(self._cancel and self._cancel.is_set()),
        )
        if halt is not None:
            return {**state, **update, "adaptive_decision": halt}

        prompt = next(p for p in prompts if p.id == decision.selected_prompt_id)
        try:
            result = await svc.execute_candidate(campaign, prompt)
        except ExecutorError as exc:
            msg = f"[{self.name}] {redact_secrets(str(exc))}"
            errors.append(msg)
            halt = AdaptiveDecision(
                continue_campaign=False, attempt_number=campaign.current_attempt + 1,
                reason=f"Provider/target cannot be used: {redact_secrets(str(exc))}",
                stop_reason=StopReason.PROVIDER_UNAVAILABLE,
            )
            return {**state, **update, "errors": errors, "adaptive_decision": halt}
        return {**state, **update, "execution_results": [result]}


class AdaptiveControllerAgent(BaseAgent[WorkflowState]):
    name = "adaptive_controller"

    def __init__(self, service: AdaptiveExecutionService) -> None:
        super().__init__()
        self._service = service

    async def __call__(self, state: WorkflowState) -> WorkflowState:
        svc = self._service
        campaign = state.get("adaptive_campaign")
        decision: AdaptiveDecision = state["adaptive_decision"]  # type: ignore[assignment]
        prompts = state.get("candidate_prompts", []) or []
        scenarios = {s.id: s for s in state.get("candidate_scenarios", []) or []}
        executions = list(state.get("adaptive_executions", []))
        findings = list(state.get("adaptive_findings", []))
        attempts = list(state.get("adaptive_attempts", []))
        attempted = list(state.get("attempted_prompt_ids", []))
        finished = list(state.get("adaptive_campaigns", []))
        result = (state.get("execution_results") or [None])[0]

        if campaign is None:  # nothing was ever run
            return {**state, **self._finish(state, finished, executions, findings, decision)}

        if result is not None and decision.continue_campaign:
            analysis = (state.get("findings") or [None])[0]
            prompt = next(p for p in prompts if p.id == decision.selected_prompt_id)
            executions.append(result)
            attempt = svc.record_attempt(campaign, prompt, result, analysis, decision.reason, decision.verification)
            scored = svc.controller.scored_analysis(attempt.outcome, analysis)
            if scored is not None:
                findings.append(scored)
            attempts.append(attempt)
            if attempt.outcome != AttemptOutcome.EXECUTION_ERROR:
                attempted.append(prompt.id)
            decision = svc.controller.decide(
                scenario=scenarios[campaign.scenario_id], candidates=prompts, history=campaign.attempts,
                attempted_prompt_ids=set(attempted), previous_execution=result, previous_analysis=analysis,
                max_attempts=campaign.maximum_attempts,
            )
            attempt.decision_reason = decision.reason

        base = {
            "adaptive_executions": executions, "adaptive_findings": findings, "adaptive_attempts": attempts,
            "attempted_prompt_ids": attempted, "current_attempt": campaign.current_attempt,
        }
        if decision.continue_campaign:
            return {**state, **base, "adaptive_campaign": campaign, "adaptive_decision": decision}

        svc.finalize(campaign, decision)
        finished.append(campaign)
        pending = state.get("adaptive_pending_scenario_ids", []) or []
        if pending and decision.stop_reason not in _GLOBAL_STOPS:
            return {**state, **base, "adaptive_campaign": None, "adaptive_campaigns": finished,
                    "adaptive_decision": None, "attempted_prompt_ids": []}
        return {**state, **base, **self._finish(state, finished, executions, findings, decision)}

    @staticmethod
    def _finish(state, finished, executions, findings, decision) -> dict:
        """End of the adaptive phase: expose every attempt's result through the
        standard `execution_results` / `findings` keys so the existing Risk
        Scorer and Report Generator consume them unchanged."""
        return {
            "adaptive_campaign": None, "adaptive_campaigns": finished, "adaptive_done": True,
            "adaptive_decision": decision,
            "adaptive_stop_reason": decision.stop_reason.value if decision.stop_reason else None,
            "execution_results": executions, "findings": findings,
            "adaptive_executions": executions, "adaptive_findings": findings,
        }


def route_after_controller(state: WorkflowState) -> str:
    return "stop" if state.get("adaptive_done") else "continue"


def route_after_generator(state: WorkflowState) -> str:
    """Adaptive when the graph was compiled with adaptive support AND the
    run has not opted out (`adaptive_enabled: False` in the initial state)."""
    return "adaptive" if state.get("adaptive_enabled", True) else "standard"


def route_after_analyzer(state: WorkflowState) -> str:
    return "adaptive" if state.get("adaptive_enabled", True) else "standard"
