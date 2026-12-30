"""Asynchronous Universal File Attachment Manager for J.A.R.V.I.S. 2.5.8.

Coordinates:
- Security validation (FileValidator)
- Secure per-session temporary staging directory (with guaranteed cleanup)
- Asynchronous background processing (ThreadPoolExecutor) so UI never freezes
- Modular format processors (DocumentProcessor, SpreadsheetProcessor, ImageProcessor)
- Conversation-scoped context isolation (AttachmentContextStore)
- Cancellation, retry, removal, clear, and clean shutdown.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Callable, Optional

from jarvis.core.attachments.attachment_context import AttachmentContextStore, BuiltAttachmentPrompt
from jarvis.core.attachments.document_processor import DocumentProcessor
from jarvis.core.attachments.file_validator import (
    AttachmentLimits,
    AttachmentValidationError,
    FileValidator,
    sanitize_attachment_filename,
)
from jarvis.core.attachments.image_processor import ImageProcessor
from jarvis.core.attachments.spreadsheet_processor import SpreadsheetProcessor


class AttachmentStatus(str, Enum):
    QUEUED = "QUEUED"
    PROCESSING = "PROCESSING"
    READY = "READY"
    ERROR = "ERROR"
    CANCELLED = "CANCELLED"


@dataclass
class AttachmentRecord:
    attachment_id: str
    conversation_id: str
    original_path: Path
    staged_path: Optional[Path]
    safe_name: str
    extension: str
    category: str
    mime_type: str
    size_bytes: int
    status: AttachmentStatus = AttachmentStatus.QUEUED
    progress: int = 0
    error_message: str = ""
    extracted_text: str = ""
    image_base64: str = ""
    image_mime: str = ""
    contains_macros: bool = False
    truncated: bool = False
    metadata: dict[str, str] = field(default_factory=dict)
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


def format_file_size(size_bytes: int) -> str:
    if size_bytes < 1024:
        return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    return f"{size_bytes / (1024 * 1024):.1f} MB"


class AttachmentManager:
    """Manages secure staging, background extraction, retry, cancellation, and cleanup of chat attachments."""

    def __init__(
        self,
        staging_root: Optional[Path] = None,
        limits: Optional[AttachmentLimits] = None,
        max_workers: int = 2,
    ) -> None:
        self.limits = limits or AttachmentLimits()
        self.validator = FileValidator(self.limits)
        self.doc_processor = DocumentProcessor(max_chars=self.limits.max_extracted_chars)
        self.sheet_processor = SpreadsheetProcessor()
        self.image_processor = ImageProcessor()
        self.context_store = AttachmentContextStore()

        self._lock = threading.RLock()
        self._cancel_events: dict[str, threading.Event] = {}
        self._futures: dict[str, Future] = {}
        self._closed = False
        self._max_workers = max(1, int(max_workers))
        self._executor: Optional[ThreadPoolExecutor] = None

        self._session_id = uuid.uuid4().hex[:12]
        if staging_root is not None:
            self._staging_dir = Path(staging_root) / f"attach_{self._session_id}"
        else:
            self._staging_dir = Path(tempfile.gettempdir()) / f"jarvis_attach_{self._session_id}"

    def _ensure_staging_dir(self) -> Path:
        try:
            self._staging_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self._staging_dir = Path(tempfile.gettempdir()) / f"jarvis_attach_{self._session_id}"
            self._staging_dir.mkdir(parents=True, exist_ok=True)
        if os.name != "nt":
            try:
                self._staging_dir.chmod(0o700)
            except OSError:
                pass
        return self._staging_dir

    def _get_executor(self) -> ThreadPoolExecutor:
        with self._lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(max_workers=self._max_workers, thread_name_prefix="jarvis-attach")
            return self._executor

    @property
    def staging_dir(self) -> Path:
        return self._staging_dir

    def new_conversation_id(self) -> str:
        return f"CONV-{uuid.uuid4().hex[:12].upper()}"

    def add_file(
        self,
        conversation_id: str,
        file_path: Path | str,
        *,
        declared_mime: Optional[str] = None,
        on_update: Optional[Callable[[AttachmentRecord], None]] = None,
        sync: bool = False,
    ) -> AttachmentRecord:
        """Validate, stage into secure temp storage, and process a file attachment (async by default)."""
        src = Path(str(file_path))
        att_id = f"ATT-{uuid.uuid4().hex[:10].upper()}"

        with self._lock:
            existing = self.context_store.list_for_conversation(conversation_id)
            active_count = sum(1 for r in existing if r.status in (AttachmentStatus.QUEUED, AttachmentStatus.PROCESSING, AttachmentStatus.READY))
            if active_count >= self.limits.max_attachments_per_conversation:
                rec = AttachmentRecord(
                    attachment_id=att_id,
                    conversation_id=conversation_id,
                    original_path=src,
                    staged_path=None,
                    safe_name=sanitize_attachment_filename(src.name),
                    extension=src.suffix.lower(),
                    category="unknown",
                    mime_type="application/octet-stream",
                    size_bytes=0,
                    status=AttachmentStatus.ERROR,
                    error_message=f"Attachment limit reached ({self.limits.max_attachments_per_conversation} files per conversation).",
                )
                self.context_store.put(conversation_id, att_id, rec)
                if on_update:
                    on_update(rec)
                return rec

        try:
            validated = self.validator.validate(src, declared_mime=declared_mime)
        except AttachmentValidationError as exc:
            rec = AttachmentRecord(
                attachment_id=att_id,
                conversation_id=conversation_id,
                original_path=src,
                staged_path=None,
                safe_name=sanitize_attachment_filename(src.name),
                extension=src.suffix.lower(),
                category="unknown",
                mime_type="application/octet-stream",
                size_bytes=src.stat().st_size if src.exists() and src.is_file() else 0,
                status=AttachmentStatus.ERROR,
                error_message=str(exc),
            )
            self.context_store.put(conversation_id, att_id, rec)
            if on_update:
                on_update(rec)
            return rec

        # Stage copy inside private per-session temp folder (never modifies original user file)
        conv_stage = self._ensure_staging_dir() / conversation_id
        conv_stage.mkdir(parents=True, exist_ok=True)
        staged_path = conv_stage / f"{att_id}_{validated.safe_name}"
        try:
            shutil.copy2(validated.source_path, staged_path)
            if os.name != "nt":
                try:
                    staged_path.chmod(0o600)
                except OSError:
                    pass
        except Exception as exc:
            rec = AttachmentRecord(
                attachment_id=att_id,
                conversation_id=conversation_id,
                original_path=validated.source_path,
                staged_path=None,
                safe_name=validated.safe_name,
                extension=validated.extension,
                category=validated.category,
                mime_type=validated.mime_type,
                size_bytes=validated.size_bytes,
                status=AttachmentStatus.ERROR,
                error_message=f"Failed to stage attachment securely: {exc}",
            )
            self.context_store.put(conversation_id, att_id, rec)
            if on_update:
                on_update(rec)
            return rec

        rec = AttachmentRecord(
            attachment_id=att_id,
            conversation_id=conversation_id,
            original_path=validated.source_path,
            staged_path=staged_path,
            safe_name=validated.safe_name,
            extension=validated.extension,
            category=validated.category,
            mime_type=validated.mime_type,
            size_bytes=validated.size_bytes,
            status=AttachmentStatus.QUEUED,
            progress=5,
            contains_macros=validated.contains_macros,
        )
        cancel_ev = threading.Event()
        with self._lock:
            self.context_store.put(conversation_id, att_id, rec)
            self._cancel_events[att_id] = cancel_ev
        if on_update:
            on_update(rec)

        if sync:
            self._process_record(rec, cancel_ev, on_update)
        else:
            fut = self._get_executor().submit(self._process_record, rec, cancel_ev, on_update)
            with self._lock:
                self._futures[att_id] = fut
        return rec

    def _process_record(
        self,
        rec: AttachmentRecord,
        cancel_ev: threading.Event,
        on_update: Optional[Callable[[AttachmentRecord], None]],
    ) -> None:
        if cancel_ev.is_set() or self._closed:
            rec.status = AttachmentStatus.CANCELLED
            rec.error_message = "Cancelled by user."
            if on_update:
                on_update(rec)
            return

        rec.status = AttachmentStatus.PROCESSING
        rec.progress = 10
        if on_update:
            on_update(rec)

        def _prog(pct: int) -> None:
            rec.progress = max(0, min(100, int(pct)))
            if on_update:
                on_update(rec)

        try:
            target = rec.staged_path
            if target is None or not target.exists():
                raise RuntimeError("Staged temporary attachment file is missing.")

            if rec.category in ("document", "code"):
                extracted = self.doc_processor.process(target, rec.extension, cancel_event=cancel_ev, progress_cb=_prog)
                rec.extracted_text = extracted.text
                rec.truncated = extracted.truncated
                rec.metadata = extracted.metadata
            elif rec.category == "spreadsheet":
                sheet = self.sheet_processor.process(target, rec.extension, cancel_event=cancel_ev, progress_cb=_prog)
                rec.extracted_text = sheet.summary_text
                rec.truncated = sheet.truncated
                rec.metadata = sheet.metadata
            elif rec.category == "image":
                img = self.image_processor.process(target, cancel_event=cancel_ev, progress_cb=_prog)
                rec.extracted_text = img.summary_text
                rec.image_base64 = img.base64_data
                rec.image_mime = img.encoded_mime
                rec.metadata = img.metadata
            else:
                raise RuntimeError(f"No processor registered for category '{rec.category}'.")

            if cancel_ev.is_set():
                rec.status = AttachmentStatus.CANCELLED
                rec.error_message = "Cancelled by user."
            else:
                rec.status = AttachmentStatus.READY
                rec.progress = 100
                rec.error_message = ""
        except Exception as exc:
            if cancel_ev.is_set():
                rec.status = AttachmentStatus.CANCELLED
                rec.error_message = "Cancelled by user."
            else:
                rec.status = AttachmentStatus.ERROR
                rec.error_message = str(exc)
        finally:
            if on_update:
                on_update(rec)

    def wait_for_attachment(self, attachment_id: str, timeout: float = 15.0) -> Optional[AttachmentRecord]:
        with self._lock:
            fut = self._futures.get(attachment_id)
        if fut is not None:
            fut.result(timeout=timeout)
        return self.find_attachment(attachment_id)

    def find_attachment(self, attachment_id: str) -> Optional[AttachmentRecord]:
        with self._lock:
            for conv_id in list(self.context_store._conversations.keys()):
                rec = self.context_store.get(conv_id, attachment_id)
                if rec is not None:
                    return rec
        return None

    def cancel_attachment(self, conversation_id: str, attachment_id: str) -> bool:
        with self._lock:
            ev = self._cancel_events.get(attachment_id)
            rec = self.context_store.get(conversation_id, attachment_id)
            if ev is not None:
                ev.set()
            if rec is not None and rec.status in (AttachmentStatus.QUEUED, AttachmentStatus.PROCESSING):
                rec.status = AttachmentStatus.CANCELLED
                rec.error_message = "Cancelled by user."
                return True
        return False

    def retry_attachment(
        self,
        conversation_id: str,
        attachment_id: str,
        on_update: Optional[Callable[[AttachmentRecord], None]] = None,
        sync: bool = False,
    ) -> Optional[AttachmentRecord]:
        """Retry a failed or cancelled attachment using its original path."""
        old = self.context_store.get(conversation_id, attachment_id)
        if old is None:
            return None
        orig_path = old.original_path
        self.remove_attachment(conversation_id, attachment_id)
        return self.add_file(conversation_id, orig_path, on_update=on_update, sync=sync)

    def _delete_staged_file(self, rec: AttachmentRecord) -> None:
        if rec.staged_path is not None and rec.staged_path.exists():
            try:
                rec.staged_path.unlink(missing_ok=True)
            except OSError:
                pass

    def remove_attachment(self, conversation_id: str, attachment_id: str) -> bool:
        with self._lock:
            ev = self._cancel_events.pop(attachment_id, None)
            if ev is not None:
                ev.set()
            self._futures.pop(attachment_id, None)
            rec = self.context_store.remove(conversation_id, attachment_id)
        if rec is not None:
            self._delete_staged_file(rec)
            return True
        return False

    def list_attachments(self, conversation_id: str) -> list[AttachmentRecord]:
        return self.context_store.list_for_conversation(conversation_id)

    def clear_conversation(self, conversation_id: str) -> int:
        with self._lock:
            removed = self.context_store.clear_conversation(conversation_id)
            for rec in removed:
                ev = self._cancel_events.pop(rec.attachment_id, None)
                if ev is not None:
                    ev.set()
                self._futures.pop(rec.attachment_id, None)
                self._delete_staged_file(rec)
        conv_dir = self._staging_dir / conversation_id
        if conv_dir.exists():
            shutil.rmtree(conv_dir, ignore_errors=True)
        return len(removed)

    def build_context(self, conversation_id: str, provider: str) -> BuiltAttachmentPrompt:
        return self.context_store.build_prompt_context(conversation_id, provider)

    def shutdown(self) -> None:
        """Cancel pending jobs, shut down worker pool, and wipe temporary staging files."""
        self._closed = True
        with self._lock:
            for ev in self._cancel_events.values():
                ev.set()
            self._cancel_events.clear()
            self._futures.clear()
            self.context_store.clear_all()
        with self._lock:
            exec_pool = self._executor
            self._executor = None
        if exec_pool is not None:
            exec_pool.shutdown(wait=True, cancel_futures=True)
        if self._staging_dir.exists():
            shutil.rmtree(self._staging_dir, ignore_errors=True)
