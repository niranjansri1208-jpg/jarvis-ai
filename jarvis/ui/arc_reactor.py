"""Animated Holographic Arc Reactor widget with reactive voice activity animation."""

from __future__ import annotations

import math

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QWidget


STATE_COLORS: dict[str, QColor] = {
    "STANDBY": QColor(0, 212, 255),
    "LISTENING": QColor(0, 255, 224),
    "THINKING": QColor(125, 211, 252),
    "SPEAKING": QColor(56, 189, 248),
    "MUTED": QColor(245, 158, 11),
    "OFFLINE": QColor(148, 163, 184),
}


class ArcReactorWidget(QWidget):
    """Interactive central J.A.R.V.I.S. holographic Arc Reactor."""

    clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(250, 250)
        self.setCursor(Qt.PointingHandCursor)

        self._angle_outer = 0.0
        self._angle_mid = 0.0
        self._angle_inner = 0.0
        self._pulse_phase = 0.0
        self._audio_level = 0.0
        self._smoothed_level = 0.0
        self._state = "STANDBY"

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(33)  # ~30 FPS

    def set_state(self, state: str) -> None:
        self._state = state.upper()
        self.update()

    def set_audio_level(self, level: float) -> None:
        self._audio_level = max(0.0, min(1.0, float(level)))

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def _tick(self) -> None:
        speed_mult = {
            "STANDBY": 1.0,
            "LISTENING": 2.4,
            "THINKING": 3.5,
            "SPEAKING": 2.0,
            "MUTED": 0.3,
            "OFFLINE": 0.0,
        }.get(self._state, 1.0)

        self._angle_outer = (self._angle_outer + 0.9 * speed_mult) % 360.0
        self._angle_mid = (self._angle_mid - 1.5 * speed_mult) % 360.0
        self._angle_inner = (self._angle_inner + 2.2 * speed_mult) % 360.0
        self._pulse_phase = (self._pulse_phase + 0.09 * max(0.8, speed_mult)) % (2 * math.pi)

        target_level = self._audio_level
        if self._state == "SPEAKING":
            target_level = max(target_level, 0.35 + 0.25 * abs(math.sin(self._pulse_phase * 2.2)))
        elif self._state == "THINKING":
            target_level = 0.25 + 0.15 * abs(math.sin(self._pulse_phase * 1.8))

        self._smoothed_level = self._smoothed_level * 0.72 + target_level * 0.28
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        w, h = self.width(), self.height()
        cx, cy = w / 2.0, h / 2.0
        base_r = min(w, h) * 0.42
        accent = STATE_COLORS.get(self._state, QColor(0, 240, 255))

        # 1. Ambient Radial Glow
        glow_r = base_r * (1.15 + 0.22 * self._smoothed_level)
        grad = QRadialGradient(QPointF(cx, cy), glow_r)
        c_core = QColor(accent)
        c_core.setAlpha(int(120 + 90 * self._smoothed_level))
        c_mid = QColor(accent)
        c_mid.setAlpha(35)
        c_edge = QColor(accent)
        c_edge.setAlpha(0)
        grad.setColorAt(0.0, c_core)
        grad.setColorAt(0.55, c_mid)
        grad.setColorAt(1.0, c_edge)
        painter.setPen(Qt.NoPen)
        painter.setBrush(grad)
        painter.drawEllipse(QPointF(cx, cy), glow_r, glow_r)

        # 2. Outer Segmented HUD Ring
        outer_rect = QRectF(cx - base_r, cy - base_r, base_r * 2, base_r * 2)
        pen_outer = QPen(accent, 3.0)
        pen_outer.setCapStyle(Qt.FlatCap)
        painter.setPen(pen_outer)
        for i in range(6):
            start = int((self._angle_outer + i * 60) * 16)
            painter.drawArc(outer_rect, start, 38 * 16)

        # 3. Middle Counter-Rotating Ring
        mid_r = base_r * 0.80
        mid_rect = QRectF(cx - mid_r, cy - mid_r, mid_r * 2, mid_r * 2)
        mid_color = QColor(accent)
        mid_color.setAlpha(185)
        painter.setPen(QPen(mid_color, 2.0, Qt.DashLine))
        for i in range(4):
            start = int((self._angle_mid + i * 90) * 16)
            painter.drawArc(mid_rect, start, 55 * 16)

        # 4. Inner Reactor Core Ring (voice-reactive)
        pulse = 1.0 + 0.06 * math.sin(self._pulse_phase) + 0.14 * self._smoothed_level
        inner_r = base_r * 0.56 * pulse
        inner_rect = QRectF(cx - inner_r, cy - inner_r, inner_r * 2, inner_r * 2)
        painter.setPen(QPen(QColor(224, 252, 255, 220), 2.5))
        painter.drawEllipse(inner_rect)

        # 5. Core Segments
        core_r = base_r * 0.42 * pulse
        core_rect = QRectF(cx - core_r, cy - core_r, core_r * 2, core_r * 2)
        painter.setPen(QPen(accent, 5.0))
        for i in range(10):
            start = int((self._angle_inner + i * 36) * 16)
            painter.drawArc(core_rect, start, 20 * 16)

        # 6. Center State Typography
        painter.setPen(QColor("#E0F7FA"))
        font_title = QFont("Consolas", 11, QFont.Bold)
        painter.setFont(font_title)
        painter.drawText(
            QRectF(cx - 70, cy - 18, 140, 20),
            Qt.AlignCenter,
            "J.A.R.V.I.S.",
        )

        painter.setPen(accent)
        font_state = QFont("Consolas", 9, QFont.Bold)
        painter.setFont(font_state)
        painter.drawText(
            QRectF(cx - 70, cy + 4, 140, 18),
            Qt.AlignCenter,
            self._state,
        )
