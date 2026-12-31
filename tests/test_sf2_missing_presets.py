"""Правка P2: SF2-банк без пресетов — предупреждения «трек без звука» + баннер.

Проверяется без звуковой карты:
  * чистая функция analyze_render_warnings(): preset_not_found / silent_track /
    пустой список / трек без нот пропускается;
  * _buffer_rms(): тишина → 0.0, сигнал → > 0;
  * SynthEngine.render_all_tracks_streaming() с фейковым tinysoundfont:
    program_select бросает (пресет не найден) → preset_not_found; тихий буфер →
    silent_track; нормальный рендер → предупреждений нет; звук (буферы) не меняется;
  * Transport: колбэк движка → Qt-сигнал warnings_ready (пустой список не эмитится);
  * MainWindow._on_render_warnings_ui(): тексты баннера (один трек / несколько /
    silent) и показ существующего warn_banner.
"""

import os
import sys
import tempfile
import types
import unittest
from unittest import mock

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.models import Beat, Measure, Note, Song, Track
from core.synth_engine import (
    PRESET_NOT_FOUND,
    SILENT_TRACK,
    SynthEngine,
    _buffer_rms,
    analyze_render_warnings,
)
from core.transport import Transport


def _make_sf2(path: str, size: int = 60_000) -> str:
    head = bytearray(b"RIFF" + b"\x00\x00\x00\x00" + b"sfbk")
    head.extend(b"\x00" * max(0, int(size) - len(head)))
    with open(path, "wb") as f:
        f.write(bytes(head))
    return path


def _make_song(total=12000, roles=("guitar", "bass", "drums"), empty_roles=()):
    beat_len = total // 4
    tracks = []
    for i, role in enumerate(roles):
        beats = []
        if role not in empty_roles:
            for b in range(4):
                start = b * beat_len
                notes = [
                    Note(
                        string=1,
                        fret=3 + b,
                        start_sample=start,
                        duration_sample=beat_len,
                        velocity=90,
                    )
                ]
                beats.append(Beat(start_sample=start, duration_sample=beat_len, notes=notes))
        measure = Measure(
            index=0,
            time_sig=(4, 4),
            start_sample=0,
            duration_sample=total,
            tempo_bpm=120.0,
            beats=beats,
        )
        tracks.append(
            Track(
                index=i,
                name="Track %d" % i,
                instrument_role=role,
                program=25 + i,
                channel_hint=i,
                volume=1.0,
                measures=[measure],
            )
        )
    return Song(
        title="P2",
        artist="Test",
        sample_rate=48000,
        tracks=tracks,
        is_expanded=True,
    )


def _fake_tinysoundfont(select_raises=False, generate_zeros=False):
    class _FakeSynth:
        def __init__(self, samplerate=48000, **_kw):
            self.samplerate = samplerate

        def sfload(self, path, gain=0.0, max_voices=256):
            return 1

        def program_select(self, chan, sfid, bank, preset, is_drums=False):
            if select_raises:
                raise RuntimeError("bank/preset does not match any instrument")

        def control_change(self, *_a, **_k):
            pass

        def pitchbend_range(self, *_a, **_k):
            pass

        def pitchbend(self, *_a, **_k):
            pass

        def noteon(self, *_a, **_k):
            pass

        def noteoff(self, *_a, **_k):
            pass

        def generate(self, n):
            if generate_zeros:
                return np.zeros((n, 2), dtype=np.float32).tobytes()
            return np.full((n, 2), 0.25, dtype=np.float32).tobytes()

        def delsynth(self):
            pass

    return types.SimpleNamespace(Synth=_FakeSynth)


