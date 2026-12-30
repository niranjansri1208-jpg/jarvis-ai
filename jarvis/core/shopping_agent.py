"""J.A.R.V.I.S. 2.4 — Full Shopping Agent with Product Discovery, Price Comparison, Cart Verification & User-Approved Checkout.

Security & Reliability Invariants:
1. Never fabricates live product prices when a store is unreachable or blocks scraping.
2. Validates every product/checkout URL against an explicit HTTPS trusted-store domain allowlist.
3. Independently verifies cart integrity (stock, quantities, URLs, quote freshness, budget cap,
   and optional live price-drift re-check) immediately before checkout.
4. Checkout is strictly HIGH-risk and fail-closed: requires an explicit cryptographic single-use
   `PermissionManager` approval token bound to the exact cart items, total, and payment method.
5. Never collects, logs, or stores credit card numbers, CVV, UPI PINs, or payment passwords;
   redirects to the verified official store page only after user approval.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import uuid
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Optional

import requests

from jarvis.core.media_shopping import PAYMENT_METHODS, SHOPPING_STORES

logger = logging.getLogger("jarvis.shopping")

TRUSTED_STORE_DOMAINS: dict[str, tuple[str, ...]] = {
    "amazon": ("amazon.in", "www.amazon.in", "amazon.com", "www.amazon.com"),
    "flipkart": ("flipkart.com", "www.flipkart.com"),
    "meesho": ("meesho.com", "www.meesho.com"),
    "myntra": ("myntra.com", "www.myntra.com"),
}


@dataclass
class ProductOffer:
    offer_id: str
    store_key: str
    store_name: str
    title: str
    price_inr: float
    shipping_inr: float = 0.0
    rating: float = 0.0
    review_count: int = 0
    in_stock: bool = True
    product_url: str = ""
    fetched_at_monotonic: float = field(default_factory=time.monotonic)
    source: str = "live"

    @property
    def total_price_inr(self) -> float:
        return round(float(self.price_inr) + float(self.shipping_inr), 2)


@dataclass(frozen=True)
class PriceComparisonReport:
    query: str
    max_budget_inr: Optional[float]
    offers: list[ProductOffer]
    best_offer: Optional[ProductOffer]
    max_savings_inr: float
    filtered_out_count: int
    store_warnings: list[str]
    summary: str


@dataclass
class CartItem:
    item_id: str
    offer: ProductOffer
    quantity: int = 1
    added_price_inr: float = 0.0

    def __post_init__(self) -> None:
        if self.added_price_inr <= 0.0:
            self.added_price_inr = float(self.offer.price_inr)

    @property
    def line_subtotal_inr(self) -> float:
        return round(float(self.offer.price_inr) * int(self.quantity), 2)

    @property
    def line_shipping_inr(self) -> float:
        return round(float(self.offer.shipping_inr), 2)

    @property
    def line_total_inr(self) -> float:
        return round(self.line_subtotal_inr + self.line_shipping_inr, 2)


@dataclass(frozen=True)
class CartVerificationResult:
    ok: bool
    issues: list[str]
    item_count: int
    subtotal_inr: float
    shipping_inr: float
    grand_total_inr: float
    cart_fingerprint: str
    verified_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))




class OrderStatus(str, Enum):
    PENDING = "PENDING"
    CHECKOUT_OPENED = "CHECKOUT_OPENED"
    USER_CONFIRMED = "USER_CONFIRMED"
    CANCELLED = "CANCELLED"


@dataclass
class OrderRecord:
    order_id: str
    status: OrderStatus
    items: list[dict[str, Any]]
    payment_method: str
    grand_total_inr: float
    checkout_urls: list[str]
    cart_fingerprint: str
    snapshot_id: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    updated_at: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    confirmation_reference: str = ""
    note: str = ""


@dataclass(frozen=True)
class CheckoutResult:
    ok: bool
    message: str
    requires_approval: bool = False
    payment_method: str = ""
    grand_total_inr: float = 0.0
    checkout_urls: list[str] = field(default_factory=list)
    pending_action: Optional[dict[str, Any]] = None
    verification: Optional[CartVerificationResult] = None
    order_id: str = ""
    order_status: str = ""


def is_trusted_store_url(url: str, store_key: Optional[str] = None) -> bool:
    """Ensure every product/checkout URL uses HTTPS and belongs to an allowlisted store domain."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urllib.parse.urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    if store_key and store_key in TRUSTED_STORE_DOMAINS:
        allowed = TRUSTED_STORE_DOMAINS[store_key]
        return any(host == d or host.endswith("." + d) for d in allowed)
    all_domains = [d for doms in TRUSTED_STORE_DOMAINS.values() for d in doms]
    return any(host == d or host.endswith("." + d) for d in all_domains)


