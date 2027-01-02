"""v3.0.1: feature flags (settings.json) + секция «Дополнительно» в настройках.

Проверяется без реального дисплея (offscreen):
  • storage: дефолты (оба флага true), roundtrip одного флага без затирания второго,
    мусор в feature_flags → дефолты, неизвестный флаг → default, use_native_audio в схеме;
  • create_fretboard: use_opengl=False → софт; True + доступный GL → GL-виджет;
    None → прежнее поведение; env GPS_NO_OPENGL=1 приоритетнее флага;
  • apply_rubberband_feature_flag: флаг False → audiotsm; env GPS_RUBBERBAND=0 приоритетнее;
  • SettingsDialog: чекбоксы читают значения из storage, «Применить» пишет флаги.
"""

import json
import os
import shutil
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication

from storage.app_storage import AppStorage
from ui.settings_dialog import SettingsDialog

_app = QApplication.instance() or QApplication([])


class FeatureFlagsStorageTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="gps_ff_")

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def _storage_with(self, data) -> AppStorage:
        st = AppStorage(self.td)
        with open(st.settings_path, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False)
        return st

    def test_defaults_all_true(self):
        st = self._storage_with({"schema_version": 1})
        flags = st.load_feature_flags()
        self.assertIs(flags["use_opengl_fretboard"], True)
        self.assertIs(flags["use_pyrubberband"], True)
        self.assertTrue(st.is_feature_enabled("use_opengl_fretboard"))
        self.assertTrue(st.is_feature_enabled("use_pyrubberband"))

    def test_save_one_flag_keeps_other(self):
        st = self._storage_with({"schema_version": 1, "ui_mode": "sync"})
        st.save_feature_flag("use_opengl_fretboard", False)
        flags = st.load_feature_flags()
        self.assertFalse(flags["use_opengl_fretboard"])
        self.assertTrue(flags["use_pyrubberband"], "второй флаг не затёрт")
        with open(st.settings_path, encoding="utf-8") as fh:
            data = json.load(fh)
        self.assertEqual(data.get("ui_mode"), "sync", "остальные настройки не затёрты")
        self.assertEqual(data.get("schema_version"), 1, "schema_version не меняется")

    def test_garbage_values_fall_back_to_defaults(self):
        for bad in ("abc", [1, 2, 3], 42, None):
            st = self._storage_with({"feature_flags": bad})
            flags = st.load_feature_flags()
            self.assertTrue(flags["use_opengl_fretboard"], f"мусор {bad!r} → дефолт")
            self.assertTrue(flags["use_pyrubberband"])
        st = self._storage_with(
            {"feature_flags": {"use_opengl_fretboard": "нет", "use_pyrubberband": False}}
        )
        flags = st.load_feature_flags()
        self.assertTrue(flags["use_opengl_fretboard"], "не-bool значение → дефолт")
        self.assertFalse(flags["use_pyrubberband"], "валидный bool применён")

    def test_unknown_flag_returns_default(self):
        st = self._storage_with({})
        self.assertFalse(st.is_feature_enabled("use_unknown_thing", False))
        self.assertTrue(st.is_feature_enabled("use_unknown_thing", True))

    def test_native_audio_reserved_in_schema(self):
        st = self._storage_with({})
        self.assertIn("use_native_audio", st.load_feature_flags(), "флаг зарезервирован в схеме")


