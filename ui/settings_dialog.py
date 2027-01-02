from __future__ import annotations

import math
import threading
import time

import sounddevice as sd
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

from core.audio_in import (
    DEFAULT_GATE_DB,
    PING_CLICKS,
    AudioIn,
    list_input_devices,
)
from core.audio_out import resolve_output_device
from core.input_calibration import NO_SIGNAL_DB, calibrate_input
from core.output_test import TONE_DURATION_SEC, latency_ms_from_samples, play_test_tone
from storage.app_storage import AppStorage
from ui.i18n import load_lang, tr
from ui.icons import icon
from ui.widgets.vu_meter_widget import VuMeterWidget

# Правка D (v3.0.0): длительность сбора RMS для авто-калибровки входа
AUTOCAL_DURATION_SEC = 5.0


def list_audio_outputs() -> list[tuple[str, str, int]]:
    """Возвращает [(device_name, hostapi, default_sr)] с приоритетом Windows WASAPI."""
    devices = sd.query_devices()
    hostapis = sd.query_hostapis()
    wasapi, others = [], []
    for dev in devices:
        if dev.get("max_output_channels", 0) < 2:
            continue
        api_idx = dev.get("hostapi")
        api_name = hostapis[api_idx]["name"] if api_idx is not None else ""
        if "WDM-KS" in api_name:
            continue
        item = (dev["name"], api_name, int(dev.get("default_samplerate", 48000)))
        if "WASAPI" in api_name:
            wasapi.append(item)
        else:
            others.append(item)
    return wasapi + others


