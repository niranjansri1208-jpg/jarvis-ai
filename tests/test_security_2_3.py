"""J.A.R.V.I.S. 2.3 Comprehensive Security, Concurrency, Verification & Reliability Test Suite.

Covers all 20 required verification domains deterministically using temporary directories
and controlled test doubles without touching real user files.
"""

from __future__ import annotations

import logging
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from jarvis.config import ConfigManager
from jarvis.core.ai_brain import AIBrain
from jarvis.core.autonomous_agent import AutonomousAgent, DesktopActionExecutor
from jarvis.core.code_builder import AutonomousCodeBuilder
from jarvis.core.command_router import CommandRouter
from jarvis.core.computer_control import ComputerController
from jarvis.core.google_workspace import SCOPES, GoogleWorkspaceClient
from jarvis.core.mission_manager import (
    ActionExecutionRecord,
    ActionStatus,
    MissionConcurrencyError,
    MissionManager,
    MissionState,
)
from jarvis.core.permission_manager import PermissionManager, RiskLevel
from jarvis.core.personal_assistant import PersonalAssistant
from jarvis.core.security import (
    FilesystemSecurityError,
    SecretRedactingLogFilter,
    SecureFilesystemGuard,
    StarkSecurityProtocol,
)
from jarvis.core.verification_engine import MissionOutcome, VerificationEngine, VerificationStatus
from jarvis.database import JarvisDatabase


