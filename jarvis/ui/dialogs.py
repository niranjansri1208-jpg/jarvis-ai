"""Settings Dialog (9 AI Providers + Custom OpenAI-Compatible Gateway) and Security Confirmation Dialog."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from jarvis.config import HUD_TEMPLATES, PROVIDER_CATALOG, ConfigManager
from jarvis.core.ai_brain import AIBrain
from jarvis.core.tts_providers import FISH_AUDIO_MODELS, TTS_PROVIDER_CATALOG, validate_fish_voice_id
from jarvis.core.voice_engine import SpeechSynthesizer, list_microphones
from jarvis.ui.styles import HOLOGRAPHIC_QSS


class ConfirmationDialog(QDialog):
    """Explicit user permission prompt with cryptographic UI attestation before sensitive operations."""

    def __init__(
        self,
        pending_action: dict[str, Any],
        parent: QWidget | None = None,
        challenge: Any = None,
        ui_authority: Any = None,
    ) -> None:
        super().__init__(parent)
        self._challenge = challenge
        self._ui_authority = ui_authority
        self._dialog_token: Any = None
        if challenge is not None and ui_authority is not None:
            self._dialog_token = ui_authority.begin_ui_dialog_session(challenge)
        self.approval_receipt: Any = None
        self.setWindowTitle("J.A.R.V.I.S. — Security Confirmation Required")
        self.setMinimumWidth(460)
        self.setStyleSheet(HOLOGRAPHIC_QSS)

        layout = QVBoxLayout(self)
        layout.setSpacing(12)

        risk = str(pending_action.get("risk", "MEDIUM")).upper()
        risk_color = "#EF4444" if risk == "HIGH" else ("#F59E0B" if risk == "MEDIUM" else "#00F0FF")

        header = QLabel(f"SENSITIVE OPERATION DETECTED  [{risk} RISK]")
        header.setStyleSheet(f"color: {risk_color}; font-family: Consolas; font-weight: bold; font-size: 13px;")
        layout.addWidget(header)

        summary = QLabel(str(pending_action.get("summary", "Confirm action")))
        summary.setWordWrap(True)
        summary.setStyleSheet(
            "background-color: rgba(5, 16, 32, 230); border: 1px solid rgba(0,240,255,90); "
            "border-radius: 6px; padding: 10px; font-family: Consolas;"
        )
        layout.addWidget(summary)

        note = QLabel("J.A.R.V.I.S. will not proceed unless you explicitly approve this operation.")
        note.setStyleSheet("color: #94A3B8; font-size: 12px;")
        layout.addWidget(note)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        approve_btn = QPushButton("Approve & Execute")
        approve_btn.setObjectName("DangerBtn" if risk == "HIGH" else "AccentBtn")
        approve_btn.clicked.connect(self._on_approve)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(approve_btn)
        layout.addLayout(btn_row)

    def _on_approve(self) -> None:
        if self._challenge is not None and self._ui_authority is not None and self._dialog_token:
            proof = self._ui_authority.create_interaction_proof(
                self._dialog_token,
                self._challenge,
                source_widget=type(self).__name__,
            )
            self.approval_receipt = self._ui_authority.attest_from_ui_interaction(self._challenge, proof)
        self.accept()


class SettingsDialog(QDialog):
    """Full settings panel for all 9 AI providers, Voice Engine (Fish Audio / Edge / OpenAI / Gemini / SAPI5), and Google Workspace."""

    sig_speech_test_done = Signal(bool, str)

    def __init__(
        self,
        config: ConfigManager,
        brain: AIBrain,
        parent: QWidget | None = None,
        voice_engine: Any = None,
    ) -> None:
        super().__init__(parent)
        self.config = config
        self.brain = brain
        self.voice_engine = voice_engine
        self.sig_speech_test_done.connect(self._on_speech_test_done)
        self.setWindowTitle("J.A.R.V.I.S. — System Configuration")
        self.setMinimumWidth(620)
        self.setStyleSheet(HOLOGRAPHIC_QSS)

        s = self.config.settings
        root = QVBoxLayout(self)

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        # ── Tab 1: AI Brain & General ─────────────────────────────────────
        ai_tab = QWidget()
        self.form = QFormLayout(ai_tab)
        self.form.setSpacing(9)

        self.provider_combo = QComboBox()
        for key, meta in PROVIDER_CATALOG.items():
            self.provider_combo.addItem(meta["label"], key)
        idx = self.provider_combo.findData(s.ai_provider)
        if idx >= 0:
            self.provider_combo.setCurrentIndex(idx)
        self.provider_combo.currentIndexChanged.connect(self._on_provider_changed)
        self.form.addRow("AI Provider:", self.provider_combo)

        self.custom_name_label = QLabel("Custom Provider Name:")
        self.custom_name_edit = QLineEdit(s.custom_provider_name)
        self.custom_name_edit.setPlaceholderText("e.g., LM Studio, vLLM, llama.cpp, Together")
        self.form.addRow(self.custom_name_label, self.custom_name_edit)

        self.base_url_label = QLabel("Base URL:")
        self.base_url_edit = QLineEdit()
        self.base_url_edit.setPlaceholderText("e.g., http://localhost:1234/v1")
        self.form.addRow(self.base_url_label, self.base_url_edit)

        self.api_key_label = QLabel("API Key:")
        self.api_key_edit = QLineEdit()
        self.api_key_edit.setEchoMode(QLineEdit.Password)
        self.form.addRow(self.api_key_label, self.api_key_edit)

        self.model_combo = QComboBox()
        self.model_combo.setEditable(True)
        self.model_combo.setToolTip("Suggestions only — you can type any model name.")
        self.form.addRow("Model (or type any):", self.model_combo)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("Auto (Smart Model & Provider Fallback)", "auto")
        self.mode_combo.addItem("Manual (Strict Locked Model Only)", "manual")
        m_idx = self.mode_combo.findData(s.model_switch_mode)
        if m_idx >= 0:
            self.mode_combo.setCurrentIndex(m_idx)
        self.form.addRow("Model Switcher:", self.mode_combo)

        self.cloud_fallback_cb = QCheckBox("Allow Auto failover to other cloud providers (opt-in)")
        self.cloud_fallback_cb.setChecked(bool(getattr(s, "allow_cloud_fallback", False)))
        self.cloud_fallback_cb.setToolTip(
            "Disabled by default so local providers (Ollama/Custom) never silently send personal context to cloud APIs."
        )
        self.form.addRow("Cloud Failover:", self.cloud_fallback_cb)

        self.language_combo = QComboBox()
        self.language_combo.addItems(["auto", "en-IN", "ta-IN"])
        self.language_combo.setCurrentText(s.language)
        self.form.addRow("Language (EN / TA):", self.language_combo)

        self.wake_word_edit = QLineEdit(s.wake_word)
        self.form.addRow("Wake Word:", self.wake_word_edit)

        self.continuous_cb = QCheckBox("Enable continuous conversation after wake word")
        self.continuous_cb.setChecked(s.continuous_mode)
        self.form.addRow("Continuous Mode:", self.continuous_cb)

        self.barge_in_cb = QCheckBox("Interrupt J.A.R.V.I.S. automatically when you speak")
        self.barge_in_cb.setChecked(s.barge_in_enabled)
        self.form.addRow("Voice Barge-In:", self.barge_in_cb)

        self.city_edit = QLineEdit(s.default_city)
        self.form.addRow("Default Weather City:", self.city_edit)

        self.user_name_edit = QLineEdit(s.user_name)
        self.form.addRow("Address User As:", self.user_name_edit)

        g_row = QHBoxLayout()
        self.gcred_edit = QLineEdit(s.google_credentials_path)
        self.gcred_edit.setPlaceholderText("Path to Google OAuth credentials.json (for Gmail & Calendar)")
        browse_g_btn = QPushButton("Browse")
        browse_g_btn.clicked.connect(self._browse_gcred)
        connect_g_btn = QPushButton("Connect Gmail & Calendar")
        connect_g_btn.clicked.connect(self._connect_google)
        g_row.addWidget(self.gcred_edit, 1)
        g_row.addWidget(browse_g_btn)
        g_row.addWidget(connect_g_btn)
        self.form.addRow("Google Workspace:", g_row)

        self.tabs.addTab(ai_tab, "🧠 AI Brain & General")

        # ── Tab 2: Premium Voice Engine (TTS) ─────────────────────────────
        voice_tab = QWidget()
        vform = QFormLayout(voice_tab)
        vform.setSpacing(10)

        self.tts_combo = QComboBox()
        for tkey, tmeta in TTS_PROVIDER_CATALOG.items():
            self.tts_combo.addItem(tmeta["label"], tkey)
        t_idx = self.tts_combo.findData(s.tts_engine)
        if t_idx >= 0:
            self.tts_combo.setCurrentIndex(t_idx)
        self.tts_combo.currentIndexChanged.connect(self._on_tts_provider_changed)
        vform.addRow("TTS Provider:", self.tts_combo)

        self.tts_fallback_combo = QComboBox()
        for tkey, tmeta in TTS_PROVIDER_CATALOG.items():
            self.tts_fallback_combo.addItem(tmeta["label"], tkey)
        fb_idx = self.tts_fallback_combo.findData(getattr(s, "tts_fallback_engine", "pyttsx3"))
        if fb_idx >= 0:
            self.tts_fallback_combo.setCurrentIndex(fb_idx)
        vform.addRow("Fallback TTS Provider:", self.tts_fallback_combo)

        # Fish Audio Configuration
        self.fish_key_label = QLabel("Fish Audio API Key:")
        self.fish_key_edit = QLineEdit(self.config.get_api_key("fish_audio"))
        self.fish_key_edit.setEchoMode(QLineEdit.Password)
        self.fish_key_edit.setPlaceholderText("Paste Fish Audio API key (or set FISH_API_KEY env var)")
        vform.addRow(self.fish_key_label, self.fish_key_edit)

        self.fish_model_label = QLabel("Fish Audio Model:")
        self.fish_model_combo = QComboBox()
        self.fish_model_combo.addItems(list(FISH_AUDIO_MODELS))
        self.fish_model_combo.setCurrentText(getattr(s, "fish_audio_model", "s2.1-pro") or "s2.1-pro")
        vform.addRow(self.fish_model_label, self.fish_model_combo)

        self.fish_voice_label = QLabel("Fish Audio Voice ID:")
        self.fish_voice_edit = QLineEdit(getattr(s, "fish_audio_voice_id", ""))
        self.fish_voice_edit.setPlaceholderText("Optional reference_id (e.g. 9a9cf47702da476aa4629e2506d4a857)")
        vform.addRow(self.fish_voice_label, self.fish_voice_edit)

        self.fish_speed_label = QLabel("Fish Audio Speed:")
        self.fish_speed_spin = QDoubleSpinBox()
        self.fish_speed_spin.setRange(0.5, 2.0)
        self.fish_speed_spin.setSingleStep(0.1)
        self.fish_speed_spin.setValue(float(getattr(s, "fish_audio_speed", 1.0)))
        vform.addRow(self.fish_speed_label, self.fish_speed_spin)

        # Default Voice Selection (Edge / OpenAI / Gemini)
        self.voice_combo = QComboBox()
        self.voice_combo.addItems([
            "en-GB-RyanNeural",
            "en-GB-ThomasNeural",
            "en-IN-PrabhatNeural",
            "en-US-GuyNeural",
            "en-US-AndrewNeural",
        ])
        self.voice_combo.setCurrentText(s.tts_voice_en or "en-GB-RyanNeural")
        vform.addRow("Default Edge Voice:", self.voice_combo)

        self.openai_voice_combo = QComboBox()
        self.openai_voice_combo.addItems(["onyx", "echo", "alloy", "ash", "fable", "nova"])
        self.openai_voice_combo.setCurrentText(getattr(s, "openai_tts_voice", "onyx") or "onyx")
        vform.addRow("OpenAI TTS Voice:", self.openai_voice_combo)

        self.gemini_voice_combo = QComboBox()
        self.gemini_voice_combo.addItems(["Charon", "Fenrir", "Puck", "Kore", "Orus"])
        self.gemini_voice_combo.setCurrentText(getattr(s, "gemini_tts_voice", "Charon") or "Charon")
        vform.addRow("Gemini TTS Voice:", self.gemini_voice_combo)

        self.rate_spin = QSpinBox()
        self.rate_spin.setRange(110, 260)
        self.rate_spin.setValue(s.tts_rate)
        vform.addRow("Local SAPI5 Speed (WPM):", self.rate_spin)

        self.mic_combo = QComboBox()
        self.mic_combo.addItem("System Default Microphone", None)
        for dev in list_microphones():
            self.mic_combo.addItem(f"[{dev.index}] {dev.name}", dev.index)
        if s.mic_device_index is not None:
            mic_idx = self.mic_combo.findData(s.mic_device_index)
            if mic_idx >= 0:
                self.mic_combo.setCurrentIndex(mic_idx)
        vform.addRow("Microphone Device:", self.mic_combo)

        # Connection Status + Test Speech row
        status_row = QHBoxLayout()
        self.tts_status_label = QLabel("Status: Ready (click Test Speech to verify)")
        self.tts_status_label.setStyleSheet("color: #7DD3FC; font-family: Consolas; font-size: 11px;")
        self.test_speech_btn = QPushButton("🔊 Test Speech")
        self.test_speech_btn.setObjectName("AccentBtn")
        self.test_speech_btn.clicked.connect(self._test_speech)
        status_row.addWidget(self.tts_status_label, 1)
        status_row.addWidget(self.test_speech_btn)
        vform.addRow("Voice Status:", status_row)

        self.tabs.addTab(voice_tab, "🎙 Voice Engine (TTS)")

        # Sync dynamic fields on load
        self._on_provider_changed()
        self._on_tts_provider_changed()

        # Bottom Action Buttons
        btn_row = QHBoxLayout()
        test_btn = QPushButton("Test AI Connection")
        test_btn.clicked.connect(self._test_ai)
        btn_row.addWidget(test_btn)
        btn_row.addStretch()

        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save Settings")
        save_btn.setObjectName("AccentBtn")
        save_btn.clicked.connect(self._save)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(save_btn)
        root.addLayout(btn_row)

    def _current_provider(self) -> str:
        return str(self.provider_combo.currentData() or "gemini")

    def _current_tts_provider(self) -> str:
        return str(self.tts_combo.currentData() or "edge-tts")

    def _on_tts_provider_changed(self, _index: int = 0) -> None:
        is_fish = self._current_tts_provider() == "fish-audio"
        for w in (
            self.fish_key_label,
            self.fish_key_edit,
            self.fish_model_label,
            self.fish_model_combo,
            self.fish_voice_label,
            self.fish_voice_edit,
            self.fish_speed_label,
            self.fish_speed_spin,
        ):
            w.setVisible(is_fish)

    def _on_provider_changed(self, _index: int = 0) -> None:
        prov = self._current_provider()
        meta = PROVIDER_CATALOG.get(prov, PROVIDER_CATALOG["gemini"])
        s = self.config.settings

        is_custom = prov == "custom"
        is_ollama = prov == "ollama"
        self.custom_name_label.setVisible(is_custom)
        self.custom_name_edit.setVisible(is_custom)
        self.base_url_label.setVisible(is_custom or is_ollama)
        self.base_url_edit.setVisible(is_custom or is_ollama)
        if is_custom:
            self.base_url_edit.setText(s.custom_base_url)
        elif is_ollama:
            self.base_url_edit.setText(s.ollama_url)

        self.api_key_label.setVisible(not is_ollama)
        self.api_key_edit.setVisible(not is_ollama)
        if not is_ollama:
            self.api_key_edit.setText(self.config.get_api_key(prov))
            self.api_key_edit.setPlaceholderText(
                "Optional (leave empty for local servers)"
                if is_custom
                else f"Paste {meta['label']} API key (stored in Windows Credential Manager)"
            )

        self.model_combo.clear()
        self.model_combo.addItems(meta.get("suggested_models", []))
        self.model_combo.setCurrentText(s.get_model_for_provider(prov))

    def _apply_to_config(self) -> tuple[bool, str]:
        prov = self._current_provider()
        s = self.config.settings

        # Validate Fish Audio voice ID before saving
        valid_vid, clean_vid = validate_fish_voice_id(self.fish_voice_edit.text())
        if not valid_vid:
            return False, clean_vid

        s.ai_provider = prov
        s.set_model_for_provider(prov, self.model_combo.currentText().strip())
        s.model_switch_mode = str(self.mode_combo.currentData() or "auto")
        s.allow_cloud_fallback = self.cloud_fallback_cb.isChecked()

        if prov == "custom":
            s.custom_provider_name = self.custom_name_edit.text().strip() or "Custom"
            s.custom_base_url = self.base_url_edit.text().strip() or "http://localhost:1234/v1"
        elif prov == "ollama":
            s.ollama_url = self.base_url_edit.text().strip() or "http://localhost:11434"

        s.language = self.language_combo.currentText().strip()
        s.wake_word = self.wake_word_edit.text().strip() or "hey jarvis"
        s.continuous_mode = self.continuous_cb.isChecked()
        s.barge_in_enabled = self.barge_in_cb.isChecked()

        # Multi-provider TTS settings (applied live without restart)
        s.tts_engine = self._current_tts_provider()
        s.tts_fallback_engine = str(self.tts_fallback_combo.currentData() or "pyttsx3")
        s.fish_audio_model = self.fish_model_combo.currentText().strip() or "s2.1-pro"
        s.fish_audio_voice_id = clean_vid
        s.fish_audio_speed = float(self.fish_speed_spin.value())
        s.tts_voice_en = self.voice_combo.currentText().strip() or "en-GB-RyanNeural"
        s.openai_tts_voice = self.openai_voice_combo.currentText().strip() or "onyx"
        s.gemini_tts_voice = self.gemini_voice_combo.currentText().strip() or "Charon"
        s.tts_rate = int(self.rate_spin.value())
        s.mic_device_index = self.mic_combo.currentData()
        s.default_city = self.city_edit.text().strip() or "Madurai"
        s.user_name = self.user_name_edit.text().strip() or "Sir"
        s.google_credentials_path = self.gcred_edit.text().strip()

        self.config.save_settings(s)
        if self.fish_key_edit.text().strip():
            self.config.set_api_key("fish_audio", self.fish_key_edit.text())

        if prov == "ollama":
            return True, "Ollama configured (no API key needed)."
        return self.config.set_api_key(prov, self.api_key_edit.text())

    def _test_speech(self) -> None:
        ok_cfg, cfg_msg = self._apply_to_config()
        if not ok_cfg and "Invalid Fish Audio Voice ID" in cfg_msg:
            self.tts_status_label.setStyleSheet("color: #F87171; font-family: Consolas; font-size: 11px;")
            self.tts_status_label.setText(f"Error: {cfg_msg}")
            return

        prov = self._current_tts_provider()
        self.test_speech_btn.setEnabled(False)
        self.tts_status_label.setStyleSheet("color: #FBBF24; font-family: Consolas; font-size: 11px;")
        self.tts_status_label.setText(f"Testing {prov} connection & audio...")

        import threading
        from PySide6.QtCore import Signal, QTimer

        def _worker() -> None:
            synth = self.voice_engine.tts if self.voice_engine is not None else SpeechSynthesizer(self.config)
            ok, msg = synth.test_provider_speech(
                provider=prov,
                sample_text="J.A.R.V.I.S. voice engine calibration successful, sir.",
            )
            self.sig_speech_test_done.emit(bool(ok), str(msg))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_speech_test_done(self, ok: bool, msg: str) -> None:
        self.test_speech_btn.setEnabled(True)
        color = "#34D399" if ok else "#F87171"
        self.tts_status_label.setStyleSheet(f"color: {color}; font-family: Consolas; font-size: 11px;")
        self.tts_status_label.setText(msg)

    def _browse_gcred(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select Google OAuth credentials.json", "", "JSON Files (*.json)")
        if path:
            self.gcred_edit.setText(path)

    def _connect_google(self) -> None:
        self._apply_to_config()
        from jarvis.core.google_workspace import GoogleWorkspaceClient
        client = GoogleWorkspaceClient(self.config)
        ok, msg = client.connect()
        if ok:
            QMessageBox.information(self, "Google Workspace Connected", msg)
        else:
            QMessageBox.warning(self, "Google Workspace Setup", msg)

    def _test_ai(self) -> None:
        self._apply_to_config()
        ok, msg = self.brain.test_connection()
        if ok:
            QMessageBox.information(self, "AI Connection Test", msg)
        else:
            QMessageBox.warning(self, "AI Connection Test", msg)

    def _save(self) -> None:
        key_ok, key_msg = self._apply_to_config()
        if not key_ok and "Invalid Fish Audio Voice ID" in key_msg:
            QMessageBox.warning(self, "Invalid Voice ID", key_msg)
            return
        if key_ok:
            QMessageBox.information(self, "Settings Saved", f"Settings saved.\n{key_msg}")
        else:
            QMessageBox.information(self, "Settings Saved", f"Settings saved.\nNote: {key_msg}")
        self.accept()


class UITemplateDialog(QDialog):
    """Interactive J.A.R.V.I.S. UI Template Studio showing selectable HUD themes with live previews."""

    def __init__(self, current_template: str = "stark_ironman", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("J.A.R.V.I.S. — UI Template Studio")
        self.setMinimumWidth(540)
        self.setStyleSheet(HOLOGRAPHIC_QSS)
        self.selected_template = current_template

        root = QVBoxLayout(self)
        root.setSpacing(10)

        title = QLabel("SELECT J.A.R.V.I.S. HUD TEMPLATE")
        title.setStyleSheet("color: #00F0FF; font-family: Consolas; font-weight: bold; font-size: 14px; letter-spacing: 2px;")
        root.addWidget(title)

        sub = QLabel("Pick a holographic UI template below to transform your J.A.R.V.I.S. HUD immediately:")
        sub.setStyleSheet("color: #94A3B8; font-size: 12px;")
        root.addWidget(sub)

        self._cards: dict[str, QPushButton] = {}
        for key, meta in HUD_TEMPLATES.items():
            is_active = key == current_template
            btn = QPushButton(f"{'✓ ' if is_active else ''}{meta['name']}\n{meta['desc']}")
            btn.setCheckable(True)
            btn.setChecked(is_active)
            btn.setMinimumHeight(62)
            btn.setStyleSheet(
                f"QPushButton {{ text-align: left; padding: 10px 14px; background: {meta['bg']}; "
                f"color: #E6FAFC; border: 2px solid {meta['accent']}; border-left: 8px solid {meta['accent2']}; "
                f"border-radius: 8px; font-size: 12px; }}"
                f"QPushButton:checked {{ border: 2px solid #FFFFFF; border-left: 10px solid {meta['accent']}; "
                f"background: rgba(0, 240, 255, 38); }}"
            )
            btn.clicked.connect(lambda _checked=False, k=key: self._select(k))
            self._cards[key] = btn
            root.addWidget(btn)

        row = QHBoxLayout()
        row.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        apply_btn = QPushButton("Apply Template")
        apply_btn.setObjectName("AccentBtn")
        apply_btn.clicked.connect(self.accept)
        row.addWidget(cancel_btn)
        row.addWidget(apply_btn)
        root.addLayout(row)

    def _select(self, key: str) -> None:
        self.selected_template = key
        for k, b in self._cards.items():
            meta = HUD_TEMPLATES[k]
            b.setChecked(k == key)
            b.setText(f"{'✓ ' if k == key else ''}{meta['name']}\n{meta['desc']}")


class VisionMonitorDialog(QDialog):
    """Interactive Computer Vision Monitor: Live Screen/Webcam preview, OCR, and UI Element Locator."""

    def __init__(self, vision: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.vision = vision
        self.setWindowTitle("J.A.R.V.I.S. — Computer Vision Monitor")
        self.setMinimumSize(720, 560)
        self.setStyleSheet(HOLOGRAPHIC_QSS)

        from PySide6.QtGui import QPixmap

        self._QPixmap = QPixmap
        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        title = QLabel("COMPUTER VISION — SCREEN, WEBCAM, OCR & UI GROUNDING")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        self.preview_label = QLabel("Click 'Capture Screen' or 'Capture Camera' to acquire a visual frame.")
        self.preview_label.setAlignment(Qt.AlignCenter)
        self.preview_label.setMinimumHeight(280)
        self.preview_label.setStyleSheet(
            "background: #040B14; border: 1px solid #164863; border-radius: 6px; color: #7CC8E8; padding: 8px;"
        )
        layout.addWidget(self.preview_label, 3)

        btn_row = QHBoxLayout()
        screen_btn = QPushButton("🖥 Inspect Screen")
        screen_btn.setObjectName("AccentBtn")
        screen_btn.clicked.connect(self._on_inspect_screen)
        cam_btn = QPushButton("📷 Inspect Camera")
        cam_btn.clicked.connect(self._on_inspect_camera)
        ocr_btn = QPushButton("🔤 Read Text (OCR)")
        ocr_btn.clicked.connect(self._on_ocr)
        btn_row.addWidget(screen_btn)
        btn_row.addWidget(cam_btn)
        btn_row.addWidget(ocr_btn)
        layout.addLayout(btn_row)

        prompt_row = QHBoxLayout()
        self.prompt_edit = QLineEdit()
        self.prompt_edit.setPlaceholderText("Ask about screen/camera OR enter a UI element to locate (e.g. 'Search bar')")
        locate_btn = QPushButton("🎯 Locate UI Element")
        locate_btn.clicked.connect(self._on_locate_ui)
        prompt_row.addWidget(self.prompt_edit, 1)
        prompt_row.addWidget(locate_btn)
        layout.addLayout(prompt_row)

        from PySide6.QtWidgets import QTextEdit

        self.output_box = QTextEdit()
        self.output_box.setReadOnly(True)
        self.output_box.setMaximumHeight(130)
        self.output_box.setPlaceholderText("Computer vision analysis and pixel coordinates will appear here...")
        layout.addWidget(self.output_box, 1)

    def _show_snapshot(self, path: str) -> None:
        if path and Path(path).exists():
            pix = self._QPixmap(path)
            if not pix.isNull():
                self.preview_label.setPixmap(
                    pix.scaled(self.preview_label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
                )

    def _on_inspect_screen(self) -> None:
        q = self.prompt_edit.text().strip() or "What is currently on my screen?"
        res = self.vision.inspect_screen(q)
        self._show_snapshot(res.snapshot_path)
        self.output_box.setPlainText(res.message)

    def _on_inspect_camera(self) -> None:
        q = self.prompt_edit.text().strip() or "What do you see on the camera?"
        res = self.vision.inspect_camera(q)
        self._show_snapshot(res.snapshot_path)
        self.output_box.setPlainText(res.message)

    def _on_ocr(self) -> None:
        res = self.vision.extract_screen_text()
        self._show_snapshot(res.snapshot_path)
        self.output_box.setPlainText(res.message)

    def _on_locate_ui(self) -> None:
        target = self.prompt_edit.text().strip()
        if not target:
            self.output_box.setPlainText("Enter the UI button, icon, or input box name to locate on screen.")
            return
        res = self.vision.locate_ui_element(target)
        self._show_snapshot(res.snapshot_path)
        self.output_box.setPlainText(res.message)


class AutonomousMissionDialog(QDialog):
    """Production J.A.R.V.I.S. 2.1 Autonomous Mission Control with Qt signals, Pause/Resume/Cancel/E-Stop, & Audit History."""

    def __init__(self, router: Any, parent: QWidget | None = None, ui_authority: Any = None) -> None:
        super().__init__(parent)
        self.router = router
        self._ui_authority = ui_authority
        self.setWindowTitle("J.A.R.V.I.S. 2.4 — Autonomous Mission Control")
        self.setMinimumSize(720, 560)
        self.setStyleSheet(HOLOGRAPHIC_QSS)

        from PySide6.QtCore import QObject, Signal
        from PySide6.QtWidgets import QTextEdit

        class _MissionSignalBridge(QObject):
            status_updated = Signal(object)
            step_logged = Signal(str)
            mission_finished = Signal(str)
            approval_requested = Signal(object, object, object, object)

        self._bridge = _MissionSignalBridge(self)
        self._bridge.status_updated.connect(self._on_status_snapshot)
        self._bridge.step_logged.connect(self._append_log)
        self._bridge.mission_finished.connect(self._finish)
        self._bridge.approval_requested.connect(self._on_approval_requested)
        self._closing = False
        self._worker_thread: Any = None
        self._pending_approval_events: list[Any] = []

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        title = QLabel("AUTONOMOUS MISSION CONTROL — MISSION / PERMISSION / VERIFICATION ENGINE")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        self.goal_edit = QLineEdit()
        self.goal_edit.setPlaceholderText("Enter immutable mission goal (e.g. 'Check weather in Madurai and add a study task')")
        layout.addWidget(self.goal_edit)

        self.visual_gui_cb = QCheckBox("Enable Vision + GUI Screen Operator (Observe -> Permission -> Act -> Verify)")
        self.visual_gui_cb.setChecked(False)
        layout.addWidget(self.visual_gui_cb)

        # Structured Live Mission Status Grid (updated exclusively via Qt signals)
        status_form = QFormLayout()
        status_form.setSpacing(4)
        self.lbl_mission_id = QLabel("—")
        self.lbl_state = QLabel("IDLE")
        self.lbl_state.setStyleSheet("color: #00F0FF; font-weight: bold;")
        self.lbl_current_act = QLabel("—")
        self.lbl_proposed_act = QLabel("—")
        self.lbl_risk = QLabel("LOW")
        self.lbl_exec_res = QLabel("—")
        self.lbl_ver_res = QLabel("—")
        self.lbl_err_cancel = QLabel("None")
        self.lbl_goal = QLabel("—")
        status_form.addRow("Mission ID:", self.lbl_mission_id)
        status_form.addRow("Mission Goal:", self.lbl_goal)
        status_form.addRow("Current State:", self.lbl_state)
        status_form.addRow("Current Action:", self.lbl_current_act)
        status_form.addRow("Proposed Action:", self.lbl_proposed_act)
        status_form.addRow("Risk Classification:", self.lbl_risk)
        status_form.addRow("Execution Result:", self.lbl_exec_res)
        status_form.addRow("Verification Result:", self.lbl_ver_res)
        status_form.addRow("Error / Cancel Status:", self.lbl_err_cancel)
        layout.addLayout(status_form)

        # Controls: Launch | Pause | Resume | Cancel | Emergency Stop | View Action History
        btn_row = QHBoxLayout()
        self.run_btn = QPushButton("▶ Launch")
        self.run_btn.setObjectName("AccentBtn")
        self.run_btn.clicked.connect(self._launch)
        self.pause_btn = QPushButton("⏸ Pause")
        self.pause_btn.clicked.connect(self._pause)
        self.resume_btn = QPushButton("▶ Resume")
        self.resume_btn.clicked.connect(self._resume)
        self.cancel_btn = QPushButton("✖ Cancel")
        self.cancel_btn.clicked.connect(self._cancel)
        self.stop_btn = QPushButton("🛑 E-STOP")
        self.stop_btn.setObjectName("DangerBtn")
        self.stop_btn.clicked.connect(self._emergency_stop)
        self.hist_btn = QPushButton("📜 Action History")
        self.hist_btn.clicked.connect(self._view_history)
        for b in (self.run_btn, self.pause_btn, self.resume_btn, self.cancel_btn, self.stop_btn, self.hist_btn):
            btn_row.addWidget(b)
        layout.addLayout(btn_row)

        self.log_box = QTextEdit()
        self.log_box.setReadOnly(True)
        self.log_box.setPlaceholderText("Verified step-by-step autonomous audit log...")
        layout.addWidget(self.log_box, 1)

    def _on_status_snapshot(self, snap: Any) -> None:
        self.lbl_mission_id.setText(snap.mission_id or "—")
        self.lbl_state.setText(snap.state or "IDLE")
        self.lbl_current_act.setText(snap.current_action or "—")
        self.lbl_proposed_act.setText((snap.proposed_action or "—")[:110])
        self.lbl_risk.setText(f"{snap.risk_level}{' (APPROVAL REQ)' if snap.approval_required else ''}")
        self.lbl_exec_res.setText((snap.execution_result or "—")[:110])
        ver_txt = snap.verification_result or "—"
        self.lbl_ver_res.setText(ver_txt)
        if ver_txt == "VERIFIED":
            self.lbl_ver_res.setStyleSheet("color: #34D399; font-weight: bold;")
        elif ver_txt in ("UNVERIFIED", "PENDING"):
            self.lbl_ver_res.setStyleSheet("color: #FBBF24; font-weight: bold;")
        elif ver_txt == "FAILED":
            self.lbl_ver_res.setStyleSheet("color: #F87171; font-weight: bold;")
        if snap.cancelled:
            self.lbl_err_cancel.setText(f"CANCELLED: {snap.cancel_reason}")
        elif snap.error_detail:
            self.lbl_err_cancel.setText(snap.error_detail[:120])
        else:
            self.lbl_err_cancel.setText("None")

    def _append_log(self, line: str) -> None:
        self.log_box.append(line)

    def _launch(self) -> None:
        goal = self.goal_edit.text().strip()
        if not goal:
            self.log_box.append("Enter a mission goal first, sir.")
            return
        self.log_box.clear()
        self.lbl_goal.setText(goal)
        self.log_box.append(f"Mission started: {goal}")
        self.run_btn.setEnabled(False)
        use_visual = self.visual_gui_cb.isChecked()

        import threading

        def _request_user_approval(item: Any, challenge: Any = None) -> Any:
            if self._closing or challenge is None or self._ui_authority is None:
                return None
            ev = threading.Event()
            box: dict[str, Any] = {"receipt": None}
            self._pending_approval_events.append(ev)
            try:
                self._bridge.approval_requested.emit(item, challenge, ev, box)
                ev.wait(timeout=60.0)
                return box["receipt"] if not self._closing else None
            finally:
                if ev in self._pending_approval_events:
                    self._pending_approval_events.remove(ev)

        def _safe_step(line: str) -> None:
            if not self._closing:
                self._bridge.step_logged.emit(line)

        def _safe_status(snap: Any) -> None:
            if not self._closing:
                self._bridge.status_updated.emit(snap)

        def _run() -> None:
            try:
                if use_visual:
                    rep = self.router.autonomous.execute_visual_goal(
                        goal=goal,
                        vision=self.router.vision,
                        step_runner=lambda cmd: self.router._dispatch(cmd, "en"),
                        allow_gui_actions=True,
                        approval_callback=_request_user_approval,
                        on_step=_safe_step,
                        on_status=_safe_status,
                    )
                else:
                    rep = self.router.autonomous.execute_goal(
                        goal=goal,
                        step_runner=lambda cmd: self.router._dispatch(cmd, "en"),
                        approval_callback=_request_user_approval,
                        on_step=_safe_step,
                        on_status=_safe_status,
                    )
                summary = rep.summary
            except Exception as exc:
                summary = f"Autonomous mission error: {exc}"
            if not self._closing:
                self._bridge.mission_finished.emit(summary)

        self._worker_thread = threading.Thread(target=_run, name="jarvis-mission-dialog-worker", daemon=True)
        self._worker_thread.start()

    def _on_approval_requested(self, item: Any, challenge: Any, ev: Any, box: dict[str, Any]) -> None:
        import json as _json
        pending = {
            "risk": item.risk_level.value,
            "summary": f"{item.action_type} ({item.action_id}): {_json.dumps(item.arguments)}",
        }
        dlg = ConfirmationDialog(pending, self, challenge=challenge, ui_authority=self._ui_authority)
        if dlg.exec():
            box["receipt"] = dlg.approval_receipt
        ev.set()

    def _finish(self, summary: str) -> None:
        self.log_box.append(summary)
        self.run_btn.setEnabled(True)

    def _pause(self) -> None:
        active = self.router.autonomous.missions.get_active_desktop_mission()
        if active and self.router.autonomous.missions.pause_mission(active.mission_id):
            self.log_box.append(f"⏸ Paused mission {active.mission_id}.")

    def _resume(self) -> None:
        active = self.router.autonomous.missions.get_active_desktop_mission()
        if active and self.router.autonomous.missions.resume_mission(active.mission_id):
            self.log_box.append(f"▶ Resumed mission {active.mission_id}.")

    def _cancel(self) -> None:
        active = self.router.autonomous.missions.get_active_desktop_mission()
        if active:
            self.router.autonomous.missions.cancel_mission(active.mission_id, "Cancelled by user in Mission Control")
            self.log_box.append(f"✖ Cancelled mission {active.mission_id}.")

    def closeEvent(self, event: Any) -> None:  # type: ignore[override]
        self._closing = True
        for ev in list(self._pending_approval_events):
            ev.set()
        active = self.router.autonomous.missions.get_active_desktop_mission()
        if active is not None:
            self.router.autonomous.missions.cancel_mission(active.mission_id, "Mission Control dialog closed")
        super().closeEvent(event)

    def _emergency_stop(self) -> None:
        cnt = self.router.autonomous.request_stop("Emergency Stop pressed in Mission Control")
        self.log_box.append(f"🛑 Emergency stop signal sent ({cnt} mission(s) halted).")

    def _view_history(self) -> None:
        mid = self.lbl_mission_id.text().strip()
        if not mid or mid == "—":
            self.log_box.append("No mission history recorded yet.")
            return
        hist = self.router.autonomous.missions.get_history(mid)
        if not hist:
            self.log_box.append(f"No action records for {mid}.")
            return
        self.log_box.append(f"=== Action Audit History ({mid}) ===")
        for h in hist:
            self.log_box.append(f"[{h.timestamp}] {h.action_id} {h.action_type} ({h.risk_level}) -> {h.status.value} | Verify: {h.verification_status}")


class AlbumSheetBuilderDialog(QDialog):
    """Pro Photoshop Album Sheet Studio: PSD template auto-clip, Layered Pro PSD builder (no template needed),
    and Instant 300 DPI Studio Spread JPG with bokeh backdrops & Gaussian shadows."""

    def __init__(self, photoshop_studio: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.photoshop = photoshop_studio
        self.selected_photos: list[str] = []
        self.setWindowTitle("J.A.R.V.I.S. — Pro Photoshop Album Sheet Studio")
        self.setMinimumSize(720, 560)
        self.setStyleSheet(HOLOGRAPHIC_QSS)

        layout = QVBoxLayout(self)
        layout.setSpacing(10)

        title = QLabel("PRO PHOTOSHOP ALBUM SHEET STUDIO (KARIZMA / CANVERA / 300 DPI)")
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        form = QFormLayout()
        form.setSpacing(8)

        # 1. Optional Custom PSD Template Picker
        psd_row = QHBoxLayout()
        self.psd_edit = QLineEdit()
        self.psd_edit.setPlaceholderText("Optional: pick your own Album Template (.psd / .psb)")
        psd_btn = QPushButton("Browse PSD")
        psd_btn.clicked.connect(self._browse_psd)
        psd_row.addWidget(self.psd_edit, 1)
        psd_row.addWidget(psd_btn)
        form.addRow("Custom PSD Template:", psd_row)

        # 2. Multi-Photo Picker
        img_row = QHBoxLayout()
        self.photos_label = QLabel("No photos selected yet (up to 8 photos per spread)")
        self.photos_label.setStyleSheet("color: #93C5FD;")
        img_btn = QPushButton("Select Photos...")
        img_btn.clicked.connect(self._browse_photos)
        img_row.addWidget(self.photos_label, 1)
        img_row.addWidget(img_btn)
        form.addRow("Album Photos:", img_row)

        # 3. Spread Size & Print DPI
        size_row = QHBoxLayout()
        self.size_combo = QComboBox()
        self.size_combo.addItems(["12x36", "12x30", "12x24", "12x18", "8x12"])
        self.dpi_combo = QComboBox()
        self.dpi_combo.addItem("300 DPI (Print-Ready Lab)", 300)
        self.dpi_combo.addItem("150 DPI (Fast Preview)", 150)
        size_row.addWidget(self.size_combo, 1)
        size_row.addWidget(self.dpi_combo, 1)
        form.addRow("Spread Size & DPI:", size_row)

        # 4. Pro Editorial Layout & Studio Theme
        style_row = QHBoxLayout()
        self.layout_combo = QComboBox()
        self.layout_combo.addItem("Auto Pro Editorial (Karizma)", "auto_pro")
        self.layout_combo.addItem("Hero Center Panoramic", "hero_center")
        self.layout_combo.addItem("Classic Magazine Grid", "classic_magazine")
        self.theme_combo = QComboBox()
        self.theme_combo.addItem("Royal Gold (Wedding Studio)", "royal_gold")
        self.theme_combo.addItem("Ivory Classic (Canvera Matte)", "ivory_classic")
        self.theme_combo.addItem("Rose Blush (Romantic Wedding)", "rose_blush")
        self.theme_combo.addItem("Obsidian Modern (Editorial)", "obsidian_modern")
        self.theme_combo.addItem("Cinematic Bokeh (Photo Backdrop)", "cinematic_bokeh")
        style_row.addWidget(self.layout_combo, 1)
        style_row.addWidget(self.theme_combo, 1)
        form.addRow("Layout & Theme:", style_row)

        # 5. Title & Subtitle
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("Optional title (e.g. 'Arun & Priya — Wedding Memories')")
        form.addRow("Spread Title:", self.title_edit)

        self.subtitle_edit = QLineEdit()
        self.subtitle_edit.setPlaceholderText("Optional subtitle / date (e.g. '12 December 2026 • Madurai')")
        form.addRow("Subtitle / Date:", self.subtitle_edit)

        # 6. Pro Finishing Toggles
        opt_row = QHBoxLayout()
        self.enhance_check = QCheckBox("Pro Studio Auto Color & Sharpness Polish")
        self.enhance_check.setChecked(True)
        self.guides_check = QCheckBox("Show Print Bleed & Center-Fold Guides")
        self.guides_check.setChecked(False)
        opt_row.addWidget(self.enhance_check)
        opt_row.addWidget(self.guides_check)
        form.addRow("Finishing:", opt_row)

        layout.addLayout(form)

        btn_row = QHBoxLayout()
        pro_psd_btn = QPushButton("🎨 Build Layered Pro PSD in Photoshop")
        pro_psd_btn.setObjectName("AccentBtn")
        pro_psd_btn.clicked.connect(self._run_pro_layered_psd)
        instant_btn = QPushButton("🖼 Build Instant Pro Spread JPG")
        instant_btn.clicked.connect(self._run_instant_spread)
        psd_run_btn = QPushButton("✨ Auto-Clip into Custom PSD")
        psd_run_btn.clicked.connect(self._run_psd_automation)
        btn_row.addWidget(pro_psd_btn)
        btn_row.addWidget(instant_btn)
        btn_row.addWidget(psd_run_btn)
        layout.addLayout(btn_row)

        from PySide6.QtWidgets import QTextEdit
        self.status_box = QTextEdit()
        self.status_box.setReadOnly(True)
        self.status_box.setMaximumHeight(120)
        self.status_box.setPlaceholderText("Album sheet creation status and saved file paths will appear here...")
        layout.addWidget(self.status_box, 1)

    def _browse_psd(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Select Album PSD Template", "", "Photoshop Files (*.psd *.psb)")
        if path:
            self.psd_edit.setText(path)

    def _browse_photos(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Album Photos",
            "",
            "Images (*.jpg *.jpeg *.png *.webp *.tif *.tiff *.bmp)",
        )
        if paths:
            self.selected_photos = paths
            self.photos_label.setText(
                f"{len(paths)} photo(s) selected: " + ", ".join(Path(p).name for p in paths[:3]) + ("..." if len(paths) > 3 else "")
            )

    def _run_psd_automation(self) -> None:
        psd_path = self.psd_edit.text().strip()
        if not psd_path:
            self.status_box.setPlainText(
                "Select a custom .psd template first, or click 'Build Layered Pro PSD in Photoshop' to generate a brand-new layered PSD without a template."
            )
            return
        if not self.selected_photos:
            self.status_box.setPlainText("Select one or more photos first.")
            return
        res = self.photoshop.create_album_sheet_from_psd(psd_path, self.selected_photos, launch_photoshop=True)
        self.status_box.setPlainText(res.message)

    def _run_pro_layered_psd(self) -> None:
        if not self.selected_photos:
            self.status_box.setPlainText("Select one or more photos first.")
            return
        res = self.photoshop.create_pro_layered_psd_in_photoshop(
            self.selected_photos,
            sheet_size=self.size_combo.currentText(),
            theme=str(self.theme_combo.currentData() or "royal_gold"),
            layout_style=str(self.layout_combo.currentData() or "auto_pro"),
            title=self.title_edit.text().strip(),
            subtitle=self.subtitle_edit.text().strip(),
            dpi=int(self.dpi_combo.currentData() or 300),
            launch_photoshop=True,
        )
        self.status_box.setPlainText(res.message)

    def _run_instant_spread(self) -> None:
        if not self.selected_photos:
            self.status_box.setPlainText("Select one or more photos first.")
            return
        res = self.photoshop.create_instant_album_sheet(
            self.selected_photos,
            sheet_size=self.size_combo.currentText(),
            theme=str(self.theme_combo.currentData() or "royal_gold"),
            title=self.title_edit.text().strip(),
            open_in_photoshop=True,
            layout_style=str(self.layout_combo.currentData() or "auto_pro"),
            subtitle=self.subtitle_edit.text().strip(),
            dpi=int(self.dpi_combo.currentData() or 300),
            auto_enhance=self.enhance_check.isChecked(),
            show_guides=self.guides_check.isChecked(),
        )
        self.status_box.setPlainText(res.message)
