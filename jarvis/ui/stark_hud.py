"""Exact Iron Man / J.A.R.V.I.S. Animated Holographic HUD Widget.

Renders the user's exact Stark HUD wallpaper as a full-bleed responsive canvas, cleanly masks static
baked-in readouts, and overlays 30 FPS animated Arc Reactors, glowing Iron Man eyes, sweeping radar,
live audio waveform, real-time clock/date, live Madurai weather, live CPU/RAM/Disk/Network telemetry,
and clickable app/web/folder/power controls.
"""

from __future__ import annotations

import math
from datetime import date, datetime
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QFont,
    QPainter,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from jarvis.config import HUD_TEMPLATES

HUD_IMAGE_PATH = Path(__file__).resolve().parent.parent / "assets" / "jarvis_hud_bg.jpg"

STATE_COLORS: dict[str, QColor] = {
    "STANDBY": QColor(0, 229, 255),
    "LISTENING": QColor(0, 255, 204),
    "THINKING": QColor(255, 168, 38),
    "SPEAKING": QColor(56, 210, 255),
    "MUTED": QColor(245, 158, 11),
    "OFFLINE": QColor(148, 163, 184),
}


class StarkHudCanvas(QWidget):
    """Full-screen animated Stark HUD matching the user's exact Iron Man wallpaper with live overlays."""

    command_triggered = Signal(str)
    listen_clicked = Signal()
    interrupt_clicked = Signal()
    settings_clicked = Signal()
    drawer_clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(960, 540)
        self._bg_pixmap = QPixmap(str(HUD_IMAGE_PATH)) if HUD_IMAGE_PATH.exists() else QPixmap()

        # Live animation & telemetry state
        self._state = "STANDBY"
        self._template_id = "stark_ironman"
        self._audio_level = 0.05
        self._smoothed_level = 0.05
        self._angle_reactor = 0.0
        self._angle_wheel = 0.0
        self._angle_radar = 0.0
        self._pulse_phase = 0.0

        self._cpu_pct = 0.0
        self._ram_pct = 0.0
        self._disk_pct = 0.0
        self._disk_used_gb = 0.0
        self._disk_total_gb = 0.0
        self._ip_addr = "127.0.0.1"
        self._net_up = "0.0 KB/s"
        self._net_down = "0.0 KB/s"
        self._battery_pct: Optional[int] = 100
        self._weather_lines: list[str] = ["Madurai", "Syncing live...", "Humidity: --%", "Wind: -- km/h"]
        self._reply_text = "Currently power level is at 100 percent and holding steady, sir."
        self._heard_text = "Say 'Hey Jarvis' or click Arc Reactor to speak"

        self._anchored: list[tuple[QWidget, float, float, float, float]] = []
        self._build_interactive_overlays()

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._tick_animation)
        self._anim_timer.start(33)  # Smooth 30 FPS

    # ── External State Updaters ───────────────────────────────────────────

    def set_template(self, template_id: str) -> None:
        if template_id in HUD_TEMPLATES:
            self._template_id = template_id
            self.update()

    def set_voice_state(self, state: str) -> None:
        self._state = state.upper()
        self.update()

    def set_audio_level(self, level: float) -> None:
        self._audio_level = max(0.0, min(1.0, float(level)))

    def set_live_reply(self, text: str) -> None:
        cleaned = text.strip().replace("\n", " ")
        self._reply_text = cleaned if len(cleaned) <= 135 else cleaned[:132] + "..."
        self.update()

    def set_heard_text(self, text: str) -> None:
        cleaned = text.strip().replace("\n", " ")
        self._heard_text = cleaned if len(cleaned) <= 64 else cleaned[:61] + "..."
        self.update()

    def set_telemetry(
        self,
        cpu: float,
        ram: float,
        disk: float,
        disk_used_gb: float = 0.0,
        disk_total_gb: float = 0.0,
        battery: Optional[int] = None,
        ip_addr: str = "127.0.0.1",
        net_up: str = "0.0 KB/s",
        net_down: str = "0.0 KB/s",
    ) -> None:
        self._cpu_pct = cpu
        self._ram_pct = ram
        self._disk_pct = disk
        self._disk_used_gb = disk_used_gb
        self._disk_total_gb = disk_total_gb
        self._battery_pct = battery
        self._ip_addr = ip_addr
        self._net_up = net_up
        self._net_down = net_down
        self.update()

    def set_weather_lines(self, lines: list[str]) -> None:
        self._weather_lines = lines[:5]
        self.update()

    # ── Interactive Anchored Controls (Proportional to HUD Image) ─────────

    def _add_anchored(self, widget: QWidget, rx: float, ry: float, rw: float, rh: float) -> None:
        widget.setParent(self)
        self._anchored.append((widget, rx, ry, rw, rh))

    def _emit_hud_input(self) -> None:
        txt = self.hud_input.text().strip()
        if txt:
            self.hud_input.clear()
            self.command_triggered.emit(txt)

    def _hud_btn(self, label: str, style: str, cb: Callable[[], None]) -> QPushButton:
        btn = QPushButton(label, self)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setStyleSheet(style)
        btn.clicked.connect(lambda _checked=False, fn=cb: fn())
        return btn

    def _build_interactive_overlays(self) -> None:
        amber_btn = (
            "QPushButton { background: rgba(18, 28, 38, 215); color: #E6FAFC; "
            "border: 1px solid rgba(255, 165, 38, 170); border-bottom: 3px solid #FF9800; "
            "border-radius: 4px; font-family: Consolas; font-size: 11px; font-weight: bold; padding: 2px 6px; }"
            "QPushButton:hover { background: rgba(255, 152, 0, 95); color: #FFFFFF; border-color: #FFD54F; }"
        )
        cyan_btn = (
            "QPushButton { background: rgba(6, 18, 34, 210); color: #7DF9FF; "
            "border: 1px solid rgba(0, 240, 255, 150); border-radius: 4px; "
            "font-family: Consolas; font-size: 10px; font-weight: bold; padding: 2px 6px; }"
            "QPushButton:hover { background: rgba(0, 240, 255, 80); color: #FFFFFF; }"
        )
        link_btn = (
            "QPushButton { background: transparent; color: #E0F7FA; border: none; "
            "text-align: right; font-family: Consolas; font-size: 11px; font-weight: bold; }"
            "QPushButton:hover { color: #00F0FF; }"
        )
        danger_btn = (
            "QPushButton { background: rgba(30, 12, 16, 215); color: #FCA5A5; "
            "border: 1px solid rgba(239, 68, 68, 180); border-radius: 4px; "
            "font-family: Consolas; font-size: 10px; font-weight: bold; padding: 2px 6px; }"
            "QPushButton:hover { background: rgba(239, 68, 68, 110); color: #FFFFFF; }"
        )

        # 1. Dual Voice + Typing HUD: top-center "J.A.R.V.I.S. — What Can I Search For You, Sir?" bar
        self.hud_input = QLineEdit(self)
        self.hud_input.setPlaceholderText("What Can I Search For You, Sir?")
        self.hud_input.setStyleSheet(
            "QLineEdit { background: rgba(11, 14, 19, 232); color: #ECFEFF; "
            "border: 1px solid rgba(0, 212, 255, 155); border-bottom: 2px solid #FF8C1A; border-radius: 5px; "
            "font-family: 'Segoe UI', Consolas; font-size: 11px; padding: 2px 8px; }"
            "QLineEdit:focus { border: 1.5px solid #00E5FF; background: rgba(8, 20, 34, 245); }"
        )
        self.hud_input.returnPressed.connect(self._emit_hud_input)
        self._add_anchored(self.hud_input, 0.422, 0.050, 0.128, 0.036)
        self._add_anchored(
            self._hud_btn("GO", amber_btn, self._emit_hud_input),
            0.553, 0.050, 0.028, 0.036,
        )

        # 2. Top-left Power Controls (SHUTDOWN / RESTART / LOCK)
        self._add_anchored(
            self._hud_btn("SHUTDOWN", danger_btn, lambda: self.command_triggered.emit("shutdown computer")),
            0.232, 0.025, 0.052, 0.026,
        )
        self._add_anchored(
            self._hud_btn("RESTART", amber_btn, lambda: self.command_triggered.emit("restart computer")),
            0.286, 0.025, 0.048, 0.026,
        )
        self._add_anchored(
            self._hud_btn("LOCK PC", amber_btn, lambda: self.command_triggered.emit("lock computer")),
            0.336, 0.025, 0.045, 0.026,
        )

        # 3. Left App Launcher Dock (matching the exact slanted amber buttons on the left)
        left_apps = [
            ("Chrome", "open chrome"),
            ("VS Code", "open vs code"),
            ("CapCut", "open capcut"),
            ("Premiere Pro", "open premiere pro"),
            ("Notepad", "open notepad"),
            ("Calculator", "open calculator"),
        ]
        for idx, (lbl, cmd) in enumerate(left_apps):
            self._add_anchored(
                self._hud_btn(lbl, amber_btn, lambda c=cmd: self.command_triggered.emit(c)),
                0.062, 0.098 + idx * 0.047, 0.074, 0.036,
            )

        # 4. Top-Right Slanted Gunmetal/Amber Tool Tabs
        top_right_tools = [
            ("🎙 LISTEN", cyan_btn, self.listen_clicked.emit),
            ("⏹ STOP", danger_btn, self.interrupt_clicked.emit),
            ("🦾 ARMOR", amber_btn, lambda: self.command_triggered.emit("open armor assembly")),
            ("📄 WPS", amber_btn, lambda: self.command_triggered.emit("open wps")),
            ("💬 CHAT", cyan_btn, self.drawer_clicked.emit),
            ("⚙ SETTINGS", cyan_btn, self.settings_clicked.emit),
        ]
        for idx, (lbl, st, fn) in enumerate(top_right_tools):
            self._add_anchored(self._hud_btn(lbl, st, fn), 0.588 + idx * 0.052, 0.032, 0.049, 0.034)

        # 5. Center-Left Web Shortcut Column (GOOGLE, GMAIL, YOUTUBE, GITHUB, WIKIPEDIA)
        web_links = [
            ("GOOGLE", "open google"),
            ("GMAIL", "open gmail"),
            ("YOUTUBE", "open youtube"),
            ("GITHUB", "open github"),
            ("MAPS", "open maps"),
            ("WIKIPEDIA", "open wikipedia"),
        ]
        for idx, (lbl, cmd) in enumerate(web_links):
            self._add_anchored(
                self._hud_btn(lbl, link_btn, lambda c=cmd: self.command_triggered.emit(c)),
                0.375, 0.138 + idx * 0.033, 0.056, 0.028,
            )

        # 6. Bottom-Right Folder Buttons around the Radar Dial
        folder_btns = [
            ("Downloads", 0.762, 0.752),
            ("Documents", 0.916, 0.752),
            ("Pictures", 0.904, 0.785),
            ("Videos", 0.888, 0.818),
            ("Music", 0.798, 0.818),
        ]
        for folder, rx, ry in folder_btns:
            self._add_anchored(
                self._hud_btn(
                    folder,
                    cyan_btn,
                    lambda f=folder: self.command_triggered.emit(f"list files in ~/{f}"),
                ),
                rx, ry, 0.056, 0.026,
            )

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        w, h = self.width(), self.height()
        for widget, rx, ry, rw, rh in self._anchored:
            widget.setGeometry(int(w * rx), int(h * ry), int(w * rw), int(h * rh))

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.LeftButton:
            w, h = max(1, self.width()), max(1, self.height())
            nx, ny = event.position().x() / w, event.position().y() / h
            # Clicking either the Center Chest Arc Reactor or Bottom-Left JARVIS Wheel triggers Listen
            dist_chest = math.hypot(nx - 0.500, ny - 0.715)
            dist_wheel = math.hypot(nx - 0.197, ny - 0.735)
            if dist_chest < 0.075 or dist_wheel < 0.125:
                self.listen_clicked.emit()
                return
        super().mousePressEvent(event)

    # ── 30 FPS Animation Tick ─────────────────────────────────────────────

    def _tick_animation(self) -> None:
        speed = {
            "STANDBY": 1.0,
            "LISTENING": 2.6,
            "THINKING": 3.4,
            "SPEAKING": 2.2,
            "MUTED": 0.25,
            "OFFLINE": 0.0,
        }.get(self._state, 1.0)

        self._angle_reactor = (self._angle_reactor + 1.8 * speed) % 360.0
        self._angle_wheel = (self._angle_wheel - 1.1 * speed) % 360.0
        self._angle_radar = (self._angle_radar + 2.4 * max(0.6, speed)) % 360.0
        self._pulse_phase = (self._pulse_phase + 0.11 * max(0.7, speed)) % (2 * math.pi)

        target = self._audio_level
        if self._state == "SPEAKING":
            target = max(target, 0.42 + 0.32 * abs(math.sin(self._pulse_phase * 2.1)))
        elif self._state == "LISTENING":
            target = max(target, 0.30 + 0.22 * abs(math.sin(self._pulse_phase * 2.8)))
        elif self._state == "THINKING":
            target = 0.28 + 0.18 * abs(math.sin(self._pulse_phase * 1.6))

        self._smoothed_level = self._smoothed_level * 0.72 + target * 0.28
        self.update()

    # ── Custom QPainter HUD Rendering ─────────────────────────────────────

    def paintEvent(self, event) -> None:  # type: ignore[override]
        p = QPainter(self)
        try:
            self._paint_hud(p)
        except Exception:
            pass
        finally:
            if p.isActive():
                p.end()

    def _paint_hud(self, p: QPainter) -> None:
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.SmoothPixmapTransform, True)

        w, h = float(self.width()), float(self.height())
        tpl = HUD_TEMPLATES.get(self._template_id, HUD_TEMPLATES["stark_ironman"])
        accent = QColor(tpl["accent"]) if self._state == "STANDBY" else STATE_COLORS.get(self._state, QColor(tpl["accent"]))

        # 1. Draw template background (Iron Man HUD image or clean procedural holographic blueprint grid)
        if tpl.get("use_wallpaper") and not self._bg_pixmap.isNull():
            p.drawPixmap(0, 0, int(w), int(h), self._bg_pixmap)
            if self._template_id == "stealth_crimson":
                p.fillRect(0, 0, int(w), int(h), QColor(65, 8, 16, 72))
        else:
            p.fillRect(0, 0, int(w), int(h), QColor(tpl["bg"]))
            grid_col = QColor(tpl["accent"])
            grid_col.setAlpha(24)
            p.setPen(QPen(grid_col, 1.0))
            step = 36
            for gx in range(0, int(w), step):
                p.drawLine(gx, 0, gx, int(h))
            for gy in range(0, int(h), step):
                p.drawLine(0, gy, int(w), gy)

        # 2. Animated Glowing Iron Man Eyes (pulsing with voice state)
        eye_alpha = int(110 + 130 * self._smoothed_level)
        eye_color = QColor(accent)
        eye_color.setAlpha(min(255, eye_alpha))
        p.setPen(Qt.NoPen)
        p.setBrush(eye_color)
        for ex in (0.468, 0.538):
            grad = QRadialGradient(QPointF(w * ex, h * 0.245), w * 0.022)
            grad.setColorAt(0.0, eye_color)
            grad.setColorAt(1.0, QColor(0, 240, 255, 0))
            p.setBrush(grad)
            p.drawEllipse(QPointF(w * ex, h * 0.245), w * 0.022, h * 0.015)

        # 3. Animated Center Chest Arc Reactor (over Iron Man's chest)
        self._draw_chest_reactor(p, w * 0.502, h * 0.716, min(w, h) * 0.088, accent)

        # 4. Animated Bottom-Left JARVIS Rotary Wheel + Live Audio Ring
        self._draw_jarvis_wheel(p, w * 0.197, h * 0.735, min(w, h) * 0.185, accent)

        # 5. Animated Bottom-Right Sweeping Radar Scanner
        self._draw_radar_sweep(p, w * 0.855, h * 0.695, min(w, h) * 0.105, accent)

        # 6. Live Telemetry Overlays (cleanly replacing static wallpaper values)
        self._draw_live_overlays(p, w, h, accent)

    def _draw_chest_reactor(self, p: QPainter, cx: float, cy: float, r: float, accent: QColor) -> None:
        glow_r = r * (1.25 + 0.35 * self._smoothed_level)
        grad = QRadialGradient(QPointF(cx, cy), glow_r)
        c0 = QColor(accent)
        c0.setAlpha(int(130 + 110 * self._smoothed_level))
        c1 = QColor(accent)
        c1.setAlpha(0)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(1.0, c1)
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawEllipse(QPointF(cx, cy), glow_r, glow_r)

        # Spinning outer plasma arcs
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(accent, 3.0))
        rect = QRectF(cx - r, cy - r, r * 2, r * 2)
        for i in range(8):
            p.drawArc(rect, int((self._angle_reactor + i * 45) * 16), 24 * 16)

        # Inner counter-rotating bright core
        ir = r * (0.62 + 0.12 * self._smoothed_level)
        irect = QRectF(cx - ir, cy - ir, ir * 2, ir * 2)
        p.setPen(QPen(QColor(224, 252, 255, 230), 2.5))
        for i in range(4):
            p.drawArc(irect, int((-self._angle_reactor * 1.6 + i * 90) * 16), 50 * 16)

    def _draw_jarvis_wheel(self, p: QPainter, cx: float, cy: float, r: float, accent: QColor) -> None:
        # Outer rotating cyan HUD segments
        p.setBrush(Qt.NoBrush)
        p.setPen(QPen(accent, 3.5))
        outer = QRectF(cx - r, cy - r, r * 2, r * 2)
        for i in range(6):
            p.drawArc(outer, int((self._angle_wheel + i * 60) * 16), 36 * 16)

        # Amber Stark inner highlight arc
        amber_r = r * 0.72
        arect = QRectF(cx - amber_r, cy - amber_r, amber_r * 2, amber_r * 2)
        p.setPen(QPen(QColor(255, 160, 28, 220), 3.0))
        p.drawArc(arect, int((self._angle_reactor * 1.2) * 16), 110 * 16)

        # Voice-reactive radial equalizer ticks
        tick_r = r * 0.56
        p.setPen(QPen(QColor(125, 249, 255, 210), 2.0))
        for i in range(24):
            ang = math.radians(i * 15 + self._angle_wheel * 0.5)
            bar = (4.0 + 18.0 * self._smoothed_level * abs(math.sin(self._pulse_phase + i * 0.45)))
            x1 = cx + math.cos(ang) * tick_r
            y1 = cy + math.sin(ang) * tick_r
            x2 = cx + math.cos(ang) * (tick_r + bar)
            y2 = cy + math.sin(ang) * (tick_r + bar)
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        # State subtitle inside the wheel under "JARVIS"
        p.setPen(accent)
        p.setFont(QFont("Consolas", max(8, int(r * 0.09)), QFont.Bold))
        p.drawText(QRectF(cx - r * 0.5, cy + r * 0.16, r, r * 0.2), Qt.AlignCenter, self._state)

    def _draw_radar_sweep(self, p: QPainter, cx: float, cy: float, r: float, accent: QColor) -> None:
        grad = QConicalGradient(QPointF(cx, cy), -self._angle_radar)
        c_head = QColor(accent)
        c_head.setAlpha(155)
        c_tail = QColor(accent)
        c_tail.setAlpha(0)
        grad.setColorAt(0.0, c_head)
        grad.setColorAt(0.22, c_tail)
        grad.setColorAt(1.0, c_tail)
        p.setPen(Qt.NoPen)
        p.setBrush(grad)
        p.drawEllipse(QPointF(cx, cy), r, r)

        # Radar sweep line
        rad = math.radians(self._angle_radar)
        p.setPen(QPen(accent, 2.0))
        p.drawLine(QPointF(cx, cy), QPointF(cx + math.cos(rad) * r, cy + math.sin(rad) * r))

    def _draw_live_overlays(self, p: QPainter, w: float, h: float, accent: QColor) -> None:
        now = datetime.now()
        dark_plate = QColor(6, 12, 20, 238)
        border_pen = QPen(QColor(0, 240, 255, 95), 1.0)

        def _plate(rx: float, ry: float, rw: float, rh: float) -> QRectF:
            rect = QRectF(w * rx, h * ry, w * rw, h * rh)
            p.setPen(border_pen)
            p.setBrush(dark_plate)
            p.drawRoundedRect(rect, 4, 4)
            return rect

        # 0. Top-Center Live Voice Status Plate (directly above the top-center search box)
        voice_rect = _plate(0.422, 0.016, 0.159, 0.030)
        p.setPen(accent)
        p.setFont(QFont("Consolas", 9, QFont.Bold))
        p.drawText(voice_rect.adjusted(6, 2, -6, -2), Qt.AlignCenter, f"J.A.R.V.I.S.  •  {self._state}")

        # A. Top-Left Live RAM Usage
        ram_rect = _plate(0.148, 0.014, 0.052, 0.048)
        p.setPen(QColor("#94A3B8"))
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(ram_rect.adjusted(4, 2, -4, 0), Qt.AlignHCenter | Qt.AlignTop, "RAM USAGE")
        p.setPen(accent)
        p.setFont(QFont("Consolas", 13, QFont.Bold))
        p.drawText(ram_rect.adjusted(4, 16, -4, -2), Qt.AlignCenter, f"{self._ram_pct:.0f}%")

        # B. Top-Left Live Network Box
        net_rect = _plate(0.258, 0.058, 0.112, 0.088)
        p.setPen(accent)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(net_rect.adjusted(6, 3, -6, 0), Qt.AlignHCenter | Qt.AlignTop, "NETWORK")
        p.setPen(QColor("#E0F7FA"))
        p.setFont(QFont("Consolas", 8))
        p.drawText(
            net_rect.adjusted(6, 18, -6, -4),
            Qt.AlignLeft | Qt.AlignVCenter,
            f"IP:   {self._ip_addr}\nUp:   {self._net_up}\nDown: {self._net_down}",
        )

        # C. Top-Right Live Calendar Day / Month / Weekday Badge
        day_rect = _plate(0.916, 0.015, 0.068, 0.125)
        p.setPen(QColor("#FFFFFF"))
        p.setFont(QFont("Segoe UI", max(22, int(h * 0.048)), QFont.Bold))
        p.drawText(day_rect.adjusted(0, 2, 0, -34), Qt.AlignCenter, now.strftime("%d"))
        orange_band = QRectF(day_rect.left() + 4, day_rect.bottom() - 32, day_rect.width() - 8, 16)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#FF9800"))
        p.drawRect(orange_band)
        p.setPen(QColor("#050A14"))
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(orange_band, Qt.AlignCenter, now.strftime("%B").upper())
        p.setPen(QColor("#CBD5E1"))
        p.setFont(QFont("Consolas", 7, QFont.Bold))
        p.drawText(QRectF(day_rect.left(), day_rect.bottom() - 15, day_rect.width(), 14), Qt.AlignCenter, now.strftime("%A").upper())

        # D. Top-Right Live SYSTEM & DISK Telemetry
        sys_rect = _plate(0.696, 0.092, 0.114, 0.088)
        p.setPen(accent)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(sys_rect.adjusted(6, 3, -6, 0), Qt.AlignHCenter | Qt.AlignTop, "SYSTEM")
        p.setPen(QColor("#E0F7FA"))
        p.setFont(QFont("Consolas", 8))
        p.drawText(
            sys_rect.adjusted(8, 18, -8, -4),
            Qt.AlignLeft | Qt.AlignVCenter,
            f"CPU Usage   {self._cpu_pct:4.0f}%\nRAM Usage   {self._ram_pct:4.0f}%\nDISK Usage  {self._disk_pct:4.0f}%",
        )

        disk_rect = _plate(0.812, 0.155, 0.104, 0.068)
        p.setPen(accent)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(disk_rect.adjusted(6, 3, -6, 0), Qt.AlignHCenter | Qt.AlignTop, "DISK")
        p.setPen(QColor("#E0F7FA"))
        p.setFont(QFont("Consolas", 8))
        p.drawText(
            disk_rect.adjusted(6, 18, -6, -4),
            Qt.AlignLeft | Qt.AlignVCenter,
            f"C:\\ {self._disk_used_gb:.1f}/{self._disk_total_gb:.1f} GB\nFree: {max(0.0, 100 - self._disk_pct):.0f}%",
        )

        # E. Live Weather Overlay (right of Iron Man helmet)
        wx_rect = _plate(0.576, 0.125, 0.112, 0.255)
        p.setPen(accent)
        p.setFont(QFont("Consolas", 8, QFont.Bold))
        p.drawText(wx_rect.adjusted(6, 5, -6, 0), Qt.AlignLeft | Qt.AlignTop, "LIVE WEATHER")
        p.setPen(QColor("#E6FAFC"))
        p.setFont(QFont("Segoe UI", 9, QFont.Bold))
        p.drawText(
            wx_rect.adjusted(6, 22, -6, -6),
            Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap,
            "\n".join(self._weather_lines),
        )

        # F. Bottom-Center Live Reply Pill (cleanly over "Currently power level is at 100 percent...")
        reply_rect = _plate(0.325, 0.864, 0.355, 0.036)
        p.setPen(QColor("#E6FAFC"))
        p.setFont(QFont("Segoe UI", 9, QFont.Bold))
        p.drawText(reply_rect.adjusted(10, 2, -10, -2), Qt.AlignCenter, self._reply_text)

        # G. Bottom-Center Live Ticking Digital Clock + Year Countdown (unobstructed!)
        clock_rect = _plate(0.260, 0.906, 0.380, 0.080)
        p.setPen(QColor("#7DF9FF"))
        p.setFont(QFont("Consolas", 9, QFont.Bold))
        p.drawText(clock_rect.adjusted(10, 4, -10, 0), Qt.AlignLeft | Qt.AlignTop, now.strftime("%d-%b, %A"))

        p.setPen(QColor("#FFFFFF"))
        p.setFont(QFont("Consolas", max(20, int(h * 0.042)), QFont.Bold))
        p.drawText(clock_rect.adjusted(8, 16, -8, -4), Qt.AlignLeft | Qt.AlignVCenter, now.strftime("%I:%M:%S %p"))

        end_of_year = date(now.year, 12, 31)
        days_left = (end_of_year - now.date()).days
        weeks_left = days_left // 7
        months_left = 12 - now.month
        p.setPen(QColor("#CBD5E1"))
        p.setFont(QFont("Consolas", 9))
        p.drawText(
            clock_rect.adjusted(165, 22, -8, -4),
            Qt.AlignRight | Qt.AlignVCenter,
            f"Days Left: {days_left} | Weeks: {weeks_left} | Months: {months_left} | {now.year}",
        )
