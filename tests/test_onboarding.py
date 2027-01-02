"""v3.0.1: онбординг — экран приветствия при первом запуске.

Проверяется на настоящем MainWindow в offscreen (звук не запускается):
  • onboarding_done == False → диалог показывается (open(), не блокирует);
  • onboarding_done == True → диалога нет;
  • «Начать» с чекбоксом «Больше не показывать» → onboarding_done = True;
  • «Начать» со снятым чекбоксом → onboarding_done = False;
  • Esc / крестик (reject) → флаг НЕ меняется (покажем при следующем запуске);
  • force=True («Вид → Показать приветствие») → показывает диалог даже при флаге;
  • showEvent запускает проверку один раз за запуск;
  • миграция: старый welcome_shown = true → onboarding_done считается true.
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

from PySide6.QtWidgets import QApplication, QFrame

from storage.app_storage import AppStorage
from ui.main_window import MainWindow
from ui.widgets.onboarding_dialog import OnboardingDialog

_app = QApplication.instance() or QApplication([])


class OnboardingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.mkdtemp(prefix="gps_onb_")
        cls.win = MainWindow(storage=AppStorage(cls.td))
        cls.win.lang = "ru"
        cls.win.show()
        cls._settle()
        # приветствие могло открыться сразу после show() — закрываем, чтобы не мешало
        dlg = getattr(cls.win, "_onboarding_dialog", None)
        if dlg is not None:
            dlg.reject()
            cls._settle()

    @classmethod
    def tearDownClass(cls):
        dlg = getattr(cls.win, "_onboarding_dialog", None)
        if dlg is not None:
            try:
                dlg.reject()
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
    def _settle(cls) -> None:
        for _ in range(3):
            _app.processEvents()
            time.sleep(0.03)

    def setUp(self):
        self.win._onboarding_open = False
        self.win._onboarding_dialog = None

    def tearDown(self):
        dlg = getattr(self.win, "_onboarding_dialog", None)
        if dlg is not None:
            try:
                dlg.reject()
            except Exception:
                pass
            self._settle()
        self.win._onboarding_open = False
        self.win._onboarding_dialog = None

    # --- тесты ---

    def test_first_run_shows_dialog(self):
        self.win.storage.save_onboarding_done(False)
        shown = self.win._maybe_show_onboarding()
        self.assertTrue(shown, "первый запуск — диалог показан")
        dlg = self.win._onboarding_dialog
        self.assertIsNotNone(dlg)
        self.assertTrue(dlg.isVisible(), "диалог видим (open(), без блокировки)")

    def test_done_means_no_dialog(self):
        self.win.storage.save_onboarding_done(True)
        shown = self.win._maybe_show_onboarding()
        self.assertFalse(shown, "флаг стоит — диалога нет")
        self.assertIsNone(self.win._onboarding_dialog)

    def test_start_button_with_checkbox_saves_true(self):
        self.win.storage.save_onboarding_done(False)
        self.win._maybe_show_onboarding()
        dlg = self.win._onboarding_dialog
        self.assertTrue(dlg.dont_ask_checked(), "чекбокс «Больше не показывать» включён по умолчанию")
        dlg.accept()          # кнопка «Начать»
        self._settle()
        self.assertTrue(self.win.storage.load_onboarding_done(), "onboarding_done = True в settings.json")
        self.assertIsNone(self.win._onboarding_dialog, "после закрытия ссылка снята")

    def test_start_button_without_checkbox_saves_false(self):
        self.win.storage.save_onboarding_done(True)
        self.win._maybe_show_onboarding(force=True)
        dlg = self.win._onboarding_dialog
        dlg.set_dont_ask(False)
        dlg.accept()
        self._settle()
        self.assertFalse(self.win.storage.load_onboarding_done(),
                         "чекбокс снят → onboarding_done = False (покажем снова)")

    def test_escape_keeps_flag_unchanged(self):
        self.win.storage.save_onboarding_done(False)
        self.win._maybe_show_onboarding()
        dlg = self.win._onboarding_dialog
        dlg.reject()          # Esc / крестик
        self._settle()
        self.assertFalse(self.win.storage.load_onboarding_done(),
                         "закрытие по Esc/крестику флаг не меняет")
        self.assertIsNone(self.win._onboarding_dialog)

    def test_force_shows_even_when_done(self):
        self.win.storage.save_onboarding_done(True)
        shown = self.win._maybe_show_onboarding(force=True)
        self.assertTrue(shown, "force=True («Вид → Показать приветствие») показывает диалог")
        self.assertIsNotNone(self.win._onboarding_dialog)

    def test_show_event_triggers_check_once(self):
        self.win.storage.save_onboarding_done(False)
        self.win._onboarding_checked = False
        self.win.hide()
        self.win.show()
        self._settle()
        self.assertIsNotNone(self.win._onboarding_dialog,
                             "первый showEvent запустил показ приветствия")
        dlg = self.win._onboarding_dialog
        dlg.reject()
        self._settle()
        self.assertTrue(self.win._onboarding_checked, "повторно проверка не планируется")

    def test_dialog_content(self):
        dlg = OnboardingDialog(lang="ru", parent=self.win)
        cards = [c for c in dlg.findChildren(QFrame) if c.objectName() == "OnbCard"]
        self.assertEqual(len(cards), 3, "три карточки режимов")
        self.assertTrue(dlg.dont_ask_checked(), "чекбокс включён по умолчанию")
        self.assertEqual(dlg._btn_start.text(), "Начать")
        self.assertEqual(dlg.width(), 560)
        self.assertEqual(dlg.height(), 420)
        dlg.deleteLater()


class OnboardingStorageTests(unittest.TestCase):
    """onboarding_done: чтение/запись + миграция старых имён ключа."""

    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="gps_onb_mig_")

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def _storage_with(self, data: dict) -> AppStorage:
        st = AppStorage(self.td)
        with open(st.settings_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        return st

    def test_default_false(self):
        st = self._storage_with({})
        self.assertFalse(st.load_onboarding_done(), "без ключа — False")

    def test_roundtrip(self):
        st = self._storage_with({"schema_version": 1})
        st.save_onboarding_done(True)
        self.assertTrue(st.load_onboarding_done())
        st.save_onboarding_done(False)
        self.assertFalse(st.load_onboarding_done())

    def test_legacy_welcome_shown_true(self):
        st = self._storage_with({"welcome_shown": True})
        self.assertTrue(st.load_onboarding_done(), "старый welcome_shown = true → онбординг пройден")

    def test_legacy_welcome_shown_false(self):
        st = self._storage_with({"welcome_shown": False})
        self.assertFalse(st.load_onboarding_done())

    def test_explicit_key_wins_over_legacy(self):
        st = self._storage_with({"onboarding_done": False, "welcome_shown": True})
        self.assertFalse(st.load_onboarding_done(), "новый ключ важнее старого")


if __name__ == "__main__":
    unittest.main()

