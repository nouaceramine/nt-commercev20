// p191: realtime SSE client — singleton. Pages subscribe to domain events.
// p674: fetch + Authorization header instead of EventSource(?token=...) so the
// full JWT never appears in URLs, browser history, or nginx error logs.
// Same public API: startRealtime(), onEvent(type, cb), stopRealtime().

const listeners = {};   // { eventType: Set<cb> }
let abortCtrl = null;
let running = false;
let connected = false;
let retryTimer = null;
let retryDelay = 2000;

function currentToken() {
  try {
    return localStorage.getItem('token') || '';
  } catch {
    return '';
  }
}

function dispatchData(raw) {
  try {
    const data = JSON.parse(raw);
    if (!data || !data.type || data.type === 'connected') return;
    const cbs = listeners[data.type];
    if (cbs) cbs.forEach(cb => { try { cb(data.payload || {}, data); } catch {} });
    const anyCbs = listeners['*'];
    if (anyCbs) anyCbs.forEach(cb => { try { cb(data.payload || {}, data); } catch {} });
  } catch {}
}

async function connectOnce() {
  const token = currentToken();
  if (!token || !running) return;
  const ctrl = new AbortController();
  abortCtrl = ctrl;
  try {
    const res = await fetch('/api/events/stream', {
      method: 'GET',
      headers: { 'Authorization': 'Bearer ' + token, 'Accept': 'text/event-stream' },
      credentials: 'same-origin',
      signal: ctrl.signal,
    });
    if (!res.ok || !res.body) throw new Error('SSE HTTP ' + res.status);
    connected = true;
    retryDelay = 2000;
    const reader = res.body.getReader();
    const decoder = new TextDecoder('utf-8');
    let buf = '';
    while (running) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      let idx = buf.indexOf('\n\n');
      let sepLen = 2;
      const crlfIdx = buf.indexOf('\r\n\r\n');
      if (idx === -1 || (crlfIdx !== -1 && crlfIdx < idx)) { idx = crlfIdx; sepLen = 4; }
      while (idx !== -1) {
        const block = buf.slice(0, idx);
        buf = buf.slice(idx + sepLen);
        const lines = block.split(/\r?\n/);
        for (const line of lines) {
          if (line.startsWith('data:')) {
            const payloadStr = line.slice(5).trim();
            if (payloadStr) dispatchData(payloadStr);
          }
        }
        idx = buf.indexOf('\n\n');
        sepLen = 2;
        const c2 = buf.indexOf('\r\n\r\n');
        if (idx === -1 || (c2 !== -1 && c2 < idx)) { idx = c2; sepLen = 4; }
      }
    }
  } catch (_e) {
    // network drop, server restart, or abort
  } finally {
    if (abortCtrl === ctrl) {
      connected = false;
      abortCtrl = null;
    }
  }
  if (running && !retryTimer) {
    retryTimer = setTimeout(() => {
      retryTimer = null;
      if (running) connectOnce();
    }, retryDelay);
    retryDelay = Math.min(retryDelay * 1.5, 15000);
  }
}

export function startRealtime() {
  if (running && (connected || abortCtrl)) return;
  running = true;
  if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
  connectOnce();
}

export function onEvent(type, cb) {
  if (!listeners[type]) listeners[type] = new Set();
  listeners[type].add(cb);
  return () => listeners[type] && listeners[type].delete(cb);
}

export function stopRealtime() {
  running = false;
  connected = false;
  if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
  try { if (abortCtrl) abortCtrl.abort(); } catch {}
  abortCtrl = null;
}
