"""E2 (v3.0.0): шкала «Раньше / Точно / Позже (мс)» — Feedback Mode.

Горизонтальная полоса: слева «раньше» (красная зона), в центре «точно» (зелёная),
справа «позже» (красная). Маркер — среднее отклонение последнего чанка.
Диапазон ±MAX_SCALE_MS (200 мс). Это ДИАГНОСТИКА, не геймификация: без очков и звёзд.

Правило 60 FPS: все QPen/QBrush/QColor/QFont создаются в __init__,
в paintEvent — только чтение кэша и отрисовка.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ui.i18n import tr

STATUS_EARLY = "early"
STATUS_OK = "ok"
STATUS_LATE = "late"


class FeedbackScaleWidget(QWidget):
    """Шкала среднего отклонения игры от эталона (мс)."""

    MAX_SCALE_MS = 200.0

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedHeight(40)
        self.setMinimumWidth(240)
        self._lang = "ru"
        self._tolerance_ms = 60.0
        self._deviation_ms = None          # None = данных ещё нет
        self._precision = 0.0              # доля «точно» в последнем чанке (0..1)

        # Кэш рисования (создаётся один раз)
        self._c_bg = QColor("#151210")
        self._c_border = QColor("#2a231e")
        self._c_early = QColor(251, 113, 133, 80)
        self._c_ok = QColor(16, 185, 129, 120)
        self._c_late = QColor(251, 113, 133, 80)
        self._c_marker = QColor("#f5eee6")
        self._c_text = QColor("#9c9186")
        self._c_ok_text = QColor("#10b981")
        self._c_err_text = QColor("#fb7185")
        self._c_zone_line = QColor(16, 185, 129, 190)
        self._font = QFont("Segoe UI", 8, QFont.Bold)
        self._font_small = QFont("Segoe UI", 7, QFont.Bold)
        self._pen_border = QPen(self._c_border, 1.0)
        self._pen_marker = QPen(self._c_marker, 2.0)
        self._pen_zone = QPen(self._c_zone_line, 1.2)
        self._br_bg = QBrush(self._c_bg)
        self._br_early = QBrush(self._c_early)
        self._br_ok = QBrush(self._c_ok)
        self._br_late = QBrush(self._c_late)

    # --- API ---

    def set_deviation(self, ms) -> None:
        """Среднее отклонение последнего чанка (мс); None — нет данных."""
        try:
            val = None if ms is None else float(ms)
        except (TypeError, ValueError):
            val = None
        if val is not None:
            val = max(-self.MAX_SCALE_MS, min(self.MAX_SCALE_MS, val))
        if val == self._deviation_ms:
            return
        self._deviation_ms = val
        self.update()

    def set_tolerance(self, ms: int) -> None:
        try:
            val = max(10.0, min(self.MAX_SCALE_MS, float(ms)))
        except (TypeError, ValueError):
            return
        if abs(val - self._tolerance_ms) < 1e-6:
            return
        self._tolerance_ms = val
        self.update()

    def set_precision(self, ratio: float) -> None:
        """Доля «точно» в последнем чанке (0..1)."""
        try:
            val = max(0.0, min(1.0, float(ratio)))
        except (TypeError, ValueError):
            return
        if abs(val - self._precision) < 1e-6:
            return
        self._precision = val
        self.update()

    def set_language(self, lang) -> None:
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self.update()

    def clear(self) -> None:
        if self._deviation_ms is None and self._precision == 0.0:
            return
        self._deviation_ms = None
        self._precision = 0.0
        self.update()

    def deviation_ms(self):
        return self._deviation_ms

    # --- подписи ---

    def _tr(self, key: str, ru: str, en: str) -> str:
        tpl = tr(self._lang, key)
        if not tpl or tpl == key or key in tpl:
            tpl = en if self._lang == "en" else ru
        return tpl

    def _status_word(self) -> tuple:
        """(текст, цвет) для текущего отклонения — Раньше / Точно / Позже."""
        if self._deviation_ms is None:
            return "", self._c_text
        if self._deviation_ms < -self._tolerance_ms:
            return self._tr("feedback_scale_early", "Раньше", "Early"), self._c_err_text
        if self._deviation_ms > self._tolerance_ms:
            return self._tr("feedback_scale_late", "Позже", "Late"), self._c_err_text
        return self._tr("feedback_scale_ok", "Точно", "On time"), self._c_ok_text

    # --- отрисовка ---

    def _x_of(self, ms: float, bar_x: float, bar_w: float) -> float:
        frac = (float(ms) + self.MAX_SCALE_MS) / (2.0 * self.MAX_SCALE_MS)
        frac = max(0.0, min(1.0, frac))
        return bar_x + frac * bar_w

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        w = float(self.width())
        h = float(self.height())
        p.fillRect(self.rect(), self._c_bg)
        p.setPen(self._pen_border)
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(QRectF(0.5, 0.5, w - 1.0, h - 1.0), 6.0, 6.0)

        bar_x = 10.0
        bar_w = max(40.0, w - 20.0)
        bar_y = 15.0
        bar_h = 10.0
        tol = float(self._tolerance_ms)
        x_e = self._x_of(-tol, bar_x, bar_w)
        x_l = self._x_of(tol, bar_x, bar_w)

        # Зоны: раньше (красная) / точно (зелёная) / позже (красная)
        p.setPen(Qt.NoPen)
        p.setBrush(self._br_early)
        p.drawRect(QRectF(bar_x, bar_y, max(0.0, x_e - bar_x), bar_h))
        p.setBrush(self._br_ok)
        p.drawRect(QRectF(x_e, bar_y, max(0.0, x_l - x_e), bar_h))
        p.setBrush(self._br_late)
        p.drawRect(QRectF(x_l, bar_y, max(0.0, bar_x + bar_w - x_l), bar_h))
        p.setPen(self._pen_zone)
        p.drawLine(int(x_e), int(bar_y - 1), int(x_e), int(bar_y + bar_h + 1))
        p.drawLine(int(x_l), int(bar_y - 1), int(x_l), int(bar_y + bar_h + 1))

        # Маркер среднего отклонения
        if self._deviation_ms is not None:
            mx = self._x_of(self._deviation_ms, bar_x, bar_w)
            p.setPen(self._pen_marker)
            p.drawLine(int(mx), int(bar_y - 4), int(mx), int(bar_y + bar_h + 4))

        # Верхняя строка: «Среднее отклонение: +N мс» + слово статуса
        p.setFont(self._font)
        p.setPen(self._c_text)
        avg_lbl = self._tr("feedback_scale_avg", "Среднее отклонение", "Average deviation")
        unit = "ms" if self._lang == "en" else "мс"
        if self._deviation_ms is None:
            txt = f"{avg_lbl}: —"
        else:
            txt = f"{avg_lbl}: {int(round(self._deviation_ms)):+d} {unit}"
        p.drawText(QRectF(bar_x, 0.0, bar_w * 0.62, 14.0), Qt.AlignVCenter | Qt.AlignLeft, txt)
        word, color = self._status_word()
        if word:
            p.setPen(color)
            p.drawText(
                QRectF(bar_x + bar_w * 0.62, 0.0, bar_w * 0.38, 14.0),
                Qt.AlignVCenter | Qt.AlignRight,
                word,
            )

        # Подписи зон под полосой
        p.setFont(self._font_small)
        p.setPen(self._c_err_text)
        p.drawText(
            QRectF(bar_x, bar_y + bar_h + 1.0, 70.0, 12.0),
            Qt.AlignVCenter | Qt.AlignLeft,
            self._tr("feedback_scale_early", "Раньше", "Early"),
        )
        p.setPen(self._c_ok_text)
        p.drawText(
            QRectF(bar_x + bar_w * 0.5 - 35.0, bar_y + bar_h + 1.0, 70.0, 12.0),
            Qt.AlignVCenter | Qt.AlignHCenter,
            self._tr("feedback_scale_ok", "Точно", "On time"),
        )
        p.setPen(self._c_err_text)
        p.drawText(
            QRectF(bar_x + bar_w - 70.0, bar_y + bar_h + 1.0, 70.0, 12.0),
            Qt.AlignVCenter | Qt.AlignRight,
            self._tr("feedback_scale_late", "Позже", "Late"),
        )
        p.end()