class SettingsDialog(QDialog):
    """Окно настроек аудиовыхода и слота пользовательского банка .sf2."""

    def __init__(
        self,
        storage: AppStorage,
        current_cfg: dict,
        parent=None,
        audio_in: AudioIn | None = None,
        audio_out=None,
        midi_input=None,
    ) -> None:
        super().__init__(parent)
        self.storage = storage
        # v3.0.1: MIDI-вход (если не передан — создаём свой только для списка устройств)
        self.midi_input = midi_input
        if self.midi_input is None:
            try:
                from core.midi_input import MidiInput as _MidiInput

                self.midi_input = _MidiInput()
            except Exception:
                self.midi_input = None
        self.lang = self._read_lang()
        self.current_cfg = dict(current_cfg)
        # Правка E: AudioOut нужен только для показа задержки вывода (hw_latency_samples)
        self.audio_out = audio_out
        self.selected_device: tuple[str, str, int] | None = None
        self.installed_bank_path: str | None = None
        # Правка F: банк удалён кнопкой «Убрать банк» → MainWindow откатится на встроенный синтез
        self.bank_removed = False

        # E1: вход AudioIn (создаём свой, если не передан) + настройки входа
        self._input_cfg = self.storage.load_input_settings()
        self.audio_in = audio_in if audio_in is not None else AudioIn(gate_db=self._input_cfg["input_noise_gate_db"])
        self._input_device_name = str(self._input_cfg.get("input_device", "") or "")
        self._input_offset_ms = int(self._input_cfg.get("input_offset_ms", 0) or 0)
        # Правка B: усиление входа (дБ) — читаем из settings.json и применяем к AudioIn
        self._input_gain_db = float(self.storage.load_input_gain_db())
        try:
            self.audio_in.set_gain_db(self._input_gain_db)
        except Exception:
            pass
        self._ping_saved = False
        self._ping_was_active = False
        # Правка D: состояние авто-калибровки входа (сбор RMS по таймеру 50 мс)
        self._autocal_active = False
        self._autocal_t0 = 0.0
        self._autocal_samples: list[float] = []
        self._autocal_duration = AUTOCAL_DURATION_SEC

        self.setWindowTitle(self._dialog_title())
        self.setMinimumWidth(560)
        if parent is not None:
            self.setStyleSheet(parent.styleSheet())

        self._build_ui()

        # E1: опрос VU-метра и статуса Quick Ping Check (только пока окно открыто)
        self._input_timer = QTimer(self)
        self._input_timer.setInterval(50)
        self._input_timer.timeout.connect(self._tick_input)

        # Правка E: возврат кнопки «Тон 1 кГц» после проигрывания (один выстрел)
        self._tone_timer = QTimer(self)
        self._tone_timer.setSingleShot(True)
        self._tone_timer.timeout.connect(self._on_tone_finished)

    @staticmethod
    def _repolish(widget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

    def _read_lang(self) -> str:
        """Правка B0: язык интерфейса из storage/lang.json (как в MainWindow)."""
        try:
            lang = load_lang(self.storage.storage_dir)
        except Exception:
            lang = "ru"
        return lang if lang in ("ru", "en") else "ru"

    def _tr(self, key: str, ru_fb: str, en_fb: str) -> str:
        """Правка B0: строка диалога через ui/i18n.py; нет ключа — фолбэк по языку."""
        val = tr(self.lang, key)
        if not val or val == key:
            return ru_fb if self.lang == "ru" else en_fb
        return val

    def _dialog_title(self) -> str:
        """Правка A: заголовок окна «Аудио» / «Audio» через ui/i18n.py (ru + en)."""
        return self._tr("audio_settings_title", "Аудио", "Audio")

    def _gate_text(self, value: int) -> str:
        """Правка C: подпись порога Noise Gate с диапазоном «−70…−5 дБ»."""
        return self._tr(
            "settings_audio_gate_label",
            "Noise Gate: {0} дБ (−70…−5)",
            "Noise Gate: {0} dB (−70…−5)",
        ).format(int(value))

    def _gain_text(self, value: int) -> str:
        """Правка B: подпись усиления входа «… +6 дБ» / «… +6 dB»."""
        return self._tr(
            "settings_audio_gain_label",
            "Усиление входа (Gain): {0:+d} дБ",
            "Input gain: {0:+d} dB",
        ).format(int(value))

    def _ping_btn_text(self) -> str:
        """Надпись кнопки Quick Ping Check."""
        return self._tr("settings_audio_ping_btn", "Quick Ping Check", "Quick Ping Check")

    def _autocal_btn_text(self) -> str:
        """Правка D: надпись кнопки авто-калибровки входа."""
        return self._tr(
            "settings_audio_autocal_btn", "Авто-калибровка (5 сек)", "Auto-calibrate (5 s)"
        )

    def _section_header(self, icon_name: str, text: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(8)
        ic = QLabel()
        ic.setPixmap(icon(icon_name, "#10b981", 18).pixmap(18, 18))
        row.addWidget(ic)
        lbl = QLabel(text)
        lbl.setFont(QFont("Segoe UI", 11, QFont.Bold))
        row.addWidget(lbl, 1)
        return row

    def _build_ui(self) -> None:
        # v3.0.1: контент в QScrollArea — диалог не выше экрана (секций стало больше)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(6)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        content = QWidget()
        lay = QVBoxLayout(content)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(14)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)

        # Секция 1: Аудиовыход
        card_audio = QFrame()
        card_audio.setProperty("class", "Card")
        al = QVBoxLayout(card_audio)
        al.setContentsMargins(14, 12, 14, 12)
        al.setSpacing(8)

        al.addLayout(
            self._section_header(
                "volume",
                self._tr(
                    "settings_audio_output_label",
                    "Аудиоустройство вывода (Windows WASAPI)",
                    "Audio output device (Windows WASAPI)",
                ),
            )
        )

        self.out_combo = QComboBox()
        saved_name = self.current_cfg.get("device_name", "")
        saved_api = self.current_cfg.get("hostapi", "Windows WASAPI")
        sel_idx = 0

        for i, (d_name, api_name, sr) in enumerate(list_audio_outputs()):
            self.out_combo.addItem(
                self._tr(
                    "settings_audio_output_item",
                    "{0}  [{1} · {2} Гц]",
                    "{0}  [{1} · {2} Hz]",
                ).format(d_name, api_name, sr),
                (d_name, api_name, sr),
            )
            if d_name == saved_name and api_name == saved_api:
                sel_idx = i
        if self.out_combo.count() > 0:
            self.out_combo.setCurrentIndex(sel_idx)
        self.out_combo.currentIndexChanged.connect(self._on_output_changed)
        al.addWidget(self.out_combo)

        bs = self.current_cfg.get("blocksize", 256)
        hint_a = QLabel(
            self._tr(
                "settings_audio_buffer_hint",
                "Размер буфера: {0} сэмплов · Рекомендуется WASAPI для минимальной задержки без щелчков.",
                "Buffer size: {0} samples · WASAPI is recommended for the lowest latency without clicks.",
            ).format(bs)
        )
        hint_a.setProperty("class", "Muted")
        hint_a.setWordWrap(True)
        al.addWidget(hint_a)
        lay.addWidget(card_audio)

        # Секция 1.5 (E1): вход AudioIn — устройство, VU-метр, Noise Gate, Quick Ping Check
        card_in = QFrame()
        card_in.setProperty("class", "Card")
        il = QVBoxLayout(card_in)
        il.setContentsMargins(14, 12, 14, 12)
        il.setSpacing(8)

        il.addLayout(
            self._section_header(
                "mic",
                self._tr(
                    "settings_audio_input_label",
                    "Вход (AudioIn / микрофон)",
                    "Input (AudioIn / microphone)",
                ),
            )
        )

        self.in_combo = QComboBox()
        self.in_combo.addItem(
            self._tr("settings_audio_input_default", "По умолчанию", "Default"), ""
        )
        sel_in = 0
        for i, dev in enumerate(list_input_devices(), start=1):
            self.in_combo.addItem(
                self._tr(
                    "settings_audio_input_item",
                    "{0}  [{1} Гц · {2} кан.]",
                    "{0}  [{1} Hz · {2} ch]",
                ).format(dev.name, dev.default_samplerate, dev.channels),
                dev.name,
            )
            if self._input_device_name and self._input_device_name.lower() in dev.name.lower():
                sel_in = i
        self.in_combo.setCurrentIndex(sel_in)
        self.in_combo.currentIndexChanged.connect(self._on_input_device_changed)
        il.addWidget(self.in_combo)

        # Правка C: VU-метр + кнопка «Сброс CLIP» в одной строке
        vu_row = QHBoxLayout()
        vu_row.setSpacing(8)
        self.vu_meter = VuMeterWidget()
        vu_row.addWidget(self.vu_meter, 1)
        self.clip_btn = QPushButton(
            self._tr("settings_audio_clip_reset", "Сброс CLIP", "Reset CLIP")
        )
        self.clip_btn.setFocusPolicy(Qt.NoFocus)
        self.clip_btn.clicked.connect(self._on_clip_reset)
        vu_row.addWidget(self.clip_btn)
        il.addLayout(vu_row)

        # Правка C: Noise Gate — диапазон унифицирован с AudioIn (−70…−5 дБ)
        gate_row = QHBoxLayout()
        gate_row.setSpacing(8)
        self.gate_slider = QSlider(Qt.Horizontal)
        self.gate_slider.setRange(-70, -5)
        self.gate_slider.setValue(
            int(round(float(self._input_cfg.get("input_noise_gate_db", DEFAULT_GATE_DB))))
        )
        self.gate_slider.setFixedWidth(180)
        self.gate_lbl = QLabel(self._gate_text(self.gate_slider.value()))
        self.gate_slider.valueChanged.connect(self._on_gate_changed)
        gate_row.addWidget(self.gate_lbl)
        gate_row.addWidget(self.gate_slider)
        gate_row.addStretch(1)
        il.addLayout(gate_row)

        # Правка B (v3.0.0): усиление входа (Gain) −12…+24 дБ
        gain_row = QHBoxLayout()
        gain_row.setSpacing(8)
        self.gain_lbl = QLabel(self._gain_text(int(round(self._input_gain_db))))
        gain_row.addWidget(self.gain_lbl)
        self.gain_slider = QSlider(Qt.Horizontal)
        self.gain_slider.setRange(-12, 24)
        self.gain_slider.setSingleStep(1)
        self.gain_slider.setPageStep(3)
        self.gain_slider.setValue(int(round(self._input_gain_db)))
        self.gain_slider.setFixedWidth(180)
        self.gain_slider.valueChanged.connect(self._on_gain_changed)
        gain_row.addWidget(self.gain_slider)
        gain_row.addStretch(1)
        il.addLayout(gain_row)

        self.gain_hint = QLabel(
            self._tr(
                "settings_audio_gain_hint",
                "Усиление применяется до VU-метра и до анализа (Feedback / Wait).",
                "Gain is applied before the VU meter and before analysis (Feedback / Wait).",
            )
        )
        self.gain_hint.setProperty("class", "Muted")
        self.gain_hint.setWordWrap(True)
        il.addWidget(self.gain_hint)

        # Правка D (v3.0.0): авто-калибровка входа (5 сек) — gain + Noise Gate по RMS
        autocal_row = QHBoxLayout()
        autocal_row.setSpacing(8)
        self.autocal_btn = QPushButton(self._autocal_btn_text())
        self.autocal_btn.setFocusPolicy(Qt.NoFocus)
        self.autocal_btn.clicked.connect(self._on_autocal_clicked)
        autocal_row.addWidget(self.autocal_btn)
        self.autocal_lbl = QLabel("")
        self.autocal_lbl.setProperty("class", "Muted")
        autocal_row.addWidget(self.autocal_lbl)
        autocal_row.addStretch(1)
        il.addLayout(autocal_row)

        ping_row = QHBoxLayout()
        ping_row.setSpacing(8)
        self.ping_btn = QPushButton(self._ping_btn_text())
        self.ping_btn.setToolTip(
            self._tr(
                "settings_audio_ping_tip",
                "Нажмите и играйте ровные ноты в такт кликам (≈5 с).\n"
                "Задержка входа = медиана отклонений.",
                "Press and play steady notes in time with the clicks (≈5 s).\n"
                "Input latency = median of deviations.",
            )
        )
        self.ping_btn.clicked.connect(self._on_ping_clicked)
        ping_row.addWidget(self.ping_btn)
        self.ping_lbl = QLabel(self._offset_text())
        self.ping_lbl.setProperty("class", "Muted")
        ping_row.addWidget(self.ping_lbl)
        ping_row.addStretch(1)
        il.addLayout(ping_row)

        self.input_hint = QLabel(
            self._tr(
                "settings_audio_input_offset_hint",
                "Задержка входа (input_offset_ms) хранится отдельно от сдвига курсора и сдвига MP3.",
                "Input latency (input_offset_ms) is stored separately from the cursor offset and the MP3 offset.",
            )
        )
        self.input_hint.setProperty("class", "Muted")
        self.input_hint.setWordWrap(True)
        il.addWidget(self.input_hint)
        lay.addWidget(card_in)

        # Секция 2: свой банк .sf2
        card_bank = QFrame()
        card_bank.setProperty("class", "Card")
        bl = QVBoxLayout(card_bank)
        bl.setContentsMargins(14, 12, 14, 12)
        bl.setSpacing(8)

        bl.addLayout(
            self._section_header(
                "music",
                self._tr(
                    "settings_audio_sf2_label",
                    "Пользовательский SoundFont-банк (.sf2)",
                    "Custom SoundFont bank (.sf2)",
                ),
            )
        )

        has_sf2 = self.storage.get_active_user_bank() is not None
        self.bank_status_lbl = QLabel(self._sf2_status_text(has_sf2))
        self.bank_status_lbl.setProperty("class", "Accent" if has_sf2 else "Muted")
        bl.addWidget(self.bank_status_lbl)

        # Правка F (v3.0.0): путь-источник банка (read-only) + «Убрать банк»
        self.bank_source_edit = QLineEdit(self._sf2_source_text())
        self.bank_source_edit.setReadOnly(True)
        self.bank_source_edit.setCursorPosition(0)
        self.bank_source_edit.setToolTip(self._sf2_source_text())
        bl.addWidget(self.bank_source_edit)

        warn_lbl = QLabel(
            self._tr(
                "settings_audio_sf2_warning",
                "Этот банк добавлен вами, не входит в программу. Вы отвечаете за его лицензию "
                "и использование. Программа не проверяет и не ограничивает его содержимое. "
                "Коммерческое использование — только под вашу ответственность.",
                "This bank was added by you and is not part of the application. You are "
                "responsible for its license and use. The program does not check or restrict "
                "its content. Commercial use is at your own responsibility.",
            )
        )
        warn_lbl.setWordWrap(True)
        warn_lbl.setStyleSheet(
            "color: #d8cfc4;"
            " background-color: #1f1915;"
            " border: 1px solid #2f261f;"
            " border-radius: 7px;"
            " padding: 10px;"
        )
        bl.addWidget(warn_lbl)

        btn_add_bank = QPushButton(
            self._tr(
                "settings_audio_sf2_add_btn",
                "Добавить свой банк (.sf2)…",
                "Add custom bank (.sf2)…",
            )
        )
        btn_add_bank.setObjectName("BtnPrimary")
        btn_add_bank.clicked.connect(self._on_pick_bank)
        bl.addWidget(btn_add_bank, 0, Qt.AlignLeft)

        self.btn_remove_bank = QPushButton(
            self._tr(
                "settings_audio_sf2_remove_btn",
                "Убрать банк (встроенный синтез)",
                "Remove bank (built-in synth)",
            )
        )
        self.btn_remove_bank.setEnabled(has_sf2)
        self.btn_remove_bank.clicked.connect(self._on_remove_bank)
        bl.addWidget(self.btn_remove_bank, 0, Qt.AlignLeft)
        lay.addWidget(card_bank)

        # Правка E (v3.0.0): карточка «Тест вывода» — тон 1 кГц и показ задержки
        card_out_test = QFrame()
        card_out_test.setProperty("class", "Card")
        tl = QVBoxLayout(card_out_test)
        tl.setContentsMargins(14, 12, 14, 12)
        tl.setSpacing(8)
        tl.addLayout(
            self._section_header(
                "volume",
                self._tr("settings_audio_test_output_title", "Тест вывода", "Output test"),
            )
        )

        tone_row = QHBoxLayout()
        tone_row.setSpacing(8)
        self.tone_btn = QPushButton(
            self._tr("settings_audio_test_tone_btn", "Тон 1 кГц · 1 сек", "1 kHz tone · 1 s")
        )
        self.tone_btn.setObjectName("BtnPrimary")
        self.tone_btn.setFocusPolicy(Qt.NoFocus)
        self.tone_btn.clicked.connect(self._on_test_tone_clicked)
        tone_row.addWidget(self.tone_btn, 0, Qt.AlignLeft)
        tone_row.addStretch(1)
        tl.addLayout(tone_row)

        self.latency_lbl = QLabel(self._latency_text())
        self.latency_lbl.setProperty("class", "Muted")
        tl.addWidget(self.latency_lbl)
        lay.addWidget(card_out_test)

        # v3.0.1: секция «Дополнительно» — feature flags (вступают в силу после перезапуска)
        card_extra = QFrame()
        card_extra.setProperty("class", "Card")
        el = QVBoxLayout(card_extra)
        el.setContentsMargins(14, 12, 14, 12)
        el.setSpacing(6)
        el.addLayout(
            self._section_header(
                "sliders",
                self._tr("settings_feature_section", "Дополнительно", "Advanced"),
            )
        )
        flags = self.storage.load_feature_flags()

        self.chk_opengl = QCheckBox(
            self._tr(
                "settings_feature_opengl",
                "OpenGL-рендер грифа (быстрее, рекомендуется)",
                "OpenGL fretboard rendering (faster, recommended)",
            )
        )
        self.chk_opengl.setChecked(bool(flags.get("use_opengl_fretboard", True)))
        el.addWidget(self.chk_opengl)
        lbl_opengl_hint = QLabel(
            self._tr(
                "settings_feature_opengl_hint",
                "Снятый флажок — софтверный рендер грифа: медленнее, но совместимее.",
                "Unchecked — software fretboard rendering: slower but more compatible.",
            )
        )
        lbl_opengl_hint.setProperty("class", "Muted")
        lbl_opengl_hint.setWordWrap(True)
        el.addWidget(lbl_opengl_hint)

        self.chk_rubberband = QCheckBox(
            self._tr(
                "settings_feature_rubberband",
                "Rubber Band для замедления (качественнее, рекомендуется)",
                "Rubber Band time-stretch (better quality, recommended)",
            )
        )
        self.chk_rubberband.setChecked(bool(flags.get("use_pyrubberband", True)))
        el.addWidget(self.chk_rubberband)
        lbl_rb_hint = QLabel(
            self._tr(
                "settings_feature_rubberband_hint",
                "Снятый флажок — замедление через WSOLA (audiotsm): проще, но грубее по звуку.",
                "Unchecked — WSOLA (audiotsm) stretching: simpler but rougher sound.",
            )
        )
        lbl_rb_hint.setProperty("class", "Muted")
        lbl_rb_hint.setWordWrap(True)
        el.addWidget(lbl_rb_hint)

        lbl_restart = QLabel(
            self._tr(
                "settings_feature_restart_hint",
                "Изменения вступают в силу после перезапуска приложения.",
                "Changes take effect after restarting the app.",
            )
        )
        lbl_restart.setProperty("class", "Muted")
        el.addWidget(lbl_restart)
        lay.addWidget(card_extra)

        # v3.0.1: секция «MIDI-вход» (педаль сустейна → play/pause, нота C4 → stop)
        from core.midi_input import HAS_MIDO

        card_midi = QFrame()
        card_midi.setProperty("class", "Card")
        ml2 = QVBoxLayout(card_midi)
        ml2.setContentsMargins(14, 12, 14, 12)
        ml2.setSpacing(6)
        ml2.addLayout(
            self._section_header(
                "music",
                self._tr("settings_midi_section", "MIDI-вход", "MIDI input"),
            )
        )
        midi_cfg = self.storage.load_midi_settings()
        self.chk_midi = QCheckBox(
            self._tr("settings_midi_enable", "Включить MIDI-вход", "Enable MIDI input")
        )
        self.chk_midi.setChecked(bool(midi_cfg.get("enabled", False)))
        self.chk_midi.setEnabled(bool(HAS_MIDO))
        ml2.addWidget(self.chk_midi)

        midi_row = QHBoxLayout()
        midi_row.setSpacing(8)
        self.midi_combo = QComboBox()
        self.midi_combo.setAccessibleName(
            self._tr("settings_midi_device", "Устройство MIDI", "MIDI device")
        )
        self._fill_midi_devices(str(midi_cfg.get("device", "") or ""))
        self.midi_combo.setEnabled(bool(HAS_MIDO))
        midi_row.addWidget(self.midi_combo, 1)
        self.btn_midi_refresh = QPushButton(
            self._tr("settings_midi_refresh", "Обновить", "Refresh")
        )
        self.btn_midi_refresh.setFocusPolicy(Qt.NoFocus)
        self.btn_midi_refresh.setEnabled(bool(HAS_MIDO))
        self.btn_midi_refresh.clicked.connect(self._on_midi_refresh)
        midi_row.addWidget(self.btn_midi_refresh)
        ml2.addLayout(midi_row)

        if HAS_MIDO:
            midi_hint_text = self._tr(
                "settings_midi_hint",
                "Педаль сустейна (CC 64) — play/pause. Нота C4 — стоп. Канал любой.",
                "Sustain pedal (CC 64) — play/pause. Note C4 — stop. Any channel.",
            )
        else:
            midi_hint_text = self._tr(
                "settings_midi_unavailable",
                "MIDI-библиотека не установлена (python-rtmidi)",
                "MIDI library is not installed (python-rtmidi)",
            )
        lbl_midi_hint = QLabel(midi_hint_text)
        lbl_midi_hint.setProperty("class", "Muted")
        lbl_midi_hint.setWordWrap(True)
        ml2.addWidget(lbl_midi_hint)
        lay.addWidget(card_midi)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(18, 6, 18, 14)
        bottom.addStretch(1)
        btn_cancel = QPushButton(self._tr("settings_audio_cancel_btn", "Отмена", "Cancel"))
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton(self._tr("settings_audio_apply_btn", "Применить", "Apply"))
        btn_ok.setObjectName("BtnPlay")
        btn_ok.clicked.connect(self._on_apply)
        bottom.addWidget(btn_cancel)
        bottom.addWidget(btn_ok)
        outer.addLayout(bottom)
        self._fit_to_screen()

    def _fit_to_screen(self) -> None:
        """v3.0.1: высота/ширина диалога — не больше 90 % экрана (контент прокручивается)."""
        try:
            hint = self.sizeHint()
            screen = self.screen() or QApplication.primaryScreen()
            if screen is None:
                return
            avail = screen.availableGeometry()
            max_w = max(int(self.minimumWidth()), int(avail.width() * 0.9))
            max_h = max(360, int(avail.height() * 0.9))
            self.resize(min(hint.width(), max_w), min(hint.height(), max_h))
        except Exception:
            pass

    # --- Правка F (v3.0.0): SF2 — путь-источник и «Убрать банк» ---

    def _sf2_status_text(self, has_sf2: bool | None = None) -> str:
        """Статус слота: «Активен: storage/user_bank.sf2» или «Не загружен…»."""
        if has_sf2 is None:
            has_sf2 = self.storage.get_active_user_bank() is not None
        if has_sf2:
            return self._tr(
                "settings_audio_sf2_active", "Активен: {0}", "Active: {0}"
            ).format("storage/user_bank.sf2")
        return self._tr(
            "settings_audio_sf2_not_loaded",
            "Не загружен (используется встроенный синтез)",
            "Not loaded (using the built-in synth)",
        )

    def _sf2_source_text(self) -> str:
        """Строка источника банка: путь-источник или «Встроенный синтез»."""
        try:
            source = str(self.storage.load_user_bank_source_path() or "")
        except Exception:
            source = ""
        if not source:
            source = self._tr("settings_audio_sf2_builtin", "Встроенный синтез", "Built-in synth")
        return self._tr("settings_audio_sf2_source_label", "Источник: {0}", "Source: {0}").format(
            source
        )

    def _refresh_bank_ui(self) -> None:
        """Обновляет статус, поле пути и доступность кнопки «Убрать банк»."""
        has_sf2 = self.storage.get_active_user_bank() is not None
        try:
            self.bank_status_lbl.setText(self._sf2_status_text(has_sf2))
            self.bank_status_lbl.setProperty("class", "Accent" if has_sf2 else "Muted")
            self._repolish(self.bank_status_lbl)
            text = self._sf2_source_text()
            self.bank_source_edit.setText(text)
            self.bank_source_edit.setToolTip(text)
            self.bank_source_edit.setCursorPosition(0)
            self.btn_remove_bank.setEnabled(has_sf2)
        except Exception:
            pass

    def _on_remove_bank(self) -> None:
        """Кнопка «Убрать банк»: подтверждение → удалить слот → встроенный синтез."""
        if self.storage.get_active_user_bank() is None:
            self._refresh_bank_ui()
            return
        answer = QMessageBox.question(
            self,
            self._tr(
                "settings_audio_sf2_remove_btn",
                "Убрать банк (встроенный синтез)",
                "Remove bank (built-in synth)",
            ),
            self._tr(
                "settings_audio_sf2_remove_confirm",
                "Убрать пользовательский банк и вернуться к встроенному синтезу?",
                "Remove user bank and return to built-in synth?",
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            self.storage.remove_user_bank()
        except Exception:
            pass
        self.installed_bank_path = None
        self.bank_removed = True
        self._refresh_bank_ui()

    def _on_pick_bank(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self,
            self._tr(
                "settings_audio_sf2_dialog_title",
                "Выберите файл SoundFont (.sf2)",
                "Choose a SoundFont file (.sf2)",
            ),
            "",
            "SoundFont (*.sf2)",
        )
        if not path:
            return
        try:
            installed = self.storage.install_user_bank(path)
        except Exception as exc:
            QMessageBox.warning(self, "SoundFont", str(exc))
            return
        self.installed_bank_path = installed
        self.bank_removed = False
        self.bank_status_lbl.setText(
            self._tr(
                "settings_audio_sf2_connected",
                "Подключён на текущую сессию: {0}",
                "Connected for this session: {0}",
            ).format("storage/user_bank.sf2")
        )
        self.bank_status_lbl.setProperty("class", "Accent")
        self._repolish(self.bank_status_lbl)
        # Правка F: обновить путь-источник и включить кнопку «Убрать банк»
        try:
            text = self._sf2_source_text()
            self.bank_source_edit.setText(text)
            self.bank_source_edit.setToolTip(text)
            self.bank_source_edit.setCursorPosition(0)
            self.btn_remove_bank.setEnabled(True)
        except Exception:
            pass

    def _on_apply(self) -> None:
        self.selected_device = self.out_combo.currentData()
        self._save_input()
        self._save_feature_flags()
        self._save_midi()
        self.accept()

    def _save_feature_flags(self) -> None:
        """v3.0.1: сохраняет feature flags из секции «Дополнительно» (аддитивный ключ)."""
        try:
            self.storage.save_feature_flags({
                "use_opengl_fretboard": bool(self.chk_opengl.isChecked()),
                "use_pyrubberband": bool(self.chk_rubberband.isChecked()),
            })
        except Exception:
            pass

    # --- v3.0.1: MIDI-вход ---

    def _fill_midi_devices(self, selected: str = "") -> None:
        """Заполняет список MIDI-устройств; сохранённое устройство остаётся выбранным."""
        try:
            self.midi_combo.clear()
            devices = []
            if self.midi_input is not None:
                devices = list(self.midi_input.list_devices() or [])
            for name in devices:
                self.midi_combo.addItem(str(name), str(name))
            sel = str(selected or "").strip()
            if sel:
                idx = self.midi_combo.findData(sel)
                if idx < 0:
                    # устройство из настроек сейчас не подключено — показываем как есть
                    self.midi_combo.addItem(sel, sel)
                    idx = self.midi_combo.count() - 1
                self.midi_combo.setCurrentIndex(idx)
        except Exception:
            pass

    def _on_midi_refresh(self) -> None:
        cur = ""
        try:
            cur = str(self.midi_combo.currentData() or "")
        except Exception:
            cur = ""
        self._fill_midi_devices(cur)

    def _save_midi(self) -> None:
        """Сохраняет midi_input (enabled/device) и открывает/закрывает порт."""
        enabled = bool(self.chk_midi.isChecked()) if hasattr(self, "chk_midi") else False
        device = ""
        try:
            device = str(self.midi_combo.currentData() or self.midi_combo.currentText() or "").strip()
        except Exception:
            device = ""
        cfg = {"enabled": enabled, "device": device}
        try:
            cfg["mapping"] = self.storage.load_midi_settings().get("mapping")
        except Exception:
            pass
        try:
            self.storage.save_midi_settings(cfg)
        except Exception:
            pass
        mi = getattr(self, "midi_input", None)
        if mi is None:
            return
        try:
            if not enabled:
                mi.close_device()
                return
            if not device:
                return
            if not mi.open_device(device):
                QMessageBox.warning(
                    self,
                    self._tr("settings_midi_section", "MIDI-вход", "MIDI input"),
                    self._tr(
                        "settings_midi_open_error",
                        "Не удалось открыть MIDI-устройство: {device}",
                        "Could not open MIDI device: {device}",
                    ).format(device=device),
                )
        except Exception:
            pass

    # --- E1: вход AudioIn (VU-метр, Noise Gate, Quick Ping Check) ---

    def _offset_text(self) -> str:
        return self._tr(
            "settings_audio_offset_value",
            "input_offset_ms: {0:+d} мс",
            "input_offset_ms: {0:+d} ms",
        ).format(int(self._input_offset_ms))

    def _save_input(self) -> None:
        try:
            self.storage.save_input_settings(
                self._input_device_name, float(self.gate_slider.value()), self._input_offset_ms
            )
        except Exception:
            pass

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._start_input()
        self._input_timer.start()

    def closeEvent(self, event) -> None:
        self._stop_input()
        super().closeEvent(event)

    def done(self, result) -> None:
        self._stop_input()
        super().done(result)

    def _start_input(self) -> None:
        ai = self.audio_in
        if ai.is_running:
            self._input_timer.start()
            return
        if not ai.start(self._input_device_name, self.gate_slider.value()):
            self.ping_lbl.setText(
                self._tr(
                    "settings_audio_input_unavailable",
                    "Вход недоступен: {0}",
                    "Input unavailable: {0}",
                ).format(
                    ai.error or self._tr("settings_audio_no_device", "нет устройства", "no device")
                )
            )
            return
        ai.set_gate_db(float(self.gate_slider.value()))
        self._input_timer.start()

    def _stop_input(self) -> None:
        # Правка D: закрытие окна прерывает незавершённую авто-калибровку
        self._autocal_active = False
        self._autocal_samples = []
        try:
            self._input_timer.stop()
        except Exception:
            pass
        try:
            self.audio_in.stop()
        except Exception:
            pass
        try:
            self.vu_meter.reset()
        except Exception:
            pass

    def _on_input_device_changed(self, _idx: int) -> None:
        self._input_device_name = str(self.in_combo.currentData() or "")
        self._stop_input()
        self._start_input()
        self._save_input()

    def _on_gate_changed(self, value: int) -> None:
        self.gate_lbl.setText(self._gate_text(value))
        self.audio_in.set_gate_db(float(value))
        self._save_input()

    # --- Правка C (v3.0.0): сброс CLIP-латча ---

    def _on_clip_reset(self) -> None:
        """Кнопка «Сброс CLIP»: гасит лампу CLIP (AudioIn.reset_clip)."""
        try:
            self.audio_in.reset_clip()
        except Exception:
            pass

    # --- Правка B (v3.0.0): усиление входа (Gain) ---

    def _save_gain(self) -> None:
        try:
            self.storage.save_input_gain_db(float(self._input_gain_db))
        except Exception:
            pass

    def _on_gain_changed(self, value: int) -> None:
        """Ползунок Gain: подпись + немедленно в AudioIn + сохранение в settings.json."""
        self._input_gain_db = float(int(value))
        self.gain_lbl.setText(self._gain_text(value))
        try:
            self.audio_in.set_gain_db(self._input_gain_db)
        except Exception:
            pass
        self._save_gain()

    # --- Правка D (v3.0.0): авто-калибровка входа (5 сек, gain + Noise Gate) ---

    def _on_autocal_clicked(self) -> None:
        """Кнопка «Авто-калибровка»: старт сбора RMS; повторное нажатие — отмена."""
        if self._autocal_active:
            self._stop_autocal()
            return
        ai = self.audio_in
        if not ai.is_running:
            self._start_input()
        if not ai.is_running:
            self.autocal_lbl.setText(
                self._tr(
                    "settings_audio_autocal_no_input", "Вход не активен", "Input is not active"
                )
            )
            return
        # сбор RMS идёт по таймеру VU (50 мс) — Quick Ping Check в это время не нужен
        if ai.ping_active:
            ai.cancel_ping_check()
            self.ping_btn.setText(self._ping_btn_text())
        self._autocal_samples = []
        self._autocal_t0 = time.monotonic()
        self._autocal_active = True
        self.autocal_btn.setText(self._tr("settings_audio_cancel_btn", "Отмена", "Cancel"))
        self.autocal_lbl.setText(
            self._tr(
                "settings_audio_autocal_progress",
                "Идёт калибровка… {0} сек",
                "Calibrating… {0} s",
            ).format(int(math.ceil(self._autocal_duration)))
        )

    def _stop_autocal(self) -> None:
        """Отмена авто-калибровки (кнопка «Отмена») — собранные окна отбрасываются."""
        self._autocal_active = False
        self._autocal_samples = []
        self.autocal_btn.setText(self._autocal_btn_text())
        self.autocal_lbl.setText("")

    def _tick_autocal(self, ai) -> None:
        """Один тик таймера (50 мс): окно RMS + прогресс; по истечении — расчёт."""
        elapsed = time.monotonic() - self._autocal_t0
        try:
            self._autocal_samples.append(float(ai.level_db))
        except Exception:
            pass
        if elapsed >= self._autocal_duration:
            samples = list(self._autocal_samples)
            self._autocal_active = False
            self._autocal_samples = []
            self.autocal_btn.setText(self._autocal_btn_text())
            self._apply_autocal_result(samples)
            return
        remaining = max(1, int(math.ceil(self._autocal_duration - elapsed)))
        self.autocal_lbl.setText(
            self._tr(
                "settings_audio_autocal_progress",
                "Идёт калибровка… {0} сек",
                "Calibrating… {0} s",
            ).format(remaining)
        )

    def _apply_autocal_result(self, samples) -> None:
        """Расчёт (core/input_calibration) и применение к ползункам, AudioIn и файлу."""
        gain_db, gate_db, median_db, noise_db = calibrate_input(samples)
        if median_db <= NO_SIGNAL_DB:
            self.autocal_lbl.setText(
                self._tr(
                    "settings_audio_autocal_no_signal",
                    "Сигнал не обнаружен — играйте громче",
                    "No signal detected — play louder",
                )
            )
            return
        # setValue сам вызывает _on_gain_changed/_on_gate_changed:
        # применяет значение к AudioIn, сохраняет в settings.json и обновляет подписи
        self.gain_slider.setValue(int(round(gain_db)))
        self.gate_slider.setValue(int(round(gate_db)))
        self.autocal_lbl.setText(
            self._tr(
                "settings_audio_autocal_done",
                "Gain: {0:+d} дБ, Gate: {1:.0f} дБ (медиана {2:.0f} дБ, шум {3:.0f} дБ)",
                "Gain: {0:+d} dB, Gate: {1:.0f} dB (median {2:.0f} dB, noise {3:.0f} dB)",
            ).format(int(round(gain_db)), gate_db, median_db, noise_db)
        )

    # --- Правка E (v3.0.0): тест вывода (тон 1 кГц) + показ задержки ---

    def _selected_output_target(self) -> tuple[int | None, int]:
        """Индекс и частота ВЫБРАННОГО в combo устройства вывода (как у AudioOut)."""
        data = self.out_combo.currentData()
        name, api, sr = "", "Windows WASAPI", 48000
        if isinstance(data, (tuple, list)) and len(data) == 3:
            name, api, sr = data
        try:
            idx, rate = resolve_output_device(str(name), str(api))
            return int(idx), int(rate)
        except Exception:
            try:
                return None, int(sr or 48000)
            except (TypeError, ValueError):
                return None, 48000

    def _selected_output_index(self) -> int | None:
        """Индекс выбранного устройства вывода (None → системное по умолчанию)."""
        return self._selected_output_target()[0]

    def _on_output_changed(self, _idx: int) -> None:
        """Смена устройства вывода в combo: обновить только строку задержки."""
        try:
            self._update_latency_label()
        except Exception:
            pass

    def _latency_text(self) -> str:
        """Строка «Задержка вывода: N мс (буфер N сэмплов)» или «—»."""
        buf = 0
        sr = 0
        ao = self.audio_out
        try:
            if ao is not None:
                buf = int(getattr(ao, "hw_latency_samples", 0) or 0)
                sr = int(getattr(ao, "sample_rate", 0) or 0)
        except Exception:
            buf, sr = 0, 0
        ms = latency_ms_from_samples(buf, sr)
        if ms <= 0.0:
            return self._tr("settings_audio_latency_unknown", "—", "—")
        return self._tr(
            "settings_audio_latency_label",
            "Задержка вывода: {0:.1f} мс (буфер {1} сэмплов)",
            "Output latency: {0:.1f} ms (buffer {1} samples)",
        ).format(ms, buf)

    def _update_latency_label(self) -> None:
        lbl = getattr(self, "latency_lbl", None)
        if lbl is not None:
            lbl.setText(self._latency_text())

    def _on_test_tone_clicked(self) -> None:
        """Кнопка «Тон 1 кГц · 1 сек»: короткий тон на выбранном устройстве вывода."""
        device_index, sample_rate = self._selected_output_target()
        self.tone_btn.setEnabled(False)

        def _run() -> None:
            try:
                play_test_tone(device_index=device_index, sample_rate=sample_rate)
            except Exception:
                pass

        threading.Thread(target=_run, daemon=True).start()
        self._tone_timer.start(int(TONE_DURATION_SEC * 1000) + 250)

    def _on_tone_finished(self) -> None:
        try:
            self.tone_btn.setEnabled(True)
        except Exception:
            pass

    def _on_ping_clicked(self) -> None:
        ai = self.audio_in
        if ai.ping_active:
            ai.cancel_ping_check()
            self.ping_btn.setText(self._ping_btn_text())
            return
        if not ai.is_running:
            self._start_input()
        self._ping_saved = False
        # Правка E: клики Quick Ping идут на ВЫБРАННОЕ устройство вывода
        if ai.start_ping_check(PING_CLICKS, device_index=self._selected_output_index()):
            self.ping_btn.setText(self._tr("settings_audio_cancel_btn", "Отмена", "Cancel"))
            self.ping_lbl.setText(
                self._tr(
                    "settings_audio_ping_play_hint",
                    "Играйте ровные ноты в такт кликам…",
                    "Play steady notes in time with the clicks…",
                )
            )
        else:
            self.ping_btn.setText(self._ping_btn_text())
            self.ping_lbl.setText(
                self._tr(
                    "settings_audio_ping_start_failed",
                    "Не удалось запустить проверку (вход недоступен)",
                    "Could not start the check (input unavailable)",
                )
            )

    def _tick_input(self) -> None:
        ai = self.audio_in
        try:
            self.vu_meter.set_level(ai.level_db, ai.peak_db, ai.gate_open, ai.clip)
        except Exception:
            pass
        # Правка D: во время авто-калибровки этот же тик 50 мс собирает окна RMS
        if self._autocal_active:
            self._tick_autocal(ai)
        if ai.ping_active:
            self.ping_btn.setText(
                self._tr(
                    "settings_audio_ping_cancel_progress",
                    "Отмена ({0}%)",
                    "Cancel ({0}%)",
                ).format(int(ai.ping_progress * 100))
            )
            return
        self.ping_btn.setText(self._ping_btn_text())
        res = ai.ping_result
        if res is not None and not self._ping_saved:
            self._ping_saved = True
            if res.ok:
                self._input_offset_ms = int(res.input_offset_ms)
                self.ping_lbl.setText(
                    self._tr(
                        "settings_audio_ping_result",
                        "{0}  (найдено {1}/{2}, разброс {3} мс)",
                        "{0}  (found {1}/{2}, spread {3} ms)",
                    ).format(self._offset_text(), res.found, res.clicks, f"{res.spread_ms:.0f}")
                )
                self._save_input()
            else:
                self.ping_lbl.setText(
                    self._tr(
                        "settings_audio_ping_too_few",
                        "Мало нот: найдено {0}/{1} — попробуйте ещё раз",
                        "Too few notes: found {0}/{1} — try again",
                    ).format(res.found, res.clicks)
                )