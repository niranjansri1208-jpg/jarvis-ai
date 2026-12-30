"""Stark Industries Holographic Suit Lab — Draggable Floating Panels & Live Instruments.

Implements glass-like translucent floating panels with:
- Title-bar dragging (conflict-managed via HologramInteractionController; zero accidental drag on buttons)
- Corner resizing
- Minimize / Restore, Close / Reopen, and z-order layering (`raise_()`)
- Suit-specific Arc Reactor visualizer, Suit Blueprint schematic renderer, and live MediaPipe
  21-point Hand Landmark Skeleton Monitor.
"""

from __future__ import annotations

import math
from typing import Any, Optional

from PySide6.QtCore import QPoint, QPointF, QRect, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from jarvis.core.interaction_controller import HologramInteractionController, InputSource

# Standard MediaPipe 21-landmark hand bone connections
HAND_CONNECTIONS: tuple[tuple[int, int], ...] = (
    (0, 1), (1, 2), (2, 3), (3, 4),          # Thumb
    (0, 5), (5, 6), (6, 7), (7, 8),          # Index
    (5, 9), (9, 10), (10, 11), (11, 12),     # Middle
    (9, 13), (13, 14), (14, 15), (15, 16),   # Ring
    (13, 17), (0, 17), (17, 18), (18, 19), (19, 20),  # Pinky + palm
)


