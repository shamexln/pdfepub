from __future__ import annotations

import os
import sqlite3
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS terms (
    id             INTEGER PRIMARY KEY,
    source_text    TEXT NOT NULL,
    target_text    TEXT NOT NULL,
    source_lang    TEXT NOT NULL,
    target_lang    TEXT NOT NULL,
    case_sensitive INTEGER NOT NULL DEFAULT 0,
    scope          TEXT NOT NULL DEFAULT 'global',
    notes          TEXT,
    created_at     TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at     TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(source_text, source_lang, target_lang, scope)
);
CREATE INDEX IF NOT EXISTS idx_terms_source ON terms(source_text, source_lang);

CREATE TABLE IF NOT EXISTS tm_entries (
    id             INTEGER PRIMARY KEY,
    source_hash    TEXT NOT NULL,
    source_text    TEXT NOT NULL,
    target_text    TEXT NOT NULL,
    source_lang    TEXT NOT NULL,
    target_lang    TEXT NOT NULL,
    doc_id         TEXT,
    provider       TEXT,
    quality_score  REAL,
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_tm_hash ON tm_entries(source_hash, source_lang, target_lang);

CREATE TABLE IF NOT EXISTS documents (
    id             TEXT PRIMARY KEY,
    input_path     TEXT,
    output_path    TEXT,
    source_lang    TEXT,
    target_lang    TEXT,
    provider       TEXT,
    model          TEXT,
    status         TEXT,
    total_cost_usd REAL,
    total_tokens   INTEGER,
    created_at     TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


def get_db_path() -> Path:
    root = os.environ.get("PDFEPUB_DATA_DIR")
    if root:
        base = Path(root)
    else:
        base = Path.home() / ".pdfepub"
    base.mkdir(parents=True, exist_ok=True)
    return base / "pdfepub.db"


def init_db(path: Path | None = None) -> Path:
    db_path = path or get_db_path()
    with sqlite3.connect(db_path) as conn:
        conn.executescript(_SCHEMA)
        conn.execute(
            "INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('version', '1')"
        )
        conn.commit()
    return db_path
