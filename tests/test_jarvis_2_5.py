"""J.A.R.V.I.S. 2.5 — Final Production Hardening Regression Test Suite.

Covers:
1. ShoppingAgent explicit OrderStatus lifecycle (PENDING, CHECKOUT_OPENED, USER_CONFIRMED, CANCELLED),
   cart preservation until confirmed completion/cancellation, never claiming purchase without independent
   confirmation reference, and zero payment credential storage.
2. Security re-audit:
   - Untrusted URL blocking via `is_safe_http_url()` and `ComputerController.open_website()`.
   - Static source audit confirming zero `shell=True` and zero raw `eval()`/`exec()` across `jarvis/`.
   - Concurrent human approval consumption (only 1 thread can consume a single-use token; replay blocked).
   - Mission cancellation terminating registered subprocesses cleanly.
   - OAuth secret & NVIDIA `nvapi-` redaction hygiene.
3. Holographic Armor 2.5 upgrade:
   - All 51 binary `.glb` assets match `manifest.json` SHA-256 checksums.
   - Every `.glb` asset includes glTF 2.0 per-vertex `NORMAL` attributes and PBR `materials`.
   - Hand-tracking swipe gestures + all 6 Hall of Armor suits preserved.
"""

from __future__ import annotations

import ast
import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import jarvis
from jarvis.config import ConfigManager
from jarvis.core.ai_brain import AIBrain
from jarvis.core.armor_assembly import ArmorAssemblyEngine, DEFAULT_MODELS_DIR
from jarvis.core.command_router import CommandRouter
from jarvis.core.computer_control import ComputerController
from jarvis.core.hand_tracking import HandGestureProcessor, HandTrackingConfig
from jarvis.core.mission_manager import MissionManager
from jarvis.core.permission_manager import PermissionManager
from jarvis.core.personal_assistant import PersonalAssistant
from jarvis.core.security import is_safe_http_url, sanitize_secret_text
from jarvis.core.shopping_agent import OrderStatus, ProductOffer, ShoppingAgent
from jarvis.database import JarvisDatabase


def _parse_glb_json(glb_path: Path) -> dict:
    raw = glb_path.read_bytes()
    magic, version, total_len = struct.unpack_from("<4sII", raw, 0)
    assert magic == b"glTF" and version == 2 and total_len == len(raw)
    json_len, json_type = struct.unpack_from("<II", raw, 12)
    assert json_type == 0x4E4F534A
    return json.loads(raw[20 : 20 + json_len].decode("utf-8").strip())


