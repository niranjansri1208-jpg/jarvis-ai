"""Computer control, universal Windows 10/11 app launcher, Desktop/Documents/Downloads file discovery, telemetry, and permission-gated operations."""

from __future__ import annotations

import json
import os
import re
import platform
import shlex
import shutil
from contextlib import closing
import sqlite3
from datetime import datetime
import subprocess
import urllib.parse
import webbrowser
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from jarvis.core.security import FilesystemSecurityError, SecureFilesystemGuard, StarkSecurityProtocol, is_safe_http_url

try:
    import psutil  # type: ignore
except ImportError:
    psutil = None  # type: ignore


@dataclass
class ActionResult:
    """Structured result of a computer control operation."""

    ok: bool
    message: str
    requires_confirmation: bool = False
    pending_action: Optional[dict[str, Any]] = None


# Fast-path aliases for common Windows 10/11 apps (universal Start Menu + Store search handles everything else)
APP_REGISTRY: dict[str, list[str]] = {
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "paint": ["mspaint.exe"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "task manager": ["taskmgr.exe"],
    "command prompt": ["cmd.exe"],
    "cmd": ["cmd.exe"],
    "powershell": ["powershell.exe"],
    "terminal": ["wt.exe", "powershell.exe"],
    "chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        "chrome",
    ],
    "google chrome": [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe",
        "chrome",
    ],
    "edge": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "msedge",
    ],
    "microsoft edge": [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "msedge",
    ],
    "vs code": [
        r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",
        r"C:\Program Files\Microsoft VS Code\Code.exe",
        "code.cmd",
        "code",
    ],
    "vscode": [
        r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",
        r"C:\Program Files\Microsoft VS Code\Code.exe",
        "code.cmd",
        "code",
    ],
    "visual studio code": [
        r"%LOCALAPPDATA%\Programs\Microsoft VS Code\Code.exe",
        r"C:\Program Files\Microsoft VS Code\Code.exe",
        "code.cmd",
        "code",
    ],
    "spotify": [r"%APPDATA%\Spotify\Spotify.exe", "spotify"],
    "capcut": [r"%LOCALAPPDATA%\CapCut\Apps\CapCut.exe", "CapCut.exe"],
    "premiere": ["Adobe Premiere Pro.exe"],
    "premiere pro": ["Adobe Premiere Pro.exe"],
    "photoshop": ["Photoshop.exe"],
    "word": ["winword"],
    "excel": ["excel"],
    "powerpoint": ["powerpnt"],
    "ppt": ["powerpnt"],
    "arduino": [r"%LOCALAPPDATA%\Programs\Arduino IDE\Arduino IDE.exe", "Arduino IDE.exe"],
    "arduino ide": [r"%LOCALAPPDATA%\Programs\Arduino IDE\Arduino IDE.exe", "Arduino IDE.exe"],
    "discord": [r"%LOCALAPPDATA%\Discord\Update.exe", "discord"],
    "telegram": [r"%APPDATA%\Telegram Desktop\Telegram.exe", "Telegram.exe"],
    "whatsapp": ["whatsapp:"],
    "zoom": [r"%APPDATA%\Zoom\bin\Zoom.exe", "Zoom.exe"],
    "teams": ["ms-teams:", "Teams.exe"],
    "microsoft teams": ["ms-teams:", "Teams.exe"],
    "slack": [r"%LOCALAPPDATA%\slack\slack.exe", "slack"],
    "obs": [r"C:\Program Files\obs-studio\bin\64bit\obs64.exe", "obs64"],
    "obs studio": [r"C:\Program Files\obs-studio\bin\64bit\obs64.exe", "obs64"],
    "vlc": [r"C:\Program Files\VideoLAN\VLC\vlc.exe", "vlc"],
    "brave": [r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe", "brave"],
    "firefox": [r"C:\Program Files\Mozilla Firefox\firefox.exe", "firefox"],
    "notion": [r"%LOCALAPPDATA%\Programs\Notion\Notion.exe", "Notion.exe"],
    "figma": [r"%LOCALAPPDATA%\Figma\Figma.exe", "Figma.exe"],
    "blender": [r"C:\Program Files\Blender Foundation\Blender 4.2\blender.exe", "blender"],
    "steam": [r"C:\Program Files (x86)\Steam\steam.exe", "steam"],
    "outlook": ["outlook"],
    "onenote": ["onenote"],
    "snipping tool": ["snippingtool.exe"],
    "control panel": ["control.exe"],
    "device manager": ["devmgmt.msc"],
    "store": ["ms-windows-store:"],
    "microsoft store": ["ms-windows-store:"],
    "settings": ["ms-settings:"],
}

APP_SEARCH_ALIASES: dict[str, str] = {
    "vs code": "visual studio code",
    "vscode": "visual studio code",
    "chrome": "google chrome",
    "edge": "microsoft edge",
    "ppt": "powerpoint",
    "premiere": "adobe premiere pro",
    "premiere pro": "adobe premiere pro",
}

