"""E2 (v3.0.0): шкала «Раньше / Точно / Позже (мс)» — Feedback Mode.

Горизонтальная полоса из трёх зон (v3.0.1, «светофор исполнения»):
  • зелёная #10b981 — |отклонение| ≤ tolerance/2 («точно»);
  • жёлтая  #f59e0b — tolerance/2 .. tolerance («почти»);
  • красная #fb7185 — дальше tolerance («сильно раньше/позже»).
Маркер — точка цвета зоны (среднее отклонение последнего чанка), рядом с ней
подпись «−20 мс · раньше» / «+15 мс · позже» / «0 мс · точно» приглушённым
текстом. Диапазон ±MAX_SCALE_MS (200 мс). Это ДИАГНОСТИКА, не геймификация:
без очков и звёзд.

Правило 60 FPS: все QPen/QBrush/QColor/QFont создаются в __init__,
в paintEvent — только чтение кэша и отрисовка.
"""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt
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
        self.setFixedHeight(56)
        self.setMinimumWidth(240)
        self._lang = "ru"
        self._tolerance_ms = 60.0
        self._deviation_ms = None          # None = данных ещё нет
        self._precision = 0.0              # доля «точно» в последнем чанке (0..1)

        # Кэш рисования (создаётся один раз)
        self._c_bg = QColor("#151210")
        self._c_border = QColor("#2a231e")
        # 3 зоны: зелёная (точно) / жёлтая (почти) / красная (сильно мимо)
        self._c_zone_ok = QColor(16, 185, 129, 120)
        self._c_zone_warn = QColor(245, 158, 11, 115)
        self._c_zone_err = QColor(251, 113, 133, 80)
        self._c_marker = QColor("#f5eee6")
        self._c_text = QColor("#9c9186")
        self._c_ok_text = QColor("#10b981")
        self._c_warn_text = QColor("#f59e0b")
        self._c_err_text = QColor("#fb7185")
        self._c_label = QColor(245, 238, 230, 180)   # подпись у точки — не цвет зоны
        self._c_zone_line = QColor(16, 185, 129, 190)
        self._c_zone_line_inner = QColor(245, 158, 11, 170)
        self._font = QFont("Segoe UI", 8, QFont.Bold)
        self._font_small = QFont("Segoe UI", 7, QFont.Bold)
        self._pen_border = QPen(self._c_border, 1.0)
        self._pen_marker = QPen(self._c_marker, 1.6)
        self._pen_zone = QPen(self._c_zone_line, 1.2)
        self._pen_zone_inner = QPen(self._c_zone_line_inner, 1.0)
        self._br_bg = QBrush(self._c_bg)
        self._br_zone_ok = QBrush(self._c_zone_ok)
        self._br_zone_warn = QBrush(self._c_zone_warn)
        self._br_zone_err = QBrush(self._c_zone_err)
        self._br_dot_ok = QBrush(self._c_ok_text)
        self._br_dot_warn = QBrush(self._c_warn_text)
        self._br_dot_err = QBrush(self._c_err_text)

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

    def _word_early(self) -> str:
        return self._tr("feedback_scale_early", "Раньше", "Early")

    def _word_ok(self) -> str:
        return self._tr("feedback_scale_ok", "Точно", "On time")

    def _word_late(self) -> str:
        return self._tr("feedback_scale_late", "Позже", "Late")

    def _zone_key(self) -> str:
        """Зона отклонения (v3.0.1): 'ok' | 'warn' | 'err' | '' (нет данных).

        Зелёная — |d| ≤ tolerance/2; жёлтая — tolerance/2 .. tolerance;
        красная — дальше tolerance.
        """
        d = self._deviation_ms
        if d is None:
            return ""
        a = abs(float(d))
        if a <= self._tolerance_ms * 0.5:
            return "ok"
        if a <= self._tolerance_ms:
            return "warn"
        return "err"

    def _zone_color(self):
        key = self._zone_key()
        if key == "ok":
            return self._c_ok_text
        if key == "warn":
            return self._c_warn_text
        if key == "err":
            return self._c_err_text
        return self._c_text

    def _zone_brush(self):
        """Кисть точки-маркера по зоне (готовые QBrush из __init__)."""
        key = self._zone_key()
        if key == "ok":
            return self._br_dot_ok
        if key == "warn":
            return self._br_dot_warn
        return self._br_dot_err

    def _marker_label(self) -> str:
        """Подпись у точки: «−20 мс · раньше» / «+15 мс · позже» / «0 мс · точно»."""
        d = self._deviation_ms
        if d is None:
            return ""
        val = int(round(float(d)))
        unit = "ms" if self._lang == "en" else "мс"
        if val == 0:
            return f"0 {unit} · {self._word_ok().lower()}"
        if val < 0:
            return f"−{abs(val)} {unit} · {self._word_early().lower()}"
        return f"+{val} {unit} · {self._word_late().lower()}"

    def _status_word(self) -> tuple:
        """(текст, цвет) для текущего отклонения: слово — направление, цвет — зона."""
        if self._deviation_ms is None:
            return "", self._c_text
        color = self._zone_color()
        if self._deviation_ms < -self._tolerance_ms:
            return self._word_early(), color
        if self._deviation_ms > self._tolerance_ms:
            return self._word_late(), color
        return self._word_ok(), color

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
        bar_y = 17.0
        bar_h = 10.0
        tol = float(self._tolerance_ms)
        half = tol * 0.5
        x_e = self._x_of(-tol, bar_x, bar_w)      # -tolerance: жёлтая → красная
        x_o1 = self._x_of(-half, bar_x, bar_w)    # -tolerance/2: зелёная → жёлтая
        x_o2 = self._x_of(half, bar_x, bar_w)     # +tolerance/2: жёлтая → зелёная
        x_l = self._x_of(tol, bar_x, bar_w)       # +tolerance: жёлтая → красная

        # Зоны (v3.0.1): красная | жёлтая | зелёная (точно) | жёлтая | красная
        p.setPen(Qt.NoPen)
        p.setBrush(self._br_zone_err)
        p.drawRect(QRectF(bar_x, bar_y, max(0.0, x_e - bar_x), bar_h))
        p.setBrush(self._br_zone_warn)
        p.drawRect(QRectF(x_e, bar_y, max(0.0, x_o1 - x_e), bar_h))
        p.setBrush(self._br_zone_ok)
        p.drawRect(QRectF(x_o1, bar_y, max(0.0, x_o2 - x_o1), bar_h))
        p.setBrush(self._br_zone_warn)
        p.drawRect(QRectF(x_o2, bar_y, max(0.0, x_l - x_o2), bar_h))
        p.setBrush(self._br_zone_err)
        p.drawRect(QRectF(x_l, bar_y, max(0.0, bar_x + bar_w - x_l), bar_h))
        p.setPen(self._pen_zone_inner)
        p.drawLine(int(x_o1), int(bar_y - 1), int(x_o1), int(bar_y + bar_h + 1))
        p.drawLine(int(x_o2), int(bar_y - 1), int(x_o2), int(bar_y + bar_h + 1))
        p.setPen(self._pen_zone)
        p.drawLine(int(x_e), int(bar_y - 1), int(x_e), int(bar_y + bar_h + 1))
        p.drawLine(int(x_l), int(bar_y - 1), int(x_l), int(bar_y + bar_h + 1))

        # Маркер — точка цвета зоны + подпись рядом («−20 мс · раньше»)
        if self._deviation_ms is not None:
            mx = self._x_of(self._deviation_ms, bar_x, bar_w)
            p.setPen(self._pen_marker)
            p.setBrush(self._zone_brush())
            p.drawEllipse(QPointF(mx, bar_y + bar_h * 0.5), 5.0, 5.0)
            label = self._marker_label()
            if label:
                lw = 120.0
                lx = max(bar_x, min(bar_x + bar_w - lw, mx - lw * 0.5))
                p.setFont(self._font_small)
                p.setPen(self._c_label)
                p.drawText(
                    QRectF(lx, bar_y + bar_h + 2.0, lw, 13.0),
                    Qt.AlignHCenter | Qt.AlignVCenter,
                    label,
                )

        # Верхняя строка: «Среднее отклонение: +N мс» + слово статуса
        p.setFont(self._font)
        p.setPen(self._c_text)
        avg_lbl = self._tr("feedback_scale_avg", "Среднее отклонение", "Average deviation")
        unit = "ms" if self._lang == "en" else "мс"
        if self._deviation_ms is None:
            txt = f"{avg_lbl}: —"
        else:
            txt = f"{avg_lbl}: {int(round(self._deviation_ms)):+d} {unit}"
        p.drawText(QRectF(bar_x, 0.0, bar_w * 0.62, 15.0), Qt.AlignVCenter | Qt.AlignLeft, txt)
        word, color = self._status_word()
        if word:
            p.setPen(color)
            p.drawText(
                QRectF(bar_x + bar_w * 0.62, 0.0, bar_w * 0.38, 15.0),
                Qt.AlignVCenter | Qt.AlignRight,
                word,
            )

        # Подписи зон под полосой
        p.setFont(self._font_small)
        lab_y = bar_y + bar_h + 15.0
        p.setPen(self._c_err_text)
        p.drawText(
            QRectF(bar_x, lab_y, 70.0, 12.0),
            Qt.AlignVCenter | Qt.AlignLeft,
            self._word_early(),
        )
        p.setPen(self._c_ok_text)
        p.drawText(
            QRectF(bar_x + bar_w * 0.5 - 35.0, lab_y, 70.0, 12.0),
            Qt.AlignVCenter | Qt.AlignHCenter,
            self._word_ok(),
        )
        p.setPen(self._c_err_text)
        p.drawText(
            QRectF(bar_x + bar_w - 70.0, lab_y, 70.0, 12.0),
            Qt.AlignVCenter | Qt.AlignRight,
            self._word_late(),
        )
        p.end()
