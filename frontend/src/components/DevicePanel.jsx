import React, { useCallback, useEffect, useState } from 'react';

const ACTIVE_TASK_STATES = ['CREATED', 'AUTHENTICATING', 'QUEUED', 'PLANNING',
  'WAITING_FOR_APPROVAL', 'RUNNING', 'PAUSED', 'VERIFYING'];

function Chip({ tone = 'muted', children }) {
  return <span className={`chip ${tone}`}>{children}</span>;
}

function DevicePanel({ api = '' }) {
  const [hub, setHub] = useState(null);
  const [tasks, setTasks] = useState([]);
  const [deviceName, setDeviceName] = useState('Nothing Phone 2a Plus');
  const [pairing, setPairing] = useState(null);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);

  const get = useCallback(async (path) => {
    const res = await fetch(`${api}${path}`);
    if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
    return res.json();
  }, [api]);

  const load = useCallback(async () => {
    setError('');
    try {
      const [hubData, taskData] = await Promise.all([
        get('/api/hub/status'),
        get('/api/hub/tasks'),
      ]);
      setHub(hubData.hub || null);
      setTasks(taskData.tasks || []);
    } catch (err) {
      setError(err.message || 'Hub status failed.');
    }
  }, [get]);

  useEffect(() => { load(); }, [load]);

  const createPairing = async () => {
    setBusy(true);
    setError('');
    setNotice('');
    setPairing(null);
    try {
      const data = await get(
        `/api/pair/payload?device_name=${encodeURIComponent(deviceName)}`,
      );
      setPairing(data);
    } catch (err) {
      setError(err.message || 'Pairing code failed.');
    } finally {
      setBusy(false);
    }
  };

  const cancelTask = async (taskId) => {
    setError('');
    setNotice('');
    try {
      const res = await fetch(`${api}/api/hub/tasks/${taskId}/cancel`, { method: 'POST' });
      if (!res.ok) throw new Error((await res.text()) || `HTTP ${res.status}`);
      setNotice('Cancellation requested.');
      await load();
    } catch (err) {
      setError(err.message || 'Cancel failed.');
    }
  };

  const devices = hub?.devices || [];

  return (
    <>
      <div className="ops-summary">
        <Chip tone={hub?.enabled ? 'ok' : 'bad'}>
          hub {hub?.enabled ? 'enabled' : 'disabled'}
        </Chip>
        <Chip tone={hub?.online ? 'ok' : 'muted'}>
          {hub?.online || 0} of {devices.length} online
        </Chip>
        <Chip tone={hub?.pending ? 'warn' : 'muted'}>{hub?.pending || 0} queued</Chip>
        <Chip tone="muted">{tasks.length} task(s)</Chip>
        <button className="ops-btn" onClick={load}>Refresh</button>
      </div>

      {error && <div className="ops-alert bad">{error}</div>}
      {notice && <div className="ops-alert info">{notice}</div>}

      <section className="ops-section">
        <h3>Pair the owner phone</h3>
        <p className="ops-empty">
          Only names on the owner trust list may pair. Codes are single-use and
          expire. The laptop must stay the only device with the control API.
        </p>
        <div className="ops-row">
          <input
            className="ops-input"
            value={deviceName}
            onChange={(e) => setDeviceName(e.target.value)}
            aria-label="Device name"
          />
          <button className="ops-btn" onClick={createPairing} disabled={busy}>
            {busy ? 'Creating…' : 'Create pairing code'}
          </button>
        </div>
        {pairing && (
          <div className="ops-row">
            <div>
              <strong>{pairing.device}</strong>
              <p>
                Code <strong>{pairing.code}</strong> · expires in {pairing.expires_in}s
              </p>
              <small>{pairing.uri}</small>
            </div>
            {pairing.qr_png_base64 && (
              <img
                alt="Pairing QR code"
                width="180"
                height="180"
                src={`data:image/png;base64,${pairing.qr_png_base64}`}
              />
            )}
          </div>
        )}
      </section>

      <section className="ops-section">
        <h3>Trusted devices</h3>
        <div className="ops-list">
          {devices.map((device) => (
            <div className="ops-row compact" key={device.name}>
              <div className="ops-row-head">
                <strong>{device.name}</strong>
                <Chip tone={device.online ? 'ok' : 'muted'}>
                  {device.online ? 'online' : 'offline'}
                </Chip>
              </div>
              <small>
                {device.kind || 'device'} · {device.platform || 'unknown platform'}
                {device.app_version ? ` · v${device.app_version}` : ''}
                {device.trusted === false ? ' · not trusted' : ''}
              </small>
              <small>
                queued {device.pending || 0} · last seen {device.last_seen || 'never'}
              </small>
            </div>
          ))}
          {!devices.length && <p className="ops-empty">No trusted devices yet.</p>}
        </div>
      </section>

      <section className="ops-section">
        <h3>Shared tasks</h3>
        <div className="ops-list">
          {tasks.slice(0, 12).map((task) => (
            <div className="ops-row compact" key={task.task_id}>
              <div className="ops-row-head">
                <strong>{task.title}</strong>
                <Chip tone={ACTIVE_TASK_STATES.includes(task.status) ? 'warn' : 'muted'}>
                  {task.status}
                </Chip>
              </div>
              <small>
                {task.progress || 0}% · target {task.target || 'local'}
                {task.attempts ? ` · attempt ${task.attempts}` : ''}
              </small>
              {ACTIVE_TASK_STATES.includes(task.status) && (
                <button className="ops-btn danger" onClick={() => cancelTask(task.task_id)}>
                  Cancel
                </button>
              )}
            </div>
          ))}
          {!tasks.length && <p className="ops-empty">No shared tasks yet.</p>}
        </div>
      </section>
    </>
  );
}

export default DevicePanel;
