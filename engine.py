import hashlib
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager


class Busy(Exception):
    pass


class InvalidLease(Exception):
    pass


class QuotaExceeded(Exception):
    pass


class Engine:
    def __init__(self, db_path='turnstile.db'):
        self.db_url = os.environ.get('DATABASE_URL', '').strip()
        self.use_pg = self.db_url.startswith(('postgres://', 'postgresql://'))
        if self.use_pg:
            import psycopg
            from psycopg.rows import dict_row
            self._psycopg = psycopg
            self._dict_row = dict_row
        else:
            self.db_path = db_path
        self._init_db()

    @contextmanager
    def _tx(self):
        if self.use_pg:
            url = self.db_url
            if 'sslmode=' not in url:
                url += ('&' if '?' in url else '?') + 'sslmode=require'
            conn = self._psycopg.connect(url, row_factory=self._dict_row)
            try:
                with conn.transaction():
                    yield conn
            finally:
                conn.close()
        else:
            conn = sqlite3.connect(self.db_path, timeout=10.0, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('BEGIN IMMEDIATE')
            try:
                yield conn
                conn.execute('COMMIT')
            except Exception:
                conn.execute('ROLLBACK')
                raise
            finally:
                conn.close()

    def _q(self, sql):
        return sql.replace('?', '%s') if self.use_pg else sql

    def _for_update(self):
        return ' FOR UPDATE' if self.use_pg else ''

    def _hash_key(self, raw_key):
        return hashlib.sha256(raw_key.encode('utf-8')).hexdigest()

    def _init_db(self):
        with self._tx() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS workspaces (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    key_hash TEXT UNIQUE NOT NULL,
                    plan TEXT NOT NULL DEFAULT 'free',
                    monthly_limit INTEGER NOT NULL DEFAULT 1000,
                    locks_used INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS leases_v2 (
                    tenant_id TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    token INTEGER NOT NULL,
                    expires_at REAL NOT NULL,
                    PRIMARY KEY (tenant_id, resource)
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS counters (
                    name TEXT PRIMARY KEY,
                    val INTEGER NOT NULL
                )
            """)
            conn.execute(self._q("""
                INSERT INTO counters (name, val) VALUES ('token', 0)
                ON CONFLICT(name) DO NOTHING
            """))
            conn.execute("""
                CREATE TABLE IF NOT EXISTS events_v2 (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    at REAL NOT NULL,
                    kind TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    token INTEGER,
                    detail TEXT
                )
            """ if not self.use_pg else """
                CREATE TABLE IF NOT EXISTS events_v2 (
                    id SERIAL PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    at DOUBLE PRECISION NOT NULL,
                    kind TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    token INTEGER,
                    detail TEXT
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS demo_state_v2 (
                    tenant_id TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    last_token INTEGER NOT NULL,
                    owner TEXT NOT NULL,
                    value TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, resource)
                )
            """)

    def create_workspace(self, name):
        clean_name = (name or 'default-workspace').strip()[:60]
        tenant_id = 'ws_' + secrets.token_hex(6)
        raw_key = 'ts_live_' + secrets.token_urlsafe(24)
        key_hash = self._hash_key(raw_key)
        with self._tx() as conn:
            conn.execute(
                self._q("""
                    INSERT INTO workspaces (id, name, key_hash, plan, monthly_limit, locks_used, created_at)
                    VALUES (?, ?, ?, 'free', 1000, 0, ?)
                """),
                (tenant_id, clean_name, key_hash, time.time()),
            )
        return {
            'ok': True,
            'workspace_id': tenant_id,
            'name': clean_name,
            'api_key': raw_key,
            'plan': 'free',
            'monthly_limit': 1000,
        }

    def resolve_workspace(self, raw_key):
        if not raw_key:
            return None
        key_hash = self._hash_key(raw_key)
        with self._tx() as conn:
            row = conn.execute(
                self._q('SELECT id, name, plan, monthly_limit, locks_used FROM workspaces WHERE key_hash = ?'),
                (key_hash,),
            ).fetchone()
            return dict(row) if row else None

    def _log(self, conn, tenant_id, kind, resource, owner, token=None, detail=''):
        conn.execute(
            self._q('INSERT INTO events_v2 (tenant_id, at, kind, resource, owner, token, detail) VALUES (?, ?, ?, ?, ?, ?, ?)'),
            (tenant_id, time.time(), kind, resource, owner, token, detail),
        )

    def record_blocked(self, resource, owner, token=None, reason='', tenant_id='demo'):
        with self._tx() as conn:
            self._log(conn, tenant_id, 'BLOCKED', resource, owner, token, reason)

    def acquire(self, resource, owner, ttl=5.0, tenant_id='demo'):
        with self._tx() as conn:
            if tenant_id != 'demo':
                ws = conn.execute(
                    self._q(f'SELECT plan, monthly_limit, locks_used FROM workspaces WHERE id = ?{self._for_update()}'),
                    (tenant_id,),
                ).fetchone()
                if ws and ws['locks_used'] >= ws['monthly_limit']:
                    raise QuotaExceeded(f"Monthly free limit ({ws['monthly_limit']} locks) reached. Upgrade to Turnstile Pro.")
                if ws:
                    conn.execute(
                        self._q('UPDATE workspaces SET locks_used = locks_used + 1 WHERE id = ?'),
                        (tenant_id,),
                    )

            now = time.time()
            row = conn.execute(
                self._q(f'SELECT owner, token, expires_at FROM leases_v2 WHERE tenant_id = ? AND resource = ?{self._for_update()}'),
                (tenant_id, resource),
            ).fetchone()
            if row and row['expires_at'] > now and row['owner'] != owner:
                raise Busy(f"Resource '{resource}' is already leased by '{row['owner']}'")
            token = conn.execute(
                self._q("UPDATE counters SET val = val + 1 WHERE name = 'token' RETURNING val")
            ).fetchone()['val']
            expires_at = now + float(ttl)
            conn.execute(
                self._q("""
                    INSERT INTO leases_v2 (tenant_id, resource, owner, token, expires_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(tenant_id, resource) DO UPDATE SET
                        owner = excluded.owner,
                        token = excluded.token,
                        expires_at = excluded.expires_at
                """),
                (tenant_id, resource, owner, token, expires_at),
            )
            self._log(conn, tenant_id, 'ACQUIRE', resource, owner, token, f'ttl={ttl}s')
            return {'ok': True, 'workspace_id': tenant_id, 'resource': resource, 'owner': owner, 'token': token, 'expires_at': expires_at}

    def release(self, resource, owner, token, tenant_id='demo'):
        with self._tx() as conn:
            now = time.time()
            row = conn.execute(
                self._q(f'SELECT owner, token, expires_at FROM leases_v2 WHERE tenant_id = ? AND resource = ?{self._for_update()}'),
                (tenant_id, resource),
            ).fetchone()
            if not row or row['owner'] != owner or row['token'] != token or row['expires_at'] <= now:
                raise InvalidLease('Lease expired or invalid fencing token')
            conn.execute(self._q('DELETE FROM leases_v2 WHERE tenant_id = ? AND resource = ?'), (tenant_id, resource))
            self._log(conn, tenant_id, 'RELEASE', resource, owner, token)
            return {'ok': True, 'workspace_id': tenant_id, 'resource': resource, 'owner': owner, 'token': token}

    def write_demo(self, resource, owner, token, value, tenant_id='demo'):
        with self._tx() as conn:
            now = time.time()
            row = conn.execute(
                self._q(f'SELECT owner, token, expires_at FROM leases_v2 WHERE tenant_id = ? AND resource = ?{self._for_update()}'),
                (tenant_id, resource),
            ).fetchone()
            if not row or row['owner'] != owner or row['token'] != token or row['expires_at'] <= now:
                raise InvalidLease('Stale fencing token or expired lease rejected')
            state = conn.execute(
                self._q(f'SELECT last_token FROM demo_state_v2 WHERE tenant_id = ? AND resource = ?{self._for_update()}'),
                (tenant_id, resource),
            ).fetchone()
            if state and token < state['last_token']:
                raise InvalidLease(f"Fencing token {token} older than {state['last_token']}")
            conn.execute(
                self._q("""
                    INSERT INTO demo_state_v2 (tenant_id, resource, last_token, owner, value)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(tenant_id, resource) DO UPDATE SET
                        last_token = excluded.last_token,
                        owner = excluded.owner,
                        value = excluded.value
                """),
                (tenant_id, resource, token, owner, value),
            )
            self._log(conn, tenant_id, 'FENCED_WRITE', resource, owner, token, value)
            return {'ok': True, 'workspace_id': tenant_id, 'resource': resource, 'token': token, 'value': value}

    def events(self, limit=50, tenant_id='demo'):
        with self._tx() as conn:
            rows = conn.execute(
                self._q('SELECT at, kind, resource, owner, token, detail FROM events_v2 WHERE tenant_id = ? ORDER BY id DESC LIMIT ?'),
                (tenant_id, limit),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]
