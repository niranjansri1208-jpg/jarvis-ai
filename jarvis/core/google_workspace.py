"""Google Workspace Integration (Gmail & Google Calendar) for J.A.R.V.I.S. 2.3.

Security properties:
- Minimum required OAuth 2.0 scopes (gmail.readonly, gmail.send, calendar.events).
- OS Keyring primary storage; never falls back to plaintext token files on disk.
- Thread-safe token refresh serialized via RLock with cached-credential reuse to prevent
  concurrent refresh races and credential corruption.
- Complete disconnect cleanup (clears OS Keyring, in-memory session token, cached creds,
  and any legacy token file).
- Automatic credential purge on revoked/invalid refresh tokens.
- Restrictive OS permissions on OAuth client credential files.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import subprocess
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Optional

from jarvis.config import KEYRING_SERVICE, ConfigManager
from jarvis.core.security import sanitize_secret_text

try:
    import keyring  # type: ignore
except ImportError:
    keyring = None  # type: ignore

logger = logging.getLogger("jarvis.workspace")

GOOGLE_TOKEN_KEY = "google_oauth_token_json"

# Minimum required OAuth 2.0 scopes (least privilege: calendar.events instead of full calendar admin)
SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/calendar.events",
]


@dataclass
class WorkspaceResult:
    ok: bool
    message: str
    requires_confirmation: bool = False
    pending_action: Optional[dict[str, Any]] = None


class GoogleWorkspaceClient:
    """Thread-safe Gmail and Google Calendar client using OAuth 2.0 Desktop credentials."""

    def __init__(self, config: ConfigManager) -> None:
        self.config = config
        self.token_path = self.config.data_dir / "google_token.json"
        self._auth_lock = threading.RLock()
        self._session_token_json: str = ""
        self._cached_creds: Any = None
        self._refresh_count: int = 0

    def _get_credentials_path(self) -> Path:
        custom = self.config.settings.google_credentials_path.strip()
        if custom:
            return Path(custom).expanduser()
        return self.config.data_dir / "credentials.json"

    @staticmethod
    def _harden_file_permissions(path: Path) -> None:
        """Restrict credential file access to the current user only."""
        if not path.exists():
            return
        try:
            if os.name == "nt":
                user = os.environ.get("USERNAME", "")
                if user:
                    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    subprocess.run(
                        ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(R,W)"],
                        capture_output=True,
                        timeout=5,
                        creationflags=flags,
                        check=False,
                    )
            else:
                os.chmod(path, 0o600)
        except Exception as exc:
            logger.debug("Could not tighten permissions on %s: %s", path.name, exc)

    def _has_saved_token(self) -> bool:
        with self._auth_lock:
            if self._cached_creds is not None or bool(self._session_token_json):
                return True
            if keyring is not None:
                try:
                    if keyring.get_password(KEYRING_SERVICE, GOOGLE_TOKEN_KEY):
                        return True
                except Exception:
                    pass
            return False

    def _read_token_json(self) -> str:
        with self._auth_lock:
            if keyring is not None:
                try:
                    stored = keyring.get_password(KEYRING_SERVICE, GOOGLE_TOKEN_KEY)
                    if stored:
                        return stored
                except Exception:
                    pass
            if self._session_token_json:
                return self._session_token_json
            return ""

    def _save_token_json(self, token_json: str) -> None:
        with self._auth_lock:
            if keyring is not None:
                try:
                    keyring.set_password(KEYRING_SERVICE, GOOGLE_TOKEN_KEY, token_json)
                    self._session_token_json = ""
                    if self.token_path.exists():
                        self.token_path.unlink(missing_ok=True)
                    return
                except Exception:
                    pass
            # Never silently fall back to insecure plaintext token storage on disk; keep in private memory only.
            self._session_token_json = token_json
            if self.token_path.exists():
                try:
                    self.token_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def _clear_stored_credentials_locked(self) -> None:
        """Purge all in-memory, OS Keyring, and legacy disk OAuth credentials (caller holds _auth_lock)."""
        self._session_token_json = ""
        self._cached_creds = None
        if keyring is not None:
            try:
                keyring.delete_password(KEYRING_SERVICE, GOOGLE_TOKEN_KEY)
            except Exception:
                pass
        if self.token_path.exists():
            try:
                self.token_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _refresh_credentials_locked(self, creds: Any, request_factory: Any) -> Any:
        """Refresh expired credentials safely under _auth_lock, purging revoked tokens on failure."""
        try:
            creds.refresh(request_factory())
            self._refresh_count += 1
            self._cached_creds = creds
            if hasattr(creds, "to_json"):
                self._save_token_json(creds.to_json())
            return creds
        except Exception as exc:
            self._clear_stored_credentials_locked()
            logger.warning("Google OAuth token refresh failed (token may be revoked or expired); cleared credentials.")
            raise RuntimeError(
                "Google Workspace session expired or was revoked. Please reconnect in Settings -> Connect Gmail & Calendar."
            ) from exc

    def _load_creds(self, interactive: bool = False) -> Any:
        try:
            from google.auth.transport.requests import Request  # type: ignore
            from google.oauth2.credentials import Credentials  # type: ignore
            from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "Google Workspace libraries are not installed. Run `setup_windows11.bat` "
                "(installs google-api-python-client & google-auth-oauthlib)."
            ) from exc

        with self._auth_lock:
            creds = self._cached_creds
            if creds is None:
                saved_json = self._read_token_json()
                if saved_json:
                    try:
                        creds = Credentials.from_authorized_user_info(json.loads(saved_json), SCOPES)
                        self._cached_creds = creds
                    except Exception:
                        self._clear_stored_credentials_locked()
                        creds = None

            if creds is not None and getattr(creds, "valid", False):
                return creds

            if creds is not None and getattr(creds, "expired", False) and getattr(creds, "refresh_token", None):
                return self._refresh_credentials_locked(creds, Request)

            if not interactive:
                raise RuntimeError(
                    "Gmail & Google Calendar are not connected yet. Open Settings -> Connect Gmail & Calendar "
                    "(or say 'connect gmail')."
                )

            cred_file = self._get_credentials_path()
            if not cred_file.exists():
                raise RuntimeError(
                    f"OAuth credentials file not found at {cred_file}. Download a Desktop OAuth client JSON "
                    "from Google Cloud Console and select it in Settings."
                )
            self._harden_file_permissions(cred_file)

            flow = InstalledAppFlow.from_client_secrets_file(str(cred_file), SCOPES)
            creds = flow.run_local_server(port=0)
            self._cached_creds = creds
            self._save_token_json(creds.to_json())
            return creds

    def refresh_if_needed(self, request_factory: Any = None) -> Any:
        """Thread-safe refresh helper that guarantees concurrent callers share a single refresh operation."""
        with self._auth_lock:
            creds = self._cached_creds
            if creds is None:
                raise RuntimeError("No active Google credentials loaded.")
            if getattr(creds, "valid", False):
                return creds
            if getattr(creds, "expired", False) and getattr(creds, "refresh_token", None):
                if request_factory is None:
                    from google.auth.transport.requests import Request  # type: ignore
                    request_factory = Request
                return self._refresh_credentials_locked(creds, request_factory)
            self._clear_stored_credentials_locked()
            raise RuntimeError("Google credentials are invalid and cannot be refreshed; please reconnect.")

    def disconnect(self) -> WorkspaceResult:
        """Securely remove all stored and in-memory OAuth tokens from OS Keyring, memory, and disk."""
        with self._auth_lock:
            self._clear_stored_credentials_locked()
        return WorkspaceResult(ok=True, message="Disconnected Google Workspace and cleared all stored and in-memory OAuth credentials, sir.")

    def connect(self) -> WorkspaceResult:
        """Run interactive browser OAuth flow to connect Gmail + Google Calendar."""
        try:
            self._load_creds(interactive=True)
            return WorkspaceResult(
                ok=True,
                message="Gmail and Google Calendar connected successfully, sir.",
            )
        except Exception as exc:
            return WorkspaceResult(ok=False, message=f"Google connection failed: {sanitize_secret_text(str(exc))}")

    def _build_service(self, api_name: str, version: str) -> Any:
        from googleapiclient.discovery import build  # type: ignore

        creds = self._load_creds(interactive=False)
        return build(api_name, version, credentials=creds, cache_discovery=False)

    # ── Gmail Operations ──────────────────────────────────────────────────

    def check_new_emails(self, seen_ids: set[str], initialized: bool = True) -> tuple[list[dict[str, str]], set[str]]:
        """Poll unread inbox quietly (only when already connected) and return brand-new emails."""
        if not self._has_saved_token():
            return [], seen_ids
        try:
            service = self._build_service("gmail", "v1")
            res = service.users().messages().list(userId="me", q="is:unread", maxResults=5).execute()
            msgs = res.get("messages") or []
            current_ids = {str(m["id"]) for m in msgs if m.get("id")}

            if not initialized:
                return [], seen_ids | current_ids

            new_ids = [m["id"] for m in msgs if m.get("id") and m["id"] not in seen_ids]
            new_emails: list[dict[str, str]] = []
            for mid in new_ids[:3]:
                detail = (
                    service.users()
                    .messages()
                    .get(userId="me", id=mid, format="metadata", metadataHeaders=["From", "Subject"])
                    .execute()
                )
                headers = {h["name"].lower(): h["value"] for h in detail.get("payload", {}).get("headers", [])}
                raw_from = headers.get("from", "Unknown")
                disp_name, addr = parseaddr(raw_from)
                sender = (disp_name or addr or raw_from).strip().strip('"')
                subject = headers.get("subject", "(No Subject)")
                snippet = str(detail.get("snippet", ""))[:300]
                new_emails.append({
                    "id": str(mid),
                    "sender": sender,
                    "sender_email": addr or raw_from,
                    "subject": subject,
                    "snippet": snippet,
                })
            return new_emails, seen_ids | current_ids
        except Exception as exc:
            logger.debug("Background email poll skipped: %s", exc)
            return [], seen_ids

    def list_recent_emails(self, max_results: int = 5, unread_only: bool = False) -> WorkspaceResult:
        try:
            service = self._build_service("gmail", "v1")
            q = "is:unread" if unread_only else ""
            res = service.users().messages().list(userId="me", q=q, maxResults=max_results).execute()
            msgs = res.get("messages") or []
            if not msgs:
                label = "unread " if unread_only else ""
                return WorkspaceResult(ok=True, message=f"You have no {label}emails in your inbox, sir.")

            summaries: list[str] = []
            for m in msgs:
                detail = (
                    service.users()
                    .messages()
                    .get(userId="me", id=m["id"], format="metadata", metadataHeaders=["From", "Subject"])
                    .execute()
                )
                headers = {h["name"].lower(): h["value"] for h in detail.get("payload", {}).get("headers", [])}
                sender = headers.get("from", "Unknown").split("<")[0].strip().strip('"')
                subject = headers.get("subject", "(No Subject)")
                snippet = str(detail.get("snippet", "")).strip()[:140]
                if snippet:
                    summaries.append(f"{sender} — {subject}: {snippet}")
                else:
                    summaries.append(f"{sender}: {subject}")
            return WorkspaceResult(
                ok=True,
                message="Latest Gmail messages — " + " | ".join(summaries),
            )
        except Exception as exc:
            return WorkspaceResult(ok=False, message=f"Gmail error: {sanitize_secret_text(str(exc))}")

    def send_email(
        self,
        to_addr: str,
        subject: str,
        body: str,
        confirmed: bool = False,
        permission_manager: Any = None,
        approval_token: Optional[str] = None,
    ) -> WorkspaceResult:
        """Send an email via Gmail (always requires explicit HIGH-risk confirmation first)."""
        to_clean = to_addr.strip()
        if "@" not in to_clean:
            return WorkspaceResult(ok=False, message="Please provide a valid recipient email address, sir.")

        pending_payload = {
            "type": "gmail_send",
            "to": to_clean,
            "subject": subject.strip() or "Message from J.A.R.V.I.S.",
            "body": body.strip(),
            "risk": "HIGH",
            "summary": f"Send Gmail to {to_clean}\nSubject: {subject}\nBody: {body[:140]}",
        }

        if not confirmed:
            return WorkspaceResult(
                ok=False,
                requires_confirmation=True,
                message=f"Please confirm sending email to {to_clean} with subject '{subject}'.",
                pending_action=pending_payload,
            )

        if permission_manager is not None:
            dec = permission_manager.authorize_pending_action(
                pending_payload,
                approval_token=approval_token,
                mission_id="UI-DIRECT",
                action_id="GMAIL-SEND",
                consume=True,
            )
            if not dec.allowed:
                return WorkspaceResult(ok=False, requires_confirmation=dec.requires_approval, message=dec.reason)

        try:
            service = self._build_service("gmail", "v1")
            email_msg = EmailMessage()
            email_msg["To"] = to_clean
            email_msg["Subject"] = subject.strip() or "Message from J.A.R.V.I.S."
            email_msg.set_content(body.strip())
            raw = base64.urlsafe_b64encode(email_msg.as_bytes()).decode("ascii")
            service.users().messages().send(userId="me", body={"raw": raw}).execute()
            return WorkspaceResult(ok=True, message=f"Email sent to {to_clean}, sir.")
        except Exception as exc:
            return WorkspaceResult(ok=False, message=f"Failed to send email: {sanitize_secret_text(str(exc))}")

    # ── Google Calendar Operations ────────────────────────────────────────

    def list_upcoming_events(self, max_results: int = 6) -> WorkspaceResult:
        try:
            service = self._build_service("calendar", "v3")
            now_iso = datetime.now(timezone.utc).isoformat()
            events_res = (
                service.events()
                .list(
                    calendarId="primary",
                    timeMin=now_iso,
                    maxResults=max_results,
                    singleEvents=True,
                    orderBy="startTime",
                )
                .execute()
            )
            items = events_res.get("items") or []
            if not items:
                return WorkspaceResult(ok=True, message="No upcoming events found on your Google Calendar, sir.")

            lines: list[str] = []
            for ev in items:
                start = ev.get("start", {}).get("dateTime") or ev.get("start", {}).get("date") or ""
                lines.append(f"{start[:16].replace('T', ' ')} — {ev.get('summary', 'Untitled')}")
            return WorkspaceResult(ok=True, message="Google Calendar — " + " | ".join(lines))
        except Exception as exc:
            return WorkspaceResult(ok=False, message=f"Google Calendar error: {sanitize_secret_text(str(exc))}")

    def create_calendar_event(
        self,
        title: str,
        event_date: str,
        event_time: str = "10:00",
        duration_minutes: int = 60,
    ) -> WorkspaceResult:
        try:
            from datetime import timedelta

            start_dt = datetime.strptime(f"{event_date.strip()} {event_time.strip()}", "%Y-%m-%d %H:%M")
            end_dt = start_dt + timedelta(minutes=duration_minutes)
            tz_offset = datetime.now().astimezone().strftime("%z")
            tz_fmt = f"{tz_offset[:3]}:{tz_offset[3:]}" if len(tz_offset) == 5 else "+05:30"

            service = self._build_service("calendar", "v3")
            body = {
                "summary": title.strip(),
                "start": {"dateTime": start_dt.strftime("%Y-%m-%dT%H:%M:00") + tz_fmt},
                "end": {"dateTime": end_dt.strftime("%Y-%m-%dT%H:%M:00") + tz_fmt},
            }
            service.events().insert(calendarId="primary", body=body).execute()
            return WorkspaceResult(
                ok=True,
                message=f"Added '{title}' to Google Calendar on {event_date} at {event_time}, sir.",
            )
        except Exception as exc:
            return WorkspaceResult(ok=False, message=f"Failed to create Google Calendar event: {sanitize_secret_text(str(exc))}")
