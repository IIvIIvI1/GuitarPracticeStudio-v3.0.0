"""Задача 17: mute-зона слайдера «Синт ↔ Ориг» глушит синт только при привязанном MP3.

Контракт, который проверяется:
  • mp3_balance=100 и MP3 НЕ привязан (снимок mp3_state = None) → синтезатор
    звучит (в аудио-колбэке нет fill(0.0));
  • mp3_balance=100 и MP3 привязан (снимок mp3_state есть) → синтезатор
    заглушён, слышен только MP3 (поведение v3.0.0 сохранено);
  • mp3_balance=50 → звучат оба источника, mute-флаги сброшены.

Сама mute-зона (MUTE_ZONE_LOW / MUTE_ZONE_HIGH), set_balance и MixerState
не менялись — это тоже фиксируется тестом виджета. Реальное аудиоустройство
не требуется: sounddevice.OutputStream и resolve_output_device подменяются.
"""

import os
import sys
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np
from PySide6.QtWidgets import QApplication

from core import audio_out as ao
from core.models import Measure, Song, Track
from core.mp3_mixer import MixerState, Mp3Mixer
from core.transport import Transport
from ui.widgets.mp3_controls_widget import (
    MUTE_ZONE_HIGH,
    MUTE_ZONE_LOW,
    Mp3ControlsWidget,
)

SR = 48000
BLOCK = 1024
BODY_VALUE = 0.30
MP3_VALUE = 0.40
MP3_GAIN = 0.85


def _mix_slice_expected(value: float = BODY_VALUE) -> float:
    """Что даёт AudioOut._mix_slice для одной дорожки с усилением 1.0 (без метронома)."""
    return float(np.tanh(np.float32(value) * 0.95) * 1.05)


class _Status:
    output_underflow = False


class _FakeStream:
    instances: list = []

    def __init__(self, **kw):
        self.kw = kw
        self.latency = 0.01
        self._active = False
        self.callback = kw.get("callback")
        _FakeStream.instances.append(self)

    @property
    def active(self) -> bool:
        return self._active

    def start(self) -> None:
        self._active = True

    def stop(self) -> None:
        self._active = False

    def close(self) -> None:
        self._active = False


def _tick(stream, frames: int = BLOCK):
    data = np.zeros((frames, 2), dtype=np.float32)
    stream.callback(data, frames, None, _Status())
    return data


class AudioOutSynthMuteTests(unittest.TestCase):
    """Реальный аудио-колбэк: когда именно синтезатор замолкает по mute-зоне."""

    def setUp(self):
        _FakeStream.instances = []
        p_stream = mock.patch.object(ao.sd, "OutputStream", _FakeStream)
        p_dev = mock.patch.object(ao, "resolve_output_device", return_value=(0, SR))
        p_stream.start()
        p_dev.start()
        self.addCleanup(p_stream.stop)
        self.addCleanup(p_dev.stop)

    def _make_out(self, mixer: Mp3Mixer):
        out = ao.AudioOut("fake-device", blocksize=BLOCK)
        out.set_mp3_mixer(mixer)
        body = np.full((4 * BLOCK, 2), BODY_VALUE, dtype=np.float32)
        out.set_prepared_audio(
            np.zeros((0, 2), dtype=np.float32),
            [body],
            [1.0],
            False,
            0,
            4 * BLOCK,
            1.0,
        )
        return out

    def _start(self, out: ao.AudioOut):
        out.start()
        return _FakeStream.instances[-1]

    # --- mp3_balance=100, MP3 не привязан ---

    def test_balance_100_without_mp3_synth_is_audible(self):
        """Главный регресс задачи 16: без MP3 mute-зона НЕ глушит синтезатор."""
        mixer = Mp3Mixer(MixerState(synth_gain=0.425, mp3_gain=0.85))
        mixer.set_synth_muted(True)          # как панель при mp3_balance=100
        out = self._make_out(mixer)
        out.set_mp3_state(None)              # MP3 не привязан
        stream = self._start(out)
        block = _tick(stream)
        out.stop()
        self.assertGreater(
            float(np.abs(block).max()),
            0.2,
            "без привязанного MP3 синтезатор обязан звучать (не fill(0.0))",
        )
        self.assertAlmostEqual(
            float(block[0, 0]), _mix_slice_expected(), delta=1e-3,
            msg="уровень — как у обычного _mix_slice",
        )

    def test_balance_100_without_mp3_ignores_synth_mute_flag(self):
        """Тот же случай, но снимок MP3 снят явным set_mp3_state(None) после старта."""
        mixer = Mp3Mixer()
        mixer.set_synth_muted(True)
        out = self._make_out(mixer)
        away = np.full((4 * BLOCK, 2), MP3_VALUE, dtype=np.float32)
        out.set_mp3_state((away, 1.0, 0))
        out.set_mp3_state(None)
        stream = self._start(out)
        block = _tick(stream)
        out.stop()
        self.assertGreater(float(np.abs(block).max()), 0.2)

    # --- mp3_balance=100, MP3 привязан ---

    def test_balance_100_with_mp3_mutes_synth_and_plays_mp3(self):
        mixer = Mp3Mixer()
        mixer.set_synth_muted(True)
        out = self._make_out(mixer)
        mp3_buf = np.full((8 * BLOCK, 2), MP3_VALUE, dtype=np.float32)
        out.set_mp3_state((mp3_buf, 1.0, 0))
        stream = self._start(out)
        block = _tick(stream)
        out.stop()
        peak = float(np.abs(block).max())
        self.assertAlmostEqual(
            peak, MP3_VALUE * MP3_GAIN, delta=2e-3,
            msg="при привязанном MP3 в блоке только MP3 (синт заглушён)",
        )
        self.assertLess(
            peak,
            _mix_slice_expected() + MP3_VALUE * MP3_GAIN - 0.15,
            "синтезатор не подмешан к MP3",
        )

    def test_same_setup_without_mute_is_louder(self):
        """Контроль: без mute тот же блок громче — значит выше синт реально глушится."""
        mixer = Mp3Mixer()
        mixer.set_synth_muted(False)
        out = self._make_out(mixer)
        mp3_buf = np.full((8 * BLOCK, 2), MP3_VALUE, dtype=np.float32)
        out.set_mp3_state((mp3_buf, 1.0, 0))
        stream = self._start(out)
        block = _tick(stream)
        out.stop()
        self.assertAlmostEqual(
            float(np.abs(block).max()),
            _mix_slice_expected() + MP3_VALUE * MP3_GAIN,
            delta=2e-3,
            msg="синт + MP3 вместе",
        )

    # --- mp3_balance=50 ---

    def test_balance_50_mutes_nothing(self):
        mixer = Mp3Mixer()
        mixer.set_balance(0.5)
        self.assertFalse(mixer.state.synth_muted)
        self.assertFalse(mixer.state.mp3_muted)
        out = self._make_out(mixer)
        out.set_mp3_state(None)
        stream = self._start(out)
        block = _tick(stream)
        out.stop()
        self.assertAlmostEqual(
            float(block[0, 0]), _mix_slice_expected(), delta=1e-3,
            msg="при середине слайдера синт звучит как раньше",
        )

    def test_balance_50_with_mp3_plays_both(self):
        mixer = Mp3Mixer()
        mixer.set_balance(0.5)
        out = self._make_out(mixer)
        mp3_buf = np.full((8 * BLOCK, 2), MP3_VALUE, dtype=np.float32)
        out.set_mp3_state((mp3_buf, 1.0, 0))
        stream = self._start(out)
        block = _tick(stream)
        out.stop()
        expected = _mix_slice_expected() + MP3_VALUE * MP3_GAIN
        self.assertAlmostEqual(float(np.abs(block).max()), expected, delta=2e-3)


