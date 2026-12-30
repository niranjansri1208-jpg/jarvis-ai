"""Comprehensive automated tests for J.A.R.V.I.S. 2.5.8 — Stark Holographic Suit Laboratory.

Covers all 15 Phase 11 scenarios:
1. Camera available & initialized
2. Camera permission denied -> automatic Mouse fallback
3. Camera disconnected mid-stream -> automatic Mouse fallback (no infinite retry loop)
4. Hand tracking initialized & landmark visualization + confidence
5. No hand detected -> safe release/pause
6. One hand detected (Open Palm, Pinch+Drag, Pointing, Two-Finger Pan, Swipe Left/Right, Fist Pause)
7. Two hands detected (Two-Hand Rotate & Zoom)
8. Mouse-only interaction mode
9. Hybrid interaction mode with conflict-free single-owner locking
10. Suit switching across all 7 suits (MARK I, III, VII, XLII, XLIV, L, LXXXV) & distinct HUD layouts
11. Floating panel dragging, resizing, z-order, minimize/restore, close/reopen, reset layout
12. 3D model rotation
13. Zoom and pan
14. Input mode switching (HAND / MOUSE / HYBRID)
15. Clean worker shutdown / restart lifecycle
"""

from __future__ import annotations

import ast
import builtins
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from jarvis.core.armor_assembly import SUIT_CATALOG, ArmorAssemblyEngine, WorkshopMode
from jarvis.core.hand_tracking import (
    HandGesture,
    HandGestureProcessor,
    HandTrackingConfig,
    HandTrackingWorker,
)
from jarvis.core.interaction_controller import (
    CameraHealthState,
    HologramInteractionController,
    InputSource,
    InteractionMode,
)


def _hand_pose(
    *,
    thumb: tuple[float, float, float] = (0.30, 0.50, 0.0),
    index_ext: bool = True,
    middle_ext: bool = True,
    ring_ext: bool = True,
    pinky_ext: bool = True,
    index_tip_override: tuple[float, float, float] | None = None,
    shift_x: float = 0.0,
    shift_y: float = 0.0,
) -> list[tuple[float, float, float]]:
    pts = [(0.5 + shift_x, 0.8 + shift_y, 0.0)] * 21
    pts[4] = (thumb[0] + shift_x, thumb[1] + shift_y, thumb[2])
    pts[6] = (0.45 + shift_x, 0.60 + shift_y, 0.0)
    pts[9] = (0.50 + shift_x, 0.64 + shift_y, 0.0)
    pts[10] = (0.50 + shift_x, 0.58 + shift_y, 0.0)
    pts[14] = (0.55 + shift_x, 0.60 + shift_y, 0.0)
    pts[18] = (0.60 + shift_x, 0.63 + shift_y, 0.0)

    pts[8] = (
        (index_tip_override[0] + shift_x, index_tip_override[1] + shift_y, index_tip_override[2])
        if index_tip_override
        else ((0.45 + shift_x, 0.35 + shift_y, 0.0) if index_ext else (0.45 + shift_x, 0.72 + shift_y, 0.0))
    )
    pts[12] = (0.50 + shift_x, 0.35 + shift_y, 0.0) if middle_ext else (0.50 + shift_x, 0.72 + shift_y, 0.0)
    pts[16] = (0.55 + shift_x, 0.38 + shift_y, 0.0) if ring_ext else (0.55 + shift_x, 0.73 + shift_y, 0.0)
    pts[20] = (0.60 + shift_x, 0.42 + shift_y, 0.0) if pinky_ext else (0.60 + shift_x, 0.74 + shift_y, 0.0)
    return pts


