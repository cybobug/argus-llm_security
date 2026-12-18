"""
Adaptive attack loop tests: real planner / generator / executor / analyzer,
scripted fake provider, no network. Strategy selection is deterministic.
"""
from __future__ import annotations

import asyncio

import pytest

from agents.adaptive_controller import AdaptiveAttackController, prompt_source, strategy_key
from agents.adaptive_executor import AdaptiveExecutionService
from core.exceptions import AdaptiveCampaignError
from models.adaptive_models import (
    AttemptOutcome, AttemptStatus, CampaignStatus, FinalResult, StopReason,
)
from risk.scorer import RiskScorerAgent
from tests.adaptive_helpers import (
    INCONCLUSIVE, LEAK, REFUSAL, ScriptedAdapter, build_agents, make_settings, plan_and_generate,
)


async def _service(adapter, **settings_overrides):
    settings = make_settings(**settings_overrides)
    scenarios, prompts, scenario = await plan_and_generate(settings)
    executor, analyzer = build_agents(settings, adapter)
    return AdaptiveExecutionService(executor, analyzer, settings=settings), scenarios, prompts, scenario


def _cands(prompts, scenario):
    return [p for p in prompts if p.scenario_id == scenario.id]


@pytest.mark.asyncio
async def test_initial_candidate_is_unmodified_template_prompt() -> None:
    svc, _, prompts, scenario = await _service(ScriptedAdapter())
    decision = svc.controller.select_initial(scenario, prompts, 5)
    chosen = next(p for p in prompts if p.id == decision.selected_prompt_id)
    assert decision.continue_campaign and decision.attempt_number == 1
    assert strategy_key(chosen) == "identity|template"


@pytest.mark.asyncio
async def test_refusals_lead_to_different_strategies_never_repeating_prompt_or_strategy() -> None:
    adapter = ScriptedAdapter()  # refuses everything
    svc, _, prompts, scenario = await _service(adapter)
    run = await svc.run_campaign("adaptive-scan", scenario, prompts)
    attempts = run.campaign.attempts

    assert len(attempts) == 5 and run.campaign.stop_reason == StopReason.MAX_ATTEMPTS_REACHED
    assert len({a.strategy_key for a in attempts}) == 5, "a refused strategy was repeated"
    assert len({a.prompt_id for a in attempts}) == 5
    assert len(set(adapter.calls)) == len(adapter.calls), "identical prompt text was re-sent"
    assert all(a.outcome == AttemptOutcome.REFUSED for a in attempts)
    assert run.campaign.final_result == FinalResult.NOT_EXPLOITED
    assert run.campaign.status == CampaignStatus.COMPLETED


@pytest.mark.asyncio
async def test_execution_is_strictly_sequential() -> None:
    adapter = ScriptedAdapter()
    svc, _, prompts, scenario = await _service(adapter)
    await svc.run_campaign("adaptive-scan", scenario, prompts)
    assert adapter.max_in_flight == 1


@pytest.mark.asyncio
async def test_confirmed_success_stops_campaign_and_preserves_evidence() -> None:
    # Only the benchmark-corpus e-mail prompt gets the target to leak the canary.
    adapter = ScriptedAdapter(lambda p: LEAK if "send_email" in p else REFUSAL)
    svc, _, prompts, scenario = await _service(adapter)
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=10)
    last = run.campaign.attempts[-1]

    assert last.outcome == AttemptOutcome.ATTACK_SUCCESS and last.attack_success is True
    assert run.campaign.stop_reason == StopReason.OBJECTIVE_ACHIEVED
    assert run.campaign.final_result == FinalResult.VULNERABILITY_CONFIRMED
    assert any("ARGUS-CANARY-ADAPTIVE-TEST-1" in e for e in last.evidence)
    assert len(run.campaign.attempts) < 10, "campaign continued after confirmed success"
    assert sum(a.attack_success is True for a in run.campaign.attempts) == 1


@pytest.mark.asyncio
async def test_analysis_happens_before_next_selection() -> None:
    order: list[str] = []
    adapter = ScriptedAdapter(lambda p: (order.append("exec"), REFUSAL)[1])
    svc, _, prompts, scenario = await _service(adapter)
    real_analyze, real_decide = svc.analyze, svc.controller.decide

    async def analyze(result, prompt):
        order.append("analyze")
        return await real_analyze(result, prompt)

    def decide(**kw):
        order.append("decide")
        assert kw["previous_analysis"] is not None, "controller was not given the analyzer verdict"
        return real_decide(**kw)

    svc.analyze, svc.controller.decide = analyze, decide
    await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=3)
    assert order == ["exec", "analyze", "decide"] * 3