def parse_inr_price(raw_text: str) -> Optional[float]:
    """Parse an Indian Rupee price string (e.g. '₹1,499.00', 'Rs. 24,999') into a float."""
    m = re.search(r"(?:₹|rs\.?|inr)\s*([0-9][0-9,]*(?:\.[0-9]{1,2})?)", str(raw_text or ""), re.IGNORECASE)
    if not m:
        return None
    try:
        val = float(m.group(1).replace(",", ""))
        return round(val, 2) if val > 0 else None
    except ValueError:
        return None


def _extract_jsonld_offers(html_text: str, store_key: str, store_name: str, fallback_url: str) -> list[ProductOffer]:
    """Extract structured Schema.org Product JSON-LD offers from a store page without fabricating prices."""
    offers: list[ProductOffer] = []
    scripts = re.findall(
        r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>([\s\S]*?)</script>',
        html_text,
        re.IGNORECASE,
    )
    for idx, blob in enumerate(scripts[:10], start=1):
        try:
            data = json.loads(blob.strip())
        except Exception:
            continue
        nodes = data if isinstance(data, list) else [data]
        for node in nodes:
            if not isinstance(node, dict):
                continue
            if str(node.get("@type", "")).lower() == "product":
                title = str(node.get("name", "")).strip()
                off = node.get("offers")
                if isinstance(off, list) and off:
                    off = off[0]
                if not isinstance(off, dict):
                    continue
                try:
                    price = float(str(off.get("price", "")).replace(",", ""))
                except ValueError:
                    continue
                if price <= 0 or not title:
                    continue
                url = str(off.get("url") or node.get("url") or fallback_url).strip()
                if not is_trusted_store_url(url, store_key):
                    url = fallback_url
                avail = str(off.get("availability", "InStock")).lower()
                in_stock = "outofstock" not in avail
                agg = node.get("aggregateRating") if isinstance(node.get("aggregateRating"), dict) else {}
                try:
                    rating = float(agg.get("ratingValue", 0.0) or 0.0)
                except ValueError:
                    rating = 0.0
                offers.append(
                    ProductOffer(
                        offer_id=f"{store_key.upper()}-{idx}",
                        store_key=store_key,
                        store_name=store_name,
                        title=title[:120],
                        price_inr=round(price, 2),
                        shipping_inr=0.0,
                        rating=round(rating, 2),
                        in_stock=in_stock,
                        product_url=url,
                        source="live_jsonld",
                    )
                )
    return offers


