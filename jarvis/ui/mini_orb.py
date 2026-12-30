"""Floating Always-On-Top Glowing Arc Reactor Mini Orb + Compact Typing Bar for J.A.R.V.I.S.

When the user says 'small yourself' (or 'mini mode'), the full HUD collapses into this
compact, draggable glowing circle with an attached typing box right beside it so both
voice and typing work seamlessly even without a microphone.
Double-clicking the circle or saying 'expand to normal' restores the full normal HUD.
"""

from __future__ import annotations

import math
from typing import Optional

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QTextEdit, QVBoxLayout, QWidget
)

from jarvis.ui.stark_hud import STATE_COLORS


class JarvisMiniOrb(QWidget):
    """Draggable, translucent, always-on-top glowing Arc Reactor circle with inline typing box."""

    expand_requested = Signal()
    listen_clicked = Signal()
    command_triggered = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.Tool
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFixedSize(336, 112)
        self.setCursor(Qt.PointingHandCursor)
        self.setToolTip("J.A.R.V.I.S. Mini Core — Click Orb to Speak | Type Next to Orb | Double-Click Orb to Expand")

        self._state = "STANDBY"
        self._audio_level = 0.08
        self._smoothed_level = 0.08
        self._angle_outer = 0.0
        self._angle_inner = 0.0
        self._pulse_phase = 0.0

        self._drag_offset: Optional[QPoint] = None
        self._drag_moved = False
        self._editing_mode: bool = False
        self._editing_filename: str = ""
        self._editing_progress: float = 0.0

        # Compact typing box + Send button right beside the glowing circle
        self.input_box = QLineEdit(self)
        self.input_box.setPlaceholderText("Type command...")
        self.input_box.setGeometry(114, 38, 166, 36)
        self.input_box.setStyleSheet(
            "QLineEdit { background: rgba(5, 16, 32, 232); color: #ECFEFF; "
            "border: 1px solid rgba(0, 229, 255, 185); border-radius: 10px; "
            "font-family: 'Segoe UI', Consolas; font-size: 12px; padding: 4px 10px; }"
            "QLineEdit:focus { border: 1.5px solid #00F0FF; }"
        )
        self.input_box.returnPressed.connect(self._emit_text)

        self.send_btn = QPushButton("➤", self)
        self.send_btn.setGeometry(284, 38, 42, 36)
        self.send_btn.setCursor(Qt.PointingHandCursor)
        self.send_btn.setToolTip("Send typed command")
        self.send_btn.setStyleSheet(
            "QPushButton { background: rgba(0, 190, 230, 225); color: #02101C; "
            "border: 1px solid #7DF9FF; border-radius: 10px; font-weight: bold; font-size: 13px; }"
            "QPushButton:hover { background: #00F5D4; }"
        )
        self.send_btn.clicked.connect(self._emit_text)

        self._reply_popup = QFrame(None)
        self._reply_popup.setWindowFlags(
            Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Tool
        )
        self._reply_popup.setFixedSize(360, 210)
        self._reply_popup.setStyleSheet(
            "QFrame { background: rgba(5, 14, 28, 240); border: 1.5px solid #00E5FF; border-radius: 12px; }"
        )
        pop_layout = QVBoxLayout(self._reply_popup)
        pop_layout.setContentsMargins(10, 8, 10, 8)
        pop_layout.setSpacing(6)
        pop_hdr = QHBoxLayout()
        self._reply_title = QLabel("J.A.R.V.I.S. — MINI CORE")
        self._reply_title.setStyleSheet("color: #00E5FF; font-family: 'Segoe UI', Consolas; font-size: 11px; font-weight: bold; border: none;")
        pop_hdr.addWidget(self._reply_title)
        pop_hdr.addStretch()
        btn_expand_pop = QPushButton("Expand HUD")
        btn_expand_pop.setStyleSheet(
            "QPushButton { background: rgba(0, 180, 220, 190); color: #02101C; border-radius: 6px; padding: 2px 8px; font-size: 10px; font-weight: bold; }"
        )
        btn_expand_pop.clicked.connect(self.expand_requested.emit)
        pop_hdr.addWidget(btn_expand_pop)
        btn_close_pop = QPushButton("✕")
        btn_close_pop.setFixedSize(20, 20)
        btn_close_pop.setStyleSheet(
            "QPushButton { background: transparent; color: #94A3B8; border: none; font-weight: bold; }"
            "QPushButton:hover { color: #FFFFFF; }"
        )
        btn_close_pop.clicked.connect(self._reply_popup.hide)
        pop_hdr.addWidget(btn_close_pop)
        pop_layout.addLayout(pop_hdr)

        self._reply_text = QTextEdit()
        self._reply_text.setReadOnly(True)
        self._reply_text.setStyleSheet(
            "QTextEdit { background: rgba(2, 9, 20, 210); color: #ECFEFF; border: 1px solid rgba(0, 229, 255, 80); "
            "border-radius: 8px; font-family: 'Segoe UI', Consolas; font-size: 12px; padding: 6px; }"
        )
        pop_layout.addWidget(self._reply_text, 1)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(30)

    def _emit_text(self) -> None:
        txt = self.input_box.text().strip()
        if txt:
            self.input_box.clear()
            self.command_triggered.emit(txt)

    def set_voice_state(self, state: str) -> None:
        self._state = state.upper()
        self.update()

    def set_audio_level(self, level: float) -> None:
        self._audio_level = max(0.0, min(1.0, float(level)))

    def show_reply(self, text: str, title: str = "J.A.R.V.I.S. — MINI CORE") -> None:
        """Display an instant summary, research answer, or homework solution beside the Circle Orb."""
        clean = (text or "").strip()
        if not clean:
            return
        self._reply_title.setText(title)
        self._reply_text.setPlainText(clean)
        px = max(12, self.x() - 24)
        py = max(12, self.y() - self._reply_popup.height() - 10)
        self._reply_popup.move(px, py)
        self._reply_popup.show()
        self._reply_popup.raise_()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        if hasattr(self, "_reply_popup"):
            self._reply_popup.hide()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        if hasattr(self, "_reply_popup"):
            self._reply_popup.close()
        super().closeEvent(event)

    def set_editing_mode(self, active: bool, filename: str = "", progress: float = 0.0) -> None:
        """Morph the mini orb into a pure 112x112 floating glowing circle while live-editing a file."""
        self._editing_mode = bool(active)
        self._editing_filename = str(filename or "")
        self._editing_progress = max(0.0, min(1.0, float(progress)))
        if self._editing_mode:
            self._state = "THINKING"
            self.input_box.hide()
            self.send_btn.hide()
            self.setFixedSize(112, 112)
            pct = int(self._editing_progress * 100)
            self.setToolTip(f"J.A.R.V.I.S. Editing {self._editing_filename} ({pct}%) — Double-Click Circle to Expand HUD")
        else:
            self._state = "STANDBY"
            self.setFixedSize(336, 112)
            self.input_box.show()
            self.send_btn.show()
            self.setToolTip("J.A.R.V.I.S. Mini Core — Click Orb to Speak | Type Next to Orb | Double-Click Orb to Expand")
        self.update()

    def _tick(self) -> None:
        speed = {
            "STANDBY": 1.0,
            "LISTENING": 2.6,
            "THINKING": 3.4,
            "SPEAKING": 2.2,
            "MUTED": 0.25,
            "OFFLINE": 0.0,
        }.get(self._state, 1.0)
        self._angle_outer = (self._angle_outer + 1.8 * speed) % 360.0
        self._angle_inner = (self._angle_inner - 2.6 * speed) % 360.0
        self._pulse_phase = (self._pulse_phase + 0.11 * max(0.7, speed)) % (2 * math.pi)

        target = self._audio_level
        if self._state == "SPEAKING":
            target = max(target, 0.45 + 0.30 * abs(math.sin(self._pulse_phase * 2.2)))
        elif self._state == "LISTENING":
            target = max(target, 0.32 + 0.22 * abs(math.sin(self._pulse_phase * 2.8)))
        self._smoothed_level = self._smoothed_level * 0.72 + target * 0.28
        if self.isVisible():
            self.update()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self._drag_moved = False
            event.accept()
            return
        if event.button() == Qt.RightButton:
            menu = QMenu(self)
            act_sum_page = menu.addAction("Summarize Open Page / Screen")
            act_solve_hw = menu.addAction("Solve Homework on Screen")
            menu.addSeparator()
            act_expand = menu.addAction("Expand to Normal HUD")
            act_listen = menu.addAction("Listen Now")
            chosen = menu.exec(event.globalPosition().toPoint())
            if chosen == act_sum_page:
                self.command_triggered.emit("what is in this page please summarize")
            elif chosen == act_solve_hw:
                self.command_triggered.emit("solve this homework on my screen")
            elif chosen == act_expand:
                self.expand_requested.emit()
            elif chosen == act_listen:
                self.listen_clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_offset is not None and (event.buttons() & Qt.LeftButton):
            new_pos = event.globalPosition().toPoint() - self._drag_offset
            if (new_pos - self.pos()).manhattanLength() > 4:
                self._drag_moved = True
            self.move(new_pos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton:
            was_drag = self._drag_moved
            self._drag_offset = None
            if not was_drag and event.position().x() <= 112:
                self.listen_clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton and event.position().x() <= 112:
            self.expand_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        try:
            # Draw glowing circle centered on the left (56, 56)
            cx, cy = 56.0, self.height() / 2.0
            accent = STATE_COLORS.get(self._state, QColor(0, 229, 255))
            pulse = 1.0 + 0.08 * math.sin(self._pulse_phase) + 0.16 * self._smoothed_level

            halo = QRadialGradient(QPointF(cx, cy), 52.0 * min(1.06, pulse))
            halo.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), 190))
            halo.setColorAt(0.45, QColor(accent.red(), accent.green(), accent.blue(), 95))
            halo.setColorAt(0.78, QColor(accent.red(), accent.green(), accent.blue(), 35))
            halo.setColorAt(1.0, QColor(0, 0, 0, 0))
            p.setPen(Qt.NoPen)
            p.setBrush(halo)
            p.drawEllipse(QPointF(cx, cy), 54.0, 54.0)

            p.setBrush(QColor(4, 14, 28, 228))
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 220), 2.2))
            p.drawEllipse(QPointF(cx, cy), 34.0, 34.0)

            p.setBrush(Qt.NoBrush)
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 235), 2.6))
            r_out = QRectF(cx - 39.0, cy - 39.0, 78.0, 78.0)
            for i in range(4):
                p.drawArc(r_out, int((self._angle_outer + i * 90) * 16), 54 * 16)

            p.setPen(QPen(QColor(255, 196, 64, 215), 2.0))
            r_in = QRectF(cx - 25.0, cy - 25.0, 50.0, 50.0)
            for i in range(6):
                p.drawArc(r_in, int((self._angle_inner + i * 60) * 16), 32 * 16)

            core_r = 12.0 + 4.0 * self._smoothed_level
            core = QRadialGradient(QPointF(cx, cy), core_r)
            core.setColorAt(0.0, QColor(255, 255, 255, 240))
            core.setColorAt(0.5, QColor(accent.red(), accent.green(), accent.blue(), 200))
            core.setColorAt(1.0, QColor(accent.red(), accent.green(), accent.blue(), 0))
            p.setPen(Qt.NoPen)
            p.setBrush(core)
            p.drawEllipse(QPointF(cx, cy), core_r, core_r)

            if self._editing_mode:
                # Golden-cyan live editing progress ring around the glowing circle
                p.setBrush(Qt.NoBrush)
                p.setPen(QPen(QColor(251, 191, 36, 245), 3.4))
                r_prog = QRectF(cx - 44.0, cy - 44.0, 88.0, 88.0)
                span_deg = max(18, int(360 * self._editing_progress))
                p.drawArc(r_prog, 90 * 16, -span_deg * 16)
                p.setFont(QFont("Consolas", 7, QFont.Bold))
                p.setPen(QColor("#FDE68A"))
                label_txt = f"EDIT {int(self._editing_progress * 100)}%"
                p.drawText(QRectF(cx - 34, cy + 16, 68, 14), Qt.AlignCenter, label_txt)
            else:
                p.setFont(QFont("Consolas", 7, QFont.Bold))
                p.setPen(QColor("#E6FAFF"))
                p.drawText(QRectF(cx - 30, cy + 16, 60, 14), Qt.AlignCenter, "J.A.R.V.I.S.")
        finally:
            if p.isActive():
                p.end()
