"""Interactive Personal Assistant & Command History tabs for J.A.R.V.I.S."""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from typing import Callable, Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCalendarWidget,
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from jarvis.core.personal_assistant import PersonalAssistant, safe_calculate
from jarvis.database import JarvisDatabase


class AssistantPanelsWidget(QTabWidget):
    """Tabbed hub for Tasks, Notes, Reminders, Calendar, Weather, Calculator, and Command History."""

    weather_loaded = Signal(str)

    def __init__(
        self,
        db: JarvisDatabase,
        assistant: PersonalAssistant,
        on_status: Optional[Callable[[str], None]] = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.assistant = assistant
        self._on_status = on_status

        self.weather_loaded.connect(self._render_weather_text)

        self._build_tasks_tab()
        self._build_notes_tab()
        self._build_reminders_tab()
        self._build_calendar_tab()
        self._build_weather_tab()
        self._build_calculator_tab()
        self._build_history_tab()
        self.refresh_all()

    # ── Tasks Tab ─────────────────────────────────────────────────────────

    def _build_tasks_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        input_row = QHBoxLayout()
        self.task_input = QLineEdit()
        self.task_input.setPlaceholderText("New task title...")
        self.task_input.returnPressed.connect(self._add_task)
        self.task_priority = QComboBox()
        self.task_priority.addItems(["High", "Medium", "Low"])
        self.task_priority.setCurrentText("Medium")
        add_btn = QPushButton("Add")
        add_btn.setObjectName("AccentBtn")
        add_btn.clicked.connect(self._add_task)
        input_row.addWidget(self.task_input, 3)
        input_row.addWidget(self.task_priority, 1)
        input_row.addWidget(add_btn)
        layout.addLayout(input_row)

        self.task_list = QListWidget()
        layout.addWidget(self.task_list, 1)

        btn_row = QHBoxLayout()
        done_btn = QPushButton("Toggle Complete")
        done_btn.clicked.connect(self._toggle_task)
        del_btn = QPushButton("Delete Selected")
        del_btn.setObjectName("DangerBtn")
        del_btn.clicked.connect(self._delete_task)
        btn_row.addWidget(done_btn)
        btn_row.addWidget(del_btn)
        layout.addLayout(btn_row)

        self.addTab(tab, "Tasks")

    def _add_task(self) -> None:
        title = self.task_input.text().strip()
        if not title:
            return
        self.db.add_task(title, priority=self.task_priority.currentText())
        self.task_input.clear()
        self.refresh_tasks()

    def _toggle_task(self) -> None:
        item = self.task_list.currentItem()
        if not item:
            return
        task_id, status = item.data(Qt.UserRole)
        new_status = "Completed" if status == "Pending" else "Pending"
        self.db.update_task_status(task_id, new_status)
        self.refresh_tasks()

    def _delete_task(self) -> None:
        item = self.task_list.currentItem()
        if not item:
            return
        task_id, _ = item.data(Qt.UserRole)
        self.db.delete_task(task_id)
        self.refresh_tasks()

    def refresh_tasks(self) -> None:
        self.task_list.clear()
        for t in self.db.list_tasks():
            mark = "[✓]" if t["status"] == "Completed" else "[ ]"
            item = QListWidgetItem(f"{mark} [{t['priority']}] {t['title']}")
            item.setData(Qt.UserRole, (t["id"], t["status"]))
            self.task_list.addItem(item)

    # ── Notes Tab ─────────────────────────────────────────────────────────

    def _build_notes_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.note_title = QLineEdit()
        self.note_title.setPlaceholderText("Note title...")
        self.note_body = QTextEdit()
        self.note_body.setPlaceholderText("Write note details here...")
        self.note_body.setMaximumHeight(78)

        btn_row = QHBoxLayout()
        save_btn = QPushButton("Save Note")
        save_btn.setObjectName("AccentBtn")
        save_btn.clicked.connect(self._add_note)
        del_btn = QPushButton("Delete Selected")
        del_btn.setObjectName("DangerBtn")
        del_btn.clicked.connect(self._delete_note)
        btn_row.addWidget(save_btn)
        btn_row.addWidget(del_btn)

        self.note_list = QListWidget()
        layout.addWidget(self.note_title)
        layout.addWidget(self.note_body)
        layout.addLayout(btn_row)
        layout.addWidget(self.note_list, 1)

        self.addTab(tab, "Notes")

    def _add_note(self) -> None:
        title = self.note_title.text().strip()
        body = self.note_body.toPlainText().strip()
        if not title and not body:
            return
        self.db.add_note(title or body[:32], body or title)
        self.note_title.clear()
        self.note_body.clear()
        self.refresh_notes()

    def _delete_note(self) -> None:
        item = self.note_list.currentItem()
        if not item:
            return
        self.db.delete_note(int(item.data(Qt.UserRole)))
        self.refresh_notes()

    def refresh_notes(self) -> None:
        self.note_list.clear()
        for n in self.db.list_notes():
            item = QListWidgetItem(f"{n['title']} — {n['content']} ({n['updated_at']})")
            item.setData(Qt.UserRole, n["id"])
            self.note_list.addItem(item)

    # ── Reminders Tab ─────────────────────────────────────────────────────

    def _build_reminders_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        row = QHBoxLayout()
        self.rem_title = QLineEdit()
        self.rem_title.setPlaceholderText("Reminder text...")
        self.rem_time = QLineEdit()
        self.rem_time.setPlaceholderText("YYYY-MM-DD HH:MM or 'in 10 min'")
        self.rem_time.setText((datetime.now() + timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M"))
        add_btn = QPushButton("Set")
        add_btn.setObjectName("AccentBtn")
        add_btn.clicked.connect(self._add_reminder)
        row.addWidget(self.rem_title, 2)
        row.addWidget(self.rem_time, 2)
        row.addWidget(add_btn)
        layout.addLayout(row)

        self.rem_list = QListWidget()
        layout.addWidget(self.rem_list, 1)

        actions = QHBoxLayout()
        done_btn = QPushButton("Mark Done")
        done_btn.clicked.connect(self._complete_reminder)
        del_btn = QPushButton("Delete")
        del_btn.setObjectName("DangerBtn")
        del_btn.clicked.connect(self._delete_reminder)
        actions.addWidget(done_btn)
        actions.addWidget(del_btn)
        layout.addLayout(actions)

        self.addTab(tab, "Reminders")

    def _add_reminder(self) -> None:
        title = self.rem_title.text().strip()
        when_raw = self.rem_time.text().strip()
        if not title:
            return
        if len(when_raw) == 16 and when_raw[4] == "-" and when_raw[13] == ":":
            remind_at = when_raw
        else:
            remind_at = self.assistant.parse_reminder_time(when_raw or title)
        self.db.add_reminder(title, remind_at)
        self.rem_title.clear()
        self.refresh_reminders()

    def _complete_reminder(self) -> None:
        item = self.rem_list.currentItem()
        if not item:
            return
        self.db.toggle_reminder_completed(int(item.data(Qt.UserRole)), True)
        self.refresh_reminders()

    def _delete_reminder(self) -> None:
        item = self.rem_list.currentItem()
        if not item:
            return
        self.db.delete_reminder(int(item.data(Qt.UserRole)))
        self.refresh_reminders()

    def refresh_reminders(self) -> None:
        self.rem_list.clear()
        for r in self.db.list_reminders():
            mark = "[✓]" if r["completed"] else "[⏰]"
            item = QListWidgetItem(f"{mark} {r['remind_at']} — {r['title']}")
            item.setData(Qt.UserRole, r["id"])
            self.rem_list.addItem(item)

    # ── Calendar Tab ──────────────────────────────────────────────────────

    def _build_calendar_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.cal_widget = QCalendarWidget()
        self.cal_widget.setMaximumHeight(185)
        self.cal_widget.selectionChanged.connect(self.refresh_calendar)
        layout.addWidget(self.cal_widget)

        row = QHBoxLayout()
        self.cal_title = QLineEdit()
        self.cal_title.setPlaceholderText("Event title...")
        self.cal_time = QLineEdit("10:00")
        self.cal_time.setMaximumWidth(75)
        add_btn = QPushButton("Add Event")
        add_btn.setObjectName("AccentBtn")
        add_btn.clicked.connect(self._add_event)
        row.addWidget(self.cal_title, 3)
        row.addWidget(self.cal_time)
        row.addWidget(add_btn)
        layout.addLayout(row)

        self.cal_list = QListWidget()
        layout.addWidget(self.cal_list, 1)

        del_btn = QPushButton("Delete Selected Event")
        del_btn.setObjectName("DangerBtn")
        del_btn.clicked.connect(self._delete_event)
        layout.addWidget(del_btn)

        self.addTab(tab, "Calendar")

    def _selected_iso_date(self) -> str:
        return self.cal_widget.selectedDate().toString("yyyy-MM-dd")

    def _add_event(self) -> None:
        title = self.cal_title.text().strip()
        if not title:
            return
        self.db.add_event(title, self._selected_iso_date(), self.cal_time.text().strip() or "09:00")
        self.cal_title.clear()
        self.refresh_calendar()

    def _delete_event(self) -> None:
        item = self.cal_list.currentItem()
        if not item:
            return
        self.db.delete_event(int(item.data(Qt.UserRole)))
        self.refresh_calendar()

    def refresh_calendar(self) -> None:
        self.cal_list.clear()
        date_str = self._selected_iso_date()
        for e in self.db.list_events(event_date=date_str):
            item = QListWidgetItem(f"{e['event_time']} — {e['title']}")
            item.setData(Qt.UserRole, e["id"])
            self.cal_list.addItem(item)

    # ── Weather Tab ───────────────────────────────────────────────────────

    def _build_weather_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        row = QHBoxLayout()
        self.weather_city = QLineEdit(self.assistant.default_city)
        self.weather_city.setPlaceholderText("Enter city name...")
        self.weather_city.returnPressed.connect(self.fetch_weather_async)
        fetch_btn = QPushButton("Fetch Live Weather")
        fetch_btn.setObjectName("AccentBtn")
        fetch_btn.clicked.connect(self.fetch_weather_async)
        row.addWidget(self.weather_city, 1)
        row.addWidget(fetch_btn)
        layout.addLayout(row)

        self.weather_display = QLabel("Click 'Fetch Live Weather' to query Open-Meteo real-time conditions.")
        self.weather_display.setWordWrap(True)
        self.weather_display.setAlignment(Qt.AlignTop | Qt.AlignLeft)
        self.weather_display.setStyleSheet(
            "background-color: rgba(4, 12, 24, 220); border: 1px solid rgba(0,240,255,80); "
            "border-radius: 8px; padding: 14px; font-family: Consolas; font-size: 13px;"
        )
        layout.addWidget(self.weather_display, 1)

        self.addTab(tab, "Weather")

    def fetch_weather_async(self) -> None:
        city = self.weather_city.text().strip() or self.assistant.default_city
        self.weather_display.setText(f"Querying live weather for {city}...")

        def _worker() -> None:
            reply = self.assistant.format_weather_reply(city)
            self.weather_loaded.emit(reply)

        threading.Thread(target=_worker, daemon=True).start()

    def _render_weather_text(self, text: str) -> None:
        self.weather_display.setText(text)
        if self._on_status:
            self._on_status("Weather telemetry updated.")

    # ── Calculator Tab ────────────────────────────────────────────────────

    def _build_calculator_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.calc_input = QLineEdit()
        self.calc_input.setPlaceholderText("e.g., (25 * 4) + sqrt(144)")
        self.calc_input.returnPressed.connect(self._eval_calc)
        layout.addWidget(self.calc_input)

        self.calc_output = QLabel("Result: —")
        self.calc_output.setStyleSheet("color: #00F0FF; font-family: Consolas; font-size: 16px; font-weight: bold;")
        layout.addWidget(self.calc_output)

        grid = QGridLayout()
        buttons = [
            ("7", 0, 0), ("8", 0, 1), ("9", 0, 2), ("/", 0, 3),
            ("4", 1, 0), ("5", 1, 1), ("6", 1, 2), ("*", 1, 3),
            ("1", 2, 0), ("2", 2, 1), ("3", 2, 2), ("-", 2, 3),
            ("0", 3, 0), (".", 3, 1), ("(", 3, 2), (")", 3, 3),
            ("sqrt(", 4, 0), ("^", 4, 1), ("C", 4, 2), ("=", 4, 3),
        ]
        for label, r, c in buttons:
            btn = QPushButton(label)
            if label == "=":
                btn.setObjectName("AccentBtn")
                btn.clicked.connect(self._eval_calc)
            elif label == "C":
                btn.setObjectName("DangerBtn")
                btn.clicked.connect(self._clear_calc)
            else:
                btn.clicked.connect(lambda _checked=False, s=label: self.calc_input.insert(s))
            grid.addWidget(btn, r, c)
        layout.addLayout(grid)
        layout.addStretch()

        self.addTab(tab, "Calculator")

    def _eval_calc(self) -> None:
        expr = self.calc_input.text().strip()
        if not expr:
            return
        try:
            res = safe_calculate(expr)
            self.calc_output.setText(f"Result: {res}")
        except Exception as exc:
            self.calc_output.setText(f"Error: {exc}")

    def _clear_calc(self) -> None:
        self.calc_input.clear()
        self.calc_output.setText("Result: —")

    # ── Command History Tab ───────────────────────────────────────────────

    def _build_history_tab(self) -> None:
        tab = QWidget()
        layout = QVBoxLayout(tab)

        self.history_table = QTableWidget(0, 4)
        self.history_table.setHorizontalHeaderLabels(["Time", "Command", "Intent", "Status"])
        self.history_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        self.history_table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.history_table, 1)

        clear_btn = QPushButton("Clear Command History")
        clear_btn.setObjectName("DangerBtn")
        clear_btn.clicked.connect(self._clear_history)
        layout.addWidget(clear_btn)

        self.addTab(tab, "History")

    def _clear_history(self) -> None:
        self.db.clear_command_history()
        self.refresh_history()

    def refresh_history(self) -> None:
        rows = self.db.get_command_history(limit=40)
        self.history_table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            self.history_table.setItem(i, 0, QTableWidgetItem(row["created_at"][-8:]))
            self.history_table.setItem(i, 1, QTableWidgetItem(row["command_text"]))
            self.history_table.setItem(i, 2, QTableWidgetItem(row["intent"]))
            self.history_table.setItem(i, 3, QTableWidgetItem(row["status"]))

    def refresh_all(self) -> None:
        self.refresh_tasks()
        self.refresh_notes()
        self.refresh_reminders()
        self.refresh_calendar()
        self.refresh_history()
