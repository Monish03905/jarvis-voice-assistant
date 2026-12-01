import React, { useCallback, useEffect, useState } from 'react';
import DevicePanel from './DevicePanel';

const TABS = [
  ['capabilities', 'Systems'],
  ['devices', 'Devices'],
  ['security', 'Security'],
  ['memory', 'Memory'],
  ['knowledge', 'Knowledge'],
  ['jobs', 'Jobs'],
  ['automation', 'Automation'],
  ['connections', 'Links'],
];

const TONE = {
  ready: 'ok',
  needs_setup: 'warn',
  needs_dependency: 'bad',
  planned: 'muted',
  unsupported: 'bad',
};

const ENDPOINT = {
  ok: 'ok',
  failed: 'bad',
  denied: 'bad',
  expired: 'warn',
  confirm_requested: 'warn',
  confirmed: 'ok',
};

function Chip({ tone = 'muted', children }) {
  return <span className={`chip ${tone}`}>{children}</span>;
}

function groupBy(items, key) {
  const out = {};
  for (const item of items || []) {
    const bucket = item[key] || 'Other';
    if (!out[bucket]) out[bucket] = [];
    out[bucket].push(item);
  }
  return out;
}

function OpsDrawer({ api = '', onClose }) {
  const [tab, setTab] = useState('capabilities');
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const [memText, setMemText] = useState('');
  const [memKind, setMemKind] = useState('fact');
  const [memLayer, setMemLayer] = useState('long');
  const [memImportance, setMemImportance] = useState(3);
  const [question, setQuestion] = useState('');
  const [answer, setAnswer] = useState(null);
  const [docTitle, setDocTitle] = useState('');
  const [docText, setDocText] = useState('');
  const [jobGoal, setJobGoal] = useState('');
  const [jobWhen, setJobWhen] = useState('');
  const [jobRepeat, setJobRepeat] = useState('');
  const [habitName, setHabitName] = useState('');
  const [focusMinutes, setFocusMinutes] = useState(25);
  const [focusLabel, setFocusLabel] = useState('deep work');
  const [report, setReport] = useState('');
  const [mcpTools, setMcpTools] = useState(null);

  const get = useCallback(async (path) => {
    const res = await fetch(`${api}${path}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return res.json();
  }, [api]);

  const request = useCallback(async (path, method, body) => {
    const res = await fetch(`${api}${path}`, {
      method,
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const text = await res.text();
    let payload = {};
    try { payload = text ? JSON.parse(text) : {}; } catch { payload = { message: text }; }
    if (!res.ok) {
      throw new Error(payload.detail || payload.error || payload.message || `HTTP ${res.status}`);
    }
    return payload;
  }, [api]);

  const load = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      let next;
      if (tab === 'capabilities') {
        next = await get('/api/capabilities');
      } else if (tab === 'security') {
        const [sec, audit] = await Promise.all([
          get('/api/security'),
          get('/api/audit?limit=30'),
        ]);
        next = { sec, audit };
      } else if (tab === 'memory') {
        next = await get('/api/memory?limit=60');
      } else if (tab === 'knowledge') {
        next = await get('/api/knowledge');
      } else if (tab === 'jobs') {
        next = await get('/api/jobs?limit=40');
      } else if (tab === 'automation') {
        const [habits, focus, flows] = await Promise.all([
          get('/api/habits'),
          get('/api/focus'),
          get('/api/workflows'),
        ]);
        next = { habits, focus, flows };
      } else if (tab === 'connections') {
        const [plugins, mcp] = await Promise.all([
          get('/api/plugins'),
          get('/api/mcp/servers'),
        ]);
        next = { plugins, mcp };
      }
      setData(next);
    } catch (err) {
      setError(err.message || 'Request failed.');
    } finally {
      setLoading(false);
    }
  }, [tab, get]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    const onKey = (e) => { if (e.key === 'Escape') onClose?.(); };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
  }, [onClose]);

  const selectTab = (id) => {
    setTab(id);
    setData(null);
    setAnswer(null);
    setMcpTools(null);
    setReport('');
    setNotice('');
    setError('');
  };

  const act = async (fn, done) => {
    setNotice('');
    try {
      const result = await fn();
      const message = typeof done === 'string'
        ? done
        : result?.message || result?.reply || 'Done.';
      setNotice(message);
      await load();
    } catch (err) {
      setNotice(`Error: ${err.message || err}`);
    }
  };

  const askKnowledge = async () => {
    if (!question.trim()) return;
    setNotice('');
    setAnswer({ pending: true });
    try {
      const result = await request('/api/knowledge/ask', 'POST',
        { question: question.trim(), limit: 5 });
      setAnswer(result);
    } catch (err) {
      setAnswer({ error: err.message || 'Request failed.' });
    }
  };

  const loadMcpTools = async (server) => {
    setNotice('');
    try {
      const result = await get(`/api/mcp/tools?server=${encodeURIComponent(server)}`);
      setMcpTools(result);
    } catch (err) {
      setNotice(`Tools request failed: ${err.message || err}`);
    }
  };

  const caps = tab === 'capabilities' ? data : null;
  const security = tab === 'security' ? data : null;
  const memory = tab === 'memory' ? data : null;
  const knowledge = tab === 'knowledge' ? data : null;
  const jobs = tab === 'jobs' ? data : null;
  const automation = tab === 'automation' ? data : null;
  const connections = tab === 'connections' ? data : null;

  return (
    <aside className="ops-drawer" role="dialog" aria-modal="true" aria-label="Operations console">
      <header className="ops-head">
        <div>
          <h2>Operations console</h2>
          <p>Systems, security and automation</p>
        </div>
        <div className="ops-head-actions">
          <button className="ghost-btn" onClick={load} disabled={loading}>
            {loading ? 'SYNC' : 'REFRESH'}
          </button>
          <button className="muted" onClick={onClose} aria-label="Close console">✕</button>
        </div>
      </header>

      <nav className="ops-tabs" aria-label="Console sections">
        {TABS.map(([id, label]) => (
          <button
            key={id}
            className={`ops-tab ${tab === id ? 'active' : ''}`}
            onClick={() => selectTab(id)}
          >
            {label}
          </button>
        ))}
      </nav>

      <div className="ops-body">
        {loading && <div className="ops-loading">Syncing telemetry…</div>}
        {error && (
          <div className="ops-alert bad">
            {error}
            <button className="ops-btn" onClick={load}>Retry</button>
          </div>
        )}
        {notice && <div className="ops-alert info">{notice}</div>}

        {tab === 'devices' && <DevicePanel api={api} />}

        {caps && (
          <>
            <div className="ops-summary">
              <Chip tone="ok">{caps.summary.total} systems</Chip>
              {Object.entries(caps.summary.statuses).map(([status, count]) => (
                <Chip key={status} tone={TONE[status]}>{count} {status.replace(/_/g, ' ')}</Chip>
              ))}
            </div>
            {Object.entries(groupBy(caps.items, 'group')).map(([group, items]) => (
              <section className="ops-section" key={group}>
                <h3>{group}</h3>
                <div className="ops-list">
                  {items.map((item) => (
                    <div className="ops-row" key={item.key}>
                      <div className="ops-row-head">
                        <strong>{item.name}</strong>
                        <Chip tone={TONE[item.status] || 'muted'}>{item.status.replace(/_/g, ' ')}</Chip>
                      </div>
                      <p>{item.detail}</p>
                      {item.requires && <small>Needs: {item.requires}</small>}
                    </div>
                  ))}
                </div>
              </section>
            ))}
          </>
        )}

        {security && (
          <>
            <div className="ops-summary">
              <Chip tone={security.sec.halted ? 'bad' : 'ok'}>{security.sec.halted ? 'halted' : 'running'}</Chip>
              <Chip tone={security.sec.privacy ? 'warn' : 'ok'}>{security.sec.privacy ? 'privacy on' : 'privacy off'}</Chip>
              <Chip tone={security.sec.audit ? 'ok' : 'bad'}>audit {security.sec.audit ? 'on' : 'off'}</Chip>
              <Chip tone={security.sec.second_factor ? 'ok' : 'warn'}>2nd factor</Chip>
              <Chip tone={security.sec.remote_access ? 'warn' : 'muted'}>remote {security.sec.remote_access ? 'open' : 'closed'}</Chip>
              <Chip tone="muted">{security.sec.rate_limit}/min</Chip>
            </div>

            <section className="ops-section">
              <h3>Audit today</h3>
              <div className="ops-summary">
                {Object.entries(security.audit.summary.by_risk || {}).map(([risk, count]) => (
                  <Chip key={risk} tone={risk === 'critical' || risk === 'high' ? 'bad' : risk === 'medium' ? 'warn' : 'muted'}>
                    {count} {risk}
                  </Chip>
                ))}
                <Chip tone={security.audit.summary.failures ? 'bad' : 'ok'}>
                  {security.audit.summary.failures} failures
                </Chip>
              </div>
              <div className="ops-list">
                {(security.audit.events || []).map((event) => (
                  <div className="ops-row compact" key={event.id}>
                    <div className="ops-row-head">
                      <strong>{String(event.action).replace(/_/g, ' ')}</strong>
                      <Chip tone={ENDPOINT[event.status] || 'muted'}>{event.status}</Chip>
                    </div>
                    <small>
                      {String(event.ts || '').replace('T', ' ')} · {event.risk} · {event.channel || event.actor}
                      {event.target ? ` · ${event.target}` : ''}
                    </small>
                  </div>
                ))}
                {!(security.audit.events || []).length && <p className="ops-empty">No audit events yet.</p>}
              </div>
            </section>

            <section className="ops-section">
              <h3>Paired devices</h3>
              <div className="ops-list">
                {(security.sec.devices || []).map((device) => (
                  <div className="ops-row compact" key={device.id}>
                    <div className="ops-row-head">
                      <strong>{device.name}</strong>
                      <Chip tone={device.revoked ? 'muted' : 'ok'}>{device.revoked ? 'revoked' : device.scope}</Chip>
                    </div>
                    <small>Last seen {device.last_seen || 'never'}</small>
                    {!device.revoked && (
                      <button
                        className="ops-btn danger"
                        onClick={() => act(
                          () => request(`/api/devices/${device.id}/revoke`, 'POST', {}),
                          `Revoked ${device.name}.`,
                        )}
                      >
                        Revoke
                      </button>
                    )}
                  </div>
                ))}
                {!(security.sec.devices || []).length && <p className="ops-empty">No devices paired.</p>}
              </div>
            </section>

            <section className="ops-section">
              <h3>Backups</h3>
              <div className="ops-list">
                {(security.sec.backups || []).map((backup) => (
                  <div className="ops-row compact" key={backup.name}>
                    <div className="ops-row-head">
                      <strong>{backup.name}</strong>
                      <Chip tone="muted">{backup.size_mb} MB</Chip>
                    </div>
                    <small>{backup.created}</small>
                  </div>
                ))}
                {!(security.sec.backups || []).length && <p className="ops-empty">No database backups yet.</p>}
              </div>
            </section>
          </>
        )}

        {memory && (
          <>
            <div className="ops-summary">
              <Chip tone="ok">{memory.stats.total} memories</Chip>
              <Chip tone={memory.stats.fts ? 'ok' : 'warn'}>search {memory.stats.fts ? 'ready' : 'off'}</Chip>
              <Chip tone="muted">{memory.stats.expired} expired</Chip>
              <Chip tone="muted">{memory.stats.secrets_blocked} secrets blocked</Chip>
            </div>

            <form
              className="ops-form"
              onSubmit={(e) => {
                e.preventDefault();
                if (!memText.trim()) return;
                act(
                  () => request('/api/memory', 'POST', {
                    text: memText.trim(),
                    kind: memKind,
                    layer: memLayer,
                    importance: Number(memImportance),
                  }),
                  'Memory stored.',
                ).then(() => setMemText(''));
              }}
            >
              <textarea
                className="ops-input"
                rows={3}
                placeholder="Something I should remember…"
                value={memText}
                onChange={(e) => setMemText(e.target.value)}
              />
              <div className="ops-form-row">
                <select className="ops-input" value={memKind} onChange={(e) => setMemKind(e.target.value)}>
                  {['fact', 'preference', 'lesson', 'task', 'person', 'project'].map((kind) => (
                    <option key={kind} value={kind}>{kind}</option>
                  ))}
                </select>
                <select className="ops-input" value={memLayer} onChange={(e) => setMemLayer(e.target.value)}>
                  <option value="long">long term</option>
                  <option value="working">working</option>
                </select>
                <select className="ops-input" value={memImportance} onChange={(e) => setMemImportance(e.target.value)}>
                  {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>importance {n}</option>)}
                </select>
                <button className="ops-btn primary" type="submit">Store</button>
              </div>
            </form>

            <div className="ops-list">
              {(memory.items || []).map((item) => (
                <div className="ops-row" key={item.id}>
                  <div className="ops-row-head">
                    <strong>{item.text}</strong>
                    <Chip tone="muted">{item.layer} · {item.kind}</Chip>
                  </div>
                  <small>
                    importance {item.importance} · {String(item.created_at || '').replace('T', ' ')}
                    {item.pinned ? ' · pinned' : ''}
                  </small>
                  <button
                    className="ops-btn danger"
                    onClick={() => act(
                      () => request(`/api/memory/${item.id}`, 'DELETE'),
                      'Memory forgotten.',
                    )}
                  >
                    Forget
                  </button>
                </div>
              ))}
              {!(memory.items || []).length && <p className="ops-empty">Memory is empty.</p>}
            </div>
          </>
        )}

        {knowledge && (
          <>
            <div className="ops-summary">
              <Chip tone="ok">{knowledge.stats.documents} documents</Chip>
              <Chip tone="muted">{knowledge.stats.chunks} chunks</Chip>
              <Chip tone={knowledge.stats.fts ? 'ok' : 'warn'}>search {knowledge.stats.fts ? 'ready' : 'off'}</Chip>
            </div>

            <form
              className="ops-form"
              onSubmit={(e) => {
                e.preventDefault();
                if (!docText.trim()) return;
                act(
                  () => request('/api/knowledge/ingest', 'POST', {
                    title: docTitle.trim() || 'Note',
                    text: docText.trim(),
                  }),
                  'Document ingested.',
                ).then(() => { setDocTitle(''); setDocText(''); });
              }}
            >
              <input
                className="ops-input"
                placeholder="Document title"
                value={docTitle}
                onChange={(e) => setDocTitle(e.target.value)}
              />
              <textarea
                className="ops-input"
                rows={3}
                placeholder="Paste text to add to the knowledge base…"
                value={docText}
                onChange={(e) => setDocText(e.target.value)}
              />
              <div className="ops-form-row">
                <button className="ops-btn primary" type="submit">Ingest text</button>
              </div>
            </form>

            <form
              className="ops-form"
              onSubmit={(e) => { e.preventDefault(); askKnowledge(); }}
            >
              <div className="ops-form-row">
                <input
                  className="ops-input"
                  placeholder="Ask your documents…"
                  value={question}
                  onChange={(e) => setQuestion(e.target.value)}
                />
                <button className="ops-btn primary" type="submit">Ask</button>
              </div>
            </form>

            {answer && (
              <div className="ops-answer">
                {answer.pending && <p>Searching documents…</p>}
                {answer.error && <p className="bad">{answer.error}</p>}
                {answer.answer && <p>{answer.answer}</p>}
                {(answer.sources || []).length > 0 && (
                  <small>Sources: {answer.sources.map((s) => s.title || s.path).join(', ')}</small>
                )}
              </div>
            )}

            <div className="ops-list">
              {(knowledge.documents || []).map((doc) => (
                <div className="ops-row compact" key={doc.id}>
                  <div className="ops-row-head">
                    <strong>{doc.title}</strong>
                    <Chip tone="muted">{doc.chunks} chunks</Chip>
                  </div>
                  <small>{doc.path} · {doc.created_at}</small>
                  <button
                    className="ops-btn danger"
                    onClick={() => act(
                      () => request(`/api/knowledge/${doc.id}`, 'DELETE'),
                      'Document removed.',
                    )}
                  >
                    Remove
                  </button>
                </div>
              ))}
              {!(knowledge.documents || []).length && <p className="ops-empty">No documents ingested yet.</p>}
            </div>
          </>
        )}

        {jobs && (
          <>
            <form
              className="ops-form"
              onSubmit={(e) => {
                e.preventDefault();
                if (!jobGoal.trim() || !jobWhen.trim()) return;
                act(
                  () => request('/api/jobs', 'POST', {
                    goal: jobGoal.trim(),
                    when: jobWhen.trim(),
                    repeat_seconds: jobRepeat ? Number(jobRepeat) : null,
                  }),
                  'Job scheduled.',
                ).then(() => { setJobGoal(''); setJobWhen(''); setJobRepeat(''); });
              }}
            >
              <input
                className="ops-input"
                placeholder="What should I do?"
                value={jobGoal}
                onChange={(e) => setJobGoal(e.target.value)}
              />
              <div className="ops-form-row">
                <input
                  className="ops-input"
                  placeholder="When: in 10 minutes / 18:00 / tomorrow 9am"
                  value={jobWhen}
                  onChange={(e) => setJobWhen(e.target.value)}
                />
                <input
                  className="ops-input narrow"
                  placeholder="Repeat s"
                  inputMode="numeric"
                  value={jobRepeat}
                  onChange={(e) => setJobRepeat(e.target.value.replace(/\D/g, ''))}
                />
                <button className="ops-btn primary" type="submit">Schedule</button>
              </div>
            </form>

            <div className="ops-list">
              {(jobs.jobs || []).map((job) => (
                <div className="ops-row" key={job.id}>
                  <div className="ops-row-head">
                    <strong>{job.goal}</strong>
                    <Chip tone={job.status === 'pending' ? 'warn' : job.status === 'done' ? 'ok' : 'muted'}>
                      {job.status}
                    </Chip>
                  </div>
                  <small>
                    run at {job.run_at || 'asap'}
                    {job.repeat_seconds ? ` · every ${job.repeat_seconds}s` : ''}
                    {job.last_error ? ` · ${job.last_error}` : ''}
                  </small>
                  {['pending', 'running'].includes(job.status) && (
                    <button
                      className="ops-btn danger"
                      onClick={() => act(
                        () => request(`/api/jobs/${job.id}/cancel`, 'POST', {}),
                        'Job cancelled.',
                      )}
                    >
                      Cancel
                    </button>
                  )}
                </div>
              ))}
              {!(jobs.jobs || []).length && <p className="ops-empty">No scheduled jobs.</p>}
            </div>
          </>
        )}

        {automation && (
          <>
            <div className="ops-summary">
              <Chip tone="ok">{automation.habits.done_today}/{automation.habits.total} habits today</Chip>
              <Chip tone="muted">best streak {automation.habits.best_streak}</Chip>
              <Chip tone={automation.focus.summary.active ? 'warn' : 'muted'}>
                {automation.focus.summary.minutes} focus minutes
              </Chip>
            </div>

            <section className="ops-section">
              <h3>Habits</h3>
              <form
                className="ops-form-row"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (!habitName.trim()) return;
                  act(
                    () => request('/api/habits', 'POST', { name: habitName.trim(), cadence: 'daily' }),
                    'Habit tracked.',
                  ).then(() => setHabitName(''));
                }}
              >
                <input
                  className="ops-input"
                  placeholder="New habit…"
                  value={habitName}
                  onChange={(e) => setHabitName(e.target.value)}
                />
                <button className="ops-btn primary" type="submit">Add</button>
              </form>
              <div className="ops-list">
                {(automation.habits.habits || []).map((habit) => (
                  <div className="ops-row compact" key={habit.name}>
                    <div className="ops-row-head">
                      <strong>{habit.name}</strong>
                      <Chip tone={habit.last_done === new Date().toISOString().slice(0, 10) ? 'ok' : 'muted'}>
                        {habit.streak} day streak
                      </Chip>
                    </div>
                    <button
                      className="ops-btn"
                      onClick={() => act(
                        () => request('/api/habits/log', 'POST', { name: habit.name }),
                        `Logged ${habit.name}.`,
                      )}
                    >
                      Log today
                    </button>
                  </div>
                ))}
                {!(automation.habits.habits || []).length && <p className="ops-empty">No habits yet.</p>}
              </div>
            </section>

            <section className="ops-section">
              <h3>Focus timer</h3>
              <p className="ops-copy">{automation.focus.message}</p>
              {automation.focus.summary.active ? (
                <button
                  className="ops-btn danger"
                  onClick={() => act(
                    () => request('/api/focus/stop', 'POST', { completed: true }),
                    'Focus session completed.',
                  )}
                >
                  Stop session
                </button>
              ) : (
                <form
                  className="ops-form-row"
                  onSubmit={(e) => {
                    e.preventDefault();
                    act(
                      () => request('/api/focus/start', 'POST', {
                        minutes: Number(focusMinutes) || 25,
                        label: focusLabel.trim() || 'focus',
                      }),
                      'Focus session started.',
                    );
                  }}
                >
                  <input
                    className="ops-input"
                    placeholder="Label"
                    value={focusLabel}
                    onChange={(e) => setFocusLabel(e.target.value)}
                  />
                  <input
                    className="ops-input narrow"
                    inputMode="numeric"
                    value={focusMinutes}
                    onChange={(e) => setFocusMinutes(e.target.value.replace(/\D/g, ''))}
                  />
                  <button className="ops-btn primary" type="submit">Start</button>
                </form>
              )}
            </section>

            <section className="ops-section">
              <h3>Workflows</h3>
              {automation.flows.message && <p className="ops-copy">{automation.flows.message}</p>}
              <div className="ops-list">
                {(automation.flows.workflows || []).map((flow) => (
                  <div className="ops-row compact" key={flow.id}>
                    <div className="ops-row-head">
                      <strong>{flow.name}</strong>
                      <Chip tone="muted">{flow.steps} steps</Chip>
                    </div>
                    <small>{Math.round(flow.duration || 0)}s · {flow.created_at}</small>
                    <div className="ops-row-actions">
                      <button
                        className="ops-btn"
                        onClick={() => act(
                          () => request(`/api/workflows/${encodeURIComponent(flow.name)}/run`, 'POST', {}),
                          `Replaying ${flow.name}.`,
                        )}
                      >
                        Run
                      </button>
                      <button
                        className="ops-btn danger"
                        onClick={() => act(
                          () => request(`/api/workflows/${encodeURIComponent(flow.name)}`, 'DELETE'),
                          'Workflow deleted.',
                        )}
                      >
                        Delete
                      </button>
                    </div>
                  </div>
                ))}
                {!(automation.flows.workflows || []).length && <p className="ops-empty">No workflows recorded.</p>}
              </div>
            </section>

            <section className="ops-section">
              <h3>Daily report</h3>
              <button
                className="ops-btn"
                onClick={async () => {
                  try {
                    const result = await get('/api/reports/daily');
                    setReport(result.message || result.report || JSON.stringify(result, null, 2));
                  } catch (err) {
                    setNotice(`Report failed: ${err.message || err}`);
                  }
                }}
              >
                Generate today's report
              </button>
              {report && <pre className="ops-report">{report}</pre>}
            </section>
          </>
        )}

        {connections && (
          <>
            <div className="ops-summary">
              <Chip tone={connections.plugins.broken ? 'warn' : 'ok'}>
                {connections.plugins.ready} plugins ready
              </Chip>
              <Chip tone={connections.plugins.broken ? 'bad' : 'muted'}>
                {connections.plugins.broken} broken
              </Chip>
              <Chip tone={connections.mcp.enabled ? 'ok' : 'muted'}>
                MCP {connections.mcp.enabled ? 'connected' : 'not configured'}
              </Chip>
            </div>

            <section className="ops-section">
              <h3>Plugins</h3>
              <p className="ops-copy">Drop a .py file or a folder with manifest.json into {connections.plugins.folder}.</p>
              <div className="ops-list">
                {(connections.plugins.plugins || []).map((plugin) => (
                  <div className="ops-row" key={plugin.key}>
                    <div className="ops-row-head">
                      <strong>{plugin.name}</strong>
                      <Chip tone={plugin.status === 'ready' ? 'ok' : 'bad'}>{plugin.status}</Chip>
                    </div>
                    {plugin.description && <p>{plugin.description}</p>}
                    <small>
                      v{plugin.version} · {(plugin.actions || []).join(', ') || 'no actions'}
                      {plugin.permissions?.length ? ` · permissions: ${plugin.permissions.join(', ')}` : ''}
                    </small>
                    {plugin.error && <small className="bad">{plugin.error}</small>}
                  </div>
                ))}
                {!(connections.plugins.plugins || []).length && (
                  <p className="ops-empty">No plugins installed.</p>
                )}
              </div>
            </section>

            <section className="ops-section">
              <h3>MCP servers</h3>
              {!connections.mcp.enabled && (
                <p className="ops-copy">
                  Set MCP_SERVERS in .env to a JSON map of servers, then restart JARVIS.
                </p>
              )}
              {(connections.mcp.errors || []).map((err) => <p className="ops-alert bad" key={err}>{err}</p>)}
              <div className="ops-list">
                {(connections.mcp.servers || []).map((server) => (
                  <div className="ops-row compact" key={server.name}>
                    <div className="ops-row-head">
                      <strong>{server.name}</strong>
                      <Chip tone="muted">{server.kind}</Chip>
                    </div>
                    <small>{server.target}</small>
                    <button className="ops-btn" onClick={() => loadMcpTools(server.name)}>
                      List tools
                    </button>
                  </div>
                ))}
              </div>
              {mcpTools && (
                <div className="ops-tools">
                  {(mcpTools.servers || []).map((server) => (
                    <div key={server.server}>
                      <h4>{server.server}</h4>
                      {server.error && <p className="bad">{server.error}</p>}
                      {(server.tools || []).map((tool) => (
                        <div className="ops-row compact" key={tool.name}>
                          <div className="ops-row-head">
                            <strong>{tool.name}</strong>
                          </div>
                          {tool.description && <small>{tool.description}</small>}
                        </div>
                      ))}
                      {!(server.tools || []).length && !server.error && (
                        <p className="ops-empty">No tools exposed.</p>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </section>
          </>
        )}
      </div>
    </aside>
  );
}

export default OpsDrawer;
