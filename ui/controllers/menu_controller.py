"""MenuController (v3.0.0): сборка меню MainWindow.

Вынесено из MainWindow: главное меню «⋯» и подменю «MP3 / оригинал»
(привязать/отвязать, сдвиг ±10 мс, редактор точек, сброс, авто-оценка сдвига).
Подменю «Отсчёт и разгон» строит CountInController.build_submenu.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QWidget,
    QWidgetAction,
)

from ui.icons import icon


class MenuController:
    """Строит и показывает меню окна (обычные QMenu, без QGraphicsEffect)."""

    def __init__(self, win) -> None:
        self.win = win

    # --- Главное меню ⋯ ---

    def show_main_menu(self) -> None:
        win = self.win
        L = win.lang
        menu = QMenu(win)

        a_guitar = menu.addAction(
            icon("guitar", "#ede9fe" if win.guitar_mode else "#f5eee6", 16),
            win._safe_tr("guitar_mode", "За гитарой (G)", "Guitar Mode (G)"),
        )
        a_guitar.setCheckable(True)
        a_guitar.setChecked(win.guitar_mode)
        a_guitar.triggered.connect(lambda checked: win.btn_guitar_mode.setChecked(checked))

        a_focus = menu.addAction(
            icon("maximize", "#10b981" if win.focus_mode else "#f5eee6", 16),
            win._safe_tr("focus_mode", "Режим фокуса (F11)", "Focus Mode (F11)"),
        )
        a_focus.setCheckable(True)
        a_focus.setChecked(win.focus_mode)
        a_focus.triggered.connect(win._set_focus_mode)

        menu.addSeparator()

        a_mixer = menu.addAction(
            icon("sliders", "#f5eee6", 16),
            win._safe_tr("btn_mixer", "Микшер", "Mixer"),
        )
        a_mixer.setCheckable(True)
        a_mixer.setChecked(win.mixer_panel.isVisible())
        a_mixer.toggled.connect(win.mixer_panel.setVisible)

        a_settings = menu.addAction(
            icon("settings", "#f5eee6", 16),
            "Звук и SoundFont…" if L == "ru" else "Audio & SoundFont…",
        )
        a_settings.triggered.connect(win._on_open_settings)

        a_lang = menu.addAction(
            icon("languages", "#f5eee6", 16),
            f"Язык: {'RU → EN' if L == 'ru' else 'EN → RU'}"
            if L == "ru"
            else f"Language: {'EN → RU' if L == 'en' else 'RU → EN'}",
        )
        a_lang.triggered.connect(win._on_toggle_language)

        menu.addSeparator()

        a_donate = menu.addAction(
            icon("heart", "#fb7185", 16),
            win._safe_tr("donate", "Поддержать проект", "Support project"),
        )
        a_donate.triggered.connect(win._on_open_donate_dialog)

        menu.exec(win.btn_main_menu.mapToGlobal(win.btn_main_menu.rect().bottomLeft()))

    # --- Подменю «MP3 / оригинал» (C1–C3.4) ---

    def build_mp3_submenu(self, menu):
        """Добавляет в меню «Звук и метроном» подменю «MP3 / оригинал» и возвращает его."""
        win = self.win
        L = win.lang
        mp3_menu = menu.addMenu(
            icon("music", "#f5eee6", 16),
            win._safe_tr("mp3_menu_title", "MP3 / оригинал", "MP3 / original"),
        )
        a_attach = mp3_menu.addAction(
            icon("upload", "#f5eee6", 16),
            win._safe_tr("mp3_menu_attach", "Привязать MP3…", "Attach MP3…"),
        )
        a_attach.triggered.connect(win._on_mp3_attach_dialog)
        a_detach = mp3_menu.addAction(
            icon("trash", "#fca5a5", 16),
            win._safe_tr("mp3_menu_detach", "Отвязать MP3", "Detach MP3"),
        )
        a_detach.triggered.connect(win._on_mp3_detach)
        mp3_menu.addSeparator()

        wa_mp3 = QWidgetAction(mp3_menu)
        m_box = QWidget()
        mbl = QHBoxLayout(m_box)
        mbl.setContentsMargins(14, 4, 14, 4)
        mbl.setSpacing(6)
        lbl_mp3 = QLabel()
        mbl.addWidget(lbl_mp3)

        def _refresh_mp3_label() -> None:
            base = win._safe_tr("mp3_offset_lbl", "Сдвиг MP3", "MP3 offset")
            if L == "ru":
                lbl_mp3.setText(f"{base}: {win.mp3_offset_ms:+d} мс")
            else:
                lbl_mp3.setText(f"{base}: {win.mp3_offset_ms:+d} ms")

        _refresh_mp3_label()
        for delta, text in ((-10, "-10"), (10, "+10")):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(
                lambda _=False, d=delta: (win._change_mp3_offset(d), _refresh_mp3_label())
            )
            mbl.addWidget(b)
        wa_mp3.setDefaultWidget(m_box)
        mp3_menu.addAction(wa_mp3)

        # C2: редактор опорных точек синхронизации
        mp3_menu.addSeparator()
        a_sync_edit = mp3_menu.addAction(
            icon("sliders", "#10b981" if win.sync_edit_mode else "#f5eee6", 16),
            win._safe_tr(
                "sync_menu_toggle",
                "Редактировать точки синхронизации",
                "Edit sync points",
            ),
        )
        a_sync_edit.setCheckable(True)
        a_sync_edit.setChecked(bool(win.sync_edit_mode))
        a_sync_edit.triggered.connect(win._on_toggle_sync_edit_mode)
        a_sync_reset = mp3_menu.addAction(
            icon("rotate-ccw", "#f5eee6", 16),
            win._safe_tr(
                "sync_menu_reset",
                "Сбросить точки синхронизации",
                "Reset sync points",
            ),
        )
        a_sync_reset.triggered.connect(lambda _=False: win._on_reset_sync_points())
        # C3.3: авто-оценка начального сдвига mp3_offset_ms по пикам атак
        a_auto_offset = mp3_menu.addAction(
            icon("target", "#10b981", 16),
            win._safe_tr(
                "sync_auto_offset", "Авто-оценка сдвига MP3", "Auto-estimate MP3 offset"
            ),
        )
        a_auto_offset.setToolTip(
            win._safe_tr(
                "sync_auto_offset_hint",
                "Найти сдвиг по пикам атак (±15 с)",
                "Align by attack peaks (±15 s)",
            )
        )
        a_auto_offset.triggered.connect(lambda _=False: win._on_auto_align_mp3())
        return mp3_menu

    # --- Подменю «Feedback Mode» (E2, v3.0.0) ---

    def build_feedback_submenu(self, menu):
        """Подменю «Обратная связь»: вкл/выкл, режим анализа, допуск, задержка анализа."""
        win = self.win
        fb_menu = menu.addMenu(
            icon("mic", "#fb7185" if getattr(win, "feedback_enabled", False) else "#f5eee6", 16),
            win._safe_tr("feedback_mode", "Режим обратной связи (Feedback)", "Feedback Mode"),
        )
        a_fb = fb_menu.addAction(
            win._safe_tr("feedback_mode", "Режим обратной связи (Feedback)", "Feedback Mode")
        )
        a_fb.setCheckable(True)
        a_fb.setChecked(bool(getattr(win, "feedback_enabled", False)))
        a_fb.triggered.connect(win._on_feedback_toggled)
        fb_menu.addSeparator()

        analysis_menu = fb_menu.addMenu(
            win._safe_tr("feedback_analysis", "Режим анализа", "Analysis mode")
        )
        group = QActionGroup(analysis_menu)
        group.setExclusive(True)
        for key, ru, en, mode_val in (
            ("feedback_mode_auto", "Режим анализа: Авто", "Analysis mode: Auto", "auto"),
            ("feedback_mode_mono", "Режим анализа: Моно", "Analysis mode: Mono", "mono"),
            ("feedback_mode_chord", "Режим анализа: Аккорды", "Analysis mode: Chords", "chord"),
        ):
            act = analysis_menu.addAction(win._safe_tr(key, ru, en))
            act.setCheckable(True)
            act.setChecked(str(getattr(win, "feedback_mode", "auto")) == mode_val)
            group.addAction(act)
            act.triggered.connect(lambda _=False, mv=mode_val: win._on_feedback_mode_selected(mv))

        tol_menu = fb_menu.addMenu(
            win._safe_tr("feedback_tolerance", "Допуск вариаций", "Variation tolerance")
        )
        group2 = QActionGroup(tol_menu)
        group2.setExclusive(True)
        for key, ru, en, ms in (
            ("feedback_tolerance_50", "Допуск: 50 мс", "Tolerance: 50 ms", 50),
            ("feedback_tolerance_100", "Допуск: 100 мс", "Tolerance: 100 ms", 100),
            ("feedback_tolerance_150", "Допуск: 150 мс", "Tolerance: 150 ms", 150),
        ):
            act = tol_menu.addAction(win._safe_tr(key, ru, en))
            act.setCheckable(True)
            act.setChecked(int(getattr(win, "feedback_tolerance_ms", 50)) == ms)
            group2.addAction(act)
            act.triggered.connect(lambda _=False, v=ms: win._on_feedback_tolerance_selected(v))

        delay_menu = fb_menu.addMenu(
            win._safe_tr("feedback_delay", "Задержка анализа", "Analysis delay")
        )
        group3 = QActionGroup(delay_menu)
        group3.setExclusive(True)
        for key, ru, en, sec in (
            ("feedback_delay_2", "Задержка: 2 с", "Delay: 2 s", 2),
            ("feedback_delay_4", "Задержка: 4 с", "Delay: 4 s", 4),
            ("feedback_delay_8", "Задержка: 8 с", "Delay: 8 s", 8),
        ):
            act = delay_menu.addAction(win._safe_tr(key, ru, en))
            act.setCheckable(True)
            act.setChecked(abs(float(getattr(win, "feedback_chunk_seconds", 2.0)) - sec) < 0.01)
            group3.addAction(act)
            act.triggered.connect(lambda _=False, v=sec: win._on_feedback_chunk_selected(v))

        # E2 (v3.0.0): Wait Mode (пошаговый режим) + таймаут ожидания
        fb_menu.addSeparator()
        a_wait = fb_menu.addAction(
            win._safe_tr("wait_mode", "Пошаговый режим (Wait Mode)", "Wait Mode")
        )
        a_wait.setCheckable(True)
        a_wait.setChecked(bool(getattr(win, "wait_mode", False)))
        a_wait.triggered.connect(win._on_wait_mode_toggled)

        wt_menu = fb_menu.addMenu(
            win._safe_tr("wait_mode_timeout", "Таймаут ожидания", "Wait timeout")
        )
        group4 = QActionGroup(wt_menu)
        group4.setExclusive(True)
        for key, ru, en, sec in (
            ("wait_mode_timeout_3", "Таймаут: 3 с", "Timeout: 3 s", 3),
            ("wait_mode_timeout_5", "Таймаут: 5 с", "Timeout: 5 s", 5),
            ("wait_mode_timeout_10", "Таймаут: 10 с", "Timeout: 10 s", 10),
        ):
            act = wt_menu.addAction(win._safe_tr(key, ru, en))
            act.setCheckable(True)
            act.setChecked(abs(float(getattr(win, "wait_timeout_sec", 5.0)) - sec) < 0.01)
            group4.addAction(act)
            act.triggered.connect(lambda _=False, v=sec: win._on_wait_timeout_selected(v))
        return fb_menu