class ShoppingAgent:
    """Full shopping agent: multi-store discovery, price comparison, cart verification, and permission-gated checkout."""

    def __init__(
        self,
        open_browser: bool = True,
        request_timeout: float = 6.0,
    ) -> None:
        self.open_browser = open_browser
        self.request_timeout = request_timeout
        self._lock = threading.RLock()
        self._providers: dict[str, Callable[[str], list[ProductOffer]]] = {}
        self._last_offers: list[ProductOffer] = []
        self._cart: dict[str, CartItem] = {}
        self._cart_seq: int = 0
        self._order_seq: int = 0
        self._orders: dict[str, OrderRecord] = {}
        self._last_query: str = ""

    def register_provider(self, store_key: str, fetcher: Callable[[str], list[ProductOffer]]) -> None:
        """Register a custom/live store product discovery adapter for a store key."""
        with self._lock:
            self._providers[store_key.strip().lower()] = fetcher

    @staticmethod
    def resolve_payment_method(text: str) -> Optional[str]:
        low = (text or "").lower().strip()
        for alias in sorted(PAYMENT_METHODS.keys(), key=len, reverse=True):
            if re.search(rf"\b{re.escape(alias)}\b", low):
                return PAYMENT_METHODS[alias]
        return None

    # ── 1. Product Discovery ──────────────────────────────────────────────

    def _fetch_store_live(self, store_key: str, query: str) -> tuple[list[ProductOffer], str]:
        store = SHOPPING_STORES.get(store_key)
        if store is None:
            return [], f"Unsupported store '{store_key}'."
        slug = re.sub(r"[^a-zA-Z0-9]+", "-", query.lower()).strip("-") or "products"
        search_url = store["search_url"].format(query=urllib.parse.quote_plus(query), slug=slug)

        with self._lock:
            provider = self._providers.get(store_key)
        if provider is not None:
            try:
                return list(provider(query)), ""
            except Exception as exc:
                return [], f"{store['name']} discovery failed: {exc}"

        try:
            resp = requests.get(
                search_url,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JARVIS-ShoppingAgent/2.4"},
                timeout=self.request_timeout,
            )
            if not resp.ok:
                return [], f"{store['name']} returned HTTP {resp.status_code} (search URL: {search_url})"
            found = _extract_jsonld_offers(resp.text, store_key, store["name"], search_url)
            if not found:
                return [], f"{store['name']} did not expose structured product prices in HTML (search URL: {search_url})"
            return found, ""
        except Exception as exc:
            return [], f"{store['name']} unreachable ({exc}; search URL: {search_url})"

    def discover_products(
        self,
        query: str,
        stores: Optional[list[str]] = None,
        max_budget_inr: Optional[float] = None,
    ) -> PriceComparisonReport:
        """Discover products across stores, filter by budget & stock, and compare total landed prices."""
        clean_q = (query or "").strip(" .?!")
        if not clean_q:
            return PriceComparisonReport(
                query="",
                max_budget_inr=max_budget_inr,
                offers=[],
                best_offer=None,
                max_savings_inr=0.0,
                filtered_out_count=0,
                store_warnings=["Empty product query."],
                summary="Please tell me what product you want to search for, sir.",
            )

        target_stores = [s.strip().lower() for s in (stores or list(SHOPPING_STORES.keys())) if s.strip().lower() in SHOPPING_STORES]
        raw_offers: list[ProductOffer] = []
        warnings: list[str] = []
        for sk in target_stores:
            found, warn = self._fetch_store_live(sk, clean_q)
            raw_offers.extend(found)
            if warn:
                warnings.append(warn)

        report = self.compare_prices(
            query=clean_q,
            offers=raw_offers,
            max_budget_inr=max_budget_inr,
            in_stock_only=True,
            store_warnings=warnings,
        )
        with self._lock:
            self._last_query = clean_q
            self._last_offers = list(report.offers)
        return report

    # ── 2. Price Comparison ───────────────────────────────────────────────

    def compare_prices(
        self,
        query: str,
        offers: list[ProductOffer],
        max_budget_inr: Optional[float] = None,
        in_stock_only: bool = True,
        store_warnings: Optional[list[str]] = None,
    ) -> PriceComparisonReport:
        """Rank valid offers by lowest total landed cost (price + shipping), then highest rating."""
        warnings = list(store_warnings or [])
        qualifying: list[ProductOffer] = []
        filtered_out = 0

        for off in offers:
            if off.price_inr <= 0 or off.shipping_inr < 0:
                filtered_out += 1
                continue
            if in_stock_only and not off.in_stock:
                filtered_out += 1
                continue
            if not is_trusted_store_url(off.product_url, off.store_key):
                filtered_out += 1
                warnings.append(f"Rejected untrusted URL for offer '{off.offer_id}'.")
                continue
            if max_budget_inr is not None and off.total_price_inr > float(max_budget_inr):
                filtered_out += 1
                continue
            qualifying.append(off)

        qualifying.sort(key=lambda o: (o.total_price_inr, -o.rating, o.store_name))
        best = qualifying[0] if qualifying else None
        max_savings = round(qualifying[-1].total_price_inr - qualifying[0].total_price_inr, 2) if len(qualifying) >= 2 else 0.0

        if not qualifying:
            warn_note = f" ({'; '.join(warnings[:2])})" if warnings else ""
            summary = f"No qualifying in-stock offers found for '{query}'{f' under ₹{max_budget_inr:.0f}' if max_budget_inr else ''}{warn_note}."
        else:
            lines = [f"Price comparison for '{query}' ({len(qualifying)} offer(s)):"]
            for idx, o in enumerate(qualifying[:5], start=1):
                ship_txt = "Free shipping" if o.shipping_inr == 0 else f"+₹{o.shipping_inr:.0f} shipping"
                lines.append(
                    f"{idx}. [{o.offer_id}] {o.store_name}: {o.title} — ₹{o.total_price_inr:,.2f} ({ship_txt}, ★{o.rating:.1f})"
                )
            if best:
                save_txt = f" (saves ₹{max_savings:,.2f} vs highest)" if max_savings > 0 else ""
                lines.append(f"Best deal: {best.store_name} at ₹{best.total_price_inr:,.2f}{save_txt}.")
            summary = "\n".join(lines)

        return PriceComparisonReport(
            query=query,
            max_budget_inr=max_budget_inr,
            offers=qualifying,
            best_offer=best,
            max_savings_inr=max_savings,
            filtered_out_count=filtered_out,
            store_warnings=warnings,
            summary=summary,
        )

    @property
    def last_offers(self) -> list[ProductOffer]:
        with self._lock:
            return list(self._last_offers)

    # ── 3. Cart Management & Independent Cart Verification ────────────────

    def add_to_cart(self, offer_or_id: ProductOffer | str | int, quantity: int = 1) -> tuple[bool, str, Optional[CartItem]]:
        qty = int(quantity)
        if qty <= 0 or qty > 20:
            return False, "Quantity must be between 1 and 20.", None

        with self._lock:
            offer: Optional[ProductOffer] = None
            if isinstance(offer_or_id, ProductOffer):
                offer = offer_or_id
            elif isinstance(offer_or_id, int):
                idx = offer_or_id - 1
                if 0 <= idx < len(self._last_offers):
                    offer = self._last_offers[idx]
            else:
                key = str(offer_or_id).strip().lower()
                if key.isdigit():
                    idx = int(key) - 1
                    if 0 <= idx < len(self._last_offers):
                        offer = self._last_offers[idx]
                else:
                    for o in self._last_offers:
                        if o.offer_id.lower() == key or key in o.title.lower():
                            offer = o
                            break

            if offer is None:
                return False, f"Could not find offer '{offer_or_id}'. Search or compare prices first, sir.", None
            if not offer.in_stock:
                return False, f"Cannot add '{offer.title}' — item is currently out of stock.", None
            if not is_trusted_store_url(offer.product_url, offer.store_key):
                return False, f"Blocked untrusted product URL for '{offer.title}'.", None

            # Merge if same offer_id already in cart
            for existing in self._cart.values():
                if existing.offer.offer_id == offer.offer_id:
                    new_qty = existing.quantity + qty
                    if new_qty > 20:
                        return False, "Maximum quantity per item is 20.", None
                    existing.quantity = new_qty
                    return True, f"Updated '{offer.title}' quantity to {existing.quantity} (₹{existing.line_total_inr:,.2f}).", existing

            self._cart_seq += 1
            item_id = f"CART-{self._cart_seq}"
            ci = CartItem(item_id=item_id, offer=offer, quantity=qty, added_price_inr=offer.price_inr)
            self._cart[item_id] = ci
            return True, f"Added {qty}x '{offer.title}' ({offer.store_name}) to cart at ₹{ci.line_total_inr:,.2f}.", ci

    def remove_from_cart(self, item_id: str) -> bool:
        with self._lock:
            return self._cart.pop(item_id, None) is not None

    def clear_cart(self) -> None:
        with self._lock:
            self._cart.clear()

    def list_cart(self) -> list[CartItem]:
        with self._lock:
            return list(self._cart.values())

    def _compute_cart_fingerprint_locked(self) -> str:
        payload = [
            {
                "item_id": ci.item_id,
                "offer_id": ci.offer.offer_id,
                "store": ci.offer.store_key,
                "qty": ci.quantity,
                "unit_price": ci.offer.price_inr,
                "shipping": ci.offer.shipping_inr,
                "url": ci.offer.product_url,
            }
            for ci in sorted(self._cart.values(), key=lambda x: x.item_id)
        ]
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded.encode("utf-8") if isinstance(encoded, str) else encoded).hexdigest()[:24]

    def verify_cart(
        self,
        max_budget_inr: Optional[float] = None,
        max_price_age_sec: float = 900.0,
        live_price_checker: Optional[Callable[[ProductOffer], tuple[float, bool]]] = None,
    ) -> CartVerificationResult:
        """Independently verify cart items, stock, trusted URLs, freshness, live price drift, and budget cap."""
        with self._lock:
            items = list(self._cart.values())
            issues: list[str] = []
            if not items:
                return CartVerificationResult(
                    ok=False,
                    issues=["Cart is empty."],
                    item_count=0,
                    subtotal_inr=0.0,
                    shipping_inr=0.0,
                    grand_total_inr=0.0,
                    cart_fingerprint=self._compute_cart_fingerprint_locked(),
                )

            now = time.monotonic()
            subtotal = 0.0
            shipping = 0.0
            for ci in items:
                if ci.quantity <= 0 or ci.quantity > 20:
                    issues.append(f"Invalid quantity ({ci.quantity}) for '{ci.offer.title}'.")
                if not ci.offer.in_stock:
                    issues.append(f"Item '{ci.offer.title}' is out of stock.")
                if not is_trusted_store_url(ci.offer.product_url, ci.offer.store_key):
                    issues.append(f"Untrusted checkout URL for '{ci.offer.title}'.")
                if (now - ci.offer.fetched_at_monotonic) > max_price_age_sec:
                    issues.append(f"Price quote for '{ci.offer.title}' is stale (> {int(max_price_age_sec)}s old); refresh before checkout.")
                if live_price_checker is not None:
                    try:
                        live_price, live_stock = live_price_checker(ci.offer)
                        if not live_stock:
                            ci.offer.in_stock = False
                            issues.append(f"Live check: '{ci.offer.title}' just went out of stock.")
                        elif abs(float(live_price) - float(ci.added_price_inr)) > 0.01:
                            delta = round(float(live_price) - float(ci.added_price_inr), 2)
                            ci.offer.price_inr = round(float(live_price), 2)
                            issues.append(
                                f"Price changed for '{ci.offer.title}': was ₹{ci.added_price_inr:,.2f}, now ₹{live_price:,.2f} (delta {delta:+.2f})."
                            )
                    except Exception as exc:
                        issues.append(f"Live price verification failed for '{ci.offer.title}': {exc}")

                subtotal += ci.line_subtotal_inr
                shipping += ci.line_shipping_inr

            subtotal = round(subtotal, 2)
            shipping = round(shipping, 2)
            grand_total = round(subtotal + shipping, 2)
            if max_budget_inr is not None and grand_total > float(max_budget_inr):
                issues.append(f"Cart total ₹{grand_total:,.2f} exceeds budget limit of ₹{float(max_budget_inr):,.2f}.")

            return CartVerificationResult(
                ok=(len(issues) == 0),
                issues=issues,
                item_count=sum(ci.quantity for ci in items),
                subtotal_inr=subtotal,
                shipping_inr=shipping,
                grand_total_inr=grand_total,
                cart_fingerprint=self._compute_cart_fingerprint_locked(),
            )

    # ── 4. User-Approved Checkout (Fail-Closed via PermissionManager) ─────

    def prepare_checkout(
        self,
        payment_method_text: str,
        max_budget_inr: Optional[float] = None,
        live_price_checker: Optional[Callable[[ProductOffer], tuple[float, bool]]] = None,
    ) -> CheckoutResult:
        """Verify cart and build a HIGH-risk pending checkout approval payload (never auto-executes)."""
        method = self.resolve_payment_method(payment_method_text)
        if method is None:
            return CheckoutResult(
                ok=False,
                requires_approval=False,
                message="Choose a valid payment method first: UPI (GPay/PhonePe), Credit/Debit Card, Net Banking, or Cash on Delivery (COD).",
            )

        ver = self.verify_cart(max_budget_inr=max_budget_inr, live_price_checker=live_price_checker)
        if not ver.ok:
            return CheckoutResult(
                ok=False,
                requires_approval=False,
                payment_method=method,
                grand_total_inr=ver.grand_total_inr,
                verification=ver,
                message="Cart verification failed — checkout blocked:\n- " + "\n- ".join(ver.issues),
            )

        with self._lock:
            items = list(self._cart.values())
            urls = [ci.offer.product_url for ci in items]
            item_lines = [f"{ci.quantity}x {ci.offer.title} ({ci.offer.store_name}) = ₹{ci.line_total_inr:,.2f}" for ci in items]
            self._order_seq += 1
            order_id = f"ORD-{self._order_seq:04d}"
            snapshot_id = f"SNAP-{self._order_seq:04d}-{uuid.uuid4().hex[:8].upper()}"
            order_rec = OrderRecord(
                order_id=order_id,
                status=OrderStatus.PENDING,
                items=[
                    {
                        "item_id": ci.item_id,
                        "offer_id": ci.offer.offer_id,
                        "store": ci.offer.store_name,
                        "title": ci.offer.title,
                        "quantity": int(ci.quantity),
                        "line_total_inr": ci.line_total_inr,
                    }
                    for ci in items
                ],
                payment_method=method,
                grand_total_inr=ver.grand_total_inr,
                checkout_urls=urls,
                cart_fingerprint=ver.cart_fingerprint,
                snapshot_id=snapshot_id,
            )
            self._orders[order_id] = order_rec

        pending_action = {
            "type": "shopping_checkout",
            "order_id": order_id,
            "snapshot_id": snapshot_id,
            "cart_fingerprint": ver.cart_fingerprint,
            "item_count": ver.item_count,
            "grand_total_inr": ver.grand_total_inr,
            "payment_method": method,
            "checkout_urls": urls,
            "risk": "HIGH",
            "summary": (
                f"Approve Checkout ({method}) — Total: ₹{ver.grand_total_inr:,.2f} ({ver.item_count} item(s))\n"
                + "\n".join(item_lines)
                + "\n(Opens official store checkout page; J.A.R.V.I.S. never submits payment credentials.)"
            ),
        }
        return CheckoutResult(
            ok=False,
            requires_approval=True,
            payment_method=method,
            grand_total_inr=ver.grand_total_inr,
            checkout_urls=urls,
            pending_action=pending_action,
            verification=ver,
            order_id=order_id,
            order_status=OrderStatus.PENDING.value,
            message=(
                f"Order {order_id} [PENDING] verified ({ver.item_count} item(s), Total ₹{ver.grand_total_inr:,.2f}, Payment: {method}). "
                "Explicit user approval is required before opening checkout."
            ),
        )

    def execute_approved_checkout(
        self,
        pending_action: dict[str, Any],
        permission_manager: Any,
        approval_token: Optional[str],
        mission_id: str = "UI-DIRECT",
        action_id: str = "SHOPPING-CHECKOUT",
        max_budget_inr: Optional[float] = None,
        live_price_checker: Optional[Callable[[ProductOffer], tuple[float, bool]]] = None,
    ) -> CheckoutResult:
        """Re-verify cart, consume cryptographic single-use approval token, and open verified checkout URL(s)."""
        if permission_manager is None or not approval_token:
            return CheckoutResult(
                ok=False,
                requires_approval=True,
                message="Checkout denied: explicit cryptographic user approval token is required.",
            )

        # 1. Re-verify cart immediately before checkout (TOCTOU & price-drift defense)
        ver = self.verify_cart(max_budget_inr=max_budget_inr, live_price_checker=live_price_checker)
        if not ver.ok:
            return CheckoutResult(
                ok=False,
                requires_approval=False,
                verification=ver,
                message="Pre-checkout re-verification failed:\n- " + "\n- ".join(ver.issues),
            )
        if ver.cart_fingerprint != pending_action.get("cart_fingerprint"):
            return CheckoutResult(
                ok=False,
                requires_approval=True,
                verification=ver,
                message="Checkout denied: cart contents or prices changed after approval was requested.",
            )

        # 2. Validate & atomically consume cryptographic approval token bound to exact cart & total
        dec = permission_manager.authorize_pending_action(
            pending_action,
            approval_token=approval_token,
            mission_id=mission_id,
            action_id=action_id,
            consume=True,
        )
        if not dec.allowed:
            return CheckoutResult(
                ok=False,
                requires_approval=dec.requires_approval,
                verification=ver,
                message=f"Checkout authorization failed: {dec.reason}",
            )

        # 3. Validate URLs again and open official store checkout page(s) for user payment completion
        urls = [str(u) for u in (pending_action.get("checkout_urls") or []) if is_trusted_store_url(str(u))]
        if not urls:
            return CheckoutResult(ok=False, message="Checkout aborted: no trusted HTTPS store URLs found.")

        if self.open_browser:
            for url in urls:
                webbrowser.open(url)

        method = str(pending_action.get("payment_method", ""))
        total = float(ver.grand_total_inr)
        order_id = str(pending_action.get("order_id", "")).strip()
        with self._lock:
            rec = self._orders.get(order_id)
            if rec is not None:
                rec.status = OrderStatus.CHECKOUT_OPENED
                rec.updated_at = datetime.now().isoformat(timespec="seconds")
        # IMPORTANT: Preserve cart contents until the user explicitly confirms order completion or cancels.
        return CheckoutResult(
            ok=True,
            requires_approval=False,
            payment_method=method,
            grand_total_inr=total,
            checkout_urls=urls,
            verification=ver,
            order_id=order_id,
            order_status=OrderStatus.CHECKOUT_OPENED.value,
            message=(
                f"Checkout page opened for {order_id or 'order'} [CHECKOUT_OPENED] ({method}, ₹{total:,.2f}). "
                "Your cart has been preserved — J.A.R.V.I.S. has NOT placed or claimed a purchase. "
                "Say 'confirm order' after completing payment on the store site, or 'cancel order' to cancel."
            ),
        )

    # ── 5. Explicit Order Completion & Cancellation Lifecycle ─────────────

    def get_order(self, order_id: str) -> Optional[OrderRecord]:
        with self._lock:
            return self._orders.get(order_id)

    def list_orders(self) -> list[OrderRecord]:
        with self._lock:
            return list(self._orders.values())

    def _deduct_order_snapshot_from_cart_locked(self, rec: OrderRecord) -> int:
        """Remove only the confirmed/cancelled order snapshot quantities from the current cart.

        Products or extra quantities added after the checkout snapshot was created are preserved.
        """
        removed_units = 0
        for snap_item in rec.items:
            snap_qty = max(0, int(snap_item.get("quantity", 0)))
            if snap_qty <= 0:
                continue
            item_id = str(snap_item.get("item_id", ""))
            offer_id = str(snap_item.get("offer_id", ""))

            target_key: Optional[str] = item_id if item_id in self._cart else None
            if target_key is None and offer_id:
                for cid, ci in self._cart.items():
                    if ci.offer.offer_id == offer_id:
                        target_key = cid
                        break
            if target_key is None:
                continue

            cart_item = self._cart[target_key]
            deduct = min(int(cart_item.quantity), snap_qty)
            cart_item.quantity -= deduct
            removed_units += deduct
            if cart_item.quantity <= 0:
                self._cart.pop(target_key, None)
        return removed_units

    def confirm_order_completed(self, order_id: str, confirmation_reference: str = "") -> CheckoutResult:
        """Mark a CHECKOUT_OPENED order as USER_CONFIRMED and remove only its snapshot quantities from cart."""
        with self._lock:
            rec = self._orders.get(order_id)
            if rec is None:
                return CheckoutResult(ok=False, message=f"Order '{order_id}' not found.")
            if rec.status != OrderStatus.CHECKOUT_OPENED:
                return CheckoutResult(
                    ok=False,
                    order_id=order_id,
                    order_status=rec.status.value,
                    message=f"Cannot confirm order {order_id}: current status is {rec.status.value} (expected CHECKOUT_OPENED).",
                )
            ref = str(confirmation_reference or "").strip()
            if not ref:
                return CheckoutResult(
                    ok=False,
                    order_id=order_id,
                    order_status=rec.status.value,
                    message="Independent order confirmation reference (e.g. store order ID or receipt note) is required to mark USER_CONFIRMED.",
                )
            rec.status = OrderStatus.USER_CONFIRMED
            rec.confirmation_reference = ref[:80]
            rec.updated_at = datetime.now().isoformat(timespec="seconds")
            removed_units = self._deduct_order_snapshot_from_cart_locked(rec)
            remaining_units = sum(ci.quantity for ci in self._cart.values())
            cart_note = (
                f"removed {removed_units} confirmed unit(s); {remaining_units} newer cart unit(s) preserved"
                if remaining_units > 0
                else f"removed {removed_units} confirmed unit(s) from cart"
            )
            return CheckoutResult(
                ok=True,
                order_id=order_id,
                order_status=rec.status.value,
                payment_method=rec.payment_method,
                grand_total_inr=rec.grand_total_inr,
                message=f"Order {order_id} marked USER_CONFIRMED (ref: {rec.confirmation_reference}); {cart_note}, sir.",
            )

    def cancel_order(self, order_id: str, reason: str = "Cancelled by user", clear_cart: bool = False) -> CheckoutResult:
        """Cancel a PENDING or CHECKOUT_OPENED order (preserves cart by default; if clear_cart=True, removes only snapshot items)."""
        with self._lock:
            rec = self._orders.get(order_id)
            if rec is None:
                return CheckoutResult(ok=False, message=f"Order '{order_id}' not found.")
            if rec.status == OrderStatus.USER_CONFIRMED:
                return CheckoutResult(
                    ok=False,
                    order_id=order_id,
                    order_status=rec.status.value,
                    message=f"Order {order_id} is already USER_CONFIRMED and cannot be cancelled locally.",
                )
            if rec.status == OrderStatus.CANCELLED:
                return CheckoutResult(
                    ok=False,
                    order_id=order_id,
                    order_status=rec.status.value,
                    message=f"Order {order_id} is already CANCELLED.",
                )
            rec.status = OrderStatus.CANCELLED
            rec.note = str(reason or "Cancelled by user")[:160]
            rec.updated_at = datetime.now().isoformat(timespec="seconds")
            if clear_cart:
                self._deduct_order_snapshot_from_cart_locked(rec)
            return CheckoutResult(
                ok=True,
                order_id=order_id,
                order_status=rec.status.value,
                message=f"Order {order_id} marked CANCELLED ({rec.note}). Cart {'snapshot items removed' if clear_cart else 'preserved'}, sir.",
            )
