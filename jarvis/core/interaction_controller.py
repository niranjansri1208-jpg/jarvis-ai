"""Stark Holographic Suit Lab — Advanced Per-Object Hybrid Interaction, Camera Fallback & Panel Controller.

Provides:
- Three explicit interaction modes: HAND, MOUSE, HYBRID.
- Per-object ownership (`_object_locks` keyed by `(target_kind, target_id)`):
  - Mouse and Hand can control DIFFERENT objects simultaneously in HYBRID mode (e.g., Mouse
    dragging one floating panel while Hand drags another panel or a 3D armor component).
  - Simultaneous ownership of the SAME object is strictly blocked.
  - Camera disconnect or lost hand tracking safely releases ONLY Hand locks without interrupting
    an active Mouse drag (and vice versa).
- Deterministic panel hit-testing (`hit_test_panel`) in z-order distinguishing button zones
  (preventing accidental hand activation of minimize/close buttons), resize corner grips,
  title bars, and panel bodies.
- Gesture-based & mouse-based panel moving and resizing with strict min/max dimension clamping.
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Optional


class InteractionMode(str, Enum):
    HAND = "HAND"
    MOUSE = "MOUSE"
    HYBRID = "HYBRID"


class InputSource(str, Enum):
    MOUSE = "MOUSE"
    HAND = "HAND"


class CameraHealthState(str, Enum):
    IDLE = "IDLE"
    CHECKING = "CHECKING"
    ACTIVE = "ACTIVE"
    UNAVAILABLE = "UNAVAILABLE"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    DISCONNECTED = "DISCONNECTED"
    TRACKING_ERROR = "TRACKING_ERROR"


@dataclass
class ActiveDragLock:
    source: InputSource
    target_kind: str  # "component", "panel", "camera"
    target_id: str
    operation: str = "move"  # "move", "resize", "orbit", "pan"
    acquired_at: float = field(default_factory=time.monotonic)


@dataclass
class FloatingPanelState:
    panel_id: str
    title: str
    x: int
    y: int
    width: int
    height: int
    z_index: int = 1
    minimized: bool = False
    visible: bool = True
    resizable: bool = True
    min_width: int = 210
    min_height: int = 120
    max_width: int = 560
    max_height: int = 480


DEFAULT_PANEL_SPECS: tuple[tuple[str, str, int, int, int, int], ...] = (
    ("arc_reactor", "ARC REACTOR CORE", 16, 16, 250, 175),
    ("armor_diagnostics", "ARMOR DIAGNOSTICS", 16, 204, 250, 170),
    ("power_distribution", "POWER DISTRIBUTION", 16, 386, 250, 170),
    ("suit_blueprint", "SUIT BLUEPRINT", 890, 16, 270, 185),
    ("component_inspector", "COMPONENT INSPECTOR", 890, 212, 270, 185),
    ("tracking_monitor", "HAND & INPUT MONITOR", 890, 408, 270, 185),
    ("system_status", "LAB SYSTEM STATUS", 282, 465, 310, 130),
    ("assembly_bay", "MODULAR ARMOR BAY", 604, 465, 274, 130),
    ("armory_store", "STARK ARMORY STORE", 278, 16, 285, 300),
)

SUIT_HUD_LAYOUT_OFFSETS: dict[str, dict[str, tuple[int, int]]] = {
    "mark_1": {
        "suit_blueprint": (16, 16),
        "arc_reactor": (890, 16),
        "armor_diagnostics": (16, 212),
        "power_distribution": (890, 204),
    },
    "mark_3": {
        "arc_reactor": (16, 16),
        "armor_diagnostics": (16, 204),
        "suit_blueprint": (890, 16),
        "component_inspector": (890, 212),
    },
    "mark_42": {
        "assembly_bay": (16, 16),
        "component_inspector": (16, 162),
        "arc_reactor": (890, 16),
        "power_distribution": (890, 204),
    },
    "mark_50": {
        "arc_reactor": (16, 16),
        "power_distribution": (16, 204),
        "tracking_monitor": (890, 16),
        "suit_blueprint": (890, 212),
    },
    "mark_85": {
        "arc_reactor": (16, 16),
        "suit_blueprint": (16, 204),
        "armor_diagnostics": (890, 16),
        "power_distribution": (890, 204),
    },
}


class HologramInteractionController:
    """Arbitrates per-object Hand + Mouse Hybrid ownership, camera fallback, and floating panels."""

    def __init__(self, initial_mode: InteractionMode = InteractionMode.HYBRID) -> None:
        self._lock = threading.RLock()
        self._mode: InteractionMode = initial_mode
        self._camera_state: CameraHealthState = CameraHealthState.IDLE
        self._fallback_reason: str = ""
        self._fallback_active: bool = False
        # Per-object ownership map: (target_kind, target_id) -> ActiveDragLock
        self._object_locks: dict[tuple[str, str], ActiveDragLock] = {}
        # Active lock held by each input source (1 target per source, independent across sources)
        self._source_locks: dict[InputSource, tuple[str, str]] = {}
        self._selected_objects: dict[InputSource, tuple[str, str]] = {}
        self._highlighted_object: Optional[tuple[str, str]] = None
        self._panels: dict[str, FloatingPanelState] = {}
        self._z_counter: int = 10
        self._current_suit_id: str = "mark_85"
        self.reset_layout(suit_id=self._current_suit_id)

    # ── Interaction Mode Management ───────────────────────────────────────

    @property
    def mode(self) -> InteractionMode:
        with self._lock:
            return self._mode

    @property
    def camera_state(self) -> CameraHealthState:
        with self._lock:
            return self._camera_state

    @property
    def fallback_active(self) -> bool:
        with self._lock:
            return self._fallback_active

    @property
    def fallback_reason(self) -> str:
        with self._lock:
            return self._fallback_reason

    @property
    def active_lock(self) -> Optional[ActiveDragLock]:
        """Return the most recently acquired active lock (for backward-compatible callers)."""
        with self._lock:
            if not self._object_locks:
                return None
            return max(self._object_locks.values(), key=lambda lk: lk.acquired_at)

    def get_source_lock(self, source: InputSource) -> Optional[ActiveDragLock]:
        with self._lock:
            key = self._source_locks.get(source)
            return self._object_locks.get(key) if key is not None else None

    def get_object_owner(self, target_kind: str, target_id: str) -> Optional[InputSource]:
        with self._lock:
            lk = self._object_locks.get((target_kind, target_id))
            return lk.source if lk is not None else None

    def set_mode(self, mode: InteractionMode) -> InteractionMode:
        with self._lock:
            if mode != self._mode:
                if mode == InteractionMode.MOUSE:
                    self.release_all_for_source(InputSource.HAND)
                elif mode == InteractionMode.HAND:
                    self.release_all_for_source(InputSource.MOUSE)
                self._mode = mode
            return self._mode

    def is_source_allowed(self, source: InputSource) -> bool:
        with self._lock:
            if self._mode == InteractionMode.HYBRID:
                if source == InputSource.HAND and self._camera_state not in (CameraHealthState.ACTIVE, CameraHealthState.IDLE):
                    return False
                return True
            if self._mode == InteractionMode.MOUSE:
                return source == InputSource.MOUSE
            if self._mode == InteractionMode.HAND:
                return source == InputSource.HAND
            return False

    # ── Per-Object Conflict-Free Ownership ────────────────────────────────

    def acquire_interaction(
        self,
        source: InputSource,
        target_kind: str,
        target_id: str,
        operation: str = "move",
    ) -> bool:
        """Acquire exclusive per-object ownership; Mouse and Hand can own separate objects simultaneously."""
        with self._lock:
            if not self.is_source_allowed(source):
                return False
            obj_key = (target_kind, target_id)
            existing_obj_lock = self._object_locks.get(obj_key)
            if existing_obj_lock is not None:
                if existing_obj_lock.source == source:
                    existing_obj_lock.operation = operation
                    return True
                # Owned by the OTHER input source -> reject conflict
                return False

            # If this source already owns a different object, release its previous lock cleanly
            prev_key = self._source_locks.get(source)
            if prev_key is not None and prev_key != obj_key:
                self._object_locks.pop(prev_key, None)

            lock = ActiveDragLock(source=source, target_kind=target_kind, target_id=target_id, operation=operation)
            self._object_locks[obj_key] = lock
            self._source_locks[source] = obj_key
            self._selected_objects[source] = obj_key
            return True

    def can_manipulate(self, source: InputSource, target_kind: str, target_id: str) -> bool:
        with self._lock:
            if not self.is_source_allowed(source):
                return False
            lk = self._object_locks.get((target_kind, target_id))
            return lk is not None and lk.source == source

    def release_interaction(self, source: InputSource, target_id: Optional[str] = None) -> bool:
        with self._lock:
            key = self._source_locks.get(source)
            if key is None:
                return False
            if target_id is not None and key[1] != target_id:
                return False
            self._source_locks.pop(source, None)
            self._object_locks.pop(key, None)
            return True

    def release_all_for_source(self, source: InputSource) -> Optional[ActiveDragLock]:
        """Release ONLY locks held by `source`, never interrupting the other input source."""
        with self._lock:
            key = self._source_locks.pop(source, None)
            if key is None:
                return None
            return self._object_locks.pop(key, None)

    def set_highlight(self, source: InputSource, target_kind: str, target_id: str) -> bool:
        with self._lock:
            if not self.is_source_allowed(source):
                return False
            self._highlighted_object = (target_kind, target_id)
            return True

    def clear_highlight(self) -> None:
        with self._lock:
            self._highlighted_object = None

    def get_highlight(self) -> Optional[tuple[str, str]]:
        with self._lock:
            return self._highlighted_object

    # ── Intelligent Camera Fallback State Machine ─────────────────────────

    def mark_camera_checking(self) -> None:
        with self._lock:
            self._camera_state = CameraHealthState.CHECKING

    def mark_camera_active(self) -> None:
        with self._lock:
            self._camera_state = CameraHealthState.ACTIVE
            self._fallback_active = False
            self._fallback_reason = ""

    def trigger_camera_fallback(self, state: CameraHealthState, reason: str) -> InteractionMode:
        """Switch to MOUSE mode on any camera failure; safely releases ONLY Hand locks (preserves Mouse drag)."""
        with self._lock:
            self._camera_state = state
            self._fallback_active = True
            self._fallback_reason = reason.strip() or f"Camera fallback ({state.value})"
            self.release_all_for_source(InputSource.HAND)
            self._mode = InteractionMode.MOUSE
            return self._mode

    def prepare_manual_retry(self) -> None:
        with self._lock:
            self._camera_state = CameraHealthState.CHECKING
            self._fallback_active = False
            self._fallback_reason = ""

    # ── Floating Workspace Panels (Hit-Testing, Moving, Resizing, Z-Order) ─

    def reset_layout(self, suit_id: Optional[str] = None, viewport_w: int = 1180, viewport_h: int = 620) -> None:
        with self._lock:
            if suit_id:
                self._current_suit_id = suit_id
            overrides = SUIT_HUD_LAYOUT_OFFSETS.get(self._current_suit_id, {})
            self._z_counter = 10
            self._panels.clear()
            scale_x = max(0.75, viewport_w / 1180.0)
            scale_y = max(0.75, viewport_h / 620.0)
            for idx, (pid, title, dx, dy, dw, dh) in enumerate(DEFAULT_PANEL_SPECS, start=1):
                ox, oy = overrides.get(pid, (dx, dy))
                px = max(8, min(max(8, viewport_w - dw - 8), int(ox * scale_x)))
                py = max(8, min(max(8, viewport_h - dh - 8), int(oy * scale_y)))
                self._panels[pid] = FloatingPanelState(
                    panel_id=pid,
                    title=title,
                    x=px,
                    y=py,
                    width=dw,
                    height=dh,
                    z_index=idx,
                    minimized=False,
                    visible=True,
                )

    def apply_suit_layout(self, suit_id: str, viewport_w: int = 1180, viewport_h: int = 620) -> None:
        with self._lock:
            self._current_suit_id = suit_id
            overrides = SUIT_HUD_LAYOUT_OFFSETS.get(suit_id, {})
            scale_x = max(0.75, viewport_w / 1180.0)
            scale_y = max(0.75, viewport_h / 620.0)
            for pid, _title, dx, dy, _dw, _dh in DEFAULT_PANEL_SPECS:
                st = self._panels.get(pid)
                if st is None:
                    continue
                ox, oy = overrides.get(pid, (dx, dy))
                st.x = max(8, min(max(8, viewport_w - st.width - 8), int(ox * scale_x)))
                st.y = max(8, min(max(8, viewport_h - st.height - 8), int(oy * scale_y)))

    def hit_test_panel(self, px: float, py: float) -> Optional[tuple[str, str]]:
        """Return (panel_id, region) for topmost visible panel under (px, py).

        Regions:
        - 'button': top-right minimize/close button area (blocks accidental hand grabs!)
        - 'resize_corner': bottom-right 24x24 corner grip (when not minimized)
        - 'title_bar': top 30px drag bar
        - 'body': panel interior
        """
        with self._lock:
            top_first = sorted(self._panels.values(), key=lambda p: p.z_index, reverse=True)
            for st in top_first:
                if not st.visible:
                    continue
                eff_h = 34 if st.minimized else st.height
                if st.x <= px <= st.x + st.width and st.y <= py <= st.y + eff_h:
                    lx = px - st.x
                    ly = py - st.y
                    # Top-right minimize/close button zone (52px wide x 28px tall)
                    if ly <= 28 and lx >= st.width - 52:
                        return (st.panel_id, "button")
                    if not st.minimized and st.resizable and lx >= st.width - 24 and ly >= eff_h - 24:
                        return (st.panel_id, "resize_corner")
                    if ly <= 30:
                        return (st.panel_id, "title_bar")
                    return (st.panel_id, "body")
            return None

    def list_panels(self) -> list[FloatingPanelState]:
        with self._lock:
            return sorted(self._panels.values(), key=lambda p: p.z_index)

    def get_panel(self, panel_id: str) -> Optional[FloatingPanelState]:
        with self._lock:
            return self._panels.get(panel_id)

    def bring_panel_to_front(self, panel_id: str) -> int:
        with self._lock:
            st = self._panels.get(panel_id)
            if st is None:
                return 0
            self._z_counter += 1
            st.z_index = self._z_counter
            return st.z_index

    def move_panel(
        self,
        source: InputSource,
        panel_id: str,
        x: int,
        y: int,
        bounds_w: int = 1400,
        bounds_h: int = 900,
    ) -> bool:
        with self._lock:
            if not self.can_manipulate(source, "panel", panel_id):
                return False
            st = self._panels.get(panel_id)
            if st is None:
                return False
            st.x = max(4, min(max(4, bounds_w - st.width - 4), int(x)))
            st.y = max(4, min(max(4, bounds_h - 42), int(y)))
            return True

    def resize_panel(self, panel_id: str, width: int, height: int) -> bool:
        with self._lock:
            st = self._panels.get(panel_id)
            if st is None or not st.resizable:
                return False
            st.width = max(st.min_width, min(st.max_width, int(width)))
            st.height = max(st.min_height, min(st.max_height, int(height)))
            return True

    def resize_panel_by_source(
        self,
        source: InputSource,
        panel_id: str,
        width: int,
        height: int,
    ) -> bool:
        with self._lock:
            if not self.can_manipulate(source, "panel", panel_id):
                return False
            return self.resize_panel(panel_id, width, height)

    def toggle_minimize_panel(self, panel_id: str) -> Optional[bool]:
        with self._lock:
            st = self._panels.get(panel_id)
            if st is None:
                return None
            st.minimized = not st.minimized
            return st.minimized

    def set_panel_visible(self, panel_id: str, visible: bool) -> bool:
        with self._lock:
            st = self._panels.get(panel_id)
            if st is None:
                return False
            st.visible = bool(visible)
            if visible:
                self.bring_panel_to_front(panel_id)
            return True

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "mode": self._mode.value,
                "camera_state": self._camera_state.value,
                "fallback_active": self._fallback_active,
                "fallback_reason": self._fallback_reason,
                "active_locks": [
                    {
                        "source": lk.source.value,
                        "target_kind": lk.target_kind,
                        "target_id": lk.target_id,
                        "operation": lk.operation,
                    }
                    for lk in self._object_locks.values()
                ],
                "visible_panels": sum(1 for p in self._panels.values() if p.visible),
                "total_panels": len(self._panels),
            }
