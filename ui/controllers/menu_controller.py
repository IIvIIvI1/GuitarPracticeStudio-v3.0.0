"""MenuController (v3.0.0): сборка меню MainWindow.

Вынесено из MainWindow:
  * главное меню «⋯» (редкие пункты: «За гитарой», фокус, микшер, звук/SoundFont,
    язык, поддержка проекта);
  * «Учитель» (Фаза 2) — Feedback Mode, Wait Mode, допуск, таймаут, режим анализа;
  * «Синхронизация MP3» (Фаза 2) — привязать/отвязать, сдвиг ±10 мс, точки, сброс,
    авто-оценка сдвига;
  * «Вид» (Фаза 2) — режим фокуса, зум мини-карты, скроллбар, режим новичка.
Подменю «Отсчёт и разгон» строит CountInController.build_submenu.
Старые build_mp3_submenu / build_feedback_submenu оставлены для совместимости.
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

        # v3.0.1: экспорт в WAV (петля A-B или вся песня)
        a_export = menu.addAction(
            icon("download", "#f5eee6", 16),
            win._safe_tr("export_menu", "Экспортировать в WAV…", "Export to WAV…"),
        )
        a_export.triggered.connect(win._on_export_audio)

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

    # --- v3.0.0 (Фаза 2): подменю верхнего уровня «Учитель», «Синхронизация MP3», «Вид» ---

    def build_mp3_sync_submenu(self, menu):
        """Добавляет подменю верхнего уровня «Синхронизация MP3» и возвращает его."""
        win = self.win
        sync_menu = menu.addMenu(
            icon("music", "#f5eee6", 16),
            win._safe_tr("menu_mp3_sync", "Синхронизация MP3", "MP3 sync"),
        )
        self._fill_mp3_actions(sync_menu)
        return sync_menu

    def build_teacher_submenu(self, menu):
        """Добавляет подменю верхнего уровня «Учитель» (Feedback Mode + Wait Mode)."""
        win = self.win
        teacher = menu.addMenu(
            icon("mic", "#fb7185" if getattr(win, "feedback_enabled", False) else "#f5eee6", 16),
            win._safe_tr("menu_teacher", "Учитель", "Teacher"),
        )
        self._fill_feedback_actions(teacher)
        return teacher

    def build_view_submenu(self, menu, simple: bool = False):
        """Добавляет подменю «Вид»: фокус, зум мини-карты, скроллбар, режим новичка.

        simple=True (режим новичка) — только «Режим фокуса» и «Режим новичка»,
        чтобы пользователь всегда мог выйти из режима новичка.
        """
        win = self.win
        view = menu.addMenu(
            icon("maximize", "#f5eee6", 16),
            win._safe_tr("menu_view", "Вид", "View"),
        )
        a_focus = view.addAction(
            icon("maximize", "#10b981" if win.focus_mode else "#f5eee6", 16),
            win._safe_tr("focus_mode", "Режим фокуса (F11)", "Focus Mode (F11)"),
        )
        a_focus.setCheckable(True)
        a_focus.setChecked(bool(win.focus_mode))
        a_focus.triggered.connect(win._set_focus_mode)

        if not simple:
            zoom_menu = view.addMenu(
                win._safe_tr("view_zoom_minimap", "Зум мини-карты", "Minimap zoom")
            )
            z_group = QActionGroup(zoom_menu)
            z_group.setExclusive(True)
            try:
                current_level = int(win.minimap.zoom_level())
            except Exception:
                current_level = 1
            for lvl in (1, 2, 4):
                act = zoom_menu.addAction(f"{lvl}x")
                act.setCheckable(True)
                act.setChecked(current_level == lvl)
                z_group.addAction(act)
                act.triggered.connect(lambda _=False, l=lvl: win._on_zoom_bar_changed(int(l)))

            # v3.0.0: горизонтальный зум табов (3 / 2 / 1 / 0.5 такта на всю ширину)
            tabs_zoom = view.addMenu(
                win._safe_tr("tab_zoom_label", "Зум табов", "Tab zoom")
            )
            t_group = QActionGroup(tabs_zoom)
            t_group.setExclusive(True)
            try:
                cur_bars = float(getattr(win, "tab_zoom_bars", 3.0))
            except Exception:
                cur_bars = 3.0
            for bars, key, ru, en in (
                (3.0, "tab_zoom_3bars", "3 такта", "3 bars"),
                (2.0, "tab_zoom_2bars", "2 такта", "2 bars"),
                (1.0, "tab_zoom_fit_bar", "1 такт на весь экран", "1 bar on full width"),
                (0.5, "tab_zoom_halfbar", "0.5 такта", "0.5 bar"),
            ):
                act = tabs_zoom.addAction(win._safe_tr(key, ru, en))
                act.setCheckable(True)
                act.setChecked(abs(cur_bars - bars) < 0.01)
                if abs(bars - 1.0) < 0.01:
                    act.setToolTip(
                        win._safe_tr(
                            "tab_zoom_1bar_hint",
                            "Один такт целиком: ноты раздвинуты, флажки техник не налезают",
                            "One full bar: notes spread out, technique badges never overlap",
                        )
                    )
                t_group.addAction(act)
                act.triggered.connect(
                    lambda _=False, b=bars: win._set_tab_zoom_bars(float(b))
                )

            a_scroll = view.addAction(
                win._safe_tr("view_minimap_scroll", "Скроллбар мини-карты", "Minimap scrollbar")
            )
            a_scroll.setCheckable(True)
            scroll = getattr(win, "minimap_scroll", None)
            a_scroll.setChecked(bool(scroll is not None and not scroll.isHidden()))
            a_scroll.triggered.connect(
                lambda checked: win.minimap_scroll.setVisible(bool(checked))
            )

        view.addSeparator()
        a_beg = view.addAction(
            win._safe_tr("beginner_mode", "Режим новичка", "Beginner mode")
        )
        a_beg.setToolTip(
            win._safe_tr(
                "beginner_mode_hint",
                "Скрыть всё лишнее: остаются таб, старт, петля, темп, MP3 и громкость",
                "Hide everything extra: tab, play, loop, tempo, MP3 and volume stay",
            )
        )
        a_beg.setCheckable(True)
        a_beg.setChecked(bool(getattr(win, "beginner_mode", False)))
        a_beg.triggered.connect(lambda checked: win._on_beginner_mode_toggled(bool(checked)))

        # v3.0.1: повторно показать экран приветствия (онбординг), игнорируя флаг
        view.addSeparator()
        a_welcome = view.addAction(
            icon("lightbulb", "#f5eee6", 16),
            win._safe_tr("onboarding_menu_show", "Показать приветствие", "Show welcome screen"),
        )
        a_welcome.triggered.connect(lambda: win._maybe_show_onboarding(force=True))
        return view

    # --- Подменю «MP3 / оригинал» (C1–C3.4) ---

    def build_mp3_submenu(self, menu):
        """Совместимость: подменю «MP3 / оригинал» (то же содержимое, что «Синхронизация MP3»)."""
        win = self.win
        L = win.lang
        mp3_menu = menu.addMenu(
            icon("music", "#f5eee6", 16),
            win._safe_tr("mp3_menu_title", "MP3 / оригинал", "MP3 / original"),
        )
        self._fill_mp3_actions(mp3_menu)
        return mp3_menu

    def _fill_mp3_actions(self, mp3_menu) -> None:
        """Пункты синхронизации MP3: привязать/отвязать, сдвиг ±10 мс, точки, сброс, авто-подгон."""
        win = self.win
        L = win.lang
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
        # v3.0.0 (Фаза 3): редактор точек — продвинутый режим (rubato), спрятан
        # под «Дополнительно → Редактор точек»; основной режим — визуальный сдвиг MP3.
        adv_menu = mp3_menu.addMenu(
            win._safe_tr("sync_advanced_menu", "Дополнительно", "Advanced")
        )
        a_points = adv_menu.addAction(
            icon(
                "sliders",
                "#10b981" if getattr(win, "sync_points_mode", False) else "#f5eee6",
                16,
            ),
            win._safe_tr("sync_points_editor", "Редактор точек", "Points editor"),
        )
        a_points.setCheckable(True)
        a_points.setChecked(bool(getattr(win, "sync_points_mode", False)))
        a_points.setToolTip(
            win._safe_tr(
                "sync_advanced_points",
                "Дополнительно → Редактор точек",
                "Advanced → Points editor",
            )
        )
        a_points.triggered.connect(win._on_sync_points_mode_toggled)
        a_sync_reset = adv_menu.addAction(
            icon("rotate-ccw", "#f5eee6", 16),
            win._safe_tr(
                "sync_menu_reset",
                "Сбросить точки синхронизации",
                "Reset sync points",
            ),
        )
        a_sync_reset.triggered.connect(lambda _=False: win._on_reset_sync_points())

        # v3.0.0: кнопки точной подстройки ±мс и «Авто-подгон» — в «Дополнительно»
        # (в основном sync-режиме сдвиг делается drag/колесом по общей дорожке пиков)
        adv_menu.addSeparator()
        drag_tip = win._safe_tr(
            "sync_drag_tip",
            "Тащи MP3 мышью · колесо ±10 мс · Shift+колесо ±50 мс",
            "Drag the MP3 · wheel ±10 ms · Shift+wheel ±50 ms",
        )
        wa_nudge = QWidgetAction(adv_menu)
        n_row = QWidget()
        nrl = QHBoxLayout(n_row)
        nrl.setContentsMargins(12, 3, 12, 3)
        nrl.setSpacing(4)
        n_lbl = QLabel(
            win._safe_tr("sync_nudge_row", "Точная подстройка, мс", "Fine tune, ms")
        )
        n_lbl.setProperty("class", "Muted")
        nrl.addWidget(n_lbl)
        for delta in (-50, -10, 10, 50):
            b = QPushButton(f"+{delta}" if delta > 0 else f"−{abs(delta)}")
            b.setObjectName("SyncCompactBtn")
            b.setFocusPolicy(Qt.NoFocus)
            b.setFixedHeight(22)
            b.setToolTip(drag_tip)
            b.clicked.connect(lambda _=False, d=delta: win._on_sync_nudge_requested(int(d)))
            nrl.addWidget(b)
        nrl.addStretch(1)
        wa_nudge.setDefaultWidget(n_row)
        adv_menu.addAction(wa_nudge)
        a_auto_adv = adv_menu.addAction(
            icon("target", "#10b981", 16),
            win._safe_tr("sync_auto_fit_btn", "Авто-подгон", "Auto-fit"),
        )
        a_auto_adv.setToolTip(
            win._safe_tr(
                "sync_auto_offset_hint",
                "Найти сдвиг по пикам атак (±15 с)",
                "Align by attack peaks (±15 s)",
            )
        )
        a_auto_adv.triggered.connect(lambda _=False: win._on_auto_align_mp3())
        wa_legend = QWidgetAction(adv_menu)
        l_box = QWidget()
        lbl_l = QHBoxLayout(l_box)
        lbl_l.setContentsMargins(12, 2, 12, 4)
        lbl_l.setSpacing(0)
        lbl_legend = QLabel(
            win._safe_tr(
                "sync_legend_compact",
                "Тащи MP3 мышью или крути колесо — пока пики не совпадут. "
                "Сетка — такты табов. Совпало — пики на одной линии. "
                "Рамка — видимое окно табов.",
                "Drag the MP3 or use the wheel until the peaks match. "
                "Grid — tab bars. Matched — peaks on one line. "
                "Frame — visible tab viewport.",
            )
        )
        lbl_legend.setProperty("class", "SyncLegend")
        lbl_legend.setWordWrap(True)
        lbl_legend.setMaximumWidth(360)
        lbl_legend.setToolTip(
            win._safe_tr(
                "sync_advanced_hint",
                "Дополнительно: ±50/±10 мс, редактор опорных точек (rubato), сброс точек",
                "Advanced: ±50/±10 ms, sync points editor (rubato), reset points",
            )
        )
        lbl_l.addWidget(lbl_legend)
        wa_legend.setDefaultWidget(l_box)
        adv_menu.addAction(wa_legend)
        mp3_menu.addSeparator()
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

    # --- Подменю «Feedback Mode» (E2, v3.0.0) ---

    def build_feedback_submenu(self, menu):
        """Совместимость: подменю «Обратная связь» (то же содержимое, что «Учитель»)."""
        win = self.win
        fb_menu = menu.addMenu(
            icon("mic", "#fb7185" if getattr(win, "feedback_enabled", False) else "#f5eee6", 16),
            win._safe_tr("feedback_mode", "Режим обратной связи (Feedback)", "Feedback Mode"),
        )
        self._fill_feedback_actions(fb_menu)
        return fb_menu

    def _fill_feedback_actions(self, fb_menu) -> None:
        """Пункты «Учитель»: Feedback, режим анализа, допуск, задержка, Wait Mode, таймаут."""
        win = self.win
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
