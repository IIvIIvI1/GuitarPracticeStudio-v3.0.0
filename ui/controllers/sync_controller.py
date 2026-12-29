"""SyncController (v3.0.0): редактор опорных точек синхронизации MP3 (C2/C3.4).

Вынесено из MainWindow: включение/выключение режима редактирования, сброс
точек, приём изменённой карты от мини-карты, синхронизация чекбокса панели MP3.
Состояние живёт в окне: win.sync_edit_mode, win._last_sync_point_index,
win.minimap, win.transport.
"""

from __future__ import annotations

from core.sync_map import SyncMap


class SyncController:
    """Режим редактирования точек синхронизации Tab ↔ MP3."""

    def __init__(self, win) -> None:
        self.win = win

    def on_minimap_sync_map_changed(self, sync_map) -> None:
        """Пользователь подвинул точки на мини-карте — обновляем транспорт."""
        win = self.win
        if win.transport is not None:
            try:
                win.transport.set_sync_map(sync_map)
            except Exception:
                pass
        # v3.0.0: карта изменилась — ресемплер пошёл в фон, показываем
        # индикатор «пересчёт звука…» и обновляем виртуальные пики
        sync_peaks = getattr(win, "_sync_peaks_to_minimap", None)
        if callable(sync_peaks):
            try:
                sync_peaks()
            except Exception:
                pass
        win._update_mix_summary()

    def toggle_edit_mode(self, checked: bool) -> None:
        self.set_edit_mode(bool(checked))

    def set_edit_mode(self, enabled: bool) -> None:
        """Включает/выключает режим редактирования точек синхронизации."""
        win = self.win
        enabled = bool(enabled)
        if enabled:
            t = win.transport
            if t is None or not getattr(t, "mp3_available", False):
                win.sync_edit_mode = False
                win.minimap.set_sync_editing_enabled(False)
                self.sync_panel_checkbox(False)
                win.warn_lbl.setText(
                    win._safe_tr("sync_need_mp3", "Сначала привяжите MP3", "Attach an MP3 first")
                )
                win.warn_banner.setVisible(True)
                win._sync_minimap_zoom_controls()
                win._update_mix_summary()
                return
        win.sync_edit_mode = enabled
        self.sync_panel_checkbox(enabled)
        win.minimap.set_sync_editing_enabled(enabled)
        # v3.0.0 (Фаза 3): основной sync-режим — визуальный сдвиг MP3; редактор
        # опорных точек прячется под «Дополнительно → Редактор точек».
        points_setter = getattr(win.minimap, "set_points_editing_enabled", None)
        if callable(points_setter):
            points_setter(bool(getattr(win, "sync_points_mode", False)))
        if enabled:
            sync_overlay = getattr(win, "_sync_sync_overlay_from_transport", None)
            if callable(sync_overlay):
                sync_overlay()
            update_tab_env = getattr(win, "_update_tab_peak_envelope", None)
            if callable(update_tab_env):
                update_tab_env()
            sync_peaks = getattr(win, "_sync_peaks_to_minimap", None)
            if callable(sync_peaks):
                sync_peaks()
            onboarding = getattr(win, "_sync_onboarding_start", None)
            if callable(onboarding):
                onboarding()
        else:
            cancel = getattr(win, "_sync_cancel_preview", None)
            if callable(cancel):
                try:
                    cancel()
                except Exception:
                    pass
        panel_state = getattr(win, "_sync_shift_panel_state", None)
        if callable(panel_state):
            try:
                panel_state()
            except Exception:
                pass
        win._sync_minimap_zoom_controls()
        win._update_mix_summary()

    def set_points_mode(self, enabled: bool) -> None:
        """v3.0.0 (Фаза 3): «Дополнительно → Редактор точек» (продвинутый режим)."""
        win = self.win
        enabled = bool(enabled)
        if enabled and not getattr(win, "sync_edit_mode", False):
            self.set_edit_mode(True)
        win.sync_points_mode = enabled
        setter = getattr(win.minimap, "set_points_editing_enabled", None)
        if callable(setter):
            setter(enabled)
        win._update_mix_summary()

    def sync_panel_checkbox(self, checked: bool) -> None:
        """C3.4: держит чекбокс «Синхронизация» в панели MP3 в актуальном состоянии."""
        win = self.win
        panel = getattr(getattr(win, "mixer_panel", None), "mp3_panel", None)
        if panel is None:
            return
        setter = getattr(panel, "set_sync_checked", None)
        if callable(setter):
            try:
                setter(bool(checked))
            except Exception:
                pass

    def on_sync_toggle_ui(self, checked: bool) -> None:
        """C3.4: чекбокс «Синхронизация» в панели MP3."""
        self.set_edit_mode(bool(checked))

    def reset_points(self) -> None:
        """Сброс всех опорных точек (карта снова identity)."""
        win = self.win
        if win.transport is not None:
            try:
                win.transport.set_sync_map(SyncMap())
            except Exception:
                pass
        win.minimap.set_sync_map(SyncMap())
        win._last_sync_point_index = -1
        win._update_mix_summary()
