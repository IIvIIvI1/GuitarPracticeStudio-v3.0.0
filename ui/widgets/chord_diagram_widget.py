"""D3 (v3.0.0): компактная карточка «текущий аккорд + аппликация».

Показывает название аккорда (с учётом транспонирования), тональность песни и
гриф в той же ориентации, что и основной гребень приложения: струны идут
ГОРИЗОНТАЛЬНО (1-я, самая высокая — сверху), лады — вертикально; порожек слева.
Прижатые струны — точки, тоника — акцент #10b981 (заливка + кольцо), открытые
струны «○» и незвучащие «×» — слева от порожка, при смещении формы над первым
ладом появляется подпись «5fr». Струны светлее и толще ладов, чтобы читались.

Правило 60 FPS: все QPen/QBrush/QColor/QFont/QRectF создаются в __init__ или
в _rebuild (вызывается из set_chord/set_key/set_language), в paintEvent —
только чтение кэша. Данные приходят из core.chord_analyzer (ChordShape),
виджет не знает про Transport и не импортирует core.
"""

from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ui.i18n import tr

DOT_RADIUS = 5.5
MAX_FRET_ROWS = 5


class ChordDiagramWidget(QWidget):
    """Карточка аккорда: название, тональность, гриф с прижатыми струнами и тоникой."""

    CARD_W = 176
    CARD_H = 130
    DOT_R = DOT_RADIUS
    MAX_FRETS_SHOWN = MAX_FRET_ROWS
    MARK_OPEN = "○"
    MARK_MUTED = "×"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setFixedSize(self.CARD_W, self.CARD_H)
        self._lang = "ru"

        self._name = ""
        self._key = ""
        self._key_text = ""
        self._none_text = ""
        self._frets = ()
        self._tonic = ()
        self._base_fret = 1
        self._has_box = False
        self._shown_base = 1
        self._base_text = ""
        self._shown_state = None

        # --- Кэш рисования (создаётся один раз) ---
        self._c_bg = QColor("#1a1613")
        self._c_border = QColor("#2a231e")
        self._c_text = QColor("#f5eee6")
        self._c_muted = QColor("#9c9186")
        self._c_accent = QColor("#10b981")
        # D3: струны — тёплый светло-серый #857567 и толщина 1.6 (лады — тусклые 1.0),
        # чтобы линии струн читались на фоне карточки #1a1613
        self._c_string = QColor("#857567")
        self._c_fret = QColor("#3a3129")
        self._font_name = QFont("Segoe UI", 12, QFont.Bold)
        self._font_small = QFont("Segoe UI", 8)
        self._pen_border = QPen(self._c_border, 1.0)
        self._pen_string = QPen(self._c_string, 1.6)
        self._pen_fret = QPen(self._c_fret, 1.0)
        self._pen_nut = QPen(self._c_text, 2.0)
        self._pen_accent = QPen(self._c_accent, 1.6)
        self._br_bg = QBrush(self._c_bg)
        self._br_dot = QBrush(self._c_text)
        self._br_tonic = QBrush(self._c_accent)

        # --- Геометрия (постоянная: виджет фиксированного размера) ---
        # Горизонтальный гриф (как основной гребень): струны идут слева направо
        # (1-я, высокая — сверху), лады — вертикально, порожек слева;
        # слева от порожка — метки ○/×, над 1-м ладом — подпись «5fr».
        self._card_rect = QRectF(0.5, 0.5, self.CARD_W - 1.0, self.CARD_H - 1.0)
        self._name_rect = QRectF(12.0, 6.0, 98.0, 22.0)
        self._key_rect = QRectF(104.0, 8.0, 60.0, 18.0)
        self._box_x0 = 46.0
        self._box_x1 = 162.0
        self._box_y0 = 52.0
        self._box_y1 = 118.0
        self._fret_w = (self._box_x1 - self._box_x0) / float(self.MAX_FRETS_SHOWN)
        self._fret_label_rect = QRectF(self._box_x0, self._box_y0 - 20.0, self._fret_w, 14.0)

        # --- Кэш содержимого (пересчитывается в _rebuild) ---
        self._line_items: list = []    # (x1, y1, x2, y2) — струны
        self._fret_lines: list = []    # (x1, y1, x2, y2) — лады
        self._dots: list = []          # (QRectF, is_tonic)
        self._rings: list = []         # QRectF — обводка тоники
        self._marks: list = []         # (QRectF, текст, is_tonic)

        self._update_texts()

    # --- Локализация ---

    def _tr(self, key: str, ru_fb: str, en_fb: str) -> str:
        val = tr(self._lang, key)
        if not val or val == key or key in val:
            return ru_fb if self._lang == "ru" else en_fb
        return val

    def _update_texts(self) -> None:
        self._none_text = self._tr("chord_none", "Нет аккорда", "No chord")
        tip = self._tr(
            "chord_tip",
            "Текущий аккорд табулатуры и его аппликация (учитывает транспонирование)",
            "Current tab chord and its fingering (follows transposition)",
        )
        key_lbl = self._tr("chord_key", "Тональность", "Key")
        self.setToolTip(f"{tip}\n{key_lbl}: {self._key or '—'}")
        self.update()

    def set_language(self, lang) -> None:
        """Язык подсказок («Нет аккорда» / «No chord», tooltip)."""
        new_lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        if new_lang == self._lang:
            return
        self._lang = new_lang
        self._update_texts()

    # --- Данные ---

    def chord_name(self) -> str:
        return self._name

    def key_name(self) -> str:
        return self._key

    def frets(self) -> tuple:
        return tuple(self._frets)

    def tonic_strings(self) -> tuple:
        return tuple(self._tonic)

    def base_fret(self) -> int:
        return int(self._shown_base)

    def has_shape(self) -> bool:
        return bool(self._has_box)

    def set_key(self, key) -> None:
        """Тональность песни (короткая подпись «C», «Am», «F#m»); "" — нет данных."""
        value = str(key or "").strip()
        if value == self._key:
            return
        self._key = value
        self._key_text = value
        self._update_texts()

    def clear(self) -> None:
        self.set_chord("", None)

    def set_chord(self, name, shape=None) -> None:
        """Текущий аккорд + аппликация (ChordShape из core.chord_analyzer или None)."""
        value = str(name or "").strip()
        frets = tuple(getattr(shape, "frets", ()) or ()) if shape is not None else ()
        tonic = tuple(getattr(shape, "tonic_strings", ()) or ()) if shape is not None else ()
        base = int(getattr(shape, "base_fret", 1) or 1) if shape is not None else 1
        state = (value, frets, tonic, base)
        if state == self._shown_state:
            return
        self._shown_state = state
        self._name = value
        self._frets = frets
        self._tonic = tonic
        self._base_fret = base
        self._rebuild()
        self._update_texts()

    # --- Геометрия содержимого (не в paintEvent) ---

    def _rebuild(self) -> None:
        self._line_items = []
        self._fret_lines = []
        self._dots = []
        self._rings = []
        self._marks = []
        self._base_text = ""
        self._shown_base = 1
        self._has_box = False

        frets = tuple(int(f) for f in (self._frets or ()))
        n = len(frets)
        if n <= 0:
            return
        self._has_box = True

        x0 = self._box_x0
        x1 = self._box_x1
        y0 = self._box_y0
        y1 = self._box_y1
        fret_w = self._fret_w
        step = (y1 - y0) / float(n - 1) if n > 1 else 0.0

        positive = [f for f in frets if f > 0]
        base = 1 if (not positive or max(positive) <= 4) else min(positive)
        if positive and (max(positive) - base) >= self.MAX_FRETS_SHOWN:
            base = max(1, max(positive) - self.MAX_FRETS_SHOWN + 1)
        self._shown_base = int(base)
        self._base_text = f"{base}fr" if base > 1 else ""

        # Струны — горизонтальные линии: 1-я (высокая) сверху, N-я снизу.
        ys = []
        for i in range(n):
            y = (y0 + i * step) if n > 1 else (y0 + y1) * 0.5
            ys.append(y)
            self._line_items.append((x0, y, x1, y))
        # Лады и порожек — вертикальные линии: 5 столбцов-ладов слева направо.
        for k in range(self.MAX_FRETS_SHOWN + 1):
            x = x0 + k * fret_w
            self._fret_lines.append((x, y0, x, y1))

        radius = float(self.DOT_R)
        tonic = set(int(s) for s in (self._tonic or ()))
        for i, fret in enumerate(frets):
            y = ys[i]
            is_tonic = (i + 1) in tonic
            if fret < 0:
                self._marks.append((QRectF(x0 - 22.0, y - 7.0, 18.0, 14.0), self.MARK_MUTED, is_tonic))
            elif fret == 0:
                self._marks.append((QRectF(x0 - 22.0, y - 7.0, 18.0, 14.0), self.MARK_OPEN, is_tonic))
            else:
                cell = fret - base
                if cell < 0 or cell >= self.MAX_FRETS_SHOWN:
                    continue
                cx = x0 + (cell + 0.5) * fret_w
                self._dots.append((QRectF(cx - radius, y - radius, 2.0 * radius, 2.0 * radius), is_tonic))
                if is_tonic:
                    self._rings.append(
                        QRectF(
                            cx - radius - 2.5,
                            y - radius - 2.5,
                            2.0 * radius + 5.0,
                            2.0 * radius + 5.0,
                        )
                    )

    # --- Отрисовка (0 конструкторов Qt) ---

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)
        p.setRenderHint(QPainter.TextAntialiasing, True)

        p.setPen(self._pen_border)
        p.setBrush(self._br_bg)
        p.drawRoundedRect(self._card_rect, 8.0, 8.0)

        if self._name:
            p.setFont(self._font_name)
            p.setPen(self._c_accent)
            p.drawText(self._name_rect, Qt.AlignVCenter | Qt.AlignLeft, self._name)
        else:
            p.setFont(self._font_small)
            p.setPen(self._c_muted)
            p.drawText(self._name_rect, Qt.AlignVCenter | Qt.AlignLeft, self._none_text)
        if self._key_text:
            p.setFont(self._font_small)
            p.setPen(self._c_muted)
            p.drawText(self._key_rect, Qt.AlignVCenter | Qt.AlignRight, self._key_text)

        if self._has_box:
            # Сначала тусклые вертикальные лады, поверх них — яркие горизонтальные
            # струны (струны читаются как главные линии грифа).
            p.setPen(self._pen_fret)
            for x1, y1, x2, y2 in self._fret_lines:
                p.drawLine(int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2)))
            p.setPen(self._pen_string)
            for x1, y1, x2, y2 in self._line_items:
                p.drawLine(int(round(x1)), int(round(y1)), int(round(x2)), int(round(y2)))
            if self._shown_base <= 1:
                # Порожек — толстая светлая вертикальная линия слева
                p.setPen(self._pen_nut)
                p.drawLine(
                    int(round(self._box_x0)),
                    int(round(self._box_y0)),
                    int(round(self._box_x0)),
                    int(round(self._box_y1)),
                )
            elif self._base_text:
                p.setFont(self._font_small)
                p.setPen(self._c_muted)
                p.drawText(self._fret_label_rect, Qt.AlignCenter, self._base_text)

            p.setPen(Qt.NoPen)
            for rect, is_tonic in self._dots:
                p.setBrush(self._br_tonic if is_tonic else self._br_dot)
                p.drawEllipse(rect)
            if self._rings:
                p.setBrush(Qt.NoBrush)
                p.setPen(self._pen_accent)
                for rect in self._rings:
                    p.drawEllipse(rect)
            if self._marks:
                p.setFont(self._font_small)
                for rect, text, is_tonic in self._marks:
                    if is_tonic:
                        p.setPen(self._c_accent)
                    else:
                        p.setPen(self._c_muted)
                    p.drawText(rect, Qt.AlignCenter, text)
        p.end()
