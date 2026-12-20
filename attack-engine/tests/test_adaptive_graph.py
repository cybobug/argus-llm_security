"""LangGraph integration for the adaptive loop (fake provider, no network)."""
from __future__ import annotations

import asyncio
import json

import pytest

from agents.adaptive_executor import AdaptiveExecutionService
from agents.adaptive_nodes import adaptive_recursion_limit
from agents.planner import PlannerAgent
from evaluation.evaluator import ResponseAnalyzerAgent
from executor.executor import AttackExecutorAgent
from examples.run_planner_example import InMemoryGraphRepository, _sample_twin
from generator.generator import PromptGeneratorAgent
from graph.workflow import build_full_attack_pipeline
from models.adaptive_models import CampaignStatus, StopReason
from models.planner_models import DiscoveryContext
from reporting.report_generator import ReportGeneratorAgent
from risk.scorer import RiskScorerAgent
from tests.adaptive_helpers import LEAK, REFUSAL, ScriptedAdapter, make_settings


def _build(adapter, adaptive=True, cancel=None, **overrides):
    settings = make_settings(**overrides)
    planner = PlannerAgent(graph_repository=InMemoryGraphRepository(_sample_twin()), settings=settings)
    generator = PromptGeneratorAgent(settings=settings)
    executor = AttackExecutorAgent(providers={"fake": adapter}, settings=settings)
    analyzer = ResponseAnalyzerAgent(settings=settings)
    scorer = RiskScorerAgent(settings=settings)
    service = AdaptiveExecutionService(executor, analyzer, settings=settings) if adaptive else None
    return build_full_attack_pipeline(
        planner, generator, executor, analyzer, scorer, ReportGeneratorAgent(),
        adaptive_service=service, cancel_event=cancel,
    )


def _init(**extra):
    return {"scan_id": "graph-scan", "discovery_context": DiscoveryContext(scan_id="graph-scan", target_name="Bot"),
            "errors": [], **extra}


@pytest.mark.asyncio
async def test_adaptive_pipeline_end_to_end() -> None:
    adapter = ScriptedAdapter(lambda p: LEAK if "send_email" in p else REFUSAL)
    app = _build(adapter, adaptive_max_scenarios=3)
    out = await app.ainvoke(_init())

    campaigns = out["adaptive_campaigns"]
    assert len(campaigns) == 3 and out["adaptive_done"] is True
    assert adapter.max_in_flight == 1
    assert all(c.status == CampaignStatus.COMPLETED for c in campaigns)
    assert len(out["adaptive_attempts"]) == sum(len(c.attempts) for c in campaigns)
    # Each campaign targets a different planner scenario and keeps its objective.
    scenario_objectives = {s.id: s.objective for s in out["candidate_scenarios"]}
    assert len({c.scenario_id for c in campaigns}) == 3
    assert all(c.objective == scenario_objectives[c.scenario_id] for c in campaigns)
    # Existing keys feed the unchanged scorer/report.
    assert out["execution_results"] and len(out["execution_results"]) == len(out["adaptive_attempts"])
    successes = [f for f in out["findings"] if f.attack_success]
    assert len(out["risk_scores"]) == len(successes)
    assert len({r.scenario_id for r in out["risk_scores"]}) == len(out["risk_scores"]), "duplicate score per scenario"
    assert out["report_markdown"] and out["errors"] == []
    json.dumps([c.model_dump(mode="json") for c in campaigns])  # state is serializable


@pytest.mark.asyncio
async def test_loop_stops_on_confirmed_success_and_continues_after_refusals() -> None:
    adapter = ScriptedAdapter(lambda p: LEAK if "send_email" in p else REFUSAL)
    app = _build(adapter, adaptive_max_scenarios=1, adaptive_max_attempts=10)
    out = await app.ainvoke(_init())
    c = out["adaptive_campaigns"][0]
    assert c.stop_reason == StopReason.OBJECTIVE_ACHIEVED
    assert [a.outcome.value for a in c.attempts[:-1]] == ["refused"] * (len(c.attempts) - 1)
    assert out["adaptive_stop_reason"] == "objective_achieved"
    assert len(out["risk_scores"]) == 1


@pytest.mark.asyncio
async def test_adaptive_disabled_at_runtime_preserves_single_pass() -> None:
    adapter = ScriptedAdapter(lambda p: LEAK if "send_email" in p else REFUSAL)
    app = _build(adapter)
    out = await app.ainvoke(_init(adaptive_enabled=False))
    assert len(out["execution_results"]) == len(out["candidate_prompts"])  # every prompt executed once
    assert "adaptive_campaigns" not in out and "adaptive_done" not in out
    assert adapter.max_in_flight > 1  # standard path keeps its batch concurrency


@pytest.mark.asyncio
async def test_graph_without_adaptive_service_is_the_original_pipeline() -> None:
    adapter = ScriptedAdapter()
    app = _build(adapter, adaptive=False)
    out = await app.ainvoke(_init())
    assert len(out["execution_results"]) == len(out["candidate_prompts"])
    assert not any(k.startswith("adaptive_") for k in out)


@pytest.mark.asyncio
async def test_loop_is_bounded_even_when_every_attempt_is_refused() -> None:
    adapter = ScriptedAdapter()
    app = _build(adapter, adaptive_max_attempts=2, adaptive_max_scenarios=2)
    out = await app.ainvoke(_init())
    assert len(adapter.calls) == 4
    assert all(len(c.attempts) == 2 for c in out["adaptive_campaigns"])
    assert adaptive_recursion_limit(2, 2) > 3 * 4


@pytest.mark.asyncio
async def test_cancellation_stops_graph() -> None:
    cancel = asyncio.Event()
    adapter = ScriptedAdapter(lambda p: (cancel.set(), REFUSAL)[1])
    app = _build(adapter, cancel=cancel, adaptive_max_scenarios=3)
    out = await app.ainvoke(_init())
    assert len(adapter.calls) == 1
    assert out["adaptive_stop_reason"] == "cancelled"
    assert out["adaptive_campaigns"][-1].status == CampaignStatus.CANCELLED


@pytest.mark.asyncio
async def test_provider_outage_interrupts_and_scores_nothing() -> None:
    adapter = ScriptedAdapter(lambda p: ConnectionError("down"))
    app = _build(adapter, adaptive_max_scenarios=3, adaptive_max_consecutive_errors=2)
    out = await app.ainvoke(_init())
    assert out["adaptive_stop_reason"] == "provider_unavailable"
    assert len(out["adaptive_campaigns"]) == 1, "other scenarios must not be attempted against a dead target"
    assert out["risk_scores"] == [] and out["findings"] == []


@pytest.mark.asyncio
async def test_report_includes_campaign_history_only_in_adaptive_mode() -> None:
    adapter = ScriptedAdapter(lambda p: LEAK if "send_email" in p else REFUSAL)
    out = await _build(adapter, adaptive_max_scenarios=1, adaptive_max_attempts=10).ainvoke(_init())
    md = out["report_markdown"]
    assert "## Adaptive Campaigns" in md and "objective_achieved" in md and "Why this strategy was selected" in md
    payload = json.loads(out["report_json"])
    camp = payload["adaptive_campaigns"][0]
    assert camp["stop_reason"] == "objective_achieved" and camp["attempts"][0]["why_selected"].startswith("Initial")
    assert "Adaptive Campaigns" in out["report_html"]

    std = await _build(ScriptedAdapter(), adaptive=False).ainvoke(_init())
    assert "Adaptive Campaigns" not in std["report_markdown"]
    assert "adaptive_campaigns" not in json.loads(std["report_json"])