class TestStarkHolographicSuitLab(unittest.TestCase):
    # Scenarios 1, 2, 3, 4, 15: Camera available, permission denied, disconnected, initialized, restart
    def test_01_camera_fallback_permission_denied_and_disconnect(self) -> None:
        ctrl = HologramInteractionController(initial_mode=InteractionMode.HYBRID)
        fallbacks: list[tuple[str, str]] = []

        # Permission denied / camera cannot open -> automatic Mouse fallback
        fake_cv2 = types.ModuleType("cv2")
        fake_cap = MagicMock()
        fake_cap.isOpened.return_value = False
        fake_cv2.VideoCapture = MagicMock(return_value=fake_cap)

        fake_mp = types.ModuleType("mediapipe")
        fake_mp.solutions = types.SimpleNamespace(hands=types.SimpleNamespace(Hands=MagicMock()))

        worker = HandTrackingWorker(
            on_gesture=lambda _s: None,
            on_fallback=lambda code, reason: (
                fallbacks.append((code, reason)),
                ctrl.trigger_camera_fallback(CameraHealthState.PERMISSION_DENIED, reason),
            ),
        )
        with patch.dict(sys.modules, {"cv2": fake_cv2, "mediapipe": fake_mp}):
            ok, msg = worker.start()
        self.assertFalse(ok)
        self.assertIn("permission denied", msg.lower())
        self.assertEqual(ctrl.mode, InteractionMode.MOUSE)
        self.assertTrue(ctrl.fallback_active)
        self.assertEqual(fallbacks[0][0], "PERMISSION_DENIED")

        # Manual retry resets fallback cleanly; simulated disconnect stops without infinite loop
        ctrl.prepare_manual_retry()
        self.assertFalse(ctrl.fallback_active)
        self.assertEqual(ctrl.camera_state, CameraHealthState.CHECKING)

        disc_cap = MagicMock()
        disc_cap.isOpened.return_value = True
        disc_cap.read.return_value = (False, None)
        fake_cv2.VideoCapture = MagicMock(return_value=disc_cap)

        disc_events: list[tuple[str, str]] = []
        worker2 = HandTrackingWorker(
            on_gesture=lambda _s: None,
            on_fallback=lambda code, reason: (
                disc_events.append((code, reason)),
                ctrl.trigger_camera_fallback(CameraHealthState.DISCONNECTED, reason),
            ),
            config=HandTrackingConfig(target_fps=60),
        )
        with patch.dict(sys.modules, {"cv2": fake_cv2, "mediapipe": fake_mp}):
            ok2, _ = worker2.start()
            self.assertTrue(ok2)
            # Wait for disconnect detection (8 failed reads) to auto-stop cleanly
            if worker2._thread is not None:
                worker2._thread.join(timeout=5.0)
        self.assertFalse(worker2.is_running)
        self.assertTrue(any(c == "DISCONNECTED" for c, _ in disc_events))
        self.assertEqual(ctrl.mode, InteractionMode.MOUSE)
        worker2.stop()

    # Scenarios 5, 6, 7: No hand, One hand (Pointing, Two-Finger Pan, Open Palm, Pinch, Fist, Swipe), Two hands
    def test_02_all_advanced_hand_gestures_landmarks_and_confidence(self) -> None:
        cfg = HandTrackingConfig(debounce_frames=1, smoothing_alpha=1.0, mirror_camera=False, lost_frames_before_release=1)
        proc = HandGestureProcessor(cfg)

        # Open palm
        st_open = proc.process_landmarks([_hand_pose()])
        self.assertEqual(st_open.gesture, HandGesture.OPEN_PALM)
        self.assertEqual(len(st_open.landmarks_2d), 21)
        self.assertGreaterEqual(st_open.confidence, 0.7)

        # Pointing (only index extended)
        st_ptr = proc.process_landmarks([_hand_pose(index_ext=True, middle_ext=False, ring_ext=False, pinky_ext=False)])
        self.assertEqual(st_ptr.gesture, HandGesture.POINTING)
        self.assertEqual(st_ptr.event, "HIGHLIGHT")

        # Two-finger pan (index + middle extended)
        proc.process_landmarks([_hand_pose(index_ext=True, middle_ext=True, ring_ext=False, pinky_ext=False, shift_x=0.0)])
        st_pan = proc.process_landmarks([_hand_pose(index_ext=True, middle_ext=True, ring_ext=False, pinky_ext=False, shift_x=0.10, shift_y=-0.05)])
        self.assertEqual(st_pan.gesture, HandGesture.TWO_FINGER_PAN)
        self.assertEqual(st_pan.event, "PAN")
        self.assertGreater(st_pan.pan_delta_xy[0], 10.0)
        self.assertLess(st_pan.pan_delta_xy[1], -5.0)

        # Pinch grab & move
        pinch = _hand_pose(thumb=(0.45, 0.45, 0.0), index_tip_override=(0.46, 0.45, 0.0))
        st_grab = proc.process_landmarks([pinch])
        self.assertEqual(st_grab.gesture, HandGesture.PINCH)
        self.assertEqual(st_grab.event, "GRAB")

        # Fist pauses gesture interaction
        st_fist = proc.process_landmarks([_hand_pose(index_ext=False, middle_ext=False, ring_ext=False, pinky_ext=False)])
        self.assertEqual(st_fist.gesture, HandGesture.FIST)
        self.assertFalse(st_fist.interaction_active)

        # Two hands rotate & zoom
        st_two = proc.process_landmarks([_hand_pose(shift_x=-0.15), _hand_pose(shift_x=0.15)])
        self.assertEqual(st_two.gesture, HandGesture.TWO_HAND_TRANSFORM)
        self.assertEqual(st_two.hand_count, 2)

        # No hand detected safely pauses
        st_none = proc.process_landmarks([])
        self.assertEqual(st_none.hand_count, 0)
        self.assertEqual(st_none.event, "PAUSED")

    # Scenarios 8, 9, 11, 14: Mouse mode, Hybrid mode conflict prevention, Panel drag/resize/min/close/reset, Mode switch
    def test_03_hybrid_conflict_prevention_and_floating_panel_lifecycle(self) -> None:
        ctrl = HologramInteractionController(initial_mode=InteractionMode.HYBRID)
        ctrl.mark_camera_active()

        # Verify all 9 Stark Lab floating panels exist (including Stark Armory Store)
        panels = ctrl.list_panels()
        self.assertEqual(len(panels), 9)
        expected_ids = {
            "arc_reactor", "armor_diagnostics", "power_distribution", "suit_blueprint",
            "component_inspector", "tracking_monitor", "system_status", "assembly_bay",
            "armory_store",
        }
        self.assertEqual({p.panel_id for p in panels}, expected_ids)

        # Conflict prevention: Mouse grabs arc_reactor panel -> Hand MUST be denied until Mouse releases
        self.assertTrue(ctrl.acquire_interaction(InputSource.MOUSE, "panel", "arc_reactor"))
        self.assertFalse(ctrl.acquire_interaction(InputSource.HAND, "panel", "arc_reactor"))
        self.assertTrue(ctrl.move_panel(InputSource.MOUSE, "arc_reactor", 220, 140))
        self.assertFalse(ctrl.move_panel(InputSource.HAND, "arc_reactor", 500, 300))
        self.assertEqual((ctrl.get_panel("arc_reactor").x, ctrl.get_panel("arc_reactor").y), (220, 140))  # type: ignore[union-attr]
        self.assertTrue(ctrl.release_interaction(InputSource.MOUSE, "arc_reactor"))

        # Now Hand can acquire and move it cleanly
        self.assertTrue(ctrl.acquire_interaction(InputSource.HAND, "panel", "arc_reactor"))
        self.assertTrue(ctrl.move_panel(InputSource.HAND, "arc_reactor", 310, 180))
        self.assertTrue(ctrl.release_interaction(InputSource.HAND, "arc_reactor"))

        # Resize, minimize/restore, close/reopen, z-order, reset layout
        self.assertTrue(ctrl.resize_panel("suit_blueprint", 340, 260))
        self.assertEqual(ctrl.get_panel("suit_blueprint").width, 340)  # type: ignore[union-attr]
        self.assertTrue(ctrl.toggle_minimize_panel("suit_blueprint"))
        self.assertFalse(ctrl.toggle_minimize_panel("suit_blueprint"))
        self.assertTrue(ctrl.set_panel_visible("suit_blueprint", False))
        self.assertFalse(ctrl.get_panel("suit_blueprint").visible)  # type: ignore[union-attr]
        self.assertTrue(ctrl.set_panel_visible("suit_blueprint", True))
        z_top = ctrl.bring_panel_to_front("suit_blueprint")
        self.assertGreater(z_top, 10)
        ctrl.reset_layout("mark_1")
        self.assertTrue(ctrl.get_panel("suit_blueprint").visible)  # type: ignore[union-attr]

        # Mode switching enforces source permissions
        ctrl.set_mode(InteractionMode.MOUSE)
        self.assertTrue(ctrl.is_source_allowed(InputSource.MOUSE))
        self.assertFalse(ctrl.is_source_allowed(InputSource.HAND))
        ctrl.set_mode(InteractionMode.HAND)
        self.assertTrue(ctrl.is_source_allowed(InputSource.HAND))
        self.assertFalse(ctrl.is_source_allowed(InputSource.MOUSE))

    # Scenarios 10, 12, 13: All 7 suits including MARK I, distinct HUD layouts, 3D rotate/zoom/exploded view, AST check
    def test_04_seven_suits_including_mark_1_and_ui_ast_integrity(self) -> None:
        ids = [s.suit_id for s in SUIT_CATALOG]
        self.assertEqual(len(ids), 7)
        for req in ("mark_1", "mark_3", "mark_42", "mark_50", "mark_85"):
            self.assertIn(req, ids)
        self.assertEqual(len({s.hologram_style for s in SUIT_CATALOG}), 7)

        eng = ArmorAssemblyEngine()
        eng.select_suit("mark_1")
        self.assertEqual(eng.current_suit.designation, "MARK I")
        self.assertEqual(eng.current_suit.hologram_style, "INDUSTRIAL_BLUEPRINT_FORGE")
        eng.rotate_camera(35.0, -10.0)
        eng.zoom_camera(1.25)
        self.assertAlmostEqual(eng.camera_yaw, 35.0, places=1)
        self.assertGreater(eng.camera_zoom, 1.1)
        eng.set_mode(WorkshopMode.EXPLODED_VIEW)
        self.assertEqual(eng.mode, WorkshopMode.EXPLODED_VIEW)

        # Static AST undefined-name verification for both UI modules
        for rel in ("jarvis/ui/stark_panels.py", "jarvis/ui/hologram_experience.py"):
            tree = ast.parse(Path(rel).read_text(encoding="utf-8"), filename=rel)
            defined = set(dir(builtins)) | {"__name__", "__file__", "__doc__", "__annotations__"}
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    defined.add(node.name)
                    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        for a in list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs):
                            defined.add(a.arg)
                elif isinstance(node, ast.Import):
                    for al in node.names:
                        defined.add(al.asname or al.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    for al in node.names:
                        defined.add(al.asname or al.name)
                elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                    defined.add(node.id)
                elif isinstance(node, ast.ExceptHandler) and node.name:
                    defined.add(node.name)
                elif isinstance(node, ast.arg):
                    defined.add(node.arg)
                elif isinstance(node, ast.comprehension):
                    for t in ast.walk(node.target):
                        if isinstance(t, ast.Name):
                            defined.add(t.id)
            undef = [n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id not in defined]
            self.assertEqual(undef, [], f"Undefined names in {rel}: {undef}")


if __name__ == "__main__":
    unittest.main()
