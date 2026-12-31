"""Регрессия конфликта SF2/MP3: MP3 должен возвращаться после смены SF2-банка.

Причина бага: смена банка вызывает clear_cache() → prepare_tracks_async() →
release_buffers(), который обнуляет буфер MP3 (`_mp3_buf`), но оставляет
привязку (`_mp3_binding`). `restore_mp3_binding()` выходил с False при
`_mp3_binding is not None`, поэтому MP3 больше не восстанавливался.

Проверяется без звуковой карты (фейковый AudioOut, реальный Mp3Loader и
реальный SynthEngine в режиме встроенного Karplus-синтеза — быстро):
  A) attach → clear_cache → после воркера MP3 снова играет (снимок в AudioOut);
  B) attach → release_buffers → restore_mp3_binding() → True и MP3 играет;
  C) attach → detach → clear_cache → attach → MP3 играет;
  D) повторная смена банка (два clear_cache подряд) — MP3 возвращается каждый раз;
  E) демо без source_sha256 (привязка не в TabMp3Store) — восстанавливается по
     собственной `_mp3_binding`;
  F) no-op: буфер уже есть / после detach / генерации _mp3_gen растут как у attach.
"""

import os
import sys
import tempfile
import time
import unittest

import numpy as np
import soundfile as sf

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.models import Measure, Song, Track
from core.synth_engine import SynthEngine
from core.transport import Transport

SR = 48000
SOURCE_SHA = "src-sha-sf2"


class _FakeHandle:
    def __init__(self, song):
        self._song = song

    def get_song(self):
        return self._song


class _FakeAudio:
    """Минимальный двойник AudioOut: пишет публикации MP3-снимка."""

    def __init__(self, sr=SR):
        self.sample_rate = sr
        self.mp3_mixer = None
        self.mp3_state = None
        self.is_running = False
        self.streaming_mode = False

    def set_mp3_mixer(self, mixer):
        self.mp3_mixer = mixer

    def set_mp3_state(self, state):
        self.mp3_state = state

    def set_prepared_audio(self, **kwargs):
        pass

    def set_streaming_mode(self, value):
        self.streaming_mode = bool(value)

    def get_smooth_playback_state(self):
        return (False, 0, 0)

    def seek_in_buffer(self, sample):
        pass

    def start(self):
        self.is_running = True

    def stop(self):
        self.is_running = False


def _song(total=SR * 4):
    measure = Measure(
        index=0, time_sig=(4, 4), start_sample=0, duration_sample=total, tempo_bpm=120.0
    )
    track = Track(
        index=0,
        name="Guitar",
        instrument_role="guitar",
        program=25,
        channel_hint=0,
        measures=[measure],
    )
    return Song(is_expanded=True, tracks=[track], sample_rate=SR)


def _write_wav(path, seconds=0.25, sr=SR, channels=2, value=0.5):
    n = int(sr * seconds)
    data = np.full((n, channels), value, dtype=np.float32)
    sf.write(str(path), data, int(sr), subtype="FLOAT")
    return path


