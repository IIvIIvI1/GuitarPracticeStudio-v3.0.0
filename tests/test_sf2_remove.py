"""Правка F (v3.0.0): SF2 — путь-источник банка и «Убрать банк» (встроенный синтез).

Проверяется без реальной звуковой карты:
  * install_user_bank сохраняет user_bank_source_path;
  * remove_user_bank удаляет storage/user_bank.sf2 и сбрасывает путь;
  * remove_user_bank без файла → False, без исключений;
  * SynthEngine.set_user_bank(None) корректно откатывается на встроенный синтез;
  * диалог «Аудио»: read-only поле пути, кнопка «Убрать банк» (подтверждение),
    статус меняется на «Не загружен (используется встроенный синтез)».
"""

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core.synth_engine import SynthEngine
from storage.app_storage import AppStorage


def _make_sf2(path: str, size: int = 60_000) -> str:
    """Минимальный «валидный» .sf2 для _is_valid_sf2: RIFF…sfbk и > 50 КБ."""
    head = bytearray(b"RIFF" + b"\x00\x00\x00\x00" + b"sfbk")
    head.extend(b"\x00" * max(0, int(size) - len(head)))
    with open(path, "wb") as f:
        f.write(bytes(head))
    return path


class StorageSf2Test(unittest.TestCase):
    """storage: user_bank_source_path и remove_user_bank."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.storage = AppStorage(self.tmp)
        self.src = _make_sf2(os.path.join(self.tmp, "my_guitar.sf2"))

    def test_source_path_default_empty(self):
        self.assertEqual(self.storage.load_user_bank_source_path(), "")

    def test_install_copies_file_and_saves_source(self):
        installed = self.storage.install_user_bank(self.src)
        self.assertEqual(installed, self.storage.user_bank_path)
        self.assertTrue(os.path.isfile(self.storage.user_bank_path))
        self.assertEqual(self.storage.get_active_user_bank(), self.storage.user_bank_path)
        self.assertEqual(
            self.storage.load_user_bank_source_path().lower(),
            os.path.abspath(self.src).lower(),
        )

    def test_install_invalid_file_raises_and_keeps_source_empty(self):
        bad = os.path.join(self.tmp, "bad.sf2")
        with open(bad, "wb") as f:
            f.write(b"NOT A SOUNDFONT")
        with self.assertRaises(ValueError):
            self.storage.install_user_bank(bad)
        self.assertEqual(self.storage.load_user_bank_source_path(), "")
        self.assertIsNone(self.storage.get_active_user_bank())

    def test_remove_bank_deletes_file_and_resets_source(self):
        self.storage.install_user_bank(self.src)
        removed = self.storage.remove_user_bank()
        self.assertTrue(removed)
        self.assertFalse(os.path.exists(self.storage.user_bank_path))
        self.assertEqual(self.storage.load_user_bank_source_path(), "")
        self.assertIsNone(self.storage.get_active_user_bank())

    def test_remove_without_file_returns_false(self):
        self.assertFalse(self.storage.remove_user_bank())
        self.assertEqual(self.storage.load_user_bank_source_path(), "")

    def test_remove_keeps_other_settings(self):
        self.storage.save_ui_mode("sync")
        self.storage.save_input_gain_db(6.0)
        self.storage.save_sync_offset_ms(25)
        self.storage.install_user_bank(self.src)
        self.storage.remove_user_bank()
        self.assertEqual(self.storage.load_ui_mode(), "sync")
        self.assertEqual(self.storage.load_input_gain_db(), 6.0)
        self.assertEqual(self.storage.load_sync_offset_ms(), 25)

    def test_source_path_roundtrip_and_garbage(self):
        self.storage.save_user_bank_source_path(r"C:\some\bank.sf2")
        self.assertEqual(self.storage.load_user_bank_source_path(), r"C:\some\bank.sf2")
        with open(self.storage.settings_path, "w", encoding="utf-8") as f:
            f.write("{broken json")
        self.assertEqual(self.storage.load_user_bank_source_path(), "")


class SynthBankResetTest(unittest.TestCase):
    """SynthEngine.set_user_bank(None) — откат на встроенный синтез."""

    def test_set_user_bank_none_does_not_raise(self):
        tmp = tempfile.mkdtemp()
        src = _make_sf2(os.path.join(tmp, "bank.sf2"))
        engine = SynthEngine(user_bank_path=src)
        self.assertTrue(engine._has_valid_sf2())
        engine.set_user_bank(None)
        self.assertIsNone(engine.user_bank_path)
        self.assertFalse(engine._has_valid_sf2())
        self.assertEqual(engine.bank_error, "")

    def test_invalid_path_gives_builtin(self):
        engine = SynthEngine()
        engine.set_user_bank(os.path.join(tempfile.mkdtemp(), "missing.sf2"))
        self.assertFalse(engine._has_valid_sf2())


class DialogSf2RemoveTest(unittest.TestCase):
    """Диалог «Аудио»: путь-источник (read-only) и кнопка «Убрать банк»."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from PySide6.QtWidgets import QApplication
        except Exception as exc:  # pragma: no cover
            raise unittest.SkipTest(f"PySide6 недоступен: {exc!r}")
        cls.app = QApplication.instance() or QApplication([])

    def _storage(self):
        tmp = tempfile.mkdtemp()
        st = AppStorage(tmp)
        return st, _make_sf2(os.path.join(tmp, "guitar_bank.sf2"))

    @staticmethod
    def _dialog(storage):
        from ui.settings_dialog import SettingsDialog

        return SettingsDialog(storage, storage.load_audio_settings())

    def test_no_bank_shows_builtin_and_disables_button(self):
        st, _src = self._storage()
        dlg = self._dialog(st)
        self.assertIn("Встроенный синтез", dlg.bank_source_edit.text())
        self.assertIn("Источник", dlg.bank_source_edit.text())
        self.assertTrue(dlg.bank_source_edit.isReadOnly())
        self.assertFalse(dlg.btn_remove_bank.isEnabled())
        self.assertIn("Не загружен", dlg.bank_status_lbl.text())
        dlg.deleteLater()

    def test_installed_bank_shows_source_path(self):
        st, src = self._storage()
        st.install_user_bank(src)
        dlg = self._dialog(st)
        self.assertTrue(dlg.btn_remove_bank.isEnabled())
        self.assertIn("guitar_bank.sf2", dlg.bank_source_edit.text())
        self.assertIn("Активен", dlg.bank_status_lbl.text())
        dlg.deleteLater()

    def test_remove_confirmed_deletes_bank(self):
        st, src = self._storage()
        st.install_user_bank(src)
        dlg = self._dialog(st)
        from PySide6.QtWidgets import QMessageBox

        with mock.patch(
            "ui.settings_dialog.QMessageBox.question", return_value=QMessageBox.Yes
        ):
            dlg.btn_remove_bank.click()
        self.assertFalse(os.path.exists(st.user_bank_path))
        self.assertIsNone(st.get_active_user_bank())
        self.assertEqual(st.load_user_bank_source_path(), "")
        self.assertTrue(dlg.bank_removed)
        self.assertIsNone(dlg.installed_bank_path)
        self.assertFalse(dlg.btn_remove_bank.isEnabled())
        self.assertIn("Встроенный синтез", dlg.bank_source_edit.text())
        self.assertIn("Не загружен", dlg.bank_status_lbl.text())
        dlg.deleteLater()

    def test_remove_cancelled_keeps_bank(self):
        st, src = self._storage()
        st.install_user_bank(src)
        dlg = self._dialog(st)
        from PySide6.QtWidgets import QMessageBox

        with mock.patch(
            "ui.settings_dialog.QMessageBox.question", return_value=QMessageBox.No
        ):
            dlg.btn_remove_bank.click()
        self.assertTrue(os.path.exists(st.user_bank_path))
        self.assertIsNotNone(st.get_active_user_bank())
        self.assertFalse(dlg.bank_removed)
        self.assertTrue(dlg.btn_remove_bank.isEnabled())
        dlg.deleteLater()

    def test_pick_bank_updates_source_and_enables_remove(self):
        st, src = self._storage()
        dlg = self._dialog(st)
        with mock.patch(
            "ui.settings_dialog.QFileDialog.getOpenFileName", return_value=(src, "")
        ):
            dlg._on_pick_bank()
        self.assertEqual(dlg.installed_bank_path, st.user_bank_path)
        self.assertFalse(dlg.bank_removed)
        self.assertTrue(dlg.btn_remove_bank.isEnabled())
        self.assertIn("guitar_bank.sf2", dlg.bank_source_edit.text())
        self.assertIn("Подключён", dlg.bank_status_lbl.text())
        dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
