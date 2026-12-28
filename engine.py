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
