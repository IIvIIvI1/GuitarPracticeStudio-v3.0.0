"""Правка E (v3.0.0): тест вывода (тон 1 кГц + latency) и устройство для Ping-кликов.

Проверяется без реальной звуковой карты (sd.OutputStream подменяется фейком):
  * tone_buffer: стерео float32, 48000 кадров, пик ≈ −12 dBFS, частота 1 кГц;
  * latency_ms_from_samples: 1024 сэмпла @ 48 кГц → 21.33 мс;
  * play_test_tone: открывает OutputStream с device=device_index, channels=2,
    samplerate=48000 и корректно закрывает поток;
  * AudioIn.start_ping_check(device_index=...) передаёт device в OutputStream;
  * диалог «Аудио»: карточка «Тест вывода», строка задержки, кнопка тона,
    Quick Ping Check использует выбранное устройство вывода.
"""

import os
import sys
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import output_test as ot
from core.audio_in import AudioIn, InputState
from core.output_test import (
    TONE_CHANNELS,
    TONE_FREQ_HZ,
    TONE_LEVEL_DB,
    TONE_SAMPLE_RATE,
    latency_ms_from_samples,
    play_test_tone,
    tone_buffer,
)
from storage.app_storage import AppStorage


class _FakeStream:
    """Заглушка sd.OutputStream: запоминает параметры, ничего не проигрывает."""

    instances: list["_FakeStream"] = []

    def __init__(self, **kw):
        self.kw = kw
        self.latency = 0.01
        self.started = False
        self.stopped = False
        self.closed = False
        _FakeStream.instances.append(self)

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


class _FakeSd:
    OutputStream = _FakeStream


class ToneBufferTest(unittest.TestCase):
    """Генерация тона 1 кГц."""

    def test_shape_dtype_and_level(self):
        buf = tone_buffer()
        self.assertEqual(buf.shape, (TONE_SAMPLE_RATE, TONE_CHANNELS))
        self.assertEqual(buf.dtype, np.float32)
        peak = float(np.abs(buf).max())
        self.assertAlmostEqual(peak, 10.0 ** (TONE_LEVEL_DB / 20.0), places=3)
        self.assertAlmostEqual(peak, 0.251, places=3)

    def test_channels_identical(self):
        buf = tone_buffer(duration_sec=0.1)
        self.assertTrue(np.array_equal(buf[:, 0], buf[:, 1]))

    def test_frequency_is_1khz(self):
        buf = tone_buffer(duration_sec=0.5)
        mono = buf[:, 0]
        spec = np.abs(np.fft.rfft(mono))
        freqs = np.fft.rfftfreq(mono.shape[0], d=1.0 / TONE_SAMPLE_RATE)
        peak_hz = float(freqs[int(np.argmax(spec))])
        self.assertAlmostEqual(peak_hz, TONE_FREQ_HZ, delta=2.0)

    def test_fade_edges_are_quiet(self):
        buf = tone_buffer()
        self.assertLess(abs(float(buf[0, 0])), 0.01)
        self.assertLess(abs(float(buf[-1, 0])), 0.01)

    def test_duration_controls_length(self):
        self.assertEqual(tone_buffer(duration_sec=0.25).shape[0], 12000)


class LatencyTest(unittest.TestCase):
    """Перевод задержки в миллисекунды."""

    def test_1024_samples_at_48k(self):
        self.assertAlmostEqual(latency_ms_from_samples(1024, 48000), 21.333, places=2)

    def test_zero_and_bad_values(self):
        self.assertEqual(latency_ms_from_samples(0, 48000), 0.0)
        self.assertEqual(latency_ms_from_samples(1024, 0), 0.0)
        self.assertEqual(latency_ms_from_samples(-5, 48000), 0.0)
        self.assertEqual(latency_ms_from_samples("x", 48000), 0.0)


class PlayTestToneTest(unittest.TestCase):
    """play_test_tone: параметры OutputStream и содержимое буфера."""

    def setUp(self):
        _FakeStream.instances = []

    def test_opens_stream_on_selected_device(self):
        with mock.patch.object(ot, "sd", _FakeSd):
            ok = play_test_tone(device_index=7, duration_sec=0.05)
        self.assertTrue(ok)
        self.assertEqual(len(_FakeStream.instances), 1)
        st = _FakeStream.instances[0]
        self.assertEqual(st.kw.get("device"), 7)
        self.assertEqual(st.kw.get("samplerate"), TONE_SAMPLE_RATE)
        self.assertEqual(st.kw.get("channels"), TONE_CHANNELS)
        self.assertEqual(st.kw.get("dtype"), "float32")
        self.assertTrue(st.started)
        self.assertTrue(st.stopped)
        self.assertTrue(st.closed)

    def test_default_device_is_none(self):
        with mock.patch.object(ot, "sd", _FakeSd):
            play_test_tone(duration_sec=0.05)
        self.assertIsNone(_FakeStream.instances[0].kw.get("device"))

    def test_callback_writes_1khz_sine(self):
        with mock.patch.object(ot, "sd", _FakeSd):
            play_test_tone(device_index=1, duration_sec=0.05)
        st = _FakeStream.instances[0]
        out = np.zeros((2400, 2), dtype=np.float32)
        st.kw["callback"](out, 2400, None, None)
        expected = tone_buffer(duration_sec=0.05)
        self.assertTrue(np.allclose(out, expected))
        self.assertAlmostEqual(float(np.abs(out).max()), 0.251, places=3)

    def test_no_sounddevice_returns_false(self):
        with mock.patch.object(ot, "sd", None):
            self.assertFalse(play_test_tone(device_index=0, duration_sec=0.01))


