"""v3.0.1: запись входа AudioIn в WAV — AudioRecorder, tap в AudioIn, UI-кнопка.

Проверяется без реального микрофона (offscreen):
  • AudioRecorder: start/stop пишет WAV PCM16 48 кГц mono нужной длины; cancel()
    удаляет .part; start без входа → False; stop без записи → None; двойной start → False;
    сигналы recording_started/recording_stopped;
  • AudioIn.add_tap/remove_tap: рабочий поток _drain_ring отдаёт чанк 48 кГц приёмнику;
  • UI (MainWindow): кнопка «Записать» → старт (QFileDialog подменён), повторное нажатие →
    stop и сообщение; без AudioIn → warning; closeEvent при записи → cancel.
"""

import os
import shutil
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import numpy as np
import soundfile as sf
from PySide6.QtWidgets import QApplication

from core.audio_in import AudioIn
from core.audio_recorder import AudioRecorder

_app = QApplication.instance() or QApplication([])


class _FakeIn:
    """Заглушка AudioIn: приёмники + управление «запуском»."""

    def __init__(self, running: bool = True):
        self.taps = []
        self.is_running = bool(running)
        self.started = 0
        self.stopped = 0

    def add_tap(self, fn):
        if fn not in self.taps:
            self.taps.append(fn)

    def remove_tap(self, fn):
        if fn in self.taps:
            self.taps.remove(fn)

    def start(self, device_name=""):
        self.started += 1
        self.is_running = True
        return True

    def stop(self):
        self.stopped += 1
        self.is_running = False

    def feed(self, frames: int = 4800, freq: float = 440.0, sr: int = 48000) -> None:
        t = np.arange(frames, dtype=np.float32) / float(sr)
        chunk = (0.3 * np.sin(2.0 * np.pi * freq * t)).astype(np.float32)
        for fn in list(self.taps):
            fn(chunk)


class AudioRecorderTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="gps_rec_")

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def test_start_stop_writes_wav(self):
        ai = _FakeIn()
        rec = AudioRecorder(ai)
        events = []
        rec.recording_started.connect(lambda: events.append("started"))
        rec.recording_stopped.connect(lambda p: events.append(("stopped", p)))
        path = os.path.join(self.td, "take.wav")
        self.assertTrue(rec.start(path))
        self.assertTrue(rec.is_recording())
        self.assertEqual(rec.get_path(), path)
        for _ in range(10):          # 10 × 4800 = 48000 кадров = 1 с
            ai.feed(4800)
        saved = rec.stop()
        self.assertEqual(saved, path)
        self.assertFalse(rec.is_recording())
        self.assertEqual(events[0], "started")
        self.assertEqual(events[1], ("stopped", path))
        info = sf.info(path)
        self.assertEqual(info.samplerate, 48000)
        self.assertEqual(info.subtype, "PCM_16")
        self.assertEqual(info.channels, 1)
        self.assertEqual(info.frames, 48000, "1 с записи = 48000 кадров")
        self.assertAlmostEqual(rec.duration_seconds(), 1.0, places=2)
        self.assertFalse(os.path.isfile(path + ".part"), ".part переименован")

    def test_cancel_removes_partial(self):
        ai = _FakeIn()
        rec = AudioRecorder(ai)
        path = os.path.join(self.td, "cancelled.wav")
        self.assertTrue(rec.start(path))
        ai.feed(4800)
        rec.cancel()
        self.assertFalse(rec.is_recording())
        self.assertFalse(os.path.isfile(path), "отменённая запись не создаёт файл")
        self.assertFalse(os.path.isfile(path + ".part"), ".part удалён")
        self.assertEqual(ai.taps, [], "приёмник снят")

    def test_start_without_input(self):
        rec = AudioRecorder(None)
        self.assertFalse(rec.start(os.path.join(self.td, "x.wav")))
        self.assertFalse(rec.is_recording())
        self.assertEqual(rec.last_error(), "no_input")
        stopped = AudioRecorder(_FakeIn(running=False))
        self.assertFalse(stopped.start(os.path.join(self.td, "y.wav")), "вход не запущен → False")

    def test_stop_without_recording(self):
        rec = AudioRecorder(_FakeIn())
        self.assertIsNone(rec.stop(), "stop без записи → None, без исключений")

    def test_double_start_is_rejected(self):
        ai = _FakeIn()
        rec = AudioRecorder(ai)
        path = os.path.join(self.td, "dbl.wav")
        self.assertTrue(rec.start(path))
        self.assertFalse(rec.start(path), "повторный start → False")
        rec.cancel()


