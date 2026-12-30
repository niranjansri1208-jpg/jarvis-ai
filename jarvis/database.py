"""SQLite local storage layer for J.A.R.V.I.S."""

from __future__ import annotations

from contextlib import contextmanager
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator, Optional


class JarvisDatabase:
    """Thread-safe SQLite database for memory, notes, reminders, calendar, tasks, and command logs."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    language TEXT DEFAULT 'en',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS command_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    command_text TEXT NOT NULL,
                    intent TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_summary TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS notes (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS reminders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    remind_at TEXT NOT NULL,
                    completed INTEGER DEFAULT 0,
                    notified INTEGER DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    priority TEXT DEFAULT 'Medium',
                    status TEXT DEFAULT 'Pending',
                    due_date TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS calendar_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    event_date TEXT NOT NULL,
                    event_time TEXT DEFAULT '09:00',
                    description TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                """
            )
            conn.commit()

    @staticmethod
    def _now_iso() -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ── Conversation History ──────────────────────────────────────────────

    def add_message(self, role: str, content: str, language: str = "en") -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO conversations (role, content, language, created_at) VALUES (?, ?, ?, ?)",
                (role, content, language, self._now_iso()),
            )
            conn.commit()
            return int(cur.lastrowid)

    def get_recent_messages(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, role, content, language, created_at FROM conversations ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in reversed(rows)]


    def purge_old_conversations(self, retention_days: int = 30) -> int:
        if retention_days <= 0:
            self.clear_conversations()
            return -1
        from datetime import datetime, timedelta
        cutoff = (datetime.now() - timedelta(days=retention_days)).isoformat(timespec="seconds")
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM conversations WHERE created_at < ?", (cutoff,))
            return int(cur.rowcount or 0)

    def clear_all_user_data(self) -> None:
        self.clear_conversations()
        self.clear_command_history()

    def clear_conversations(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM conversations")
            conn.commit()

    # ── Command History ───────────────────────────────────────────────────

    def log_command(self, command_text: str, intent: str, status: str, result_summary: str) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO command_history (command_text, intent, status, result_summary, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (command_text, intent, status, result_summary[:400], self._now_iso()),
            )
            conn.commit()
            return int(cur.lastrowid)

    def get_command_history(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, command_text, intent, status, result_summary, created_at "
                "FROM command_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def clear_command_history(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM command_history")
            conn.commit()

    # ── Notes ─────────────────────────────────────────────────────────────

    def add_note(self, title: str, content: str) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO notes (title, content, updated_at) VALUES (?, ?, ?)",
                (title.strip() or "Untitled Note", content.strip(), self._now_iso()),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_notes(self, query: str = "") -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if query.strip():
                q = f"%{query.strip()}%"
                rows = conn.execute(
                    "SELECT id, title, content, updated_at FROM notes "
                    "WHERE title LIKE ? OR content LIKE ? ORDER BY id DESC",
                    (q, q),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, title, content, updated_at FROM notes ORDER BY id DESC"
                ).fetchall()
            return [dict(r) for r in rows]

    def delete_note(self, note_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            conn.commit()
            return cur.rowcount > 0

    # ── Reminders ─────────────────────────────────────────────────────────

    def add_reminder(self, title: str, remind_at: str) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO reminders (title, remind_at, completed, notified, created_at) "
                "VALUES (?, ?, 0, 0, ?)",
                (title.strip(), remind_at.strip(), self._now_iso()),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_reminders(self, include_completed: bool = True) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if include_completed:
                rows = conn.execute(
                    "SELECT id, title, remind_at, completed, notified, created_at "
                    "FROM reminders ORDER BY completed ASC, remind_at ASC"
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, title, remind_at, completed, notified, created_at "
                    "FROM reminders WHERE completed = 0 ORDER BY remind_at ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    def get_due_reminders(self, now_str: Optional[str] = None) -> list[dict[str, Any]]:
        now_val = now_str or datetime.now().strftime("%Y-%m-%d %H:%M")
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id, title, remind_at FROM reminders "
                "WHERE completed = 0 AND notified = 0 AND remind_at <= ? ORDER BY remind_at ASC",
                (now_val,),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_reminder_notified(self, reminder_id: int) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("UPDATE reminders SET notified = 1 WHERE id = ?", (reminder_id,))
            conn.commit()

    def toggle_reminder_completed(self, reminder_id: int, completed: bool = True) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE reminders SET completed = ? WHERE id = ?",
                (1 if completed else 0, reminder_id),
            )
            conn.commit()
            return cur.rowcount > 0

    def delete_reminder(self, reminder_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM reminders WHERE id = ?", (reminder_id,))
            conn.commit()
            return cur.rowcount > 0

    # ── Tasks ─────────────────────────────────────────────────────────────

    def add_task(self, title: str, priority: str = "Medium", due_date: str = "") -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO tasks (title, priority, status, due_date, created_at) "
                "VALUES (?, ?, 'Pending', ?, ?)",
                (title.strip(), priority, due_date.strip(), self._now_iso()),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_tasks(self, status: Optional[str] = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT id, title, priority, status, due_date, created_at "
                    "FROM tasks WHERE status = ? ORDER BY id DESC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, title, priority, status, due_date, created_at "
                    "FROM tasks ORDER BY CASE status WHEN 'Pending' THEN 0 ELSE 1 END, id DESC"
                ).fetchall()
            return [dict(r) for r in rows]

    def update_task_status(self, task_id: int, status: str) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, task_id))
            conn.commit()
            return cur.rowcount > 0

    def delete_task(self, task_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            conn.commit()
            return cur.rowcount > 0

    # ── Calendar Events ───────────────────────────────────────────────────

    def add_event(
        self, title: str, event_date: str, event_time: str = "09:00", description: str = ""
    ) -> int:
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO calendar_events (title, event_date, event_time, description, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (title.strip(), event_date.strip(), event_time.strip(), description.strip(), self._now_iso()),
            )
            conn.commit()
            return int(cur.lastrowid)

    def list_events(self, event_date: Optional[str] = None) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            if event_date:
                rows = conn.execute(
                    "SELECT id, title, event_date, event_time, description, created_at "
                    "FROM calendar_events WHERE event_date = ? ORDER BY event_time ASC",
                    (event_date,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT id, title, event_date, event_time, description, created_at "
                    "FROM calendar_events ORDER BY event_date ASC, event_time ASC"
                ).fetchall()
            return [dict(r) for r in rows]

    def delete_event(self, event_id: int) -> bool:
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM calendar_events WHERE id = ?", (event_id,))
            conn.commit()
            return cur.rowcount > 0

    def get_context_snapshot(self) -> str:
        """Return a concise summary of active tasks, reminders, and today's events for AI context."""
        today = datetime.now().strftime("%Y-%m-%d")
        pending_tasks = self.list_tasks(status="Pending")[:5]
        active_reminders = self.list_reminders(include_completed=False)[:5]
        todays_events = self.list_events(event_date=today)[:5]

        parts: list[str] = []
        if pending_tasks:
            parts.append("Pending tasks: " + "; ".join(f"{t['title']} ({t['priority']})" for t in pending_tasks))
        if active_reminders:
            parts.append("Upcoming reminders: " + "; ".join(f"{r['title']} at {r['remind_at']}" for r in active_reminders))
        if todays_events:
            parts.append("Today's calendar: " + "; ".join(f"{e['event_time']} {e['title']}" for e in todays_events))
        return " | ".join(parts) if parts else "No pending tasks, reminders, or events today."
