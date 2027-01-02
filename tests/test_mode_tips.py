"""v3.0.1: тултипы первого входа в режимы («Разбор» / «Синхронизация» / «Тренировка»).

Проверяется на настоящем MainWindow в offscreen (звук не запускается):
  • первый вход в режим → QToolTip показан, режим помечен в ui_mode_tips_seen;
  • повторный вход → тултипа нет;
  • каждый режим — свой тултип (analysis → sync → training);
  • старт приложения (show_tip=False) → тултипа нет и режим не помечается;
  • миграция старого формата ключа: bool true/false, dict → список режимов.
"""

import json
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

from PySide6.QtWidgets import QApplication

import ui.main_window as mw
from storage.app_storage import UI_MODES, AppStorage
from ui.main_window import MainWindow

_app = QApplication.instance() or QApplication([])


class _TipSpy:
    """Заглушка QToolTip: запоминает вызовы showText."""

    calls: list = []

    @staticmethod
    def showText(pos, text, widget=None, rect=None, msec=-1):  # noqa: N802 (Qt API)
        _TipSpy.calls.append({"text": text, "msec": msec, "pos": pos})


class ModeTipsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.mkdtemp(prefix="gps_tips_")
        cls.win = MainWindow(storage=AppStorage(cls.td))
        cls.win.lang = "ru"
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
    def _settle(cls) -> None:
        for _ in range(3):
            _app.processEvents()
            time.sleep(0.05)

    def setUp(self):
        self._orig_qtooltip = mw.QToolTip
        mw.QToolTip = _TipSpy
        _TipSpy.calls = []
        self.win._ui_mode_tips_seen = []
        self.win.ui_mode = "analysis"

    def tearDown(self):
        mw.QToolTip = self._orig_qtooltip

    def test_first_entry_shows_tip_and_marks_seen(self):
        self.win.set_ui_mode("analysis", save=False, show_tip=True)
        self.assertEqual(len(_TipSpy.calls), 1, "первый вход в «Разбор» — тултип показан")
        call = _TipSpy.calls[0]
        self.assertIn("Разбор", call["text"], "текст про «Разбор»")
        self.assertEqual(call["msec"], self.win.MODE_TIP_MS, "длительность тултипа из константы")
        self.assertTrue(4000 <= call["msec"] <= 6000, "тултип живёт 4–6 с")
        self.assertIn("analysis", self.win._ui_mode_tips_seen, "режим помечен как показанный")

    def test_second_entry_has_no_tip(self):
        self.win.set_ui_mode("analysis", save=False, show_tip=True)
        self.win.set_ui_mode("analysis", save=False, show_tip=True)
        self.assertEqual(len(_TipSpy.calls), 1, "повторный вход — без тултипа")

    def test_each_mode_shows_own_tip_once(self):
        self.win.set_ui_mode("analysis", save=False, show_tip=True)
        self.win.set_ui_mode("sync", save=False, show_tip=True)
        self.win.set_ui_mode("training", save=False, show_tip=True)
        self.assertEqual(len(_TipSpy.calls), 3, "по одному тултипу на режим")
        self.assertIn("Синхронизация", _TipSpy.calls[1]["text"])
        self.assertIn("Тренировка", _TipSpy.calls[2]["text"])
        self.assertEqual(sorted(self.win._ui_mode_tips_seen), sorted(UI_MODES))

    def test_all_seen_means_no_more_tips(self):
        self.win._ui_mode_tips_seen = list(UI_MODES)
        for mode in ("analysis", "sync", "training", "sync", "analysis"):
            self.win.set_ui_mode(mode, save=False, show_tip=True)
        self.assertEqual(_TipSpy.calls, [], "все три показаны — тултипов больше нет")

    def test_startup_path_does_not_show_tip(self):
        self.win.set_ui_mode("sync", save=False, show_tip=False)
        self.assertEqual(_TipSpy.calls, [], "старт приложения — без тултипа")
        self.assertEqual(self.win._ui_mode_tips_seen, [], "режим не помечен")

    def test_tip_falls_back_to_window_corner_when_button_hidden(self):
        btn = self.win._mode_buttons.get("sync")
        btn.hide()
        try:
            self.win.set_ui_mode("sync", save=False, show_tip=True)
        finally:
            btn.show()
        self.assertEqual(len(_TipSpy.calls), 1, "кнопка скрыта — тултип всё равно показан")
        self.assertIn("sync", self.win._ui_mode_tips_seen)

    def test_tip_text_is_localized(self):
        self.win.lang = "en"
        try:
            self.win._maybe_show_mode_tip("training")
        finally:
            self.win.lang = "ru"
        self.assertEqual(len(_TipSpy.calls), 1)
        self.assertIn("Training", _TipSpy.calls[0]["text"], "английский текст тултипа")


class ModeTipsMigrationTests(unittest.TestCase):
    """Миграция старого формата ключа ui_mode_tips_seen на чтении (schema_version не растёт)."""

    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="gps_tips_mig_")

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def _storage_with(self, value) -> AppStorage:
        storage = AppStorage(self.td)
        data = {}
        if os.path.isfile(storage.settings_path):
            try:
                with open(storage.settings_path, "r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except Exception:
                data = {}
        data["ui_mode_tips_seen"] = value
        with open(storage.settings_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        return storage

    def test_old_bool_true_means_all_seen(self):
        st = self._storage_with(True)
        self.assertEqual(sorted(st.load_ui_mode_tips_seen()), sorted(UI_MODES),
                         "старое true → все три тултипа считаются показанными")

    def test_old_bool_false_means_none_seen(self):
        st = self._storage_with(False)
        self.assertEqual(st.load_ui_mode_tips_seen(), [], "старое false → ни одного")

    def test_old_dict_format(self):
        st = self._storage_with({"analysis": True, "sync": False, "training": True})
        self.assertEqual(sorted(st.load_ui_mode_tips_seen()), ["analysis", "training"])

    def test_list_format_unchanged(self):
        st = self._storage_with(["sync", "unknown", "sync"])
        self.assertEqual(st.load_ui_mode_tips_seen(), ["sync"], "список как есть, мусор отброшен")


if __name__ == "__main__":
    unittest.main()

