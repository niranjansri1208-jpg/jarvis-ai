"""Multi-Provider Text-to-Speech (TTS) Engine for J.A.R.V.I.S.

Supports:
- Fish Audio (`fish-audio`): Official Fish Audio SDK (`fishaudio`) + REST API (`https://api.fish.audio/v1/tts`)
- Microsoft Edge Neural (`edge-tts`)
- OpenAI Speech (`openai-tts`)
- Google Gemini Native Audio (`gemini-tts`)
- Local Offline System SAPI5 (`pyttsx3`)

Security:
- API keys are retrieved via ConfigManager (OS Keyring / private session memory / environment variables)
- Credentials are never hardcoded, never exported to os.environ, and never logged
- User-supplied Fish Audio voice IDs (`reference_id`) are strictly validated before requests
"""

from __future__ import annotations

import base64
import io
import re
import wave
from dataclasses import dataclass
from typing import Any, Optional

import requests

from jarvis.config import ConfigManager

FISH_AUDIO_TTS_URL = "https://api.fish.audio/v1/tts"
OPENAI_TTS_URL = "https://api.openai.com/v1/audio/speech"

FISH_AUDIO_MODELS: tuple[str, ...] = (
    "s2.1-pro",
    "s2.1-pro-free",
    "s2-pro",
    "s3-pro",
    "drama-3",
)

TTS_PROVIDER_CATALOG: dict[str, dict[str, Any]] = {
    "fish-audio": {
        "label": "Fish Audio (Expressive Neural)",
        "requires_key": True,
        "key_provider": "fish_audio",
        "env_var": "FISH_API_KEY",
        "models": list(FISH_AUDIO_MODELS),
    },
    "edge-tts": {
        "label": "Edge TTS (Microsoft Neural)",
        "requires_key": False,
        "key_provider": "",
        "env_var": "",
        "models": ["en-GB-RyanNeural", "en-GB-ThomasNeural", "en-IN-PrabhatNeural", "en-US-GuyNeural", "en-US-AndrewNeural"],
    },
    "openai-tts": {
        "label": "OpenAI TTS",
        "requires_key": True,
        "key_provider": "openai",
        "env_var": "OPENAI_API_KEY",
        "models": ["gpt-4o-mini-tts", "tts-1", "tts-1-hd"],
    },
    "gemini-tts": {
        "label": "Gemini TTS",
        "requires_key": True,
        "key_provider": "gemini",
        "env_var": "GEMINI_API_KEY",
        "models": ["gemini-2.5-flash-preview-tts", "gemini-2.5-pro-preview-tts"],
    },
    "pyttsx3": {
        "label": "Local System TTS (Offline SAPI5)",
        "requires_key": False,
        "key_provider": "",
        "env_var": "",
        "models": ["sapi5-local"],
    },
}

_VOICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")

try:
    from fishaudio import FishAudio  # type: ignore
except ImportError:
    FishAudio = None  # type: ignore

try:
    from google import genai  # type: ignore
    from google.genai import types as genai_types  # type: ignore
except ImportError:
    genai = None  # type: ignore
    genai_types = None  # type: ignore


@dataclass
class SynthesisResult:
    ok: bool
    audio_bytes: bytes = b""
    audio_format: str = "mp3"
    provider: str = ""
    error: str = ""


def validate_fish_voice_id(voice_id: str) -> tuple[bool, str]:
    """Validate an optional Fish Audio reference_id (empty string = default voice)."""
    cleaned = (voice_id or "").strip()
    if not cleaned:
        return True, ""
    if not _VOICE_ID_RE.match(cleaned):
        return (
            False,
            "Invalid Fish Audio Voice ID. Use an 8-64 character alphanumeric/hyphen/underscore ID from fish.audio.",
        )
    return True, cleaned


def split_text_for_tts(text: str, max_chars: int = 420) -> list[str]:
    """Split long speech text cleanly on sentence boundaries for low-latency sequential playback."""
    cleaned = re.sub(r"\s+", " ", (text or "")).strip()
    if not cleaned:
        return []
    if len(cleaned) <= max_chars:
        return [cleaned]

    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    chunks: list[str] = []
    current = ""
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        if len(sent) > max_chars:
            # Hard-split extra-long single sentences on word boundaries
            if current:
                chunks.append(current.strip())
                current = ""
            words = sent.split(" ")
            buf = ""
            for w in words:
                if len(buf) + len(w) + 1 <= max_chars:
                    buf = f"{buf} {w}".strip()
                else:
                    if buf:
                        chunks.append(buf)
                    buf = w[:max_chars]
            if buf:
                chunks.append(buf)
        elif len(current) + len(sent) + 1 <= max_chars:
            current = f"{current} {sent}".strip()
        else:
            if current:
                chunks.append(current.strip())
            current = sent
    if current:
        chunks.append(current.strip())
    return chunks


