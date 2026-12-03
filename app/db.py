"""Conexão SQLite e schema. Consultas sempre parametrizadas."""
from __future__ import annotations

import os
import sqlite3

from flask import Flask, g

SCHEMA = """
CREATE TABLE IF NOT EXISTS payments (
    id               TEXT PRIMARY KEY,
    idempotency_key  TEXT UNIQUE,
    request_hash     TEXT NOT NULL,
    amount_cents     INTEGER NOT NULL CHECK (amount_cents > 0),
    currency         TEXT NOT NULL,
    method           TEXT NOT NULL,
    status           TEXT NOT NULL CHECK (status IN
        ('pending','approved','declined','failed','cancelled','refunded','expired')),
    description      TEXT,
    reference        TEXT,
    customer_name    TEXT,
    customer_email   TEXT,
    gateway_id       TEXT,
    gateway_status   TEXT,
    pix_code         TEXT,
    failure_reason   TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_payments_status_created ON payments (status, created_at);
CREATE INDEX IF NOT EXISTS idx_payments_created ON payments (created_at);
CREATE INDEX IF NOT EXISTS idx_payments_reference ON payments (reference);

CREATE TABLE IF NOT EXISTS payment_events (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    payment_id   TEXT NOT NULL REFERENCES payments (id) ON DELETE CASCADE,
    from_status  TEXT,
    to_status    TEXT NOT NULL,
    source       TEXT NOT NULL,
    detail       TEXT,
    created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_payment ON payment_events (payment_id, id);
"""


def connect(path: str) -> sqlite3.Connection:
    if path != ":memory:":
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(path: str) -> None:
    conn = connect(path)
    try:
        if path != ":memory:":
            conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def get_db() -> sqlite3.Connection:
    """Uma conexão por requisição, fechada ao final."""
    if "db" not in g:
        g.db = connect(g.db_path)
    return g.db


def close_db(_exc: BaseException | None = None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def register(app: Flask, path: str) -> None:
    init_db(path)

    @app.before_request
    def _bind_db_path() -> None:
        g.db_path = path

    app.teardown_appcontext(close_db)
