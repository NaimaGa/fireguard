"""SQLite storage. Times are Unix seconds (UTC)."""

from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any, Iterable, Optional

LABELS = ("real_fire", "false_alarm")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS cameras (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    ignore_zones TEXT NOT NULL DEFAULT '[]',
    removed INTEGER NOT NULL DEFAULT 0          -- removed cameras keep their history
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id INTEGER NOT NULL REFERENCES cameras(id),
    highest_level TEXT NOT NULL,
    started_at REAL NOT NULL,
    ended_at REAL,
    max_confidence REAL NOT NULL DEFAULT 0,
    snapshot_path TEXT,
    acknowledged_at REAL,
    label TEXT CHECK (label IN ('real_fire', 'false_alarm'))
);
CREATE INDEX IF NOT EXISTS events_by_camera ON events(camera_id, started_at);
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    telegram_chat_id TEXT NOT NULL UNIQUE,
    priority INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER REFERENCES events(id) ON DELETE CASCADE,
    contact_id INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
    channel TEXT NOT NULL,
    level TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    sent_at REAL
);
CREATE TABLE IF NOT EXISTS agent_steps (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER REFERENCES events(id) ON DELETE CASCADE,
    time REAL NOT NULL,
    trigger TEXT NOT NULL,
    tool TEXT,
    arguments TEXT,
    result TEXT,
    reason TEXT
);
CREATE TABLE IF NOT EXISTS agent_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id INTEGER NOT NULL REFERENCES cameras(id),
    note TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS proposals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    camera_id INTEGER REFERENCES cameras(id),
    change TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending'
);
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    report TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rechecks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
    due_at REAL NOT NULL,
    done INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS chat (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    time REAL NOT NULL,
    channel TEXT NOT NULL,
    role TEXT NOT NULL,
    name TEXT NOT NULL,
    text TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

# Columns that were added after the first version. Existing databases get them too.
_NEW_COLUMNS = [
    ("events", "acknowledged_by", "TEXT"),
    ("alerts", "kind", "TEXT NOT NULL DEFAULT 'level'"),
]

_CAMERA_FIELDS = {"name", "location", "source", "enabled", "ignore_zones", "removed"}
_EVENT_FIELDS = {"highest_level", "ended_at", "max_confidence", "snapshot_path", "acknowledged_at",
                 "acknowledged_by", "label"}
_ALERT_FIELDS = {"status", "attempts", "sent_at"}


class Database:
    """One connection behind a lock: simple, and fast enough for one site."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False, timeout=10)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.executescript(_SCHEMA)
        for table, column, kind in _NEW_COLUMNS:
            if column not in {row["name"] for row in self._db.execute(f"PRAGMA table_info({table})")}:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")
        self._db.commit()

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- helpers

    def _write(self, sql: str, values: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock, self._db:  # commits, or rolls back on an error
            return self._db.execute(sql, tuple(values))

    def _all(self, sql: str, values: Iterable[Any] = ()) -> list[dict]:
        with self._lock:
            return [dict(row) for row in self._db.execute(sql, tuple(values))]

    def _one(self, sql: str, values: Iterable[Any] = ()) -> Optional[dict]:
        rows = self._all(sql, values)
        return rows[0] if rows else None

    def _update(self, table: str, allowed: set[str], row_id: int, changes: dict) -> None:
        if not changes:
            return
        if set(changes) - allowed:
            raise ValueError(f"unknown fields: {sorted(set(changes) - allowed)}")
        names = ", ".join(f"{name} = ?" for name in changes)
        self._write(f"UPDATE {table} SET {names} WHERE id = ?", [*changes.values(), row_id])

    # -- cameras

    @staticmethod
    def _camera(row: Optional[dict]) -> Optional[dict]:
        if row:
            row["ignore_zones"] = json.loads(row["ignore_zones"])
            row["enabled"] = bool(row["enabled"])
        return row

    def cameras(self) -> list[dict]:
        return [self._camera(r) for r in self._all("SELECT * FROM cameras WHERE NOT removed ORDER BY id")]

    def camera(self, camera_id: int) -> Optional[dict]:
        return self._camera(self._one("SELECT * FROM cameras WHERE id = ? AND NOT removed", [camera_id]))

    def add_camera(self, name: str, location: str, source: str, enabled: bool, ignore_zones: list) -> int:
        return self._write(
            "INSERT INTO cameras (name, location, source, enabled, ignore_zones) VALUES (?, ?, ?, ?, ?)",
            [name, location, source, enabled, json.dumps(ignore_zones)]).lastrowid

    def update_camera(self, camera_id: int, **changes) -> None:
        if "ignore_zones" in changes:
            changes["ignore_zones"] = json.dumps(changes["ignore_zones"])
        self._update("cameras", _CAMERA_FIELDS, camera_id, changes)

    def remove_camera(self, camera_id: int) -> None:
        """Hide the camera and forget its address (it may hold a password). Keep its events."""
        self.update_camera(camera_id, removed=True, enabled=False, source="")

    # -- events

    def add_event(self, camera_id: int, level: str, started_at: float, max_confidence: float) -> int:
        return self._write(
            "INSERT INTO events (camera_id, highest_level, started_at, max_confidence) VALUES (?, ?, ?, ?)",
            [camera_id, level, started_at, max_confidence]).lastrowid

    def update_event(self, event_id: int, **changes) -> None:
        self._update("events", _EVENT_FIELDS, event_id, changes)

    def event(self, event_id: int) -> Optional[dict]:
        rows = self._events("WHERE e.id = ?", [event_id])
        return rows[0] if rows else None

    def events(self, camera_id: Optional[int] = None, before_id: Optional[int] = None, limit: int = 50,
               fire_only: bool = False) -> list[dict]:
        """`fire_only`: no short WATCH and no finished false alarm. They stay in the database."""
        where, values = ["1"], []
        if fire_only:
            where.append("(e.label = 'real_fire' OR (e.highest_level != 'WATCH' AND (e.label IS NULL OR e.ended_at IS NULL)))")
        if camera_id is not None:
            where.append("e.camera_id = ?")
            values.append(camera_id)
        if before_id is not None:
            where.append("e.id < ?")
            values.append(before_id)
        return self._events(f"WHERE {' AND '.join(where)} ORDER BY e.id DESC LIMIT ?", [*values, limit])

    def _events(self, tail: str, values: list) -> list[dict]:
        return self._all(
            "SELECT e.*, c.name AS camera_name, c.location AS camera_location "
            f"FROM events e JOIN cameras c ON c.id = e.camera_id {tail}", values)

    def close_open_events(self, now: float) -> int:
        """After a crash or power cut. A fire that still burns starts a new event."""
        return self._write("UPDATE events SET ended_at = ? WHERE ended_at IS NULL", [now]).rowcount

    def delete_events_before(self, limit: float) -> list[int]:
        with self._lock:
            ids = [r["id"] for r in self._all(
                "SELECT id FROM events WHERE ended_at IS NOT NULL AND ended_at < ?", [limit])]
            for event_id in ids:
                self._write("DELETE FROM events WHERE id = ?", [event_id])
            self._write("DELETE FROM agent_steps WHERE event_id IS NULL AND time < ?", [limit])
            self._write("DELETE FROM chat WHERE time < ?", [limit])
            return ids

    # -- contacts

    def contacts(self) -> list[dict]:
        return self._all("SELECT * FROM contacts ORDER BY priority, id")

    def replace_contacts(self, contacts: list[dict]) -> list[dict]:
        """Save the whole ordered list. Known chat ids keep their row."""
        with self._lock, self._db:
            chat_ids = [c["telegram_chat_id"] for c in contacts]
            marks = ",".join("?" * len(chat_ids))
            self._db.execute(f"DELETE FROM contacts WHERE telegram_chat_id NOT IN ({marks})", chat_ids)
            for priority, contact in enumerate(contacts, 1):
                self._db.execute(
                    "INSERT INTO contacts (name, telegram_chat_id, priority) VALUES (?, ?, ?) "
                    "ON CONFLICT(telegram_chat_id) DO UPDATE SET name = excluded.name, priority = excluded.priority",
                    [contact["name"], contact["telegram_chat_id"], priority])
        return self.contacts()

    # -- alerts

    def add_alert(self, event_id: Optional[int], contact_id: int, kind: str, level: str, message: str,
                  created_at: float) -> int:
        return self._write(
            "INSERT INTO alerts (event_id, contact_id, channel, kind, level, message, created_at) "
            "VALUES (?, ?, 'telegram', ?, ?, ?, ?)",
            [event_id, contact_id, kind, level, message, created_at]).lastrowid

    def update_alert(self, alert_id: int, **changes) -> None:
        self._update("alerts", _ALERT_FIELDS, alert_id, changes)

    def waiting_alerts(self, since: float) -> list[dict]:
        return self._all(
            "SELECT a.*, e.snapshot_path FROM alerts a LEFT JOIN events e ON e.id = a.event_id "
            "WHERE a.status = 'queued' AND a.contact_id IS NOT NULL AND a.created_at > ? ORDER BY a.id", [since])

    # -- settings

    def setting(self, key: str, default: Any = None) -> Any:
        row = self._one("SELECT value FROM settings WHERE key = ?", [key])
        return json.loads(row["value"]) if row else default

    def set_setting(self, key: str, value: Any) -> None:
        self._write("INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", [key, json.dumps(value)])
