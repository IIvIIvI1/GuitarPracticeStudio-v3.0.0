"""v3.0.1: адаптивный нижний док (транспорт) — режимы full / compact / narrow.

Проверяется на настоящем MainWindow в offscreen (звук не запускается):
  • ≥1440 лог. px — полный вид (все кнопки, отступы 10/8, speed_lbl ≥ 165);
  • <1440 — компакт: скрыты «в начало», «½», «Ориг.», отступы 4, speed_lbl 120,
    pos_lbl не раздувает карточку (QSizePolicy.Ignored);
  • <1200 — узкий: скрыт ещё «Чистый проход»;
  • Play / Loop A-B / «Весь трек» / темп / меню звука видны ВСЕГДА;
  • ничего не выходит за правый край дока; виджеты не пересоздаются;
  • при возврате ширины ≥ 1440 полный вид возвращается.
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

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication, QPushButton, QSizePolicy, QWidget

from storage.app_storage import AppStorage
from ui.main_window import MainWindow

_app = QApplication.instance() or QApplication([])


class BottomDockAdaptiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.mkdtemp(prefix="gps_dock_")
        cls.win = MainWindow(storage=AppStorage(cls.td))
        cls.win.show()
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
    def _settle(cls, rounds: int = 3) -> None:
        for _ in range(rounds):
            _app.processEvents()
            time.sleep(0.05)

    def _resize(self, width: int) -> None:
        self.win.resize(width, 760)
        self._settle()

    def _dock(self):
        return self.win.bottom_dock

    def _dock_overflow(self) -> int:
        dock = self._dock()
        over = 0
        for ch in dock.findChildren(QWidget):
            if not ch.isVisible():
                continue
            tl = ch.mapTo(dock, QPoint(0, 0))
            if tl.x() + ch.width() > dock.width() + 2:
                over += 1
        return over

    def _key_buttons(self):
        w = self.win
        return (w.btn_play, w.btn_bar_prev, w.btn_bar_next, w.btn_loop_a, w.btn_loop_b,
                w.btn_whole, w.btn_bpm_minus, w.btn_bpm_plus, w.btn_audio_menu,
                w.btn_practice_menu)

    # --- тесты ---

    def test_full_mode_at_1920(self):
        self._resize(1920)
        w = self.win
        self.assertEqual(w._dock_mode, "full", "широкое окно — полный транспорт")
        for name in ("btn_b0", "btn_half", "btn_orig", "btn_clean_pass"):
            self.assertTrue(getattr(w, name).isVisible(), f"в full видна {name}")
        self.assertEqual(w._dock_layout.contentsMargins().left(), 10)
        self.assertEqual(w.speed_lbl.minimumWidth(), 165)
        self.assertNotEqual(
            w.pos_lbl.sizePolicy().horizontalPolicy(), QSizePolicy.Ignored,
            "в full подпись позиции обычная",
        )
        self.assertEqual(self._dock_overflow(), 0)

    def test_compact_mode_at_1366(self):
        self._resize(1366)
        w = self.win
        self.assertEqual(w._dock_mode, "compact")
        for name in ("btn_b0", "btn_half", "btn_orig"):
            self.assertFalse(getattr(w, name).isVisible(), f"в compact {name} скрыта")
        self.assertTrue(w.btn_clean_pass.isVisible(), "«Чистый проход» в compact ещё виден")
        for btn in self._key_buttons():
            self.assertTrue(btn.isVisible(), "ключевые кнопки транспорта видны всегда")
        self.assertEqual(w._dock_layout.contentsMargins().left(), 4)
        self.assertEqual(w.speed_lbl.minimumWidth(), 120)
        self.assertEqual(
            w.pos_lbl.sizePolicy().horizontalPolicy(), QSizePolicy.Ignored,
            "длинная подпись позиции не раздувает карточку",
        )
        self.assertEqual(self._dock_overflow(), 0)

    def test_narrow_mode_at_1097(self):
        self._resize(1097)
        w = self.win
        self.assertEqual(w._dock_mode, "narrow", "эмуляция 1366×768 @125 % — узкий режим")
        self.assertLessEqual(w.width(), 1100, "окно реально сжалось (минимум 1024)")
        self.assertFalse(w.btn_clean_pass.isVisible(), "в narrow скрыт «Чистый проход»")
        for btn in self._key_buttons():
            self.assertTrue(btn.isVisible(), "Play/Stop, Loop A-B, темп и меню видны в narrow")
        self.assertEqual(self._dock_overflow(), 0, "ничего не выходит за правый край дока")

    def test_mode_reduces_minimum_width(self):
        self._resize(1920)
        full_min = self._dock().minimumSizeHint().width()
        self._resize(1366)
        compact_min = self._dock().minimumSizeHint().width()
        self._resize(1097)
        narrow_min = self._dock().minimumSizeHint().width()
        self.assertLess(compact_min, full_min, "компактный режим уже полного")
        self.assertLess(narrow_min, compact_min, "узкий режим ещё уже компактного")

    def test_widgets_are_not_recreated(self):
        self._resize(1920)
        before = [id(b) for b in self._dock().findChildren(QPushButton)]
        self._resize(1366)
        self._resize(1097)
        self._resize(1920)
        after = [id(b) for b in self._dock().findChildren(QPushButton)]
        self.assertEqual(before, after, "resize не пересоздаёт кнопки транспорта")

    def test_back_to_full_restores_everything(self):
        self._resize(1097)
        self.assertEqual(self.win._dock_mode, "narrow")
        self._resize(1920)
        w = self.win
        self.assertEqual(w._dock_mode, "full", "полный вид вернулся")
        for name in ("btn_b0", "btn_half", "btn_orig", "btn_clean_pass"):
            self.assertTrue(getattr(w, name).isVisible(), f"{name} снова видна")
        self.assertEqual(w._dock_layout.contentsMargins().left(), 10)
        self.assertEqual(w.speed_lbl.minimumWidth(), 165)
        self.assertEqual(self._dock_overflow(), 0)

    def test_no_overflow_across_widths(self):
        for width in (1920, 1600, 1440, 1366, 1280, 1097, 1024):
            self._resize(width)
            self.assertEqual(
                self._dock_overflow(), 0,
                f"ширина {width}: ни один виджет дока не выходит за правый край",
            )


if __name__ == "__main__":
    unittest.main()

