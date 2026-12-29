import numpy as np
from PySide6.QtCore import Qt, QRectF, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics, QPainter, QPen
from PySide6.QtWidgets import QWidget

from ui.i18n import tr
from ui.widgets.sync_points_overlay import SyncPointsOverlay

try:  # v3.0.0: частота MP3-буфера (fallback — если модуль недоступен)
    from core.mp3_loader import TARGET_SAMPLE_RATE
except Exception:  # pragma: no cover - зависит от окружения
    TARGET_SAMPLE_RATE = 48000

# --- Геометрия (B5.3): сверху полоса секций, ниже — тело карты с петлёй A-B ---
CARD_PAD = 6.0
STRIP_TOP = 3.0
STRIP_BOTTOM = 17.0   # базовая полоса для высоты 48 px (legacy-константа)
BODY_TOP = 19.0       # базовое тело для высоты 48 px (legacy-константа)
MIN_LABEL_W = 24.0
WIDGET_HEIGHT = 58        # C3.2: компактная высота в обычном режиме
WIDGET_HEIGHT_SYNC = 128  # C3.4: раскрытие в sync-режиме (две дорожки пиков по 28 px)
WIDGET_HEIGHT_SYNC_VISUAL = 128  # v3.0.0: режим визуального сдвига — ОДНА общая дорожка пиков
PEAK_ROW_H_VISUAL = 44.0  # v3.0.0: высота общей дорожки пиков Tab+MP3 (наложение)
STRIP_H_REF = 24.0        # высота полосы секций при 96 px (масштабируется от высоты)
STRIP_H_MAX = 24.0        # C3.4: полоса секций не растёт выше 24 px (место для пиков)
ZOOM_LEVELS = (1, 2, 4)   # C3.1: горизонтальный зум в режиме синхронизации
PEAK_ROW_H = 28.0         # C3.4: высота одной дорожки пиков (было ~7 px)
PEAK_ROW_GAP = 2.0        # C3.3: зазор между полосами пиков Tab и MP3
PEAK_STRIP_H = 2.0 * PEAK_ROW_H + PEAK_ROW_GAP  # C3.4: 58 px на обе дорожки
PEAK_COLUMN_W = 2.0       # v3.0.0: ширина столбика пика после прореживания
PEAK_BIN_GROUP_PITCH = 4.0  # v3.0.0: шаг колонок (2 px столбик + 2 px зазор → ≤ 480 колонок на 1920 px)
PEAK_BIN_GROUP = 4        # v3.0.0: усреднение по 4 бинам (прореживание «леса»)
PEAK_MIN_H = 1.5          # C3.4: минимальная видимая высота пика
PEAK_CAP_RATIO = 0.55     # C3.4: доля высоты строки, выше которой рисуется шапка
PEAK_WEAK_RATIO = 0.45    # v3.0.0: пики слабее — рисуются бледной кистью
PEAK_STRONG_RATIO = 0.75  # v3.0.0: сильные пики — яркая кисть + «шапка»
PEAK_MIN_HEIGHT_RATIO = 0.25  # v3.0.0: h = row_h * (0.25 + 0.75 * strength)
# v3.0.0 (Фаза C): два уровня пиков — приглушённый фон и яркие опорные ВЧ-атаки
PEAK_HF_COLUMN_W = 1.5        # ширина столбика опорного пика (тоньше фонового)
PEAK_HF_COLUMN_PITCH = 2.0    # шаг опорных пиков (2 px — атаки читаются чётко)
HF_ROW_RATIO = 0.9            # высота опорного пика = row_h * 0.9 * strength
BG_ROW_RATIO = 0.35           # высота фонового столбика = row_h * 0.35 * strength
BAR_LINE_W = 1.0          # C3.4: ширина риски начала такта
BAR_LABEL_GAP = 10.0      # C3.4: минимальный зазор между подписями тактов
BAR_LABEL_H = 12.0        # C3.4: высота прямоугольника подписи такта
# v3.0.0 (Фаза 3): визуальный сдвиг MP3 мышью/колесом
WHEEL_OFFSET_STEP_MS = 10        # колесо над рядом MP3: ±10 мс за щелчок
WHEEL_OFFSET_STEP_FAST_MS = 50   # Shift + колесо: ±50 мс
MAX_OFFSET_SHIFT_MS = 60000      # предохранитель от «убегания» сдвига при drag
# v3.0.0 (виртуальные пики): допуск «опорные пики совпали» для пунктирной связи
LINK_TOLERANCE_MS = 25.0         # допуск «опорные пики совпали» для пунктирной связи
LINK_MAX_LINKS = 240             # не больше стольких пунктирных связей за кадр
LINK_MAX_PEAKS = 4000            # прореживание пиков при поиске совпадений

# Палитра секций: ключевые слова названия (ru + en) -> индекс цвета
_SECTION_KEYWORDS = (
    ("intro", 0),
    ("вступ", 0),
    ("verse", 1),
    ("куплет", 1),
    ("chorus", 2),
    ("припев", 2),
    ("bridge", 3),
    ("бридж", 3),
    ("solo", 4),
    ("соло", 4),
    ("outro", 5),
    ("harmony", 5),
    ("coda", 5),
)
_SECTION_RGB = (
    (74, 127, 158),   # 0 intro           — стальной синий
    (16, 185, 129),   # 1 verse           — изумруд (главный акцент)
    (217, 139, 58),   # 2 chorus          — янтарь
    (125, 107, 176),  # 3 bridge          — фиолет
    (192, 106, 138),  # 4 solo            — роза
    (107, 98, 87),    # 5 outro/harmony/… — тёплый серый
)
_DEFAULT_SECTION = 5


def section_palette_id(title: str) -> int:
    """B5.3: индекс цвета палитры секций по названию (Intro/Verse/Chorus/…)."""
    low = str(title or "").strip().lower()
    for key, idx in _SECTION_KEYWORDS:
        if key in low:
            return idx
    return _DEFAULT_SECTION


