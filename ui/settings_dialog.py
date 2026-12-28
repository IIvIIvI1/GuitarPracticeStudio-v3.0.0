from __future__ import annotations

import sounddevice as sd
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QSlider,
    QVBoxLayout,
)

from core.audio_in import (
    DEFAULT_GATE_DB,
    PING_CLICKS,
    AudioIn,
    list_input_devices,
)
from storage.app_storage import AppStorage
from ui.icons import icon
from ui.widgets.vu_meter_widget import VuMeterWidget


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

    def __init__(self, storage: AppStorage, current_cfg: dict, parent=None, audio_in: AudioIn | None = None) -> None:
        super().__init__(parent)
        self.storage = storage
        self.current_cfg = dict(current_cfg)
        self.selected_device: tuple[str, str, int] | None = None
        self.installed_bank_path: str | None = None

        # E1: вход AudioIn (создаём свой, если не передан) + настройки входа
        self._input_cfg = self.storage.load_input_settings()
        self.audio_in = audio_in if audio_in is not None else AudioIn(gate_db=self._input_cfg["input_noise_gate_db"])
        self._input_device_name = str(self._input_cfg.get("input_device", "") or "")
        self._input_offset_ms = int(self._input_cfg.get("input_offset_ms", 0) or 0)
        self._ping_saved = False
        self._ping_was_active = False

        self.setWindowTitle("Настройки звука и банка инструментов")
        self.setMinimumWidth(560)
        if parent is not None:
            self.setStyleSheet(parent.styleSheet())

        self._build_ui()

        # E1: опрос VU-метра и статуса Quick Ping Check (только пока окно открыто)
        self._input_timer = QTimer(self)
        self._input_timer.setInterval(50)
        self._input_timer.timeout.connect(self._tick_input)

    @staticmethod
    def _repolish(widget) -> None:
        widget.style().unpolish(widget)
        widget.style().polish(widget)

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
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(14)

        # Секция 1: Аудиовыход
        card_audio = QFrame()
        card_audio.setProperty("class", "Card")
        al = QVBoxLayout(card_audio)
        al.setContentsMargins(14, 12, 14, 12)
        al.setSpacing(8)

        al.addLayout(self._section_header("volume", "Аудиоустройство вывода (Windows WASAPI)"))

        self.out_combo = QComboBox()
        saved_name = self.current_cfg.get("device_name", "")
        saved_api = self.current_cfg.get("hostapi", "Windows WASAPI")
        sel_idx = 0

        for i, (d_name, api_name, sr) in enumerate(list_audio_outputs()):
            self.out_combo.addItem(f"{d_name}  [{api_name} · {sr} Гц]", (d_name, api_name, sr))
            if d_name == saved_name and api_name == saved_api:
                sel_idx = i
        if self.out_combo.count() > 0:
            self.out_combo.setCurrentIndex(sel_idx)
        al.addWidget(self.out_combo)

        bs = self.current_cfg.get("blocksize", 256)
        hint_a = QLabel(
            f"Размер буфера: {bs} сэмплов · Рекомендуется WASAPI для минимальной задержки без щелчков."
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

        il.addLayout(self._section_header("mic", "Вход (AudioIn / микрофон)"))

        self.in_combo = QComboBox()
        self.in_combo.addItem("По умолчанию", "")
        sel_in = 0
        for i, dev in enumerate(list_input_devices(), start=1):
            self.in_combo.addItem(
                f"{dev.name}  [{dev.default_samplerate} Гц · {dev.channels} кан.]", dev.name
            )
            if self._input_device_name and self._input_device_name.lower() in dev.name.lower():
                sel_in = i
        self.in_combo.setCurrentIndex(sel_in)
        self.in_combo.currentIndexChanged.connect(self._on_input_device_changed)
        il.addWidget(self.in_combo)

        self.vu_meter = VuMeterWidget()
        il.addWidget(self.vu_meter)

        gate_row = QHBoxLayout()
        gate_row.setSpacing(8)
        gate_row.addWidget(QLabel("Noise Gate:"))
        self.gate_slider = QSlider(Qt.Horizontal)
        self.gate_slider.setRange(-70, -10)
        self.gate_slider.setValue(
            int(round(float(self._input_cfg.get("input_noise_gate_db", DEFAULT_GATE_DB))))
        )
        self.gate_slider.setFixedWidth(180)
        self.gate_slider.valueChanged.connect(self._on_gate_changed)
        gate_row.addWidget(self.gate_slider)
        self.gate_lbl = QLabel(f"{self.gate_slider.value()} дБ")
        gate_row.addWidget(self.gate_lbl)
        gate_row.addStretch(1)
        il.addLayout(gate_row)

        ping_row = QHBoxLayout()
        ping_row.setSpacing(8)
        self.ping_btn = QPushButton("Quick Ping Check")
        self.ping_btn.setToolTip(
            "Нажмите и играйте ровные ноты в такт кликам (≈5 с).\n"
            "Задержка входа = медиана отклонений."
        )
        self.ping_btn.clicked.connect(self._on_ping_clicked)
        ping_row.addWidget(self.ping_btn)
        self.ping_lbl = QLabel(self._offset_text())
        self.ping_lbl.setProperty("class", "Muted")
        ping_row.addWidget(self.ping_lbl)
        ping_row.addStretch(1)
        il.addLayout(ping_row)

        self.input_hint = QLabel(
            "Задержка входа (input_offset_ms) хранится отдельно от сдвига курсора и сдвига MP3."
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

        bl.addLayout(self._section_header("music", "Пользовательский SoundFont-банк (.sf2)"))

        has_sf2 = self.storage.get_active_user_bank() is not None
        status_txt = "Активен: storage/user_bank.sf2" if has_sf2 else "Не загружен (используется встроенный синтез)"
        self.bank_status_lbl = QLabel(status_txt)
        self.bank_status_lbl.setProperty("class", "Accent" if has_sf2 else "Muted")
        bl.addWidget(self.bank_status_lbl)

        warn_lbl = QLabel(
            "Этот банк добавлен вами, не входит в программу. Вы отвечаете за его лицензию "
            "и использование. Программа не проверяет и не ограничивает его содержимое. "
            "Коммерческое использование — только под вашу ответственность."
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

        btn_add_bank = QPushButton("Добавить свой банк (.sf2)…")
        btn_add_bank.setObjectName("BtnPrimary")
        btn_add_bank.clicked.connect(self._on_pick_bank)
        bl.addWidget(btn_add_bank, 0, Qt.AlignLeft)
        lay.addWidget(card_bank)

        bottom = QHBoxLayout()
        bottom.addStretch(1)
        btn_cancel = QPushButton("Отмена")
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton("Применить")
        btn_ok.setObjectName("BtnPlay")
        btn_ok.clicked.connect(self._on_apply)
        bottom.addWidget(btn_cancel)
        bottom.addWidget(btn_ok)
        lay.addLayout(bottom)

    def _on_pick_bank(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Выберите файл SoundFont (.sf2)", "", "SoundFont (*.sf2)")
        if not path:
            return
        try:
            installed = self.storage.install_user_bank(path)
        except Exception as exc:
            QMessageBox.warning(self, "SoundFont", str(exc))
            return
        self.installed_bank_path = installed
        self.bank_status_lbl.setText("Подключён на текущую сессию: storage/user_bank.sf2")
        self.bank_status_lbl.setProperty("class", "Accent")
        self._repolish(self.bank_status_lbl)

    def _on_apply(self) -> None:
        self.selected_device = self.out_combo.currentData()
        self._save_input()
        self.accept()

    # --- E1: вход AudioIn (VU-метр, Noise Gate, Quick Ping Check) ---

    def _offset_text(self) -> str:
        return f"input_offset_ms: {int(self._input_offset_ms):+d} мс"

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
            self.ping_lbl.setText(f"Вход недоступен: {ai.error or 'нет устройства'}")
            return
        ai.set_gate_db(float(self.gate_slider.value()))
        self._input_timer.start()

    def _stop_input(self) -> None:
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
        self.gate_lbl.setText(f"{int(value)} дБ")
        self.audio_in.set_gate_db(float(value))
        self._save_input()

    def _on_ping_clicked(self) -> None:
        ai = self.audio_in
        if ai.ping_active:
            ai.cancel_ping_check()
            self.ping_btn.setText("Quick Ping Check")
            return
        if not ai.is_running:
            self._start_input()
        self._ping_saved = False
        if ai.start_ping_check(PING_CLICKS):
            self.ping_btn.setText("Отмена")
            self.ping_lbl.setText("Играйте ровные ноты в такт кликам…")
        else:
            self.ping_btn.setText("Quick Ping Check")
            self.ping_lbl.setText("Не удалось запустить проверку (вход недоступен)")

    def _tick_input(self) -> None:
        ai = self.audio_in
        try:
            self.vu_meter.set_level(ai.level_db, ai.peak_db, ai.gate_open, ai.clip)
        except Exception:
            pass
        if ai.ping_active:
            self.ping_btn.setText(f"Отмена ({int(ai.ping_progress * 100)}%)")
            return
        self.ping_btn.setText("Quick Ping Check")
        res = ai.ping_result
        if res is not None and not self._ping_saved:
            self._ping_saved = True
            if res.ok:
                self._input_offset_ms = int(res.input_offset_ms)
                self.ping_lbl.setText(
                    f"{self._offset_text()}  (найдено {res.found}/{res.clicks}, разброс {res.spread_ms:.0f} мс)"
                )
                self._save_input()
            else:
                self.ping_lbl.setText(
                    f"Мало нот: найдено {res.found}/{res.clicks} — попробуйте ещё раз"
                )