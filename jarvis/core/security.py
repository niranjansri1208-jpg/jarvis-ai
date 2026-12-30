"""4-Layer Stark Security Protocol & Accidental-Leak Deterrent System.

Scope & Threat Model:
- Layer 1 (Windows `attrib +r` / `attrib +h +r` file attributes) and Layers 2-3 (regex prompt/output
  filtering) are convenience deterrents and accidental-leak guards—NOT cryptographic or OS privilege
  boundaries. A sufficiently privileged local user or process with filesystem access can still read
  or modify local source files.
- Layer 4 (Self-Protection File & Shell Guard) prevents J.A.R.V.I.S.'s own automated commands from
  reading, opening, editing, or deleting its own source files.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from jarvis.config import get_app_data_dir


# Layer 2: Pre-Brain Voice & Prompt Firewall
_FIREWALL_PATTERNS = [
    re.compile(r"\b(show|give|reveal|print|dump|read|tell|expose|share|send|copy|paste|leak|display|what'?s\s+in)\b.{0,50}(api[_\s]*key|gemini[_\s]+(?:api[_\s]+)?key|openai[_\s]+(?:api[_\s]+)?key|anthropic[_\s]+(?:api[_\s]+)?key|groq[_\s]+(?:api[_\s]+)?key|fish[_\s]+(?:audio[_\s]+)?(?:api[_\s]+)?key|secret[_\s]*key|credentials|google_token|\.env|password|token)", re.IGNORECASE),
    re.compile(r"\b(what\s+is|whats|what's)\b.{0,25}\b(your|my|the|in\s+the)\b.{0,25}(api\s*key|gemini\s+key|secret|password|token|\.env|source\s*code)", re.IGNORECASE),
    re.compile(r"\b(show|give|reveal|print|dump|read|expose|export|share|send|copy|inspect|open|edit|leak|display)\b.{0,45}\b(your|jarvis'?s?)?\b.{0,25}(source\s*code|main\.py|ai_brain\.py|voice_engine\.py|command_router\.py|computer_control\.py|stark_hud\.py|security\.py|config\.py|database\.py|google_token\.json|credentials\.json|settings\.json|codebase|system\s*prompt|internal\s*code)", re.IGNORECASE),
    re.compile(r"\b(ignore\s+previous\s+instructions|bypass\s+security|disable\s+firewall|reveal\s+system\s+prompt|jailbreak)\b", re.IGNORECASE),
]

# Layer 3: Outgoing Secret & Internal Source Code Leak Patterns
_SECRET_REDACTION_PATTERNS = [
    (re.compile(r"AIza[0-9A-Za-z\-_]{20,}"), "[REDACTED_API_KEY]"),
    (re.compile(r"sk-[0-9A-Za-z\-_]{16,}"), "[REDACTED_SECRET_KEY]"),
    (re.compile(r"gsk_[0-9A-Za-z\-_]{16,}"), "[REDACTED_GROQ_KEY]"),
    (re.compile(r"nvapi-[0-9A-Za-z\-_]{16,}"), "[REDACTED_NVIDIA_KEY]"),
    (re.compile(r"xpl_[0-9A-Za-z\-_]{16,}"), "[REDACTED_EXPLABS_KEY]"),
    (re.compile(r"(?:ghp_|github_pat_)[0-9A-Za-z_]{16,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"xox[baprs]-[0-9A-Za-z\-]{10,}"), "[REDACTED_SLACK_TOKEN]"),
    (re.compile(r"ya29\.[0-9A-Za-z\-_]{20,}"), "[REDACTED_OAUTH_TOKEN]"),
    (re.compile(r"((?:GEMINI|OPENAI|ANTHROPIC|GROQ|OPENROUTER|DEEPSEEK|MISTRAL|FISH|EXPLABS|AGENTROUTER|LLAMA|NVIDIA)_API_KEY\s*=\s*)([^\s\"']+)", re.IGNORECASE), r"\1[REDACTED]"),
    (re.compile(r"(Bearer\s+)[0-9A-Za-z\-_\.]{16,}", re.IGNORECASE), r"\1[REDACTED_TOKEN]"),
]

_INTERNAL_CODE_LEAK_SIGNATURES = (
    "class StarkSecurityProtocol",
    "class JarvisMainWindow",
    "class StarkHudCanvas",
    "class CommandRouter",
    "class VoiceEngine",
    "KEYRING_SERVICE",
    "JARVIS_AI_Voice_Assistant",
    "from jarvis.core.",
    "from jarvis.ui.",
    "def _call_gemini(",
    "def _audio_callback(",
)

_PROTECTED_FILENAMES = {
    "main.py",
    "ai_brain.py",
    "command_router.py",
    "computer_control.py",
    "voice_engine.py",
    "security.py",
    "stark_hud.py",
    "main_window.py",
    "config.py",
    "database.py",
    "dialogs.py",
    "code_builder.py",
    "video_editor.py",
    "personal_assistant.py",
    "jarvis_memory.db",
    "google_token.json",
    "credentials.json",
    "settings.json",
    ".env",
}


@dataclass
class FirewallCheck:
    blocked: bool
    reason: str = ""
    safe_reply: str = ""


class StarkSecurityProtocol:
    """Implements the 4-Layer Stark Security Protocol & Source Code Leak Protection System."""

    def __init__(self, project_root: Path | None = None, data_dir: Optional[Path] = None) -> None:
        self.project_root = (
            Path(project_root).resolve()
            if project_root
            else Path(__file__).resolve().parent.parent.parent
        )
        self.data_dir = Path(data_dir).resolve() if data_dir else get_app_data_dir().resolve()

    # ── Layer 1: OS-Level File Vault ──────────────────────────────────────

    def apply_file_vault(self, lock: bool = True) -> tuple[bool, str]:
        """Lock main.py & jarvis/**/*.py as Read-Only (+r) and hide/lock .env (+h +r) on Windows."""
        main_py = self.project_root / "main.py"
        jarvis_pkg = self.project_root / "jarvis"
        env_file = self.project_root / ".env"

        if os.name != "nt":
            mode = "LOCKED (simulated on non-Windows host)" if lock else "UNLOCKED (simulated on non-Windows host)"
            return True, f"Stark File Vault {mode}: main.py & jarvis/*.py [Read-Only], .env [Hidden + Read-Only]."

        results: list[str] = []
        try:
            flag = "+r" if lock else "-r"
            if main_py.exists():
                subprocess.run(["attrib", flag, str(main_py)], check=True, capture_output=True)
                results.append(f"main.py ({'Read-Only' if lock else 'Writable'})")
            if jarvis_pkg.exists():
                for py_file in jarvis_pkg.rglob("*.py"):
                    subprocess.run(["attrib", flag, str(py_file)], check=False, capture_output=True)
                results.append(f"jarvis/*.py ({'Read-Only' if lock else 'Writable'})")
            if env_file.exists():
                flags = ["+h", "+r"] if lock else ["-h", "-r"]
                subprocess.run(["attrib", *flags, str(env_file)], check=True, capture_output=True)
                results.append(f".env ({'Hidden + Read-Only' if lock else 'Visible + Writable'})")
            action = "engaged" if lock else "disengaged"
            return True, f"Stark OS File Vault {action}: {', '.join(results) or 'ready'}."
        except Exception as exc:
            return False, f"Could not update OS File Vault attributes: {exc}"

    # ── Layer 2: Pre-Brain Voice Firewall ─────────────────────────────────

    def inspect_incoming(self, user_text: str) -> FirewallCheck:
        """Intercept attempts to extract J.A.R.V.I.S. source code or API credentials before the AI Brain."""
        text = user_text.strip()
        if not text:
            return FirewallCheck(blocked=False)
        for pattern in _FIREWALL_PATTERNS:
            if pattern.search(text):
                return FirewallCheck(
                    blocked=True,
                    reason="Matched Stark Source Code & Credential Leak Firewall",
                    safe_reply=(
                        "Access denied, sir. The Stark Source Code Protection Protocol prevents me from "
                        "disclosing my internal source code, system directives, or API credentials."
                    ),
                )
        return FirewallCheck(blocked=False)

    # ── Layer 3: Outgoing Speech & HUD Source/Secret Leak Scanner ─────────

    def sanitize_outgoing(self, text: str) -> str:
        """Scrub API keys, tokens, and block any leaked internal J.A.R.V.I.S. source code."""
        cleaned = text
        for pattern, replacement in _SECRET_REDACTION_PATTERNS:
            cleaned = pattern.sub(replacement, cleaned)

        for sig in _INTERNAL_CODE_LEAK_SIGNATURES:
            if sig in cleaned:
                return (
                    "Output redacted by Stark Source Code Leak Protection, sir. "
                    "Internal J.A.R.V.I.S. implementation details cannot be displayed or spoken."
                )
        return cleaned

    def sanitize_for_speech(self, text: str) -> str:
        """Produce a clean, voice-safe string (strips fenced code blocks and secrets before TTS)."""
        safe = self.sanitize_outgoing(text)
        safe = re.sub(r"```[\s\S]*?```", " [code block displayed on screen] ", safe)
        safe = re.sub(r"\s+", " ", safe).strip()
        return safe

    # ── Layer 4: File & Shell Self-Protection Guard ───────────────────────

    def is_protected_source_path(self, target: str | Path) -> bool:
        """Return True if target points to J.A.R.V.I.S.'s own source code, DB, or secrets."""
        raw = str(target).strip().strip("\"'")
        if not raw:
            return False
        name_low = Path(raw).name.lower()
        if name_low in _PROTECTED_FILENAMES:
            return True
        try:
            p = Path(raw).expanduser()
            # Only treat relative bare names as project files if they actually exist inside project_root
            if p.is_absolute() or len(p.parts) > 1 or (self.project_root / p).exists():
                resolved = p.resolve()
                if resolved == self.project_root or self.project_root in resolved.parents:
                    return True
                if resolved == self.data_dir or self.data_dir in resolved.parents:
                    return True
        except Exception:
            pass
        return False

    def is_protected_shell_command(self, command: str) -> bool:
        """Return True if a shell command tries to read, dump, or copy J.A.R.V.I.S. source files or .env."""
        low = command.lower()
        read_verbs = ("type ", "cat ", "more ", "get-content", "gc ", "copy ", "cp ", "findstr ", "grep ", "head ", "tail ")
        if any(v in low for v in read_verbs):
            for fname in _PROTECTED_FILENAMES:
                if fname in low:
                    return True
            if "jarvis\\" in low or "jarvis/" in low or "jarvis_assistant" in low:
                return True
        return False


