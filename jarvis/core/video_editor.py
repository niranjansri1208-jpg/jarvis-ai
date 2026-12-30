"""Professional Video Editing Suite for J.A.R.V.I.S.

1. Live Timeline, Effects & Transitions Control for CapCut Desktop & Adobe Premiere Pro:
   - Premiere Pro: Split/Razor (Ctrl+K), Cross Dissolve Video Transition (Ctrl+D),
     Audio Transition (Ctrl+Shift+D), Effects Panel (Shift+7), Effect Controls (Shift+5),
     Play/Pause, Delete, Undo, Export (Ctrl+M).
   - CapCut Desktop: Split (Ctrl+B), Play/Pause, Delete, Undo, Export (Ctrl+E), plus
     Automated Mouse Drag-and-Drop of Effects & Transitions from the CapCut Effects/Transitions
     panel onto the Timeline playhead!
2. Automated Video Rendering & Effects via MoviePy:
   - Trim, speed up/slow down, fade-in/fade-out transitions, black & white, mirror, and color/contrast effects.
"""

from __future__ import annotations

import os
import tempfile
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional


EDITOR_SHORTCUTS: dict[str, dict[str, str]] = {
    "capcut": {
        "split": "^b",
        "razor": "^b",
        "play": " ",
        "pause": " ",
        "delete": "{DEL}",
        "undo": "^z",
        "redo": "^+z",
        "export": "^e",
    },
    "premiere": {
        "split": "^k",
        "razor": "^k",
        "transition": "^d",          # Ctrl+D: Apply Default Video Transition (Cross Dissolve)
        "cross dissolve": "^d",
        "audio transition": "^+d",   # Ctrl+Shift+D: Apply Default Audio Transition
        "effects": "+7",             # Shift+7: Open Effects Panel
        "effect controls": "+5",     # Shift+5: Open Effect Controls Panel
        "play": " ",
        "pause": " ",
        "delete": "{DEL}",
        "undo": "^z",
        "redo": "^+z",
        "export": "^m",
    },
}

EDITOR_WINDOW_TITLES: dict[str, str] = {
    "capcut": "CapCut",
    "premiere": "Adobe Premiere Pro",
}


@dataclass
class VideoResult:
    ok: bool
    message: str
    output_path: Optional[Path] = None


