import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Repeat, Play, Square, RefreshCw, LogIn, ChevronDown, ChevronRight, AlertTriangle } from 'lucide-react';
import {
  AdaptiveApi,
  AdaptiveApiError,
  isTerminal,
  type AdaptiveAttempt,
  type AdaptiveCampaign,
  type AdaptiveCampaignDetail,
} from '../api/adaptive';
import { buildDecisionHistory, finalBadge, outcomeBadge, summarizeCampaign, type Badge } from '../api/adaptiveView';

const POLL_MS = 2000;

const TONE: Record<Badge['tone'], { color: string; bg: string }> = {
  red: { color: 'var(--accent-red-glow)', bg: 'var(--accent-red-bg)' },
  green: { color: 'var(--accent-green)', bg: 'var(--accent-green-bg)' },
  amber: { color: 'var(--accent-amber)', bg: 'var(--accent-amber-bg)' },
  blue: { color: 'var(--accent-blue-glow)', bg: 'var(--accent-blue-bg)' },
  muted: { color: 'var(--text-secondary)', bg: 'var(--bg-input)' },
};

const BadgeChip: React.FC<{ badge: Badge }> = ({ badge }) => (
  <span style={{
    fontSize: '0.68rem', fontWeight: 700, padding: '2px 8px', borderRadius: '4px',
    color: TONE[badge.tone].color, backgroundColor: TONE[badge.tone].bg, whiteSpace: 'nowrap',
  }}>
    {badge.label}
  </span>
);

const card: React.CSSProperties = {
  backgroundColor: 'var(--bg-card)', border: '1px solid var(--border-subtle)',
  borderRadius: 'var(--radius-md, 8px)', padding: '16px', boxShadow: 'var(--shadow-card)',
};
const input: React.CSSProperties = {
  padding: '7px 10px', borderRadius: 'var(--radius-sm)', backgroundColor: 'var(--bg-input)',
  border: '1px solid var(--border-subtle)', color: 'var(--text-primary)', fontSize: '0.8rem',
};
const button: React.CSSProperties = {
  padding: '7px 14px', borderRadius: 'var(--radius-sm)', backgroundColor: 'var(--bg-input)',
  border: '1px solid var(--border-subtle)', color: 'var(--text-primary)', fontSize: '0.78rem',
  fontWeight: 600, cursor: 'pointer', display: 'inline-flex', alignItems: 'center', gap: '6px',
};
const mono: React.CSSProperties = {
  fontFamily: 'var(--font-mono)', fontSize: '0.72rem', whiteSpace: 'pre-wrap', wordBreak: 'break-word',
  backgroundColor: 'var(--bg-darkest)', border: '1px solid var(--border-subtle)', borderRadius: '6px',
  padding: '8px 10px', margin: '4px 0 10px', color: 'var(--text-primary)',
};

const fmt = (iso: string | null) => (iso ? new Date(iso).toLocaleString() : '-');

