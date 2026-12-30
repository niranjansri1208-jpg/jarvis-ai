"""J.A.R.V.I.S. 2.5.7 — Windows Validation Accuracy & Security Regression Suite.

Tests (using mocked Windows APIs on Linux):
1. Fake keyring backend AND fake same-name WinVaultKeyring class from untrusted module rejected.
2. Genuine keyring.backends.Windows.WinVaultKeyring accepted, set/get/delete verified, cleanup guaranteed after exceptions.
3. Hardware unavailable (NOT TESTED) vs hardware operation failure (FAILED) for microphone.
4. Hardware unavailable (NOT TESTED) vs capture/API failure (FAILED) for webcam & MediaPipe.
5. Windows 10 vs Windows 11 version detection and sign-off eligibility gating.
6. Validation report status accuracy and exact OS/Python version metadata.
7. Actual NTFS DACL inheritance (AreAccessRulesProtected), malformed Windows paths, principal parsing,
   owner Full Control (F) check, and broad unauthorized principal rejection.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from scripts import validate_windows_release as vwr


class FakePlaintextKeyring:
    pass


# Same class name, untrusted module (this test module, NOT keyring.backends.Windows)
class WinVaultKeyring:
    pass


# Genuine-module test double for Linux mocked testing
_GenuineWinVaultKeyring = type("WinVaultKeyring", (), {"__module__": "keyring.backends.Windows"})


class _MockKeyringModule:
    def __init__(self, backend: object, *, fail_set: bool = False, fail_get: bool = False, corrupt_get: bool = False) -> None:
        self._backend = backend
        self.store: dict[tuple[str, str], str] = {}
        self.deleted: list[tuple[str, str]] = []
        self._fail_set = fail_set
        self._fail_get = fail_get
        self._corrupt_get = corrupt_get

    def get_keyring(self) -> object:
        return self._backend

    def set_password(self, service: str, user: str, secret: str) -> None:
        if self._fail_set:
            raise RuntimeError("vault write error")
        self.store[(service, user)] = secret

    def get_password(self, service: str, user: str) -> str | None:
        if self._fail_get:
            raise RuntimeError("vault read error")
        val = self.store.get((service, user))
        if val is not None and self._corrupt_get:
            return "corrupted-value"
        return val

    def delete_password(self, service: str, user: str) -> None:
        self.deleted.append((service, user))
        self.store.pop((service, user), None)


class TestWindowsValidationAccuracy257(unittest.TestCase):
    def test_01_fake_keyring_and_fake_same_name_winvault_rejected(self) -> None:
        # Arbitrary different backend rejected
        fake_kr = _MockKeyringModule(FakePlaintextKeyring())
        status, detail = vwr.check_windows_credential_manager(is_windows=True, keyring_mod=fake_kr)
        self.assertEqual(status, "FAILED")
        self.assertIn("FakePlaintextKeyring", detail)

        # Fake class with the EXACT same class name 'WinVaultKeyring' from an untrusted module MUST be rejected
        spoof_kr = _MockKeyringModule(WinVaultKeyring())
        st_spoof, det_spoof = vwr.check_windows_credential_manager(is_windows=True, keyring_mod=spoof_kr)
        self.assertEqual(st_spoof, "FAILED")
        self.assertIn("Untrusted keyring backend", det_spoof)
        self.assertEqual(spoof_kr.store, {}, "Untrusted backend must never receive credentials")

        # Non-Windows host remains NOT TESTED
        st_lin, _ = vwr.check_windows_credential_manager(is_windows=False, keyring_mod=fake_kr)
        self.assertEqual(st_lin, "NOT TESTED")

    def test_02_genuine_winvault_accepted_and_cleanup_guaranteed_after_exceptions(self) -> None:
        # Happy path: genuine keyring.backends.Windows.WinVaultKeyring
        good_kr = _MockKeyringModule(_GenuineWinVaultKeyring())
        status, detail = vwr.check_windows_credential_manager(
            is_windows=True,
            keyring_mod=good_kr,
            trusted_winvault_cls=_GenuineWinVaultKeyring,
        )
        self.assertEqual(status, "PASSED", detail)
        self.assertEqual(good_kr.store, {})
        self.assertEqual(len(good_kr.deleted), 1)

        # Mismatch on get_password -> FAILED + cleanup guaranteed
        bad_kr = _MockKeyringModule(_GenuineWinVaultKeyring(), corrupt_get=True)
        st_bad, det_bad = vwr.check_windows_credential_manager(
            is_windows=True,
            keyring_mod=bad_kr,
            trusted_winvault_cls=_GenuineWinVaultKeyring,
        )
        self.assertEqual(st_bad, "FAILED")
        self.assertIn("mismatch", det_bad.lower())
        self.assertEqual(bad_kr.store, {})
        self.assertEqual(len(bad_kr.deleted), 1)

        # Exception on get_password -> FAILED + cleanup guaranteed
        err_get_kr = _MockKeyringModule(_GenuineWinVaultKeyring(), fail_get=True)
        st_eg, _ = vwr.check_windows_credential_manager(
            is_windows=True,
            keyring_mod=err_get_kr,
            trusted_winvault_cls=_GenuineWinVaultKeyring,
        )
        self.assertEqual(st_eg, "FAILED")
        self.assertEqual(err_get_kr.store, {})
        self.assertEqual(len(err_get_kr.deleted), 1)

        # Exception on set_password -> FAILED + cleanup still attempted
        err_set_kr = _MockKeyringModule(_GenuineWinVaultKeyring(), fail_set=True)
        st_es, _ = vwr.check_windows_credential_manager(
            is_windows=True,
            keyring_mod=err_set_kr,
            trusted_winvault_cls=_GenuineWinVaultKeyring,
        )
        self.assertEqual(st_es, "FAILED")
        self.assertEqual(len(err_set_kr.deleted), 1)

    def test_03_microphone_unavailable_vs_operation_failure(self) -> None:
        class _OkStream:
            def __enter__(self) -> "_OkStream":
                return self

            def __exit__(self, *_a: object) -> None:
                return None

        class _FailStream:
            def __enter__(self) -> "_FailStream":
                raise RuntimeError("WASAPI audio driver error")

            def __exit__(self, *_a: object) -> None:
                return None

        sd_ok = SimpleNamespace(InputStream=lambda **_kw: _OkStream())
        sd_fail = SimpleNamespace(InputStream=lambda **_kw: _FailStream())

        st_none, _ = vwr.check_microphone_lifecycle(True, list_mics_fn=lambda: [], sd_mod=sd_ok)
        self.assertEqual(st_none, "NOT TESTED")

        st_fail, det_fail = vwr.check_microphone_lifecycle(True, list_mics_fn=lambda: ["USB Mic"], sd_mod=sd_fail)
        self.assertEqual(st_fail, "FAILED")
        self.assertIn("WASAPI", det_fail)

        st_ok, _ = vwr.check_microphone_lifecycle(True, list_mics_fn=lambda: ["USB Mic"], sd_mod=sd_ok)
        self.assertEqual(st_ok, "PASSED")

    def test_04_webcam_unavailable_vs_operation_failure(self) -> None:
        class _Cap:
            def __init__(self, opened: bool, read_ok: bool) -> None:
                self._opened = opened
                self._read_ok = read_ok
                self.released = False

            def isOpened(self) -> bool:
                return self._opened

            def read(self) -> tuple[bool, object]:
                return (self._read_ok, b"frame" if self._read_ok else None)

            def release(self) -> None:
                self.released = True

        mp_ok = SimpleNamespace(solutions=object(), __version__="0.10.14")
        mp_bad = SimpleNamespace(__version__="0.10.14")

        cap_none = _Cap(opened=False, read_ok=False)
        st_none, _ = vwr.check_webcam_and_mediapipe(True, cv2_mod=SimpleNamespace(VideoCapture=lambda _i: cap_none), mp_mod=mp_ok)
        self.assertEqual(st_none, "NOT TESTED")
        self.assertTrue(cap_none.released)

        cap_fail = _Cap(opened=True, read_ok=False)
        st_fail, _ = vwr.check_webcam_and_mediapipe(True, cv2_mod=SimpleNamespace(VideoCapture=lambda _i: cap_fail), mp_mod=mp_ok)
        self.assertEqual(st_fail, "FAILED")
        self.assertTrue(cap_fail.released)

        cap_ok1 = _Cap(opened=True, read_ok=True)
        st_mp_fail, _ = vwr.check_webcam_and_mediapipe(True, cv2_mod=SimpleNamespace(VideoCapture=lambda _i: cap_ok1), mp_mod=mp_bad)
        self.assertEqual(st_mp_fail, "FAILED")
        self.assertTrue(cap_ok1.released)

        cap_ok2 = _Cap(opened=True, read_ok=True)
        st_ok, _ = vwr.check_webcam_and_mediapipe(True, cv2_mod=SimpleNamespace(VideoCapture=lambda _i: cap_ok2), mp_mod=mp_ok)
        self.assertEqual(st_ok, "PASSED")
        self.assertTrue(cap_ok2.released)

    def test_05_windows_10_vs_windows_11_version_eligibility(self) -> None:
        win10 = vwr.detect_windows_platform(
            os_name_override="nt",
            system_override="Windows",
            release_override="10",
            version_override="10.0.19045",
            build_override=19045,
            python_version_override="3.11.9",
        )
        self.assertTrue(win10.is_windows_10)
        self.assertFalse(win10.is_windows_11)
        self.assertEqual(win10.report_filename, "WINDOWS_10_VALIDATION_RESULT.md")

        win11 = vwr.detect_windows_platform(
            os_name_override="nt",
            system_override="Windows",
            release_override="10",
            version_override="10.0.22631",
            build_override=22631,
            python_version_override="3.11.9",
        )
        self.assertTrue(win11.is_windows_11)
        self.assertFalse(win11.is_windows_10)
        self.assertEqual(win11.report_filename, "WINDOWS_11_LIVE_VALIDATION_RESULT.md")

        linux = vwr.detect_windows_platform(
            os_name_override="posix",
            system_override="Linux",
            release_override="6.12.105+",
            version_override="#1 SMP",
            python_version_override="3.11.2",
        )
        self.assertFalse(linux.is_windows)
        self.assertEqual(linux.report_filename, "NON_WINDOWS_VALIDATION_RESULT.md")

    def test_06_validation_report_status_accuracy_and_metadata(self) -> None:
        win10 = vwr.detect_windows_platform(
            os_name_override="nt",
            system_override="Windows",
            release_override="10",
            version_override="10.0.19045",
            build_override=19045,
            python_version_override="3.11.9",
        )
        md_w10 = vwr.render_validation_report(
            win10,
            [("Automated Suite", "PASSED", "165/165"), ("WinVaultKeyring", "PASSED", "ok")],
            timestamp="2026-12-06T14:40:00",
        )
        self.assertIn("NO (Windows 10 host", md_w10)
        self.assertIn("10.0.19045", md_w10)
        self.assertIn("3.11.9", md_w10)
        self.assertIn("2 PASSED | 0 FAILED | 0 NOT TESTED", md_w10)

        win11 = vwr.detect_windows_platform(
            os_name_override="nt",
            system_override="Windows",
            release_override="11",
            version_override="10.0.26100",
            build_override=26100,
            python_version_override="3.11.9",
        )
        md_w11 = vwr.render_validation_report(
            win11,
            [("Automated Suite", "PASSED", "165/165"), ("Webcam", "NOT TESTED", "No camera"), ("Mic", "FAILED", "Driver error")],
            timestamp="2026-12-06T14:40:00",
        )
        self.assertIn("NO (pending failed/untested checks)", md_w11)
        self.assertIn("1 PASSED | 1 FAILED | 1 NOT TESTED", md_w11)

    def test_07_ntfs_acl_inheritance_paths_principals_and_owner_permissions(self) -> None:
        # 1. Path with spaces + UNC path + forward-slash Windows path parsed cleanly
        spaced_path = r"C:\Users\BG Studio\AppData\Local\cred_probe.json"
        good_out = (
            f"{spaced_path} DESKTOP-PC\\Niranjan:(F)\n"
            "Successfully processed 1 files; Failed processing 0 files\n"
        )
        ok, det = vwr.verify_icacls_output(good_out, "Niranjan", target_path=spaced_path, inheritance_disabled=True)
        self.assertTrue(ok, det)
        self.assertIn("AreAccessRulesProtected=True", det)

        # Fallback path stripping without target_path (spaces, UNC, malformed/forward slash)
        unc_out = r"\\SERVER\Share\My Folder\cred_probe.json DESKTOP-PC\Niranjan:(F)" + "\n"
        ok_unc, det_unc = vwr.verify_icacls_output(unc_out, "Niranjan", target_path="", inheritance_disabled=True)
        self.assertTrue(ok_unc, det_unc)

        # 2. NTFS DACL AreAccessRulesProtected=False MUST FAIL even if zero (I) markers appear!
        ok_prot, det_prot = vwr.verify_icacls_output(good_out, "Niranjan", target_path=spaced_path, inheritance_disabled=False)
        self.assertFalse(ok_prot)
        self.assertIn("AreAccessRulesProtected=False", det_prot)

        # 3. Inherited '(I)' ACE marker MUST FAIL
        inh_out = f"{spaced_path} DESKTOP-PC\\Niranjan:(I)(F)\n"
        ok_inh, det_inh = vwr.verify_icacls_output(inh_out, "Niranjan", target_path=spaced_path, inheritance_disabled=True)
        self.assertFalse(ok_inh)
        self.assertIn("inherited", det_inh.lower())

        # 4. Owner without Full Control (F) (e.g. only (R)) MUST FAIL
        ro_out = f"{spaced_path} DESKTOP-PC\\Niranjan:(R)\n"
        ok_ro, det_ro = vwr.verify_icacls_output(ro_out, "Niranjan", target_path=spaced_path, inheritance_disabled=True)
        self.assertFalse(ok_ro)
        self.assertIn("full control", det_ro.lower())

        # 5. Broad unauthorized principals MUST FAIL
        for broad_ace in (
            r"Everyone:(R)",
            r"BUILTIN\Users:(RX)",
            r"NT AUTHORITY\Authenticated Users:(M)",
            r"BUILTIN\Guests:(R)",
            r"NT AUTHORITY\ANONYMOUS LOGON:(R)",
            r"CORP\Domain Users:(RX)",
        ):
            broad_out = f"{spaced_path} DESKTOP-PC\\Niranjan:(F)\n    {broad_ace}\n"
            ok_b, det_b = vwr.verify_icacls_output(broad_out, "Niranjan", target_path=spaced_path, inheritance_disabled=True)
            self.assertFalse(ok_b, f"Broad principal should be rejected: {broad_ace}")
            self.assertIn("broad principal", det_b.lower())

        # 6. End-to-end check_windows_icacls_hardening with mocked PowerShell Get-Acl + icacls
        def _mock_runner_pass(cmd: list[str], **_kw: object) -> SimpleNamespace:
            if cmd[0].lower() == "powershell":
                return SimpleNamespace(returncode=0, stdout="True\n", stderr="")
            return SimpleNamespace(returncode=0, stdout=f"{cmd[1]} DESKTOP\\Niranjan:(F)\n", stderr="")

        def _mock_runner_inh_enabled(cmd: list[str], **_kw: object) -> SimpleNamespace:
            if cmd[0].lower() == "powershell":
                return SimpleNamespace(returncode=0, stdout="False\n", stderr="")
            return SimpleNamespace(returncode=0, stdout=f"{cmd[1]} DESKTOP\\Niranjan:(F)\n", stderr="")

        st_pass, det_pass = vwr.check_windows_icacls_hardening(
            is_windows=True,
            harden_fn=lambda _p: None,
            run_fn=_mock_runner_pass,
            current_user="Niranjan",
        )
        self.assertEqual(st_pass, "PASSED", det_pass)

        st_fail, det_fail = vwr.check_windows_icacls_hardening(
            is_windows=True,
            harden_fn=lambda _p: None,
            run_fn=_mock_runner_inh_enabled,
            current_user="Niranjan",
        )
        self.assertEqual(st_fail, "FAILED")
        self.assertIn("AreAccessRulesProtected=False", det_fail)

    def test_08_forged_winvault_fails_closed_when_import_fails(self) -> None:
        from unittest.mock import patch
        import sys

        # Forged class claiming BOTH the exact name 'WinVaultKeyring' AND module 'keyring.backends.Windows'
        forged_cls = type("WinVaultKeyring", (), {"__module__": "keyring.backends.Windows"})
        forged_backend = forged_cls()

        # Without an injected trusted_cls and with keyring.backends.Windows unimportable, MUST fail closed
        with patch.dict(sys.modules, {"keyring": None, "keyring.backends": None, "keyring.backends.Windows": None}):
            ok_forged, reason = vwr.is_genuine_winvault_backend(forged_backend)
            self.assertFalse(ok_forged)
            self.assertIn("import failed", reason.lower())

            forged_kr = _MockKeyringModule(forged_backend)
            st, det = vwr.check_windows_credential_manager(is_windows=True, keyring_mod=forged_kr)
            self.assertEqual(st, "FAILED")
            self.assertIn("import failed", det.lower())
            self.assertEqual(forged_kr.store, {}, "Forged backend must never receive credentials")

        # Explicitly injected trusted class still passes genuine isinstance() check
        ok_real, _ = vwr.is_genuine_winvault_backend(_GenuineWinVaultKeyring(), trusted_cls=_GenuineWinVaultKeyring)
        self.assertTrue(ok_real)

    def test_09_resilient_json_repair_for_llm_pptx_and_docx(self) -> None:
        from jarvis.core.code_builder import _parse_resilient_json
        from jarvis.core.doc_designer import _extract_json

        # Trailing commas + markdown fence (common LLM glitch on 30-slide decks)
        trailing_comma_json = (
            "```json\n"
            '{"title": "Demand and Supply", "slides": ['
            '{"heading": "Intro", "bullets": ["Point A", "Point B",],},'
            '],}\n```'
        )
        parsed = _parse_resilient_json(trailing_comma_json)
        self.assertEqual(parsed["title"], "Demand and Supply")
        self.assertEqual(len(parsed["slides"]), 1)

        # Truncated JSON mid-slide still salvages all completed slides
        truncated_json = (
            '{"title": "Demand and Supply", "subtitle": "Symposium", "slides": ['
            '{"heading": "Slide 1", "bullets": ["A"]}, '
            '{"heading": "Slide 2", "bullets": ["B"]}, '
            '{"heading": "Slide 3", "bullets": ["cut off mid-way'
        )
        salvaged = _parse_resilient_json(truncated_json)
        self.assertEqual(salvaged["title"], "Demand and Supply")
        self.assertEqual(len(salvaged["slides"]), 2)

        # Doc designer JSON extractor also repairs trailing commas
        doc_parsed = _extract_json('{"title": "Demand", "sections": [{"heading": "Intro", "paragraphs": ["Text",],},],}')
        self.assertEqual(doc_parsed["title"], "Demand")
        self.assertEqual(len(doc_parsed["sections"]), 1)

    def test_10_google_calendar_add_not_hijacked_by_list(self) -> None:
        import tempfile
        from pathlib import Path
        from unittest.mock import MagicMock
        from jarvis.config import ConfigManager
        from jarvis.core.ai_brain import AIBrain
        from jarvis.core.command_router import CommandRouter
        from jarvis.core.computer_control import ComputerController
        from jarvis.core.google_workspace import WorkspaceResult
        from jarvis.core.personal_assistant import PersonalAssistant
        from jarvis.database import JarvisDatabase

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = ConfigManager(data_dir=root / "data")
            db = JarvisDatabase(cfg.db_path)
            brain = AIBrain(cfg, db)
            ws = MagicMock()
            ws.create_calendar_event.return_value = WorkspaceResult(ok=True, message="Created 'School' on 2026-12-07 at 09:00.")
            ws.list_upcoming_events.return_value = WorkspaceResult(ok=True, message="No upcoming events.")
            router = CommandRouter(
                db, brain, ComputerController(workspace_root=root / "ws"), PersonalAssistant(db),
                workspace=ws, workspace_dir=root / "ws",
            )
            res = router.process("add google calendar event School on 2026-12-07 at 09:00")
            self.assertEqual(res.intent, "google_calendar_add")
            self.assertEqual(res.status, "OK")
            ws.create_calendar_event.assert_called_once_with("School", "2026-12-07", "09:00")
            ws.list_upcoming_events.assert_not_called()


if __name__ == "__main__":
    unittest.main()
