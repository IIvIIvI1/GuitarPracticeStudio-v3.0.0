"""FocusController (v3.0.0): режим фокуса F11 / Esc — вынесено из MainWindow.

Логика 1:1 как B5.5: нижний док скрывается через setVisible (= hide/show),
виджеты и layout не пересоздаются, геометрия и состояние окна не меняются.
Состояние живёт в окне: win.focus_mode, win.bottom_dock.
"""

from __future__ import annotations

from PySide6.QtCore import Qt


class FocusController:
    """F11 — вход/выход режима фокуса, Esc — выход только из активного фокуса."""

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
        dock = getattr(self.win, "bottom_dock", None)
        if dock is not None:
            dock.setVisible(not enabled)
        self.win._update_mix_summary()