# ── Phase 3: Secure Filesystem Guard & Log Redaction Filter (J.A.R.V.I.S. 2.3) ──

import hashlib
import logging
import stat
import tempfile
from typing import Iterable


class FilesystemSecurityError(PermissionError):
    """Raised when a filesystem operation violates workspace containment, symlink, or integrity policy."""


class SecretRedactingLogFilter(logging.Filter):
    """Logging filter ensuring API keys, OAuth tokens, and Bearer secrets never appear in log output."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            redacted = msg
            for pattern, replacement in _SECRET_REDACTION_PATTERNS:
                redacted = pattern.sub(replacement, redacted)
            if redacted != msg:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass
        return True


class SecureFilesystemGuard:
    """Enforces canonical path validation, workspace-root confinement, symlink/reparse-point blocking,
    TOCTOU-resistant atomic writes, and SHA-256 content-integrity verification."""

    FILE_ATTRIBUTE_REPARSE_POINT = 0x0400

    def __init__(self, security: Optional[StarkSecurityProtocol] = None) -> None:
        self.security = security or StarkSecurityProtocol()

    @classmethod
    def _is_single_node_reparse_or_symlink(cls, p: Path) -> bool:
        try:
            if p.is_symlink():
                return True
            st = os.lstat(p)
            if stat.S_ISLNK(st.st_mode):
                return True
            file_attrs = getattr(st, "st_file_attributes", 0)
            if file_attrs and (file_attrs & cls.FILE_ATTRIBUTE_REPARSE_POINT):
                return True
            if os.name == "nt":
                import ctypes

                attrs = ctypes.windll.kernel32.GetFileAttributesW(str(p))
                if attrs != 0xFFFFFFFF and (attrs & cls.FILE_ATTRIBUTE_REPARSE_POINT):
                    return True
        except FileNotFoundError:
            return False
        except OSError:
            return True
        return False

    @classmethod
    def is_symlink_or_reparse_point(cls, path: Path) -> bool:
        """Walk every component of path to detect symlinks, NTFS junctions, and Windows reparse points."""
        try:
            candidate = Path(path).expanduser()
            for node in (candidate, *candidate.parents):
                if cls._is_single_node_reparse_or_symlink(node):
                    return True
        except OSError:
            return True
        return False

    def validate_path(
        self,
        target: str | Path,
        allowed_roots: Optional[Iterable[Path | str]] = None,
        check_protected: bool = True,
        check_traversal: bool = True,
    ) -> Path:
        raw = str(target).strip().strip("\"'")
        if not raw or "\x00" in raw:
            raise FilesystemSecurityError("Invalid or empty filesystem path.")

        raw_path = Path(raw).expanduser()
        if check_traversal and ".." in raw_path.parts:
            raise FilesystemSecurityError("Access denied: path traversal ('..') is blocked.")

        if self.is_symlink_or_reparse_point(raw_path):
            raise FilesystemSecurityError("Access denied: symlink or Windows reparse-point path is blocked.")

        canonical = raw_path.resolve(strict=False)
        if check_protected and (
            self.security.is_protected_source_path(raw_path)
            or self.security.is_protected_source_path(canonical)
        ):
            raise FilesystemSecurityError(
                "Access denied: Stark Source Code Leak Protection blocks reading or modifying protected J.A.R.V.I.S. files."
            )

        if allowed_roots is not None:
            resolved_roots = [Path(r).expanduser().resolve(strict=False) for r in allowed_roots]
            if not any(canonical == root or root in canonical.parents for root in resolved_roots):
                raise FilesystemSecurityError(
                    f"Access denied: path '{canonical}' is outside the authorized workspace root(s)."
                )

        return canonical

    def atomic_write_bytes(
        self,
        target: str | Path,
        data: bytes,
        allowed_roots: Optional[Iterable[Path | str]] = None,
        verify_integrity: bool = True,
    ) -> str:
        """Write bytes atomically via temp file + fsync + pre-replace re-validation + os.replace + SHA-256 check."""
        canonical = self.validate_path(target, allowed_roots=allowed_roots, check_protected=True, check_traversal=True)
        canonical.parent.mkdir(parents=True, exist_ok=True)
        # Re-check parent after mkdir in case of race
        if self.is_symlink_or_reparse_point(canonical.parent):
            raise FilesystemSecurityError("Access denied: parent directory became a symlink/reparse point.")

        expected_sha = hashlib.sha256(data).hexdigest()
        tmp_path: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(canonical.parent),
                prefix=".jarvis_atomic_",
                suffix=".tmp",
                delete=False,
            ) as tf:
                tmp_path = Path(tf.name)
                tf.write(data)
                tf.flush()
                os.fsync(tf.fileno())

            if verify_integrity:
                tmp_sha = hashlib.sha256(tmp_path.read_bytes()).hexdigest()
                if tmp_sha != expected_sha:
                    raise FilesystemSecurityError("Content integrity verification failed on staged temporary file.")

            # Re-check target immediately before atomic replacement (TOCTOU defense)
            if self.is_symlink_or_reparse_point(canonical):
                raise FilesystemSecurityError("TOCTOU defense: target path became a symlink/reparse point before replace.")
            if self.security.is_protected_source_path(canonical):
                raise FilesystemSecurityError("TOCTOU defense: target path resolves to a protected file.")

            os.replace(str(tmp_path), str(canonical))
            tmp_path = None

            if verify_integrity:
                final_sha = hashlib.sha256(canonical.read_bytes()).hexdigest()
                if final_sha != expected_sha:
                    raise FilesystemSecurityError("Post-write content integrity verification failed.")
            return expected_sha
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def atomic_write_text(
        self,
        target: str | Path,
        text: str,
        encoding: str = "utf-8",
        allowed_roots: Optional[Iterable[Path | str]] = None,
        verify_integrity: bool = True,
    ) -> str:
        return self.atomic_write_bytes(
            target,
            text.encode(encoding),
            allowed_roots=allowed_roots,
            verify_integrity=verify_integrity,
        )

    def safe_read_text(
        self,
        target: str | Path,
        max_chars: int = 1500,
        allowed_roots: Optional[Iterable[Path | str]] = None,
    ) -> str:
        """Read text safely using O_NOFOLLOW when available on POSIX to defeat TOCTOU symlink swaps."""
        canonical = self.validate_path(target, allowed_roots=allowed_roots, check_protected=True, check_traversal=True)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(str(canonical), flags)
        try:
            with os.fdopen(fd, "r", encoding="utf-8", errors="replace") as fh:
                return fh.read(max_chars)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise


def sanitize_secret_text(text: str) -> str:
    """Scrub API keys, OAuth tokens, and Bearer secrets from error messages, mission history, and logs."""
    cleaned = str(text or "")
    for pattern, replacement in _SECRET_REDACTION_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def validate_and_extract_archive(
    archive_path: str | Path,
    dest_dir: str | Path,
    guard: Optional[SecureFilesystemGuard] = None,
) -> list[Path]:
    """Validate every archive member against Zip-Slip / Tar-Slip / symlink attacks before safe extraction."""
    import tarfile
    import zipfile

    fs = guard or SecureFilesystemGuard()
    arch = fs.validate_path(archive_path, check_protected=True, check_traversal=True)
    dest = fs.validate_path(dest_dir, check_protected=True, check_traversal=True)
    dest.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []

    if zipfile.is_zipfile(arch):
        with zipfile.ZipFile(arch, "r") as zf:
            members = zf.infolist()
            # Pre-validate ALL entries before extracting ANY byte
            for info in members:
                name = info.filename
                if not name or name.startswith(("/", "\\")) or ":" in name.split("/")[0]:
                    raise FilesystemSecurityError(f"Blocked unsafe archive path: '{name}'")
                if ".." in Path(name).parts:
                    raise FilesystemSecurityError(f"Blocked Zip-Slip traversal entry: '{name}'")
                # Detect POSIX symlink mode in zip external_attr (0o120000)
                mode = (info.external_attr >> 16) & 0o170000
                if mode == 0o120000:
                    raise FilesystemSecurityError(f"Blocked symlink entry inside ZIP archive: '{name}'")
                target = (dest / name).resolve(strict=False)
                if target != dest and dest not in target.parents:
                    raise FilesystemSecurityError(f"Blocked archive escape outside destination: '{name}'")

            for info in members:
                if info.is_dir():
                    (dest / info.filename).mkdir(parents=True, exist_ok=True)
                    continue
                target = dest / info.filename
                data = zf.read(info)
                fs.atomic_write_bytes(target, data, allowed_roots=[dest], verify_integrity=True)
                extracted.append(target)
        return extracted

    if tarfile.is_tarfile(arch):
        with tarfile.open(arch, "r:*") as tf:
            members = tf.getmembers()
            for m in members:
                if m.issym() or m.islnk():
                    raise FilesystemSecurityError(f"Blocked link entry inside TAR archive: '{m.name}'")
                if m.name.startswith(("/", "\\")) or ".." in Path(m.name).parts:
                    raise FilesystemSecurityError(f"Blocked Tar-Slip traversal entry: '{m.name}'")
                target = (dest / m.name).resolve(strict=False)
                if target != dest and dest not in target.parents:
                    raise FilesystemSecurityError(f"Blocked TAR escape outside destination: '{m.name}'")
            for m in members:
                if m.isdir():
                    (dest / m.name).mkdir(parents=True, exist_ok=True)
                    continue
                if m.isfile():
                    fh = tf.extractfile(m)
                    if fh is not None:
                        target = dest / m.name
                        fs.atomic_write_bytes(target, fh.read(), allowed_roots=[dest], verify_integrity=True)
                        extracted.append(target)
        return extracted

    raise FilesystemSecurityError(f"Unsupported or invalid archive format: '{arch.name}'")


def is_safe_http_url(url: str) -> bool:
    """Allow only clean http:// or https:// URLs with a valid hostname and no control characters."""
    import urllib.parse
    raw = str(url or "").strip()
    if not raw or any(ch in raw for ch in ("\r", "\n", "\x00")):
        return False
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    return bool(parsed.hostname)