class PingDeviceTest(unittest.TestCase):
    """Quick Ping Check: клики идут на выбранное устройство вывода."""

    def setUp(self):
        _FakeStream.instances = []

    def test_device_index_passed_to_output_stream(self):
        ai = AudioIn(gate_db=-70.0)
        ai._state = InputState.RUNNING
        with mock.patch("core.audio_in.sd", _FakeSd):
            ok = ai.start_ping_check(6, device_index=7)
            self.assertTrue(ok)
            self.assertEqual(_FakeStream.instances[0].kw.get("device"), 7)
            ai.cancel_ping_check()

    def test_default_device_is_none(self):
        ai = AudioIn(gate_db=-70.0)
        ai._state = InputState.RUNNING
        with mock.patch("core.audio_in.sd", _FakeSd):
            self.assertTrue(ai.start_ping_check(6))
            self.assertIsNone(_FakeStream.instances[0].kw.get("device"))
            ai.cancel_ping_check()

    def test_click_stream_closed_after_cancel(self):
        ai = AudioIn(gate_db=-70.0)
        ai._state = InputState.RUNNING
        with mock.patch("core.audio_in.sd", _FakeSd):
            ai.start_ping_check(6, device_index=2)
            ai.cancel_ping_check()
        st = _FakeStream.instances[0]
        self.assertTrue(st.stopped)
        self.assertTrue(st.closed)
        self.assertFalse(ai.ping_active)


class _FakeAudioOut:
    """Заглушка AudioOut: только поля для строки задержки."""

    def __init__(self, hw_latency_samples: int = 1024, sample_rate: int = 48000) -> None:
        self.hw_latency_samples = hw_latency_samples
        self.sample_rate = sample_rate


class _FakeAudioInPing:
    """Заглушка AudioIn: запоминает параметры start_ping_check."""

    def __init__(self) -> None:
        self.is_running = True
        self.ping_active = False
        self.ping_progress = 0.0
        self.ping_result = None
        self.level_db = -60.0
        self.peak_db = -60.0
        self.gate_open = False
        self.clip = False
        self.error = ""
        self.calls: list[tuple] = []

    def start(self, *_a, **_k) -> bool:
        return True

    def stop(self) -> None:
        pass

    def set_gate_db(self, db: float) -> None:
        pass

    def set_gain_db(self, db: float) -> None:
        pass

    def reset_clip(self) -> None:
        pass

    def cancel_ping_check(self) -> None:
        pass

    def start_ping_check(self, clicks: int = 10, device_index=None) -> bool:
        self.calls.append((clicks, device_index))
        return True


class DialogOutputTest(unittest.TestCase):
    """Диалог «Аудио»: карточка «Тест вывода», задержка, тон, устройство Ping."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc!r}")
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def _dialog(storage, audio_in=None, audio_out=None):
        from ui.settings_dialog import SettingsDialog

        return SettingsDialog(
            storage,
            storage.load_audio_settings(),
            audio_in=audio_in,
            audio_out=audio_out,
        )

    def test_latency_label_shows_ms_and_buffer(self):
        st = AppStorage(tempfile.mkdtemp())
        dlg = self._dialog(st, _FakeAudioInPing(), _FakeAudioOut(1024, 48000))
        self.assertIn("21.3", dlg.latency_lbl.text())
        self.assertIn("1024", dlg.latency_lbl.text())
        dlg.deleteLater()

    def test_latency_unknown_without_measurement(self):
        st = AppStorage(tempfile.mkdtemp())
        dlg = self._dialog(st, _FakeAudioInPing(), _FakeAudioOut(0, 48000))
        self.assertEqual(dlg.latency_lbl.text(), "—")
        dlg.deleteLater()

    def test_latency_unknown_without_audio_out(self):
        st = AppStorage(tempfile.mkdtemp())
        dlg = self._dialog(st, _FakeAudioInPing(), None)
        self.assertEqual(dlg.latency_lbl.text(), "—")
        dlg.deleteLater()

    def test_tone_button_text(self):
        st = AppStorage(tempfile.mkdtemp())
        dlg = self._dialog(st, _FakeAudioInPing(), None)
        self.assertEqual(dlg.tone_btn.text(), "Тон 1 кГц · 1 сек")
        dlg.deleteLater()

    def test_tone_button_plays_on_selected_device(self):
        st = AppStorage(tempfile.mkdtemp())
        dlg = self._dialog(st, _FakeAudioInPing(), None)
        with mock.patch(
            "ui.settings_dialog.resolve_output_device", return_value=(3, 48000)
        ), mock.patch("ui.settings_dialog.play_test_tone") as m:
            dlg.tone_btn.click()
            time.sleep(0.15)
        self.assertTrue(m.called)
        kw = m.call_args.kwargs
        self.assertEqual(kw.get("device_index"), 3)
        self.assertEqual(kw.get("sample_rate"), 48000)
        dlg.deleteLater()

    def test_ping_uses_selected_output_device(self):
        st = AppStorage(tempfile.mkdtemp())
        fake_in = _FakeAudioInPing()
        dlg = self._dialog(st, fake_in, None)
        with mock.patch("ui.settings_dialog.resolve_output_device", return_value=(5, 48000)):
            dlg.ping_btn.click()
        self.assertTrue(fake_in.calls)
        self.assertEqual(fake_in.calls[-1][1], 5)
        dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
