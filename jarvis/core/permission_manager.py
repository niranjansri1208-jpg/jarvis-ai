"""Centralized Permission Manager & Trusted Human Approval Boundary for J.A.R.V.I.S. 2.4.

Security architecture & documented limitations:
1. Never trusts a caller-provided Boolean (e.g. `ui_dialog_verified=True`) or a caller-provided
   `granted_by` identity string as proof of human approval.
2. Human approval attestation (`TrustedHumanApprovalAuthority.attest_from_ui_interaction`) enforces:
   - Execution strictly on the bound Qt UI main thread (`ui_thread_id == threading.get_ident()`),
     preventing background workers, AI planners, and mission threads from generating receipts.
   - A structured `UIInteractionProof` bound to the active UI confirmation dialog and exact challenge.
   - Short-lived, single-use `ApprovalChallenge` nonces bound to exact
     `(mission_id, action_id, action_type, scope, canonical_args_hash)`.
   - Optional out-of-process OS approval broker callback (`os_approval_verifier`) for OS-level isolation.
3. LIMITATION (In-Process Python Boundary):
   An in-process Python UI shares the same OS address space as the rest of the Python interpreter
   and therefore is NOT a cryptographically isolated security boundary against arbitrary same-process
   code execution or memory inspection. For high-assurance environments, deploy an out-of-process
   OS confirmation broker via `os_approval_verifier` / OS privilege separation.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Optional

logger = logging.getLogger("jarvis.permissions")


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


# Deterministic server-side risk registry (cannot be overridden by AI output)
ACTION_RISK_MAP: dict[str, RiskLevel] = {
    "get_weather": RiskLevel.LOW,
    "get_time": RiskLevel.LOW,
    "calculate": RiskLevel.LOW,
    "system_status": RiskLevel.LOW,
    "list_tasks": RiskLevel.LOW,
    "list_notes": RiskLevel.LOW,
    "list_calendar": RiskLevel.LOW,
    "search_google": RiskLevel.LOW,
    "inspect_screen": RiskLevel.LOW,
    "ocr_screen": RiskLevel.LOW,
    "open_app": RiskLevel.LOW,
    "wait": RiskLevel.LOW,
    "done": RiskLevel.LOW,
    "add_task": RiskLevel.MEDIUM,
    "add_note": RiskLevel.MEDIUM,
    "add_reminder": RiskLevel.MEDIUM,
    "file_create": RiskLevel.MEDIUM,
    "file_edit": RiskLevel.MEDIUM,
    "file_create_folder": RiskLevel.MEDIUM,
    "file_move": RiskLevel.MEDIUM,
    "change_setting": RiskLevel.MEDIUM,
    "usb_memory_backup": RiskLevel.MEDIUM,
    "gui_click": RiskLevel.HIGH,
    "gui_double_click": RiskLevel.HIGH,
    "gui_type": RiskLevel.HIGH,
    "gui_hotkey": RiskLevel.HIGH,
    "gui_scroll": RiskLevel.HIGH,
    "send_email": RiskLevel.HIGH,
    "gmail_send": RiskLevel.HIGH,
    "submit_form": RiskLevel.HIGH,
    "file_delete": RiskLevel.HIGH,
    "file_overwrite": RiskLevel.HIGH,
    "open_file": RiskLevel.HIGH,
    "shell_command": RiskLevel.HIGH,
    "power_action": RiskLevel.HIGH,
    "security_change": RiskLevel.HIGH,
    "admin_command": RiskLevel.HIGH,
    "open_executable": RiskLevel.HIGH,
    "autonomous_visual": RiskLevel.HIGH,
    "shopping_checkout": RiskLevel.HIGH,
}


@dataclass
class ApprovalChallenge:
    """Short-lived, single-use cryptographic challenge bound to exact mission, action, scope, and arguments."""

    challenge_id: str
    nonce: str
    mission_id: str
    action_id: str
    action_type: str
    scope: str
    args_hash: str
    expires_at_monotonic: float
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    used: bool = False


@dataclass(frozen=True)
class UIInteractionProof:
    """Structured proof emitted exclusively by the UI confirmation dialog's user-click handler."""

    dialog_token: str
    challenge_id: str
    ui_thread_id: int
    clicked_at_monotonic: float
    source_widget: str = "ConfirmationDialog"