class VideoEditingSuite:
    """Controls CapCut & Premiere Pro timelines/effects/transitions and renders .mp4 edits via MoviePy."""

    def __init__(self, render_dir: Optional[Path] = None) -> None:
        if render_dir is not None:
            self.render_dir = Path(render_dir)
        else:
            desktop = Path.home() / "Desktop"
            self.render_dir = (desktop if desktop.exists() else Path.home()) / "Jarvis_Creations" / "renders"
        try:
            self.render_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            self.render_dir = Path(tempfile.gettempdir()) / "Jarvis_Creations" / "renders"
            self.render_dir.mkdir(parents=True, exist_ok=True)

    # ── Live Timeline & Premiere Pro Transition/Effect Shortcuts ──────────

    def trigger_timeline_action(self, editor: str, action: str) -> VideoResult:
        ed_key = "premiere" if "premiere" in editor.lower() else "capcut"
        act_key = action.strip().lower()
        shortcut = EDITOR_SHORTCUTS[ed_key].get(act_key)
        if not shortcut:
            return VideoResult(
                ok=False,
                message=f"Unsupported action '{action}' for {ed_key}.",
            )

        title = EDITOR_WINDOW_TITLES[ed_key]
        if os.name != "nt":
            return VideoResult(
                ok=True,
                message=f"Timeline command '{act_key}' ({shortcut}) for {title} is ready (executes natively on Windows 10/11).",
            )

        ps_script = (
            "$wshell = New-Object -ComObject WScript.Shell; "
            f"$ok = $wshell.AppActivate('{title}'); "
            "if ($ok) { Start-Sleep -Milliseconds 130; "
            f"$wshell.SendKeys('{shortcut}'); Write-Output 'OK' }} "
            "else { Write-Output 'NOT_RUNNING' }"
        )
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps_script],
                capture_output=True,
                text=True,
                timeout=6,
            )
            out = (proc.stdout or "").strip()
            if "NOT_RUNNING" in out:
                return VideoResult(
                    ok=False,
                    message=f"{title} does not appear to be open right now, sir. Say 'open {ed_key}' first.",
                )
            return VideoResult(ok=True, message=f"Executed '{act_key}' on {title}, sir.")
        except Exception as exc:
            return VideoResult(ok=False, message=f"Timeline control failed: {exc}")

    # ── Premiere Pro Effect Search & Auto-Apply ───────────────────────────

    @staticmethod
    def _escape_sendkeys(text: str) -> str:
        """Escape PowerShell WScript.Shell SendKeys metacharacters (+ ^ % ~ ( ) { } [ ])."""
        escaped = "".join(f"{{{ch}}}" if ch in "+^%~(){}[]" else ch for ch in text)
        return escaped.replace("'", "''")

    def apply_premiere_effect(self, effect_name: str, auto_apply: bool = True) -> VideoResult:
        """Open Premiere Pro Effects panel (Shift+7), search for the effect, and auto-apply it
        to the selected timeline clip (Down + Enter)."""
        eff = effect_name.strip()
        if not eff:
            return self.trigger_timeline_action("premiere", "transition")

        if os.name != "nt":
            action_note = "Shift+7 -> search -> Down+Enter auto-apply" if auto_apply else "Shift+7 -> search"
            return VideoResult(
                ok=True,
                message=f"Premiere Pro effect '{eff}' ({action_note}) ready on Windows 10/11, sir.",
            )

        safe_eff = self._escape_sendkeys(eff)
        apply_steps = (
            "Start-Sleep -Milliseconds 320; "
            "$wshell.SendKeys('{TAB}'); Start-Sleep -Milliseconds 100; "
            "$wshell.SendKeys('{DOWN}'); Start-Sleep -Milliseconds 90; "
            "$wshell.SendKeys('{DOWN}'); Start-Sleep -Milliseconds 90; "
            "$wshell.SendKeys('{ENTER}'); "
            if auto_apply
            else ""
        )
        ps_script = (
            "$wshell = New-Object -ComObject WScript.Shell; "
            "$ok = $wshell.AppActivate('Adobe Premiere Pro'); "
            "if (-not $ok) { Write-Output 'NOT_RUNNING'; exit }; "
            "Start-Sleep -Milliseconds 150; "
            "$wshell.SendKeys('+7'); Start-Sleep -Milliseconds 180; "
            "$wshell.SendKeys('^f'); Start-Sleep -Milliseconds 120; "
            "$wshell.SendKeys('^a'); Start-Sleep -Milliseconds 60; "
            "$wshell.SendKeys('{BACKSPACE}'); Start-Sleep -Milliseconds 60; "
            f"$wshell.SendKeys('{safe_eff}'); "
            f"{apply_steps}"
            "Write-Output 'OK'"
        )
        try:
            proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], capture_output=True, text=True, timeout=8)
            if "NOT_RUNNING" in (proc.stdout or ""):
                return VideoResult(ok=False, message="Adobe Premiere Pro is not open right now, sir. Say 'open premiere pro' first.")
            verb = "searched and applied" if auto_apply else "filtered for"
            return VideoResult(
                ok=True,
                message=f"Opened Premiere Pro Effects panel, {verb} '{eff}' on the selected clip, sir.",
            )
        except Exception as exc:
            return VideoResult(ok=False, message=f"Premiere Pro effect apply failed: {exc}")

    # ── CapCut Desktop Search + Drag-and-Drop Effects & Transitions ───────

    def drag_drop_capcut_effect(self, kind: str = "transition", name: str = "") -> VideoResult:
        """Focus CapCut, select Effects/Transitions tab, optionally search for the named item,
        and smoothly drag the top matching card onto the timeline."""
        kind_low = "effect" if "effect" in kind.lower() else "transition"
        clean_name = name.strip()
        item_label = f"{clean_name} {kind_low}".strip()

        if os.name != "nt":
            search_note = f"search '{clean_name}' then drag" if clean_name else "drag top card"
            return VideoResult(
                ok=True,
                message=f"CapCut drag-and-drop for '{item_label}' ready ({search_note} from {kind_low}s panel to timeline on Windows 10/11), sir.",
            )

        try:
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.windll.user32

            # Focus CapCut window
            ps_focus = (
                "$wshell = New-Object -ComObject WScript.Shell; "
                "if ($wshell.AppActivate('CapCut')) { Write-Output 'OK' } else { Write-Output 'NOT_RUNNING' }"
            )
            proc = subprocess.run(["powershell", "-NoProfile", "-Command", ps_focus], capture_output=True, text=True, timeout=5)
            if "NOT_RUNNING" in (proc.stdout or ""):
                return VideoResult(ok=False, message="CapCut is not open right now, sir. Say 'open capcut' first.")
            time.sleep(0.25)

            hwnd = user32.GetForegroundWindow()
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            w = max(800, rect.right - rect.left)
            h = max(500, rect.bottom - rect.top)

            # CapCut standard layout ratios:
            # Top-left toolbar tabs: Effects (~31% X, 6.2% Y), Transitions (~36% X, 6.2% Y)
            tab_x = int(rect.left + w * (0.31 if kind_low == "effect" else 0.36))
            tab_y = int(rect.top + h * 0.062)
            user32.SetCursorPos(tab_x, tab_y)
            user32.mouse_event(0x0002, 0, 0, 0, 0)  # Left down
            user32.mouse_event(0x0004, 0, 0, 0, 0)  # Left up
            time.sleep(0.25)

            # If a specific effect/transition name was requested, click CapCut's search box and filter first
            if clean_name:
                search_x = int(rect.left + w * 0.145)
                search_y = int(rect.top + h * 0.122)
                user32.SetCursorPos(search_x, search_y)
                user32.mouse_event(0x0002, 0, 0, 0, 0)
                user32.mouse_event(0x0004, 0, 0, 0, 0)
                time.sleep(0.15)
                safe_q = self._escape_sendkeys(clean_name)
                ps_search = (
                    "$wshell = New-Object -ComObject WScript.Shell; "
                    "$wshell.SendKeys('^a'); Start-Sleep -Milliseconds 60; "
                    "$wshell.SendKeys('{BACKSPACE}'); Start-Sleep -Milliseconds 60; "
                    f"$wshell.SendKeys('{safe_q}{{ENTER}}')"
                )
                subprocess.run(["powershell", "-NoProfile", "-Command", ps_search], capture_output=True, text=True, timeout=5)
                time.sleep(0.45)

            # Drag from first matching card in the left library grid -> timeline track center
            src_x = int(rect.left + w * 0.145)
            src_y = int(rect.top + h * 0.245)
            dst_x = int(rect.left + w * 0.48)
            dst_y = int(rect.top + h * 0.76)

            user32.SetCursorPos(src_x, src_y)
            time.sleep(0.1)
            user32.mouse_event(0x0002, 0, 0, 0, 0)  # Mouse down on effect/transition card
            steps = 18
            for i in range(1, steps + 1):
                ix = int(src_x + (dst_x - src_x) * (i / steps))
                iy = int(src_y + (dst_y - src_y) * (i / steps))
                user32.SetCursorPos(ix, iy)
                time.sleep(0.018)
            user32.mouse_event(0x0004, 0, 0, 0, 0)  # Drop onto timeline

            msg = (
                f"Searched for '{clean_name}' in CapCut and dragged the {kind_low} onto your timeline, sir."
                if clean_name
                else f"Dragged and dropped {item_label} onto your CapCut timeline, sir."
            )
            return VideoResult(ok=True, message=msg)
        except Exception as exc:
            return VideoResult(ok=False, message=f"CapCut drag-and-drop failed: {exc}")

    # ── Automated Background Video Rendering & Effects (MoviePy) ──────────

    def render_video_edit(
        self,
        input_path: Path | str,
        start_sec: Optional[float] = None,
        end_sec: Optional[float] = None,
        speed_factor: float = 1.0,
        effect: str = "",
        output_path: Optional[Path | str] = None,
    ) -> VideoResult:
        """Trim, speed up, or apply fade transitions & visual effects to an .mp4 file via MoviePy."""
        src = Path(input_path).expanduser()
        if not src.exists() or not src.is_file():
            return VideoResult(ok=False, message=f"Video file not found: {src}")

        try:
            try:
                from moviepy import VideoFileClip  # type: ignore
                moviepy_v2 = True
            except ImportError:
                from moviepy.editor import VideoFileClip  # type: ignore
                moviepy_v2 = False
        except ImportError:
            return VideoResult(
                ok=False,
                message="MoviePy is not installed. Run `pip install moviepy` in your virtual environment.",
            )

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dst = Path(output_path) if output_path else (self.render_dir / f"{src.stem}_jarvis_{stamp}.mp4")
        dst.parent.mkdir(parents=True, exist_ok=True)

        clip = None
        edited = None
        eff_low = effect.strip().lower()
        try:
            clip = VideoFileClip(str(src))
            edited = clip

            if start_sec is not None or end_sec is not None:
                t0 = max(0.0, float(start_sec or 0.0))
                t1 = min(float(clip.duration), float(end_sec)) if end_sec is not None else float(clip.duration)
                if t1 <= t0:
                    return VideoResult(ok=False, message="End time must be greater than start time.")
                edited = edited.subclipped(t0, t1) if moviepy_v2 else edited.subclip(t0, t1)

            if speed_factor and abs(speed_factor - 1.0) > 1e-3:
                if moviepy_v2:
                    from moviepy.video.fx import MultiplySpeed  # type: ignore
                    edited = edited.with_effects([MultiplySpeed(float(speed_factor))])
                else:
                    from moviepy.video.fx.all import speedx  # type: ignore
                    edited = edited.fx(speedx, float(speed_factor))

            if "fade" in eff_low or "transition" in eff_low or "dissolve" in eff_low:
                if moviepy_v2:
                    from moviepy.video.fx import FadeIn, FadeOut  # type: ignore
                    edited = edited.with_effects([FadeIn(1.0), FadeOut(1.0)])
                else:
                    from moviepy.video.fx.all import fadein, fadeout  # type: ignore
                    edited = edited.fx(fadein, 1.0).fx(fadeout, 1.0)

            if "black and white" in eff_low or "b&w" in eff_low or "grayscale" in eff_low:
                if moviepy_v2:
                    from moviepy.video.fx import BlackAndWhite  # type: ignore
                    edited = edited.with_effects([BlackAndWhite()])
                else:
                    from moviepy.video.fx.all import blackwhite  # type: ignore
                    edited = edited.fx(blackwhite)

            if "mirror" in eff_low or "flip" in eff_low:
                if moviepy_v2:
                    from moviepy.video.fx import MirrorX  # type: ignore
                    edited = edited.with_effects([MirrorX()])
                else:
                    from moviepy.video.fx.all import mirror_x  # type: ignore
                    edited = edited.fx(mirror_x)

            edited.write_videofile(str(dst), codec="libx264", audio_codec="aac", logger=None)
            return VideoResult(
                ok=True,
                message=f"Video render complete, sir. Saved to {dst}.",
                output_path=dst,
            )
        except Exception as exc:
            return VideoResult(ok=False, message=f"Video rendering failed: {exc}")
        finally:
            for c in (edited, clip):
                if c is not None:
                    try:
                        c.close()
                    except Exception:
                        pass

    def render_video_async(
        self,
        input_path: Path | str,
        start_sec: Optional[float] = None,
        end_sec: Optional[float] = None,
        speed_factor: float = 1.0,
        effect: str = "",
        on_done: Optional[Callable[[VideoResult], None]] = None,
    ) -> None:
        def _worker() -> None:
            res = self.render_video_edit(
                input_path=input_path,
                start_sec=start_sec,
                end_sec=end_sec,
                speed_factor=speed_factor,
                effect=effect,
            )
            if on_done:
                on_done(res)

        threading.Thread(target=_worker, daemon=True).start()
