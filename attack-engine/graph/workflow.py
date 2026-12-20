"""
LangGraph wiring for the attack-engine pipeline.

Previously this only wired the Attack Planner (START -> attack_planner ->
END). All five remaining stages are now implemented, so the graph can be
built end-to-end: planner -> generator -> executor -> analyzer ->
risk_scorer -> [report_generator] -> END.

Backward compatible by construction: `build_attack_planning_graph(planner)`
called with only a planner still produces exactly the single-node graph
it always did - every new stage is an additional optional keyword
argument, so no existing caller needs to change.
"""
from __future__ import annotations

import asyncio
from typing import Optional

from langgraph.graph import END, START, StateGraph

from agents.adaptive_executor import AdaptiveExecutionService
from agents.adaptive_nodes import (
    AdaptiveControllerAgent,
    AdaptiveExecutionAgent,
    adaptive_recursion_limit,
    route_after_analyzer,
    route_after_controller,
    route_after_generator,
)
from agents.planner import PlannerAgent
from evaluation.evaluator import ResponseAnalyzerAgent
from executor.executor import AttackExecutorAgent
from generator.generator import PromptGeneratorAgent
from graph.state import WorkflowState
from reporting.report_generator import ReportGeneratorAgent
from risk.scorer import RiskScorerAgent


def build_attack_planning_graph(
    planner_agent: PlannerAgent,
    generator_agent: Optional[PromptGeneratorAgent] = None,
    executor_agent: Optional[AttackExecutorAgent] = None,
    analyzer_agent: Optional[ResponseAnalyzerAgent] = None,
    risk_scorer_agent: Optional[RiskScorerAgent] = None,
    report_agent: Optional[ReportGeneratorAgent] = None,
):
    """Compile the attack-engine LangGraph pipeline.

    Stages are wired in sequence, skipping any stage whose agent is not
    supplied (so partial pipelines - e.g. planner + generator only, for
    inspecting generated prompts without executing them - remain valid).
    """
    graph = StateGraph(WorkflowState)
    graph.add_node(planner_agent.name, planner_agent)
    graph.add_edge(START, planner_agent.name)
    last = planner_agent.name

    for agent in filter(None, [generator_agent, executor_agent, analyzer_agent, risk_scorer_agent, report_agent]):
        graph.add_node(agent.name, agent)
        graph.add_edge(last, agent.name)
        last = agent.name

    graph.add_edge(last, END)
    return graph.compile()


def build_full_attack_pipeline(
    planner_agent: PlannerAgent,
    generator_agent: PromptGeneratorAgent,
    executor_agent: AttackExecutorAgent,
    analyzer_agent: ResponseAnalyzerAgent,
    risk_scorer_agent: RiskScorerAgent,
    report_agent: Optional[ReportGeneratorAgent] = None,
    *,
    adaptive_service: Optional[AdaptiveExecutionService] = None,
    cancel_event: Optional[asyncio.Event] = None,
):
    """Convenience wrapper for the common case: every stage wired,
    optionally including report generation as the final graph node.

    Passing `adaptive_service` compiles the optional adaptive feedback loop
    (see build_adaptive_attack_pipeline); omitting it yields exactly the
    pre-existing single-pass pipeline."""
    if adaptive_service is not None:
        return build_adaptive_attack_pipeline(
            planner_agent, generator_agent, executor_agent, analyzer_agent, risk_scorer_agent,
            adaptive_service, report_agent=report_agent, cancel_event=cancel_event,
        )
    return build_attack_planning_graph(
        planner_agent,
        generator_agent=generator_agent,
        executor_agent=executor_agent,
        analyzer_agent=analyzer_agent,
        risk_scorer_agent=risk_scorer_agent,
        report_agent=report_agent,
    )


def build_adaptive_attack_pipeline(
    planner_agent: PlannerAgent,
    generator_agent: PromptGeneratorAgent,
    executor_agent: AttackExecutorAgent,
    analyzer_agent: ResponseAnalyzerAgent,
    risk_scorer_agent: RiskScorerAgent,
    adaptive_service: AdaptiveExecutionService,
    report_agent: Optional[ReportGeneratorAgent] = None,
    cancel_event: Optional[asyncio.Event] = None,
):
    """Pipeline with an optional, bounded adaptive loop:

        planner -> generator -+-(adaptive)-> adaptive_execution -> analyzer -+-(adaptive)-> adaptive_controller
                              |                                              |            |-- continue -> adaptive_execution
                              +-(standard)-> executor ----------------------+-(standard)-> |-- stop -> risk_scorer -> [report] -> END

    The runtime flag `adaptive_enabled` in the initial state (default True)
    selects the path, so one compiled graph serves both modes. The
    standard branch is the unchanged single-pass executor.
    """
    settings = adaptive_service.settings
    graph = StateGraph(WorkflowState)
    adaptive_exec = AdaptiveExecutionAgent(adaptive_service, cancel_event)
    controller = AdaptiveControllerAgent(adaptive_service)

    for agent in (planner_agent, generator_agent, executor_agent, adaptive_exec, analyzer_agent, controller, risk_scorer_agent):
        graph.add_node(agent.name, agent)
    graph.add_edge(START, planner_agent.name)
    graph.add_edge(planner_agent.name, generator_agent.name)
    graph.add_conditional_edges(
        generator_agent.name, route_after_generator,
        {"adaptive": adaptive_exec.name, "standard": executor_agent.name},
    )
    graph.add_edge(executor_agent.name, analyzer_agent.name)
    graph.add_edge(adaptive_exec.name, analyzer_agent.name)
    graph.add_conditional_edges(
        analyzer_agent.name, route_after_analyzer,
        {"adaptive": controller.name, "standard": risk_scorer_agent.name},
    )
    graph.add_conditional_edges(
        controller.name, route_after_controller,
        {"continue": adaptive_exec.name, "stop": risk_scorer_agent.name},
    )
    last = risk_scorer_agent.name
    if report_agent is not None:
        graph.add_node(report_agent.name, report_agent)
        graph.add_edge(last, report_agent.name)
        last = report_agent.name
    graph.add_edge(last, END)
    limit = adaptive_recursion_limit(settings.adaptive_max_attempts, settings.adaptive_max_scenarios)
    return graph.compile().with_config({"recursion_limit": limit})