@dataclass(frozen=True)
class HumanApprovalReceipt:
    """HMAC-SHA256 signed receipt proving the bound UI interaction attested a specific ApprovalChallenge."""

    challenge_id: str
    nonce: str
    mission_id: str
    action_id: str
    action_type: str
    scope: str
    args_hash: str
    signature: str
    issued_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


class TrustedHumanApprovalAuthority:
    """UI-thread-bound cryptographic approval signer held exclusively by the Qt UI confirmation layer.

    Enforces:
    - Main UI thread affinity (`threading.get_ident() == self._ui_thread_id`)
    - Dialog-scoped `UIInteractionProof` (never accepts a bare `ui_dialog_verified=True` Boolean)
    - Optional out-of-process OS confirmation broker (`os_approval_verifier`)
    """

    def __init__(
        self,
        ui_thread_id: Optional[int] = None,
        os_approval_verifier: Optional[Callable[[ApprovalChallenge], bool]] = None,
    ) -> None:
        self._ui_secret: bytes = secrets.token_bytes(32)
        self._ui_thread_id: int = ui_thread_id if ui_thread_id is not None else threading.get_ident()
        self._os_approval_verifier = os_approval_verifier
        self._lock = threading.Lock()
        self._active_dialog_tokens: dict[str, str] = {}  # dialog_token -> challenge_id

    @property
    def ui_thread_id(self) -> int:
        return self._ui_thread_id

    def begin_ui_dialog_session(self, challenge: ApprovalChallenge) -> str:
        """Register an active UI confirmation dialog session on the bound UI thread and return a one-time dialog_token."""
        if threading.get_ident() != self._ui_thread_id:
            raise PermissionError(
                "Unauthorized UI session: confirmation dialogs may only be initiated on the bound UI main thread."
            )
        if not isinstance(challenge, ApprovalChallenge) or challenge.used:
            raise PermissionError("Invalid or already-used approval challenge.")
        if time.monotonic() > challenge.expires_at_monotonic:
            raise PermissionError("Approval challenge has expired.")
        dialog_token = f"UIDLG-{secrets.token_urlsafe(18)}"
        with self._lock:
            self._active_dialog_tokens[dialog_token] = challenge.challenge_id
        return dialog_token

    def create_interaction_proof(
        self,
        dialog_token: str,
        challenge: ApprovalChallenge,
        source_widget: str = "ConfirmationDialog",
    ) -> UIInteractionProof:
        """Create a UIInteractionProof inside the UI dialog's click handler on the bound UI thread."""
        cur_tid = threading.get_ident()
        if cur_tid != self._ui_thread_id:
            raise PermissionError("UI interaction proof cannot be created from a background worker thread.")
        return UIInteractionProof(
            dialog_token=dialog_token,
            challenge_id=challenge.challenge_id,
            ui_thread_id=cur_tid,
            clicked_at_monotonic=time.monotonic(),
            source_widget=source_widget,
        )

    def _compute_signature(
        self,
        challenge_id: str,
        nonce: str,
        mission_id: str,
        action_id: str,
        action_type: str,
        scope: str,
        args_hash: str,
    ) -> str:
        payload = (
            f"{challenge_id}|{nonce}|{mission_id}|{action_id}|{action_type}|{scope}|{args_hash}|HUMAN_UI_INTERACTION"
        ).encode("utf-8")
        return hmac.new(self._ui_secret, payload, hashlib.sha256).hexdigest()

    def attest_from_ui_interaction(
        self,
        challenge: ApprovalChallenge,
        proof: UIInteractionProof,
    ) -> HumanApprovalReceipt:
        """Attest a challenge strictly from a verified UI-thread dialog interaction (no bare Booleans)."""
        cur_tid = threading.get_ident()
        if cur_tid != self._ui_thread_id:
            raise PermissionError(
                "Background workers, AI planners, and non-UI threads cannot attest human approval receipts."
            )
        if not isinstance(challenge, ApprovalChallenge):
            raise PermissionError("Invalid approval challenge object.")
        if not isinstance(proof, UIInteractionProof):
            raise PermissionError("Invalid UI interaction proof; bare Booleans are never accepted.")
        if proof.ui_thread_id != self._ui_thread_id or proof.challenge_id != challenge.challenge_id:
            raise PermissionError("UI interaction proof does not match the bound UI thread or challenge.")
        if challenge.used:
            raise PermissionError("Approval challenge has already been used.")
        if time.monotonic() > challenge.expires_at_monotonic:
            raise PermissionError("Approval challenge has expired.")

        with self._lock:
            bound_cid = self._active_dialog_tokens.pop(proof.dialog_token, None)
        if bound_cid != challenge.challenge_id:
            raise PermissionError("Forged, expired, or already-consumed UI dialog session token.")

        if self._os_approval_verifier is not None:
            if not bool(self._os_approval_verifier(challenge)):
                raise PermissionError("Out-of-process OS approval broker denied authorization.")

        sig = self._compute_signature(
            challenge.challenge_id,
            challenge.nonce,
            challenge.mission_id,
            challenge.action_id,
            challenge.action_type,
            challenge.scope,
            challenge.args_hash,
        )
        return HumanApprovalReceipt(
            challenge_id=challenge.challenge_id,
            nonce=challenge.nonce,
            mission_id=challenge.mission_id,
            action_id=challenge.action_id,
            action_type=challenge.action_type,
            scope=challenge.scope,
            args_hash=challenge.args_hash,
            signature=sig,
        )

    def attest_approval(self, challenge: ApprovalChallenge, ui_dialog_verified: Any = False) -> HumanApprovalReceipt:
        """Deprecated Boolean API — strictly fails closed in J.A.R.V.I.S. 2.4."""
        raise PermissionError(
            "Caller-provided Boolean `ui_dialog_verified` is disabled in J.A.R.V.I.S. 2.4. "
            "Use begin_ui_dialog_session() + create_interaction_proof() + attest_from_ui_interaction() on the UI thread."
        )

    def verify_receipt(self, receipt: HumanApprovalReceipt, challenge: ApprovalChallenge) -> bool:
        """Verify HMAC-SHA256 signature and exact mission/action/scope/argument binding."""
        if not isinstance(receipt, HumanApprovalReceipt) or not isinstance(challenge, ApprovalChallenge):
            return False
        if (
            receipt.challenge_id != challenge.challenge_id
            or not hmac.compare_digest(receipt.nonce, challenge.nonce)
            or receipt.mission_id != challenge.mission_id
            or receipt.action_id != challenge.action_id
            or receipt.action_type != challenge.action_type
            or receipt.scope != challenge.scope
            or not hmac.compare_digest(receipt.args_hash, challenge.args_hash)
        ):
            return False
        expected = self._compute_signature(
            challenge.challenge_id,
            challenge.nonce,
            challenge.mission_id,
            challenge.action_id,
            challenge.action_type,
            challenge.scope,
            challenge.args_hash,
        )
        return hmac.compare_digest(receipt.signature, expected)