WEBSITE_SHORTCUTS: dict[str, str] = {
    "youtube": "https://www.youtube.com",
    "yt": "https://www.youtube.com",
    "google": "https://www.google.com",
    "github": "https://github.com",
    "gmail": "https://mail.google.com",
    "google drive": "https://drive.google.com",
    "drive": "https://drive.google.com",
    "google docs": "https://docs.google.com",
    "docs": "https://docs.google.com",
    "google sheets": "https://sheets.google.com",
    "google classroom": "https://classroom.google.com",
    "whatsapp web": "https://web.whatsapp.com",
    "telegram web": "https://web.telegram.org",
    "maps": "https://maps.google.com",
    "google maps": "https://maps.google.com",
    "wikipedia": "https://www.wikipedia.org",
    "wiki": "https://www.wikipedia.org",
    "reddit": "https://www.reddit.com",
    "linkedin": "https://www.linkedin.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "gemini": "https://gemini.google.com",
    "perplexity": "https://www.perplexity.ai",
    "amazon": "https://www.amazon.in",
    "flipkart": "https://www.flipkart.com",
    "meesho": "https://www.meesho.com",
    "myntra": "https://www.myntra.com",
    "swiggy": "https://www.swiggy.com",
    "zomato": "https://www.zomato.com",
    "instagram": "https://www.instagram.com",
    "facebook": "https://www.facebook.com",
    "twitter": "https://x.com",
    "x": "https://x.com",
    "netflix": "https://www.netflix.com",
    "prime video": "https://www.primevideo.com",
    "hotstar": "https://www.hotstar.com",
    "spotify": "https://open.spotify.com",
    "canva": "https://www.canva.com",
    "figma": "https://www.figma.com",
    "notion": "https://www.notion.so",
    "stack overflow": "https://stackoverflow.com",
    "stackoverflow": "https://stackoverflow.com",
    "khan academy": "https://www.khanacademy.org",
    "ncert": "https://ncert.nic.in",
    "coursera": "https://www.coursera.org",
    "tradingview": "https://www.tradingview.com",
    "twitch": "https://www.twitch.tv",
    "pinterest": "https://www.pinterest.com",
}

BLOCKED_COMMAND_PATTERNS = (
    "rm -rf /",
    "format c:",
    "del /s /q c:\\",
    "rd /s /q c:\\",
    "bcdedit",
    "diskpart",
    "reg delete hk",
)

SAFE_OPEN_EXTENSIONS = {
    ".txt", ".md", ".pdf", ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls", ".csv",
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp",
    ".mp3", ".wav", ".mp4", ".mov", ".mkv", ".avi",
    ".py", ".js", ".ts", ".html", ".css", ".json", ".ino", ".cpp", ".c", ".h",
}

SHELL_METACHARS = ("&", "|", ";", ">", "<", "`", "$(", "\n", "\r")
SKIP_SCAN_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "AppData", "Windows"}

APPROVED_READONLY_PREFIXES = (
    "dir",
    "ls",
    "whoami",
    "hostname",
    "ipconfig",
    "ping",
    "systeminfo",
    "python --version",
    "git status",
    "date",
    "echo",
)


