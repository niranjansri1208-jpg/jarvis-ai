"""Autonomous Website, Code, and Microsoft PowerPoint (.pptx) Builder for J.A.R.V.I.S.

- Website Generator: Builds self-contained HTML5 + Tailwind CSS + JS/Three.js sites, saves to
  Desktop/Jarvis_Creations/<slug>/index.html, and launches live in the default browser.
- Code Generator: Writes production-ready Python (.py), C++ (.cpp), Arduino (.ino), or JavaScript (.js),
  saves to Desktop/Jarvis_Creations/code/, and opens in VS Code or the default editor.
- PowerPoint Generator: Uses Gemini/Ollama + python-pptx to build styled .pptx decks, saves to
  Desktop/Jarvis_Creations/presentations/, and opens directly in Microsoft PowerPoint.
"""

from __future__ import annotations

import io
import json
import os
import tempfile
import re
import shutil
import subprocess
import webbrowser

import requests
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from jarvis.core.ai_brain import AIBrain
from jarvis.core.security import SecureFilesystemGuard


LANG_EXT_MAP: dict[str, str] = {
    "python": ".py",
    "py": ".py",
    "c++": ".cpp",
    "cpp": ".cpp",
    "arduino": ".ino",
    "ino": ".ino",
    "javascript": ".js",
    "js": ".js",
}


@dataclass
class BuildResult:
    ok: bool
    message: str
    output_path: Optional[Path] = None
    design_manifest: Optional[dict[str, Any]] = None


def launch_wps_and_slides(
    pptx_path: Path,
    open_wps: bool = True,
    open_slides: bool = True,
) -> dict[str, Any]:
    """Open a generated .pptx deck in WPS Presentation (or default Slides app) AND open Google Slides."""
    result: dict[str, Any] = {
        "wps_launched": False,
        "wps_method": "skipped",
        "slides_launched": False,
        "slides_url": "https://docs.google.com/presentation/u/0/",
    }
    if open_wps:
        wps_exe: Optional[str] = None
        if os.name == "nt":
            candidates: list[Path] = []
            local_app = os.environ.get("LOCALAPPDATA", "")
            pf = os.environ.get("PROGRAMFILES", r"C:\Program Files")
            pf86 = os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")
            if local_app:
                wps_base = Path(local_app) / "Kingsoft" / "WPS Office"
                candidates.append(wps_base / "ksolaunch.exe")
                if wps_base.exists():
                    candidates.extend(sorted(wps_base.glob("**/wpp.exe"), reverse=True))
            for base in (Path(pf) / "Kingsoft" / "WPS Office", Path(pf86) / "Kingsoft" / "WPS Office"):
                if base.exists():
                    candidates.extend(sorted(base.glob("**/wpp.exe"), reverse=True))
                    candidates.append(base / "ksolaunch.exe")
            for c in candidates:
                if c.exists():
                    wps_exe = str(c)
                    break
        if not wps_exe:
            wps_exe = shutil.which("wpp") or shutil.which("wps")
        if wps_exe:
            try:
                args = [wps_exe, "/wpp", str(pptx_path)] if wps_exe.lower().endswith("ksolaunch.exe") else [wps_exe, str(pptx_path)]
                subprocess.Popen(args, shell=False)
                result["wps_launched"] = True
                result["wps_method"] = f"WPS Presentation ({Path(wps_exe).name})"
            except Exception as exc:
                result["wps_method"] = f"wps_error:{exc}"
        elif os.name == "nt":
            try:
                os.startfile(str(pptx_path))  # type: ignore[attr-defined]
                result["wps_launched"] = True
                result["wps_method"] = "Default Windows Presentation App"
            except Exception as exc:
                result["wps_method"] = f"startfile_error:{exc}"

    if open_slides:
        try:
            webbrowser.open(result["slides_url"])
            result["slides_launched"] = True
        except Exception:
            pass
    return result


def _slugify(text: str, fallback: str = "project") -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", text.lower()).strip("_")
    return (slug[:32] or fallback) + "_" + datetime.now().strftime("%H%M%S")


def _extract_code_block(raw: str) -> str:
    """Strip markdown code fences (including unclosed fences) if an LLM wrapped the generated file."""
    match = re.search(
        r"```(?:html|json|python|cpp|c\+\+|arduino|ino|javascript|js)?\s*\n([\s\S]*?)```",
        raw,
        re.IGNORECASE,
    )
    if match:
        return match.group(1).strip()
    cleaned = re.sub(
        r"^\s*```(?:html|json|python|cpp|c\+\+|arduino|ino|javascript|js)?\s*\n",
        "",
        raw.strip(),
        flags=re.IGNORECASE,
    )
    cleaned = re.sub(r"\n```\s*$", "", cleaned).strip()
    doc_idx = cleaned.lower().find("<!doctype html")
    if doc_idx > 0:
        return cleaned[doc_idx:].strip()
    html_idx = cleaned.lower().find("<html")
    if html_idx > 0:
        return cleaned[html_idx:].strip()
    return cleaned



