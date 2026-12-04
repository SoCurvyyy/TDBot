"""Local SQLite cache in /var/lib/autd-bot. It records what has already been posted,
so an alert is never sent twice, even across restarts."""

from __future__ import annotations

import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cases (
    user_id  INTEGER PRIMARY KEY,
    status   TEXT,
    updated  INTEGER,
    in_index INTEGER NOT NULL DEFAULT 0,
    record   TEXT
);
CREATE TABLE IF NOT EXISTS incidents (
    user_id INTEGER NOT NULL,
    ikey    TEXT NOT NULL,
    PRIMARY KEY (user_id, ikey)
);
CREATE TABLE IF NOT EXISTS audit (h TEXT PRIMARY KEY, at INTEGER);
"""


class Store:
    def __init__(self, state_dir: str):
        os.makedirs(state_dir, exist_ok=True)
        self.db = sqlite3.connect(os.path.join(state_dir, "state.sqlite"))
        self.db.executescript(SCHEMA)
        self.db.commit()

    # ---------------------------------------------------------------- meta
    def get_meta(self, k: str, default: str | None = None) -> str | None:
        row = self.db.execute("SELECT v FROM meta WHERE k=?", (k,)).fetchone()
        return row[0] if row else default

    def set_meta(self, k: str, v) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta (k, v) VALUES (?, ?)", (k, str(v)))
        self.db.commit()

    def is_seeded(self, part: str) -> bool:
        """part is "cases" or "audit". Each is seeded by its own first successful read.
        The old single "seeded" flag (before Dec 4 2026) counts for both."""
        return self.get_meta(f"seeded_{part}") == "1" or self.get_meta("seeded") == "1"

    def set_seeded(self, part: str) -> None:
        self.set_meta(f"seeded_{part}", "1")

    # ---------------------------------------------------------------- cases
    def get_status(self, user_id: int) -> str | None:
        row = self.db.execute("SELECT status FROM cases WHERE user_id=?", (user_id,)).fetchone()
        return row[0] if row else None

    def get_record(self, user_id: int) -> dict | None:
        row = self.db.execute("SELECT record FROM cases WHERE user_id=?", (user_id,)).fetchone()
        return json.loads(row[0]) if row and row[0] else None

    def save_case(self, user_id: int, record: dict | None, in_index: bool) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO cases (user_id, status, updated, in_index, record) VALUES (?, ?, ?, ?, ?)",
            (
                user_id,
                (record or {}).get("Status"),
                (record or {}).get("Updated"),
                1 if in_index else 0,
                json.dumps(record) if record else None,
            ),
        )
        self.db.commit()

    def indexed_users(self) -> dict[int, int]:
        """Users the bot last saw in the Open index -> their last Updated time."""
        rows = self.db.execute("SELECT user_id, COALESCE(updated, 0) FROM cases WHERE in_index=1")
        return {r[0]: r[1] for r in rows}

    # ---------------------------------------------------------------- incidents
    def known_incidents(self, user_id: int) -> set[str]:
        rows = self.db.execute("SELECT ikey FROM incidents WHERE user_id=?", (user_id,))
        return {r[0] for r in rows}

    def add_incident(self, user_id: int, ikey: str) -> None:
        self.db.execute("INSERT OR IGNORE INTO incidents (user_id, ikey) VALUES (?, ?)", (user_id, ikey))
        self.db.commit()

    # ---------------------------------------------------------------- audit
    def audit_seen(self, h: str) -> bool:
        return self.db.execute("SELECT 1 FROM audit WHERE h=?", (h,)).fetchone() is not None

    def add_audit(self, h: str, at: int) -> None:
        self.db.execute("INSERT OR IGNORE INTO audit (h, at) VALUES (?, ?)", (h, at))
        self.db.commit()