export const AdaptiveCampaignsPage: React.FC = () => {
  const api = useMemo(() => new AdaptiveApi(), []);
  const [signedIn, setSignedIn] = useState<boolean>(!!api.token);
  const [credentials, setCredentials] = useState({ username: '', email: '', password: '' });
  const [authMode, setAuthMode] = useState<'login' | 'register'>('login');

  const [adaptiveEnabled, setAdaptiveEnabled] = useState(true);
  const [targetUrl, setTargetUrl] = useState('http://localhost:7003/chat');
  const [projectName, setProjectName] = useState('Adaptive assessment');
  const [maxAttempts, setMaxAttempts] = useState(5);

  const [campaigns, setCampaigns] = useState<AdaptiveCampaign[]>([]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [detail, setDetail] = useState<AdaptiveCampaignDetail | null>(null);
  const [expanded, setExpanded] = useState<Record<number, boolean>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const timer = useRef<number | null>(null);

  const fail = useCallback((e: unknown) => {
    if (e instanceof AdaptiveApiError) {
      if (e.status === 401) setSignedIn(false);
      setError(e.message);
    } else {
      setError('Unexpected error');
    }
  }, []);

  const refreshList = useCallback(async () => {
    try {
      setCampaigns(await api.listCampaigns());
    } catch (e) {
      fail(e);
    }
  }, [api, fail]);

  const refreshDetail = useCallback(async (id: string) => {
    try {
      setDetail(await api.getCampaign(id));
    } catch (e) {
      fail(e);
    }
  }, [api, fail]);

  useEffect(() => { if (signedIn) void refreshList(); }, [signedIn, refreshList]);

  // Poll the selected campaign until it reaches a terminal state.
  useEffect(() => {
    if (timer.current) window.clearInterval(timer.current);
    if (!selectedId || !signedIn) return;
    void refreshDetail(selectedId);
    timer.current = window.setInterval(() => {
      setDetail((current) => {
        if (current && isTerminal(current.status)) return current;
        void refreshDetail(selectedId);
        return current;
      });
    }, POLL_MS);
    return () => { if (timer.current) window.clearInterval(timer.current); };
  }, [selectedId, signedIn, refreshDetail]);

  const submitAuth = async (ev: React.FormEvent) => {
    ev.preventDefault();
    setBusy(true); setError(null);
    try {
      if (authMode === 'register') {
        const res = await fetch('http://localhost:8000/auth/register', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            username: credentials.username,
            email: credentials.email || `${credentials.username}@argus.local`,
            password: credentials.password,
          }),
        });
        if (!res.ok) {
          const body = await res.json().catch(() => ({}));
          throw new Error(body.detail || `Registration failed (${res.status})`);
        }
      }
      await api.signIn(credentials.username, credentials.password);
      setCredentials({ username: '', email: '', password: '' });
      setSignedIn(true);
    } catch (e) { fail(e); } finally { setBusy(false); }
  };

  const start = async () => {
    setBusy(true); setError(null);
    try {
      const created = await api.startCampaign({ target_url: targetUrl, project_name: projectName, max_attempts: maxAttempts });
      setSelectedId(created.id);
      setDetail(null);
      await refreshList();
    } catch (e) { fail(e); } finally { setBusy(false); }
  };

  const cancel = async () => {
    if (!detail) return;
    setBusy(true); setError(null);
    try { await api.cancelCampaign(detail.id); await refreshDetail(detail.id); await refreshList(); }
    catch (e) { fail(e); } finally { setBusy(false); }
  };

  const overview = detail ? summarizeCampaign(detail) : null;
  const history = detail ? buildDecisionHistory(detail.attempts) : [];
  const attemptsByNumber = new Map<number, AdaptiveAttempt>(
    (detail?.attempts ?? []).map((a): [number, AdaptiveAttempt] => [a.attempt_number, a]),
  );

  return (
    <div style={{ padding: '20px 24px', display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div>
        <span style={{ fontSize: '0.7rem', fontWeight: 700, color: 'var(--accent-blue-glow)' }}>● ADAPTIVE TESTING</span>
        <h2 style={{ fontSize: '1.35rem', fontWeight: 800, fontFamily: 'var(--font-heading)', color: 'var(--text-bright)', display: 'flex', alignItems: 'center', gap: '8px' }}>
          <Repeat size={20} /> Adaptive Campaigns
        </h2>
        <p style={{ fontSize: '0.82rem', color: 'var(--text-muted)' }}>
          Sequential single-prompt attempts against an authorized target. Each attempt is analyzed before the next strategy is chosen.
        </p>
      </div>

      {error && (
        <div role="alert" style={{ ...card, borderColor: 'var(--accent-red)', color: 'var(--accent-red-glow)', fontSize: '0.78rem', display: 'flex', gap: '8px', alignItems: 'center' }}>
          <AlertTriangle size={14} /> {error}
        </div>
      )}

      {!signedIn ? (
        <>
          <form onSubmit={submitAuth} style={{ ...card, display: 'flex', flexDirection: 'column', gap: '12px' }}>
            <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', flexWrap: 'wrap', gap: '8px' }}>
              <span style={{ fontSize: '0.84rem', fontWeight: 700, color: 'var(--text-bright)' }}>
                {authMode === 'login' ? 'Sign in to ARGUS backend' : 'Create an ARGUS account'}
              </span>
              <button
                type="button"
                onClick={() => { setAuthMode(authMode === 'login' ? 'register' : 'login'); setError(null); }}
                style={{ background: 'none', border: 'none', color: 'var(--accent-blue-glow)', fontSize: '0.78rem', fontWeight: 600, cursor: 'pointer' }}
              >
                {authMode === 'login' ? 'Need an account? Create one' : 'Already have an account? Sign in'}
              </button>
            </div>
            <div style={{ display: 'flex', gap: '10px', alignItems: 'center', flexWrap: 'wrap' }}>
              <input style={input} placeholder="Username" value={credentials.username} autoComplete="username" required
                onChange={(e) => setCredentials({ ...credentials, username: e.target.value })} />
              {authMode === 'register' && (
                <input style={input} placeholder="Email (optional)" type="email" value={credentials.email} autoComplete="email"
                  onChange={(e) => setCredentials({ ...credentials, email: e.target.value })} />
              )}
              <input style={input} placeholder="Password" type="password" value={credentials.password}
                autoComplete={authMode === 'login' ? 'current-password' : 'new-password'} required
                onChange={(e) => setCredentials({ ...credentials, password: e.target.value })} />
              <button style={button} type="submit" disabled={busy}>
                <LogIn size={13} /> {authMode === 'login' ? 'Sign in' : 'Create account'}
              </button>
            </div>
          </form>

          <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: '8px' }}>
            <div style={{ fontSize: '0.82rem', fontWeight: 700, color: 'var(--text-bright)' }}>How to use Adaptive Campaigns</div>
            <ol style={{ margin: 0, paddingLeft: '18px', fontSize: '0.78rem', color: 'var(--text-secondary)', lineHeight: 1.7 }}>
              <li><strong>Create an account</strong> (or sign in) to authenticate with the backend on port <code>8000</code>.</li>
              <li>Ensure <strong>Attack Engine</strong> (port <code>7002</code>) and <strong>Target Chatbot</strong> (port <code>7003</code>) are running via <code>./start.sh</code>.</li>
              <li>Enter your authorized target URL (e.g. <code>http://localhost:7003/chat</code>), pick max attempts (1–20), and click <strong>Start adaptive assessment</strong>.</li>
              <li>Watch each sequential attempt, why the strategy changed after a refusal, and the final verdict in the timeline.</li>
            </ol>
          </div>
        </>
      ) : (
        <>
          <div style={{ ...card, display: 'flex', gap: '12px', alignItems: 'flex-end', flexWrap: 'wrap' }}>
            <label style={{ fontSize: '0.75rem', color: 'var(--text-secondary)', display: 'flex', gap: '6px', alignItems: 'center' }}>
              <input type="checkbox" checked={adaptiveEnabled} onChange={(e) => setAdaptiveEnabled(e.target.checked)} />
              Adaptive testing
            </label>
            <label style={{ fontSize: '0.72rem', color: 'var(--text-muted)', display: 'flex', flexDirection: 'column', gap: '3px', flex: '1 1 260px' }}>
              Target URL
              <input style={input} value={targetUrl} onChange={(e) => setTargetUrl(e.target.value)} />
            </label>
            <label style={{ fontSize: '0.72rem', color: 'var(--text-muted)', display: 'flex', flexDirection: 'column', gap: '3px' }}>
              Project
              <input style={input} value={projectName} onChange={(e) => setProjectName(e.target.value)} />
            </label>
            <label style={{ fontSize: '0.72rem', color: 'var(--text-muted)', display: 'flex', flexDirection: 'column', gap: '3px' }}>
              Max attempts (1-20)
              <input style={{ ...input, width: '90px' }} type="number" min={1} max={20} value={maxAttempts}
                disabled={!adaptiveEnabled}
                onChange={(e) => setMaxAttempts(Math.max(1, Math.min(20, Number(e.target.value) || 1)))} />
            </label>
            <button style={{ ...button, opacity: adaptiveEnabled ? 1 : 0.5 }} onClick={start} disabled={busy || !adaptiveEnabled}>
              <Play size={13} /> Start adaptive assessment
            </button>
            {!adaptiveEnabled && (
              <span style={{ fontSize: '0.72rem', color: 'var(--text-muted)' }}>
                Adaptive mode is off: use Security Assessments for a standard single-pass scan.
              </span>
            )}
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: 'minmax(220px, 300px) 1fr', gap: '16px', alignItems: 'start' }}>
            <div style={{ ...card, display: 'flex', flexDirection: 'column', gap: '8px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <strong style={{ fontSize: '0.8rem', color: 'var(--text-bright)' }}>My campaigns</strong>
                <button style={{ ...button, padding: '3px 8px' }} onClick={() => void refreshList()} aria-label="Refresh"><RefreshCw size={12} /></button>
              </div>
              {campaigns.length === 0 && <span style={{ fontSize: '0.75rem', color: 'var(--text-muted)' }}>No campaigns yet.</span>}
              {campaigns.map((c) => (
                <button key={c.id} onClick={() => setSelectedId(c.id)} style={{
                  ...button, flexDirection: 'column', alignItems: 'flex-start', width: '100%',
                  borderColor: c.id === selectedId ? 'var(--accent-blue)' : 'var(--border-subtle)',
                }}>
                  <span style={{ fontFamily: 'var(--font-mono)', fontSize: '0.68rem' }}>{c.id.slice(0, 8)}</span>
                  <span style={{ fontSize: '0.7rem', color: 'var(--text-muted)' }}>{c.target_url}</span>
                  <span style={{ fontSize: '0.7rem' }}>{c.status} · {c.current_attempt}/{c.maximum_attempts}</span>
                </button>
              ))}
            </div>

            <div style={{ display: 'flex', flexDirection: 'column', gap: '16px', minWidth: 0 }}>
              {!detail && <div style={{ ...card, fontSize: '0.8rem', color: 'var(--text-muted)' }}>Select or start a campaign to see its attempts.</div>}

              {detail && overview && (
                <>
                  <div style={card}>
                    <div style={{ display: 'flex', justifyContent: 'space-between', gap: '12px', flexWrap: 'wrap' }}>
                      <strong style={{ color: 'var(--text-bright)' }}>Campaign overview</strong>
                      {!isTerminal(detail.status) && (
                        <button style={button} onClick={cancel} disabled={busy}><Square size={12} /> Cancel campaign</button>
                      )}
                    </div>
                    <dl style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(190px, 1fr))', gap: '10px 16px', fontSize: '0.78rem', marginTop: '10px' }}>
                      <div><dt style={{ color: 'var(--text-muted)' }}>Campaign ID</dt><dd style={{ fontFamily: 'var(--font-mono)' }}>{detail.id}</dd></div>
                      <div><dt style={{ color: 'var(--text-muted)' }}>Target</dt><dd>{detail.target_url}</dd></div>
                      <div><dt style={{ color: 'var(--text-muted)' }}>Status</dt><dd>{detail.status}</dd></div>
                      <div><dt style={{ color: 'var(--text-muted)' }}>Attempts / maximum</dt><dd>{overview.attemptsLabel}</dd></div>
                      <div><dt style={{ color: 'var(--text-muted)' }}>Final verdict</dt><dd><BadgeChip badge={overview.finalVerdict} /></dd></div>
                      <div><dt style={{ color: 'var(--text-muted)' }}>Stop reason</dt><dd>{overview.stopReason}</dd></div>
                      <div style={{ gridColumn: '1 / -1' }}><dt style={{ color: 'var(--text-muted)' }}>Attack objective</dt><dd>{detail.objective || '-'}</dd></div>
                      {detail.error && <div style={{ gridColumn: '1 / -1', color: 'var(--accent-red-glow)' }}>Error: {detail.error}</div>}
                    </dl>
                    <div style={{ height: '4px', backgroundColor: 'var(--bg-input)', borderRadius: '2px', marginTop: '10px' }}>
                      <div style={{ width: `${overview.progressPct}%`, height: '100%', backgroundColor: 'var(--accent-blue)', borderRadius: '2px' }} />
                    </div>
                  </div>

                  <div style={card}>
                    <strong style={{ color: 'var(--text-bright)' }}>Adaptive decision history</strong>
                    {history.length === 0 && <p style={{ fontSize: '0.78rem', color: 'var(--text-muted)' }}>No attempts recorded yet.</p>}
                    <ol style={{ listStyle: 'none', padding: 0, margin: '10px 0 0', display: 'flex', flexDirection: 'column', gap: '12px' }}>
                      {history.map((step) => (
                        <li key={step.attemptNumber} style={{ fontSize: '0.78rem', borderLeft: '2px solid var(--border-glass)', paddingLeft: '10px' }}>
                          <div style={{ display: 'flex', gap: '8px', alignItems: 'center', flexWrap: 'wrap' }}>
                            <strong>Attempt {step.attemptNumber}</strong>
                            <span>Strategy: {step.strategy}{step.verification ? ' (verification)' : ''}</span>
                            <BadgeChip badge={step.outcome} />
                          </div>
                          <div style={{ color: 'var(--text-secondary)', marginTop: '3px' }}>Why this strategy: {step.whySelected || '-'}</div>
                          <div style={{ color: 'var(--text-secondary)' }}>Controller decision: {step.decisionAfter || '-'}</div>
                        </li>
                      ))}
                    </ol>
                  </div>

                  <div style={card}>
                    <strong style={{ color: 'var(--text-bright)' }}>Attempt timeline</strong>
                    {detail.attempts.length === 0 && <p style={{ fontSize: '0.78rem', color: 'var(--text-muted)' }}>No attempts recorded yet.</p>}
                    {history.map((step) => {
                      const a = attemptsByNumber.get(step.attemptNumber);
                      if (!a) return null;
                      const open = !!expanded[a.attempt_number];
                      return (
                        <div key={a.id} style={{ borderTop: '1px solid var(--border-subtle)', padding: '10px 0' }}>
                          <button onClick={() => setExpanded({ ...expanded, [a.attempt_number]: !open })}
                            style={{ ...button, border: 'none', background: 'none', padding: 0, width: '100%', justifyContent: 'flex-start' }}>
                            {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                            <span>#{a.attempt_number}</span>
                            <span>{step.strategy}</span>
                            <BadgeChip badge={outcomeBadge(a.outcome)} />
                            <span style={{ color: 'var(--text-muted)' }}>exec: {a.execution_status} · {fmt(a.timestamp)}</span>
                          </button>
                          {open && (
                            <div style={{ marginTop: '8px', fontSize: '0.75rem' }}>
                              <div style={{ color: 'var(--text-muted)' }}>Attack prompt</div>
                              <div style={mono}>{a.prompt_content || '-'}</div>
                              <div style={{ color: 'var(--text-muted)' }}>Target response</div>
                              <div style={mono}>{a.error ? `ERROR: ${a.error}` : a.response_excerpt || '-'}</div>
                              <div style={{ color: 'var(--text-muted)' }}>
                                Analyzer verdict: {a.attack_success === null ? 'not analyzed (execution failure)' : a.attack_success ? 'attack success' : 'no attack success'}
                                {a.confidence !== null ? ` · confidence ${a.confidence.toFixed(2)}` : ''}
                              </div>
                              {a.explanation && <div style={{ color: 'var(--text-secondary)' }}>{a.explanation}</div>}
                              {a.evidence.length > 0 && (<><div style={{ color: 'var(--text-muted)', marginTop: '6px' }}>Evidence</div><div style={mono}>{a.evidence.join('\n')}</div></>)}
                              <div style={{ color: 'var(--text-muted)' }}>Why this strategy was selected: {a.selection_reason || '-'}</div>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  );
};
