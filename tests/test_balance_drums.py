"""Баланс громкости ударных в SynthEngine (_auto_balance_track / _soft_limit_inplace).

Проблема: трек ударных вообще не проходил авто-баланс (ранний return), поэтому в
миксе он звучал на 5…11 дБ тише гитар и баса («барабаны еле слышны»). Жёсткий
предел пика поднять их тоже не давал: пик уже был 0.86 при цели 0.90.

Проверяется:
  * _soft_limit_inplace не трогает сэмплы ниже колена (knee) и сжимает громкие к
    потолку (ceiling), сохраняя знак, форму и dtype (1D и 2D);
  * _auto_balance_track поднимает RMS ударных и держит пик в пределах потолка;
  * мелодическая ветка считается по-прежнему (жёсткий предел пика) — бит-в-бит;
  * пустой и «молчащий» буферы обрабатываются без ошибок.
"""

import os
import sys
import unittest

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.models import Track
from core.synth_engine import (
    DRUM_LIMIT_CEILING,
    DRUM_LIMIT_KNEE,
    DRUM_TARGET_RMS,
    SynthEngine,
    _soft_limit_inplace,
)

TARGET_RMS = 0.09
PEAK_LIMIT = 0.90


def _drum_track():
    return Track(index=0, name="Drums", instrument_role="drums", program=0, channel_hint=9)


def _guitar_track():
    return Track(
        index=1, name="Guitar", instrument_role="rhythm_guitar", program=30, channel_hint=1
    )


def _drum_like_buffer(frames=48000, hits=24, hit_len=600, hit_amp=0.85, bed_amp=0.02):
    """Похожий на барабаны буфер: редкие громкие удары на тихом «фоне»."""
    buf = np.full((frames, 2), bed_amp, dtype=np.float32)
    step = max(1, frames // max(1, hits))
    decay = np.exp(-np.linspace(0.0, 4.0, hit_len)).astype(np.float32)
    for k in range(hits):
        start = k * step
        end = min(frames, start + hit_len)
        n = end - start
        buf[start:end, 0] = hit_amp * decay[:n]
        buf[start:end, 1] = -hit_amp * decay[:n]
    return buf


def _active_rms(buf):
    mono = buf.mean(axis=1) if buf.ndim == 2 else buf
    active = np.abs(mono) > 1e-4
    if not bool(active.any()):
        return 0.0
    return float(np.sqrt((mono[active] ** 2).mean()))


class SoftLimiterTests(unittest.TestCase):
    def test_quiet_samples_untouched(self):
        buf = np.linspace(-DRUM_LIMIT_KNEE * 0.9, DRUM_LIMIT_KNEE * 0.9, 4000, dtype=np.float32)
        before = buf.copy()
        _soft_limit_inplace(buf)
        np.testing.assert_allclose(buf, before, rtol=0.0, atol=0.0)

    def test_loud_peaks_pressed_to_ceiling(self):
        buf = np.array([2.0, -2.0, 0.0, DRUM_LIMIT_KNEE, -DRUM_LIMIT_KNEE], dtype=np.float32)
        _soft_limit_inplace(buf)
        self.assertLessEqual(float(np.abs(buf).max()), DRUM_LIMIT_CEILING + 1e-6)
        self.assertGreater(buf[0], 0.0)
        self.assertLess(buf[1], 0.0)
        self.assertAlmostEqual(float(buf[2]), 0.0, places=6)

    def test_continuous_at_knee(self):
        knee = DRUM_LIMIT_KNEE
        buf = np.array([knee - 1e-4, knee + 1e-4], dtype=np.float32)
        _soft_limit_inplace(buf)
        self.assertAlmostEqual(float(buf[0]), float(buf[1]), places=3)

    def test_2d_shape_and_dtype_preserved(self):
        buf = _drum_like_buffer()
        shape = buf.shape
        _soft_limit_inplace(buf)
        self.assertEqual(buf.shape, shape)
        self.assertEqual(buf.dtype, np.float32)
        self.assertLessEqual(float(np.abs(buf).max()), DRUM_LIMIT_CEILING + 1e-6)

    def test_empty_buffer_noop(self):
        buf = np.zeros((0, 2), dtype=np.float32)
        _soft_limit_inplace(buf)  # не должно падать
        self.assertEqual(buf.shape, (0, 2))


class _DummySong:
    """Минимальная заготовка Song для _auto_balance (нужны только .tracks)."""

    def __init__(self):
        self.tracks = [_drum_track(), _guitar_track()]


class AutoBalanceDrumsTests(unittest.TestCase):
    def setUp(self):
        self.engine = SynthEngine(user_bank_path=None)

    def test_drums_get_louder_and_stay_below_ceiling(self):
        buf = _drum_like_buffer()
        rms_before = _active_rms(buf)
        peak_before = float(np.abs(buf).max())
        self.engine._auto_balance_track(_drum_track(), buf)
        self.assertGreater(_active_rms(buf), rms_before * 1.3)
        self.assertLessEqual(float(np.abs(buf).max()), DRUM_LIMIT_CEILING + 1e-4)
        self.assertFalse(bool(np.isnan(buf).any()))
        # без лимитера пик ушёл бы выше потолка — значит лимитер реально работал
        self.assertGreater(peak_before * (DRUM_TARGET_RMS / rms_before), DRUM_LIMIT_CEILING)

    def test_quiet_drums_not_boosted_above_target(self):
        buf = _drum_like_buffer(hit_amp=0.05, bed_amp=0.01)
        self.engine._auto_balance_track(_drum_track(), buf)
        self.assertLessEqual(_active_rms(buf), DRUM_TARGET_RMS * 1.5)

    def test_melodic_track_unchanged(self):
        buf = np.full((48000, 2), 0.02, dtype=np.float32)
        buf[100:400, :] = 0.5
        before = buf.copy()
        rms = _active_rms(before)
        expected_gain = min(TARGET_RMS / rms, PEAK_LIMIT / float(np.abs(before).max()))
        expected_gain = max(0.25, min(6.0, expected_gain))
        self.engine._auto_balance_track(_guitar_track(), buf)
        np.testing.assert_allclose(buf, before * np.float32(expected_gain), rtol=1e-5, atol=1e-6)

    def test_melodic_peak_still_clamped(self):
        buf = _drum_like_buffer()
        self.engine._auto_balance_track(_guitar_track(), buf)
        self.assertLessEqual(float(np.abs(buf).max()), PEAK_LIMIT + 1e-4)

    def test_silent_buffer_noop(self):
        buf = np.zeros((48000, 2), dtype=np.float32)
        self.engine._auto_balance_track(_drum_track(), buf)
        self.assertEqual(float(np.abs(buf).max()), 0.0)

    def test_empty_buffer_noop(self):
        self.engine._auto_balance_track(_drum_track(), np.zeros((0, 2), dtype=np.float32))
        self.engine._auto_balance_track(_guitar_track(), np.zeros((0, 2), dtype=np.float32))

    def test_none_buffer_noop(self):
        self.engine._auto_balance_track(_drum_track(), None)

    def test_auto_balance_runs_for_all_tracks(self):
        drum_buf = _drum_like_buffer()
        guitar_buf = _drum_like_buffer()
        rms_before = _active_rms(drum_buf)
        self.engine._auto_balance({0: drum_buf, 1: guitar_buf}, _DummySong())
        self.assertGreater(_active_rms(drum_buf), rms_before * 1.3)


if __name__ == "__main__":
    unittest.main()