class AnalyzeWarningsTest(unittest.TestCase):
    """Чистая логика analyze_render_warnings()."""

    def test_preset_not_found_one_track(self):
        res = [{"ok": False, "prog": 25, "bank": 0, "sfid": 1, "notes": 4}]
        out = analyze_render_warnings(["Lead Guitar"], res, [0.0])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["track_name"], "Lead Guitar")
        self.assertEqual(out[0]["reason"], PRESET_NOT_FOUND)
        self.assertEqual(out[0]["prog"], 25)
        self.assertEqual(out[0]["bank"], 0)

    def test_silent_track(self):
        res = [{"ok": True, "prog": 25, "bank": 0, "sfid": 1, "notes": 4}]
        out = analyze_render_warnings(["Bass"], res, [0.0])
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["reason"], SILENT_TRACK)
        self.assertEqual(out[0]["track_name"], "Bass")

    def test_all_ok_empty(self):
        res = [True, True]
        out = analyze_render_warnings(["A", "B"], res, [0.2, 0.3])
        self.assertEqual(out, [])

    def test_bool_results(self):
        out = analyze_render_warnings(["A"], [False], [0.1])
        self.assertEqual(out[0]["reason"], PRESET_NOT_FOUND)
        self.assertIsNone(out[0]["prog"])

    def test_track_without_notes_skipped(self):
        res = [{"ok": False, "prog": 25, "bank": 0, "sfid": 1, "notes": 0}]
        self.assertEqual(analyze_render_warnings(["Empty"], res, [0.0]), [])

    def test_preset_not_found_wins_over_silence(self):
        res = [{"ok": False, "prog": 25, "bank": 0, "sfid": 1, "notes": 4}]
        out = analyze_render_warnings(["A"], res, [0.0])
        self.assertEqual([w["reason"] for w in out], [PRESET_NOT_FOUND])

    def test_buffer_rms(self):
        self.assertEqual(_buffer_rms(None), 0.0)
        self.assertEqual(_buffer_rms(np.zeros((100, 2), dtype=np.float32)), 0.0)
        self.assertAlmostEqual(_buffer_rms(np.ones((100, 2), dtype=np.float32)), 1.0, places=5)