class FishAudioTTSProvider:
    """Official Fish Audio TTS provider using `fishaudio` SDK when installed or official v1 REST API."""

    def __init__(self, config: ConfigManager, timeout: float = 22.0) -> None:
        self.config = config
        self.timeout = timeout
        self._failed_auth_key: str = ""

    @staticmethod
    def _clean_api_key(raw_key: str) -> str:
        cleaned = (raw_key or "").strip().strip('"').strip("'").strip()
        if cleaned.lower().startswith("bearer "):
            cleaned = cleaned[7:].strip()
        return cleaned

    def get_api_key(self) -> str:
        return self._clean_api_key(self.config.get_api_key("fish_audio"))

    def synthesize(
        self,
        text: str,
        voice_id: Optional[str] = None,
        model: Optional[str] = None,
        speed: Optional[float] = None,
        audio_format: str = "mp3",
    ) -> SynthesisResult:
        api_key = self.get_api_key()
        if not api_key:
            return SynthesisResult(
                ok=False,
                provider="fish-audio",
                error="Fish Audio API key is missing. Set FISH_API_KEY or configure it in Settings -> Voice Engine.",
            )
        if self._failed_auth_key == api_key:
            return SynthesisResult(
                ok=False,
                provider="fish-audio",
                error="Fish Audio authentication failed (HTTP 401/403). Update your Fish Audio API key in Settings -> Voice Engine.",
            )

        s = self.config.settings
        raw_voice = s.fish_audio_voice_id if voice_id is None else voice_id
        valid_id, clean_voice_id = validate_fish_voice_id(raw_voice)
        if not valid_id:
            return SynthesisResult(ok=False, provider="fish-audio", error=clean_voice_id)

        selected_model = (model or getattr(s, "fish_audio_model", "s2.1-pro") or "s2.1-pro").strip()
        if selected_model not in FISH_AUDIO_MODELS:
            selected_model = "s2.1-pro"

        prosody_speed = float(speed if speed is not None else getattr(s, "fish_audio_speed", 1.0))
        prosody_speed = max(0.5, min(2.0, prosody_speed))
        fmt = audio_format if audio_format in ("mp3", "wav") else "mp3"

        # 1. Try official Fish Audio Python SDK (`fish-audio-sdk>=1.0.0`, import `fishaudio`) if installed
        if FishAudio is not None:
            try:
                client = FishAudio(api_key=api_key)
                kwargs: dict[str, Any] = {
                    "text": text,
                    "model": selected_model,
                    "format": fmt,
                    "latency": "balanced",
                }
                if clean_voice_id:
                    kwargs["reference_id"] = clean_voice_id
                if abs(prosody_speed - 1.0) > 0.01:
                    kwargs["speed"] = prosody_speed
                audio_out = client.tts.convert(**kwargs)
                audio_bytes = audio_out if isinstance(audio_out, (bytes, bytearray)) else b"".join(audio_out)
                if audio_bytes:
                    return SynthesisResult(ok=True, audio_bytes=bytes(audio_bytes), audio_format=fmt, provider="fish-audio")
            except Exception as exc:
                msg = str(exc)
                if any(code in msg for code in ("401", "403", "Unauthorized", "Invalid API")):
                    self._failed_auth_key = api_key
                    return SynthesisResult(
                        ok=False,
                        provider="fish-audio",
                        error="Fish Audio authentication failed (invalid or unauthorized API key).",
                    )
                # Fall through to direct REST call if SDK signature differs

        # 2. Official Fish Audio v1 REST API: POST https://api.fish.audio/v1/tts
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "model": selected_model,
        }
        payload: dict[str, Any] = {
            "text": text,
            "format": fmt,
            "latency": "balanced",
            "chunk_length": 200,
        }
        if clean_voice_id:
            payload["reference_id"] = clean_voice_id
        if abs(prosody_speed - 1.0) > 0.01:
            payload["prosody"] = {"speed": round(prosody_speed, 2), "volume": 0}

        try:
            resp = requests.post(
                FISH_AUDIO_TTS_URL,
                headers=headers,
                json=payload,
                timeout=self.timeout,
            )
        except requests.Timeout:
            return SynthesisResult(ok=False, provider="fish-audio", error="Fish Audio request timed out.")
        except requests.ConnectionError:
            return SynthesisResult(
                ok=False,
                provider="fish-audio",
                error="Could not connect to Fish Audio (check your internet connection).",
            )
        except Exception as exc:
            return SynthesisResult(ok=False, provider="fish-audio", error=f"Fish Audio network error: {exc}")

        if resp.status_code in (401, 403):
            self._failed_auth_key = api_key
            return SynthesisResult(
                ok=False,
                provider="fish-audio",
                error="Fish Audio authentication failed (HTTP 401/403). Verify your API key.",
            )
        if resp.status_code == 402:
            return SynthesisResult(
                ok=False,
                provider="fish-audio",
                error="Fish Audio quota/credits exhausted (HTTP 402). Try model 's2.1-pro-free' or top up credits.",
            )
        if resp.status_code in (429, 503):
            return SynthesisResult(
                ok=False,
                provider="fish-audio",
                error=f"Fish Audio is temporarily busy (HTTP {resp.status_code}).",
            )
        if not resp.ok:
            return SynthesisResult(
                ok=False,
                provider="fish-audio",
                error=f"Fish Audio API error (HTTP {resp.status_code}).",
            )
        if not resp.content:
            return SynthesisResult(ok=False, provider="fish-audio", error="Fish Audio returned empty audio.")

        return SynthesisResult(ok=True, audio_bytes=resp.content, audio_format=fmt, provider="fish-audio")

    def test_connection(
        self,
        sample_text: str = "J.A.R.V.I.S. Fish Audio voice engine is online and operational, sir.",
        voice_id: Optional[str] = None,
        model: Optional[str] = None,
    ) -> SynthesisResult:
        self._failed_auth_key = ""
        return self.synthesize(sample_text, voice_id=voice_id, model=model, audio_format="mp3")