def _parse_resilient_json(raw: str) -> dict[str, Any]:
    """Parse LLM JSON output resiliently, repairing trailing commas, fences, smart quotes, and truncation."""
    text = (raw or "").strip()
    m = re.search(r"```(?:json)?\s*\n([\s\S]*?)```", text, re.IGNORECASE)
    if m:
        text = m.group(1).strip()
    else:
        first = text.find("{")
        last = text.rfind("}")
        if first != -1 and last > first:
            text = text[first : last + 1]
    # Normalize smart double quotes & strip trailing commas before } or ]
    repaired = text.replace("\u201c", '"').replace("\u201d", '"')
    repaired = re.sub(r",\s*([}\]])", r"\1", repaired)
    try:
        data = json.loads(repaired, strict=False)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    # Truncated JSON recovery: salvage complete objects inside the top-level slides/sections array
    arr_key = "slides" if '"slides"' in repaired else ("sections" if '"sections"' in repaired else "")
    if arr_key:
        arr_pos = repaired.find(f'"{arr_key}"')
        lb = repaired.find("[", arr_pos)
        if lb != -1:
            decoder = json.JSONDecoder(strict=False)
            items: list[dict[str, Any]] = []
            idx = lb + 1
            n = len(repaired)
            while idx < n:
                while idx < n and repaired[idx] in " \t\r\n,":
                    idx += 1
                if idx >= n or repaired[idx] == "]":
                    break
                if repaired[idx] != "{":
                    break
                try:
                    obj, end_idx = decoder.raw_decode(repaired, idx)
                    if isinstance(obj, dict):
                        items.append(obj)
                    idx = end_idx
                except json.JSONDecodeError:
                    break
            if items:
                title_m = re.search(r'"title"\s*:\s*"([^"]+)"', repaired[:arr_pos])
                sub_m = re.search(r'"subtitle"\s*:\s*"([^"]+)"', repaired[:arr_pos])
                return {
                    "title": title_m.group(1) if title_m else "Presentation",
                    "subtitle": sub_m.group(1) if sub_m else "",
                    arr_key: items,
                }
    # Final attempt raising the original JSONDecodeError cleanly
    return json.loads(repaired, strict=False)


