"""J.A.R.V.I.S. 2.3 — MediaPipe Hand-Tracking & Debounced Gesture Engine.

Features:
- Real MediaPipe Hands + OpenCV webcam processing on a dedicated worker thread (never blocks Qt UI)
- Exponential Moving Average (EMA) landmark smoothing for stable 3D component manipulation
- Configurable pinch/release hysteresis thresholds + frame debouncing (prevents accidental double grabs)
- Camera horizontal mirroring support
- Gesture state machine:
  - OPEN_PALM: activate interaction mode
  - PINCH (thumb tip #4 + index tip #8): grab & move selected armor component
  - Release PINCH: release component (triggers snap validation)
  - FIST: cancel current selection
  - TWO_HAND_TRANSFORM: orbit rotation & zoom scaling
  - Hand disappears: safely releases grab and pauses tracking
- Graceful fallback if OpenCV, MediaPipe, camera permission, or webcam hardware is unavailable
"""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Any, Callable, Optional, Sequence

logger = logging.getLogger("jarvis.hand_tracking")


class HandGesture(str, Enum):
    NONE = "NONE"
    OPEN_PALM = "OPEN_PALM"
    PINCH = "PINCH"
    POINTING = "POINTING"
    TWO_FINGER_PAN = "TWO_FINGER_PAN"
    FIST = "FIST"
    TWO_HAND_TRANSFORM = "TWO_HAND_TRANSFORM"
    SWIPE_LEFT = "SWIPE_LEFT"
    SWIPE_RIGHT = "SWIPE_RIGHT"


@dataclass
class HandTrackingConfig:
    pinch_threshold: float = 0.065
    release_threshold: float = 0.095  # Hysteresis > pinch_threshold to avoid jittery release/re-grab
    debounce_frames: int = 2
    smoothing_alpha: float = 0.35
    mirror_camera: bool = True
    lost_frames_before_release: int = 5
    target_fps: int = 24
    camera_index: int = 0
    swipe_window_sec: float = 0.4
    swipe_min_dx: float = 0.18
    swipe_min_speed: float = 0.55
    swipe_max_dy: float = 0.14
    swipe_cooldown_sec: float = 1.0
    mirror_swipe: bool = False


@dataclass(frozen=True)
class GestureFrameState:
    gesture: HandGesture
    interaction_active: bool
    cursor_world: tuple[float, float, float]  # Mapped into armor 3D space
    pinch_distance: float
    two_hand_scale_delta: float = 1.0
    two_hand_yaw_delta: float = 0.0
    hand_count: int = 0
    camera_status: str = "IDLE"
    event: str = ""  # "GRAB", "MOVE", "RELEASE", "CANCEL", "TRANSFORM", "PAUSED", "HIGHLIGHT", "PAN", "SWIPE_NEXT", "SWIPE_PREV", ""
    pan_delta_xy: tuple[float, float] = (0.0, 0.0)
    confidence: float = 0.0
    landmarks_2d: tuple[tuple[float, float], ...] = ()
    fallback_code: str = ""
    cursor_norm_xy: tuple[float, float] = (0.5, 0.5)


class LandmarkSmoother:
    """Exponential moving average (EMA) smoother for 21-point 3D hand landmarks."""

    def __init__(self, alpha: float = 0.35) -> None:
        self.alpha = max(0.05, min(1.0, float(alpha)))
        self._prev: Optional[list[tuple[float, float, float]]] = None

    def reset(self) -> None:
        self._prev = None

    def smooth(self, points: Sequence[tuple[float, float, float]]) -> list[tuple[float, float, float]]:
        pts = [(float(p[0]), float(p[1]), float(p[2])) for p in points]
        if self._prev is None or len(self._prev) != len(pts):
            self._prev = pts
            return list(pts)
        a = self.alpha
        out = [
            (
                a * cur[0] + (1.0 - a) * prv[0],
                a * cur[1] + (1.0 - a) * prv[1],
                a * cur[2] + (1.0 - a) * prv[2],
            )
            for cur, prv in zip(pts, self._prev)
        ]
        self._prev = out
        return out