def _wait_for(predicate, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


class Sf2Mp3ConflictBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.song = _song()
        self.wav = _write_wav(os.path.join(self.tmp, "minus.wav"))
        self.audio = _FakeAudio()
        self._transports = []

    def tearDown(self):
        for tr in self._transports:
            try:
                tr.shutdown()
            except Exception:
                pass
        self._tmp.cleanup()

    def _make_transport(self, source_sha=SOURCE_SHA):
        tr = Transport(
            _FakeHandle(self.song),
            self.audio,
            SynthEngine(),  # встроенный Karplus: рендер быстрый, без .sf2
            song_ref="song.gp5",
            storage_dir=self.tmp,
            source_sha256=source_sha,
        )
        self._transports.append(tr)
        return tr

    def _prepare(self, tr):
        tr.prepare_tracks_async()
        self.assertTrue(_wait_for(lambda: tr._tracks_ready), "треки не собрались")

    def _attach(self, tr, offset=0):
        self.assertTrue(tr.attach_mp3(self.wav, offset))
        self.assertTrue(_wait_for(lambda: tr.mp3_available), "MP3 не загрузился")

    def _simulate_bank_change(self, tr):
        """Ровно то, что делает MainWindow._on_open_settings при смене SF2-банка."""
        tr.stop()
        tr.synth.set_user_bank(None)
        tr.clear_cache()


class Sf2Mp3ConflictTests(Sf2Mp3ConflictBase):
    def test_a_attach_survives_clear_cache(self):
        """A: attach → clear_cache (смена банка) → MP3 снова играет."""
        tr = self._make_transport()
        self._prepare(tr)
        self._attach(tr)
        self.assertIsNotNone(self.audio.mp3_state)

        self._simulate_bank_change(tr)
        self.assertTrue(
            _wait_for(lambda: tr.mp3_available), "MP3 не восстановился после clear_cache"
        )
        self.assertIsNotNone(tr._mp3_buf)
        self.assertIsNotNone(self.audio.mp3_state, "снимок MP3 не опубликован в AudioOut")
        buf, slope, intercept = self.audio.mp3_state
        self.assertGreater(int(buf.shape[0]), 0)
        self.assertFalse(self.audio.mp3_mixer.state.mp3_muted)

    def test_b_restore_returns_true_after_release_buffers(self):
        """B: attach → release_buffers → restore_mp3_binding() → True."""
        tr = self._make_transport()
        self._attach(tr)
        tr.release_buffers()
        self.assertIsNone(tr._mp3_buf)
        self.assertIsNone(self.audio.mp3_state)
        self.assertTrue(tr.restore_mp3_binding(), "привязка должна восстановиться")
        self.assertTrue(_wait_for(lambda: tr.mp3_available))
        self.assertIsNotNone(self.audio.mp3_state)

    def test_b2_restore_keeps_offset(self):
        """B2: восстановление сохраняет mp3_offset_ms из привязки."""
        tr = self._make_transport()
        self._attach(tr, offset=-150)
        tr.release_buffers()
        self.assertTrue(tr.restore_mp3_binding())
        self.assertEqual(tr.mp3_offset_ms, -150)
        self.assertTrue(_wait_for(lambda: tr.mp3_available))
        _buf, _slope, intercept = self.audio.mp3_state
        self.assertEqual(intercept, int(round(-150 * SR / 1000.0)))

    def test_c_detach_clear_cache_attach(self):
        """C: attach → detach → clear_cache → attach → MP3 играет."""
        tr = self._make_transport()
        self._prepare(tr)
        self._attach(tr)
        tr.detach_mp3()
        self.assertIsNone(tr._mp3_buf)
        self._simulate_bank_change(tr)
        self.assertTrue(_wait_for(lambda: tr._tracks_ready))
        self.assertIsNone(tr._mp3_buf, "после detach восстанавливать нечего")
        self._attach(tr)
        self.assertIsNotNone(self.audio.mp3_state)

    def test_d_two_bank_changes_in_a_row(self):
        """D: два clear_cache подряд — MP3 возвращается каждый раз."""
        tr = self._make_transport()
        self._prepare(tr)
        self._attach(tr)
        for _ in range(2):
            self._simulate_bank_change(tr)
            self.assertTrue(
                _wait_for(lambda: tr.mp3_available), "MP3 потерян на повторной смене банка"
            )
            self.assertIsNotNone(self.audio.mp3_state)

    def test_e_demo_without_source_sha_restores_own_binding(self):
        """E: демо без source_sha256 — привязка не в store, но восстанавливается."""
        tr = self._make_transport(source_sha="")
        self._attach(tr)
        tr.release_buffers()
        self.assertIsNone(tr._mp3_buf)
        self.assertTrue(
            tr.restore_mp3_binding(),
            "должна сработать ветка «загрузить по собственной _mp3_binding»",
        )
        self.assertTrue(_wait_for(lambda: tr.mp3_available))
        self.assertIsNotNone(self.audio.mp3_state)

    def test_f_noop_when_buffer_present(self):
        """F: буфер уже есть — повторное восстановление ничего не делает."""
        tr = self._make_transport()
        self._attach(tr)
        gen_before = tr._mp3_gen
        self.assertFalse(tr.restore_mp3_binding())
        self.assertEqual(tr._mp3_gen, gen_before)

    def test_f2_noop_after_detach(self):
        """F2: после detach привязки нет ни в памяти, ни в store."""
        tr = self._make_transport()
        self._attach(tr)
        tr.detach_mp3()
        self.assertFalse(tr.restore_mp3_binding())
        self.assertIsNone(tr._mp3_buf)

    def test_f3_generation_grows_on_restore(self):
        """F3: _mp3_gen растёт как при attach, _mp3_pending_gen синхронен."""
        tr = self._make_transport()
        self._attach(tr)
        gen_after_attach = tr._mp3_gen
        tr.release_buffers()
        gen_after_release = tr._mp3_gen
        self.assertGreater(gen_after_release, gen_after_attach)
        self.assertTrue(tr.restore_mp3_binding())
        self.assertGreater(tr._mp3_gen, gen_after_release)
        self.assertEqual(tr._mp3_pending_gen, tr._mp3_gen)
        self.assertTrue(_wait_for(lambda: tr.mp3_available))


if __name__ == "__main__":
    unittest.main()
