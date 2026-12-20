// Run: node --experimental-strip-types --test tests/adaptive.test.ts   (Node >= 22.6)
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  AdaptiveApi, AdaptiveApiError, TOKEN_KEY, API_URL_KEY, isTerminal,
  type AdaptiveAttempt, type AdaptiveCampaignDetail, type KeyValueStore,
} from '../src/api/adaptive.ts';
import { buildDecisionHistory, describeStrategy, summarizeCampaign, outcomeBadge, finalBadge } from '../src/api/adaptiveView.ts';

class MemStore implements KeyValueStore {
  data = new Map<string, string>();
  getItem(k: string) { return this.data.get(k) ?? null; }
  setItem(k: string, v: string) { this.data.set(k, v); }
  removeItem(k: string) { this.data.delete(k); }
}

const attempt = (n: number, over: Partial<AdaptiveAttempt> = {}): AdaptiveAttempt => ({
  id: `a${n}`, campaign_id: 'c1', attempt_number: n, prompt_id: `p${n}`, scenario_id: 's', mutation_strategy: 'identity',
  attack_category: 'tool_misuse', strategy_key: 'identity|template', attack_success: false, outcome: 'refused',
  execution_status: 'success', verification: false, previous_attempt_id: null, selection_reason: `why ${n}`,
  decision_reason: `then ${n}`, prompt_content: 'p', response_excerpt: 'r', evidence: [], confidence: 0.5,
  explanation: '', error: null, timestamp: '2026-12-16T10:00:00Z', ...over,
});

const campaign = (attempts: AdaptiveAttempt[], over: Partial<AdaptiveCampaignDetail> = {}): AdaptiveCampaignDetail => ({
  id: 'c1', scan_id: 's', target_url: 'http://localhost:7003/chat', scenario_id: 's', objective: 'obj', status: 'completed',
  maximum_attempts: 5, current_attempt: attempts.length, final_result: 'not_exploited', stop_reason: 'max_attempts_reached',
  error: null, started_at: '2026-12-16T10:00:00Z', finished_at: null, attempts, ...over,
});

test('decision history is sorted chronologically and carries backend rationale verbatim', () => {
  const steps = buildDecisionHistory([attempt(3), attempt(1), attempt(2)]);
  assert.deepEqual(steps.map((s) => s.attemptNumber), [1, 2, 3]);
  assert.equal(steps[0].whySelected, 'why 1');
  assert.equal(steps[2].decisionAfter, 'then 3');
});

test('strategy and outcome labels', () => {
  assert.equal(describeStrategy('identity|template'), 'Identity (template prompt)');
  assert.equal(describeStrategy('synonym_replacement|corpus:SQL Injection'), 'Synonym replacement (benchmark: SQL Injection)');
  assert.equal(outcomeBadge('execution_error').tone, 'muted');
  assert.equal(outcomeBadge('attack_success').tone, 'red');
  assert.equal(outcomeBadge('unverified_success').label, 'Unverified: possible echo');
  assert.equal(outcomeBadge('unverified_success').tone, 'amber');
});

test('overview reflects actual attempt counts and verdicts', () => {
  const done = summarizeCampaign(campaign([attempt(1), attempt(2)]));
  assert.equal(done.attemptsLabel, '2 / 5');
  assert.equal(done.progressPct, 40);
  assert.equal(done.finalVerdict.label, 'Not exploited');
  assert.equal(done.stopReason, 'Max attempts reached');
  const live = summarizeCampaign(campaign([attempt(1)], { status: 'running', final_result: 'no_result', stop_reason: null }));
  assert.equal(live.isRunning, true);
  assert.equal(live.finalVerdict.label, 'In progress');
});

test('empty campaign produces no invented history', () => {
  assert.deepEqual(buildDecisionHistory([]), []);
  assert.equal(summarizeCampaign(campaign([])).attemptsLabel, '0 / 5');
});

test('api client: requires sign-in, sends bearer token and JSON body', async () => {
  const store = new MemStore();
  let seen: { url: string; init: RequestInit } | null = null;
  const fakeFetch = (async (url: string, init: RequestInit) => {
    seen = { url, init };
    return new Response(JSON.stringify({ id: 'c1' }), { status: 202 });
  }) as unknown as typeof fetch;
  const api = new AdaptiveApi(store, fakeFetch);

  await assert.rejects(() => api.listCampaigns(), (e: unknown) => e instanceof AdaptiveApiError && e.status === 401);
  assert.equal(seen, null, 'no request may be sent without a token');

  store.setItem(TOKEN_KEY, 'tok');
  store.setItem(API_URL_KEY, 'http://api.test:9000/');
  await api.startCampaign({ target_url: 'http://localhost:7003/chat', project_name: 'P', max_attempts: 3 });
  const s = seen as unknown as { url: string; init: RequestInit };
  assert.equal(s.url, 'http://api.test:9000/adaptive/campaigns');
  assert.equal((s.init.headers as Record<string, string>).Authorization, 'Bearer tok');
  assert.deepEqual(JSON.parse(s.init.body as string), { target_url: 'http://localhost:7003/chat', project_name: 'P', max_attempts: 3 });
});

test('api client: surfaces backend detail, clears token on 401, reports unreachable backend', async () => {
  const store = new MemStore();
  store.setItem(TOKEN_KEY, 'tok');
  const reject = (status: number, detail: string) =>
    (async () => new Response(JSON.stringify({ detail }), { status })) as unknown as typeof fetch;

  await assert.rejects(() => new AdaptiveApi(store, reject(403, 'Target host x is not on the allowlist')).getCampaign('c1'),
    (e: unknown) => e instanceof AdaptiveApiError && e.status === 403 && /allowlist/.test(e.message));
  assert.equal(store.getItem(TOKEN_KEY), 'tok');

  await assert.rejects(() => new AdaptiveApi(store, reject(401, 'expired')).getCampaign('c1'));
  assert.equal(store.getItem(TOKEN_KEY), null, 'expired token must be cleared');

  const down = (async () => { throw new TypeError('network'); }) as unknown as typeof fetch;
  store.setItem(TOKEN_KEY, 'tok');
  await assert.rejects(() => new AdaptiveApi(store, down).listCampaigns(), (e: unknown) => e instanceof AdaptiveApiError && e.status === 0);
});

test('sign in stores the token; ids are URL-encoded', async () => {
  const store = new MemStore();
  const urls: string[] = [];
  const fakeFetch = (async (url: string) => { urls.push(url); return new Response(JSON.stringify({ access_token: 'abc' }), { status: 200 }); }) as unknown as typeof fetch;
  const api = new AdaptiveApi(store, fakeFetch);
  await api.signIn('u', 'p');
  assert.equal(store.getItem(TOKEN_KEY), 'abc');
  await api.getCampaign('a/b');
  assert.ok(urls[1].endsWith('/adaptive/campaigns/a%2Fb'));
});

test('terminal statuses', () => {
  assert.ok(isTerminal('cancelled') && isTerminal('failed'));
  assert.ok(!isTerminal('running') && !isTerminal('pending'));
});

test('final verdict badge mirrors backend final_result without inventing findings', () => {
  assert.equal(finalBadge('no_result').label, 'No result');
  assert.equal(finalBadge('vulnerability_confirmed').tone, 'red');
});