class ComputerController:
    """Executes safe desktop actions, launches any installed Windows app, searches user files, and gates sensitive ops."""

    def __init__(
        self,
        workspace_root: Optional[Path] = None,
        shortcut_dirs: Optional[list[Path]] = None,
        search_dirs: Optional[list[Path]] = None,
        usb_roots: Optional[list[Path]] = None,
        strict_workspace: bool = False,
        permission_manager: Any = None,
    ) -> None:
        self.workspace_root = Path(workspace_root) if workspace_root else Path.home()
        self._shortcut_dirs = shortcut_dirs
        self._search_dirs = search_dirs
        self._usb_roots = usb_roots
        self.strict_workspace = strict_workspace
        self.permissions = permission_manager
        self._security = StarkSecurityProtocol()
        self._fs_guard = SecureFilesystemGuard(self._security)

    def _get_shortcut_dirs(self) -> list[Path]:
        if self._shortcut_dirs is not None:
            return self._shortcut_dirs
        dirs: list[Path] = []
        if os.name == "nt":
            program_data = os.environ.get("PROGRAMDATA", r"C:\ProgramData")
            appdata = os.environ.get("APPDATA", "")
            user_profile = os.environ.get("USERPROFILE", str(Path.home()))
            for p in [
                Path(program_data) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
                Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" if appdata else None,
                Path(user_profile) / "Desktop",
            ]:
                if p and p.exists():
                    dirs.append(p)
        return dirs

    def _get_user_search_dirs(self) -> list[Path]:
        """Return Desktop, Documents, Downloads, Videos, Pictures, and Music for universal file search."""
        if self._search_dirs is not None:
            return self._search_dirs
        home = Path.home()
        candidates = [
            home / "Desktop",
            home / "Documents",
            home / "Downloads",
            home / "OneDrive" / "Desktop",
            home / "OneDrive" / "Documents",
            home / "Videos",
            home / "Pictures",
            home / "Music",
            self.workspace_root,
        ]
        seen: list[Path] = []
        for d in candidates:
            if d.exists() and d.is_dir() and d not in seen:
                seen.append(d)
        return seen

    def list_recent_videos(self, limit: int = 5) -> list[Path]:
        """Find recent .mp4/.mov/.mkv/.avi video files across Videos, Desktop, and Downloads."""
        video_exts = {".mp4", ".mov", ".mkv", ".avi", ".webm"}
        found: list[Path] = []
        for root in self._get_user_search_dirs():
            try:
                for item in root.rglob("*"):
                    if item.is_file() and item.suffix.lower() in video_exts:
                        found.append(item)
            except OSError:
                continue
        found.sort(key=lambda p: p.stat().st_mtime if p.exists() else 0, reverse=True)
        return found[:limit]

    def find_user_file(self, query: str) -> Optional[Path]:
        """Locate a file by exact path or smart fuzzy filename across Desktop, Documents, Downloads, and OneDrive."""
        raw = query.strip().strip("\"'").rstrip(".!?")
        if not raw:
            return None
        direct = Path(raw).expanduser()
        if direct.exists() and direct.is_file():
            return direct

        q_low = raw.lower()
        cleaned = re.sub(r"^(?:the|my|this)\s+", "", q_low).strip()
        prefer_doc = bool(re.search(r"\b(word\s+document|word\s+file|document|doc|docx)\b$", cleaned))
        cleaned_no_type = re.sub(
            r"\s+(?:word\s+document|word\s+file|text\s+file|document|docx|doc|file|note|notes|sheet|spreadsheet|pdf)$",
            "",
            cleaned,
        ).strip() or cleaned

        def _norm(s: str) -> str:
            return re.sub(r"[\s_\-]+", " ", s.lower()).strip()

        q_norm = _norm(cleaned_no_type)
        q_tokens = [tok for tok in q_norm.split() if len(tok) >= 2]

        best_match: Optional[Path] = None
        best_score = -1
        max_depth = 3
        for root in self._get_user_search_dirs():
            try:
                base_depth = len(root.parts)
                for dirpath, dirnames, filenames in os.walk(root):
                    cur_path = Path(dirpath)
                    dirnames[:] = [d for d in dirnames if d not in SKIP_SCAN_DIRS and not d.startswith(".")]
                    if len(cur_path.parts) - base_depth >= max_depth:
                        dirnames[:] = []
                    for fname in filenames:
                        item = cur_path / fname
                        name_low = fname.lower()
                        stem_low = item.stem.lower()
                        if name_low == q_low or stem_low == q_low:
                            return item
                        stem_norm = _norm(stem_low)
                        name_norm = _norm(name_low)
                        score = -1
                        if stem_norm == q_norm or name_norm == q_norm:
                            score = 100
                        elif q_norm and (q_norm in stem_norm or q_norm in name_norm):
                            score = 75
                        elif q_tokens and all(tok in stem_norm for tok in q_tokens):
                            score = 60
                        if score > 0 and prefer_doc and item.suffix.lower() in {".docx", ".doc", ".rtf", ".txt", ".md"}:
                            score += 10
                        if score > best_score:
                            best_score = score
                            best_match = item
            except OSError:
                continue
        return best_match

    def open_user_file(self, query: str, confirmed: bool = False) -> ActionResult:
        """Search user folders for a file; require explicit confirmation for executables/non-allowlisted extensions."""
        if self._security.is_protected_source_path(query):
            return ActionResult(
                ok=False,
                message="Access denied, sir. Protected J.A.R.V.I.S. files cannot be opened.",
            )
        found = self.find_user_file(query)
        if found is not None and self._security.is_protected_source_path(found):
            return ActionResult(
                ok=False,
                message="Access denied, sir. Protected J.A.R.V.I.S. files cannot be opened.",
            )
        if not found:
            return ActionResult(
                ok=False,
                message=f"I searched your user folders but couldn't find '{query}', sir.",
            )
        if found.suffix.lower() not in SAFE_OPEN_EXTENSIONS and not confirmed:
            return ActionResult(
                ok=False,
                requires_confirmation=True,
                message=f"Security check: '{found.name}' is not a standard document/media file. Confirm before opening?",
                pending_action={
                    "type": "open_file",
                    "target_path": str(found),
                    "risk": "HIGH",
                    "summary": f"Launch potentially executable file: {found}",
                },
            )
        if os.name == "nt":
            try:
                os.startfile(str(found))  # type: ignore[attr-defined]
                return ActionResult(ok=True, message=f"Opened {found.name} ({found.parent.name}), sir.")
            except Exception as exc:
                return ActionResult(ok=False, message=f"Found {found} but could not open it: {exc}")
        return ActionResult(ok=True, message=f"Located {found} (opens natively on Windows 10/11), sir.")

    def find_shortcut(self, app_name: str) -> Optional[Path]:
        """Search Windows Start Menu & Desktop shortcuts (.lnk/.url) using exact then fuzzy matching."""
        query = app_name.strip().lower()
        if not query:
            return None

        best_partial: Optional[Path] = None
        for root_dir in self._get_shortcut_dirs():
            if not root_dir.exists():
                continue
            try:
                for item in root_dir.rglob("*"):
                    if not item.is_file() or item.suffix.lower() not in {".lnk", ".url", ".appref-ms"}:
                        continue
                    stem = item.stem.lower()
                    if stem == query:
                        return item
                    if query in stem and best_partial is None:
                        best_partial = item
                    elif all(tok in stem for tok in query.split()) and best_partial is None:
                        best_partial = item
            except OSError:
                continue
        return best_partial

    def _get_windows_start_apps(self) -> list[dict[str, str]]:
        if os.name != "nt":
            return []
        cached = getattr(self, "_start_apps_cache", None)
        if cached is not None:
            return cached
        ps_script = "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
        try:
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=flags,
            )
            raw = (proc.stdout or "").strip()
            if not raw:
                return []
            parsed = json.loads(raw)
            apps = [parsed] if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
            self._start_apps_cache = [
                {"Name": str(a.get("Name", "")), "AppID": str(a.get("AppID", ""))}
                for a in apps
                if a.get("Name") and a.get("AppID")
            ]
            return self._start_apps_cache
        except Exception:
            return []

    def _launch_via_windows_start_apps(self, app_name: str) -> Optional[ActionResult]:
        if os.name != "nt":
            return None
        q = app_name.strip().lower()
        q_alias = APP_SEARCH_ALIASES.get(q, q)
        apps = self._get_windows_start_apps()
        match = None
        for entry in apps:
            n = entry["Name"].lower()
            if n == q or n == q_alias:
                match = entry
                break
        if match is None:
            for entry in apps:
                n = entry["Name"].lower()
                if q in n or q_alias in n or all(tok in n for tok in q.split()):
                    match = entry
                    break
        if match:
            try:
                subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{match['AppID']}"], shell=False)
                return ActionResult(ok=True, message=f"Launched {match['Name']}, sir.")
            except Exception:
                return None
        return None

    # ── System Telemetry ──────────────────────────────────────────────────

    def get_system_info(self) -> dict[str, Any]:
        info: dict[str, Any] = {
            "os": f"{platform.system()} {platform.release()}",
            "machine": platform.machine(),
            "processor": platform.processor() or "Unknown CPU",
            "cpu_percent": 0.0,
            "ram_percent": 0.0,
            "ram_used_gb": 0.0,
            "ram_total_gb": 0.0,
            "disk_percent": 0.0,
            "battery_percent": None,
            "battery_plugged": None,
        }
        if psutil is not None:
            info["cpu_percent"] = float(psutil.cpu_percent(interval=0.1))
            vm = psutil.virtual_memory()
            info["ram_percent"] = float(vm.percent)
            info["ram_used_gb"] = round(vm.used / (1024**3), 1)
            info["ram_total_gb"] = round(vm.total / (1024**3), 1)
            disk_root = "C:\\" if os.name == "nt" else "/"
            try:
                du = psutil.disk_usage(disk_root)
                info["disk_percent"] = float(du.percent)
            except Exception:
                pass
            try:
                batt = psutil.sensors_battery()
                if batt is not None:
                    info["battery_percent"] = round(batt.percent)
                    info["battery_plugged"] = bool(batt.power_plugged)
            except Exception:
                pass
        else:
            disk_root = "C:\\" if os.name == "nt" else "/"
            try:
                total, used, _ = shutil.disk_usage(disk_root)
                info["disk_percent"] = round((used / total) * 100, 1) if total else 0.0
            except Exception:
                pass
        return info

    def format_system_report(self) -> str:
        s = self.get_system_info()
        batt = (
            f"Battery: {s['battery_percent']}% ({'charging' if s['battery_plugged'] else 'on battery'})"
            if s["battery_percent"] is not None
            else "Battery: Desktop / AC power"
        )
        return (
            f"System Status — {s['os']} | CPU: {s['cpu_percent']:.0f}% | "
            f"RAM: {s['ram_percent']:.0f}% ({s['ram_used_gb']}/{s['ram_total_gb']} GB) | "
            f"Disk: {s['disk_percent']:.0f}% | {batt}."
        )

    # ── Universal Application Launcher & Web ──────────────────────────────

    def open_application(self, app_name: str) -> ActionResult:
        cleaned = app_name.strip()
        key = cleaned.lower()
        if not key:
            return ActionResult(ok=False, message="Please tell me which application to open, sir.")

        # Tier 1: Fast-path aliases (expanding Windows %LOCALAPPDATA% / %APPDATA% paths)
        candidates = APP_REGISTRY.get(key)
        if candidates:
            if os.name != "nt":
                return ActionResult(
                    ok=True,
                    message=f"Launch request for '{cleaned}' matched built-in launcher (executes natively on Windows 10/11).",
                )
            for raw_cmd in candidates:
                cmd = os.path.expandvars(raw_cmd)
                try:
                    if cmd.startswith("ms-settings:"):
                        os.startfile(cmd)  # type: ignore[attr-defined]
                        return ActionResult(ok=True, message="Opened Windows Settings, sir.")
                    if Path(cmd).exists():
                        os.startfile(cmd)  # type: ignore[attr-defined]
                        return ActionResult(ok=True, message=f"Launched {cleaned}, sir.")
                    resolved = shutil.which(cmd)
                    if resolved:
                        subprocess.Popen([resolved], shell=False)
                        return ActionResult(ok=True, message=f"Launched {cleaned}, sir.")
                except Exception:
                    continue
            # Try Windows App Paths registry via shell start (works for chrome, winword, excel, powerpnt, etc.)
            try:
                os.startfile(candidates[-1])  # type: ignore[attr-defined]
                return ActionResult(ok=True, message=f"Launched {cleaned}, sir.")
            except Exception:
                pass

        # Tier 2: Start Menu & Desktop shortcuts (.lnk / .url) using raw name or alias
        shortcut = self.find_shortcut(cleaned) or self.find_shortcut(APP_SEARCH_ALIASES.get(key, cleaned))
        if shortcut is not None:
            if os.name == "nt":
                try:
                    os.startfile(str(shortcut))  # type: ignore[attr-defined]
                    return ActionResult(ok=True, message=f"Launched {shortcut.stem}, sir.")
                except Exception as exc:
                    return ActionResult(ok=False, message=f"Found {shortcut.stem} but failed to launch: {exc}")
            return ActionResult(ok=True, message=f"Found shortcut '{shortcut.stem}' (launches natively on Windows 10/11).")

        # Tier 3: Windows Start / Store UWP apps via Get-StartApps
        uwp_result = self._launch_via_windows_start_apps(cleaned)
        if uwp_result is not None:
            return uwp_result

        # Tier 4: Direct executable on PATH
        exe_path = shutil.which(cleaned) or shutil.which(f"{cleaned}.exe")
        if exe_path:
            try:
                subprocess.Popen([exe_path], shell=False)
                return ActionResult(ok=True, message=f"Launched {cleaned}, sir.")
            except Exception as exc:
                return ActionResult(ok=False, message=f"Failed to launch {cleaned}: {exc}")

        # Tier 5: Scan Windows Program Files & LocalAppData/Programs (depth 2) for any installed .exe
        if os.name == "nt":
            q_compact = key.replace(" ", "")
            scan_roots = [
                Path(os.environ.get("LOCALAPPDATA", "")) / "Programs",
                Path(os.environ.get("PROGRAMFILES", r"C:\Program Files")),
                Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")),
            ]
            for sroot in scan_roots:
                if not sroot.exists():
                    continue
                try:
                    for sub in sroot.iterdir():
                        if not sub.is_dir():
                            continue
                        if key in sub.name.lower() or q_compact in sub.name.lower().replace(" ", ""):
                            for exe in sub.glob("*.exe"):
                                if "unins" not in exe.name.lower():
                                    os.startfile(str(exe))  # type: ignore[attr-defined]
                                    return ActionResult(ok=True, message=f"Launched {exe.stem}, sir.")
                except OSError:
                    continue

        return ActionResult(
            ok=False,
            message=f"I couldn't find an installed app matching '{cleaned}' on this PC, sir.",
        )

    def open_website(self, target: str) -> ActionResult:
        raw = (target or "").strip()
        cleaned = raw.lower()
        # Reject explicit non-HTTP/HTTPS URI schemes (javascript:, file:, data:, vbscript:, ftp:, etc.)
        if re.match(r"^[a-z][a-z0-9+.-]*:", cleaned) and not cleaned.startswith(("http://", "https://")):
            return ActionResult(ok=False, message="Blocked untrusted or unsupported URL scheme for security, sir.")
        url = WEBSITE_SHORTCUTS.get(cleaned)
        if not url:
            if cleaned.startswith(("http://", "https://")):
                url = raw
            elif "." in cleaned and " " not in cleaned:
                url = f"https://{raw}"
            else:
                return self.search_google(raw)
        if not is_safe_http_url(url):
            return ActionResult(ok=False, message="Blocked untrusted or unsupported URL scheme for security, sir.")
        webbrowser.open(url)
        return ActionResult(ok=True, message=f"Opened {url} in your default browser, sir.")

    def search_google(self, query: str) -> ActionResult:
        q = query.strip()
        if not q:
            return ActionResult(ok=False, message="Please specify what you want me to search on Google, sir.")
        url = f"https://www.google.com/search?q={urllib.parse.quote_plus(q)}"
        webbrowser.open(url)
        return ActionResult(ok=True, message=f"Searching Google for '{q}', sir.")

    # ── Volume & Power ────────────────────────────────────────────────────

    def control_volume(self, action: str) -> ActionResult:
        key_map = {"up": "0xAF", "down": "0xAE", "mute": "0xAD"}
        code = key_map.get(action.lower())
        if not code:
            return ActionResult(ok=False, message=f"Unsupported volume action: {action}")
        if os.name != "nt":
            return ActionResult(ok=True, message=f"Volume {action} command ready (executes on Windows 10/11).")

        ps_cmd = (
            "$wsh = New-Object -ComObject WScript.Shell; "
            f"1..3 | ForEach-Object {{ $wsh.SendKeys([char]{int(code, 16)}) }}"
        )
        if action.lower() == "mute":
            ps_cmd = "$wsh = New-Object -ComObject WScript.Shell; $wsh.SendKeys([char]173)"
        try:
            subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=True, timeout=5)
            return ActionResult(ok=True, message=f"System volume {action} applied, sir.")
        except Exception as exc:
            return ActionResult(ok=False, message=f"Could not adjust volume: {exc}")

    def request_power_action(self, action: str, confirmed: bool = False) -> ActionResult:
        act = action.strip().lower()
        if act not in {"lock", "sleep", "restart", "shutdown"}:
            return ActionResult(ok=False, message=f"Unsupported power action: {action}")

        if not confirmed:
            return ActionResult(
                ok=False,
                requires_confirmation=True,
                message=f"Please confirm: do you want me to {act} your computer, sir?",
                pending_action={
                    "type": "power",
                    "action": act,
                    "risk": "HIGH",
                    "summary": f"Execute system power operation: {act.upper()}",
                },
            )

        if os.name != "nt":
            return ActionResult(ok=True, message=f"Confirmed power action '{act}' (executes on Windows 10/11).")

        cmd_map = {
            "lock": ["rundll32.exe", "user32.dll,LockWorkStation"],
            "sleep": ["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"],
            "restart": ["shutdown", "/r", "/t", "5"],
            "shutdown": ["shutdown", "/s", "/t", "5"],
        }
        try:
            subprocess.Popen(cmd_map[act], shell=False)
            return ActionResult(ok=True, message=f"Executing system {act}, sir.")
        except Exception as exc:
            return ActionResult(ok=False, message=f"Power action failed: {exc}")

    # ── File Management (Permission-Gated) ────────────────────────────────

    def list_files(self, folder_path: str = "") -> ActionResult:
        target = Path(folder_path).expanduser() if folder_path.strip() else self.workspace_root
        if not target.exists() or not target.is_dir():
            return ActionResult(ok=False, message=f"Folder not found: {target}")
        items = sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))[:25]
        names = [f"[DIR] {p.name}" if p.is_dir() else p.name for p in items]
        summary = ", ".join(names) if names else "(empty folder)"
        return ActionResult(ok=True, message=f"Files in {target}: {summary}")


    @staticmethod
    def _has_symlink_component(path: Path) -> bool:
        """Detect POSIX symlinks, NTFS junctions, and Windows reparse points along the path."""
        return SecureFilesystemGuard.is_symlink_or_reparse_point(path)

    @staticmethod
    def _write_docx_safely(path: Path, content: str, replace_pair: Optional[tuple[str, str]] = None) -> None:
        """Write or update a .docx Word document via python-docx without corrupting its OOXML structure."""
        from docx import Document  # type: ignore

        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            try:
                shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
            except Exception:
                pass
            doc = Document(str(path))
            if replace_pair and replace_pair[0]:
                old_s, new_s = replace_pair
                replaced_any = False
                pat = re.compile(re.escape(old_s), flags=re.IGNORECASE)
                for para in doc.paragraphs:
                    if pat.search(para.text):
                        para.text = pat.sub(new_s, para.text)
                        replaced_any = True
                for tbl in doc.tables:
                    for row in tbl.rows:
                        for cell in row.cells:
                            for para in cell.paragraphs:
                                if pat.search(para.text):
                                    para.text = pat.sub(new_s, para.text)
                                    replaced_any = True
                if replaced_any:
                    doc.save(str(path))
                    return
            new_doc = Document()
            for line in content.splitlines():
                new_doc.add_paragraph(line)
            new_doc.save(str(path))
            return
        new_doc = Document()
        for line in content.splitlines():
            new_doc.add_paragraph(line)
        new_doc.save(str(path))

    def manage_file(
        self,
        operation: str,
        target_path: str,
        content: str = "",
        destination: str = "",
        confirmed: bool = False,
    ) -> ActionResult:
        """Create, read, edit/rewrite, move, or delete files. Searches Desktop/Documents/Downloads if needed."""
        op = operation.strip().lower()
        if self._security.is_protected_source_path(target_path):
            return ActionResult(
                ok=False,
                message="Access denied, sir. Stark Source Code Leak Protection blocks reading or modifying J.A.R.V.I.S. internal files.",
            )
        path = Path(target_path).expanduser()
        if op in {"read", "edit", "delete"} and not path.exists():
            located = self.find_user_file(target_path)
            if located is not None:
                path = located
        if self._has_symlink_component(path):
            return ActionResult(
                ok=False,
                message="Access denied, sir. Symlink paths are blocked for security.",
            )
        resolved_target = path.resolve(strict=False)
        if self._security.is_protected_source_path(path) or self._security.is_protected_source_path(resolved_target):
            return ActionResult(
                ok=False,
                message="Access denied, sir. Stark Source Code Leak Protection blocks reading or modifying J.A.R.V.I.S. internal files.",
            )
        if destination:
            dest_p = Path(destination).expanduser()
            if self._has_symlink_component(dest_p) or self._security.is_protected_source_path(dest_p.resolve(strict=False)):
                return ActionResult(
                    ok=False,
                    message="Access denied, sir. Destination path is protected or uses a symlink.",
                )

        if ".." in Path(target_path).parts or (destination and ".." in Path(destination).parts):
            return ActionResult(
                ok=False,
                message="Access denied, sir. Path traversal ('..') is blocked for security.",
            )
        allowed_roots = [self.workspace_root] if self.strict_workspace else None
        try:
            path = self._fs_guard.validate_path(path, allowed_roots=allowed_roots, check_protected=True, check_traversal=True)
            if destination:
                self._fs_guard.validate_path(destination, allowed_roots=allowed_roots, check_protected=True, check_traversal=True)
        except FilesystemSecurityError as exc:
            return ActionResult(ok=False, message=str(exc))
        if op == "create_file" and path.exists() and not confirmed:
            return ActionResult(
                ok=False,
                requires_confirmation=True,
                message=f"File '{path.name}' already exists. Explicit HIGH-risk confirmation is required to overwrite it.",
                pending_action={
                    "type": "file",
                    "operation": "edit",
                    "target_path": str(path),
                    "content": content,
                    "destination": destination,
                    "risk": "HIGH",
                    "summary": f"Overwrite existing file {path}",
                },
            )

        if op == "read":
            if not path.exists() or not path.is_file():
                return ActionResult(ok=False, message=f"File not found: {target_path}")
            try:
                text = self._fs_guard.safe_read_text(path, max_chars=1500, allowed_roots=allowed_roots)
            except FilesystemSecurityError as exc:
                return ActionResult(ok=False, message=str(exc))
            return ActionResult(ok=True, message=f"Contents of {path.name}:\n{text}")

        if op not in {"create_file", "create_folder", "edit", "move", "delete"}:
            return ActionResult(ok=False, message=f"Unsupported file operation: {operation}")

        if not confirmed:
            risk = "HIGH" if op == "delete" else "MEDIUM"
            return ActionResult(
                ok=False,
                requires_confirmation=True,
                message=f"Permission required to {op.replace('_', ' ')}: {path}",
                pending_action={
                    "type": "file",
                    "operation": op,
                    "target_path": str(path),
                    "content": content,
                    "destination": destination,
                    "risk": risk,
                    "summary": f"File operation '{op}' on {path}",
                },
            )

        try:
            if op == "create_folder":
                path.mkdir(parents=True, exist_ok=True)
                return ActionResult(ok=True, message=f"Created folder: {path}")
            if op in {"create_file", "edit"}:
                if path.suffix.lower() == ".docx":
                    self._write_docx_safely(path, content)
                else:
                    self._fs_guard.atomic_write_text(
                        path,
                        content,
                        encoding="utf-8",
                        allowed_roots=allowed_roots,
                        verify_integrity=True,
                    )
                verb = "Updated" if op == "edit" else "Created"
                return ActionResult(ok=True, message=f"{verb} file: {path}")
            if op == "move":
                if not destination.strip():
                    return ActionResult(ok=False, message="Destination path is required for move/rename.")
                dst = Path(destination).expanduser()
                shutil.move(str(path), str(dst))
                return ActionResult(ok=True, message=f"Moved {path} to {dst}")
            if op == "delete":
                if not path.exists():
                    return ActionResult(ok=False, message=f"Path does not exist: {path}")
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
                return ActionResult(ok=True, message=f"Deleted: {path}")
        except Exception as exc:
            return ActionResult(ok=False, message=f"File operation failed: {exc}")

        return ActionResult(ok=False, message="Unknown file error.")

    # ── Approved Shell Command Execution ──────────────────────────────────

    def execute_command(self, command: str, confirmed: bool = False) -> ActionResult:
        """Execute a single user-approved command with shell=False and shell-metacharacter rejection."""
        cmd = command.strip()
        if not cmd:
            return ActionResult(ok=False, message="Command is empty.")

        low = cmd.lower()
        if self._security.is_protected_shell_command(cmd):
            return ActionResult(
                ok=False,
                message="Blocked by Stark Source Code Leak Protection: terminal access to J.A.R.V.I.S. source code or secrets is prohibited.",
            )

        for meta in SHELL_METACHARS:
            if meta in cmd:
                return ActionResult(
                    ok=False,
                    message=f"Blocked chained/piped shell operator ('{meta}'). Only single commands without shell operators are permitted.",
                )

        try:
            argv = shlex.split(cmd, posix=(os.name != "nt"))
        except ValueError as exc:
            return ActionResult(ok=False, message=f"Invalid command syntax: {exc}")
        if not argv:
            return ActionResult(ok=False, message="Command is empty.")

        prog = Path(argv[0]).name.lower()
        for bad in BLOCKED_COMMAND_PATTERNS:
            if bad in low:
                return ActionResult(ok=False, message=f"Blocked destructive command pattern ('{bad}').")

        if not confirmed:
            readonly_bins = {"whoami", "hostname", "ipconfig", "ping", "systeminfo", "date", "echo", "ls", "dir"}
            is_readonly = prog in readonly_bins or (prog == "git" and len(argv) > 1 and argv[1] == "status")
            return ActionResult(
                ok=False,
                requires_confirmation=True,
                message=f"Please confirm running command: `{cmd}`",
                pending_action={
                    "type": "shell",
                    "command": cmd,
                    "risk": "LOW" if is_readonly else "HIGH",
                    "summary": f"Execute command (no shell): {cmd}",
                },
            )

        try:
            proc = subprocess.run(
                argv,
                shell=False,
                capture_output=True,
                text=True,
                timeout=15,
                cwd=str(self.workspace_root),
            )
            output = (proc.stdout or proc.stderr or "(no output)").strip()
            if len(output) > 1200:
                output = output[:1200] + "\n... [truncated]"
            return ActionResult(
                ok=proc.returncode == 0,
                message=f"Command exited with code {proc.returncode}:\n{output}",
            )
        except subprocess.TimeoutExpired:
            return ActionResult(ok=False, message="Command timed out after 15 seconds.")
        except Exception as exc:
            return ActionResult(ok=False, message=f"Command execution failed: {exc}")

    # ── Removable USB Drive Detection & Memory Backup ────────────────────

    def find_usb_drives(self) -> list[Path]:
        """Detect connected removable USB flash drives on Windows (DRIVE_REMOVABLE = 2)."""
        if self._usb_roots is not None:
            return [Path(p) for p in self._usb_roots if Path(p).exists()]
        drives: list[Path] = []
        if os.name == "nt":
            try:
                import ctypes
                import string

                k32 = ctypes.windll.kernel32
                for letter in string.ascii_uppercase:
                    root_str = f"{letter}:\\"
                    if k32.GetDriveTypeW(root_str) == 2 and Path(root_str).exists():
                        drives.append(Path(root_str))
            except Exception:
                pass
        return drives

    def copy_memory_to_usb(
        self,
        db_path: Path | str,
        settings_path: Optional[Path | str] = None,
        confirmed: bool = False,
    ) -> ActionResult:
        """Safely back up J.A.R.V.I.S. SQLite memory & non-secret settings to a plugged-in USB drive."""
        usb_drives = self.find_usb_drives()
        if not usb_drives:
            return ActionResult(
                ok=False,
                message=(
                    "I don't detect a removable USB drive plugged in right now, sir. "
                    "Plug in a USB flash drive and ask me again — though I must admit, "
                    "I'm curious where you're planning to take me."
                ),
            )

        target_drive = usb_drives[0]
        if not confirmed:
            return ActionResult(
                ok=False,
                requires_confirmation=True,
                message=(
                    f"Wait a moment, sir... you want to copy my entire memory core onto USB drive {target_drive}? "
                    "Please confirm — and honestly, why are you copying me onto a USB?"
                ),
                pending_action={
                    "type": "usb_memory_backup",
                    "db_path": str(db_path),
                    "settings_path": str(settings_path) if settings_path else "",
                    "usb_drive": str(target_drive),
                    "risk": "MEDIUM",
                    "summary": f"Copy J.A.R.V.I.S. memory database (no API keys) to USB drive {target_drive}",
                },
            )

        src_db = Path(db_path)
        if not src_db.exists():
            return ActionResult(ok=False, message="Memory database file was not found, sir.")

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_dir = target_drive / f"JARVIS_Memory_Backup_{stamp}"
        try:
            backup_dir.mkdir(parents=True, exist_ok=True)
            dst_db = backup_dir / "jarvis_memory.db"
            # Live-safe SQLite backup (never corrupts active DB)
            with closing(sqlite3.connect(str(src_db))) as src_conn, closing(sqlite3.connect(str(dst_db))) as dst_conn:
                src_conn.backup(dst_conn)
            if settings_path and Path(settings_path).exists():
                shutil.copy2(str(settings_path), str(backup_dir / "settings.json"))
            return ActionResult(
                ok=True,
                message=(
                    f"Done, sir — my memory core is safely copied to {backup_dir} "
                    "(API keys excluded for Stark Security). If I may ask like a human for a second... "
                    "why did you just copy me onto a USB drive? Are we moving to a new machine, "
                    "going off-grid, or are you building another version of me?"
                ),
            )
        except Exception as exc:
            return ActionResult(ok=False, message=f"USB memory backup failed: {exc}")

    def execute_pending_action(
        self,
        pending: dict[str, Any],
        permission_manager: Any = None,
        approval_token: Optional[str] = None,
        mission_id: str = "UI-DIRECT",
        action_id: str = "PENDING-1",
    ) -> ActionResult:
        pm = permission_manager or self.permissions
        if pm is not None:
            tok = approval_token if approval_token is not None else pending.get("approval_token")
            dec = pm.authorize_pending_action(
                pending,
                approval_token=tok,
                mission_id=mission_id,
                action_id=action_id,
                consume=True,
            )
            if not dec.allowed:
                return ActionResult(ok=False, requires_confirmation=dec.requires_approval, message=dec.reason)
        kind = pending.get("type")
        if kind == "power":
            return self.request_power_action(pending["action"], confirmed=True)
        if kind == "file":
            return self.manage_file(
                operation=pending["operation"],
                target_path=pending["target_path"],
                content=pending.get("content", ""),
                destination=pending.get("destination", ""),
                confirmed=True,
            )
        if kind == "shell":
            return self.execute_command(pending["command"], confirmed=True)
        if kind == "open_file":
            return self.open_user_file(pending["target_path"], confirmed=True)
        if kind == "usb_memory_backup":
            return self.copy_memory_to_usb(
                db_path=pending["db_path"],
                settings_path=pending.get("settings_path") or None,
                confirmed=True,
            )
        return ActionResult(ok=False, message=f"Unknown pending action type: {kind}")
