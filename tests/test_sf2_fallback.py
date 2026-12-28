"""C3.5: сбой загрузки банка .sf2 -> тихий откат на встроенный Karplus-синтезатор.

Проверяется: рендер не падает при битом банке (звук остаётся), SynthEngine
запоминает текст ошибки и зовёт on_bank_error, Transport превращает это в
Qt-сигнал bank_error, MainWindow показывает подсказку, ключ sf2_load_failed
есть в ru и en.
"""

import inspect
import os
import shutil
import sys
import tempfile
import unittest

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.models import Beat, Measure, Note, Song, Track
from core.synth_engine import SynthEngine, _render_tsf_region
from core.transport import Transport
from ui.i18n import STRINGS

SR = 48000
TOTAL = SR // 2  # 0.5 c


def _broken_bank(path: str) -> str:
    """Заголовок RIFF…sfbk + мусор: проходит _has_valid_sf2, но sfload падает."""
    data = bytearray(60_000)
    data[0:4] = b"RIFF"
    data[8:12] = b"sfbk"
    for i in range(12, len(data)):
        data[i] = 7
    with open(path, "wb") as f:
        f.write(bytes(data))
    return path


def _song(total: int = TOTAL) -> Song:
    beat_len = total // 2
    beats = []
    for b in range(2):
        start = b * beat_len
        note = Note(string=1, fret=3 + b, start_sample=start, duration_sample=beat_len, velocity=90)
        beats.append(Beat(start_sample=start, duration_sample=beat_len, notes=[note]))
    measure = Measure(
        index=0, time_sig=(4, 4), start_sample=0, duration_sample=total, tempo_bpm=120.0, beats=beats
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


def _peak(buf: np.ndarray) -> float:
    return float(np.abs(buf).max()) if buf.size else 0.0


class Sf2FallbackEngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gps_sf2fb_")
        self.bank = _broken_bank(os.path.join(self.tmp, "broken.sf2"))
        self.song = _song()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_broken_bank_passes_header_check(self):
        engine = SynthEngine(user_bank_path=self.bank)
        self.assertTrue(engine._has_valid_sf2(), "битый банк проходит проверку заголовка")

    def test_render_all_tracks_1x_falls_back_to_builtin(self):
        engine = SynthEngine(user_bank_path=self.bank)
        out = engine.render_all_tracks_1x(self.song)
        self.assertIn(0, out)
        self.assertGreater(_peak(out[0]), 1e-4, "встроенный синтезатор всё равно даёт звук")
        self.assertNotEqual(engine.bank_error, "", "текст ошибки банка сохранён")

    def test_bank_error_callback_receives_message(self):
        seen = []
        engine = SynthEngine(user_bank_path=self.bank)
        engine.on_bank_error = seen.append
        engine.render_all_tracks_1x(self.song)
        self.assertTrue(seen, "on_bank_error вызван")
        self.assertIn("SoundFont", seen[0])

    def test_render_loop_region_falls_back(self):
        engine = SynthEngine(user_bank_path=self.bank)
        buf = engine.render_loop_region(self.song, 0, TOTAL, 1.0, master_gain=0.85)
        self.assertEqual(buf.shape[0], TOTAL)
        self.assertGreater(_peak(buf), 1e-4)
        self.assertNotEqual(engine.bank_error, "")

    def test_render_split_layers_falls_back(self):
        engine = SynthEngine(user_bank_path=self.bank)
        target, backing = engine.render_split_layers(self.song, 0, TOTAL, 0, 1.0, 0.85)
        self.assertEqual(target.shape, backing.shape)
        self.assertGreater(_peak(target), 1e-4)
        self.assertNotEqual(engine.bank_error, "")

    def test_render_tsf_region_reports_error_and_falls_back(self):
        seen = []
        buf = _render_tsf_region(self.song, self.bank, 0, TOTAL, 1.0, on_error=seen.append)
        self.assertTrue(seen, "on_error вызван из _render_tsf_region")
        self.assertGreater(_peak(buf), 1e-4, "вернулся звук встроенного синтезатора")

    def test_set_user_bank_resets_error(self):
        engine = SynthEngine(user_bank_path=self.bank)
        engine.render_all_tracks_1x(self.song)
        self.assertNotEqual(engine.bank_error, "")
        engine.set_user_bank(None)
        self.assertEqual(engine.bank_error, "")

    def test_valid_bank_keeps_error_empty(self):
        small_bank = os.path.join(ROOT, "dist", "storage", "user_bank.sf2")
        if not os.path.isfile(small_bank):
            self.skipTest("нет dist/storage/user_bank.sf2")
        seen = []
        engine = SynthEngine(user_bank_path=small_bank)
        engine.on_bank_error = seen.append
        out = engine.render_all_tracks_1x(self.song)
        self.assertEqual(engine.bank_error, "")
        self.assertEqual(seen, [], "рабочий банк не должен вызывать on_bank_error")
        self.assertGreater(_peak(out[0]), 1e-4)


class _FakeHandle:
    def __init__(self, song):
        self._song = song

    def get_song(self):
        return self._song


class _FakeAudio:
    def __init__(self, sr=SR):
        self.sample_rate = sr
        self.mp3_mixer = None
        self.mp3_state = None
        self.play_state = (False, 0, 0)
        self.is_running = False

    def set_mp3_mixer(self, mixer):
        self.mp3_mixer = mixer

    def set_mp3_state(self, state):
        self.mp3_state = state

    def set_prepared_audio(self, **kwargs):
        pass

    def get_smooth_playback_state(self):
        return self.play_state

    def seek_in_buffer(self, sample):
        pass

    def start(self):
        self.is_running = True

    def stop(self):
        self.is_running = False


class TransportBankErrorTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gps_sf2fb_tr_")
        self.engine = SynthEngine(user_bank_path=_broken_bank(os.path.join(self.tmp, "b.sf2")))
        self.tr = Transport(
            _FakeHandle(_song()),
            _FakeAudio(),
            synth=self.engine,
            song_ref="song.gp5",
            storage_dir=self.tmp,
            source_sha256="sha-c35",
        )

    def tearDown(self):
        try:
            self.tr.shutdown()
        except Exception:
            pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_transport_wires_engine_callback(self):
        cb = self.engine.on_bank_error
        self.assertIsNotNone(cb, "Transport подставляет колбэк в SynthEngine")
        self.assertIs(cb.__self__, self.tr)
        self.assertEqual(cb.__func__, Transport._on_engine_bank_error)

    def test_engine_error_emits_transport_signal(self):
        got = []
        self.tr.bank_error.connect(got.append)
        self.engine._note_bank_error(RuntimeError("Could not load SoundFont file: X"))
        self.assertEqual(len(got), 1)
        self.assertIn("Could not load SoundFont file", got[0])


class BankErrorUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication, QFrame, QLabel

        cls._app = QApplication.instance() or QApplication([])
        cls.QFrame = QFrame
        cls.QLabel = QLabel

    def _host(self, lang="ru"):
        from ui.main_window import MainWindow

        host_cls = type(
            "_BankHost",
            (),
            {
                "_clean_btn_text": staticmethod(MainWindow._clean_btn_text),
                "_safe_tr": MainWindow._safe_tr,
                "_on_bank_error_ui": MainWindow._on_bank_error_ui,
            },
        )
        host = host_cls()
        host.lang = lang
        host.warn_banner = self.QFrame()
        host.warn_banner.setVisible(False)
        host.warn_lbl = self.QLabel("")
        return host

    def test_handler_shows_banner_with_hint(self):
        host = self._host("ru")
        host._on_bank_error_ui("Could not load SoundFont file: E:\\x.sf2")
        self.assertTrue(host.warn_banner.isVisible())
        self.assertIn("встроенный синтезатор", host.warn_lbl.text())

    def test_handler_uses_english_text(self):
        host = self._host("en")
        host._on_bank_error_ui("boom")
        self.assertIn("built-in synth", host.warn_lbl.text())

    def test_wire_connects_bank_error(self):
        from ui.main_window import MainWindow

        src = inspect.getsource(MainWindow._wire_transport_mp3)
        self.assertIn("t.bank_error.connect(self._on_bank_error_ui)", src)

    def test_i18n_key_in_both_languages(self):
        self.assertIn("sf2_load_failed", STRINGS["ru"])
        self.assertIn("sf2_load_failed", STRINGS["en"])
        self.assertIn("встроенный синтезатор", STRINGS["ru"]["sf2_load_failed"])
        self.assertIn("built-in synth", STRINGS["en"]["sf2_load_failed"])


if __name__ == "__main__":
    unittest.main()

