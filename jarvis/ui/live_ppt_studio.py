"""J.A.R.V.I.S. 2.6.0 — Live Visual PPT Studio (Watch Colors, Fonts, Slides & Typing Live).

When J.A.R.V.I.S. creates a presentation, the main HUD shrinks into the floating glowing
Circle Orb while this Live PPT Studio displays in real time:
- Every theme color J.A.R.V.I.S. grabs (with hex swatches)
- Every font family & size J.A.R.V.I.S. grabs
- Every slide title, kicker, bullet, KPI, and takeaway typed live on a 16:9 preview canvas
- Automatic launch of WPS Presentation (wpp.exe) and Google Slides upon completion
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class LivePptStudioDialog(QDialog):
    """Stark-HUD Live Visual Presentation Builder with Color/Font Inspector & Live Typing Preview."""

    build_progress = Signal(float, str)   # (progress 0..1, filename)
    build_finished = Signal(str)          # (file_path)
    studio_closed = Signal()

    def __init__(
        self,
        file_path: str,
        manifest: Optional[dict[str, Any]] = None,
        auto_launch_wps_and_slides: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.file_path = str(Path(file_path).resolve())
        self.file_name = Path(self.file_path).name
        self.manifest: dict[str, Any] = dict(manifest or {})
        self.auto_launch_wps_and_slides = auto_launch_wps_and_slides

        self._steps: list[dict[str, Any]] = []
        self._step_index: int = 0
        self._launched_external: bool = False
        self._color_chips: dict[str, QLabel] = {}
        self._font_chips: list[QLabel] = []
        self._current_slide_lines: list[str] = []

        self._build_ui()
        self._timer = QTimer(self)
        self._timer.setInterval(120)
        self._timer.timeout.connect(self._tick_step)
        self._prepare_steps()

    def _build_ui(self) -> None:
        self.setWindowTitle(f"J.A.R.V.I.S. Live PPT Studio — {self.file_name}")
        self.resize(1040, 690)
        self.setStyleSheet(
            """
            QDialog { background: #040b18; color: #dff6ff; font-family: 'Segoe UI'; }
            QLabel { color: #bceeff; }
            QPlainTextEdit {
                background: #071426; color: #e6fbff; border: 1px solid #00c8ff;
                border-radius: 6px; padding: 8px; font-family: 'Consolas', 'Courier New'; font-size: 12px;
            }
            QProgressBar {
                background: #071426; border: 1px solid #00a8e8; border-radius: 6px;
                text-align: center; color: #e8fcff; font-weight: bold;
            }
            QProgressBar::chunk { background: #00d4ff; border-radius: 5px; }
            QPushButton {
                background: #0b2440; color: #e6fbff; border: 1px solid #00c8ff;
                border-radius: 6px; padding: 7px 14px; font-weight: bold;
            }
            QPushButton:hover { background: #123c66; }
            """
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # Header row
        hdr = QHBoxLayout()
        theme_name = str(self.manifest.get("theme_name") or "Executive Theme")
        self.title_lbl = QLabel(f"LIVE PPT BUILDER  •  {self.file_name}  •  Theme: {theme_name}")
        self.title_lbl.setStyleSheet("color: #00e5ff; font-size: 15px; font-weight: bold;")
        self.status_lbl = QLabel("INITIALIZING DESIGN ENGINE...")
        self.status_lbl.setStyleSheet("color: #ffd166; font-size: 12px; font-weight: bold;")
        hdr.addWidget(self.title_lbl, 1)
        hdr.addWidget(self.status_lbl)
        root.addLayout(hdr)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        root.addWidget(self.progress)

        # Colors Grabbed strip
        colors_hdr = QLabel("COLORS GRABBED BY J.A.R.V.I.S.:")
        colors_hdr.setStyleSheet("color: #7dd3fc; font-size: 11px; font-weight: bold;")
        root.addWidget(colors_hdr)

        self.colors_row = QHBoxLayout()
        self.colors_row.setSpacing(8)
        colors_map: dict[str, str] = self.manifest.get("colors") or {
            "dark_bg": "#0B132B",
            "bg": "#F8FAFC",
            "accent": "#2563EB",
            "accent2": "#0EA5E9",
            "text": "#0F172A",
            "muted": "#64748B",
        }
        for role in ("dark_bg", "bg", "accent", "accent2", "text", "muted"):
            if role not in colors_map:
                continue
            hx = str(colors_map[role])
            chip = QLabel(f"{role.upper()}\n{hx}")
            chip.setAlignment(Qt.AlignCenter)
            chip.setStyleSheet(
                f"background: #0a192f; color: #94a3b8; border: 1px dashed #334155; "
                f"border-radius: 6px; padding: 6px 10px; font-size: 11px; font-weight: bold;"
            )
            self._color_chips[role] = chip
            self.colors_row.addWidget(chip, 1)
        root.addLayout(self.colors_row)

        # Fonts Grabbed strip
        fonts_hdr = QLabel("FONTS GRABBED BY J.A.R.V.I.S.:")
        fonts_hdr.setStyleSheet("color: #7dd3fc; font-size: 11px; font-weight: bold;")
        root.addWidget(fonts_hdr)

        self.fonts_row = QHBoxLayout()
        self.fonts_row.setSpacing(8)
        fonts_list: list[dict[str, Any]] = self.manifest.get("fonts") or [
            {"role": "Cover Title", "family": "Georgia", "size_pt": 42, "bold": True},
            {"role": "Slide Heading", "family": "Georgia", "size_pt": 24, "bold": True},
            {"role": "Body & Bullets", "family": "Segoe UI", "size_pt": 14, "bold": False},
            {"role": "Section Kicker", "family": "Segoe UI", "size_pt": 10, "bold": True},
        ]
        for fmeta in fonts_list[:4]:
            fam = str(fmeta.get("family", "Segoe UI"))
            sz = fmeta.get("size_pt", 14)
            role = str(fmeta.get("role", "Text"))
            weight = "Bold" if fmeta.get("bold") else "Regular"
            fchip = QLabel(f"{role}: {fam} {weight} ({sz}pt)")
            fchip.setAlignment(Qt.AlignCenter)
            fchip.setStyleSheet(
                "background: #0a192f; color: #94a3b8; border: 1px dashed #334155; "
                "border-radius: 6px; padding: 6px 8px; font-size: 11px;"
            )
            self._font_chips.append(fchip)
            self.fonts_row.addWidget(fchip, 1)
        root.addLayout(self.fonts_row)

        # Main split: Live 16:9 Slide Canvas (left) + Live Telemetry Log (right)
        body = QHBoxLayout()
        body.setSpacing(12)

        # Live Slide Preview Card
        self.slide_frame = QFrame()
        self.slide_frame.setStyleSheet(
            "QFrame { background: #0B132B; border: 2px solid #00e5ff; border-radius: 10px; }"
        )
        slide_lay = QVBoxLayout(self.slide_frame)
        slide_lay.setContentsMargins(20, 16, 20, 16)
        slide_lay.setSpacing(8)

        self.slide_badge = QLabel("SLIDE PREVIEW  •  READY")
        self.slide_badge.setStyleSheet(
            "background: #2563EB; color: #ffffff; border-radius: 4px; padding: 3px 8px; font-size: 10px; font-weight: bold;"
        )
        self.slide_heading = QLabel("")
        self.slide_heading.setWordWrap(True)
        self.slide_heading.setFont(QFont("Georgia", 18, QFont.Bold))
        self.slide_heading.setStyleSheet("color: #f8fafc; font-size: 20px; font-weight: bold;")

        self.slide_body = QPlainTextEdit()
        self.slide_body.setReadOnly(True)
        self.slide_body.setStyleSheet(
            "background: rgba(15, 23, 42, 0.55); color: #e2e8f0; border: 1px solid #334155; "
            "border-radius: 6px; padding: 10px; font-family: 'Segoe UI'; font-size: 13px;"
        )
        slide_lay.addWidget(self.slide_badge, 0, Qt.AlignLeft)
        slide_lay.addWidget(self.slide_heading)
        slide_lay.addWidget(self.slide_body, 1)
        body.addWidget(self.slide_frame, 3)

        # Live Build Log
        log_col = QVBoxLayout()
        log_lbl = QLabel("LIVE ACTION FEED (COLORS • FONTS • TYPED TEXT):")
        log_lbl.setStyleSheet("color: #7dd3fc; font-size: 11px; font-weight: bold;")
        self.log_box = QPlainTextEdit()
        self.log_box.setReadOnly(True)
        log_col.addWidget(log_lbl)
        log_col.addWidget(self.log_box, 1)
        body.addLayout(log_col, 2)
        root.addLayout(body, 1)

        # Bottom Action Buttons
        btn_row = QHBoxLayout()
        self.btn_open_wps = QPushButton("Open in WPS Presentation")
        self.btn_open_wps.clicked.connect(self._open_wps_only)
        self.btn_open_slides = QPushButton("Open in Google Slides")
        self.btn_open_slides.clicked.connect(self._open_slides_only)
        self.btn_swap_color = QPushButton("Erase & Grab New Color")
        self.btn_swap_color.clicked.connect(lambda: self.swap_palette())
        self.btn_replay = QPushButton("Replay Live Build")
        self.btn_replay.clicked.connect(self.start_live_showcase)
        self.btn_close = QPushButton("Expand J.A.R.V.I.S. HUD")
        self.btn_close.clicked.connect(self.close)
        btn_row.addWidget(self.btn_open_wps)
        btn_row.addWidget(self.btn_open_slides)
        btn_row.addWidget(self.btn_swap_color)
        btn_row.addWidget(self.btn_replay)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_close)
        root.addLayout(btn_row)

    def _prepare_steps(self) -> None:
        steps: list[dict[str, Any]] = []
        colors_map: dict[str, str] = self.manifest.get("colors") or {}
        for role in ("dark_bg", "bg", "accent", "accent2", "text", "muted"):
            if role in colors_map:
                steps.append({"kind": "color", "role": role, "hex": str(colors_map[role])})

        fonts_list: list[dict[str, Any]] = self.manifest.get("fonts") or []
        for idx, fmeta in enumerate(fonts_list[:4]):
            steps.append({"kind": "font", "index": idx, "meta": fmeta})

        slides: list[dict[str, Any]] = self.manifest.get("slides") or []
        total = max(1, len(slides))
        for s in slides:
            num = s.get("number", 1)
            layout = str(s.get("layout", "content")).upper()
            kicker = str(s.get("kicker", "")).strip()
            heading = str(s.get("heading", "")).strip()
            bg_hex = str(s.get("bg_hex", colors_map.get("bg", "#0B132B")))
            accent_hex = str(s.get("accent_hex", colors_map.get("accent", "#2563EB")))
            text_hex = str(s.get("text_hex", colors_map.get("text", "#F8FAFC")))
            steps.append(
                {
                    "kind": "slide_start",
                    "number": num,
                    "total": total,
                    "layout": layout,
                    "kicker": kicker,
                    "heading": heading,
                    "bg_hex": bg_hex,
                    "accent_hex": accent_hex,
                    "text_hex": text_hex,
                }
            )
            if s.get("subtitle"):
                steps.append({"kind": "type_line", "number": num, "label": "Subtitle", "text": str(s["subtitle"])})
            for kpi in s.get("kpis") or []:
                steps.append(
                    {
                        "kind": "type_line",
                        "number": num,
                        "label": "KPI Card",
                        "text": f"[{kpi.get('value', '')}] {kpi.get('label', '')} — {kpi.get('detail', '')}".strip(),
                    }
                )
            for bullet in s.get("bullets") or []:
                steps.append({"kind": "type_line", "number": num, "label": "Bullet", "text": f"• {bullet}"})
            if s.get("takeaway"):
                steps.append({"kind": "type_line", "number": num, "label": "Takeaway", "text": f"★ {s['takeaway']}"})

        steps.append({"kind": "done"})
        self._steps = steps

    def start_live_showcase(self) -> None:
        self._step_index = 0
        self._current_slide_lines = []
        self.log_box.setPlainText("")
        self.slide_body.setPlainText("")
        self.progress.setValue(0)
        self.status_lbl.setText("GRABBING COLORS & FONTS...")
        self.build_progress.emit(0.05, self.file_name)
        self._timer.start()

    def _append_log(self, line: str) -> None:
        existing = self.log_box.toPlainText()
        self.log_box.setPlainText((existing + "\n" + line).lstrip("\n"))

    def _tick_step(self) -> None:
        if self._step_index >= len(self._steps):
            self._timer.stop()
            return

        step = self._steps[self._step_index]
        self._step_index += 1
        frac = min(1.0, self._step_index / max(1, len(self._steps)))
        self.progress.setValue(int(round(frac * 100)))
        self.build_progress.emit(frac, self.file_name)

        kind = step["kind"]
        if kind == "color":
            role = step["role"]
            hx = step["hex"]
            chip = self._color_chips.get(role)
            if chip is not None:
                fg = "#0f172a" if hx.upper() in ("#F8FAFC", "#FAF7F2", "#F3FAF7", "#FAF5FF", "#F9FAFB", "#FFFFFF") else "#ffffff"
                chip.setStyleSheet(
                    f"background: {hx}; color: {fg}; border: 2px solid #00e5ff; "
                    f"border-radius: 6px; padding: 6px 10px; font-size: 11px; font-weight: bold;"
                )
            self.status_lbl.setText(f"GRABBED COLOR: {role.upper()} ({hx})")
            self._append_log(f"[COLOR] Grabbed {role}: {hx}")
        elif kind == "font":
            idx = step["index"]
            meta = step["meta"]
            if 0 <= idx < len(self._font_chips):
                self._font_chips[idx].setStyleSheet(
                    "background: #102a43; color: #00f5ff; border: 2px solid #00e5ff; "
                    "border-radius: 6px; padding: 6px 8px; font-size: 11px; font-weight: bold;"
                )
            self.status_lbl.setText(f"GRABBED FONT: {meta.get('family', 'Segoe UI')} {meta.get('size_pt', 14)}pt")
            self._append_log(
                f"[FONT] Grabbed {meta.get('role', 'Text')}: {meta.get('family', 'Segoe UI')} "
                f"{'Bold' if meta.get('bold') else 'Regular'} {meta.get('size_pt', 14)}pt"
            )
        elif kind == "slide_start":
            self._current_slide_lines = []
            bg_hex = step["bg_hex"]
            accent_hex = step["accent_hex"]
            text_hex = step["text_hex"]
            self.slide_frame.setStyleSheet(
                f"QFrame {{ background: {bg_hex}; border: 2px solid {accent_hex}; border-radius: 10px; }}"
            )
            self.slide_badge.setText(
                f"SLIDE {step['number']}/{step['total']}  •  {step['layout']}"
                + (f"  •  {step['kicker']}" if step["kicker"] else "")
            )
            self.slide_badge.setStyleSheet(
                f"background: {accent_hex}; color: #ffffff; border-radius: 4px; padding: 3px 8px; font-size: 10px; font-weight: bold;"
            )
            self.slide_heading.setText(step["heading"])
            self.slide_heading.setStyleSheet(f"color: {text_hex}; font-size: 20px; font-weight: bold;")
            self.slide_body.setPlainText("")
            self.status_lbl.setText(f"TYPING SLIDE {step['number']}/{step['total']}...")
            self._append_log(f"[SLIDE {step['number']}/{step['total']}] ({step['layout']}) Typing title: {step['heading']}")
        elif kind == "type_line":
            line = step["text"]
            self._current_slide_lines.append(line)
            self.slide_body.setPlainText("\n".join(self._current_slide_lines))
            self._append_log(f"[TYPE S{step['number']} {step['label']}] {line}")
        elif kind == "done":
            self._timer.stop()
            self.progress.setValue(100)
            self.status_lbl.setText("DECK BUILT — OPENING WPS & SLIDES")
            self._append_log(f"[SAVED] {self.file_path}")
            if self.auto_launch_wps_and_slides and not self._launched_external:
                self._launched_external = True
                self._launch_external_apps(open_wps=True, open_slides=True)
            self.build_finished.emit(self.file_path)

    def _launch_external_apps(self, open_wps: bool = True, open_slides: bool = True) -> dict[str, Any]:
        from jarvis.core.code_builder import launch_wps_and_slides

        res = launch_wps_and_slides(Path(self.file_path), open_wps=open_wps, open_slides=open_slides)
        if open_wps:
            self._append_log(f"[LAUNCH] WPS / Deck app: {res.get('wps_method', 'launched')}")
        if open_slides:
            self._append_log(f"[LAUNCH] Slides: {res.get('slides_url', 'https://docs.google.com/presentation/u/0/')}")
        return res

    def swap_palette(self, color_hint: str = "") -> dict[str, Any]:
        """Stop current color/build, erase old color chips, grab a new palette, rebuild .pptx, and restart live preview."""
        from jarvis.core.ppt_designer import EXECUTIVE_PALETTES, ProfessionalDeckDesigner

        self._timer.stop()
        cur_idx = int(self.manifest.get("palette_index", 0)) % len(EXECUTIVE_PALETTES)
        hint = (color_hint or "").strip().lower()

        # Pick a palette matching color_hint if given (and different from current), else cycle next
        next_idx = (cur_idx + 1) % len(EXECUTIVE_PALETTES)
        hint_keywords = {
            0: ("navy", "cobalt", "blue"),
            1: ("terracotta", "ivory", "red", "orange", "warm"),
            2: ("emerald", "sage", "green", "teal"),
            3: ("indigo", "magenta", "purple", "violet", "pink"),
            4: ("obsidian", "amber", "gold", "yellow", "black", "dark"),
        }
        if hint:
            for idx, kws in hint_keywords.items():
                if any(k in hint for k in kws) and idx != cur_idx:
                    next_idx = idx
                    break

        new_pal = dict(EXECUTIVE_PALETTES[next_idx])
        old_theme = str(self.manifest.get("theme_name") or "Previous Theme")
        new_theme = str(new_pal["name"])

        # Erase old color chips visually
        for role, chip in self._color_chips.items():
            hx = str(new_pal.get(role, "#000000"))
            chip.setText(f"{role.upper()}\n{hx}")
            chip.setStyleSheet(
                "background: #0a192f; color: #94a3b8; border: 1px dashed #334155; "
                "border-radius: 6px; padding: 6px 10px; font-size: 11px; font-weight: bold;"
            )

        # Update manifest colors & slides
        self.manifest["palette_index"] = next_idx
        self.manifest["theme_name"] = new_theme
        self.manifest["colors"] = dict(new_pal)
        for s in self.manifest.get("slides") or []:
            lay = str(s.get("layout", "")).lower()
            if lay in ("cover", "closing"):
                s["bg_hex"] = new_pal["dark_bg"]
                s["accent_hex"] = new_pal["accent2"] if lay == "closing" else new_pal["accent"]
                s["text_hex"] = new_pal["on_dark"]
            else:
                s["bg_hex"] = new_pal["bg"]
                s["accent_hex"] = new_pal["accent"]
                s["text_hex"] = new_pal["text"]

        # Rebuild the .pptx on disk with the new palette if deck_data is available
        deck_data = self.manifest.get("deck_data")
        topic = str(self.manifest.get("topic") or "Presentation")
        if isinstance(deck_data, dict) and deck_data.get("slides"):
            updated_deck = dict(deck_data)
            updated_deck["palette"] = dict(new_pal)
            try:
                ProfessionalDeckDesigner().build_pptx(
                    deck_data=updated_deck,
                    topic=topic,
                    output_path=Path(self.file_path),
                    image_fetcher=None,
                )
            except Exception:
                pass

        self.title_lbl.setText(f"LIVE PPT BUILDER  •  {self.file_name}  •  Theme: {new_theme}")
        self._launched_external = False
        self._prepare_steps()
        self._step_index = 0
        self._current_slide_lines = []
        self.slide_body.setPlainText("")
        self.progress.setValue(0)
        self.log_box.setPlainText(f"[ERASE] Deleted '{old_theme}' colors — grabbing new theme: {new_theme}")
        self.status_lbl.setText(f"ERASED OLD COLOR — GRABBING {new_theme.upper()}...")
        self.build_progress.emit(0.05, self.file_name)
        self._timer.start()
        return {"old_theme": old_theme, "new_theme": new_theme, "colors": new_pal}

    def _open_wps_only(self) -> None:
        self._launch_external_apps(open_wps=True, open_slides=False)

    def _open_slides_only(self) -> None:
        self._launch_external_apps(open_wps=False, open_slides=True)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        try:
            self._timer.stop()
        except Exception:
            pass
        self.studio_closed.emit()
        super().closeEvent(event)
