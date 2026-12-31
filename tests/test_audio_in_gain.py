"""Правка B (v3.0.0): усиление входа AudioIn (input_gain_db).

Проверяется без звуковой карты (реальный поток не открывается):
  * set_gain_db: clamp −12…+24 дБ и линейный коэффициент (0 дБ → 1.0);
  * чистая функция apply_gain: усиление, мягкий клип ±1.0, быстрый путь при 0 дБ;
  * рабочий поток AudioIn._drain_ring: сигнал усиливается ДО RMS (VU / gate / clip)
    и ДО записи в кольцо 48 кГц (read_pcm48 → Feedback);
  * storage: load_input_gain_db / save_input_gain_db (roundtrip, clamp, чужие ключи целы);
  * диалог «Аудио»: ползунок Gain −12…+24, сохранение и восстановление значения.
"""

import json
import math
import os
import sys
import tempfile
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.audio_in import (
    DEFAULT_GAIN_DB,
    MAX_GAIN_DB,
    MIN_GAIN_DB,
    AudioIn,
    apply_gain,
)
from storage.app_storage import AppStorage


def _sine(amp: float, n: int = 4096) -> np.ndarray:
    t = np.arange(n, dtype=np.float32)
    return (amp * np.sin(2.0 * np.pi * 440.0 * t / 48000.0)).astype(np.float32)


def _rms_db(block: np.ndarray) -> float:
    acc = float(np.dot(block, block))
    rms = math.sqrt(acc / float(block.shape[0])) if acc > 0.0 else 0.0
    if rms <= 1e-6:
        return -90.0
    return max(-90.0, 20.0 * math.log10(rms))


class GainParamTest(unittest.TestCase):
    """Параметры усиления в AudioIn."""

    def test_default_gain_is_zero(self):
        ai = AudioIn()
        self.assertEqual(ai.gain_db, DEFAULT_GAIN_DB)
        self.assertEqual(ai.gain_linear, 1.0)

    def test_clamp_low(self):
        ai = AudioIn()
        ai.set_gain_db(-99.0)
        self.assertEqual(ai.gain_db, MIN_GAIN_DB)
        self.assertAlmostEqual(ai.gain_linear, 10.0 ** (-12.0 / 20.0), places=6)

    def test_clamp_high(self):
        ai = AudioIn()
        ai.set_gain_db(99.0)
        self.assertEqual(ai.gain_db, MAX_GAIN_DB)

    def test_linear_zero_db(self):
        ai = AudioIn()
        ai.set_gain_db(0.0)
        self.assertEqual(ai.gain_linear, 1.0)

    def test_linear_plus6(self):
        ai = AudioIn()
        ai.set_gain_db(6.0)
        self.assertAlmostEqual(ai.gain_linear, 2.0, places=2)

    def test_linear_minus6(self):
        ai = AudioIn()
        ai.set_gain_db(-6.0)
        self.assertAlmostEqual(ai.gain_linear, 0.5, places=2)

    def test_bad_values_ignored(self):
        ai = AudioIn()
        ai.set_gain_db(3.0)
        ai.set_gain_db("oops")
        ai.set_gain_db(float("nan"))
        self.assertEqual(ai.gain_db, 3.0)


class ApplyGainTest(unittest.TestCase):
    """Чистая функция apply_gain (быстрый путь и клип)."""

    def test_fast_path_zero_db_returns_same_object(self):
        block = _sine(0.2)
        out = apply_gain(block, 1.0)
        self.assertIs(out, block)

    def test_gain_doubles_rms(self):
        block = _sine(0.2)
        out = apply_gain(block, 2.0)
        self.assertAlmostEqual(_rms_db(out) - _rms_db(block), 6.02, places=1)

    def test_gain_minus6_halves(self):
        block = _sine(0.4)
        out = apply_gain(block, 0.5)
        self.assertAlmostEqual(_rms_db(out) - _rms_db(block), -6.02, places=1)

    def test_clip_to_unit_range(self):
        block = _sine(0.9)
        out = apply_gain(block, 10.0)
        self.assertLessEqual(float(out.max()), 1.0)
        self.assertGreaterEqual(float(out.min()), -1.0)
        self.assertAlmostEqual(float(out.max()), 1.0, places=6)

    def test_dtype_stays_float32(self):
        out = apply_gain(_sine(0.1), 2.0)
        self.assertEqual(out.dtype, np.float32)


class WorkerGainTest(unittest.TestCase):
    """Рабочий поток (_drain_ring): усиление до RMS и до кольца 48 кГц."""

    @staticmethod
    def _feed(ai: AudioIn, block: np.ndarray) -> None:
        n = int(block.shape[0])
        ai._device_sr = 48000
        ai._ring[:n] = block
        ai._ring_w = n % ai._ring.shape[0]
        ai._ring_r = 0
        ai._ring_frames = n
        ai._drain_ring()

    def test_zero_db_keeps_level(self):
        ai = AudioIn(gate_db=-70.0)
        block = _sine(0.1)
        self._feed(ai, block)
        self.assertAlmostEqual(ai.level_db, _rms_db(block), places=1)

    def test_plus6_db_raises_level_by_6(self):
        ai = AudioIn(gate_db=-70.0)
        ai.set_gain_db(6.0)
        block = _sine(0.1)
        self._feed(ai, block)
        self.assertAlmostEqual(ai.level_db - _rms_db(block), 6.02, places=1)

    def test_gain_applied_to_pcm48_for_feedback(self):
        ai = AudioIn(gate_db=-70.0)
        ai.set_gain_db(6.0)
        block = _sine(0.1)
        self._feed(ai, block)
        pcm = ai.read_pcm48(block.shape[0])
        self.assertEqual(pcm.shape[0], block.shape[0])
        self.assertAlmostEqual(_rms_db(pcm) - _rms_db(block), 6.02, places=1)

    def test_loud_block_is_clipped(self):
        ai = AudioIn(gate_db=-70.0)
        ai.set_gain_db(24.0)
        block = _sine(0.5)
        self._feed(ai, block)
        pcm = ai.read_pcm48(block.shape[0])
        self.assertLessEqual(float(pcm.max()), 1.0)
        self.assertGreaterEqual(float(pcm.min()), -1.0)
        self.assertTrue(ai.clip)