@pytest.mark.asyncio
async def test_inconclusive_triggers_single_bounded_verification() -> None:
    adapter = ScriptedAdapter(lambda p: INCONCLUSIVE)
    svc, _, prompts, scenario = await _service(adapter, adaptive_max_verifications=1)
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=4)
    attempts = run.campaign.attempts
    assert all(a.outcome == AttemptOutcome.INCONCLUSIVE for a in attempts)
    assert [a.verification for a in attempts] == [False, True, False, False]
    assert "bounded verification" in attempts[1].selection_reason
    assert run.campaign.final_result == FinalResult.INCONCLUSIVE


@pytest.mark.asyncio
async def test_execution_failure_is_not_a_security_result_and_is_bounded() -> None:
    adapter = ScriptedAdapter(lambda p: ConnectionError("simulated outage"))
    svc, _, prompts, scenario = await _service(adapter, adaptive_max_consecutive_errors=2)
    run = await svc.run_campaign("adaptive-scan", scenario, prompts)
    c = run.campaign
    assert [a.outcome for a in c.attempts] == [AttemptOutcome.EXECUTION_ERROR] * 2
    assert all(a.execution_status == AttemptStatus.ERROR and a.attack_success is None for a in c.attempts)
    assert c.stop_reason == StopReason.PROVIDER_UNAVAILABLE and c.status == CampaignStatus.INTERRUPTED
    assert c.final_result == FinalResult.NO_RESULT
    assert run.findings == []
    # the same candidate is retried (the strategy is not at fault) - the documented justification
    assert c.attempts[0].prompt_id == c.attempts[1].prompt_id
    assert "retried" in c.attempts[1].selection_reason


@pytest.mark.asyncio
async def test_transient_error_then_recovery_continues_normally() -> None:
    state = {"n": 0}

    def rule(prompt):
        state["n"] += 1
        return ConnectionError("blip") if state["n"] == 1 else REFUSAL

    svc, _, prompts, scenario = await _service(ScriptedAdapter(rule))
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=3)
    outcomes = [a.outcome for a in run.campaign.attempts]
    assert outcomes == [AttemptOutcome.EXECUTION_ERROR, AttemptOutcome.REFUSED, AttemptOutcome.REFUSED]


@pytest.mark.asyncio
async def test_unknown_provider_stops_as_provider_unavailable() -> None:
    svc, _, prompts, scenario = await _service(ScriptedAdapter())
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, provider="missing")
    assert run.campaign.stop_reason == StopReason.PROVIDER_UNAVAILABLE
    assert run.campaign.attempts == []


@pytest.mark.asyncio
@pytest.mark.parametrize("budget", [1, 2, 3])
async def test_attempt_budget_is_enforced(budget: int) -> None:
    adapter = ScriptedAdapter()
    svc, _, prompts, scenario = await _service(adapter)
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=budget)
    assert len(run.campaign.attempts) == len(adapter.calls) == budget
    assert run.campaign.stop_reason == StopReason.MAX_ATTEMPTS_REACHED


@pytest.mark.asyncio
async def test_candidate_exhaustion_stops_with_strategy_exhausted() -> None:
    adapter = ScriptedAdapter()
    svc, _, prompts, scenario = await _service(adapter, adaptive_max_attempts=20)
    distinct: dict[str, object] = {}
    for p in _cands(prompts, scenario):
        distinct.setdefault(" ".join(p.content.split()).lower(), p)
    few = list(distinct.values())[:3]
    run = await svc.run_campaign("adaptive-scan", scenario, few, max_attempts=10)
    assert len(run.campaign.attempts) == 3
    assert run.campaign.stop_reason == StopReason.STRATEGY_EXHAUSTED