class TransportMp3StateContractTests(unittest.TestCase):
    """Transport публикует None вместо снимка MP3, когда минусовка не привязана."""

    class _FakeAudio:
        def __init__(self, sr: int = SR):
            self.sample_rate = sr
            self.mp3_mixer = None
            self.mp3_state = "not-set"

        def set_mp3_mixer(self, mixer):
            self.mp3_mixer = mixer

        def set_mp3_state(self, state):
            self.mp3_state = state

    class _FakeHandle:
        def __init__(self, song):
            self._song = song

        def get_song(self):
            return self._song

    @staticmethod
    def _song():
        measure = Measure(
            index=0, time_sig=(4, 4), start_sample=0, duration_sample=SR, tempo_bpm=120.0
        )
        track = Track(
            index=0, name="Guitar", instrument_role="guitar", program=25,
            channel_hint=0, measures=[measure],
        )
        return Song(is_expanded=True, tracks=[track], sample_rate=SR)

    def test_transport_publishes_none_state_without_mp3(self):
        audio = self._FakeAudio()
        tr = Transport(self._FakeHandle(self._song()), audio, None, source_sha256="src")
        tr._publish_mp3_state()
        self.assertIsNone(
            audio.mp3_state,
            "без привязанного MP3 снимок снят (None) — по нему колбэк и решает",
        )


class MuteZoneSemanticsTests(unittest.TestCase):
    """Сама mute-зона не менялась: край слайдера по-прежнему даёт флаг."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _panel(self, value: int) -> Mp3ControlsWidget:
        panel = Mp3ControlsWidget()
        panel.set_balance_value(int(value))
        return panel

    def test_zone_constants_unchanged(self):
        self.assertEqual(MUTE_ZONE_LOW, 8)
        self.assertEqual(MUTE_ZONE_HIGH, 92)

    def test_mute_state_at_edges_and_middle(self):
        self.assertEqual(self._panel(100).mute_state(), (False, True), "край «Ориг» → синт молчит")
        self.assertEqual(self._panel(50).mute_state(), (False, False), "середина → оба звучат")
        self.assertEqual(self._panel(0).mute_state(), (True, False), "край «Синт» → MP3 молчит")

    def test_balance_gains_at_edges(self):
        _synth_gain, mp3_gain = self._panel(100).balance()
        self.assertAlmostEqual(mp3_gain, 0.85, delta=1e-6)
        synth_gain50, mp3_gain50 = self._panel(50).balance()
        self.assertAlmostEqual(synth_gain50, mp3_gain50, delta=1e-6)


if __name__ == "__main__":
    unittest.main()