class AutonomousCodeBuilder:
    """Dedicated sub-agent for generating complete websites, code files, and PowerPoint (.pptx) decks."""

    def __init__(
        self,
        brain: AIBrain,
        creations_root: Optional[Path] = None,
        security: Optional[Any] = None,
    ) -> None:
        self.brain = brain
        env_override = os.environ.get("JARVIS_CREATIONS_DIR", "").strip()
        if creations_root is not None:
            self.creations_root = Path(creations_root)
        elif env_override:
            self.creations_root = Path(env_override)
        else:
            desktop = Path.home() / "Desktop"
            self.creations_root = (desktop if desktop.exists() else Path.home()) / "Jarvis_Creations"
        # Do not eagerly write to disk during construction; create lazily on first artifact write.
        data_dir = getattr(getattr(brain, "config", None), "data_dir", None)
        if security is not None:
            self._fs_guard = SecureFilesystemGuard(security=security)
        elif data_dir is not None:
            from jarvis.core.security import StarkSecurityProtocol
            self._fs_guard = SecureFilesystemGuard(security=StarkSecurityProtocol(data_dir=data_dir))
        else:
            self._fs_guard = SecureFilesystemGuard()

    def _ensure_creations_root(self) -> Path:
        """Ensure the creations directory exists when writing generated output (with safe temp fallback)."""
        try:
            self.creations_root.mkdir(parents=True, exist_ok=True)
            return self.creations_root
        except OSError:
            self.creations_root = Path(tempfile.gettempdir()) / "Jarvis_Creations"
            self.creations_root.mkdir(parents=True, exist_ok=True)
            return self.creations_root

    def _open_blank_canvas(self, index_file: Path, title: str, auto_open: bool = True) -> None:
        """Immediately open a sleek blank Stark blueprint workspace that auto-refreshes into the finished UI."""
        safe_title = title.replace("<", "").replace(">", "")
        canvas_html = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <meta http-equiv="refresh" content="2" />
  <title>J.A.R.V.I.S. — Building {safe_title}...</title>
  <style>
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      min-height: 100vh; background: #030712; color: #E0F7FA;
      font-family: Consolas, 'Segoe UI', monospace;
      display: grid; place-items: center; overflow: hidden;
      background-image:
        linear-gradient(rgba(0,240,255,0.06) 1px, transparent 1px),
        linear-gradient(90deg, rgba(0,240,255,0.06) 1px, transparent 1px);
      background-size: 36px 36px;
    }}
    .stage {{
      text-align: center; padding: 36px 42px; max-width: 520px;
      background: rgba(6, 18, 34, 0.88); border: 1px solid rgba(0,240,255,0.5);
      border-radius: 16px; box-shadow: 0 0 40px rgba(0,240,255,0.18);
    }}
    .ring {{
      width: 84px; height: 84px; margin: 0 auto 20px; border-radius: 50%;
      border: 3px solid rgba(0,240,255,0.2); border-top-color: #00F0FF;
      animation: spin 1s linear infinite;
    }}
    @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
    h1 {{ font-size: 1.15rem; color: #00F0FF; letter-spacing: 2px; margin-bottom: 10px; }}
    p {{ font-size: 0.9rem; color: #94A3B8; line-height: 1.5; }}
    .bar {{
      margin-top: 18px; height: 4px; background: rgba(0,240,255,0.15);
      border-radius: 99px; overflow: hidden;
    }}
    .bar::after {{
      content: ""; display: block; width: 42%; height: 100%; background: #00F0FF;
      animation: slide 1.4s ease-in-out infinite;
    }}
    @keyframes slide {{ 0% {{ transform: translateX(-100%); }} 100% {{ transform: translateX(300%); }} }}
  </style>
</head>
<body>
  <div class="stage">
    <div class="ring"></div>
    <h1>J.A.R.V.I.S. LIVE WORKSPACE</h1>
    <p>Blank canvas initialized.<br>Constructing <strong>{safe_title}</strong> UI components...</p>
    <div class="bar"></div>
  </div>
</body>
</html>"""
        self._fs_guard.atomic_write_text(index_file, canvas_html, allowed_roots=[self.creations_root], verify_integrity=True)
        if auto_open:
            try:
                webbrowser.open(index_file.resolve().as_uri())
            except Exception:
                pass

    def _write_canvas_error(self, index_file: Path, title: str, error_msg: str) -> None:
        safe_err = error_msg.replace("<", "").replace(">", "")
        err_html = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8" /><title>J.A.R.V.I.S. Build Notice</title>
<style>body{{min-height:100vh;display:grid;place-items:center;background:#030712;color:#E0F7FA;font-family:Segoe UI,sans-serif;}}
.box{{max-width:520px;padding:28px;border:1px solid #EF4444;border-radius:12px;background:#071324;}}</style></head>
<body><div class="box"><h2 style="color:#FCA5A5;">Build Paused — {title}</h2><p style="margin-top:10px;color:#CBD5E1;">{safe_err}</p></div></body></html>"""
        self._fs_guard.atomic_write_text(index_file, err_html, allowed_roots=[self.creations_root], verify_integrity=True)

    # ── Website Generator ─────────────────────────────────────────────────

    def build_website(self, description: str, auto_open: bool = True) -> BuildResult:
        """Generate a responsive HTML5 + Tailwind CSS + JS/Three.js website and open it in the browser."""
        prompt = (
            "You are a senior principal front-end architect. Build a complete, MULTI-PAGE interactive "
            "single-file HTML5 website using Tailwind CSS CDN (https://cdn.tailwindcss.com) and vanilla JavaScript "
            "(and Three.js CDN from https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js if 3D visuals fit) "
            f"for: {description}\n"
            "STRICT REQUIREMENTS:\n"
            "1. MULTI-PAGE NAVIGATION: Include a working top navbar & mobile menu switching cleanly between at least 4 real pages/views "
            "(e.g., Home, Features/Catalog/Projects, Details/Pricing, and Contact/Booking with a working form).\n"
            "2. ZERO DEAD BUTTONS: Every single button, card, filter, modal, form submit, and nav link MUST have a working JS handler "
            "that updates visible state and shows an in-page toast notification (never alert() or dead href='#').\n"
            "3. RESPONSIVE & POLISHED: Crisp typography, rich CSS/SVG visuals (no broken image links), and full mobile + desktop support.\n"
            "Return ONLY valid HTML starting with <!DOCTYPE html> and ending with </html>. No markdown prose."
        )
        proj_dir = self.creations_root / _slugify(description, "website")
        index_file = proj_dir / "index.html"
        self._open_blank_canvas(index_file, description, auto_open=auto_open)

        try:
            raw_html, _ = self.brain.generate_reply(prompt, long_output=True)
            code = _extract_code_block(raw_html)
            if "<html" not in code.lower():
                raise ValueError("Model output did not contain a valid HTML document.")
        except Exception as exc:
            msg = f"Website generation requires an active AI provider in Settings ({exc})."
            self._write_canvas_error(index_file, description, msg)
            return BuildResult(ok=False, message=msg, output_path=index_file)

        self._fs_guard.atomic_write_text(index_file, code, allowed_roots=[self.creations_root], verify_integrity=True)

        return BuildResult(
            ok=True,
            message=f"Website built and saved to {index_file}, sir. Launching it live in your browser now.",
            output_path=index_file,
        )

    # ── Autonomous App UI Cloner & Live Preview ───────────────────────────


    @staticmethod
    def _build_offline_clone_html(app_name: str) -> str:
        """Generate a complete 5-tab interactive HTML5 UI clone when all cloud AI models return 503/offline."""
        import html as _html
        title = _html.escape(app_name.strip().title() or "App")
        low = app_name.lower()
        if any(k in low for k in ("swiggy", "zomato", "food", "eats")):
            accent, accent2, tag = "#FC8019", "#E23744", "Express Food Delivery"
            items = [
                ("Masala Dosa & Filter Coffee", "South Indian • 20 mins", 149, "🥞"),
                ("Hyderabadi Chicken Biryani", "Biryani • 28 mins", 269, "🍛"),
                ("Paneer Tikka Bowl", "North Indian • 24 mins", 229, "🍲"),
                ("Classic Margherita Pizza", "Italian • 30 mins", 299, "🍕"),
                ("Crispy Peri-Peri Fries", "Snacks • 15 mins", 119, "🍟"),
                ("Belgian Chocolate Shake", "Beverages • 18 mins", 159, "🥤"),
            ]
        elif any(k in low for k in ("jio", "myjio", "airtel", "telecom")):
            accent, accent2, tag = "#0A2885", "#0066FF", "5G Plans & Digital Hub"
            items = [
                ("True 5G Unlimited — 28 Days", "2GB/day + Unlimited 5G", 299, "📶"),
                ("Annual 5G Super Saver", "2.5GB/day • 365 Days", 3599, "⚡"),
                ("JioFiber 150 Mbps Monthly", "Unlimited Data + OTT", 999, "🌐"),
                ("OTT Entertainment Pack", "14 Apps Included", 449, "🎬"),
                ("International Roaming Pass", "7 Days • Multi-Country", 1499, "✈️"),
                ("Data Booster 12GB", "Valid till active plan", 139, "🔋"),
            ]
        else:
            accent, accent2, tag = "#00B4D8", "#6366F1", "Interactive App Suite"
            items = [
                (f"{title} Pro Starter", "Featured • Instant", 499, "🚀"),
                (f"{title} Ultra Pack", "Top Rated • 4.9★", 899, "💎"),
                (f"{title} Daily Essential", "Popular • Fast", 249, "⚡"),
                (f"{title} Studio Edition", "Creator Choice", 1299, "🎨"),
                (f"{title} Cloud Sync", "24/7 Access", 349, "☁️"),
                (f"{title} Smart Bundle", "Save 25% Today", 699, "🎁"),
            ]

        cards_js = ",\n".join(
            f'{{ id: {i+1}, name: "{n}", sub: "{s}", price: {p}, icon: "{ic}" }}'
            for i, (n, s, p, ic) in enumerate(items)
        )
        return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0">
<title>{title} — Interactive Clone</title>
<script src="https://cdn.tailwindcss.com"></script>
</head>
<body class="bg-slate-950 text-slate-100 min-h-screen flex flex-col font-sans">
<header class="sticky top-0 z-20 bg-slate-900/95 border-b border-slate-800 px-4 py-3 flex items-center justify-between">
  <div class="flex items-center gap-3">
    <div class="w-9 h-9 rounded-xl flex items-center justify-center font-black text-white" style="background:linear-gradient(135deg,{accent},{accent2})">{title[:1]}</div>
    <div><h1 class="font-bold text-lg leading-tight">{title}</h1><p class="text-xs text-slate-400">{tag}</p></div>
  </div>
  <nav class="flex gap-2 text-xs sm:text-sm">
    <button onclick="showTab('home')" class="tab-btn px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700">Home</button>
    <button onclick="showTab('explore')" class="tab-btn px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700">Explore</button>
    <button onclick="showTab('cart')" class="tab-btn px-3 py-1.5 rounded-lg font-semibold text-white" style="background:{accent}">Cart (<span id="cartCount">0</span>)</button>
    <button onclick="showTab('profile')" class="tab-btn px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700">Profile</button>
  </nav>
</header>

<main class="flex-1 max-w-5xl w-full mx-auto p-4 space-y-6">
  <section id="tab-home" class="space-y-5">
    <div class="rounded-2xl p-6 text-white shadow-xl" style="background:linear-gradient(135deg,{accent},{accent2})">
      <span class="text-xs uppercase tracking-widest bg-black/25 px-2.5 py-1 rounded-full">Live Interactive Preview</span>
      <h2 class="text-2xl sm:text-3xl font-extrabold mt-2">Welcome to {title}</h2>
      <p class="text-sm opacity-90 mt-1">Browse items, search instantly, inspect details, and manage your cart below.</p>
    </div>
    <div id="homeGrid" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4"></div>
  </section>

  <section id="tab-explore" class="hidden space-y-4">
    <input id="searchBox" oninput="renderExplore()" placeholder="Search {title}..." class="w-full bg-slate-900 border border-slate-700 rounded-xl px-4 py-2.5 text-sm focus:outline-none focus:border-cyan-400">
    <div id="exploreGrid" class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4"></div>
  </section>

  <section id="tab-cart" class="hidden space-y-4">
    <h2 class="text-xl font-bold">Your Cart</h2>
    <div id="cartList" class="space-y-3"></div>
    <div class="bg-slate-900 border border-slate-800 rounded-xl p-4 flex items-center justify-between">
      <span class="font-semibold">Total: <span id="cartTotal" class="text-cyan-400">₹0</span></span>
      <button onclick="checkout()" class="px-4 py-2 rounded-lg font-bold text-white" style="background:{accent}">Place Order</button>
    </div>
  </section>

  <section id="tab-profile" class="hidden bg-slate-900 border border-slate-800 rounded-2xl p-6 space-y-3">
    <h2 class="text-xl font-bold">Profile & Preferences</h2>
    <p class="text-sm text-slate-300">Account: <b>Niranjan</b> • Location: Madurai, India</p>
    <p class="text-xs text-slate-400">Built cleanly via J.A.R.V.I.S. Instant Blueprint fallback while cloud AI was busy.</p>
  </section>
</main>

<div id="toast" class="fixed bottom-5 right-5 hidden bg-slate-800 border border-cyan-400 text-cyan-200 px-4 py-2.5 rounded-xl text-sm shadow-2xl"></div>

<script>
const ITEMS = [
{cards_js}
];
const cart = {{}};
function toast(msg) {{
  const t = document.getElementById('toast');
  t.textContent = msg; t.classList.remove('hidden');
  setTimeout(() => t.classList.add('hidden'), 2200);
}}
function cardHtml(it) {{
  return `<div class="bg-slate-900 border border-slate-800 rounded-2xl p-4 flex flex-col justify-between hover:border-cyan-500/60 transition">
    <div><div class="text-4xl mb-3">${{it.icon}}</div><h3 class="font-bold text-base">${{it.name}}</h3><p class="text-xs text-slate-400 mt-0.5">${{it.sub}}</p></div>
    <div class="mt-4 flex items-center justify-between"><span class="font-bold text-cyan-300">₹${{it.price}}</span>
    <button onclick="addCart(${{it.id}})" class="px-3 py-1.5 rounded-lg text-xs font-bold text-white" style="background:{accent}">+ Add</button></div></div>`;
}}
function addCart(id) {{ cart[id] = (cart[id] || 0) + 1; updateCart(); toast('Added to cart'); }}
function chgCart(id, d) {{ cart[id] = Math.max(0, (cart[id] || 0) + d); if (!cart[id]) delete cart[id]; updateCart(); }}
function updateCart() {{
  let cnt = 0, tot = 0; const rows = [];
  for (const it of ITEMS) {{
    const q = cart[it.id] || 0;
    if (q > 0) {{
      cnt += q; tot += q * it.price;
      rows.push(`<div class="bg-slate-900 border border-slate-800 rounded-xl p-3 flex items-center justify-between">
        <span>${{it.icon}} ${{it.name}} (₹${{it.price}})</span>
        <div class="flex items-center gap-2"><button onclick="chgCart(${{it.id}},-1)" class="px-2 py-0.5 bg-slate-800 rounded">-</button><span>${{q}}</span><button onclick="chgCart(${{it.id}},1)" class="px-2 py-0.5 bg-slate-800 rounded">+</button></div></div>`);
    }}
  }}
  document.getElementById('cartCount').textContent = cnt;
  document.getElementById('cartTotal').textContent = '₹' + tot;
  document.getElementById('cartList').innerHTML = rows.length ? rows.join('') : '<p class="text-slate-400 text-sm">Cart is empty.</p>';
}}
function renderExplore() {{
  const q = (document.getElementById('searchBox').value || '').toLowerCase();
  const list = ITEMS.filter(x => x.name.toLowerCase().includes(q) || x.sub.toLowerCase().includes(q));
  document.getElementById('exploreGrid').innerHTML = list.map(cardHtml).join('');
}}
function showTab(name) {{
  ['home','explore','cart','profile'].forEach(t => document.getElementById('tab-'+t).classList.toggle('hidden', t !== name));
  if (name === 'explore') renderExplore();
}}
function checkout() {{
  if (!Object.keys(cart).length) return toast('Your cart is empty!');
  for (const k of Object.keys(cart)) delete cart[k];
  updateCart(); toast('Order preview confirmed!');
}}
document.addEventListener('DOMContentLoaded', () => {{
  document.getElementById('homeGrid').innerHTML = ITEMS.map(cardHtml).join('');
  updateCart();
}});
</script>
</body></html>"""

    def clone_app(self, app_name: str, auto_open: bool = True) -> BuildResult:
        """Generate a complete interactive UI component clone of any app (e.g. Swiggy, Netflix, Spotify) and preview it live."""
        target = app_name.strip()
        prompt = (
            f"You are a senior principal front-end architect. Build a complete, compact, production-feel MULTI-PAGE interactive "
            f"single-file HTML5 UI clone of the {target} app using Tailwind CSS CDN (https://cdn.tailwindcss.com) and clean vanilla JavaScript.\n"
            "STRICT REQUIREMENTS:\n"
            "1. INSTANT VISIBLE CONTENT (NEVER BLANK): Render the full Home page (hero banner, category chips, and 8 rich item cards with prices, ratings, badges, and crisp CSS gradient/emoji/SVG thumbnails) directly visible on initial load — NEVER leave the page body empty waiting for fragile JS templates.\n"
            "2. MULTI-PAGE TABS (5 Views): Top navbar + mobile bottom nav switching cleanly between visible `<section>` views: Home, Explore/Search (live filter + sort), Item Detail modal/view, Cart/Library (live +/- qty, total, checkout modal), and Profile (saved favorites + orders).\n"
            "3. ZERO DEAD BUTTONS & VALID JS: Wrap all JS inside a single `DOMContentLoaded` block at the bottom before `</body>`. Every button, tab, search input, filter chip, add-to-cart, and modal close must work with an in-page toast notification. Never use alert() or confirm().\n"
            "4. AUTHENTIC BRAND POLISH: Match the real brand's exact color palette, clean layout, and responsive grid. Keep total file concise (~220-350 lines) so the entire document completes cleanly through `</html>`.\n"
            "Return ONLY complete, valid HTML starting with <!DOCTYPE html> and ending with </html>. No markdown prose."
        )
        clone_dir = self.creations_root / "clones" / _slugify(f"{target}_clone", "app_clone")
        index_file = clone_dir / "index.html"
        self._open_blank_canvas(index_file, f"{target} App Clone", auto_open=auto_open)

        try:
            raw_html, _ = self.brain.generate_reply(prompt, long_output=True)
            code = _extract_code_block(raw_html)
            if "<html" not in code.lower():
                raise ValueError("Model output did not contain a valid HTML UI document.")
            # If the model truncated before </html>, retry once with a compact guarantee
            if "</html>" not in code.lower():
                retry_prompt = (
                    f"Build a complete, concise (~180 lines) interactive single-file HTML5 UI clone of {target} "
                    "using Tailwind CSS CDN. Include a navbar, hero banner, 6 interactive cards with Add to Cart, "
                    "live search filter, and working Cart drawer. Must finish completely with </body></html>."
                )
                raw_retry, _ = self.brain.generate_reply(retry_prompt, long_output=True)
                code_retry = _extract_code_block(raw_retry)
                if "<html" in code_retry.lower() and "</html>" in code_retry.lower():
                    code = code_retry
                elif "</html>" not in code.lower():
                    code = code.rstrip() + "\n</body></html>"
        except Exception as exc:
            code = self._build_offline_clone_html(target)
            self._fs_guard.atomic_write_text(index_file, code, allowed_roots=[self.creations_root], verify_integrity=True)
            return BuildResult(
                ok=True,
                message=(
                    f"Cloud AI was temporarily busy ({exc}), so I built an interactive {target} UI blueprint clone "
                    f"at {index_file} and launched your live preview, sir."
                ),
                output_path=index_file,
            )

        self._fs_guard.atomic_write_text(index_file, code, allowed_roots=[self.creations_root], verify_integrity=True)

        return BuildResult(
            ok=True,
            message=f"Created interactive {target} UI clone at {index_file}, sir. Launching your live preview now.",
            output_path=index_file,
        )

    # ── Code Generator ────────────────────────────────────────────────────

    def generate_code(self, language: str, description: str, auto_open: bool = True) -> BuildResult:
        """Generate clean production-ready code in Python, C++, Arduino (.ino), or JavaScript."""
        lang_key = language.strip().lower()
        ext = LANG_EXT_MAP.get(lang_key, ".py")
        lang_label = {
            ".py": "Python 3",
            ".cpp": "C++17",
            ".ino": "Arduino C++ (.ino)",
            ".js": "Modern JavaScript (ES6+)",
        }[ext]

        prompt = (
            f"Write clean, well-structured, production-ready {lang_label} code for: {description}\n"
            "Include helpful comments and error handling. Return ONLY the source code with no extra prose."
        )
        try:
            raw_code, _ = self.brain.generate_reply(prompt, long_output=True)
            code = _extract_code_block(raw_code)
            if not code:
                raise ValueError("Model returned empty code.")
        except Exception as exc:
            return BuildResult(
                ok=False,
                message=f"Code generation requires an active Gemini or Ollama model ({exc}).",
            )

        code_dir = self.creations_root / "code"
        code_dir.mkdir(parents=True, exist_ok=True)
        out_file = code_dir / f"{_slugify(description, 'script')}{ext}"
        self._fs_guard.atomic_write_text(out_file, code + "\n", allowed_roots=[self.creations_root], verify_integrity=True)

        if auto_open:
            self._open_in_editor(out_file)

        return BuildResult(
            ok=True,
            message=f"{lang_label} code generated and saved to {out_file}, sir. Opening in your code editor.",
            output_path=out_file,
        )

    # ── Microsoft PowerPoint (.pptx) Generator ────────────────────────────

    def _fetch_slide_image(self, query: str) -> Optional[bytes]:
        """Fetch a real, relevant photo via Wikimedia Commons & Wikipedia APIs (free, no key, supports JPG/PNG/WebP)."""
        q = query.strip()
        if not q:
            return None
        headers = {
            "User-Agent": "JARVISPresentationBot/1.0 (https://github.com/jarvis-local; contact@jarvis.local) python-requests"
        }

        def _download_valid(url: str) -> Optional[bytes]:
            if not url or url.lower().endswith((".svg", ".tif", ".tiff", ".pdf", ".ogg", ".ogv", ".webm")):
                return None
            try:
                r = requests.get(url, headers=headers, timeout=10)
                if r.ok and len(r.content) > 3000 and "image" in r.headers.get("Content-Type", "").lower():
                    return r.content
            except Exception:
                return None
            return None

        # Tier 1: Wikimedia Commons direct File-namespace photo search
        try:
            resp = requests.get(
                "https://commons.wikimedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrnamespace": 6,
                    "gsrsearch": f"{q} filetype:bitmap",
                    "gsrlimit": 5,
                    "prop": "imageinfo",
                    "iiprop": "url|mime",
                    "iiurlwidth": 1000,
                    "format": "json",
                },
                headers=headers,
                timeout=8,
            )
            if resp.ok:
                pages = (resp.json().get("query") or {}).get("pages") or {}
                for page in pages.values():
                    infos = page.get("imageinfo") or []
                    if not infos:
                        continue
                    info = infos[0]
                    url = info.get("thumburl") or info.get("url") or ""
                    data = _download_valid(url)
                    if data:
                        return data
        except Exception:
            pass

        # Tier 2: Wikipedia article pageimages fallback
        try:
            resp = requests.get(
                "https://en.wikipedia.org/w/api.php",
                params={
                    "action": "query",
                    "generator": "search",
                    "gsrsearch": q,
                    "gsrlimit": 6,
                    "prop": "pageimages",
                    "pithumbsize": 1000,
                    "format": "json",
                },
                headers=headers,
                timeout=8,
            )
            if resp.ok:
                pages = (resp.json().get("query") or {}).get("pages") or {}
                for page in pages.values():
                    src = (page.get("thumbnail") or {}).get("source", "")
                    data = _download_valid(src)
                    if data:
                        return data
        except Exception:
            pass

        return None

    @staticmethod
    def _add_fitted_picture(
        slide: Any, img_bytes: bytes, left: float, top: float, max_w: float, max_h: float
    ) -> bool:
        """Embed image preserving native aspect ratio (zero stretching/squashing)."""
        try:
            from PIL import Image  # type: ignore
            from pptx.util import Inches  # type: ignore

            with Image.open(io.BytesIO(img_bytes)) as im:
                iw, ih = im.size
                if iw <= 0 or ih <= 0:
                    return False
                # Convert unsupported modes (e.g. CMYK/P) to RGB PNG cleanly
                buf = io.BytesIO()
                im.convert("RGB").save(buf, format="PNG")
                buf.seek(0)

            ratio = min(max_w / iw, max_h / ih)
            w_in = iw * ratio
            h_in = ih * ratio
            x_in = left + (max_w - w_in) / 2.0
            y_in = top + (max_h - h_in) / 2.0
            slide.shapes.add_picture(buf, Inches(x_in), Inches(y_in), width=Inches(w_in), height=Inches(h_in))
            return True
        except Exception:
            return False

    @staticmethod
    def parse_markdown_slides(raw_text: str) -> Optional[dict[str, Any]]:
        """Parse a user-pasted multi-slide Markdown outline (## SLIDE 1, ## SLIDE 2...) directly into deck_data."""
        matches = list(re.finditer(r"^##\s*SLIDE\s*(\d+)\s*[–—:-]*\s*(.*)$", raw_text, re.MULTILINE | re.IGNORECASE))
        if len(matches) < 2:
            return None

        # Extract top-level metadata before SLIDE 1
        preamble = raw_text[: matches[0].start()].strip()
        deck_title = ""
        deck_sub_parts: list[str] = []
        for line in preamble.splitlines():
            s = line.strip()
            if s.startswith("# ") and not deck_title:
                deck_title = s[2:].strip()
            elif s.startswith("## "):
                deck_sub_parts.append(s[3:].strip())
            elif s.startswith("**") and ":" in s:
                deck_sub_parts.append(s.replace("**", "").strip())

        slides: list[dict[str, Any]] = []
        closing_takeaway = ""
        layout_cycle = ["two_column", "image_right", "process_timeline", "image_left"]

        for idx, m in enumerate(matches):
            slide_num = int(m.group(1))
            heading = m.group(2).strip() or f"Slide {slide_num}"
            start = m.end()
            end = matches[idx + 1].start() if idx + 1 < len(matches) else len(raw_text)
            body = raw_text[start:end].strip()

            # Slide 1 is Cover metadata
            if slide_num == 1 and "title" in heading.lower():
                lines = [ln.replace("**", "").strip() for ln in body.splitlines() if ln.strip() and ln.strip() != "---"]
                if not deck_title and lines:
                    deck_title = lines[0]
                if not deck_sub_parts and len(lines) > 1:
                    deck_sub_parts.extend(lines[1:])
                continue

            # Parse optional Markdown pipe table
            table_headers: list[str] = []
            table_rows: list[list[str]] = []
            bullets: list[str] = []
            for ln in body.splitlines():
                s = ln.strip()
                if not s or s == "---":
                    continue
                if s.startswith("|") and s.endswith("|"):
                    cells = [c.strip() for c in s.strip("|").split("|")]
                    if all(set(c) <= {"-", ":", " "} for c in cells):
                        continue
                    if not table_headers:
                        table_headers = cells
                    else:
                        table_rows.append(cells)
                    continue
                clean_ln = re.sub(r"^[-*•]\s+", "", s)
                clean_ln = re.sub(r"^\d+\.\s+", "", clean_ln)
                clean_ln = clean_ln.replace("**", "").strip()
                if clean_ln:
                    bullets.append(clean_ln)

            # Last slide if Conclusion / Thank You
            if idx == len(matches) - 1 and ("thank you" in heading.lower() or "conclusion" in heading.lower()):
                closing_takeaway = "  •  ".join([b for b in bullets if "thank you" not in b.lower() and "key takeaways" not in b.lower()][:4])
                continue

            slide_obj: dict[str, Any] = {
                "heading": heading.title() if heading.isupper() else heading,
                "kicker": f"SLIDE {slide_num:02d}",
                "bullets": bullets[:6],
                "image_query": heading,
            }
            if table_headers and table_rows:
                slide_obj["table"] = {"headers": table_headers, "rows": table_rows}
                slide_obj["layout"] = "table"
            else:
                slide_obj["layout"] = layout_cycle[len(slides) % len(layout_cycle)]
            slides.append(slide_obj)

        return {
            "title": deck_title or "Presentation",
            "subtitle": "  |  ".join(deck_sub_parts[:3]),
            "kicker": "ACADEMIC PRESENTATION",
            "cover_image_query": deck_title or "economics market",
            "closing_takeaway": closing_takeaway or f"Thank you — {deck_title}",
            "slides": slides,
        }

    def build_presentation_from_outline(
        self,
        raw_outline: str,
        auto_open: bool = True,
        fetch_images: bool = True,
    ) -> BuildResult:
        """Build an exact executive .pptx directly from a pasted Markdown slide outline (zero LLM wait!)."""
        try:
            from jarvis.core.ppt_designer import ProfessionalDeckDesigner
        except ImportError as exc:
            return BuildResult(ok=False, message=f"PowerPoint designer requires python-pptx & Pillow ({exc}).")

        deck_data = self.parse_markdown_slides(raw_outline)
        if not deck_data or not deck_data.get("slides"):
            return BuildResult(ok=False, message="Could not parse slide sections from the provided outline.")

        ppt_dir = self.creations_root / "presentations"
        ppt_dir.mkdir(parents=True, exist_ok=True)
        out_file = ppt_dir / f"{_slugify(deck_data['title'], 'presentation')}.pptx"

        designer = ProfessionalDeckDesigner()
        total_created = designer.build_pptx(
            deck_data=deck_data,
            topic=deck_data["title"],
            output_path=out_file,
            image_fetcher=self._fetch_slide_image if fetch_images else None,
        )

        if auto_open:
            launch_wps_and_slides(out_file, open_wps=True, open_slides=True)

        return BuildResult(
            ok=True,
            message=f"Built your exact {total_created}-slide executive presentation at {out_file}, sir. Showing colors, fonts, and live slide typing while opening WPS Presentation & Slides.",
            output_path=out_file,
            design_manifest=designer.last_design_manifest,
        )

    def build_presentation(
        self,
        topic: str,
        num_slides: int = 10,
        auto_open: bool = True,
    ) -> BuildResult:
        """Generate an executive-grade, multi-layout PowerPoint (.pptx) deck with custom themes & real images."""
        try:
            from jarvis.core.ppt_designer import ProfessionalDeckDesigner
        except ImportError as exc:
            return BuildResult(
                ok=False,
                message=f"PowerPoint designer requires python-pptx and Pillow ({exc}). Run `setup_windows11.bat`.",
            )

        slides_count = max(3, min(30, int(num_slides)))
        body_slides_needed = max(1, slides_count - 2)  # Cover + content slides + Closing bookend

        prompt = (
            f"You are an executive presentation designer at a top design studio. "
            f"Design a rich, visually varied {slides_count}-slide presentation on: {topic}.\n"
            f"Generate EXACTLY {body_slides_needed} content slides (Cover and Closing slides are added automatically).\n"
            "Vary the `layout` field across slides using ALL of these types: "
            "`kpi_cards`, `image_right`, `process_timeline`, `two_column`, `image_left` (never repeat the same layout twice in a row).\n"
            "Keep every bullet crisp and scannable (under 18 words each) so slides look clean and executive.\n"
            "Return ONLY valid JSON matching this schema:\n"
            '{"title": "Compelling Deck Title", "subtitle": "One-line executive subtitle", '
            '"kicker": "CATEGORY TAG", "cover_image_query": "2-4 word Wikipedia photo subject", '
            '"closing_takeaway": "Memorable closing statement", '
            '"slides": ['
            '{"heading": "Action-oriented slide headline", "kicker": "SECTION 01", "layout": "kpi_cards", '
            '"kpis": [{"value": "85%", "label": "Short Label", "detail": "One-line context"}, {"value": "3.2x", "label": "Growth", "detail": "Context"}, {"value": "$12B", "label": "Market", "detail": "Context"}], '
            '"takeaway": "One-sentence executive synthesis"}, '
            '{"heading": "Visual Insight Headline", "kicker": "SECTION 02", "layout": "image_right", "image_query": "2-4 word photo subject", "bullets": ["Point 1", "Point 2", "Point 3", "Point 4"]}, '
            '{"heading": "Step-by-Step Roadmap", "kicker": "SECTION 03", "layout": "process_timeline", "bullets": ["Phase 1: Detail", "Phase 2: Detail", "Phase 3: Detail", "Phase 4: Detail"]}, '
            '{"heading": "Strategic Comparison", "kicker": "SECTION 04", "layout": "two_column", "left_title": "Strengths", "right_title": "Opportunities", "bullets": ["Item 1", "Item 2", "Item 3", "Item 4"]}'
            ']}'
        )
        try:
            raw_json, _ = self.brain.generate_reply(prompt, long_output=True)
            deck_data = _parse_resilient_json(raw_json)
            if not isinstance(deck_data.get("slides"), list) or not deck_data["slides"]:
                raise ValueError("Missing slides array")
        except Exception as exc:
            return BuildResult(
                ok=False,
                message=f"PowerPoint generation requires an active AI provider in Settings ({exc}).",
            )

        deck_data["slides"] = deck_data["slides"][:body_slides_needed]
        ppt_dir = self.creations_root / "presentations"
        ppt_dir.mkdir(parents=True, exist_ok=True)
        out_file = ppt_dir / f"{_slugify(topic, 'presentation')}.pptx"

        designer = ProfessionalDeckDesigner()
        total_created = designer.build_pptx(
            deck_data=deck_data,
            topic=topic,
            output_path=out_file,
            image_fetcher=self._fetch_slide_image,
        )

        if auto_open:
            launch_wps_and_slides(out_file, open_wps=True, open_slides=True)

        return BuildResult(
            ok=True,
            message=f"Built an executive {total_created}-slide presentation at {out_file}, sir. Showing every color, font, and slide live while opening WPS Presentation & Slides.",
            output_path=out_file,
            design_manifest=designer.last_design_manifest,
        )

    def _open_in_editor(self, file_path: Path) -> None:
        if os.name != "nt":
            return
        for editor in ("code.cmd", "code"):
            if shutil.which(editor):
                try:
                    subprocess.Popen([editor, str(file_path)], shell=False)
                    return
                except Exception:
                    pass
        try:
            os.startfile(str(file_path))  # type: ignore[attr-defined]
        except Exception:
            pass
