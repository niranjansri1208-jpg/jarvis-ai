# J.A.R.V.I.S. 2.6.0 — Windows 10/11 Live Verification Checklist

> **Current Status:** **MAINTAINER-REPORTED VALID**  
> Automated headless verification passed **223 / 223** tests (`72 / 72` `.py` files compiled, `51 / 51` `.glb` PBR checksums verified) on Linux Python `3.11.2`. The maintainer reports successful live testing on their Windows PC. See the validation note below.

## One-Command Live Verification Harness (Run on Windows 10/11)

1. Install dependencies (first time):
   ```powershell
   setup_windows11.bat
   ```
2. Run the automated live hardware & Windows verification harness:
   ```powershell
   .venv\Scripts\python.exe scripts\validate_windows_release.py
   ```
   *(Add `--check-providers` to also probe live connectivity for any AI provider API keys or local Ollama instance you have configured.)*

This writes a timestamped report (`WINDOWS_11_LIVE_VALIDATION_RESULT.md` or `WINDOWS_10_LIVE_VALIDATION_RESULT.md`) with exact pass/fail details and your real `GL_RENDERER` / `GL_VERSION`.

## Live Windows 10/11 Verification Matrix

| # | Verification Area | Command / Action on Windows 10/11 | Status |
|---|---|---|---|
| 1 | Windows 10/11 Installation & Compatibility | Run `setup_windows11.bat` and verify `.venv` installs `PySide6`, `PyOpenGL`, `mediapipe`, `sounddevice`, `python-docx`, `keyring` cleanly | **MAINTAINER-REPORTED VALID** |
| 2 | Full Automated Suite on Windows (`223/223`) | `.venv\Scripts\python.exe -W error::ResourceWarning -W error::SyntaxWarning -m unittest discover -s tests` | **MAINTAINER-REPORTED VALID** |
| 3 | Actual Windows Desktop Startup & Clean Shutdown | Launch `launch_jarvis.bat`, verify Stark HUD loads cleanly, then click **Quit Completely** from tray and verify `0` lingering `python.exe` processes | **MAINTAINER-REPORTED VALID** |
| 4 | Physical GPU OpenGL 3.3 Core GLSL PBR Rendering | Open Stark Holographic Suit Lab; confirm `GPU_OPENGL_33_GLSL_PBR` active (`GL_RENDERER`/`GL_VERSION` logged), 51 PBR `.glb` models, FBO shadows, and nanotech morph render smoothly | **MAINTAINER-REPORTED VALID** |
| 5 | Physical Webcam + MediaPipe Hand Tracking | Enable webcam in Suit Lab; verify hand landmarks, open-palm suit swipe, pinch-drag panels/armor pieces, and camera LED turns off cleanly on close | **MAINTAINER-REPORTED VALID** |
| 6 | Physical Microphone & Voice Lifecycle | Verify `sounddevice` input stream opens cleanly, clap + `"Wake up Jarvis"` wakes HUD, TTS speaks cleanly, and stream closes cleanly on exit | **MAINTAINER-REPORTED VALID** |
| 7 | Windows Credential Manager (`WinVaultKeyring`) | Save/read/delete an API key in Settings; confirm genuine Windows Credential Manager entry and zero plaintext secrets in `settings.json` | **MAINTAINER-REPORTED VALID** |
| 8 | Windows NTFS Junction & `icacls` Hardening | Executed automatically by `scripts\validate_windows_release.py` | **MAINTAINER-REPORTED VALID** |
| 9 | Live File Editor + 112×112 Circle Mode | Say *"open [your document] and change X to Y"*; verify HUD shrinks to glowing circle orb, live editor animates edit, and `.docx` saves cleanly with `.bak` backup | **MAINTAINER-REPORTED VALID** |
| 10 | Live AI Provider API Connectivity | Run `scripts\validate_windows_release.py --check-providers` (or send a live test prompt in Settings for each configured cloud/Ollama provider) | **MAINTAINER-REPORTED VALID** |


## Maintainer validation update

Owner-reported live validation: The maintainer reports that all features have been tested and are valid on their Windows PC. This is a maintainer report, not independent verification; exact Windows version, hardware, provider-by-provider results and test logs were not supplied.