@dataclass(frozen=True)
class PermissionDecision:
    allowed: bool
    requires_approval: bool
    risk: RiskLevel
    reason: str
    approval_key: str = ""
    code: str = "OK"


@dataclass
class ApprovalGrant:
    token: str
    signature: str
    approval_key: str
    mission_id: str
    action_id: str
    action_type: str
    scope: str
    args_hash: str
    challenge_id: str
    expires_at_monotonic: float
    granted_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    consumed: bool = False
    revoked: bool = False


class PermissionManager:
    """Centralized, fail-closed authorization engine with UI-thread-bound challenge-response."""

    def __init__(self, ui_authority: Optional[TrustedHumanApprovalAuthority] = None) -> None:
        self._lock = threading.RLock()
        self._hmac_secret: bytes = secrets.token_bytes(32)
        self._ui_authority: Optional[TrustedHumanApprovalAuthority] = ui_authority
        self._challenges: dict[str, ApprovalChallenge] = {}
        self._grants_by_token: dict[str, ApprovalGrant] = {}
        self._latest_token_by_key: dict[str, str] = {}
        self._audit_log: list[dict[str, Any]] = []

    def register_ui_authority(self, authority: TrustedHumanApprovalAuthority) -> None:
        """Bind the single trusted UI approval authority (write-once; cannot be replaced at runtime)."""
        if not isinstance(authority, TrustedHumanApprovalAuthority):
            raise PermissionError("Authority must be an instance of TrustedHumanApprovalAuthority.")
        with self._lock:
            if self._ui_authority is not None:
                raise PermissionError("Trusted UI authority is already bound and cannot be replaced.")
            self._ui_authority = authority

    def create_trusted_ui_authority(
        self,
        os_approval_verifier: Optional[Callable[[ApprovalChallenge], bool]] = None,
    ) -> TrustedHumanApprovalAuthority:
        """Create and bind the single trusted UI approval authority bound to the current UI main thread."""
        auth = TrustedHumanApprovalAuthority(
            ui_thread_id=threading.get_ident(),
            os_approval_verifier=os_approval_verifier,
        )
        self.register_ui_authority(auth)
        return auth

    @property
    def has_trusted_ui_authority(self) -> bool:
        with self._lock:
            return self._ui_authority is not None

    @staticmethod
    def canonical_args_hash(arguments: dict[str, Any]) -> str:
        encoded = json.dumps(arguments, sort_keys=True, ensure_ascii=True, separators=(",", ":"), default=str)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()[:32]

    @staticmethod
    def build_approval_key(mission_id: str, action_id: str, action_type: str, args_hash: str) -> str:
        return f"{mission_id}:{action_id}:{action_type}:{args_hash}"

    def _sign_token(self, token: str, approval_key: str, scope: str, challenge_id: str, expires_at: float) -> str:
        payload = f"{token}|{approval_key}|{scope}|{challenge_id}|{expires_at:.6f}".encode("utf-8")
        return hmac.new(self._hmac_secret, payload, hashlib.sha256).hexdigest()

    def classify_risk(self, action_type: str, arguments: dict[str, Any]) -> RiskLevel:
        atype = action_type.strip().lower()
        base = ACTION_RISK_MAP.get(atype, RiskLevel.HIGH)

        serialized = json.dumps(arguments, sort_keys=True, default=str).lower()
        if any(
            tok in serialized
            for tok in ("delete", "overwrite", "password", "token", "keyring", ".exe", ".bat", ".ps1", ".cmd", "shutdown", "restart")
        ):
            return RiskLevel.HIGH
        return base

    def compute_scope(self, action_type: str, arguments: dict[str, Any]) -> str:
        atype = action_type.strip().lower()
        risk = self.classify_risk(atype, arguments)
        return f"{risk.value}:{atype}"

    def create_approval_challenge(
        self,
        mission_id: str,
        action_id: str,
        action_type: str,
        arguments: dict[str, Any],
        ttl_seconds: float = 45.0,
    ) -> ApprovalChallenge:
        """Issue a short-lived, single-use cryptographic challenge bound to exact mission/action/scope/arguments."""
        atype = action_type.strip().lower()
        if atype not in ACTION_RISK_MAP:
            raise PermissionError(f"Cannot create approval challenge for unregistered action type '{atype}'.")

        args_hash = self.canonical_args_hash(arguments)
        scope = self.compute_scope(atype, arguments)
        challenge = ApprovalChallenge(
            challenge_id=f"CHG-{secrets.token_urlsafe(16)}",
            nonce=secrets.token_urlsafe(24),
            mission_id=mission_id,
            action_id=action_id,
            action_type=atype,
            scope=scope,
            args_hash=args_hash,
            expires_at_monotonic=time.monotonic() + max(0.01, min(120.0, float(ttl_seconds))),
        )
        with self._lock:
            self._challenges[challenge.challenge_id] = challenge
        return challenge

    def grant_authenticated_approval(
        self,
        receipt: HumanApprovalReceipt,
        ttl_seconds: float = 45.0,
    ) -> str:
        """Verify a UI-signed HumanApprovalReceipt atomically and mint a single-use APR-... approval token."""
        if not isinstance(receipt, HumanApprovalReceipt):
            self._log("DENIED_SPOOFED_CALLBACK", "UNKNOWN", "UNKNOWN", "unknown", RiskLevel.HIGH, "Non-receipt approval object rejected")
            raise PermissionError("Fabricated or non-authenticated approval result rejected.")

        with self._lock:
            if self._ui_authority is None:
                self._log(
                    "DENIED_NO_UI_AUTHORITY",
                    receipt.mission_id,
                    receipt.action_id,
                    receipt.action_type,
                    RiskLevel.HIGH,
                    "No trusted UI authority registered (fail closed)",
                )
                raise PermissionError("No trusted UI approval authority is registered; failing closed.")

            challenge = self._challenges.get(receipt.challenge_id)
            if challenge is None:
                self._log(
                    "DENIED_FORGED_UI_IDENTITY",
                    receipt.mission_id,
                    receipt.action_id,
                    receipt.action_type,
                    RiskLevel.HIGH,
                    "Unknown or fabricated approval challenge ID",
                )
                raise PermissionError("Unknown or fabricated approval challenge ID.")

            if challenge.used:
                self._log(
                    "DENIED_CHALLENGE_REUSED",
                    challenge.mission_id,
                    challenge.action_id,
                    challenge.action_type,
                    RiskLevel.HIGH,
                    "Approval challenge replay blocked",
                )
                raise PermissionError("Approval challenge was already consumed; replay blocked.")

            if time.monotonic() > challenge.expires_at_monotonic:
                challenge.used = True
                self._log(
                    "DENIED_CHALLENGE_EXPIRED",
                    challenge.mission_id,
                    challenge.action_id,
                    challenge.action_type,
                    RiskLevel.HIGH,
                    "Approval challenge expired",
                )
                raise PermissionError("Approval challenge has expired.")

            if not self._ui_authority.verify_receipt(receipt, challenge):
                self._log(
                    "DENIED_FORGED_UI_IDENTITY",
                    challenge.mission_id,
                    challenge.action_id,
                    challenge.action_type,
                    RiskLevel.HIGH,
                    "Invalid UI cryptographic signature or field/scope mismatch",
                )
                raise PermissionError("Forged or invalid UI approval receipt signature.")

            challenge.used = True
            key = self.build_approval_key(
                challenge.mission_id,
                challenge.action_id,
                challenge.action_type,
                challenge.args_hash,
            )
            token = f"APR-{secrets.token_urlsafe(24)}"
            expires_at = time.monotonic() + max(0.01, min(300.0, float(ttl_seconds)))
            signature = self._sign_token(token, key, challenge.scope, challenge.challenge_id, expires_at)

            grant = ApprovalGrant(
                token=token,
                signature=signature,
                approval_key=key,
                mission_id=challenge.mission_id,
                action_id=challenge.action_id,
                action_type=challenge.action_type,
                scope=challenge.scope,
                args_hash=challenge.args_hash,
                challenge_id=challenge.challenge_id,
                expires_at_monotonic=expires_at,
            )
            self._grants_by_token[token] = grant
            self._latest_token_by_key[key] = token
            self._log(
                "APPROVAL_GRANTED",
                challenge.mission_id,
                challenge.action_id,
                challenge.action_type,
                RiskLevel.HIGH,
                f"Authenticated UI receipt verified (scope={challenge.scope}); single-use token minted",
            )
            return token

    def grant_approval(
        self,
        mission_id: str,
        action_id: str,
        action_type: str,
        arguments: dict[str, Any],
        granted_by: str = "user",
        ttl_seconds: float = 45.0,
        receipt: Optional[HumanApprovalReceipt] = None,
    ) -> str:
        """Fail-closed approval minting: requires a valid UI-signed HumanApprovalReceipt."""
        if receipt is None:
            self._log(
                "DENIED_FORGED_UI_IDENTITY",
                mission_id,
                action_id,
                action_type,
                RiskLevel.HIGH,
                f"Rejected unauthenticated grant_approval(granted_by='{granted_by}') without signed UI receipt",
            )
            raise PermissionError(
                "Unauthenticated approval rejected: caller-supplied identity strings cannot establish human authorization."
            )

        expected_hash = self.canonical_args_hash(arguments)
        atype = action_type.strip().lower()
        expected_scope = self.compute_scope(atype, arguments)
        if (
            receipt.mission_id != mission_id
            or receipt.action_id != action_id
            or receipt.action_type != atype
            or receipt.scope != expected_scope
            or not hmac.compare_digest(receipt.args_hash, expected_hash)
        ):
            self._log("DENIED_MISMATCH", mission_id, action_id, atype, RiskLevel.HIGH, "Receipt does not match requested action/scope/arguments")
            raise PermissionError("HumanApprovalReceipt does not match the specified mission, action, scope, and arguments.")
        return self.grant_authenticated_approval(receipt, ttl_seconds=ttl_seconds)

    def revoke_approval(self, token: str, reason: str = "Revoked by user or system") -> bool:
        with self._lock:
            grant = self._grants_by_token.get(token)
            if grant is None:
                return False
            grant.revoked = True
            self._log("APPROVAL_REVOKED", grant.mission_id, grant.action_id, grant.action_type, RiskLevel.HIGH, reason)
            return True

    def revoke_mission_approvals(self, mission_id: str, reason: str = "Mission ended or cancelled") -> int:
        with self._lock:
            count = 0
            for grant in self._grants_by_token.values():
                if grant.mission_id == mission_id and not grant.revoked:
                    grant.revoked = True
                    count += 1
            for ch in self._challenges.values():
                if ch.mission_id == mission_id and not ch.used:
                    ch.used = True
            if count:
                self._log("MISSION_APPROVALS_REVOKED", mission_id, "*", "*", RiskLevel.HIGH, f"{reason} ({count} token(s))")
            return count

    def _validate_grant_locked(
        self,
        grant: ApprovalGrant,
        mission_id: str,
        action_id: str,
        atype: str,
        scope: str,
        args_hash: str,
        risk: RiskLevel,
        consume_approval: bool,
    ) -> PermissionDecision:
        expected_key = self.build_approval_key(mission_id, action_id, atype, args_hash)

        expected_sig = self._sign_token(grant.token, grant.approval_key, grant.scope, grant.challenge_id, grant.expires_at_monotonic)
        if not hmac.compare_digest(grant.signature, expected_sig):
            self._log("DENIED_INVALID_SIGNATURE", mission_id, action_id, atype, risk, "Token signature mismatch")
            return PermissionDecision(False, True, risk, "Approval token integrity check failed.", expected_key, "DENIED_INVALID_TOKEN")

        if (
            grant.mission_id != mission_id
            or grant.action_id != action_id
            or grant.action_type != atype
            or grant.scope != scope
            or not hmac.compare_digest(grant.args_hash, args_hash)
        ):
            self._log("DENIED_MISMATCH", mission_id, action_id, atype, risk, "Token bound to different mission/action/scope/arguments")
            return PermissionDecision(False, True, risk, "Approval token does not match this exact mission, action, scope, and arguments.", expected_key, "DENIED_MISMATCH")

        if grant.revoked:
            self._log("DENIED_REVOKED", mission_id, action_id, atype, risk, "Approval token was revoked")
            return PermissionDecision(False, True, risk, f"Approval for '{atype}' was revoked; fresh explicit user approval required.", expected_key, "DENIED_REVOKED")

        if grant.consumed:
            self._log("DENIED_REUSED", mission_id, action_id, atype, risk, "Approval token replay blocked")
            return PermissionDecision(False, True, risk, f"Approval for '{atype}' was already used; replay blocked.", expected_key, "DENIED_REUSED")

        if time.monotonic() > grant.expires_at_monotonic:
            grant.revoked = True
            self._log("DENIED_EXPIRED", mission_id, action_id, atype, risk, "Approval token expired")
            return PermissionDecision(False, True, risk, f"Approval for '{atype}' has expired; fresh explicit user approval required.", expected_key, "DENIED_EXPIRED")

        if consume_approval:
            grant.consumed = True
        self._log("ALLOWED_APPROVED", mission_id, action_id, atype, risk, "Valid authenticated user approval verified")
        return PermissionDecision(True, False, risk, "Verified authenticated cryptographic user approval for exact action, scope, and arguments.", expected_key, "ALLOWED_APPROVED")

    def evaluate(
        self,
        mission_id: str,
        action_id: str,
        action_type: str,
        arguments: dict[str, Any],
        consume_approval: bool = False,
        approval_token: Optional[str] = None,
    ) -> PermissionDecision:
        atype = action_type.strip().lower()
        if atype not in ACTION_RISK_MAP:
            self._log("DENIED_UNKNOWN", mission_id, action_id, atype, RiskLevel.HIGH, "Unknown action type")
            return PermissionDecision(False, False, RiskLevel.HIGH, f"Action type '{atype}' is not in the authorized action registry.", code="DENIED_UNKNOWN")

        risk = self.classify_risk(atype, arguments)
        scope = self.compute_scope(atype, arguments)
        args_hash = self.canonical_args_hash(arguments)
        key = self.build_approval_key(mission_id, action_id, atype, args_hash)

        if risk != RiskLevel.HIGH:
            self._log("ALLOWED", mission_id, action_id, atype, risk, f"Auto-authorized ({risk.value})")
            return PermissionDecision(True, False, risk, f"Authorized ({risk.value} risk).", key, "ALLOWED")

        with self._lock:
            if approval_token is not None:
                grant = self._grants_by_token.get(approval_token)
                if grant is None:
                    self._log("DENIED_INVALID_TOKEN", mission_id, action_id, atype, risk, "Unknown or forged approval token")
                    return PermissionDecision(False, True, risk, "Invalid or unknown approval token.", key, "DENIED_INVALID_TOKEN")
                return self._validate_grant_locked(grant, mission_id, action_id, atype, scope, args_hash, risk, consume_approval)

            latest_tok = self._latest_token_by_key.get(key)
            if latest_tok is not None:
                grant = self._grants_by_token.get(latest_tok)
                if grant is not None:
                    return self._validate_grant_locked(grant, mission_id, action_id, atype, scope, args_hash, risk, consume_approval)

        self._log("REQUIRES_APPROVAL", mission_id, action_id, atype, risk, "High-risk action requires authenticated user approval")
        return PermissionDecision(False, True, risk, f"Authenticated UI user approval required for HIGH-risk action '{atype}'.", key, "REQUIRES_APPROVAL")

    @staticmethod
    def map_pending_action(pending_action: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        kind = str(pending_action.get("type", "")).strip().lower()
        action_map = {
            "power": "power_action",
            "shell": "shell_command",
            "gmail_send": "gmail_send",
            "open_file": "open_file",
            "usb_memory_backup": "usb_memory_backup",
            "autonomous_visual": "autonomous_visual",
            "shopping_checkout": "shopping_checkout",
        }
        if kind == "file":
            op = str(pending_action.get("operation", "")).strip().lower()
            atype = {
                "delete": "file_delete",
                "edit": "file_overwrite",
                "create_file": "file_create",
                "create_folder": "file_create_folder",
                "move": "file_move",
            }.get(op, "file_overwrite")
        else:
            atype = action_map.get(kind, kind)
        bound_args = {k: v for k, v in pending_action.items() if k not in ("summary", "risk", "approval_token")}
        return atype, bound_args

    def authorize_pending_action(
        self,
        pending_action: dict[str, Any],
        approval_token: Optional[str],
        mission_id: str = "UI-DIRECT",
        action_id: str = "PENDING-1",
        consume: bool = True,
    ) -> PermissionDecision:
        atype, bound_args = self.map_pending_action(pending_action)
        if not approval_token:
            return PermissionDecision(False, True, RiskLevel.HIGH, f"Explicit cryptographic user approval token required for pending '{atype}' action.", code="REQUIRES_APPROVAL")
        return self.evaluate(
            mission_id=mission_id,
            action_id=action_id,
            action_type=atype,
            arguments=bound_args,
            consume_approval=consume,
            approval_token=approval_token,
        )

    def _log(
        self,
        event: str,
        mission_id: str,
        action_id: str,
        action_type: str,
        risk: RiskLevel,
        detail: str,
    ) -> None:
        entry = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "event": event,
            "mission_id": mission_id,
            "action_id": action_id,
            "action_type": action_type,
            "risk": risk.value,
            "detail": detail,
        }
        with self._lock:
            self._audit_log.append(entry)
            if len(self._audit_log) > 500:
                self._audit_log = self._audit_log[-500:]
        logger.info("perm=%s mission=%s action=%s risk=%s", event, mission_id, action_type, risk.value)

    def get_audit_log(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._audit_log)
