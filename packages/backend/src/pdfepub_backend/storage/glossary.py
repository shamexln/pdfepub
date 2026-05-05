"""Glossary CRUD on the local SQLite store.

The `terms` table is the source of truth for user-curated translations.
BabelDOC consumes glossaries via CSV files, so at translation time we
materialise the relevant rows to a temp CSV and pass it to the adapter.
"""
from __future__ import annotations

import csv
import sqlite3
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from pdfepub_backend.storage.db import get_db_path, init_db


@dataclass
class Term:
    id: int | None
    source_text: str
    target_text: str
    source_lang: str
    target_lang: str
    case_sensitive: bool = False
    scope: str = "global"
    notes: str | None = None
    created_at: str | None = None
    updated_at: str | None = None


def _row_to_term(row: sqlite3.Row) -> Term:
    return Term(
        id=row["id"],
        source_text=row["source_text"],
        target_text=row["target_text"],
        source_lang=row["source_lang"],
        target_lang=row["target_lang"],
        case_sensitive=bool(row["case_sensitive"]),
        scope=row["scope"],
        notes=row["notes"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _connect() -> sqlite3.Connection:
    path = get_db_path()
    init_db(path)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    return conn


def list_terms(
    source_lang: str | None = None,
    target_lang: str | None = None,
    scope: str | None = None,
) -> list[Term]:
    sql = "SELECT * FROM terms WHERE 1=1"
    args: list = []
    if source_lang:
        sql += " AND source_lang = ?"
        args.append(source_lang)
    if target_lang:
        sql += " AND target_lang = ?"
        args.append(target_lang)
    if scope:
        sql += " AND scope = ?"
        args.append(scope)
    sql += " ORDER BY source_text COLLATE NOCASE"
    with _connect() as conn:
        return [_row_to_term(r) for r in conn.execute(sql, args).fetchall()]


def upsert_term(term: Term) -> Term:
    with _connect() as conn:
        if term.id is None:
            cur = conn.execute(
                """
                INSERT INTO terms(source_text, target_text, source_lang, target_lang,
                                  case_sensitive, scope, notes)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_text, source_lang, target_lang, scope) DO UPDATE SET
                    target_text    = excluded.target_text,
                    case_sensitive = excluded.case_sensitive,
                    notes          = excluded.notes,
                    updated_at     = datetime('now')
                """,
                (
                    term.source_text,
                    term.target_text,
                    term.source_lang,
                    term.target_lang,
                    int(term.case_sensitive),
                    term.scope,
                    term.notes,
                ),
            )
            # lastrowid is set on insert; after ON CONFLICT UPDATE we need a lookup
            row = conn.execute(
                "SELECT * FROM terms WHERE source_text=? AND source_lang=? AND target_lang=? AND scope=?",
                (term.source_text, term.source_lang, term.target_lang, term.scope),
            ).fetchone()
            return _row_to_term(row)
        else:
            conn.execute(
                """
                UPDATE terms
                SET source_text=?, target_text=?, source_lang=?, target_lang=?,
                    case_sensitive=?, scope=?, notes=?, updated_at=datetime('now')
                WHERE id=?
                """,
                (
                    term.source_text,
                    term.target_text,
                    term.source_lang,
                    term.target_lang,
                    int(term.case_sensitive),
                    term.scope,
                    term.notes,
                    term.id,
                ),
            )
            row = conn.execute("SELECT * FROM terms WHERE id=?", (term.id,)).fetchone()
            if row is None:
                raise ValueError(f"term id {term.id} not found")
            return _row_to_term(row)


def delete_term(term_id: int) -> bool:
    with _connect() as conn:
        cur = conn.execute("DELETE FROM terms WHERE id=?", (term_id,))
        return cur.rowcount > 0


def import_csv(path: Path, source_lang: str, target_lang: str, scope: str = "global") -> int:
    """Import a CSV with columns: source,target[,notes]. Returns number inserted/updated."""
    count = 0
    with _connect() as conn, path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        required = {"source", "target"}
        if not required.issubset(reader.fieldnames or []):
            raise ValueError(
                f"CSV must contain at least columns {sorted(required)}; got {reader.fieldnames}"
            )
        for row in reader:
            src = (row.get("source") or "").strip()
            tgt = (row.get("target") or "").strip()
            if not src or not tgt:
                continue
            conn.execute(
                """
                INSERT INTO terms(source_text, target_text, source_lang, target_lang,
                                  case_sensitive, scope, notes)
                VALUES (?, ?, ?, ?, 0, ?, ?)
                ON CONFLICT(source_text, source_lang, target_lang, scope) DO UPDATE SET
                    target_text = excluded.target_text,
                    notes       = excluded.notes,
                    updated_at  = datetime('now')
                """,
                (src, tgt, source_lang, target_lang, scope, row.get("notes")),
            )
            count += 1
    return count


def export_to_babeldoc_csv(
    dest: Path,
    source_lang: str,
    target_lang: str,
    scope: str | None = None,
) -> int:
    """Write a CSV in BabelDOC's expected shape (source,target,tgt_lng).

    Returns number of rows written. `tgt_lng` is filled with `target_lang`
    so BabelDOC's `Glossary.from_csv` filter accepts every row.
    """
    terms = list_terms(source_lang=source_lang, target_lang=target_lang, scope=scope)
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["source", "target", "tgt_lng"])
        writer.writeheader()
        for t in terms:
            writer.writerow(
                {
                    "source": t.source_text,
                    "target": t.target_text,
                    "tgt_lng": target_lang,
                }
            )
    return len(terms)


def materialise_for_translate(source_lang: str, target_lang: str) -> Path | None:
    """If the user has any terms for this language pair, write them to a
    temp CSV and return the path; otherwise return None. Caller is
    responsible for cleaning up the temp file (or leaving it for OS cleanup).
    """
    terms = list_terms(source_lang=source_lang, target_lang=target_lang)
    if not terms:
        return None
    tmp = Path(tempfile.mkstemp(suffix=".glossary.csv", prefix="pdfepub_")[1])
    export_to_babeldoc_csv(tmp, source_lang, target_lang)
    return tmp


def term_to_dict(term: Term) -> dict:
    d = asdict(term)
    d["case_sensitive"] = bool(term.case_sensitive)
    return d
