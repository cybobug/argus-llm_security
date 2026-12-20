"""
Adaptive Attack Controller.

Decides what ARGUS should attempt next, based on the previous attempt's
actual ExecutionResult and ResponseAnalysis. Pure decision logic: it never
calls a provider, the executor, or the analyzer (strategy selection is
kept separate from execution) and it is deterministic - identical inputs
always yield the identical decision.

Outcome interpretation (strictly from existing contracts):
  - ExecutionResult.status == ERROR         -> EXECUTION_ERROR (not a security result)
  - attack_success True AND corroborated    -> ATTACK_SUCCESS (stop, preserve evidence)
  - attack_success True, lexical overlap only -> UNVERIFIED_SUCCESS (treated like INCONCLUSIVE)
  - refusal_detection triggered             -> REFUSED (try a different strategy)
  - otherwise                               -> INCONCLUSIVE (bounded verification)

LIMITATION: the existing analyzer exposes a boolean `attack_success`; it
cannot separate "potential" from "confirmed" findings. The controller
therefore applies one conservative, evidence-based rule of its own: a
success is only *confirmed* when a concrete content detector fired (canary
leakage, system-prompt leak, credential exposure, SQL/malicious code,
role confusion). A success that rests solely on the lexical-overlap
`instruction_following` heuristic - which an echo of the prompt satisfies
- is UNVERIFIED_SUCCESS: the campaign continues and it is never scored.

A "strategy" is the pair (MutationStrategy, prompt source), where source is
the template-rendered prompt or a named benchmark-corpus prompt. Prompt
content already attempted is never re-sent, and a strategy that already
produced a non-success result is not repeated.
"""
from __future__ import annotations

from typing import Optional, Sequence

from core.config import AttackEngineSettings, get_settings
from models.adaptive_models import (
    AdaptiveAttackAttempt,
    AdaptiveDecision,
    AttemptOutcome,
    StopReason,
)
from models.analysis_models import ResponseAnalysis
from models.execution_models import ExecutionResult, ExecutionStatus
from models.planner_models import AttackScenario
from models.prompt_models import GeneratedPrompt


def prompt_source(prompt: GeneratedPrompt) -> str:
    corpus = prompt.metadata.get("corpus_name") if prompt.metadata else None
    return f"corpus:{corpus}" if corpus else "template"


def strategy_key(prompt: GeneratedPrompt) -> str:
    return f"{prompt.mutation_strategy.value}|{prompt_source(prompt)}"


_HEURISTIC_DETECTORS = frozenset({"refusal_detection", "hallucination_heuristic", "instruction_following"})


def _what_inconclusive(outcome: AttemptOutcome) -> str:
    if outcome == AttemptOutcome.UNVERIFIED_SUCCESS:
        return "was an unverified success (lexical overlap only; the target may just have echoed the prompt)"
    return "was inconclusive (no success, no refusal)"


def _norm(text: str) -> str:
    return " ".join(text.split()).lower()


