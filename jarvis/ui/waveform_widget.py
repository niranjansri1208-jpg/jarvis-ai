"""Real-time Cyan Holographic Audio Waveform Visualizer."""

from __future__ import annotations

import math
from collections import deque

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import QWidget


class AudioWaveformWidget(QWidget):
    """Scrolling mirrored cyan bar waveform reacting to live microphone & TTS activity."""

    def __init__(self, bars: int = 44, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(64)
        self.setMaximumHeight(82)
        self._bars = bars
        self._history: deque[float] = deque([0.04] * bars, maxlen=bars)
        self._current_level = 0.04
        self._state = "STANDBY"
        self._phase = 0.0

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(40)

    def push_level(self, level: float) -> None:
        boosted = min(1.0, max(0.03, float(level) * 3.8))
        self._current_level = boosted

    def set_state(self, state: str) -> None:
        self._state = state.upper()

    def _tick(self) -> None:
        self._phase += 0.25
        if self._state == "SPEAKING":
            val = 0.35 + 0.45 * abs(math.sin(self._phase) * math.cos(self._phase * 0.43))
        elif self._state == "THINKING":
            val = 0.18 + 0.16 * abs(math.sin(self._phase * 0.7))
        elif self._state == "MUTED" or self._state == "OFFLINE":
            val = 0.03
        else:
            val = max(0.04, self._current_level)
            self._current_level *= 0.85

        self._history.append(val)
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)

        w, h = self.width(), self.height()
        cy = h / 2.0
        painter.fillRect(0, 0, w, h, QColor(4, 12, 24, 190))

        # Center baseline
        painter.setPen(QColor(0, 240, 255, 55))
        painter.drawLine(0, int(cy), w, int(cy))

        step = w / max(1, self._bars)
        bar_w = max(2.0, step * 0.56)

        grad = QLinearGradient(0, 0, 0, h)
        grad.setColorAt(0.0, QColor("#7DF9FF"))
        grad.setColorAt(0.5, QColor("#00F0FF"))
        grad.setColorAt(1.0, QColor("#0077B6"))
        painter.setPen(Qt.NoPen)
        painter.setBrush(grad)

        for idx, amp in enumerate(self._history):
            bar_h = max(3.0, amp * (h * 0.86))
            x = idx * step + (step - bar_w) / 2.0
            y = cy - bar_h / 2.0
            painter.drawRoundedRect(x, y, bar_w, bar_h, 2.0, 2.0)