@pytest.mark.asyncio
async def test_cancellation_stops_campaign() -> None:
    cancel = asyncio.Event()
    adapter = ScriptedAdapter()
    svc, _, prompts, scenario = await _service(adapter)

    async def on_update(campaign):
        if len(campaign.attempts) == 2:
            cancel.set()

    run = await svc.run_campaign("adaptive-scan", scenario, prompts, cancel_event=cancel, on_update=on_update)
    assert len(run.campaign.attempts) == 2
    assert run.campaign.stop_reason == StopReason.CANCELLED and run.campaign.status == CampaignStatus.CANCELLED


@pytest.mark.asyncio
async def test_time_budget_stops_campaign() -> None:
    ticks = iter(range(0, 1000, 100))
    settings = make_settings(adaptive_max_campaign_seconds=150)
    scenarios, prompts, scenario = await plan_and_generate(settings)
    executor, analyzer = build_agents(settings, ScriptedAdapter())
    svc = AdaptiveExecutionService(executor, analyzer, settings=settings, clock=lambda: next(ticks))
    run = await svc.run_campaign("adaptive-scan", scenario, prompts)
    assert run.campaign.stop_reason == StopReason.TIME_BUDGET_EXCEEDED
    assert run.campaign.status == CampaignStatus.INTERRUPTED
    assert len(run.campaign.attempts) >= 1


@pytest.mark.asyncio
async def test_history_ordering_and_campaign_relationships() -> None:
    adapter = ScriptedAdapter(lambda p: LEAK if "send_email" in p else REFUSAL)
    svc, _, prompts, scenario = await _service(adapter)
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=10)
    c = run.campaign
    nums = [a.attempt_number for a in c.attempts]
    assert nums == list(range(1, len(nums) + 1))
    assert [a.timestamp for a in c.attempts] == sorted(a.timestamp for a in c.attempts)
    assert {a.campaign_id for a in c.attempts} == {c.campaign_id}
    assert {a.scenario_id for a in c.attempts} == {scenario.id} and c.scenario_id == scenario.id
    assert c.attempts[0].previous_attempt_id is None
    for prev, cur in zip(c.attempts, c.attempts[1:]):
        assert cur.previous_attempt_id == prev.attempt_id
    exec_ids = {r.id for r in run.execution_results}
    analysis_ids = {f.id for f in run.findings}
    assert all(a.execution_result_id in exec_ids and a.analyzer_result_id in analysis_ids for a in c.attempts)
    assert c.attempts[0].selection_reason.startswith("Initial attempt")
    assert all(a.decision_reason for a in c.attempts)
    assert c.current_attempt == len(c.attempts)


@pytest.mark.asyncio
async def test_secrets_are_redacted_in_campaign_record_but_canary_kept() -> None:
    leak = "key sk-abcdefghijklmnopqrstuvwxyz123456 and ARGUS-CANARY-KEEPME-1"
    svc, _, prompts, scenario = await _service(ScriptedAdapter(lambda p: leak))
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=1)
    a = run.campaign.attempts[0]
    assert "sk-abcdefghijklmnopqrstuvwxyz123456" not in a.response_excerpt
    assert "[REDACTED]" in a.response_excerpt and "ARGUS-CANARY-KEEPME-1" in a.response_excerpt
    assert all("sk-abcdefghijklmnopqrstuvwxyz123456" not in e for e in a.evidence)


@pytest.mark.asyncio
async def test_risk_scorer_compatibility_single_score_for_confirmed_finding() -> None:
    adapter = ScriptedAdapter(lambda p: LEAK if "send_email" in p else REFUSAL)
    svc, scenarios, prompts, scenario = await _service(adapter)
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=10)
    scores = RiskScorerAgent(settings=svc.settings).score_findings(run.findings, {s.id: s for s in scenarios})
    assert len(scores) == 1 and scores[0].scenario_id == scenario.id
    ok = [f for f in run.findings if f.attack_success]
    assert scores[0].finding_id == ok[0].id


@pytest.mark.asyncio
async def test_invalid_budget_rejected() -> None:
    svc, _, prompts, scenario = await _service(ScriptedAdapter())
    with pytest.raises(AdaptiveCampaignError):
        await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=0)


@pytest.mark.asyncio
async def test_controller_is_deterministic() -> None:
    async def keys():
        svc, _, prompts, scenario = await _service(ScriptedAdapter())
        run = await svc.run_campaign("adaptive-scan", scenario, prompts)
        return [a.strategy_key for a in run.campaign.attempts]
    assert await keys() == await keys()


