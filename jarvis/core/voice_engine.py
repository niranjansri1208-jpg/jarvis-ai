"""Real-time Voice Engine: Microphone capture, wake word ('Hey Jarvis'), continuous mode, STT, British Male TTS (en-GB-RyanNeural + SAPI5 fallback), and barge-in."""

from __future__ import annotations

import asyncio
import io
import os
import queue
import tempfile
import threading
import time
import wave
from dataclasses import dataclass
from typing import Any, Callable, Optional

import numpy as np

from jarvis.config import ConfigManager
from jarvis.core.security import StarkSecurityProtocol
from jarvis.core.tts_providers import (
    FishAudioTTSProvider,
    GeminiTTSProvider,
    OpenAITTSProvider,
    SynthesisResult,
    split_text_for_tts,
)

try:
    import sounddevice as sd  # type: ignore
except ImportError:
    sd = None  # type: ignore

try:
    import speech_recognition as sr  # type: ignore
except ImportError:
    sr = None  # type: ignore

try:
    import pyttsx3  # type: ignore
except ImportError:
    pyttsx3 = None  # type: ignore

try:
    import edge_tts  # type: ignore
except ImportError:
    edge_tts = None  # type: ignore


SAMPLE_RATE = 16000
CHANNELS = 1
BLOCK_SIZE = 1024  # ~64ms chunks at 16kHz
PREFERRED_MALE_SAPI5 = ("george", "david", "ravi", "prabhat", "mark", "daniel", "james", "richard", "ryan", "male")


@dataclass
class MicDevice:
    index: int
    name: str
    max_input_channels: int


def list_microphones() -> list[MicDevice]:
    """List available input microphones on the machine."""
    devices: list[MicDevice] = []
    if sd is None:
        return devices
    try:
        for idx, dev in enumerate(sd.query_devices()):
            if dev.get("max_input_channels", 0) > 0:
                devices.append(
                    MicDevice(
                        index=idx,
                        name=str(dev.get("name", f"Microphone {idx}")),
                        max_input_channels=int(dev.get("max_input_channels", 1)),
                    )
                )
    except Exception:
        pass
    return devices


def compute_rms(pcm_chunk: np.ndarray) -> float:
    """Compute normalized Root-Mean-Square amplitude in [0.0, 1.0]."""
    if pcm_chunk.size == 0:
        return 0.0
    arr = pcm_chunk.astype(np.float32)
    if arr.dtype == np.float32 and np.max(np.abs(arr)) > 1.5:
        arr = arr / 32768.0
    rms = float(np.sqrt(np.mean(np.square(arr))))
    return min(1.0, max(0.0, rms))




class ClapDetector:
    """Real-time acoustic hand-clap detector for hands-free J.A.R.V.I.S. wake-up.

    Detects sharp high-crest transient impulses (hand claps) while rejecting normal speech:
    - Single clap: arms a 4.5-second priority listening window (ready for "wake up jarvis")
    - Double clap (2 claps within 0.15s - 0.95s): wakes J.A.R.V.I.S. immediately
    """

    def __init__(
        self,
        peak_threshold: float = 0.11,
        crest_threshold: float = 2.2,
        min_gap_sec: float = 0.11,
        double_clap_window_sec: float = 1.15,
    ) -> None:
        self.peak_threshold = peak_threshold
        self.crest_threshold = crest_threshold
        self.min_gap_sec = min_gap_sec
        self.double_clap_window_sec = double_clap_window_sec
        self._last_clap_ts: float = 0.0
        self._clap_armed_until: float = 0.0

    @property
    def is_armed(self) -> bool:
        return time.monotonic() < self._clap_armed_until

    def process_chunk(self, pcm_chunk: np.ndarray, now: Optional[float] = None) -> str:
        """Analyze a PCM float32 chunk. Returns 'double_clap', 'single_clap', or ''."""
        if pcm_chunk.size == 0:
            return ""
        arr = pcm_chunk.astype(np.float32)
        if float(np.max(np.abs(arr))) > 1.5:
            arr = arr / 32768.0
        peak = float(np.max(np.abs(arr)))
        if peak < self.peak_threshold:
            return ""
        rms = float(np.sqrt(np.mean(np.square(arr)))) + 1e-6
        crest = peak / rms
        if crest < self.crest_threshold:
            return ""

        ts = time.monotonic() if now is None else now
        gap = ts - self._last_clap_ts
        if gap < self.min_gap_sec:
            return ""

        is_double = self._last_clap_ts > 0.0 and gap <= self.double_clap_window_sec
        self._last_clap_ts = ts
        self._clap_armed_until = ts + 4.5
        if is_double:
            self._last_clap_ts = 0.0
            return "double_clap"
        return "single_clap"


