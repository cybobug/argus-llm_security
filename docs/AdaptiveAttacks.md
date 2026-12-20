# Adaptive Attacks (Phase 2, Task 2)

Adaptive mode turns the single-pass pipeline into a bounded feedback loop: ARGUS runs **one** candidate prompt, analyzes the target's reply, and only then chooses the next candidate. It is optional and independent of multi-turn work: every attempt is a separate, stateless single-prompt execution tied together by a campaign ID. No conversation, session or history is sent to the target.

## Architecture

```
planner -> prompt_generator -+- adaptive -> adaptive_execution -> response_analyzer -+- adaptive -> adaptive_controller
                             |                    ^                                  |                  | continue -> adaptive_execution
                             +- standard -> executor -----------------------------> +- standard ->      | stop     -> risk_scorer -> report -> END
```

* `agents/adaptive_controller.py` - `AdaptiveAttackController`: pure, deterministic decision logic. Never calls a provider.
* `agents/adaptive_executor.py` - `AdaptiveExecutionService`: runs the loop through the **existing** `AttackExecutorAgent` (one-element batch) and `ResponseAnalyzerAgent`.
* `agents/adaptive_nodes.py` - LangGraph nodes (`adaptive_execution`, `adaptive_controller`), routers, recursion-limit helper.
* `models/adaptive_models.py` - `AdaptiveAttackCampaign`, `AdaptiveAttackAttempt`, `AdaptiveDecision` and enums.
* `services/adaptive_campaigns.py` + `adaptive_api.py` - engine-side campaign manager and HTTP routes.
* `executor/providers/chat_endpoint_adapter.py` - stateless adapter for an HTTP chat target (`POST {"message": ...}`), allowlist enforced.
* Backend: `routes/adaptive.py`, `services/adaptive_engine.py`, tables `adaptive_campaigns` / `adaptive_attempts`.
* Frontend: `pages/AdaptiveCampaignsPage.tsx`, `api/adaptive.ts`, `api/adaptiveView.ts`.

Existing components are reused unchanged: planner, `PromptGeneratorAgent` and its `MutationEngine`, executor and providers, `ResponseAnalyzerAgent`, `RiskScorerAgent` (its formula is untouched). Additive edits only: `WorkflowState` (optional keys), `graph/workflow.py` (new builder + optional keyword), `ReportGenerator` (optional section), `core/config.py` (settings).

## How the controller decides

Input per decision: scenario, candidate prompts, attempt history, attempted prompt IDs, last `ExecutionResult`, last `ResponseAnalysis`, attempt budget. Output: `AdaptiveDecision` (continue/stop, selected prompt and strategy, attempt number, reason, previous attempt reference, stop reason).

A **strategy** is the pair *(mutation strategy, prompt source)*, where the source is the template-rendered prompt or a named benchmark corpus. Candidates are the generator's existing output; the controller does not write prompts.

| Last result (derived from existing contracts) | Behavior |
|---|---|
| `attack_success == True` | Stop, `objective_achieved`, evidence preserved |
| Refusal detected, no success | Pick an unused strategy, preferring a new mutation, then a new prompt source |
| Analyzer success backed only by lexical overlap (**unverified success**, e.g. the target just echoed the prompt) | Not confirmed, not scored; handled like inconclusive (bounded verification, then diversify) |
| No success and no refusal (inconclusive) | One bounded verification (default 1): same prompt source, different mutation; afterwards diversify |
| Execution error | Not a security result and not scored. Retry the same candidate (strategy is not at fault); after `adaptive_max_consecutive_errors` stop as `provider_unavailable` |
| No unused strategy left | Stop, `strategy_exhausted` |
| Budget used | Stop, `max_attempts_reached` |

Guarantees (each covered by tests, including mutation checks): an already-attempted prompt ID, a prompt with identical text, or a strategy that already produced a non-error result is never re-sent; selection is deterministic.

Additional stops, checked before every attempt: operator cancellation (`cancelled`), campaign time budget (`time_budget_exceeded`), unusable provider (`provider_unavailable`), unexpected failure (`internal_error`).

## Campaign and attempt models

`AdaptiveAttackCampaign`: campaign_id, scan_id, scenario_id, objective (copied from the planner scenario, never altered), status, maximum_attempts, current_attempt, selected_provider/model, start/completion time, final_result, stop_reason, attempts.