class AudioInTapTests(unittest.TestCase):
    def test_tap_gets_chunk_from_worker_drain(self):
        ai = AudioIn()
        got = []
        ai.add_tap(lambda chunk: got.append(np.array(chunk, copy=True)))
        n = 1000
        ai._ring[:n] = 0.1
        ai._ring_w = n % ai._ring.shape[0]
        ai._ring_frames = n
        ai._device_sr = 48000
        ai._drain_ring()
        self.assertTrue(got, "приёмник получил чанк")
        self.assertEqual(int(sum(c.size for c in got)), n)
        ai._taps.clear()
        got.clear()
        ai._ring[:n] = 0.1
        ai._ring_w = n % ai._ring.shape[0]
        ai._ring_frames = n
        ai._drain_ring()
        self.assertEqual(got, [], "без приёмников ничего не вызывается")


class RecordUiTests(unittest.TestCase):
    """UI-поток записи на настоящем MainWindow (offscreen, диалоги подменены)."""

    @classmethod
    def setUpClass(cls):
        import ui.main_window as mw
        from storage.app_storage import AppStorage
        from ui.main_window import MainWindow

        cls.mw = mw
        cls.td = tempfile.mkdtemp(prefix="gps_rec_ui_")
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
            cls.win._recorder.cancel()
        except Exception:
            pass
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

    def setUp(self):
        win = self.win
        self.fake_in = _FakeIn(running=True)
        self._old_audio_in = win.audio_in
        win.audio_in = self.fake_in
        win._recorder.set_audio_in(self.fake_in)
        win.feedback_enabled = False
        self.messages = []
        self._old_info = self.mw.QMessageBox.information
        self._old_warn = self.mw.QMessageBox.warning
        self.mw.QMessageBox.information = staticmethod(lambda *a, **k: self.messages.append(("info", a[2])))
        self.mw.QMessageBox.warning = staticmethod(lambda *a, **k: self.messages.append(("warn", a[2])))

    def tearDown(self):
        win = self.win
        try:
            win._recorder.cancel()
        except Exception:
            pass
        win.audio_in = self._old_audio_in
        win._recorder.set_audio_in(self._old_audio_in)
        win._set_record_button_visual(False)
        self.mw.QMessageBox.information = self._old_info
        self.mw.QMessageBox.warning = self._old_warn

    def test_record_button_start_and_stop(self):
        win = self.win
        path = os.path.join(self.td, "ui_take.wav")
        old_dialog = self.mw.QFileDialog.getSaveFileName
        self.mw.QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: (path, "WAV (*.wav)"))
        try:
            win._on_record_toggle()
            self.assertTrue(win._recorder.is_recording(), "первое нажатие — запись пошла")
            self.assertIn("Стоп", win.btn_record.toolTip(), "подсказка кнопки — «Стоп»")
            self.assertTrue(win.record_lbl.isVisible(), "индикатор записи виден")
            for _ in range(10):
                self.fake_in.feed(4800)
            win._on_record_toggle()
        finally:
            self.mw.QFileDialog.getSaveFileName = old_dialog
        self.assertFalse(win._recorder.is_recording(), "второе нажатие — запись остановлена")
        self.assertTrue(os.path.isfile(path), "WAV создан")
        self.assertEqual(sf.info(path).frames, 48000)
        self.assertTrue(self.messages and self.messages[-1][0] == "info", "сообщение о сохранении")
        self.assertIn("ui_take.wav", self.messages[-1][1])
        self.assertIn("Записать", win.btn_record.toolTip(), "кнопка вернулась в «Записать»")

    def test_no_input_warns(self):
        win = self.win
        win.audio_in = None
        win._recorder.set_audio_in(None)
        win._on_record_toggle()
        self.assertFalse(win._recorder.is_recording())
        self.assertTrue(self.messages and self.messages[-1][0] == "warn", "предупреждение о микрофоне")
        self.assertIn("Микрофон", self.messages[-1][1])

    def test_dialog_cancel_starts_nothing(self):
        win = self.win
        old_dialog = self.mw.QFileDialog.getSaveFileName
        self.mw.QFileDialog.getSaveFileName = staticmethod(lambda *a, **k: ("", ""))
        try:
            win._on_record_toggle()
        finally:
            self.mw.QFileDialog.getSaveFileName = old_dialog
        self.assertFalse(win._recorder.is_recording(), "отмена выбора файла — запись не начата")

    def test_close_event_cancels_recording(self):
        win = self.win
        path = os.path.join(self.td, "close_take.wav")
        self.assertTrue(win._recorder.start(path))
        self.fake_in.feed(4800)
        win.close()
        _app.processEvents()
        self.assertFalse(win._recorder.is_recording(), "closeEvent отменил запись")
        self.assertFalse(os.path.isfile(path), "файл не создан")
        self.assertFalse(os.path.isfile(path + ".part"), ".part удалён")
        win.show()
        self._settle()


if __name__ == "__main__":
    unittest.main()

