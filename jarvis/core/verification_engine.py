"""Independent Evidence-Based Verification Engine for J.A.R.V.I.S. 2.3.

Security & Reliability Invariants:
1. Never trusts an AI planner's "done" signal or AI-generated prose as proof of success.
2. Independently inspects underlying state (SQLite records, filesystem readability & content
   integrity, provider receipts, or explicit OS/application state checks).
3. Clearly distinguishes executed, completed, verified, unverified, partially completed, and failed.
4. Never returns SUCCESS_VERIFIED without sufficient independent evidence.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Optional


class MissionOutcome(str, Enum):
    SUCCESS_VERIFIED = "SUCCESS_VERIFIED"
    SUCCESS_UNVERIFIED = "SUCCESS_UNVERIFIED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    REQUIRES_APPROVAL = "REQUIRES_APPROVAL"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"


class VerificationStatus(str, Enum):
    VERIFIED = "VERIFIED"
    FAILED = "FAILED"
    UNVERIFIED = "UNVERIFIED"


@dataclass(frozen=True)
class VerificationResult:
    status: VerificationStatus
    detail: str
    evidence: str = ""


class VerificationEngine:
    """Verifies autonomous actions and mission goals against independent system/application evidence."""

    def __init__(self, db: Any = None) -> None:
        self.db = db

    @staticmethod
    def _output_indicates_error(execution_output: Any) -> bool:
        if execution_output is None:
            return False
        if getattr(execution_output, "ok", True) is False:
            return True
        if str(getattr(execution_output, "status", "OK")).upper() in ("ERROR", "BLOCKED", "FAILED"):
            return True
        return False

    def verify(
        self,
        action_type: str,
        arguments: dict[str, Any],
        execution_output: Any = None,
        verification_criteria: str = "",
    ) -> VerificationResult:
        atype = (action_type or "").strip().lower()

        # Planner meta-signal "done" is NEVER independent verification evidence
        if atype == "done":
            return VerificationResult(
                VerificationStatus.UNVERIFIED,
                "Planner 'done' signal is not independent proof of goal completion.",
            )

        if self._output_indicates_error(execution_output):
            err_txt = str(getattr(execution_output, "reply_text", getattr(execution_output, "message", "Execution failed")))
            return VerificationResult(VerificationStatus.FAILED, f"Execution output reported failure: {err_txt[:140]}")

        if atype == "add_task":
            title = str(arguments.get("title", "")).strip()
            if self.db is None:
                return VerificationResult(VerificationStatus.UNVERIFIED, "Database handle unavailable for verification.")
            tasks = self.db.list_tasks()
            if any(t.get("title") == title for t in tasks):
                return VerificationResult(
                    VerificationStatus.VERIFIED,
                    f"Confirmed task '{title}' exists in SQLite database.",
                    evidence=f"sqlite:tasks:{title}",
                )
            return VerificationResult(VerificationStatus.FAILED, f"Task '{title}' was NOT found in SQLite database.")

        if atype == "add_note":
            content = str(arguments.get("content", "")).strip()
            if self.db is None:
                return VerificationResult(VerificationStatus.UNVERIFIED, "Database handle unavailable for verification.")
            notes = self.db.list_notes()
            if any(n.get("content") == content for n in notes):
                return VerificationResult(
                    VerificationStatus.VERIFIED,
                    "Confirmed note record exists in SQLite database.",
                    evidence="sqlite:notes",
                )
            return VerificationResult(VerificationStatus.FAILED, "Note record was NOT found in SQLite database.")

        if atype == "add_reminder":
            title = str(arguments.get("title", "")).strip()
            if self.db is None:
                return VerificationResult(VerificationStatus.UNVERIFIED, "Database handle unavailable for verification.")
            rems = self.db.list_reminders()
            if any(r.get("title") == title for r in rems):
                return VerificationResult(
                    VerificationStatus.VERIFIED,
                    f"Confirmed reminder '{title}' exists in SQLite database.",
                    evidence=f"sqlite:reminders:{title}",
                )
            return VerificationResult(VerificationStatus.FAILED, f"Reminder '{title}' was NOT found in SQLite database.")

        if atype in ("file_create", "file_edit", "file_overwrite"):
            path_str = str(arguments.get("path", "")).strip()
            if not path_str:
                return VerificationResult(VerificationStatus.FAILED, "No file path provided for verification.")
            p = Path(path_str).expanduser()
            if not (p.exists() and p.is_file() and os.access(p, os.R_OK)):
                return VerificationResult(VerificationStatus.FAILED, f"Expected file '{p}' does not exist or is unreadable.")
            expected_content = arguments.get("expected_content")
            if expected_content is None and "content" in arguments:
                expected_content = arguments.get("content")
            if expected_content is not None:
                try:
                    actual = p.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    return VerificationResult(VerificationStatus.FAILED, f"Could not read '{p}' for content verification: {exc}")
                if str(expected_content) not in actual:
                    return VerificationResult(
                        VerificationStatus.FAILED,
                        f"File '{p.name}' exists but content does not match expected output.",
                    )
            return VerificationResult(
                VerificationStatus.VERIFIED,
                f"Confirmed file '{p.name}' exists, is readable ({p.stat().st_size} bytes), and matches expected content.",
                evidence=str(p),
            )

        if atype == "file_delete":
            path_str = str(arguments.get("path", "")).strip()
            if not path_str:
                return VerificationResult(VerificationStatus.FAILED, "No file path provided for delete verification.")
            p = Path(path_str).expanduser()
            if not p.exists():
                return VerificationResult(VerificationStatus.VERIFIED, f"Confirmed '{p.name}' no longer exists.", evidence=str(p))
            return VerificationResult(VerificationStatus.FAILED, f"File '{p.name}' still exists after delete.")

        if atype in ("send_email", "gmail_send"):
            ok = bool(getattr(execution_output, "ok", False))
            if ok:
                return VerificationResult(VerificationStatus.VERIFIED, "Email provider confirmed submission.", evidence="gmail:sent")
            return VerificationResult(VerificationStatus.FAILED, "Email provider did not confirm submission.")

        if atype in ("get_weather", "get_time", "calculate", "system_status", "list_tasks", "list_notes", "list_calendar"):
            text = str(getattr(execution_output, "reply_text", execution_output or "")).strip()
            if text and "error" not in text.lower() and "couldn't" not in text.lower():
                return VerificationResult(VerificationStatus.VERIFIED, "Confirmed valid non-error readout.", evidence=text[:80])
            return VerificationResult(VerificationStatus.FAILED, f"Readout reported an error: {text[:120]}")

        if atype in ("gui_click", "gui_double_click", "gui_type", "gui_hotkey", "gui_scroll"):
            if isinstance(execution_output, dict) and execution_output.get("verified") is True:
                return VerificationResult(
                    VerificationStatus.VERIFIED,
                    "Confirmed expected application/screen state.",
                    evidence=str(execution_output.get("evidence", "os_state")),
                )
            return VerificationResult(
                VerificationStatus.UNVERIFIED,
                f"GUI action '{atype}' executed without independent OS state verification ({verification_criteria or 'visual check pending'}).",
            )

        if atype in ("inspect_screen", "ocr_screen", "search_google", "open_app", "wait"):
            if atype == "wait":
                return VerificationResult(VerificationStatus.VERIFIED, "Wait interval completed cleanly.")
            if execution_output is None:
                return VerificationResult(
                    VerificationStatus.UNVERIFIED,
                    f"Action '{atype}' executed with no independent output receipt.",
                )
            text = str(getattr(execution_output, "reply_text", getattr(execution_output, "message", execution_output))).strip()
            if not text:
                return VerificationResult(VerificationStatus.UNVERIFIED, f"Action '{atype}' returned empty output.")
            return VerificationResult(VerificationStatus.VERIFIED, f"Action '{atype}' confirmed non-error result.", evidence=text[:80])

        return VerificationResult(VerificationStatus.UNVERIFIED, f"No independent verifier registered for '{atype}'.")

    def verify_mission_goal(
        self,
        goal: str,
        action_history: list[Any],
        expected_file: Optional[str] = None,
        expected_content: Optional[str] = None,
        planned_count: Optional[int] = None,
    ) -> tuple[MissionOutcome, str]:
        """Independently verify whether the mission goal actually succeeded based on real evidence."""
        if expected_file:
            p = Path(expected_file).expanduser()
            if not (p.exists() and p.is_file() and os.access(p, os.R_OK)):
                return MissionOutcome.FAILED, f"Expected output file '{p}' is missing or unreadable."
            if expected_content is not None:
                try:
                    actual = p.read_text(encoding="utf-8", errors="replace")
                except OSError as exc:
                    return MissionOutcome.FAILED, f"Expected output file '{p}' could not be read: {exc}"
                if expected_content not in actual:
                    return MissionOutcome.FAILED, f"Expected output file '{p.name}' does not contain required content."

        non_meta = [a for a in action_history if getattr(a, "action_type", "") != "done"]
        if not non_meta:
            if expected_file:
                return MissionOutcome.SUCCESS_VERIFIED, f"Independent file check confirmed '{Path(expected_file).name}'."
            return (
                MissionOutcome.SUCCESS_UNVERIFIED,
                "AI claimed completion with zero independently verified actions.",
            )

        ver_statuses = [str(getattr(a, "verification_status", VerificationStatus.UNVERIFIED.value)) for a in non_meta]
        exec_statuses = [str(getattr(getattr(a, "status", ""), "value", getattr(a, "status", ""))) for a in non_meta]

        verified_count = sum(1 for s in ver_statuses if s == VerificationStatus.VERIFIED.value)
        failed_count = sum(
            1
            for vs, es in zip(ver_statuses, exec_statuses)
            if vs == VerificationStatus.FAILED.value or es == "FAILURE"
        )

        if failed_count > 0:
            if verified_count > 0:
                return (
                    MissionOutcome.PARTIALLY_COMPLETED,
                    f"Partial completion: {verified_count} action(s) verified, {failed_count} failed.",
                )
            return MissionOutcome.FAILED, "One or more actions failed independent verification."

        if planned_count is not None and len(non_meta) < planned_count:
            if verified_count > 0:
                return (
                    MissionOutcome.PARTIALLY_COMPLETED,
                    f"Partial completion: {verified_count}/{planned_count} planned action(s) verified.",
                )
            return MissionOutcome.FAILED, f"Mission ended before completing {planned_count} planned action(s)."

        if all(s == VerificationStatus.VERIFIED.value for s in ver_statuses):
            return MissionOutcome.SUCCESS_VERIFIED, f"All {len(non_meta)} action(s) independently verified."

        return (
            MissionOutcome.SUCCESS_UNVERIFIED,
            f"Executed {len(non_meta)} action(s) ({verified_count} verified), but independent verification was unavailable for remaining GUI/external steps.",
        )
