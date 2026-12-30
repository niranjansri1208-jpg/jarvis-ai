"""Modular document and programming source processor for J.A.R.V.I.S. 2.5.8.

Supports:
- Documents: PDF, DOCX, TXT, Markdown (.md/.markdown), RTF
- Programming source: PY, JS, TS, HTML, CSS, JSON, XML, SQL (read-only text extraction; NEVER executed)
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

ProgressCallback = Callable[[int], None]

CODE_LANG_MAP = {
    ".py": "python",
    ".js": "javascript",
    ".ts": "typescript",
    ".html": "html",
    ".css": "css",
    ".json": "json",
    ".xml": "xml",
    ".sql": "sql",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
}


class DocumentProcessingError(RuntimeError):
    """Raised when document extraction fails or is cancelled."""


@dataclass
class ExtractedDocument:
    text: str
    truncated: bool = False
    page_count: Optional[int] = None
    line_count: Optional[int] = None
    metadata: dict[str, str] = field(default_factory=dict)


def _check_cancelled(cancel_event: Optional[threading.Event]) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise DocumentProcessingError("Attachment processing cancelled by user.")


def _decode_text_bytes(raw: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "utf-16", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _strip_rtf(raw_text: str) -> str:
    """Safely extract readable plain text from RTF without executing any external tool."""
    # Remove skipped destination groups (fonttbl, colortbl, stylesheet, pict, info, object)
    skip_destinations = {"fonttbl", "colortbl", "stylesheet", "pict", "object", "info", "header", "footer"}
    out: list[str] = []
    stack: list[tuple[int, bool]] = []
    ignorable = False
    ucskip = 1
    curskip = 0
    i = 0
    n = len(raw_text)

    pattern = re.compile(r"\\([a-z]{1,32})(-?\d{1,10})?[ ]?|\\'([0-9a-fA-F]{2})|\\([^a-z])|([{}])|[\r\n]+|(.)", re.DOTALL)
    for match in pattern.finditer(raw_text):
        word, _arg, hex_byte, special, brace, char = match.groups()
        if brace:
            curskip = 0
            if brace == "{":
                stack.append((ucskip, ignorable))
            elif brace == "}" and stack:
                ucskip, ignorable = stack.pop()
        elif special:
            curskip = 0
            if special == "~":
                if not ignorable:
                    out.append(" ")
            elif special in "{}\\":
                if not ignorable:
                    out.append(special)
            elif special == "*":
                ignorable = True
        elif word:
            curskip = 0
            if word in skip_destinations:
                ignorable = True
            elif ignorable:
                pass
            elif word in ("par", "line"):
                out.append("\n")
            elif word == "tab":
                out.append("\t")
            elif word == "uc" and _arg:
                ucskip = max(0, int(_arg))
            elif word == "u" and _arg:
                c = int(_arg)
                if c < 0:
                    c += 0x10000
                out.append(chr(c))
                curskip = ucskip
        elif hex_byte:
            if curskip > 0:
                curskip -= 1
            elif not ignorable:
                out.append(bytes([int(hex_byte, 16)]).decode("cp1252", errors="replace"))
        elif char:
            if curskip > 0:
                curskip -= 1
            elif not ignorable:
                out.append(char)
        i += 1
        if i > 2_000_000:
            break

    cleaned = "".join(out)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


class DocumentProcessor:
    """Extracts readable text and metadata from documents and source code files."""

    def __init__(self, max_chars: int = 120_000, max_pdf_pages: int = 200) -> None:
        self.max_chars = max_chars
        self.max_pdf_pages = max_pdf_pages

    def process(
        self,
        path: Path,
        extension: str,
        cancel_event: Optional[threading.Event] = None,
        progress_cb: Optional[ProgressCallback] = None,
    ) -> ExtractedDocument:
        ext = extension.lower()
        _check_cancelled(cancel_event)
        if progress_cb:
            progress_cb(15)

        if ext == ".pdf":
            return self._extract_pdf(path, cancel_event, progress_cb)
        if ext == ".docx":
            return self._extract_docx(path, cancel_event, progress_cb)
        if ext == ".rtf":
            return self._extract_rtf(path, cancel_event, progress_cb)
        return self._extract_plain_or_code(path, ext, cancel_event, progress_cb)

    def _truncate(self, text: str) -> tuple[str, bool]:
        if len(text) > self.max_chars:
            return text[: self.max_chars] + "\n\n[... content truncated due to resource limit ...]", True
        return text, False

    def _extract_pdf(
        self,
        path: Path,
        cancel_event: Optional[threading.Event],
        progress_cb: Optional[ProgressCallback],
    ) -> ExtractedDocument:
        PdfReader = None
        try:
            from pypdf import PdfReader as _Reader  # type: ignore
            PdfReader = _Reader
        except ImportError:
            try:
                from PyPDF2 import PdfReader as _Reader  # type: ignore
                PdfReader = _Reader
            except ImportError as exc:
                raise DocumentProcessingError(
                    "PDF extraction requires 'pypdf' (`pip install pypdf`)."
                ) from exc

        try:
            reader = PdfReader(str(path))
            if getattr(reader, "is_encrypted", False):
                raise DocumentProcessingError("PDF is password-protected/encrypted and cannot be read automatically.")
            total_pages = len(reader.pages)
            pages_to_read = min(total_pages, self.max_pdf_pages)
            parts: list[str] = []
            char_budget = 0
            truncated = total_pages > self.max_pdf_pages

            for idx in range(pages_to_read):
                _check_cancelled(cancel_event)
                page_text = (reader.pages[idx].extract_text() or "").strip()
                if page_text:
                    chunk = f"--- Page {idx + 1} ---\n{page_text}"
                    parts.append(chunk)
                    char_budget += len(chunk)
                if progress_cb and pages_to_read > 0:
                    progress_cb(min(95, 20 + int((idx + 1) / pages_to_read * 75)))
                if char_budget >= self.max_chars:
                    truncated = True
                    break

            joined, trunc2 = self._truncate("\n\n".join(parts).strip())
            if not joined:
                joined = "[No selectable text found in PDF (it may be a scanned image PDF).]"
            if progress_cb:
                progress_cb(100)
            return ExtractedDocument(
                text=joined,
                truncated=truncated or trunc2,
                page_count=total_pages,
                metadata={"pages": str(total_pages), "format": "PDF"},
            )
        except DocumentProcessingError:
            raise
        except Exception as exc:
            raise DocumentProcessingError(f"Failed to read PDF '{path.name}': {exc}") from exc

    def _extract_docx(
        self,
        path: Path,
        cancel_event: Optional[threading.Event],
        progress_cb: Optional[ProgressCallback],
    ) -> ExtractedDocument:
        try:
            from docx import Document  # type: ignore
        except ImportError as exc:
            raise DocumentProcessingError("DOCX extraction requires 'python-docx' (`pip install python-docx`).") from exc

        try:
            doc = Document(str(path))
            blocks: list[str] = []
            for p in doc.paragraphs:
                _check_cancelled(cancel_event)
                t = p.text.strip()
                if t:
                    blocks.append(t)
            if progress_cb:
                progress_cb(60)
            for t_idx, table in enumerate(doc.tables, start=1):
                _check_cancelled(cancel_event)
                rows_txt: list[str] = []
                for row in table.rows[:100]:
                    cells = [c.text.strip().replace("\n", " ") for c in row.cells]
                    if any(cells):
                        rows_txt.append(" | ".join(cells))
                if rows_txt:
                    blocks.append(f"[Table {t_idx}]\n" + "\n".join(rows_txt))
            joined, truncated = self._truncate("\n\n".join(blocks).strip())
            if not joined:
                joined = "[Document contains no readable text.]"
            if progress_cb:
                progress_cb(100)
            return ExtractedDocument(
                text=joined,
                truncated=truncated,
                metadata={"paragraphs": str(len(doc.paragraphs)), "tables": str(len(doc.tables)), "format": "DOCX"},
            )
        except DocumentProcessingError:
            raise
        except Exception as exc:
            raise DocumentProcessingError(f"Failed to read DOCX '{path.name}': {exc}") from exc

    def _extract_rtf(
        self,
        path: Path,
        cancel_event: Optional[threading.Event],
        progress_cb: Optional[ProgressCallback],
    ) -> ExtractedDocument:
        try:
            raw_text = _decode_text_bytes(path.read_bytes())
            _check_cancelled(cancel_event)
            if progress_cb:
                progress_cb(55)
            plain = _strip_rtf(raw_text)
            text, truncated = self._truncate(plain)
            if progress_cb:
                progress_cb(100)
            return ExtractedDocument(
                text=text or "[RTF document contains no readable text.]",
                truncated=truncated,
                metadata={"format": "RTF"},
            )
        except DocumentProcessingError:
            raise
        except Exception as exc:
            raise DocumentProcessingError(f"Failed to read RTF '{path.name}': {exc}") from exc

    def _extract_plain_or_code(
        self,
        path: Path,
        ext: str,
        cancel_event: Optional[threading.Event],
        progress_cb: Optional[ProgressCallback],
    ) -> ExtractedDocument:
        try:
            raw = path.read_bytes()
            _check_cancelled(cancel_event)
            decoded = _decode_text_bytes(raw)
            line_count = decoded.count("\n") + (1 if decoded else 0)
            text, truncated = self._truncate(decoded)
            if progress_cb:
                progress_cb(100)
            lang = CODE_LANG_MAP.get(ext, ext.lstrip("."))
            return ExtractedDocument(
                text=text,
                truncated=truncated,
                line_count=line_count,
                metadata={"language": lang, "lines": str(line_count), "format": ext.lstrip(".").upper()},
            )
        except DocumentProcessingError:
            raise
        except Exception as exc:
            raise DocumentProcessingError(f"Failed to read text/code file '{path.name}': {exc}") from exc
