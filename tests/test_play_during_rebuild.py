"""Правка P1a: Play во время пересборки — статус вместо тишины.

Проверяется логика MainWindow без реального аудио и без запуска всего окна:
на «носителе» (QWidget-заглушка) вызываются настоящие методы
MainWindow._play_gate / _show_rebuild_status / _poll_bg_status / _on_toggle_play
с фейковым транспортом.

Сценарий из бага: после смены SF2-банка (clear_cache → prepare_tracks_async)
транспорт не готов (_tracks_ready = False); нажатие Play раньше молча выходило
из transport.play(). Теперь UI показывает статус и сам запускает Play, когда
транспорт станет готов.
"""

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QLabel, QWidget

from ui.i18n import tr
import ui.main_window as mw
from ui.main_window import MainWindow

_app = QApplication.instance() or QApplication([])


class _StubTransport:
    """Фейковый Transport: только флаги готовности и счётчик play()."""

    def __init__(self):
        self.is_playing = False
        self.is_ready = False
        self.is_rebuilding_buffer = False
        self.waiting = False
        self.play_calls = 0

    def play(self):
        self.play_calls += 1
        self.is_playing = True


class _StubScroll:
    def set_position(self, *args, **kwargs):
        pass

    def isVisible(self):
        return False

    def stop(self):
        pass


class _StubPerf:
    def begin(self, ts):
        pass

    def idle(self):
        pass


class _StubWindow(QWidget):
    """Носитель настоящих методов MainWindow с минимальным окружением."""

    _play_gate = MainWindow._play_gate
    _show_rebuild_status = MainWindow._show_rebuild_status
    _poll_bg_status = MainWindow._poll_bg_status
    _on_toggle_play = MainWindow._on_toggle_play

    def __init__(self, lang="ru"):
        super().__init__()
        self.lang = lang
        self.transport = _StubTransport()
        self.pos_lbl = QLabel(self)
        self._bg_status_text = ""
        self._bg_preparing = False
        self._pending_play = False
        self._play_ui_active = False
        self._wait_prompt = False
        self.beat_offsets = []
        self.current_seg_idx = 0
        self.target_bpm = 120
        self.scrolltrack = _StubScroll()
        self.scrolltrack_b = _StubScroll()
        self.perf = _StubPerf()
        self.stop_calls = 0
        self.settings_applied = 0
        self.play_button_visuals = []

    # --- окружение MainWindow ---
    def _safe_tr(self, key, ru_fb, en_fb):
        val = tr(self.lang, key)
        if not val or val == key or val.startswith(key):
            return ru_fb if self.lang == "ru" else en_fb
        return val

    def _apply_transport_settings(self):
        self.settings_applied += 1

    def _stop_playback(self):
        self.stop_calls += 1
        self._pending_play = False
        self.transport.is_playing = False

    def _set_play_button_visual(self, playing):
        self.play_button_visuals.append(bool(playing))

    def _sync_ui_timer(self):
        pass