class OpenAITTSProvider:
    """OpenAI Speech API TTS provider (`https://api.openai.com/v1/audio/speech`)."""

    def __init__(self, config: ConfigManager, timeout: float = 20.0) -> None:
        self.config = config
        self.timeout = timeout

    def synthesize(self, text: str) -> SynthesisResult:
        api_key = self.config.get_api_key("openai")
        if not api_key:
            return SynthesisResult(ok=False, provider="openai-tts", error="OpenAI API key is not configured.")
        s = self.config.settings
        model = getattr(s, "openai_tts_model", "gpt-4o-mini-tts") or "gpt-4o-mini-tts"
        voice = getattr(s, "openai_tts_voice", "onyx") or "onyx"
        try:
            resp = requests.post(
                OPENAI_TTS_URL,
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json={"model": model, "voice": voice, "input": text, "response_format": "mp3"},
                timeout=self.timeout,
            )
            if resp.status_code in (401, 403):
                return SynthesisResult(ok=False, provider="openai-tts", error="OpenAI TTS authentication failed.")
            if not resp.ok or not resp.content:
                return SynthesisResult(ok=False, provider="openai-tts", error=f"OpenAI TTS error (HTTP {resp.status_code}).")
            return SynthesisResult(ok=True, audio_bytes=resp.content, audio_format="mp3", provider="openai-tts")
        except Exception as exc:
            return SynthesisResult(ok=False, provider="openai-tts", error=f"OpenAI TTS connection error: {exc}")


class GeminiTTSProvider:
    """Google Gemini Native Audio TTS provider using google-genai."""

    def __init__(self, config: ConfigManager) -> None:
        self.config = config

    @staticmethod
    def _pcm16_to_wav(pcm_bytes: bytes, sample_rate: int = 24000) -> bytes:
        buf = io.BytesIO()
        with wave.open(buf, "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm_bytes)
        return buf.getvalue()

    def synthesize(self, text: str) -> SynthesisResult:
        api_key = self.config.get_api_key("gemini")
        if not api_key:
            return SynthesisResult(ok=False, provider="gemini-tts", error="Gemini API key is not configured.")
        if genai is None or genai_types is None:
            return SynthesisResult(ok=False, provider="gemini-tts", error="google-genai SDK is not installed.")
        voice_name = getattr(self.config.settings, "gemini_tts_voice", "Charon") or "Charon"
        try:
            client = genai.Client(api_key=api_key)
            resp = client.models.generate_content(
                model="gemini-2.5-flash-preview-tts",
                contents=text,
                config=genai_types.GenerateContentConfig(
                    response_modalities=["AUDIO"],
                    speech_config=genai_types.SpeechConfig(
                        voice_config=genai_types.VoiceConfig(
                            prebuilt_voice_config=genai_types.PrebuiltVoiceConfig(voice_name=voice_name)
                        )
                    ),
                ),
            )
            candidates = getattr(resp, "candidates", None) or []
            for cand in candidates:
                parts = getattr(getattr(cand, "content", None), "parts", None) or []
                for part in parts:
                    inline = getattr(part, "inline_data", None)
                    if inline and getattr(inline, "data", None):
                        raw = inline.data
                        if isinstance(raw, str):
                            raw = base64.b64decode(raw)
                        mime = str(getattr(inline, "mime_type", "")).lower()
                        if "wav" in mime:
                            return SynthesisResult(ok=True, audio_bytes=bytes(raw), audio_format="wav", provider="gemini-tts")
                        return SynthesisResult(
                            ok=True,
                            audio_bytes=self._pcm16_to_wav(bytes(raw)),
                            audio_format="wav",
                            provider="gemini-tts",
                        )
            return SynthesisResult(ok=False, provider="gemini-tts", error="Gemini TTS returned no audio payload.")
        except Exception as exc:
            return SynthesisResult(ok=False, provider="gemini-tts", error=f"Gemini TTS error: {exc}")
