import os
import sqlite3
import time


class Busy(Exception):
    pass


class InvalidLease(Exception):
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
    def _connect(self):
        if self.use_pg:
            url = self.db_url
            if 'sslmode=' not in url:
                url += ('&' if '?' in url else '?') + 'sslmode=require'
            return self._psycopg.connect(url, row_factory=self._dict_row, autocommit=True)
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        return conn
        if self.use_pg:
            return self._psycopg.connect(self.db_url, row_factory=self._dict_row)
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA journal_mode=WAL')
        return conn

    def _q(self, sql):
        return sql.replace('?', '%s') if self.use_pg else sql

    def _init_db(self):
        with self._connect() as conn:
            conn.execute('''
                CREATE TABLE IF NOT EXISTS leases (
                    resource TEXT PRIMARY KEY,
                    owner TEXT NOT NULL,
                    token INTEGER NOT NULL,
                    expires_at REAL NOT NULL
                )
            ''')
            conn.execute('''
                CREATE TABLE IF NOT EXISTS counters (
                    name TEXT PRIMARY KEY,
                    val INTEGER NOT NULL
                )
            ''')
            conn.execute(self._q('''
                INSERT INTO counters (name, val) VALUES ('token', 0)
                ON CONFLICT(name) DO NOTHING
            '''))
            conn.execute('''
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    at REAL NOT NULL,
                    kind TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    token INTEGER,
                    detail TEXT
                )
            ''' if not self.use_pg else '''
                CREATE TABLE IF NOT EXISTS events (
                    id SERIAL PRIMARY KEY,
                    at DOUBLE PRECISION NOT NULL,
                    kind TEXT NOT NULL,
                    resource TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    token INTEGER,
                    detail TEXT
                )
            ''')
            conn.execute('''
                CREATE TABLE IF NOT EXISTS demo_state (
                    resource TEXT PRIMARY KEY,
                    last_token INTEGER NOT NULL,
                    owner TEXT NOT NULL,
                    value TEXT NOT NULL
                )
            ''')

    def _log(self, conn, kind, resource, owner, token=None, detail=''):
        conn.execute(
            self._q('INSERT INTO events (at, kind, resource, owner, token, detail) VALUES (?, ?, ?, ?, ?, ?)'),
            (time.time(), kind, resource, owner, token, detail),
        )

    def record_blocked(self, resource, owner, token=None, reason=''):
        with self._connect() as conn:
            self._log(conn, 'BLOCKED', resource, owner, token, reason)

    def acquire(self, resource, owner, ttl=5.0):
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                self._q('SELECT owner, token, expires_at FROM leases WHERE resource = ?'),
                (resource,),
            ).fetchone()
            if row and row['expires_at'] > now and row['owner'] != owner:
                raise Busy(f"Resource '{resource}' is already leased by '{row['owner']}'")
            conn.execute(self._q("UPDATE counters SET val = val + 1 WHERE name = 'token'"))
            token = conn.execute(self._q("SELECT val FROM counters WHERE name = 'token'")).fetchone()['val']
            expires_at = now + float(ttl)
            conn.execute(
                self._q('''
                    INSERT INTO leases (resource, owner, token, expires_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(resource) DO UPDATE SET
                        owner = excluded.owner,
                        token = excluded.token,
                        expires_at = excluded.expires_at
                '''),
                (resource, owner, token, expires_at),
            )
            self._log(conn, 'ACQUIRE', resource, owner, token, f'ttl={ttl}s')
            return {'ok': True, 'resource': resource, 'owner': owner, 'token': token, 'expires_at': expires_at}

    def release(self, resource, owner, token):
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                self._q('SELECT owner, token, expires_at FROM leases WHERE resource = ?'),
                (resource,),
            ).fetchone()
            if not row or row['owner'] != owner or row['token'] != token or row['expires_at'] <= now:
                raise InvalidLease('Lease expired or invalid fencing token')
            conn.execute(self._q('DELETE FROM leases WHERE resource = ?'), (resource,))
            self._log(conn, 'RELEASE', resource, owner, token)
            return {'ok': True, 'resource': resource, 'owner': owner, 'token': token}

    def write_demo(self, resource, owner, token, value):
        now = time.time()
        with self._connect() as conn:
            row = conn.execute(
                self._q('SELECT owner, token, expires_at FROM leases WHERE resource = ?'),
                (resource,),
            ).fetchone()
            if not row or row['owner'] != owner or row['token'] != token or row['expires_at'] <= now:
                raise InvalidLease('Stale fencing token or expired lease rejected')
            state = conn.execute(
                self._q('SELECT last_token FROM demo_state WHERE resource = ?'),
                (resource,),
            ).fetchone()
            if state and token < state['last_token']:
                raise InvalidLease(f"Fencing token {token} older than {state['last_token']}")
            conn.execute(
                self._q('''
                    INSERT INTO demo_state (resource, last_token, owner, value)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(resource) DO UPDATE SET
                        last_token = excluded.last_token,
                        owner = excluded.owner,
                        value = excluded.value
                '''),
                (resource, token, owner, value),
            )
            self._log(conn, 'FENCED_WRITE', resource, owner, token, value)
            return {'ok': True, 'resource': resource, 'token': token, 'value': value}

    def events(self, limit=50):
        with self._connect() as conn:
            rows = conn.execute(
                self._q('SELECT at, kind, resource, owner, token, detail FROM events ORDER BY id DESC LIMIT ?'),
                (limit,),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]
