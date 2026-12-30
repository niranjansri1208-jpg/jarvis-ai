"""Security-first validation for uploaded file attachments.

Enforces:
- Strict extension allowlist (documents, spreadsheets, images, programming source).
- Dynamic dependency check for legacy .xls (only advertised/accepted if xlrd is installed).
- Safe filename sanitization (strips traversal, control chars, null bytes, Windows reserved names).
- Symlink / NTFS reparse point rejection via SecureFilesystemGuard.
- Configurable file-size and empty-file checks.
- Magic-byte / file-signature verification and MIME type consistency.
- ZIP / decompression bomb protection for .docx and .xlsx containers (uncompressed size, ratio, entry count, Zip-Slip).
- Macro stream detection notice (macros are NEVER executed).
"""

from __future__ import annotations

import mimetypes
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from jarvis.core.security import SecureFilesystemGuard

WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

DOCUMENT_EXTENSIONS = frozenset({".pdf", ".docx", ".txt", ".md", ".markdown", ".rtf"})
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
CODE_EXTENSIONS = frozenset({".py", ".js", ".ts", ".html", ".css", ".json", ".xml", ".sql"})
SPREADSHEET_BASE_EXTENSIONS = frozenset({".xlsx", ".csv"})

EXTENSION_MIME_MAP: dict[str, set[str]] = {
    ".pdf": {"application/pdf"},
    ".docx": {"application/vnd.openxmlformats-officedocument.wordprocessingml.document", "application/zip"},
    ".txt": {"text/plain"},
    ".md": {"text/markdown", "text/plain"},
    ".markdown": {"text/markdown", "text/plain"},
    ".rtf": {"application/rtf", "text/rtf"},
    ".xlsx": {"application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "application/zip"},
    ".xls": {"application/vnd.ms-excel", "application/octet-stream"},
    ".csv": {"text/csv", "text/plain", "application/vnd.ms-excel"},
    ".png": {"image/png"},
    ".jpg": {"image/jpeg"},
    ".jpeg": {"image/jpeg"},
    ".webp": {"image/webp"},
    ".py": {"text/x-python", "text/plain", "application/x-python-code"},
    ".js": {"text/javascript", "application/javascript", "text/plain"},
    ".ts": {"text/typescript", "application/typescript", "text/plain", "video/mp2t"},
    ".html": {"text/html", "text/plain"},
    ".css": {"text/css", "text/plain"},
    ".json": {"application/json", "text/plain"},
    ".xml": {"application/xml", "text/xml", "text/plain"},
    ".sql": {"application/sql", "text/x-sql", "text/plain"},
}


def is_xls_supported() -> bool:
    """Return True only when xlrd is actually installed in the Python environment."""
    try:
        import xlrd  # type: ignore  # noqa: F401
        return True
    except ImportError:
        return False


def get_supported_formats() -> dict[str, list[str]]:
    """Return exact currently supported file extensions grouped by category."""
    sheets = [".xlsx", ".csv"]
    if is_xls_supported():
        sheets.insert(1, ".xls")
    return {
        "documents": sorted(DOCUMENT_EXTENSIONS),
        "spreadsheets": sheets,
        "images": sorted(IMAGE_EXTENSIONS),
        "programming": sorted(CODE_EXTENSIONS),
    }


def sanitize_attachment_filename(raw_name: str, max_len: int = 120) -> str:
    """Produce a safe, basename-only filename stripped of traversal, control chars, and reserved names."""
    if not raw_name or not isinstance(raw_name, str):
        return "attachment.bin"
    # Reject path separators by taking only the final segment across both POSIX and Windows separators
    cleaned = raw_name.replace("\x00", "").strip()
    cleaned = re.split(r"[/\\]+", cleaned)[-1]
    cleaned = re.sub(r"[\x00-\x1f\x7f<>:\"|?*]+", "_", cleaned)
    cleaned = cleaned.replace("..", "_").strip(" .")
    if not cleaned:
        return "attachment.bin"

    p = Path(cleaned)
    stem = p.stem.strip(" .") or "attachment"
    suffix = p.suffix.lower()
    if stem.upper() in WINDOWS_RESERVED_NAMES:
        stem = f"file_{stem}"
    max_stem = max(8, max_len - len(suffix))
    stem = stem[:max_stem]
    return f"{stem}{suffix}"


class AttachmentValidationError(ValueError):
    """Raised when an uploaded file fails security, format, or size validation."""


@dataclass(frozen=True)
class AttachmentLimits:
    max_file_bytes: int = 25 * 1024 * 1024  # 25 MB per file
    max_attachments_per_conversation: int = 10
    max_zip_uncompressed_bytes: int = 60 * 1024 * 1024  # 60 MB decompression cap
    max_zip_compression_ratio: float = 100.0
    max_zip_entries: int = 2000
    max_extracted_chars: int = 120_000


@dataclass(frozen=True)
class ValidatedFile:
    source_path: Path
    safe_name: str
    extension: str
    category: str  # "document", "spreadsheet", "image", "code"
    mime_type: str
    size_bytes: int
    contains_macros: bool = False


class FileValidator:
    """Validates candidate attachment files before any staging or content extraction."""

    def __init__(self, limits: Optional[AttachmentLimits] = None) -> None:
        self.limits = limits or AttachmentLimits()

    @staticmethod
    def _classify_extension(ext: str) -> Optional[str]:
        if ext in DOCUMENT_EXTENSIONS:
            return "document"
        if ext in SPREADSHEET_BASE_EXTENSIONS or (ext == ".xls" and is_xls_supported()):
            return "spreadsheet"
        if ext in IMAGE_EXTENSIONS:
            return "image"
        if ext in CODE_EXTENSIONS:
            return "code"
        return None

    def _validate_zip_container(self, path: Path, ext: str) -> bool:
        """Validate Office Open XML (.docx/.xlsx) ZIP structure against zip bombs, Zip-Slip, and detect macros."""
        contains_macros = False
        try:
            with zipfile.ZipFile(path, "r") as zf:
                infos = zf.infolist()
                if len(infos) == 0:
                    raise AttachmentValidationError(f"Corrupted {ext} file: empty archive.")
                if len(infos) > self.limits.max_zip_entries:
                    raise AttachmentValidationError(
                        f"Rejected {ext} file: archive contains too many entries ({len(infos)} > {self.limits.max_zip_entries})."
                    )
                total_uncompressed = 0
                total_compressed = 0
                names: set[str] = set()
                for info in infos:
                    member = info.filename
                    if member.startswith(("/", "\\")) or ".." in Path(member).parts:
                        raise AttachmentValidationError(f"Rejected {ext} file: unsafe archive member path '{member}'.")
                    names.add(member.lower())
                    if "vbaproject.bin" in member.lower():
                        contains_macros = True
                    total_uncompressed += max(0, int(info.file_size))
                    total_compressed += max(1, int(info.compress_size))
                    if total_uncompressed > self.limits.max_zip_uncompressed_bytes:
                        raise AttachmentValidationError(
                            f"Rejected {ext} file: uncompressed size exceeds security limit "
                            f"({self.limits.max_zip_uncompressed_bytes // (1024 * 1024)} MB)."
                        )
                ratio = total_uncompressed / max(1, total_compressed)
                if ratio > self.limits.max_zip_compression_ratio and total_uncompressed > (2 * 1024 * 1024):
                    raise AttachmentValidationError(
                        f"Rejected {ext} file: suspicious compression ratio ({ratio:.1f}:1, potential decompression bomb)."
                    )
                if ext == ".docx" and "word/document.xml" not in names:
                    raise AttachmentValidationError("Invalid .docx file: missing word/document.xml structure.")
                if ext == ".xlsx" and "xl/workbook.xml" not in names:
                    raise AttachmentValidationError("Invalid .xlsx file: missing xl/workbook.xml structure.")
        except zipfile.BadZipFile as exc:
            raise AttachmentValidationError(f"Corrupted {ext} file: invalid ZIP signature ({exc}).") from exc
        return contains_macros

    def _verify_signature(self, path: Path, ext: str) -> bool:
        """Verify file magic bytes match the declared extension. Returns True if macro stream detected."""
        with open(path, "rb") as fh:
            head = fh.read(4096)

        if ext == ".pdf":
            if not head.lstrip().startswith(b"%PDF-"):
                raise AttachmentValidationError("Invalid PDF signature: file does not start with %PDF-.")
            return False

        if ext in (".docx", ".xlsx"):
            if not head.startswith((b"PK\x03\x04", b"PK\x05\x06")):
                raise AttachmentValidationError(f"Invalid {ext} signature: expected Office Open XML (ZIP) header.")
            return self._validate_zip_container(path, ext)

        if ext == ".xls":
            if not head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
                raise AttachmentValidationError("Invalid .xls signature: expected OLE2 compound document header.")
            return False

        if ext == ".png":
            if not head.startswith(b"\x89PNG\r\n\x1a\n"):
                raise AttachmentValidationError("Invalid PNG signature.")
            return False

        if ext in (".jpg", ".jpeg"):
            if not head.startswith(b"\xff\xd8\xff"):
                raise AttachmentValidationError("Invalid JPEG signature.")
            return False

        if ext == ".webp":
            if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WEBP":
                raise AttachmentValidationError("Invalid WEBP signature.")
            return False

        if ext == ".rtf":
            if not head.lstrip().startswith(b"{\\rtf"):
                raise AttachmentValidationError("Invalid RTF signature: file does not start with {\\rtf.")
            return False

        # Text / CSV / Markdown / Programming source files: reject binary NUL bytes
        if b"\x00" in head and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise AttachmentValidationError(f"Binary content detected in text/code file ({ext}).")
        return False

    def validate(self, file_path: Path | str, declared_mime: Optional[str] = None) -> ValidatedFile:
        """Validate path safety, extension, size, MIME type, and file signature."""
        raw_str = str(file_path or "").strip()
        if not raw_str or "\x00" in raw_str:
            raise AttachmentValidationError("Invalid or empty file path.")

        p = Path(raw_str)
        if ".." in p.parts:
            raise AttachmentValidationError("Path traversal ('..') is blocked for file attachments.")
        if not p.exists():
            raise AttachmentValidationError(f"File not found: {p.name}")
        if p.is_dir():
            raise AttachmentValidationError(f"Directories cannot be attached: {p.name}")
        if SecureFilesystemGuard.is_symlink_or_reparse_point(p):
            raise AttachmentValidationError(f"Symlinks and NTFS reparse points are blocked: {p.name}")

        ext = p.suffix.lower()
        if ext == ".xls" and not is_xls_supported():
            raise AttachmentValidationError("Legacy .xls format requires optional 'xlrd' package (convert to .xlsx or install xlrd).")
        category = self._classify_extension(ext)
        if category is None:
            raise AttachmentValidationError(f"Unsupported file format '{ext or '(no extension)'}'.")

        size = p.stat().st_size
        if size <= 0:
            raise AttachmentValidationError(f"File '{p.name}' is empty (0 bytes).")
        if size > self.limits.max_file_bytes:
            limit_mb = self.limits.max_file_bytes / (1024 * 1024)
            actual_mb = size / (1024 * 1024)
            raise AttachmentValidationError(
                f"File '{p.name}' ({actual_mb:.1f} MB) exceeds the {limit_mb:.0f} MB attachment limit."
            )

        guessed_mime, _ = mimetypes.guess_type(str(p))
        effective_mime = (declared_mime or guessed_mime or "application/octet-stream").lower().strip()
        allowed_mimes = EXTENSION_MIME_MAP.get(ext, set())
        if declared_mime and allowed_mimes and effective_mime not in allowed_mimes:
            raise AttachmentValidationError(
                f"MIME type mismatch for '{p.name}': got '{effective_mime}', expected one of {sorted(allowed_mimes)}."
            )
        if effective_mime == "application/octet-stream" and allowed_mimes:
            effective_mime = sorted(allowed_mimes)[0]

        contains_macros = self._verify_signature(p, ext)
        safe_name = sanitize_attachment_filename(p.name)

        return ValidatedFile(
            source_path=p.resolve(),
            safe_name=safe_name,
            extension=ext,
            category=category,
            mime_type=effective_mime,
            size_bytes=size,
            contains_macros=contains_macros,
        )
