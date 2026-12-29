"""What the agent remembers: labels, notes, reports, its own steps and the chat."""

from __future__ import annotations

import json
import time
from typing import Optional

from app.db import Database

MAX_NOTES = 50


def clock(seconds: Optional[float]) -> Optional[str]:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seconds)) if seconds else None


class Memory:
    def __init__(self, db: Database) -> None:
        self._db = db

    # -- one camera's history: only what the agent needs

    def camera_history(self, camera_id: int, limit: int = 10) -> dict:
        reports = {r["event_id"]: r["report"] for r in self._db._all(
            "SELECT r.event_id, r.report FROM reports r JOIN events e ON e.id = r.event_id "
            "WHERE e.camera_id = ? ORDER BY r.id DESC LIMIT 3", [camera_id])}
        return {
            "events": [{
                "event_id": e["id"], "highest_level": e["highest_level"], "started": clock(e["started_at"]),
                "ended": clock(e["ended_at"]), "acknowledged_by": e["acknowledged_by"],
                "human_label": e["label"] or "not labelled",
                **({"report": reports[e["id"]][:600]} if e["id"] in reports else {}),
            } for e in self._db.events(camera_id, limit=limit)],
            "notes": [{"note": n["note"], "saved": clock(n["created_at"])} for n in self.notes(camera_id)],
        }

    def notes(self, camera_id: int, limit: int = 10) -> list[dict]:
        return self._db._all("SELECT * FROM agent_notes WHERE camera_id = ? ORDER BY id DESC LIMIT ?", [camera_id, limit])

    def save_note(self, camera_id: int, note: str) -> None:
        self._db._write("INSERT INTO agent_notes (camera_id, note, created_at) VALUES (?, ?, ?)",
                        [camera_id, note, time.time()])
        self._db._write("DELETE FROM agent_notes WHERE camera_id = ? AND id NOT IN "
                        "(SELECT id FROM agent_notes WHERE camera_id = ? ORDER BY id DESC LIMIT ?)",
                        [camera_id, camera_id, MAX_NOTES])

    # -- reports

    def report(self, event_id: int) -> Optional[str]:
        row = self._db._one("SELECT report FROM reports WHERE event_id = ? ORDER BY id DESC", [event_id])
        return row["report"] if row else None

    def save_report(self, event_id: int, report: str) -> None:
        with self._db._lock:
            self._db._write("DELETE FROM reports WHERE event_id = ?", [event_id])
            self._db._write("INSERT INTO reports (event_id, report, created_at) VALUES (?, ?, ?)",
                            [event_id, report, time.time()])

    def alerts(self, event_id: int) -> list[dict]:
        return self._db._all(
            "SELECT a.kind, a.level, a.status, a.created_at, a.sent_at, c.name AS contact FROM alerts a "
            "LEFT JOIN contacts c ON c.id = a.contact_id WHERE a.event_id = ? ORDER BY a.id", [event_id])

    # -- the agent's log

    def add_step(self, event_id: Optional[int], trigger: str, tool: Optional[str], arguments: Optional[dict],
                 result: str, reason: str) -> None:
        self._db._write(
            "INSERT INTO agent_steps (event_id, time, trigger, tool, arguments, result, reason) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [event_id, time.time(), trigger, tool, json.dumps(arguments, ensure_ascii=False) if arguments else None,
             result[:2000], reason[:500]])

    def steps(self, event_id: Optional[int] = None, limit: int = 100) -> list[dict]:
        where, values = ("WHERE event_id = ?", [event_id]) if event_id is not None else ("", [])
        return self._db._all(f"SELECT * FROM agent_steps {where} ORDER BY id DESC LIMIT ?", [*values, limit])[::-1]

    def add_recheck(self, event_id: int, due_at: float) -> None:
        with self._db._lock:
            self._db._write("UPDATE rechecks SET done = 1 WHERE event_id = ?", [event_id])
            self._db._write("INSERT INTO rechecks (event_id, due_at) VALUES (?, ?)", [event_id, due_at])

    # -- proposals

    def proposals(self, status: str = "pending") -> list[dict]:
        rows = self._db._all("SELECT p.*, c.name AS camera_name FROM proposals p LEFT JOIN cameras c ON c.id = p.camera_id "
                             "WHERE p.status = ? ORDER BY p.id", [status])
        return [{**row, "change": json.loads(row["change"])} for row in rows]

    def add_proposal(self, camera_id: int, change: dict, reason: str) -> bool:
        """False if the same proposal is already waiting."""
        if any(p["camera_id"] == camera_id and p["change"].keys() == change.keys()
               and p["change"].get("setting") == change.get("setting") for p in self.proposals()):
            return False
        self._db._write("INSERT INTO proposals (camera_id, change, reason) VALUES (?, ?, ?)",
                        [camera_id, json.dumps(change), reason])
        return True

    def close_proposal(self, proposal_id: int, status: str) -> None:
        self._db._write("UPDATE proposals SET status = ? WHERE id = ?", [status, proposal_id])

    # -- chat. `channel` is "dashboard", "contact:<id>" or "everyone"

    def add_chat(self, channel: str, role: str, name: str, text: str) -> None:
        self._db._write("INSERT INTO chat (time, channel, role, name, text) VALUES (?, ?, ?, ?, ?)",
                        [time.time(), channel, role, name, text])

    def chat(self, channel: str, limit: int = 50, since: float = 0.0) -> list[dict]:
        """One conversation, with the questions that went to everyone."""
        return self._db._all("SELECT * FROM chat WHERE channel IN (?, 'everyone') AND time > ? ORDER BY id DESC LIMIT ?",
                             [channel, since, limit])[::-1]

    def all_chat(self, limit: int = 50) -> list[dict]:
        return self._db._all("SELECT * FROM chat ORDER BY id DESC LIMIT ?", [limit])[::-1]
