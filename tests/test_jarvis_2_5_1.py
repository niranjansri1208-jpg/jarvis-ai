"""J.A.R.V.I.S. 2.5.1 — Final Correction Pass Regression Suite.

Tests:
1. Adding new products while checkout is open (new products preserved on confirm_order_completed).
2. Adding extra quantities of the same product while checkout is open (only confirmed snapshot qty removed).
3. Repeated order confirmation and repeated order cancellation (both rejected cleanly; cart untouched).
4. Concurrent order confirmation race (8 threads; exactly 1 confirms and deducts snapshot qty once).
5. Cart mutation during checkout (fingerprint mismatch fails closed) and approval token replay blocked.
6. Untrusted URLs blocked and mission cancellation subprocess cleanup verified.
7. Version 2.5.1 and all 51 GLB asset SHA-256 checksums verified against manifest.json.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import jarvis
from jarvis.core.armor_assembly import DEFAULT_MODELS_DIR
from jarvis.core.computer_control import ComputerController
from jarvis.core.mission_manager import MissionManager
from jarvis.core.permission_manager import PermissionManager
from jarvis.core.security import is_safe_http_url
from jarvis.core.shopping_agent import OrderStatus, ProductOffer, ShoppingAgent


class TestJarvis251FinalCorrections(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp_dir = Path(self._tmp.name)
        self.permissions = PermissionManager()
        self.ui_auth = self.permissions.create_trusted_ui_authority()

    def _approve_pending(self, pending: dict) -> str:
        atype, bound_args = self.permissions.map_pending_action(pending)
        ch = self.permissions.create_approval_challenge("UI-DIRECT", "SHOPPING-CHECKOUT", atype, bound_args)
        dt = self.ui_auth.begin_ui_dialog_session(ch)
        proof = self.ui_auth.create_interaction_proof(dt, ch)
        receipt = self.ui_auth.attest_from_ui_interaction(ch, proof)
        return self.permissions.grant_authenticated_approval(receipt)

    @staticmethod
    def _offer_a() -> ProductOffer:
        return ProductOffer(
            offer_id="AMZ-A",
            store_key="amazon",
            store_name="Amazon India",
            title="Sony WH-1000XM5",
            price_inr=24990.0,
            shipping_inr=0.0,
            product_url="https://www.amazon.in/dp/B09XS7JWHH",
            in_stock=True,
        )

    @staticmethod
    def _offer_b() -> ProductOffer:
        return ProductOffer(
            offer_id="FK-B",
            store_key="flipkart",
            store_name="Flipkart",
            title="Anker 65W GaN Charger",
            price_inr=2999.0,
            shipping_inr=0.0,
            product_url="https://www.flipkart.com/anker-65w-gan/p/itm65w",
            in_stock=True,
        )

    def test_01_adding_new_product_while_checkout_is_open_preserves_new_product(self) -> None:
        agent = ShoppingAgent(open_browser=False)
        a, b = self._offer_a(), self._offer_b()
        agent.add_to_cart(a, quantity=1)

        prep = agent.prepare_checkout("UPI")
        self.assertTrue(prep.requires_approval)
        self.assertIsNotNone(prep.pending_action)
        self.assertTrue(str(prep.pending_action.get("snapshot_id", "")).startswith("SNAP-"))  # type: ignore[union-attr]

        tok = self._approve_pending(prep.pending_action)  # type: ignore[arg-type]
        opened = agent.execute_approved_checkout(prep.pending_action, self.permissions, approval_token=tok)  # type: ignore[arg-type]
        self.assertTrue(opened.ok)
        self.assertEqual(opened.order_status, OrderStatus.CHECKOUT_OPENED.value)

        # User adds a brand-new product B while checkout for A is still open
        ok_b, _, _ = agent.add_to_cart(b, quantity=2)
        self.assertTrue(ok_b)
        self.assertEqual(len(agent.list_cart()), 2)

        # Confirm order for A: ONLY A must be removed; B (qty 2) MUST remain untouched
        conf = agent.confirm_order_completed(opened.order_id, "AMZ-REF-251")
        self.assertTrue(conf.ok)
        self.assertEqual(conf.order_status, OrderStatus.USER_CONFIRMED.value)

        remaining = agent.list_cart()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].offer.offer_id, "FK-B")
        self.assertEqual(remaining[0].quantity, 2)

    def test_02_adding_extra_qty_of_same_product_while_checkout_open_removes_only_confirmed_qty(self) -> None:
        agent = ShoppingAgent(open_browser=False)
        a = self._offer_a()
        agent.add_to_cart(a, quantity=1)

        prep = agent.prepare_checkout("COD")
        tok = self._approve_pending(prep.pending_action)  # type: ignore[arg-type]
        opened = agent.execute_approved_checkout(prep.pending_action, self.permissions, approval_token=tok)  # type: ignore[arg-type]
        self.assertTrue(opened.ok)

        # User adds 2 MORE of the same product while checkout for 1x is open (cart now 3x)
        agent.add_to_cart(a, quantity=2)
        self.assertEqual(agent.list_cart()[0].quantity, 3)

        # Confirming the 1x order deducts only 1 -> 2x MUST remain in cart
        conf = agent.confirm_order_completed(opened.order_id, "AMZ-QTY-251")
        self.assertTrue(conf.ok)
        remaining = agent.list_cart()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].offer.offer_id, "AMZ-A")
        self.assertEqual(remaining[0].quantity, 2)

    def test_03_repeated_order_confirmation_and_repeated_cancellation_rejected(self) -> None:
        agent = ShoppingAgent(open_browser=False)
        a, b = self._offer_a(), self._offer_b()
        agent.add_to_cart(a, quantity=1)
        prep = agent.prepare_checkout("UPI")
        tok = self._approve_pending(prep.pending_action)  # type: ignore[arg-type]
        opened = agent.execute_approved_checkout(prep.pending_action, self.permissions, approval_token=tok)  # type: ignore[arg-type]
        self.assertTrue(opened.ok)

        # Add extra qty so we can prove repeated confirm doesn't double-deduct
        agent.add_to_cart(a, quantity=1)
        conf1 = agent.confirm_order_completed(opened.order_id, "REF-ONCE")
        self.assertTrue(conf1.ok)
        self.assertEqual(agent.list_cart()[0].quantity, 1)

        # Repeated confirmation MUST fail and NOT touch cart
        conf2 = agent.confirm_order_completed(opened.order_id, "REF-TWICE")
        self.assertFalse(conf2.ok)
        self.assertEqual(agent.list_cart()[0].quantity, 1)

        # Cancelling an already USER_CONFIRMED order MUST fail
        can_after_conf = agent.cancel_order(opened.order_id, reason="Too late")
        self.assertFalse(can_after_conf.ok)

        # New order: test cancel once + repeated cancel rejection + clear_cart=True preserves newer item B
        prep2 = agent.prepare_checkout("COD")
        agent.add_to_cart(b, quantity=1)
        can1 = agent.cancel_order(prep2.order_id, reason="Changed mind", clear_cart=True)
        self.assertTrue(can1.ok)
        self.assertEqual(can1.order_status, OrderStatus.CANCELLED.value)
        # Only snapshot item A removed; newer item B preserved
        remaining = agent.list_cart()
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0].offer.offer_id, "FK-B")

        # Repeated cancellation MUST fail
        can2 = agent.cancel_order(prep2.order_id, reason="Cancel again")
        self.assertFalse(can2.ok)
        self.assertEqual(can2.order_status, OrderStatus.CANCELLED.value)

    def test_04_concurrent_order_confirmation_single_execution_race(self) -> None:
        agent = ShoppingAgent(open_browser=False)
        a = self._offer_a()
        agent.add_to_cart(a, quantity=1)
        prep = agent.prepare_checkout("UPI")
        tok = self._approve_pending(prep.pending_action)  # type: ignore[arg-type]
        opened = agent.execute_approved_checkout(prep.pending_action, self.permissions, approval_token=tok)  # type: ignore[arg-type]
        self.assertTrue(opened.ok)

        # Add 1 extra unit after checkout opened -> cart has 2x A
        agent.add_to_cart(a, quantity=1)

        barrier = threading.Barrier(8)
        outcomes: list[bool] = []
        lock = threading.Lock()

        def worker(idx: int) -> None:
            barrier.wait()
            res = agent.confirm_order_completed(opened.order_id, f"RACE-REF-{idx}")
            with lock:
                outcomes.append(res.ok)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(outcomes.count(True), 1, f"Exactly 1 thread must confirm order, got {outcomes}")
        self.assertEqual(outcomes.count(False), 7)
        # Only 1 unit deducted -> exactly 1 unit remains
        self.assertEqual(len(agent.list_cart()), 1)
        self.assertEqual(agent.list_cart()[0].quantity, 1)

    def test_05_cart_mutation_during_checkout_and_approval_replay_blocked(self) -> None:
        agent = ShoppingAgent(open_browser=False)
        a, b = self._offer_a(), self._offer_b()
        agent.add_to_cart(a, quantity=1)

        prep = agent.prepare_checkout("UPI")
        tok = self._approve_pending(prep.pending_action)  # type: ignore[arg-type]

        # Mutate cart BEFORE approved checkout executes -> MUST fail closed
        agent.add_to_cart(b, quantity=1)
        mut_res = agent.execute_approved_checkout(prep.pending_action, self.permissions, approval_token=tok)  # type: ignore[arg-type]
        self.assertFalse(mut_res.ok)
        self.assertIn("changed after approval", mut_res.message.lower())

        # Fresh checkout succeeds once, then replaying same token MUST fail closed
        prep2 = agent.prepare_checkout("UPI")
        tok2 = self._approve_pending(prep2.pending_action)  # type: ignore[arg-type]
        ok_res = agent.execute_approved_checkout(prep2.pending_action, self.permissions, approval_token=tok2)  # type: ignore[arg-type]
        self.assertTrue(ok_res.ok)
        replay_res = agent.execute_approved_checkout(prep2.pending_action, self.permissions, approval_token=tok2)  # type: ignore[arg-type]
        self.assertFalse(replay_res.ok)

    def test_06_untrusted_urls_and_mission_cancellation_cleanup(self) -> None:
        ctrl = ComputerController(workspace_root=self.tmp_dir / "ws")
        for bad in ("javascript:alert(1)", "file:///C:/Windows/win.ini", "data:text/html,hi", "vbscript:x"):
            self.assertFalse(is_safe_http_url(bad))
            res = ctrl.open_website(bad)
            self.assertFalse(res.ok)

        mm = MissionManager()
        rec = mm.create_mission(goal="2.5.1 cancellation cleanup test")
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            mm.register_subprocess(rec.mission_id, proc)
            mm.cancel_mission(rec.mission_id, reason="Test cancel")
            self.assertIsNotNone(proc.wait(timeout=5.0))
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)

    def test_07_version_2_5_1_and_all_51_glb_checksums(self) -> None:
        self.assertEqual(jarvis.__version__, "2.6.0")
        manifest = json.loads((DEFAULT_MODELS_DIR / "manifest.json").read_text(encoding="utf-8"))
        entries = manifest.get("components", [])
        self.assertEqual(len(entries), 51)
        for entry in entries:
            glb_path = DEFAULT_MODELS_DIR / entry["expected_file"]
            self.assertTrue(glb_path.exists())
            self.assertEqual(hashlib.sha256(glb_path.read_bytes()).hexdigest(), entry["sha256"])

    def test_08_photoshop_jsx_uses_charIDToTypeID(self) -> None:
        from jarvis.core.photoshop_studio import PhotoshopStudio

        studio = PhotoshopStudio(output_dir=self.tmp_dir / "out")
        jsx = studio.build_album_psd_jsx(
            self.tmp_dir / "template.psd",
            [self.tmp_dir / "photo1.jpg"],
            self.tmp_dir / "album.psd",
            self.tmp_dir / "album.jpg",
        )
        self.assertIn("charIDToTypeID(", jsx)
        self.assertNotIn("charIDToID(", jsx)

    def test_09_pro_album_sheet_designer_and_layered_psd_jsx(self) -> None:
        from PIL import Image
        from jarvis.core.photoshop_studio import PhotoshopStudio

        studio = PhotoshopStudio(output_dir=self.tmp_dir / "out")
        imgs = []
        colors = [(180, 40, 50), (40, 120, 180), (210, 160, 50), (50, 150, 90), (140, 60, 170), (90, 90, 110)]
        for idx, col in enumerate(colors):
            p = self.tmp_dir / f"p{idx + 1}.jpg"
            Image.new("RGB", (600, 400), col).save(p, format="JPEG")
            imgs.append(p)

        # Test Pro 6-photo Karizma spread with bokeh backdrop, title, subtitle & guides
        res = studio.create_instant_album_sheet(
            imgs,
            sheet_size="12x36",
            theme="cinematic_bokeh",
            title="Arun & Priya",
            subtitle="12 Dec 2026 • Madurai",
            layout_style="auto_pro",
            dpi=150,
            auto_enhance=True,
            show_guides=True,
            open_in_photoshop=False,
        )
        self.assertTrue(res.ok, res.message)
        self.assertIsNotNone(res.output_path)
        self.assertTrue(res.output_path.exists())
        with Image.open(res.output_path) as out_im:
            self.assertEqual(out_im.size, (5400, 1800))

        # Test Layered Pro PSD JSX builder (no external PSD template required)
        jsx_res = studio.create_pro_layered_psd_in_photoshop(
            imgs[:4],
            sheet_size="12x36",
            theme="royal_gold",
            layout_style="hero_center",
            title="Wedding Highlights",
            subtitle="Madurai",
            dpi=300,
            launch_photoshop=False,
        )
        self.assertTrue(jsx_res.ok, jsx_res.message)
        jsx_text = jsx_res.output_path.read_text(encoding="utf-8")
        self.assertIn("charIDToTypeID(", jsx_text)
        self.assertNotIn("charIDToID(", jsx_text)
        self.assertIn("app.documents.add(10800, 3600, 300", jsx_text)
        self.assertIn("Album_Title", jsx_text)

    def test_10_premiere_auto_apply_capcut_search_drag_and_render_dir(self) -> None:
        from jarvis.core.video_editor import VideoEditingSuite

        render_dir = self.tmp_dir / "vid"
        self.assertFalse(render_dir.exists())
        suite = VideoEditingSuite(render_dir=render_dir)
        self.assertTrue(render_dir.is_dir())
        self.assertEqual(suite.render_dir, render_dir)
        self.assertEqual(suite._escape_sendkeys("Glow (50%)+"), "Glow {(}50{%}{)}{+}")

        pr_res = suite.apply_premiere_effect("Gaussian Blur", auto_apply=True)
        self.assertTrue(pr_res.ok)
        self.assertIn("Down+Enter auto-apply", pr_res.message)

        cc_trans = suite.drag_drop_capcut_effect(kind="transition", name="Flash")
        self.assertTrue(cc_trans.ok)
        self.assertIn("search 'Flash' then drag", cc_trans.message)

        cc_eff = suite.drag_drop_capcut_effect(kind="effect", name="Retro Blur")
        self.assertTrue(cc_eff.ok)
        self.assertIn("search 'Retro Blur' then drag", cc_eff.message)

    def test_11_video_editor_invalid_actions_and_missing_external_app_handling(self) -> None:
        import ctypes
        from types import SimpleNamespace
        from unittest.mock import MagicMock, patch
        import jarvis.core.video_editor as ve_mod
        from jarvis.core.video_editor import VideoEditingSuite

        suite = VideoEditingSuite(render_dir=self.tmp_dir / "vid_err")

        # Invalid editor actions must fail cleanly
        bad_cc = suite.trigger_timeline_action("capcut", "nonexistent_action_xyz")
        self.assertFalse(bad_cc.ok)
        self.assertIn("unsupported action", bad_cc.message.lower())

        bad_pr = suite.trigger_timeline_action("premiere", "nonexistent_action_xyz")
        self.assertFalse(bad_pr.ok)
        self.assertIn("unsupported action", bad_pr.message.lower())

        # Missing / closed external application handling on Windows (AppActivate -> NOT_RUNNING)
        not_running_proc = SimpleNamespace(stdout="NOT_RUNNING\n", stderr="", returncode=0)
        with patch.object(ve_mod.os, "name", "nt"), patch.object(ve_mod.subprocess, "run", return_value=not_running_proc):
            pr_closed = suite.apply_premiere_effect("Gaussian Blur", auto_apply=True)
            self.assertFalse(pr_closed.ok)
            self.assertIn("not open", pr_closed.message.lower())

            tl_closed = suite.trigger_timeline_action("premiere", "split")
            self.assertFalse(tl_closed.ok)
            self.assertIn("not appear to be open", tl_closed.message.lower())

            # Mock ctypes.windll for CapCut on non-Windows host so NOT_RUNNING branch is verified
            fake_windll = MagicMock()
            with patch.object(ctypes, "windll", fake_windll, create=True):
                cc_closed = suite.drag_drop_capcut_effect(kind="transition", name="Flash")
                self.assertFalse(cc_closed.ok)
                self.assertIn("not open", cc_closed.message.lower())

    def test_12_explicit_workspace_and_builder_never_write_to_home(self) -> None:
        import os
        from unittest.mock import patch
        from jarvis.config import ConfigManager
        from jarvis.core.ai_brain import AIBrain
        from jarvis.core.code_builder import AutonomousCodeBuilder
        from jarvis.core.command_router import CommandRouter
        from jarvis.core.personal_assistant import PersonalAssistant
        from jarvis.core.security import FilesystemSecurityError, StarkSecurityProtocol
        from jarvis.database import JarvisDatabase

        fake_home = self.tmp_dir / "isolated_home"
        fake_home.mkdir()
        app_data = self.tmp_dir / "isolated_data"
        ws_dir = self.tmp_dir / "isolated_workspace"

        deterministic_code = ("```python\ndef greet():\n    return 'hello'\n```", "en")
        with (
            patch.dict(os.environ, {"HOME": str(fake_home), "JARVIS_DATA_DIR": str(app_data)}, clear=False),
            patch.object(AIBrain, "generate_reply", return_value=deterministic_code),
        ):
            cfg = ConfigManager(data_dir=app_data)
            db = JarvisDatabase(cfg.db_path)
            brain = AIBrain(cfg, db)
            sec = StarkSecurityProtocol(data_dir=app_data)
            ctrl = ComputerController(workspace_root=ws_dir)
            asst = PersonalAssistant(db)

            # Constructing AutonomousCodeBuilder must NOT eagerly create directories on disk
            custom_creations = self.tmp_dir / "custom_creations"
            builder = AutonomousCodeBuilder(brain, creations_root=custom_creations, security=sec)
            self.assertFalse(custom_creations.exists())

            # Constructing CommandRouter with explicit workspace_dir must NOT write to HOME
            router = CommandRouter(db, brain, ctrl, asst, security=sec, workspace_dir=ws_dir)
            self.assertEqual(router.builder.creations_root, ws_dir / "Jarvis_Creations")
            self.assertEqual(router.vision.snapshot_dir, ws_dir / "vision_snapshots")
            self.assertEqual(list(fake_home.iterdir()), [], f"Unexpected write to HOME: {list(fake_home.iterdir())}")

            # Deterministic code generation writes inside explicit creations_root, never HOME
            res = builder.generate_code("python", "hello world", auto_open=False)
            self.assertTrue(res.ok, res.message)
            self.assertTrue(custom_creations.is_dir())
            self.assertTrue(str(res.output_path.resolve()).startswith(str(custom_creations.resolve())))
            self.assertEqual(list(fake_home.iterdir()), [])

            # SecureFilesystemGuard.validate_path() blocks traversal outside allowed_roots
            with self.assertRaises(FilesystemSecurityError):
                builder._fs_guard.validate_path(
                    custom_creations / ".." / "escape.py",
                    allowed_roots=[custom_creations],
                )

    def test_13_restricted_home_nonexistent_inaccessible_and_explicit_dirs(self) -> None:
        import os
        from unittest.mock import patch
        from jarvis.config import ConfigManager, get_app_data_dir
        from jarvis.core.ai_brain import AIBrain
        from jarvis.core.code_builder import AutonomousCodeBuilder
        from jarvis.core.command_router import CommandRouter
        from jarvis.core.personal_assistant import PersonalAssistant
        from jarvis.core.security import StarkSecurityProtocol
        from jarvis.database import JarvisDatabase

        deterministic_code = ("```python\nprint('isolated')\n```", "en")

        # Scenario A: Fresh writable HOME with explicit JARVIS_DATA_DIR, workspace_dir & creations_root -> ZERO writes to HOME
        fresh_home = self.tmp_dir / "fresh_writable_home"
        fresh_home.mkdir()
        data_a = self.tmp_dir / "data_a"
        ws_a = self.tmp_dir / "ws_a"
        cr_a = self.tmp_dir / "creations_a"
        with (
            patch.dict(os.environ, {"HOME": str(fresh_home), "JARVIS_DATA_DIR": str(data_a)}, clear=False),
            patch.object(AIBrain, "generate_reply", return_value=deterministic_code),
        ):
            self.assertEqual(get_app_data_dir().resolve(), data_a.resolve())
            cfg = ConfigManager(data_dir=data_a)
            db = JarvisDatabase(cfg.db_path)
            brain = AIBrain(cfg, db)
            sec = StarkSecurityProtocol(data_dir=data_a)
            builder = AutonomousCodeBuilder(brain, creations_root=cr_a, security=sec)
            router = CommandRouter(db, brain, ComputerController(workspace_root=ws_a), PersonalAssistant(db), security=sec, builder=builder, workspace_dir=ws_a)
            res = router.builder.generate_code("python", "isolated script", auto_open=False)
            self.assertTrue(res.ok, res.message)
            self.assertEqual(list(fresh_home.iterdir()), [])

        # Scenario B: Nonexistent HOME -> explicit dirs work cleanly & default get_app_data_dir falls back safely
        nonexistent_home = self.tmp_dir / "does_not_exist" / "nested_home"
        data_b = self.tmp_dir / "data_b"
        ws_b = self.tmp_dir / "ws_b"
        with (
            patch.dict(os.environ, {"HOME": str(nonexistent_home), "JARVIS_DATA_DIR": str(data_b)}, clear=False),
            patch.object(AIBrain, "generate_reply", return_value=deterministic_code),
        ):
            cfg_b = ConfigManager(data_dir=data_b)
            db_b = JarvisDatabase(cfg_b.db_path)
            brain_b = AIBrain(cfg_b, db_b)
            sec_b = StarkSecurityProtocol(data_dir=data_b)
            router_b = CommandRouter(db_b, brain_b, ComputerController(workspace_root=ws_b), PersonalAssistant(db_b), security=sec_b, workspace_dir=ws_b)
            res_b = router_b.builder.generate_code("python", "nonexistent home script", auto_open=False)
            self.assertTrue(res_b.ok, res_b.message)
            self.assertFalse(nonexistent_home.exists())

        # Scenario C: Inaccessible (read-only) HOME on POSIX -> no crash and zero writes to HOME
        if os.name != "nt":
            ro_home = self.tmp_dir / "readonly_home"
            ro_home.mkdir()
            ro_home.chmod(0o555)
            self.addCleanup(lambda: ro_home.chmod(0o755) if ro_home.exists() else None)
            data_c = self.tmp_dir / "data_c"
            ws_c = self.tmp_dir / "ws_c"
            with (
                patch.dict(os.environ, {"HOME": str(ro_home), "JARVIS_DATA_DIR": str(data_c)}, clear=False),
                patch.object(AIBrain, "generate_reply", return_value=deterministic_code),
            ):
                cfg_c = ConfigManager(data_dir=data_c)
                db_c = JarvisDatabase(cfg_c.db_path)
                brain_c = AIBrain(cfg_c, db_c)
                sec_c = StarkSecurityProtocol(data_dir=data_c)
                router_c = CommandRouter(db_c, brain_c, ComputerController(workspace_root=ws_c), PersonalAssistant(db_c), security=sec_c, workspace_dir=ws_c)
                res_c = router_c.builder.generate_code("python", "readonly home script", auto_open=False)
                self.assertTrue(res_c.ok, res_c.message)
                self.assertEqual(list(ro_home.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
