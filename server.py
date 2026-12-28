from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import time
from urllib.parse import parse_qs, urlparse

from engine import Busy, Engine, InvalidLease, QuotaExceeded

engine = Engine()
MASTER_API_KEY = os.environ.get('TURNSTILE_API_KEY', '').strip()

DASHBOARD_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Turnstile Cloud — AI Agent Execution Locks & Fencing Tokens</title>
  <style>
    body { font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; background: #0b0f19; color: #e2e8f0; margin: 0; padding: 28px; }
    .wrap { max-width: 1020px; margin: 0 auto; }
    .top { display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px; margin-bottom: 20px; }
    h1 { margin: 0; font-size: 24px; color: #f8fafc; }
    .sub { color: #94a3b8; font-size: 14px; margin-top: 4px; }
    .badge { background: #064e3b; color: #34d399; padding: 6px 12px; border-radius: 999px; font-size: 12px; font-weight: 600; }
    .panel { background: #111827; border: 1px solid #1f2937; border-radius: 12px; padding: 18px; margin-bottom: 20px; }
    .panel h2 { margin: 0 0 8px 0; font-size: 16px; color: #f8fafc; }
    .row { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }
    input { background: #0b0f19; border: 1px solid #374151; color: #f8fafc; padding: 9px 12px; border-radius: 8px; font-size: 13px; min-width: 220px; }
    button { background: #2563eb; color: white; border: none; padding: 9px 15px; border-radius: 8px; font-weight: 600; font-size: 13px; cursor: pointer; }
    button:hover { background: #1d4ed8; }
    button.sec { background: #1f2937; border: 1px solid #374151; }
    button.sec:hover { background: #374151; }
    .keybox { margin-top: 12px; background: #064e3b33; border: 1px solid #059669; padding: 12px; border-radius: 8px; font-family: ui-monospace, monospace; font-size: 13px; color: #6ee7b7; display: none; word-break: break-all; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 14px; margin-bottom: 20px; }
    .card { background: #111827; border: 1px solid #1f2937; border-radius: 12px; padding: 16px; }
    .label { color: #94a3b8; font-size: 12px; text-transform: uppercase; letter-spacing: 0.05em; }
    .val { font-size: 26px; font-weight: 700; margin-top: 6px; color: #f8fafc; }
    table { width: 100%; border-collapse: collapse; background: #111827; border-radius: 12px; overflow: hidden; border: 1px solid #1f2937; }
    th, td { text-align: left; padding: 11px 14px; border-bottom: 1px solid #1f2937; font-size: 13px; }
    th { background: #161f33; color: #94a3b8; font-weight: 600; }
    .kind { padding: 3px 8px; border-radius: 6px; font-weight: 600; font-size: 11px; }
    .ACQUIRE { background: #1e3a8a; color: #93c5fd; }
    .BLOCKED { background: #7f1d1d; color: #fca5a5; }
    .FENCED_WRITE { background: #064e3b; color: #6ee7b7; }
    .RELEASE { background: #374151; color: #d1d5db; }
    code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12px; color: #cbd5e1; }
  </style>
</head>
<body>
  <div class="wrap">
    <div class="top">
      <div>
        <h1>Turnstile Cloud — AI Agent Control Plane</h1>
        <div class="sub">Runtime execution locks &amp; monotonic fencing tokens for LangGraph, CrewAI &amp; MCP tools</div>
      </div>
      <div style="display:flex; gap:10px; align-items:center;">
        <span class="badge" id="ws-badge">Workspace: Public Demo</span>
        <button id="sim-btn" onclick="runSim()">Simulate Agent Collision</button>
      </div>
    </div>

    <div class="panel">
      <h2>Self-Serve Developer API Key (1,000 Free Locks / Month)</h2>
      <div class="sub" style="margin-bottom:12px;">Create an isolated workspace key (ts_live_...) or paste an existing key to inspect your private agent logs.</div>
      <div class="row">
        <input id="ws-name" placeholder="Workspace name (e.g. my-langgraph-app)" />
        <button onclick="createKey()">Generate Free API Key</button>
        <input id="active-key" placeholder="Paste ts_live_... key to filter logs" onchange="saveKey()" />
        <button class="sec" onclick="clearKey()">View Public Demo</button>
      </div>
      <div class="keybox" id="new-key-box"></div>
    </div>

    <div class="grid">
      <div class="card"><div class="label">Recorded Events</div><div class="val" id="m-total">0</div></div>
      <div class="card"><div class="label">Collisions Blocked</div><div class="val" id="m-blocked" style="color:#f87171;">0</div></div>
      <div class="card"><div class="label">Safe Fenced Writes</div><div class="val" id="m-writes" style="color:#34d399;">0</div></div>
      <div class="card"><div class="label">Monthly Quota</div><div class="val" id="m-quota">Demo</div></div>
    </div>

    <table>
      <thead>
        <tr><th>Time</th><th>Event</th><th>Resource</th><th>Agent / Owner</th><th>Fencing Token</th><th>Detail</th></tr>
      </thead>
      <tbody id="rows"></tbody>
    </table>
  </div>

  <script>
    const stored = localStorage.getItem('ts_api_key') || '';
    document.getElementById('active-key').value = stored;

    function authHeaders() {
      const k = document.getElementById('active-key').value.trim();
      return k ? { 'Content-Type': 'application/json', 'Authorization': 'Bearer ' + k } : { 'Content-Type': 'application/json' };
    }

    function saveKey() {
      localStorage.setItem('ts_api_key', document.getElementById('active-key').value.trim());
      refresh();
    }

    function clearKey() {
      document.getElementById('active-key').value = '';
      localStorage.removeItem('ts_api_key');
      refresh();
    }

    async function createKey() {
      const name = document.getElementById('ws-name').value.trim() || 'my-agent-workspace';
      const r = await fetch('/workspaces', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name })
      });
      const data = await r.json();
      if (data.api_key) {
        const box = document.getElementById('new-key-box');
        box.style.display = 'block';
        box.textContent = 'Save this key now (shown once): ' + data.api_key + '  |  pip install turnstile-sdk';
        document.getElementById('active-key').value = data.api_key;
        saveKey();
      }
    }

    async function refresh() {
      try {
        const r = await fetch('/events?limit=25', { headers: authHeaders() });
        const data = await r.json();
        const evs = data.events || [];
        document.getElementById('m-total').textContent = evs.length;
        document.getElementById('m-blocked').textContent = evs.filter(e => e.kind === 'BLOCKED').length;
        document.getElementById('m-writes').textContent = evs.filter(e => e.kind === 'FENCED_WRITE').length;

        if (data.workspace) {
          document.getElementById('ws-badge').textContent = 'Workspace: ' + data.workspace.name + ' (' + data.workspace.plan + ')';
          document.getElementById('m-quota').textContent = data.workspace.locks_used + ' / ' + data.workspace.monthly_limit;
        } else {
          document.getElementById('ws-badge').textContent = 'Workspace: Public Demo';
          document.getElementById('m-quota').textContent = 'Demo';
        }

        const tbody = document.getElementById('rows');
        tbody.innerHTML = evs.slice().reverse().map(e => {
          const t = new Date(e.at * 1000).toLocaleTimeString();
          return '<tr><td>' + t + '</td><td><span class="kind ' + e.kind + '">' + e.kind + '</span></td><td><code>' + e.resource + '</code></td><td><code>' + e.owner + '</code></td><td>' + (e.token ? '#' + e.token : '-') + '</td><td>' + (e.detail || '') + '</td></tr>';
        }).join('');
      } catch (err) {}
    }

    async function runSim() {
      const btn = document.getElementById('sim-btn');
      btn.disabled = true;
      btn.textContent = 'Simulating...';
      try {
        await fetch('/simulate', { method: 'POST', headers: authHeaders() });
        await refresh();
      } finally {
        btn.disabled = false;
        btn.textContent = 'Simulate Agent Collision';
      }
    }

    refresh();
    setInterval(refresh, 3000);
  </script>
</body>
</html>
"""
def run_collision_demo(tenant_id='demo'):
    res = f'stripe:refund:cust_{int(time.time()) % 10000}'
    lease = engine.acquire(res, 'agent-alpha', ttl=5.0, tenant_id=tenant_id)
    token = lease['token']
    try:
        engine.acquire(res, 'agent-beta-duplicate', ttl=5.0, tenant_id=tenant_id)
    except Busy as exc:
        engine.record_blocked(res, 'agent-beta-duplicate', token=token, reason=str(exc), tenant_id=tenant_id)
    engine.write_demo(res, 'agent-alpha', token, 'refund_$500_ok', tenant_id=tenant_id)
    engine.release(res, 'agent-alpha', token, tenant_id=tenant_id)

def seed_if_empty():
    try:
        if not engine.events(limit=1, tenant_id='demo'):
            run_collision_demo('demo')
    except Exception:
        pass

class Handler(BaseHTTPRequestHandler):
    def _send_json(self, code, payload):
        body = json.dumps(payload).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, html):
        body = html.encode('utf-8')
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        length = int(self.headers.get('Content-Length', '0'))
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length).decode('utf-8'))

    def _resolve_context(self):
        auth = self.headers.get('Authorization', '').strip()
        token = auth[7:].strip() if auth.startswith('Bearer ') else ''
        if MASTER_API_KEY and token == MASTER_API_KEY:
            return 'demo', None, True
        if token.startswith('ts_live_'):
            ws = engine.resolve_workspace(token)
            if not ws:
                return None, None, False
            return ws['id'], ws, True
        if MASTER_API_KEY:
            return None, None, False
        return 'demo', None, True

    def log_message(self, fmt, *args):
        return

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == '/':
            return self._send_html(DASHBOARD_HTML)
        if parsed.path == '/health':
            return self._send_json(200, {'ok': True, 'postgres': engine.use_pg, 'multi_tenant': True})
        if parsed.path == '/events':
            tenant_id, ws, ok = self._resolve_context()
            if not ok:
                return self._send_json(401, {'ok': False, 'error': 'Invalid API key'})
            qs = parse_qs(parsed.query)
            limit = min(int(qs.get('limit', ['50'])[0]), 200)
            return self._send_json(200, {'ok': True, 'workspace': ws, 'events': engine.events(limit=limit, tenant_id=tenant_id)})
        return self._send_json(404, {'ok': False, 'error': 'Not found'})

    def do_POST(self):
        parsed = urlparse(self.path)
        try:
            data = self._read_json()
        except Exception:
            return self._send_json(400, {'ok': False, 'error': 'Invalid JSON'})

        if parsed.path == '/workspaces':
            res = engine.create_workspace(data.get('name', 'default-workspace'))
            return self._send_json(201, res)

        tenant_id, ws, ok = self._resolve_context()
        if not ok:
            return self._send_json(401, {'ok': False, 'error': 'Invalid API key'})

        if parsed.path == '/simulate':
            run_collision_demo(tenant_id=tenant_id)
            return self._send_json(200, {'ok': True, 'workspace': ws})

        if parsed.path == '/acquire':
            resource = data.get('resource')
            owner = data.get('owner')
            ttl = float(data.get('ttl', 5.0))
            if not resource or not owner:
                return self._send_json(400, {'ok': False, 'error': 'resource and owner required'})
            try:
                return self._send_json(200, engine.acquire(resource, owner, ttl=ttl, tenant_id=tenant_id))
            except QuotaExceeded as exc:
                return self._send_json(402, {'ok': False, 'error': str(exc)})
            except Busy as exc:
                engine.record_blocked(resource, owner, reason=str(exc), tenant_id=tenant_id)
                return self._send_json(409, {'ok': False, 'error': str(exc)})

        if parsed.path == '/release':
            resource = data.get('resource')
            owner = data.get('owner')
            token = data.get('token')
            if not resource or not owner or token is None:
                return self._send_json(400, {'ok': False, 'error': 'resource, owner, and token required'})
            try:
                return self._send_json(200, engine.release(resource, owner, int(token), tenant_id=tenant_id))
            except InvalidLease as exc:
                return self._send_json(409, {'ok': False, 'error': str(exc)})

        if parsed.path == '/demo-write':
            resource = data.get('resource')
            owner = data.get('owner')
            token = data.get('token')
            value = data.get('value', '')
            if not resource or not owner or token is None:
                return self._send_json(400, {'ok': False, 'error': 'resource, owner, and token required'})
            try:
                return self._send_json(200, engine.write_demo(resource, owner, int(token), str(value), tenant_id=tenant_id))
            except InvalidLease as exc:
                engine.record_blocked(resource, owner, token=int(token), reason=str(exc), tenant_id=tenant_id)
                return self._send_json(409, {'ok': False, 'error': str(exc)})

        return self._send_json(404, {'ok': False, 'error': 'Not found'})

if __name__ == '__main__':
    seed_if_empty()
    port = int(os.environ.get('PORT', '8765'))
    server = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    print(f'Turnstile Cloud server running on http://0.0.0:{port} (postgres={engine.use_pg})', flush=True)
    server.serve_forever()
