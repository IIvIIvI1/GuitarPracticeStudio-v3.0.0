"""C2 (вариант A): тесты режима фокуса (F11 / Esc) и единой терминологии отсчёта.

Окно MainWindow целиком не создаётся (нужен реальный звук и SF2), поэтому
методы проверяются на «носителе» с настоящими QFrame/QLabel в offscreen-режиме.

Вариант A: в фокусе транспорт (bottom_dock) ОСТАЁТСЯ, а скрываются мини-карта,
переключатель режимов и карточки. При выходе видимость возвращается по текущему ui_mode.
"""

import inspect
import os
import shutil
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QButtonGroup, QFrame, QLabel, QPushButton

from storage.app_storage import AppStorage
from ui.controllers import FocusController
from ui.i18n import STRINGS
from ui.main_window import MainWindow

_app = QApplication.instance() or QApplication([])


class _MixerStub(QFrame):
    """Микшер с карточками MP3 и транспонирования (для проверки видимости)."""

    def __init__(self) -> None:
        super().__init__()
        self._mp3_card = QFrame(self)
        self._pitch_card = QFrame(self)
        self._mp3_card.hide()


class _FeedbackStub(QFrame):
    """Дорожка/гриф: запоминает, включён ли оверлей ошибок."""

    def __init__(self) -> None:
        super().__init__()
        self.enabled = None
        self.cleared = 0

    def set_feedback_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def clear_feedback_results(self) -> None:
        self.cleared += 1


class _ScaleStub(QFrame):
    """Шкала «Раньше / Точно / Позже»."""

    def __init__(self) -> None:
        super().__init__()
        self.cleared = 0

    def clear(self) -> None:
        self.cleared += 1


class _FocusHost:
    """Носитель полей фокуса/режимов/статус-бара — без звука, SF2 и окна."""

    def __init__(self, lang: str = "ru") -> None:
        self.lang = lang
        self.focus_mode = False
        self._focus_saved_vis: dict = {}
        # транспорт: в фокусе ОСТАЁТСЯ видимым (вариант A)
        self.bottom_dock = QFrame()
        self.bottom_dock.show()
        # то, что фокус скрывает
        self.mode_group = QFrame()
        self.mode_group.show()
        self.minimap = QFrame()
        self.minimap.show()
        self.minimap_zoom = QFrame()
        self.minimap_zoom.hide()
        self.minimap_scroll = QFrame()
        self.minimap_scroll.hide()
        self.sync_banner = QFrame()
        self.sync_banner.hide()
        self.warn_banner = QFrame()
        self.warn_banner.hide()
        self.chord_diagram = QFrame()
        self.chord_diagram.show()
        self.sync_shift_panel = QFrame()
        self.sync_shift_panel.hide()
        self.mixer_panel = _MixerStub()
        self.mixer_panel.show()
        # фидбек (виден только в «Тренировке»)
        self.scrolltrack = _FeedbackStub()
        self.fretboard = _FeedbackStub()
        self.feedback_scale = _ScaleStub()
        self.feedback_scale.hide()
        # режим интерфейса + хранилище (settings.json во временной папке)
        self.ui_mode = "analysis"
        self._ui_mode_tips_seen: list = []
        self._btn_group = QButtonGroup()
        self._btn_group.setExclusive(True)
        self._mode_buttons = {}
        for key in ("analysis", "sync", "training"):
            btn = QPushButton()
            btn.setCheckable(True)
            self._btn_group.addButton(btn)
            self._mode_buttons[key] = btn
        self.td = tempfile.mkdtemp(prefix="gps_focus_")
        self.storage = AppStorage(self.td)
        self.focus_ctrl = FocusController(self)
        # поля статус-бара
        self.status_info_lbl = QLabel("")
        self.track_mix_mode = 0
        self.metro_mode_idx = 0
        self.count_in_bars = 1
        self.count_in_loop_mode = "first"
        self.listen_play_mode = False
        self.sync_offset_ms = 0

    _clean_btn_text = staticmethod(MainWindow._clean_btn_text)
    _safe_tr = MainWindow._safe_tr
    _count_in_suffix = MainWindow._count_in_suffix
    _update_mix_summary = MainWindow._update_mix_summary
    _set_focus_mode = MainWindow._set_focus_mode
    _toggle_focus_mode = MainWindow._toggle_focus_mode
    _exit_focus_mode = MainWindow._exit_focus_mode
    _handle_focus_hotkey = MainWindow._handle_focus_hotkey
    _set_feedback_overlays = MainWindow._set_feedback_overlays
    _apply_mode_texts = MainWindow._apply_mode_texts
    current_ui_mode = MainWindow.current_ui_mode
    set_ui_mode = MainWindow.set_ui_mode
    _apply_ui_mode = MainWindow._apply_ui_mode
    _maybe_show_mode_tip = MainWindow._maybe_show_mode_tip


