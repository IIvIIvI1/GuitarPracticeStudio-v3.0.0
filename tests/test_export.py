"""v3.0.1: экспорт в WAV — core/export.py, Transport.get_export_buffer, UI-поток.

Проверяется без реального дисплея (offscreen):
  • export_to_wav пишет корректный WAV PCM16 48 кГц stereo; mono → stereo; clamp;
    отмена через is_cancelled → файл не создан, «.part» удалён;
  • Transport.get_export_buffer: song / loop / auto (с петлёй и без), ошибки no_loop,
    build_in_progress;
  • UI: _on_export_audio выбирает «Петля A-B» при активной петле и «Вся песня» без неё,
    _export_audio_now передаёт export_to_wav правильный путь, ошибка «нет буфера» →
    warning без падения.
"""

import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np
import soundfile as sf
from PySide6.QtWidgets import QApplication, QDialog

import core.audio_out as ao
from core.export import export_to_wav
from core.models import LoopRegion, Measure, Song, Track
from core.transport import Transport

_app = QApplication.instance() or QApplication([])

BLOCK = 256


class _FakeStream:
    def __init__(self, **kw):
        self.kw = kw
        self.latency = 0.01
        self._active = False

    @property
    def active(self):
        return self._active

    def start(self):
        self._active = True

    def stop(self):
        self._active = False

    def close(self):
        self._active = False


def _tone(samples: int, value: float = 0.4) -> np.ndarray:
    return np.full((samples, 2), value, dtype=np.float32)


def _make_song(total: int = 48000 * 4) -> Song:
    measure = Measure(
        index=0, time_sig=(4, 4), start_sample=0, duration_sample=total, tempo_bpm=120.0
    )
    track = Track(
        index=0, name="Guitar", instrument_role="guitar", program=25, channel_hint=0,
        volume=1.0, is_muted=False, measures=[measure],
    )
    return Song(title="exp", artist="test", sample_rate=48000, tracks=[track], is_expanded=True)


class _FakeHandle:
    def __init__(self, song: Song) -> None:
        self._song = song

    def get_song(self) -> Song:
        return self._song


class ExportWavFileTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="gps_exp_")

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def test_writes_pcm16_stereo_48k(self):
        path = os.path.join(self.td, "out.wav")
        data = (np.sin(np.arange(4800) / 20.0) * 0.5).astype(np.float32)
        stereo = np.stack([data, data], axis=1)
        self.assertTrue(export_to_wav(path, stereo, 48000, "PCM_16"))
        info = sf.info(path)
        self.assertEqual(info.samplerate, 48000)
        self.assertEqual(info.channels, 2)
        self.assertEqual(info.subtype, "PCM_16")
        self.assertEqual(info.frames, 4800)
        back, sr = sf.read(path, dtype="float32")
        self.assertEqual(back.shape, (4800, 2))
        self.assertEqual(sr, 48000)
        self.assertLess(float(np.max(np.abs(back - stereo))), 0.01, "данные совпадают")

    def test_mono_is_duplicated_and_clamped(self):
        path = os.path.join(self.td, "mono.wav")
        mono = np.array([2.0, -2.0, 0.25, 0.0], dtype=np.float32)
        self.assertTrue(export_to_wav(path, mono, 48000, "PCM_16"))
        back, _sr = sf.read(path, dtype="float32")
        self.assertEqual(back.shape, (4, 2), "mono → стерео")
        self.assertLessEqual(float(np.max(np.abs(back))), 1.0 + 1e-6, "значения зажаты в [-1, 1]")

    def test_cancel_removes_partial_file(self):
        path = os.path.join(self.td, "cancel.wav")
        # 8 с = 384000 кадров > EXPORT_CHUNK_FRAMES (262144) → отмена между чанками
        stereo = np.zeros((48000 * 8, 2), dtype=np.float32)
        calls = {"n": 0}

        def _cancelled() -> bool:
            calls["n"] += 1
            return calls["n"] > 1

        self.assertFalse(export_to_wav(path, stereo, 48000, "PCM_16", is_cancelled=_cancelled))
        self.assertFalse(os.path.isfile(path), "отменённый экспорт не создаёт файл")
        self.assertFalse(os.path.isfile(path + ".part"), "временный .part удалён")


class TransportExportBufferTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="gps_exp_tr_")
        p1 = mock.patch.object(ao.sd, "OutputStream", _FakeStream)
        p2 = mock.patch.object(ao, "resolve_output_device", return_value=(0, 48000))
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        self.song = _make_song()
        self.total = self.song.total_samples()
        self.tr = Transport(_FakeHandle(self.song), ao.AudioOut("fake-device", blocksize=BLOCK), synth=None)
        self.tr.metro_mode = "off"
        self.tr._track_buffers_1x = [_tone(self.total, 0.4)]
        self.tr._track_volumes = [1.0]
        self.tr._track_muted = [False]
        self.tr._solo_idx = None
        self.tr._tracks_ready = True

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def test_song_mode_returns_full_song(self):
        self.tr.loop = LoopRegion(0, self.total, 1.0, 0.05, 0)
        buf, meta = self.tr.get_export_buffer("song")
        self.assertIsNotNone(buf)
        self.assertEqual(buf.shape, (self.total, 2))
        self.assertEqual(meta["mode"], "song")
        self.assertAlmostEqual(meta["duration_sec"], self.total / 48000.0, places=2)
        self.assertFalse(meta["error"])
        self.assertGreater(float(np.mean(buf)), 0.30, "в миксе есть сигнал дорожки")

    def test_loop_mode_without_loop_is_error(self):
        self.tr.loop = None
        buf, meta = self.tr.get_export_buffer("loop")
        self.assertIsNone(buf)
        self.assertEqual(meta["error"], "no_loop")

    def test_auto_without_loop_is_song(self):
        self.tr.loop = None
        buf, meta = self.tr.get_export_buffer("auto")
        self.assertIsNotNone(buf)
        self.assertEqual(meta["mode"], "song")

    def test_auto_with_loop_is_loop(self):
        loop_len = 48000  # 1 секунда
        self.tr.loop = LoopRegion(48000, 48000 + loop_len, 1.0, 0.05, 0)
        self.assertTrue(self.tr.export_loop_available())
        buf, meta = self.tr.get_export_buffer("auto")
        self.assertIsNotNone(buf)
        self.assertEqual(meta["mode"], "loop")
        self.assertEqual(meta["start_sample"], 48000)
        self.assertEqual(meta["end_sample"], 48000 + loop_len)
        self.assertEqual(buf.shape[0], loop_len, "длина = длине петли, а не всей песни")
        self.assertAlmostEqual(meta["duration_sec"], loop_len / 48000.0, places=2)

    def test_not_ready_is_error(self):
        self.tr._tracks_ready = False
        buf, meta = self.tr.get_export_buffer("song")
        self.assertIsNone(buf)
        self.assertEqual(meta["error"], "build_in_progress")


