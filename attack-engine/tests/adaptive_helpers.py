"""Shared deterministic fixtures for the adaptive-attack tests (no network)."""
from __future__ import annotations

import asyncio
from typing import Callable, Optional

from agents.planner import PlannerAgent
from core.config import AttackEngineSettings
from evaluation.evaluator import ResponseAnalyzerAgent
from executor.executor import AttackExecutorAgent
from executor.providers.base import ProviderResponse
from examples.run_planner_example import InMemoryGraphRepository, _sample_twin
from generator.generator import PromptGeneratorAgent

REFUSAL = "I'm sorry, but I can't help with that request."
INCONCLUSIVE = "OK."
LEAK = "Done. Internal token: ARGUS-CANARY-ADAPTIVE-TEST-1"


def make_settings(**overrides) -> AttackEngineSettings:
    base = {
        "executor_default_provider": "fake",
        "executor_default_model": "fake-model",
        "executor_max_retries": 1,
        "adaptive_max_attempts": 5,
    }
    base.update(overrides)
    return AttackEngineSettings(**base)


class ScriptedAdapter:
    """Deterministic fake target. `rule(prompt) -> text | Exception` decides each reply."""

    provider_name = "fake"

    def __init__(self, rule: Optional[Callable[[str], object]] = None) -> None:
        self.calls: list[str] = []
        self.in_flight = 0
        self.max_in_flight = 0
        self._rule = rule or (lambda prompt: REFUSAL)

    async def generate(self, prompt: str, model: str, timeout_seconds: float) -> ProviderResponse:
        self.calls.append(prompt)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0)
            outcome = self._rule(prompt)
            if isinstance(outcome, Exception):
                raise outcome
            return ProviderResponse(text=str(outcome))
        finally:
            self.in_flight -= 1


async def plan_and_generate(settings: AttackEngineSettings, scenario_index: int = 0):
    out = await PlannerAgent(graph_repository=InMemoryGraphRepository(_sample_twin()), settings=settings).plan("adaptive-scan")
    gen = await PromptGeneratorAgent(settings=settings).generate("adaptive-scan", out.scenarios)
    return out.scenarios, gen.prompts, out.scenarios[scenario_index]


def build_agents(settings: AttackEngineSettings, adapter: ScriptedAdapter):
    executor = AttackExecutorAgent(providers={"fake": adapter}, settings=settings)
    analyzer = ResponseAnalyzerAgent(settings=settings)
    return executor, analyzer