class FocusModeTests(unittest.TestCase):
    """C2 (вариант A): F11 скрывает мини-карту и карточки, транспорт остаётся."""

    def setUp(self):
        self.host = _FocusHost()
        self.dock = self.host.bottom_dock

    def tearDown(self):
        shutil.rmtree(self.host.td, ignore_errors=True)

    def test_f11_keeps_transport_and_hides_cards(self):
        self.assertFalse(self.dock.isHidden(), "док изначально видим")
        self.assertTrue(self.host._handle_focus_hotkey(Qt.Key_F11, False))
        self.assertTrue(self.host.focus_mode)
        self.assertFalse(self.dock.isHidden(), "транспорт (bottom_dock) в фокусе ОСТАЁТСЯ")
        for name in ("mode_group", "minimap", "chord_diagram", "mixer_panel"):
            self.assertTrue(getattr(self.host, name).isHidden(), f"F11 скрывает {name}")

    def test_f11_hides_secondary_panels(self):
        # панели, скрытые по умолчанию, фокус тоже держит скрытыми
        self.host.sync_banner.show()
        self.host.warn_banner.show()
        self.host.minimap_zoom.show()
        self.host.minimap_scroll.show()
        self.host.sync_shift_panel.show()
        self.host._set_focus_mode(True)
        for name in (
            "sync_banner",
            "warn_banner",
            "minimap_zoom",
            "minimap_scroll",
            "sync_shift_panel",
        ):
            self.assertTrue(getattr(self.host, name).isHidden(), f"F11 скрывает {name}")
        self.assertFalse(self.dock.isHidden())

    def test_second_f11_restores_analysis_visibility(self):
        self.host.set_ui_mode("analysis", save=False, show_tip=False)
        self.host._set_focus_mode(True)
        self.assertTrue(self.host.minimap.isHidden())
        self.assertTrue(self.host._handle_focus_hotkey(Qt.Key_F11, False))
        self.assertFalse(self.host.focus_mode)
        self.assertFalse(self.host.minimap.isHidden(), "мини-карта вернулась")
        self.assertFalse(self.host.mode_group.isHidden(), "переключатель режимов вернулся")
        self.assertFalse(self.host.chord_diagram.isHidden(), "в «Разборе» карточка аккордов видна")
        self.assertTrue(self.host.mixer_panel._mp3_card.isHidden(), "в «Разборе» mp3_card скрыт")
        self.assertTrue(self.host.feedback_scale.isHidden(), "в «Разборе» фидбек выключен")
        self.assertFalse(self.dock.isHidden(), "транспорт остаётся видимым")

    def test_transport_not_in_focus_hide_list(self):
        self.assertNotIn("bottom_dock", FocusController.HIDE_ATTRS)

    def test_esc_ignored_when_focus_inactive(self):
        self.assertFalse(
            self.host._handle_focus_hotkey(Qt.Key_Escape, False),
            "Esc без фокуса уходит в штатную обработку (стоп/сброс выделения)",
        )
        self.assertFalse(self.host.focus_mode)
        self.assertFalse(self.dock.isHidden())
        self.assertFalse(self.host.minimap.isHidden())

    def test_esc_exits_only_active_focus(self):
        self.host._set_focus_mode(True)
        self.assertTrue(self.host.minimap.isHidden())
        self.assertTrue(self.host._handle_focus_hotkey(Qt.Key_Escape, False))
        self.assertFalse(self.host.focus_mode)
        self.assertFalse(self.host.minimap.isHidden())
        self.assertFalse(self.dock.isHidden())

    def test_key_autorepeat_ignored(self):
        self.assertFalse(self.host._handle_focus_hotkey(Qt.Key_F11, True))
        self.assertFalse(self.host.focus_mode)
        self.assertFalse(self.dock.isHidden())
        self.assertFalse(self.host.minimap.isHidden())

    def test_status_bar_shows_focus_hint(self):
        self.host._set_focus_mode(True)
        self.assertIn("Фокус", self.host.status_info_lbl.text())
        self.host._set_focus_mode(False)
        self.assertNotIn("Фокус", self.host.status_info_lbl.text())

    def test_menu_has_focus_action(self):
        src = inspect.getsource(MainWindow._on_show_main_menu)
        self.assertIn("focus_mode", src, "пункт меню берёт текст из i18n-ключа focus_mode")
        self.assertIn('icon("maximize"', src, "у пункта меню иконка maximize")
        self.assertIn("_set_focus_mode", src, "пункт меню переключает режим фокуса")

    def test_eventfilter_guards_popups_and_dialogs(self):
        src = inspect.getsource(MainWindow.eventFilter)
        self.assertIn("_handle_focus_hotkey", src)
        self.assertIn("activePopupWidget", src, "открытое меню не перехватывается")
        self.assertIn("activeModalWidget", src, "открытый диалог не перехватывается")
        self.assertLess(
            src.index("_handle_focus_hotkey"),
            src.index("Qt.Key_Space"),
            "F11/Esc фокуса обрабатываются раньше остальных горячих клавиш",
        )

    def test_build_ui_stores_bottom_dock(self):
        self.assertIn("self.bottom_dock = dock", inspect.getsource(MainWindow._build_ui))
        self.assertIn("self.focus_mode: bool = False", inspect.getsource(MainWindow.__init__))


    def test_exit_restores_sync_mode_visibility(self):
        self.host.set_ui_mode("sync", save=False, show_tip=False)
        self.assertFalse(self.host.minimap_zoom.isHidden())
        self.assertFalse(self.host.sync_banner.isHidden())
        self.assertFalse(self.host.mixer_panel._mp3_card.isHidden())
        self.assertTrue(self.host.chord_diagram.isHidden())

        self.host._set_focus_mode(True)
        self.assertTrue(self.host.minimap_zoom.isHidden())
        self.assertFalse(
            self.host.mixer_panel._mp3_card.isVisible(),
            "в фокусе карточка MP3 не видна (микшер скрыт целиком)",
        )
        self.assertTrue(self.host.mode_group.isHidden())

        self.host._set_focus_mode(False)
        self.assertFalse(self.host.minimap_zoom.isHidden(), "в «Синхронизации» зум вернулся")
        self.assertFalse(self.host.sync_banner.isHidden(), "в «Синхронизации» баннер вернулся")
        self.assertFalse(
            self.host.mixer_panel._mp3_card.isHidden(),
            "в «Синхронизации» карточка MP3 вернулась",
        )
        self.assertTrue(self.host.chord_diagram.isHidden(), "в «Синхронизации» аккорды скрыты")
        self.assertFalse(self.dock.isHidden())

    def test_exit_restores_training_mode_visibility(self):
        self.host.set_ui_mode("training", save=False, show_tip=False)
        self.assertFalse(self.host.feedback_scale.isHidden(), "в «Тренировке» шкала видна")
        self.assertIs(self.host.fretboard.enabled, True, "кольца на грифе включены")
        self.assertIs(self.host.scrolltrack.enabled, True, "оверлей на табах включён")

        self.host._set_focus_mode(True)
        self.assertTrue(self.host.mode_group.isHidden())
        self.assertTrue(self.host.minimap.isHidden())

        self.host._set_focus_mode(False)
        self.assertFalse(self.host.feedback_scale.isHidden(), "в «Тренировке» шкала вернулась")
        self.assertIs(self.host.fretboard.enabled, True, "кольца на грифе снова включены")
        self.assertTrue(self.host.mixer_panel._mp3_card.isHidden(), "mp3_card в «Тренировке» скрыт")
        self.assertTrue(self.host.chord_diagram.isHidden(), "аккорды в «Тренировке» скрыты")
        self.assertFalse(self.dock.isHidden())

    def test_mode_switch_inside_focus_keeps_cards_hidden(self):
        self.host.set_ui_mode("analysis", save=False, show_tip=False)
        self.host._set_focus_mode(True)
        self.host.set_ui_mode("sync", save=False, show_tip=False)
        self.assertTrue(self.host.focus_mode)
        self.assertTrue(self.host.minimap_zoom.isHidden(), "в фокусе зум остаётся скрыт")
        self.assertFalse(
            self.host.mixer_panel._mp3_card.isVisible(),
            "в фокусе mp3_card не виден (микшер скрыт целиком)",
        )
        self.assertTrue(self.host.sync_banner.isHidden(), "в фокусе баннер скрыт")
        self.assertTrue(self.host.minimap.isHidden(), "в фокусе мини-карта скрыта")
        self.assertFalse(self.dock.isHidden(), "транспорт остаётся")

        self.host._set_focus_mode(False)
        self.assertFalse(self.host.minimap_zoom.isHidden(), "после выхода — видимость по sync")
        self.assertFalse(self.host.mixer_panel._mp3_card.isHidden())
        self.assertFalse(self.host.minimap.isHidden())

    def test_widgets_hidden_not_destroyed(self):
        minimap = self.host.minimap
        self.host._set_focus_mode(True)
        self.host._set_focus_mode(False)
        self.assertIs(self.host.minimap, minimap, "виджет мини-карты не пересоздаётся")
        self.assertIs(self.host.bottom_dock, self.dock, "виджет дока не пересоздаётся")
        self.assertIsNone(minimap.parent(), "родитель/владелец не меняется")


