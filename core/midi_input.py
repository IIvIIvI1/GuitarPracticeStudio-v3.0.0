"""v3.0.1: MIDI-вход (MVP) — педаль/клавиатура управляет воспроизведением.

Зависимость: mido + python-rtmidi (опционально). Нет библиотеки (ImportError) —
MIDI-функции отключены, приложение работает как раньше; UI покажет «MIDI недоступен».

Маппинг по умолчанию (DEFAULT_MAPPING):
  • control_change CC 64 (педаль сустейна), любой канал → "play_pause";
  • note_on 60 (C4), любой канал → "stop".
Маппинг можно переопределить в settings.json (ключ midi_input.mapping).

Поток: callback mido приходит из своего потока → сигнал Qt midi_message
(QueuedConnection в GUI-поток) → MainWindow._on_midi_message. Аудио-колбэк
и zero-alloc не затрагиваются.
"""

from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Signal

try:  # v3.0.1: MIDI — опциональная зависимость (fallback при ImportError)
    import mido  # type: ignore

    HAS_MIDO = True
except Exception:  # ImportError или ошибка загрузки бэкенда rtmidi
    mido = None
    HAS_MIDO = False

# Действия MVP: педаль сустейна → play/pause, нота C4 → стоп
DEFAULT_MAPPING: dict = {
    "play_pause": {"type": "control_change", "channel": None, "data": 64},
    "stop": {"type": "note_on", "channel": None, "data": 60},
}

MSG_TYPES = ("note_on", "note_off", "control_change")


def match_action(msg_type: str, channel: int, data1: int, data2: int, mapping=None) -> str | None:
    """Действие по MIDI-сообщению или None.

    mapping: {"action": {"type": "control_change|note_on|note_off",
                         "channel": int|None, "data": int}}, channel=None — любой канал.
    data — номер контроллера (CC) или номер ноты (Note). Для note_on с velocity 0
    (стандартная «отпущенная» нота) тип считается note_off.
    """
    table = mapping if isinstance(mapping, dict) and mapping else DEFAULT_MAPPING
    t = str(msg_type or "").strip().lower()
    if t not in MSG_TYPES:
        return None
    try:
        ch = int(channel)
        d1 = int(data1)
    except (TypeError, ValueError):
        return None
    if t == "note_on":
        try:
            if data2 is not None and int(data2) == 0:
                t = "note_off"
        except (TypeError, ValueError):
            pass
    for action, rule in table.items():
        if not isinstance(rule, dict):
            continue
        if str(rule.get("type", "")).strip().lower() != t:
            continue
        rule_ch = rule.get("channel")
        if rule_ch is not None:
            try:
                if int(rule_ch) != ch:
                    continue
            except (TypeError, ValueError):
                continue
        try:
            if int(rule.get("data", -1)) != d1:
                continue
        except (TypeError, ValueError):
            continue
        return str(action)
    return None


class MidiInput(QObject):
    """MIDI-вход: список устройств, открытие порта и сигнал midi_message."""

    # (msg_type, channel, data1, data2): data1 — CC-номер или нота, data2 — значение/velocity
    midi_message = Signal(str, int, int, int)

    _warned = False   # «MIDI недоступен» печатаем в консоль один раз (не спамим)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._port = None
        self._device: str | None = None
        self._lock = threading.Lock()

    # --- доступность и устройства ---

    @staticmethod
    def available() -> bool:
        """True, если mido + rtmidi импортировались (MIDI-функции доступны)."""
        return bool(HAS_MIDO)

    def list_devices(self) -> list[str]:
        """Имена MIDI-входов (без библиотеки или при ошибке — пустой список)."""
        if not HAS_MIDO or mido is None:
            return []
        try:
            return [str(n) for n in (mido.get_input_names() or [])]
        except Exception:
            return []

    # --- порт ---

    def open_device(self, name: str) -> bool:
        """Открыть порт по имени. Без библиотеки/при ошибке — False (без исключений)."""
        name = str(name or "").strip()
        if not HAS_MIDO or mido is None:
            if not MidiInput._warned:
                MidiInput._warned = True
                print("MIDI недоступен: не установлены mido/python-rtmidi (pip install mido python-rtmidi)")
            return False
        if not name:
            return False
        with self._lock:
            self._close_locked()
            try:
                port = mido.open_input(name, callback=self._on_raw_message)
            except Exception as exc:
                print("MIDI: не удалось открыть «%s»: %s" % (name, exc))
                return False
            self._port = port
            self._device = name
            return True

    def close_device(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        port = self._port
        self._port = None
        self._device = None
        if port is not None:
            try:
                port.close()
            except Exception:
                pass

    def is_open(self) -> bool:
        return self._port is not None

    def get_open_device(self) -> str | None:
        return self._device

    # --- входящие сообщения (вызывается из потока mido) ---

    def _on_raw_message(self, msg) -> None:
        """Callback mido: нормализует сообщение и эмитит Qt-сигнал (Queued в GUI)."""
        try:
            mtype = str(getattr(msg, "type", "") or "").strip().lower()
            if mtype not in MSG_TYPES:
                return
            channel = int(getattr(msg, "channel", 0) or 0)
            if mtype == "control_change":
                data1 = int(getattr(msg, "control", 0) or 0)
                data2 = int(getattr(msg, "value", 0) or 0)
            else:
                data1 = int(getattr(msg, "note", 0) or 0)
                data2 = int(getattr(msg, "velocity", 0) or 0)
            self.midi_message.emit(mtype, channel, data1, data2)
        except Exception:
            pass

    def handle_message(self, msg) -> None:
        """Публичная обёртка (для тестов): то же, что вызывает callback mido."""
        self._on_raw_message(msg)
