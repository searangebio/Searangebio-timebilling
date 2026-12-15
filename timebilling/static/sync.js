/* TimeBilling hosted storage adapter.
 * Gives the v3 app the `window.claude.use('db')` interface it already supports
 * (collection(k).onSnapshot / doc(id).set / doc(id).delete), backed by the server API.
 * - Every record carries a server version; writes send the version they were based on.
 * - Changes are applied locally at once and queued (persisted in localStorage), so the app
 *   works offline; the queue uploads in order when the server is reachable.
 * - A 409 (someone else changed it) opens a "pick one" prompt; nothing is overwritten silently.
 * - A 423 (sent invoice) asks before saving the change as a new revision.
 * - Polls for changes every 10 s, so the running timer and edits show on every device.
 */
(function () {
  'use strict';
  const COLLS = ['clients', 'projects', 'retainers', 'entries', 'invoices', 'meta'];
  const LS = { cache: 'timebilling.cache.v1', queue: 'timebilling.queue.v1', since: 'timebilling.since.v1', dev: 'timebilling.device' };
  const ls = { get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
               set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); return true; } catch (e) { return false; } } };
  let device = ls.get(LS.dev, null);
  if (!device) { device = (/Mobi|Android|iPhone/.test(navigator.userAgent) ? 'phone-' : 'desktop-') + Math.random().toString(36).slice(2, 8); ls.set(LS.dev, device); }
  // cache[coll][id] = { sv: serverVersion, data: {...} | null }
  const cache = ls.get(LS.cache, null) || {}; COLLS.forEach(k => { cache[k] = cache[k] || {}; });
  let queue = ls.get(LS.queue, []), since = ls.get(LS.since, 0), csrf = null;
  let state = 'starting', flushing = false, blocked = null, loaded = Object.keys(cache.meta).length + Object.keys(cache.entries).length > 0;
  const listeners = {}; COLLS.forEach(k => { listeners[k] = []; });
  const persist = () => { ls.set(LS.cache, cache); ls.set(LS.queue, queue); ls.set(LS.since, since); };
  const key = (c, id) => c + '/' + id;

  function emit(coll) {
    const docs = Object.entries(cache[coll]).filter(([, r]) => r.data).map(([id, r]) => ({ id, data: () => { const d = Object.assign({}, r.data); delete d.id; return d; } }));
    listeners[coll].forEach(l => { try { l.ok({ docs }); } catch (e) { console.error(e); } });
  }
  const emitAll = () => COLLS.forEach(emit);

  async function api(method, url, body) {
    const h = { 'X-Device': device };
    if (csrf) h['X-CSRF-Token'] = csrf;
    if (body !== undefined) h['Content-Type'] = 'application/json';
    const r = await fetch(url, { method, headers: h, body: body === undefined ? undefined : JSON.stringify(body), credentials: 'same-origin', cache: 'no-store' });
    let j = null; try { j = await r.json(); } catch (e) { }
    return { status: r.status, body: j };
  }

  function enqueue(coll, id, data) {
    const cur = cache[coll][id];
    const prev = queue.find(o => o.coll === coll && o.id === id && !o.sending);
    if (prev) prev.data = data;
    else queue.push({ coll, id, data, base: cur ? cur.sv || 0 : 0, at: Date.now() });
    cache[coll][id] = { sv: cur ? cur.sv || 0 : 0, data: data ? Object.assign({ id }, data) : null };
    persist(); emit(coll); badge(); flush();
  }

  let reviseAllUntil = 0;
  async function flush() {
    if (flushing || blocked || !csrf) return;
    flushing = true;
    try {
      while (queue.length) {
        const op = queue[0]; op.sending = true;
        const url = '/api/records/' + encodeURIComponent(op.coll) + '/' + encodeURIComponent(op.id);
        let r;
        try { r = op.data ? await api('PUT', url, { data: op.data, baseVersion: op.base, revise: !!op.revise }) : await api('DELETE', url, { baseVersion: op.base, revise: !!op.revise }); }
        catch (e) { op.sending = false; setState('offline'); break; }
        if (r.status === 200) {
          queue.shift();
          const later = queue.some(o => o.coll === op.coll && o.id === op.id);
          const rec = r.body || {};
          if (later) { queue.filter(o => o.coll === op.coll && o.id === op.id).forEach(o => { o.base = rec.version; }); cache[op.coll][op.id].sv = rec.version; }
          else cache[op.coll][op.id] = { sv: rec.version || 0, data: rec.deleted ? null : rec.data };
          persist(); setState('online');
          continue;
        }
        op.sending = false;
        if (r.status === 401) { csrf = null; setState('signedout'); break; }
        if (r.status === 409 && r.body && r.body.error === 'conflict') { blocked = op; await resolveConflict(op, r.body.current); blocked = null; continue; }
        if (r.status === 423) {
          if (Date.now() < reviseAllUntil || await askRevision(op, r.body)) { op.revise = true; continue; }
          dropOp(op, r.body.current); continue;
        }
        if (r.status === 400) { console.error('Rejected change', op, r.body); dropOp(op, null); toast('A change was rejected by the server: ' + ((r.body && r.body.error) || 'bad request')); continue; }
        setState('offline'); break; // 5xx etc: retry later
      }
    } finally { flushing = false; persist(); badge(); }
  }
  function dropOp(op, current) {
    queue = queue.filter(o => o !== op);
    if (current !== undefined && current !== null) cache[op.coll][op.id] = { sv: current.version, data: current.deleted ? null : current.data };
    persist(); emit(op.coll);
  }

  // ---------------------------------------------------------------- prompts
  function modal(title, html, buttons) {
    return new Promise(res => {
      const w = document.createElement('div');
      w.setAttribute('style', 'position:fixed;inset:0;background:#0007;z-index:99999;display:grid;place-items:center;padding:16px');
      w.innerHTML = '<div style="background:#fff;color:#14262b;max-width:640px;width:100%;max-height:85vh;overflow:auto;border-radius:10px;padding:20px;font:14px system-ui,sans-serif"><h3 style="margin-top:0">' + esc(title) + '</h3>' + html + '<div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap;margin-top:16px"></div></div>';
      const bar = w.querySelector('div > div:last-child');
      buttons.forEach(([label, val, primary]) => { const b = document.createElement('button'); b.textContent = label; b.setAttribute('style', 'padding:10px 14px;border-radius:6px;border:1px solid #14262b;cursor:pointer;' + (primary ? 'background:#14262b;color:#fff' : 'background:#fff')); b.onclick = () => { w.remove(); res(val); }; bar.appendChild(b); });
      document.body.appendChild(w);
    });
  }
  const esc = s => String(s == null ? '' : s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const short = v => { const s = v === undefined ? '(none)' : JSON.stringify(v); return s.length > 90 ? s.slice(0, 87) + '…' : s; };
  function diffTable(a, b) {
    const ks = Array.from(new Set(Object.keys(a || {}).concat(Object.keys(b || {})))).filter(k => k !== 'id' && JSON.stringify((a || {})[k]) !== JSON.stringify((b || {})[k]));
    if (!ks.length) return '<p>No field differences.</p>';
    return '<table style="width:100%;border-collapse:collapse;font-size:12px"><tr><th align=left>Field</th><th align=left>This device</th><th align=left>Saved on server</th></tr>' +
      ks.map(k => '<tr><td style="border-top:1px solid #ddd;padding:4px"><b>' + esc(k) + '</b></td><td style="border-top:1px solid #ddd;padding:4px">' + esc(short((a || {})[k])) + '</td><td style="border-top:1px solid #ddd;padding:4px">' + esc(short((b || {})[k])) + '</td></tr>').join('') + '</table>';
  }
  const label = (coll, d) => coll === 'meta' && d && d.id === 'timer' ? 'the running timer' : (coll.replace(/s$/, '') + ' ' + ((d && (d.number || d.name || d.date)) || ''));
  async function resolveConflict(op, current) {
    const theirs = current && !current.deleted ? current.data : null;
    const pick = await modal('Changed on another device',
      '<p>' + esc(label(op.coll, op.data || theirs)) + ' was changed somewhere else since this device last synced. Which version do you want to keep?</p>' +
      (op.data && theirs ? diffTable(op.data, theirs) : '<p>' + (op.data ? 'It was deleted on the other device.' : 'You deleted it here, but it was edited on the other device.') + '</p>'),
      [['Keep the saved version', 'theirs'], ['Keep this device\'s version', 'mine', true]]);
    if (pick === 'mine') op.base = current ? current.version : 0;
    else dropOp(op, current || { version: 0, deleted: true });
  }
  async function askRevision(op, body) {
    const d = (body && body.current && body.current.data) || {};
    const pick = await modal('Invoice ' + (d.number || '') + ' was already sent',
      '<p>This change affects what the client received (' + esc((body.fields || []).join(', ')) + '). Save it as a <b>new revision</b>? The sent version is kept in the history.</p>',
      [['Cancel the change', false], ['Save as new revision', true, true]]);
    if (pick) reviseAllUntil = Date.now() + 10000; // a restore/import may touch several invoices at once
    return pick;
  }
  function toast(msg) { const t = document.getElementById('toast'); if (t) { t.textContent = msg; t.classList.add('show'); setTimeout(() => t.classList.remove('show'), 4000); } else console.warn(msg); }

  // ---------------------------------------------------------------- polling
  async function pull() {
    if (!csrf) {
      try { const r = await api('GET', '/api/me'); if (r.status === 401) return setState('signedout'); if (r.status !== 200) return setState('offline'); if (r.body && r.body.termsAccepted === false) { location.href = '/terms'; return; } csrf = r.body.csrf; }
      catch (e) { return setState('offline'); }
    }
    let r; try { r = await api('GET', '/api/changes?since=' + since); } catch (e) { return setState('offline'); }
    if (r.status === 401) { csrf = null; return setState('signedout'); }
    if (r.status === 403 && r.body && r.body.error === 'terms_required') { location.href = '/terms'; return; }
    if (r.status !== 200) return setState('offline');
    const touched = new Set();
    (r.body.records || []).forEach(rec => {
      if (!cache[rec.coll]) return;
      if (queue.some(o => o.coll === rec.coll && o.id === rec.id)) return; // local change pending; the server will flag a conflict if needed
      cache[rec.coll][rec.id] = { sv: rec.version, data: rec.deleted ? null : rec.data }; touched.add(rec.coll);
    });
    since = r.body.seq; persist(); setState('online');
    if (!loaded) { loaded = true; emitAll(); } else touched.forEach(emit);
    flush();
  }
  function setState(s) { state = s; badge(); }
  function badge() {
    let b = document.getElementById('timebilling-badge');
    if (!b) { if (!document.body) return; b = document.createElement('a'); b.id = 'timebilling-badge'; b.href = '/admin'; }
    // Normal and warning states sit in the page footer so they never cover content; urgent states (offline, signed out) float so they are seen.
    const slot = document.getElementById('tb-badge-slot'), urgent = state === 'signedout' || state === 'offline' || !slot;
    const base = 'font:12px system-ui,sans-serif;padding:5px 10px;border-radius:999px;text-decoration:none;box-shadow:0 1px 4px #0003;';
    b.setAttribute('style', base + (urgent ? 'position:fixed;left:10px;bottom:10px;z-index:9999' : 'display:inline-block'));
    const parent = urgent ? document.body : slot;
    if (b.parentNode !== parent) parent.appendChild(b);
    const n = queue.length;
    const [txt, bg] = state === 'signedout' ? ['Signed out: ' + n + ' change(s) kept on this device. Tap to sign in', '#a33']
      : state === 'offline' ? ['Offline' + (n ? ': ' + n + ' change(s) waiting' : ''), '#b7791f']
      : n ? ['Saving ' + n + '…', '#555'] : backupWarn ? [backupWarn, '#b7791f'] : ['Synced', '#2f6f4f'];
    b.textContent = txt; b.style.background = bg; b.style.color = '#fff';
    b.href = state === 'signedout' ? '/login' : '/admin';
  }
  let backupWarn = '', serverBackup = null;
  async function checkBackups() {
    try {
      const r = await api('GET', '/api/status'); if (r.status !== 200) return;
      const s = r.body, ok = s.backupOk, rt = s.restoreTest;
      serverBackup = { driveConnected: !!s.driveConnected, lastOkAt: ok ? ok.at : null };
      const age = ok ? (Date.now() - Date.parse(ok.at)) / 864e5 : null;
      backupWarn = !s.driveConnected ? 'Backups: Drive not connected' : age == null ? 'No server backup yet' : age > 2 ? 'Last backup ' + Math.floor(age) + ' days ago' : rt && !rt.ok ? 'Restore test failed' : '';
      badge();
      window.dispatchEvent(new Event('tb-backup-status'));
    } catch (e) { }
  }

  // ---------------------------------------------------------------- the db interface the app uses
  const db = {
    collection(coll) {
      if (!cache[coll]) throw new Error('Unknown collection ' + coll);
      return {
        onSnapshot(ok, err) { listeners[coll].push({ ok, err }); if (loaded) setTimeout(() => emit(coll), 0); return () => { listeners[coll] = listeners[coll].filter(l => l.ok !== ok); }; },
        doc(id) { return { set: async body => enqueue(coll, id, Object.assign({}, body)), delete: async () => enqueue(coll, id, null) }; }
      };
    }
  };
  window.claude = window.claude || {};
  window.claude.use = async name => (name === 'db' ? db : null);
  window.TB = { backupStatus: () => serverBackup, flush, pull, request: api, state: () => state, queue: () => queue.slice(), device };

  // first load: if nothing is cached and the server can't be reached, show an empty app rather than hang
  pull().then(() => { if (!loaded) { loaded = true; emitAll(); } checkBackups(); });
  setInterval(() => { if (document.visibilityState === 'visible') pull(); }, 10000);
  setInterval(checkBackups, 30 * 60000);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') pull(); });
  window.addEventListener('online', pull);
  window.addEventListener('DOMContentLoaded', badge);
  if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => { });
})();
