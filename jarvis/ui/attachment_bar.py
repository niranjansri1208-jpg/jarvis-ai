"""Futuristic dark Stark-HUD Attachment Preview Strip for J.A.R.V.I.S. 2.5.8.

Provides:
- File preview cards with type badge, filename, human-readable size, progress bar
- Error banner + Retry button on failed attachments
- Per-card Remove (✕) button and Clear All button
- Local (Ollama) vs. Cloud AI privacy indicator badge
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from jarvis.core.attachments.attachment_context import requires_cloud_processing
from jarvis.core.attachments.attachment_manager import AttachmentRecord, AttachmentStatus, format_file_size

CATEGORY_BADGES = {
    "document": ("DOC", "#38BDF8"),
    "spreadsheet": ("XLS", "#34D399"),
    "image": ("IMG", "#C084FC"),
    "code": ("CODE", "#FBBF24"),
    "unknown": ("FILE", "#94A3B8"),
}


class AttachmentCardWidget(QFrame):
    """Single futuristic attachment preview card inside the chat attachment strip."""

    remove_requested = Signal(str)
    retry_requested = Signal(str)

    def __init__(self, record: AttachmentRecord, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.attachment_id = record.attachment_id
        self.setObjectName("AttachmentCard")
        self.setStyleSheet(
            "QFrame#AttachmentCard { background: rgba(15, 23, 42, 0.92); "
            "border: 1px solid rgba(56, 189, 248, 0.45); border-radius: 8px; padding: 4px 8px; }"
        )
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 4, 6, 4)
        root.setSpacing(3)

        top = QHBoxLayout()
        top.setSpacing(6)

        badge_text, badge_color = CATEGORY_BADGES.get(record.category, ("FILE", "#94A3B8"))
        ext_label = record.extension.lstrip(".").upper() or badge_text
        self.badge = QLabel(ext_label[:5])
        self.badge.setStyleSheet(
            f"background: rgba(15, 23, 42, 0.9); color: {badge_color}; border: 1px solid {badge_color}; "
            "border-radius: 4px; padding: 1px 5px; font-weight: bold; font-size: 10px;"
        )
        top.addWidget(self.badge)

        self.name_lbl = QLabel(record.safe_name)
        self.name_lbl.setStyleSheet("color: #E2E8F0; font-size: 11px; font-weight: bold;")
        self.name_lbl.setMaximumWidth(170)
        self.name_lbl.setToolTip(f"{record.safe_name} ({format_file_size(record.size_bytes)})")
        top.addWidget(self.name_lbl)

        self.size_lbl = QLabel(format_file_size(record.size_bytes))
        self.size_lbl.setStyleSheet("color: #94A3B8; font-size: 10px;")
        top.addWidget(self.size_lbl)

        self.retry_btn = QPushButton("↻")
        self.retry_btn.setToolTip("Retry processing attachment")
        self.retry_btn.setFixedSize(20, 20)
        self.retry_btn.setStyleSheet("color: #FBBF24; border: none; font-weight: bold;")
        self.retry_btn.clicked.connect(lambda: self.retry_requested.emit(self.attachment_id))
        self.retry_btn.setVisible(False)
        top.addWidget(self.retry_btn)

        rm_btn = QPushButton("✕")
        rm_btn.setToolTip("Remove attachment")
        rm_btn.setFixedSize(20, 20)
        rm_btn.setStyleSheet("color: #F87171; border: none; font-weight: bold;")
        rm_btn.clicked.connect(lambda: self.remove_requested.emit(self.attachment_id))
        top.addWidget(rm_btn)

        root.addLayout(top)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.setStyleSheet(
            "QProgressBar { background: rgba(30, 41, 59, 0.8); border-radius: 2px; }"
            "QProgressBar::chunk { background: #22D3EE; border-radius: 2px; }"
        )
        root.addWidget(self.progress)

        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color: #93C5FD; font-size: 10px;")
        self.status_lbl.setVisible(False)
        root.addWidget(self.status_lbl)

        self.update_from_record(record)

    def update_from_record(self, record: AttachmentRecord) -> None:
        self.progress.setValue(record.progress)
        if record.status == AttachmentStatus.READY:
            self.progress.setVisible(False)
            self.retry_btn.setVisible(False)
            macro_warn = " ⚠ Macros ignored" if record.contains_macros else ""
            self.status_lbl.setText(f"Ready{macro_warn}")
            self.status_lbl.setStyleSheet("color: #34D399; font-size: 10px;")
            self.status_lbl.setVisible(True)
        elif record.status in (AttachmentStatus.QUEUED, AttachmentStatus.PROCESSING):
            self.progress.setVisible(True)
            self.retry_btn.setVisible(False)
            self.status_lbl.setText(f"Processing ({record.progress}%)...")
            self.status_lbl.setStyleSheet("color: #38BDF8; font-size: 10px;")
            self.status_lbl.setVisible(True)
        elif record.status in (AttachmentStatus.ERROR, AttachmentStatus.CANCELLED):
            self.progress.setVisible(False)
            self.retry_btn.setVisible(True)
            msg = (record.error_message or record.status.value)[:68]
            self.status_lbl.setText(f"⚠ {msg}")
            self.status_lbl.setToolTip(record.error_message)
            self.status_lbl.setStyleSheet("color: #F87171; font-size: 10px;")
            self.status_lbl.setVisible(True)


class AttachmentStripWidget(QFrame):
    """Horizontal scrollable strip showing active conversation attachments, privacy badge, and Clear All."""

    remove_requested = Signal(str)
    retry_requested = Signal(str)
    clear_all_requested = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._cards: dict[str, AttachmentCardWidget] = {}
        self.setVisible(False)
        self.setStyleSheet(
            "QFrame { background: rgba(8, 15, 30, 0.85); border: 1px solid rgba(56, 189, 248, 0.30); border-radius: 8px; }"
        )
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 4, 6, 4)
        outer.setSpacing(4)

        hdr = QHBoxLayout()
        self.privacy_lbl = QLabel("🔒 Local Processing")
        self.privacy_lbl.setStyleSheet("color: #38BDF8; font-size: 10px; font-weight: bold;")
        hdr.addWidget(self.privacy_lbl, 1)

        clear_btn = QPushButton("Clear All")
        clear_btn.setStyleSheet("color: #F87171; font-size: 10px; padding: 2px 6px;")
        clear_btn.clicked.connect(self.clear_all_requested.emit)
        hdr.addWidget(clear_btn)
        outer.addLayout(hdr)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFixedHeight(74)
        scroll.setStyleSheet("QScrollArea { border: none; background: transparent; }")

        self._inner = QWidget()
        self._cards_layout = QHBoxLayout(self._inner)
        self._cards_layout.setContentsMargins(0, 0, 0, 0)
        self._cards_layout.setSpacing(6)
        self._cards_layout.addStretch(1)
        scroll.setWidget(self._inner)
        outer.addWidget(scroll)

    def set_provider_privacy(self, provider: str) -> None:
        if requires_cloud_processing(provider):
            self.privacy_lbl.setText(f"☁ Cloud Processing ({provider.upper()}) — files sent to configured AI API")
            self.privacy_lbl.setStyleSheet("color: #FBBF24; font-size: 10px; font-weight: bold;")
        else:
            self.privacy_lbl.setText("🔒 Local Processing (Ollama) — files stay on your PC")
            self.privacy_lbl.setStyleSheet("color: #34D399; font-size: 10px; font-weight: bold;")

    def upsert_record(self, record: AttachmentRecord) -> None:
        card = self._cards.get(record.attachment_id)
        if card is None:
            card = AttachmentCardWidget(record, self._inner)
            card.remove_requested.connect(self.remove_requested.emit)
            card.retry_requested.connect(self.retry_requested.emit)
            self._cards[record.attachment_id] = card
            self._cards_layout.insertWidget(max(0, self._cards_layout.count() - 1), card)
        else:
            card.update_from_record(record)
        self.setVisible(bool(self._cards))

    def remove_card(self, attachment_id: str) -> None:
        card = self._cards.pop(attachment_id, None)
        if card is not None:
            self._cards_layout.removeWidget(card)
            card.deleteLater()
        self.setVisible(bool(self._cards))

    def clear_all(self) -> None:
        for att_id in list(self._cards.keys()):
            self.remove_card(att_id)