class FretboardFlagTests(unittest.TestCase):
    def setUp(self):
        import ui.widgets.fretboard_widget as fbw

        self.fbw = fbw
        self._orig_supported = fbw.opengl_supported

    def tearDown(self):
        self.fbw.opengl_supported = self._orig_supported

    def test_flag_off_forces_software(self):
        self.fbw.opengl_supported = lambda: True  # GL как будто доступен
        w = self.fbw.create_fretboard(use_opengl=False)
        self.assertIs(type(w), self.fbw.FretboardWidget, "флаг выключен → софтверный QPainter")
        w.deleteLater()

    def test_flag_on_uses_gl_when_available(self):
        fbw = self.fbw
        created = {}

        class _FakeGL:
            def __init__(self, parent=None):
                created["gl"] = True

        orig_gl = fbw.FretboardGLWidget
        fbw.FretboardGLWidget = _FakeGL
        fbw.opengl_supported = lambda: True
        try:
            w = fbw.create_fretboard(use_opengl=True)
            self.assertTrue(created.get("gl"), "флаг включён + GL доступен → FretboardGLWidget")
            self.assertIsInstance(w, _FakeGL)
        finally:
            fbw.FretboardGLWidget = orig_gl

    def test_default_none_keeps_old_behaviour(self):
        self.fbw.opengl_supported = lambda: False
        w = self.fbw.create_fretboard()
        self.assertIs(type(w), self.fbw.FretboardWidget, "без флага — как раньше")
        w.deleteLater()

    def test_env_gps_no_opengl_wins_over_flag(self):
        fbw = self.fbw
        old_env = os.environ.get("GPS_NO_OPENGL")
        old_done, old_sup = fbw._GL_PROBE_DONE, fbw._GL_SUPPORTED
        os.environ["GPS_NO_OPENGL"] = "1"
        try:
            fbw._GL_PROBE_DONE = False
            fbw._GL_SUPPORTED = False
            self.assertFalse(fbw.opengl_supported(), "GPS_NO_OPENGL=1 → софт")
            w = fbw.create_fretboard(use_opengl=True)
            self.assertIs(type(w), fbw.FretboardWidget, "env приоритетнее флага")
            w.deleteLater()
        finally:
            fbw._GL_PROBE_DONE, fbw._GL_SUPPORTED = old_done, old_sup
            if old_env is None:
                os.environ.pop("GPS_NO_OPENGL", None)
            else:
                os.environ["GPS_NO_OPENGL"] = old_env


class RubberbandFlagTests(unittest.TestCase):
    def test_flag_off_disables_rubberband(self):
        import core.time_stretch as ts

        old_val, old_env = ts.RUBBERBAND_ENABLED, ts._RB_ENV_DISABLED
        try:
            ts._RB_ENV_DISABLED = False  # env GPS_RUBBERBAND не запрещает
            self.assertFalse(ts.apply_rubberband_feature_flag(False), "флаг False → audiotsm")
            self.assertFalse(ts.RUBBERBAND_ENABLED)
            self.assertTrue(ts.apply_rubberband_feature_flag(True), "флаг True → rubberband")
            self.assertTrue(ts.RUBBERBAND_ENABLED)
        finally:
            ts.RUBBERBAND_ENABLED, ts._RB_ENV_DISABLED = old_val, old_env

    def test_env_disabled_wins_over_flag(self):
        import core.time_stretch as ts

        old_val, old_env = ts.RUBBERBAND_ENABLED, ts._RB_ENV_DISABLED
        try:
            ts._RB_ENV_DISABLED = True  # как при GPS_RUBBERBAND=0
            self.assertFalse(
                ts.apply_rubberband_feature_flag(True),
                "env GPS_RUBBERBAND=0 приоритетнее флага",
            )
            self.assertFalse(ts.RUBBERBAND_ENABLED)
        finally:
            ts.RUBBERBAND_ENABLED, ts._RB_ENV_DISABLED = old_val, old_env


class SettingsDialogFeatureTests(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp(prefix="gps_ff_dlg_")
        self.storage = AppStorage(self.td)

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def _dialog(self) -> SettingsDialog:
        return SettingsDialog(self.storage, self.storage.load_audio_settings())

    def test_checkboxes_reflect_storage(self):
        self.storage.save_feature_flag("use_pyrubberband", False)
        dlg = self._dialog()
        self.assertTrue(dlg.chk_opengl.isChecked(), "use_opengl_fretboard по умолчанию true")
        self.assertFalse(dlg.chk_rubberband.isChecked(), "значение взято из settings.json")
        dlg.deleteLater()

    def test_apply_saves_flags(self):
        dlg = self._dialog()
        dlg.chk_opengl.setChecked(False)
        dlg.chk_rubberband.setChecked(False)
        dlg._on_apply()
        flags = self.storage.load_feature_flags()
        self.assertFalse(flags["use_opengl_fretboard"], "флаг OpenGL сохранён")
        self.assertFalse(flags["use_pyrubberband"], "флаг Rubber Band сохранён")
        dlg.deleteLater()

    def test_apply_keeps_other_settings(self):
        self.storage.save_ui_mode("training")
        dlg = self._dialog()
        dlg.chk_rubberband.setChecked(False)
        dlg._on_apply()
        self.assertEqual(self.storage.load_ui_mode(), "training", "остальные настройки не затёрты")
        dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()