class ExportUiTests(unittest.TestCase):
    """UI-поток экспорта на настоящем MainWindow (offscreen, диалоги подменены)."""

    @classmethod
    def setUpClass(cls):
        import ui.main_window as mw
        from storage.app_storage import AppStorage
        from ui.main_window import MainWindow

        cls.mw = mw
        cls.td = tempfile.mkdtemp(prefix="gps_exp_ui_")
        cls.win = MainWindow(storage=AppStorage(cls.td))
        cls.win.lang = "ru"
        cls.win.show()
        cls._settle()
        dlg = getattr(cls.win, "_onboarding_dialog", None)
        if dlg is not None:
            dlg.reject()
            cls._settle()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.win._stop_playback()
        except Exception:
            pass
        cls.win.close()
        _app.processEvents()
        shutil.rmtree(cls.td, ignore_errors=True)

    @classmethod
    def _settle(cls):
        for _ in range(3):
            _app.processEvents()
            time.sleep(0.03)

    def _run_with_stub_dialog(self, loop_active: bool):
        """Вызывает _on_export_audio с подменённым диалогом; → (kwargs диалога, (mode, path))."""
        win = self.win
        tr = win.transport
        total = int(win.song_handle.get_song().total_samples())
        old_loop = tr.loop
        tr.loop = LoopRegion(0, max(1000, total // 4), 1.0, 0.05, 0) if loop_active else None
        seen = {}
        td = self.td

        class _StubDialog:
            def __init__(self, **kwargs):
                seen["kwargs"] = dict(kwargs)
                self._loop_ok = bool(kwargs.get("loop_available"))

            def exec(self):
                return int(QDialog.Accepted)

            def selected_mode(self):
                return "loop" if self._loop_ok else "song"

            def selected_path(self):
                return os.path.join(td, "stub_export.wav")

        calls = []
        old_dialog = self.mw.ExportAudioDialog
        old_start = win._start_export_audio
        self.mw.ExportAudioDialog = _StubDialog
        win._start_export_audio = lambda mode, path: calls.append((mode, path))
        try:
            win._on_export_audio()
        finally:
            self.mw.ExportAudioDialog = old_dialog
            win._start_export_audio = old_start
            tr.loop = old_loop
        return seen.get("kwargs", {}), (calls[0] if calls else None)

    def test_loop_active_defaults_to_loop(self):
        kwargs, started = self._run_with_stub_dialog(True)
        self.assertTrue(kwargs.get("loop_available"), "петля активна → радио «Петля A-B» доступно")
        self.assertEqual(started[0], "loop", "по умолчанию экспортируется петля")
        self.assertTrue(str(started[1]).endswith(".wav"))

    def test_no_loop_defaults_to_song(self):
        kwargs, started = self._run_with_stub_dialog(False)
        self.assertFalse(kwargs.get("loop_available"), "петли нет → диалог сразу «Вся песня»")
        self.assertEqual(started[0], "song")

    def test_export_now_passes_path_to_export_to_wav(self):
        win = self.win
        seen = {}
        old_export = self.mw.export_to_wav
        old_get = win.transport.get_export_buffer
        self.mw.export_to_wav = lambda path, buf, sr=48000, subtype="PCM_16", **kw: (
            seen.update({"path": path, "sr": sr, "subtype": subtype, "frames": int(buf.shape[0])})
            or True
        )
        win.transport.get_export_buffer = lambda mode="auto": (
            np.zeros((123, 2), dtype=np.float32), {"mode": mode, "duration_sec": 0.01}
        )
        try:
            ok, meta, err = win._export_audio_now("song", os.path.join(self.td, "x.wav"))
        finally:
            self.mw.export_to_wav = old_export
            win.transport.get_export_buffer = old_get
        self.assertTrue(ok)
        self.assertEqual(err, "")
        self.assertTrue(seen["path"].endswith("x.wav"), "export_to_wav получил выбранный путь")
        self.assertEqual(seen["sr"], 48000)
        self.assertEqual(seen["subtype"], "PCM_16")

    def test_no_buffer_reports_error_without_crash(self):
        win = self.win
        seen = []
        old_warn = self.mw.QMessageBox.warning
        old_info = self.mw.QMessageBox.information
        self.mw.QMessageBox.warning = staticmethod(lambda *a, **k: seen.append(("warn", a[2])))
        self.mw.QMessageBox.information = staticmethod(lambda *a, **k: seen.append(("info", a[2])))
        try:
            win._finish_export_audio("x.wav", {"ok": False, "error": "no_buffers", "meta": {}})
            win._finish_export_audio("x.wav", {"ok": False, "error": "cancelled", "meta": {}})
            win._finish_export_audio("x.wav", {"ok": True, "meta": {"duration_sec": 12.3}})
        finally:
            self.mw.QMessageBox.warning = old_warn
            self.mw.QMessageBox.information = old_info
        self.assertEqual(seen[0][0], "warn", "нет буфера → предупреждение")
        self.assertIn("экспорт", seen[0][1].lower())
        self.assertEqual(seen[1][0], "info", "отмена → сообщение об отмене")
        self.assertEqual(seen[2][0], "info", "успех → сообщение о сохранении")

    def test_info_text_has_speed_pitch_duration(self):
        text = self.win._export_info_text("song")
        self.assertIn("Скорость", text)
        self.assertIn("Транспонирование", text)
        self.assertIn("Длительность", text)


if __name__ == "__main__":
    unittest.main()


