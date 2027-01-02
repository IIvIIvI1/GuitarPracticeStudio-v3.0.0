"""v3.0.1: MIDI-вход — маппинг, MidiInput (fallback и fake-mido), storage, UI.

Проверяется без реального MIDI-устройства:
  • match_action: CC 64 → play_pause, Note On 60 → stop, остальное → None;
    note_on с velocity 0 = note_off; маппинг с конкретным каналом;
  • HAS_MIDO=False: list_devices()=[], open_device()=False, без исключений;
  • с подменённым mido: список устройств, open_input(callback), сигнал midi_message,
    close_device;
  • storage: дефолты, roundtrip, мусор → дефолты, соседние ключи не затёрты;
  • UI: _on_midi_message → _on_toggle_play / _stop_playback / ничего;
    диалог настроек: чекбокс + список устройств + сохранение midi_input.
"""

import json
import os
import shutil
import sys
import tempfile
import types
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication

import core.midi_input as mi_mod
from core.midi_input import DEFAULT_MAPPING, MidiInput, match_action
from storage.app_storage import AppStorage
from ui.settings_dialog import SettingsDialog

_app = QApplication.instance() or QApplication([])


class MatchActionTests(unittest.TestCase):
    def test_cc64_is_play_pause(self):
        self.assertEqual(match_action("control_change", 0, 64, 127), "play_pause")
        self.assertEqual(match_action("control_change", 9, 64, 0), "play_pause", "любой канал")

    def test_note_on_60_is_stop(self):
        self.assertEqual(match_action("note_on", 0, 60, 100), "stop")
        self.assertEqual(match_action("note_on", 15, 60, 1), "stop")

    def test_note_on_velocity_zero_is_release(self):
        self.assertIsNone(match_action("note_on", 0, 60, 0), "velocity 0 = note_off, не stop")

    def test_other_messages_are_ignored(self):
        self.assertIsNone(match_action("control_change", 0, 7, 100))
        self.assertIsNone(match_action("note_on", 0, 61, 100))
        self.assertIsNone(match_action("note_off", 0, 60, 0))
        self.assertIsNone(match_action("pitchwheel", 0, 0, 0))

    def test_custom_mapping_with_channel(self):
        mapping = {"play_pause": {"type": "control_change", "channel": 2, "data": 64}}
        self.assertEqual(match_action("control_change", 2, 64, 127, mapping), "play_pause")
        self.assertIsNone(match_action("control_change", 3, 64, 127, mapping), "другой канал")

    def test_default_mapping_constant(self):
        self.assertEqual(DEFAULT_MAPPING["play_pause"]["data"], 64)
        self.assertEqual(DEFAULT_MAPPING["stop"]["data"], 60)


class MidiInputFallbackTests(unittest.TestCase):
    def test_no_library(self):
        old_has, old_mido = mi_mod.HAS_MIDO, mi_mod.mido
        mi_mod.HAS_MIDO = False
        mi_mod.mido = None
        try:
            mi = MidiInput()
            self.assertEqual(mi.list_devices(), [])
            self.assertFalse(mi.open_device("Pedal"))
            self.assertFalse(mi.is_open())
            self.assertIsNone(mi.get_open_device())
            mi.close_device()   # без исключений
            self.assertFalse(MidiInput.available())
        finally:
            mi_mod.HAS_MIDO, mi_mod.mido = old_has, old_mido

    def test_fake_mido_open_and_signal(self):
        calls = {}
        got = []

        class _Port:
            closed = False

            def close(self):
                self.closed = True

        port = _Port()

        def _open_input(name, callback=None):
            calls["name"] = name
            calls["callback"] = callback
            return port

        fake = types.SimpleNamespace(
            get_input_names=lambda: ["Pedal A", "Keys B"],
            open_input=_open_input,
        )
        old_has, old_mido = mi_mod.HAS_MIDO, mi_mod.mido
        mi_mod.HAS_MIDO = True
        mi_mod.mido = fake
        try:
            mi = MidiInput()
            mi.midi_message.connect(lambda t, ch, d1, d2: got.append((t, ch, d1, d2)))
            self.assertEqual(mi.list_devices(), ["Pedal A", "Keys B"])
            self.assertTrue(mi.open_device("Pedal A"))
            self.assertTrue(mi.is_open())
            self.assertEqual(mi.get_open_device(), "Pedal A")
            self.assertEqual(calls["name"], "Pedal A")
            calls["callback"](types.SimpleNamespace(type="control_change", channel=1, control=64, value=127))
            self.assertEqual(got[-1], ("control_change", 1, 64, 127))
            calls["callback"](types.SimpleNamespace(type="note_on", channel=0, note=60, velocity=100))
            self.assertEqual(got[-1], ("note_on", 0, 60, 100))
            mi.close_device()
            self.assertTrue(port.closed)
            self.assertFalse(mi.is_open())
        finally:
            mi_mod.HAS_MIDO, mi_mod.mido = old_has, old_mido


class MidiStorageTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="gps_midi_")

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def _storage_with(self, data: dict) -> AppStorage:
        st = AppStorage(self.td)
        with open(st.settings_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        return st

    def test_defaults(self):
        st = self._storage_with({"schema_version": 1})
        cfg = st.load_midi_settings()
        self.assertFalse(cfg["enabled"], "по умолчанию MIDI выключен")
        self.assertEqual(cfg["device"], "")
        self.assertIn("play_pause", cfg["mapping"])
        self.assertIn("stop", cfg["mapping"])

    def test_roundtrip_keeps_other_settings(self):
        st = self._storage_with({"schema_version": 1, "ui_mode": "training"})
        st.save_midi_settings({"enabled": True, "device": "Pedal A"})
        cfg = st.load_midi_settings()
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["device"], "Pedal A")
        self.assertIn("play_pause", cfg["mapping"], "маппинг по умолчанию сохраняется")
        self.assertEqual(st.load_ui_mode(), "training", "соседние ключи не затёрты")

    def test_garbage_falls_back(self):
        for bad in ("abc", [1, 2], 42, None):
            st = self._storage_with({"midi_input": bad})
            cfg = st.load_midi_settings()
            self.assertFalse(cfg["enabled"])
            self.assertEqual(cfg["device"], "")
        st = self._storage_with({
            "midi_input": {
                "enabled": "yes",
                "device": 123,
                "mapping": {"bad": "x", "play_pause": {"type": "nope", "data": 64}},
            }
        })
        cfg = st.load_midi_settings()
        self.assertFalse(cfg["enabled"], "не-bool enabled → False")
        self.assertEqual(cfg["device"], "", "не-str device → пусто")
        self.assertIn("play_pause", cfg["mapping"], "битый маппинг → дефолтный")
        self.assertNotIn("bad", cfg["mapping"])


class MidiUiTests(unittest.TestCase):
    """UI-часть: MIDI-сообщение → действие; настройки читают/пишут midi_input."""

    @classmethod
    def setUpClass(cls):
        from ui.main_window import MainWindow

        cls.MainWindow = MainWindow
        cls.td = tempfile.mkdtemp(prefix="gps_midi_ui_")
        cls.win = MainWindow(storage=AppStorage(cls.td))
        cls.win.show()
        for _ in range(3):
            _app.processEvents()
        dlg = getattr(cls.win, "_onboarding_dialog", None)
        if dlg is not None:
            dlg.reject()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.win._stop_playback()
        except Exception:
            pass
        cls.win.close()
        _app.processEvents()
        shutil.rmtree(cls.td, ignore_errors=True)

    def test_cc64_toggles_play(self):
        calls = []
        old = self.win._on_toggle_play
        self.win._on_toggle_play = lambda: calls.append("play_pause")
        try:
            self.win._on_midi_message("control_change", 0, 64, 127)
            self.win._on_midi_message("control_change", 5, 64, 0)
        finally:
            self.win._on_toggle_play = old
        self.assertEqual(calls, ["play_pause", "play_pause"], "CC 64 → play/pause (любой канал)")

    def test_note60_stops(self):
        calls = []
        old = self.win._stop_playback
        self.win._stop_playback = lambda: calls.append("stop")
        try:
            self.win._on_midi_message("note_on", 0, 60, 100)
        finally:
            self.win._stop_playback = old
        self.assertEqual(calls, ["stop"], "Note On 60 → stop")

    def test_other_messages_do_nothing(self):
        calls = []
        old_play, old_stop = self.win._on_toggle_play, self.win._stop_playback
        self.win._on_toggle_play = lambda: calls.append("play_pause")
        self.win._stop_playback = lambda: calls.append("stop")
        try:
            self.win._on_midi_message("control_change", 0, 7, 100)
            self.win._on_midi_message("note_on", 0, 61, 100)
            self.win._on_midi_message("note_on", 0, 60, 0)
        finally:
            self.win._on_toggle_play, self.win._stop_playback = old_play, old_stop
        self.assertEqual(calls, [], "чужие CC/ноты — тишина")


