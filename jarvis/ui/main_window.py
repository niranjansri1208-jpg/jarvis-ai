"""Main Holographic Desktop Window for J.A.R.V.I.S.

Displays the exact animated Iron Man / J.A.R.V.I.S. HUD by default, with a toggleable right-side
Assistant Drawer (Chat, Tasks, Notes, Reminders, Calendar, Weather, Calculator, Command History),
Always-On System Tray wake-up, British Male Voice, Stark Security, and Settings.
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional

import html
import socket
import threading
from datetime import datetime
from typing import Any

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QFileDialog,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QSystemTrayIcon,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from jarvis.config import ConfigManager
from jarvis.core.ai_brain import AIBrain
from jarvis.core.code_builder import AutonomousCodeBuilder
from jarvis.core.command_router import CommandRouter, RouteResponse
from jarvis.core.computer_control import ComputerController
from jarvis.core.personal_assistant import PersonalAssistant
from jarvis.core.security import StarkSecurityProtocol
from jarvis.core.video_editor import VideoEditingSuite
from jarvis.core.voice_engine import VoiceEngine
from jarvis.database import JarvisDatabase
from jarvis.core.attachments import get_supported_formats
from jarvis.ui.assistant_panels import AssistantPanelsWidget
from jarvis.ui.attachment_bar import AttachmentStripWidget
from jarvis.ui.hologram_experience import HologramArmorDialog
from jarvis.ui.dialogs import AlbumSheetBuilderDialog, AutonomousMissionDialog, ConfirmationDialog, SettingsDialog, UITemplateDialog, VisionMonitorDialog
from jarvis.ui.live_file_editor import LiveFileEditorDialog
from jarvis.ui.live_ppt_studio import LivePptStudioDialog
from jarvis.ui.mini_orb import JarvisMiniOrb
from jarvis.ui.stark_hud import StarkHudCanvas
from jarvis.ui.styles import HOLOGRAPHIC_QSS

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None  # type: ignore


def _get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return str(s.getsockname()[0])
    except Exception:
        return "127.0.0.1"


class JarvisMainWindow(QMainWindow):
    """Primary PySide6 window featuring the exact animated Iron Man HUD + slide-out Assistant Drawer."""

    sig_voice_transcript = Signal(str)
    sig_audio_level = Signal(float)
    sig_voice_state = Signal(str)
    sig_voice_error = Signal(str)
    sig_route_result = Signal(object)
    sig_hud_weather = Signal(list)
    sig_wake_up = Signal()
    sig_new_email = Signal(str)
    sig_pending_result = Signal(object, object)
    sig_visual_approval = Signal(object, object, object, object)
    sig_attachment_updated = Signal(object)

    def __init__(self, config: ConfigManager | None = None) -> None:
        super().__init__()
        self.setWindowTitle("J.A.R.V.I.S. — Stark Holographic HUD")
        self.resize(1366, 768)
        self.setMinimumSize(1024, 600)
        self.setStyleSheet(HOLOGRAPHIC_QSS)
        self.setAcceptDrops(True)

        # Core Services
        self.config = config or ConfigManager()
        self.db = JarvisDatabase(self.config.db_path)
        self.security = StarkSecurityProtocol()
        self.brain = AIBrain(self.config, self.db)
        self.controller = ComputerController()
        self.assistant = PersonalAssistant(self.db, default_city=self.config.settings.default_city)
        self.builder = AutonomousCodeBuilder(self.brain)
        self.video_suite = VideoEditingSuite()
        self.router = CommandRouter(
            self.db,
            self.brain,
            self.controller,
            self.assistant,
            security=self.security,
            builder=self.builder,
            video_suite=self.video_suite,
        )

        # Voice Engine (British Male en-GB-RyanNeural + SAPI5 Male Fallback + Stark Sanitizer + Auto-Wake)
        self.voice = VoiceEngine(
            config=self.config,
            on_transcript=self.sig_voice_transcript.emit,
            on_level=self.sig_audio_level.emit,
            on_state=self.sig_voice_state.emit,
            on_error=self.sig_voice_error.emit,
            security=self.security,
            on_wake=self.sig_wake_up.emit,
        )

        self._conversation_id = self.router.default_conversation_id
        self.sig_attachment_updated.connect(self._on_attachment_updated)
        self.sig_voice_transcript.connect(self._handle_user_input)
        self.sig_audio_level.connect(self._on_audio_level)
        self.sig_voice_state.connect(self._on_voice_state)
        self.sig_voice_error.connect(self._on_voice_error)
        self.sig_route_result.connect(self._on_route_result)
        self.sig_hud_weather.connect(self._apply_hud_weather)
        self.sig_wake_up.connect(self.bring_to_front)
        self.sig_new_email.connect(self._on_new_email_alert)
        self.sig_pending_result.connect(self._on_pending_exec_result)
        self.sig_visual_approval.connect(self._on_visual_approval_requested)
        self._state_lock = threading.Lock()
        self._shutting_down = False
        self._destroyed = False
        self._command_seq = 0
        self._active_dialogs: dict[str, Any] = {}
        self._weather_poll_in_flight = False
        self._email_poll_in_flight = False
        self._bg_workers: list[threading.Thread] = []
        self._seen_email_ids: set[str] = set()
        self._notified_email_ids: set[str] = set()
        self._notified_reminder_ids: set[int] = set()
        self._email_poller_initialized = False
        self._force_quit = False
        self._armor_dialog: HologramArmorDialog | None = None
        self.controller.permissions = self.router.autonomous.permissions
        self._ui_authority = self.router.autonomous.permissions.create_trusted_ui_authority()
        self._last_net_io = psutil.net_io_counters() if psutil is not None else None

        self._build_ui()
        self._live_editor_dialog: Optional[LiveFileEditorDialog] = None
        self._ppt_studio_dialog: Optional[LivePptStudioDialog] = None
        self._media_player: Any = None
        self._audio_output: Any = None
        self.mini_orb = JarvisMiniOrb()
        self.mini_orb.expand_requested.connect(self.expand_from_mini_orb)
        self.mini_orb.listen_clicked.connect(self._on_listen_clicked)
        self.mini_orb.command_triggered.connect(self._handle_user_input)
        self._setup_system_tray()
        self._load_chat_history()
        self._start_timers()

        # Start real-time microphone listener AFTER Qt window finishes initializing
        QTimer.singleShot(450, self.voice.start)
        QTimer.singleShot(600, self._fetch_hud_weather_async)
        QTimer.singleShot(900, lambda: self.voice.speak_async("J.A.R.V.I.S. online, sir. All systems operational.", language="en"))

    # ── UI Construction ───────────────────────────────────────────────────

    def _build_ui(self) -> None:
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        self.splitter = QSplitter(Qt.Horizontal)

        # Left/Primary: Exact Animated Iron Man Stark HUD
        self.hud = StarkHudCanvas(self)
        self.hud.set_template("stark_ironman")
        self.hud.command_triggered.connect(self._handle_user_input)
        self.hud.listen_clicked.connect(self._on_listen_clicked)
        self.hud.interrupt_clicked.connect(self._on_interrupt_clicked)
        self.hud.settings_clicked.connect(self._open_settings)
        self.hud.drawer_clicked.connect(self._toggle_assistant_drawer)
        self.splitter.addWidget(self.hud)

        # Right: Collapsible Chat & Personal Assistant Drawer (hidden by default so exact HUD fills screen)
        self.drawer = self._build_assistant_drawer()
        self.drawer.setVisible(False)
        self.splitter.addWidget(self.drawer)
        self.splitter.setSizes([960, 406])

        root.addWidget(self.splitter, 1)

    def _build_assistant_drawer(self) -> QFrame:
        panel = QFrame()
        panel.setObjectName("HoloPanel")
        panel.setMinimumWidth(360)
        layout = QVBoxLayout(panel)
        layout.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("J.A.R.V.I.S. CHAT & HUB")
        title.setObjectName("SectionTitle")
        self.speak_replies_btn = QPushButton("🔊 Voice: ON")
        self.speak_replies_btn.setCheckable(True)
        self.speak_replies_btn.setChecked(True)
        self.speak_replies_btn.toggled.connect(
            lambda checked: self.speak_replies_btn.setText("🔊 Voice: ON" if checked else "🔇 Silent")
        )
        clear_btn = QPushButton("Clear")
        clear_btn.clicked.connect(self._clear_chat)
        close_btn = QPushButton("✕ Hide")
        close_btn.clicked.connect(self._toggle_assistant_drawer)
        vision_btn = QPushButton("👁 Vision")
        vision_btn.setToolTip("Open Computer Vision Monitor (Screen, Camera, OCR & UI Grounding)")
        vision_btn.clicked.connect(self._open_vision_monitor)
        auto_btn = QPushButton("🤖 Auto")
        auto_btn.setToolTip("Open Autonomous Operation Mission Control")
        auto_btn.clicked.connect(self._open_autonomous_dialog)
        header.addWidget(title)
        header.addStretch()
        header.addWidget(vision_btn)
        album_btn = QPushButton("📸 Album")
        album_btn.setToolTip("Open Photoshop Album Sheet Studio (PSD Template + Photos)")
        album_btn.clicked.connect(self._open_album_studio)
        armor_btn = QPushButton("🦾 Armor")
        armor_btn.setToolTip("Open Stark Holographic 3D Armor Assembly System")
        armor_btn.clicked.connect(self._open_armor_assembly)
        header.addWidget(auto_btn)
        header.addWidget(album_btn)
        header.addWidget(armor_btn)
        header.addWidget(self.speak_replies_btn)
        header.addWidget(clear_btn)
        header.addWidget(close_btn)
        layout.addLayout(header)

        self.chat_view = QTextBrowser()
        self.chat_view.setOpenExternalLinks(True)
        self.chat_view.setMinimumHeight(200)
        layout.addWidget(self.chat_view, 3)

        self.attachment_strip = AttachmentStripWidget(panel)
        self.attachment_strip.set_provider_privacy(self.config.settings.ai_provider)
        self.attachment_strip.remove_requested.connect(self._on_remove_attachment)
        self.attachment_strip.retry_requested.connect(self._on_retry_attachment)
        self.attachment_strip.clear_all_requested.connect(self._on_clear_attachments)
        layout.addWidget(self.attachment_strip)

        input_row = QHBoxLayout()
        self.attach_btn = QPushButton("📎")
        self.attach_btn.setToolTip("Attach documents, spreadsheets, images, or code files (or drag & drop)")
        self.attach_btn.setFixedWidth(38)
        self.attach_btn.clicked.connect(self._on_pick_attachments)
        self.chat_input = QLineEdit()
        self.chat_input.setPlaceholderText("Type in English or தமிழ், or attach files with 📎 / drag & drop...")
        self.chat_input.returnPressed.connect(self._on_send_text)
        send_btn = QPushButton("Send")
        send_btn.setObjectName("AccentBtn")
        send_btn.clicked.connect(self._on_send_text)
        input_row.addWidget(self.attach_btn)
        input_row.addWidget(self.chat_input, 1)
        input_row.addWidget(send_btn)
        layout.addLayout(input_row)

        self.panels = AssistantPanelsWidget(self.db, self.assistant)
        layout.addWidget(self.panels, 4)

        return panel

    def _toggle_assistant_drawer(self) -> None:
        opening = not self.drawer.isVisible()
        self.drawer.setVisible(opening)
        if opening:
            self.chat_input.setFocus()

    def _clear_chat(self) -> None:
        self.db.clear_conversations()
        self.chat_view.clear()
        self.router.attachment_manager.clear_conversation(self._conversation_id)
        self._conversation_id = self.router.attachment_manager.new_conversation_id()
        if hasattr(self, "attachment_strip"):
            self.attachment_strip.clear_all()
        self.hud.set_live_reply("Conversation history and attachments cleared, sir.")

    # ── Universal File Attachment Handlers & Drag-and-Drop ────────────────

    def _on_pick_attachments(self) -> None:
        fmts = get_supported_formats()
        all_exts = [f"*{ext}" for grp in fmts.values() for ext in grp]
        filt = f"Supported Files ({' '.join(all_exts)});;All Files (*.*)"
        paths, _ = QFileDialog.getOpenFileNames(self, "Attach Files to J.A.R.V.I.S.", "", filt)
        if paths:
            self._attach_file_paths(paths)

    def _attach_file_paths(self, paths: list[str]) -> None:
        if hasattr(self, "attachment_strip"):
            self.attachment_strip.set_provider_privacy(self.config.settings.ai_provider)
        if not self.drawer.isVisible():
            self.drawer.setVisible(True)
        for p in paths:
            self.router.attachment_manager.add_file(
                self._conversation_id,
                p,
                on_update=lambda rec: self.sig_attachment_updated.emit(rec) if not self._shutting_down else None,
            )

    def _on_attachment_updated(self, rec: object) -> None:
        if hasattr(self, "attachment_strip"):
            self.attachment_strip.set_provider_privacy(self.config.settings.ai_provider)
            self.attachment_strip.upsert_record(rec)  # type: ignore[arg-type]

    def _on_remove_attachment(self, attachment_id: str) -> None:
        self.router.attachment_manager.remove_attachment(self._conversation_id, attachment_id)
        if hasattr(self, "attachment_strip"):
            self.attachment_strip.remove_card(attachment_id)

    def _on_retry_attachment(self, attachment_id: str) -> None:
        if hasattr(self, "attachment_strip"):
            self.attachment_strip.remove_card(attachment_id)
        self.router.attachment_manager.retry_attachment(
            self._conversation_id,
            attachment_id,
            on_update=lambda rec: self.sig_attachment_updated.emit(rec) if not self._shutting_down else None,
        )

    def _on_clear_attachments(self) -> None:
        self.router.attachment_manager.clear_conversation(self._conversation_id)
        if hasattr(self, "attachment_strip"):
            self.attachment_strip.clear_all()

    def dragEnterEvent(self, event) -> None:  # type: ignore[override]
        if event.mimeData() and event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dropEvent(self, event) -> None:  # type: ignore[override]
        if event.mimeData() and event.mimeData().hasUrls():
            local_paths = [u.toLocalFile() for u in event.mimeData().urls() if u.isLocalFile()]
            if local_paths:
                self._attach_file_paths(local_paths)
                event.acceptProposedAction()
                return
        super().dropEvent(event)

    # ── Timers (Live Telemetry, Weather, Due Reminders) ───────────────────

    def _start_timers(self) -> None:
        self._telemetry_timer = QTimer(self)
        self._telemetry_timer.timeout.connect(self._update_telemetry)
        self._telemetry_timer.start(2000)
        self._update_telemetry()

        self._weather_timer = QTimer(self)
        self._weather_timer.timeout.connect(self._fetch_hud_weather_async)
        self._weather_timer.start(900000)

        self._reminder_timer = QTimer(self)
        self._reminder_timer.timeout.connect(self._check_due_reminders)
        self._reminder_timer.start(15000)

        # Proactive New Email Monitor (polls quietly every 60s when Gmail is connected)
        self._email_timer = QTimer(self)
        self._email_timer.timeout.connect(self._poll_new_emails_async)
        self._email_timer.start(60000)
        QTimer.singleShot(3000, self._poll_new_emails_async)

        # Safely poll mic audio level on the Qt GUI thread (never emit Qt signals from PortAudio C thread)
        self._level_timer = QTimer(self)
        self._level_timer.timeout.connect(lambda: self.hud.set_audio_level(self.voice.latest_level))
        self._level_timer.start(40)

    def _update_telemetry(self) -> None:
        info = self.controller.get_system_info()
        up_str, down_str = "0.0 KB/s", "0.0 KB/s"
        if psutil is not None:
            now_io = psutil.net_io_counters()
            if self._last_net_io is not None:
                up_kb = max(0.0, (now_io.bytes_sent - self._last_net_io.bytes_sent) / 2048.0)
                down_kb = max(0.0, (now_io.bytes_recv - self._last_net_io.bytes_recv) / 2048.0)
                up_str = f"{up_kb:.1f} KB/s"
                down_str = f"{down_kb:.1f} KB/s"
            self._last_net_io = now_io

        self.hud.set_telemetry(
            cpu=float(info["cpu_percent"]),
            ram=float(info["ram_percent"]),
            disk=float(info["disk_percent"]),
            disk_used_gb=float(info.get("ram_used_gb", 0.0)),
            disk_total_gb=float(info.get("ram_total_gb", 0.0)),
            battery=info.get("battery_percent"),
            ip_addr=_get_local_ip(),
            net_up=up_str,
            net_down=down_str,
        )

    def _spawn_bg_worker(self, name: str, target) -> threading.Thread | None:
        with self._state_lock:
            if self._shutting_down:
                return None
            self._bg_workers = [t for t in self._bg_workers if t.is_alive()]

            def _wrapped() -> None:
                try:
                    target()
                finally:
                    with self._state_lock:
                        self._bg_workers = [t for t in self._bg_workers if t.is_alive()]

            t = threading.Thread(target=_wrapped, name=name, daemon=True)
            self._bg_workers.append(t)
        t.start()
        return t

    def _fetch_hud_weather_async(self) -> None:
        with self._state_lock:
            if self._shutting_down or self._weather_poll_in_flight:
                return
            self._weather_poll_in_flight = True
        city = self.config.settings.default_city or "Madurai"

        def _worker() -> None:
            try:
                try:
                    wx = self.assistant.fetch_weather(city)
                    lines = [
                        f"{wx['city']}",
                        f"Today: {wx['temperature_c']}°C",
                        f"{wx['condition']}",
                        f"Feels: {wx['feels_like_c']}°C",
                        f"Hum: {wx['humidity_pct']}% | {wx['wind_kmh']} km/h",
                    ]
                except Exception:
                    lines = [city, "Offline", "Check internet"]
                if not self._shutting_down:
                    self.sig_hud_weather.emit(lines)
            finally:
                with self._state_lock:
                    self._weather_poll_in_flight = False

        self._spawn_bg_worker("jarvis-weather-poll", _worker)

    def _apply_hud_weather(self, lines: list[str]) -> None:
        self.hud.set_weather_lines(lines)

    def _poll_new_emails_async(self) -> None:
        with self._state_lock:
            if self._shutting_down or self._email_poll_in_flight:
                return
            self._email_poll_in_flight = True
            seen_snapshot = set(self._seen_email_ids)
            init_flag = self._email_poller_initialized

        def _worker() -> None:
            try:
                new_mails, updated_ids = self.router.workspace.check_new_emails(
                    seen_snapshot,
                    initialized=init_flag,
                )
                to_notify: list[dict[str, str]] = []
                with self._state_lock:
                    self._seen_email_ids |= updated_ids
                    self._email_poller_initialized = True
                    for mail in new_mails:
                        mid = str(mail.get("id", ""))
                        if mid and mid not in self._notified_email_ids:
                            self._notified_email_ids.add(mid)
                            to_notify.append(mail)
                for mail in to_notify:
                    self.router.last_incoming_email = mail
                    if not self._shutting_down:
                        self.sig_new_email.emit(
                            f"New email from {mail['sender']}: {mail['subject']}, sir. Would you like me to write a reply?"
                        )
            finally:
                with self._state_lock:
                    self._email_poll_in_flight = False

        self._spawn_bg_worker("jarvis-email-poll", _worker)

    def _on_new_email_alert(self, msg: str) -> None:
        self.hud.set_live_reply(msg)
        self._append_chat_bubble("J.A.R.V.I.S.", msg)
        if hasattr(self, "tray_icon") and self.tray_icon.isVisible() and not self.isVisible():
            self.tray_icon.showMessage("J.A.R.V.I.S. — New Gmail", msg, QSystemTrayIcon.Information, 4000)
        if not hasattr(self, "speak_replies_btn") or self.speak_replies_btn.isChecked():
            self.voice.speak_async(msg, language="en")

    def _check_due_reminders(self) -> None:
        due = self.db.get_due_reminders()
        for rem in due:
            rid = int(rem["id"])
            with self._state_lock:
                if rid in self._notified_reminder_ids:
                    continue
                self._notified_reminder_ids.add(rid)
            self.db.mark_reminder_notified(rid)
            msg = f"Reminder Alert: {rem['title']} (scheduled for {rem['remind_at']})."
            self.hud.set_live_reply(msg)
            self._append_chat_bubble("J.A.R.V.I.S.", msg)
            self.voice.speak_async(msg, language="en")
            self.panels.refresh_reminders()

    # ── Interaction & Voice Handlers ──────────────────────────────────────

    def _on_send_text(self) -> None:
        text = self.chat_input.text().strip()
        if not text:
            return
        self.chat_input.clear()
        self._handle_user_input(text)

    def _handle_user_input(self, text: str) -> None:
        cleaned = text.strip()
        if not cleaned:
            return
        self._append_chat_bubble("You", cleaned)
        self.hud.set_heard_text(f'"{cleaned}"')
        self._on_voice_state("THINKING")
        self.hud.set_live_reply(f"Processing: {cleaned}...")

        def _worker() -> None:
            try:
                result = self.router.process(cleaned, conversation_id=self._conversation_id)
            except Exception as exc:
                result = RouteResponse(
                    reply_text=f"Error processing command: {exc}",
                    intent="runtime_error",
                    language="en",
                    status="ERROR",
                )
            if not self._shutting_down:
                self.sig_route_result.emit(result)

        self._spawn_bg_worker("jarvis-command-worker", _worker)

    def _on_route_result(self, result: RouteResponse) -> None:
        sanitized = self.security.sanitize_for_speech(result.reply_text)
        self.hud.set_live_reply(sanitized)
        self._append_chat_bubble("J.A.R.V.I.S.", result.reply_text)
        self.panels.refresh_history()
        if result.refresh_panels:
            self.panels.refresh_all()
        if getattr(result, "open_ui_studio", False):
            self._open_ui_templates()
        elif result.intent == "open_vision_monitor":
            self._open_vision_monitor()
        elif result.intent == "open_autonomous_dialog":
            self._open_autonomous_dialog()
        elif result.intent == "open_album_studio":
            self._open_album_studio()
        elif result.intent == "open_armor_assembly":
            self._open_armor_assembly()
        elif result.intent == "armor_command" and result.pending_action:
            dlg = self._ensure_armor_dialog()
            dlg.apply_voice_command(
                str(result.pending_action.get("armor_action", "")),
                str(result.pending_action.get("target", "")),
            )
        elif result.intent == "hud_shrink":
            self.shrink_to_mini_orb()
        elif result.intent == "hud_expand":
            self.expand_from_mini_orb()
        elif result.intent == "wake_greeting":
            self.bring_to_front()

        media_act = getattr(result, "media_action", None)
        if isinstance(media_act, dict) and media_act.get("action"):
            self._handle_media_action(media_act)

        ppt_act = getattr(result, "ppt_studio_action", None)
        live_act = getattr(result, "live_editor_action", None)
        if isinstance(ppt_act, dict) and ppt_act.get("action") == "swap_color":
            if self._ppt_studio_dialog is not None:
                swapped = self._ppt_studio_dialog.swap_palette(str(ppt_act.get("color_hint", "")))
                self.hud.set_live_reply(f"Swapped PPT colors to {swapped.get('new_theme', 'new theme')}, sir.")
            else:
                self.hud.set_live_reply("Create or open a PPT first, sir, and I'll swap its colors live.")
        elif isinstance(ppt_act, dict) and ppt_act.get("file_path"):
            self._open_live_ppt_studio(ppt_act)
        elif isinstance(live_act, dict) and live_act.get("file_path"):
            self._open_live_file_editor(live_act, auto_save=False)
        elif hasattr(self, "mini_orb") and self.mini_orb.isVisible() and result.intent not in {"hud_shrink", "hud_expand"}:
            self.mini_orb.show_reply(sanitized)

        if result.requires_confirmation and result.pending_action:
            self.voice.speak_async(result.reply_text, language=result.language)
            pending = dict(result.pending_action)
            pm = self.router.autonomous.permissions
            kind = str(pending.get("type", "")).strip().lower()
            atype, bound_args = pm.map_pending_action(pending)
            action_id = "GMAIL-SEND" if kind == "gmail_send" else ("SHOPPING-CHECKOUT" if kind == "shopping_checkout" else "PENDING-1")
            challenge = pm.create_approval_challenge("UI-DIRECT", action_id, atype, bound_args)
            dlg = ConfirmationDialog(pending, self, challenge=challenge, ui_authority=self._ui_authority)
            if dlg.exec() and dlg.approval_receipt is not None:
                approval_token = pm.grant_authenticated_approval(dlg.approval_receipt)

                if kind == "autonomous_visual":
                    self.hud.set_live_reply("Starting visual autonomous mission in background, sir...")
                    self._run_visual_mission_async(pending, result.intent)
                    return

                from jarvis.core.computer_control import ActionResult
                if kind == "gmail_send":
                    w_res = self.router.workspace.send_email(
                        pending["to"],
                        pending["subject"],
                        pending["body"],
                        confirmed=True,
                        permission_manager=pm,
                        approval_token=approval_token,
                    )
                    exec_res = ActionResult(ok=w_res.ok, message=w_res.message)
                elif kind == "shopping_checkout":
                    s_res = self.router.shopping_agent.execute_approved_checkout(
                        pending,
                        permission_manager=pm,
                        approval_token=approval_token,
                        mission_id="UI-DIRECT",
                        action_id=action_id,
                    )
                    exec_res = ActionResult(ok=s_res.ok, message=s_res.message)
                else:
                    exec_res = self.controller.execute_pending_action(
                        pending,
                        permission_manager=pm,
                        approval_token=approval_token,
                        mission_id="UI-DIRECT",
                        action_id=action_id,
                    )
                if kind == "file_edit" and exec_res.ok and self._live_editor_dialog is not None:
                    self._live_editor_dialog.auto_save_after_animation = False
                    self._live_editor_dialog.start_live_edit_animation(str(pending.get("content", "")))
                self._on_pending_exec_result((result.intent, pending), exec_res)
            else:
                cancel_msg = "Operation cancelled per your instruction, sir."
                self.hud.set_live_reply(cancel_msg)
                self._append_chat_bubble("J.A.R.V.I.S.", cancel_msg)
                self.voice.speak_async(cancel_msg, language="en")
            return

        self._on_voice_state("STANDBY")
        if not hasattr(self, "speak_replies_btn") or self.speak_replies_btn.isChecked():
            self.voice.speak_async(result.reply_text, language=result.language)

    def _run_visual_mission_async(self, pending: dict[str, object], intent: str) -> None:
        def _approval_cb(item, challenge=None):
            if self._shutting_down or challenge is None:
                return None
            ev = threading.Event()
            box: dict[str, object] = {"receipt": None}
            self.sig_visual_approval.emit(item, challenge, ev, box)
            ev.wait(timeout=60.0)
            return box["receipt"] if not self._shutting_down else None

        def _worker() -> None:
            from jarvis.core.computer_control import ActionResult
            rep = self.router.autonomous.execute_visual_goal(
                goal=str(pending.get("goal", "")),
                vision=self.router.vision,
                step_runner=lambda cmd: self.router._dispatch(cmd, str(pending.get("lang", "en"))),
                allow_gui_actions=True,
                approval_callback=_approval_cb,
            )
            if not self._shutting_down:
                self.sig_pending_result.emit((intent, pending), ActionResult(ok=rep.ok, message=rep.summary))

        self._spawn_bg_worker("jarvis-visual-mission", _worker)

    def _on_visual_approval_requested(self, item, challenge, ev: threading.Event, box: dict[str, object]) -> None:
        import json as _json
        pending = {
            "risk": item.risk_level.value,
            "summary": f"{item.action_type} ({item.action_id}): {_json.dumps(item.arguments)}",
        }
        dlg = ConfirmationDialog(pending, self, challenge=challenge, ui_authority=self._ui_authority)
        if dlg.exec():
            box["receipt"] = dlg.approval_receipt
        ev.set()

    def _on_pending_exec_result(self, meta: tuple[str, dict[str, object]], exec_res) -> None:
        intent, pending = meta
        self.hud.set_live_reply(exec_res.message)
        self._append_chat_bubble("J.A.R.V.I.S.", exec_res.message)
        self.db.log_command(
            str(pending.get("summary", "confirmed_action")),
            intent,
            "APPROVED" if exec_res.ok else "ERROR",
            exec_res.message,
        )
        self.panels.refresh_history()
        self.voice.speak_async(exec_res.message, language="en")

    def _on_listen_clicked(self) -> None:
        if not self.voice.is_running:
            self.voice.start()
        self.voice.trigger_manual_listen()
        self.hud.set_heard_text("🎙 Listening... speak now, sir")
        self.hud.set_live_reply("Listening for your command, sir...")

    def _on_interrupt_clicked(self) -> None:
        self.voice.interrupt_speech()
        self.hud.set_live_reply("Speech interrupted. Ready, sir.")

    def _on_audio_level(self, level: float) -> None:
        self.hud.set_audio_level(level)
        if hasattr(self, "mini_orb"):
            self.mini_orb.set_audio_level(level)

    def _on_voice_state(self, state: str) -> None:
        self.hud.set_voice_state(state)
        if hasattr(self, "mini_orb"):
            self.mini_orb.set_voice_state(state)

    def _on_voice_error(self, message: str) -> None:
        self.hud.set_live_reply(message)
        self._append_chat_bubble("SYSTEM", message)

    def _open_singleton_dialog(self, key: str, factory) -> Any:
        existing = self._active_dialogs.get(key)
        if existing is not None and existing.isVisible():
            existing.raise_()
            existing.activateWindow()
            return existing
        dlg = factory()
        self._active_dialogs[key] = dlg
        try:
            dlg.exec()
        finally:
            self._active_dialogs.pop(key, None)
        return dlg

    def _open_album_studio(self) -> None:
        self._open_singleton_dialog("album", lambda: AlbumSheetBuilderDialog(self.router.photoshop, self))

    def _ensure_armor_dialog(self) -> HologramArmorDialog:
        if self._armor_dialog is None:
            self._armor_dialog = HologramArmorDialog(engine=self.router.armor_engine, parent=self)
        self._armor_dialog.show()
        self._armor_dialog.raise_()
        self._armor_dialog.activateWindow()
        return self._armor_dialog

    def _open_armor_assembly(self) -> None:
        self._ensure_armor_dialog()

    def _open_vision_monitor(self) -> None:
        self._open_singleton_dialog("vision", lambda: VisionMonitorDialog(self.router.vision, self))

    def _open_autonomous_dialog(self) -> None:
        self._open_singleton_dialog("autonomous", lambda: AutonomousMissionDialog(self.router, self, ui_authority=self._ui_authority))

    def _open_ui_templates(self) -> None:
        dlg = UITemplateDialog(current_template=self.config.settings.hud_template, parent=self)
        if dlg.exec():
            chosen = dlg.selected_template
            self.config.settings.hud_template = chosen
            self.config.save_settings()
            self.hud.set_template(chosen)
            self.hud.set_live_reply(f"HUD switched to '{chosen.replace('_', ' ').title()}' template, sir.")

    def _open_settings(self) -> None:
        dlg = SettingsDialog(self.config, self.brain, self, voice_engine=self.voice)
        if dlg.exec():
            self.assistant.default_city = self.config.settings.default_city
            self._fetch_hud_weather_async()
            self.voice.stop()
            self.voice.start()
            self.hud.set_live_reply("System configuration updated, sir.")

    # ── Chat Rendering ────────────────────────────────────────────────────

    def _load_chat_history(self) -> None:
        self.chat_view.clear()
        for msg in self.db.get_recent_messages(limit=30):
            sender = "You" if msg["role"] == "user" else "J.A.R.V.I.S."
            self._append_chat_bubble(sender, msg["content"], ts=msg["created_at"][-8:])

    def _append_chat_bubble(self, sender: str, text: str, ts: str | None = None) -> None:
        stamp = ts or datetime.now().strftime("%H:%M:%S")
        safe_text = html.escape(text).replace("\n", "<br>")
        color = "#7DF9FF" if sender == "You" else ("#F59E0B" if sender == "SYSTEM" else "#00F0FF")
        bg = "rgba(0, 120, 160, 45)" if sender == "You" else "rgba(0, 240, 255, 22)"
        block = (
            f"<div style='margin:6px 0; padding:8px 10px; background:{bg}; "
            f"border-left:3px solid {color}; border-radius:6px;'>"
            f"<span style='color:{color}; font-family:Consolas; font-weight:bold;'>{sender}</span> "
            f"<span style='color:#64748B; font-size:10px;'>[{stamp}]</span><br>"
            f"<span style='color:#E0F7FA;'>{safe_text}</span></div>"
        )
        self.chat_view.append(block)

    # ── Always-On System Tray & Auto-Wake ─────────────────────────────────

    def _create_tray_icon(self) -> QIcon:
        pm = QPixmap(64, 64)
        pm.fill(Qt.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setBrush(QColor(5, 14, 28))
        p.setPen(QPen(QColor(0, 240, 255), 5))
        p.drawEllipse(6, 6, 52, 52)
        p.setPen(QPen(QColor(125, 249, 255), 3))
        p.drawEllipse(18, 18, 28, 28)
        p.end()
        return QIcon(pm)

    def _setup_system_tray(self) -> None:
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        self.tray_icon = QSystemTrayIcon(self._create_tray_icon(), self)
        self.tray_icon.setToolTip("J.A.R.V.I.S. — Listening for 'Hey Jarvis'")
        self._tray_menu = QMenu(self)
        act_show = QAction("Open J.A.R.V.I.S. HUD", self)
        act_show.triggered.connect(self.bring_to_front)
        act_mini = QAction("Shrink to Glowing Circle", self)
        act_mini.triggered.connect(self.shrink_to_mini_orb)
        act_listen = QAction("Listen Now", self)
        act_listen.triggered.connect(lambda _checked=False: (self.bring_to_front(), self._on_listen_clicked()))
        act_quit = QAction("Quit Completely", self)
        act_quit.triggered.connect(self._quit_completely)
        self._tray_menu.addAction(act_show)
        self._tray_menu.addAction(act_mini)
        self._tray_menu.addAction(act_listen)
        self._tray_menu.addSeparator()
        self._tray_menu.addAction(act_quit)
        self.tray_icon.setContextMenu(self._tray_menu)
        self.tray_icon.activated.connect(
            lambda reason: self.bring_to_front() if reason == QSystemTrayIcon.DoubleClick else None
        )
        self.tray_icon.show()

    def _open_live_file_editor(self, action: dict, auto_save: bool = False) -> LiveFileEditorDialog:
        """Open the Live Visual File Editor so the user watches edits live while J.A.R.V.I.S. turns into a circle."""
        file_path = str(action.get("file_path", ""))
        orig_txt = str(action.get("original_content", ""))
        new_txt = str(action.get("new_content", orig_txt))
        instr = str(action.get("instruction", ""))
        mode = str(action.get("mode", "open"))

        if self._live_editor_dialog is not None:
            try:
                self._live_editor_dialog.close()
            except Exception:
                pass

        rep_old = str(action.get("replace_old", "") or "")
        rep_new = str(action.get("replace_new", "") or "")
        rep_pair = (rep_old, rep_new) if rep_old else None
        dlg = LiveFileEditorDialog(
            file_path=file_path,
            original_content=orig_txt,
            new_content=new_txt,
            instruction=instr,
            mode=mode,
            auto_save_after_animation=auto_save,
            replace_pair=rep_pair,
            parent=None,
            fs_guard=getattr(self.controller, "_fs_guard", None),
            allowed_roots=([self.controller.workspace_root] if getattr(self.controller, "strict_workspace", False) else None),
        )
        self._live_editor_dialog = dlg

        if action.get("shrink_to_circle", True):
            self.shrink_to_mini_orb()
            if hasattr(self, "mini_orb"):
                self.mini_orb.set_editing_mode(True, Path(file_path).name, 0.0)

        dlg.editing_progress.connect(
            lambda pct, fname: self.mini_orb.set_editing_mode(True, fname, pct) if hasattr(self, "mini_orb") else None
        )
        dlg.ai_edit_requested.connect(
            lambda fpath, inst: self._handle_user_input(f"edit file {fpath} to {inst}")
        )
        dlg.editor_closed.connect(self._on_live_editor_closed)
        dlg.show()
        dlg.raise_()
        return dlg

    def _on_live_editor_closed(self) -> None:
        self._live_editor_dialog = None
        if hasattr(self, "mini_orb"):
            self.mini_orb.set_editing_mode(False)
        self.expand_from_mini_orb()

    def _open_live_ppt_studio(self, action: dict[str, Any]) -> LivePptStudioDialog:
        """Shrink J.A.R.V.I.S. into Circle Mode and show grabbed colors, fonts, and live slide typing before launching WPS & Slides."""
        if self._ppt_studio_dialog is not None:
            try:
                self._ppt_studio_dialog.close()
            except Exception:
                pass
        fpath = str(action.get("file_path", ""))
        manifest = action.get("manifest") if isinstance(action.get("manifest"), dict) else {}
        dlg = LivePptStudioDialog(
            file_path=fpath,
            manifest=manifest,
            auto_launch_wps_and_slides=bool(action.get("open_wps", True) or action.get("open_slides", True)),
            parent=None,
        )
        self._ppt_studio_dialog = dlg
        self.shrink_to_mini_orb()
        if hasattr(self, "mini_orb"):
            self.mini_orb.set_editing_mode(True, filename=Path(fpath).name, progress=0.05)
        dlg.build_progress.connect(
            lambda prog, fname: self.mini_orb.set_editing_mode(True, filename=fname, progress=prog)
            if hasattr(self, "mini_orb")
            else None
        )
        dlg.studio_closed.connect(self._on_ppt_studio_closed)
        dlg.show()
        dlg.raise_()
        dlg.start_live_showcase()
        return dlg

    def _on_ppt_studio_closed(self) -> None:
        self._ppt_studio_dialog = None
        if hasattr(self, "mini_orb"):
            self.mini_orb.set_editing_mode(False)
        self.expand_from_mini_orb()

    def _ensure_in_app_media_player(self) -> bool:
        if self._media_player is not None:
            return True
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

            self._audio_output = QAudioOutput(self)
            self._audio_output.setVolume(0.85)
            self._media_player = QMediaPlayer(self)
            self._media_player.setAudioOutput(self._audio_output)
            try:
                self._media_player.errorOccurred.connect(
                    lambda _err, msg="": self.hud.set_live_reply(f"Audio playback error: {msg or _err}")
                )
            except Exception:
                pass
            return True
        except Exception as exc:
            self.hud.set_live_reply(f"In-app audio player unavailable: {exc}")
            return False

    def _handle_media_action(self, action: dict[str, Any]) -> None:
        act = str(action.get("action", "")).strip().lower()
        if act == "stop":
            if self._media_player is not None:
                try:
                    self._media_player.stop()
                except Exception:
                    pass
            return
        if not self._ensure_in_app_media_player():
            return
        try:
            from PySide6.QtCore import QUrl

            if act == "play_stream":
                target = str(action.get("url", "")).strip()
                if target:
                    self._media_player.stop()
                    p = Path(target)
                    source_url = QUrl.fromLocalFile(str(p)) if p.exists() else QUrl(target)
                    self._media_player.setSource(source_url)
                    self._media_player.play()
            elif act == "pause":
                self._media_player.pause()
            elif act == "resume":
                self._media_player.play()
        except Exception as exc:
            self.hud.set_live_reply(f"Audio playback error: {exc}")

    def shrink_to_mini_orb(self) -> None:
        """Collapse the full HUD into a floating glowing Arc Reactor circle."""
        from PySide6.QtWidgets import QApplication
        if self.mini_orb.pos().isNull():
            screen = QApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                self.mini_orb.move(geo.right() - 360, geo.bottom() - 140)
        self.hide()
        self.mini_orb.show()
        self.mini_orb.raise_()

    def expand_from_mini_orb(self) -> None:
        """Restore the full normal J.A.R.V.I.S. HUD from the mini glowing circle."""
        if hasattr(self, "mini_orb"):
            self.mini_orb.set_editing_mode(False)
            self.mini_orb.hide()
        self.bring_to_front()

    def bring_to_front(self) -> None:
        """Auto-open and reliably bring J.A.R.V.I.S. HUD to the foreground on clap or 'Wake up Jarvis'."""
        if hasattr(self, "mini_orb") and self.mini_orb.isVisible():
            self.mini_orb.hide()
        self.setWindowState((self.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
        self.showNormal()
        self.raise_()
        self.activateWindow()
        import os as _os
        if _os.name == "nt":
            try:
                import ctypes as _ctypes
                hwnd = int(self.winId())
                _ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                _ctypes.windll.user32.SetForegroundWindow(hwnd)
            except Exception:
                pass
        self.hud.set_live_reply("I'm awake and at your service, sir.")

    def hide_to_tray(self, notify: bool = True) -> None:
        self.hide()
        if notify and hasattr(self, "tray_icon") and self.tray_icon.isVisible():
            self.tray_icon.showMessage(
                "J.A.R.V.I.S. Standing By",
                "Still listening in the background. Say 'Hey Jarvis' anytime to reopen.",
                QSystemTrayIcon.Information,
                2500,
            )

    def shutdown_background_services(self, wait_timeout: float = 2.0) -> None:
        """Stop all timers, cancel active missions, stop voice, and join tracked background workers cleanly."""
        with self._state_lock:
            self._shutting_down = True
            self._destroyed = True
            workers = list(self._bg_workers)
        for timer_name in ("_telemetry_timer", "_weather_timer", "_reminder_timer", "_email_timer", "_level_timer"):
            timer = getattr(self, timer_name, None)
            if timer is not None:
                try:
                    timer.stop()
                except Exception:
                    pass
        if getattr(self, "_ppt_studio_dialog", None) is not None:
            try:
                self._ppt_studio_dialog.close()
            except Exception:
                pass
        if getattr(self, "_armor_dialog", None) is not None:
            try:
                self._armor_dialog.close()
            except Exception:
                pass
        if getattr(self, "_media_player", None) is not None:
            try:
                self._media_player.stop()
            except Exception:
                pass
        try:
            self.router.music.stop_local()
        except Exception:
            pass
        self.voice.stop()
        self.router.autonomous.missions.shutdown(wait_timeout=wait_timeout)
        self.router.attachment_manager.shutdown()
        for t in workers:
            if t.is_alive():
                t.join(timeout=0.5)

    def _quit_completely(self) -> None:
        self._force_quit = True
        if hasattr(self, "mini_orb"):
            self.mini_orb.close()
        self.shutdown_background_services()
        if hasattr(self, "tray_icon"):
            self.tray_icon.hide()
        QApplication.quit()

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if not self._force_quit and hasattr(self, "tray_icon") and self.tray_icon.isVisible():
            event.ignore()
            self.hide_to_tray(notify=True)
            return
        self.shutdown_background_services()
        super().closeEvent(event)