def contains_wake_word(transcript: str, wake_word: str = "hey jarvis") -> tuple[bool, str]:
    """Check if transcript contains the wake word and return (matched, stripped_command)."""
    low = transcript.strip().lower()
    ww = wake_word.strip().lower()
    variants = [
        ww,
        "wake up jarvis",
        "jarvis wake up",
        "wake up daddy's home",
        "daddy's home",
        "daddys home",
        "hey jarvis",
        "hi jarvis",
        "ok jarvis",
        "hello jarvis",
        "jarvis",
        "jervis",
        "jarvish",
        "hey service",
        "எழுந்திரு ஜார்விஸ்",
        "ஜார்விஸ்",
        "ஹே ஜார்விஸ்",
    ]
    for v in variants:
        if v and v in low:
            idx = low.find(v)
            remainder = transcript[idx + len(v) :].strip(" ,.!?:;-")
            return True, remainder
    return False, transcript.strip()


def pcm_float_to_wav_bytes(samples: np.ndarray, sample_rate: int = SAMPLE_RATE) -> bytes:
    """Convert float32 [-1, 1] mono audio samples into 16-bit PCM WAV bytes."""
    clipped = np.clip(samples, -1.0, 1.0)
    int16_data = (clipped * 32767.0).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(int16_data.tobytes())
    return buf.getvalue()


def select_male_sapi5_voice(voices: list[Any]) -> Optional[str]:
    """Pick a preferred Windows SAPI5 male voice (David / Ravi / George) if present."""
    for pref in PREFERRED_MALE_SAPI5:
        for v in voices:
            name = str(getattr(v, "name", "")).lower()
            vid = str(getattr(v, "id", "")).lower()
            if pref in name or pref in vid:
                return str(getattr(v, "id", ""))
    return None