class _MidiStub:
    """Заглушка MIDI-входа для диалога настроек."""

    def __init__(self, devices=("Pedal A",), open_ok=True):
        self.devices = list(devices)
        self.open_ok = bool(open_ok)
        self.opened = []
        self.closed = 0

    def list_devices(self):
        return list(self.devices)

    def open_device(self, name):
        self.opened.append(name)
        return self.open_ok

    def close_device(self):
        self.closed += 1


class SettingsDialogMidiTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="gps_midi_dlg_")
        self.storage = AppStorage(self.td)

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def _dialog(self, stub):
        return SettingsDialog(
            self.storage, self.storage.load_audio_settings(), midi_input=stub
        )

    def test_checkbox_and_devices_from_storage(self):
        self.storage.save_midi_settings({"enabled": True, "device": "Pedal A"})
        stub = _MidiStub(["Pedal A", "Keys B"])
        dlg = self._dialog(stub)
        self.assertTrue(dlg.chk_midi.isChecked(), "enabled взят из settings.json")
        self.assertEqual(dlg.midi_combo.count(), 2, "список устройств из MIDI-входа")
        self.assertEqual(dlg.midi_combo.currentData(), "Pedal A", "выбрано сохранённое устройство")
        dlg.deleteLater()

    def test_apply_saves_and_opens(self):
        stub = _MidiStub(["Pedal A"])
        dlg = self._dialog(stub)
        dlg.chk_midi.setChecked(True)
        dlg.midi_combo.setCurrentIndex(0)
        dlg._on_apply()
        cfg = self.storage.load_midi_settings()
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["device"], "Pedal A")
        self.assertEqual(stub.opened, ["Pedal A"], "порт открыт при применении")
        dlg.deleteLater()

    def test_apply_disabled_closes_port(self):
        self.storage.save_midi_settings({"enabled": True, "device": "Pedal A"})
        stub = _MidiStub(["Pedal A"])
        dlg = self._dialog(stub)
        dlg.chk_midi.setChecked(False)
        dlg._on_apply()
        self.assertFalse(self.storage.load_midi_settings()["enabled"])
        self.assertGreaterEqual(stub.closed, 1, "при выключении порт закрывается")
        self.assertEqual(stub.opened, [])
        dlg.deleteLater()

    def test_open_failure_warns_but_saves(self):
        seen = []
        old_warn = __import__("ui.settings_dialog", fromlist=["QMessageBox"]).QMessageBox.warning
        import ui.settings_dialog as sd

        sd.QMessageBox.warning = staticmethod(lambda *a, **k: seen.append(a[2]))
        try:
            stub = _MidiStub(["Bad Device"], open_ok=False)
            dlg = self._dialog(stub)
            dlg.chk_midi.setChecked(True)
            dlg.midi_combo.setCurrentIndex(0)
            dlg._on_apply()
        finally:
            sd.QMessageBox.warning = old_warn
        self.assertTrue(self.storage.load_midi_settings()["enabled"], "настройка сохранена")
        self.assertEqual(len(seen), 1, "ошибка открытия → предупреждение")
        self.assertIn("Bad Device", seen[0])


if __name__ == "__main__":
    unittest.main()