class StarkFloatingPanel(QFrame):
    """Draggable, resizable, minimizable Stark Industries holographic glass panel."""

    closed_by_user = Signal(str)
    focused = Signal(str)

    def __init__(
        self,
        panel_id: str,
        title: str,
        controller: HologramInteractionController,
        parent: QWidget,
        accent_hex: str = "#38BDF8",
    ) -> None:
        super().__init__(parent)
        self.panel_id = panel_id
        self.controller = controller
        self._accent = accent_hex
        self._dragging = False
        self._resizing = False
        self._hand_state = "idle"  # "idle", "hover", "grabbed", "resizing"
        self._drag_offset = QPoint(0, 0)
        self._resize_start = QPoint(0, 0)
        self._resize_orig_size = (250, 170)
        self._expanded_height = 170

        self.setObjectName("StarkFloatingPanel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setMouseTracking(True)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 5, 6, 6)
        root.setSpacing(4)

        # Title bar (draggable handle)
        self._title_bar = QFrame(self)
        self._title_bar.setFixedHeight(24)
        self._title_bar.setCursor(Qt.OpenHandCursor)
        tb_lay = QHBoxLayout(self._title_bar)
        tb_lay.setContentsMargins(4, 0, 2, 0)
        tb_lay.setSpacing(4)

        self._lbl_title = QLabel(title, self._title_bar)
        self._lbl_title.setStyleSheet(
            "color: #E2F4FF; font-family: Consolas; font-size: 10px; font-weight: bold; letter-spacing: 1px; background: transparent;"
        )
        tb_lay.addWidget(self._lbl_title, 1)

        self._btn_min = QPushButton("—", self._title_bar)
        self._btn_min.setFixedSize(20, 18)
        self._btn_min.setToolTip("Minimize / Restore panel")
        self._btn_min.setCursor(Qt.PointingHandCursor)
        self._btn_min.clicked.connect(self._on_toggle_min)
        tb_lay.addWidget(self._btn_min)

        self._btn_close = QPushButton("✕", self._title_bar)
        self._btn_close.setFixedSize(20, 18)
        self._btn_close.setToolTip("Close panel (reopen from Panels menu)")
        self._btn_close.setCursor(Qt.PointingHandCursor)
        self._btn_close.clicked.connect(self._on_close_clicked)
        tb_lay.addWidget(self._btn_close)

        root.addWidget(self._title_bar)

        self._body = QWidget(self)
        self._body.setStyleSheet("background: transparent;")
        self.body_layout = QVBoxLayout(self._body)
        self.body_layout.setContentsMargins(2, 2, 2, 2)
        self.body_layout.setSpacing(4)
        root.addWidget(self._body, 1)

        self._apply_style(active=False)

    def set_accent(self, accent_hex: str) -> None:
        self._accent = accent_hex
        self._apply_style(active=self._dragging or self._resizing)

    def set_hand_visual_state(self, state: str) -> None:
        if state != self._hand_state:
            self._hand_state = state
            self._apply_style(active=self._dragging or self._resizing)

    def _apply_style(self, active: bool) -> None:
        if self._hand_state == "resizing" or self._resizing:
            border = "#A855F7"
            border_w = "2px"
            bg = "rgba(18, 14, 34, 224)"
        elif self._hand_state == "grabbed" or active:
            border = "#22D3EE" if self._hand_state == "grabbed" else self._accent
            border_w = "2px"
            bg = "rgba(10, 20, 36, 224)"
        elif self._hand_state == "hover":
            border = "#FACC15"
            border_w = "2px"
            bg = "rgba(12, 18, 30, 208)"
        else:
            border = "rgba(56, 189, 248, 0.42)"
            border_w = "1px"
            bg = "rgba(8, 13, 24, 188)"
        self.setStyleSheet(
            f"QFrame#StarkFloatingPanel {{ background-color: {bg}; border: {border_w} solid {border}; border-radius: 6px; }}"
            "QPushButton { background-color: rgba(16, 28, 48, 180); color: #7DD3FC; border: 1px solid rgba(56, 189, 248, 0.35); border-radius: 3px; font-size: 9px; padding: 0px; }"
            "QPushButton:hover { background-color: rgba(34, 211, 238, 90); color: #FFFFFF; }"
        )

    def sync_from_state(self) -> None:
        st = self.controller.get_panel(self.panel_id)
        if st is None:
            return
        self.setVisible(st.visible)
        self.move(st.x, st.y)
        self._expanded_height = st.height
        if st.minimized:
            self._body.setVisible(False)
            self.resize(st.width, 34)
            self._btn_min.setText("□")
        else:
            self._body.setVisible(True)
            self.resize(st.width, st.height)
            self._btn_min.setText("—")

    def _on_toggle_min(self) -> None:
        self.controller.toggle_minimize_panel(self.panel_id)
        self.sync_from_state()

    def _on_close_clicked(self) -> None:
        self.controller.set_panel_visible(self.panel_id, False)
        self.setVisible(False)
        self.closed_by_user.emit(self.panel_id)

    def _in_resize_corner(self, pos: QPoint) -> bool:
        return pos.x() >= self.width() - 14 and pos.y() >= self.height() - 14

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.raise_()
        self.controller.bring_panel_to_front(self.panel_id)
        self.focused.emit(self.panel_id)
        if event.button() == Qt.LeftButton:
            pt = event.position().toPoint()
            # Prevent accidental dragging when clicking header buttons
            if self._btn_min.geometry().contains(self._title_bar.mapFromParent(pt)) or self._btn_close.geometry().contains(self._title_bar.mapFromParent(pt)):
                super().mousePressEvent(event)
                return
            st = self.controller.get_panel(self.panel_id)
            if st is not None and not st.minimized and self._in_resize_corner(pt):
                if self.controller.acquire_interaction(InputSource.MOUSE, "panel", self.panel_id, operation="resize"):
                    self._resizing = True
                    self._resize_start = event.globalPosition().toPoint()
                    self._resize_orig_size = (self.width(), self.height())
                    self.setCursor(Qt.SizeFDiagCursor)
                    self._apply_style(active=True)
                event.accept()
                return
            if pt.y() <= 30:
                if self.controller.acquire_interaction(InputSource.MOUSE, "panel", self.panel_id):
                    self._dragging = True
                    self._drag_offset = pt
                    self._title_bar.setCursor(Qt.ClosedHandCursor)
                    self._apply_style(active=True)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        pt = event.position().toPoint()
        if self._resizing and (event.buttons() & Qt.LeftButton):
            delta = event.globalPosition().toPoint() - self._resize_start
            nw = self._resize_orig_size[0] + delta.x()
            nh = self._resize_orig_size[1] + delta.y()
            if self.controller.resize_panel_by_source(InputSource.MOUSE, self.panel_id, nw, nh):
                self.sync_from_state()
            event.accept()
            return
        if self._dragging and (event.buttons() & Qt.LeftButton):
            parent = self.parentWidget()
            if parent is not None:
                new_top_left = self.mapToParent(pt - self._drag_offset)
                if self.controller.move_panel(
                    InputSource.MOUSE,
                    self.panel_id,
                    new_top_left.x(),
                    new_top_left.y(),
                    bounds_w=parent.width(),
                    bounds_h=parent.height(),
                ):
                    st = self.controller.get_panel(self.panel_id)
                    if st is not None:
                        self.move(st.x, st.y)
            event.accept()
            return
        if self._in_resize_corner(pt):
            self.setCursor(Qt.SizeFDiagCursor)
        else:
            self.setCursor(Qt.ArrowCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._dragging:
            self._dragging = False
            self.controller.release_interaction(InputSource.MOUSE, self.panel_id)
            self._title_bar.setCursor(Qt.OpenHandCursor)
            self._apply_style(active=False)
        if self._resizing:
            self._resizing = False
            self.controller.release_interaction(InputSource.MOUSE, self.panel_id)
            self.setCursor(Qt.ArrowCursor)
            self._apply_style(active=False)
        super().mouseReleaseEvent(event)


class ArcReactorVisualWidget(QWidget):
    """Live animated suit-specific Arc Reactor diagram."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(92)
        self._phase = 0.0
        self._suit: Any = None

    def set_suit(self, suit: Any, phase: float) -> None:
        self._suit = suit
        self._phase = phase
        self.update()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        cx, cy = w * 0.5, h * 0.5
        r = min(w, h) * 0.38

        pri = QColor(getattr(self._suit, "primary_color", "#38BDF8"))
        sec = QColor(getattr(self._suit, "secondary_color", "#22D3EE"))
        glow = QColor(getattr(self._suit, "glow_color", "#22D3EE"))
        style = getattr(self._suit, "hologram_style", "CLASSIC_CALIBRATION_RINGS")
        pulse = 0.5 + 0.5 * math.sin(self._phase * 2.0)

        # Outer segmented ring
        painter.setPen(QPen(pri, 2.0))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(QPointF(cx, cy), r, r)

        # Rotating coil ticks
        painter.setPen(QPen(sec, 1.5))
        ticks = 12 if style == "INDUSTRIAL_BLUEPRINT_FORGE" else (6 if "ENDGAME" in style or "NANO" in style else 10)
        for i in range(ticks):
            ang = 2.0 * math.pi * i / ticks + self._phase * (0.4 if style == "INDUSTRIAL_BLUEPRINT_FORGE" else 0.9)
            p1 = QPointF(cx + math.cos(ang) * (r * 0.64), cy + math.sin(ang) * (r * 0.64))
            p2 = QPointF(cx + math.cos(ang) * (r * 0.95), cy + math.sin(ang) * (r * 0.95))
            painter.drawLine(p1, p2)

        # Core geometry (triangle/hex for nanotech & Endgame, circle for classic/Mark I)
        core_col = QColor(glow.red(), glow.green(), glow.blue(), int(145 + 85 * pulse))
        painter.setPen(QPen(glow, 2.0))
        painter.setBrush(QBrush(core_col))
        if "NANO" in style or "ENDGAME" in style:
            pts = [
                QPointF(cx + math.cos(2.0 * math.pi * i / 6.0 - math.pi / 2.0) * (r * 0.44),
                        cy + math.sin(2.0 * math.pi * i / 6.0 - math.pi / 2.0) * (r * 0.44))
                for i in range(6)
            ]
            from PySide6.QtGui import QPolygonF
            painter.drawPolygon(QPolygonF(pts))
        else:
            painter.drawEllipse(QPointF(cx, cy), r * 0.42, r * 0.42)

        mw = getattr(self._suit, "reactor_output_mw", 3.0)
        painter.setPen(QColor("#E2F4FF"))
        painter.setFont(QFont("Consolas", 8, QFont.Bold))
        painter.drawText(QRect(0, h - 16, w, 16), Qt.AlignCenter, f"OUTPUT: {mw:.1f} GJ/s")
        painter.end()


class HandSkeletonMonitorWidget(QWidget):
    """Live 21-point MediaPipe hand landmark skeleton visualizer + confidence readout."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(88)
        self._landmarks: tuple[tuple[float, float], ...] = ()
        self._gesture = "NONE"
        self._confidence = 0.0
        self._accent = "#22D3EE"

    def update_landmarks(
        self,
        landmarks_2d: tuple[tuple[float, float], ...],
        gesture: str,
        confidence: float,
        accent_hex: str = "#22D3EE",
    ) -> None:
        self._landmarks = landmarks_2d
        self._gesture = gesture
        self._confidence = confidence
        self._accent = accent_hex
        self.update()

    def paintEvent(self, _event: Any) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        w, h = self.width(), self.height()
        painter.fillRect(0, 0, w, h, QColor(6, 10, 18, 210))
        painter.setPen(QPen(QColor(56, 189, 248, 55), 1))
        painter.drawRect(0, 0, w - 1, h - 1)

        if len(self._landmarks) >= 21:
            accent = QColor(self._accent)
            painter.setPen(QPen(accent, 1.5))
            for a, b in HAND_CONNECTIONS:
                x1, y1 = self._landmarks[a][0] * w, self._landmarks[a][1] * h
                x2, y2 = self._landmarks[b][0] * w, self._landmarks[b][1] * h
                painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))
            painter.setBrush(QBrush(QColor("#E2F4FF")))
            for lx, ly in self._landmarks:
                painter.drawEllipse(QPointF(lx * w, ly * h), 2.3, 2.3)
        else:
            painter.setPen(QColor("#64748B"))
            painter.setFont(QFont("Consolas", 8))
            painter.drawText(QRect(0, 0, w, h), Qt.AlignCenter, "NO HAND LANDMARKS\n(Mouse Control Active)")

        painter.setPen(QColor("#22D3EE"))
        painter.setFont(QFont("Consolas", 8, QFont.Bold))
        painter.drawText(6, 13, f"{self._gesture} ({int(self._confidence * 100)}%)")
        painter.end()