class SpeechSynthesizer:
    """Multi-provider interruptible TTS engine (Fish Audio, Edge TTS, OpenAI TTS, Gemini TTS, SAPI5).

    Features:
    - Live provider switching without restarting J.A.R.V.I.S.
    - Sentence-boundary chunking for long text
    - Sequential, non-overlapping audio playback with instant barge-in interruption
    - Automatic fallback chain on missing keys, timeouts, or network outages
    """

    def __init__(self, config: ConfigManager, security: Optional[StarkSecurityProtocol] = None) -> None:
        self.config = config
        self.security = security or StarkSecurityProtocol()
        self._lock = threading.Lock()
        self._play_lock = threading.Lock()
        self._speaking = threading.Event()
        self._stop_requested = threading.Event()
        self._speech_gen = 0
        self._engine: Any = None
        self.last_provider_used: str = ""
        self.last_error: str = ""

        self.fish_provider = FishAudioTTSProvider(config)
        self.openai_provider = OpenAITTSProvider(config)
        self.gemini_provider = GeminiTTSProvider(config)

    @property
    def is_speaking(self) -> bool:
        return self._speaking.is_set()

    def stop(self) -> None:
        """Immediately interrupt active speech output and cancel queued chunks."""
        self._stop_requested.set()
        with self._lock:
            self._speech_gen += 1
            if self._engine is not None:
                try:
                    self._engine.stop()
                except Exception:
                    pass
        self._speaking.clear()

    def _build_provider_chain(self, primary_override: Optional[str] = None) -> list[str]:
        s = self.config.settings
        primary = (primary_override or s.tts_engine or "edge-tts").strip().lower()
        fallback = (getattr(s, "tts_fallback_engine", "pyttsx3") or "pyttsx3").strip().lower()
        chain: list[str] = []
        for p in (primary, fallback, "edge-tts", "pyttsx3"):
            if p and p not in chain:
                chain.append(p)
        return chain

    def synthesize_chunk(self, text: str, provider: str, language: str = "en") -> SynthesisResult:
        """Generate audio bytes for a single text chunk using the specified provider."""
        prov = provider.strip().lower()
        if prov == "fish-audio":
            return self.fish_provider.synthesize(text)
        if prov == "openai-tts":
            return self.openai_provider.synthesize(text)
        if prov == "gemini-tts":
            return self.gemini_provider.synthesize(text)
        if prov == "edge-tts":
            if edge_tts is None:
                return SynthesisResult(ok=False, provider="edge-tts", error="edge-tts library not installed.")
            voice = (
                self.config.settings.tts_voice_ta
                if language == "ta"
                else self.config.settings.tts_voice_en
            ) or "en-GB-RyanNeural"
            tmp_path = ""
            try:
                with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf:
                    tmp_path = tf.name

                async def _gen() -> None:
                    comm = edge_tts.Communicate(text, voice, rate="+12%")
                    await comm.save(tmp_path)

                asyncio.run(_gen())
                audio_bytes = open(tmp_path, "rb").read()
                if not audio_bytes:
                    return SynthesisResult(ok=False, provider="edge-tts", error="Edge TTS returned empty audio.")
                return SynthesisResult(ok=True, audio_bytes=audio_bytes, audio_format="mp3", provider="edge-tts")
            except Exception as exc:
                return SynthesisResult(ok=False, provider="edge-tts", error=f"Edge TTS error: {exc}")
            finally:
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
        return SynthesisResult(ok=False, provider=prov, error=f"Unsupported synthesis provider '{prov}'.")

    def _play_audio_bytes(self, audio_bytes: bytes, audio_format: str = "mp3", gen_token: Optional[int] = None) -> bool:
        """Save generated audio to a temporary file and play it synchronously with instant stop() support."""
        if not audio_bytes or self._stop_requested.is_set():
            return False
        if gen_token is not None and gen_token != self._speech_gen:
            return False

        suffix = ".wav" if audio_format == "wav" else ".mp3"
        tmp_path = ""
        try:
            with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
                tf.write(audio_bytes)
                tmp_path = tf.name

            if self._stop_requested.is_set():
                return False

            if os.name == "nt":
                import ctypes

                winmm = ctypes.windll.winmm
                alias = f"jarvis_tts_{int(time.time() * 1000) % 100000}"
                buf = ctypes.create_unicode_buffer(128)
                mci_type = "waveaudio" if suffix == ".wav" else "mpegvideo"
                winmm.mciSendStringW(f'open "{tmp_path}" type {mci_type} alias {alias}', None, 0, None)
                winmm.mciSendStringW(f"play {alias}", None, 0, None)
                try:
                    while not self._stop_requested.is_set():
                        if gen_token is not None and gen_token != self._speech_gen:
                            break
                        winmm.mciSendStringW(f"status {alias} mode", buf, 128, None)
                        if buf.value.lower() != "playing":
                            break
                        time.sleep(0.035)
                finally:
                    winmm.mciSendStringW(f"stop {alias}", None, 0, None)
                    winmm.mciSendStringW(f"close {alias}", None, 0, None)
                return True
            return True
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass

    def speak(
        self,
        text: str,
        language: str = "en",
        on_start: Optional[Callable[[], None]] = None,
        on_finish: Optional[Callable[[], None]] = None,
    ) -> None:
        """Speak sanitized text sequentially without overlapping audio, supporting fallback & instant stop()."""
        cleaned = self.security.sanitize_for_speech(text)
        if not cleaned:
            return

        with self._play_lock:
            self._stop_requested.clear()
            with self._lock:
                self._speech_gen += 1
                my_gen = self._speech_gen
            self._speaking.set()
            if on_start:
                on_start()

            try:
                chunks = split_text_for_tts(cleaned, max_chars=420)
                chain = self._build_provider_chain()
                for chunk in chunks:
                    if self._stop_requested.is_set() or my_gen != self._speech_gen:
                        break
                    spoken = False
                    for prov in chain:
                        if self._stop_requested.is_set() or my_gen != self._speech_gen:
                            break
                        if prov == "pyttsx3":
                            self._speak_pyttsx3(chunk)
                            self.last_provider_used = "pyttsx3"
                            spoken = True
                            break
                        res = self.synthesize_chunk(chunk, prov, language=language)
                        if res.ok and res.audio_bytes:
                            self.last_provider_used = prov
                            self.last_error = ""
                            self._play_audio_bytes(res.audio_bytes, res.audio_format, gen_token=my_gen)
                            spoken = True
                            break
                        self.last_error = res.error
                    if not spoken and not self._stop_requested.is_set():
                        self._speak_pyttsx3(chunk)
                        self.last_provider_used = "pyttsx3"
            finally:
                self._speaking.clear()
                if on_finish:
                    on_finish()

    def test_provider_speech(
        self,
        provider: Optional[str] = None,
        sample_text: str = "J.A.R.V.I.S. voice engine calibration complete, sir.",
    ) -> tuple[bool, str]:
        """Test a specific TTS provider (connection + synthesis + playback) without falling back silently."""
        prov = (provider or self.config.settings.tts_engine or "edge-tts").strip().lower()
        if prov == "pyttsx3":
            if pyttsx3 is None:
                return False, "pyttsx3 is not installed."
            self._speak_pyttsx3(sample_text)
            self.last_provider_used = "pyttsx3"
            return True, "Connected — Local System TTS (pyttsx3) spoke test phrase."

        res = self.synthesize_chunk(sample_text, prov, language="en")
        if not res.ok:
            self.last_error = res.error
            return False, res.error

        with self._play_lock:
            self._stop_requested.clear()
            with self._lock:
                self._speech_gen += 1
                my_gen = self._speech_gen
            self._play_audio_bytes(res.audio_bytes, res.audio_format, gen_token=my_gen)
        self.last_provider_used = prov
        self.last_error = ""
        return True, f"Connected — {prov} generated {len(res.audio_bytes):,} bytes of audio."

    def _speak_pyttsx3(self, text: str) -> None:
        if pyttsx3 is None:
            return
        try:
            engine = pyttsx3.init()
            with self._lock:
                self._engine = engine
            voices = engine.getProperty("voices") or []
            male_id = select_male_sapi5_voice(voices)
            if male_id:
                engine.setProperty("voice", male_id)
            engine.setProperty("rate", int(self.config.settings.tts_rate))
            engine.setProperty("volume", float(self.config.settings.tts_volume))
            if self._stop_requested.is_set():
                return
            engine.say(text)
            engine.runAndWait()
        except Exception:
            pass
        finally:
            with self._lock:
                self._engine = None