class EngineWarningsTest(unittest.TestCase):
    """SynthEngine.render_all_tracks_streaming(): сбор предупреждений без правки звука."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.bank = _make_sf2(os.path.join(self.tmp, "bank.sf2"))

    def _render(self, song, select_raises=False, generate_zeros=False):
        engine = SynthEngine(user_bank_path=self.bank)
        got = []
        engine.on_render_warnings = lambda items: got.append(items)
        bufs = {}
        fake = _fake_tinysoundfont(select_raises=select_raises, generate_zeros=generate_zeros)
        with mock.patch.dict(sys.modules, {"tinysoundfont": fake}):
            engine.render_all_tracks_streaming(
                song, master_gain=1.0, on_track=lambda idx, buf: bufs.__setitem__(idx, buf.copy())
            )
        return engine, got, bufs

    def test_preset_not_found_warns_and_still_renders(self):
        song = _make_song(roles=("guitar", "bass"))
        engine, got, bufs = self._render(song, select_raises=True)
        self.assertEqual(sorted(bufs.keys()), [0, 1], "рендер не должен ломаться")
        self.assertEqual(len(engine.last_render_warnings), 2)
        self.assertTrue(all(w["reason"] == PRESET_NOT_FOUND for w in engine.last_render_warnings))
        self.assertEqual(
            [w["track_name"] for w in engine.last_render_warnings], ["Track 0", "Track 1"]
        )
        self.assertEqual(len(got), 1, "колбэк вызван один раз со списком")

    def test_silent_track_warns(self):
        song = _make_song(roles=("guitar",))
        engine, got, _bufs = self._render(song, generate_zeros=True)
        self.assertEqual([w["reason"] for w in engine.last_render_warnings], [SILENT_TRACK])
        self.assertEqual(len(got), 1)

    def test_normal_render_no_warnings(self):
        song = _make_song(roles=("guitar", "bass", "drums"))
        engine, got, bufs = self._render(song)
        self.assertEqual(engine.last_render_warnings, [])
        self.assertEqual(got, [], "пустой список не отдаётся колбэку")
        self.assertEqual(len(bufs), 3)

    def test_empty_track_not_warned(self):
        song = _make_song(roles=("guitar", "bass"), empty_roles=("bass",))
        engine, _got, _bufs = self._render(song, generate_zeros=True)
        names = [w["track_name"] for w in engine.last_render_warnings]
        self.assertEqual(names, ["Track 0"], "трек без нот — не ошибка")


class _FakeHandle:
    def get_song(self):
        return None


class _FakeAudio:
    sample_rate = 48000
    streaming_mode = False

    def set_mp3_mixer(self, mixer):
        pass

    def set_mp3_state(self, state):
        pass

    def set_prepared_audio(self, **kwargs):
        pass

    def set_streaming_mode(self, value):
        pass

    def get_smooth_playback_state(self):
        return (False, 0, 0)

    def start(self):
        pass

    def stop(self):
        pass


class TransportWarningsSignalTest(unittest.TestCase):
    """Transport: колбэк SynthEngine → сигнал warnings_ready(list)."""

    def _transport(self):
        return Transport(_FakeHandle(), _FakeAudio(), None, source_sha256="src")

    def test_signal_emitted_with_payload(self):
        tr = self._transport()
        got = []
        tr.warnings_ready.connect(lambda payload: got.append(payload))
        payload = [{"track_name": "Lead", "reason": "preset_not_found", "prog": 25}]
        tr._on_engine_render_warnings(payload)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0][0]["track_name"], "Lead")
        self.assertEqual(got[0][0]["reason"], "preset_not_found")

    def test_empty_list_not_emitted(self):
        tr = self._transport()
        got = []
        tr.warnings_ready.connect(lambda payload: got.append(payload))
        tr._on_engine_render_warnings([])
        tr._on_engine_render_warnings(None)
        self.assertEqual(got, [])

    def test_transport_wires_engine_callback(self):
        engine = SynthEngine()
        tr = Transport(_FakeHandle(), _FakeAudio(), engine, source_sha256="src")
        self.assertTrue(callable(getattr(engine, "on_render_warnings", None)))
        self.assertEqual(getattr(engine, "on_render_warnings"), tr._on_engine_render_warnings)


class BannerUiTest(unittest.TestCase):
    """MainWindow._on_render_warnings_ui(): тексты и показ warn_banner."""

    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def _win(self, lang="ru"):
        from PySide6.QtWidgets import QLabel, QWidget
        from ui.i18n import tr
        from ui.main_window import MainWindow

        class _Win(QWidget):
            _warn_banner_text = MainWindow._warn_banner_text
            _on_render_warnings_ui = MainWindow._on_render_warnings_ui
            _hide_warn_banner = MainWindow._hide_warn_banner
            WARN_AUTOHIDE_MS = MainWindow.WARN_AUTOHIDE_MS

            def __init__(self, lang_):
                super().__init__()
                self.lang = lang_
                self.warn_lbl = QLabel(self)
                self.warn_banner = QWidget(self)
                self.warn_banner.setVisible(False)

            def _safe_tr(self, key, ru_fb, en_fb):
                val = tr(self.lang, key)
                if not val or val == key or val.startswith(key):
                    return ru_fb if self.lang == "ru" else en_fb
                return val

        win = _Win(lang)
        self.addCleanup(
            lambda: getattr(win, "_warn_hide_timer", None) and win._warn_hide_timer.stop()
        )
        self.addCleanup(win.deleteLater)
        return win

    def test_one_preset_not_found(self):
        win = self._win()
        win._on_render_warnings_ui([{"track_name": "Lead Guitar", "reason": "preset_not_found"}])
        self.assertEqual(win.warn_lbl.text(), 'Трек "Lead Guitar": пресет не найден в банке')
        self.assertFalse(win.warn_banner.isHidden(), "баннер показан")

    def test_many_tracks(self):
        win = self._win()
        win._on_render_warnings_ui(
            [
                {"track_name": "Lead Guitar", "reason": "preset_not_found"},
                {"track_name": "Bass", "reason": "preset_not_found"},
            ]
        )
        self.assertEqual(win.warn_lbl.text(), "Треки без звука: Lead Guitar, Bass")
        self.assertFalse(win.warn_banner.isHidden())

    def test_single_silent_track(self):
        win = self._win()
        win._on_render_warnings_ui([{"track_name": "Bass", "reason": "silent_track"}])
        self.assertEqual(win.warn_lbl.text(), 'Трек "Bass" звучит тихо (нет пресета?)')
        self.assertFalse(win.warn_banner.isHidden())

    def test_empty_warnings_do_not_show_banner(self):
        win = self._win()
        win._on_render_warnings_ui([])
        self.assertTrue(win.warn_banner.isHidden(), "баннер не показывается на пустом списке")
        self.assertEqual(win.warn_lbl.text(), "")

    def test_english_texts(self):
        win = self._win(lang="en")
        win._on_render_warnings_ui([{"track_name": "Lead", "reason": "preset_not_found"}])
        self.assertEqual(win.warn_lbl.text(), 'Track "Lead": preset not found in bank')
        win._on_render_warnings_ui(
            [
                {"track_name": "Lead", "reason": "preset_not_found"},
                {"track_name": "Bass", "reason": "preset_not_found"},
            ]
        )
        self.assertEqual(win.warn_lbl.text(), "Tracks without sound: Lead, Bass")

    def test_autohide_timer_started(self):
        win = self._win()
        win._on_render_warnings_ui([{"track_name": "Lead", "reason": "preset_not_found"}])
        timer = getattr(win, "_warn_hide_timer", None)
        self.assertIsNotNone(timer, "таймер автоскрытия баннера создан")
        self.assertTrue(timer.isActive())
        self.assertEqual(timer.interval(), win.WARN_AUTOHIDE_MS)
        win._hide_warn_banner()
        self.assertTrue(win.warn_banner.isHidden())


if __name__ == "__main__":
    unittest.main()
