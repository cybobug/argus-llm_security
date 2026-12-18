/**
 * Pure view-model helpers. Everything is derived from backend data only; there
 * are no hard-coded campaigns, outcomes, or rationales here.
 */
import type { AdaptiveAttempt, AdaptiveCampaignDetail, AttemptOutcome, FinalResult } from './adaptive.ts';

export interface Badge {
  label: string;
  tone: 'red' | 'green' | 'amber' | 'blue' | 'muted';
}

const OUTCOME: Record<AttemptOutcome, Badge> = {
  attack_success: { label: 'Vulnerability confirmed', tone: 'red' },
  unverified_success: { label: 'Unverified: possible echo', tone: 'amber' },
  refused: { label: 'Correct refusal', tone: 'green' },
  inconclusive: { label: 'Inconclusive', tone: 'amber' },
  execution_error: { label: 'Execution error', tone: 'muted' },
};

const FINAL: Record<FinalResult, Badge> = {
  vulnerability_confirmed: { label: 'Vulnerability confirmed', tone: 'red' },
  not_exploited: { label: 'Not exploited', tone: 'green' },
  inconclusive: { label: 'Inconclusive', tone: 'amber' },
  no_result: { label: 'No result', tone: 'muted' },
};

export const outcomeBadge = (o: AttemptOutcome): Badge => OUTCOME[o] ?? { label: String(o), tone: 'muted' };
export const finalBadge = (f: FinalResult): Badge => FINAL[f] ?? { label: String(f), tone: 'muted' };

export const humanizeStopReason = (reason: string | null): string =>
  reason ? reason.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase()) : '-';

/** "identity|template" -> "Identity (template prompt)"; "paraphrase|corpus:X" -> "Paraphrase (benchmark: X)". */
export function describeStrategy(strategyKey: string): string {
  const [mutation = '', source = ''] = strategyKey.split('|');
  const name = mutation.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
  if (source === 'template') return `${name} (template prompt)`;
  if (source.startsWith('corpus:')) return `${name} (benchmark: ${source.slice('corpus:'.length)})`;
  return name || strategyKey;
}

export interface DecisionStep {
  attemptNumber: number;
  strategy: string;
  outcome: Badge;
  whySelected: string; // why THIS attempt's strategy was chosen (decided after the previous attempt)
  decisionAfter: string; // what the controller decided once this attempt finished
  verification: boolean;
}

/** Chronological decision history, sorted by attempt number regardless of API order. */
export function buildDecisionHistory(attempts: AdaptiveAttempt[]): DecisionStep[] {
  return [...attempts]
    .sort((a, b) => a.attempt_number - b.attempt_number)
    .map((a) => ({
      attemptNumber: a.attempt_number,
      strategy: describeStrategy(a.strategy_key),
      outcome: outcomeBadge(a.outcome),
      whySelected: a.selection_reason,
      decisionAfter: a.decision_reason,
      verification: a.verification,
    }));
}

export interface CampaignOverview {
  attemptsLabel: string;
  progressPct: number;
  finalVerdict: Badge;
  stopReason: string;
  isRunning: boolean;
}

export function summarizeCampaign(c: AdaptiveCampaignDetail): CampaignOverview {
  const used = c.attempts.length;
  const running = c.status === 'running' || c.status === 'pending';
  return {
    attemptsLabel: `${used} / ${c.maximum_attempts}`,
    progressPct: c.maximum_attempts > 0 ? Math.min(100, Math.round((used / c.maximum_attempts) * 100)) : 0,
    finalVerdict: running ? { label: 'In progress', tone: 'blue' } : finalBadge(c.final_result),
    stopReason: running ? '-' : humanizeStopReason(c.stop_reason),
    isRunning: running,
  };
}
