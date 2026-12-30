"""J.A.R.V.I.S. 2.4 — Master Security, Reliability, Archive, Concurrency & 3D Asset Test Suite."""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import jarvis
from jarvis.config import ConfigManager
from jarvis.core.ai_brain import AIBrain
from jarvis.core.armor_assembly import ArmorAssemblyEngine, validate_glb_asset
from jarvis.core.autonomous_agent import AutonomousAgent, DesktopActionExecutor
from jarvis.core.google_workspace import GoogleWorkspaceClient
from jarvis.core.mission_manager import (
    ActionExecutionRecord,
    ActionStatus,
    MissionConcurrencyError,
    MissionManager,
    MissionState,
)
from jarvis.core.permission_manager import PermissionManager, UIInteractionProof
from jarvis.core.security import (
    FilesystemSecurityError,
    SecureFilesystemGuard,
    sanitize_secret_text,
    validate_and_extract_archive,
)
from jarvis.core.verification_engine import VerificationEngine
from jarvis.database import JarvisDatabase


class TestJarvis24MasterHardening(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.config = ConfigManager(data_dir=self.tmp_dir / "appdata")
        self.db = JarvisDatabase(self.config.db_path)
        self.brain = AIBrain(self.config, self.db)
        self.permissions = PermissionManager()
        self.ui_auth = self.permissions.create_trusted_ui_authority()
        self.missions = MissionManager()
        self.verifier = VerificationEngine(db=self.db)

    def tearDown(self) -> None:
        self.missions.shutdown(wait_timeout=1.0)
        self._tmp.cleanup()

    def test_01_version_is_2_4_0(self) -> None:
        self.assertEqual(jarvis.__version__, "2.6.0")

    def test_02_boolean_attest_approval_disabled_and_background_thread_blocked(self) -> None:
        args = {"x_norm": 100, "y_norm": 200}
        ch = self.permissions.create_approval_challenge("M-24", "A1", "gui_click", args)

        # Caller-supplied Boolean ui_dialog_verified=True MUST ALWAYS fail closed in 2.4
        with self.assertRaises(PermissionError):
            self.ui_auth.attest_approval(ch, ui_dialog_verified=True)

        # Background worker thread MUST NOT be able to initiate a UI dialog session or attest
        bg_errors: list[Exception] = []

        def _bg_attacker() -> None:
            try:
                self.ui_auth.begin_ui_dialog_session(ch)
            except Exception as exc:
                bg_errors.append(exc)

        t = threading.Thread(target=_bg_attacker)
        t.start()
        t.join(timeout=2.0)
        self.assertEqual(len(bg_errors), 1)
        self.assertIsInstance(bg_errors[0], PermissionError)

        # Forged UIInteractionProof with invented dialog_token MUST fail closed
        forged_proof = UIInteractionProof(
            dialog_token="UIDLG-FORGED",
            challenge_id=ch.challenge_id,
            ui_thread_id=threading.get_ident(),
            clicked_at_monotonic=0.0,
        )
        with self.assertRaises(PermissionError):
            self.ui_auth.attest_from_ui_interaction(ch, forged_proof)

        # Out-of-process OS broker denial MUST fail closed
        pm_os = PermissionManager()
        os_auth = pm_os.create_trusted_ui_authority(os_approval_verifier=lambda _c: False)
        ch_os = pm_os.create_approval_challenge("M-OS", "A1", "gui_click", args)
        dtok = os_auth.begin_ui_dialog_session(ch_os)
        proof = os_auth.create_interaction_proof(dtok, ch_os)
        with self.assertRaises(PermissionError):
            os_auth.attest_from_ui_interaction(ch_os, proof)

    def test_03_mission_idempotency_subprocess_cancellation_and_stale_callbacks(self) -> None:
        m1 = self.missions.create_mission("Backup DB", idempotency_key="IDEMP-001")
        gen1 = m1.generation
        self.assertFalse(self.missions.is_stale_callback(m1.mission_id, gen1))

        # Register mock subprocess and verify cancel_mission terminates it
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        self.missions.register_subprocess(m1.mission_id, fake_proc)
        self.missions.cancel_mission(m1.mission_id, "User aborted")
        fake_proc.terminate.assert_called_once()

        # Cancelled mission callbacks are now stale
        self.assertTrue(self.missions.is_stale_callback(m1.mission_id, gen1))

        # Duplicate idempotency_key is strictly rejected
        with self.assertRaises(MissionConcurrencyError):
            self.missions.create_mission("Backup DB again", idempotency_key="IDEMP-001")

    def test_04_verification_failed_state_and_secret_free_history(self) -> None:
        agent = AutonomousAgent(
            self.brain,
            executor=DesktopActionExecutor(dry_run=True),
            mission_manager=self.missions,
            permission_manager=self.permissions,
            verification_engine=self.verifier,
        )
        # Missing expected_file after plan finishes -> VERIFICATION_FAILED
        plan_json = '{"actions": [{"action_id": "V1", "action_type": "wait", "arguments": {"seconds": 0.1}, "verification_criteria": "file exists"}]}'
        with patch.object(self.brain, "generate_reply", return_value=(plan_json, "en")):
            rep = agent.execute_goal(
                goal="Create output report",
                step_runner=lambda _c: None,
                expected_file=str(self.tmp_dir / "missing_output.txt"),
            )
        self.assertFalse(rep.ok)
        self.assertEqual(rep.final_state, MissionState.VERIFICATION_FAILED.value)

        # Verify secrets are redacted inside MissionManager action history
        m2 = self.missions.create_mission("Test secret scrub")
        self.missions.record_action(
            m2.mission_id,
            ActionExecutionRecord(
                "S1",
                "get_time",
                {},
                "LOW",
                ActionStatus.FAILURE,
                "Auth error AIzaSyABCDEF12345678901234567890 and ya29.a0AfH6SMB_SECRET_TOKEN_99999",
            ),
        )
        hist = self.missions.get_history(m2.mission_id)
        self.assertNotIn("AIzaSy", hist[0].message)
        self.assertNotIn("ya29.", hist[0].message)
        self.assertIn("[REDACTED_API_KEY]", hist[0].message)
        self.missions.cancel_mission(m2.mission_id, "cleanup")

    def test_05_zip_slip_archive_extraction_blocked_and_valid_zip_extracted(self) -> None:
        bad_zip = self.tmp_dir / "evil.zip"
        with zipfile.ZipFile(bad_zip, "w") as zf:
            zf.writestr("../../escaped_pwn.txt", "malicious")

        dest = self.tmp_dir / "extract_target"
        with self.assertRaises(FilesystemSecurityError):
            validate_and_extract_archive(bad_zip, dest)
        self.assertFalse((self.tmp_dir / "escaped_pwn.txt").exists())

        good_zip = self.tmp_dir / "good.zip"
        with zipfile.ZipFile(good_zip, "w") as zf:
            zf.writestr("subdir/readme.txt", "safe content 2.4")
        extracted = validate_and_extract_archive(good_zip, dest)
        self.assertEqual(len(extracted), 1)
        self.assertEqual((dest / "subdir" / "readme.txt").read_text(encoding="utf-8"), "safe content 2.4")

    def test_06_oauth_error_messages_never_expose_secrets(self) -> None:
        client = GoogleWorkspaceClient(self.config)
        with patch.object(
            client,
            "_load_creds",
            side_effect=RuntimeError("OAuth failed with Bearer sk-proj-SECRET1234567890123456 and ya29.a0AfH6SMB_SECRET_OAUTH_999"),
        ):
            res = client.connect()
        self.assertFalse(res.ok)
        self.assertNotIn("sk-proj-", res.message)
        self.assertNotIn("ya29.", res.message)
        self.assertIn("[REDACTED", res.message)
        self.assertEqual(sanitize_secret_text("AIzaSy123456789012345678901234"), "[REDACTED_API_KEY]")

    def test_07_real_51_glb_assets_load_and_tamper_detection_works(self) -> None:
        eng = ArmorAssemblyEngine()
        self.assertEqual(eng.total_count(), 51)
        self.assertIsNotNone(eng.get_component("head_neck"))
        self.assertEqual(len(eng.load_warnings), 0)
        for c in eng.list_components():
            self.assertEqual(c.asset_status, "GLTF_ASSET", f"{c.component_id} did not load real GLB asset")

        # Tamper detection: mismatched SHA-256 checksum rejected by validate_glb_asset()
        helmet_glb = eng.models_dir / "head_helmet.glb"
        ok_good, _ = validate_glb_asset(helmet_glb)
        self.assertTrue(ok_good)
        ok_bad, reason = validate_glb_asset(helmet_glb, expected_sha256="0" * 64)
        self.assertFalse(ok_bad)
        self.assertIn("checksum", reason.lower())

    def test_08_ui_duplicate_dialog_and_keyboard_controls_present(self) -> None:
        mw_src = Path("jarvis/ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn("_open_singleton_dialog", mw_src)
        self.assertIn("self._destroyed = True", mw_src)
        he_src = Path("jarvis/ui/hologram_experience.py").read_text(encoding="utf-8")
        self.assertIn("def keyPressEvent(", he_src)

    def test_09_application_restart_cycle_clean(self) -> None:
        self.db.add_task("Persist across restart")
        self.missions.shutdown(wait_timeout=1.0)
        # Re-initialize fresh instances against the same data_dir
        cfg2 = ConfigManager(data_dir=self.tmp_dir / "appdata")
        db2 = JarvisDatabase(cfg2.db_path)
        mm2 = MissionManager()
        pm2 = PermissionManager()
        pm2.create_trusted_ui_authority()
        self.assertTrue(any(t["title"] == "Persist across restart" for t in db2.list_tasks()))
        m_new = mm2.create_mission("Post-restart mission")
        self.assertIsNotNone(m_new.mission_id)
        mm2.shutdown(wait_timeout=1.0)


    def test_10_deep_approval_flow_dialog_token_splicing_scope_and_cross_mission(self) -> None:
        args_a = {"x_norm": 150, "y_norm": 250}
        args_b = {"x_norm": 600, "y_norm": 700}
        ch_a = self.permissions.create_approval_challenge("M-A", "A1", "gui_click", args_a)
        ch_b = self.permissions.create_approval_challenge("M-B", "B1", "gui_click", args_b)

        # 1. Dialog token cross-challenge splicing MUST fail
        dtok_a = self.ui_auth.begin_ui_dialog_session(ch_a)
        spliced_proof = self.ui_auth.create_interaction_proof(dtok_a, ch_b)
        with self.assertRaises(PermissionError):
            self.ui_auth.attest_from_ui_interaction(ch_b, spliced_proof)

        # 2. Valid attestation for ch_a succeeds once; replaying the same dialog_token MUST fail
        dtok_a2 = self.ui_auth.begin_ui_dialog_session(ch_a)
        proof_a = self.ui_auth.create_interaction_proof(dtok_a2, ch_a)
        receipt_a = self.ui_auth.attest_from_ui_interaction(ch_a, proof_a)
        with self.assertRaises(PermissionError):
            self.ui_auth.attest_from_ui_interaction(ch_a, proof_a)

        # 3. Mint tokens for Mission A and Mission B; revoking Mission A must NOT break Mission B
        tok_a = self.permissions.grant_authenticated_approval(receipt_a)
        dtok_b = self.ui_auth.begin_ui_dialog_session(ch_b)
        receipt_b = self.ui_auth.attest_from_ui_interaction(ch_b, self.ui_auth.create_interaction_proof(dtok_b, ch_b))
        tok_b = self.permissions.grant_authenticated_approval(receipt_b)

        # Scope/action mismatch: using tok_a (gui_click) for gui_double_click MUST fail
        dec_scope = self.permissions.evaluate("M-A", "A1", "gui_double_click", args_a, consume_approval=True, approval_token=tok_a)
        self.assertFalse(dec_scope.allowed)
        self.assertEqual(dec_scope.code, "DENIED_MISMATCH")

        # Revoke Mission A only -> Mission A denied, Mission B still succeeds once then blocks replay
        self.permissions.revoke_mission_approvals("M-A", "Cancelled A")
        dec_a = self.permissions.evaluate("M-A", "A1", "gui_click", args_a, consume_approval=True, approval_token=tok_a)
        self.assertFalse(dec_a.allowed)
        self.assertEqual(dec_a.code, "DENIED_REVOKED")

        dec_b1 = self.permissions.evaluate("M-B", "B1", "gui_click", args_b, consume_approval=True, approval_token=tok_b)
        self.assertTrue(dec_b1.allowed)
        dec_b2 = self.permissions.evaluate("M-B", "B1", "gui_click", args_b, consume_approval=True, approval_token=tok_b)
        self.assertFalse(dec_b2.allowed)
        self.assertEqual(dec_b2.code, "DENIED_REUSED")

    def test_11_visual_agent_background_thread_attestation_blocked(self) -> None:
        executor = DesktopActionExecutor(dry_run=True)
        agent = AutonomousAgent(
            self.brain,
            executor=executor,
            mission_manager=self.missions,
            permission_manager=self.permissions,
            verification_engine=self.verifier,
        )
        fake_vision = MagicMock()
        fake_vision.observe_screen_for_action.return_value = (
            {"action": "click", "x_norm": 500, "y_norm": 500, "reason": "Click"},
            1920,
            1080,
            "",
        )

        # Simulate a rogue callback attempting to attest from a background worker thread
        def _bg_thread_callback(_item, ch):
            holder = {"receipt": None}
            def _worker():
                try:
                    dt = self.ui_auth.begin_ui_dialog_session(ch)
                    pr = self.ui_auth.create_interaction_proof(dt, ch)
                    holder["receipt"] = self.ui_auth.attest_from_ui_interaction(ch, pr)
                except PermissionError:
                    holder["receipt"] = None
            t = threading.Thread(target=_worker)
            t.start()
            t.join(timeout=2.0)
            return holder["receipt"]

        rep = agent.execute_visual_goal(
            goal="Click submit",
            vision=fake_vision,
            step_runner=lambda _c: None,
            allow_gui_actions=True,
            approval_callback=_bg_thread_callback,
        )
        self.assertFalse(rep.ok)
        self.assertTrue(rep.requires_confirmation)
        self.assertEqual(len(executor.action_history), 0)

    def test_12_sqlite_usb_backup_and_db_cleanup_zero_resource_warnings(self) -> None:
        import gc
        import warnings
        from jarvis.core.computer_control import ComputerController

        usb_dir = self.tmp_dir / "usb_drive"
        usb_dir.mkdir(parents=True, exist_ok=True)
        self.db.add_note("USB Backup Check", "Zero unclosed SQLite handles")
        ctrl = ComputerController(workspace_root=self.tmp_dir / "ws", usb_roots=[usb_dir])

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always", ResourceWarning)
            res = ctrl.copy_memory_to_usb(self.config.db_path, self.config.config_path, confirmed=True)
            gc.collect()

        self.assertTrue(res.ok)
        res_warnings = [w for w in caught if issubclass(w.category, ResourceWarning)]
        self.assertEqual(res_warnings, [], f"Unexpected SQLite ResourceWarnings: {res_warnings}")

    def test_13_clap_and_wake_up_jarvis_brings_window_to_front(self) -> None:
        import numpy as np
        from jarvis.core.voice_engine import VoiceEngine

        woke = []
        spoken = []
        ve = VoiceEngine(
            config=self.config,
            on_transcript=lambda _t: None,
            on_level=lambda _l: None,
            on_state=lambda _s: None,
            on_error=lambda _e: None,
            on_wake=lambda: woke.append("woke"),
        )
        ve._running.set()
        ve.speak_async = lambda txt, language="en": spoken.append(txt)  # type: ignore[method-assign]

        # Build a realistic laptop hand-clap transient (peak=0.35, high crest factor)
        clap_chunk = np.zeros((1024, 1), dtype=np.float32)
        clap_chunk[100, 0] = 0.35
        clap_chunk[101, 0] = -0.32

        # Single clap arms priority listening
        ve._audio_callback(clap_chunk, 1024, None, None)
        self.assertTrue(ve._force_listen.is_set())
        self.assertTrue(ve._clap_detector.is_armed)

        # Saying "wake up jarvis" after single clap MUST fire on_wake()
        fake_rec = MagicMock()
        fake_rec.recognize_google.return_value = "wake up jarvis"
        import jarvis.core.voice_engine as ve_mod
        with patch.object(ve_mod, "sr", MagicMock()):
            ve._finalize_utterance(fake_rec, [np.zeros(1024, dtype=np.float32)] * 6)
        self.assertEqual(len(woke), 1)

        # Double clap (2 claps within 0.3s) fires on_wake() immediately
        ve._clap_detector._last_clap_ts = 0.0
        self.assertEqual(ve._clap_detector.process_chunk(clap_chunk[:, 0], now=10.0), "single_clap")
        self.assertEqual(ve._clap_detector.process_chunk(clap_chunk[:, 0], now=10.3), "double_clap")

    def test_14_ui_modules_top_level_qt_imports_complete(self) -> None:
        import ast
        qt_class_syms = {"Signal", "Qt", "QDialog", "QWidget", "QMainWindow"}
        for p in sorted(Path("jarvis/ui").glob("*.py")):
            tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
            imported = set()
            for node in tree.body:
                if isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        imported.add(alias.asname or alias.name)
            for node in tree.body:
                if isinstance(node, ast.ClassDef):
                    for stmt in node.body:
                        if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                            for sub in ast.walk(stmt):
                                if isinstance(sub, ast.Name) and sub.id in qt_class_syms:
                                    self.assertIn(sub.id, imported, f"{p}:{sub.lineno} missing top-level import '{sub.id}'")

    def test_15_nvidia_nim_provider_routing_vision_and_key_redaction(self) -> None:
        from jarvis.config import PROVIDER_CATALOG
        from jarvis.core.command_router import CommandRouter
        from jarvis.core.computer_control import ComputerController
        from jarvis.core.personal_assistant import PersonalAssistant

        self.assertIn("nvidia", PROVIDER_CATALOG)
        self.assertEqual(PROVIDER_CATALOG["nvidia"]["base_url"], "https://integrate.api.nvidia.com/v1")
        self.assertEqual(PROVIDER_CATALOG["nvidia"]["env_var"], "NVIDIA_API_KEY")

        self.config.settings.ai_provider = "nvidia"
        self.config.set_api_key("nvidia", "nvapi-TestKey1234567890abcdef")

        fake_resp = MagicMock()
        fake_resp.status_code = 200
        fake_resp.ok = True
        fake_resp.json.return_value = {"choices": [{"message": {"content": "NVIDIA NIM online, sir."}}]}

        with patch("jarvis.core.ai_brain.requests.post", return_value=fake_resp) as mock_post:
            reply, _lang = self.brain.generate_reply("Hello from NVIDIA")
        self.assertIn("NVIDIA NIM online", reply)
        called_url = mock_post.call_args[0][0]
        self.assertEqual(called_url, "https://integrate.api.nvidia.com/v1/chat/completions")
        self.assertEqual(mock_post.call_args[1]["headers"]["Authorization"], "Bearer nvapi-TestKey1234567890abcdef")

        # Secret redaction for nvapi- keys
        self.assertEqual(sanitize_secret_text("Key nvapi-Secret1234567890abcdef leaked"), "Key [REDACTED_NVIDIA_KEY] leaked")

        # Voice command routing
        router = CommandRouter(self.db, self.brain, ComputerController(workspace_root=self.tmp_dir / "ws_nv"), PersonalAssistant(self.db))
        r_sw = router.process("switch provider to nvidia")
        self.assertEqual(r_sw.intent, "provider_change_manual")
        self.assertEqual(self.config.settings.ai_provider, "nvidia")

if __name__ == "__main__":
    unittest.main()