class VoiceEngine:
    """Real-time microphone listener with wake word, continuous mode, VAD, STT, and barge-in."""

    def __init__(
        self,
        config: ConfigManager,
        on_transcript: Callable[[str], None],
        on_level: Callable[[float], None],
        on_state: Callable[[str], None],
        on_error: Callable[[str], None],
        security: Optional[StarkSecurityProtocol] = None,
        on_wake: Optional[Callable[[], None]] = None,
    ) -> None:
        self.config = config
        self.on_transcript = on_transcript
        self.on_level = on_level
        self.on_state = on_state
        self.on_error = on_error
        self.on_wake = on_wake

        self.tts = SpeechSynthesizer(config, security=security)
        self._running = threading.Event()
        self._muted = threading.Event()
        self._force_listen = threading.Event()
        self._audio_queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=128)
        self._worker_thread: Optional[threading.Thread] = None
        self._stream: Any = None
        self._continuous_until: float = 0.0
        self._barge_in_hits: int = 0
        self._clap_detector = ClapDetector()
        self.latest_level: float = 0.0
        self._speech_queue: queue.Queue[tuple[str, str]] = queue.Queue(maxsize=16)
        self._last_queued_text: str = ""
        self._last_queued_at: float = 0.0
        self._speech_worker = threading.Thread(target=self._speech_worker_loop, daemon=True)
        self._speech_worker.start()

    @property
    def is_running(self) -> bool:
        return self._running.is_set()

    @property
    def is_muted(self) -> bool:
        return self._muted.is_set()

    def set_muted(self, muted: bool) -> None:
        if muted:
            self._muted.set()
            self.on_state("MUTED")
        else:
            self._muted.clear()
            self.on_state("STANDBY")

    def trigger_manual_listen(self) -> None:
        if self.tts.is_speaking:
            self.interrupt_speech()
        self._continuous_until = time.monotonic() + max(15, self.config.settings.continuous_timeout_sec)
        self._force_listen.set()
        self.on_state("LISTENING")

    def _drain_speech_queue(self) -> None:
        while not self._speech_queue.empty():
            try:
                self._speech_queue.get_nowait()
            except queue.Empty:
                break

    def interrupt_speech(self) -> None:
        self._drain_speech_queue()
        self.tts.stop()
        self._continuous_until = time.monotonic() + self.config.settings.continuous_timeout_sec
        self.on_state("LISTENING")

    def _speech_worker_loop(self) -> None:
        while True:
            text, language = self._speech_queue.get()
            try:
                self.tts.speak(
                    text,
                    language=language,
                    on_start=lambda: self.on_state("SPEAKING"),
                    on_finish=lambda: self.on_state(
                        "LISTENING"
                        if self.config.settings.continuous_mode and time.monotonic() < self._continuous_until
                        else "STANDBY"
                    ),
                )
            except Exception:
                pass

    def speak_async(self, text: str, language: str = "en") -> None:
        cleaned = (text or "").strip()
        if not cleaned:
            return
        now = time.monotonic()
        if cleaned == self._last_queued_text and (now - self._last_queued_at) < 1.5:
            return
        self._last_queued_text = cleaned
        self._last_queued_at = now
        try:
            self._speech_queue.put_nowait((cleaned, language))
        except queue.Full:
            self._drain_speech_queue()
            self._speech_queue.put_nowait((cleaned, language))

    def start(self) -> bool:
        if self._running.is_set():
            return True
        if sd is None:
            self.on_error(
                "Microphone library 'sounddevice' is not installed. Run `pip install -r requirements.txt`."
            )
            return False
        if sr is None:
            self.on_error(
                "Speech-to-text library 'SpeechRecognition' is not installed. Run `pip install -r requirements.txt`."
            )
            return False

        self._running.set()
        self._input_samplerate = SAMPLE_RATE
        dev_idx = self.config.settings.mic_device_index
        try:
            self._stream = sd.InputStream(
                samplerate=SAMPLE_RATE,
                channels=CHANNELS,
                dtype="float32",
                blocksize=BLOCK_SIZE,
                device=dev_idx,
                callback=self._audio_callback,
            )
            self._stream.start()
        except Exception as first_exc:
            # Fallback to device native sample rate (e.g. 44100/48000 Hz on Windows WASAPI/MME drivers)
            try:
                dev_info = sd.query_devices(dev_idx, "input") if dev_idx is not None else sd.query_devices(kind="input")
                native_sr = int(float(dev_info.get("default_samplerate") or 48000))
                if native_sr <= 0:
                    native_sr = 48000
                native_block = max(BLOCK_SIZE, int(round(BLOCK_SIZE * native_sr / SAMPLE_RATE)))
                self._input_samplerate = native_sr
                self._stream = sd.InputStream(
                    samplerate=native_sr,
                    channels=CHANNELS,
                    dtype="float32",
                    blocksize=native_block,
                    device=dev_idx,
                    callback=self._audio_callback,
                )
                self._stream.start()
            except Exception as exc:
                self._running.clear()
                self.on_error(
                    f"Microphone access failed ({first_exc} / {exc}). Verify Windows Settings → Privacy → Microphone "
                    "allows desktop apps, and check your input device in J.A.R.V.I.S. Settings."
                )
                return False

        self._worker_thread = threading.Thread(target=self._listen_loop, daemon=True)
        self._worker_thread.start()
        self.on_state("STANDBY")
        return True

    def stop(self) -> None:
        self._running.clear()
        self.tts.stop()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None
        if self._worker_thread is not None and self._worker_thread.is_alive():
            if threading.current_thread() is not self._worker_thread:
                self._worker_thread.join(timeout=1.0)
        self._worker_thread = None
        self.on_state("OFFLINE")

    def _audio_callback(self, indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
        if not self._running.is_set():
            return
        try:
            chunk = indata[:, 0].copy()
            in_sr = getattr(self, "_input_samplerate", SAMPLE_RATE)
            if in_sr != SAMPLE_RATE and chunk.size > 1:
                target_len = max(1, int(round(chunk.size * SAMPLE_RATE / float(in_sr))))
                x_old = np.linspace(0.0, 1.0, num=chunk.size, endpoint=False)
                x_new = np.linspace(0.0, 1.0, num=target_len, endpoint=False)
                chunk = np.interp(x_new, x_old, chunk).astype(np.float32)
            level = 0.0 if self._muted.is_set() else compute_rms(chunk)
            self.latest_level = level
        except Exception:
            return

        if self.tts.is_speaking and self.config.settings.barge_in_enabled and not self._muted.is_set():
            if level >= self.config.settings.barge_in_threshold:
                self._barge_in_hits += 1
                if self._barge_in_hits >= 4:
                    self._barge_in_hits = 0
                    threading.Thread(target=self.interrupt_speech, daemon=True).start()
            else:
                self._barge_in_hits = 0
            return

        if not self._muted.is_set():
            clap_evt = self._clap_detector.process_chunk(chunk)
            if clap_evt == "double_clap":
                self._continuous_until = time.monotonic() + max(15, self.config.settings.continuous_timeout_sec)
                self._force_listen.set()
                if self.on_wake is not None:
                    self.on_wake()
                self.on_state("LISTENING")
                self.speak_async("At your service, sir.", language="en")
            elif clap_evt == "single_clap":
                # Single clap arms priority listening window so saying "wake up jarvis" brings HUD immediately
                self._continuous_until = time.monotonic() + 8.0
                self._force_listen.set()
                self.on_state("LISTENING")
            try:
                self._audio_queue.put_nowait(chunk)
            except queue.Full:
                pass

    def _listen_loop(self) -> None:
        from collections import deque

        recognizer = sr.Recognizer()
        ambient_rms = 0.0025
        silence_blocks_limit = 9
        max_utterance_blocks = 160
        pre_roll: deque[np.ndarray] = deque(maxlen=3)

        recording: list[np.ndarray] = []
        silence_count = 0
        is_recording = False

        while self._running.is_set():
            try:
                chunk = self._audio_queue.get(timeout=0.2)
            except queue.Empty:
                continue

            if self.tts.is_speaking or self._muted.is_set():
                recording.clear()
                pre_roll.clear()
                is_recording = False
                silence_count = 0
                continue

            level = compute_rms(chunk)
            speech_threshold = max(0.0055, min(0.020, ambient_rms * 2.5))

            if level >= speech_threshold:
                if not is_recording:
                    is_recording = True
                    recording.extend(pre_roll)
                    pre_roll.clear()
                    self.on_state("LISTENING")
                recording.append(chunk)
                silence_count = 0
                if len(recording) >= max_utterance_blocks:
                    self._finalize_utterance(recognizer, recording)
                    recording.clear()
                    is_recording = False
            elif is_recording:
                recording.append(chunk)
                silence_count += 1
                if silence_count >= silence_blocks_limit:
                    self._finalize_utterance(recognizer, recording)
                    recording.clear()
                    is_recording = False
                    silence_count = 0
            else:
                pre_roll.append(chunk)
                ambient_rms = 0.92 * ambient_rms + 0.08 * min(level, 0.012)

    def _finalize_utterance(self, recognizer: Any, chunks: list[np.ndarray]) -> None:
        if len(chunks) < 3:
            self.on_state("STANDBY")
            return

        audio_np = np.concatenate(chunks)
        wav_bytes = pcm_float_to_wav_bytes(audio_np, SAMPLE_RATE)
        audio_data = sr.AudioData(wav_bytes, SAMPLE_RATE, 2)

        lang_pref = self.config.settings.language
        stt_lang = "ta-IN" if lang_pref == "ta-IN" else "en-IN"

        try:
            transcript = recognizer.recognize_google(audio_data, language=stt_lang).strip()
        except sr.UnknownValueError:
            if self._force_listen.is_set():
                self._force_listen.clear()
                self.on_error("Didn't catch that clearly, sir — please try speaking a bit closer to the mic.")
            self.on_state("STANDBY")
            return
        except sr.RequestError as exc:
            self.on_error(f"Speech recognition service unavailable: {exc}")
            self.on_state("STANDBY")
            return
        except Exception:
            self.on_state("STANDBY")
            return

        if not transcript:
            self.on_state("STANDBY")
            return

        now = time.monotonic()
        in_continuous = self.config.settings.continuous_mode and now < self._continuous_until
        manual_active = self._force_listen.is_set()
        matched_ww, stripped = contains_wake_word(transcript, self.config.settings.wake_word)

        clap_wake_phrase = self._clap_detector.is_armed and ("wake up" in transcript.lower() or "jarvis" in transcript.lower())
        if manual_active:
            self._force_listen.clear()
            self._continuous_until = now + self.config.settings.continuous_timeout_sec
            if matched_ww or clap_wake_phrase:
                if self.on_wake:
                    self.on_wake()
            if (matched_ww and not stripped) or (clap_wake_phrase and not stripped):
                self.on_state("LISTENING")
                self.speak_async("At your service, sir.", language="en")
                return
            self.on_transcript(stripped if matched_ww and stripped else transcript)
            return

        if matched_ww:
            self._continuous_until = now + self.config.settings.continuous_timeout_sec
            if self.on_wake:
                self.on_wake()
            if stripped:
                self.on_transcript(stripped)
            else:
                self.on_state("LISTENING")
                self.speak_async("At your service, sir.", language="en")
            return

        if in_continuous:
            self._continuous_until = now + self.config.settings.continuous_timeout_sec
            self.on_transcript(transcript)
            return

        self.on_state("STANDBY")
