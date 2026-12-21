import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { ExternalLink, RefreshCw, Search, ShieldAlert } from 'lucide-react';

const API_URL = 'http://localhost:7002/threat-intel';

interface AtlasTechnique {
  id: string;
  name: string;
  description: string;
  modified?: string | null;
  platforms?: string[];
  url: string;
}

interface AtlasCatalog {
  source: string;
  source_url?: string;
  version?: string | null;
  synced_at?: string | null;
  techniques: AtlasTechnique[];
}

interface ThreatIntelProps {
  onNavigateTab?: (tab: string) => void;
  onSimulateThreat?: (payload: string, threatName?: string) => void;
}

export const ThreatIntelPage: React.FC<ThreatIntelProps> = () => {
  const [catalog, setCatalog] = useState<AtlasCatalog | null>(null);
  const [query, setQuery] = useState('');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const loadCatalog = useCallback(async () => {
    const response = await fetch(API_URL);
    if (!response.ok) throw new Error(`Attack Engine returned ${response.status}`);
    const data = await response.json() as AtlasCatalog;
    setCatalog(data);
    setSelectedId((current) => current && data.techniques.some((item) => item.id === current)
      ? current
      : data.techniques[0]?.id ?? null);
  }, []);

  useEffect(() => {
    loadCatalog().catch((reason: Error) => setError(reason.message));
  }, [loadCatalog]);

  const syncCatalog = async () => {
    setLoading(true);
    setError(null);
    try {
      const response = await fetch(`${API_URL}/sync`, { method: 'POST' });
      const body = await response.json();
      if (!response.ok) throw new Error(body.detail || `Sync failed (${response.status})`);
      setCatalog(body as AtlasCatalog);
      setSelectedId((body as AtlasCatalog).techniques[0]?.id ?? null);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : 'Could not sync MITRE ATLAS.');
    } finally {
      setLoading(false);
    }
  };

  const filtered = useMemo(() => (catalog?.techniques ?? []).filter((item) =>
    `${item.id} ${item.name} ${item.description} ${(item.platforms ?? []).join(' ')}`
      .toLowerCase().includes(query.toLowerCase())), [catalog, query]);
  const selected = filtered.find((item) => item.id === selectedId) ?? filtered[0];

  return (
    <div className="page-container" style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
      
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 16, flexWrap: 'wrap' }}>
        <div>
          <div style={{ color: 'var(--accent-blue-glow)', fontSize: '0.7rem', fontWeight: 800, letterSpacing: '0.08em' }}>
            THREAT INTELLIGENCE · {catalog?.source ?? 'MITRE ATLAS'}
          </div>
          <h2 style={{ color: 'var(--text-bright)', margin: '4px 0' }}>AI Attack Technique Library</h2>
          <p style={{ color: 'var(--text-muted)', fontSize: '0.82rem', margin: 0 }}>
            Versioned AI threat techniques from MITRE ATLAS. Sync to update the local catalog.
          </p>
        </div>
        <button className="btn-primary-red" onClick={syncCatalog} disabled={loading}
          style={{ display: 'inline-flex', alignItems: 'center', gap: 8, padding: '9px 12px', opacity: loading ? 0.7 : 1 }}>
          <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
          {loading ? 'Syncing…' : 'Sync MITRE ATLAS'}
        </button>
      </div>


      {error && <div role="alert" style={{ color: 'var(--accent-red)', padding: 10, border: '1px solid var(--accent-red)', borderRadius: 6 }}>{error}</div>}

      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <div style={{ color: 'var(--text-muted)', fontSize: '0.78rem' }}>
          {catalog?.techniques.length ?? 0} techniques
          {catalog?.version ? ` · ATLAS ${catalog.version}` : ' · No local catalog yet'}
          {catalog?.synced_at ? ` · Synced ${new Date(catalog.synced_at).toLocaleString()}` : ''}
        </div>
        <label style={{ display: 'flex', alignItems: 'center', gap: 8, background: 'var(--bg-input)', border: '1px solid var(--border-subtle)', borderRadius: 6, padding: '7px 10px' }}>
          <Search size={14} color="var(--text-muted)" />
          <input aria-label="Search ATLAS techniques" value={query} onChange={(event) => setQuery(event.target.value)}
            placeholder="Search techniques" style={{ background: 'none', border: 0, color: 'var(--text-bright)', outline: 'none' }} />
        </label>
      </div>

      <div style={{ display: 'grid', gridTemplateColumns: 'minmax(0, 1fr) minmax(320px, 400px)', gap: 16, alignItems: 'start' }}>
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10, maxHeight: '68vh', overflowY: 'auto', paddingRight: 6 }}>
          {filtered.map((item) => {
            const isSelected = selected?.id === item.id;
            return (
              <button
                key={item.id}
                onClick={() => setSelectedId(item.id)}
                className="argus-card"
                style={{
                  flexShrink: 0,
                  width: '100%',
                  textAlign: 'left',
                  padding: '14px 16px',
                  cursor: 'pointer',
                  background: isSelected ? 'var(--bg-card-hover)' : 'var(--bg-card)',
                  border: isSelected ? '1px solid var(--accent-blue)' : '1px solid var(--border-subtle)',
                  borderLeft: isSelected ? '4px solid var(--accent-blue)' : '4px solid transparent',
                  transition: 'all 0.15s ease',
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 6,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8 }}>
                  <span style={{ color: 'var(--accent-blue-glow)', fontFamily: 'var(--font-mono)', fontSize: '0.72rem', fontWeight: 700 }}>
                    {item.id}
                  </span>
                  {!!item.platforms?.length && (
                    <span style={{ color: 'var(--text-secondary)', background: 'var(--bg-input)', border: '1px solid var(--border-subtle)', borderRadius: 4, padding: '2px 7px', fontSize: '0.66rem', fontWeight: 600 }}>
                      {item.platforms[0]}
                    </span>
                  )}
                </div>
                <div style={{ color: 'var(--text-bright)', fontWeight: 700, fontSize: '0.9rem', lineHeight: 1.3 }}>
                  {item.name}
                </div>
                <div style={{
                  color: 'var(--text-secondary)',
                  fontSize: '0.78rem',
                  lineHeight: 1.45,
                  display: '-webkit-box',
                  WebkitLineClamp: 2,
                  WebkitBoxOrient: 'vertical',
                  overflow: 'hidden',
                }}>
                  {item.description || 'No description provided by the source.'}
                </div>
              </button>
            );
          })}
          {filtered.length === 0 && (
            <div className="argus-card" style={{ padding: 24, textAlign: 'center', color: 'var(--text-muted)' }}>
              No techniques match "{query}".
            </div>
          )}
        </div>

        <section className="argus-card" style={{ padding: 22, display: 'flex', flexDirection: 'column', gap: 14, position: 'sticky', top: 0 }}>
          {selected ? <>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--accent-blue-glow)' }}>
              <ShieldAlert size={18} />
              <span style={{ fontFamily: 'var(--font-mono)', fontSize: '0.78rem', fontWeight: 700 }}>{selected.id}</span>
            </div>
            <h3 style={{ color: 'var(--text-bright)', margin: 0, fontSize: '1.15rem', lineHeight: 1.35 }}>{selected.name}</h3>

            <p style={{ color: 'var(--text-primary)', fontSize: '0.84rem', lineHeight: 1.6, margin: 0 }}>
              {selected.description || 'No description provided by the source.'}
            </p>
            {!!selected.platforms?.length && (
              <div>
                <div style={{ color: 'var(--text-muted)', fontSize: '0.68rem', fontWeight: 700, letterSpacing: '0.06em', marginBottom: 8 }}>PLATFORMS</div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 6 }}>
                  {selected.platforms.map((platform) => (
                    <span key={platform} style={{ color: 'var(--text-primary)', background: 'var(--bg-input)', border: '1px solid var(--border-subtle)', borderRadius: 6, padding: '4px 10px', fontSize: '0.72rem', fontWeight: 600 }}>
                      {platform}
                    </span>
                  ))}
                </div>
              </div>
            )}
            {selected.modified && <div style={{ color: 'var(--text-muted)', fontSize: '0.72rem' }}>Source modified: {selected.modified}</div>}
            <a
              href={selected.url}
              target="_blank"
              rel="noreferrer"
              style={{
                display: 'inline-flex',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 6,
                color: 'var(--accent-blue-glow)',
                background: 'var(--accent-blue-bg)',
                border: '1px solid rgba(56, 189, 248, 0.3)',
                borderRadius: 8,
                padding: '9px 14px',
                fontSize: '0.8rem',
                fontWeight: 700,
                textDecoration: 'none',
                marginTop: 4,
              }}
            >
              View in MITRE ATLAS <ExternalLink size={14} />
            </a>
          </> : <div style={{ color: 'var(--text-muted)' }}>Select a technique to view its source details.</div>}
        </section>
      </div>

    </div>
  );
};