class TestJarvis23SecurityAndReliability(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.config = ConfigManager(data_dir=self.tmp_dir / "appdata")
        self.db = JarvisDatabase(self.config.db_path)
        self.brain = AIBrain(self.config, self.db)
        self.permissions = PermissionManager()
        self.ui_authority = self.permissions.create_trusted_ui_authority()
        self.missions = MissionManager()
        self.verifier = VerificationEngine(db=self.db)
        self.controller = ComputerController(
            workspace_root=self.tmp_dir / "workspace",
            strict_workspace=True,
            permission_manager=self.permissions,
        )
        (self.tmp_dir / "workspace").mkdir(parents=True, exist_ok=True)
        self.assistant = PersonalAssistant(self.db, default_city="Madurai")
        self.agent = AutonomousAgent(
            self.brain,
            executor=DesktopActionExecutor(dry_run=True),
            mission_manager=self.missions,
            permission_manager=self.permissions,
            verification_engine=self.verifier,
        )

    def tearDown(self) -> None:
        self.missions.shutdown(wait_timeout=1.0)
        self._tmp.cleanup()

    def _mint_ui_token(self, mission_id: str, action_id: str, action_type: str, args: dict, ttl_seconds: float = 60.0) -> str:
        ch = self.permissions.create_approval_challenge(mission_id, action_id, action_type, args)
        rec = self.ui_authority.attest_from_ui_interaction(ch, self.ui_authority.create_interaction_proof(self.ui_authority.begin_ui_dialog_session(ch), ch))
        return self.permissions.grant_authenticated_approval(rec, ttl_seconds=ttl_seconds)

    # 1. Approval bypass attempts
    def test_01_approval_bypass_attempts_blocked(self) -> None:
        # Missing approval callback in visual agent must DENY GUI execution
        fake_vision = MagicMock()
        fake_vision.observe_screen_for_action.return_value = (
            {"action": "click", "x_norm": 500, "y_norm": 500, "reason": "Click button"},
            1920,
            1080,
            "",
        )
        rep = self.agent.execute_visual_goal(
            goal="Click the submit button",
            vision=fake_vision,
            step_runner=lambda _cmd: None,
            allow_gui_actions=True,
            approval_callback=None,
        )
        self.assertFalse(rep.ok)
        self.assertTrue(rep.requires_confirmation)
        self.assertEqual(rep.outcome, MissionOutcome.REQUIRES_APPROVAL.value)
        self.assertEqual(len(self.agent.executor.action_history), 0)

        # Alternate execution path: execute_pending_action without cryptographic token must fail
        pending_file = {
            "type": "file",
            "operation": "delete",
            "target_path": str(self.tmp_dir / "workspace" / "victim.txt"),
            "risk": "HIGH",
        }
        (self.tmp_dir / "workspace" / "victim.txt").write_text("keep", encoding="utf-8")
        res_no_tok = self.controller.execute_pending_action(pending_file, approval_token=None)
        self.assertFalse(res_no_tok.ok)
        self.assertTrue((self.tmp_dir / "workspace" / "victim.txt").exists())

        # Forged token must fail
        res_forged = self.controller.execute_pending_action(pending_file, approval_token="APR-FORGED-TOKEN")
        self.assertFalse(res_forged.ok)
        self.assertTrue((self.tmp_dir / "workspace" / "victim.txt").exists())

        # Revoked token must fail
        tok = self._mint_ui_token(
            "UI-DIRECT",
            "PENDING-1",
            "file_delete",
            {"type": "file", "operation": "delete", "target_path": str(self.tmp_dir / "workspace" / "victim.txt")},
        )
        self.assertTrue(self.permissions.revoke_approval(tok, "User cancelled"))
        res_revoked = self.controller.execute_pending_action(pending_file, approval_token=tok)
        self.assertFalse(res_revoked.ok)
        self.assertIn("revoked", res_revoked.message.lower())

    # 2. Approval replay attempts (including multi-threaded atomic race)
    def test_02_approval_replay_and_atomic_consumption(self) -> None:
        args = {"x_norm": 300, "y_norm": 400}
        tok = self._mint_ui_token("M-REPLAY", "A1", "gui_click", args)

        results: list[bool] = []
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def _racer() -> None:
            barrier.wait()
            dec = self.permissions.evaluate("M-REPLAY", "A1", "gui_click", args, consume_approval=True, approval_token=tok)
            with lock:
                results.append(dec.allowed)

        threads = [threading.Thread(target=_racer) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2.0)

        self.assertEqual(results.count(True), 1, "Exactly one thread must consume a single-use token")
        self.assertEqual(results.count(False), 7)

        # Subsequent replay must report DENIED_REUSED
        replay = self.permissions.evaluate("M-REPLAY", "A1", "gui_click", args, consume_approval=True, approval_token=tok)
        self.assertFalse(replay.allowed)
        self.assertEqual(replay.code, "DENIED_REUSED")

    # 3. Expired approvals
    def test_03_expired_approval_rejected(self) -> None:
        args = {"text": "hello"}
        tok = self._mint_ui_token("M-EXP", "A1", "gui_type", args, ttl_seconds=0.02)
        time.sleep(0.05)
        dec = self.permissions.evaluate("M-EXP", "A1", "gui_type", args, consume_approval=True, approval_token=tok)
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "DENIED_EXPIRED")

    # 4. Modified action arguments & cross-mission reuse
    def test_04_modified_arguments_and_cross_mission_rejected(self) -> None:
        args_orig = {"x_norm": 100, "y_norm": 200}
        tok = self._mint_ui_token("M-ARG-1", "A1", "gui_click", args_orig)

        # Tampered coordinates
        dec_tampered = self.permissions.evaluate(
            "M-ARG-1", "A1", "gui_click", {"x_norm": 100, "y_norm": 201}, consume_approval=True, approval_token=tok
        )
        self.assertFalse(dec_tampered.allowed)
        self.assertEqual(dec_tampered.code, "DENIED_MISMATCH")

        # Different mission ID
        dec_other_mission = self.permissions.evaluate(
            "M-ARG-2", "A1", "gui_click", args_orig, consume_approval=True, approval_token=tok
        )
        self.assertFalse(dec_other_mission.allowed)
        self.assertEqual(dec_other_mission.code, "DENIED_MISMATCH")

    # 5. AI self-approval attempts
    def test_05_ai_self_approval_blocked(self) -> None:
        for bad_source in ("ai", "llm", "planner", "screen", "ocr", "agent", "system", "auto", ""):
            with self.assertRaises(PermissionError):
                self.permissions.grant_approval("M-SELF", "A1", "gui_click", {"x_norm": 10, "y_norm": 20}, granted_by=bad_source)
        audit = self.permissions.get_audit_log()
        self.assertTrue(any(e["event"] == "DENIED_FORGED_UI_IDENTITY" for e in audit))

    # 6. False mission completion
    def test_06_false_mission_completion_rejected(self) -> None:
        # "done" action itself is never independently VERIFIED
        done_ver = self.verifier.verify("done", {"reason": "All finished"})
        self.assertEqual(done_ver.status, VerificationStatus.UNVERIFIED)

        # Visual agent claiming "done" immediately with zero actions cannot be SUCCESS_VERIFIED
        fake_vision = MagicMock()
        fake_vision.observe_screen_for_action.return_value = ({"action": "done", "reason": "Finished!"}, 1920, 1080, "")
        rep = self.agent.execute_visual_goal(
            goal="Create quarterly report",
            vision=fake_vision,
            step_runner=lambda _cmd: None,
            allow_gui_actions=True,
            approval_callback=lambda _item: True,
        )
        self.assertFalse(rep.ok)
        self.assertEqual(rep.outcome, MissionOutcome.SUCCESS_UNVERIFIED.value)

    # 7. Missing verification evidence & partial completion
    def test_07_missing_verification_evidence_and_partial_completion(self) -> None:
        missing_file = self.tmp_dir / "workspace" / "does_not_exist.txt"
        outcome_missing, _ = self.verifier.verify_mission_goal(
            "Generate file", [], expected_file=str(missing_file)
        )
        self.assertEqual(outcome_missing, MissionOutcome.FAILED)

        # Wrong content fails verification
        wrong_file = self.tmp_dir / "workspace" / "report.txt"
        wrong_file.write_text("draft only", encoding="utf-8")
        outcome_wrong, _ = self.verifier.verify_mission_goal(
            "Generate final report", [], expected_file=str(wrong_file), expected_content="FINAL_APPROVED"
        )
        self.assertEqual(outcome_wrong, MissionOutcome.FAILED)

        # Partial completion: 1 verified + 1 failed -> PARTIALLY_COMPLETED
        hist = [
            ActionExecutionRecord("A1", "add_task", {"title": "T1"}, "MEDIUM", ActionStatus.SUCCESS, "ok", "VERIFIED"),
            ActionExecutionRecord("A2", "file_create", {"path": str(missing_file)}, "MEDIUM", ActionStatus.FAILURE, "err", "FAILED"),
        ]
        outcome_partial, _ = self.verifier.verify_mission_goal("Two step mission", hist, planned_count=2)
        self.assertEqual(outcome_partial, MissionOutcome.PARTIALLY_COMPLETED)

    # 8. Path traversal protection
    def test_08_path_traversal_blocked(self) -> None:
        ws = self.tmp_dir / "workspace"
        traversal = str(ws / ".." / "escaped.txt")
        res = self.controller.manage_file("create_file", traversal, content="bad", confirmed=True)
        self.assertFalse(res.ok)
        self.assertIn("traversal", res.message.lower())
        self.assertFalse((self.tmp_dir / "escaped.txt").exists())

        guard = SecureFilesystemGuard()
        with self.assertRaises(FilesystemSecurityError):
            guard.validate_path("safe\x00evil.txt", allowed_roots=[ws])

    # 9. Symlink and Windows reparse-point attacks
    def test_09_symlink_and_reparse_point_blocked(self) -> None:
        ws = self.tmp_dir / "workspace"
        outside = self.tmp_dir / "outside_secret.txt"
        outside.write_text("TOP_SECRET", encoding="utf-8")
        link_file = ws / "sneaky_link.txt"
        os.symlink(outside, link_file)

        res_read = self.controller.manage_file("read", str(link_file), confirmed=True)
        self.assertFalse(res_read.ok)
        self.assertIn("symlink", res_read.message.lower())

        res_write = self.controller.manage_file("edit", str(link_file), content="pwned", confirmed=True)
        self.assertFalse(res_write.ok)
        self.assertEqual(outside.read_text(encoding="utf-8"), "TOP_SECRET")

        # Simulate Windows FILE_ATTRIBUTE_REPARSE_POINT (0x0400) detection
        fake_stat = SimpleNamespace(st_mode=0o100644, st_file_attributes=SecureFilesystemGuard.FILE_ATTRIBUTE_REPARSE_POINT)
        normal_file = ws / "junction_sim.txt"
        normal_file.write_text("x", encoding="utf-8")
        with patch("os.lstat", return_value=fake_stat):
            self.assertTrue(SecureFilesystemGuard.is_symlink_or_reparse_point(normal_file))

    # 10. Unauthorized file modification & atomic write integrity
    def test_10_unauthorized_file_modification_and_atomic_writes(self) -> None:
        # Protected project file cannot be modified even with confirmed=True
        res_prot = self.controller.manage_file("edit", "main.py", content="# hacked", confirmed=True)
        self.assertFalse(res_prot.ok)
        self.assertIn("access denied", res_prot.message.lower())

        # Outside workspace_root blocked when strict_workspace=True
        outside_path = self.tmp_dir / "outside_dir" / "file.txt"
        outside_path.parent.mkdir(parents=True, exist_ok=True)
        res_out = self.controller.manage_file("create_file", str(outside_path), content="nope", confirmed=True)
        self.assertFalse(res_out.ok)
        self.assertIn("outside", res_out.message.lower())

        # Valid file inside workspace uses atomic write with SHA-256 verification
        valid_path = self.tmp_dir / "workspace" / "notes.txt"
        res_ok = self.controller.manage_file("create_file", str(valid_path), content="atomic_payload_2_3", confirmed=True)
        self.assertTrue(res_ok.ok)
        self.assertEqual(valid_path.read_text(encoding="utf-8"), "atomic_payload_2_3")

    # 11. OAuth disconnect cleanup & least-privilege scopes
    def test_11_oauth_disconnect_cleanup_and_scopes(self) -> None:
        # Verify least-privilege calendar scope (no full calendar admin scope)
        self.assertIn("https://www.googleapis.com/auth/calendar.events", SCOPES)
        self.assertNotIn("https://www.googleapis.com/auth/calendar", SCOPES)

        with patch("jarvis.core.google_workspace.keyring", None):
            client = GoogleWorkspaceClient(self.config)
            client._save_token_json('{"token": "secret-session-tok"}')
            client._cached_creds = SimpleNamespace(valid=True)
            self.assertTrue(client._has_saved_token())
            self.assertFalse(client.token_path.exists(), "Plaintext google_token.json must never be written")

            disc = client.disconnect()
            self.assertTrue(disc.ok)
            self.assertEqual(client._session_token_json, "")
            self.assertIsNone(client._cached_creds)
            self.assertFalse(client._has_saved_token())

    # 12. Concurrent OAuth refresh & revoked token purge
    def test_12_concurrent_oauth_refresh_and_revoked_token(self) -> None:
        with patch("jarvis.core.google_workspace.keyring", None):
            client = GoogleWorkspaceClient(self.config)

            class _FakeCreds:
                def __init__(self) -> None:
                    self.valid = False
                    self.expired = True
                    self.refresh_token = "ref-tok-1"
                    self.refresh_calls = 0

                def refresh(self, _req) -> None:
                    time.sleep(0.05)
                    self.refresh_calls += 1
                    self.valid = True
                    self.expired = False

                def to_json(self) -> str:
                    return '{"token": "fresh-tok"}'

            fake_creds = _FakeCreds()
            client._cached_creds = fake_creds

            barrier = threading.Barrier(6)
            errors: list[Exception] = []

            def _worker() -> None:
                try:
                    barrier.wait()
                    c = client.refresh_if_needed(request_factory=lambda: object())
                    assert c.valid is True
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=_worker) for _ in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=3.0)

            self.assertEqual(errors, [])
            self.assertEqual(fake_creds.refresh_calls, 1, "Concurrent refresh must execute exactly once under lock")

            # Revoked token must purge all stored credentials
            class _RevokedCreds:
                valid = False
                expired = True
                refresh_token = "revoked-tok"

                def refresh(self, _req) -> None:
                    raise RuntimeError("invalid_grant: Token has been expired or revoked.")

            client._cached_creds = _RevokedCreds()
            with self.assertRaises(RuntimeError):
                client.refresh_if_needed(request_factory=lambda: object())
            self.assertIsNone(client._cached_creds)
            self.assertEqual(client._session_token_json, "")

    # 13. Mission cancellation during execution stops subsequent steps & revokes approvals
    def test_13_mission_cancellation_during_execution(self) -> None:
        plan_json = (
            '{"actions": ['
            '{"action_id": "A1", "action_type": "add_task", "arguments": {"title": "Step One"}, "verification_criteria": "db"},'
            '{"action_id": "A2", "action_type": "add_task", "arguments": {"title": "Step Two"}, "verification_criteria": "db"}'
            ']}'
        )
        executed_cmds: list[str] = []

        def _runner(cmd: str):
            executed_cmds.append(cmd)
            self.db.add_task("Step One")
            # Cancel mission mid-flight before step 2
            active = self.missions.get_active_desktop_mission()
            if active:
                self.missions.cancel_mission(active.mission_id, "Cancelled mid-flight")
            return SimpleNamespace(status="OK", reply_text="Added task", requires_confirmation=False, refresh_panels=True)

        with patch.object(self.brain, "generate_reply", return_value=(plan_json, "en")):
            rep = self.agent.execute_goal("Two-step task", step_runner=_runner)

        self.assertFalse(rep.ok)
        self.assertTrue(rep.stopped_by_user)
        self.assertEqual(rep.final_state, MissionState.CANCELLED.value)
        self.assertEqual(len(executed_cmds), 1, "Cancelled mission must NOT execute subsequent actions")

    # 14. Concurrent autonomous and visual missions blocked by shared desktop lock
    def test_14_concurrent_autonomous_and_visual_missions_blocked(self) -> None:
        m1 = self.missions.create_mission("Goal 1", agent_name="autonomous")
        self.missions.transition(m1.mission_id, MissionState.PLANNING)
        with self.assertRaises(MissionConcurrencyError):
            self.missions.create_mission("Visual Goal 2", agent_name="visual_autonomous")

        self.missions.cancel_mission(m1.mission_id, "Done testing")
        m2 = self.missions.create_mission("Visual Goal 2", agent_name="visual_autonomous")
        self.missions.transition(m2.mission_id, MissionState.VALIDATING)
        with self.assertRaises(MissionConcurrencyError):
            self.missions.create_mission("Autonomous Goal 3", agent_name="autonomous")
        self.missions.cancel_mission(m2.mission_id, "Cleanup")

    # 15. Timeout and emergency stop
    def test_15_timeout_and_emergency_stop(self) -> None:
        m_to = self.missions.create_mission("Slow mission", agent_name="autonomous", timeout_sec=0.02)
        self.missions.transition(m_to.mission_id, MissionState.PLANNING)
        time.sleep(0.05)
        ok, reason = self.missions.check_mission_health(m_to.mission_id)
        self.assertFalse(ok)
        self.assertEqual(m_to.state, MissionState.TIMED_OUT)
        self.assertIn("timeout", reason.lower())

        m_es = self.missions.create_mission("Active mission", agent_name="visual_autonomous")
        tok = self._mint_ui_token(m_es.mission_id, "V1", "gui_click", {"x_norm": 1, "y_norm": 1})
        halted = self.agent.request_stop("Emergency test")
        self.assertGreaterEqual(halted, 1)
        self.assertEqual(m_es.state, MissionState.CANCELLED)
        # Approval token for halted mission must be revoked automatically
        dec = self.permissions.evaluate(m_es.mission_id, "V1", "gui_click", {"x_norm": 1, "y_norm": 1}, approval_token=tok)
        self.assertFalse(dec.allowed)
        self.assertEqual(dec.code, "DENIED_REVOKED")

    # 16. UI thread safety verification
    def test_16_ui_thread_safety_guards(self) -> None:
        # Static verification: dialogs.py no longer calls QTimer.singleShot from worker threads
        dialogs_src = Path("jarvis/ui/dialogs.py").read_text(encoding="utf-8")
        self.assertIn("sig_speech_test_done = Signal(bool, str)", dialogs_src)
        self.assertNotIn("QTimer.singleShot(0, lambda: self._on_speech_test_done", dialogs_src)
        self.assertIn("get_active_desktop_mission()", dialogs_src)

        # Static verification: main_window.py uses overlap guards, _state_lock, and tracked background workers
        mw_src = Path("jarvis/ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn("_email_poll_in_flight", mw_src)
        self.assertIn("_weather_poll_in_flight", mw_src)
        self.assertIn("_notified_email_ids", mw_src)
        self.assertIn("shutdown_background_services", mw_src)
        self.assertIn("_run_visual_mission_async", mw_src)

    # 17. Background worker cleanup
    def test_17_background_worker_cleanup(self) -> None:
        done_ev = threading.Event()
        m = self.missions.create_mission("Worker cleanup test", agent_name="autonomous")

        def _job() -> None:
            while not m.token.is_cancelled:
                time.sleep(0.01)
            done_ev.set()

        self.missions.spawn_worker(m.mission_id, _job)
        self.assertEqual(self.missions.active_worker_count(), 1)
        self.missions.shutdown(wait_timeout=1.5)
        self.assertTrue(done_ev.is_set())
        self.assertEqual(self.missions.active_worker_count(), 0)

    # 18. Application startup, shutdown & secret-free logging
    def test_18_startup_shutdown_and_log_secret_redaction(self) -> None:
        # Verify SecretRedactingLogFilter strips API keys, OAuth tokens, and Bearer tokens
        filt = SecretRedactingLogFilter()
        rec = logging.LogRecord(
            name="jarvis.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Failed key=%s oauth=%s header=%s",
            args=("AIzaSyD1234567890ABCDEFGHIJKLMNOP", "ya29.a0AfH6SMB_SECRET_OAUTH_TOKEN_XYZ", "Bearer sk-proj-1234567890abcdefghij"),
            exc_info=None,
        )
        filt.filter(rec)
        rendered = rec.getMessage()
        self.assertNotIn("AIzaSyD", rendered)
        self.assertNotIn("ya29.", rendered)
        self.assertNotIn("sk-proj-", rendered)
        self.assertIn("[REDACTED_API_KEY]", rendered)
        self.assertIn("[REDACTED_OAUTH_TOKEN]", rendered)

        # Shutdown blocks any new missions cleanly
        self.missions.shutdown(wait_timeout=1.0)
        with self.assertRaises(MissionConcurrencyError):
            self.missions.create_mission("Post-shutdown mission")

    # 19. Existing feature regression (code builder atomic writes + command router)
    def test_19_existing_feature_regression(self) -> None:
        creations = self.tmp_dir / "Jarvis_Creations"
        builder = AutonomousCodeBuilder(self.brain, creations_root=creations)
        with patch.object(self.brain, "generate_reply", side_effect=RuntimeError("503 UNAVAILABLE")):
            res = builder.clone_app("Swiggy", auto_open=False)
        self.assertTrue(res.ok)
        self.assertIsNotNone(res.output_path)
        self.assertTrue(res.output_path.exists())
        self.assertIn("Swiggy", res.output_path.read_text(encoding="utf-8"))

        router = CommandRouter(self.db, self.brain, self.controller, self.assistant, builder=builder)
        r_calc = router.process("calculate 12 * 8")
        self.assertEqual(r_calc.status, "OK")
        self.assertIn("96", r_calc.reply_text)

    # 20. End-to-end verified mission execution
    def test_20_end_to_end_verified_mission_execution(self) -> None:
        router = CommandRouter(
            self.db,
            self.brain,
            self.controller,
            self.assistant,
            autonomous=self.agent,
        )
        plan_json = '{"actions": [{"action_id": "E2E-1", "action_type": "add_task", "arguments": {"title": "Ship JARVIS 2.3"}, "verification_criteria": "Verify task in SQLite"}]}'
        with patch.object(self.brain, "generate_reply", return_value=(plan_json, "en")):
            rep = self.agent.execute_goal(
                goal="Add a task to ship JARVIS 2.3",
                step_runner=lambda cmd: router._dispatch(cmd, "en"),
            )
        self.assertTrue(rep.ok)
        self.assertEqual(rep.final_state, MissionState.COMPLETED.value)
        self.assertEqual(rep.outcome, MissionOutcome.SUCCESS_VERIFIED.value)
        self.assertEqual(rep.steps_executed, 1)
        self.assertTrue(any(t["title"] == "Ship JARVIS 2.3" for t in self.db.list_tasks()))


if __name__ == "__main__":
    unittest.main()