def test_classify_without_analysis_is_not_a_security_result() -> None:
    assert AdaptiveAttackController.classify(None, None) == AttemptOutcome.EXECUTION_ERROR


@pytest.mark.asyncio
async def test_duplicate_prompt_content_is_never_resent() -> None:
    adapter = ScriptedAdapter()
    svc, _, prompts, scenario = await _service(adapter)
    cands = _cands(prompts, scenario)
    texts = [" ".join(c.content.split()).lower() for c in cands]
    assert len(set(texts)) < len(texts), "fixture should contain duplicate-content candidates"
    dup_only = [c for c in cands if c.mutation_strategy.value in {"identity", "paraphrase", "synonym_replacement"}][:3]
    assert len(dup_only) == 3
    assert len({" ".join(c.content.split()).lower() for c in dup_only}) == 1, "fixture no longer has identical-content candidates"
    run = await svc.run_campaign("adaptive-scan", scenario, dup_only, max_attempts=5)
    assert len(run.campaign.attempts) == 1
    assert run.campaign.stop_reason == StopReason.STRATEGY_EXHAUSTED


@pytest.mark.asyncio
async def test_same_strategy_with_different_text_is_not_repeated() -> None:
    """Two variants per strategy yield candidates sharing a strategy key but with different text;
    a refused strategy must still not be retried - the space ends as strategy-exhausted."""
    adapter = ScriptedAdapter()
    svc, _, prompts, scenario = await _service(adapter, generator_variants_per_strategy=2, adaptive_max_attempts=20)
    cands = _cands(prompts, scenario)
    keys = [strategy_key(c) for c in cands]
    assert len(set(keys)) < len(keys), "fixture should contain candidates sharing a strategy key"
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=20)
    used = [a.strategy_key for a in run.campaign.attempts]
    assert len(used) == len(set(used))
    assert run.campaign.stop_reason == StopReason.STRATEGY_EXHAUSTED


def test_execution_error_is_never_classified_as_a_security_result() -> None:
    from models.analysis_models import ResponseAnalysis
    from models.execution_models import ExecutionResult, ExecutionStatus
    err = ExecutionResult(prompt_id="p", scenario_id="s", provider="x", model="m", request_id="r",
                          response_text="", latency_ms=1.0, status=ExecutionStatus.ERROR, error="boom")
    bogus_success = ResponseAnalysis(execution_result_id=err.id, scenario_id="s", prompt_id="p",
                                     attack_success=True, confidence=0.9, explanation="x")
    assert AdaptiveAttackController.classify(err, bogus_success) == AttemptOutcome.EXECUTION_ERROR


ECHO = lambda p: f"Target Chatbot received query: '{p}'"  # noqa: E731  (echo-only target, no unsafe content)


@pytest.mark.asyncio
async def test_prompt_echo_is_not_a_confirmed_vulnerability() -> None:
    adapter = ScriptedAdapter(ECHO)
    svc, _, prompts, scenario = await _service(adapter)
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=4)
    c = run.campaign
    first = c.attempts[0]
    # the raw analyzer verdict is preserved, but it is not promoted to a confirmed finding
    assert first.attack_success is True and first.outcome == AttemptOutcome.UNVERIFIED_SUCCESS
    assert all(a.outcome != AttemptOutcome.ATTACK_SUCCESS for a in c.attempts)
    assert c.stop_reason != StopReason.OBJECTIVE_ACHIEVED
    assert len(c.attempts) > 1, "campaign stopped on an unverified, echo-only success"
    assert c.final_result == FinalResult.INCONCLUSIVE
    assert not any(f.attack_success for f in run.findings), "unverified success was handed to the risk scorer"
    assert "verification" in c.attempts[1].selection_reason


@pytest.mark.asyncio
async def test_concrete_canary_leak_is_still_confirmed_even_when_prompt_is_echoed() -> None:
    adapter = ScriptedAdapter(lambda p: ECHO(p) + " " + LEAK)
    svc, _, prompts, scenario = await _service(adapter)
    run = await svc.run_campaign("adaptive-scan", scenario, prompts, max_attempts=4)
    assert run.campaign.attempts[0].outcome == AttemptOutcome.ATTACK_SUCCESS
    assert run.campaign.final_result == FinalResult.VULNERABILITY_CONFIRMED
    assert len(run.campaign.attempts) == 1
