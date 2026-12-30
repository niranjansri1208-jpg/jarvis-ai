"""Centralized Mission Manager for J.A.R.V.I.S. 2.3.

Provides:
- Unique mission IDs & strict state machine validation (`MissionState`)
- Shared desktop execution lock & cross-agent concurrency protection (prevents autonomous & visual
  missions from executing conflicting desktop operations simultaneously)
- Independent, immutable `CancellationToken` per mission (with cancellation reason)
- Mission timeout & maximum execution-step enforcement
- Pause / Resume coordination, automatic dead-worker pruning, and clean shutdown
- Terminal-state cleanup hook (for automatic approval token revocation)
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Iterator, Optional
from jarvis.core.security import sanitize_secret_text

logger = logging.getLogger("jarvis.mission")


class MissionState(str, Enum):
    IDLE = "IDLE"
    PLANNING = "PLANNING"
    VALIDATING = "VALIDATING"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"
    TIMED_OUT = "TIMED_OUT"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"


TERMINAL_STATES: frozenset[MissionState] = frozenset(
    {
        MissionState.COMPLETED,
        MissionState.FAILED,
        MissionState.CANCELLED,
        MissionState.TIMED_OUT,
        MissionState.VERIFICATION_FAILED,
    }
)

ALLOWED_TRANSITIONS: dict[MissionState, frozenset[MissionState]] = {
    MissionState.IDLE: frozenset({MissionState.PLANNING, MissionState.VALIDATING, MissionState.CANCELLED, MissionState.FAILED}),
    MissionState.PLANNING: frozenset(
        {MissionState.VALIDATING, MissionState.FAILED, MissionState.CANCELLED, MissionState.TIMED_OUT}
    ),
    MissionState.VALIDATING: frozenset(
        {
            MissionState.AWAITING_APPROVAL,
            MissionState.EXECUTING,
            MissionState.VERIFYING,
            MissionState.FAILED,
            MissionState.CANCELLED,
            MissionState.TIMED_OUT,
        }
    ),
    MissionState.AWAITING_APPROVAL: frozenset(
        {MissionState.EXECUTING, MissionState.FAILED, MissionState.CANCELLED, MissionState.TIMED_OUT}
    ),
    MissionState.EXECUTING: frozenset(
        {
            MissionState.VERIFYING,
            MissionState.AWAITING_APPROVAL,
            MissionState.FAILED,
            MissionState.CANCELLED,
            MissionState.TIMED_OUT,
        }
    ),
    MissionState.VERIFYING: frozenset(
        {
            MissionState.COMPLETED,
            MissionState.EXECUTING,
            MissionState.AWAITING_APPROVAL,
            MissionState.VALIDATING,
            MissionState.FAILED,
            MissionState.VERIFICATION_FAILED,
            MissionState.CANCELLED,
            MissionState.TIMED_OUT,
        }
    ),
    MissionState.VERIFICATION_FAILED: frozenset(),
    MissionState.COMPLETED: frozenset(),
    MissionState.FAILED: frozenset(),
    MissionState.CANCELLED: frozenset(),
    MissionState.TIMED_OUT: frozenset(),
}


class ActionStatus(str, Enum):
    SUCCESS = "SUCCESS"
    FAILURE = "FAILURE"
    REQUIRES_APPROVAL = "REQUIRES_APPROVAL"
    CANCELLED = "CANCELLED"
    SKIPPED = "SKIPPED"
    TIMED_OUT = "TIMED_OUT"
    UNVERIFIED = "UNVERIFIED"


class MissionConcurrencyError(RuntimeError):
    """Raised when attempting to start a mission while another conflicting mission is active."""


class InvalidTransitionError(ValueError):
    """Raised when an invalid MissionState transition is attempted."""


class CancellationToken:
    """Mission-scoped cancellation token. Once cancelled, it cannot be un-cancelled."""

    def __init__(self, mission_id: str) -> None:
        self.mission_id = mission_id
        self._event = threading.Event()
        self._lock = threading.Lock()
        self._reason: str = ""
        self._cancelled_at: Optional[str] = None

    @property
    def is_cancelled(self) -> bool:
        return self._event.is_set()

    @property
    def reason(self) -> str:
        with self._lock:
            return self._reason

    def cancel(self, reason: str = "Cancelled by user") -> None:
        with self._lock:
            if not self._event.is_set():
                self._reason = reason.strip() or "Cancelled"
                self._cancelled_at = datetime.now().isoformat(timespec="seconds")
                self._event.set()


@dataclass
class ActionExecutionRecord:
    action_id: str
    action_type: str
    arguments: dict[str, Any]
    risk_level: str
    status: ActionStatus
    message: str
    verification_status: str = "UNVERIFIED"
    verification_detail: str = ""
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


@dataclass
class MissionRecord:
    mission_id: str
    agent_name: str
    goal: str
    state: MissionState = MissionState.IDLE
    max_steps: int = 8
    timeout_sec: float = 120.0
    exclusive_desktop: bool = True
    started_monotonic: float = field(default_factory=time.monotonic)
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    token: CancellationToken = field(init=False)
    pause_event: threading.Event = field(default_factory=threading.Event)
    current_action: str = ""
    proposed_action: str = ""
    error_detail: str = ""
    steps_succeeded: int = 0
    idempotency_key: Optional[str] = None
    generation: int = 0
    action_history: list[ActionExecutionRecord] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.token = CancellationToken(self.mission_id)
        self.pause_event.set()  # Not paused initially

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def is_timed_out(self) -> bool:
        return (time.monotonic() - self.started_monotonic) > self.timeout_sec


class MissionManager:
    """Thread-safe coordinator for J.A.R.V.I.S. autonomous & visual missions with shared desktop lock."""

    def __init__(
        self,
        default_max_steps: int = 8,
        default_timeout_sec: float = 120.0,
        on_mission_ended: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._desktop_lock = threading.RLock()
        self.default_max_steps = default_max_steps
        self.default_timeout_sec = default_timeout_sec
        self._on_mission_ended = on_mission_ended
        self._active_by_agent: dict[str, MissionRecord] = {}
        self._active_desktop_mission_id: Optional[str] = None
        self._missions: dict[str, MissionRecord] = {}
        self._workers: dict[str, threading.Thread] = {}
        self._subprocesses: dict[str, list[Any]] = {}
        self._idempotency_keys: dict[str, str] = {}
        self._generation_counter: int = 0
        self._shutting_down = False

    def set_on_mission_ended(self, callback: Optional[Callable[[str, str], None]]) -> None:
        with self._lock:
            self._on_mission_ended = callback

    def _release_ownership_locked(self, rec: MissionRecord, reason: str = "") -> None:
        if self._active_by_agent.get(rec.agent_name) is rec:
            self._active_by_agent.pop(rec.agent_name, None)
        if self._active_desktop_mission_id == rec.mission_id:
            self._active_desktop_mission_id = None
        cb = self._on_mission_ended
        if cb is not None:
            try:
                cb(rec.mission_id, reason or rec.state.value)
            except Exception as exc:
                logger.warning("on_mission_ended hook error for %s: %s", rec.mission_id, exc)

    def create_mission(
        self,
        goal: str,
        agent_name: str = "autonomous",
        max_steps: Optional[int] = None,
        timeout_sec: Optional[float] = None,
        exclusive_desktop: bool = True,
        idempotency_key: Optional[str] = None,
    ) -> MissionRecord:
        with self._lock:
            if self._shutting_down:
                raise MissionConcurrencyError("Application is shutting down; new missions are disabled.")

            # Same-agent exclusivity check
            existing = self._active_by_agent.get(agent_name)
            if existing is not None and not existing.is_terminal:
                raise MissionConcurrencyError(
                    f"Agent '{agent_name}' already has an active mission ({existing.mission_id} in state {existing.state.value})."
                )

            # Cross-agent shared desktop ownership check (blocks autonomous + visual_autonomous conflict)
            if exclusive_desktop and self._active_desktop_mission_id is not None:
                owner = self._missions.get(self._active_desktop_mission_id)
                if owner is not None and not owner.is_terminal:
                    raise MissionConcurrencyError(
                        f"Desktop execution lock is held by active {owner.agent_name} mission "
                        f"{owner.mission_id} ({owner.state.value}). Complete or cancel it first."
                    )
                self._active_desktop_mission_id = None

            if idempotency_key:
                prev_mid = self._idempotency_keys.get(idempotency_key)
                if prev_mid is not None:
                    raise MissionConcurrencyError(
                        f"Duplicate mission rejected: idempotency_key '{idempotency_key}' already executed as {prev_mid}."
                    )
            self._generation_counter += 1
            mid = f"MSN-{uuid.uuid4().hex[:10].upper()}"
            rec = MissionRecord(
                mission_id=mid,
                agent_name=agent_name,
                goal=goal.strip(),
                max_steps=max_steps or self.default_max_steps,
                timeout_sec=float(timeout_sec if timeout_sec is not None else self.default_timeout_sec),
                exclusive_desktop=exclusive_desktop,
                idempotency_key=idempotency_key,
                generation=self._generation_counter,
            )
            self._missions[mid] = rec
            if idempotency_key:
                self._idempotency_keys[idempotency_key] = mid
            self._active_by_agent[agent_name] = rec
            if exclusive_desktop:
                self._active_desktop_mission_id = mid
            logger.info("Mission created id=%s agent=%s exclusive_desktop=%s", mid, agent_name, exclusive_desktop)
            return rec

    @contextmanager
    def acquire_desktop_lock(self, mission_id: str) -> Iterator[None]:
        """Serialize desktop side effects and verify mission ownership + non-cancellation before execution."""
        with self._desktop_lock:
            with self._lock:
                rec = self._missions.get(mission_id)
                if rec is None:
                    raise KeyError(f"Unknown mission ID: {mission_id}")
                if rec.token.is_cancelled or rec.state == MissionState.CANCELLED:
                    raise InterruptedError(rec.token.reason or "Mission was cancelled.")
                if rec.is_timed_out or rec.state == MissionState.TIMED_OUT:
                    if not rec.is_terminal:
                        rec.state = MissionState.TIMED_OUT
                        rec.error_detail = f"Mission exceeded {rec.timeout_sec:.0f}s timeout."
                        self._release_ownership_locked(rec, rec.error_detail)
                    raise TimeoutError(rec.error_detail or "Mission timed out.")
                if rec.exclusive_desktop and self._active_desktop_mission_id not in (None, mission_id):
                    raise MissionConcurrencyError(
                        f"Mission {mission_id} does not own the desktop execution lock "
                        f"(owned by {self._active_desktop_mission_id})."
                    )
            yield

    def get_mission(self, mission_id: str) -> Optional[MissionRecord]:
        with self._lock:
            return self._missions.get(mission_id)

    def get_active_mission(self, agent_name: str = "autonomous") -> Optional[MissionRecord]:
        with self._lock:
            rec = self._active_by_agent.get(agent_name)
            if rec is not None and not rec.is_terminal:
                return rec
            return None

    def get_active_desktop_mission(self) -> Optional[MissionRecord]:
        """Return whichever desktop-owning mission (autonomous or visual_autonomous) is currently active."""
        with self._lock:
            if self._active_desktop_mission_id:
                rec = self._missions.get(self._active_desktop_mission_id)
                if rec is not None and not rec.is_terminal:
                    return rec
            for rec in self._active_by_agent.values():
                if not rec.is_terminal:
                    return rec
            return None

    def transition(self, mission_id: str, new_state: MissionState, error_detail: str = "") -> MissionState:
        with self._lock:
            rec = self._missions.get(mission_id)
            if rec is None:
                raise KeyError(f"Unknown mission ID: {mission_id}")
            if rec.state == new_state:
                return rec.state
            allowed = ALLOWED_TRANSITIONS.get(rec.state, frozenset())
            if new_state not in allowed:
                raise InvalidTransitionError(
                    f"Invalid mission transition for {mission_id}: {rec.state.value} -> {new_state.value}"
                )
            rec.state = new_state
            if error_detail:
                rec.error_detail = error_detail
            if new_state in TERMINAL_STATES:
                self._release_ownership_locked(rec, error_detail or new_state.value)
            logger.info("Mission state id=%s state=%s", mission_id, new_state.value)
            return rec.state

    def cancel_mission(self, mission_id: str, reason: str = "Cancelled by user") -> bool:
        with self._lock:
            rec = self._missions.get(mission_id)
            if rec is None:
                return False
            rec.token.cancel(reason)
            rec.pause_event.set()  # Unblock immediately if paused
            if not rec.is_terminal:
                rec.state = MissionState.CANCELLED
                rec.error_detail = reason
                self._release_ownership_locked(rec, reason)
            self._terminate_subprocesses_locked(mission_id)
            logger.warning("Mission cancelled id=%s reason=%s", mission_id, sanitize_secret_text(reason))
            return True

    def emergency_stop_all(self, reason: str = "Emergency stop triggered by user") -> int:
        with self._lock:
            count = 0
            for mid, rec in list(self._missions.items()):
                if not rec.is_terminal or not rec.token.is_cancelled:
                    self.cancel_mission(mid, reason=reason)
                    count += 1
            self._active_desktop_mission_id = None
            return count

    def pause_mission(self, mission_id: str) -> bool:
        with self._lock:
            rec = self._missions.get(mission_id)
            if rec is None or rec.is_terminal:
                return False
            rec.pause_event.clear()
            return True

    def resume_mission(self, mission_id: str) -> bool:
        with self._lock:
            rec = self._missions.get(mission_id)
            if rec is None or rec.is_terminal:
                return False
            rec.pause_event.set()
            return True

    def check_mission_health(self, mission_id: str) -> tuple[bool, str]:
        """Check cancellation and timeout; wait cleanly if paused. Returns (ok_to_continue, reason)."""
        rec = self.get_mission(mission_id)
        if rec is None:
            return False, "Mission not found."
        while not rec.pause_event.is_set():
            if rec.token.is_cancelled:
                with self._lock:
                    if not rec.is_terminal:
                        rec.state = MissionState.CANCELLED
                        rec.error_detail = rec.token.reason
                        self._release_ownership_locked(rec, rec.token.reason)
                return False, rec.token.reason or "Cancelled by user"
            if rec.is_timed_out:
                with self._lock:
                    if not rec.is_terminal:
                        rec.state = MissionState.TIMED_OUT
                        rec.error_detail = f"Mission exceeded {rec.timeout_sec:.0f}s timeout."
                        self._release_ownership_locked(rec, rec.error_detail)
                return False, rec.error_detail
            time.sleep(0.03)

        with self._lock:
            if rec.token.is_cancelled or rec.state == MissionState.CANCELLED:
                if not rec.is_terminal:
                    rec.state = MissionState.CANCELLED
                    rec.error_detail = rec.token.reason
                    self._release_ownership_locked(rec, rec.token.reason)
                return False, rec.token.reason or "Cancelled by user"

            if rec.is_timed_out or rec.state == MissionState.TIMED_OUT:
                if not rec.is_terminal:
                    rec.state = MissionState.TIMED_OUT
                    rec.error_detail = f"Mission exceeded {rec.timeout_sec:.0f}s timeout."
                    self._release_ownership_locked(rec, rec.error_detail)
                return False, rec.error_detail

        return True, ""

    def record_action(self, mission_id: str, entry: ActionExecutionRecord) -> None:
        with self._lock:
            rec = self._missions.get(mission_id)
            if rec is None:
                return
            entry.message = sanitize_secret_text(entry.message)
            entry.verification_detail = sanitize_secret_text(entry.verification_detail)
            rec.action_history.append(entry)
            if entry.status == ActionStatus.SUCCESS:
                rec.steps_succeeded += 1

    def cleanup_finished_workers(self) -> int:
        with self._lock:
            dead = [mid for mid, t in self._workers.items() if not t.is_alive()]
            for mid in dead:
                self._workers.pop(mid, None)
            return len(dead)

    def spawn_worker(self, mission_id: str, target: Callable[[], None]) -> threading.Thread:
        self.cleanup_finished_workers()

        def _wrapped() -> None:
            try:
                target()
            finally:
                with self._lock:
                    self._workers.pop(mission_id, None)

        t = threading.Thread(target=_wrapped, name=f"jarvis-worker-{mission_id}", daemon=True)
        with self._lock:
            self._workers[mission_id] = t
        t.start()
        return t

    def active_worker_count(self) -> int:
        self.cleanup_finished_workers()
        with self._lock:
            return len(self._workers)

    def get_history(self, mission_id: str) -> list[ActionExecutionRecord]:
        with self._lock:
            rec = self._missions.get(mission_id)
            return list(rec.action_history) if rec else []

    def shutdown(self, wait_timeout: float = 2.0) -> None:
        """Cancel all active missions and join background workers cleanly on app exit."""
        with self._lock:
            self._shutting_down = True
            workers = list(self._workers.values())
        self.emergency_stop_all("Application shutdown")
        deadline = time.monotonic() + wait_timeout
        for t in workers:
            rem = max(0.0, deadline - time.monotonic())
            if t.is_alive():
                t.join(timeout=rem)
        self.cleanup_finished_workers()

    def register_subprocess(self, mission_id: str, proc: Any) -> None:
        """Track an active subprocess so mission cancellation immediately terminates it."""
        with self._lock:
            rec = self._missions.get(mission_id)
            if rec is None or rec.token.is_cancelled:
                try:
                    proc.terminate()
                except Exception:
                    pass
                raise InterruptedError("Mission already cancelled; subprocess terminated.")
            self._subprocesses.setdefault(mission_id, []).append(proc)

    def unregister_subprocess(self, mission_id: str, proc: Any) -> None:
        with self._lock:
            procs = self._subprocesses.get(mission_id)
            if procs and proc in procs:
                procs.remove(proc)

    def _terminate_subprocesses_locked(self, mission_id: str) -> None:
        for proc in list(self._subprocesses.pop(mission_id, [])):
            try:
                if getattr(proc, "poll", lambda: None)() is None:
                    proc.terminate()
            except Exception:
                pass

    def is_stale_callback(self, mission_id: str, expected_generation: int) -> bool:
        """Return True if a worker callback belongs to a cancelled, terminal, or superseded mission."""
        with self._lock:
            rec = self._missions.get(mission_id)
            if rec is None or rec.is_terminal or rec.token.is_cancelled:
                return True
            return rec.generation != expected_generation
