"""E1 (v3.0.0): VU-метр входа AudioIn — QPainter, 0 конструкторов Qt в paintEvent.

Показывает уровень входа (дБ), пик-холд, состояние Noise Gate и клип.
Цвета STUDIO_QSS: норма #10b981, близко к клипу #fbbf24, клип #fb7185.
Виджет ничего не знает про sounddevice: UI только вызывает set_level(...)
(данные берёт из core/audio_in.AudioIn.level_db / peak_db / gate_open / clip).

Правка C (v3.0.0): порог красного сегмента = канон AudioIn.CLIP_DB (−1.0 дБ),
константа импортируется, а не дублируется; −12 дБ остаётся «предупреждением»
(жёлтый). Дополнительно справа от шкалы — лампа «CLIP» (#fb7185), которая
горит, пока AudioIn.clip == True (латч 1.5 с в AudioIn).
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from core.audio_in import CLIP_DB as AUDIO_CLIP_DB


class VuMeterWidget(QWidget):
    """Полоса уровня входа: 12 сегментов от −60 дБ до 0 дБ + пик-холд + gate + лампа CLIP."""

    MIN_DB = -60.0
    MAX_DB = 0.0
    WARN_DB = -12.0
    # Правка C: единый канон порога клипа (AudioIn.CLIP_DB = −1.0 дБ)
    CLIP_DB = AUDIO_CLIP_DB
    SEGMENTS = 12
    # Правка C: геометрия лампы CLIP справа от шкалы (px)
    CLIP_LAMP_W = 26.0
    CLIP_GAP = 6.0

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setMinimumHeight(16)
        self.setMaximumHeight(18)
        self.setMinimumWidth(180)
        self._level_db = self.MIN_DB
        self._peak_db = self.MIN_DB
        self._gate_open = False
        self._clip = False

        # Кэш рисования (создаётся один раз — в paintEvent ничего не создаём)
        self._c_bg = QColor("#151210")
        self._c_track = QColor("#241e1a")
        self._c_ok = QColor("#10b981")
        self._c_warn = QColor("#fbbf24")
        self._c_clip = QColor("#fb7185")
        self._c_off = QColor("#2a231e")
        self._c_gate_off = QColor("#7a6f65")
        self._c_gate_on = QColor("#10b981")
        self._c_text = QColor("#9c9186")
        self._c_clip_text = QColor("#12100e")
        self._c_lamp_off_text = QColor("#7a6f65")
        self._font = QFont("Segoe UI", 7, QFont.Bold)
        # Правка C: шрифт надписи «CLIP» внутри лампы (создаётся один раз)
        self._font_clip = QFont("Segoe UI", 6, QFont.Bold)
        self._pen_track = QPen(QColor("#2a231e"), 1.0)
        self._pen_peak = QPen(QColor("#f5eee6"), 1.5)
        self._br_bg = QBrush(self._c_bg)
        self._br_ok = QBrush(self._c_ok)
        self._br_warn = QBrush(self._c_warn)
        self._br_clip = QBrush(self._c_clip)
        self._br_off = QBrush(self._c_off)
        self._br_gate_off = QBrush(self._c_gate_off)
        self._br_gate_on = QBrush(self._c_gate_on)

    # --- данные ---

    def set_level(self, level_db: float, peak_db: float = None, gate_open: bool = False, clip: bool = False) -> None:
        try:
            lvl = float(level_db)
        except (TypeError, ValueError):
            lvl = self.MIN_DB
        lvl = max(self.MIN_DB, min(self.MAX_DB, lvl))
        pk = lvl if peak_db is None else max(self.MIN_DB, min(self.MAX_DB, float(peak_db)))
        go = bool(gate_open)
        cp = bool(clip)
        if (
            abs(lvl - self._level_db) < 0.25
            and abs(pk - self._peak_db) < 0.25
            and go == self._gate_open
            and cp == self._clip
        ):
            return
        self._level_db = lvl
        self._peak_db = pk
        self._gate_open = go
        self._clip = cp
        self.update()

    def level_db(self) -> float:
        return self._level_db

    def reset(self) -> None:
        self._level_db = self.MIN_DB
        self._peak_db = self.MIN_DB
        self._gate_open = False
        self._clip = False
        self.update()

    # --- отрисовка ---

    def _db_to_frac(self, db: float) -> float:
        span = self.MAX_DB - self.MIN_DB
        if span <= 0:
            return 0.0
        return max(0.0, min(1.0, (db - self.MIN_DB) / span))

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        w = float(self.width())
        h = float(self.height())
        p.fillRect(self.rect(), self._c_bg)

        # Индикатор gate слева (6×h)
        gate_rect = QRectF(2.0, 3.0, 6.0, max(4.0, h - 6.0))
        p.setPen(Qt.NoPen)
        p.setBrush(self._br_gate_on if self._gate_open else self._br_gate_off)
        p.drawRoundedRect(gate_rect, 2.0, 2.0)

        # Подпись дБ справа
        txt_w = 44.0
        bar_x = 12.0
        # Правка C: справа от шкалы резервируем место под лампу CLIP
        clip_w = self.CLIP_LAMP_W
        bar_w = max(20.0, w - bar_x - txt_w - clip_w - self.CLIP_GAP - 4.0)
        gap = 2.0
        seg_w = max(2.0, (bar_w - gap * (self.SEGMENTS - 1)) / float(self.SEGMENTS))

        level_frac = self._db_to_frac(self._level_db)
        peak_frac = self._db_to_frac(self._peak_db)
        bar_y = 3.0
        bar_h = max(4.0, h - 6.0)

        p.setPen(self._pen_track)
        p.setBrush(self._br_off)
        p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 2.0, 2.0)

        p.setPen(Qt.NoPen)
        for i in range(self.SEGMENTS):
            seg_frac_end = (i + 1) / float(self.SEGMENTS)
            seg_db = self.MIN_DB + seg_frac_end * (self.MAX_DB - self.MIN_DB)
            if seg_frac_end > level_frac + 1e-6:
                break
            if seg_db >= self.CLIP_DB:
                brush = self._br_clip
            elif seg_db >= self.WARN_DB:
                brush = self._br_warn
            else:
                brush = self._br_ok
            x = bar_x + i * (seg_w + gap)
            p.setBrush(brush)
            p.drawRoundedRect(QRectF(x, bar_y, seg_w, bar_h), 1.5, 1.5)

        # Пик-холд
        if peak_frac > 0.0:
            px = bar_x + peak_frac * bar_w
            p.setPen(self._pen_peak)
            p.drawLine(int(px), int(bar_y + 1), int(px), int(bar_y + bar_h - 1))

        # Правка C: лампа CLIP (залипает на 1.5 с в AudioIn). Горит красным,
        # пока clip == True; в покое — тёмная с приглушённой надписью.
        clip_x = bar_x + bar_w + self.CLIP_GAP
        clip_rect = QRectF(clip_x, bar_y, clip_w, bar_h)
        p.setPen(Qt.NoPen)
        p.setBrush(self._br_clip if self._clip else self._br_off)
        p.drawRoundedRect(clip_rect, 2.0, 2.0)
        p.setFont(self._font_clip)
        p.setPen(self._c_clip_text if self._clip else self._c_lamp_off_text)
        p.drawText(clip_rect, Qt.AlignCenter, "CLIP")
        p.setFont(self._font)

        # Число дБ
        p.setFont(self._font)
        p.setPen(self._c_text)
        db_txt = "--" if self._level_db <= self.MIN_DB + 0.01 else f"{self._level_db:.0f} dB"
        p.drawText(QRectF(w - txt_w, 0.0, txt_w - 2.0, h), Qt.AlignVCenter | Qt.AlignRight, db_txt)
        p.end()
