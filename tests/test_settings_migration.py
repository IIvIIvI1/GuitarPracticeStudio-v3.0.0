import json
import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from storage.app_storage import AppStorage


class SettingsMigrationTests(unittest.TestCase):
    """B5.0: 4 кейса миграции storage/settings.json (schema_version = 1)."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="gps_settings_")
        self.storage = AppStorage(self.temp_dir)
        self.settings_path = os.path.join(self.temp_dir, "settings.json")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_empty_file(self):
        """Файла settings.json нет — миграция не требуется, предупреждений нет."""
        ok, warn_key = self.storage.migrate_settings()
        self.assertTrue(ok)
        self.assertEqual(warn_key, "")
        self.assertFalse(os.path.isfile(self.settings_path))

    def test_legacy_valid(self):
        """Старый валидный файл без schema_version: тихая миграция, offset сохранён."""
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"sync_offset_ms": 45, "audio": {"blocksize": 1024}}, f)

        ok, warn_key = self.storage.migrate_settings()
        self.assertTrue(ok)
        self.assertEqual(warn_key, "")

        with open(self.settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["sync_offset_ms"], 45)
        self.assertEqual(data["audio"]["blocksize"], 1024)

    def test_out_of_range(self):
        """sync_offset_ms = 999 вне -300..+300: сброс в 0 и предупреждение."""
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"sync_offset_ms": 999}, f)

        ok, warn_key = self.storage.migrate_settings()
        self.assertTrue(ok)
        self.assertEqual(warn_key, "warn.sync_offset_reset")

        with open(self.settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["sync_offset_ms"], 0)
        self.assertEqual(data["schema_version"], 1)

    def test_newer_version(self):
        """schema_version = 99 новее целевой: файл не перезаписывается, warn.schema_newer."""
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 99, "sync_offset_ms": 999}, f)

        ok, warn_key = self.storage.migrate_settings()
        self.assertFalse(ok)
        self.assertEqual(warn_key, "warn.schema_newer")

        with open(self.settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["schema_version"], 99)
        self.assertEqual(data["sync_offset_ms"], 999)

    def test_count_in_defaults_when_keys_missing(self):
        """B5.4: старый settings.json без ключей отсчёта → дефолты 1 такт / клики / 1-й круг."""
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "sync_offset_ms": 12}, f)

        cfg = self.storage.load_count_in_settings()

        self.assertEqual(
            cfg,
            {"count_in_bars": 1, "count_in_mode": "clicks", "count_in_loop_mode": "first"},
        )

    def test_count_in_save_roundtrip_keeps_other_keys(self):
        """B5.4: сохранение отсчёта не затирает sync_offset_ms/schema_version и нормализует мусор."""
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump({"schema_version": 1, "sync_offset_ms": 33, "tabs_dir": ""}, f)

        self.storage.save_count_in_settings(4, "preroll", "every")
        self.assertEqual(
            self.storage.load_count_in_settings(),
            {"count_in_bars": 4, "count_in_mode": "preroll", "count_in_loop_mode": "every"},
        )
        with open(self.settings_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(data["sync_offset_ms"], 33)
        self.assertEqual(data["schema_version"], 1)

        self.storage.save_count_in_settings(3, "xxx", "yyy")
        cfg = self.storage.load_count_in_settings()
        self.assertEqual(cfg["count_in_bars"], 2)
        self.assertEqual(cfg["count_in_mode"], "clicks")
        self.assertEqual(cfg["count_in_loop_mode"], "first")


class UiModeStorageTests(unittest.TestCase):
    """v3.0.0 (шаг 2): режим интерфейса ui_mode + миграция ui_beginner_mode."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="gps_ui_mode_")
        self.storage = AppStorage(self.temp_dir)
        self.settings_path = os.path.join(self.temp_dir, "settings.json")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _write(self, payload: dict) -> None:
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)

    def _read(self) -> dict:
        with open(self.settings_path, "r", encoding="utf-8") as f:
            return json.load(f)

    def test_default_analysis_when_file_missing(self):
        """Файла нет → режим по умолчанию "analysis", файл не создаётся."""
        self.assertEqual(self.storage.load_ui_mode(), "analysis")
        self.assertFalse(os.path.isfile(self.settings_path))

    def test_default_analysis_when_key_missing_or_garbage(self):
        """Нет ключа / мусор / не строка → "analysis"."""
        self._write({"schema_version": 1, "sync_offset_ms": 0})
        self.assertEqual(self.storage.load_ui_mode(), "analysis")

        self._write({"schema_version": 1, "ui_mode": "nonsense"})
        self.assertEqual(self.storage.load_ui_mode(), "analysis")

        self._write({"schema_version": 1, "ui_mode": None})
        self.assertEqual(self.storage.load_ui_mode(), "analysis")

        self._write({"schema_version": 1, "ui_mode": 42})
        self.assertEqual(self.storage.load_ui_mode(), "analysis")

    def test_save_roundtrip_keeps_other_keys(self):
        """save_ui_mode пишет только ui_mode, остальные ключи и schema_version не затирает."""
        self._write({"schema_version": 1, "sync_offset_ms": 33, "tabs_dir": ""})

        self.storage.save_ui_mode("sync")
        self.assertEqual(self.storage.load_ui_mode(), "sync")

        data = self._read()
        self.assertEqual(data["ui_mode"], "sync")
        self.assertEqual(data["sync_offset_ms"], 33)
        self.assertEqual(data["tabs_dir"], "")
        self.assertEqual(data["schema_version"], 1)

        self.storage.save_ui_mode("training")
        self.assertEqual(self.storage.load_ui_mode(), "training")

    def test_save_normalizes_invalid_value(self):
        """save_ui_mode("xxx") → в файл попадает "analysis"."""
        self._write({"schema_version": 1})
        self.storage.save_ui_mode("xxx")
        self.assertEqual(self._read()["ui_mode"], "analysis")
        self.assertEqual(self.storage.load_ui_mode(), "analysis")

    def test_migration_beginner_true_to_analysis(self):
        """ui_beginner_mode: true → ui_mode = "analysis", старый ключ удалён, schema_version = 1."""
        self._write({
            "schema_version": 1,
            "sync_offset_ms": 12,
            "ui_beginner_mode": True,
        })

        ok, warn_key = self.storage.migrate_settings()
        self.assertTrue(ok)
        self.assertEqual(warn_key, "")

        data = self._read()
        self.assertEqual(data["ui_mode"], "analysis")
        self.assertNotIn("ui_beginner_mode", data)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["sync_offset_ms"], 12)
        self.assertEqual(self.storage.load_ui_mode(), "analysis")
        self.assertFalse(self.storage.load_beginner_mode())

    def test_migration_beginner_false_to_analysis(self):
        """ui_beginner_mode: false → ui_mode = "analysis", старый ключ удалён."""
        self._write({"schema_version": 1, "ui_beginner_mode": False})

        ok, warn_key = self.storage.migrate_settings()
        self.assertTrue(ok)
        self.assertEqual(warn_key, "")

        data = self._read()
        self.assertEqual(data["ui_mode"], "analysis")
        self.assertNotIn("ui_beginner_mode", data)
        self.assertEqual(data["schema_version"], 1)

    def test_migration_keeps_valid_ui_mode(self):
        """Если валидный ui_mode уже есть — миграция его не перетирает, старый ключ удаляет."""
        self._write({
            "schema_version": 1,
            "ui_mode": "sync",
            "ui_beginner_mode": True,
        })

        ok, warn_key = self.storage.migrate_settings()
        self.assertTrue(ok)
        self.assertEqual(warn_key, "")

        data = self._read()
        self.assertEqual(data["ui_mode"], "sync")
        self.assertNotIn("ui_beginner_mode", data)
        self.assertEqual(self.storage.load_ui_mode(), "sync")

    def test_migration_without_beginner_key_does_not_add_ui_mode(self):
        """Файл без ui_beginner_mode: миграция не добавляет ui_mode и не меняет файл."""
        self._write({"schema_version": 1, "sync_offset_ms": 0})

        ok, warn_key = self.storage.migrate_settings()
        self.assertTrue(ok)
        self.assertEqual(warn_key, "")

        data = self._read()
        self.assertNotIn("ui_mode", data)
        self.assertEqual(data["schema_version"], 1)

    def test_newer_schema_untouched(self):
        """schema_version новее целевой: ui_beginner_mode и файл не трогаются."""
        self._write({
            "schema_version": 99,
            "ui_mode": "bogus",
            "ui_beginner_mode": True,
        })

        ok, warn_key = self.storage.migrate_settings()
        self.assertFalse(ok)
        self.assertEqual(warn_key, "warn.schema_newer")

        data = self._read()
        self.assertEqual(data["schema_version"], 99)
        self.assertEqual(data["ui_mode"], "bogus")
        self.assertTrue(data["ui_beginner_mode"])


if __name__ == "__main__":
    unittest.main()