class HandGestureProcessor:
    """Pure-Python deterministic gesture classifier & debouncer driven by 21-point MediaPipe hand landmarks."""

    def __init__(self, config: Optional[HandTrackingConfig] = None) -> None:
        self.config = config or HandTrackingConfig()
        self._smoother = LandmarkSmoother(alpha=self.config.smoothing_alpha)
        self._stable_gesture: HandGesture = HandGesture.NONE
        self._candidate_gesture: HandGesture = HandGesture.NONE
        self._candidate_frames: int = 0
        self._lost_frames: int = 0
        self._interaction_active: bool = False
        self._pinch_active: bool = False
        self._prev_two_hand_dist: Optional[float] = None
        self._prev_two_hand_cx: Optional[float] = None
        self._palm_history: deque[tuple[float, float, float]] = deque()
        self._last_swipe_ts: float = -1e9
        self._prev_pan_xy: Optional[tuple[float, float]] = None

    @staticmethod
    def _dist2d(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
        return math.hypot(a[0] - b[0], a[1] - b[1])

    def _classify_single_hand(self, lm: list[tuple[float, float, float]]) -> tuple[HandGesture, float]:
        if len(lm) < 21:
            return HandGesture.NONE, 1.0

        wrist = lm[0]
        thumb_tip = lm[4]
        index_tip, index_pip = lm[8], lm[6]
        middle_tip, middle_pip = lm[12], lm[10]
        ring_tip, ring_pip = lm[16], lm[14]
        pinky_tip, pinky_pip = lm[20], lm[18]

        pinch_dist = self._dist2d(thumb_tip, index_tip)

        # Check individual finger extensions (all 4 curled = FIST, never misclassified as PINCH)
        idx_ext = self._dist2d(index_tip, wrist) > self._dist2d(index_pip, wrist) * 1.12
        mid_ext = self._dist2d(middle_tip, wrist) > self._dist2d(middle_pip, wrist) * 1.12
        rng_ext = self._dist2d(ring_tip, wrist) > self._dist2d(ring_pip, wrist) * 1.12
        pnk_ext = self._dist2d(pinky_tip, wrist) > self._dist2d(pinky_pip, wrist) * 1.12
        extended = int(idx_ext) + int(mid_ext) + int(rng_ext) + int(pnk_ext)

        if extended == 0:
            return HandGesture.FIST, pinch_dist

        # Hysteresis for pinch grab vs release
        if self._pinch_active:
            if pinch_dist <= self.config.release_threshold:
                return HandGesture.PINCH, pinch_dist
        elif pinch_dist <= self.config.pinch_threshold:
            return HandGesture.PINCH, pinch_dist

        # Two-finger pan (index + middle extended, ring & pinky curled)
        if idx_ext and mid_ext and not rng_ext and not pnk_ext:
            return HandGesture.TWO_FINGER_PAN, pinch_dist
        # Single-finger pointing (only index extended)
        if idx_ext and not mid_ext and not rng_ext and not pnk_ext:
            return HandGesture.POINTING, pinch_dist
        if extended >= 3:
            return HandGesture.OPEN_PALM, pinch_dist
        return self._stable_gesture if self._stable_gesture != HandGesture.NONE else HandGesture.OPEN_PALM, pinch_dist

    def _to_world_coords(self, norm_pt: tuple[float, float, float]) -> tuple[float, float, float]:
        nx = (1.0 - norm_pt[0]) if self.config.mirror_camera else norm_pt[0]
        ny = norm_pt[1]
        nz = norm_pt[2]
        # Map normalized [0..1] camera frame into humanoid armor 3D workspace: x in [-2, 2], y in [-1.6, 1.8], z in [-0.8, 0.8]
        wx = (nx - 0.5) * 4.0
        wy = (0.5 - ny) * 3.4 + 0.1
        wz = max(-0.8, min(0.8, -nz * 2.5))
        return (round(wx, 4), round(wy, 4), round(wz, 4))

    def process_landmarks(
        self,
        hands_landmarks: Sequence[Sequence[tuple[float, float, float]]],
        camera_status: str = "ACTIVE",
        timestamp: Optional[float] = None,
    ) -> GestureFrameState:
        """Process 0, 1, or 2 detected hands (each 21 normalized (x,y,z) landmarks) into a debounced GestureFrameState."""
        hand_count = len(hands_landmarks)
        now = time.monotonic() if timestamp is None else float(timestamp)
        if hand_count == 0:
            self._palm_history.clear()
            self._lost_frames += 1
            self._prev_two_hand_dist = None
            self._prev_two_hand_cx = None
            if self._lost_frames >= self.config.lost_frames_before_release:
                was_pinching = self._pinch_active
                self._pinch_active = False
                self._interaction_active = False
                self._stable_gesture = HandGesture.NONE
                self._smoother.reset()
                return GestureFrameState(
                    gesture=HandGesture.NONE,
                    interaction_active=False,
                    cursor_world=(0.0, 0.0, 0.0),
                    pinch_distance=1.0,
                    hand_count=0,
                    camera_status=camera_status,
                    event="RELEASE" if was_pinching else "PAUSED",
                )
            return GestureFrameState(
                gesture=self._stable_gesture,
                interaction_active=self._interaction_active,
                cursor_world=(0.0, 0.0, 0.0),
                pinch_distance=1.0,
                hand_count=0,
                camera_status=camera_status,
                event="",
            )

        self._lost_frames = 0

        # Two-hand rotation / scaling interaction
        if hand_count >= 2 and len(hands_landmarks[0]) >= 21 and len(hands_landmarks[1]) >= 21:
            self._palm_history.clear()
            p1 = hands_landmarks[0][9]  # middle MCP
            p2 = hands_landmarks[1][9]
            dist = max(0.02, self._dist2d(p1, p2))
            cx = (p1[0] + p2[0]) / 2.0
            scale_delta = 1.0
            yaw_delta = 0.0
            if self._prev_two_hand_dist is not None:
                scale_delta = max(0.85, min(1.18, dist / self._prev_two_hand_dist))
            if self._prev_two_hand_cx is not None:
                dx = cx - self._prev_two_hand_cx
                yaw_delta = (-dx if self.config.mirror_camera else dx) * 180.0
            self._prev_two_hand_dist = dist
            self._prev_two_hand_cx = cx
            self._pinch_active = False
            self._stable_gesture = HandGesture.TWO_HAND_TRANSFORM
            return GestureFrameState(
                gesture=HandGesture.TWO_HAND_TRANSFORM,
                interaction_active=True,
                cursor_world=(0.0, 0.0, 0.0),
                pinch_distance=1.0,
                two_hand_scale_delta=scale_delta,
                two_hand_yaw_delta=yaw_delta,
                hand_count=hand_count,
                camera_status=camera_status,
                event="TRANSFORM",
            )

        self._prev_two_hand_dist = None
        self._prev_two_hand_cx = None

        smoothed = self._smoother.smooth(hands_landmarks[0])
        raw_gesture, pinch_dist = self._classify_single_hand(smoothed)

        # Debounce transitions so transient single-frame glitches don't trigger grabs or cancellations
        if raw_gesture == self._candidate_gesture:
            self._candidate_frames += 1
        else:
            self._candidate_gesture = raw_gesture
            self._candidate_frames = 1

        prev_stable = self._stable_gesture
        if self._candidate_frames >= max(1, self.config.debounce_frames):
            self._stable_gesture = raw_gesture

        # Pinch cursor = midpoint between thumb tip (#4) and index tip (#8)
        mid = (
            (smoothed[4][0] + smoothed[8][0]) * 0.5,
            (smoothed[4][1] + smoothed[8][1]) * 0.5,
            (smoothed[4][2] + smoothed[8][2]) * 0.5,
        )
        world_pos = self._to_world_coords(mid)

        event = ""
        out_gesture = self._stable_gesture
        if self._stable_gesture == HandGesture.OPEN_PALM:
            self._interaction_active = True
            if self._pinch_active:
                self._pinch_active = False
                self._palm_history.clear()
                event = "RELEASE"
            else:
                # Track single open-palm center (landmark #9, middle MCP) over swipe_window_sec
                palm = smoothed[9]
                user_x = (1.0 - palm[0]) if self.config.mirror_camera else palm[0]
                user_y = palm[1]
                self._palm_history.append((now, user_x, user_y))
                cutoff = now - max(0.05, float(self.config.swipe_window_sec))
                while len(self._palm_history) > 1 and self._palm_history[0][0] < cutoff:
                    self._palm_history.popleft()

                if len(self._palm_history) >= 2 and (now - self._last_swipe_ts) >= self.config.swipe_cooldown_sec:
                    t0, x0, y0 = self._palm_history[0]
                    dt = now - t0
                    if dt > 1e-4:
                        dx = user_x - x0
                        if self.config.mirror_swipe:
                            dx = -dx
                        dy = abs(user_y - y0)
                        speed = abs(dx) / dt
                        if (
                            abs(dx) >= self.config.swipe_min_dx
                            and speed >= self.config.swipe_min_speed
                            and dy <= self.config.swipe_max_dy
                        ):
                            self._palm_history.clear()
                            self._last_swipe_ts = now
                            if dx > 0:
                                out_gesture = HandGesture.SWIPE_RIGHT
                                event = "SWIPE_NEXT"
                            else:
                                out_gesture = HandGesture.SWIPE_LEFT
                                event = "SWIPE_PREV"
        elif self._stable_gesture == HandGesture.PINCH:
            self._palm_history.clear()
            self._interaction_active = True
            if not self._pinch_active:
                self._pinch_active = True
                event = "GRAB"
            else:
                event = "MOVE"
        elif self._stable_gesture == HandGesture.POINTING:
            self._palm_history.clear()
            self._prev_pan_xy = None
            self._interaction_active = True
            if self._pinch_active:
                self._pinch_active = False
                event = "RELEASE"
            else:
                event = "HIGHLIGHT"
        elif self._stable_gesture == HandGesture.TWO_FINGER_PAN:
            self._palm_history.clear()
            self._interaction_active = True
            if self._pinch_active:
                self._pinch_active = False
                event = "RELEASE"
                self._prev_pan_xy = None
            else:
                fx = (smoothed[8][0] + smoothed[12][0]) * 0.5
                fy = (smoothed[8][1] + smoothed[12][1]) * 0.5
                ux = (1.0 - fx) if self.config.mirror_camera else fx
                if self._prev_pan_xy is not None:
                    pan_delta = (round((ux - self._prev_pan_xy[0]) * 380.0, 2), round((fy - self._prev_pan_xy[1]) * 320.0, 2))
                else:
                    pan_delta = (0.0, 0.0)
                self._prev_pan_xy = (ux, fy)
                event = "PAN"
        elif self._stable_gesture == HandGesture.FIST:
            self._palm_history.clear()
            self._prev_pan_xy = None
            self._interaction_active = False
            if prev_stable != HandGesture.FIST or self._pinch_active:
                self._pinch_active = False
                event = "CANCEL"
        else:
            self._palm_history.clear()
            self._prev_pan_xy = None

        if self._stable_gesture != HandGesture.TWO_FINGER_PAN:
            pan_delta = (0.0, 0.0)
            self._prev_pan_xy = None

        lm2d = tuple((round((1.0 - pt[0]) if self.config.mirror_camera else pt[0], 4), round(pt[1], 4)) for pt in smoothed[:21])
        conf = min(1.0, max(0.55, 0.72 + (0.25 if self._candidate_frames >= max(1, self.config.debounce_frames) else 0.0)))
        norm_cx = (1.0 - mid[0]) if self.config.mirror_camera else mid[0]
        norm_cy = mid[1]
        return GestureFrameState(
            gesture=out_gesture,
            interaction_active=self._interaction_active,
            cursor_world=world_pos,
            pinch_distance=round(pinch_dist, 4),
            hand_count=hand_count,
            camera_status=camera_status,
            event=event,
            pan_delta_xy=pan_delta,
            confidence=round(conf, 2),
            landmarks_2d=lm2d,
            cursor_norm_xy=(round(max(0.0, min(1.0, norm_cx)), 4), round(max(0.0, min(1.0, norm_cy)), 4)),
        )


class HandTrackingWorker:
    """Thread-safe OpenCV + MediaPipe hand-tracking loop with duplicate-loop prevention & clean release."""

    def __init__(
        self,
        on_gesture: Callable[[GestureFrameState], None],
        on_status: Optional[Callable[[str], None]] = None,
        config: Optional[HandTrackingConfig] = None,
        on_fallback: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self.on_gesture = on_gesture
        self.on_status = on_status or (lambda _s: None)
        self.on_fallback = on_fallback or (lambda _code, _reason: None)
        self.config = config or HandTrackingConfig()
        self.processor = HandGestureProcessor(self.config)
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._running = False

    @property
    def is_running(self) -> bool:
        with self._lock:
            return self._running

    def start(self) -> tuple[bool, str]:
        """Start background MediaPipe camera tracking (prevents duplicate loops; fails gracefully if unavailable)."""
        with self._lock:
            if self._running:
                return True, "Hand tracking is already running."

        try:
            import cv2  # type: ignore
        except ImportError:
            msg = "Camera tracking unavailable: OpenCV (`opencv-python`) is not installed. Mouse/voice mode remains active."
            self.on_status(msg)
            self.on_fallback("UNAVAILABLE", msg)
            return False, msg

        try:
            import mediapipe as mp  # type: ignore
            if not hasattr(mp, "solutions") or not hasattr(mp.solutions, "hands"):
                raise ImportError("mediapipe.solutions.hands unavailable")
        except ImportError:
            msg = "Hand tracking unavailable: MediaPipe (`pip install mediapipe`) is not installed. Mouse/voice mode remains active."
            self.on_status(msg)
            self.on_fallback("UNAVAILABLE", msg)
            return False, msg

        cap = cv2.VideoCapture(self.config.camera_index)
        if not cap or not cap.isOpened():
            if cap:
                cap.release()
            msg = "Camera unavailable or permission denied. Check Windows Privacy -> Camera. Mouse/voice mode remains active."
            self.on_status(msg)
            self.on_fallback("PERMISSION_DENIED", msg)
            return False, msg

        self._stop_event.clear()
        with self._lock:
            self._running = True
            self._thread = threading.Thread(
                target=self._run_loop,
                args=(cv2, mp, cap),
                name="jarvis-mediapipe-hand-tracker",
                daemon=True,
            )
            self._thread.start()
        self.on_status("ACTIVE (MediaPipe Hands)")
        return True, "MediaPipe hand tracking active."

    def _run_loop(self, cv2: Any, mp: Any, cap: Any) -> None:
        hands = None
        frame_interval = 1.0 / max(5, min(60, int(self.config.target_fps)))
        try:
            hands = mp.solutions.hands.Hands(
                static_image_mode=False,
                max_num_hands=2,
                min_detection_confidence=0.65,
                min_tracking_confidence=0.55,
            )
            consecutive_failures = 0
            while not self._stop_event.is_set():
                t0 = time.monotonic()
                ok, frame = cap.read()
                if not ok or frame is None:
                    consecutive_failures += 1
                    if consecutive_failures >= 8:
                        reason = "Webcam disconnected or stopped returning frames. Switched automatically to Mouse Mode."
                        self.on_status("DISCONNECTED — Mouse Fallback Active")
                        self.on_fallback("DISCONNECTED", reason)
                        break
                    self.on_status("CAMERA READ ERROR — checking feed...")
                    time.sleep(0.12)
                    continue
                consecutive_failures = 0
                rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                res = hands.process(rgb)
                detected: list[list[tuple[float, float, float]]] = []
                if res and res.multi_hand_landmarks:
                    for hand_lm in res.multi_hand_landmarks:
                        detected.append([(float(p.x), float(p.y), float(p.z)) for p in hand_lm.landmark])
                state = self.processor.process_landmarks(detected, camera_status="ACTIVE")
                if not self._stop_event.is_set():
                    self.on_gesture(state)
                elapsed = time.monotonic() - t0
                rem = frame_interval - elapsed
                if rem > 0:
                    self._stop_event.wait(rem)
        except Exception as exc:
            logger.warning("HandTrackingWorker stopped due to error: %s", exc)
            self.on_status(f"CAMERA ERROR: {exc}")
            self.on_fallback("TRACKING_ERROR", f"Hand tracking error: {exc}")
        finally:
            if hands is not None:
                try:
                    hands.close()
                except Exception:
                    pass
            try:
                cap.release()
            except Exception:
                pass
            with self._lock:
                self._running = False
            self.on_status("OFFLINE")

    def stop(self, timeout: float = 2.0) -> None:
        """Stop camera loop cleanly and release all OpenCV/MediaPipe resources."""
        self._stop_event.set()
        with self._lock:
            t = self._thread
        if t is not None and t.is_alive() and threading.current_thread() is not t:
            t.join(timeout=timeout)
        with self._lock:
            self._thread = None
            self._running = False
