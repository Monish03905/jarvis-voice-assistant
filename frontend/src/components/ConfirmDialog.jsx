import React, { useEffect, useRef, useState } from 'react';

function ConfirmDialog({ request, onResolve }) {
  const [code, setCode] = useState('');
  const [now, setNow] = useState(() => Date.now());
  const inputRef = useRef(null);

  useEffect(() => {
    setCode('');
    if (request?.code) {
      const t = setTimeout(() => inputRef.current?.focus(), 60);
      return () => clearTimeout(t);
    }
    return undefined;
  }, [request]);

  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), 500);
    return () => clearInterval(t);
  }, []);

  if (!request) return null;

  const secondsLeft = request.expires
    ? Math.max(0, Math.ceil(request.expires - now / 1000))
    : null;
  const expired = secondsLeft === 0;
  const needsCode = Boolean(request.code);
  const risk = request.risk || 'high';

  const submit = () => {
    if (expired) return;
    onResolve?.(needsCode ? code.trim() : 'confirm');
  };

  return (
    <div className="modal-scrim" role="dialog" aria-modal="true" aria-label="Confirm action">
      <div className="modal confirm-modal">
        <header className="modal-head">
          <h2>Authorization required</h2>
          <span className={`risk-chip ${risk}`}>{risk}</span>
        </header>

        <p className="modal-copy">
          {request.message || 'That action changes things outside JARVIS.'}
        </p>

        {request.action && (
          <div className="confirm-action">
            {String(request.action).replace(/_/g, ' ').toUpperCase()}
          </div>
        )}

        {needsCode && (
          <>
            <div className={`confirm-code ${expired ? 'expired' : ''}`}>
              <span>{request.code}</span>
              <small>{expired ? 'code expired' : `expires in ${secondsLeft}s`}</small>
            </div>
            <input
              ref={inputRef}
              className="confirm-input"
              inputMode="numeric"
              autoComplete="one-time-code"
              maxLength={8}
              placeholder="Enter the code"
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, '').slice(0, 8))}
              onKeyDown={(e) => { if (e.key === 'Enter') submit(); }}
              disabled={expired}
            />
          </>
        )}

        {!needsCode && secondsLeft !== null && (
          <p className="confirm-expiry">
            {expired ? 'The confirmation window closed.' : `Window closes in ${secondsLeft}s.`}
          </p>
        )}

        <div className="confirm-actions">
          <button className="ghost-btn" autoFocus onClick={() => onResolve?.('cancel')}>
            CANCEL
          </button>
          {expired ? (
            <button className="primary-btn compact" onClick={() => onResolve?.(null)}>
              Dismiss
            </button>
          ) : (
            <button
              className="primary-btn compact"
              onClick={submit}
              disabled={needsCode && code.trim().length < 4}
            >
              Confirm
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export default ConfirmDialog;
