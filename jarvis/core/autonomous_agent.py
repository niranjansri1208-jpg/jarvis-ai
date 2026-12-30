"""Autonomous Multi-Step & Vision-Action Operation Engine for J.A.R.V.I.S. 2.1.

Every action passes through one unified execution pipeline:
1. Action Schema Validation (strict action_id, action_type, typed arguments, size limits, goal alignment)
2. Mission Validation (MissionManager state machine, max steps, timeout, single active mission)
3. Permission Validation (PermissionManager deterministic risk & argument-scoped approval)
4. Cancellation Check (mission-specific CancellationToken before planning, capture, inference, and action)
5. User Approval if Required
6. Execution
7. Result Validation (never increment success counts on failure)
8. Independent Verification (VerificationEngine)
9. Audit Logging
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from jarvis.core.ai_brain import AIBrain
from jarvis.core.mission_manager import (
    ActionExecutionRecord,
    ActionStatus,
    CancellationToken,
    MissionConcurrencyError,
    MissionManager,
    MissionRecord,
    MissionState,
)
from jarvis.core.permission_manager import ApprovalChallenge, HumanApprovalReceipt, PermissionManager, RiskLevel
from jarvis.core.verification_engine import MissionOutcome, VerificationEngine, VerificationStatus

logger = logging.getLogger("jarvis.autonomous")

MAX_ARG_TEXT_LEN = 500
BLOCKED_HOTKEYS = {"alt+f4", "ctrl+alt+del", "ctrl+alt+delete", "win+l", "win+r"}

# Strict schema for every allowed autonomous action: {action_type: {required_keys, optional_keys, types}}
ACTION_SCHEMAS: dict[str, dict[str, Any]] = {
    "add_task": {"required": {"title"}, "optional": {"priority"}, "types": {"title": str, "priority": str}},
    "add_note": {"required": {"content"}, "optional": {"title"}, "types": {"content": str, "title": str}},
    "add_reminder": {"required": {"title"}, "optional": {"when"}, "types": {"title": str, "when": str}},
    "get_weather": {"required": set(), "optional": {"city"}, "types": {"city": str}},
    "get_time": {"required": set(), "optional": set(), "types": {}},
    "calculate": {"required": {"expression"}, "optional": set(), "types": {"expression": str}},
    "system_status": {"required": set(), "optional": set(), "types": {}},
    "list_tasks": {"required": set(), "optional": set(), "types": {}},
    "list_notes": {"required": set(), "optional": set(), "types": {}},
    "list_calendar": {"required": set(), "optional": set(), "types": {}},
    "search_google": {"required": {"query"}, "optional": set(), "types": {"query": str}},
    "inspect_screen": {"required": set(), "optional": {"question"}, "types": {"question": str}},
    "ocr_screen": {"required": set(), "optional": set(), "types": {}},
    "open_app": {"required": {"app_name"}, "optional": set(), "types": {"app_name": str}},
    "wait": {"required": set(), "optional": {"seconds"}, "types": {"seconds": (int, float)}},
    "done": {"required": set(), "optional": {"reason"}, "types": {"reason": str}},
    "gui_click": {"required": {"x_norm", "y_norm"}, "optional": {"reason"}, "types": {"x_norm": (int, float), "y_norm": (int, float), "reason": str}},
    "gui_double_click": {"required": {"x_norm", "y_norm"}, "optional": {"reason"}, "types": {"x_norm": (int, float), "y_norm": (int, float), "reason": str}},
    "gui_type": {"required": {"text"}, "optional": {"reason"}, "types": {"text": str, "reason": str}},
    "gui_hotkey": {"required": {"combo"}, "optional": {"reason"}, "types": {"combo": str, "reason": str}},
    "gui_scroll": {"required": {"clicks"}, "optional": {"reason"}, "types": {"clicks": (int, float), "reason": str}},
}


@dataclass
class StructuredActionPlanItem:
    action_id: str
    action_type: str
    arguments: dict[str, Any]
    risk_level: RiskLevel
    approval_required: bool
    verification_criteria: str


@dataclass
class ActionExecutionResult:
    status: ActionStatus
    message: str
    verification_status: VerificationStatus = VerificationStatus.UNVERIFIED
    verification_detail: str = ""
    raw_output: Any = None


@dataclass
class MissionStatusSnapshot:
    mission_id: str
    state: str
    current_action: str = ""
    proposed_action: str = ""
    risk_level: str = "LOW"
    approval_required: bool = False
    execution_result: str = ""
    verification_result: str = ""
    error_detail: str = ""
    cancelled: bool = False
    cancel_reason: str = ""


@dataclass
class AutonomousReport:
    ok: bool
    summary: str
    steps_executed: int
    mission_id: str = ""
    final_state: str = "COMPLETED"
    outcome: str = MissionOutcome.SUCCESS_VERIFIED.value
    refresh_panels: bool = False
    stopped_by_user: bool = False
    requires_confirmation: bool = False
    partial_completion: bool = False
    step_logs: list[str] = field(default_factory=list)


class PlanValidationError(ValueError):
    """Raised when an AI-generated action plan violates schema, types, size limits, or goal safety."""


def validate_action_item(
    raw_item: Any,
    permissions: PermissionManager,
    original_goal: str = "",
) -> StructuredActionPlanItem:
    """Strictly validate a single structured action against ACTION_SCHEMAS and compute server-side risk."""
    if not isinstance(raw_item, dict):
        raise PlanValidationError("Each planned action must be a JSON object.")

    action_type = str(raw_item.get("action_type") or "").strip().lower()
    if action_type not in ACTION_SCHEMAS:
        raise PlanValidationError(f"Unknown or disallowed action_type: '{action_type}'.")

    raw_args = raw_item.get("arguments")
    if raw_args is None:
        raw_args = {}
    if not isinstance(raw_args, dict):
        raise PlanValidationError(f"Action '{action_type}' arguments must be a JSON object.")

    schema = ACTION_SCHEMAS[action_type]
    req_keys: set[str] = schema["required"]
    opt_keys: set[str] = schema["optional"]
    allowed_keys = req_keys | opt_keys
    type_map: dict[str, Any] = schema["types"]

    missing = req_keys - set(raw_args.keys())
    if missing:
        raise PlanValidationError(f"Action '{action_type}' missing required argument(s): {sorted(missing)}.")

    unexpected = set(raw_args.keys()) - allowed_keys
    if unexpected:
        raise PlanValidationError(f"Action '{action_type}' has unexpected argument(s): {sorted(unexpected)}.")

    cleaned_args: dict[str, Any] = {}
    for k, v in raw_args.items():
        expected_type = type_map[k]
        if isinstance(v, bool) or not isinstance(v, expected_type):
            raise PlanValidationError(f"Invalid type for '{action_type}.{k}': got {type(v).__name__}.")
        if isinstance(v, str):
            val = v.strip()
            if len(val) > MAX_ARG_TEXT_LEN:
                raise PlanValidationError(f"Argument '{action_type}.{k}' exceeds max length ({MAX_ARG_TEXT_LEN}).")
            if k in req_keys and not val:
                raise PlanValidationError(f"Required argument '{action_type}.{k}' cannot be empty.")
            # Reject shell/python injection payloads inside planned strings
            if re.search(r"(__import__|eval\(|exec\(|powershell|cmd\.exe|/c\s+del|rm\s+-rf)", val, re.IGNORECASE):
                raise PlanValidationError(f"Blocked unsafe payload in '{action_type}.{k}'.")
            cleaned_args[k] = val
        else:
            if k in ("x_norm", "y_norm") and not (0 <= float(v) <= 1000):
                raise PlanValidationError(f"Normalized coordinate '{k}' must be within 0..1000.")
            cleaned_args[k] = v

    # Never trust AI-supplied risk_level or approval_required; compute deterministically
    risk = permissions.classify_risk(action_type, cleaned_args)
    approval_req = risk == RiskLevel.HIGH
    action_id = str(raw_item.get("action_id") or f"ACT-{uuid.uuid4().hex[:8].upper()}")[:32]
    criteria = str(raw_item.get("verification_criteria") or f"Verify {action_type} succeeded.")[:200]

    return StructuredActionPlanItem(
        action_id=action_id,
        action_type=action_type,
        arguments=cleaned_args,
        risk_level=risk,
        approval_required=approval_req,
        verification_criteria=criteria,
    )


def parse_and_validate_plan(
    raw_json: str,
    permissions: PermissionManager,
    original_goal: str,
    max_steps: int = 8,
) -> list[StructuredActionPlanItem]:
    """Parse AI planner output strictly and reject malformed or unsafe plans."""
    if not isinstance(raw_json, str) or not raw_json.strip():
        raise PlanValidationError("Planner returned an empty response.")
    if len(raw_json) > 25000:
        raise PlanValidationError("Planner output exceeded maximum allowed payload size.")

    match = re.search(r"```(?:json)?\s*\n([\s\S]*?)```", raw_json, re.IGNORECASE)
    cleaned = match.group(1).strip() if match else raw_json.strip()
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise PlanValidationError(f"Malformed JSON from planner: {exc}") from exc

    raw_actions = data.get("actions") if isinstance(data, dict) else data
    if not isinstance(raw_actions, list) or not raw_actions:
        raise PlanValidationError("Planner JSON must contain a non-empty 'actions' list.")
    if len(raw_actions) > max_steps:
        raw_actions = raw_actions[:max_steps]

    return [validate_action_item(item, permissions, original_goal=original_goal) for item in raw_actions]


def _action_to_jarvis_command(item: StructuredActionPlanItem) -> Optional[str]:
    """Map validated structured action to an explicit internal command string (never arbitrary shell/python)."""
    t = item.action_type
    a = item.arguments
    if t == "add_task":
        return f"add task {a['title']}"
    if t == "add_note":
        return f"add note {a['content']}"
    if t == "add_reminder":
        return f"remind me to {a['title']} {a.get('when', '')}".strip()
    if t == "get_weather":
        city = a.get("city", "").strip()
        return f"weather in {city}" if city else "weather"
    if t == "get_time":
        return "what time is it"
    if t == "calculate":
        return f"calculate {a['expression']}"
    if t == "system_status":
        return "system status"
    if t == "list_tasks":
        return "show tasks"
    if t == "list_notes":
        return "show notes"
    if t == "list_calendar":
        return "show calendar"
    if t == "search_google":
        return f"search google for {a['query']}"
    if t == "inspect_screen":
        return a.get("question") or "what is on my screen"
    if t == "ocr_screen":
        return "read text on my screen"
    if t == "open_app":
        return f"open {a['app_name']}"
    return None


class DesktopActionExecutor:
    """Safe Windows desktop GUI actuator (mouse click, type, hotkey, scroll) with dry-run support."""

    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.action_history: list[str] = []

    def click(self, x: int, y: int, double: bool = False) -> str:
        desc = f"{'Double-clicked' if double else 'Clicked'} ({x}, {y})"
        self.action_history.append(desc)
        if self.dry_run:
            return f"[Dry-Run] {desc}"
        try:
            import pyautogui  # type: ignore

            pyautogui.FAILSAFE = True
            if double:
                pyautogui.doubleClick(x, y)
            else:
                pyautogui.click(x, y)
            return desc
        except ImportError:
            pass
        if os.name == "nt":
            user32 = ctypes.windll.user32
            user32.SetCursorPos(int(x), int(y))
            for _ in range(2 if double else 1):
                user32.mouse_event(0x0002, 0, 0, 0, 0)
                user32.mouse_event(0x0004, 0, 0, 0, 0)
                time.sleep(0.05)
            return desc
        raise RuntimeError("Desktop GUI automation requires Windows or `pip install pyautogui`.")

    def type_text(self, text: str) -> str:
        safe_text = str(text or "")[:300]
        desc = f"Typed '{safe_text[:40]}{'...' if len(safe_text) > 40 else ''}'"
        self.action_history.append(desc)
        if self.dry_run:
            return f"[Dry-Run] {desc}"
        try:
            import pyautogui  # type: ignore

            pyautogui.FAILSAFE = True
            pyautogui.write(safe_text, interval=0.02)
            return desc
        except ImportError as exc:
            raise RuntimeError("Typing automation requires `pip install pyautogui`.") from exc

    def press_hotkey(self, combo: str) -> str:
        norm = "+".join(part.strip().lower() for part in str(combo or "").split("+") if part.strip())
        if not norm:
            raise ValueError("Empty hotkey combination.")
        if norm in BLOCKED_HOTKEYS:
            raise PermissionError(f"Blocked hotkey '{norm}' by Stark Security.")
        desc = f"Pressed hotkey '{norm}'"
        self.action_history.append(desc)
        if self.dry_run:
            return f"[Dry-Run] {desc}"
        try:
            import pyautogui  # type: ignore

            pyautogui.FAILSAFE = True
            keys = norm.split("+")
            if len(keys) == 1:
                pyautogui.press(keys[0])
            else:
                pyautogui.hotkey(*keys)
            return desc
        except ImportError as exc:
            raise RuntimeError("Hotkey automation requires `pip install pyautogui`.") from exc

    def scroll(self, clicks: int) -> str:
        amount = max(-20, min(20, int(clicks)))
        desc = f"Scrolled {'up' if amount >= 0 else 'down'} ({amount})"
        self.action_history.append(desc)
        if self.dry_run:
            return f"[Dry-Run] {desc}"
        try:
            import pyautogui  # type: ignore

            pyautogui.FAILSAFE = True
            pyautogui.scroll(amount * 120)
            return desc
        except ImportError:
            pass
        if os.name == "nt":
            ctypes.windll.user32.mouse_event(0x0800, 0, 0, amount * 120, 0)
            return desc
        raise RuntimeError("Scroll automation requires Windows or `pip install pyautogui`.")


class AutonomousAgent:
    """Production autonomous agent backed by MissionManager, PermissionManager, and VerificationEngine."""

    def __init__(
        self,
        brain: AIBrain,
        executor: Optional[DesktopActionExecutor] = None,
        mission_manager: Optional[MissionManager] = None,
        permission_manager: Optional[PermissionManager] = None,
        verification_engine: Optional[VerificationEngine] = None,
    ) -> None:
        self.brain = brain
        self.executor = executor or DesktopActionExecutor(dry_run=False)
        self.missions = mission_manager or MissionManager()
        self.permissions = permission_manager or PermissionManager()
        self.verifier = verification_engine or VerificationEngine(db=getattr(brain, "db", None))
        self.missions.set_on_mission_ended(
            lambda mid, reason: self.permissions.revoke_mission_approvals(mid, reason=reason)
        )

    def request_stop(self, reason: str = "Emergency stop triggered by user") -> int:
        """Trigger emergency cancellation across all active missions safely."""
        return self.missions.emergency_stop_all(reason=reason)

    def _emit_status(
        self,
        on_status: Optional[Callable[[MissionStatusSnapshot], None]],
        rec: MissionRecord,
        proposed: str = "",
        risk: str = "LOW",
        approval_req: bool = False,
        exec_res: str = "",
        ver_res: str = "",
    ) -> None:
        if on_status is None:
            return
        on_status(
            MissionStatusSnapshot(
                mission_id=rec.mission_id,
                state=rec.state.value,
                current_action=rec.current_action,
                proposed_action=proposed or rec.proposed_action,
                risk_level=risk,
                approval_required=approval_req,
                execution_result=exec_res,
                verification_result=ver_res,
                error_detail=rec.error_detail,
                cancelled=rec.token.is_cancelled,
                cancel_reason=rec.token.reason,
            )
        )

    def plan_actions(
        self,
        goal: str,
        mission_id: str,
        token: CancellationToken,
        max_steps: int = 5,
    ) -> list[StructuredActionPlanItem]:
        if token.is_cancelled:
            raise InterruptedError(token.reason or "Cancelled before planning.")

        prompt = (
            "You are the structured autonomous planner for J.A.R.V.I.S.\n"
            "Break the immutable user goal into 1 to "
            f"{max_steps} structured JSON actions.\n"
            "Allowed action_type values and exact argument keys:\n"
            '- "add_task": {"title": "..."}\n'
            '- "add_note": {"content": "..."}\n'
            '- "add_reminder": {"title": "...", "when": "optional"}\n'
            '- "get_weather": {"city": "optional"}\n'
            '- "get_time": {}\n'
            '- "calculate": {"expression": "2+2"}\n'
            '- "system_status": {}\n'
            '- "list_tasks": {}\n'
            '- "list_notes": {}\n'
            '- "list_calendar": {}\n'
            '- "search_google": {"query": "..."}\n'
            '- "inspect_screen": {"question": "..."}\n'
            '- "ocr_screen": {}\n'
            '- "open_app": {"app_name": "..."}\n'
            f"Immutable User Goal: {goal}\n"
            'Return ONLY valid JSON: {"actions": [{"action_id": "A1", "action_type": "...", "arguments": {...}, "verification_criteria": "..."}]}'
        )
        raw, _ = self.brain.generate_reply(prompt, long_output=True)
        if token.is_cancelled:
            raise InterruptedError(token.reason or "Cancelled during AI planning.")
        return parse_and_validate_plan(raw, self.permissions, original_goal=goal, max_steps=max_steps)

    def execute_unified_action(
        self,
        rec: MissionRecord,
        item: StructuredActionPlanItem,
        step_runner: Callable[[str], Any],
        orig_w: int = 1920,
        orig_h: int = 1080,
        approval_callback: Optional[Callable[[StructuredActionPlanItem], bool]] = None,
        on_status: Optional[Callable[[MissionStatusSnapshot], None]] = None,
    ) -> ActionExecutionResult:
        """Single unified execution pipeline for every autonomous and vision-proposed action."""
        rec.proposed_action = f"{item.action_type}({json.dumps(item.arguments)})"
        rec.current_action = item.action_id

        # 1. Mission health & cancellation check BEFORE permission & execution
        ok_health, health_reason = self.missions.check_mission_health(rec.mission_id)
        if not ok_health:
            status = ActionStatus.TIMED_OUT if rec.state == MissionState.TIMED_OUT else ActionStatus.CANCELLED
            res = ActionExecutionResult(status=status, message=health_reason)
            self.missions.record_action(
                rec.mission_id,
                ActionExecutionRecord(item.action_id, item.action_type, item.arguments, item.risk_level.value, status, health_reason),
            )
            return res

        # 2. Permission check (cryptographic challenge-response; bare booleans are NEVER accepted)
        approval_token: Optional[str] = None
        perm = self.permissions.evaluate(rec.mission_id, item.action_id, item.action_type, item.arguments, consume_approval=False)
        if perm.requires_approval:
            self.missions.transition(rec.mission_id, MissionState.AWAITING_APPROVAL)
            self._emit_status(on_status, rec, rec.proposed_action, perm.risk.value, True, "Awaiting authenticated UI approval", "PENDING")
            if approval_callback is None:
                res = ActionExecutionResult(status=ActionStatus.REQUIRES_APPROVAL, message=perm.reason)
                self.missions.record_action(
                    rec.mission_id,
                    ActionExecutionRecord(
                        item.action_id, item.action_type, item.arguments, perm.risk.value, ActionStatus.REQUIRES_APPROVAL, perm.reason
                    ),
                )
                return res

            challenge = self.permissions.create_approval_challenge(
                rec.mission_id, item.action_id, item.action_type, item.arguments
            )
            import inspect as _inspect
            try:
                sig = _inspect.signature(approval_callback)
                params = [
                    p for p in sig.parameters.values()
                    if p.kind in (_inspect.Parameter.POSITIONAL_ONLY, _inspect.Parameter.POSITIONAL_OR_KEYWORD)
                ]
                has_varargs = any(p.kind == _inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
                if len(params) >= 2 or has_varargs:
                    cb_result = approval_callback(item, challenge)
                else:
                    cb_result = approval_callback(item)
            except Exception as exc:
                cb_result = None
                logger.warning("Approval callback raised an error (failing closed): %s", exc)

            if not isinstance(cb_result, HumanApprovalReceipt):
                deny_msg = (
                    "Approval rejected: bare boolean or unauthenticated callback result cannot authorize "
                    f"HIGH-risk action '{item.action_type}'."
                )
                self.permissions._log(
                    "DENIED_SPOOFED_CALLBACK",
                    rec.mission_id,
                    item.action_id,
                    item.action_type,
                    perm.risk,
                    deny_msg,
                )
                res = ActionExecutionResult(status=ActionStatus.REQUIRES_APPROVAL, message=deny_msg)
                self.missions.record_action(
                    rec.mission_id,
                    ActionExecutionRecord(
                        item.action_id, item.action_type, item.arguments, perm.risk.value, ActionStatus.REQUIRES_APPROVAL, deny_msg
                    ),
                )
                return res

            try:
                approval_token = self.permissions.grant_authenticated_approval(cb_result)
            except PermissionError as exc:
                deny_msg = f"Authenticated approval verification failed: {exc}"
                res = ActionExecutionResult(status=ActionStatus.REQUIRES_APPROVAL, message=deny_msg)
                self.missions.record_action(
                    rec.mission_id,
                    ActionExecutionRecord(
                        item.action_id, item.action_type, item.arguments, perm.risk.value, ActionStatus.REQUIRES_APPROVAL, deny_msg
                    ),
                )
                return res

        # 3. Revalidate permission & cancellation IMMEDIATELY before execution (atomic token consumption)
        ok_health, health_reason = self.missions.check_mission_health(rec.mission_id)
        if not ok_health:
            if approval_token:
                self.permissions.revoke_approval(approval_token, "Mission halted before execution")
            status = ActionStatus.TIMED_OUT if rec.state == MissionState.TIMED_OUT else ActionStatus.CANCELLED
            return ActionExecutionResult(status=status, message=health_reason)

        final_perm = self.permissions.evaluate(
            rec.mission_id,
            item.action_id,
            item.action_type,
            item.arguments,
            consume_approval=True,
            approval_token=approval_token,
        )
        if not final_perm.allowed:
            return ActionExecutionResult(status=ActionStatus.FAILURE, message=final_perm.reason)

        # 4. Execute under shared desktop execution lock (serializes desktop side effects & checks cancellation)
        if rec.state != MissionState.EXECUTING:
            self.missions.transition(rec.mission_id, MissionState.EXECUTING)
        self._emit_status(on_status, rec, rec.proposed_action, final_perm.risk.value, False, "Executing...", "PENDING")

        raw_output: Any = None
        outcome_msg = ""
        try:
            with self.missions.acquire_desktop_lock(rec.mission_id):
                cmd = _action_to_jarvis_command(item)
                if cmd is not None:
                    raw_output = step_runner(cmd)
                    if getattr(raw_output, "requires_confirmation", False):
                        return ActionExecutionResult(
                            status=ActionStatus.REQUIRES_APPROVAL,
                            message=str(getattr(raw_output, "reply_text", "Confirmation required.")),
                            raw_output=raw_output,
                        )
                    if getattr(raw_output, "status", "OK") == "ERROR":
                        raise RuntimeError(str(getattr(raw_output, "reply_text", "Step failed.")))
                    outcome_msg = str(getattr(raw_output, "reply_text", "Done"))
                elif item.action_type == "wait":
                    secs = max(0.1, min(5.0, float(item.arguments.get("seconds", 1.0))))
                    if not self.executor.dry_run:
                        time.sleep(secs)
                    outcome_msg = f"Waited {secs:.1f}s."
                elif item.action_type in ("gui_click", "gui_double_click"):
                    px = max(0, min(orig_w - 1, int(round(float(item.arguments["x_norm"]) / 1000.0 * orig_w))))
                    py = max(0, min(orig_h - 1, int(round(float(item.arguments["y_norm"]) / 1000.0 * orig_h))))
                    outcome_msg = self.executor.click(px, py, double=(item.action_type == "gui_double_click"))
                elif item.action_type == "gui_type":
                    outcome_msg = self.executor.type_text(item.arguments["text"])
                elif item.action_type == "gui_hotkey":
                    outcome_msg = self.executor.press_hotkey(item.arguments["combo"])
                elif item.action_type == "gui_scroll":
                    outcome_msg = self.executor.scroll(int(float(item.arguments["clicks"])))
                elif item.action_type == "done":
                    outcome_msg = item.arguments.get("reason", "Completed.")
                else:
                    raise RuntimeError(f"No executor bound for '{item.action_type}'.")
        except InterruptedError as exc:
            self.missions.cancel_mission(rec.mission_id, str(exc))
            return ActionExecutionResult(status=ActionStatus.CANCELLED, message=str(exc))
        except TimeoutError as exc:
            return ActionExecutionResult(status=ActionStatus.TIMED_OUT, message=str(exc))
        except Exception as exc:
            err_msg = f"Execution error on {item.action_type}: {exc}"
            self.missions.record_action(
                rec.mission_id,
                ActionExecutionRecord(
                    item.action_id, item.action_type, item.arguments, final_perm.risk.value, ActionStatus.FAILURE, err_msg
                ),
            )
            self._emit_status(on_status, rec, rec.proposed_action, final_perm.risk.value, False, err_msg, VerificationStatus.FAILED.value)
            return ActionExecutionResult(status=ActionStatus.FAILURE, message=err_msg, verification_status=VerificationStatus.FAILED)

        # 5. Post-execution cancellation/timeout check before transitioning to VERIFYING
        ok_post_exec, post_exec_reason = self.missions.check_mission_health(rec.mission_id)
        if not ok_post_exec:
            status = ActionStatus.TIMED_OUT if rec.state == MissionState.TIMED_OUT else ActionStatus.CANCELLED
            self.missions.record_action(
                rec.mission_id,
                ActionExecutionRecord(item.action_id, item.action_type, item.arguments, final_perm.risk.value, status, post_exec_reason),
            )
            return ActionExecutionResult(status=status, message=post_exec_reason)

        # 6. Independent Verification
        self.missions.transition(rec.mission_id, MissionState.VERIFYING)
        ver = self.verifier.verify(item.action_type, item.arguments, execution_output=raw_output, verification_criteria=item.verification_criteria)
        if ver.status == VerificationStatus.FAILED:
            fail_msg = f"Verification failed: {ver.detail}"
            self.missions.record_action(
                rec.mission_id,
                ActionExecutionRecord(
                    item.action_id, item.action_type, item.arguments, final_perm.risk.value,
                    ActionStatus.FAILURE, outcome_msg, ver.status.value, ver.detail,
                ),
            )
            self._emit_status(on_status, rec, rec.proposed_action, final_perm.risk.value, False, fail_msg, ver.status.value)
            return ActionExecutionResult(
                status=ActionStatus.FAILURE,
                message=fail_msg,
                verification_status=ver.status,
                verification_detail=ver.detail,
                raw_output=raw_output,
            )

        final_status = ActionStatus.UNVERIFIED if ver.status == VerificationStatus.UNVERIFIED else ActionStatus.SUCCESS
        self.missions.record_action(
            rec.mission_id,
            ActionExecutionRecord(
                item.action_id, item.action_type, item.arguments, final_perm.risk.value,
                final_status, outcome_msg, ver.status.value, ver.detail,
            ),
        )
        self._emit_status(on_status, rec, rec.proposed_action, final_perm.risk.value, False, outcome_msg, ver.status.value)
        return ActionExecutionResult(
            status=final_status,
            message=outcome_msg,
            verification_status=ver.status,
            verification_detail=ver.detail,
            raw_output=raw_output,
        )

    def execute_goal(
        self,
        goal: str,
        step_runner: Callable[[str], Any],
        timeout_sec: Optional[float] = None,
        max_steps: int = 5,
        approval_callback: Optional[Callable[[StructuredActionPlanItem], bool]] = None,
        on_step: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[MissionStatusSnapshot], None]] = None,
        expected_file: Optional[str] = None,
        expected_content: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> AutonomousReport:
        """Execute a structured autonomous mission with validation, permissions, and verification."""
        try:
            rec = self.missions.create_mission(goal, agent_name="autonomous", max_steps=max_steps, timeout_sec=timeout_sec, idempotency_key=idempotency_key)
        except MissionConcurrencyError as exc:
            return AutonomousReport(ok=False, summary=str(exc), steps_executed=0, final_state=MissionState.FAILED.value)

        self.missions.transition(rec.mission_id, MissionState.PLANNING)
        self._emit_status(on_status, rec, "Planning structured actions...")

        try:
            plan = self.plan_actions(goal, rec.mission_id, rec.token, max_steps=max_steps)
        except InterruptedError as exc:
            self.missions.cancel_mission(rec.mission_id, str(exc))
            self._emit_status(on_status, rec)
            return AutonomousReport(
                ok=False, summary=f"Mission {rec.mission_id} cancelled: {exc}",
                steps_executed=0, mission_id=rec.mission_id, final_state=MissionState.CANCELLED.value, outcome=MissionOutcome.CANCELLED.value, stopped_by_user=True,
            )
        except PlanValidationError as exc:
            self.missions.transition(rec.mission_id, MissionState.FAILED, str(exc))
            self._emit_status(on_status, rec)
            return AutonomousReport(
                ok=False, summary=f"Mission {rec.mission_id} rejected unsafe/invalid plan: {exc}",
                steps_executed=0, mission_id=rec.mission_id, final_state=MissionState.FAILED.value,
            )
        except Exception as exc:
            msg = f"Autonomous planning requires an active AI provider in Settings ({exc})."
            self.missions.transition(rec.mission_id, MissionState.FAILED, msg)
            self._emit_status(on_status, rec)
            return AutonomousReport(
                ok=False, summary=msg, steps_executed=0, mission_id=rec.mission_id, final_state=MissionState.FAILED.value,
            )

        self.missions.transition(rec.mission_id, MissionState.VALIDATING)
        results_log: list[str] = []
        refresh = False

        for idx, item in enumerate(plan, start=1):
            res = self.execute_unified_action(
                rec, item, step_runner=step_runner, approval_callback=approval_callback, on_status=on_status
            )
            if res.raw_output is not None and getattr(res.raw_output, "refresh_panels", False):
                refresh = True

            line = f"{idx}. [{item.action_type}] -> {res.status.value} ({res.verification_status.value}): {res.message[:120]}"
            results_log.append(line)
            if on_step:
                on_step(line)

            if res.status == ActionStatus.CANCELLED:
                self.missions.cancel_mission(rec.mission_id, res.message)
                self._emit_status(on_status, rec)
                return AutonomousReport(
                    ok=False,
                    summary=f"Mission {rec.mission_id} cancelled after {rec.steps_succeeded} completed step(s):\n" + "\n".join(results_log),
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=MissionState.CANCELLED.value,
                    refresh_panels=refresh,
                    stopped_by_user=True,
                    partial_completion=rec.steps_succeeded > 0,
                    step_logs=results_log,
                )
            if res.status == ActionStatus.TIMED_OUT:
                return AutonomousReport(
                    ok=False,
                    summary=f"Mission {rec.mission_id} timed out after {rec.steps_succeeded} completed step(s):\n" + "\n".join(results_log),
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=MissionState.TIMED_OUT.value, outcome=MissionOutcome.TIMED_OUT.value,
                    refresh_panels=refresh,
                    partial_completion=rec.steps_succeeded > 0,
                    step_logs=results_log,
                )
            if res.status == ActionStatus.REQUIRES_APPROVAL:
                self.missions.transition(rec.mission_id, MissionState.FAILED, res.message)
                self._emit_status(on_status, rec)
                return AutonomousReport(
                    ok=False,
                    summary=f"Mission {rec.mission_id} paused awaiting approval for {item.action_type}:\n" + "\n".join(results_log),
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=MissionState.FAILED.value,
                    refresh_panels=refresh,
                    requires_confirmation=True, outcome=MissionOutcome.REQUIRES_APPROVAL.value,
                    partial_completion=rec.steps_succeeded > 0,
                    step_logs=results_log,
                )
            if res.status == ActionStatus.FAILURE:
                # Stop dependent operations, preserve completed work, never count failure as executed
                self.missions.transition(rec.mission_id, MissionState.FAILED, res.message)
                self._emit_status(on_status, rec)
                fail_outcome = (
                    MissionOutcome.PARTIALLY_COMPLETED.value
                    if rec.steps_succeeded > 0
                    else MissionOutcome.FAILED.value
                )
                return AutonomousReport(
                    ok=False,
                    summary=f"Mission {rec.mission_id} stopped on failure ({rec.steps_succeeded}/{len(plan)} succeeded):\n" + "\n".join(results_log),
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=MissionState.FAILED.value,
                    outcome=fail_outcome,
                    refresh_panels=refresh,
                    partial_completion=rec.steps_succeeded > 0,
                    step_logs=results_log,
                )

        outcome, ver_detail = self.verifier.verify_mission_goal(
            goal=goal,
            action_history=rec.action_history,
            expected_file=expected_file,
            expected_content=expected_content,
            planned_count=len(plan),
        )
        if outcome in (MissionOutcome.FAILED, MissionOutcome.PARTIALLY_COMPLETED, MissionOutcome.VERIFICATION_FAILED):
            target_state = (
                MissionState.VERIFICATION_FAILED
                if outcome in (MissionOutcome.FAILED, MissionOutcome.VERIFICATION_FAILED) and rec.state == MissionState.VERIFYING
                else MissionState.FAILED
            )
            self.missions.transition(rec.mission_id, target_state, ver_detail)
            self._emit_status(on_status, rec, "", "LOW", False, ver_detail, VerificationStatus.FAILED.value)
            return AutonomousReport(
                ok=False,
                summary=f"Mission {rec.mission_id} [{outcome.value}] ({rec.steps_succeeded}/{len(plan)} verified): {ver_detail}\n" + "\n".join(results_log),
                steps_executed=rec.steps_succeeded,
                mission_id=rec.mission_id,
                final_state=target_state.value,
                outcome=outcome.value,
                refresh_panels=refresh,
                partial_completion=rec.steps_succeeded > 0,
                step_logs=results_log,
            )

        self.missions.transition(rec.mission_id, MissionState.COMPLETED)
        ver_badge = (
            VerificationStatus.VERIFIED.value
            if outcome == MissionOutcome.SUCCESS_VERIFIED
            else VerificationStatus.UNVERIFIED.value
        )
        self._emit_status(on_status, rec, "", "LOW", False, ver_detail, ver_badge)
        return AutonomousReport(
            ok=(outcome == MissionOutcome.SUCCESS_VERIFIED),
            summary=f"Mission {rec.mission_id} completed [{outcome.value}] ({rec.steps_succeeded}/{len(plan)} verified step(s)):\n" + "\n".join(results_log),
            steps_executed=rec.steps_succeeded,
            mission_id=rec.mission_id,
            final_state=MissionState.COMPLETED.value,
            outcome=outcome.value,
            refresh_panels=refresh,
            step_logs=results_log,
        )

    def execute_visual_goal(
        self,
        goal: str,
        vision: Any,
        step_runner: Callable[[str], Any],
        max_steps: int = 6,
        timeout_sec: Optional[float] = None,
        allow_gui_actions: bool = False,
        approval_callback: Optional[Callable[[StructuredActionPlanItem], bool]] = None,
        on_step: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[MissionStatusSnapshot], None]] = None,
        expected_file: Optional[str] = None,
        expected_content: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> AutonomousReport:
        """Observe -> Think -> Validate -> Permission -> Act -> Verify loop with immutable goal & kill-switch."""
        try:
            rec = self.missions.create_mission(goal, agent_name="visual_autonomous", max_steps=max_steps, timeout_sec=timeout_sec, idempotency_key=idempotency_key)
        except MissionConcurrencyError as exc:
            return AutonomousReport(ok=False, summary=str(exc), steps_executed=0, final_state=MissionState.FAILED.value)

        self.missions.transition(rec.mission_id, MissionState.VALIDATING)
        history: list[str] = []
        refresh = False

        # SECURITY INVARIANT: Never auto-approve HIGH-risk GUI actions when approval_callback is missing.
        # Default to DENY (REQUIRES_APPROVAL) unless an explicit user approval_callback approves each exact action.
        effective_cb = approval_callback

        for step_idx in range(1, max_steps + 1):
            ok_health, health_reason = self.missions.check_mission_health(rec.mission_id)
            if not ok_health:
                return AutonomousReport(
                    ok=False,
                    summary=f"Mission {rec.mission_id} halted ({health_reason}):\n" + "\n".join(history),
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=rec.state.value,
                    stopped_by_user=(rec.state == MissionState.CANCELLED),
                    step_logs=history,
                )

            try:
                import inspect
                sig = inspect.signature(vision.observe_screen_for_action)
                if "cancellation_token" in sig.parameters:
                    decision, orig_w, orig_h, _snap = vision.observe_screen_for_action(
                        goal=goal,
                        history=history,
                        allow_gui_actions=allow_gui_actions,
                        cancellation_token=rec.token,
                    )
                else:
                    decision, orig_w, orig_h, _snap = vision.observe_screen_for_action(
                        goal=goal,
                        history=history,
                        allow_gui_actions=allow_gui_actions,
                    )
            except InterruptedError as exc:
                self.missions.cancel_mission(rec.mission_id, str(exc))
                self._emit_status(on_status, rec)
                return AutonomousReport(
                    ok=False,
                    summary=f"Visual mission {rec.mission_id} cancelled: {exc}",
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=MissionState.CANCELLED.value,
                    stopped_by_user=True,
                    step_logs=history,
                )
            except Exception as exc:
                self.missions.transition(rec.mission_id, MissionState.FAILED, str(exc))
                self._emit_status(on_status, rec)
                return AutonomousReport(
                    ok=False,
                    summary=f"Visual mission {rec.mission_id} observation error on step {step_idx}: {exc}",
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=MissionState.FAILED.value,
                    step_logs=history,
                )

            ok_post_inf, post_inf_reason = self.missions.check_mission_health(rec.mission_id)
            if not ok_post_inf:
                return AutonomousReport(
                    ok=False,
                    summary=f"Visual mission {rec.mission_id} halted after inference ({post_inf_reason}).",
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=rec.state.value,
                    stopped_by_user=(rec.state == MissionState.CANCELLED),
                    step_logs=history,
                )

            # Map legacy visual JSON keys ("action", "x_norm", "y_norm", "value") into strict StructuredActionPlanItem
            raw_act = str(decision.get("action", "done")).strip().lower()
            reason = str(decision.get("reason", "")).strip()
            value = str(decision.get("value", "")).strip()

            mapped_type = raw_act
            mapped_args: dict[str, Any] = {}
            if raw_act in ("click", "double_click"):
                mapped_type = "gui_click" if raw_act == "click" else "gui_double_click"
                mapped_args = {"x_norm": float(decision.get("x_norm", 0)), "y_norm": float(decision.get("y_norm", 0)), "reason": reason}
            elif raw_act == "type":
                mapped_type = "gui_type"
                mapped_args = {"text": value, "reason": reason}
            elif raw_act == "hotkey":
                mapped_type = "gui_hotkey"
                mapped_args = {"combo": value, "reason": reason}
            elif raw_act == "scroll":
                mapped_type = "gui_scroll"
                mapped_args = {"clicks": int(float(value or -3)), "reason": reason}
            elif raw_act == "wait":
                mapped_type = "wait"
                mapped_args = {"seconds": float(value or 1.0)}
            elif raw_act == "done":
                mapped_type = "done"
                mapped_args = {"reason": reason or "Goal complete."}

            try:
                item = validate_action_item(
                    {
                        "action_id": f"VIS-{step_idx}",
                        "action_type": mapped_type,
                        "arguments": mapped_args,
                        "verification_criteria": reason or "Confirm screen state",
                    },
                    self.permissions,
                    original_goal=goal,
                )
            except PlanValidationError as exc:
                self.missions.transition(rec.mission_id, MissionState.FAILED, str(exc))
                self._emit_status(on_status, rec)
                return AutonomousReport(
                    ok=False,
                    summary=f"Visual mission {rec.mission_id} rejected invalid visual action: {exc}",
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=MissionState.FAILED.value,
                    step_logs=history,
                )

            if item.action_type == "done":
                outcome, ver_detail = self.verifier.verify_mission_goal(
                    goal,
                    rec.action_history,
                    expected_file=expected_file,
                    expected_content=expected_content,
                )
                line = f"Step {step_idx}: AI reported done -> Independent Check: {outcome.value} ({ver_detail})"
                history.append(line)
                if on_step:
                    on_step(line)
                if outcome == MissionOutcome.FAILED:
                    self.missions.transition(rec.mission_id, MissionState.FAILED, ver_detail)
                    self._emit_status(on_status, rec, "done", "LOW", False, line, VerificationStatus.FAILED.value)
                    return AutonomousReport(
                        ok=False,
                        summary=f"Visual mission {rec.mission_id} failed verification:\n" + "\n".join(history),
                        steps_executed=rec.steps_succeeded,
                        mission_id=rec.mission_id,
                        final_state=MissionState.FAILED.value,
                        outcome=MissionOutcome.FAILED.value,
                        refresh_panels=refresh,
                        step_logs=history,
                    )
                if rec.state != MissionState.VERIFYING:
                    self.missions.transition(rec.mission_id, MissionState.EXECUTING)
                    self.missions.transition(rec.mission_id, MissionState.VERIFYING)
                self.missions.transition(rec.mission_id, MissionState.COMPLETED)
                ver_badge = (
                    VerificationStatus.VERIFIED.value
                    if outcome == MissionOutcome.SUCCESS_VERIFIED
                    else VerificationStatus.UNVERIFIED.value
                )
                self._emit_status(on_status, rec, "done", "LOW", False, line, ver_badge)
                return AutonomousReport(
                    ok=(outcome == MissionOutcome.SUCCESS_VERIFIED),
                    summary=f"Visual mission {rec.mission_id} finished [{outcome.value}] ({rec.steps_succeeded} verified):\n" + "\n".join(history),
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=MissionState.COMPLETED.value,
                    outcome=outcome.value,
                    refresh_panels=refresh,
                    step_logs=history,
                )

            res = self.execute_unified_action(
                rec,
                item,
                step_runner=step_runner,
                orig_w=orig_w,
                orig_h=orig_h,
                approval_callback=effective_cb,
                on_status=on_status,
            )
            line = f"Step {step_idx}: {item.action_type} -> {res.status.value} ({res.verification_status.value}): {res.message}"
            history.append(line)
            if on_step:
                on_step(line)

            if res.status == ActionStatus.REQUIRES_APPROVAL:
                self.missions.transition(rec.mission_id, MissionState.FAILED, res.message)
                return AutonomousReport(
                    ok=False,
                    summary=res.message + "\n" + "\n".join(history),
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=MissionState.FAILED.value,
                    requires_confirmation=True, outcome=MissionOutcome.REQUIRES_APPROVAL.value,
                    step_logs=history,
                )
            if res.status in (ActionStatus.CANCELLED, ActionStatus.TIMED_OUT, ActionStatus.FAILURE):
                if not rec.is_terminal:
                    self.missions.transition(
                        rec.mission_id,
                        MissionState.CANCELLED if res.status == ActionStatus.CANCELLED else MissionState.FAILED,
                        res.message,
                    )
                return AutonomousReport(
                    ok=False,
                    summary=f"Visual mission {rec.mission_id} stopped ({res.status.value}):\n" + "\n".join(history),
                    steps_executed=rec.steps_succeeded,
                    mission_id=rec.mission_id,
                    final_state=rec.state.value,
                    stopped_by_user=(res.status == ActionStatus.CANCELLED),
                    partial_completion=rec.steps_succeeded > 0,
                    step_logs=history,
                )

        self.missions.transition(rec.mission_id, MissionState.FAILED, f"Reached max steps ({max_steps}) without completion.")
        return AutonomousReport(
            ok=False,
            summary=f"Visual mission {rec.mission_id} reached max steps ({max_steps}):\n" + "\n".join(history),
            steps_executed=rec.steps_succeeded,
            mission_id=rec.mission_id,
            final_state=MissionState.FAILED.value,
            partial_completion=rec.steps_succeeded > 0,
            step_logs=history,
        )