class PlayDuringRebuildTest(unittest.TestCase):
    def setUp(self):
        self._shots = []
        self._patcher = mock.patch.object(
            mw.QTimer,
            "singleShot",
            side_effect=lambda ms, fn, *a: self._shots.append((ms, fn)),
        )
        self._patcher.start()
        self.addCleanup(self._patcher.stop)
        self.win = _StubWindow()
        self.addCleanup(self.win.deleteLater)

    # --- Play во время сборки/пересборки ---

    def test_play_during_rebuild_shows_status_and_waits(self):
        self.win.transport.is_ready = False
        MainWindow._on_toggle_play(self.win)
        self.assertEqual(self.win.transport.play_calls, 0, "play() не должен вызываться")
        self.assertTrue(self.win._pending_play, "нажатие Play запомнено для автозапуска")
        self.assertTrue(self.win._bg_preparing)
        self.assertEqual(self.win.pos_lbl.text(), "Подготовка звука…")
        self.assertTrue(self._shots, "опрос готовности должен быть запланирован")

    def test_play_keeps_rebuilding_bank_text(self):
        self.win._bg_status_text = "Пересборка банка…"
        self.win._bg_preparing = True
        self.win.transport.is_ready = False
        MainWindow._on_toggle_play(self.win)
        self.assertEqual(self.win.transport.play_calls, 0)
        self.assertEqual(self.win.pos_lbl.text(), "Пересборка банка…")
        self.assertEqual(self.win._bg_status_text, "Пересборка банка…")

    def test_play_during_buffer_rebuild_waits(self):
        # треки готовы, но идёт пересборка буфера (петля/темп) — тоже ждём
        self.win.transport.is_ready = True
        self.win.transport.is_rebuilding_buffer = True
        MainWindow._on_toggle_play(self.win)
        self.assertEqual(self.win.transport.play_calls, 0)
        self.assertTrue(self.win._pending_play)
        self.assertEqual(self.win.pos_lbl.text(), "Подготовка звука…")

    def test_auto_play_when_ready(self):
        self.win.transport.is_ready = False
        MainWindow._on_toggle_play(self.win)
        self.assertEqual(self.win.transport.play_calls, 0)
        # пересборка закончилась
        self.win.transport.is_ready = True
        self.win._bg_status_text = "Пересборка банка…"
        self.win._bg_preparing = True
        MainWindow._poll_bg_status(self.win)
        self.assertEqual(self.win.transport.play_calls, 1, "Play должен запуститься сам")
        self.assertFalse(self.win._pending_play)
        self.assertFalse(self.win._bg_preparing)
        self.assertEqual(self.win._bg_status_text, "Готово — нажмите Играть")

    def test_play_when_ready_runs_immediately(self):
        self.win.transport.is_ready = True
        MainWindow._on_toggle_play(self.win)
        self.assertEqual(self.win.transport.play_calls, 1)
        self.assertEqual(self.win.settings_applied, 1)
        self.assertFalse(self.win._pending_play)

    def test_play_while_playing_stops(self):
        self.win.transport.is_playing = True
        MainWindow._on_toggle_play(self.win)
        self.assertEqual(self.win.stop_calls, 1)
        self.assertEqual(self.win.transport.play_calls, 0)

    def test_error_status_not_swallowed(self):
        self.win._bg_status_text = "Ошибка: банк не загрузился"
        self.win.transport.is_ready = False
        MainWindow._on_toggle_play(self.win)
        self.assertEqual(self.win.pos_lbl.text(), "Ошибка: банк не загрузился")
        self.assertEqual(self.win.transport.play_calls, 0)
        self.assertFalse(self.win._pending_play, "ошибку не ждём — сразу показываем")

    # --- статус после смены банка ---

    def test_show_rebuild_status_helper(self):
        MainWindow._show_rebuild_status(self.win)
        self.assertTrue(self.win._bg_preparing)
        self.assertEqual(self.win.pos_lbl.text(), "Пересборка банка…")
        self.assertEqual(self.win._bg_status_text, "Пересборка банка…")
        self.assertTrue(self._shots)
        # готово → статус меняется на «Готово — нажмите Играть»
        self.win.transport.is_ready = True
        MainWindow._poll_bg_status(self.win)
        self.assertEqual(self.win.pos_lbl.text(), "Готово — нажмите Играть")
        self.assertFalse(self.win._bg_preparing)

    def test_poll_keeps_status_while_not_ready(self):
        MainWindow._show_rebuild_status(self.win)
        self._shots.clear()
        self.win.transport.is_ready = False
        MainWindow._poll_bg_status(self.win)
        self.assertEqual(self.win.pos_lbl.text(), "Пересборка банка…")
        self.assertTrue(self.win._bg_preparing)
        self.assertTrue(self._shots, "опрос должен продолжаться")

    # --- чистая функция решения ---

    def test_play_gate_pure(self):
        win = self.win
        self.assertEqual(MainWindow._play_gate(win), (False, "Подготовка звука…"))
        win.transport.is_ready = True
        self.assertEqual(MainWindow._play_gate(win), (True, ""))
        win.transport.is_playing = True
        self.assertEqual(MainWindow._play_gate(win), (True, ""))
        win.transport.is_playing = False
        win.transport.is_rebuilding_buffer = True
        self.assertEqual(MainWindow._play_gate(win), (False, "Подготовка звука…"))
        win.transport.is_rebuilding_buffer = False
        win._bg_status_text = "Ошибка: boom"
        win.transport.is_ready = False
        self.assertEqual(MainWindow._play_gate(win), (False, "Ошибка: boom"))

    # --- английская локаль ---

    def test_english_locale_texts(self):
        win = _StubWindow(lang="en")
        self.addCleanup(win.deleteLater)
        win.transport.is_ready = False
        MainWindow._on_toggle_play(win)
        self.assertEqual(win.pos_lbl.text(), "Preparing audio…")
        win.transport.is_ready = True
        win._bg_preparing = True
        win._bg_status_text = "Rebuilding bank…"
        MainWindow._poll_bg_status(win)
        self.assertEqual(win._bg_status_text, "Ready — press Play")


if __name__ == "__main__":
    unittest.main()