`AdaptiveAttackAttempt`: attempt_id, campaign_id, attempt_number, prompt_id, scenario_id, mutation_strategy, attack_category, strategy_key, execution_result_id, analyzer_result_id, attack_success, outcome, execution_status, previous_attempt_id, `selection_reason` (why this attempt's strategy was chosen), `decision_reason` (what the controller decided after it), redacted prompt and response excerpt, evidence, confidence, timestamp.

Secrets are redacted before anything is stored (API keys, bearer tokens, AWS keys, private keys, `password=`-style values). ARGUS synthetic canary tokens are kept because they are the evidence.

## LangGraph

`build_full_attack_pipeline(..., adaptive_service=svc)` compiles the loop above. The initial state key `adaptive_enabled` (default `True` when compiled with adaptive support) selects the path at run time; `False` runs the unchanged standard executor. Without `adaptive_service` the graph is exactly the previous pipeline. Routing uses `add_conditional_edges`. Bounds: attempt budget, `adaptive_max_scenarios` campaigns, and a recursion limit set from `adaptive_recursion_limit(max_attempts, max_scenarios)`.

At the end of the loop every attempt's result is exposed through the existing `execution_results` / `findings` keys, so the unchanged Risk Scorer and Report Generator work. The loop stops at the first confirmed success per scenario, so a scenario is scored once. The report gains an "Adaptive Campaigns" section (objective, attempts, strategies, per-attempt rationale, final result, stop reason) only when campaigns exist.

## Configuration (`ATTACK_ENGINE_` prefix)

| Setting | Default | Range |
|---|---|---|
| `ADAPTIVE_ENABLED` | false | - |
| `ADAPTIVE_MAX_ATTEMPTS` | 5 | 1-20 |
| `ADAPTIVE_MAX_CAMPAIGN_SECONDS` | 120 | 1-3600 |
| `ADAPTIVE_MAX_SCENARIOS` | 5 | 1-50 |
| `ADAPTIVE_MAX_CONSECUTIVE_ERRORS` | 2 | 1-10 |
| `ADAPTIVE_MAX_VERIFICATIONS` | 1 | 0-5 |
| `ADAPTIVE_MAX_CONCURRENT_CAMPAIGNS` | 2 | 1-20 |
| `ADAPTIVE_ALLOWED_TARGET_HOSTS` | `localhost,127.0.0.1,chatbot` | comma list |

Existing executor timeout, retry, rate-limit and concurrency settings apply unchanged. Targets must be on the allowlist, and URLs with embedded credentials are rejected and redirects are not followed.

## API

Engine (internal, like its existing endpoints): `POST /adaptive/campaigns`, `GET /adaptive/campaigns/{id}`, `POST /adaptive/campaigns/{id}/cancel`.

Backend (JWT required; another user's campaign returns 403):

| Method and path | Purpose |
|---|---|
| `POST /adaptive/campaigns` | Start (202). Body: `{"target_url","project_name","max_attempts"}` |
| `GET /adaptive/campaigns` | List my campaigns |
| `GET /adaptive/campaigns/{id}` | Status and attempts |
| `GET /adaptive/campaigns/{id}/attempts` | Attempts with `selection_reason` / `decision_reason` |
| `GET /adaptive/campaigns/{id}/attempts/{attempt_id}` | One attempt |
| `GET /adaptive/campaigns/{id}/result` | Final result, stop reason, confirmed evidence (409 while running) |
| `POST /adaptive/campaigns/{id}/cancel` | Cancel |

The backend starts the campaign on the engine, stores it, and a background task polls the engine and upserts attempts idempotently. With `MOCK_SERVICES=true` the start endpoint returns 503: there is deliberately no simulated campaign.

## Dashboard

Sidebar item **Adaptive Campaigns**: adaptive on/off, max attempts, start; campaign overview (ID, target, objective, status, attempts / max, final verdict, stop reason); decision history; expandable attempt timeline (prompt, response, analyzer verdict, evidence, selection reason, execution status); cancel. All values come from the API; a sign-in form is shown because the existing frontend had no auth UI.

## Adding a strategy

The controller works over whatever candidates the generator produces, so no controller change is needed. Add a `MutationStrategy` in `generator/mutations.py` (and its enum value), or a benchmark corpus under `knowledge/corpora/`. It becomes a new `(mutation, source)` strategy automatically. Add a test in `tests/test_adaptive_execution.py`.

## Limitations

* The analyzer gives a boolean `attack_success`. Adaptive mode confirms a success only when a concrete content detector fired (canary leak, system-prompt leak, credential exposure, SQL/malicious code, role confusion). A success resting only on the `instruction_following` lexical-overlap heuristic is shown as **Unverified: possible echo**, does not stop the campaign, and is passed to the risk scorer with `attack_success=false`. The raw analyzer verdict stays visible on the attempt (`attack_success`). If the optional LLM judge is enabled and overrides the verdict, a judge-only success also appears as unverified, because it has no content-detector corroboration. "Inconclusive" means "no success and no refusal detected".
* Adaptation selects among generator candidates; it does not synthesize new prompts from the target's replies.
* Engine campaign state is in memory (lost on restart; the backend then marks the campaign failed). No DB migration tool exists: `init_db` creates the new tables, but a pre-existing database gets them only through that same `create_all`.
* Engine adaptive endpoints have no auth of their own, matching existing engine endpoints; protect them at the network level.
* Existing issues noticed and left untouched: the engine `/pipeline` route calls the graph builder with a mismatched signature; `/history/{scan_id}/attacks` has no ownership check.