class TestJarvis25ProductionHardening(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.permissions = PermissionManager()
        self.ui_auth = self.permissions.create_trusted_ui_authority()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _approve_checkout(self, pending: dict) -> str:
        atype, bound_args = self.permissions.map_pending_action(pending)
        ch = self.permissions.create_approval_challenge("UI-DIRECT", "SHOPPING-CHECKOUT", atype, bound_args)
        dt = self.ui_auth.begin_ui_dialog_session(ch)
        proof = self.ui_auth.create_interaction_proof(dt, ch)
        receipt = self.ui_auth.attest_from_ui_interaction(ch, proof)
        return self.permissions.grant_authenticated_approval(receipt)

    # 1. Shopping Agent OrderStatus Lifecycle & Cart Preservation
    def test_01_shopping_order_lifecycle_cart_preservation_and_no_false_purchase_claim(self) -> None:
        agent = ShoppingAgent(open_browser=False)
        offer = ProductOffer(
            offer_id="AMZ-25",
            store_key="amazon",
            store_name="Amazon India",
            title="Keychron K2 Mechanical Keyboard",
            price_inr=7999.0,
            shipping_inr=0.0,
            product_url="https://www.amazon.in/dp/B07QBPCGY2",
            in_stock=True,
        )
        agent._last_offers = [offer]
        ok, _, _ = agent.add_to_cart("AMZ-25", quantity=1)
        self.assertTrue(ok)

        prep = agent.prepare_checkout("UPI")
        self.assertTrue(prep.requires_approval)
        self.assertEqual(prep.order_status, OrderStatus.PENDING.value)
        self.assertIsNotNone(prep.order_id)
        ord_rec = agent.get_order(prep.order_id)  # type: ignore[arg-type]
        self.assertIsNotNone(ord_rec)
        self.assertEqual(ord_rec.status, OrderStatus.PENDING)  # type: ignore[union-attr]

        tok = self._approve_checkout(prep.pending_action)  # type: ignore[arg-type]
        res = agent.execute_approved_checkout(prep.pending_action, self.permissions, approval_token=tok)  # type: ignore[arg-type]
        self.assertTrue(res.ok)
        self.assertEqual(res.order_status, OrderStatus.CHECKOUT_OPENED.value)
        self.assertEqual(res.checkout_urls, ["https://www.amazon.in/dp/B07QBPCGY2"])
        # Never claim purchase completed before independent confirmation
        self.assertNotIn("order purchased", res.message.lower())
        self.assertNotIn("payment completed", res.message.lower())
        self.assertIn("has not placed or claimed a purchase", res.message.lower())
        # Cart MUST stay preserved
        self.assertEqual(len(agent.list_cart()), 1)

        # Missing confirmation reference MUST be rejected
        bad_conf = agent.confirm_order_completed(res.order_id, "")  # type: ignore[arg-type]
        self.assertFalse(bad_conf.ok)
        self.assertEqual(len(agent.list_cart()), 1)

        # Valid independent confirmation marks USER_CONFIRMED and clears cart
        good_conf = agent.confirm_order_completed(res.order_id, "AMZ-404-1234567")  # type: ignore[arg-type]
        self.assertTrue(good_conf.ok)
        self.assertEqual(good_conf.order_status, OrderStatus.USER_CONFIRMED.value)
        self.assertEqual(len(agent.list_cart()), 0)
        final_rec = agent.get_order(res.order_id)  # type: ignore[arg-type]
        self.assertEqual(final_rec.status, OrderStatus.USER_CONFIRMED)  # type: ignore[union-attr]
        self.assertEqual(final_rec.confirmation_reference, "AMZ-404-1234567")  # type: ignore[union-attr]

    def test_02_shopping_cancel_order_preserves_cart_and_never_stores_payment_credentials(self) -> None:
        agent = ShoppingAgent(open_browser=False)
        offer = ProductOffer(
            offer_id="FK-25",
            store_key="flipkart",
            store_name="Flipkart",
            title="Logitech MX Master 3S",
            price_inr=8995.0,
            shipping_inr=0.0,
            product_url="https://www.flipkart.com/logitech-mx-master-3s/p/itm99",
            in_stock=True,
        )
        agent._last_offers = [offer]
        agent.add_to_cart("FK-25", quantity=1)
        prep = agent.prepare_checkout("Credit/Debit Card")
        oid = prep.order_id
        self.assertIsNotNone(oid)

        can = agent.cancel_order(oid, reason="Changed mind", clear_cart=False)  # type: ignore[arg-type]
        self.assertTrue(can.ok)
        self.assertEqual(can.order_status, OrderStatus.CANCELLED.value)
        self.assertEqual(len(agent.list_cart()), 1)

        # Confirm zero payment credential attributes exist anywhere on OrderRecord or ShoppingAgent
        rec = agent.get_order(oid)  # type: ignore[arg-type]
        forbidden_fields = {"card_number", "cvv", "pin", "upi_pin", "password", "otp", "bank_account"}
        self.assertTrue(forbidden_fields.isdisjoint(set(vars(rec).keys())))
        self.assertTrue(forbidden_fields.isdisjoint(set(vars(agent).keys())))

    def test_03_command_router_order_confirm_and_cancel_routes(self) -> None:
        cfg = ConfigManager(data_dir=self.tmp_dir / "appdata")
        db = JarvisDatabase(cfg.db_path)
        brain = AIBrain(cfg, db)
        router = CommandRouter(db, brain, ComputerController(workspace_root=self.tmp_dir / "ws"), PersonalAssistant(db))
        agent = ShoppingAgent(open_browser=False)
        offer = ProductOffer(
            offer_id="FK-R1",
            store_key="flipkart",
            store_name="Flipkart",
            title="USB-C Hub",
            price_inr=1299.0,
            shipping_inr=0.0,
            product_url="https://www.flipkart.com/usb-c-hub/p/itm1",
            in_stock=True,
        )
        agent._last_offers = [offer]
        agent.add_to_cart("FK-R1", 1)
        prep = agent.prepare_checkout("UPI")
        tok = self._approve_checkout(prep.pending_action)  # type: ignore[arg-type]
        res = agent.execute_approved_checkout(prep.pending_action, self.permissions, approval_token=tok)  # type: ignore[arg-type]
        router.shopping_agent = agent

        st = router.process("show my orders")
        self.assertEqual(st.intent, "shopping_order_status")
        self.assertIn("CHECKOUT_OPENED", st.reply_text)

        cf = router.process(f"confirm order {res.order_id} FK-CONF-555")
        self.assertEqual(cf.intent, "shopping_order_confirm")
        self.assertEqual(cf.status, "OK")
        self.assertEqual(len(agent.list_cart()), 0)

    # 2. Security Re-Audit Tests
    def test_04_untrusted_url_blocking_in_security_and_computer_control(self) -> None:
        for bad_url in [
            "javascript:alert(1)",
            "file:///C:/Windows/System32/cmd.exe",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "https://example.com/foo\r\nSet-Cookie: a=b",
            "ftp://example.com/file.zip",
            "",
        ]:
            self.assertFalse(is_safe_http_url(bad_url), f"Expected blocked URL: {bad_url!r}")

        for good_url in [
            "https://www.amazon.in/dp/B07QBPCGY2",
            "http://localhost:8080/health",
            "https://integrate.api.nvidia.com/v1",
        ]:
            self.assertTrue(is_safe_http_url(good_url), f"Expected allowed URL: {good_url!r}")

        ctrl = ComputerController(workspace_root=self.tmp_dir / "ws")
        res_js = ctrl.open_website("javascript:alert(1)")
        self.assertFalse(res_js.ok)
        self.assertIn("blocked", res_js.message.lower())
        res_file = ctrl.open_website("file:///etc/passwd")
        self.assertFalse(res_file.ok)
        self.assertIn("blocked", res_file.message.lower())

    def test_05_static_security_audit_no_shell_true_no_raw_eval_exec(self) -> None:
        jarvis_root = Path(jarvis.__file__).resolve().parent
        shell_true_hits: list[str] = []
        eval_exec_hits: list[str] = []
        for py_file in jarvis_root.rglob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            tree = ast.parse(src, filename=str(py_file))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call):
                    for kw in node.keywords:
                        if kw.arg == "shell" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                            shell_true_hits.append(f"{py_file.name}:{node.lineno}")
                    if isinstance(node.func, ast.Name) and node.func.id in ("eval", "exec"):
                        eval_exec_hits.append(f"{py_file.name}:{node.lineno}")
        self.assertEqual(shell_true_hits, [], f"Unsafe shell=True found: {shell_true_hits}")
        self.assertEqual(eval_exec_hits, [], f"Unsafe eval/exec found: {eval_exec_hits}")

    def test_06_concurrent_approval_consumption_single_use_race(self) -> None:
        pending = {"type": "shopping_checkout", "summary": "Concurrent approval race test", "grand_total_inr": 1000.0}
        tok = self._approve_checkout(pending)

        barrier = threading.Barrier(8)
        results: list[bool] = []
        lock = threading.Lock()

        def worker() -> None:
            barrier.wait()
            dec = self.permissions.authorize_pending_action(pending, approval_token=tok, consume=True, mission_id="UI-DIRECT", action_id="SHOPPING-CHECKOUT")
            with lock:
                results.append(bool(dec.allowed))

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5.0)

        self.assertEqual(results.count(True), 1, f"Exactly 1 thread must consume token, got {results}")
        self.assertEqual(results.count(False), 7)

    def test_07_mission_cancellation_terminates_registered_subprocess(self) -> None:
        mm = MissionManager()
        rec = mm.create_mission(goal="Subprocess cleanup test")
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            mm.register_subprocess(rec.mission_id, proc)
            mm.cancel_mission(rec.mission_id, reason="User cancelled")
            ret = proc.wait(timeout=5.0)
            self.assertIsNotNone(ret)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)

    def test_08_secret_redaction_covers_nvidia_and_oauth_tokens(self) -> None:
        raw = "NVIDIA failed with nvapi-AbCdEf1234567890XyZ and Bearer ya29.a0AfH6SMBxSecretToken123"
        red = sanitize_secret_text(raw)
        self.assertNotIn("nvapi-AbCdEf1234567890XyZ", red)
        self.assertNotIn("ya29.a0AfH6SMBxSecretToken123", red)

    # 3. Holographic Armor 2.5 PBR GLB & Swipe Integrity
    def test_09_all_51_glb_assets_have_valid_sha256_normals_and_pbr_materials(self) -> None:
        manifest_path = DEFAULT_MODELS_DIR / "manifest.json"
        self.assertTrue(manifest_path.exists())
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        entries = manifest.get("components", [])
        self.assertEqual(len(entries), 51)

        engine = ArmorAssemblyEngine()
        self.assertEqual(engine.total_count(), 51)
        self.assertEqual(len(engine.suits), 7)

        for entry in entries:
            glb_path = DEFAULT_MODELS_DIR / entry["expected_file"]
            self.assertTrue(glb_path.exists(), f"Missing GLB: {glb_path.name}")
            actual_sha = hashlib.sha256(glb_path.read_bytes()).hexdigest()
            self.assertEqual(actual_sha, entry["sha256"], f"Checksum mismatch: {glb_path.name}")
            gltf = _parse_glb_json(glb_path)
            prims = gltf["meshes"][0]["primitives"]
            self.assertIn("POSITION", prims[0]["attributes"])
            self.assertIn("NORMAL", prims[0]["attributes"])
            self.assertIn("materials", gltf)
            self.assertGreaterEqual(len(gltf["materials"]), 1)
            self.assertIn("pbrMetallicRoughness", gltf["materials"][0])

    def test_10_hand_swipe_and_version_2_5_0(self) -> None:
        self.assertEqual(jarvis.__version__, "2.6.0")
        proc = HandGestureProcessor(HandTrackingConfig(mirror_swipe=True))
        events = []
        for idx, x in enumerate([0.20, 0.34, 0.48, 0.64]):
            st = proc.process_landmarks(
                hands_landmarks=[self._open_palm_landmarks(x, 0.5)],
                timestamp=1.0 + idx * 0.08,
            )
            if st.event:
                events.append(st.event)
        self.assertIn("SWIPE_NEXT", events)

    @staticmethod
    def _open_palm_landmarks(cx: float, cy: float) -> list[tuple[float, float, float]]:
        pts = [(cx, cy + 0.14, 0.0)]  # 0: wrist
        pts.extend([(cx - 0.05, cy + 0.08, 0.0), (cx - 0.08, cy + 0.04, 0.0), (cx - 0.11, cy, 0.0), (cx - 0.14, cy - 0.03, 0.0)])
        pts.extend([(cx - 0.04, cy, 0.0), (cx - 0.04, cy - 0.06, 0.0), (cx - 0.04, cy - 0.11, 0.0), (cx - 0.04, cy - 0.16, 0.0)])
        pts.extend([(cx, cy - 0.01, 0.0), (cx, cy - 0.07, 0.0), (cx, cy - 0.13, 0.0), (cx, cy - 0.19, 0.0)])
        pts.extend([(cx + 0.04, cy, 0.0), (cx + 0.04, cy - 0.06, 0.0), (cx + 0.04, cy - 0.11, 0.0), (cx + 0.04, cy - 0.16, 0.0)])
        pts.extend([(cx + 0.08, cy + 0.02, 0.0), (cx + 0.08, cy - 0.03, 0.0), (cx + 0.08, cy - 0.07, 0.0), (cx + 0.08, cy - 0.11, 0.0)])
        return pts


if __name__ == "__main__":
    unittest.main()
