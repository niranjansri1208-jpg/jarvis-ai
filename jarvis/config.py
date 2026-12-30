"""Configuration, multi-provider AI catalog, and secure secret management for J.A.R.V.I.S."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

try:
    import keyring  # type: ignore
except ImportError:
    keyring = None  # type: ignore

try:
    from dotenv import load_dotenv  # type: ignore
except ImportError:
    load_dotenv = None  # type: ignore

APP_DIR_NAME = "JARVIS_Assistant"
KEYRING_SERVICE = "JARVIS_AI_Voice_Assistant"

HUD_TEMPLATES: dict[str, dict[str, Any]] = {
    "stark_ironman": {
        "name": "Stark Iron Man HUD (Classic)",
        "desc": "Your exact Iron Man HUD wallpaper with animated chest reactor, glowing eyes, and radar.",
        "bg": "#030712",
        "accent": "#00E5FF",
        "accent2": "#FF9800",
        "use_wallpaper": True,
    },
    "holo_cyan": {
        "name": "Pure Holographic Cyan Core",
        "desc": "Clean pitch-black blueprint grid with glowing cyan Arc Reactor and telemetry plates.",
        "bg": "#030712",
        "accent": "#00F0FF",
        "accent2": "#38BDF8",
        "use_wallpaper": False,
    },
    "stealth_crimson": {
        "name": "Mark 85 Crimson & Gold",
        "desc": "Obsidian Stark armor theme with crimson-red reactor arcs and gold HUD highlights.",
        "bg": "#0C0406",
        "accent": "#EF4444",
        "accent2": "#F59E0B",
        "use_wallpaper": True,
    },
    "emerald_matrix": {
        "name": "Cyber Emerald Matrix",
        "desc": "Tactical dark-emerald blueprint grid with neon green rings, radar sweep, and telemetry.",
        "bg": "#020C08",
        "accent": "#10B981",
        "accent2": "#34D399",
        "use_wallpaper": False,
    },
    "arctic_minimal": {
        "name": "Arctic Glass Minimal",
        "desc": "Modern slate-blue minimal HUD with crisp sky-blue and frost-white holographic rings.",
        "bg": "#0B1324",
        "accent": "#38BDF8",
        "accent2": "#E0F2FE",
        "use_wallpaper": False,
    },
}

PROVIDER_CATALOG: dict[str, dict[str, Any]] = {
    "gemini": {
        "label": "Google Gemini",
        "base_url": "",
        "default_model": "gemini-4-hydrogen",
        "suggested_models": [
            "gemini-4-hydrogen",
            "gemini-4-neon",
            "gemini-4-carbon",
            "gemini-3.8-flash",
            "gemini-3.5-flash-lite",
        ],
        "env_var": "GEMINI_API_KEY",
        "requires_key": True,
    },
    "openai": {
        "label": "OpenAI (ChatGPT)",
        "base_url": "https://api.openai.com/v1",
        "default_model": "gpt-4o-mini",
        "suggested_models": ["gpt-4o-mini", "gpt-4o", "o3-mini", "gpt-4.1-mini"],
        "env_var": "OPENAI_API_KEY",
        "requires_key": True,
    },
    "anthropic": {
        "label": "Anthropic (Claude)",
        "base_url": "https://api.anthropic.com/v1",
        "default_model": "claude-sonnet-4-20250514",
        "suggested_models": [
            "claude-sonnet-4-20250514",
            "claude-3-7-sonnet-latest",
            "claude-3-5-haiku-latest",
        ],
        "env_var": "ANTHROPIC_API_KEY",
        "requires_key": True,
    },
    "groq": {
        "label": "Groq",
        "base_url": "https://api.groq.com/openai/v1",
        "default_model": "openai/gpt-oss-20b",
        "suggested_models": [
            "openai/gpt-oss-20b",
            "openai/gpt-oss-120b",
            "llama-3.3-70b-versatile",
        ],
        "env_var": "GROQ_API_KEY",
        "requires_key": True,
    },
    "openrouter": {
        "label": "OpenRouter",
        "base_url": "https://openrouter.ai/api/v1",
        "default_model": "openai/gpt-4o-mini",
        "suggested_models": [
            "openai/gpt-4o-mini",
            "anthropic/claude-3.5-sonnet",
            "google/gemini-4-hydrogen",
            "meta-llama/llama-3.3-70b-instruct",
        ],
        "env_var": "OPENROUTER_API_KEY",
        "requires_key": True,
    },
    "deepseek": {
        "label": "DeepSeek",
        "base_url": "https://api.deepseek.com/v1",
        "default_model": "deepseek-chat",
        "suggested_models": ["deepseek-chat", "deepseek-reasoner"],
        "env_var": "DEEPSEEK_API_KEY",
        "requires_key": True,
    },
    "mistral": {
        "label": "Mistral",
        "base_url": "https://api.mistral.ai/v1",
        "default_model": "mistral-small-latest",
        "suggested_models": [
            "mistral-small-latest",
            "mistral-large-latest",
            "codestral-latest",
        ],
        "env_var": "MISTRAL_API_KEY",
        "requires_key": True,
    },
    "nvidia": {
        "label": "NVIDIA NIM (build.nvidia.com)",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "default_model": "meta/llama-3.3-70b-instruct",
        "suggested_models": [
            "meta/llama-3.3-70b-instruct",
            "nvidia/llama-3.1-nemotron-70b-instruct",
            "meta/llama-3.1-405b-instruct",
            "qwen/qwen2.5-coder-32b-instruct",
            "deepseek-ai/deepseek-r1",
            "meta/llama-3.2-90b-vision-instruct",
        ],
        "env_var": "NVIDIA_API_KEY",
        "requires_key": True,
    },
    "meta_llama": {
        "label": "Meta Llama API",
        "base_url": "https://api.llama.com/compat/v1",
        "default_model": "Llama-4-Scout-17B-16E-Instruct-FP8",
        "suggested_models": [
            "Llama-4-Scout-17B-16E-Instruct-FP8",
            "Llama-4-Maverick-17B-128E-Instruct-FP8",
            "Llama-3.3-70B-Instruct",
            "Llama-3.3-8B-Instruct",
        ],
        "env_var": "LLAMA_API_KEY",
        "requires_key": True,
    },
    "experiential_labs": {
        "label": "Experiential Labs",
        "base_url": "https://api.experientiallabs.ai/v1",
        "default_model": "gpt-4.1",
        "suggested_models": [
            "gpt-4.1",
            "claude-sonnet-5.5",
            "gpt-6.2-astra",
            "qwen3.8-27b",
            "deepseek-v4.1-flash",
            "kimi-k3",
        ],
        "env_var": "EXPLABS_API_KEY",
        "requires_key": True,
    },
    "agentrouter": {
        "label": "AgentRouter",
        "base_url": "https://co.agentrouter.org/v1",
        "default_model": "gpt-5.5",
        "suggested_models": [
            "gpt-5.5",
            "claude-opus-4-8",
            "glm-5.1",
            "kimi-k2.6",
            "deepseek-v4-flash",
        ],
        "env_var": "AGENTROUTER_API_KEY",
        "requires_key": True,
    },
    "ollama": {
        "label": "Ollama (local, no key)",
        "base_url": "http://localhost:11434",
        "default_model": "llama3.2",
        "suggested_models": ["llama3.2", "qwen2.5", "gemma2", "mistral"],
        "env_var": "",
        "requires_key": False,
    },
    "custom": {
        "label": "Custom (OpenAI-compatible)",
        "base_url": "http://localhost:1234/v1",
        "default_model": "local-model",
        "suggested_models": ["local-model"],
        "env_var": "CUSTOM_AI_API_KEY",
        "requires_key": False,
    },
}


def get_app_data_dir() -> Path:
    """Return a writable per-user data directory for SQLite DB, logs, and config."""
    override = os.environ.get("JARVIS_DATA_DIR")
    if override:
        path = Path(override)
    elif os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        path = Path(base) / APP_DIR_NAME
    else:
        path = Path.home() / ".jarvis_assistant"
    try:
        path.mkdir(parents=True, exist_ok=True)
        return path
    except OSError:
        uid = os.getuid() if hasattr(os, "getuid") else "user"
        fallback = Path(tempfile.gettempdir()) / f"{APP_DIR_NAME}_{uid}"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


@dataclass
class JarvisSettings:
    """User-configurable runtime settings persisted as JSON (never storing API keys)."""

    ai_provider: str = "gemini"
    gemini_model: str = "gemini-4-hydrogen"
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "llama3.2"
    provider_models: dict[str, str] = field(default_factory=dict)
    custom_provider_name: str = "LM Studio"
    custom_base_url: str = "http://localhost:1234/v1"
    language: str = "auto"  # "auto", "en-IN", "ta-IN"
    wake_word: str = "hey jarvis"
    continuous_mode: bool = True
    continuous_timeout_sec: int = 25
    barge_in_enabled: bool = True
    barge_in_threshold: float = 0.08
    tts_engine: str = "edge-tts"
    tts_fallback_engine: str = "pyttsx3"
    tts_voice_en: str = "en-GB-RyanNeural"
    tts_voice_ta: str = "ta-IN-ValluvarNeural"
    tts_rate: int = 200
    tts_volume: float = 0.95
    fish_audio_model: str = "s2.1-pro"
    fish_audio_voice_id: str = "c700b259c8554960b218a7cb275ee565"
    fish_audio_speed: float = 1.0
    openai_tts_model: str = "gpt-4o-mini-tts"
    openai_tts_voice: str = "onyx"
    gemini_tts_voice: str = "Charon"
    mic_device_index: Optional[int] = None
    default_city: str = "Madurai"
    user_name: str = "Sir"
    max_memory_turns: int = 8
    stark_security_enabled: bool = True
    file_vault_locked: bool = False
    hud_template: str = "stark_ironman"
    model_switch_mode: str = "auto"  # "auto" or "manual"
    allow_cloud_fallback: bool = False  # Opt-in only: prevents silent local->cloud data egress
    google_credentials_path: str = ""

    def get_model_for_provider(self, provider: Optional[str] = None) -> str:
        prov = (provider or self.ai_provider or "gemini").strip().lower()
        if prov in self.provider_models and self.provider_models[prov].strip():
            return self.provider_models[prov].strip()
        if prov == "gemini" and self.gemini_model.strip():
            return self.gemini_model.strip()
        if prov == "ollama" and self.ollama_model.strip():
            return self.ollama_model.strip()
        meta = PROVIDER_CATALOG.get(prov, PROVIDER_CATALOG["gemini"])
        return str(meta["default_model"])

    def set_model_for_provider(self, provider: str, model: str) -> None:
        prov = provider.strip().lower()
        cleaned = model.strip()
        if not cleaned:
            return
        self.provider_models[prov] = cleaned
        if prov == "gemini":
            self.gemini_model = cleaned
        elif prov == "ollama":
            self.ollama_model = cleaned


class ConfigManager:
    """Loads/saves non-secret settings and securely manages per-provider API keys."""

    def __init__(self, data_dir: Optional[Path] = None) -> None:
        if load_dotenv is not None:
            load_dotenv()
        self.data_dir = Path(data_dir) if data_dir else get_app_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.config_path = self.data_dir / "settings.json"
        self.db_path = self.data_dir / "jarvis_memory.db"
        self._session_keys: dict[str, str] = {}
        self.settings = self._load_settings()

    def _load_settings(self) -> JarvisSettings:
        if not self.config_path.exists():
            settings = JarvisSettings()
            self.save_settings(settings)
            return settings
        try:
            raw: dict[str, Any] = json.loads(self.config_path.read_text(encoding="utf-8"))
            valid_fields = {f for f in JarvisSettings.__dataclass_fields__}
            filtered = {k: v for k, v in raw.items() if k in valid_fields}
            return JarvisSettings(**filtered)
        except Exception:
            return JarvisSettings()

    def save_settings(self, settings: Optional[JarvisSettings] = None) -> None:
        if settings is not None:
            self.settings = settings
        self.config_path.write_text(
            json.dumps(asdict(self.settings), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    # ── Per-Provider Secure API Key Storage (OS Credential Manager / Env) ─

    @staticmethod
    def _keyring_key(provider: str) -> str:
        return f"{provider.strip().lower()}_api_key"

    def get_api_key(self, provider: Optional[str] = None) -> str:
        prov = (provider or self.settings.ai_provider or "gemini").strip().lower()
        if prov in self._session_keys and self._session_keys[prov]:
            return self._session_keys[prov]
        if keyring is not None:
            try:
                stored = keyring.get_password(KEYRING_SERVICE, self._keyring_key(prov))
                if stored:
                    return stored.strip()
            except Exception:
                pass
        extra_env_vars = {"fish_audio": "FISH_API_KEY", "fish-audio": "FISH_API_KEY"}
        env_var = extra_env_vars.get(prov) or str(PROVIDER_CATALOG.get(prov, {}).get("env_var", ""))
        if env_var:
            return os.environ.get(env_var, "").strip()
        return ""

    def set_api_key(self, provider: str, api_key: str) -> tuple[bool, str]:
        """Store API key in private memory + OS Credential Manager (NEVER exported to os.environ)."""
        prov = provider.strip().lower()
        cleaned = api_key.strip()
        if not cleaned:
            self.clear_api_key(prov)
            return True, f"{prov.title()} API key cleared."
        self._session_keys[prov] = cleaned
        if keyring is not None:
            try:
                keyring.set_password(KEYRING_SERVICE, self._keyring_key(prov), cleaned)
                return True, f"Saved {prov.title()} API key securely to OS Credential Manager."
            except Exception as exc:
                return False, f"Keyring unavailable ({exc}); active in private memory for this session only."
        return False, "keyring library not installed; active in private memory for this session only."

    def clear_api_key(self, provider: str) -> None:
        prov = provider.strip().lower()
        self._session_keys.pop(prov, None)
        if keyring is not None:
            try:
                keyring.delete_password(KEYRING_SERVICE, self._keyring_key(prov))
            except Exception:
                pass

    # Backward-compatible helpers
    def get_gemini_api_key(self) -> str:
        return self.get_api_key("gemini")

    def set_gemini_api_key(self, api_key: str) -> tuple[bool, str]:
        return self.set_api_key("gemini", api_key)

    def clear_gemini_api_key(self) -> None:
        self.clear_api_key("gemini")
