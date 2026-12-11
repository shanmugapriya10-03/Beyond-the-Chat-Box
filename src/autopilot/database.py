"""SQLite persistence for Autopilot runs, memory (vendors, dedup hashes, budgets), and outbox."""

from __future__ import annotations

import json
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .models import utc_now_iso

SCHEMA_SQL = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY,
    source_filename TEXT NOT NULL,
    source_path TEXT NOT NULL,
    archived_path TEXT,
    category TEXT NOT NULL,
    routing_target TEXT NOT NULL,
    safety_json TEXT NOT NULL,
    status TEXT NOT NULL,
    extracted_json TEXT NOT NULL,
    actions_json TEXT NOT NULL,
    summary TEXT NOT NULL,
    manual_minutes_saved REAL NOT NULL,
    elapsed_seconds REAL NOT NULL,
    llm_provider TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS processed_hashes (
    content_hash TEXT PRIMARY KEY,
    ref_id TEXT,
    run_id TEXT NOT NULL,
    source_filename TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS vendor_memory (
    vendor_key TEXT PRIMARY KEY,
    vendor_name TEXT NOT NULL,
    expense_category TEXT NOT NULL,
    seen_count INTEGER NOT NULL DEFAULT 1,
    last_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS budgets (
    expense_category TEXT PRIMARY KEY,
    monthly_limit_usd REAL NOT NULL,
    spent_usd REAL NOT NULL DEFAULT 0.0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox_messages (
    message_id TEXT PRIMARY KEY,
    run_id TEXT NOT NULL,
    recipient_role TEXT NOT NULL,
    recipient_address TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    delivery_channel TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
"""

DEFAULT_BUDGETS: list[tuple[str, float]] = [
    ("Venue", 800.0),
    ("Food & Refreshments", 400.0),
    ("Swag & Print", 300.0),
    ("Guest Speaker", 500.0),
    ("Equipment", 600.0),
    ("General", 350.0),
]


class AutopilotDatabase:
    """Thread-safe SQLite store for ClubOps Autopilot state and long-term memory."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        raw = db_path or os.getenv("AUTOPILOT_DB_PATH", "workspace/autopilot.db")
        self.db_path = Path(raw)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seed_budgets_and_vendors()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def _seed_budgets_and_vendors(self) -> None:
        now = utc_now_iso()
        with self.connect() as conn:
            count = conn.execute("SELECT COUNT(*) AS c FROM budgets").fetchone()["c"]
            if count == 0:
                conn.executemany(
                    "INSERT INTO budgets (expense_category, monthly_limit_usd, spent_usd, updated_at) VALUES (?, ?, 0.0, ?)",
                    [(cat, limit, now) for cat, limit in DEFAULT_BUDGETS],
                )
            v_count = conn.execute("SELECT COUNT(*) AS c FROM vendor_memory").fetchone()["c"]
            if v_count == 0:
                seeds = [
                    ("campus pizza co", "Campus Pizza Co.", "Food & Refreshments", 3, now),
                    ("university print shop", "University Print Shop", "Swag & Print", 2, now),
                    ("student union av", "Student Union AV Services", "Venue", 2, now),
                ]
                conn.executemany(
                    "INSERT INTO vendor_memory (vendor_key, vendor_name, expense_category, seen_count, last_seen) VALUES (?, ?, ?, ?, ?)",
                    seeds,
                )

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def lookup_vendor_category(self, vendor_name: str) -> str | None:
        key = vendor_name.strip().lower()
        with self.connect() as conn:
            rows = conn.execute("SELECT vendor_key, expense_category FROM vendor_memory").fetchall()
        for row in rows:
            if row["vendor_key"] in key or key in row["vendor_key"]:
                return str(row["expense_category"])
        return None

    def remember_vendor(self, vendor_name: str, expense_category: str) -> None:
        key = vendor_name.strip().lower()
        if not key:
            return
        now = utc_now_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO vendor_memory (vendor_key, vendor_name, expense_category, seen_count, last_seen)
                VALUES (?, ?, ?, 1, ?)
                ON CONFLICT(vendor_key) DO UPDATE SET
                    expense_category = excluded.expense_category,
                    seen_count = vendor_memory.seen_count + 1,
                    last_seen = excluded.last_seen
                """,
                (key, vendor_name.strip(), expense_category, now),
            )

    def check_duplicate(self, content_hash: str, ref_id: str | None = None) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT run_id, source_filename FROM processed_hashes WHERE content_hash = ?",
                (content_hash,),
            ).fetchone()
            if row:
                return dict(row)
            if ref_id:
                row = conn.execute(
                    "SELECT run_id, source_filename FROM processed_hashes WHERE ref_id = ?",
                    (ref_id,),
                ).fetchone()
                if row:
                    return dict(row)
        return None

    def record_processed_hash(
        self, content_hash: str, ref_id: str | None, run_id: str, source_filename: str
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                INSERT OR IGNORE INTO processed_hashes (content_hash, ref_id, run_id, source_filename, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (content_hash, ref_id, run_id, source_filename, utc_now_iso()),
            )

    def get_budget(self, expense_category: str) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM budgets WHERE expense_category = ?",
                (expense_category,),
            ).fetchone()
            if not row:
                row = conn.execute(
                    "SELECT * FROM budgets WHERE expense_category = 'General'"
                ).fetchone()
        return dict(row) if row else {"expense_category": expense_category, "monthly_limit_usd": 350.0, "spent_usd": 0.0}

    def add_budget_spend(self, expense_category: str, amount: float) -> dict[str, Any]:
        now = utc_now_iso()
        with self.connect() as conn:
            cur = conn.execute(
                "UPDATE budgets SET spent_usd = spent_usd + ?, updated_at = ? WHERE expense_category = ?",
                (amount, now, expense_category),
            )
            if cur.rowcount == 0:
                conn.execute(
                    "UPDATE budgets SET spent_usd = spent_usd + ?, updated_at = ? WHERE expense_category = 'General'",
                    (amount, now),
                )
        return self.get_budget(expense_category)

    def list_budgets(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM budgets ORDER BY expense_category ASC").fetchall()
        return [dict(r) for r in rows]

    def list_vendors(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM vendor_memory ORDER BY seen_count DESC").fetchall()
        return [dict(r) for r in rows]

    def list_outbox(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM outbox_messages ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(r) for r in rows]
