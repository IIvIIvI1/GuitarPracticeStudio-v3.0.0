"""Правка D (v3.0.0): авто-калибровка входа (gain + Noise Gate по RMS-окнам).

Проверяется без звуковой карты:
  * чистая функция calibrate_input() на синтетике (шум/игра/громко/тишина/пусто);
  * clamp-ы gain (−12…+24) и gate (−70…−5) совпадают с каноном core/audio_in.py;
  * диалог «Аудио»: кнопка «Авто-калибровка», сбор RMS по тику 50 мс, прогресс,
    применение к ползункам/AudioIn/settings.json и текст отчёта; отмена; нет входа.
"""

import os
import sys
import tempfile
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.audio_in import (
    DEFAULT_GATE_DB,
    MAX_GAIN_DB,
    MAX_GATE_DB,
    MIN_GAIN_DB,
    MIN_GATE_DB,
)
from core.input_calibration import (
    NO_SIGNAL_DB,
    TARGET_MEDIAN_DB,
    calibrate_input,
    clamp_gain_db,
    clamp_gate_db,
)
from storage.app_storage import AppStorage


class CalibrateInputTest(unittest.TestCase):
    """Чистая логика подбора gain и gate."""

    def test_noise_minus50_playing_minus10(self):
        # 40% шума (−50) + 60% игры (−10): p10 = −50, p50 = −10
        samples = [-50.0] * 40 + [-10.0] * 60
        gain, gate, median, noise = calibrate_input(samples)
        self.assertAlmostEqual(gain, -5.0, places=6)  # -15 - (-10)
        self.assertAlmostEqual(gate, -42.0, places=6)  # -50 + 8
        self.assertAlmostEqual(median, -10.0, places=6)
        self.assertAlmostEqual(noise, -50.0, places=6)

    def test_half_and_half_median_is_midpoint(self):
        # Ровно 50/50 шум/игра: истинная медиана (p50) = −30 → gain = +15
        gain, gate, median, noise = calibrate_input([-50.0] * 50 + [-10.0] * 50)
        self.assertAlmostEqual(median, -30.0, places=6)
        self.assertAlmostEqual(gain, 15.0, places=6)
        self.assertAlmostEqual(gate, -42.0, places=6)
        self.assertAlmostEqual(noise, -50.0, places=6)

    def test_only_noise_minus60(self):
        gain, gate, median, noise = calibrate_input([-60.0] * 100)
        self.assertAlmostEqual(gain, MAX_GAIN_DB, places=6)  # -15 + 60 = 45 → clamp +24
        self.assertAlmostEqual(gate, -52.0, places=6)  # -60 + 8
        self.assertAlmostEqual(median, -60.0, places=6)
        self.assertAlmostEqual(noise, -60.0, places=6)

    def test_loud_minus5(self):
        gain, gate, median, noise = calibrate_input([-5.0] * 100)
        self.assertAlmostEqual(gain, -10.0, places=6)  # -15 - (-5)
        self.assertAlmostEqual(gate, MAX_GATE_DB, places=6)  # -5 + 8 = +3 → clamp −5
        self.assertAlmostEqual(median, -5.0, places=6)
        self.assertAlmostEqual(noise, -5.0, places=6)

    def test_full_scale_clamps_gain_to_minus12(self):
        gain, gate, _median, _noise = calibrate_input([0.0] * 100)
        self.assertAlmostEqual(gain, MIN_GAIN_DB, places=6)  # -15 → clamp −12
        self.assertAlmostEqual(gate, MAX_GATE_DB, places=6)

    def test_custom_target(self):
        gain, gate, median, _noise = calibrate_input([-20.0] * 100, target_db=-10.0)
        self.assertAlmostEqual(gain, 10.0, places=6)
        self.assertAlmostEqual(gate, -12.0, places=6)
        self.assertAlmostEqual(median, -20.0, places=6)

    def test_default_target_is_minus15(self):
        self.assertEqual(TARGET_MEDIAN_DB, -15.0)

    def test_empty_list(self):
        self.assertEqual(calibrate_input([]), (0.0, float(DEFAULT_GATE_DB), 0.0, 0.0))

    def test_garbage_list(self):
        self.assertEqual(
            calibrate_input(["x", None, float("nan"), float("inf")]),
            (0.0, float(DEFAULT_GATE_DB), 0.0, 0.0),
        )

    def test_no_signal_keeps_gain_zero(self):
        gain, gate, median, noise = calibrate_input([-90.0] * 100)
        self.assertEqual(gain, 0.0)
        self.assertEqual(gate, float(DEFAULT_GATE_DB))
        self.assertAlmostEqual(median, -90.0, places=6)
        self.assertAlmostEqual(noise, -90.0, places=6)
        self.assertLessEqual(median, NO_SIGNAL_DB)

    def test_clamps_hold_for_wide_range(self):
        for level in (-80.0, -60.0, -40.0, -20.0, -10.0, -3.0, 0.0):
            gain, gate, _m, _n = calibrate_input([level] * 20)
            self.assertGreaterEqual(gain, MIN_GAIN_DB)
            self.assertLessEqual(gain, MAX_GAIN_DB)
            self.assertGreaterEqual(gate, MIN_GATE_DB)
            self.assertLessEqual(gate, MAX_GATE_DB)

    def test_clamp_helpers(self):
        self.assertEqual(clamp_gain_db(-999.0), MIN_GAIN_DB)
        self.assertEqual(clamp_gain_db(999.0), MAX_GAIN_DB)
        self.assertEqual(clamp_gate_db(-999.0), MIN_GATE_DB)
        self.assertEqual(clamp_gate_db(999.0), MAX_GATE_DB)

    def test_canon_constants(self):
        self.assertEqual((MIN_GAIN_DB, MAX_GAIN_DB), (-12.0, 24.0))
        self.assertEqual((MIN_GATE_DB, MAX_GATE_DB), (-70.0, -5.0))


