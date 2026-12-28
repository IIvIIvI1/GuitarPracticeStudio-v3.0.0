"""CountInController (v3.0.0): отсчёт (Count-in) и умный разгон петли (B5.4).

Вынесено из MainWindow: подменю «Отсчёт и разгон», подпись статус-бара
(_count_in_suffix), сохранение настроек и применение к транспорту.
Состояние живёт в окне: win.count_in_bars / count_in_mode / count_in_loop_mode,
win.lead_in_bars (legacy-зеркало), win.preroll_enabled.
"""

from __future__ import annotations

from PySide6.QtGui import QActionGroup

from core.count_in import clamp_count_in_bars
from ui.icons import icon


class CountInController:
    """Логика и меню Count-in / pre-roll."""

    def __init__(self, win) -> None:
        self.win = win

    # --- подпись статус-бара и статуса петли ---

    def suffix(self) -> str:
        """Единая подпись отсчёта «· Отсчёт: N такт(а)» (B5.4/B5.5)."""
        win = self.win
        if win.count_in_bars <= 0 or win.count_in_loop_mode == "off":
            return ""
        ci_fb = {
            0: ("Отсчёт: Выкл", "Count-in: Off"),
            1: ("Отсчёт: 1 такт", "Count-in: 1 bar"),
            2: ("Отсчёт: 2 такта", "Count-in: 2 bars"),
            4: ("Отсчёт: 4 такта", "Count-in: 4 bars"),
        }
        ci_ru, ci_en = ci_fb.get(win.count_in_bars, ("Отсчёт", "Count-in"))
        return f" · {win._safe_tr(f'count_in_bars_{win.count_in_bars}', ci_ru, ci_en)}"

    # --- настройки ---

    def save_settings(self) -> None:
        win = self.win
        try:
            win.storage.save_count_in_settings(
                win.count_in_bars, win.count_in_mode, win.count_in_loop_mode
            )
        except OSError:
            pass

    def on_bars_selected(self, bars: int) -> None:
        win = self.win
        win.count_in_bars = clamp_count_in_bars(bars)
        win.lead_in_bars = win.count_in_bars
        win.preroll_enabled = win.count_in_bars > 0 and win.count_in_loop_mode != "off"
        self.save_settings()
        win._apply_transport_settings()
        win._update_mix_summary()

    def on_mode_selected(self, mode: str) -> None:
        win = self.win
        win.count_in_mode = "preroll" if mode == "preroll" else "clicks"
        self.save_settings()
        win._apply_transport_settings()
        win._update_mix_summary()

    def on_loop_selected(self, loop_mode: str) -> None:
        win = self.win
        win.count_in_loop_mode = loop_mode if loop_mode in ("first", "every", "off") else "first"
        win.preroll_enabled = win.count_in_bars > 0 and win.count_in_loop_mode != "off"
        self.save_settings()
        win._apply_transport_settings()
        win._update_mix_summary()

    def on_preroll_toggled(self, checked: bool) -> None:
        """Legacy-обёртка: вкл/выкл отсчёта переключателем (0 тактов / «Без отсчёта»)."""
        self.on_loop_selected("first" if checked else "off")

    # --- подменю «Отсчёт и разгон» ---

    def build_submenu(self, menu) -> None:
        """Добавляет подменю «Отсчёт и разгон» в меню «Звук и метроном»."""
        win = self.win
        ci_menu = menu.addMenu(
            icon("timer", "#f5eee6", 16),
            win._safe_tr("count_in_menu", "Отсчёт и разгон", "Count-in & pre-roll"),
        )
        bars_group = QActionGroup(ci_menu)
        bars_group.setExclusive(True)
        for key, ru_fb, en_fb, bars_val in (
            ("count_in_bars_0", "Отсчёт: Выкл", "Count-in: Off", 0),
            ("count_in_bars_1", "Отсчёт: 1 такт", "Count-in: 1 bar", 1),
            ("count_in_bars_2", "Отсчёт: 2 такта", "Count-in: 2 bars", 2),
            ("count_in_bars_4", "Отсчёт: 4 такта", "Count-in: 4 bars", 4),
        ):
            act = ci_menu.addAction(win._safe_tr(key, ru_fb, en_fb))
            act.setCheckable(True)
            act.setChecked(win.count_in_bars == bars_val)
            bars_group.addAction(act)
            act.triggered.connect(lambda _=False, b=bars_val: self.on_bars_selected(b))
        ci_menu.addSeparator()
        mode_group = QActionGroup(ci_menu)
        mode_group.setExclusive(True)
        for key, ru_fb, en_fb, mode_val in (
            (
                "count_in_mode_clicks",
                "Режим: клики метронома",
                "Mode: metronome clicks",
                "clicks",
            ),
            (
                "count_in_mode_preroll",
                "Режим: музыкальный разгон (такт A − 1)",
                "Mode: musical pre-roll (bar A − 1)",
                "preroll",
            ),
        ):
            act = ci_menu.addAction(win._safe_tr(key, ru_fb, en_fb))
            act.setCheckable(True)
            act.setChecked(win.count_in_mode == mode_val)
            mode_group.addAction(act)
            act.triggered.connect(lambda _=False, m=mode_val: self.on_mode_selected(m))
        ci_menu.addSeparator()
        loop_group = QActionGroup(ci_menu)
        loop_group.setExclusive(True)
        for key, ru_fb, en_fb, loop_val in (
            ("count_in_loop_first", "Разгон только на 1-м круге", "Pre-roll on 1st pass only", "first"),
            ("count_in_loop_every", "Разгон на каждом круге", "Pre-roll on every pass", "every"),
            ("count_in_loop_off", "Без отсчёта", "No count-in", "off"),
        ):
            act = ci_menu.addAction(win._safe_tr(key, ru_fb, en_fb))
            act.setCheckable(True)
            act.setChecked(win.count_in_loop_mode == loop_val)
            loop_group.addAction(act)
            act.triggered.connect(lambda _=False, lm=loop_val: self.on_loop_selected(lm))