class FocusI18nTests(unittest.TestCase):
    """B5.5: ключи режима фокуса есть в ru и en, без raw-ключей."""

    def test_focus_keys_in_ru_and_en(self):
        for key in ("focus_mode", "focus_hint"):
            for lang in ("ru", "en"):
                val = STRINGS[lang].get(key, "")
                self.assertTrue(val, f"{key} пуст в {lang}")
                self.assertNotEqual(val, key, f"{key} — raw-ключ в {lang}")


class CountInTerminologyTests(unittest.TestCase):
    """B5.5: устаревшая приписка «(+N)» заменена единой терминологией отсчёта."""

    def test_suffix_ru_en_and_off(self):
        self.assertEqual(_FocusHost(lang="ru")._count_in_suffix(), " · Отсчёт: 1 такт")
        self.assertEqual(_FocusHost(lang="en")._count_in_suffix(), " · Count-in: 1 bar")

        off = _FocusHost()
        off.count_in_loop_mode = "off"
        self.assertEqual(off._count_in_suffix(), "")

        zero = _FocusHost()
        zero.count_in_bars = 0
        self.assertEqual(zero._count_in_suffix(), "")

    def test_loop_status_has_no_legacy_plus_suffix(self):
        src = inspect.getsource(MainWindow._sync_minimap_loop_visuals)
        self.assertNotIn("(+{", src, "устаревшая приписка «(+N)» удалена")
        self.assertIn("_count_in_suffix", src, "статус петли использует единую терминологию")


if __name__ == "__main__":
    unittest.main()