class _FakeAudioIn:
    """Заглушка AudioIn: без sounddevice и без реального потока."""

    def __init__(self, running: bool = True, level_db: float = -30.0) -> None:
        self.is_running = running
        self.ping_active = False
        self.ping_progress = 0.0
        self.ping_result = None
        self.level_db = level_db
        self.peak_db = level_db
        self.gate_open = True
        self.clip = False
        self.error = "нет устройства"
        self.gate_db = -45.0
        self.gain_db = 0.0

    def start(self, *_a, **_k) -> bool:
        return False

    def stop(self) -> None:
        self.is_running = False

    def set_gate_db(self, db: float) -> None:
        self.gate_db = float(db)

    def set_gain_db(self, db: float) -> None:
        self.gain_db = float(db)

    def reset_clip(self) -> None:
        self.clip = False

    def cancel_ping_check(self) -> None:
        self.ping_active = False


class DialogAutoCalTest(unittest.TestCase):
    """Диалог «Аудио»: кнопка «Авто-калибровка», прогресс, отчёт, отмена."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc!r}")
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def _dialog(storage, fake):
        from ui.settings_dialog import SettingsDialog

        return SettingsDialog(storage, storage.load_audio_settings(), audio_in=fake)

    def test_button_text_ru_and_en(self):
        import json

        st = AppStorage(tempfile.mkdtemp())
        dlg = self._dialog(st, _FakeAudioIn())
        self.assertEqual(dlg.autocal_btn.text(), "Авто-калибровка (5 сек)")
        dlg.deleteLater()

        d_en = tempfile.mkdtemp()
        with open(os.path.join(d_en, "lang.json"), "w", encoding="utf-8") as f:
            json.dump({"lang": "en"}, f)
        st_en = AppStorage(d_en)
        dlg_en = self._dialog(st_en, _FakeAudioIn())
        self.assertEqual(dlg_en.autocal_btn.text(), "Auto-calibrate (5 s)")
        dlg_en.deleteLater()

    def test_no_input_message(self):
        st = AppStorage(tempfile.mkdtemp())
        fake = _FakeAudioIn(running=False)
        dlg = self._dialog(st, fake)
        dlg.autocal_btn.click()
        self.assertFalse(dlg._autocal_active)
        self.assertEqual(dlg.autocal_lbl.text(), "Вход не активен")
        dlg.deleteLater()

    def test_full_cycle_applies_gain_and_gate(self):
        st = AppStorage(tempfile.mkdtemp())
        fake = _FakeAudioIn(running=True, level_db=-50.0)
        dlg = self._dialog(st, fake)
        dlg.autocal_btn.click()
        self.assertTrue(dlg._autocal_active)
        self.assertEqual(dlg.autocal_btn.text(), "Отмена")
        self.assertIn("калибровка", dlg.autocal_lbl.text())
        # 40 тиков шума (−50 дБ), затем 60 тиков игры (−10 дБ)
        for _ in range(40):
            dlg._tick_autocal(fake)
        fake.level_db = -10.0
        fake.peak_db = -10.0
        for _ in range(60):
            dlg._tick_autocal(fake)
        # «перематываем» таймер: следующий тик завершает сбор
        dlg._autocal_t0 -= 5.0
        dlg._tick_autocal(fake)
        self.assertFalse(dlg._autocal_active)
        self.assertEqual(dlg.autocal_btn.text(), "Авто-калибровка (5 сек)")
        self.assertEqual(dlg.gain_slider.value(), -5)
        self.assertEqual(dlg.gate_slider.value(), -42)
        self.assertAlmostEqual(fake.gain_db, -5.0)
        self.assertAlmostEqual(fake.gate_db, -42.0)
        self.assertEqual(st.load_input_gain_db(), -5.0)
        self.assertEqual(st.load_input_settings()["input_noise_gate_db"], -42.0)
        self.assertIn("Gain: -5", dlg.autocal_lbl.text())
        self.assertIn("Gate: -42", dlg.autocal_lbl.text())
        self.assertIn("шум -50", dlg.autocal_lbl.text())
        dlg.deleteLater()

    def test_no_signal_shows_hint_and_keeps_sliders(self):
        st = AppStorage(tempfile.mkdtemp())
        fake = _FakeAudioIn(running=True, level_db=-90.0)
        dlg = self._dialog(st, fake)
        dlg._apply_autocal_result([-90.0] * 100)
        self.assertEqual(dlg.gain_slider.value(), 0)
        self.assertEqual(dlg.gate_slider.value(), -45)
        self.assertIn("Сигнал не обнаружен", dlg.autocal_lbl.text())
        dlg.deleteLater()

    def test_cancel_stops_collection(self):
        st = AppStorage(tempfile.mkdtemp())
        fake = _FakeAudioIn(running=True, level_db=-40.0)
        dlg = self._dialog(st, fake)
        dlg.autocal_btn.click()
        self.assertTrue(dlg._autocal_active)
        dlg._tick_autocal(fake)
        self.assertTrue(dlg._autocal_active)
        dlg.autocal_btn.click()  # «Отмена»
        self.assertFalse(dlg._autocal_active)
        self.assertEqual(dlg.autocal_btn.text(), "Авто-калибровка (5 сек)")
        self.assertEqual(dlg.autocal_lbl.text(), "")
        self.assertEqual(dlg._autocal_samples, [])
        dlg.deleteLater()

    def test_tick_input_collects_when_active(self):
        st = AppStorage(tempfile.mkdtemp())
        fake = _FakeAudioIn(running=True, level_db=-33.0)
        dlg = self._dialog(st, fake)
        dlg.autocal_btn.click()
        dlg._tick_input()
        dlg._tick_input()
        self.assertEqual(len(dlg._autocal_samples), 2)
        self.assertAlmostEqual(dlg._autocal_samples[0], -33.0)
        dlg._stop_autocal()
        dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
