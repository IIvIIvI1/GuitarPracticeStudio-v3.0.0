"""FocusController (v3.0.0): режим фокуса F11 / Esc — вынесено из MainWindow.

Вариант A (решение пользователя, docs/MODES_MATRIX.md §1.4):
  * ОСТАЮТСЯ: гриф, табы и транспорт (bottom_dock) — в фокусе можно управлять игрой.
  * СКРЫВАЮТСЯ: мини-карта (+ зум-панель и скроллбар), переключатель режимов,
    баннеры (sync/warn), карточка аккордов, микшер (mp3_card + pitch_card),
    панель сдвига MP3.
Виджеты не пересоздаются (только setVisible), геометрия и состояние окна не меняются.
Фокус ортогонален режимам интерфейса: при выходе видимость возвращается по текущему
ui_mode (вызывается win._apply_ui_mode(win.current_ui_mode())).
Состояние живёт в окне: win.focus_mode, win._focus_saved_vis.
"""

from __future__ import annotations

from PySide6.QtCore import Qt


class FocusController:
    """F11 — вход/выход режима фокуса, Esc — выход только из активного фокуса."""

    # Что скрывается в фокусе. bottom_dock (транспорт) здесь НАМЕРЕННО отсутствует.
    HIDE_ATTRS = (
        "mode_group",
        "minimap",
        "minimap_zoom",
        "minimap_scroll",
        "sync_banner",
        "warn_banner",
        "chord_diagram",
        "mixer_panel",
        "sync_shift_panel",
    )

    def __init__(self, win) -> None:
        self.win = win

    def handle_hotkey(self, key: int, auto_repeat: bool) -> bool:
        """True, если клавиша обработана (F11 всегда, Esc — только в фокусе)."""
        if auto_repeat:
            return False
        if key == Qt.Key_F11:
            self.toggle()
            return True
        if key == Qt.Key_Escape and self.win.focus_mode:
            self.exit()
            return True
        return False

    def toggle(self) -> None:
        self.set_enabled(not self.win.focus_mode)

    def exit(self) -> bool:
        """Возвращает True, если режим фокуса был активен и выключен."""
        if not self.win.focus_mode:
            return False
        self.set_enabled(False)
        return True

    def set_enabled(self, enabled: bool) -> None:
        enabled = bool(enabled)
        if enabled == self.win.focus_mode:
            return
        self.win.focus_mode = enabled
        if enabled:
            self._hide_for_focus()
        else:
            self._restore_after_focus()
        self.win._update_mix_summary()

    def reapply(self) -> None:
        """Повторно применить скрытие (например, после смены ui_mode внутри фокуса)."""
        if self.win.focus_mode:
            self._hide_for_focus()

    # --- внутреннее ---

    def _focus_widgets(self) -> list:
        widgets = []
        for name in self.HIDE_ATTRS:
            w = getattr(self.win, name, None)
            if w is not None:
                widgets.append(w)
        return widgets

    def _hide_for_focus(self) -> None:
        """Скрыть карточки/мини-карту, запомнив прежнюю видимость (один раз на вход)."""
        saved = getattr(self.win, "_focus_saved_vis", None)
        if not isinstance(saved, dict):
            saved = {}
        for w in self._focus_widgets():
            if w not in saved:
                saved[w] = not w.isHidden()
            w.setVisible(False)
        self.win._focus_saved_vis = saved

    def _restore_after_focus(self) -> None:
        """Вернуть прежнюю видимость и применить матрицу текущего режима."""
        saved = getattr(self.win, "_focus_saved_vis", None)
        if isinstance(saved, dict):
            for w, was_visible in saved.items():
                try:
                    w.setVisible(bool(was_visible))
                except Exception:
                    pass
        self.win._focus_saved_vis = {}
        apply_mode = getattr(self.win, "_apply_ui_mode", None)
        current_mode = getattr(self.win, "current_ui_mode", None)
        if callable(apply_mode) and callable(current_mode):
            try:
                apply_mode(current_mode())
            except Exception:
                pass

