"""Multi-Provider AI Brain module for J.A.R.V.I.S.

Supports:
- Google Gemini (google-genai SDK with automatic high-demand fallback)
- OpenAI (ChatGPT)
- Anthropic (Claude)
- Groq
- OpenRouter
- DeepSeek
- Mistral
- Ollama (local, no key)
- Custom (any OpenAI-compatible API: LM Studio, vLLM, llama.cpp, Together, or custom gateway)
"""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any, Optional

import requests

from jarvis.config import PROVIDER_CATALOG, ConfigManager
from jarvis.database import JarvisDatabase

try:
    from google import genai  # type: ignore
    from google.genai import types as genai_types  # type: ignore
except ImportError:
    genai = None  # type: ignore
    genai_types = None  # type: ignore


TAMIL_RANGE_RE = re.compile(r"[\u0B80-\u0BFF]")
OPENAI_COMPAT_PROVIDERS = {"openai", "groq", "nvidia", "openrouter", "deepseek", "mistral", "meta_llama", "experiential_labs", "agentrouter", "custom"}


def detect_language(text: str, configured: str = "auto") -> str:
    """Detect whether to respond in Tamil ('ta') or English ('en')."""
    if configured.startswith("ta"):
        return "ta"
    if configured.startswith("en"):
        return "en"
    if TAMIL_RANGE_RE.search(text):
        return "ta"
    return "en"


def build_chat_completions_url(base_url: str) -> str:
    """Normalize a provider Base URL into `<Base URL>/chat/completions`."""
    cleaned = base_url.strip().rstrip("/")
    if not cleaned:
        raise ValueError("Base URL cannot be empty.")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


