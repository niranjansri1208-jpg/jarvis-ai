"""J.A.R.V.I.S. 2.6.0 — Live Visual File Editor Window (Watch J.A.R.V.I.S. Edit in Real Time).

Opens any editable text/code/config file in a futuristic Stark-HUD editor window so the user
can watch J.A.R.V.I.S. apply edits live line-by-line while the main J.A.R.V.I.S. HUD shrinks
into a floating glowing Arc Reactor circle (`JarvisMiniOrb` editing circle mode).
"""

from __future__ import annotations

import difflib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


def compute_line_diff_stats(original_text: str, updated_text: str) -> tuple[int, int]:
    """Return `(added_lines, removed_lines)` between original and updated text."""
    orig_lines = original_text.splitlines()
    new_lines = updated_text.splitlines()
    added = 0
    removed = 0
    for line in difflib.ndiff(orig_lines, new_lines):
        if line.startswith("+ "):
            added += 1
        elif line.startswith("- "):
            removed += 1
    return added, removed


class LiveFileEditorDialog(QDialog):
    """Stark-HUD Live Visual File Editor with real-time animated editing & Circle-Mode signals."""

    editing_progress = Signal(float, str)   # (progress 0..1, filename)
    editing_finished = Signal(str, bool)    # (file_path, saved)
    file_saved = Signal(str)                # (file_path)
    ai_edit_requested = Signal(str, str)    # (file_path, instruction)
    editor_closed = Signal()

    def __init__(
        self,
        file_path: str,
        original_content: str = "",
        new_content: Optional[str] = None,
        instruction: str = "",
        mode: str = "open",
        auto_save_after_animation: bool = False,
        replace_pair: Optional[tuple[str, str]] = None,
        parent: Optional[QWidget] = None,
        fs_guard: Optional[object] = None,
        allowed_roots: Optional[list[Path]] = None,
    ) -> None:
        super().__init__(parent)
        from jarvis.core.security import SecureFilesystemGuard

        self.file_path = str(Path(file_path).expanduser())
        self.file_name = Path(self.file_path).name
        self.original_content = original_content
        self.target_content = original_content if new_content is None else new_content
        self.instruction = instruction
        self.mode = mode
        self.auto_save_after_animation = auto_save_after_animation
        self.replace_pair = replace_pair
        self._fs_guard: SecureFilesystemGuard = fs_guard if isinstance(fs_guard, SecureFilesystemGuard) else SecureFilesystemGuard()
        self._allowed_roots: Optional[list[Path]] = [Path(r) for r in allowed_roots] if allowed_roots is not None else None

        self._anim_lines: list[str] = []
        self._anim_index: int = 0
        self._animating: bool = False
        self._saved: bool = False

        self.setWindowTitle(f"J.A.R.V.I.S. Live File Studio — {self.file_name}")
        self.resize(920, 640)
        self.setStyleSheet(
            "QDialog { background-color: #050B16; color: #E2F4FF; }"
            "QLabel { color: #E2F4FF; }"
            "QPlainTextEdit { background-color: #081224; color: #E6FAFF; "
            "border: 1px solid #0E7490; border-radius: 8px; padding: 10px; "
            "selection-background-color: #0284C7; }"
            "QLineEdit { background-color: #0B1930; color: #ECFEFF; "
            "border: 1px solid #0EA5E9; border-radius: 6px; padding: 6px 10px; }"
            "QPushButton { background-color: #0C2542; color: #E0F2FE; "
            "border: 1px solid #38BDF8; border-radius: 6px; padding: 6px 12px; font-weight: bold; }"
            "QPushButton:hover { background-color: #0369A1; }"
            "QProgressBar { background-color: #0A192F; border: 1px solid #0284C7; "
            "border-radius: 5px; height: 10px; text-align: center; color: #E0F2FE; }"
            "QProgressBar::chunk { background-color: #00E5FF; border-radius: 4px; }"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(8)

        # Header row
        header = QHBoxLayout()
        self.title_lbl = QLabel(f"📄 {self.file_name}")
        self.title_lbl.setFont(QFont("Consolas", 12, QFont.Bold))
        self.status_badge = QLabel("● OPENED")
        self.status_badge.setStyleSheet("color: #38BDF8; font-weight: bold;")
        self.diff_lbl = QLabel("")
        self.diff_lbl.setStyleSheet("color: #FBBF24; font-family: Consolas;")
        header.addWidget(self.title_lbl)
        header.addStretch(1)
        header.addWidget(self.diff_lbl)
        header.addWidget(self.status_badge)
        root.addLayout(header)

        self.path_lbl = QLabel(self.file_path)
        self.path_lbl.setStyleSheet("color: #7DD3FC; font-size: 11px;")
        root.addWidget(self.path_lbl)

        self.progress_bar = QProgressBar(self)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        root.addWidget(self.progress_bar)

        # Main live editor
        self.editor = QPlainTextEdit(self)
        self.editor.setFont(QFont("Consolas", 11))
        self.editor.setPlainText(self.original_content)
        root.addWidget(self.editor, 1)

        # Inline quick edit instruction bar
        edit_bar = QHBoxLayout()
        self.quick_edit_input = QLineEdit(self)
        self.quick_edit_input.setPlaceholderText("Tell J.A.R.V.I.S. what to change in this file...")
        self.quick_edit_btn = QPushButton("⚡ Apply Edit", self)
        self.quick_edit_btn.clicked.connect(self._on_quick_edit_clicked)
        self.quick_edit_input.returnPressed.connect(self._on_quick_edit_clicked)
        edit_bar.addWidget(self.quick_edit_input, 1)
        edit_bar.addWidget(self.quick_edit_btn)
        root.addLayout(edit_bar)

        # Bottom action row
        btn_row = QHBoxLayout()
        self.save_btn = QPushButton("💾 Save Changes", self)
        self.save_btn.clicked.connect(self.save_to_disk)
        self.undo_btn = QPushButton("↩️ Restore Original", self)
        self.undo_btn.clicked.connect(self.restore_original)
        self.external_btn = QPushButton("📂 Open in Default App", self)
        self.external_btn.clicked.connect(self.open_in_default_app)
        self.close_btn = QPushButton("✕ Close & Restore HUD", self)
        self.close_btn.clicked.connect(self.close)
        btn_row.addWidget(self.save_btn)
        btn_row.addWidget(self.undo_btn)
        btn_row.addWidget(self.external_btn)
        btn_row.addStretch(1)
        btn_row.addWidget(self.close_btn)
        root.addLayout(btn_row)

        self._anim_timer = QTimer(self)
        self._anim_timer.timeout.connect(self._tick_live_edit)

        if self.mode == "edit" and self.target_content != self.original_content:
            self.start_live_edit_animation(self.target_content)
        else:
            self.progress_bar.setValue(100)
            self.status_badge.setText("● READY FOR EDITING")

    def start_live_edit_animation(self, updated_content: str, interval_ms: int = 24) -> None:
        """Visually stream the updated file content line-by-line so the user watches J.A.R.V.I.S. edit."""
        self.target_content = updated_content
        added, removed = compute_line_diff_stats(self.original_content, updated_content)
        self.diff_lbl.setText(f"+{added} / -{removed} lines")
        self._anim_lines = updated_content.splitlines(keepends=True)
        if not self._anim_lines:
            self._anim_lines = [""]
        self._anim_index = 0
        self._animating = True
        self.status_badge.setText("● LIVE EDITING...")
        self.status_badge.setStyleSheet("color: #FBBF24; font-weight: bold;")
        self.progress_bar.setValue(0)
        self.editor.setPlainText("")
        self.editing_progress.emit(0.0, self.file_name)
        self._anim_timer.start(max(10, int(interval_ms)))

    def _tick_live_edit(self) -> None:
        if not self._animating:
            self._anim_timer.stop()
            return
        total = max(1, len(self._anim_lines))
        # Adaptive batch size so huge files still complete smoothly in ~1.5-3 seconds
        step = max(1, total // 65)
        self._anim_index = min(total, self._anim_index + step)
        current_text = "".join(self._anim_lines[: self._anim_index])
        self.editor.setPlainText(current_text)
        # Keep cursor scrolled to the live edit frontier
        if hasattr(self.editor, "verticalScrollBar"):
            sb = self.editor.verticalScrollBar()
            if sb is not None and hasattr(sb, "maximum"):
                sb.setValue(sb.maximum())

        pct = self._anim_index / float(total)
        self.progress_bar.setValue(int(pct * 100))
        self.editing_progress.emit(pct, self.file_name)

        if self._anim_index >= total:
            self._complete_live_edit()

    def finish_animation_immediately(self) -> None:
        """Complete any active live-edit animation immediately (useful for fast mode or tests)."""
        self._anim_timer.stop()
        self.editor.setPlainText(self.target_content)
        self.progress_bar.setValue(100)
        self._complete_live_edit()

    def _complete_live_edit(self) -> None:
        self._animating = False
        self._anim_timer.stop()
        if self.auto_save_after_animation:
            ok = self.save_to_disk()
            self.editing_finished.emit(self.file_path, ok)
        else:
            self.status_badge.setText("● EDIT COMPLETE (REVIEW & SAVE)")
            self.status_badge.setStyleSheet("color: #34D399; font-weight: bold;")
            self.editing_progress.emit(1.0, self.file_name)
            self.editing_finished.emit(self.file_path, False)

    def save_to_disk(self) -> bool:
        """Save current editor text via SecureFilesystemGuard with mandatory fail-closed `.bak` backup & atomic write."""
        try:
            canonical = self._fs_guard.validate_path(
                self.file_path,
                allowed_roots=self._allowed_roots,
                check_protected=True,
                check_traversal=True,
            )
            canonical.parent.mkdir(parents=True, exist_ok=True)
            if canonical.exists():
                bak = self._fs_guard.validate_path(
                    canonical.with_suffix(canonical.suffix + ".bak"),
                    allowed_roots=self._allowed_roots,
                    check_protected=True,
                    check_traversal=True,
                )
                try:
                    shutil.copy2(canonical, bak)
                except Exception as bak_exc:
                    self._saved = False
                    self.status_badge.setText(f"● BACKUP FAILED (SAVE ABORTED): {bak_exc}")
                    self.status_badge.setStyleSheet("color: #F87171; font-weight: bold;")
                    return False

            content = self.editor.toPlainText()
            if canonical.suffix.lower() == ".docx":
                from jarvis.core.computer_control import ComputerController
                ComputerController._write_docx_safely(canonical, content, replace_pair=self.replace_pair)
            else:
                self._fs_guard.atomic_write_text(
                    canonical,
                    content,
                    allowed_roots=self._allowed_roots,
                    verify_integrity=True,
                )
            self.file_path = str(canonical)
            self._saved = True
            self.status_badge.setText("● SAVED ✓")
            self.status_badge.setStyleSheet("color: #34D399; font-weight: bold;")
            self.progress_bar.setValue(100)
            self.editing_progress.emit(1.0, self.file_name)
            self.file_saved.emit(self.file_path)
            return True
        except Exception as exc:
            self._saved = False
            self.status_badge.setText(f"● SAVE BLOCKED: {exc}")
            self.status_badge.setStyleSheet("color: #F87171; font-weight: bold;")
            return False

    def restore_original(self) -> None:
        self._anim_timer.stop()
        self._animating = False
        self.editor.setPlainText(self.original_content)
        self.diff_lbl.setText("+0 / -0 lines")
        self.status_badge.setText("● ORIGINAL RESTORED")
        self.status_badge.setStyleSheet("color: #38BDF8; font-weight: bold;")

    def open_in_default_app(self) -> bool:
        try:
            if os.name == "nt":
                os.startfile(self.file_path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", self.file_path])
            else:
                subprocess.Popen(["xdg-open", self.file_path])
            return True
        except Exception:
            return False

    def _on_quick_edit_clicked(self) -> None:
        instr = self.quick_edit_input.text().strip()
        if not instr:
            return
        self.quick_edit_input.clear()
        self.ai_edit_requested.emit(self.file_path, instr)

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._anim_timer.stop()
        self.editor_closed.emit()
        super().closeEvent(event)
