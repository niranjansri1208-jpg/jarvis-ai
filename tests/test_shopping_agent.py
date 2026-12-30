"""Automated tests for J.A.R.V.I.S. 2.4 ShoppingAgent (Discovery, Price Comparison, Cart Verification & User-Approved Checkout)."""

from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from jarvis.config import ConfigManager
from jarvis.core.ai_brain import AIBrain
from jarvis.core.command_router import CommandRouter
from jarvis.core.computer_control import ComputerController
from jarvis.core.permission_manager import PermissionManager
from jarvis.core.personal_assistant import PersonalAssistant
from jarvis.core.shopping_agent import (
    ProductOffer,
    ShoppingAgent,
    _extract_jsonld_offers,
    is_trusted_store_url,
    parse_inr_price,
)
from jarvis.database import JarvisDatabase


class TestShoppingAgent(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.agent = ShoppingAgent(open_browser=False)
        self.permissions = PermissionManager()
        self.ui_auth = self.permissions.create_trusted_ui_authority()

        self.agent.register_provider(
            "amazon",
            lambda _q: [
                ProductOffer(
                    offer_id="AMZ-1",
                    store_key="amazon",
                    store_name="Amazon India",
                    title="Sony WH-CH520 Wireless Headphones",
                    price_inr=4490.0,
                    shipping_inr=0.0,
                    rating=4.5,
                    in_stock=True,
                    product_url="https://www.amazon.in/dp/B0BS1RT9S2",
                ),
                ProductOffer(
                    offer_id="AMZ-OOS",
                    store_key="amazon",
                    store_name="Amazon India",
                    title="Sony WH-CH520 Out of Stock",
                    price_inr=3999.0,
                    shipping_inr=0.0,
                    rating=4.5,
                    in_stock=False,
                    product_url="https://www.amazon.in/dp/B000000000",
                ),
            ],
        )
        self.agent.register_provider(
            "flipkart",
            lambda _q: [
                ProductOffer(
                    offer_id="FK-1",
                    store_key="flipkart",
                    store_name="Flipkart",
                    title="Sony WH-CH520 Wireless Headphones",
                    price_inr=4199.0,
                    shipping_inr=40.0,
                    rating=4.4,
                    in_stock=True,
                    product_url="https://www.flipkart.com/sony-wh-ch520/p/itm123",
                ),
                ProductOffer(
                    offer_id="FK-PHISH",
                    store_key="flipkart",
                    store_name="Flipkart",
                    title="Phishing Redirect Item",
                    price_inr=999.0,
                    shipping_inr=0.0,
                    rating=5.0,
                    in_stock=True,
                    product_url="https://evil-shop.example.com/checkout",
                ),
            ],
        )
        self.agent.register_provider("meesho", lambda _q: [])
        self.agent.register_provider("myntra", lambda _q: [])

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _approve_pending(self, pending: dict) -> str:
        atype, bound_args = self.permissions.map_pending_action(pending)
        ch = self.permissions.create_approval_challenge("UI-DIRECT", "SHOPPING-CHECKOUT", atype, bound_args)
        dt = self.ui_auth.begin_ui_dialog_session(ch)
        proof = self.ui_auth.create_interaction_proof(dt, ch)
        receipt = self.ui_auth.attest_from_ui_interaction(ch, proof)
        return self.permissions.grant_authenticated_approval(receipt)

    def test_01_product_discovery_jsonld_and_url_security(self) -> None:
        self.assertEqual(parse_inr_price("₹1,499.50"), 1499.50)
        self.assertTrue(is_trusted_store_url("https://www.amazon.in/dp/B0BS1RT9S2", "amazon"))
        self.assertFalse(is_trusted_store_url("http://www.amazon.in/dp/B0BS1RT9S2", "amazon"))
        self.assertFalse(is_trusted_store_url("https://evil.example.com/amazon.in", "amazon"))

        sample_html = (
            '<html><script type="application/ld+json">'
            '{"@type":"Product","name":"Boat Airdopes 141","offers":{"price":"1299","availability":"InStock","url":"https://www.amazon.in/dp/B09N3ZNHTY"}}'
            "</script></html>"
        )
        parsed = _extract_jsonld_offers(sample_html, "amazon", "Amazon India", "https://www.amazon.in/s?k=boat")
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].price_inr, 1299.0)

    def test_02_price_comparison_ranking_budget_and_untrusted_rejection(self) -> None:
        rep = self.agent.discover_products("Sony WH-CH520", max_budget_inr=4600.0)
        self.assertEqual(len(rep.offers), 2)  # OOS and phishing URL filtered out
        self.assertEqual(rep.best_offer.offer_id, "FK-1")  # ₹4239 total < ₹4490
        self.assertAlmostEqual(rep.max_savings_inr, 251.0)
        self.assertIn("Best deal: Flipkart", rep.summary)

        # Tight budget cap filters out expensive Amazon offer
        rep_budget = self.agent.discover_products("Sony WH-CH520", max_budget_inr=4300.0)
        self.assertEqual(len(rep_budget.offers), 1)
        self.assertEqual(rep_budget.offers[0].offer_id, "FK-1")

    def test_03_cart_verification_detects_empty_stale_budget_and_price_drift(self) -> None:
        # Empty cart fails verification
        v_empty = self.agent.verify_cart()
        self.assertFalse(v_empty.ok)

        self.agent.discover_products("Sony WH-CH520")
        ok_add, _, ci = self.agent.add_to_cart(1, quantity=2)
        self.assertTrue(ok_add)
        self.assertEqual(ci.quantity, 2)

        # Valid verification
        v_ok = self.agent.verify_cart(max_budget_inr=10000.0)
        self.assertTrue(v_ok.ok)
        self.assertAlmostEqual(v_ok.grand_total_inr, 4199.0 * 2 + 40.0)

        # Budget exceeded fails verification
        v_over = self.agent.verify_cart(max_budget_inr=5000.0)
        self.assertFalse(v_over.ok)
        self.assertTrue(any("exceeds budget" in i.lower() for i in v_over.issues))

        # Live price drift fails verification and updates offer price
        v_drift = self.agent.verify_cart(live_price_checker=lambda _o: (4599.0, True))
        self.assertFalse(v_drift.ok)
        self.assertTrue(any("price changed" in i.lower() for i in v_drift.issues))

        # Stale quote fails verification
        ci.offer.fetched_at_monotonic = time.monotonic() - 1200.0
        v_stale = self.agent.verify_cart(max_price_age_sec=900.0)
        self.assertFalse(v_stale.ok)
        self.assertTrue(any("stale" in i.lower() for i in v_stale.issues))

    def test_04_user_approved_checkout_fail_closed_and_tamper_detection(self) -> None:
        self.agent.discover_products("Sony WH-CH520")
        self.agent.add_to_cart(1, quantity=1)

        # Prepare checkout requires explicit approval
        prep = self.agent.prepare_checkout("UPI")
        self.assertFalse(prep.ok)
        self.assertTrue(prep.requires_approval)
        self.assertIsNotNone(prep.pending_action)

        # Missing or forged token MUST fail closed
        res_no_tok = self.agent.execute_approved_checkout(prep.pending_action, self.permissions, approval_token=None)
        self.assertFalse(res_no_tok.ok)
        res_forged = self.agent.execute_approved_checkout(prep.pending_action, self.permissions, approval_token="APR-FAKE")
        self.assertFalse(res_forged.ok)

        # Tampering with cart after approval request MUST fail closed (fingerprint mismatch)
        tok = self._approve_pending(prep.pending_action)
        self.agent.add_to_cart(2, quantity=1)  # Sneak an extra item in!
        res_tamper = self.agent.execute_approved_checkout(prep.pending_action, self.permissions, approval_token=tok)
        self.assertFalse(res_tamper.ok)
        self.assertIn("changed after approval", res_tamper.message.lower())

        # Fresh checkout with valid UI-attested approval opens checkout, preserves cart, tracks CHECKOUT_OPENED, and never claims purchase until USER_CONFIRMED
        self.agent.clear_cart()
        self.agent.add_to_cart(1, quantity=1)
        prep2 = self.agent.prepare_checkout("COD")
        tok2 = self._approve_pending(prep2.pending_action)
        res_ok = self.agent.execute_approved_checkout(prep2.pending_action, self.permissions, approval_token=tok2)
        self.assertTrue(res_ok.ok)
        self.assertEqual(res_ok.checkout_urls, ["https://www.flipkart.com/sony-wh-ch520/p/itm123"])
        self.assertEqual(res_ok.order_status, "CHECKOUT_OPENED")
        self.assertIsNotNone(res_ok.order_id)
        # Cart MUST remain preserved until explicit order confirmation or cancellation
        self.assertEqual(len(self.agent.list_cart()), 1)
        # Replay of consumed token MUST fail closed
        res_replay = self.agent.execute_approved_checkout(prep2.pending_action, self.permissions, approval_token=tok2)
        self.assertFalse(res_replay.ok)
        # Independent confirmation transitions to USER_CONFIRMED and clears cart
        res_conf = self.agent.confirm_order_completed(res_ok.order_id, "FK-ORD-998877")
        self.assertTrue(res_conf.ok)
        self.assertEqual(res_conf.order_status, "USER_CONFIRMED")
        self.assertEqual(len(self.agent.list_cart()), 0)

    def test_05_command_router_end_to_end_shopping_workflow(self) -> None:
        cfg = ConfigManager(data_dir=self.tmp_dir / "appdata")
        db = JarvisDatabase(cfg.db_path)
        brain = AIBrain(cfg, db)
        router = CommandRouter(db, brain, ComputerController(workspace_root=self.tmp_dir / "ws"), PersonalAssistant(db))
        router.shopping_agent = self.agent

        r1 = router.process("compare prices for Sony WH-CH520 under 4600")
        self.assertEqual(r1.intent, "shopping_compare")
        self.assertEqual(r1.status, "OK")
        self.assertIn("Flipkart", r1.reply_text)

        r2 = router.process("add offer 1 to cart")
        self.assertEqual(r2.intent, "shopping_add_cart")
        self.assertEqual(r2.status, "OK")

        r3 = router.process("verify my cart")
        self.assertEqual(r3.intent, "shopping_verify_cart")
        self.assertEqual(r3.status, "OK")

        r4 = router.process("checkout cart with upi")
        self.assertEqual(r4.intent, "shopping_checkout")
        self.assertTrue(r4.requires_confirmation)
        self.assertEqual(r4.pending_action["type"], "shopping_checkout")


if __name__ == "__main__":
    unittest.main()
