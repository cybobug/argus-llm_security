/**
 * Typed client for the backend's /adaptive/* endpoints.
 * Pure TypeScript (no React) so it can be unit-tested in isolation.
 * Every value shown in the UI comes from these responses - nothing is simulated.
 */

export type CampaignStatus = 'pending' | 'running' | 'completed' | 'interrupted' | 'cancelled' | 'failed';
export type AttemptOutcome = 'attack_success' | 'unverified_success' | 'refused' | 'inconclusive' | 'execution_error';
export type FinalResult = 'vulnerability_confirmed' | 'not_exploited' | 'inconclusive' | 'no_result';

export interface AdaptiveAttempt {
  id: string;
  campaign_id: string;
  attempt_number: number;
  prompt_id: string;
  scenario_id: string;
  mutation_strategy: string;
  attack_category: string;
  strategy_key: string;
  attack_success: boolean | null;
  outcome: AttemptOutcome;
  execution_status: 'success' | 'error';
  verification: boolean;
  previous_attempt_id: string | null;
  selection_reason: string;
  decision_reason: string;
  prompt_content: string;
  response_excerpt: string;
  evidence: string[];
  confidence: number | null;
  explanation: string;
  error: string | null;
  timestamp: string;
}

export interface AdaptiveCampaign {
  id: string;
  scan_id: string;
  target_url: string;
  scenario_id: string;
  objective: string;
  status: CampaignStatus;
  maximum_attempts: number;
  current_attempt: number;
  final_result: FinalResult;
  stop_reason: string | null;
  error: string | null;
  started_at: string;
  finished_at: string | null;
}

export interface AdaptiveCampaignDetail extends AdaptiveCampaign {
  attempts: AdaptiveAttempt[];
}

export interface StartCampaignInput {
  target_url: string;
  project_name: string;
  max_attempts: number;
}

export class AdaptiveApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = 'AdaptiveApiError';
    this.status = status;
  }
}

export interface KeyValueStore {
  getItem(key: string): string | null;
  setItem(key: string, value: string): void;
  removeItem(key: string): void;
}

export const TOKEN_KEY = 'argus-token';
export const API_URL_KEY = 'argus-api-url';
export const DEFAULT_API_URL = 'http://localhost:8000';
export const TERMINAL_STATUSES: CampaignStatus[] = ['completed', 'interrupted', 'cancelled', 'failed'];

export const isTerminal = (status: CampaignStatus): boolean => TERMINAL_STATUSES.includes(status);

function safeStore(): KeyValueStore | null {
  try {
    return typeof localStorage !== 'undefined' ? localStorage : null;
  } catch {
    return null;
  }
}

export class AdaptiveApi {
  private store: KeyValueStore | null;
  private fetchImpl: typeof fetch;

  constructor(
    store: KeyValueStore | null = safeStore(),
    fetchImpl: typeof fetch = (...args) => fetch(...args),
  ) {
    this.store = store;
    this.fetchImpl = fetchImpl;
  }

  get baseUrl(): string {
    return (this.store?.getItem(API_URL_KEY) || DEFAULT_API_URL).replace(/\/+$/, '');
  }

  get token(): string | null {
    return this.store?.getItem(TOKEN_KEY) ?? null;
  }

  signOut(): void {
    this.store?.removeItem(TOKEN_KEY);
  }

  private async request<T>(method: string, path: string, body?: unknown, auth = true): Promise<T> {
    const headers: Record<string, string> = { 'Content-Type': 'application/json' };
    if (auth) {
      const token = this.token;
      if (!token) throw new AdaptiveApiError(401, 'Not signed in');
      headers.Authorization = `Bearer ${token}`;
    }
    let response: Response;
    try {
      response = await this.fetchImpl(`${this.baseUrl}${path}`, {
        method,
        headers,
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch {
      throw new AdaptiveApiError(0, `Cannot reach the ARGUS backend at ${this.baseUrl}`);
    }
    if (!response.ok) {
      let detail = response.statusText;
      try {
        const data = await response.json();
        detail = typeof data?.detail === 'string' ? data.detail : JSON.stringify(data?.detail ?? data);
      } catch {
        /* keep statusText */
      }
      if (response.status === 401) this.signOut();
      throw new AdaptiveApiError(response.status, detail || `HTTP ${response.status}`);
    }
    return (await response.json()) as T;
  }

  async signIn(username: string, password: string): Promise<void> {
    const data = await this.request<{ access_token: string }>('POST', '/auth/login', { username, password }, false);
    this.store?.setItem(TOKEN_KEY, data.access_token);
  }

  startCampaign(input: StartCampaignInput): Promise<AdaptiveCampaign> {
    return this.request('POST', '/adaptive/campaigns', input);
  }

  listCampaigns(): Promise<AdaptiveCampaign[]> {
    return this.request('GET', '/adaptive/campaigns');
  }

  getCampaign(id: string): Promise<AdaptiveCampaignDetail> {
    return this.request('GET', `/adaptive/campaigns/${encodeURIComponent(id)}`);
  }

  cancelCampaign(id: string): Promise<AdaptiveCampaign> {
    return this.request('POST', `/adaptive/campaigns/${encodeURIComponent(id)}/cancel`);
  }
}
