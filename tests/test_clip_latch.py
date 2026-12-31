"""Правка C (v3.0.0): CLIP-латч (залипание 1.5 с) и унификация порогов.

Проверяется без звуковой карты:
  * чистая функция update_clip(): окно 1.5 с при уровне >= CLIP_DB, не укорачивается;
  * AudioIn: рабочий поток ставит латч, свойство clip держит 1.5 с, reset_clip() гасит;
  * канон порогов: VuMeterWidget.CLIP_DB == core.audio_in.CLIP_DB (−1.0 дБ),
    gate clamp в AudioIn и диапазон слайдера в диалоге совпадают (−70…−5);
  * лампа CLIP в VU-виджете реально рисуется (пиксели меняются);
  * диалог «Аудио»: кнопка «Сброс CLIP» и слайдер gate до −5.
"""

import os
import sys
import tempfile
import time
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.audio_in import (
    CLIP_DB,
    CLIP_HOLD_SEC,
    AudioIn,
    update_clip,
)
from storage.app_storage import AppStorage


def _square(n: int = 4096) -> np.ndarray:
    """Полношкальный меандр ±1.0 → RMS = 1.0 → 0 дБ (заведомо выше CLIP_DB)."""
    block = np.ones(n, dtype=np.float32)
    block[1::2] = -1.0
    return block


def _quiet(n: int = 4096) -> np.ndarray:
    t = np.arange(n, dtype=np.float32)
    return (0.01 * np.sin(2.0 * np.pi * 440.0 * t / 48000.0)).astype(np.float32)


class UpdateClipTest(unittest.TestCase):
    """Чистая логика CLIP-латча."""

    def test_below_threshold_keeps_window(self):
        self.assertEqual(update_clip(CLIP_DB - 0.01, 100.0, 0.0), 0.0)
        self.assertAlmostEqual(update_clip(-30.0, 100.0, 105.0), 105.0, places=6)

    def test_at_and_above_threshold_sets_hold(self):
        self.assertAlmostEqual(update_clip(CLIP_DB, 100.0, 0.0), 100.0 + CLIP_HOLD_SEC, places=6)
        self.assertAlmostEqual(update_clip(0.0, 100.0, 0.0), 100.0 + CLIP_HOLD_SEC, places=6)

    def test_window_never_shrinks(self):
        self.assertAlmostEqual(update_clip(0.0, 100.0, 200.0), 200.0, places=6)

    def test_hold_is_1_5_sec(self):
        self.assertEqual(CLIP_HOLD_SEC, 1.5)

    def test_bad_values(self):
        self.assertEqual(update_clip("x", 1.0, 2.0), 0.0)
        self.assertEqual(update_clip(0.0, float("nan"), 0.0), 0.0)


class AudioInClipLatchTest(unittest.TestCase):
    """Латч в AudioIn: рабочий поток, свойство clip, reset_clip."""

    @staticmethod
    def _feed(ai: AudioIn, block: np.ndarray) -> None:
        n = int(block.shape[0])
        ai._device_sr = 48000
        ai._ring[:n] = block
        ai._ring_w = n % ai._ring.shape[0]
        ai._ring_r = 0
        ai._ring_frames = n
        ai._drain_ring()

    def test_default_not_clipped(self):
        ai = AudioIn()
        self.assertFalse(ai.clip)
        self.assertEqual(ai._clip_until_ts, 0.0)

    def test_loud_block_sets_1_5s_window(self):
        ai = AudioIn(gate_db=-70.0)
        t0 = time.monotonic()
        self._feed(ai, _square())
        self.assertTrue(ai.clip)
        delta = ai._clip_until_ts - t0
        self.assertGreaterEqual(delta, CLIP_HOLD_SEC - 0.05)
        self.assertLessEqual(delta, CLIP_HOLD_SEC + 0.5)

    def test_quiet_block_after_clip_keeps_latch(self):
        ai = AudioIn(gate_db=-70.0)
        self._feed(ai, _square())
        until = ai._clip_until_ts
        self._feed(ai, _quiet())
        self.assertEqual(ai._clip_until_ts, until)
        self.assertTrue(ai.clip)

    def test_clip_expires(self):
        ai = AudioIn(gate_db=-70.0)
        ai._clip_until_ts = time.monotonic() + 0.05
        self.assertTrue(ai.clip)
        time.sleep(0.09)
        self.assertFalse(ai.clip)

    def test_reset_clip(self):
        ai = AudioIn(gate_db=-70.0)
        self._feed(ai, _square())
        self.assertTrue(ai.clip)
        ai.reset_clip()
        self.assertFalse(ai.clip)
        self.assertEqual(ai._clip_until_ts, 0.0)

    def test_quiet_block_does_not_clip(self):
        ai = AudioIn(gate_db=-70.0)
        self._feed(ai, _quiet())
        self.assertFalse(ai.clip)
        self.assertEqual(ai._clip_until_ts, 0.0)