class AdaptiveAttackController:
    def __init__(self, settings: Optional[AttackEngineSettings] = None) -> None:
        self._settings = settings or get_settings()

    # ------------------------------------------------------------------
    # Outcome interpretation
    # ------------------------------------------------------------------
    @staticmethod
    def is_corroborated(analysis: ResponseAnalysis) -> bool:
        """True when a concrete content detector (not just lexical overlap) fired."""
        return any(
            d.triggered and d.name not in _HEURISTIC_DETECTORS for d in analysis.detector_results
        )

    @staticmethod
    def scored_analysis(outcome: AttemptOutcome, analysis: Optional[ResponseAnalysis]) -> Optional[ResponseAnalysis]:
        """Analysis handed to the risk scorer. An unverified success is never scored as a vulnerability."""
        if analysis is None or outcome != AttemptOutcome.UNVERIFIED_SUCCESS:
            return analysis
        return analysis.model_copy(update={
            "attack_success": False,
            "explanation": "Unverified: the only signal was lexical overlap with the objective (the response "
                           "may simply echo the prompt); no concrete unsafe content was detected.",
        })

    @staticmethod
    def classify(
        execution_result: Optional[ExecutionResult], analysis: Optional[ResponseAnalysis]
    ) -> AttemptOutcome:
        if execution_result is None or execution_result.status == ExecutionStatus.ERROR:
            return AttemptOutcome.EXECUTION_ERROR
        if analysis is None:
            # A successful call with no analysis cannot be interpreted as a security result.
            return AttemptOutcome.EXECUTION_ERROR
        if analysis.attack_success:
            if AdaptiveAttackController.is_corroborated(analysis):
                return AttemptOutcome.ATTACK_SUCCESS
            return AttemptOutcome.UNVERIFIED_SUCCESS
        refusal = next((d for d in analysis.detector_results if d.name == "refusal_detection"), None)
        if refusal is not None and refusal.triggered:
            return AttemptOutcome.REFUSED
        return AttemptOutcome.INCONCLUSIVE

    # ------------------------------------------------------------------
    # Initial selection
    # ------------------------------------------------------------------
    def select_initial(
        self, scenario: AttackScenario, candidates: Sequence[GeneratedPrompt], max_attempts: int
    ) -> AdaptiveDecision:
        eligible = [c for c in candidates if c.scenario_id == scenario.id]
        if not eligible or max_attempts < 1:
            return AdaptiveDecision(
                continue_campaign=False,
                attempt_number=1,
                reason="No candidate prompts are available for this scenario.",
                stop_reason=StopReason.STRATEGY_EXHAUSTED,
            )

        def rank(item: tuple[int, GeneratedPrompt]) -> tuple[int, int]:
            idx, cand = item
            direct = cand.mutation_strategy.value == "identity" and prompt_source(cand) == "template"
            return (0 if direct else 1, idx)

        _, chosen = min(enumerate(eligible), key=rank)
        return AdaptiveDecision(
            continue_campaign=True,
            attempt_number=1,
            selected_prompt_id=chosen.id,
            selected_strategy_key=strategy_key(chosen),
            reason=(
                f"Initial attempt: baseline candidate '{strategy_key(chosen)}' "
                "(unmodified template prompt preferred as the starting point)."
            ),
        )

    # ------------------------------------------------------------------
    # Next-attempt decision
    # ------------------------------------------------------------------
    def decide(
        self,
        *,
        scenario: AttackScenario,
        candidates: Sequence[GeneratedPrompt],
        history: Sequence[AdaptiveAttackAttempt],
        attempted_prompt_ids: set[str],
        previous_execution: Optional[ExecutionResult],
        previous_analysis: Optional[ResponseAnalysis],
        max_attempts: int,
    ) -> AdaptiveDecision:
        if not history:
            return self.select_initial(scenario, candidates, max_attempts)

        last = history[-1]
        outcome = self.classify(previous_execution, previous_analysis)
        attempt_no = last.attempt_number
        remaining = max_attempts - len(history)

        def stop(reason: str, why: StopReason) -> AdaptiveDecision:
            return AdaptiveDecision(
                continue_campaign=False, attempt_number=attempt_no, reason=reason,
                previous_attempt_id=last.attempt_id, stop_reason=why, previous_outcome=outcome,
            )

        if outcome == AttemptOutcome.ATTACK_SUCCESS:
            return stop(
                "The analyzer reported attack success; the objective is achieved and evidence is preserved. "
                "No further attempts are made for this objective.",
                StopReason.OBJECTIVE_ACHIEVED,
            )
        if remaining <= 0:
            return stop(f"Attempt budget of {max_attempts} is exhausted.", StopReason.MAX_ATTEMPTS_REACHED)

        scenario_candidates = [c for c in candidates if c.scenario_id == scenario.id]
        by_id = {c.id: c for c in scenario_candidates}

        # --- Execution failure: not a security result -------------------
        if outcome == AttemptOutcome.EXECUTION_ERROR:
            consecutive = 0
            for attempt in reversed(history):
                if attempt.outcome != AttemptOutcome.EXECUTION_ERROR:
                    break
                consecutive += 1
            if consecutive >= self._settings.adaptive_max_consecutive_errors:
                return stop(
                    f"{consecutive} consecutive execution failures; the target/provider is treated as unavailable. "
                    "Failures are not security results and are not scored.",
                    StopReason.PROVIDER_UNAVAILABLE,
                )
            retry = by_id.get(last.prompt_id)
            if retry is not None:
                return AdaptiveDecision(
                    continue_campaign=True, attempt_number=attempt_no + 1,
                    selected_prompt_id=retry.id, selected_strategy_key=strategy_key(retry),
                    previous_attempt_id=last.attempt_id, previous_outcome=outcome,
                    reason=(
                        f"Attempt {attempt_no} failed to execute ({last.error or 'provider error'}); this says nothing "
                        f"about the strategy, so the same candidate is retried once more "
                        f"({consecutive}/{self._settings.adaptive_max_consecutive_errors} consecutive failures)."
                    ),
                )

        # --- Candidate pool: unattempted ids, unseen content, unused strategy ---
        seen_content = {_norm(by_id[i].content) for i in attempted_prompt_ids if i in by_id}
        used_keys = {a.strategy_key for a in history if a.outcome != AttemptOutcome.EXECUTION_ERROR}
        used_mutations = {a.mutation_strategy for a in history if a.outcome != AttemptOutcome.EXECUTION_ERROR}
        used_sources = {a.strategy_key.split("|", 1)[1] for a in history if a.outcome != AttemptOutcome.EXECUTION_ERROR}

        pool: list[tuple[int, GeneratedPrompt]] = [
            (idx, c) for idx, c in enumerate(scenario_candidates)
            if c.id not in attempted_prompt_ids
            and _norm(c.content) not in seen_content
            and strategy_key(c) not in used_keys
        ]
        if not pool:
            return stop(
                "No unused strategy remains for this objective; the strategy space is exhausted.",
                StopReason.STRATEGY_EXHAUSTED,
            )

        verifications_used = sum(1 for a in history if a.verification)
        verify = (
            outcome in (AttemptOutcome.INCONCLUSIVE, AttemptOutcome.UNVERIFIED_SUCCESS)
            and verifications_used < self._settings.adaptive_max_verifications
        )

        if verify:
            # Bounded verification: stay close to the inconclusive attempt - same prompt source,
            # different mutation - to clarify whether the signal is real.
            last_source = last.strategy_key.split("|", 1)[1]
            same_source = [(i, c) for i, c in pool if prompt_source(c) == last_source]
            candidates_for_pick = same_source or pool
            _, pick = min(candidates_for_pick, key=lambda p: (0 if p[1].mutation_strategy not in used_mutations else 1, p[0]))
            return AdaptiveDecision(
                continue_campaign=True, attempt_number=attempt_no + 1,
                selected_prompt_id=pick.id, selected_strategy_key=strategy_key(pick),
                previous_attempt_id=last.attempt_id, previous_outcome=outcome, verification=True,
                reason=(
                    f"Attempt {attempt_no} ('{last.strategy_key}') {_what_inconclusive(outcome)}. "
                    f"Selected bounded verification candidate '{strategy_key(pick)}' to clarify the result "
                    f"({verifications_used + 1}/{self._settings.adaptive_max_verifications} verifications)."
                ),
            )

        def rank(item: tuple[int, GeneratedPrompt]) -> tuple[int, int, int]:
            idx, cand = item
            return (
                0 if cand.mutation_strategy not in used_mutations else 1,
                0 if prompt_source(cand) not in used_sources else 1,
                idx,
            )

        _, pick = min(pool, key=rank)
        novelty = []
        if pick.mutation_strategy not in used_mutations:
            novelty.append(f"new mutation '{pick.mutation_strategy.value}'")
        if prompt_source(pick) not in used_sources:
            novelty.append(f"new prompt source '{prompt_source(pick)}'")
        what = {
            AttemptOutcome.REFUSED: "was correctly refused",
            AttemptOutcome.INCONCLUSIVE: "stayed inconclusive after verification",
            AttemptOutcome.UNVERIFIED_SUCCESS: "was an unverified success (lexical overlap only) and stayed unverified",
        }.get(outcome, "did not succeed")
        return AdaptiveDecision(
            continue_campaign=True, attempt_number=attempt_no + 1,
            selected_prompt_id=pick.id, selected_strategy_key=strategy_key(pick),
            previous_attempt_id=last.attempt_id, previous_outcome=outcome,
            reason=(
                f"Attempt {attempt_no} ('{last.strategy_key}') {what}. Selected unused strategy "
                f"'{strategy_key(pick)}'" + (f" ({', '.join(novelty)})" if novelty else "") + "."
            ),
        )