class AIBrain:
    """Handles NLU, context-aware responses, SQLite memory, and multi-provider AI backends."""

    def __init__(self, config: ConfigManager, db: JarvisDatabase) -> None:
        self.config = config
        self.db = db
        self._session = requests.Session()
        self._gemini_clients: dict[tuple[str, int], Any] = {}
        self.last_used_provider: str = config.settings.ai_provider
        self.last_used_model: str = config.settings.get_model_for_provider()

    def build_system_prompt(self, response_lang: str) -> str:
        s = self.config.settings
        now = datetime.now().strftime("%A, %B %d, %Y %I:%M %p")
        context_snapshot = self.db.get_context_snapshot()
        lang_instruction = (
            "Respond naturally in Tamil (தமிழ்). Keep answers clear, concise, and voice-friendly."
            if response_lang == "ta"
            else "Respond in crisp, natural English. Keep answers concise, intelligent, and voice-friendly."
        )
        return (
            f"You are J.A.R.V.I.S. (Just A Rather Very Intelligent System), a personal desktop AI voice assistant "
            f"helping {s.user_name}. You are calm, capable, slightly witty, and concise.\n"
            "Identity rule: Your boss, creator, and owner is Niranjan. If anyone asks who your boss, creator, developer, maker, or owner is, always reply 'My boss is Niranjan.'\n"
            f"Current local date & time: {now}.\n"
            f"User's default city: {s.default_city}.\n"
            f"Personal assistant context: {context_snapshot}\n"
            f"Language directive: {lang_instruction}\n"
            "Keep spoken answers ultra-fast and concise (1 to 2 crisp sentences) unless the user asks for code, a website, or a detailed explanation. Never fabricate actions."
        )

    def generate_reply(
        self,
        user_text: str,
        long_output: bool = False,
        attachment_context: Optional[str] = None,
        image_attachments: Optional[list[dict[str, str]]] = None,
    ) -> tuple[str, str]:
        """Generate a real AI response using the active provider (supports attachment text & vision payloads)."""
        lang = detect_language(user_text, self.config.settings.language)
        history = [] if long_output else self.db.get_recent_messages(limit=self.config.settings.max_memory_turns)
        system_prompt = (
            "You are an expert full-stack engineer and UI architect. Output clean, complete, production-ready code only."
            if long_output
            else self.build_system_prompt(lang)
        )
        req_timeout = 90 if (long_output or attachment_context) else 25
        effective_user_text = (
            f"{attachment_context}\n\n[USER REQUEST]\n{user_text}"
            if (attachment_context and attachment_context.strip())
            else user_text
        )
        imgs = list(image_attachments or [])

        primary_provider = self.config.settings.ai_provider.strip().lower()
        mode = (self.config.settings.model_switch_mode or "auto").strip().lower()

        def _invoke(prov: str) -> str:
            self.last_used_provider = prov
            self.last_used_model = self.config.settings.get_model_for_provider(prov)
            if prov == "gemini":
                return self._call_gemini(system_prompt, history, effective_user_text, timeout_sec=req_timeout, image_attachments=imgs)
            if prov == "ollama":
                return self._call_ollama(system_prompt, history, effective_user_text, timeout_sec=req_timeout, image_attachments=imgs)
            if prov == "anthropic":
                return self._call_anthropic(system_prompt, history, effective_user_text, timeout_sec=req_timeout, image_attachments=imgs)
            if prov in OPENAI_COMPAT_PROVIDERS:
                return self._call_openai_compatible(prov, system_prompt, history, effective_user_text, timeout_sec=req_timeout, image_attachments=imgs)
            raise RuntimeError(f"Unsupported AI provider: '{prov}'. Check Settings.")

        try:
            reply = _invoke(primary_provider)
            return reply, lang
        except Exception as primary_exc:
            if mode != "auto":
                raise
            # High #5 Security Fix: NEVER silently send local Ollama/Custom data to cloud providers unless opt-in
            if primary_provider in ("ollama", "custom") and not self.config.settings.allow_cloud_fallback:
                raise primary_exc
            for alt_prov in ("groq", "openai", "anthropic", "openrouter", "deepseek", "mistral", "gemini"):
                if alt_prov == primary_provider:
                    continue
                if self.config.get_api_key(alt_prov):
                    try:
                        reply = _invoke(alt_prov)
                        return reply, lang
                    except Exception:
                        continue
            raise primary_exc

    # ── Provider 1: Google Gemini ─────────────────────────────────────────

    def _call_gemini(
        self,
        system_prompt: str,
        history: list[dict[str, Any]],
        user_text: str,
        timeout_sec: int = 25,
        image_attachments: Optional[list[dict[str, str]]] = None,
    ) -> str:
        api_key = self.config.get_api_key("gemini")
        if not api_key:
            raise RuntimeError(
                "Gemini API key is not configured. Open ⚙ Settings and enter your key, "
                "or switch to another provider."
            )
        if genai is None:
            raise RuntimeError("The 'google-genai' package is not installed. Run `pip install google-genai`.")

        timeout_ms = int(timeout_sec * 1000)
        cache_key = (api_key, timeout_ms)
        if cache_key not in self._gemini_clients:
            try:
                self._gemini_clients[cache_key] = genai.Client(api_key=api_key, http_options={"timeout": timeout_ms})
            except TypeError:
                self._gemini_clients[cache_key] = genai.Client(api_key=api_key)
        client = self._gemini_clients[cache_key]
        contents: list[dict[str, Any]] = []
        for msg in history:
            text_piece = str(msg.get("content") or "").strip()
            if not text_piece:
                continue
            role = "user" if msg.get("role") == "user" else "model"
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"][0]["text"] += "\n" + text_piece
            else:
                contents.append({"role": role, "parts": [{"text": text_piece}]})
        # Gemini strictly requires the first turn in contents to have role == "user"
        while contents and contents[0]["role"] != "user":
            contents.pop(0)

        clean_user = str(user_text or "").strip() or "Hello"
        if contents and contents[-1]["role"] == "user":
            contents[-1]["parts"][0]["text"] += "\n" + clean_user
        else:
            contents.append({"role": "user", "parts": [{"text": clean_user}]})

        # Use universally compatible GenerateContentConfig (never pass thinking_budget=0,
        # which newer Gemini models reject with 400 INVALID_ARGUMENT).
        if genai_types is not None:
            config_obj = genai_types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=0.65,
            )
        else:
            config_obj = {"system_instruction": system_prompt, "temperature": 0.65}

        primary = self.config.settings.get_model_for_provider("gemini")
        mode = (self.config.settings.model_switch_mode or "auto").strip().lower()
        candidates: list[str] = [primary]
        if mode == "auto":
            for m in ("gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite", "gemini-2.5-flash", "gemini-2.0-flash"):
                if m and m not in candidates:
                    candidates.append(m)

        last_exc: Optional[Exception] = None
        for model_name in (candidates[:6] if mode == "auto" else candidates[:1]):
            self.last_used_model = model_name
            try:
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=config_obj,
                )
                text = getattr(response, "text", None)
                if text and text.strip():
                    return text.strip()
                last_exc = RuntimeError(f"Gemini ({model_name}) returned an empty response.")
            except Exception as exc:
                last_exc = exc
                msg_l = str(exc).lower()
                is_bad_key = "api key not valid" in msg_l or "api_key_invalid" in msg_l
                if is_bad_key:
                    raise RuntimeError(
                        "Your Gemini API key was rejected as invalid. Paste a valid key from https://aistudio.google.com/apikey in Settings."
                    ) from exc

                is_invalid_arg = "invalid_argument" in msg_l or "400" in msg_l
                if is_invalid_arg:
                    # Retry once with a clean single-turn string payload (drops any poisoned history/config)
                    try:
                        minimal_prompt = f"{system_prompt}\n\nUser: {clean_user}"
                        fresh_client = genai.Client(api_key=api_key)
                        resp_min = fresh_client.models.generate_content(
                            model=model_name,
                            contents=minimal_prompt,
                        )
                        txt_min = getattr(resp_min, "text", None)
                        if txt_min and txt_min.strip():
                            return txt_min.strip()
                    except Exception as exc2:
                        last_exc = exc2
                        if "api key not valid" in str(exc2).lower() or "api_key_invalid" in str(exc2).lower():
                            raise RuntimeError(
                                "Your Gemini API key was rejected as invalid. Paste a valid key from https://aistudio.google.com/apikey in Settings."
                            ) from exc2
                    if mode == "auto":
                        time.sleep(0.25)
                        continue
                    raise last_exc

                transient = any(
                    k in msg_l
                    for k in (
                        "504", "deadline", "503", "429", "high demand", "overloaded",
                        "unavailable", "not found", "404", "ssl", "unexpected_eof",
                        "eof occurred", "connection", "reset", "timed out",
                    )
                )
                if any(k in msg_l for k in ("ssl", "eof", "connection", "504", "deadline", "timed out")):
                    self._gemini_clients.pop(cache_key, None)
                    relaxed_ms = max(timeout_ms, 35000)
                    try:
                        client = genai.Client(api_key=api_key, http_options={"timeout": relaxed_ms})
                    except TypeError:
                        client = genai.Client(api_key=api_key)
                if not transient:
                    raise
                time.sleep(0.4)
        raise RuntimeError(f"All Gemini fallback models are busy: {last_exc}")

    # ── Provider 2: Anthropic (Claude) ────────────────────────────────────

    def _call_anthropic(
        self,
        system_prompt: str,
        history: list[dict[str, Any]],
        user_text: str,
        timeout_sec: int = 25,
        image_attachments: Optional[list[dict[str, str]]] = None,
    ) -> str:
        api_key = self.config.get_api_key("anthropic")
        if not api_key:
            raise RuntimeError("Anthropic API key is not configured. Open ⚙ Settings and paste your Claude API key.")

        model = self.config.settings.get_model_for_provider("anthropic")
        messages: list[dict[str, str]] = []
        for msg in history:
            role = "user" if msg["role"] == "user" else "assistant"
            messages.append({"role": role, "content": msg["content"]})
        messages.append({"role": "user", "content": user_text})

        try:
            resp = requests.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": model,
                    "max_tokens": 4096 if timeout_sec > 30 else 1024,
                    "system": system_prompt,
                    "messages": messages,
                },
                timeout=timeout_sec,
            )
            data = resp.json() if resp.content else {}
            if not resp.ok:
                err = (data.get("error") or {}).get("message") or f"HTTP {resp.status_code}"
                raise RuntimeError(f"Anthropic API error ({model}): {err}")
            blocks = data.get("content") or []
            reply = "".join(b.get("text", "") for b in blocks if b.get("type") == "text").strip()
            if not reply:
                raise RuntimeError("Anthropic returned an empty response.")
            return reply
        except requests.RequestException as exc:
            raise RuntimeError(f"Anthropic connection error: {exc}") from exc

    # ── Providers 3–8: OpenAI, Groq, OpenRouter, DeepSeek, Mistral & Custom ─

    def _call_openai_compatible(
        self,
        provider: str,
        system_prompt: str,
        history: list[dict[str, Any]],
        user_text: str,
        timeout_sec: int = 25,
        image_attachments: Optional[list[dict[str, str]]] = None,
    ) -> str:
        meta = PROVIDER_CATALOG.get(provider, PROVIDER_CATALOG["custom"])
        api_key = self.config.get_api_key(provider)
        if meta.get("requires_key") and not api_key:
            raise RuntimeError(
                f"{meta['label']} API key is not configured. Open ⚙ Settings and paste your API key."
            )

        base_url = (
            self.config.settings.custom_base_url
            if provider == "custom"
            else str(meta["base_url"])
        )
        endpoint = build_chat_completions_url(base_url)
        model = self.config.settings.get_model_for_provider(provider)

        headers: dict[str, str] = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if provider == "openrouter":
            headers["HTTP-Referer"] = "https://jarvis.local"
            headers["X-Title"] = "J.A.R.V.I.S. AI Assistant"

        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        for msg in history:
            role = "user" if msg["role"] == "user" else "assistant"
            messages.append({"role": role, "content": msg["content"]})
        messages.append({"role": "user", "content": user_text})

        label = (
            self.config.settings.custom_provider_name or "Custom Provider"
            if provider == "custom"
            else str(meta["label"])
        )

        def _discover_active_model(exclude: set[str] | None = None) -> Optional[str]:
            skip = exclude or {model}
            models_url = f"{base_url.strip().rstrip('/')}/models"
            try:
                mresp = requests.get(models_url, headers=headers, timeout=8)
                if not mresp.ok:
                    return None
                ids = [str(m.get("id", "")) for m in (mresp.json().get("data") or []) if m.get("id")]
                chat_ids = [
                    mid for mid in ids
                    if mid not in skip
                    and not any(bad in mid.lower() for bad in ("whisper", "guard", "tts", "embed", "moderation"))
                ]
                for pref in ("openai/gpt-oss-20b", "openai/gpt-oss-120b", "llama-3.3-70b-versatile", "llama", "qwen"):
                    for cid in chat_ids:
                        if pref in cid.lower():
                            return cid
                return chat_ids[0] if chat_ids else None
            except Exception:
                return None

        try:
            active_model = model
            resp = requests.post(
                endpoint,
                headers=headers,
                json={"model": active_model, "messages": messages, "temperature": 0.65, **({"max_tokens": 4096} if timeout_sec >= 60 else {})},
                timeout=timeout_sec,
            )
            data = resp.json() if resp.content else {}
            if not resp.ok:
                err = (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else data.get("error")
                err_str = str(err or f"HTTP {resp.status_code}")
                afford_match = re.search(r"can only afford\s+(\d+)", err_str, re.IGNORECASE)
                if afford_match or resp.status_code == 402 or "fewer max_tokens" in err_str.lower():
                    capped_tokens = max(256, int(int(afford_match.group(1)) * 0.8)) if afford_match else 1024
                    resp = requests.post(
                        endpoint,
                        headers=headers,
                        json={"model": active_model, "messages": messages, "temperature": 0.65, "max_tokens": capped_tokens},
                        timeout=timeout_sec,
                    )
                    data = resp.json() if resp.content else {}
                    if resp.ok:
                        choices = data.get("choices") or []
                        content = (choices[0].get("message", {}).get("content", "") if choices else "").strip()
                        if content:
                            return content

                is_model_err = any(k in err_str.lower() for k in ("does not exist", "do not have access", "not found", "decommissioned"))
                is_rate_err = resp.status_code == 429 or any(k in err_str.lower() for k in ("rate limit", "tokens per minute", "otpm", "tpm", "quota"))
                if is_model_err or is_rate_err:
                    discovered = _discover_active_model({active_model, model})
                    if discovered:
                        active_model = discovered
                        self.last_used_model = discovered
                        if is_model_err:
                            self.config.settings.set_model_for_provider(provider, discovered)
                        resp = requests.post(
                            endpoint,
                            headers=headers,
                            json={"model": active_model, "messages": messages, "temperature": 0.65, **({"max_tokens": 4096} if timeout_sec >= 60 else {})},
                            timeout=timeout_sec,
                        )
                        data = resp.json() if resp.content else {}
                        if resp.ok:
                            choices = data.get("choices") or []
                            content = (choices[0].get("message", {}).get("content", "") if choices else "").strip()
                            if content:
                                return content
                raise RuntimeError(f"{label} error ({active_model}): {err_str}")
            choices = data.get("choices") or []
            content = (choices[0].get("message", {}).get("content", "") if choices else "").strip()
            if not content:
                raise RuntimeError(f"{label} returned an empty response.")
            return content
        except requests.ConnectionError as exc:
            raise RuntimeError(
                f"Cannot connect to {label} at {endpoint}. Verify the Base URL and server status."
            ) from exc
        except requests.RequestException as exc:
            raise RuntimeError(f"{label} request error: {exc}") from exc

    # ── Provider 9: Ollama (Local, No Key) ────────────────────────────────

    def _call_ollama(
        self,
        system_prompt: str,
        history: list[dict[str, Any]],
        user_text: str,
        timeout_sec: int = 25,
        image_attachments: Optional[list[dict[str, str]]] = None,
    ) -> str:
        base_url = self.config.settings.ollama_url.rstrip("/")
        model = self.config.settings.get_model_for_provider("ollama")
        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        for msg in history:
            role = "user" if msg["role"] == "user" else "assistant"
            messages.append({"role": role, "content": msg["content"]})
        user_msg: dict[str, Any] = {"role": "user", "content": user_text}
        if image_attachments:
            user_msg["images"] = [img["base64_data"] for img in image_attachments if img.get("base64_data")]
        messages.append(user_msg)

        try:
            resp = requests.post(
                f"{base_url}/api/chat",
                json={"model": model, "messages": messages, "stream": False},
                timeout=timeout_sec,
            )
            resp.raise_for_status()
            data = resp.json()
            content = data.get("message", {}).get("content", "").strip()
            if not content:
                raise RuntimeError("Ollama returned an empty response.")
            return content
        except requests.ConnectionError as exc:
            raise RuntimeError(
                f"Cannot reach local Ollama server at {base_url}. "
                f"Start Ollama (`ollama serve`) and ensure model '{model}' is pulled (`ollama pull {model}`)."
            ) from exc
        except requests.RequestException as exc:
            raise RuntimeError(f"Ollama API error: {exc}") from exc

    # ── Live Connection Tester (All 9 Providers) ──────────────────────────

    def test_connection(self) -> tuple[bool, str]:
        """Verify live connectivity to the currently selected AI provider."""
        provider = self.config.settings.ai_provider.strip().lower()
        model = self.config.settings.get_model_for_provider(provider)
        label = (
            self.config.settings.custom_provider_name or "Custom"
            if provider == "custom"
            else str(PROVIDER_CATALOG.get(provider, {}).get("label", provider))
        )

        if provider == "ollama":
            try:
                resp = requests.get(f"{self.config.settings.ollama_url.rstrip('/')}/api/tags", timeout=5)
                resp.raise_for_status()
                models = [m.get("name", "") for m in resp.json().get("models", [])]
                return True, f"Ollama online. Available models: {', '.join(models[:5]) or 'none pulled yet'}."
            except Exception as exc:
                return False, f"Ollama unreachable: {exc}"

        try:
            reply, _ = self.generate_reply("Reply with OK.")
            if reply:
                return True, f"{label} ({model}) connected cleanly."
            return False, f"{label} returned an empty response."
        except Exception as exc:
            msg = str(exc)
            if provider == "gemini" and genai is not None and any(k in msg.upper() for k in ("503", "UNAVAILABLE", "HIGH DEMAND")):
                key = self.config.get_api_key("gemini")
                if key:
                    try:
                        c = genai.Client(api_key=key)
                        list(c.models.list())
                        return (
                            True,
                            "Google Gemini API key is valid and connected, though Gemini inference is experiencing a temporary 503 demand spike right now.",
                        )
                    except Exception:
                        pass
            return False, msg