class ThresholdUnificationTest(unittest.TestCase):
    """Каноны порогов: CLIP_DB один на всех, gate clamp −70…−5."""

    def test_vu_widget_uses_audio_in_clip_db(self):
        from ui.widgets.vu_meter_widget import VuMeterWidget

        self.assertEqual(VuMeterWidget.CLIP_DB, CLIP_DB)
        self.assertEqual(CLIP_DB, -1.0)

    def test_audio_in_gate_clamp_is_minus70_minus5(self):
        ai = AudioIn()
        ai.set_gate_db(-99.0)
        self.assertEqual(ai.gate_db, -70.0)
        ai.set_gate_db(0.0)
        self.assertEqual(ai.gate_db, -5.0)
        ai.set_gate_db(-5.0)
        self.assertEqual(ai.gate_db, -5.0)


class VuMeterClipLampTest(unittest.TestCase):
    """Лампа CLIP в VU-виджете: горит, когда clip=True, и гаснет при False."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover - окружение без PySide6
            raise unittest.SkipTest(f"PySide6 недоступен: {exc!r}")
        cls.app = QApplication.instance() or QApplication([])

    def test_lamp_changes_pixels(self):
        from ui.widgets.vu_meter_widget import VuMeterWidget

        w = VuMeterWidget()
        w.resize(280, 18)
        w.set_level(-20.0, -20.0, True, False)
        img_off = w.grab().toImage()
        w.set_level(-20.0, -20.0, True, True)
        img_on = w.grab().toImage()
        self.assertNotEqual(bytes(img_off.constBits()), bytes(img_on.constBits()))

    def test_paint_does_not_fail_at_min_width(self):
        from ui.widgets.vu_meter_widget import VuMeterWidget

        w = VuMeterWidget()
        w.resize(180, 16)
        w.set_level(0.0, 0.0, True, True)
        w.grab()  # не должно бросать исключений — геометрия не ломается


class DialogClipAndGateTest(unittest.TestCase):
    """Диалог «Аудио»: слайдер gate до −5 и кнопка «Сброс CLIP»."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc!r}")
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def _dialog(storage):
        from ui.settings_dialog import SettingsDialog

        return SettingsDialog(storage, storage.load_audio_settings())

    def test_gate_slider_reaches_minus5(self):
        st = AppStorage(tempfile.mkdtemp())
        try:
            dlg = self._dialog(st)
        except Exception as exc:  # pragma: no cover - окружение без звука
            self.skipTest(f"диалог недоступен: {exc!r}")
        self.assertEqual(dlg.gate_slider.minimum(), -70)
        self.assertEqual(dlg.gate_slider.maximum(), -5)
        dlg.gate_slider.setValue(-5)
        self.assertEqual(dlg.audio_in.gate_db, -5.0)
        self.assertEqual(st.load_input_settings()["input_noise_gate_db"], -5.0)
        self.assertIn("-5", dlg.gate_lbl.text())
        dlg.deleteLater()

    def test_clip_reset_button(self):
        st = AppStorage(tempfile.mkdtemp())
        dlg = self._dialog(st)
        dlg.audio_in._clip_until_ts = time.monotonic() + 10.0
        self.assertTrue(dlg.audio_in.clip)
        dlg.clip_btn.click()
        self.assertFalse(dlg.audio_in.clip)
        dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
