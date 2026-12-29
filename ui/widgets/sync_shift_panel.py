"""v3.0.0 (Фаза 3): компактная строка визуального сдвига MP3 под мини-картой.

Основной (простой) способ синхронизации: ОДНА общая дорожка пиков (Tab — зелёные,
MP3 — янтарные). Пики MP3 тащатся мышью или крутятся колесом (±10 мс,
Shift+колесо ±50 мс), пока пики не совпадут с сеткой тактов.

v3.0.0 (Фаза B): сдвиг применяется ЖИВЬЁМ (drag/колесо/±мс → Transport сразу),
поэтому кнопка называется «Сохранить» — она только пишет сдвиг в tab_mp3.json.

В основном sync-режиме панель минимальна:
  * маленький счётчик «Сдвиг MP3: +240 мс»;
  * индикатор «✓ Совпадает» / «✗ Не совпадает»;
  * кнопки «Сохранить» (записать сдвиг в файл) и «Сброс» (вернуть 0);
  * кнопка «?» — показать/скрыть короткую легенду (шрифт 11 px).

Кнопки точной подстройки ±50/±10 мс, «Авто-подгон» и подробные подсказки
переехали в меню «Дополнительно» (ui/controllers/menu_controller.py).
Все строки — через ключи ui/i18n.py (ru + en).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget

from ui.i18n import tr

NUDGE_STEPS = (-50, -10, 10, 50)   # мс: точная подстройка (меню «Дополнительно»)
BUTTON_H = 22
SAVED_HINT_MS = 1500               # сколько показывается «✓ Сохранено»
# v3.0.0: пороги цвета badge «±N мс» (нейтральный → зелёный → янтарный → красный)
BADGE_OK_MS = 30
BADGE_WARN_MS = 80


def badge_state(offset_ms) -> str:
    """'neutral' | 'ok' | 'warn' | 'far' — цвет badge сдвига MP3 (±N мс)."""
    try:
        value = abs(int(offset_ms or 0))
    except (TypeError, ValueError):
        value = 0
    if value == 0:
        return "neutral"
    if value < BADGE_OK_MS:
        return "ok"
    if value <= BADGE_WARN_MS:
        return "warn"
    return "far"


class SyncShiftPanel(QWidget):
    """Компактная строка «Сдвиг MP3»: счётчик, совпадение, Применить/Сброс, «?»."""

    nudge_requested = Signal(int)   # ±мс (кнопки в «Дополнительно» / меню)
    apply_requested = Signal()      # «Применить» — сохранить сдвиг
    reset_requested = Signal()      # «Сброс» — вернуть 0
    auto_fit_requested = Signal()   # «Авто-подгон» (меню «Дополнительно»)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._lang = "ru"
        self._offset_ms = 0
        self._match = "none"
        self._legend_visible = True
        self._build_ui()
        self.set_language("ru")
        self.set_offset_ms(0)
        self.set_match("none")

    # --- Сборка ---

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 1, 6, 1)
        root.setSpacing(2)

        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)

        self.lbl_offset = QLabel("")
        self.lbl_offset.setObjectName("SyncOffsetLabel")
        row.addWidget(self.lbl_offset)

        self.lbl_match = QLabel("")
        self.lbl_match.setObjectName("SyncMatchLabel")
        self.lbl_match.setProperty("state", "none")
        row.addWidget(self.lbl_match)

        # v3.0.0 (Фаза A): вместо пустой дорожки — объяснение, почему нет пиков
        self.lbl_peaks = QLabel("")
        self.lbl_peaks.setObjectName("SyncPeaksHintLabel")
        self.lbl_peaks.setProperty("class", "SyncLegend")
        self.lbl_peaks.setVisible(False)
        row.addWidget(self.lbl_peaks)

        # v3.0.0 (Фаза B): короткое «✓ Сохранено» после записи в tab_mp3.json
        self.lbl_saved = QLabel("")
        self.lbl_saved.setObjectName("SyncSavedLabel")
        self.lbl_saved.setProperty("class", "SyncLegend")
        self.lbl_saved.setVisible(False)
        row.addWidget(self.lbl_saved)

        row.addStretch(1)

        self.btn_legend = QPushButton("?")
        self.btn_legend.setObjectName("SyncLegendToggle")
        self.btn_legend.setCheckable(True)
        self.btn_legend.setChecked(True)
        self.btn_legend.setFocusPolicy(Qt.NoFocus)
        self.btn_legend.setFixedHeight(BUTTON_H)
        self.btn_legend.setFixedWidth(24)
        self.btn_legend.toggled.connect(self._on_legend_toggled)
        row.addWidget(self.btn_legend)

        self.btn_apply = QPushButton("")
        self.btn_apply.setObjectName("SyncCompactBtn")
        self.btn_apply.setProperty("primary", True)
        self.btn_apply.setFocusPolicy(Qt.NoFocus)
        self.btn_apply.setFixedHeight(BUTTON_H)
        self.btn_apply.clicked.connect(lambda _checked=False: self.apply_requested.emit())
        row.addWidget(self.btn_apply)

        self.btn_reset = QPushButton("")
        self.btn_reset.setObjectName("SyncCompactBtn")
        self.btn_reset.setFocusPolicy(Qt.NoFocus)
        self.btn_reset.setFixedHeight(BUTTON_H)
        self.btn_reset.clicked.connect(lambda _checked=False: self.reset_requested.emit())
        row.addWidget(self.btn_reset)

        root.addLayout(row)

        self.lbl_legend = QLabel("")
        self.lbl_legend.setProperty("class", "SyncLegend")
        self.lbl_legend.setWordWrap(True)
        root.addWidget(self.lbl_legend)

    # --- Локализация ---

    def _tr(self, key: str, ru_fb: str, en_fb: str) -> str:
        val = tr(self._lang, key)
        if not val or val == key or val.startswith(key):
            return ru_fb if self._lang == "ru" else en_fb
        return val

    def set_language(self, lang) -> None:
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self.btn_apply.setText(self._tr("sync_save_btn", "Сохранить", "Save"))
        self.btn_reset.setText(self._tr("sync_reset_btn", "Сброс", "Reset"))
        self.btn_legend.setText(self._tr("sync_legend_toggle", "?", "?"))
        self.btn_legend.setToolTip(
            self._tr("sync_legend_toggle_hint", "Показать/скрыть легенду", "Show/hide legend")
        )
        drag_tip = self._tr(
            "sync_drag_tip",
            "Тащи MP3 мышью · колесо ±10 мс · Shift+колесо ±50 мс — применяется сразу",
            "Drag the MP3 · wheel ±10 ms · Shift+wheel ±50 ms — applied live",
        )
        self.btn_apply.setToolTip(
            self._tr(
                "sync_save_btn_hint",
                "Сохранить сдвиг MP3 в файл привязок (tab_mp3.json)",
                "Save the MP3 offset to the bindings file (tab_mp3.json)",
            )
        )
        self.btn_reset.setToolTip(
            self._tr(
                "sync_reset_tip",
                "Сбросить сдвиг MP3 в 0 мс сразу (без подтверждения)",
                "Reset the MP3 offset to 0 ms right away (no confirmation)",
            )
        )
        self.setToolTip(drag_tip)
        self.lbl_peaks.setText(
            self._tr("sync_peaks_missing", "MP3: пики не загружены", "MP3: peaks not loaded")
        )
        self.lbl_saved.setText(self._tr("sync_saved_hint", "✓ Сохранено", "✓ Saved"))
        self.lbl_legend.setText(self._legend_text())
        self._refresh_offset_text()
        self._refresh_match_text()

    def _legend_text(self) -> str:
        """v3.0.0: короткая легенда из 3 строк (сдвиг / точки / переключение)."""
        tab_p = self._tr("sync_legend_tab", "Tab — зелёные пики", "Tab — green peaks")
        mp3_p = self._tr("sync_legend_mp3", "MP3 — янтарные пики", "MP3 — amber peaks")
        line_offset = self._tr(
            "sync_legend_offset",
            "Сдвиг MP3 двигает всю запись целиком и не трогает растяжение.",
            "The MP3 offset moves the whole recording and never stretches it.",
        )
        line_points = self._tr(
            "sync_legend_points",
            "Точки синхронизации растягивают участки (для rubato и живой записи) и не трогают сдвиг.",
            "Sync points stretch sections (for rubato and live recordings) and never touch the offset.",
        )
        line_switch = self._tr(
            "sync_legend_switch",
            "Сдвиг — жестом (тащи MP3 / колесо), точки — «Дополнительно → Редактор точек».",
            "Offset — by gesture (drag the MP3 / wheel), points — “Advanced → Points editor”.",
        )
        return f"{tab_p} · {mp3_p}\n{line_offset}\n{line_points}\n{line_switch}"

    # --- v3.0.0 (Фазы A/B): подсказки «нет пиков» и «сохранено» ---

    def set_peaks_missing(self, missing: bool) -> None:
        """Показывает «MP3: пики не загружены» вместо пустой дорожки."""
        value = bool(missing)
        if getattr(self, "_peaks_missing", None) == value:
            return
        self._peaks_missing = value
        self.lbl_peaks.setVisible(value)

    def peaks_missing(self) -> bool:
        return bool(getattr(self, "_peaks_missing", False))

    def set_saved_hint(self, saved: bool = True) -> None:
        """Короткое «✓ Сохранено» после записи сдвига в tab_mp3.json."""
        if not saved:
            self.lbl_saved.setVisible(False)
            return
        self.lbl_saved.setVisible(True)
        QTimer.singleShot(SAVED_HINT_MS, lambda: self.lbl_saved.setVisible(False))

    # --- Значения ---

    def offset_ms(self) -> int:
        return int(self._offset_ms)

    def set_offset_ms(self, ms) -> None:
        """Счётчик сдвига (знак показываем явно: «+240» / «-120» / «+0»)."""
        try:
            self._offset_ms = int(ms or 0)
        except (TypeError, ValueError):
            self._offset_ms = 0
        self._refresh_offset_text()

    def _refresh_offset_text(self) -> None:
        tpl = self._tr("sync_offset_label", "Сдвиг MP3: {0} мс", "MP3 offset: {0} ms")
        try:
            text = tpl.format(f"{int(self._offset_ms):+d}")
        except Exception:
            text = f"{int(self._offset_ms):+d} ms"
        self.lbl_offset.setText(text)
        state = badge_state(self._offset_ms)
        try:
            if self.lbl_offset.property("state") != state:
                self.lbl_offset.setProperty("state", state)
                self.lbl_offset.style().unpolish(self.lbl_offset)
                self.lbl_offset.style().polish(self.lbl_offset)
        except Exception:
            pass

    def badge_state(self) -> str:
        """v3.0.0: цветовая категория badge «±N мс» (neutral/ok/warn/far)."""
        return badge_state(self._offset_ms)

    def match_state(self) -> str:
        return str(self._match)

    def set_match(self, state) -> None:
        """'ok' — пики совпадают, 'bad' — не совпадают, 'none' — нет данных."""
        value = str(state or "none").strip().lower()
        if value not in ("ok", "bad", "none"):
            value = "none"
        if value == self._match:
            return
        self._match = value
        self._refresh_match_text()

    def _refresh_match_text(self) -> None:
        if self._match == "ok":
            text = self._tr("sync_match_ok", "✓ Совпадает", "✓ Matching")
        elif self._match == "bad":
            text = self._tr("sync_match_bad", "✗ Не совпадает", "✗ Not matching")
        else:
            text = ""
        self.lbl_match.setText(text)
        try:
            self.lbl_match.setProperty("state", self._match)
            self.lbl_match.style().unpolish(self.lbl_match)
            self.lbl_match.style().polish(self.lbl_match)
        except Exception:
            pass

    # --- Легенда ---

    def legend_visible(self) -> bool:
        return bool(self._legend_visible)

    def set_legend_visible(self, visible: bool) -> None:
        self._legend_visible = bool(visible)
        self.btn_legend.blockSignals(True)
        try:
            self.btn_legend.setChecked(self._legend_visible)
        finally:
            self.btn_legend.blockSignals(False)
        self.lbl_legend.setVisible(self._legend_visible)

    def _on_legend_toggled(self, checked: bool) -> None:
        self._legend_visible = bool(checked)
        self.lbl_legend.setVisible(self._legend_visible)

