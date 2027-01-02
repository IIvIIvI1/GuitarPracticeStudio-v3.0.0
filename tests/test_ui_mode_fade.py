"""v3.0.1: тесты fade-перехода между режимами интерфейса (fade 150–200 мс).

Окно MainWindow целиком не создаётся (нужен реальный звук и SF2), поэтому методы
проверяются на QWidget-носителе с настоящими виджетами в offscreen-режиме.
Реальное ожидание 180 мс не нужно: проверяется факт создания/запуска анимации,
применение режима в пике fade и снятие оверлея в конце/при повторном переключении.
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

from PySide6.QtCore import QAbstractAnimation
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QFrame, QLabel, QPushButton, QWidget

from storage.app_storage import AppStorage
from ui.controllers import FocusController
from ui.main_window import MainWindow, UiModeFadeOverlay

_app = QApplication.instance() or QApplication([])


class _MixerStub(QFrame):
    """Микшер с карточками MP3 и транспонирования."""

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

    def set_feedback_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)

    def clear_feedback_results(self) -> None:
        pass


class _ScaleStub(QFrame):
    """Шкала «Раньше / Точно / Позже»."""

    def __init__(self) -> None:
        super().__init__()

    def clear(self) -> None:
        pass


class _FadeHost(QWidget):
    """QWidget-носитель: настоящие виджеты + методы MainWindow, без звука и SF2."""

    def __init__(self) -> None:
        super().__init__()
        self.lang = "ru"
        self.focus_mode = False
        self._focus_saved_vis: dict = {}
        self.bottom_dock = QFrame(self)
        self.bottom_dock.show()
        self.mode_group = QFrame(self)
        self.mode_group.show()
        self.minimap = QFrame(self)
        self.minimap.show()
        self.minimap_zoom = QFrame(self)
        self.minimap_zoom.hide()
        self.minimap_scroll = QFrame(self)
        self.minimap_scroll.hide()
        self.sync_banner = QFrame(self)
        self.sync_banner.hide()
        self.warn_banner = QFrame(self)
        self.warn_banner.hide()
        self.chord_diagram = QFrame(self)
        self.chord_diagram.show()
        self.sync_shift_panel = QFrame(self)
        self.sync_shift_panel.hide()
        self.mixer_panel = _MixerStub()
        self.mixer_panel.show()
        self.scrolltrack = _FeedbackStub()
        self.fretboard = _FeedbackStub()
        self.feedback_scale = _ScaleStub()
        self.feedback_scale.hide()
        self.ui_mode = "analysis"
        self._ui_mode_tips_seen: list = []
        self._ui_fade_overlay = None
        self._ui_fade_animation = None
        self._ui_fade_state = None
        self._mode_buttons = {}
        for key in ("analysis", "sync", "training"):
            btn = QPushButton(self)
            btn.setCheckable(True)
            self._mode_buttons[key] = btn
        self.td = tempfile.mkdtemp(prefix="gps_fade_")
        self.storage = AppStorage(self.td)
        self.focus_ctrl = FocusController(self)
        self.status_info_lbl = QLabel("")
        self.track_mix_mode = 0
        self.metro_mode_idx = 0
        self.count_in_bars = 1
        self.count_in_loop_mode = "first"
        self.listen_play_mode = False
        self.sync_offset_ms = 0
        self.resize(900, 600)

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
    _start_ui_mode_fade = MainWindow._start_ui_mode_fade
    _finish_ui_mode_fade = MainWindow._finish_ui_mode_fade
    _stop_ui_mode_fade = MainWindow._stop_ui_mode_fade
    UI_MODE_FADE_MS = MainWindow.UI_MODE_FADE_MS


class UiModeFadeTests(unittest.TestCase):
    """Fade-переход между режимами: 150–200 мс, только по пользовательскому действию."""

    def setUp(self):
        self.host = _FadeHost()
        self.host.show()  # окно на экране (offscreen) — fade разрешён
        _app.processEvents()

    def tearDown(self):
        try:
            self.host._stop_ui_mode_fade()
        except Exception:
            pass
        self.host.close()
        shutil.rmtree(self.host.td, ignore_errors=True)

    def test_animate_true_starts_overlay_and_animation(self):
        self.host.set_ui_mode("sync", save=False, show_tip=False, animate=True)
        overlay = self.host._ui_fade_overlay
        self.assertIsInstance(overlay, UiModeFadeOverlay, "оверлей fade создан")
        self.assertTrue(overlay.isVisible(), "оверлей показан поверх окна")
        anim = self.host._ui_fade_animation
        self.assertIsNotNone(anim, "QPropertyAnimation создана")
        self.assertTrue(150 <= anim.duration() <= 200, "длительность 150–200 мс")
        self.assertEqual(anim.duration(), self.host.UI_MODE_FADE_MS)
        self.assertEqual(anim.state(), QAbstractAnimation.Running, "анимация запущена")
        self.assertEqual(overlay.geometry(), self.host.rect(), "оверлей на всё окно")
        self.assertEqual(
            self.host.ui_mode, "analysis",
            "видимость переключается в пике fade, а не мгновенно",
        )

    def test_animate_false_switches_instantly_without_overlay(self):
        self.host.set_ui_mode("sync", save=False, show_tip=False)
        self.assertIsNone(self.host._ui_fade_overlay, "без animate оверлей не создаётся")
        self.assertIsNone(self.host._ui_fade_animation)
        self.assertEqual(self.host.ui_mode, "sync")
        self.assertFalse(self.host.sync_banner.isHidden(), "видимость применена сразу")

    def test_peak_commits_mode_and_finish_removes_overlay(self):
        self.host.set_ui_mode("training", save=False, show_tip=False, animate=True)
        anim = self.host._ui_fade_animation
        anim.setCurrentTime(int(anim.duration() * 0.50))  # пик fade пройден
        self.assertEqual(self.host.ui_mode, "training", "в пике режим применён")
        self.assertFalse(self.host.feedback_scale.isHidden(), "фидбек «Тренировки» включён")
        self.host._finish_ui_mode_fade()
        self.assertIsNone(self.host._ui_fade_overlay, "в конце перехода оверлей снят")
        self.assertIsNone(self.host._ui_fade_animation)

    def test_quick_second_switch_replaces_overlay(self):
        self.host.set_ui_mode("sync", save=False, show_tip=False, animate=True)
        first = self.host._ui_fade_overlay
        self.host.set_ui_mode("training", save=False, show_tip=False, animate=True)
        second = self.host._ui_fade_overlay
        self.assertIsNotNone(second)
        self.assertIsNot(second, first, "предыдущий оверлей заменён новым")
        self.assertTrue(first.isHidden(), "старый оверлей снят, а не висит поверх")
        visible = [o for o in self.host.findChildren(UiModeFadeOverlay) if o.isVisible()]
        self.assertEqual(len(visible), 1, "одновременно виден ровно один оверлей")
        anim = self.host._ui_fade_animation
        anim.setCurrentTime(int(anim.duration() * 0.50))
        self.assertEqual(self.host.ui_mode, "training", "применён последний выбранный режим")

    def test_same_mode_click_has_no_fade(self):
        self.host.set_ui_mode("analysis", save=False, show_tip=False, animate=True)
        self.assertIsNone(self.host._ui_fade_overlay, "клик по активному режиму — без fade")
        self.assertIsNone(self.host._ui_fade_animation)

    def test_hidden_window_switches_without_fade(self):
        hidden = _FadeHost()  # окно ещё не показано (старт приложения)
        hidden.set_ui_mode("sync", save=False, show_tip=False, animate=True)
        self.assertIsNone(hidden._ui_fade_overlay, "на скрытом окне fade не запускается")
        self.assertEqual(hidden.ui_mode, "sync", "режим применён сразу")
        shutil.rmtree(hidden.td, ignore_errors=True)

    def test_overlay_paints_alpha_and_clamps(self):
        ov = UiModeFadeOverlay()
        ov.resize(64, 48)
        ov.set_fade_alpha(128)
        self.assertEqual(ov.fade_alpha(), 128)
        pix = QPixmap(64, 48)
        ov.render(pix)  # paintEvent не должен бросать исключений
        ov.set_fade_alpha(999)
        self.assertEqual(ov.fade_alpha(), 255, "alpha ограничен 255")
        ov.set_fade_alpha(-5)
        self.assertEqual(ov.fade_alpha(), 0, "alpha ограничен 0")
        ov.deleteLater()

    def test_no_graphics_effect_no_grab_no_timer(self):
        src = inspect.getsource(MainWindow._start_ui_mode_fade)
        self.assertIn("QPropertyAnimation(", src, "анимация через QPropertyAnimation")
        self.assertNotIn("QGraphicsEffect(", src, "QGraphicsEffect запрещён (бюджет 60 FPS)")
        self.assertNotIn(".grab(", src, "без снимка окна (grab)")
        self.assertNotIn("QTimer(", src, "новых QTimer не создаём")
        self.assertNotIn("_ui_timer", src, "мастер-тикер 60 Гц не трогаем")
        self.assertNotIn("QGraphicsEffect(", inspect.getsource(UiModeFadeOverlay),
                         "оверлей рисует сам, без QGraphicsEffect")

    def test_user_handlers_pass_animate_and_startup_does_not(self):
        init_src = inspect.getsource(MainWindow.__init__)
        self.assertIn(
            "set_ui_mode(self.ui_mode, save=False, show_tip=False)", init_src,
            "старт приложения — без animate",
        )
        self.assertIn("animate=True", init_src, "Ctrl+1/2/3 переключают режим с fade")
        build_src = inspect.getsource(MainWindow._build_ui)
        self.assertIn("animate=True", build_src, "кнопки режимов в шапке — с fade")


if __name__ == "__main__":
    unittest.main()