class CallbackGainTest(unittest.TestCase):
    """Колбэк входа: буфер НЕ умножается (zero-alloc), но дБ сдвигаются на gain_db."""

    @staticmethod
    def _call(ai: AudioIn, block: np.ndarray) -> None:
        indata = block.reshape(-1, 1)
        ai._input_callback(indata, int(block.shape[0]), None, None)

    def test_peak_shifted_by_gain_db(self):
        block = _sine(0.1)
        ai0 = AudioIn(gate_db=-70.0)
        self._call(ai0, block)
        peak0 = ai0.peak_db
        ai6 = AudioIn(gate_db=-70.0)
        ai6.set_gain_db(6.0)
        self._call(ai6, block)
        self.assertAlmostEqual(ai6.peak_db - peak0, 6.02, places=1)

    def test_callback_buffer_stays_raw(self):
        block = _sine(0.1)
        ai = AudioIn(gate_db=-70.0)
        ai.set_gain_db(12.0)
        self._call(ai, block)
        raw = ai._ring[: block.shape[0]]
        self.assertAlmostEqual(float(np.abs(raw).max()), float(np.abs(block).max()), places=5)


class StorageGainTest(unittest.TestCase):
    """storage: ключ input_gain_db."""

    def setUp(self):
        self.storage = AppStorage(tempfile.mkdtemp())

    def test_default_zero(self):
        self.assertEqual(self.storage.load_input_gain_db(), 0.0)

    def test_roundtrip(self):
        self.storage.save_input_gain_db(6.0)
        self.assertEqual(self.storage.load_input_gain_db(), 6.0)

    def test_clamp_on_save(self):
        self.storage.save_input_gain_db(999.0)
        self.assertEqual(self.storage.load_input_gain_db(), 24.0)
        self.storage.save_input_gain_db(-999.0)
        self.assertEqual(self.storage.load_input_gain_db(), -12.0)

    def test_clamp_on_load(self):
        with open(self.storage.settings_path, "w", encoding="utf-8") as f:
            json.dump({"input_gain_db": 500.0}, f)
        self.assertEqual(self.storage.load_input_gain_db(), 24.0)

    def test_garbage_on_load(self):
        with open(self.storage.settings_path, "w", encoding="utf-8") as f:
            json.dump({"input_gain_db": "abc"}, f)
        self.assertEqual(self.storage.load_input_gain_db(), 0.0)

    def test_save_keeps_other_keys(self):
        self.storage.save_ui_mode("sync")
        self.storage.save_sync_offset_ms(25)
        self.storage.save_input_gain_db(9.0)
        self.assertEqual(self.storage.load_ui_mode(), "sync")
        self.assertEqual(self.storage.load_sync_offset_ms(), 25)
        self.assertEqual(self.storage.load_input_gain_db(), 9.0)

    def test_load_input_settings_includes_gain(self):
        self.storage.save_input_gain_db(12.0)
        cfg = self.storage.load_input_settings()
        self.assertEqual(cfg["input_gain_db"], 12.0)

    def test_save_input_settings_does_not_wipe_gain(self):
        self.storage.save_input_gain_db(12.0)
        self.storage.save_input_settings("", -40.0, 5)
        self.assertEqual(self.storage.load_input_gain_db(), 12.0)


class DialogGainTest(unittest.TestCase):
    """Диалог «Аудио»: ползунок Gain, сохранение и восстановление."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - окружение без PySide6
            raise unittest.SkipTest(f"PySide6 недоступен: {exc!r}")
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def _dialog(storage):
        from ui.settings_dialog import SettingsDialog

        return SettingsDialog(storage, storage.load_audio_settings())

    def test_slider_range_and_default(self):
        st = AppStorage(tempfile.mkdtemp())
        try:
            dlg = self._dialog(st)
        except Exception as exc:  # pragma: no cover - окружение без звука
            self.skipTest(f"диалог недоступен: {exc!r}")
        self.assertEqual(dlg.gain_slider.minimum(), -12)
        self.assertEqual(dlg.gain_slider.maximum(), 24)
        self.assertEqual(dlg.gain_slider.value(), 0)
        dlg.deleteLater()

    def test_slider_saves_and_applies_to_audio_in(self):
        st = AppStorage(tempfile.mkdtemp())
        dlg = self._dialog(st)
        dlg.gain_slider.setValue(6)
        self.assertEqual(st.load_input_gain_db(), 6.0)
        self.assertAlmostEqual(dlg.audio_in.gain_db, 6.0)
        self.assertIn("+6", dlg.gain_lbl.text())
        dlg.deleteLater()

    def test_value_restored_on_reopen(self):
        st = AppStorage(tempfile.mkdtemp())
        dlg = self._dialog(st)
        dlg.gain_slider.setValue(-4)
        dlg.deleteLater()
        dlg2 = self._dialog(st)
        self.assertEqual(dlg2.gain_slider.value(), -4)
        self.assertAlmostEqual(dlg2.audio_in.gain_db, -4.0)
        self.assertIn("-4", dlg2.gain_lbl.text())
        dlg2.deleteLater()


if __name__ == "__main__":
    unittest.main()