class MinimapWidget(QWidget):
    """Сквозная карта всей композиции: плашки секций, петля A-B, тепловая карта ошибок.

    B5.3: верхняя полоса (3..17 px) — секции песни, основное тело — петля A-B.
    Приоритет hit-test: клик по полосе всегда обрабатывается как выбор секции
    и никогда не сбрасывает/не сдвигает петлю A-B.
    """

    seekSegment = Signal(int)        # клик в теле: перейти к сегменту
    seekSection = Signal(int)        # клик по плашке секции: seg_index начала секции
    loopRangeSelected = Signal(int, int)  # перетаскивание в теле: индексы сегментов A..B
    sync_map_changed = Signal(object)     # C2: карта опорных точек изменена в overlay
    zoom_changed = Signal(int)            # C3.1: уровень зума 1x/2x/4x
    view_changed = Signal(int)            # C3.1: сдвиг видимого окна (view_start_sample)
    # v3.0.0: ОДИН путь жеста — три сигнала с РАЗНЫМИ именами (петля невозможна):
    #   mp3_offset_dragged       — ТОЛЬКО drag/колесо мини-карты (живой сдвиг)
    #   mp3_offset_drag_released — ТОЛЬКО mouseRelease (фиксация сдвига в файл)
    #   (обратный путь: transport.mp3_offset_applied -> set_mp3_offset, пассивный)
    mp3_offset_dragged = Signal(int)
    mp3_offset_drag_released = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(WIDGET_HEIGHT)
        self.setCursor(Qt.PointingHandCursor)
        self.setMouseTracking(True)

        self._segments = []
        self._current_idx = 0
        self._loop_start = 0
        self._loop_end = None
        self._error_counts = {}

        self._sections = []
        self._hover_section = None
        self._lang = "ru"

        self._drag_anchor = None
        self._drag_current = None
        self._dragging = False

        # C3.1: горизонтальный зум и видимое окно в режиме синхронизации
        self._zoom = 1
        self._view_start_sample = 0
        self._tab_total = 0
        self._mp3_total = 0
        self._strip_bottom = STRIP_BOTTOM
        self._view_start_ratio = 0.0
        self._view_span_ratio = 1.0

        # C2: редактор опорных точек синхронизации поверх карты (скрыт по умолчанию)
        self._sync_editing = False
        self._loop_dragging_enabled = True
        self._sync_overlay = SyncPointsOverlay(self)
        self._sync_overlay.setGeometry(self.rect())
        self._sync_overlay.setVisible(False)
        self._sync_overlay.sync_map_changed.connect(self._on_sync_map_changed)

        # C3.3: пиковые огибающие Tab/MP3 (полоса под телом карты в sync-режиме)
        self._tab_env = None
        self._mp3_env = None
        # v3.0.0 (Фаза C): ВЧ-огибающие (опорные атаки) и их кэш прямоугольников
        self._tab_hf_env = None
        self._mp3_hf_env = None
        self._peak_hf_tab = []
        self._peak_hf_mp3 = []
        self._mp3_offset_ms = 0
        self._peak_rects_tab = []
        self._peak_rects_mp3 = []
        self._peak_strip_top = 0.0
        self._peak_strip_bottom = 0.0
        # C3.4: яркие «шапки» пиков, сетка тактов и дорожки (кэш — только чтение в paint)
        self._peak_caps_tab = []
        self._peak_caps_mp3 = []
        self._measure_starts = []
        self._measure_numbers = []
        self._sample_rate_hint = 48000
        self._bar_lines = []
        self._bar_labels = []
        self._tab_row_top = 0.0
        self._mp3_row_top = 0.0
        # v3.0.0: три уровня яркости пиков (слабые / средние / сильные)
        self._peak_mid_tab = []
        self._peak_mid_mp3 = []
        self._peak_strong_tab = []
        self._peak_strong_mp3 = []
        # v3.0.0: рамка «видимое окно табов» (сэмплы + кэш прямоугольника)
        self._tab_vp_start = 0
        self._tab_vp_end = 0
        self._tab_vp_rect = None

        # v3.0.0 (один путь жеста): _mp3_offset_ms — КЭШ значения
        # transport.mp3_offset_ms (источник истины — Transport); passive-сеттер
        # set_mp3_offset() обновляет кэш без эмита и без update().
        self._dragging_mp3 = False
        self._drag_anchor_x = 0.0         # x нажатия (anchor-формула drag)
        self._drag_anchor_t = 0.0         # таб-время (сэмплы) под курсором при нажатии
        self._drag_anchor_offset_ms = 0   # сдвиг на момент нажатия (кэш)
        self._drag_mp3_last_x = 0.0
        # v3.0.0: подсветка ряда MP3 при drag + индикатор «пересчёт звука…»
        self._mp3_row_glow = 0.0
        self._mp3_rebuilding = False
        self._mp3_rebuild_rect = None
        self._peak_links = []
        # v3.0.0: кэш строк пиков Tab (не зависят от сдвига/карты MP3)
        self._tab_rows_key = None
        self._tab_rows_cache = None
        self._points_mode = True          # True — активен редактор точек (оверлей)
        self._peak_row_h = float(PEAK_ROW_H)  # текущая высота дорожки пиков
        self._peak_weak_tab = []
        self._peak_weak_mp3 = []
        self._playhead_sample = 0
        self._row_mark_x = -1.0

        # Кэш отрисовки и геометрии (в paintEvent ничего не создаём)
        self._inner_x = CARD_PAD
        self._inner_w = 10.0
        self._body_top = BODY_TOP
        self._body_bottom = WIDGET_HEIGHT - CARD_PAD
        self._card_rect = QRectF(0.5, 0.5, 1.0, 1.0)
        self._strip_rect = QRectF(CARD_PAD, STRIP_TOP, 10.0, STRIP_BOTTOM - STRIP_TOP)
        self._sec_rects = []
        self._sec_text_rects = []
        self._sec_labels = []
        self._bars = []
        self._loop_rect = None
        self._preview_rect = None
        self._playhead_x = CARD_PAD

        self._build_caches()
        self._rebuild_geometry()

    # --- Кэш кистей/шрифтов (один раз) ---

    def _build_caches(self) -> None:
        self._pen_card = QPen(QColor("#241e1a"), 1.0)
        self._brush_card = QBrush(QColor("#151210"))

        self._pen_loop = QPen(QColor("#10b981"), 1.0)
        self._brush_loop = QBrush(QColor(16, 185, 129, 36))
        self._brush_loop_preview = QBrush(QColor(16, 185, 129, 70))

        self._brush_err_hi = QBrush(QColor("#ef4444"))
        self._brush_err_mid = QBrush(QColor("#f59e0b"))
        # C3.2: деликатная, менее контрастная гребёнка плотности
        self._brush_done = QBrush(QColor(59, 155, 126, 140))
        self._brush_future = QBrush(QColor(59, 49, 43, 170))

        self._pen_playhead = QPen(QColor("#10b981"), 2.2)

        # v3.0.0: одна общая дорожка пиков — Tab изумруд (#10b981), MP3 янтарь (#fbbf24).
        # Яркость: слабые alpha 75–80, средние 140–160, сильные 220–230; «шапки» — только у сильных.
        self._brush_peak_tab_weak = QBrush(QColor(16, 185, 129, 75))
        self._brush_peak_tab_mid = QBrush(QColor(16, 185, 129, 140))
        self._brush_peak_tab_strong = QBrush(QColor(16, 185, 129, 220))
        self._brush_peak_tab_cap = QBrush(QColor(52, 211, 153, 240))
        self._brush_peak_mp3_weak = QBrush(QColor(251, 191, 36, 80))
        self._brush_peak_mp3_mid = QBrush(QColor(251, 191, 36, 160))
        self._brush_peak_mp3_strong = QBrush(QColor(251, 191, 36, 230))
        self._brush_peak_mp3_cap = QBrush(QColor(253, 230, 138, 250))
        # Алиасы прежних имён (совместимость)
        self._brush_peak_tab = self._brush_peak_tab_mid
        self._brush_peak_mp3 = self._brush_peak_mp3_mid
        self._brush_peak_tab_hi = self._brush_peak_tab_cap
        self._brush_peak_mp3_hi = self._brush_peak_mp3_cap

        # v3.0.0 (Фаза C): фон — приглушённый (alpha 80), опорные ВЧ-атаки — яркие
        self._brush_peak_tab_bg = QBrush(QColor(16, 185, 129, 80))
        self._brush_peak_mp3_bg = QBrush(QColor(251, 191, 36, 80))
        self._brush_peak_tab_hf = QBrush(QColor(52, 211, 153, 220))    # #34d399
        self._brush_peak_mp3_hf = QBrush(QColor(253, 230, 138, 230))   # #fde68a

        # v3.0.0: рамка «видимое окно табов» (полупрозрачный прямоугольник по X)
        self._brush_tab_vp = QBrush(QColor(16, 185, 129, 20))
        self._pen_tab_vp = QPen(QColor(16, 185, 129, 90), 1.0)

        # v3.0.0: метки текущей позиции на дорожках Tab и MP3 (только режим точек)
        self._pen_row_mark_tab = QPen(QColor(245, 238, 230, 220), 2.0)
        self._pen_row_mark_mp3 = QPen(QColor(251, 191, 36, 230), 2.0)
        # v3.0.0: рамка ряда MP3 (подсветка drag, оседает 150 мс после отпускания)
        self._pen_mp3_row_active = QPen(QColor(251, 191, 36, 150), 1.0)
        self._mp3_row_frame = None
        # v3.0.0: пунктирная связь совпавших опорных пиков + индикатор «пересчёт звука…»
        self._pen_peak_link = QPen(QColor(245, 238, 230, 110), 1.0)
        self._pen_peak_link.setStyle(Qt.DotLine)
        self._brush_rebuild = QBrush(QColor(251, 191, 36, 140))

        # C3.4: сетка тактов (полупрозрачные риски + подписи «Т.N»/«B.N»)
        # v3.0.0: риски читаются поверх пиков (alpha 55)
        self._brush_bar_line = QBrush(QColor(245, 238, 230, 55))
        self._pen_bar_text = QPen(QColor(245, 238, 230, 150))
        self._bar_font = QFont("Segoe UI", 7)
        self._bar_fm = QFontMetrics(self._bar_font)
        self._bar_text_flags = int(Qt.AlignLeft | Qt.AlignTop)

        self._sec_font = QFont("Segoe UI", 8)
        self._sec_fm = QFontMetrics(self._sec_font)
        self._pen_sec_text = QPen(QColor("#f5eee6"))
        self._sec_text_flags = int(Qt.AlignVCenter | Qt.AlignLeft)

        self._sec_fills = []
        self._sec_borders = []
        self._sec_fills_hover = []
        self._sec_borders_hover = []
        for (r, g, b) in _SECTION_RGB:
            self._sec_fills.append(QBrush(QColor(r, g, b, 60)))
            self._sec_borders.append(QPen(QColor(r, g, b, 170), 1.0))
            self._sec_fills_hover.append(QBrush(QColor(r, g, b, 110)))
            self._sec_borders_hover.append(QPen(QColor(r, g, b, 255), 1.0))

    # --- Публичное API ---

    def set_song_data(self, segments, sections=None, lang=None):
        self._segments = list(segments or [])
        self._current_idx = 0
        self._loop_start = 0
        self._loop_end = None
        self._error_counts.clear()
        self._drag_anchor = None
        self._drag_current = None
        self._dragging = False
        self.set_sections(sections or [], lang=lang)

    def set_language(self, lang) -> None:
        """B5.4/C3.4: язык подсказки секции и подписей тактов («Т.N» / «B.N»)."""
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self._sync_overlay.set_language(self._lang)
        self.setToolTip(self._section_tooltip(self._hover_section))
        if self._measure_starts:
            self._rebuild_geometry()
        self.update()

    def set_sections(self, sections, lang=None):
        """B5.3: секции в нормализованных долях [0..1] (см. ui/song_adapter.sections_to_minimap)."""
        if lang is not None:
            self._lang = "en" if str(lang).strip().lower().startswith("en") else "ru"
        cleaned = []
        for sec in sections or []:
            if not isinstance(sec, dict):
                continue
            title = str(sec.get("title", "") or "").strip()
            if not title:
                continue
            try:
                r0 = float(sec.get("start_ratio", 0.0))
                r1 = float(sec.get("end_ratio", 0.0))
                seg_index = int(sec.get("seg_index", 0))
            except (TypeError, ValueError):
                continue
            r0 = max(0.0, min(1.0, r0))
            r1 = max(0.0, min(1.0, r1))
            if r1 <= r0:
                continue
            try:
                sm = sec.get("start_measure")
                em = sec.get("end_measure")
                start_measure = int(sm) if sm is not None else None
                end_measure = int(em) if em is not None else None
            except (TypeError, ValueError):
                start_measure = None
                end_measure = None
            cleaned.append(
                {
                    "title": title,
                    "start_ratio": r0,
                    "end_ratio": r1,
                    "seg_index": seg_index,
                    "start_measure": start_measure,
                    "end_measure": end_measure,
                    "palette": section_palette_id(title),
                }
            )
        cleaned.sort(key=lambda d: d["start_ratio"])
        self._sections = cleaned
        self._hover_section = None
        self.setToolTip("")
        self._rebuild_geometry()
        self.update()

    def set_state(self, current_idx, loop_start=0, loop_end=None):
        self._current_idx = max(0, int(current_idx))
        self._loop_start = max(0, int(loop_start))
        self._loop_end = loop_end
        self._rebuild_overlay_rects()
        self.update()

    def mark_error(self, seg_idx):
        self._error_counts[seg_idx] = self._error_counts.get(seg_idx, 0) + 1
        self.update()

    def clear_errors(self):
        self._error_counts.clear()
        self.update()

    # --- C2: редактор опорных точек синхронизации ---

    def _sync_target_height(self) -> int:
        """v3.0.0: высота 58 / 128 (sync: редактор точек или общая дорожка пиков)."""
        if not self._sync_editing:
            return int(WIDGET_HEIGHT)
        return int(WIDGET_HEIGHT_SYNC if self._points_mode else WIDGET_HEIGHT_SYNC_VISUAL)

    @property
    def sync_overlay(self) -> SyncPointsOverlay:
        """Оверлей редактора точек синхронизации (для проводки и тестов)."""
        return self._sync_overlay

    def is_sync_editing(self) -> bool:
        return self._sync_editing

    def set_sync_editing_enabled(self, enabled: bool) -> None:
        """Включает/выключает редактор точек.

        В режиме редактирования overlay лежит поверх карты и перехватывает
        клики/drag (приоритет: точки синхронизации > полоса секций > тело),
        а перетаскивание петли A-B отключается.
        """
        enabled = bool(enabled)
        self._sync_editing = enabled
        self._loop_dragging_enabled = not enabled
        self._sync_overlay.setVisible(enabled)
        # C3.2/v3.0.0: адаптивная высота — 128 px (редактор точек) / 144 px (визуальный сдвиг)
        target_h = self._sync_target_height()
        if self.height() != target_h or self.minimumHeight() != target_h:
            self.setFixedHeight(target_h)
            self._rebuild_geometry()
            self._sync_overlay.setGeometry(self.rect())
        if enabled:
            self._sync_overlay.raise_()
            self._drag_anchor = None
            self._drag_current = None
            self._dragging = False
            self._sync_overlay_view()
            self._rebuild_overlay_rects()
        else:
            # C3.1: вне режима синхронизации зум всегда 1x (как раньше)
            had_zoom = self._zoom != 1 or self._view_start_sample != 0
            self._zoom = 1
            self._view_start_sample = 0
            # v3.0.0: незавершённый drag сдвига MP3 отбрасывается
            self._dragging_mp3 = False
            self._mp3_row_glow = 0.0
            self.setCursor(Qt.PointingHandCursor)
            self._sync_overlay_view()
            if had_zoom:
                self._rebuild_geometry()
                self.zoom_changed.emit(1)
        self.update()

    def set_sync_map(self, sync_map) -> None:
        """Передаёт карту опорных точек в overlay (без эмита sync_map_changed)."""
        self._sync_overlay.set_sync_map(sync_map)
        # C3.3: окно пиков MP3 зависит от карты — пересчитываем кэш
        self._rebuild_peak_rects()
        self.update()

    def set_durations(self, tab_samples: int, mp3_samples: int) -> None:
        """Длительности в сэмплах: табулатура и декодированный MP3."""
        try:
            self._tab_total = max(0, int(tab_samples or 0))
        except (TypeError, ValueError):
            self._tab_total = 0
        try:
            self._mp3_total = max(0, int(mp3_samples or 0))
        except (TypeError, ValueError):
            self._mp3_total = 0
        self._clamp_view_start()
        self._sync_overlay.set_song_duration(self._tab_total, self._mp3_total)
        self._sync_overlay_view()
        self._rebuild_geometry()
        self.update()

    # --- C3.3: пиковые огибающие Tab/MP3 на мини-карте ---

    @property
    def peak_rects_tab(self) -> list:
        """Кэш прямоугольников пиков Tab (только чтение; используется тестами)."""
        return self._peak_rects_tab

    @property
    def peak_rects_mp3(self) -> list:
        """Кэш прямоугольников пиков MP3 (только чтение; используется тестами)."""
        return self._peak_rects_mp3

    def has_peaks(self) -> bool:
        return bool(
            self._peak_rects_tab
            or self._peak_rects_mp3
            or self._peak_hf_tab
            or self._peak_hf_mp3
        )

    @property
    def peak_hf_rects_tab(self) -> list:
        """v3.0.0 (Фаза C): кэш ярких опорных пиков Tab (только чтение)."""
        return self._peak_hf_tab

    @property
    def peak_hf_rects_mp3(self) -> list:
        """v3.0.0 (Фаза C): кэш ярких опорных пиков MP3 (только чтение)."""
        return self._peak_hf_mp3

    def set_peak_envelopes(
        self,
        tab_env=None,
        mp3_env=None,
        mp3_offset_ms: int = 0,
        tab_hf=None,
        mp3_hf=None,
    ) -> None:
        """C3.3: RAW-огибающие пиков Tab/MP3 для полосы под картой.

        v3.0.0 (виртуальные пики): принимает ТОЛЬКО сырые (raw) огибающие —
        БЕЗ sync_map и без пересчёта. Карта точек приходит отдельно
        (set_sync_map), сдвиг — отдельно (set_mp3_offset); трансляция окна
        «таб -> MP3» делается при отрисовке (forward-окно, без inverse).
        mp3_offset_ms — начальное значение кэша сдвига (совместимость вызовов).
        tab_hf / mp3_hf — ВЧ-огибающие (опорные атаки): два уровня дорожки.
        Рисуются только в режиме синхронизации (set_sync_editing_enabled(True)).
        """
        self._tab_env = tab_env
        self._mp3_env = mp3_env
        self._tab_hf_env = tab_hf
        self._mp3_hf_env = mp3_hf
        # v3.0.0: новые огибающие — кэш строк Tab пересобирается
        self._tab_rows_key = None
        self._tab_rows_cache = None
        try:
            base = int(mp3_offset_ms or 0)
        except (TypeError, ValueError):
            base = 0
        # v3.0.0: оверлей получает тот же сдвиг MP3, что и дорожка пиков
        # (точки SyncMap — абсолютные); кэш пиков пересобирается.
        self._set_offset_cache(base)
        self._rebuild_peak_rects()
        self.update()

    # --- v3.0.0 (Фаза 3): визуальный сдвиг MP3 (drag/колесо ряда MP3) ---

    def set_points_editing_enabled(self, enabled: bool) -> None:
        """Включает/выключает редактор опорных точек поверх карты.

        Основной sync-режим — визуальный сдвиг MP3 (два ряда пиков, drag и
        колесо). Редактор точек — продвинутый режим («Дополнительно →
        Редактор точек»): пока он выключен, оверлей прозрачный для мыши.
        """
        enabled = bool(enabled)
        self._points_mode = enabled
        setter = getattr(self._sync_overlay, "set_points_interactive", None)
        if callable(setter):
            setter(enabled)
        if not enabled:
            self._dragging_mp3 = False
            self._mp3_row_glow = 0.0
            self.setCursor(Qt.PointingHandCursor)
        # v3.0.0: геометрия пересобирается всегда — в визуальном режиме одна
        # общая дорожка пиков (44 px), в редакторе точек — две по 28 px
        if self._sync_editing:
            target_h = self._sync_target_height()
            if self.height() != target_h or self.minimumHeight() != target_h:
                self.setFixedHeight(target_h)
            self._rebuild_geometry()
            self._sync_overlay.setGeometry(self.rect())
        self.update()

    def is_points_editing_enabled(self) -> bool:
        return bool(self._points_mode)

    def mp3_pending_offset_ms(self) -> int:
        """v3.0.0: сдвиг MP3 (кэш значения transport.mp3_offset_ms).

        Предпросмотра больше нет: живой сдвиг уходит в Transport сразу и
        возвращается сигналом mp3_offset_applied — значение всегда одно.
        """
        return int(self._mp3_offset_ms)

    def set_mp3_offset(self, ms) -> None:
        """v3.0.0: ПАССИВНЫЙ сеттер сдвига MP3 (кэш значения Transport).

        НЕ эмитит НИ ОДНОГО сигнала и НЕ вызывает update() — иначе связка
        transport.mp3_offset_applied -> minimap.set_mp3_offset дала бы петлю.
        Перерисовку запускает жест (mouseMove/mouseRelease) или окно.
        Неизменное значение — no-op.
        """
        try:
            value = int(ms or 0)
        except (TypeError, ValueError):
            return
        self._set_offset_cache(value)

    def _set_offset_cache(self, value: int) -> bool:
        """Пишет кэш сдвига (мини-карта + оверлей точек) и кэш пиков.

        True — значение изменилось. НИ сигналов, НИ update() (см. set_mp3_offset).
        """
        value = int(value)
        if value == int(self._mp3_offset_ms):
            return False
        self._mp3_offset_ms = value
        # оверлей получает тот же сдвиг (точки SyncMap — абсолютные координаты MP3)
        setter = getattr(self._sync_overlay, "set_mp3_offset_ms", None)
        if callable(setter):
            setter(value)
        self._rebuild_peak_rects()
        return True

    def nudge_mp3_offset(self, delta_ms: int) -> int:
        """v3.0.0: шаг сдвига MP3 (±10/±50 мс) — путь колеса над дорожкой MP3.

        Живой шаг (mp3_offset_dragged) + фиксация шага (mp3_offset_drag_released):
        колесо — дискретный жест без mouseRelease, поэтому фиксируем сразу.
        """
        if not self._sync_editing:
            return int(self._mp3_offset_ms)
        try:
            delta = int(delta_ms)
        except (TypeError, ValueError):
            return int(self._mp3_offset_ms)
        return self._wheel_mp3_offset(delta)

    def set_playhead_sample(self, sample) -> None:
        """v3.0.0: позиция воспроизведения (сэмплы) — курсор на карте и метки пиков."""
        try:
            value = max(0, int(sample))
        except (TypeError, ValueError):
            value = 0
        if value == self._playhead_sample:
            return
        self._playhead_sample = value
        self._rebuild_row_mark()
        self._rebuild_overlay_rects()
        self.update()

    def set_tab_viewport(self, start_sample, end_sample) -> None:
        """v3.0.0: видимое окно табов (сэмплы) — рамка на карте в sync-режиме."""
        try:
            start = max(0, int(start_sample))
            end = max(0, int(end_sample))
        except (TypeError, ValueError):
            return
        if end < start:
            start, end = end, start
        if start == self._tab_vp_start and end == self._tab_vp_end:
            return
        self._tab_vp_start = start
        self._tab_vp_end = end
        self._rebuild_tab_viewport_rect()
        self.update()

    def _rebuild_tab_viewport_rect(self) -> None:
        """v3.0.0: кэш прямоугольника «видимое окно табов» (только чтение в paint)."""
        if not self._sync_editing or self._tab_vp_end <= self._tab_vp_start:
            self._tab_vp_rect = None
            return
        tab_total = int(self._tab_total or 0)
        if tab_total <= 0 and self._tab_env is not None:
            tab_total = int(getattr(self._tab_env, "duration_samples", 0) or 0)
        if tab_total <= 0:
            self._tab_vp_rect = None
            return
        right_edge = self._inner_x + self._inner_w
        x0 = max(self._inner_x, min(right_edge, self._ratio_to_x(float(self._tab_vp_start) / float(tab_total))))
        x1 = max(self._inner_x, min(right_edge, self._ratio_to_x(float(self._tab_vp_end) / float(tab_total))))
        if x1 - x0 < 1.5:
            self._tab_vp_rect = None
            return
        top = float(self._body_top)
        bottom = float(self._peak_strip_bottom if self._sync_editing else self._body_bottom)
        self._tab_vp_rect = QRectF(x0, top, x1 - x0, max(1.0, bottom - top))

    def _tab_total_samples(self) -> int:
        """Длительность табулатуры в сэмплах (из данных или из огибающей)."""
        tab_total = int(self._tab_total or 0)
        if tab_total <= 0 and self._tab_env is not None:
            tab_total = int(getattr(self._tab_env, "duration_samples", 0) or 0)
        if tab_total <= 0 and self._tab_hf_env is not None:
            tab_total = int(getattr(self._tab_hf_env, "duration_samples", 0) or 0)
        return max(0, tab_total)

    def _tab_sample_at_x(self, x: float) -> float:
        """v3.0.0: таб-время (сэмплы) под курсором x с учётом зума/прокрутки."""
        tab_total = self._tab_total_samples()
        if tab_total <= 0:
            return 0.0
        frac = (float(x) - float(self._inner_x)) / max(1.0, float(self._inner_w))
        frac = max(0.0, min(1.0, frac))
        ratio = self._view_start_ratio + frac * self._view_span_ratio
        return float(tab_total) * max(0.0, min(1.0, ratio))

    def _mp3_sample_rate(self) -> int:
        """v3.0.0: частота MP3-огибающей (сэмплы/с) для anchor-формулы drag."""
        env = self._mp3_env if self._mp3_env is not None else self._mp3_hf_env
        try:
            sr = int(getattr(env, "sample_rate", 0) or 0)
        except (TypeError, ValueError):
            sr = 0
        if sr <= 0:
            sr = int(self._sample_rate_hint or 0)
        return sr if sr > 0 else int(TARGET_SAMPLE_RATE)

    def _wheel_mp3_offset(self, delta_ms: int) -> int:
        """v3.0.0: шаг колеса над дорожкой MP3: живой сдвиг + фиксация шага.

        Эмитит mp3_offset_dragged (живое применение) и mp3_offset_drag_released
        (запись в tab_mp3.json через Transport): колесо — дискретный жест без
        mouseRelease, поэтому фиксируем сразу.
        """
        value = int(self._mp3_offset_ms) + int(delta_ms)
        value = max(-MAX_OFFSET_SHIFT_MS, min(MAX_OFFSET_SHIFT_MS, value))
        if self._set_offset_cache(value):
            try:
                self.mp3_offset_dragged.emit(int(value))
            except Exception:
                pass
            self.update()
        try:
            self.mp3_offset_drag_released.emit(int(self._mp3_offset_ms))
        except Exception:
            pass
        return int(self._mp3_offset_ms)

    def _mp3_row_rect(self):
        """(top, bottom) дорожки MP3 для hit-test и подсветки.

        v3.0.0: в основном sync-режиме дорожка одна (зеркальная волна) —
        тащить можно по всей её высоте; в редакторе точек — только ряд MP3.
        """
        if self._mp3_row_top <= 0.0:
            return 0.0, 0.0
        if self._points_mode:
            return float(self._mp3_row_top), float(self._mp3_row_top + self._peak_row_h)
        top = float(self._tab_row_top or self._peak_strip_top)
        return top, float(top + self._peak_row_h)

    def in_mp3_row(self, pos) -> bool:
        """v3.0.0: точка pos лежит на дорожке пиков MP3 (её можно тащить)."""
        if pos is None or not self._sync_editing:
            return False
        top, bottom = self._mp3_row_rect()
        if bottom <= 0.0:
            return False
        x = float(pos.x())
        y = float(pos.y())
        if not (self._inner_x <= x <= self._inner_x + self._inner_w):
            return False
        return (top - 2.0) <= y <= (bottom + 2.0)

    def _ms_per_pixel(self) -> float:
        """Сколько миллисекунд табулатуры в одном пикселе видимого окна.

        v3.0.0: шкала ОТРИСОВКИ/колеса (вьюпорт = tab_total / zoom), не таблица.
        Для drag НЕ используется — там anchor-формула по tab_to_mp3 (см. ниже).
        """
        tab_total = int(self._tab_total or 0)
        if tab_total <= 0 and self._tab_env is not None:
            tab_total = int(getattr(self._tab_env, "duration_samples", 0) or 0)
        if tab_total <= 0:
            return 0.0
        span = float(self.view_span_samples() or tab_total)
        sr = max(1, int(self._sample_rate_hint or 48000))
        return (span / max(1.0, float(self._inner_w))) * 1000.0 / float(sr)

    # --- v3.0.0: anchor-drag сдвига MP3 (MP3-семпл под курсором не уезжает) ---

    def _begin_mp3_drag(self, x: float) -> None:
        """anchor-формула: таб-время под курсором + сдвиг на момент нажатия.

        _drag_anchor_offset_ms берётся из КЭША _mp3_offset_ms (он синхронизирован
        сигналом transport.mp3_offset_applied) — Transport напрямую не читается.
        """
        self._dragging_mp3 = True
        self._drag_anchor_x = float(x)
        self._drag_anchor_t = float(self._tab_sample_at_x(x))
        self._drag_anchor_offset_ms = int(self._mp3_offset_ms)
        self._drag_mp3_last_x = float(x)
        self._mp3_row_glow = 1.0
        self.setCursor(Qt.ClosedHandCursor)
        self.update()

    def _drag_mp3_to(self, x: float) -> None:
        """anchor-формула: delta_samples = tab_to_mp3(anchor_t) − tab_to_mp3(t_now).

        delta_ms = delta_samples * 1000 / mp3_sr; new = anchor_offset + delta_ms
        (никакого +=). ЗНАК: drag вправо (t_now растёт) → delta < 0 →
        offset УМЕНЬШАЕТСЯ; пики MP3 при этом визуально едут влево.
        """
        self._drag_mp3_last_x = float(x)
        t_now = float(self._tab_sample_at_x(x))
        smap = self._sync_overlay.sync_map
        try:
            m_anchor = float(smap.tab_to_mp3(int(round(self._drag_anchor_t))))
            m_now = float(smap.tab_to_mp3(int(round(t_now))))
        except Exception:
            m_anchor, m_now = float(self._drag_anchor_t), float(t_now)
        sr = float(max(1, int(self._mp3_sample_rate())))
        delta_ms = (m_anchor - m_now) * 1000.0 / sr
        value = float(self._drag_anchor_offset_ms) + delta_ms
        value = max(-MAX_OFFSET_SHIFT_MS, min(MAX_OFFSET_SHIFT_MS, value))
        value = int(round(value))
        if self._set_offset_cache(value):
            try:
                self.mp3_offset_dragged.emit(int(value))
            except Exception:
                pass
            self.update()

    def set_mp3_rebuilding(self, rebuilding: bool) -> None:
        """v3.0.0: тонкая строка «пересчёт звука…» на дорожке MP3.

        Ставится, пока Transport в фоне строит выровненный буфер (ресемплер).
        Пики при этом НЕ прыгают: они всегда из raw + трансформация в paint.
        """
        value = bool(rebuilding)
        if value == self._mp3_rebuilding:
            return
        self._mp3_rebuilding = value
        self.update()

    def is_mp3_rebuilding(self) -> bool:
        return bool(self._mp3_rebuilding)

    def _rebuild_row_mark(self) -> None:
        """v3.0.0: x-координата метки позиции на дорожках (только режим точек).

        В основном sync-режиме (одна общая дорожка) курсор один — бирюзовая
        линия по `_playhead_sample`, отдельные метки ряда не рисуются.
        """
        tab_total = int(self._tab_total or 0)
        if tab_total <= 0 and self._tab_env is not None:
            tab_total = int(getattr(self._tab_env, "duration_samples", 0) or 0)
        if not self._sync_editing or tab_total <= 0 or not self._points_mode:
            self._row_mark_x = -1.0
            return
        ratio = float(self._playhead_sample) / float(tab_total)
        ratio = max(0.0, min(1.0, ratio))
        self._row_mark_x = float(self._ratio_to_x(ratio))

    # --- C3.4: сетка тактов и яркие «шапки» пиков ---

    @property
    def bar_lines(self) -> list:
        """Кэш вертикальных рисок тактов (QRectF, только чтение; для тестов)."""
        return self._bar_lines

    @property
    def bar_labels(self) -> list:
        """Кэш подписей тактов [(QRectF, str)] (только чтение; для тестов)."""
        return self._bar_labels

    @property
    def peak_caps_tab(self) -> list:
        """Кэш ярких «шапок» пиков Tab (только чтение; для тестов)."""
        return self._peak_caps_tab

    @property
    def peak_caps_mp3(self) -> list:
        """Кэш ярких «шапок» пиков MP3 (только чтение; для тестов)."""
        return self._peak_caps_mp3

    def set_measure_grid(self, measure_starts, measure_numbers=None, sample_rate: int = 48000) -> None:
        """C3.4: начала тактов (сэмплы) + номера -> риски и подписи «Т.N»/«B.N».

        Сетка живёт в координатах видимого окна зума и пересчитывается в
        _rebuild_geometry; overlay получает те же данные для подписи точки.
        """
        raw_num = list(measure_numbers or [])
        pairs = []
        for i, value in enumerate(list(measure_starts or [])):
            try:
                start = int(value)
            except (TypeError, ValueError):
                continue
            if start < 0:
                continue
            number = None
            if i < len(raw_num):
                try:
                    number = int(raw_num[i])
                except (TypeError, ValueError):
                    number = None
            pairs.append((start, number))
        pairs.sort(key=lambda pair: pair[0])
        starts: list[int] = []
        numbers: list[int] = []
        for start, number in pairs:
            starts.append(start)
            numbers.append(int(number) if number is not None else len(starts))
        self._measure_starts = starts
        self._measure_numbers = numbers
        try:
            self._sample_rate_hint = max(1, int(sample_rate or 48000))
        except (TypeError, ValueError):
            self._sample_rate_hint = 48000
        self._sync_overlay.set_measure_grid(starts, numbers, sample_rate=self._sample_rate_hint)
        self._rebuild_geometry()
        self.update()

    # --- C3.1: горизонтальный зум 1x/2x/4x и прокрутка видимого окна ---

    def zoom_level(self) -> int:
        return int(self._zoom)

    def set_zoom(self, level) -> None:
        """Уровень зума 1x/2x/4x; вне режима синхронизации всегда 1x."""
        try:
            lvl = int(level)
        except (TypeError, ValueError):
            lvl = 1
        if lvl not in ZOOM_LEVELS:
            lvl = min(ZOOM_LEVELS, key=lambda z: abs(z - lvl))
        if not self._sync_editing:
            lvl = 1
        if lvl == self._zoom:
            return
        self._zoom = lvl
        if lvl == 1:
            self._view_start_sample = 0
        else:
            self._clamp_view_start()
        self._apply_view()
        self.zoom_changed.emit(int(self._zoom))

    def view_span_samples(self) -> int:
        """Ширина видимого окна в сэмплах (tab_total / zoom)."""
        if self._tab_total <= 0:
            return 0
        return max(1, int(self._tab_total) // max(1, int(self._zoom)))

    def view_start_sample(self) -> int:
        if self._tab_total <= 0:
            return 0
        return int(self._view_start_sample)

    def set_view_start_sample(self, sample) -> None:
        """Сдвигает видимое окно (используется скроллбаром и колесом мыши)."""
        try:
            value = max(0, int(sample))
        except (TypeError, ValueError):
            value = 0
        if self._tab_total > 0:
            span = self.view_span_samples()
            value = min(value, max(0, self._tab_total - span))
        if value == self._view_start_sample:
            return
        self._view_start_sample = value
        self._apply_view()

    def scroll_view(self, delta_samples) -> None:
        """Прокрутка видимого окна на delta_samples (знак: + вправо по песне)."""
        if self._zoom <= 1 or self._tab_total <= 0:
            return
        try:
            delta = int(delta_samples)
        except (TypeError, ValueError):
            return
        self.set_view_start_sample(self._view_start_sample + delta)

    def _clamp_view_start(self) -> None:
        if self._tab_total <= 0:
            self._view_start_sample = 0
            return
        span = self.view_span_samples()
        self._view_start_sample = max(
            0, min(int(self._view_start_sample), max(0, self._tab_total - span))
        )

    def _sync_overlay_view(self) -> None:
        if self._zoom > 1 and self._tab_total > 0:
            self._sync_overlay.set_view(self._view_start_sample, self.view_span_samples())
        else:
            self._sync_overlay.set_view(0, 0)

    def _apply_view(self) -> None:
        self._clamp_view_start()
        self._sync_overlay_view()
        self._rebuild_geometry()
        try:
            self.view_changed.emit(self.view_start_sample())
        except Exception:
            pass
        self.update()

    def wheelEvent(self, event):
        """C3.1/v3.0.0: колесо над рядом MP3 — сдвиг mp3_offset; иначе прокрутка окна."""
        if self._sync_editing and self._points_mode is False and self.in_mp3_row(event.position()):
            delta_y = event.angleDelta().y() or event.angleDelta().x()
            if delta_y:
                fast = bool(event.modifiers() & Qt.ShiftModifier)
                step = WHEEL_OFFSET_STEP_FAST_MS if fast else WHEEL_OFFSET_STEP_MS
                self.nudge_mp3_offset(step if delta_y > 0 else -step)
                event.accept()
                return
        if self._sync_editing and self._zoom > 1 and self._tab_total > 0:
            delta_y = event.angleDelta().y() or event.angleDelta().x()
            if delta_y:
                step = max(1, int(self.view_span_samples() * 0.1))
                self.scroll_view(-step if delta_y > 0 else step)
                event.accept()
                return
        super().wheelEvent(event)

    def _on_sync_map_changed(self, sync_map) -> None:
        try:
            self.sync_map_changed.emit(sync_map)
        except Exception:
            pass
        # C3.3: карта изменилась — пересчитываем окно пиков MP3
        self._rebuild_peak_rects()
        self.update()

    # --- Геометрия (пересчитывается только при resize/смене данных/состояния) ---

    def _ratio_to_x(self, ratio: float) -> float:
        """C3.1: доля песни [0..1] -> x в координатах видимого окна зума."""
        return self._inner_x + ((ratio - self._view_start_ratio) / self._view_span_ratio) * self._inner_w

    def _x_to_ratio(self, x: float) -> float:
        """C3.1: x -> доля песни [0..1] с учётом видимого окна зума."""
        screen = (float(x) - self._inner_x) / max(1.0, self._inner_w)
        return self._view_start_ratio + screen * self._view_span_ratio

    def _update_view_ratios(self) -> None:
        """C3.1: пересчёт видимого окна (доли 0..1) из зума и view_start_sample."""
        if self._zoom > 1 and self._tab_total > 0:
            span = self.view_span_samples()
            start = max(0, min(self._view_start_sample, max(0, self._tab_total - span)))
            self._view_start_ratio = start / float(self._tab_total)
            self._view_span_ratio = max(1e-6, span / float(self._tab_total))
        else:
            self._view_start_ratio = 0.0
            self._view_span_ratio = 1.0

    def _rebuild_geometry(self) -> None:
        w = float(self.width())
        h = float(self.height())
        self._inner_x = CARD_PAD
        self._inner_w = max(10.0, w - 2.0 * CARD_PAD)
        # C3.1: полоса секций и тело масштабируются пропорционально высоте (96 px -> полоса 24 px)
        # C3.4: при 128 px полоса секций ограничена STRIP_H_MAX, чтобы дорожки пиков были 28 px
        strip_h = min(STRIP_H_MAX, max(12.0, STRIP_H_REF * (h / 96.0)))
        self._strip_bottom = STRIP_TOP + strip_h
        self._body_top = self._strip_bottom + 2.0
        # C3.3/C3.4: в режиме синхронизации снизу резервируем полосу пиков.
        # v3.0.0: основной режим — ОДНА общая дорожка Tab+MP3 (44 px, наложение);
        # режим точек (Дополнительно) — две дорожки 28 px под якоря точек.
        if self._points_mode:
            row_h = float(PEAK_ROW_H)
            peak_reserve = (2.0 * row_h + PEAK_ROW_GAP + 1.0) if self._sync_editing else 0.0
        else:
            row_h = float(PEAK_ROW_H_VISUAL)
            peak_reserve = (row_h + 1.0) if self._sync_editing else 0.0
        self._body_bottom = max(self._body_top + 6.0, h - CARD_PAD - peak_reserve)
        if self._sync_editing:
            self._peak_row_h = row_h
            self._peak_strip_top = self._body_bottom + 1.0
            self._peak_strip_bottom = max(self._peak_strip_top, h - CARD_PAD)
            self._tab_row_top = self._peak_strip_top
            if self._points_mode:
                self._mp3_row_top = self._peak_strip_top + row_h + PEAK_ROW_GAP
                mp3_frame_top = self._mp3_row_top
                mp3_frame_h = row_h
            else:
                # v3.0.0: зеркальная волна — Tab вверх от центральной оси,
                # MP3 вниз от неё (нижняя половина общей дорожки)
                self._mp3_row_top = self._peak_strip_top + row_h * 0.5
                mp3_frame_top = self._mp3_row_top
                mp3_frame_h = row_h * 0.5
            # v3.0.0: кэш рамки подсветки drag и тонкой строки «пересчёт звука…»
            self._mp3_row_frame = QRectF(
                self._inner_x - 1.0,
                mp3_frame_top - 1.0,
                self._inner_w + 2.0,
                max(2.0, mp3_frame_h + 2.0),
            )
            self._mp3_rebuild_rect = QRectF(self._inner_x, mp3_frame_top, self._inner_w, 2.0)
        else:
            self._peak_row_h = float(PEAK_ROW_H)
            self._peak_strip_top = 0.0
            self._peak_strip_bottom = 0.0
            self._tab_row_top = 0.0
            self._mp3_row_top = 0.0
            self._mp3_row_frame = None
            self._mp3_rebuild_rect = None
        # C3.4: якоря точек синхронизации — центры дорожек пиков (или по высоте)
        if self._sync_editing and self._tab_row_top > 0.0:
            if self._points_mode:
                self._sync_overlay.set_anchor_ys(
                    int(round(self._tab_row_top + row_h * 0.5)),
                    int(round(self._mp3_row_top + row_h * 0.5)),
                )
            else:
                mid = int(round(self._peak_strip_top + row_h * 0.5))
                self._sync_overlay.set_anchor_ys(mid, mid)
        else:
            self._sync_overlay.set_anchor_ys(0, 0)
        self._update_view_ratios()

        self._card_rect = QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))
        self._strip_rect = QRectF(self._inner_x, STRIP_TOP, self._inner_w, strip_h)

        # Плашки секций + кэш обрезанных подписей (в координатах видимого окна)
        sec_rects = []
        sec_text_rects = []
        sec_labels = []
        for sec in self._sections:
            x0 = self._ratio_to_x(sec["start_ratio"])
            x1 = self._ratio_to_x(sec["end_ratio"])
            bx0 = max(self._inner_x, x0)
            bx1 = min(self._inner_x + self._inner_w, x1)
            if bx1 - bx0 < 1.0:
                sec_rects.append(QRectF(bx0, STRIP_TOP, 0.0, strip_h))
                sec_text_rects.append(QRectF(bx0, STRIP_TOP, 1.0, strip_h))
                sec_labels.append("")
                continue
            rect = QRectF(bx0, STRIP_TOP, max(2.0, bx1 - bx0 - 1.0), strip_h)
            sec_rects.append(rect)
            sec_text_rects.append(QRectF(rect.left() + 3.0, rect.top(), max(1.0, rect.width() - 5.0), strip_h))
            if rect.width() >= MIN_LABEL_W:
                avail = int(max(8.0, rect.width() - 6.0))
                sec_labels.append(self._sec_fm.elidedText(sec["title"], Qt.ElideRight, avail))
            else:
                sec_labels.append("")
        self._sec_rects = sec_rects
        self._sec_text_rects = sec_text_rects
        self._sec_labels = sec_labels

        # Столбики плотности нот внутри тела карты
        total = len(self._segments)
        bars = []
        if total > 0:
            # v3.0.0: бюджет кадра — не более ~inner_w/6 столбиков плотности
            target_cols = int(max(40, self._inner_w // 6))
            step = max(1, -(-total // target_cols))
            body_h = self._body_bottom - self._body_top
            for i in range(0, total, step):
                chunk = self._segments[i : i + step]
                notes_cnt = sum(len(s.get("pos") or []) for s in chunk)
                if notes_cnt == 0:
                    continue
                bx = self._ratio_to_x(i / float(total))
                bw = max(2.0, ((step / float(total)) / self._view_span_ratio) * self._inner_w - 0.6)
                if bx >= self._inner_x + self._inner_w:
                    continue
                if bx < self._inner_x:
                    bw -= self._inner_x - bx
                    bx = self._inner_x
                bw = min(bw, self._inner_x + self._inner_w - bx)
                if bw < 2.0:
                    continue
                bh = min(body_h * 0.42, 3.5 + (notes_cnt / float(step)) * 3.0)
                bh = max(2.0, bh)
                by = self._body_top + (body_h - bh) * 0.5
                bars.append((i, step, QRectF(bx, by, bw, bh)))
        self._bars = bars

        self._rebuild_peak_rects()
        self._rebuild_bar_grid()
        self._rebuild_row_mark()
        self._rebuild_overlay_rects()
        self._rebuild_tab_viewport_rect()

    def _build_peak_row(
        self,
        env,
        window,
        top: float,
        row_h: float,
        height_ratio: float = 1.0,
        mirror: bool = False,
        edges=None,
    ) -> tuple:
        """v3.0.0: (rects, caps, weak, mid, strong) одной дорожки пиков.

        Высота столбика = row_h * (0.25 + 0.75 * strength) * height_ratio (не
        ниже PEAK_MIN_H): слабые пики заметно ниже сильных — нет «зелёной
        расчёски». height_ratio = BG_ROW_RATIO, когда поверх рисуются яркие
        опорные ВЧ-атаки (фон приглушён и ниже).
        Яркость — три уровня (weak < PEAK_WEAK_RATIO < mid < PEAK_STRONG_RATIO
        <= strong); «шапка» рисуется только у сильных пиков выше
        PEAK_CAP_RATIO * row_h.

        Пики прорежены: колонки по PEAK_BIN_GROUP_PITCH px (2 px столбик +
        2 px зазор → не более ~480 колонок на 1920 px), сила колонки —
        максимум по PEAK_BIN_GROUP бинам.

        v3.0.0: mirror=True — пики растут ВНИЗ от top (зеркальная волна MP3);
        edges — готовые границы колонок в сэмплах ОГИБАЮЩЕЙ (виртуальные пики:
        колонка табулатуры переводится в MP3-время картой точек + сдвигом,
        поэтому сдвиг/карта двигают пики, но не растягивают их).
        """
        empty = ([], [], [], [], [])
        if env is None or getattr(env, "is_empty", True):
            return empty
        try:
            ratio = max(0.05, min(1.0, float(height_ratio)))
        except (TypeError, ValueError):
            ratio = 1.0
        peaks = np.asarray(getattr(env, "peaks", ()), dtype=np.int64)
        strengths = np.asarray(getattr(env, "strengths", ()), dtype=np.float32)
        if peaks.size == 0 or strengths.size != peaks.size:
            return empty
        if edges is None:
            try:
                win_start = int(window[0])
                win_span = int(window[1])
            except (TypeError, ValueError):
                return empty
            if win_span <= 0:
                return empty
            cols = max(1, int(float(self._inner_w) // float(PEAK_BIN_GROUP_PITCH)))
            step = float(win_span) / float(cols)
            if step <= 0.0:
                return empty
            edges = win_start + np.arange(cols + 1, dtype=np.float64) * step
        else:
            edges = np.asarray(edges, dtype=np.float64)
            cols = int(edges.size) - 1
            if cols <= 0:
                return empty
        # v3.0.0 (бюджет кадра drag): максимум по колонке считается векторно
        # (np.maximum.at), цикл — только по непустым колонкам (≤ ~480 QRectF)
        col_max = self._column_max(peaks, strengths, edges, cols)
        rects = []
        caps = []
        weak = []
        mid = []
        strong = []
        rects_append = rects.append
        caps_append = caps.append
        weak_append = weak.append
        mid_append = mid.append
        strong_append = strong.append
        rect_factory = QRectF
        x0 = float(self._inner_x)
        bottom = top + row_h
        cap_limit = row_h * PEAK_CAP_RATIO
        base_k = row_h * ratio
        span_h = 1.0 - PEAK_MIN_HEIGHT_RATIO
        weak_r = PEAK_WEAK_RATIO
        strong_r = PEAK_STRONG_RATIO
        min_h = PEAK_MIN_H
        col_w = PEAK_COLUMN_W
        vals = col_max.tolist()
        for c, s in enumerate(vals):
            if s <= 0.0:
                continue
            if s > 1.0:
                s = 1.0
            h = base_k * (PEAK_MIN_HEIGHT_RATIO + span_h * s)
            if h < min_h:
                h = min_h
            top_y = top if mirror else (bottom - h)
            x = x0 + c * PEAK_BIN_GROUP_PITCH
            rect = rect_factory(x, top_y, col_w, h)
            rects_append(rect)
            if s < weak_r:
                weak_append(rect)
            elif s < strong_r:
                mid_append(rect)
            else:
                strong_append(rect)
                if h >= cap_limit:
                    cap_h = h * 0.35
                    if cap_h < 1.0:
                        cap_h = 1.0
                    cap_y = (top_y + h - cap_h) if mirror else top_y
                    caps_append(rect_factory(x, cap_y, col_w, cap_h))
        return rects, caps, weak, mid, strong

    @staticmethod
    def _column_max(peaks, strengths, edges, cols: int) -> np.ndarray:
        """v3.0.0: максимум силы по каждой колонке edges (векторно, без цикла)."""
        out = np.zeros(int(cols), dtype=np.float32)
        if cols <= 0 or peaks.size == 0:
            return out
        lo = float(edges[0])
        hi = float(edges[-1])
        inside = (peaks >= lo) & (peaks < hi)
        if not bool(inside.any()):
            return out
        p = peaks[inside]
        s = strengths[inside]
        col = np.searchsorted(edges, p, side="right") - 1
        np.clip(col, 0, int(cols) - 1, out=col)
        np.maximum.at(out, col, s)
        return out

    def _build_hf_row(
        self, env, window, top: float, row_h: float, mirror: bool = False, edges=None
    ) -> list:
        """v3.0.0 (Фаза C): яркие высокие опорные ВЧ-атаки (шаг 2 px).

        Высота = row_h * HF_ROW_RATIO * strength (не ниже PEAK_MIN_H); колонки
        шириной PEAK_HF_COLUMN_W с шагом PEAK_HF_COLUMN_PITCH — атаки читаются
        чётко и не сливаются в сплошную заливку.
        v3.0.0: mirror=True — растут вниз от top; edges — границы колонок в
        сэмплах огибающей (виртуальные пики MP3: карта + сдвиг в paint-кэше).
        """
        if env is None or getattr(env, "is_empty", True):
            return []
        peaks = np.asarray(getattr(env, "peaks", ()), dtype=np.int64)
        strengths = np.asarray(getattr(env, "strengths", ()), dtype=np.float32)
        if peaks.size == 0 or strengths.size != peaks.size:
            return []
        if edges is None:
            try:
                win_start = int(window[0])
                win_span = int(window[1])
            except (TypeError, ValueError):
                return []
            if win_span <= 0:
                return []
            cols = max(1, int(float(self._inner_w) // float(PEAK_HF_COLUMN_PITCH)))
            step = float(win_span) / float(cols)
            if step <= 0.0:
                return []
            edges = win_start + np.arange(cols + 1, dtype=np.float64) * step
        else:
            edges = np.asarray(edges, dtype=np.float64)
            cols = int(edges.size) - 1
            if cols <= 0:
                return []
        col_max = self._column_max(peaks, strengths, edges, cols)
        x0 = float(self._inner_x)
        bottom = top + row_h
        rects = []
        rects_append = rects.append
        rect_factory = QRectF
        base_k = row_h * HF_ROW_RATIO
        min_h = PEAK_MIN_H
        col_w = PEAK_HF_COLUMN_W
        pitch = PEAK_HF_COLUMN_PITCH
        for c, s in enumerate(col_max.tolist()):
            if s <= 0.0:
                continue
            if s > 1.0:
                s = 1.0
            h = base_k * s
            if h < min_h:
                h = min_h
            top_y = top if mirror else (bottom - h)
            rects_append(rect_factory(x0 + c * pitch, top_y, col_w, h))
        return rects

    def _mp3_edges(self, pitch: float, tab_win):
        """v3.0.0: границы колонок в сэмплах MP3-огибающей (виртуальные пики).

        Каждая граница колонки табулатуры переводится в MP3-время картой точек
        (кусочно-линейно, с экстраполяцией за крайние точки) плюс сдвиг MP3.
        Пики MP3 поэтому НИКОГДА не растягиваются: сдвиг/карта только сдвигают
        их, а колонка вне диапазона MP3 остаётся пустой.
        """
        try:
            win_start = int(tab_win[0])
            win_span = int(tab_win[1])
        except (TypeError, ValueError):
            return None
        if win_span <= 0:
            return None
        cols = max(1, int(float(self._inner_w) // float(pitch)))
        step = float(win_span) / float(cols)
        tab_edges = float(win_start) + np.arange(cols + 1, dtype=np.float64) * step
        smap = self._sync_overlay.sync_map
        points = getattr(smap, "points", None) or []
        if len(points) >= 2:
            tabs = np.array([float(p.tab_sample) for p in points], dtype=np.float64)
            mp3s = np.array([float(p.mp3_sample) for p in points], dtype=np.float64)
            mapped = np.interp(tab_edges, tabs, mp3s)
            # экстраполяция за крайние точки — по наклону крайнего сегмента
            span_lo = tabs[1] - tabs[0]
            if span_lo > 0.0:
                slope_lo = (mp3s[1] - mp3s[0]) / span_lo
                left = tab_edges < tabs[0]
                if bool(left.any()):
                    mapped[left] = mp3s[0] + (tab_edges[left] - tabs[0]) * slope_lo
            span_hi = tabs[-1] - tabs[-2]
            if span_hi > 0.0:
                slope_hi = (mp3s[-1] - mp3s[-2]) / span_hi
                right = tab_edges > tabs[-1]
                if bool(right.any()):
                    mapped[right] = mp3s[-1] + (tab_edges[right] - tabs[-1]) * slope_hi
        elif len(points) == 1:
            shift = float(points[0].mp3_sample - points[0].tab_sample)
            mapped = tab_edges + shift
        else:
            mapped = tab_edges
        sr = max(1, int(self._sample_rate_hint or 48000))
        off_s = float(self.mp3_pending_offset_ms()) * float(sr) / 1000.0
        return mapped + off_s

    def _peak_window_bounds(self, env, tab_win, tab_total: int):
        """Окно MP3 (m0, span) для видимого окна табулатуры (None — нет данных)."""
        if env is None or getattr(env, "is_empty", True):
            return None
        if tab_total <= 0 or tab_win[1] <= 0:
            return None
        sr = int(getattr(env, "sample_rate", 48000) or 48000)
        # v3.0.0 (Фаза 3): применимый сдвиг + неприменённый предпросмотр drag/колеса
        off_ms = self.mp3_pending_offset_ms()
        off_s = int(round(float(off_ms) * sr / 1000.0))
        smap = self._sync_overlay.sync_map
        t0 = int(tab_win[0])
        t1 = int(tab_win[0] + tab_win[1])
        try:
            # v3.0.0 (баг-фикс синхронизации): сдвиг MP3 прибавляется к позиции
            # MP3 (как в воспроизведении/часах), а не к координате табулатуры.
            m0 = int(round(float(smap.tab_to_mp3(t0)))) + off_s
            m1 = int(round(float(smap.tab_to_mp3(t1)))) + off_s
        except Exception:
            m0, m1 = t0 + off_s, t1 + off_s
        mp3_len = int(getattr(env, "duration_samples", 0) or 0)
        if mp3_len > 0:
            m0 = max(0, min(m0, mp3_len))
            m1 = max(0, min(m1, mp3_len))
        if m1 <= m0:
            return None
        return m0, m1 - m0

    def _rebuild_peak_rects(self) -> None:
        """C3.3/C3.4: пересчёт прямоугольников и «шапок» пиков (вне paintEvent)."""
        if not self._sync_editing:
            self._peak_rects_tab = []
            self._peak_rects_mp3 = []
            self._peak_caps_tab = []
            self._peak_caps_mp3 = []
            self._peak_weak_tab = []
            self._peak_weak_mp3 = []
            self._peak_mid_tab = []
            self._peak_mid_mp3 = []
            self._peak_strong_tab = []
            self._peak_strong_mp3 = []
            self._peak_hf_tab = []
            self._peak_hf_mp3 = []
            self._peak_links = []
            # сброс кэша строк Tab: после выхода из sync-режима id() мог совпасть
            self._tab_rows_key = None
            self._tab_rows_cache = None
            return
        strip_h = max(1.0, float(self._peak_strip_bottom - self._peak_strip_top))
        mp3_mirror = False
        if self._points_mode:
            # редактор точек: две дорожки по 28 px (якоря Tab/MP3)
            row_h = max(1.0, min(float(self._peak_row_h), (strip_h - PEAK_ROW_GAP) / 2.0))
            tab_top = float(self._tab_row_top or self._peak_strip_top)
            mp3_top = float(self._mp3_row_top or (tab_top + row_h + PEAK_ROW_GAP))
        else:
            # v3.0.0: ОДНА дорожка 44 px, зеркальная волна: Tab растёт ВВЕРХ от
            # центральной оси, MP3 — ВНИЗ от неё (каждая половина = row_h / 2)
            full_h = max(2.0, min(float(self._peak_row_h), strip_h))
            row_h = max(1.0, full_h * 0.5)
            strip_top = float(self._tab_row_top or self._peak_strip_top)
            axis = strip_top + full_h * 0.5
            tab_top = axis - row_h
            mp3_top = axis
            mp3_mirror = True

        tab_total = int(self._tab_total or 0)
        if tab_total <= 0 and self._tab_env is not None:
            tab_total = int(getattr(self._tab_env, "duration_samples", 0) or 0)
        if tab_total <= 0 and self._tab_hf_env is not None:
            tab_total = int(getattr(self._tab_hf_env, "duration_samples", 0) or 0)
        if self._zoom > 1 and tab_total > 0:
            span = self.view_span_samples()
            start = max(0, min(int(self._view_start_sample), max(0, tab_total - span)))
            tab_win = (start, span)
        else:
            tab_win = (0, tab_total)

        # v3.0.0 (бюджет drag): пики Tab не зависят от сдвига/карты MP3 —
        # при живом сдвиге пересобираются только пики MP3 и пунктирные связи
        tab_key = (
            id(self._tab_env),
            id(self._tab_hf_env),
            tab_win,
            round(tab_top, 3),
            round(row_h, 3),
            round(strip_h, 3),
            round(float(self._inner_x), 3),
            round(float(self._inner_w), 3),
            bool(self._points_mode),
        )
        if self._tab_rows_key == tab_key and self._tab_rows_cache is not None:
            (
                tab_hf,
                tab_rects,
                tab_caps,
                tab_weak,
                tab_mid,
                tab_strong,
            ) = self._tab_rows_cache
        else:
            # v3.0.0 (Фаза C): яркие опорные ВЧ-атаки + приглушённый фон под ними
            tab_hf = self._build_hf_row(self._tab_hf_env, tab_win, tab_top, row_h)
            tab_ratio = BG_ROW_RATIO if tab_hf else 1.0
            tab_rects, tab_caps, tab_weak, tab_mid, tab_strong = self._build_peak_row(
                self._tab_env, tab_win, tab_top, row_h, tab_ratio
            )
            self._tab_rows_cache = (
                tab_hf,
                tab_rects,
                tab_caps,
                tab_weak,
                tab_mid,
                tab_strong,
            )
            self._tab_rows_key = tab_key
        # v3.0.0 (виртуальные пики): границы колонок MP3-огибающей считаются из
        # карты точек + сдвига — пики не растягиваются и не пересчитываются
        # (огибающая всегда из raw-буфера, ресемплер на визуал не влияет)
        mp3_edges = self._mp3_edges(PEAK_BIN_GROUP_PITCH, tab_win)
        mp3_hf_edges = self._mp3_edges(PEAK_HF_COLUMN_PITCH, tab_win)
        mp3_hf = (
            self._build_hf_row(
                self._mp3_hf_env, tab_win, mp3_top, row_h, mirror=mp3_mirror, edges=mp3_hf_edges
            )
            if mp3_hf_edges is not None
            else []
        )
        mp3_ratio = BG_ROW_RATIO if mp3_hf else 1.0

        mp3_rects = []
        mp3_caps = []
        mp3_weak = []
        mp3_mid = []
        mp3_strong = []
        if mp3_edges is not None:
            mp3_rects, mp3_caps, mp3_weak, mp3_mid, mp3_strong = self._build_peak_row(
                self._mp3_env,
                tab_win,
                mp3_top,
                row_h,
                mp3_ratio,
                mirror=mp3_mirror,
                edges=mp3_edges,
            )
        # v3.0.0 (Фаза C): при наличии опорных ВЧ-пиков фон рисуется одной
        # приглушённой кистью — уровни weak/mid/strong и «шапки» не нужны
        if tab_hf:
            tab_caps = []
            tab_weak = []
            tab_mid = []
            tab_strong = []
        if mp3_hf:
            mp3_caps = []
            mp3_weak = []
            mp3_mid = []
            mp3_strong = []
        self._peak_rects_tab = tab_rects
        self._peak_rects_mp3 = mp3_rects
        self._peak_caps_tab = tab_caps
        self._peak_caps_mp3 = mp3_caps
        self._peak_weak_tab = tab_weak
        self._peak_weak_mp3 = mp3_weak
        self._peak_mid_tab = tab_mid
        self._peak_mid_mp3 = mp3_mid
        self._peak_strong_tab = tab_strong
        self._peak_strong_mp3 = mp3_strong
        self._peak_hf_tab = tab_hf
        self._peak_hf_mp3 = mp3_hf
        # v3.0.0: пунктирная связь совпавших опорных пиков Tab/MP3
        self._peak_links = self._build_peak_links(tab_win, tab_total)

    def _build_peak_links(self, tab_win, tab_total: int) -> list:
        """v3.0.0: x-координаты опорных пиков, совпавших у Tab и MP3 (±допуск).

        Опорные пики MP3 переводятся обратно в шкалу табулатуры (mp3_to_tab с
        учётом сдвига), затем ищутся пары «такой же пик Tab» в пределах
        LINK_TOLERANCE_MS. Возвращает список float-x (готово для paint: никаких
        вычислений в кадре).
        """
        if not self._sync_editing or tab_total <= 0:
            return []
        tab_env = self._tab_hf_env if self._tab_hf_env is not None else self._tab_env
        mp3_env = self._mp3_hf_env if self._mp3_hf_env is not None else self._mp3_env
        if tab_env is None or mp3_env is None:
            return []
        try:
            tab_peaks = np.asarray(getattr(tab_env, "peaks", ()), dtype=np.float64)
            mp3_peaks = np.asarray(getattr(mp3_env, "peaks", ()), dtype=np.float64)
        except Exception:
            return []
        if tab_peaks.size == 0 or mp3_peaks.size == 0:
            return []
        sr = max(1, int(self._sample_rate_hint or 48000))
        tol = float(LINK_TOLERANCE_MS) * float(sr) / 1000.0
        # прореживание: связей всё равно не больше LINK_MAX_LINKS
        if tab_peaks.size > LINK_MAX_PEAKS:
            tab_peaks = tab_peaks[:: int(np.ceil(tab_peaks.size / float(LINK_MAX_PEAKS)))]
        if mp3_peaks.size > LINK_MAX_PEAKS:
            mp3_peaks = mp3_peaks[:: int(np.ceil(mp3_peaks.size / float(LINK_MAX_PEAKS)))]
        smap = self._sync_overlay.sync_map
        points = getattr(smap, "points", None) or []
        off_s = float(self.mp3_pending_offset_ms()) * float(sr) / 1000.0
        mp3_raw = mp3_peaks - off_s
        if len(points) >= 2:
            tabs = np.array([float(p.tab_sample) for p in points], dtype=np.float64)
            mp3s = np.array([float(p.mp3_sample) for p in points], dtype=np.float64)
            mp3_in_tab = np.interp(mp3_raw, mp3s, tabs)
            span_lo = mp3s[1] - mp3s[0]
            if span_lo > 0.0:
                slope_lo = (tabs[1] - tabs[0]) / span_lo
                left = mp3_raw < mp3s[0]
                if bool(left.any()):
                    mp3_in_tab[left] = tabs[0] + (mp3_raw[left] - mp3s[0]) * slope_lo
            span_hi = mp3s[-1] - mp3s[-2]
            if span_hi > 0.0:
                slope_hi = (tabs[-1] - tabs[-2]) / span_hi
                right = mp3_raw > mp3s[-1]
                if bool(right.any()):
                    mp3_in_tab[right] = tabs[-1] + (mp3_raw[right] - mp3s[-1]) * slope_hi
        elif len(points) == 1:
            mp3_in_tab = mp3_raw + float(points[0].tab_sample - points[0].mp3_sample)
        else:
            mp3_in_tab = mp3_raw
        win_start = float(tab_win[0])
        win_end = win_start + float(tab_win[1])
        visible = tab_peaks[(tab_peaks >= win_start) & (tab_peaks < win_end)]
        if visible.size == 0:
            return []
        if visible.size > LINK_MAX_LINKS:
            visible = visible[:: int(np.ceil(visible.size / float(LINK_MAX_LINKS)))]
        pos = np.searchsorted(mp3_in_tab, visible)
        last = int(mp3_in_tab.size) - 1
        right_idx = np.clip(pos, 0, last)
        left_idx = np.clip(pos - 1, 0, last)
        d_left = np.abs(mp3_in_tab[left_idx] - visible)
        d_right = np.abs(mp3_in_tab[right_idx] - visible)
        d_min = np.minimum(d_left, d_right)
        ok = d_min <= tol
        if not bool(ok.any()):
            return []
        # v3.0.0 (бюджет paint): ОДНА пунктирная линия — между БЛИЖАЙШЕЙ парой
        # совпавших опорных пиков (не между всеми парами на плотных участках).
        best = float(visible[int(np.argmin(np.where(ok, d_min, np.inf)))])
        ratio = best / float(tab_total)
        x = self._inner_x + (
            (ratio - self._view_start_ratio) / max(1e-6, self._view_span_ratio)
        ) * self._inner_w
        lo = self._inner_x
        hi = self._inner_x + self._inner_w
        return [float(x)] if lo <= float(x) <= hi else []

    def _rebuild_bar_grid(self) -> None:
        """C3.4: вертикальные риски тактов и подписи «Т.N»/«B.N» (вне paintEvent)."""
        if not self._sync_editing or not self._measure_starts:
            self._bar_lines = []
            self._bar_labels = []
            return
        tab_total = int(self._tab_total or 0)
        if tab_total <= 0 and self._tab_env is not None:
            tab_total = int(getattr(self._tab_env, "duration_samples", 0) or 0)
        if tab_total <= 0:
            self._bar_lines = []
            self._bar_labels = []
            return
        top = float(self._peak_strip_top)
        height = max(1.0, float(self._peak_strip_bottom - self._peak_strip_top))
        right_edge = self._inner_x + self._inner_w
        lines = []
        visible = []
        for i, start in enumerate(self._measure_starts):
            x = self._ratio_to_x(float(start) / float(tab_total))
            if x < self._inner_x - 0.5 or x > right_edge + 0.5:
                continue
            x = max(self._inner_x, min(right_edge, x))
            lines.append(QRectF(x, top, BAR_LINE_W, height))
            number = self._measure_numbers[i] if i < len(self._measure_numbers) else i + 1
            visible.append((x, int(number)))
        self._bar_lines = lines
        if not visible:
            self._bar_labels = []
            return
        tpl = tr(self._lang, "sync_bar_short")
        if not tpl or tpl == "sync_bar_short" or tpl.startswith("sync_bar_short"):
            tpl = "Т.{0}" if self._lang == "ru" else "B.{0}"
        try:
            min_gap = float(self._bar_fm.horizontalAdvance(tpl.format("888"))) + BAR_LABEL_GAP
        except Exception:
            min_gap = 34.0
        min_gap = max(24.0, min_gap)
        labels = []
        last_x = -1e9
        for x, number in visible:
            if x - last_x < min_gap:
                continue
            try:
                text = tpl.format(number)
            except Exception:
                text = str(number)
            labels.append((QRectF(x + 2.0, top + 1.0, min_gap, BAR_LABEL_H), text))
            last_x = x
        self._bar_labels = labels

    def _rebuild_overlay_rects(self) -> None:
        total = len(self._segments)
        body_h = self._body_bottom - self._body_top
        right_edge = self._inner_x + self._inner_w

        if total > 0 and self._loop_end is not None and self._loop_end > self._loop_start:
            lx0 = max(self._inner_x, self._ratio_to_x(self._loop_start / float(total)))
            lx1 = min(right_edge, self._ratio_to_x(min(total, self._loop_end) / float(total)))
            if lx1 - lx0 >= 2.0:
                self._loop_rect = QRectF(lx0, self._body_top, max(4.0, lx1 - lx0), body_h)
            else:
                self._loop_rect = None
        else:
            self._loop_rect = None

        if (
            total > 0
            and self._dragging
            and self._drag_anchor is not None
            and self._drag_current is not None
        ):
            a = min(self._drag_anchor, self._drag_current)
            b = max(self._drag_anchor, self._drag_current) + 1
            px0 = max(self._inner_x, self._ratio_to_x(a / float(total)))
            px1 = min(right_edge, self._ratio_to_x(min(total, b) / float(total)))
            if px1 - px0 >= 2.0:
                self._preview_rect = QRectF(px0, self._body_top, max(4.0, px1 - px0), body_h)
            else:
                self._preview_rect = None
        else:
            self._preview_rect = None

        if self._sync_editing and not self._points_mode and self._tab_total > 0:
            # v3.0.0: в основном sync-режиме курсор один — по позиции табов
            ratio = float(self._playhead_sample) / float(self._tab_total)
            ratio = max(0.0, min(1.0, ratio))
            self._playhead_x = max(self._inner_x, min(right_edge, self._ratio_to_x(ratio)))
        elif total > 0:
            px = self._ratio_to_x(min(total - 1, self._current_idx) / float(total))
            self._playhead_x = max(self._inner_x, min(right_edge, px))
        else:
            self._playhead_x = self._inner_x

    # --- Hit-test (чистые методы: используются мышью и тестами) ---

    def section_strip_rect(self) -> QRectF:
        return QRectF(self._strip_rect)

    def in_section_strip(self, pos) -> bool:
        if pos is None:
            return False
        x = float(pos.x())
        y = float(pos.y())
        if not (STRIP_TOP <= y <= self._strip_bottom):
            return False
        return self._inner_x <= x <= (self._inner_x + self._inner_w)

    def section_index_at(self, pos):
        """B5.3: индекс секции под точкой pos (только верхняя полоса), иначе None."""
        if not self._sections or not self.in_section_strip(pos):
            return None
        ratio = self._x_to_ratio(float(pos.x()))
        candidate = None
        for i, sec in enumerate(self._sections):
            if sec["start_ratio"] <= ratio:
                candidate = i
        if candidate is None:
            return None
        if ratio <= self._sections[candidate]["end_ratio"] + 1e-9:
            return candidate
        return None

    def body_index_at(self, pos) -> int:
        """Индекс сегмента под точкой pos в основном теле карты (как раньше)."""
        total = len(self._segments)
        if total <= 0:
            return 0
        ratio = self._x_to_ratio(float(pos.x()))
        ratio = max(0.0, min(0.9999, ratio))
        return int(ratio * total)

    def _section_tooltip(self, idx) -> str:
        if idx is None or not (0 <= idx < len(self._sections)):
            return ""
        sec = self._sections[idx]
        title = sec["title"]
        sm = sec.get("start_measure")
        em = sec.get("end_measure")
        if sm is None or em is None:
            return title
        if em < sm:
            em = sm
        bars_word = "bars" if self._lang == "en" else "такты"
        return f"{title} ({bars_word} {sm + 1}–{em + 1})"

    # --- События мыши: явный приоритет полосы секций над телом ---

    def mousePressEvent(self, event):
        if self._sync_editing:
            # C2: в режиме редактирования синхронизации клики обрабатывает overlay
            # v3.0.0 (Фаза 3): ряд MP3 можно тащить мышью — визуальный сдвиг
            if (
                not self._points_mode
                and event.button() == Qt.LeftButton
                and self.in_mp3_row(event.position())
            ):
                self._begin_mp3_drag(float(event.position().x()))
                event.accept()
            return
        if event.button() != Qt.LeftButton or not self._segments:
            return
        pos = event.position()

        if self.in_section_strip(pos):
            # Приоритет 1: клик по верхней полосе — только переход к секции.
            # Петля A-B и состояние перетаскивания не затрагиваются.
            idx = self.section_index_at(pos)
            if idx is not None:
                self.seekSection.emit(int(self._sections[idx]["seg_index"]))
            return

        # Приоритет 2: тело карты — переход + возможное выделение петли A-B перетаскиванием
        idx = self.body_index_at(pos)
        self.seekSegment.emit(idx)
        if not self._loop_dragging_enabled:
            # C2: в режиме синхронизации drag петли отключён — только переход
            return
        self._drag_anchor = idx
        self._drag_current = idx
        self._dragging = False
        self._rebuild_overlay_rects()
        self.update()

    def mouseMoveEvent(self, event):
        pos = event.position()

        if self._dragging_mp3 and (event.buttons() & Qt.LeftButton):
            self._drag_mp3_to(float(pos.x()))
            return
        if self._sync_editing and not self._points_mode:
            # v3.0.0: курсор-подсказка над рядом MP3: «открытая ладонь» — можно
            # тащить, обычный указатель — вне дорожки
            hover = self.in_mp3_row(pos)
            self.setCursor(Qt.OpenHandCursor if hover else Qt.PointingHandCursor)
            return

        if self._loop_dragging_enabled and self._drag_anchor is not None:
            if event.buttons() & Qt.LeftButton:
                idx = self.body_index_at(pos)
                if idx != self._drag_current:
                    self._drag_current = idx
                    self._dragging = idx != self._drag_anchor
                    self._rebuild_overlay_rects()
                    self.update()
            return

        idx = self.section_index_at(pos) if self.in_section_strip(pos) else None
        if idx != self._hover_section:
            self._hover_section = idx
            self.setToolTip(self._section_tooltip(idx))
            self.update()

    def mouseReleaseEvent(self, event):
        if self._dragging_mp3 and event.button() == Qt.LeftButton:
            # v3.0.0: drag ряда MP3 завершён — фиксация сдвига (persist):
            # mp3_offset_drag_released → MainWindow → transport.set_mp3_offset(True).
            # Последнее значение уже применено живьём (mouseMove), оседания нет.
            self._dragging_mp3 = False
            self._mp3_row_glow = 0.0
            hover = self.in_mp3_row(event.position())
            self.setCursor(Qt.OpenHandCursor if hover else Qt.PointingHandCursor)
            self.update()
            try:
                self.mp3_offset_drag_released.emit(int(self._mp3_offset_ms))
            except Exception:
                pass
            event.accept()
            return
        if event.button() != Qt.LeftButton or self._drag_anchor is None:
            return

        anchor = self._drag_anchor
        current = self._drag_current if self._drag_current is not None else anchor
        was_dragging = self._dragging and current != anchor

        self._drag_anchor = None
        self._drag_current = None
        self._dragging = False
        self._rebuild_overlay_rects()

        if was_dragging:
            a, b = (anchor, current) if anchor <= current else (current, anchor)
            self.loopRangeSelected.emit(int(a), int(b))
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._rebuild_geometry()
        self._sync_overlay.setGeometry(self.rect())

    # --- Отрисовка: только чтение кэша (ни QPen/QBrush/QFont/QColor, ни QRectF) ---

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing, True)

        h = float(self.height())

        # Тёплая карточка
        p.setPen(self._pen_card)
        p.setBrush(self._brush_card)
        p.drawRoundedRect(self._card_rect, 8, 8)

        # Верхняя полоса: цветные плашки секций (B5.3)
        if self._sec_rects:
            p.setFont(self._sec_font)
            for i, sec in enumerate(self._sections):
                if self._sec_rects[i].width() < 0.5:
                    continue  # C3.1: секция вне видимого окна зума
                pal = sec["palette"]
                if i == self._hover_section:
                    p.setPen(self._sec_borders_hover[pal])
                    p.setBrush(self._sec_fills_hover[pal])
                else:
                    p.setPen(self._sec_borders[pal])
                    p.setBrush(self._sec_fills[pal])
                p.drawRoundedRect(self._sec_rects[i], 3, 3)

                label = self._sec_labels[i]
                if label:
                    p.setPen(self._pen_sec_text)
                    p.drawText(self._sec_text_rects[i], self._sec_text_flags, label)

        if not self._segments:
            p.end()
            return

        # Петля A - B: изумрудная полупрозрачная зона в теле карты
        if self._loop_rect is not None:
            p.setPen(self._pen_loop)
            p.setBrush(self._brush_loop)
            p.drawRoundedRect(self._loop_rect, 4, 4)

        # Столбики плотности нот и тепловая карта ошибок
        # (сотни мелких столбиков — без сглаживания, бюджет кадра ≤ 1 мс)
        p.setRenderHint(QPainter.Antialiasing, False)
        p.setPen(Qt.NoPen)
        error_counts = self._error_counts
        for first_idx, span, rect in self._bars:
            errs = sum(error_counts.get(k, 0) for k in range(first_idx, first_idx + span))
            if errs > 0:
                p.setBrush(self._brush_err_hi if errs >= 2 else self._brush_err_mid)
            elif first_idx <= self._current_idx:
                p.setBrush(self._brush_done)
            else:
                p.setBrush(self._brush_future)
            p.drawRoundedRect(rect, 1.5, 1.5)
        p.setRenderHint(QPainter.Antialiasing, True)

        # Превью выделяемой петли при перетаскивании
        if self._preview_rect is not None:
            p.setPen(self._pen_loop)
            p.setBrush(self._brush_loop_preview)
            p.drawRoundedRect(self._preview_rect, 4, 4)

        # v3.0.0: рамка «видимое окно табов» — полупрозрачный прямоугольник по X
        if self._tab_vp_rect is not None:
            p.setPen(self._pen_tab_vp)
            p.setBrush(self._brush_tab_vp)
            p.drawRoundedRect(self._tab_vp_rect, 3, 3)

        # v3.0.0: массовая отрисовка сотен столбиков пиков и рисок — без сглаживания
        # (бюджет кадра ≤ 1 мс; антиалиасинг включается обратно для подписей/курсора)
        p.setRenderHint(QPainter.Antialiasing, False)

        # v3.0.0: одна общая дорожка пиков — Tab (изумруд) и MP3 (янтарь) наложены.
        # Есть ВЧ-огибающие — два уровня (приглушённый фон + яркие опорные пики);
        # без них — как раньше: weak / mid / strong + «шапки» у сильных.
        if (
            self._peak_rects_tab
            or self._peak_rects_mp3
            or self._peak_caps_tab
            or self._peak_caps_mp3
            or self._peak_strong_tab
            or self._peak_strong_mp3
            or self._peak_hf_tab
            or self._peak_hf_mp3
        ):
            p.setPen(Qt.NoPen)
            if self._peak_hf_tab or self._peak_hf_mp3:
                # v3.0.0 (Фаза C): два уровня — приглушённый фон (общая
                # огибающая) + яркие высокие опорные ВЧ-атаки поверх
                if self._peak_rects_tab:
                    p.setBrush(self._brush_peak_tab_bg)
                    for rect in self._peak_rects_tab:
                        p.drawRect(rect)
                if self._peak_rects_mp3:
                    p.setBrush(self._brush_peak_mp3_bg)
                    for rect in self._peak_rects_mp3:
                        p.drawRect(rect)
                if self._peak_hf_tab:
                    p.setBrush(self._brush_peak_tab_hf)
                    for rect in self._peak_hf_tab:
                        p.drawRect(rect)
                if self._peak_hf_mp3:
                    p.setBrush(self._brush_peak_mp3_hf)
                    for rect in self._peak_hf_mp3:
                        p.drawRect(rect)
            elif self._peak_weak_tab:
                p.setBrush(self._brush_peak_tab_weak)
                for rect in self._peak_weak_tab:
                    p.drawRect(rect)
            if self._peak_mid_tab:
                p.setBrush(self._brush_peak_tab_mid)
                for rect in self._peak_mid_tab:
                    p.drawRect(rect)
            if self._peak_strong_tab:
                p.setBrush(self._brush_peak_tab_strong)
                for rect in self._peak_strong_tab:
                    p.drawRect(rect)
            if self._peak_caps_tab:
                p.setBrush(self._brush_peak_tab_cap)
                for rect in self._peak_caps_tab:
                    p.drawRect(rect)
            if self._peak_weak_mp3:
                p.setBrush(self._brush_peak_mp3_weak)
                for rect in self._peak_weak_mp3:
                    p.drawRect(rect)
            if self._peak_mid_mp3:
                p.setBrush(self._brush_peak_mp3_mid)
                for rect in self._peak_mid_mp3:
                    p.drawRect(rect)
            if self._peak_strong_mp3:
                p.setBrush(self._brush_peak_mp3_strong)
                for rect in self._peak_strong_mp3:
                    p.drawRect(rect)
            if self._peak_caps_mp3:
                p.setBrush(self._brush_peak_mp3_cap)
                for rect in self._peak_caps_mp3:
                    p.drawRect(rect)

        # C3.4: сетка тактов — риски поверх пиков (видны всегда в sync-режиме)
        if self._bar_lines:
            p.setPen(Qt.NoPen)
            p.setBrush(self._brush_bar_line)
            for rect in self._bar_lines:
                p.drawRect(rect)

        # v3.0.0: пунктирная связь совпавших опорных пиков Tab и MP3
        # (тонкая вертикальная линия через дорожку — «здесь пики совпали»)
        if self._peak_links:
            p.setPen(self._pen_peak_link)
            top = float(self._peak_strip_top)
            bottom = float(self._peak_strip_bottom)
            for x in self._peak_links:
                p.drawLine(x, top, x, bottom)

        # v3.0.0: индикатор «пересчёт звука…» — тонкая строка на дорожке MP3
        # (ресемплер занят; пики при этом не прыгают и не растягиваются)
        if self._mp3_rebuilding and self._mp3_rebuild_rect is not None:
            p.setPen(Qt.NoPen)
            p.setBrush(self._brush_rebuild)
            p.drawRect(self._mp3_rebuild_rect)

        # v3.0.0: подсветка ряда MP3 при drag и мягкое оседание 150 мс
        if self._mp3_row_frame is not None and self._mp3_row_glow > 0.01:
            p.setOpacity(self._mp3_row_glow)
            p.setPen(self._pen_mp3_row_active)
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(self._mp3_row_frame, 3, 3)
            p.setOpacity(1.0)

        # v3.0.0: метки позиции на двух дорожках — только в редакторе точек
        if self._row_mark_x >= 0.0 and self._mp3_row_top > 0.0 and self._points_mode:
            p.setPen(self._pen_row_mark_tab)
            p.drawLine(
                self._row_mark_x,
                self._tab_row_top,
                self._row_mark_x,
                self._tab_row_top + self._peak_row_h,
            )
            p.setPen(self._pen_row_mark_mp3)
            p.drawLine(
                self._row_mark_x,
                self._mp3_row_top,
                self._row_mark_x,
                self._mp3_row_top + self._peak_row_h,
            )

        # C3.4: подписи тактов «Т.N»/«B.N» поверх пиков (шрифт/цвет из кэша)
        if self._bar_labels:
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setFont(self._bar_font)
            p.setPen(self._pen_bar_text)
            for rect, text in self._bar_labels:
                p.drawText(rect, self._bar_text_flags, text)

        # Вертикальный бегунок текущей позиции (бирюзовый, один на карте и табы)
        p.setPen(self._pen_playhead)
        p.drawLine(self._playhead_x, 2.0, self._playhead_x, h - 2.0)
        p.end()
