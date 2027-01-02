from __future__ import annotations

import bisect
import os
import threading
import time
from PySide6.QtCore import (
    Property,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    QSize,
    Qt,
    QTimer,
    QUrl,
)
from PySide6.QtGui import (
    QActionGroup,
    QColor,
    QDesktopServices,
    QFont,
    QKeySequence,
    QPainter,
    QShortcut,
)
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollBar,
    QSizePolicy,
    QSlider,
    QSplitter,
    QToolTip,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from core.audio_in import AudioIn
from core.audio_recorder import AudioRecorder
from core.audio_out import AudioOut
from core.feedback_mode import FeedbackAnalyzer, expected_from_song, warmup_async
from core.wait_guard import WaitGuard
from core.builtin_demos import DEMO_CATALOG, create_builtin_demo_handle
from core.count_in import clamp_count_in_bars, pulse_glyph
from core.chord_analyzer import analyze_song, chord_at, shape_from_change
from core.gp_importer import LazySongHandle, open_gp_file
from core.models import Exercise, LoopRegion
from core.peak_envelope import (
    DEFAULT_HOP,
    match_fraction,
    tab_hf_onsets_from_segments,
    tab_onsets_from_segments,
)
from core.perf_meter import PerfMeter
from core.export import export_to_wav
from core.midi_input import MidiInput, match_action
from core.time_stretch import apply_rubberband_feature_flag
from core.sync_map import SyncMap
from core.synth_engine import SynthEngine
from core.tab_edits import TabEdit, TabEditStore, compute_file_sha256
from core.transport import Transport
from storage.app_storage import AppStorage, UI_MODE_DEFAULT, UI_MODES
from storage.exercise_store import ExerciseStore, compute_file_sha256 as _sha256_file
from ui.i18n import load_lang, save_lang, tr
from ui.icons import ensure_icon_files, icon
from ui.settings_dialog import SettingsDialog
from ui.song_adapter import sample_to_segment_and_beat, sections_to_minimap, track_to_view_segments
from ui.widgets.fretboard_widget import FretboardWidget, create_fretboard
from ui.widgets.onboarding_dialog import OnboardingDialog
from ui.widgets.export_audio_dialog import ExportAudioDialog
from ui.controllers import (
    CountInController,
    FocusController,
    MenuController,
    SyncController,
)
from ui.widgets.minimap_widget import MinimapWidget
from ui.widgets.minimap_zoom_bar import MinimapZoomBar
from ui.widgets.mixer_widget import MixerWidget
from ui.widgets.mp3_controls_widget import MP3_FILTER
from ui.widgets.feedback_scale_widget import FeedbackScaleWidget
from ui.widgets.chord_diagram_widget import ChordDiagramWidget
from ui.widgets.scroll_track_widget import ScrollTrackWidget
from ui.widgets.sync_shift_panel import SyncShiftPanel, badge_state

SUPPORTED_FILTER = "Guitar Pro (*.gp3 *.gp4 *.gp5 *.gpx *.gp *.gtp);;All files (*.*)"
# C3.3: порог совпадения пиков, ниже которого показываем предупреждение
AUTO_OFFSET_LOW_SCORE = 0.30
# v3.0.0 (Фаза 3): доля совпавших пиков Tab/MP3 (±10 мс) для «✓ Совпадает»
SYNC_MATCH_OK_FRACTION = 0.5

STUDIO_QSS = """
/* ===== Тёплая тёмная база (вдохновлено палисандром и тёплым светом) ===== */
QMainWindow, QWidget#Root {
    background-color: #12100e;
    color: #f5eee6;
    font-family: 'Segoe UI', 'Inter', sans-serif;
    font-size: 13px;
}
QFrame.Card {
    background-color: #1a1613;
    border: 1px solid #2a231e;
    border-radius: 10px;
}
QFrame.DockCard {
    background-color: #151210;
    border: 1px solid #241e1a;
    border-radius: 8px;
}
QFrame.WarnBanner {
    background-color: #3a2010;
    border: 1px solid #b45309;
    border-radius: 8px;
}
/* C3.1: крупный баннер режима синхронизации над мини-картой */
QFrame.SyncBanner {
    background-color: #1a1613;
    border: 1px solid #10b981;
    border-radius: 8px;
}
QLabel.SyncBannerText {
    color: #f5eee6;
    font-size: 13px;
    font-weight: 600;
}
QLabel { color: #f5eee6; }
QLabel.Muted { color: #9c9186; font-size: 11px; }
/* v3.0.0 (Фаза 3): компактная строка визуального сдвига MP3 */
QLabel#SyncOffsetLabel {
    color: #9c9186;
    font-size: 12px;
    font-weight: 700;
}
QLabel#SyncOffsetLabel[state="ok"] { color: #10b981; }
QLabel#SyncOffsetLabel[state="warn"] { color: #f59e0b; }
QLabel#SyncOffsetLabel[state="far"] { color: #ef4444; }
/* v3.0.0: badge «±N мс» у транспорта (подписан на transport.mp3_offset_applied) */
QLabel#Mp3OffsetBadge {
    color: #9c9186;
    font-size: 12px;
    font-weight: 700;
    padding: 1px 6px;
    border: 1px solid #241e1a;
    border-radius: 6px;
    background-color: #151210;
}
QLabel#Mp3OffsetBadge[state="ok"] { color: #10b981; border-color: #10b981; }
QLabel#Mp3OffsetBadge[state="warn"] { color: #f59e0b; border-color: #f59e0b; }
QLabel#Mp3OffsetBadge[state="far"] { color: #ef4444; border-color: #ef4444; }
QLabel#SyncMatchLabel {
    color: #9c9186;
    font-size: 11px;
    font-weight: 600;
}
QLabel#SyncMatchLabel[state="ok"] { color: #10b981; }
QLabel#SyncMatchLabel[state="bad"] { color: #ef4444; }
QLabel.SyncLegend {
    color: #9c9186;
    font-size: 11px;
}
QPushButton#SyncLegendToggle {
    padding: 1px 4px;
    font-weight: 700;
    font-size: 11px;
}
QPushButton#SyncCompactBtn {
    padding: 1px 8px;
    font-size: 11px;
    border-radius: 6px;
}
QPushButton#SyncCompactBtn[primary="true"] {
    background-color: #059669;
    border-color: #10b981;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#SyncCompactBtn[primary="true"]:hover {
    background-color: #10b981;
}
QLabel.SectionHdr {
    color: #7a6f65;
    font-size: 10px;
    font-weight: bold;
    letter-spacing: 0.8px;
}
QLabel.Accent { color: #10b981; font-weight: 600; }

/* ===== Кнопки ===== */
QPushButton {
    background-color: #211c18;
    color: #f5eee6;
    border: 1px solid #342c26;
    border-radius: 7px;
    padding: 6px 12px;
    font-weight: 500;
    min-height: 20px;
}
QPushButton:hover {
    background-color: #2b241f;
    border-color: #463c34;
}
QPushButton:pressed {
    background-color: #191512;
}
QPushButton:disabled {
    color: #574e46;
    background-color: #171411;
    border-color: #241e1a;
}
QPushButton#BtnPrimary {
    background-color: #059669;
    border-color: #10b981;
    color: #ffffff;
    font-weight: 600;
}
QPushButton#BtnPrimary:hover {
    background-color: #10b981;
}
QPushButton#BtnResume {
    background-color: #0d2a1c;
    border-color: #065f46;
    color: #a7f3d0;
    font-weight: 600;
}
QPushButton#BtnResume:hover {
    background-color: #14532d;
    border-color: #10b981;
}
QPushButton#BtnGuitarMode:checked {
    background-color: #4c1d95;
    border-color: #7c3aed;
    color: #ede9fe;
    font-weight: 600;
}
QPushButton#BtnPlay {
    background-color: #10b981;
    border-color: #059669;
    color: #041f14;
    font-size: 14px;
    font-weight: 700;
    padding: 8px 20px;
    border-radius: 8px;
}
QPushButton#BtnPlay:hover {
    background-color: #34d399;
}
QPushButton#BtnStop {
    background-color: #dc2626;
    border-color: #ef4444;
    color: #ffffff;
    font-size: 14px;
    font-weight: 700;
    padding: 8px 20px;
    border-radius: 8px;
}
QPushButton#BtnStop:hover {
    background-color: #ef4444;
}

/* Активная петля A/B */
QPushButton[loopActive="true"] {
    background-color: #064e3b;
    border-color: #10b981;
    color: #a7f3d0;
    font-weight: 700;
}

/* Компактная кнопка меню ⋯ */
QPushButton#BtnMenu {
    background-color: transparent;
    border: 1px solid transparent;
    padding: 5px 9px;
    font-size: 16px;
    font-weight: 700;
}
QPushButton#BtnMenu:hover {
    background-color: #2b241f;
    border-color: #3f352e;
}

/* ===== QComboBox ===== */
QComboBox {
    background-color: #151210;
    color: #f5eee6;
    border: 1px solid #342c26;
    border-radius: 7px;
    padding: 5px 24px 5px 10px;
    min-height: 22px;
}
QComboBox:hover {
    border-color: #463c34;
}
QComboBox::drop-down {
    border: none;
    width: 20px;
}
QComboBox QAbstractItemView {
    background-color: #1a1613;
    color: #f5eee6;
    border: 1px solid #342c26;
    selection-background-color: #2b241f;
    selection-color: #ffffff;
    border-radius: 6px;
    padding: 4px;
}

/* ===== QMenu ===== */
QMenu {
    background-color: #1a1613;
    color: #f5eee6;
    border: 1px solid #342c26;
    border-radius: 8px;
    padding: 6px;
}
QMenu::item {
    padding: 6px 20px 6px 12px;
    border-radius: 5px;
}
QMenu::item:selected {
    background-color: #2b241f;
}
QMenu::separator {
    height: 1px;
    background-color: #2a231e;
    margin: 4px 8px;
}

/* ===== QSlider ===== */
QSlider::groove:horizontal {
    height: 4px;
    background-color: #2a231e;
    border-radius: 2px;
}
QSlider::handle:horizontal {
    background-color: #10b981;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 7px;
    border: 1px solid #059669;
}
QSlider::handle:horizontal:hover {
    background-color: #34d399;
}
QSlider::sub-page:horizontal {
    background-color: #10b981;
    border-radius: 2px;
}

/* ===== QSplitter ===== */
QSplitter::handle {
    background-color: #241e1a;
    height: 3px;
}
QSplitter::handle:hover {
    background-color: #3b312b;
}

/* ===== QScrollBar ===== */
QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 0;
}
QScrollBar::handle:vertical {
    background: #3b312b;
    border-radius: 4px;
    min-height: 30px;
}
QScrollBar::handle:vertical:hover {
    background: #4e423a;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
}
QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 0;
}
QScrollBar::handle:horizontal {
    background: #3b312b;
    border-radius: 4px;
    min-width: 30px;
}
QScrollBar::handle:horizontal:hover {
    background: #4e423a;
}
QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: none;
}

/* ===== QToolTip ===== */
QToolTip {
    background-color: #241e1a;
    color: #f5eee6;
    border: 1px solid #3f352e;
    border-radius: 6px;
    padding: 6px 10px;
    font-size: 12px;
}

/* ===== Разделители и пилюля зума ===== */
QFrame.VSep {
    background-color: #2a231e;
    max-width: 1px;
    min-width: 1px;
    border: none;
}
QFrame#ZoomGroup {
    background-color: #151210;
    border: 1px solid #342c26;
    border-radius: 7px;
}
QFrame#ZoomGroup QPushButton {
    border: none;
    background: transparent;
    padding: 4px;
    min-height: 22px;
    min-width: 26px;
}
QFrame#ZoomGroup QPushButton:hover {
    background-color: #2b241f;
    border-radius: 5px;
}
QFrame#ZoomGroup QPushButton:pressed {
    background-color: #191512;
}
/* v3.0.0 (шаг 2): сегментированный переключатель режимов («Разбор» / «Синхронизация» / «Тренировка») */
QFrame#ModeGroup {
    background-color: #151210;
    border: 1px solid #342c26;
    border-radius: 7px;
}
QFrame#ModeGroup QPushButton {
    border: none;
    background: transparent;
    padding: 4px 9px;
    min-height: 22px;
    color: #9c9186;
    font-weight: 600;
    font-size: 12px;
}
QFrame#ModeGroup QPushButton:hover {
    background-color: #2b241f;
    border-radius: 5px;
    color: #f5eee6;
}
QFrame#ModeGroup QPushButton:checked {
    background-color: #10b981;
    border-radius: 5px;
    color: #041f14;
    font-weight: 700;
}

/* ===== Статус-бар ===== */
QStatusBar {
    background-color: #151210;
    color: #9c9186;
    border-top: 1px solid #241e1a;
    font-size: 11px;
}
QStatusBar::item {
    border: none;
}
"""


def reset_loop_bounds(measure_count: int) -> tuple[int, int]:
    """B5.2.1: безопасный диапазон петли A-B для новой песни.

    Индексы тактов считаются с нуля: для песни из N тактов это весь диапазон
    0 .. N-1 (в интерфейсе показывается как «Такты 1-N»).
    """
    total = max(1, int(measure_count or 0))
    return 0, total - 1


class UiModeFadeOverlay(QWidget):
    """v3.0.1: оверлей fade-перехода между режимами интерфейса.

    Полупрозрачная заливка цвета фона (#12100e) поверх окна: alpha анимируется
    QPropertyAnimation (свойство fadeAlpha, 0..255). Ни QGraphicsEffect, ни grab()
    не используются — в кадре один fillRect и уже созданный QColor (0 конструкторов
    Qt в paintEvent). Мышь не перехватывает: клики уходят в окно как обычно.
    """

    BG_COLOR = "#12100e"

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.NoFocus)
        self._alpha: int = 0
        self._color = QColor(self.BG_COLOR)
        self.hide()

    def fade_alpha(self) -> int:
        return int(self._alpha)

    def set_fade_alpha(self, value) -> None:
        try:
            a = int(value)
        except (TypeError, ValueError):
            return
        a = 0 if a < 0 else (255 if a > 255 else a)
        if a == self._alpha:
            return
        self._alpha = a
        self.update()

    fadeAlpha = Property(int, fade_alpha, set_fade_alpha)

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt API)
        if self._alpha <= 0:
            return
        p = QPainter(self)
        self._color.setAlpha(self._alpha)
        p.fillRect(self.rect(), self._color)
        p.end()


class MainWindow(QMainWindow):
    # v3.0.1: длительность fade-перехода между режимами интерфейса (мс)
    UI_MODE_FADE_MS = 180
    # v3.0.1: пороги адаптивного транспорта (логические px ширины окна)
    # 1540 — с кнопкой записи полный транспорт требует ~1499 px + поля окна
    DOCK_COMPACT_WIDTH = 1540   # < — компактный режим (узкие отступы, часть кнопок скрыта)
    DOCK_NARROW_WIDTH = 1200    # < — узкий режим (скрыто больше второстепенного)
    # v3.0.1: сколько живёт тултип первого входа в режим (мс, 4–6 с)
    MODE_TIP_MS = 5000

    def __init__(self, storage: AppStorage) -> None:
        super().__init__()
        self.storage = storage
        # v3.0.1: feature flag use_pyrubberband (env GPS_RUBBERBAND=0 приоритетнее флага)
        try:
            apply_rubberband_feature_flag(self._feature_flag("use_pyrubberband", True))
        except Exception:
            pass
        # v3.0.1: MIDI-вход (опционально; без mido/rtmidi просто выключен)
        self._midi_input = MidiInput(self)
        self._midi_input.midi_message.connect(self._on_midi_message)
        self._midi_settings: dict = {}
        try:
            self._midi_settings = self.storage.load_midi_settings()
        except Exception:
            self._midi_settings = {}
        self.ex_store = ExerciseStore(storage.storage_dir)
        self.tab_edit_store = TabEditStore(storage.storage_dir)
        self._current_tab_sha256: str = ""
        self.current_exercise: Exercise | None = None
        self.current_tab_path: str = ""
        self.listen_play_mode: bool = False
        self.guitar_mode: bool = False
        self._last_listen_play_pass: int = -1
        self.lang = load_lang(self.storage.storage_dir)
        self.sync_offset_ms: int = int(self.storage.load_sync_offset_ms())
        # C1: сдвиг привязки MP3/WAV (живёт в Mp3Binding → storage/tab_mp3.json)
        self.mp3_offset_ms: int = 0
        self._mp3_offset_dragging: bool = False   # живой drag сдвига MP3 (мини-карта)
        # C2: режим редактирования опорных точек синхронизации (сессионный флаг)
        self.sync_edit_mode: bool = False
        # v3.0.0 (Фаза 3): визуальный сдвиг MP3 — основной sync-режим;
        # редактор опорных точек спрятан под «Дополнительно → Редактор точек»
        self.sync_points_mode: bool = False
        self.sync_onboarding_done: bool = False
        try:
            self.sync_onboarding_done = bool(self.storage.load_sync_onboarding_done())
        except Exception:
            self.sync_onboarding_done = False
        self._last_sync_playhead_update: float = 0.0
        # C3.4: последняя отпущенная точка синхронизации (для «Проверить стык»)
        self._last_sync_point_index: int = -1
        # C3: транспонирование ±6 полутонов (только звук, Song и табы не меняются)
        self.pitch_semitones: int = 0
        # D3 (v3.0.0): аккорды/тональность активной дорожки (пересчёт при смене строя и дорожки)
        self._chord_changes: list = []
        self._chord_starts: list = []
        self._chord_key_label: str = ""
        self._chord_tuning: tuple = ()
        self._chord_capo: int = 0
        self._chord_shown: tuple = ("", ())
        # v3.0.0 (Фаза 2): «режим новичка» — скрывает всё лишнее, сохраняется в settings.json
        self.beginner_mode: bool = False
        try:
            self.beginner_mode = bool(self.storage.load_beginner_mode())
        except Exception:
            self.beginner_mode = False
        self._beginner_saved_vis: dict = {}
        # v3.0.0 (шаг 2): режим интерфейса («Разбор» / «Синхронизация» / «Тренировка»)
        self.ui_mode: str = UI_MODE_DEFAULT
        self._ui_mode_tips_seen: list = []
        # v3.0.1: fade-переход между режимами (оверлей + QPropertyAnimation, см. set_ui_mode)
        self._ui_fade_overlay = None
        self._ui_fade_animation = None
        self._ui_fade_state = None
        # v3.0.1: онбординг — экран приветствия при первом запуске (см. _maybe_show_onboarding)
        self._onboarding_checked: bool = False
        self._onboarding_open: bool = False
        self._onboarding_dialog = None

        ensure_icon_files()

        self.setWindowTitle("Guitar Practice Studio")
        self.resize(1440, 860)
        # v3.0.1: 1024×600 — чтобы окно влезало на 1366×768 @125 % (1093×614 лог. px);
        # транспорт при этом уходит в компактный/узкий режим (см. _update_bottom_dock_mode)
        self.setMinimumSize(1024, 600)
        self.setStyleSheet(STUDIO_QSS)

        self.audio_cfg = self.storage.load_audio_settings()
        self.audio_out = AudioOut(
            device_name=self.audio_cfg["device_name"],
            blocksize=max(1024, int(self.audio_cfg["blocksize"])),
            hostapi=self.audio_cfg["hostapi"],
        )

        self.synth = SynthEngine(user_bank_path=self.storage.get_active_user_bank())
        self.song_handle: LazySongHandle | None = None
        self.transport: Transport | None = None

        self.active_track_idx: int = 0
        self.active_track_b_idx: int | None = None

        self.segments: list[dict] = []
        self.beat_offsets: list[float] = []
        self.sample_starts: list[int] = []
        self.total_beats: float = 0.0
        self.current_seg_idx: int = 0

        self.segments_b: list[dict] = []
        self.beat_offsets_b: list[float] = []
        self.sample_starts_b: list[int] = []
        self.current_seg_b_idx: int = 0

        self.song_bpm: int = 120
        self.reference_bpm: int = 120
        self.target_bpm: int = 120
        self.track_mix_mode: int = 0
        self.metro_mode_idx: int = 0
        self.metro_vol_val: int = 70
        self.preroll_enabled: bool = True
        self.zoom_pct: int = 100
        # v3.0.0: горизонтальный зум табов — сколько тактов на всю ширину дорожки
        # (3.0 = как раньше; 1.0 = «один такт на весь экран» для плотного соло)
        self.tab_zoom_bars: float = 3.0
        try:
            self.tab_zoom_bars = float(self.storage.load_tab_zoom_bars())
        except Exception:
            self.tab_zoom_bars = 3.0
        self.loop_active: bool = False
        self.loop_m_start: int = 0
        self.loop_m_end: int = 3
        self.lead_in_bars: int = 0

        # B5.4: отсчёт (Count-in) и умный разгон петли — дефолт 1 такт, клики, 1-й круг
        ci_cfg = self.storage.load_count_in_settings()
        self.count_in_bars: int = int(ci_cfg["count_in_bars"])
        self.count_in_mode: str = str(ci_cfg["count_in_mode"])
        self.count_in_loop_mode: str = str(ci_cfg["count_in_loop_mode"])
        self.lead_in_bars = self.count_in_bars  # legacy-зеркало для Exercise.lead_in_bars
        self.preroll_enabled = self.count_in_bars > 0 and self.count_in_loop_mode != "off"

        self._step_mode_active: bool = False
        self._pending_play: bool = False
        self._play_ui_active: bool = False
        self._step_loops_at_start: int = 0
        self._step_start_measure: int = 0
        self._pitch_hint_shown: bool = False

        # v3.0.0 (C2): режим фокуса (F11 / Esc) — вариант A: транспорт остаётся,
        # скрываются карточки/мини-карта; виджеты не уничтожаются
        self.focus_mode: bool = False

        # v3.0.0: контроллеры (разбиение монолита, п.2.4 ARCHITECTURE_LIMITS):
        # меню ⋯ и MP3, режим фокуса, отсчёт/разгон, редактор точек синхронизации.
        # MainWindow остаётся оркестратором и делегирует им прежние методы.
        self.menu_ctrl = MenuController(self)
        self.focus_ctrl = FocusController(self)
        self.count_in_ctrl = CountInController(self)
        self.sync_ctrl = SyncController(self)

        # E1/E2 (v3.0.0): ПОСТОЯННЫЙ AudioIn (живёт всё окно) + фоновый анализатор
        # Feedback Mode. AudioIn слушает только когда включён Feedback Mode (или
        # открыт диалог настроек); закрывается в closeEvent.
        self.audio_in = None
        self.feedback = None
        self.feedback_enabled = False
        self._feedback_window = (0, 0)
        self._feedback_expected = []
        try:
            _fb_cfg = self.storage.load_feedback_settings()
        except Exception:
            _fb_cfg = {"feedback_mode": "auto", "feedback_tolerance_ms": 50, "input_chunk_seconds": 2.0}
        self.feedback_mode = str(_fb_cfg.get("feedback_mode", "auto") or "auto")
        self.feedback_tolerance_ms = int(_fb_cfg.get("feedback_tolerance_ms", 50) or 50)
        self.feedback_chunk_seconds = float(_fb_cfg.get("input_chunk_seconds", 2.0) or 2.0)
        # E2 (v3.0.0): Wait Mode (пошаговый режим)
        self.wait_mode = bool(_fb_cfg.get("wait_mode", False))
        self.wait_timeout_sec = float(_fb_cfg.get("wait_mode_timeout_sec", 5.0) or 5.0)
        self.wait_guard = None
        self._wait_active = False
        self._wait_correct = False
        self._wait_timed_out = False
        self._wait_prompt = False
        self._wait_note_abs = None
        try:
            _in_cfg = self.storage.load_input_settings()
            self.audio_in = AudioIn(gate_db=float(_in_cfg.get("input_noise_gate_db", -45.0)))
            # Правка B (v3.0.0): сохранённое усиление входа применяется сразу при старте
            self.audio_in.set_gain_db(float(_in_cfg.get("input_gain_db", 0.0) or 0.0))
            self.feedback = FeedbackAnalyzer(
                self.audio_in,
                chunk_seconds=self.feedback_chunk_seconds,
                mode=self.feedback_mode,
                tolerance_ms=self.feedback_tolerance_ms,
                input_offset_ms=int(_in_cfg.get("input_offset_ms", 0) or 0),
            )
            # E2: эталон «по окну» — ноты табулатуры вокруг текущей позиции Song
            self.feedback.set_expected_provider(self._feedback_expected_provider)
            self.feedback.set_position_provider(self._feedback_position_provider)
            # E2: быстрый детектор для Wait Mode (без librosa, ~1 мс на окно)
            self.wait_guard = WaitGuard(
                self.audio_in,
                on_correct=self._on_wait_correct,
                on_timeout=self._on_wait_timeout,
                timeout_sec=self.wait_timeout_sec,
            )
            # У1: прогрев librosa/numba в фоне при старте (первый чанк быстрее)
            warmup_async()
        except Exception:
            self.audio_in = None
            self.feedback = None
            self.wait_guard = None
        # v3.0.1: запись входа AudioIn в WAV (отдельный приёмник + свой поток-писатель)
        self._recorder = AudioRecorder(self.audio_in, self)
        self._record_started_input = False
        self._record_sec_shown = -1

        self._scrub_dir: int = 0
        self._scrub_beat: float = 0.0
        self._scrub_last_t: float = 0.0
        self._scrub_timer = QTimer(self)
        self._scrub_timer.setInterval(16)
        self._scrub_timer.timeout.connect(self._on_scrub_tick)

        # Единственный мастер-тикер 60 Гц (B5.2): кадры анимаций + транспортный UI
        self._ui_timer = QTimer(self)
        self._ui_timer.setTimerType(Qt.PreciseTimer)
        self._ui_timer.setInterval(16)
        self._ui_timer.timeout.connect(self._on_ui_tick)

        # Замер FPS/CPU (B5.2): окна по 5 сек → storage/perf_log.jsonl
        self.perf = PerfMeter(os.path.join(self.storage.storage_dir, "perf_log.jsonl"))

        self._bg_status_text: str = ""
        # Правка P1a: True, пока в статус-баре висит текст подготовки/пересборки
        self._bg_preparing: bool = False

        self._build_ui()
        self._apply_language()

        # v3.0.0 (шаг 2): горячие клавиши режимов интерфейса (Ctrl+1 / Ctrl+2 / Ctrl+3)
        self._mode_shortcuts = []
        for _seq, _mode in (("Ctrl+1", "analysis"), ("Ctrl+2", "sync"), ("Ctrl+3", "training")):
            _sc = QShortcut(QKeySequence(_seq), self)
            _sc.setContext(Qt.WindowShortcut)
            _sc.activated.connect(lambda m=_mode: self.set_ui_mode(m, animate=True))
            self._mode_shortcuts.append(_sc)

        # E2 (v3.0.0): раз в 500 мс забираем результаты анализа Feedback Mode
        self._feedback_timer = QTimer(self)
        self._feedback_timer.setInterval(500)
        self._feedback_timer.timeout.connect(self._on_feedback_tick)

        # E2 (v3.0.0): Wait Mode — раз в 100 мс проверяем «ждём ноту» и запускаем WaitGuard
        self._wait_timer = QTimer(self)
        self._wait_timer.setInterval(100)
        self._wait_timer.timeout.connect(self._on_wait_tick)

        # v3.0.0: живой сдвиг MP3 применяется СРАЗУ на каждый mouseMove
        # (minimap.mp3_offset_dragged -> transport.set_mp3_offset(persist=False)),
        # поэтому таймера живого применения нет. QTimer singleShot 110 мс —
        # ТОЛЬКО для тяжёлого пересчёта «✓ Совпадает / ✗ Не совпадает».
        self._mp3_match_timer = QTimer(self)
        self._mp3_match_timer.setSingleShot(True)
        self._mp3_match_timer.setInterval(110)
        self._mp3_match_timer.timeout.connect(self._apply_live_mp3_match)

        # Миграция settings.json (B5.0): schema_version, диапазон sync_offset_ms
        success, warn_key = self.storage.migrate_settings()
        if not success or warn_key:
            fallbacks = {
                "warn.schema_newer": (
                    "Файл настроек создан более новой версией приложения. Настройки не изменены.",
                    "Settings file was created by a newer version of the app. Settings were not changed.",
                ),
                "warn.sync_offset_reset": (
                    "Калибровка задержки была вне диапазона и сброшена в 0.",
                    "Delay calibration was out of range and has been reset to 0.",
                ),
            }
            ru, en = fallbacks.get(warn_key, (warn_key, warn_key))
            self.warn_lbl.setText(self._safe_tr(warn_key, ru, en))
            self.warn_banner.setVisible(True)

        # v3.0.0 (шаг 2): применить сохранённый режим интерфейса (без перезаписи settings.json)
        try:
            self.ui_mode = str(self.storage.load_ui_mode())
        except Exception:
            self.ui_mode = UI_MODE_DEFAULT
        try:
            self._ui_mode_tips_seen = list(self.storage.load_ui_mode_tips_seen())
        except Exception:
            self._ui_mode_tips_seen = []
        try:
            self.set_ui_mode(self.ui_mode, save=False, show_tip=False)
        except Exception:
            pass

        self._check_soundfont_status()
        self._load_builtin_demo("chromatic_1234")
        QApplication.instance().installEventFilter(self)
        # v3.0.1: MIDI-порт из settings.json — тихо, без модальных окон
        self._open_midi_from_settings()

    # --- Вспомогательные методы для текста ---

    @staticmethod
    def _clean_btn_text(txt: str) -> str:
        for ch in (
            "🎸", "🎵", "📂", "🎯", "🎚", "🔍", "♥", "❤️", "📥", "📤",
            "➕", "🗑", "⏱", "💡", "✏️", "🔁", "🎼", "🎶", "⚙", "⋯",
        ):
            txt = txt.replace(ch, "")
        return " ".join(txt.split()).strip()

    def _safe_tr(self, key: str, fallback_ru: str, fallback_en: str) -> str:
        val = tr(self.lang, key)
        if not val or val == key or val.startswith(key):
            return fallback_ru if self.lang == "ru" else fallback_en
        return self._clean_btn_text(val)

    def _feature_flag(self, name: str, default: bool = True) -> bool:
        """v3.0.1: значение feature flag из settings.json (ошибка чтения → default)."""
        try:
            return bool(self.storage.is_feature_enabled(name, default))
        except Exception:
            return bool(default)

    # --- Горячие клавиши ---

    def eventFilter(self, obj, event):
        if not self.isActiveWindow():
            return False
        etype = event.type()
        if etype == QEvent.KeyPress:
            key = event.key()
            # B5.5: F11 / Esc режима фокуса — раньше остальных горячих клавиш,
            # при открытом меню/диалоге клавишу не перехватываем
            if QApplication.activePopupWidget() is None and QApplication.activeModalWidget() is None:
                if self._handle_focus_hotkey(key, event.isAutoRepeat()):
                    return True
            if key == Qt.Key_Space and not event.isAutoRepeat():
                if event.modifiers() & Qt.ShiftModifier:
                    self._on_step_play()
                else:
                    self._on_toggle_play()
                return True
            if key in (Qt.Key_Left, Qt.Key_Right):
                if not event.isAutoRepeat():
                    self._start_scrub(-1 if key == Qt.Key_Left else 1)
                return True
            if key == Qt.Key_Up and not event.isAutoRepeat():
                self._step_measure(-1)
                return True
            if key == Qt.Key_Down and not event.isAutoRepeat():
                self._step_measure(1)
                return True
            if key == Qt.Key_A and not event.isAutoRepeat():
                self._on_set_loop_a()
                return True
            if key == Qt.Key_B and not event.isAutoRepeat():
                self._on_set_loop_b()
                return True
            if key == Qt.Key_M and not event.isAutoRepeat():
                self._on_mark_hard_spot()
                return True
            if key == Qt.Key_G and not event.isAutoRepeat():
                self.btn_guitar_mode.toggle()
                return True
            if key == Qt.Key_BracketLeft and not event.isAutoRepeat():
                if event.modifiers() & Qt.ShiftModifier:
                    self._change_sync_offset(-10)
                    return True
            if key == Qt.Key_BracketRight and not event.isAutoRepeat():
                if event.modifiers() & Qt.ShiftModifier:
                    self._change_sync_offset(10)
                    return True
            if key == Qt.Key_Escape and not event.isAutoRepeat():
                # v3.0.0 (Фаза 3): в sync-режиме Esc отменяет неприменённый сдвиг MP3
                if getattr(self, "sync_edit_mode", False) and self._sync_cancel_preview():
                    return True
                if self.transport and self.transport.is_playing:
                    self._stop_playback()
                elif self.scrolltrack.clear_selection():
                    self.pos_lbl.setText(self._safe_tr("ready_hint", "Готово", "Ready"))
                else:
                    self._on_clear_loop()
                return True
        elif etype == QEvent.KeyRelease and not event.isAutoRepeat():
            if event.key() in (Qt.Key_Left, Qt.Key_Right) and self._scrub_dir != 0:
                self._stop_scrub()
                return True
        return super().eventFilter(obj, event)

    # --- Сборка интерфейса ---

    def _build_ui(self) -> None:
        root = QWidget()
        root.setObjectName("Root")
        self.setCentralWidget(root)
        main_lay = QVBoxLayout(root)
        main_lay.setContentsMargins(12, 8, 12, 8)
        main_lay.setSpacing(6)

        # ===== Статус-бар (постоянная сводка) =====
        self.status_info_lbl = QLabel("")
        self.status_info_lbl.setProperty("class", "Muted")
        self.statusBar().addPermanentWidget(self.status_info_lbl)

        # ===== Шапка (разгруженная: 4 группы + меню ⋯) =====
        header = QFrame()
        header.setProperty("class", "Card")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(10, 6, 10, 6)
        hl.setSpacing(8)

        def _vsep() -> QFrame:
            sep = QFrame()
            sep.setProperty("class", "VSep")
            sep.setFixedWidth(1)
            sep.setFixedHeight(22)
            return sep

        # --- Группа 1: бренд ---
        brand_icon = QLabel()
        brand_icon.setPixmap(icon("guitar", "#10b981", 18).pixmap(18, 18))
        hl.addWidget(brand_icon)

        brand = QLabel("GPS STUDIO")
        brand.setProperty("class", "Accent")
        brand.setFont(QFont("Segoe UI", 13, QFont.Bold))
        hl.addWidget(brand)

        hl.addWidget(_vsep())

        # --- Группа 2: файл ---
        self.btn_resume = QPushButton()
        self.btn_resume.setObjectName("BtnResume")
        self.btn_resume.setFocusPolicy(Qt.NoFocus)
        self.btn_resume.setVisible(False)
        self.btn_resume.clicked.connect(self._on_resume_latest)
        hl.addWidget(self.btn_resume)

        self.btn_open_menu = QPushButton()
        self.btn_open_menu.setObjectName("BtnPrimary")
        self.btn_open_menu.setFocusPolicy(Qt.NoFocus)
        self.btn_open_menu.clicked.connect(self._on_show_open_menu)
        hl.addWidget(self.btn_open_menu)

        self.btn_demos = QPushButton()
        self.btn_demos.setFocusPolicy(Qt.NoFocus)
        self.btn_demos.clicked.connect(self._on_show_demos_menu)
        hl.addWidget(self.btn_demos)

        hl.addWidget(_vsep())

        # --- Группа 3: название (растягивается) ---
        self.title_lbl = QLabel()
        self.title_lbl.setFont(QFont("Segoe UI", 13, QFont.Bold))
        hl.addWidget(self.title_lbl, 1)

        # --- Группа 3.5 (v3.0.0, шаг 2): переключатель режимов интерфейса ---
        self.mode_group = QFrame()
        self.mode_group.setObjectName("ModeGroup")
        mgl = QHBoxLayout(self.mode_group)
        mgl.setContentsMargins(3, 3, 3, 3)
        mgl.setSpacing(2)
        self._mode_buttons: dict[str, QPushButton] = {}
        self._mode_btn_group = QButtonGroup(self)
        self._mode_btn_group.setExclusive(True)
        for _mkey, _micon in (("analysis", "book-open"), ("sync", "music"), ("training", "mic")):
            _mb = QPushButton()
            _mb.setCheckable(True)
            _mb.setFocusPolicy(Qt.NoFocus)
            _mb.setIcon(icon(_micon, "#f5eee6", 16))
            _mb.setIconSize(QSize(16, 16))
            _mb.clicked.connect(lambda _c=False, m=_mkey: self.set_ui_mode(m, animate=True))
            self._mode_btn_group.addButton(_mb)
            self._mode_buttons[_mkey] = _mb
            mgl.addWidget(_mb)
        hl.addWidget(self.mode_group)

        hl.addWidget(_vsep())

        # --- Группа 4: партии ---
        self.lbl_track = QLabel()
        hl.addWidget(self.lbl_track)
        self.track_combo = QComboBox()
        self.track_combo.setMinimumWidth(145)
        self.track_combo.setFocusPolicy(Qt.NoFocus)
        self.track_combo.currentIndexChanged.connect(self._on_track_changed)
        hl.addWidget(self.track_combo)

        self.lbl_track_b = QLabel()
        hl.addWidget(self.lbl_track_b)
        self.track_b_combo = QComboBox()
        self.track_b_combo.setMinimumWidth(130)
        self.track_b_combo.setFocusPolicy(Qt.NoFocus)
        self.track_b_combo.currentIndexChanged.connect(self._on_track_b_changed)
        hl.addWidget(self.track_b_combo)

        hl.addWidget(_vsep())

        # --- Группа 5: зум (пилюля) ---
        zoom_group = QFrame()
        zoom_group.setObjectName("ZoomGroup")
        zgl = QHBoxLayout(zoom_group)
        zgl.setContentsMargins(3, 3, 3, 3)
        zgl.setSpacing(2)

        self.btn_zoom_out = QPushButton()
        self.btn_zoom_out.setFocusPolicy(Qt.NoFocus)
        self.btn_zoom_out.setIcon(icon("zoom-out", "#f5eee6", 16))
        self.btn_zoom_out.setIconSize(QSize(16, 16))
        self.btn_zoom_out.clicked.connect(lambda: self._change_zoom(-15))
        zgl.addWidget(self.btn_zoom_out)

        self.btn_zoom_in = QPushButton()
        self.btn_zoom_in.setFocusPolicy(Qt.NoFocus)
        self.btn_zoom_in.setIcon(icon("zoom-in", "#f5eee6", 16))
        self.btn_zoom_in.setIconSize(QSize(16, 16))
        self.btn_zoom_in.clicked.connect(lambda: self._change_zoom(15))
        zgl.addWidget(self.btn_zoom_in)

        self.btn_auto_zoom = QPushButton()
        self.btn_auto_zoom.setFocusPolicy(Qt.NoFocus)
        self.btn_auto_zoom.setIcon(icon("auto-zoom", "#f5eee6", 16))
        self.btn_auto_zoom.setIconSize(QSize(16, 16))
        self.btn_auto_zoom.clicked.connect(self._on_auto_zoom)
        zgl.addWidget(self.btn_auto_zoom)

        # v3.0.0: пресет «1 такт на весь экран» (плотное соло читается)
        self.btn_tab_fit_bar = QPushButton()
        self.btn_tab_fit_bar.setFocusPolicy(Qt.NoFocus)
        self.btn_tab_fit_bar.setCheckable(True)
        self.btn_tab_fit_bar.setFixedHeight(22)
        self.btn_tab_fit_bar.clicked.connect(self._on_tab_fit_bar_clicked)
        zgl.addWidget(self.btn_tab_fit_bar)

        hl.addWidget(zoom_group)
        # v3.0.0 (Фаза 2): ссылка для «режима новичка» (скрыть пилюлю зума)
        self.zoom_group = zoom_group

        hl.addStretch(1)

        # Скрытый переключатель «За гитарой» (для горячей клавиши G и синхронизации)
        self.btn_guitar_mode = QPushButton()
        self.btn_guitar_mode.setObjectName("BtnGuitarMode")
        self.btn_guitar_mode.setCheckable(True)
        self.btn_guitar_mode.setVisible(False)
        self.btn_guitar_mode.toggled.connect(self._on_toggle_guitar_mode)

        # Кнопка меню ⋯
        self.btn_main_menu = QPushButton("⋯")
        self.btn_main_menu.setObjectName("BtnMenu")
        self.btn_main_menu.setFocusPolicy(Qt.NoFocus)
        self.btn_main_menu.clicked.connect(self._on_show_main_menu)
        hl.addWidget(self.btn_main_menu)

        main_lay.addWidget(header)
        # ===== Баннер предупреждений =====
        self.warn_banner = QFrame()
        self.warn_banner.setProperty("class", "WarnBanner")
        self.warn_banner.setVisible(False)
        wl = QHBoxLayout(self.warn_banner)
        wl.setContentsMargins(10, 4, 10, 4)
        self.warn_lbl = QLabel("")
        self.warn_lbl.setWordWrap(True)
        wl.addWidget(self.warn_lbl, 1)
        btn_hide_warn = QPushButton("OK")
        btn_hide_warn.setFocusPolicy(Qt.NoFocus)
        btn_hide_warn.clicked.connect(lambda: self.warn_banner.setVisible(False))
        wl.addWidget(btn_hide_warn)
        main_lay.addWidget(self.warn_banner)        

        # ===== HUD для режима «За гитарой» =====
        self.guitar_hud = QFrame()
        self.guitar_hud.setProperty("class", "DockCard")
        self.guitar_hud.setVisible(False)
        ghl = QHBoxLayout(self.guitar_hud)
        ghl.setContentsMargins(12, 5, 12, 5)
        self.hud_tempo_lbl = QLabel()
        self.hud_tempo_lbl.setFont(QFont("Segoe UI", 13, QFont.Bold))
        self.hud_tempo_lbl.setProperty("class", "Accent")
        ghl.addWidget(self.hud_tempo_lbl)
        ghl.addStretch(1)
        self.hud_hint_lbl = QLabel()
        self.hud_hint_lbl.setProperty("class", "Muted")
        ghl.addWidget(self.hud_hint_lbl)
        main_lay.addWidget(self.guitar_hud)

        # ===== C3.1: крупный баннер-подсказка режима синхронизации =====
        self.sync_banner = QFrame()
        self.sync_banner.setProperty("class", "SyncBanner")
        self.sync_banner.setVisible(False)
        sbl = QHBoxLayout(self.sync_banner)
        sbl.setContentsMargins(12, 6, 12, 6)
        self.sync_banner_lbl = QLabel("")
        self.sync_banner_lbl.setProperty("class", "SyncBannerText")
        self.sync_banner_lbl.setWordWrap(True)
        sbl.addWidget(self.sync_banner_lbl, 1)
        # v3.0.0 (Фаза 3): «Пропустить обучение» (sync_onboarding_done в settings.json)
        self.sync_banner_skip = QPushButton("")
        self.sync_banner_skip.setFocusPolicy(Qt.NoFocus)
        self.sync_banner_skip.setFixedHeight(26)
        self.sync_banner_skip.setVisible(False)
        self.sync_banner_skip.clicked.connect(lambda _checked=False: self._on_sync_onboarding_skip())
        sbl.addWidget(self.sync_banner_skip)
        main_lay.addWidget(self.sync_banner)

        # ===== Мини-карта + панель зума 1x/2x/4x (C3.1) =====
        self.minimap = MinimapWidget()
        self.minimap.seekSegment.connect(self._jump_to_segment)
        self.minimap.seekSection.connect(self._jump_to_segment)
        self.minimap.loopRangeSelected.connect(self._on_minimap_loop_range)
        self.minimap.sync_map_changed.connect(self._on_minimap_sync_map_changed)
        self.minimap.zoom_changed.connect(self._on_minimap_zoom_changed)
        self.minimap.view_changed.connect(self._on_minimap_view_changed)
        # v3.0.0: ОДИН путь жеста сдвига MP3 (три сигнала с РАЗНЫМИ именами —
        # петля невозможна по построению):
        #   minimap.mp3_offset_dragged        → transport.set_mp3_offset(persist=False)
        #   minimap.mp3_offset_drag_released  → transport.set_mp3_offset(persist=True)
        #   transport.mp3_offset_applied      → minimap.set_mp3_offset (ПАССИВНЫЙ сеттер)
        self.minimap.mp3_offset_dragged.connect(self._on_mp3_offset_dragged)
        self.minimap.mp3_offset_drag_released.connect(self._on_mp3_offset_drag_released)
        # C3.4: отпустили точку синхронизации — можно сразу проверить стык
        self.minimap.sync_overlay.point_released.connect(self._on_sync_point_released)

        self.minimap_zoom = MinimapZoomBar()
        self.minimap_zoom.setMinimumHeight(96)
        self.minimap_zoom.setVisible(False)
        self.minimap_zoom.zoom_changed.connect(self._on_zoom_bar_changed)

        minimap_row = QHBoxLayout()
        minimap_row.setContentsMargins(0, 0, 0, 0)
        minimap_row.setSpacing(6)
        minimap_row.addWidget(self.minimap, 1)
        minimap_row.addWidget(self.minimap_zoom)
        main_lay.addLayout(minimap_row)

        self.minimap_scroll = QScrollBar(Qt.Horizontal)
        self.minimap_scroll.setFocusPolicy(Qt.NoFocus)
        self.minimap_scroll.setVisible(False)
        self.minimap_scroll.valueChanged.connect(self._on_minimap_scrollbar_moved)
        main_lay.addWidget(self.minimap_scroll)

        # ===== v3.0.0 (Фаза 3): панель визуального сдвига MP3 (счётчик, ±мс, Применить) =====
        self.sync_shift_panel = SyncShiftPanel()
        self.sync_shift_panel.setVisible(False)
        self.sync_shift_panel.nudge_requested.connect(self._on_sync_nudge_requested)
        self.sync_shift_panel.apply_requested.connect(self._on_sync_apply_offset)
        self.sync_shift_panel.reset_requested.connect(self._on_sync_reset_offset)
        self.sync_shift_panel.auto_fit_requested.connect(lambda: self._on_auto_align_mp3())
        main_lay.addWidget(self.sync_shift_panel)

        # ===== E2: шкала обратной связи «Раньше / Точно / Позже» (видна при Feedback Mode) =====
        self.feedback_scale = FeedbackScaleWidget()
        self.feedback_scale.set_tolerance(int(self.feedback_tolerance_ms))
        self.feedback_scale.set_language(self.lang)
        self.feedback_scale.setVisible(False)
        main_lay.addWidget(self.feedback_scale)

        # ===== Дорожки табов (A и B) =====
        self.track_splitter = QSplitter(Qt.Vertical)
        self.track_splitter.setChildrenCollapsible(False)

        self.scrolltrack = ScrollTrackWidget()
        self.scrolltrack.set_tab_mode(True)
        self.scrolltrack.seekBeat.connect(self._on_scrolltrack_seek)
        self.scrolltrack.noteClicked.connect(self._on_scrolltrack_note_clicked)
        self.scrolltrack.noteContextMenuRequested.connect(self._on_scrolltrack_note_context_menu)
        self.track_splitter.addWidget(self.scrolltrack)

        self.scrolltrack_b = ScrollTrackWidget()
        self.scrolltrack_b.set_tab_mode(True)
        self.scrolltrack_b.setMinimumHeight(200)
        self.scrolltrack_b.setVisible(False)
        self.scrolltrack_b.seekBeat.connect(self._on_scrolltrack_b_seek)
        self.scrolltrack_b.noteContextMenuRequested.connect(self._on_scrolltrack_b_note_context_menu)
        self.track_splitter.addWidget(self.scrolltrack_b)

        # v3.0.0: применить сохранённый горизонтальный зум табов (settings.json → tab_zoom_bars)
        try:
            self.scrolltrack.set_visible_bars(self.tab_zoom_bars)
            self.scrolltrack_b.set_visible_bars(self.tab_zoom_bars)
        except Exception:
            pass

        self.track_splitter.setStretchFactor(0, 3)
        self.track_splitter.setStretchFactor(1, 2)
        main_lay.addWidget(self.track_splitter, 1)

        # ===== Гриф =====
        # v3.0.0: GPU-рендер грифа (QOpenGLWidget) с fallback на QPainter-виджет
        # v3.0.1: feature flag use_opengl_fretboard (GPS_NO_OPENGL=1 всё равно приоритетнее)
        self.fretboard = create_fretboard(
            use_opengl=self._feature_flag("use_opengl_fretboard", True)
        )
        self.fretboard.noteClicked.connect(self._on_fret_preview_click)
        self.fretboard.animationRequested.connect(self._ensure_anim_ticker)
        # D3: карточка аккорда (название + аппликация + тональность) слева от грифа
        self.chord_diagram = ChordDiagramWidget()
        self.chord_diagram.set_language(self.lang)
        board_row = QHBoxLayout()
        board_row.setContentsMargins(0, 0, 0, 0)
        board_row.setSpacing(8)
        board_row.addWidget(self.chord_diagram)
        board_row.addWidget(self.fretboard, 1)
        main_lay.addLayout(board_row)

        # ===== Микшер (скрыт) =====
        self.mixer_panel = MixerWidget()
        self.mixer_panel.setVisible(False)
        self.mixer_panel.channelChanged.connect(self._on_mixer_channel_changed)
        # C1: привязка MP3/WAV и баланс «Синтезатор ↔ Оригинал»
        self.mixer_panel.mp3_panel.mp3_load_requested.connect(self._on_mp3_load_requested)
        self.mixer_panel.mp3_panel.mp3_remove_requested.connect(self._on_mp3_remove_requested)
        self.mixer_panel.mp3_panel.balance_changed.connect(self._on_mp3_balance_changed)
        # v3.0.0 (Фаза 1): мёртвые зоны слайдера — mute MP3/синта + сохранение положения
        self.mixer_panel.mp3_panel.mute_changed.connect(self._on_mp3_mute_changed)
        self.mixer_panel.mp3_panel.balance_value_changed.connect(
            self._on_mp3_balance_value_changed
        )
        # C3.4: прямые кнопки синхронизации в панели MP3
        self.mixer_panel.mp3_panel.sync_toggle_requested.connect(self._on_sync_toggle_ui)
        self.mixer_panel.mp3_panel.sync_auto_align_requested.connect(
            lambda: self._on_auto_align_mp3()
        )
        self.mixer_panel.mp3_panel.sync_reset_requested.connect(
            lambda: self._on_reset_sync_points()
        )
        self.mixer_panel.mp3_panel.sync_check_requested.connect(
            lambda: self._on_check_sync_junction()
        )
        # C3: транспонирование ±6 полутонов
        self.mixer_panel.pitch_panel.pitch_changed.connect(self._on_pitch_changed)
        # v3.0.0 (Фаза 1): восстановить положение слайдера «Синт ↔ Ориг» (mp3_balance)
        try:
            self.mixer_panel.mp3_panel.set_balance_value(int(self.storage.load_mp3_balance()))
        except Exception:
            pass
        main_lay.addWidget(self.mixer_panel)

        # ===== Нижний транспортный док (3 карточки) =====
        dock = QFrame()
        dock.setProperty("class", "Card")
        self.bottom_dock = dock  # B5.5: hide()/show() без пересоздания layout
        dl = QHBoxLayout(dock)
        dl.setContentsMargins(10, 6, 10, 6)
        dl.setSpacing(10)

        # --- Карточка 1: Навигация и старт ---
        c_nav = QFrame()
        c_nav.setProperty("class", "DockCard")
        nl = QVBoxLayout(c_nav)
        nl.setContentsMargins(8, 6, 8, 6)
        nl.setSpacing(4)
        self.hdr_nav = QLabel()
        self.hdr_nav.setProperty("class", "SectionHdr")
        nl.addWidget(self.hdr_nav)

        n_row = QHBoxLayout()
        n_row.setSpacing(5)
        self.btn_b0 = QPushButton()
        self.btn_b0.setFocusPolicy(Qt.NoFocus)
        self.btn_b0.setIcon(icon("skip-back", "#f5eee6", 16))
        self.btn_b0.setIconSize(QSize(16, 16))
        self.btn_b0.clicked.connect(lambda: self._jump_to_segment(0))
        n_row.addWidget(self.btn_b0)

        self.btn_bar_prev = QPushButton()
        self.btn_bar_prev.setFocusPolicy(Qt.NoFocus)
        self.btn_bar_prev.setIcon(icon("chevron-left", "#f5eee6", 16))
        self.btn_bar_prev.setIconSize(QSize(16, 16))
        self.btn_bar_prev.clicked.connect(lambda: self._step_measure(-1))
        n_row.addWidget(self.btn_bar_prev)

        self.btn_play = QPushButton()
        self.btn_play.setObjectName("BtnPlay")
        self.btn_play.setFocusPolicy(Qt.NoFocus)
        self.btn_play.clicked.connect(self._on_toggle_play)
        n_row.addWidget(self.btn_play)

        self.btn_bar_next = QPushButton()
        self.btn_bar_next.setFocusPolicy(Qt.NoFocus)
        self.btn_bar_next.setIcon(icon("chevron-right", "#f5eee6", 16))
        self.btn_bar_next.setIconSize(QSize(16, 16))
        self.btn_bar_next.clicked.connect(lambda: self._step_measure(1))
        n_row.addWidget(self.btn_bar_next)

        # v3.0.1: запись входа (AudioIn) в WAV — рядом с Play/Stop
        self.btn_record = QPushButton()
        self.btn_record.setFocusPolicy(Qt.NoFocus)
        self.btn_record.clicked.connect(self._on_record_toggle)
        self._set_record_button_visual(False)
        n_row.addWidget(self.btn_record)
        nl.addLayout(n_row)

        self.pos_lbl = QLabel()
        self.pos_lbl.setProperty("class", "Muted")
        nl.addWidget(self.pos_lbl)

        # v3.0.1: индикатор записи «● MM:SS» (таймер — по мастер-тикеру 60 Гц)
        self.record_lbl = QLabel("")
        self.record_lbl.setStyleSheet("color: #fb7185; font-weight: bold;")
        self.record_lbl.setVisible(False)
        nl.addWidget(self.record_lbl)

        # v3.0.0: badge «±N мс» у транспорта (подписан на transport.mp3_offset_applied)
        self.mp3_badge = QLabel("")
        self.mp3_badge.setObjectName("Mp3OffsetBadge")
        self.mp3_badge.setProperty("state", "neutral")
        self.mp3_badge.setVisible(False)
        nl.addWidget(self.mp3_badge, 0, Qt.AlignLeft)
        dl.addWidget(c_nav)

        # --- Карточка 2: Петля A–B и тренировка ---
        c_loop = QFrame()
        c_loop.setProperty("class", "DockCard")
        ll = QVBoxLayout(c_loop)
        ll.setContentsMargins(8, 6, 8, 6)
        ll.setSpacing(4)
        self.hdr_loop = QLabel()
        self.hdr_loop.setProperty("class", "SectionHdr")
        ll.addWidget(self.hdr_loop)
        l_row = QHBoxLayout()
        l_row.setSpacing(5)

        self.btn_loop_a = QPushButton("[ A")
        self.btn_loop_a.setFocusPolicy(Qt.NoFocus)
        self.btn_loop_a.clicked.connect(self._on_set_loop_a)
        l_row.addWidget(self.btn_loop_a)

        self.btn_loop_b = QPushButton("B ]")
        self.btn_loop_b.setFocusPolicy(Qt.NoFocus)
        self.btn_loop_b.clicked.connect(self._on_set_loop_b)
        l_row.addWidget(self.btn_loop_b)

        self.btn_whole = QPushButton()
        self.btn_whole.setFocusPolicy(Qt.NoFocus)
        self.btn_whole.clicked.connect(self._on_clear_loop)
        l_row.addWidget(self.btn_whole)

        self.btn_clean_pass = QPushButton()
        self.btn_clean_pass.setObjectName("BtnResume")
        self.btn_clean_pass.setFocusPolicy(Qt.NoFocus)
        self.btn_clean_pass.clicked.connect(self._on_clean_pass)
        l_row.addWidget(self.btn_clean_pass)

        self.btn_practice_menu = QPushButton()
        self.btn_practice_menu.setFocusPolicy(Qt.NoFocus)
        self.btn_practice_menu.clicked.connect(self._on_show_practice_menu)
        l_row.addWidget(self.btn_practice_menu)
        ll.addLayout(l_row)

        self.loop_status_lbl = QLabel()
        self.loop_status_lbl.setProperty("class", "Accent")
        ll.addWidget(self.loop_status_lbl)
        dl.addWidget(c_loop)

        # --- Карточка 3: Темп и баланс ---
        c_tempo = QFrame()
        c_tempo.setProperty("class", "DockCard")
        tl = QVBoxLayout(c_tempo)
        tl.setContentsMargins(8, 6, 8, 6)
        tl.setSpacing(4)
        self.hdr_tempo = QLabel()
        self.hdr_tempo.setProperty("class", "SectionHdr")
        tl.addWidget(self.hdr_tempo)

        t_row = QHBoxLayout()
        t_row.setSpacing(5)
        for lbl, delta in (("-5", -5), ("+5", 5)):
            b = QPushButton(lbl)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(lambda _=False, d=delta: self._change_bpm(d))
            # v3.0.0 (Фаза 2): ссылки на кнопки темпа (замедление/ускорение)
            if delta < 0:
                self.btn_bpm_minus = b
            else:
                self.btn_bpm_plus = b
            t_row.addWidget(b)

        self.speed_lbl = QLabel("120 / 120 BPM (100%)")
        self.speed_lbl.setProperty("class", "Accent")
        self.speed_lbl.setAlignment(Qt.AlignCenter)
        self.speed_lbl.setMinimumWidth(165)
        t_row.addWidget(self.speed_lbl)

        self.btn_half = QPushButton("½")
        self.btn_half.setFocusPolicy(Qt.NoFocus)
        self.btn_half.clicked.connect(lambda: self._set_bpm(max(20, self.reference_bpm // 2)))
        t_row.addWidget(self.btn_half)

        self.btn_orig = QPushButton()
        self.btn_orig.setFocusPolicy(Qt.NoFocus)
        self.btn_orig.clicked.connect(lambda: self._set_bpm(self.reference_bpm))
        t_row.addWidget(self.btn_orig)

        self.btn_audio_menu = QPushButton()
        self.btn_audio_menu.setFocusPolicy(Qt.NoFocus)
        self.btn_audio_menu.clicked.connect(self._on_show_audio_menu)
        t_row.addWidget(self.btn_audio_menu)
        tl.addLayout(t_row)

        dl.addWidget(c_tempo, 1)
        main_lay.addWidget(dock)

        # v3.0.1: адаптивный транспорт — ссылки для компактного/узкого режима
        # (только setVisible / отступы / минимумы; виджеты НЕ пересоздаются)
        self._dock_layout = dl
        self._dock_card_layouts = (nl, ll, tl)
        self._dock_row_layouts = (n_row, l_row, t_row)
        self._dock_secondary = (self.btn_b0, self.btn_half, self.btn_orig)
        self._dock_secondary_narrow = (self.btn_clean_pass,)
        self._dock_mode = None
        self._update_bottom_dock_mode()

        # Ссылка для совместимости со старыми вызовами (если где-то ещё используется)
        self.mix_summary_lbl = self.status_info_lbl
        # v3.0.0 (Фаза 2): применить сохранённый «режим новичка» (без перезаписи settings.json)
        try:
            self._apply_beginner_mode(bool(getattr(self, "beginner_mode", False)), save=False)
        except Exception:
            pass

    # --- Иконки и текст кнопок ---

    def _set_play_button_visual(self, playing: bool) -> None:
        if playing:
            self.btn_play.setObjectName("BtnStop")
            self.btn_play.setText(self._safe_tr("btn_stop", "Стоп", "Stop"))
            self.btn_play.setIcon(icon("square", "#ffffff", 16))
        else:
            self.btn_play.setObjectName("BtnPlay")
            self.btn_play.setText(self._safe_tr("btn_play", "Старт", "Play"))
            self.btn_play.setIcon(icon("play", "#041f14", 16))
        self.btn_play.setIconSize(QSize(16, 16))
        self.btn_play.setStyle(self.btn_play.style())

    def _update_guitar_hud_idle(self) -> None:
        if not self.guitar_mode:
            return
        if self.transport and self.transport.is_playing:
            return
        cur_m = 1
        if self.segments:
            cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0) + 1
        if self.lang == "ru":
            self.hud_tempo_lbl.setText(f"{self.target_bpm} BPM · Такт {cur_m}")
        else:
            self.hud_tempo_lbl.setText(f"{self.target_bpm} BPM · Bar {cur_m}")

    def _on_toggle_language(self) -> None:
        self.lang = "en" if self.lang == "ru" else "ru"
        save_lang(self.storage.storage_dir, self.lang)
        self._apply_language()

    def _apply_language(self) -> None:
        L = self.lang

        # Открыть / Демо
        self.btn_open_menu.setText(self._safe_tr("open_tab", "Открыть таб…", "Open tab…"))
        self.btn_open_menu.setIcon(icon("folder-open", "#ffffff", 16))
        self.btn_open_menu.setIconSize(QSize(16, 16))

        self.btn_demos.setText(self._safe_tr("demos", "Демо", "Demos"))
        self.btn_demos.setIcon(icon("music", "#f5eee6", 16))
        self.btn_demos.setIconSize(QSize(16, 16))

        self.lbl_track.setText(self._safe_tr("track_lbl", "Партия:", "Track:"))
        self.lbl_track_b.setText("Партия Б:" if L == "ru" else "Track B:")

        # Меню ⋯
        self.btn_main_menu.setToolTip("Меню настроек и режимов" if L == "ru" else "Settings & modes menu")

        # v3.0.0 (шаг 2): подписи и тултипы переключателя режимов
        self._apply_mode_texts()

        # Навигация
        self.hdr_nav.setText(self._safe_tr("sec_nav", "НАВИГАЦИЯ И СТАРТ", "NAVIGATION & START"))
        self.btn_bar_prev.setText(self._safe_tr("btn_bar_prev", "Такт", "Bar"))
        self.btn_bar_next.setText(self._safe_tr("btn_bar_next", "Такт", "Bar"))
        self._set_play_button_visual(bool(self.transport and self.transport.is_playing))

        # Петля
        self.hdr_loop.setText(self._safe_tr("sec_loop", "ПЕТЛЯ A – B И ТРЕНИРОВКА", "LOOP A–B & PRACTICE"))
        self.btn_whole.setText(self._safe_tr("btn_whole", "Весь трек", "Whole track"))

        streak = getattr(self.transport, "clean_passes_streak", 0) if self.transport else 0
        clean_txt = self._safe_tr("btn_clean", "Чисто", "Clean")
        self.btn_clean_pass.setText(f"{clean_txt} ({streak}/2)")
        self.btn_clean_pass.setIcon(icon("check-circle", "#a7f3d0", 15))
        self.btn_clean_pass.setIconSize(QSize(15, 15))

        practice_txt = tr(L, "practice_menu")
        if not practice_txt or practice_txt == "practice_menu" or "practice_menu" in practice_txt:
            practice_txt = "Тренировка ▾" if L == "ru" else "Practice ▾"
        self.btn_practice_menu.setText(self._clean_btn_text(practice_txt))
        self.btn_practice_menu.setIcon(icon("target", "#f5eee6", 15))
        self.btn_practice_menu.setIconSize(QSize(15, 15))

        # Темп
        self.hdr_tempo.setText(self._safe_tr("sec_tempo", "ТЕМП И БАЛАНС", "TEMPO & BALANCE"))
        self.btn_orig.setText(self._safe_tr("btn_orig", "Ориг.", "Orig."))
        self.btn_orig.setIcon(icon("rotate-ccw", "#f5eee6", 15))
        self.btn_orig.setIconSize(QSize(15, 15))

        audio_txt = tr(L, "audio_menu")
        if not audio_txt or audio_txt == "audio_menu" or "audio_menu" in audio_txt:
            audio_txt = "Звук и метроном ▾" if L == "ru" else "Mix & Metro ▾"
        self.btn_audio_menu.setText(self._clean_btn_text(audio_txt))
        self.btn_audio_menu.setIcon(icon("sliders", "#f5eee6", 15))
        self.btn_audio_menu.setIconSize(QSize(15, 15))

        self.pos_lbl.setText(self._safe_tr("ready_hint", "Готово", "Ready"))
        self._refresh_resume_button()
        self.minimap.set_language(self.lang)
        self.minimap_zoom.set_language(self.lang)
        if getattr(self, "sync_shift_panel", None) is not None:
            self.sync_shift_panel.set_language(self.lang)
        self.fretboard.set_language(self.lang)
        if getattr(self, "chord_diagram", None) is not None:
            self.chord_diagram.set_language(self.lang)
        if getattr(self, "feedback_scale", None) is not None:
            self.feedback_scale.set_language(self.lang)
        self.mixer_panel.mp3_panel.set_language(self.lang)
        self.mixer_panel.pitch_panel.set_language(self.lang)
        # v3.0.0: badge «±N мс» — единицы «мс/ms» по языку
        self._update_offset_badge(int(getattr(self, "mp3_offset_ms", 0) or 0))
        self._sync_minimap_loop_visuals()
        self._update_mix_summary()
        self._update_speed_label()
        self._update_speed_tooltip()
        self._update_guitar_hud_idle()

        self.btn_zoom_out.setToolTip("Уменьшить масштаб" if L == "ru" else "Zoom out")
        self.btn_zoom_in.setToolTip("Увеличить масштаб" if L == "ru" else "Zoom in")
        self.btn_auto_zoom.setToolTip(
            "Авто-масштаб (впереди 3 такта)" if L == "ru" else "Auto zoom (3 bars ahead)"
        )
        # v3.0.0: пресет «1 такт на весь экран» (горизонтальный зум табов)
        self.btn_tab_fit_bar.setText(self._safe_tr("tab_zoom_fit_bar_short", "1 такт", "1 bar"))
        self.btn_tab_fit_bar.setToolTip(
            self._safe_tr(
                "tab_zoom_fit_bar_hint",
                "Растянуть один такт на всю ширину — плотное соло читается",
                "Stretch one bar across the whole width — dense solos stay readable",
            )
        )
        self._sync_tab_zoom_controls()

        if self.guitar_mode:
            if self.current_exercise and self.current_exercise.note:
                self.hud_hint_lbl.setText(f"Note: {self.current_exercise.note}")
            else:
                self.hud_hint_lbl.setText(
                    "Esc — пауза · Space — старт/стоп · M — метка"
                    if L == "ru"
                    else "Esc — pause · Space — play/stop · M — mark"
                )

    def _count_in_suffix(self) -> str:
        """B5.4/B5.5: единая подпись отсчёта (логика — в CountInController)."""
        ctrl = getattr(self, "count_in_ctrl", None) or CountInController(self)
        return ctrl.suffix()

    def _update_mix_summary(self) -> None:
        L = self.lang
        # v3.0.0 (Фаза 2): «режим новичка» — в статус-баре только ключевое
        beginner = bool(getattr(self, "beginner_mode", False))
        mix_keys = ("mix_full", "mix_guide", "mix_minus")
        metro_keys = ("metro_all", "metro_bar1", "metro_off")
        lp_txt = f" · {self._safe_tr('chk_lp', 'Listen→Play', 'Listen→Play')}" if self.listen_play_mode else ""
        details: list[str] = []
        sync_txt = ""
        if self.sync_offset_ms != 0:
            if L == "ru":
                sync_txt = f" · сдвиг {self.sync_offset_ms:+d} мс"
            else:
                sync_txt = f" · sync {self.sync_offset_ms:+d} ms"
            details.append(sync_txt.strip(" ·"))
        # C3.3: сдвиг привязки MP3 — подробность (tooltip), в тексте не дублируется
        if int(getattr(self, "mp3_offset_ms", 0) or 0) != 0:
            mp3_tpl = self._safe_tr(
                "sync_auto_offset_result", "Сдвиг MP3: {0:+d} мс", "MP3 offset: {0:+d} ms"
            )
            try:
                mp3_detail = mp3_tpl.format(int(self.mp3_offset_ms))
            except Exception:
                mp3_detail = ""
            if mp3_detail:
                details.append(mp3_detail)
        mix_fb = ("Партия слышна", "Гид", "Минус")
        met_fb = ("Метро: Все доли", "Метро: 1-я доля", "Метро: Выкл")
        idx_mix = self.track_mix_mode % 3
        idx_met = self.metro_mode_idx % 3
        mix_txt = self._safe_tr(mix_keys[idx_mix], mix_fb[idx_mix], mix_fb[idx_mix])
        met_txt = self._safe_tr(metro_keys[idx_met], met_fb[idx_met], met_fb[idx_met])
        ci_txt = self._count_in_suffix()
        # C3: строй — подробность (tooltip), в тексте не дублируется
        if int(getattr(self, "pitch_semitones", 0) or 0) != 0:
            tpl = self._safe_tr("pitch_status", "Строй: {0:+d}", "Transpose: {0:+d}")
            try:
                pitch_detail = tpl.format(int(self.pitch_semitones))
            except Exception:
                pitch_detail = "{0:+d}".format(int(self.pitch_semitones))
            details.append(pitch_detail)
        focus_txt = ""
        if self.focus_mode:
            focus_txt = f" · {self._safe_tr('focus_hint', 'Фокус: F11/Esc — вернуть карточки', 'Focus: F11/Esc to restore panels')}"
        # C2/C3.1: в статус-баре только счётчик точек (подсказка — в крупном баннере)
        sync_edit_txt = ""
        if getattr(self, "sync_edit_mode", False):
            try:
                n = len(self.minimap.sync_overlay.sync_map.points)
            except Exception:
                n = 0
            cnt_tpl = self._safe_tr(
                "sync_points_count", "Точек синхронизации: {0}", "Sync points: {0}"
            )
            try:
                cnt = cnt_tpl.format(n)
            except Exception:
                cnt = str(n)
            sync_edit_txt = f" · {cnt}"
            details.append(cnt)
        # E2 (v3.0.0): Wait Mode — индикатор «⏸ Ждём ноту...» / подсказка после таймаута
        wait_txt = ""
        _t = getattr(self, "transport", None)
        if getattr(self, "wait_mode", False) and _t is not None and bool(getattr(_t, "waiting", False)):
            if getattr(self, "_wait_prompt", False):
                wait_txt = " · ⏸ " + self._safe_tr(
                    "wait_timeout_hint", "Нажмите Play, чтобы продолжить", "Press Play to continue"
                )
            else:
                left = 0
                _guard = getattr(self, "wait_guard", None)
                if _guard is not None:
                    try:
                        if _guard.is_waiting():
                            left = int(round(_guard.time_left()))
                    except Exception:
                        left = 0
                base = self._safe_tr("wait_waiting_note", "Ждём ноту...", "Waiting for note...")
                unit = "с" if self.lang == "ru" else "s"
                wait_txt = f" · ⏸ {base}" + (f" ({left} {unit})" if left > 0 else "")
        banner_sync = getattr(self, "_sync_sync_banner", None)
        if callable(banner_sync):
            banner_sync()
        # v3.0.0 (Фаза 2): в «режиме новичка» — минимум суффиксов
        if beginner:
            lp_txt = ""
            sync_txt = ""
            sync_edit_txt = ""
            wait_txt = ""
        self.status_info_lbl.setText(
            f"{mix_txt} · {met_txt}{ci_txt}{lp_txt}{sync_txt}{focus_txt}{sync_edit_txt}{wait_txt}"
        )
        # v3.0.0 (Фаза 2): второстепенные подробности (сдвиг MP3, строй, точки) — в tooltip
        tip = self._safe_tr(
            "status_more_hint",
            "Подробности — во всплывающей подсказке",
            "Details are in the tooltip",
        )
        if details:
            tip = " · ".join(details) + " · " + tip
        try:
            self.status_info_lbl.setToolTip(tip)
        except Exception:
            pass

    # --- Главное меню ⋯ ---

    def _on_show_main_menu(self) -> None:
        """Главное меню «⋯» (сборка — в ui/controllers/menu_controller.py).

        Пункты: guitar_mode, focus_mode — иконка icon("maximize") и переключатель
        _set_focus_mode, микшер, язык, поддержка проекта.
        """
        ctrl = getattr(self, "menu_ctrl", None) or MenuController(self)
        ctrl.show_main_menu()

    # --- v3.0.0 (Фаза 2): «режим новичка» ---

    def _beginner_hide_widgets(self) -> list:
        """Виджеты, которые скрывает «режим новичка» (остаются таб, старт, петля, темп, MP3, громкость)."""
        names = (
            "btn_resume",
            "btn_demos",
            "lbl_track",
            "track_combo",
            "lbl_track_b",
            "track_b_combo",
            "zoom_group",
            "btn_main_menu",
            "btn_b0",
            "btn_bar_prev",
            "btn_bar_next",
            "btn_clean_pass",
            "btn_practice_menu",
        )
        widgets = []
        for name in names:
            w = getattr(self, name, None)
            if w is not None:
                widgets.append(w)
        return widgets

    def _on_beginner_mode_toggled(self, checked: bool) -> None:
        """Пункт меню «Вид → Режим новичка»."""
        self._apply_beginner_mode(bool(checked), save=True)

    def _apply_beginner_mode(self, enabled: bool, save: bool = True) -> None:
        """Скрывает/возвращает второстепенные элементы («режим новичка»).

        При включении остаются: «Открыть таб», «Старт», петля A–B, темп (-5/+5/½),
        карточка MP3 (привязать/баланс/слайдер) и громкость дорожек.
        Скрываются: демо, выбор партий, зум, «⋯», шаги по тактам, «Чистый проход»,
        меню упражнений, «Строй» (транспонирование), «Учитель» и «Синхронизация MP3».
        """
        enabled = bool(enabled)
        widgets = self._beginner_hide_widgets()
        mixer = getattr(self, "mixer_panel", None)
        pitch_card = getattr(mixer, "_pitch_card", None) if mixer is not None else None
        if enabled:
            if not self._beginner_saved_vis:
                saved = {}
                for w in widgets:
                    saved[w] = not w.isHidden()
                if pitch_card is not None:
                    saved[pitch_card] = not pitch_card.isHidden()
                if mixer is not None:
                    saved[mixer] = not mixer.isHidden()
                self._beginner_saved_vis = saved
            # редактор точек синхронизации в режиме новичка недоступен
            if getattr(self, "sync_edit_mode", False):
                try:
                    self._set_sync_edit_mode(False)
                except Exception:
                    pass
            for w in widgets:
                w.setVisible(False)
            if pitch_card is not None:
                pitch_card.setVisible(False)
            if mixer is not None:
                mixer.setVisible(True)
        else:
            saved = self._beginner_saved_vis or {}
            for w in widgets:
                w.setVisible(bool(saved.get(w, True)))
            if pitch_card is not None:
                pitch_card.setVisible(bool(saved.get(pitch_card, True)))
            if mixer is not None:
                mixer.setVisible(bool(saved.get(mixer, False)))
            self._beginner_saved_vis = {}
        self.beginner_mode = enabled
        if save:
            try:
                self.storage.save_beginner_mode(enabled)
            except Exception:
                pass
        try:
            self._update_mix_summary()
        except Exception:
            pass

    # --- v3.0.0 (шаг 2): режимы интерфейса («Разбор» / «Синхронизация» / «Тренировка») ---

    def _apply_mode_texts(self) -> None:
        """Подписи и тултипы кнопок-режимов (RU/EN)."""
        btns = getattr(self, "_mode_buttons", None)
        if not btns:
            return
        labels = {
            "analysis": self._safe_tr("mode_analysis", "Разбор", "Analysis"),
            "sync": self._safe_tr("mode_sync", "Синхронизация", "MP3 sync"),
            "training": self._safe_tr("mode_training", "Тренировка", "Training"),
        }
        tips = {
            "analysis": self._safe_tr("mode_analysis_tip", "Разбор (Ctrl+1)", "Analysis (Ctrl+1)"),
            "sync": self._safe_tr("mode_sync_tip", "Синхронизация MP3 (Ctrl+2)", "MP3 sync (Ctrl+2)"),
            "training": self._safe_tr("mode_training_tip", "Тренировка (Ctrl+3)", "Training (Ctrl+3)"),
        }
        for key, btn in btns.items():
            btn.setText(labels.get(key, key))
            btn.setToolTip(tips.get(key, key))

    def current_ui_mode(self) -> str:
        """Текущий режим интерфейса: "analysis" | "sync" | "training"."""
        mode = str(getattr(self, "ui_mode", UI_MODE_DEFAULT) or "").strip().lower()
        return mode if mode in UI_MODES else UI_MODE_DEFAULT

    def set_ui_mode(self, mode: str, save: bool = True, show_tip: bool = True,
                    animate: bool = False) -> None:
        """Переключает режим интерфейса (скрытие/показ по матрице docs/MODES_MATRIX.md).

        Аудио-поток НЕ перезапускается: Transport / play / pause не трогаются.
        save=False — применить без записи в settings.json (старт приложения).
        animate=True — плавный fade-переход (UI_MODE_FADE_MS = 180 мс): передаётся
        только из обработчиков клика/клавиш; старт приложения идёт без анимации.
        """
        value = str(mode or "").strip().lower()
        if value not in UI_MODES:
            value = UI_MODE_DEFAULT
        changed = value != getattr(self, "ui_mode", None)
        if animate and changed:
            try:
                if self._start_ui_mode_fade(value, save=save, show_tip=show_tip):
                    return
            except Exception:
                pass  # анимация — не причина ломать переключение режима
        self.ui_mode = value
        self._apply_ui_mode(value)
        # C2: фокус ортогонален режимам — в фокусе карточки/мини-карта остаются скрыты
        if getattr(self, "focus_mode", False):
            ctrl = getattr(self, "focus_ctrl", None) or FocusController(self)
            try:
                ctrl.reapply()
            except Exception:
                pass
        btn = (getattr(self, "_mode_buttons", None) or {}).get(value)
        if btn is not None and not btn.isChecked():
            btn.blockSignals(True)
            try:
                btn.setChecked(True)
            finally:
                btn.blockSignals(False)
        if save:
            current = ""
            try:
                current = str(self.storage.load_ui_mode())
            except Exception:
                current = ""
            if changed or current != value:
                try:
                    self.storage.save_ui_mode(value)
                except Exception:
                    pass
        if show_tip:
            self._maybe_show_mode_tip(value)

    def _start_ui_mode_fade(self, value: str, save: bool = True, show_tip: bool = True) -> bool:
        """v3.0.1: запускает fade-переход в режим value (UI_MODE_FADE_MS) → True, если запущен.

        Оверлей UiModeFadeOverlay (заливка цвета фона #12100e, без QGraphicsEffect и без
        grab()) живёт один переход: 0 → 255 (старый режим гаснет), в пике — set_ui_mode
        без анимации под оверлеем, 255 → 0 (новый режим проявляется). Один QPropertyAnimation
        на переход, новых QTimer нет; повторное переключение снимает предыдущий оверлей.
        Аудио не трогается: Transport / play / pause и _audio_callback не затрагиваются.
        """
        if not isinstance(self, QWidget) or not self.isVisible():
            return False
        self._stop_ui_mode_fade()
        overlay = UiModeFadeOverlay(self)
        overlay.setGeometry(self.rect())
        overlay.show()
        overlay.raise_()
        state = {"switched": False, "value": value, "save": save, "show_tip": show_tip}
        duration = int(self.UI_MODE_FADE_MS)
        peak_ms = int(duration * 0.44)  # момент, когда оверлей полностью закрыл окно
        anim = QPropertyAnimation(overlay, b"fadeAlpha", self)
        anim.setDuration(duration)
        anim.setKeyValues([
            (0.0, 0),
            (0.44, 255),
            (0.56, 255),
            (1.0, 0),
        ])

        def _on_value(v) -> None:
            try:
                overlay.setGeometry(self.rect())
                t = int(anim.currentTime())
            except Exception:
                return
            if not state["switched"] and t >= peak_ms:
                state["switched"] = True
                self.set_ui_mode(value, save=save, show_tip=show_tip)

        anim.valueChanged.connect(_on_value)
        anim.finished.connect(self._finish_ui_mode_fade)
        self._ui_fade_overlay = overlay
        self._ui_fade_animation = anim
        self._ui_fade_state = state
        anim.start()
        return True

    def _finish_ui_mode_fade(self) -> None:
        """Конец fade: если переключение ещё не применилось — применить его и снять оверлей."""
        state = getattr(self, "_ui_fade_state", None)
        if state is not None and not state.get("switched"):
            state["switched"] = True
            try:
                self.set_ui_mode(
                    state.get("value", UI_MODE_DEFAULT),
                    save=state.get("save", True),
                    show_tip=state.get("show_tip", True),
                )
            except Exception:
                pass
        self._stop_ui_mode_fade()

    def _stop_ui_mode_fade(self) -> None:
        """Снимает оверлей и останавливает анимацию, НЕ применяя переключение режима."""
        state = getattr(self, "_ui_fade_state", None)
        if state is not None:
            state["switched"] = True
        anim = getattr(self, "_ui_fade_animation", None)
        overlay = getattr(self, "_ui_fade_overlay", None)
        self._ui_fade_state = None
        self._ui_fade_animation = None
        self._ui_fade_overlay = None
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except Exception:
                pass
        if overlay is not None:
            try:
                overlay.hide()
                overlay.deleteLater()
            except Exception:
                pass

    def _apply_ui_mode(self, mode: str) -> None:
        """Скрытие/показ элементов по матрице (только setVisible, без пересоздания).

        НЕ трогает: minimap (волна+секции видны всегда), bottom_dock (транспорт),
        pitch_card (в матрице ✓ во всех трёх режимах), warn_banner, capo badge,
        режим фокуса (F11), VU-метр (его ещё нет на главном экране).
        """
        value = str(mode or "").strip().lower()
        if value not in UI_MODES:
            value = UI_MODE_DEFAULT
        is_sync = value == "sync"
        is_training = value == "training"

        # Синхронизация MP3: панель зума, баннер и карточка MP3 — только в "sync".
        for name in ("minimap_zoom", "sync_banner"):
            w = getattr(self, name, None)
            if w is not None:
                w.setVisible(is_sync)
        scroll = getattr(self, "minimap_scroll", None)
        if scroll is not None and not is_sync:
            scroll.setVisible(False)
        mixer = getattr(self, "mixer_panel", None)
        mp3_card = getattr(mixer, "_mp3_card", None) if mixer is not None else None
        if mp3_card is not None:
            mp3_card.setVisible(is_sync)

        # Тренировка: шкала «Раньше / Точно / Позже» + оверлей на табах + кольца на грифе.
        try:
            self._set_feedback_overlays(is_training)
        except Exception:
            pass

        # D3: карточка аккордов — только в «Разборе».
        chord = getattr(self, "chord_diagram", None)
        if chord is not None:
            chord.setVisible(value == "analysis")

    def _maybe_show_mode_tip(self, mode: str) -> None:
        """Тултип при ПЕРВОМ входе в режим (MODE_TIP_MS = 5 с, один раз на режим).

        Список уже показанных режимов — self._ui_mode_tips_seen (settings.json,
        ключ ui_mode_tips_seen). Повторный вход — без тултипа. Если показать не
        удалось (нет якоря), режим НЕ помечается — покажем при следующем входе.
        """
        seen = list(getattr(self, "_ui_mode_tips_seen", None) or [])
        if mode in seen:
            return
        tips = {
            "analysis": self._safe_tr(
                "mode_tip_analysis",
                "Разбор: чистый экран — гриф, табы, транспорт. Без синхронизации и анализа игры.",
                "Analysis: a clean screen — fretboard, tabs, transport. No sync, no playing analysis.",
            ),
            "sync": self._safe_tr(
                "mode_tip_sync",
                "Синхронизация MP3: привязка минусовки к табу, пики, точки синхронизации, сдвиг.",
                "MP3 sync: bind the backing track to the tab, peaks, sync points, offset.",
            ),
            "training": self._safe_tr(
                "mode_tip_training",
                "Тренировка: программа слушает игру — VU, шкала «Раньше / Точно / Позже», Wait Mode.",
                "Training: the app listens to your playing — VU, Early / On time / Late scale, Wait Mode.",
            ),
        }
        text = tips.get(mode, "")
        if not text or not self._show_mode_tip(mode, text):
            return
        if mode not in seen:
            seen.append(mode)
        self._ui_mode_tips_seen = seen
        try:
            self.storage.save_ui_mode_tips_seen(seen)
        except Exception:
            pass

    def _show_mode_tip(self, mode: str, text: str) -> bool:
        """Показывает QToolTip рядом с кнопкой режима в шапке; если кнопки нет/она
        скрыта (режим фокуса, «режим новичка») — в правом верхнем углу окна."""
        anchor = None
        rect = QRect()
        btn = (getattr(self, "_mode_buttons", None) or {}).get(mode)
        if btn is not None and btn.isVisible():
            anchor = btn.mapToGlobal(btn.rect().bottomLeft())
            rect = btn.rect()
        else:
            try:
                anchor = self.mapToGlobal(self.rect().topRight()) + QPoint(-16, 16)
            except Exception:
                anchor = None
        if anchor is None:
            return False
        try:
            QToolTip.showText(anchor, text, self, rect, self.MODE_TIP_MS)
            return True
        except Exception:
            return False

    # --- v3.0.1: экспорт в WAV (петля A-B или вся песня) ---

    def _export_loop_available(self) -> bool:
        tr = getattr(self, "transport", None)
        try:
            return bool(tr is not None and tr.export_loop_available())
        except Exception:
            return False

    def _export_info_text(self, mode: str) -> str:
        """Строка инфо для диалога экспорта: скорость · транспонирование · длительность."""
        tr = getattr(self, "transport", None)
        if tr is None or self.song_handle is None:
            return ""
        try:
            song = self.song_handle.get_song()
            total = int(song.total_samples())
            sr = int(getattr(self.audio_out, "sample_rate", 48000) or 48000)
            if mode == "loop" and tr.export_loop_available() and tr.loop is not None:
                span = max(0, int(tr.loop.end_sample) - int(tr.loop.start_sample))
                spd = float(getattr(tr.loop, "speed_factor", tr.current_speed_factor) or 1.0)
            else:
                span = total
                spd = float(tr.current_speed_factor)
            pitch = int(tr.pitch_semitones)
            ratio = 2.0 ** (pitch / 12.0) if pitch else 1.0
            dur = (span / max(1e-6, spd * ratio)) / float(sr)
            tpl = self._safe_tr(
                "export_info_line",
                "Скорость: {speed}x · Транспонирование: {pitch} · Длительность: {duration} с",
                "Speed: {speed}x · Transpose: {pitch} · Duration: {duration} s",
            )
            return tpl.format(speed=f"{spd:.2f}", pitch=f"{pitch:+d}", duration=f"{dur:.1f}")
        except Exception:
            return ""

    def _export_default_name(self, loop_ok: bool) -> str:
        base = ""
        try:
            if self.current_tab_path:
                base = os.path.splitext(os.path.basename(self.current_tab_path))[0]
        except Exception:
            base = ""
        if not base:
            base = "gps_export"
        return f"{base}{'_loop' if loop_ok else '_song'}.wav"

    def _on_export_audio(self) -> None:
        """v3.0.1: «Экспортировать в WAV…» — петля A-B или вся песня (PCM16, 48 кГц)."""
        tr = getattr(self, "transport", None)
        title = self._safe_tr("export_dialog_title", "Экспорт в WAV", "Export to WAV")
        if tr is None or self.song_handle is None:
            QMessageBox.warning(
                self, title,
                self._safe_tr(
                    "export_error_no_buffer", "Нет данных для экспорта", "Nothing to export"
                ),
            )
            return
        loop_ok = self._export_loop_available()
        dlg = ExportAudioDialog(
            loop_available=loop_ok,
            info_provider=self._export_info_text,
            suggested_name=self._export_default_name(loop_ok),
            lang=self.lang,
            parent=self,
        )
        if dlg.exec() != QDialog.Accepted:
            return
        path = dlg.selected_path()
        if not path:
            return
        self._start_export_audio(dlg.selected_mode(), path)

    def _export_audio_now(self, mode: str, path: str, is_cancelled=None, on_progress=None):
        """Синхронный шаг экспорта: буфер из Transport → WAV. → (ok, meta, error)."""
        tr = getattr(self, "transport", None)
        if tr is None:
            return False, {}, "no_song"
        buf, meta = tr.get_export_buffer(mode)
        meta = dict(meta or {})
        if buf is None:
            return False, meta, str(meta.get("error") or "no_buffer")
        try:
            ok = bool(
                export_to_wav(
                    path, buf, 48000, "PCM_16",
                    is_cancelled=is_cancelled, on_progress=on_progress,
                )
            )
        except Exception:
            return False, meta, "write"
        return ok, meta, ("" if ok else "cancelled")

    def _start_export_audio(self, mode: str, path: str) -> None:
        """Фоновый экспорт (отдельный поток) + QProgressDialog с отменой."""
        state = {"ok": None, "error": "", "meta": {}, "progress": 0.0, "cancel": False}
        title = self._safe_tr("export_dialog_title", "Экспорт в WAV", "Export to WAV")
        prog = QProgressDialog(
            self._safe_tr("export_progress", "Экспорт…", "Exporting…"),
            self._safe_tr("export_cancel", "Отмена", "Cancel"),
            0, 100, self,
        )
        prog.setWindowTitle(title)
        prog.setWindowModality(Qt.WindowModal)
        prog.setMinimumDuration(0)
        prog.setAutoClose(False)
        prog.setAutoReset(False)
        prog.setValue(0)
        prog.canceled.connect(lambda: state.__setitem__("cancel", True))

        def _work() -> None:
            try:
                ok, meta, err = self._export_audio_now(
                    mode, path,
                    is_cancelled=lambda: state["cancel"],
                    on_progress=lambda f: state.__setitem__("progress", float(f)),
                )
            except Exception:
                ok, meta, err = False, {}, "write"
            state["ok"] = bool(ok)
            state["meta"] = meta
            state["error"] = err

        threading.Thread(target=_work, daemon=True, name="ExportWav").start()

        timer = QTimer(self)
        timer.setInterval(60)

        def _poll() -> None:
            if state["ok"] is None:
                try:
                    prog.setValue(int(max(0, min(99, state["progress"] * 100))))
                except Exception:
                    pass
                return
            timer.stop()
            try:
                timer.deleteLater()
            except Exception:
                pass
            try:
                prog.reset()
                prog.close()
            except Exception:
                pass
            self._finish_export_audio(path, state)

        timer.timeout.connect(_poll)
        timer.start()

    def _finish_export_audio(self, path: str, state: dict) -> None:
        """Итог экспорта: сообщение о сохранении / отмене / ошибке."""
        title = self._safe_tr("export_dialog_title", "Экспорт в WAV", "Export to WAV")
        if state.get("ok"):
            meta = state.get("meta") or {}
            dur = float(meta.get("duration_sec", 0.0) or 0.0)
            tpl = self._safe_tr(
                "export_done", "Файл сохранён: {path} ({duration} с)",
                "Saved: {path} ({duration} s)",
            )
            QMessageBox.information(self, title, tpl.format(path=path, duration=f"{dur:.1f}"))
            return
        err = str(state.get("error") or "")
        if err == "cancelled":
            QMessageBox.information(
                self, title,
                self._safe_tr("export_error_cancelled", "Экспорт отменён", "Export cancelled"),
            )
        elif err in (
            "no_song", "no_loop", "no_buffers", "no_buffer", "build_in_progress", "build_failed",
        ):
            QMessageBox.warning(
                self, title,
                self._safe_tr(
                    "export_error_no_buffer",
                    "Нет данных для экспорта: буфер ещё не готов или петля не задана",
                    "Nothing to export: the buffer is not ready or no loop is set",
                ),
            )
        else:
            QMessageBox.warning(
                self, title,
                self._safe_tr(
                    "export_error_write", "Не удалось записать файл", "Could not write the file"
                ),
            )

    # --- Меню ---

    def _on_show_open_menu(self) -> None:
        L = self.lang
        menu = QMenu(self)
        a_tab = menu.addAction(icon("folder-open", "#f5eee6", 16), self._safe_tr("open_tab", "Открыть таб…", "Open tab…"))
        a_tab.triggered.connect(self._on_open_tab)
        a_gsp = menu.addAction(icon("download", "#f5eee6", 16), "Открыть .gsp…" if L == "ru" else "Open .gsp…")
        a_gsp.triggered.connect(self._on_import_gsp)
        items = self.ex_store.list_exercises()
        if items:
            menu.addSeparator()
            ex_fb = "Упражнения" if L == "ru" else "Exercises"
            sub = menu.addMenu(icon("music", "#f5eee6", 16), f"{self._safe_tr('ex_list', ex_fb, ex_fb)} ({len(items)})")
            for ex in items:
                act = sub.addAction(f"{ex.title} · {ex.local_bpm}/{ex.song_bpm} BPM")
                act.triggered.connect(lambda _=False, target=ex: self._load_exercise_entity(target))
            if self.current_exercise is not None:
                sub.addSeparator()
                del_act = sub.addAction(
                    icon("trash", "#fca5a5", 16),
                    f"Удалить «{self.current_exercise.title}»"
                    if L == "ru"
                    else f"Delete «{self.current_exercise.title}»",
                )
                del_act.triggered.connect(self._on_delete_current_exercise)
        menu.exec(self.btn_open_menu.mapToGlobal(self.btn_open_menu.rect().bottomLeft()))

    def _on_show_practice_menu(self) -> None:
        L = self.lang
        menu = QMenu(self)
        a_retry = menu.addAction(icon("rotate-ccw", "#f5eee6", 16), self._safe_tr("btn_retry", "Заново", "Retry"))
        a_retry.triggered.connect(self._on_retry_pass)
        a_mark = menu.addAction(icon("flag", "#fbbf24", 16), self._safe_tr("btn_mark", "Сложное место", "Mark hard spot"))
        a_mark.triggered.connect(self._on_mark_hard_spot)
        menu.addSeparator()
        a_save = menu.addAction(icon("download", "#f5eee6", 16), self._safe_tr("btn_save", "Сохранить", "Save"))
        a_save.triggered.connect(self._on_save_exercise)
        if self.current_exercise is not None:
            a_new = menu.addAction(
                icon("plus", "#f5eee6", 16),
                "Сохранить как новое…" if L == "ru" else "Save as new…",
            )
            a_new.triggered.connect(self._on_save_as_new_exercise)
        a_exp = menu.addAction(
            icon("upload", "#f5eee6", 16),
            "Экспорт .gsp" if L == "ru" else "Export .gsp",
        )
        a_exp.triggered.connect(self._on_export_gsp)
        menu.exec(self.btn_practice_menu.mapToGlobal(self.btn_practice_menu.rect().bottomLeft()))

    def _on_show_audio_menu(self) -> None:
        """Меню «Звук и метроном ▾»: верхний уровень — Звук / Учитель / Синхронизация MP3 / Вид.

        В «режиме новичка» остаются только «Звук и метроном» и «Вид» (фокус +
        выход из режима новичка). Подменю «Синхронизация MP3» (sync_menu_toggle,
        sync_menu_reset, слоты _on_toggle_sync_edit_mode / _on_reset_sync_points,
        setCheckable(True)) собирает MenuController.build_mp3_sync_submenu.
        """
        L = self.lang
        beginner = bool(getattr(self, "beginner_mode", False))
        menu = QMenu(self)
        menu_ctrl = getattr(self, "menu_ctrl", None) or MenuController(self)

        # --- Верхний уровень 1: «Звук и метроном» (базовые звуковые пункты) ---
        sound = menu.addMenu(
            icon("sliders", "#f5eee6", 16),
            self._safe_tr("menu_sound_metro", "Звук и метроном", "Sound & metronome"),
        )
        mix_keys = ("mix_full", "mix_guide", "mix_minus")
        mix_fb = ("Партия слышна", "Гид", "Минус")
        idx_mix = self.track_mix_mode % 3
        a_mix = sound.addAction(
            icon("volume", "#f5eee6", 16),
            self._safe_tr(mix_keys[idx_mix], mix_fb[idx_mix], mix_fb[idx_mix]),
        )
        a_mix.triggered.connect(self._on_cycle_mix_mode)

        a_lp = sound.addAction(self._safe_tr("chk_lp", "Режим «Послушать → Сыграть»", "Listen → Play mode"))
        a_lp.setCheckable(True)
        a_lp.setChecked(self.listen_play_mode)
        a_lp.toggled.connect(self._on_listen_play_toggled)

        mixer_fb = "Микшер" if L == "ru" else "Mixer"
        a_mixer = sound.addAction(icon("sliders", "#f5eee6", 16), self._safe_tr("btn_mixer", mixer_fb, mixer_fb))
        a_mixer.setCheckable(True)
        a_mixer.setChecked(self.mixer_panel.isVisible())
        a_mixer.toggled.connect(self.mixer_panel.setVisible)

        # Правка A: единый диалог «Аудио» (устройства, SF2-банк, калибровка входа)
        a_audio = sound.addAction(
            icon("settings", "#f5eee6", 16),
            self._safe_tr("audio_settings_menu", "Аудио…", "Audio…"),
        )
        a_audio.triggered.connect(self._on_open_settings)

        sound.addSeparator()
        metro_keys = ("metro_all", "metro_bar1", "metro_off")
        met_fb = ("Метр: Все доли", "Метр: 1-я доля", "Метр: Выкл")
        idx_met = self.metro_mode_idx % 3
        a_metro = sound.addAction(
            icon("timer", "#f5eee6", 16),
            self._safe_tr(metro_keys[idx_met], met_fb[idx_met], met_fb[idx_met]),
        )
        a_metro.triggered.connect(self._on_cycle_metro_mode)

        # B5.4: «Отсчёт и разгон» (сборка — в ui/controllers/count_in_controller.py)
        (getattr(self, "count_in_ctrl", None) or CountInController(self)).build_submenu(sound)

        wa = QWidgetAction(sound)
        w_box = QWidget()
        wl = QHBoxLayout(w_box)
        wl.setContentsMargins(14, 4, 14, 4)
        vol_icon = QLabel()
        vol_icon.setPixmap(icon("volume", "#f5eee6", 15).pixmap(15, 15))
        wl.addWidget(vol_icon)
        wl.addWidget(QLabel("Metro:" if L == "en" else "Метр:"))
        sld = QSlider(Qt.Horizontal)
        sld.setRange(0, 130)
        sld.setValue(self.metro_vol_val)
        sld.setFixedWidth(110)
        sld.valueChanged.connect(self._on_metro_vol_changed)
        wl.addWidget(sld)
        wa.setDefaultWidget(w_box)
        sound.addAction(wa)

        hint_act = sound.addAction(
            icon("lightbulb", "#fbbf24", 15),
            "Петля ≤20 сек → тон сохраняется"
            if L == "ru"
            else "Loop ≤20s → pitch preserved",
        )
        hint_act.setEnabled(False)

        sound.addSeparator()

        wa_sync = QWidgetAction(sound)
        s_box = QWidget()
        sl = QHBoxLayout(s_box)
        sl.setContentsMargins(14, 4, 14, 4)
        sl.setSpacing(6)

        timer_icon = QLabel()
        timer_icon.setPixmap(icon("timer", "#f5eee6", 15).pixmap(15, 15))
        sl.addWidget(timer_icon)

        lbl_sync = QLabel()
        lbl_sync.setToolTip(
            "Если курсор отстаёт от звука — увеличивайте.\nЕсли опережает — уменьшайте.\n"
            "Shift+[ — минус 10 мс, Shift+] — плюс 10 мс"
            if L == "ru"
            else "If the cursor lags behind sound, increase.\nIf it leads, decrease.\n"
                 "Shift+[ — minus 10 ms, Shift+] — plus 10 ms"
        )
        sl.addWidget(lbl_sync)

        def _refresh_sync_label() -> None:
            if L == "ru":
                lbl_sync.setText(f"Курсор: {self.sync_offset_ms:+d} мс")
            else:
                lbl_sync.setText(f"Cursor: {self.sync_offset_ms:+d} ms")

        _refresh_sync_label()

        for delta, text in ((-50, "-50"), (-10, "-10"), (0, "0"), (10, "+10"), (50, "+50")):
            b = QPushButton(text)
            b.setFocusPolicy(Qt.NoFocus)
            if delta == 0:
                b.clicked.connect(lambda _=False: (self._set_sync_offset(0), _refresh_sync_label()))
            else:
                b.clicked.connect(lambda _=False, d=delta: (self._change_sync_offset(d), _refresh_sync_label()))
            sl.addWidget(b)

        wa_sync.setDefaultWidget(s_box)
        sound.addAction(wa_sync)

        # --- Верхний уровень 2/3: «Учитель» и «Синхронизация MP3» (скрыты в режиме новичка) ---
        if not beginner:
            menu.addSeparator()
            # E2: «Учитель» (Feedback Mode, Wait Mode, режим анализа, допуск, таймаут)
            menu_ctrl.build_teacher_submenu(menu)
            # C1–C3.4: «Синхронизация MP3» (привязать/отвязать, сдвиг ±10 мс, точки, сброс, авто-подгон)
            menu_ctrl.build_mp3_sync_submenu(menu)

        # --- Верхний уровень 4: «Вид» (фокус, зум мини-карты, скроллбар, режим новичка) ---
        menu.addSeparator()
        menu_ctrl.build_view_submenu(menu, simple=beginner)

        # v3.0.1: экспорт в WAV (петля A-B или вся песня в текущем темпе/строе)
        menu.addSeparator()
        a_export = menu.addAction(
            icon("download", "#f5eee6", 16),
            self._safe_tr("export_menu", "Экспортировать в WAV…", "Export to WAV…"),
        )
        a_export.triggered.connect(self._on_export_audio)

        menu.exec(self.btn_audio_menu.mapToGlobal(self.btn_audio_menu.rect().bottomLeft()))

    # --- B5.4: отсчёт (Count-in) и умный разгон петли ---

    def _save_count_in_settings(self) -> None:
        ctrl = getattr(self, "count_in_ctrl", None) or CountInController(self)
        ctrl.save_settings()

    def _on_count_in_bars_selected(self, bars: int) -> None:
        ctrl = getattr(self, "count_in_ctrl", None) or CountInController(self)
        ctrl.on_bars_selected(bars)

    def _on_count_in_mode_selected(self, mode: str) -> None:
        ctrl = getattr(self, "count_in_ctrl", None) or CountInController(self)
        ctrl.on_mode_selected(mode)

    def _on_count_in_loop_selected(self, loop_mode: str) -> None:
        ctrl = getattr(self, "count_in_ctrl", None) or CountInController(self)
        ctrl.on_loop_selected(loop_mode)

    def _on_preroll_toggled(self, checked: bool) -> None:
        """Legacy-обёртка: вкл/выкл отсчёта переключателем (0 тактов / «Без отсчёта»)."""
        ctrl = getattr(self, "count_in_ctrl", None) or CountInController(self)
        ctrl.on_preroll_toggled(checked)

    def _on_toggle_guitar_mode(self, active: bool) -> None:
        self.guitar_mode = bool(active)
        self.minimap.setVisible(not active)
        if active:
            # C3.1: вместе с мини-картой скрываем панель зума и скроллбар
            if getattr(self, "minimap_zoom", None) is not None:
                self.minimap_zoom.setVisible(False)
            if getattr(self, "minimap_scroll", None) is not None:
                self.minimap_scroll.setVisible(False)
            # v3.0.0 (Фаза 3): панель сдвига MP3 живёт под мини-картой — тоже скрываем
            if getattr(self, "sync_shift_panel", None) is not None:
                self.sync_shift_panel.setVisible(False)
        else:
            self._sync_minimap_zoom_controls()
            panel_state = getattr(self, "_sync_shift_panel_state", None)
            if callable(panel_state):
                panel_state()
        self.guitar_hud.setVisible(active)
        if active:
            self.mixer_panel.setVisible(False)
            self.scrolltrack.set_auto_zoom_seconds(7.0)
            self.scrolltrack_b.setVisible(False)
            self.scrolltrack.setMinimumHeight(340)
            if self.current_exercise and self.current_exercise.note:
                self.hud_hint_lbl.setText(f"Note: {self.current_exercise.note}")
            else:
                self.hud_hint_lbl.setText(
                    "Esc — пауза · Space — старт/стоп · M — метка"
                    if self.lang == "ru"
                    else "Esc — pause · Space — play/stop · M — mark"
                )
            self._update_guitar_hud_idle()
        else:
            self.scrolltrack.set_auto_zoom_seconds(5.0)
            self.scrolltrack_b.setVisible(self.active_track_b_idx is not None)
            if self.active_track_b_idx is not None:
                self.scrolltrack.setMinimumHeight(210)
                self.scrolltrack_b.setMinimumHeight(210)
            else:
                self.scrolltrack.setMinimumHeight(340)
        self._render_at_segment(self.current_seg_idx, preview_sound=False)

    # --- Синхронизация курсора ---

    def _set_sync_offset(self, ms: int) -> None:
        self.sync_offset_ms = max(-300, min(300, int(ms)))
        if self.transport is not None:
            self.transport.set_sync_offset_ms(self.sync_offset_ms)
        self.storage.save_sync_offset_ms(self.sync_offset_ms)
        if self.lang == "ru":
            self.pos_lbl.setText(f"Синхронизация курсора: {self.sync_offset_ms:+d} мс")
        else:
            self.pos_lbl.setText(f"Cursor sync: {self.sync_offset_ms:+d} ms")
        self._update_mix_summary()

    def _change_sync_offset(self, delta: int) -> None:
        self._set_sync_offset(self.sync_offset_ms + int(delta))

    # --- C1: привязка MP3/WAV и баланс громкости ---

    def _wire_transport_mp3(self) -> None:
        """Подключает сигналы MP3 нового Transport и синхронизирует панель/баланс."""
        panel = self.mixer_panel.mp3_panel
        panel.set_no_mp3()
        t = self.transport
        if t is None:
            return
        # E1 (v3.0.0): задержка входа AudioIn живёт отдельно (OffsetConfig.input_offset_ms)
        try:
            t.set_input_offset_ms(int(self.storage.load_input_settings().get("input_offset_ms", 0) or 0))
        except Exception:
            pass
        # E2 (v3.0.0): Wait Mode — переносим режим на новый Transport
        try:
            t.set_wait_mode(bool(getattr(self, "wait_mode", False)))
        except Exception:
            pass
        try:
            t.mp3_ready.connect(self._on_mp3_ready_ui)
            t.mp3_progress.connect(self._on_mp3_progress_ui)
            t.mp3_error.connect(self._on_mp3_error_ui)
            t.peaks_ready.connect(self._on_peaks_ready_ui)
            t.bank_error.connect(self._on_bank_error_ui)
            # P2 (v3.0.0): SF2-банк без пресетов — трек(и) молчат
            t.warnings_ready.connect(self._on_render_warnings_ui)
            # v3.0.0: единственный обратный сигнал сдвига MP3 — badge/панель/мини-карта
            t.mp3_offset_applied.connect(self._on_mp3_offset_applied)
        except Exception:
            pass
        # Текущий баланс слайдера + mute-зоны переносим на новый микшер
        try:
            synth_gain, mp3_gain = panel.balance()
            t.mp3_mixer.set_synth_gain(synth_gain)
            t.mp3_mixer.set_mp3_gain(mp3_gain)
            mp3_muted, synth_muted = panel.mute_state()
            t.mp3_mixer.set_mp3_muted(bool(mp3_muted))
            t.mp3_mixer.set_synth_muted(bool(synth_muted))
        except Exception:
            pass
        # C1: предупреждение хранилища привязок (read_only / версия новее целевой)
        if getattr(t, "mp3_store_read_only", False):
            self.warn_lbl.setText(
                self._safe_tr(
                    "mp3_store_ro_warn",
                    "Файл привязок MP3 создан более новой версией приложения — привязки не сохраняются.",
                    "The MP3 bindings file was created by a newer app version — bindings will not be saved.",
                )
            )
            self.warn_banner.setVisible(True)
        elif getattr(t, "mp3_store_warning", ""):
            self.warn_lbl.setText(str(t.mp3_store_warning))
            self.warn_banner.setVisible(True)
        # C2: редактор опорных точек — стартовая карта и длительности
        self._sync_sync_overlay_from_transport()

    def _on_mp3_load_requested(self, path: str) -> None:
        if self.transport is None or not path:
            return
        self.mixer_panel.mp3_panel.set_loading(0.0)
        try:
            ok = bool(self.transport.attach_mp3(path, self.mp3_offset_ms))
        except Exception:
            ok = False
        if not ok:
            self.mixer_panel.mp3_panel.set_error("")

    def _on_mp3_remove_requested(self) -> None:
        self._on_mp3_detach()

    def _on_mp3_attach_dialog(self) -> None:
        if self.transport is None:
            return
        start_dir = os.path.dirname(self.current_tab_path) if self.current_tab_path else ""
        path, _ = QFileDialog.getOpenFileName(
            self,
            self._safe_tr("mp3_menu_attach", "Привязать MP3…", "Attach MP3…"),
            start_dir,
            MP3_FILTER,
        )
        if path:
            self._on_mp3_load_requested(path)

    def _on_mp3_detach(self) -> None:
        if self.transport is not None:
            try:
                self.transport.detach_mp3()
            except Exception:
                pass
        self.mixer_panel.mp3_panel.set_no_mp3()
        # C3.4: без MP3 кнопки синхронизации недоступны
        self.mixer_panel.mp3_panel.set_sync_available(False)
        self._last_sync_point_index = -1
        # v3.0.0: сдвиг MP3 сбрасывается вместе с привязкой (Transport + badge/кэш)
        self._on_mp3_offset_applied(0)
        # C2: без MP3 редактор точек синхронизации неактуален
        self._set_sync_edit_mode(False)
        self.minimap.set_sync_map(SyncMap())
        self.minimap.set_durations(self._tab_total_samples(), 0)
        self.minimap.set_peak_envelopes(None, None, 0)
        self._update_mix_summary()

    def _on_mp3_balance_changed(self, synth_gain: float, mp3_gain: float) -> None:
        if self.transport is None:
            return
        try:
            self.transport.mp3_mixer.set_synth_gain(synth_gain)
            self.transport.mp3_mixer.set_mp3_gain(mp3_gain)
        except Exception:
            pass

    def _on_mp3_mute_changed(self, mp3_muted: bool, synth_muted: bool) -> None:
        """v3.0.0 (Фаза 1): мёртвые зоны слайдера «Синт ↔ Ориг» — mute MP3/синтезатора."""
        if self.transport is None:
            return
        try:
            self.transport.mp3_mixer.set_mp3_muted(bool(mp3_muted))
            self.transport.mp3_mixer.set_synth_muted(bool(synth_muted))
        except Exception:
            pass

    def _on_mp3_balance_value_changed(self, value: int) -> None:
        """v3.0.0 (Фаза 1): сохраняем положение слайдера баланса (ключ mp3_balance)."""
        try:
            self.storage.save_mp3_balance(int(value))
        except Exception:
            pass

    def _on_mp3_progress_ui(self, fraction: float) -> None:
        self.mixer_panel.mp3_panel.set_loading(fraction)

    def _on_mp3_ready_ui(self, duration_sec: float) -> None:
        self.mixer_panel.mp3_panel.set_ready(duration_sec)
        # C3.4: MP3 готов — кнопки синхронизации доступны
        self.mixer_panel.mp3_panel.set_sync_available(True)
        if self.transport is not None:
            try:
                self.mp3_offset_ms = int(self.transport.mp3_offset_ms)
            except Exception:
                pass
            self._sync_sync_overlay_from_transport()
            # v3.0.0: badge «±N мс» и кэш сдвига мини-карты — из Transport
            self._on_mp3_offset_applied(int(getattr(self.transport, "mp3_offset_ms", 0) or 0))
        # v3.0.0 (Фаза 3): панель сдвига — актуальные счётчик и совпадение пиков
        state = getattr(self, "_sync_shift_panel_state", None)
        if callable(state):
            try:
                state()
            except Exception:
                pass

    def _on_mp3_error_ui(self, payload: str) -> None:
        self.mixer_panel.mp3_panel.set_error(payload)
        self.mixer_panel.mp3_panel.set_sync_available(False)

    def _on_bank_error_ui(self, payload: str) -> None:
        """C3.5: банк .sf2 не загрузился — играет встроенный синтезатор, показываем подсказку."""
        self.warn_lbl.setText(
            self._safe_tr(
                "sf2_load_failed",
                "SoundFont не загрузился — играет встроенный синтезатор. Проверьте файл банка в разделе «Звук».",
                "SoundFont failed to load — using the built-in synth. Check the bank file in the Audio section.",
            )
        )
        self.warn_banner.setVisible(True)

    # --- P2 (v3.0.0): SF2-банк без пресетов — трек(и) без звука ---

    WARN_AUTOHIDE_MS = 9000

    def _warn_banner_text(self, items) -> str:
        """P2: текст баннера по списку предупреждений рендера (без побочных эффектов)."""
        preset_items = [(n, r) for n, r in items if r == "preset_not_found"]
        if len(items) == 1:
            name, reason = items[0]
            if reason == "preset_not_found":
                return self._safe_tr(
                    "warn_preset_not_found_one",
                    "Трек \"{0}\": пресет не найден в банке",
                    "Track \"{0}\": preset not found in bank",
                ).format(name)
            return self._safe_tr(
                "warn_silent_track",
                "Трек \"{0}\" звучит тихо (нет пресета?)",
                "Track \"{0}\" is silent (preset missing?)",
            ).format(name)
        if preset_items:
            names = ", ".join(n for n, _ in preset_items)
            return self._safe_tr(
                "warn_preset_not_found_many",
                "Треки без звука: {0}",
                "Tracks without sound: {0}",
            ).format(names)
        names = ", ".join(n for n, _ in items)
        return self._safe_tr(
            "warn_preset_not_found_many",
            "Треки без звука: {0}",
            "Tracks without sound: {0}",
        ).format(names)

    def _on_render_warnings_ui(self, warnings) -> None:
        """P2: SF2-банк без пресета — показываем существующий warn_banner на 9 сек.

        Воспроизведение остальных треков не блокируется; пустой список — no-op.
        """
        items: list[tuple[str, str]] = []
        try:
            for w in warnings or ():
                if not isinstance(w, dict):
                    continue
                name = str(w.get("track_name", "") or "").strip()
                if not name:
                    continue
                items.append((name, str(w.get("reason", "") or "").strip()))
        except Exception:
            items = []
        if not items:
            return
        text = self._warn_banner_text(items)
        try:
            self.warn_lbl.setText(text)
            self.warn_banner.setVisible(True)
        except Exception:
            return
        timer = getattr(self, "_warn_hide_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._hide_warn_banner)
            self._warn_hide_timer = timer
        timer.start(int(self.WARN_AUTOHIDE_MS))

    def _hide_warn_banner(self) -> None:
        """P2: автоскрытие warn_banner (одноразовый таймер, не связан с нотами)."""
        try:
            self.warn_banner.setVisible(False)
        except Exception:
            pass

    def _set_mp3_offset(self, ms: int) -> None:
        """v3.0.0: явный сдвиг (меню ±мс / «Сброс» / авто-подгон).

        Единственный путь — transport.set_mp3_offset(value, persist=True):
        значение и запись в tab_mp3.json делает Transport, а обратно приходит
        сигнал mp3_offset_applied (badge/панель/мини-карта читают одно значение).
        """
        value = int(ms)
        t = getattr(self, "transport", None)
        if t is None:
            self._on_mp3_offset_applied(value)
            return
        try:
            t.set_mp3_offset(value, persist=True)
        except Exception:
            pass
        # Transport мог не эмитить (значение не менялось) — синхронизируем UI сами
        try:
            applied = int(getattr(t, "mp3_offset_ms", value))
        except Exception:
            applied = value
        self._on_mp3_offset_applied(applied)

    def _change_mp3_offset(self, delta: int) -> None:
        t = getattr(self, "transport", None)
        base = int(getattr(t, "mp3_offset_ms", self.mp3_offset_ms)) if t is not None else self.mp3_offset_ms
        self._set_mp3_offset(int(base) + int(delta))

    # --- v3.0.0 (Фаза 3): визуальный сдвиг MP3 (одна общая дорожка пиков, drag/колесо) ---

    def _sync_shift_panel_state(self) -> None:
        """Панель сдвига видна только в sync-режиме; счётчик и совпадение — актуальны."""
        panel = getattr(self, "sync_shift_panel", None)
        if panel is None:
            return
        active = bool(getattr(self, "sync_edit_mode", False))
        panel.set_language(self.lang)
        panel.setVisible(active)
        if active:
            offset = self._sync_current_preview_offset()
            panel.set_offset_ms(offset)
            panel.set_match(self._sync_match_state(offset))

    def _sync_current_preview_offset(self) -> int:
        """v3.0.0: сдвиг MP3 — ИСТОЧНИК ИСТИНЫ transport.mp3_offset_ms.

        Предпросмотра больше нет: живой сдвиг применяется сразу и возвращается
        сигналом mp3_offset_applied (кэш мини-карты синхронизирован).
        """
        t = getattr(self, "transport", None)
        if t is not None:
            try:
                return int(getattr(t, "mp3_offset_ms", 0) or 0)
            except Exception:
                pass
        return int(getattr(self, "mp3_offset_ms", 0) or 0)

    def _sync_match_state(self, offset_ms: int) -> str:
        """'ok' / 'bad' / 'none' — совпадают ли пики Tab и MP3 при сдвиге (±10 мс)."""
        t = getattr(self, "transport", None)
        if t is None:
            return "none"
        tab_env = getattr(t, "tab_peak_envelope", None)
        mp3_env = getattr(t, "mp3_peak_envelope", None)
        if tab_env is None or mp3_env is None:
            return "none"
        if getattr(tab_env, "is_empty", True) or getattr(mp3_env, "is_empty", True):
            return "none"
        try:
            fraction = match_fraction(tab_env, mp3_env, int(offset_ms))
        except Exception:
            return "none"
        return "ok" if fraction >= SYNC_MATCH_OK_FRACTION else "bad"

    # --- v3.0.0: ОДИН путь применения сдвига MP3 (три сигнала, разные имена) ---
    #   minimap.mp3_offset_dragged        → _on_mp3_offset_dragged (persist=False)
    #   minimap.mp3_offset_drag_released  → _on_mp3_offset_drag_released (persist=True)
    #   transport.mp3_offset_applied      → _on_mp3_offset_applied (пассивный сеттер)
    # Обратный путь НИЧЕГО не эмитит и НЕ вызывает update() у мини-карты из сеттера,
    # поэтому петля невозможна по построению.

    def _on_mp3_offset_dragged(self, total_ms: int) -> None:
        """Живой сдвиг из мини-карты (каждый mouseMove): persist=False.

        Ресемплер НЕ запускается, tab_mp3.json НЕ пишется — меняется только
        OffsetConfig.mp3_offset_ms (MP3 сдвигается аффинным снимком).
        Тяжёлый пересчёт match_fraction — с дебаунсом 110 мс (restart).
        """
        try:
            value = int(total_ms)
        except (TypeError, ValueError):
            return
        # живой drag: тяжёлые обновления (match_fraction, tooltip) — на mouseRelease
        self._mp3_offset_dragging = True
        t = getattr(self, "transport", None)
        if t is not None:
            try:
                t.set_mp3_offset(value, persist=False)
            except Exception:
                pass
        timer = getattr(self, "_mp3_match_timer", None)
        if timer is not None:
            try:
                timer.start()  # restart: singleShot 110 мс
            except Exception:
                pass

    def _on_mp3_offset_drag_released(self, total_ms: int) -> None:
        """Конец drag: фиксация сдвига в tab_mp3.json через Transport (persist=True).

        Прямой записи в TabMp3Store из мини-карты нет — только Transport.
        """
        try:
            value = int(total_ms)
        except (TypeError, ValueError):
            return
        timer = getattr(self, "_mp3_match_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except Exception:
                pass
        t = getattr(self, "transport", None)
        if t is not None:
            try:
                t.set_mp3_offset(value, persist=True)
            except Exception:
                pass
        self._mp3_offset_dragging = False
        self._apply_live_mp3_match()
        self._update_mix_summary()

    def _on_mp3_offset_applied(self, total_ms: int) -> None:
        """Transport применил сдвиг — badge, панель и мини-карта показывают ОДНО значение.

        Мини-карта получает значение ПАССИВНЫМ сеттером (без emit и без update),
        перерисовку запускает окно.
        """
        try:
            value = int(total_ms)
        except (TypeError, ValueError):
            return
        self.mp3_offset_ms = value
        minimap = getattr(self, "minimap", None)
        setter = getattr(minimap, "set_mp3_offset", None)
        if callable(setter):
            try:
                setter(value)
            except Exception:
                pass
            try:
                minimap.update()
            except Exception:
                pass
        panel = getattr(self, "sync_shift_panel", None)
        if panel is not None:
            try:
                panel.set_offset_ms(value)
            except Exception:
                pass
        self._update_offset_badge(value)
        # во время живого drag тяжёлые пересчёты отложены до mouseRelease
        if not getattr(self, "_mp3_offset_dragging", False):
            if panel is not None:
                try:
                    panel.set_match(self._sync_match_state(value))
                except Exception:
                    pass
            self._update_mix_summary()

    def _update_offset_badge(self, value: int) -> None:
        """v3.0.0: badge «±N мс» у транспорта (neutral/ok/warn/far по |сдвигу|)."""
        badge = getattr(self, "mp3_badge", None)
        if badge is None:
            return
        try:
            ms = int(value)
        except (TypeError, ValueError):
            ms = 0
        t = getattr(self, "transport", None)
        available = bool(getattr(t, "mp3_available", False)) if t is not None else False
        try:
            badge.setVisible(bool(available or ms != 0))
            unit = "мс" if self.lang == "ru" else "ms"
            badge.setText(f"{ms:+d} {unit}")
            state = badge_state(ms)
            if badge.property("state") != state:
                badge.setProperty("state", state)
                badge.style().unpolish(badge)
                badge.style().polish(badge)
        except Exception:
            pass

    def _apply_live_mp3_match(self) -> None:
        """v3.0.0: «✓ Совпадает / ✗ Не совпадает» (только тяжёлый пересчёт)."""
        panel = getattr(self, "sync_shift_panel", None)
        if panel is None:
            return
        value = self._sync_current_preview_offset()
        try:
            panel.set_match(self._sync_match_state(value))
        except Exception:
            pass

    def _on_sync_nudge_requested(self, delta_ms: int) -> None:
        """Кнопки ±мс: ПРЯМОЙ путь — transport.set_mp3_offset(value, persist=True).

        Панель — не мини-карта, сигнал mp3_offset_dragged ей не нужен.
        ЗНАК: «+» → offset увеличивается (пики MP3 визуально едут влево).
        """
        t = getattr(self, "transport", None)
        if t is None:
            return
        try:
            value = int(getattr(t, "mp3_offset_ms", 0) or 0) + int(delta_ms)
            t.set_mp3_offset(value, persist=True)
            applied = int(getattr(t, "mp3_offset_ms", value))
        except Exception:
            return
        self._on_mp3_offset_applied(applied)
        self._sync_shift_panel_state()

    def _on_sync_apply_offset(self) -> None:
        """«Сохранить»: фиксация сдвига в tab_mp3.json через Transport.

        Живой сдвиг уже применён (persist=False на каждом mouseMove) и
        зафиксирован на mouseRelease. Кнопка подтверждает запись: значение
        берётся из transport.mp3_offset_ms (источник истины), запись — только
        через Transport (persist=True). Неизменное значение — no-op.
        """
        t = getattr(self, "transport", None)
        value = int(self._sync_current_preview_offset())
        if t is not None:
            try:
                t.set_mp3_offset(value, persist=True)
            except Exception:
                pass
        self._on_mp3_offset_applied(value)
        self._sync_shift_panel_state()
        panel = getattr(self, "sync_shift_panel", None)
        saver = getattr(panel, "set_saved_hint", None)
        if callable(saver):
            try:
                saver(True)
            except Exception:
                pass
        self._update_mix_summary()

    def _on_sync_reset_offset(self) -> None:
        """«Сброс»: сдвиг MP3 в 0 сразу — live + persist, БЕЗ подтверждения."""
        t = getattr(self, "transport", None)
        if t is not None:
            try:
                t.set_mp3_offset(0, persist=True)
            except Exception:
                pass
        self._on_mp3_offset_applied(0)
        self._sync_shift_panel_state()

    def _sync_cancel_preview(self) -> bool:
        """Esc/выход из режима: неприменённого сдвига больше нет (всегда False).

        Живой сдвиг применяется сразу и фиксируется на mouseRelease — отменять
        нечего; панель просто обновляет счётчик из transport.mp3_offset_ms.
        """
        self._sync_shift_panel_state()
        return False

    def _on_sync_points_mode_toggled(self, checked: bool) -> None:
        """«Дополнительно → Редактор точек» (продвинутый режим для rubato)."""
        ctrl = getattr(self, "sync_ctrl", None) or SyncController(self)
        setter = getattr(ctrl, "set_points_mode", None)
        if callable(setter):
            setter(bool(checked))

    # --- C3: транспонирование ±6 полутонов (только звук) ---

    def _on_pitch_changed(self, semitones: int) -> None:
        """Спинбокс «Строй» изменился — применяем к Transport (Song не меняется)."""
        try:
            value = int(semitones)
        except (TypeError, ValueError):
            value = 0
        self.pitch_semitones = value
        if self.transport is not None:
            try:
                self.transport.set_pitch(value)
            except Exception:
                pass
        # D3: аккорды и тональность едут вместе со строем
        self._rebuild_chord_timeline()
        self._update_mix_summary()

    def _wire_transport_pitch(self) -> None:
        """Переносит текущий строй на новый Transport и синхронизирует виджет."""
        try:
            self.mixer_panel.pitch_panel.set_pitch(self.pitch_semitones)
        except Exception:
            pass
        t = self.transport
        if t is None:
            return
        try:
            t.set_pitch(self.pitch_semitones)
        except Exception:
            pass

    # --- D3 (v3.0.0): аккорды, тональность и карточка аппликатуры ---

    def _rebuild_chord_timeline(self) -> None:
        """D3: пересчёт аккордов и тональности активной дорожки (с учётом строя).

        Вызывается при загрузке песни, смене дорожки и смене транспонирования.
        Дешёвый проход по нотам табулатуры; Song не меняется; при ошибке —
        карточка просто остаётся пустой.
        """
        self._chord_changes = []
        self._chord_starts = []
        self._chord_key_label = ""
        self._chord_tuning = ()
        self._chord_capo = 0
        self._chord_shown = ("", ())
        handle = getattr(self, "song_handle", None)
        widget = getattr(self, "chord_diagram", None)
        if handle is None:
            if widget is not None:
                try:
                    widget.set_key("")
                    widget.clear()
                except Exception:
                    pass
            return
        try:
            song = handle.get_song()
        except Exception:
            song = None
        if song is not None:
            idx = int(getattr(self, "active_track_idx", 0) or 0)
            tracks = list(getattr(song, "tracks", None) or [])
            track = tracks[max(0, min(idx, len(tracks) - 1))] if tracks else None
            try:
                changes, key = analyze_song(
                    song, idx, int(getattr(self, "pitch_semitones", 0) or 0)
                )
            except Exception:
                changes, key = [], None
            self._chord_changes = list(changes or [])
            self._chord_starts = [int(c.start_sample) for c in self._chord_changes]
            self._chord_key_label = str(getattr(key, "label", "") or "") if key is not None else ""
            if track is not None:
                self._chord_tuning = tuple(getattr(track, "tuning", ()) or ())
                self._chord_capo = int(getattr(track, "capo", 0) or 0)
        if widget is not None:
            try:
                widget.set_key(self._chord_key_label)
            except Exception:
                pass
        self._update_chord_view()

    def _chord_sample_pos(self) -> int:
        """Позиция для поиска аккорда: играет — audible-курсор, иначе начало сегмента."""
        t = getattr(self, "transport", None)
        if t is not None:
            try:
                pos = int(t.visual_sample_pos)
                if pos > 0:
                    return pos
            except Exception:
                pass
        starts = getattr(self, "sample_starts", None) or []
        if starts:
            idx = max(0, min(int(getattr(self, "current_seg_idx", 0) or 0), len(starts) - 1))
            return int(starts[idx])
        return 0

    def _update_chord_view(self, sample_pos=None) -> None:
        """D3: показывает текущий аккорд и его аппликацию (без лишних repaint)."""
        widget = getattr(self, "chord_diagram", None)
        if widget is None:
            return
        pos = self._chord_sample_pos() if sample_pos is None else int(sample_pos)
        change = chord_at(self._chord_changes, pos, self._chord_starts)
        if change is None:
            if self._chord_shown != ("", ()):
                self._chord_shown = ("", ())
                try:
                    widget.set_chord("", None)
                except Exception:
                    pass
            return
        shape = None
        try:
            shape = shape_from_change(
                change,
                tuning=self._chord_tuning,
                capo=self._chord_capo,
                pitch_semitones=int(getattr(self, "pitch_semitones", 0) or 0),
            )
        except Exception:
            shape = None
        shown = (change.name, tuple(getattr(shape, "frets", ()) or ()))
        if shown == self._chord_shown:
            return
        self._chord_shown = shown
        try:
            widget.set_chord(change.name, shape)
        except Exception:
            pass

    # --- C2: редактор опорных точек синхронизации ---

    def _tab_total_samples(self) -> int:
        """Длина песни в сэмплах (для редактора точек синхронизации)."""
        if self.song_handle is None:
            return 0
        try:
            return max(0, int(self.song_handle.get_song().total_samples()))
        except Exception:
            return 0

    def _sync_sync_overlay_from_transport(self) -> None:
        """Передаёт карту синхронизации и длительности в мини-карту."""
        t = self.transport
        mp3_len = 0
        if t is not None:
            try:
                self.minimap.set_sync_map(t.sync_map)
                mp3_len = int(t.mp3_duration_samples)
            except Exception:
                mp3_len = 0
        self.minimap.set_durations(self._tab_total_samples(), mp3_len)
        sync_peaks = getattr(self, "_sync_peaks_to_minimap", None)
        if callable(sync_peaks):
            sync_peaks()
        # v3.0.0: рамка «видимое окно табов» и курсор на карте — как на табах
        viewport = getattr(self, "_sync_minimap_tab_viewport", None)
        if callable(viewport):
            try:
                viewport()
            except Exception:
                pass

    def _on_minimap_sync_map_changed(self, sync_map) -> None:
        """Пользователь подвинул точки на мини-карте — обновляем транспорт.

        Делегирует в SyncController: transport.set_sync_map + пересчёт статус-бара.
        """
        ctrl = getattr(self, "sync_ctrl", None) or SyncController(self)
        ctrl.on_minimap_sync_map_changed(sync_map)

    def _on_toggle_sync_edit_mode(self, checked: bool) -> None:
        # как в v2.0: пункт меню идёт через _set_sync_edit_mode (его можно подменить)
        self._set_sync_edit_mode(bool(checked))

    def _set_sync_edit_mode(self, enabled: bool) -> None:
        """Включает/выключает режим редактирования точек синхронизации.

        Делегирует в SyncController (minimap.set_sync_editing_enabled и др.).
        """
        ctrl = getattr(self, "sync_ctrl", None) or SyncController(self)
        ctrl.set_edit_mode(enabled)

    def _sync_panel_sync_checkbox(self, checked: bool) -> None:
        """C3.4: держит чекбокс «Синхронизация» в панели MP3 в актуальном состоянии."""
        ctrl = getattr(self, "sync_ctrl", None) or SyncController(self)
        ctrl.sync_panel_checkbox(checked)

    def _on_sync_toggle_ui(self, checked: bool) -> None:
        """C3.4: чекбокс «Синхронизация» в панели MP3."""
        # как в v2.0: слот идёт через _set_sync_edit_mode (его можно подменить)
        self._set_sync_edit_mode(bool(checked))

    def _on_reset_sync_points(self) -> None:
        """Сброс всех опорных точек (карта снова identity)."""
        ctrl = getattr(self, "sync_ctrl", None) or SyncController(self)
        ctrl.reset_points()

    # --- C3.3: пики Tab/MP3 на мини-карте и авто-оценка сдвига MP3 ---

    def _sync_peaks_to_minimap(self) -> None:
        """C3.3: передаёт огибающие пиков Tab/MP3 и сдвиг MP3 в мини-карту.

        v3.0.0 (Фазы A/C): для MP3 передаётся плотная амплитудная огибающая
        (не пустеет на плотном миксе) и ВЧ-огибающая опорных атак; для табов —
        огибающая атак и ВЧ-огибающая высоких нот. Если MP3 привязан, а пиков
        ещё нет/они пусты — панель показывает подсказку вместо пустой дорожки.
        """
        minimap = getattr(self, "minimap", None)
        if minimap is None:
            return
        tab_env = None
        tab_hf = None
        mp3_env = None
        mp3_hf = None
        offset_ms = int(getattr(self, "mp3_offset_ms", 0) or 0)
        t = self.transport
        if t is not None:
            try:
                tab_env = getattr(t, "tab_peak_envelope", None)
                tab_hf = getattr(t, "tab_hf_envelope", None)
                mp3_peak = getattr(t, "mp3_peak_envelope", None)
                mp3_amp = getattr(t, "mp3_amp_envelope", None)
                mp3_hf = getattr(t, "mp3_hf_envelope", None)
                if mp3_amp is not None and not getattr(mp3_amp, "is_empty", True):
                    mp3_env = mp3_amp
                else:
                    mp3_env = mp3_peak
                offset_ms = int(getattr(t, "mp3_offset_ms", offset_ms))
            except Exception:
                pass
        try:
            minimap.set_peak_envelopes(
                tab_env, mp3_env, offset_ms, tab_hf=tab_hf, mp3_hf=mp3_hf
            )
        except TypeError:
            try:
                minimap.set_peak_envelopes(tab_env, mp3_env, offset_ms)
            except Exception:
                pass
        except Exception:
            pass
        hint = getattr(self, "_sync_peaks_missing_hint", None)
        if callable(hint):
            hint(bool(mp3_env is None or getattr(mp3_env, "is_empty", True)))
        # v3.0.0: тонкая строка «пересчёт звука…» на дорожке MP3, пока ресемплер
        # в фоне строит выровненный буфер (пики при этом не прыгают)
        rebuilding = False
        t = self.transport
        if t is not None:
            try:
                rebuilding = bool(getattr(t, "mp3_alignment_pending", False))
            except Exception:
                rebuilding = False
        rebuild_setter = getattr(minimap, "set_mp3_rebuilding", None)
        if callable(rebuild_setter):
            try:
                rebuild_setter(rebuilding)
            except Exception:
                pass
        # v3.0.0 (Фаза 3): счётчик/совпадение пиков в панели сдвига
        state = getattr(self, "_sync_shift_panel_state", None)
        if callable(state):
            try:
                state()
            except Exception:
                pass

    def _sync_peaks_missing_hint(self, missing: bool) -> None:
        """v3.0.0 (Фаза A): подсказка «MP3: пики не загружены» вместо пустой дорожки."""
        panel = getattr(self, "sync_shift_panel", None)
        setter = getattr(panel, "set_peaks_missing", None)
        if not callable(setter):
            return
        t = self.transport
        has_mp3 = bool(getattr(t, "mp3_available", False)) if t is not None else False
        try:
            setter(bool(missing and has_mp3))
        except Exception:
            pass

    def _update_tab_peak_envelope(self) -> None:
        """C3.3: огибающая атак активной дорожки -> Transport и мини-карта.

        v3.0.0 (Фаза C): вместе с общей огибающей строится ВЧ-огибающая
        (атаки высоких нот 1–3 струны / MIDI >= 60) — опорные пики.
        """
        t = self.transport
        if t is None:
            return
        try:
            total = self._tab_total_samples()
            env = tab_onsets_from_segments(
                self.segments, self.sample_starts, total, hop=DEFAULT_HOP
            )
            t.set_tab_peak_envelope(env)
            hf = tab_hf_onsets_from_segments(
                self.segments, self.sample_starts, total, hop=DEFAULT_HOP
            )
            setter = getattr(t, "set_tab_hf_envelope", None)
            if callable(setter):
                setter(hf)
        except Exception:
            pass
        self._sync_peaks_to_minimap()

    def _on_peaks_ready_ui(self) -> None:
        """C3.3: фоновая огибающая MP3 готова — обновляем полосу пиков."""
        self._sync_peaks_to_minimap()

    def _on_auto_align_mp3(self) -> None:
        """C3.3: авто-оценка и применение mp3_offset_ms по пикам атак."""
        t = self.transport
        if t is None or not getattr(t, "mp3_available", False):
            self.warn_lbl.setText(
                self._safe_tr("sync_need_mp3", "Сначала привяжите MP3", "Attach an MP3 first")
            )
            self.warn_banner.setVisible(True)
            return
        if getattr(t, "mp3_peak_envelope", None) is None:
            self.warn_lbl.setText(
                self._safe_tr(
                    "sync_auto_offset_pending",
                    "Пики MP3 ещё считаются — повторите через секунду",
                    "MP3 peaks are still being computed — try again in a second",
                )
            )
            self.warn_banner.setVisible(True)
            return
        try:
            offset = t.auto_align_mp3_offset()
        except Exception:
            offset = None
        if offset is None:
            self.warn_lbl.setText(
                self._safe_tr(
                    "sync_auto_offset_hint",
                    "Найти сдвиг по пикам атак (±15 с)",
                    "Align by attack peaks (±15 s)",
                )
            )
            self.warn_banner.setVisible(True)
            return
        self.mp3_offset_ms = int(offset)
        # v3.0.0: авто-подгон уже применил сдвиг через Transport — badge/панель/
        # мини-карта читают ОДНО значение (transport.mp3_offset_ms)
        self._on_mp3_offset_applied(int(getattr(t, "mp3_offset_ms", offset)))
        score = float(getattr(t, "last_auto_offset_score", 0.0) or 0.0)
        tpl = self._safe_tr(
            "sync_auto_offset_result", "Сдвиг MP3: {0:+d} мс", "MP3 offset: {0:+d} ms"
        )
        try:
            self.pos_lbl.setText(tpl.format(int(offset)))
        except Exception:
            self.pos_lbl.setText(f"{int(offset):+d} ms")
        if score < AUTO_OFFSET_LOW_SCORE:
            self.warn_lbl.setText(
                self._safe_tr(
                    "sync_auto_offset_low",
                    "Слабое совпадение пиков — проверьте сдвиг вручную",
                    "Weak peak match — verify offset manually",
                )
            )
            self.warn_banner.setVisible(True)
        else:
            self.warn_banner.setVisible(False)
        self._sync_peaks_to_minimap()
        self._update_mix_summary()

    # --- C3.4: мгновенная проверка стыка на слух ---

    def _sync_point_tooltip_text(self, index: int) -> str:
        """Подпись точки «Такт N (мм:сс.д) ↔ MP3 мм:сс.д» из overlay (без падений)."""
        try:
            return str(self.minimap.sync_overlay.point_tooltip(int(index)))
        except Exception:
            return ""

    def _on_sync_point_released(self, index: int) -> None:
        """C3.4: точку отпустили — подпись в pos_lbl; при игре сразу перескакиваем."""
        try:
            idx = int(index)
        except (TypeError, ValueError):
            return
        try:
            points = list(self.minimap.sync_overlay.sync_map.points)
        except Exception:
            points = []
        if not (0 <= idx < len(points)):
            return
        self._last_sync_point_index = idx
        text = self._sync_point_tooltip_text(idx)
        if text:
            self.pos_lbl.setText(text)
        t = self.transport
        if t is not None and getattr(t, "is_playing", False):
            try:
                t.seek_to_sample(int(points[idx].tab_sample))
            except Exception:
                pass

    def _on_check_sync_junction(self) -> None:
        """C3.4: «Проверить стык» — запускаем/переводим игру на опорную точку."""
        t = self.transport
        if t is None or not getattr(t, "mp3_available", False):
            self.warn_lbl.setText(
                self._safe_tr("sync_need_mp3", "Сначала привяжите MP3", "Attach an MP3 first")
            )
            self.warn_banner.setVisible(True)
            return
        try:
            points = list(self.minimap.sync_overlay.sync_map.points)
        except Exception:
            points = []
        idx = int(getattr(self, "_last_sync_point_index", -1) or -1)
        if not (0 <= idx < len(points)):
            idx = 0 if points else -1
        sample = int(points[idx].tab_sample) if idx >= 0 else 0
        try:
            t.seek_to_sample(sample)
        except Exception:
            pass
        if not getattr(t, "is_playing", False):
            try:
                t.play()
            except Exception:
                pass
        if idx >= 0:
            text = self._sync_point_tooltip_text(idx)
            if text:
                self.pos_lbl.setText(text)
        self._update_mix_summary()

    # --- C3.1: крупный баннер-подсказка и зум мини-карты ---

    def _sync_onboarding_start(self) -> None:
        """v3.0.0 (Фаза 3): первый вход в sync-режим — баннер с 4 шагами и «Пропустить»."""
        done = bool(getattr(self, "sync_onboarding_done", False))
        skip = getattr(self, "sync_banner_skip", None)
        if skip is not None:
            skip.setVisible(not done)
            skip.setText(
                self._safe_tr("sync_onboarding_skip", "Пропустить обучение", "Skip tutorial")
            )
        self._sync_sync_banner()

    def _on_sync_onboarding_skip(self) -> None:
        """«Пропустить обучение» → sync_onboarding_done в settings.json."""
        self.sync_onboarding_done = True
        try:
            self.storage.save_sync_onboarding_done(True)
        except Exception:
            pass
        skip = getattr(self, "sync_banner_skip", None)
        if skip is not None:
            skip.setVisible(False)
        self._sync_sync_banner()
        self._update_mix_summary()

    def _sync_minimap_playhead(self, now: float) -> None:
        """v3.0.0 (Фаза 3): курсор карты и рамка окна табов (≤ 10 раз/с)."""
        last = float(getattr(self, "_last_sync_playhead_update", 0.0) or 0.0)
        if now - last < 0.1:
            return
        self._last_sync_playhead_update = float(now)
        minimap = getattr(self, "minimap", None)
        setter = getattr(minimap, "set_playhead_sample", None)
        if not callable(setter):
            return
        t = getattr(self, "transport", None)
        if t is None:
            return
        try:
            setter(int(t.visual_sample_pos))
        except Exception:
            pass
        viewport = getattr(self, "_sync_minimap_tab_viewport", None)
        if callable(viewport):
            try:
                viewport()
            except Exception:
                pass

    def _beat_to_sample_local(self, beat) -> int:
        """v3.0.0: бит табов -> сэмпл (по beat_offsets/sample_starts активной дорожки)."""
        try:
            value = float(beat)
        except (TypeError, ValueError):
            return 0
        starts = getattr(self, "sample_starts", None) or []
        offsets = getattr(self, "beat_offsets", None) or []
        segs = getattr(self, "segments", None) or []
        if not starts or not offsets:
            return 0
        if value <= float(offsets[0]):
            return int(starts[0])
        idx = min(len(offsets) - 1, max(0, bisect.bisect_right(offsets, value) - 1))
        s0 = int(starts[idx])
        if (idx + 1) < len(starts):
            s1 = int(starts[idx + 1])
        else:
            s1 = max(s0 + 1, int(self._tab_total_samples()))
        b0 = float(offsets[idx])
        if (idx + 1) < len(offsets):
            step = float(offsets[idx + 1]) - b0
        else:
            seg = segs[idx] if idx < len(segs) else {}
            step = float(seg.get("step_beats", seg.get("duration", 1.0)) or 1.0)
        if step <= 0.0:
            return s0
        frac = (value - b0) / step
        return int(round(s0 + frac * float(max(1, s1 - s0))))

    def _sync_minimap_tab_viewport(self) -> None:
        """v3.0.0: видимое окно табов (3 такта) -> рамка и курсор на мини-карте."""
        minimap = getattr(self, "minimap", None)
        setter = getattr(minimap, "set_tab_viewport", None)
        st = getattr(self, "scrolltrack", None)
        if callable(setter) and st is not None:
            try:
                width = max(120.0, float(st.width()))
                ppb = max(1e-6, float(getattr(st, "px_per_beat", 100.0) or 100.0))
                ph_x = max(0.0, float(getattr(st, "playhead_x", 220.0) or 220.0))
                cur = float(getattr(st, "current_beat", 0.0) or 0.0)
                start_beat = cur - ph_x / ppb
                end_beat = cur + max(1.0, width - ph_x) / ppb
                setter(
                    int(self._beat_to_sample_local(start_beat)),
                    int(self._beat_to_sample_local(end_beat)),
                )
            except Exception:
                pass
        # в паузе курсор карты — на начало текущего сегмента (при игре его ведёт транспорт)
        t = getattr(self, "transport", None)
        playing = bool(getattr(t, "is_playing", False)) if t is not None else False
        if not playing:
            starts = getattr(self, "sample_starts", None) or []
            idx = int(getattr(self, "current_seg_idx", 0) or 0)
            ph_setter = getattr(minimap, "set_playhead_sample", None)
            if starts and 0 <= idx < len(starts) and callable(ph_setter):
                try:
                    ph_setter(int(starts[idx]))
                except Exception:
                    pass

    def _sync_sync_banner(self) -> None:
        """Баннер-подсказка виден только в режиме редактирования синхронизации.

        v3.0.0 (Фаза 3): при первом включении — 4 шага обучения (кнопка
        «Пропустить обучение» сохраняет sync_onboarding_done в settings.json),
        после обучения — короткая подсказка про перетаскивание ряда MP3.
        """
        banner = getattr(self, "sync_banner", None)
        if banner is None:
            return
        if not getattr(self, "sync_edit_mode", False):
            banner.setVisible(False)
            return
        prefix = self._safe_tr("sync_banner_prefix", "Синхронизация", "Sync")
        done = bool(getattr(self, "sync_onboarding_done", False))
        skip = getattr(self, "sync_banner_skip", None)
        if skip is not None:
            skip.setVisible(not done)
            skip.setText(
                self._safe_tr("sync_onboarding_skip", "Пропустить обучение", "Skip tutorial")
            )
        if done:
            steps = self._safe_tr(
                "sync_drag_hint",
                "Тащи MP3 мышью или крути колесо, пока пики не совпадут — сдвиг "
                "применяется сразу. «Сохранить» — записать его в файл",
                "Drag the MP3 or use the wheel until the peaks match — the offset is "
                "applied live. “Save” — write it to the file",
            )
        else:
            parts = [
                self._safe_tr("sync_onboarding_step1", "1. Привяжи MP3", "1. Attach an MP3"),
                self._safe_tr(
                    "sync_onboarding_step2",
                    "2. Нажми «Авто-подгон» — программа сама найдёт сдвиг",
                    "2. Press “Auto-fit” — the app finds the offset itself",
                ),
                self._safe_tr(
                    "sync_onboarding_step3",
                    "3. Проверь: если пики не совпадают — тащи MP3 мышью или крути колесо, "
                    "пока не совпадут",
                    "3. Check: if the peaks do not match, drag the MP3 row or use the wheel "
                    "until they do",
                ),
                self._safe_tr(
                    "sync_onboarding_step4",
                    "4. Нажми «Сохранить» — сдвиг запишется в файл",
                    "4. Press “Save” — the offset is written to the file",
                ),
            ]
            steps = " · ".join(p for p in parts if p)
            if not steps:
                steps = self._safe_tr(
                    "sync_steps",
                    "1. Нажмите «Авто-подгон» или совместите 1-й такт с началом музыки. "
                    "2. При расхождении темпа поставьте точку на такте и подтяните волну MP3",
                    "1. Press “Auto-fit” or align bar 1 with the music start. "
                    "2. If the tempo drifts, place a point on the bar and drag the MP3 wave",
                )
        lbl = getattr(self, "sync_banner_lbl", None)
        if lbl is not None:
            lbl.setText(f"{prefix}: {steps}")
        banner.setVisible(True)

    def _sync_minimap_zoom_controls(self) -> None:
        """Панель зума видна только в режиме синхронизации; скроллбар — при зуме > 1."""
        zoom_bar = getattr(self, "minimap_zoom", None)
        scroll = getattr(self, "minimap_scroll", None)
        minimap = getattr(self, "minimap", None)
        active = bool(getattr(self, "sync_edit_mode", False))
        level = int(minimap.zoom_level()) if minimap is not None else 1
        if zoom_bar is not None:
            zoom_bar.setVisible(active)
            if active:
                zoom_bar.set_zoom(level)
        if scroll is not None and minimap is not None:
            show_scroll = active and level > 1
            if show_scroll:
                total = int(getattr(minimap, "_tab_total", 0) or 0)
                span = int(minimap.view_span_samples() or 0)
                scroll.blockSignals(True)
                try:
                    scroll.setRange(0, max(0, total - span))
                    scroll.setPageStep(max(1, span))
                    scroll.setSingleStep(max(1, span // 20))
                    scroll.setValue(int(minimap.view_start_sample()))
                finally:
                    scroll.blockSignals(False)
            scroll.setVisible(show_scroll)

    def _on_minimap_zoom_changed(self, level: int) -> None:
        if getattr(self, "minimap_zoom", None) is not None:
            self.minimap_zoom.set_zoom(int(level))
        self._sync_minimap_zoom_controls()

    def _on_zoom_bar_changed(self, level: int) -> None:
        if getattr(self, "minimap", None) is not None:
            self.minimap.set_zoom(int(level))
        self._sync_minimap_zoom_controls()

    def _on_minimap_view_changed(self, sample: int) -> None:
        scroll = getattr(self, "minimap_scroll", None)
        if scroll is None:
            return
        scroll.blockSignals(True)
        try:
            scroll.setValue(int(sample))
        finally:
            scroll.blockSignals(False)

    def _on_minimap_scrollbar_moved(self, value: int) -> None:
        if getattr(self, "minimap", None) is not None:
            self.minimap.set_view_start_sample(int(value))

    # --- Упражнения ---

    def _refresh_resume_button(self) -> None:
        items = self.ex_store.list_exercises()
        if not items:
            self.btn_resume.setVisible(False)
            return
        latest = items[0]
        short_name = latest.title if len(latest.title) <= 16 else (latest.title[:14] + "…")
        prefix = self._safe_tr("resume_prefix", "Продолжить", "Resume")
        self.btn_resume.setText(f"{prefix}: {short_name} ({latest.local_bpm} BPM)")
        self.btn_resume.setIcon(icon("play", "#a7f3d0", 14))
        self.btn_resume.setIconSize(QSize(14, 14))
        self.btn_resume.setMaximumWidth(250)
        self.btn_resume.setVisible(True)

    def _on_resume_latest(self) -> None:
        latest = self.ex_store.get_latest_exercise()
        if latest is not None:
            self._load_exercise_entity(latest)

    def _on_save_as_new_exercise(self) -> None:
        self.current_exercise = None
        self._on_save_exercise()

    def _on_delete_current_exercise(self) -> None:
        if self.current_exercise is None:
            return
        self.ex_store.delete_exercise(self.current_exercise.id)
        self.current_exercise = None
        self._refresh_resume_button()

    def _build_current_exercise(self, title: str, note: str = "") -> Exercise:
        s_beat = self.beat_offsets[0] if self.beat_offsets else 0.0
        e_beat = self.total_beats
        if self.loop_active and self.segments:
            s_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= self.loop_m_start), 0)
            e_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) > self.loop_m_end), len(self.segments) - 1)
            s_beat = self.beat_offsets[s_idx]
            last_seg = self.segments[e_idx]
            e_beat = self.beat_offsets[e_idx] + last_seg.get("step_beats", last_seg["duration"])
        modes = ("full", "guide", "minus")
        ex_id = self.current_exercise.id if self.current_exercise else ""
        return Exercise(
            id=ex_id,
            title=title,
            source_path=self.current_tab_path,
            source_sha256=_sha256_file(self.current_tab_path),
            track_index=self.active_track_idx,
            pass_index=0,
            loop_start_beat=s_beat,
            loop_end_beat=e_beat,
            local_bpm=self.target_bpm,
            song_bpm=self.song_bpm,
            lead_in_bars=self.lead_in_bars,
            part_mode=modes[self.track_mix_mode],
            note=note,
        )

    def _on_save_exercise(self) -> None:
        if self.song_handle is None or not self.current_tab_path:
            return
        default_title = (
            self.current_exercise.title
            if self.current_exercise
            else f"{self.title_lbl.text()} · {self.loop_m_start + 1}–{self.loop_m_end + 1}"
        )
        title, ok = QInputDialog.getText(
            self,
            self._safe_tr("btn_save", "Сохранить", "Save"),
            "Название:" if self.lang == "ru" else "Title:",
            text=default_title,
        )
        if not ok or not title.strip():
            return
        old_note = self.current_exercise.note if self.current_exercise else ""
        note, _ = QInputDialog.getText(
            self,
            "Заметка" if self.lang == "ru" else "Note",
            "На что обратить внимание:" if self.lang == "ru" else "What to focus on:",
            text=old_note,
        )
        ex = self._build_current_exercise(title.strip(), note.strip())
        self.current_exercise = self.ex_store.save_exercise(ex)
        self._refresh_resume_button()

    def _on_export_gsp(self) -> None:
        if self.song_handle is None or not self.current_tab_path:
            return
        ex = self.current_exercise or self._build_current_exercise(self.title_lbl.text())
        path, _ = QFileDialog.getSaveFileName(self, "Export .gsp", f"{ex.title}.gsp", "Guitar Studio Exercise (*.gsp)")
        if path:
            self.ex_store.export_gsp(ex, path)

    def _on_import_gsp(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Open .gsp", "", "Guitar Studio Exercise (*.gsp)")
        if path:
            try:
                self._load_exercise_entity(self.ex_store.import_gsp(path))
            except Exception as exc:
                QMessageBox.critical(self, "Error", str(exc))

    def _load_exercise_entity(self, ex: Exercise) -> None:
        ok, reason = self.ex_store.verify_source(ex)
        src_path = ex.source_path
        if not ok:
            if QMessageBox.question(
                self,
                "Source check",
                f"{reason}\nLocate tab file manually?",
            ) != QMessageBox.Yes:
                return
            picked, _ = QFileDialog.getOpenFileName(self, "Select tab", "", SUPPORTED_FILTER)
            if not picked:
                return
            src_path = picked
        self._open_tab_path(src_path, keep_exercise=ex)

    # --- Открытие таба ---

    def _open_tab_path(self, path: str, keep_exercise: Exercise | None = None) -> None:
        if self.transport is not None:
            # Останавливаем и закрываем аудиопоток: старый Transport не должен публиковать
            # буферы старой песни в общий AudioOut после загрузки новой.
            self._stop_playback()
            # C1: освобождаем буферы (синтезатор + MP3) и mp3-поток ДО загрузки новой
            # песни — иначе пик RAM складывается из двух песен сразу.
            try:
                self.transport.release_buffers()
                self.transport.shutdown()
            except Exception:
                pass
        try:
            self.song_handle = open_gp_file(path, sample_rate=self.audio_out.sample_rate)
            self.current_tab_path = path
            self._current_tab_sha256 = compute_file_sha256(path)
            self.current_exercise = keep_exercise
            self._pending_play = False
            self._step_mode_active = False
            self._pitch_hint_shown = False
            self.transport = Transport(
                self.song_handle,
                self.audio_out,
                self.synth,
                song_ref=os.path.basename(path),
                storage_dir=self.storage.storage_dir,
                source_sha256=self._current_tab_sha256,
            )
            self.transport.set_sync_offset_ms(self.sync_offset_ms)
            song = self.song_handle.get_song()
            self._apply_tab_edits(song)
            if song.import_warnings:
                self.warn_lbl.setText("Внимание: " + " · ".join(song.import_warnings))
                self.warn_banner.setVisible(True)
            else:
                self.warn_banner.setVisible(False)
            self._wire_transport_mp3()
            self._wire_transport_pitch()
            self.mixer_panel.set_tracks(song.tracks)
            self.active_track_idx = keep_exercise.track_index if keep_exercise else 0
            self.current_seg_idx = 0
            # B5.2.1: новая песня — старая петля A-B больше не актуальна
            # (lead_in_bars сохраняется, Transport и виджеты синхронизируются ниже)
            self._reset_loop_for_new_song(song)
            self._bind_song_to_ui()

            if keep_exercise is not None and self.beat_offsets:
                s_idx = min(
                    range(len(self.beat_offsets)),
                    key=lambda i: abs(self.beat_offsets[i] - keep_exercise.loop_start_beat),
                )
                e_idx = min(
                    range(len(self.beat_offsets)),
                    key=lambda i: abs(self.beat_offsets[i] - keep_exercise.loop_end_beat),
                )
                self.loop_m_start = self.segments[s_idx].get("measure_idx", 0)
                self.loop_m_end = max(self.loop_m_start, self.segments[e_idx].get("measure_idx", 0))
                self.loop_active = True
                self.count_in_bars = clamp_count_in_bars(keep_exercise.lead_in_bars)
                self.lead_in_bars = self.count_in_bars
                self.reference_bpm = self._get_measure_bpm(self.loop_m_start)
                self.target_bpm = max(20, min(260, int(keep_exercise.local_bpm)))
                self.track_mix_mode = {"full": 0, "guide": 1, "minus": 2}.get(keep_exercise.part_mode, 0)
                self._apply_mix_mode_to_track()
                self._update_speed_label()
                self._apply_transport_settings()
                self._jump_to_segment(s_idx)

            def _on_tracks_done(err: str | None) -> None:
                if err:
                    self._bg_status_text = f"Ошибка: {err}"
                else:
                    self._bg_status_text = self._safe_tr("ready_hint", "Готово", "Ready")
                QTimer.singleShot(0, lambda: self.pos_lbl.setText(self._bg_status_text))

            self._bg_status_text = "Подготовка дорожек…" if self.lang == "ru" else "Preparing tracks…"
            self.pos_lbl.setText(self._bg_status_text)
            self.transport.prepare_tracks_async(on_ready=_on_tracks_done)
            QTimer.singleShot(250, self._poll_bg_status)
        except Exception as exc:
            QMessageBox.critical(self, "Error", str(exc))

    def _play_gate(self) -> tuple[bool, str]:
        """Правка P1a: можно ли сейчас запускать Play → (можно, текст статуса).

        Play во время пересборки (смена SF2-банка, смена петли/темпа/банка нот)
        раньше молча выходил из transport.play() — пользователь не видел ничего.
        Здесь UI решает, что показать: ошибка сборки, «Пересборка банка…»
        или «Подготовка звука…».
        """
        if self.transport is None:
            return False, ""
        if self.transport.is_playing:
            return True, ""
        preparing = self._safe_tr("status_preparing_audio", "Подготовка звука…", "Preparing audio…")
        if getattr(self.transport, "is_rebuilding_buffer", False):
            return False, preparing
        if not self.transport.is_ready:
            msg = str(getattr(self, "_bg_status_text", "") or "")
            if msg.startswith("Ошибка") or msg.startswith("Error"):
                return False, msg
            if getattr(self, "_bg_preparing", False) and msg:
                return False, msg
            return False, preparing
        return True, ""

    def _show_rebuild_status(self) -> None:
        """Правка P1a: после clear_cache (смена/удаление SF2-банка) — статус и опрос."""
        self._bg_preparing = True
        self._bg_status_text = self._safe_tr(
            "status_rebuilding_bank", "Пересборка банка…", "Rebuilding bank…"
        )
        try:
            self.pos_lbl.setText(self._bg_status_text)
        except Exception:
            pass
        QTimer.singleShot(250, self._poll_bg_status)

    def _poll_bg_status(self) -> None:
        preparing_txt = self._safe_tr(
            "status_preparing_audio", "Подготовка звука…", "Preparing audio…"
        )
        if (
            self.transport is not None
            and getattr(self.transport, "is_rebuilding_buffer", False)
            and not self._bg_status_text.startswith("Ошибка")
        ):
            self.pos_lbl.setText(preparing_txt)
            QTimer.singleShot(200, self._poll_bg_status)
            return

        if (
            self.transport is not None
            and not self.transport.is_ready
            and not self._bg_status_text.startswith("Ошибка")
        ):
            # Правка P1a: треки ещё собираются/пересобираются — держим статус
            # подготовки (а не пустой/устаревший текст) и продолжаем опрос
            self.pos_lbl.setText(self._bg_status_text or preparing_txt)
            QTimer.singleShot(250, self._poll_bg_status)
            return

        # Правка P1a: пересборка закончилась — снимаем статус подготовки
        if getattr(self, "_bg_preparing", False) and not self._bg_status_text.startswith("Ошибка"):
            self._bg_preparing = False
            self._bg_status_text = self._safe_tr(
                "status_ready_to_play", "Готово — нажмите Играть", "Ready — press Play"
            )

        self.pos_lbl.setText(self._bg_status_text)

        if getattr(self, "_pending_play", False):
            self._pending_play = False
            if (
                self.transport is not None
                and not self.transport.is_playing
                and self.transport.is_ready
                and not getattr(self.transport, "is_rebuilding_buffer", False)
            ):
                self._on_toggle_play()

    # --- Микшер и режимы ---

    def _on_mixer_channel_changed(self, track_idx: int, volume: float, muted: bool, solo: bool) -> None:
        if self.transport is not None:
            self.transport.update_mixer_channel(track_idx, volume, muted, solo)

    def _on_leadin_toggled(self, checked: bool) -> None:
        """Legacy-обёртка: «подвод +1 такт» = 1 такт отсчёта (B5.4 — отдельный preroll)."""
        self._on_count_in_bars_selected(1 if checked else 0)
        self._sync_minimap_loop_visuals()

    def _on_cycle_mix_mode(self) -> None:
        self.track_mix_mode = (self.track_mix_mode + 1) % 3
        self._apply_mix_mode_to_track()

    def _on_cycle_metro_mode(self) -> None:
        self.metro_mode_idx = (self.metro_mode_idx + 1) % 3
        modes = ("all", "bar1", "off")
        self._update_mix_summary()
        if self.transport is not None:
            self.transport.set_metro_settings(modes[self.metro_mode_idx], self.metro_vol_val / 100.0)

    def _on_metro_vol_changed(self, val: int) -> None:
        self.metro_vol_val = int(val)
        modes = ("all", "bar1", "off")
        if self.transport is not None:
            self.transport.set_metro_settings(modes[self.metro_mode_idx], val / 100.0)

    def _apply_mix_mode_to_track(self) -> None:
        gains = (1.0, 0.30, 0.0)
        self._update_mix_summary()
        if self.transport is not None:
            self.transport.set_target_gain(gains[self.track_mix_mode])

    # --- Применение настроек транспорта ---

    def _apply_transport_settings(self) -> None:
        if self.transport is None or self.song_handle is None:
            return
        self.transport.target_track_idx = self.active_track_idx
        spd = max(0.10, min(2.5, self.target_bpm / float(max(20, self.reference_bpm))))
        song = self.song_handle.get_song()
        # B5.4: отсчёт/разгон — отдельный preroll-буфер; петля = ровно [A..B] без сдвига назад
        self.transport.set_count_in_settings(
            self.count_in_bars, self.count_in_mode, self.count_in_loop_mode
        )
        if self.loop_active:
            self.transport.set_loop_measures(self.loop_m_start, self.loop_m_end, speed_factor=spd)
        else:
            total = song.total_samples()
            old_loop = self.transport.loop
            was_same_whole = (
                old_loop is not None
                and old_loop.start_sample == 0
                and old_loop.end_sample == total
                and abs(old_loop.speed_factor - spd) < 1e-4
                and abs(self.transport.current_speed_factor - spd) < 1e-4
            )
            self.transport.loop = LoopRegion(
                0, total, speed_factor=spd, ramp_step=0.05, pre_roll_clicks=0
            )
            self.transport.current_speed_factor = spd
            if not was_same_whole:
                self.transport._rebuild_playback_buffer_async(keep_pos=True, with_preroll=False)
        modes = ("all", "bar1", "off")
        self.transport.set_metro_settings(modes[self.metro_mode_idx], self.metro_vol_val / 100.0)
        if getattr(self.transport, "is_rebuilding_buffer", False):
            QTimer.singleShot(150, self._poll_bg_status)

    def _get_measure_bpm(self, measure_idx: int) -> int:
        if self.song_handle is not None:
            song = self.song_handle.get_song()
            if song.tracks and 0 <= measure_idx < len(song.tracks[0].measures):
                return max(20, int(round(song.tracks[0].measures[measure_idx].tempo_bpm)))
        return 120

    # --- Зум ---

    def _change_zoom(self, delta: int) -> None:
        self.zoom_pct = max(30, min(125, self.zoom_pct + delta))
        self.scrolltrack.set_zoom(self.zoom_pct / 100.0)
        self.scrolltrack_b.set_zoom(self.zoom_pct / 100.0)
        self._sync_tab_zoom_controls()

    def _on_auto_zoom(self) -> None:
        self.scrolltrack.set_auto_zoom_enabled(True)
        self.scrolltrack_b.set_auto_zoom_enabled(True)
        self.scrolltrack_b.set_auto_zoom_seconds(getattr(self.scrolltrack, "_auto_zoom_seconds", 5.0))
        self.zoom_pct = int(round(self.scrolltrack.zoom_factor * 100))
        self._sync_tab_zoom_controls()
        if self.lang == "ru":
            self.pos_lbl.setText(f"Авто-масштаб ({self.zoom_pct}%)")
        else:
            self.pos_lbl.setText(f"Auto zoom ({self.zoom_pct}%)")

    # --- v3.0.0: горизонтальный зум табов (3 / 2 / 1.5 / 1 / 0.5 / 0.25 такта) ---

    def _set_tab_zoom_bars(self, bars: float, save: bool = True) -> None:
        """Сколько тактов помещается на всю ширину дорожки табов.

        Пресет «1 такт на весь экран» растягивает один такт (например, соло —
        такт 57) на всю ширину: ноты раздвигаются, флажки техник не налезают.
        Выбор сохраняется в settings.json (аддитивный ключ tab_zoom_bars).
        Playhead остаётся привязан к времени — привязка не ломается.
        """
        try:
            value = float(bars)
        except (TypeError, ValueError):
            value = 3.0
        value = max(0.25, min(3.0, value))
        value = round(value * 4.0) / 4.0
        self.tab_zoom_bars = value
        for st in (getattr(self, "scrolltrack", None), getattr(self, "scrolltrack_b", None)):
            if st is None:
                continue
            try:
                st.set_visible_bars(value)
            except Exception:
                pass
        self.zoom_pct = int(round(float(getattr(self.scrolltrack, "zoom_factor", 1.0)) * 100))
        if save:
            try:
                self.storage.save_tab_zoom_bars(value)
            except Exception:
                pass
        self._sync_tab_zoom_controls()
        self._update_tab_zoom_status()
        # рамка видимого окна табов на мини-карте подстраивается под новый зум
        viewport = getattr(self, "_sync_minimap_tab_viewport", None)
        if callable(viewport):
            try:
                viewport()
            except Exception:
                pass

    def _sync_tab_zoom_controls(self) -> None:
        """Кнопка «1 такт» нажата, только когда включён авто-режим и выбран 1 такт."""
        btn = getattr(self, "btn_tab_fit_bar", None)
        if btn is None:
            return
        st = getattr(self, "scrolltrack", None)
        auto = bool(getattr(st, "_auto_zoom_enabled", True))
        checked = auto and abs(float(getattr(self, "tab_zoom_bars", 3.0)) - 1.0) < 0.01
        btn.blockSignals(True)
        try:
            btn.setChecked(bool(checked))
        finally:
            btn.blockSignals(False)

    def _on_tab_fit_bar_clicked(self, _checked: bool = False) -> None:
        """Кнопка «1 такт»: растянуть такт на всю ширину; повторный клик — назад к 3 тактам."""
        if abs(float(getattr(self, "tab_zoom_bars", 3.0)) - 1.0) < 0.01:
            self._set_tab_zoom_bars(3.0)
        else:
            self._set_tab_zoom_bars(1.0)

    def _update_tab_zoom_status(self) -> None:
        """Короткая подпись в статус-баре: «Зум табов: 1 такт на весь экран»."""
        bars = float(getattr(self, "tab_zoom_bars", 3.0))
        if bars >= 2.99:
            text = self._safe_tr("tab_zoom_3bars", "3 такта", "3 bars")
        elif abs(bars - 2.0) < 0.01:
            text = self._safe_tr("tab_zoom_2bars", "2 такта", "2 bars")
        elif abs(bars - 1.5) < 0.01:
            text = self._safe_tr("tab_zoom_1_5bars", "1.5 такта", "1.5 bars")
        elif abs(bars - 1.0) < 0.01:
            text = self._safe_tr("tab_zoom_fit_bar", "1 такт на весь экран", "1 bar on full width")
        else:
            text = self._safe_tr("tab_zoom_halfbar", "0.5 такта", "0.5 bar")
        tpl = self._safe_tr("tab_zoom_done", "Зум табов: {0}", "Tab zoom: {0}")
        lbl = getattr(self, "pos_lbl", None)
        if lbl is None:
            return
        try:
            lbl.setText(tpl.format(text))
        except Exception:
            pass

    # --- Проверка банка ---

    def _check_soundfont_status(self) -> None:
        if not self.synth._has_valid_sf2():
            self.warn_lbl.setText(
                "Внешний .sf2 SoundFont не загружен — используется встроенный синтезатор (настройте в разделе Звук)."
            )
            self.warn_banner.setVisible(True)

    def _on_listen_play_toggled(self, checked: bool) -> None:
        self.listen_play_mode = bool(checked)
        self._last_listen_play_pass = -1
        self._update_mix_summary()
        if not self.listen_play_mode:
            self._apply_mix_mode_to_track()

    def _on_fret_preview_click(self, _st: int, _fr: int) -> None:
        if self.transport and not self.transport.is_playing and self.sample_starts:
            s0 = self.sample_starts[self.current_seg_idx]
            dur = (
                (self.sample_starts[self.current_seg_idx + 1] - s0)
                if (self.current_seg_idx + 1) < len(self.sample_starts)
                else 20000
            )
            self.transport.preview_segment_notes(s0, dur)

    # --- Скроллинг мышью ---

    def _start_scrub(self, direction: int) -> None:
        if not self.segments or not self.beat_offsets:
            return
        if self.transport and self.transport.is_playing:
            self._stop_playback()
        self._scrub_dir = direction
        self._scrub_beat = self.beat_offsets[self.current_seg_idx]
        self._scrub_last_t = time.perf_counter()
        self._scrub_timer.start()

    def _on_scrub_tick(self) -> None:
        if self._scrub_dir == 0 or not self.segments:
            self._scrub_timer.stop()
            return
        now = time.perf_counter()
        dt = min(0.05, now - self._scrub_last_t)
        self._scrub_last_t = now
        self._scrub_beat = max(
            0.0,
            min(
                self.total_beats,
                self._scrub_beat + self._scrub_dir * (self.target_bpm / 60.0) * 1.4 * dt,
            ),
        )
        idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - self._scrub_beat))
        changed = idx != self.current_seg_idx
        self.current_seg_idx = idx
        self._sync_minimap_loop_visuals()
        self.scrolltrack.show_paused(self.target_bpm, self._scrub_beat)
        if self.scrolltrack_b.isVisible():
            self.scrolltrack_b.show_paused(self.target_bpm, self._scrub_beat)
        if changed:
            seg = self.segments[idx]
            nxt = next(
                (self.segments[j]["pos"] for j in range(idx + 1, len(self.segments)) if self.segments[j]["pos"]),
                [],
            )
            self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))

    def _stop_scrub(self) -> None:
        self._scrub_dir = 0
        self._scrub_timer.stop()
        if self.transport is not None and self.sample_starts:
            self.transport.seek_to_sample(self.sample_starts[self.current_seg_idx])

    # --- Настройки ---

    def _on_open_settings(self) -> None:
        # E1/E2 (v3.0.0): AudioIn постоянный (создан в __init__), диалог только
        # запускает/останавливает захват; если audio_in почему-то нет — диалог
        # создаст свой временный.
        dlg = SettingsDialog(
            self.storage,
            self.audio_cfg,
            parent=self,
            audio_in=self.audio_in,
            audio_out=self.audio_out,
            midi_input=self._midi_input,
        )
        if dlg.exec() != QDialog.Accepted:
            return
        # E1: диалог мог пересчитать input_offset_ms (Quick Ping Check)
        try:
            if self.transport is not None:
                self.transport.set_input_offset_ms(
                    int(self.storage.load_input_settings().get("input_offset_ms", 0) or 0)
                )
        except Exception:
            pass
        # E2: тот же input_offset_ms — в анализатор Feedback Mode
        try:
            if getattr(self, "feedback", None) is not None:
                self.feedback.set_input_offset_ms(
                    int(self.storage.load_input_settings().get("input_offset_ms", 0) or 0)
                )
        except Exception:
            pass
        if dlg.installed_bank_path:
            if self.transport is not None:
                self._stop_playback()
            self.synth.set_user_bank(dlg.installed_bank_path)
            if self.transport is not None:
                self.transport.clear_cache()
            # Правка P1a: рендер 151 МБ банка идёт секунды — сразу показываем статус
            self._show_rebuild_status()
        # Правка F (v3.0.0): банк удалён кнопкой «Убрать банк» → откат на встроенный
        # синтез тем же путём, что и смена банка (set_user_bank(None) + сброс кэша).
        elif getattr(dlg, "bank_removed", False):
            if self.transport is not None:
                self._stop_playback()
            self.synth.set_user_bank(None)
            if self.transport is not None:
                self.transport.clear_cache()
            self._show_rebuild_status()
        if dlg.selected_device:
            dev_name, api_name, _sr = dlg.selected_device
            if dev_name != self.audio_cfg.get("device_name") or api_name != self.audio_cfg.get("hostapi"):
                if self.transport is not None:
                    self._stop_playback()
                self.audio_out.stop()  # страховка: старый OutputStream не должен остаться живым
                bs = int(self.audio_cfg.get("blocksize", 512))
                self.audio_out = AudioOut(device_name=dev_name, blocksize=bs, hostapi=api_name)
                self.storage.save_audio_settings(dev_name, api_name, self.audio_out.sample_rate, bs)
                self.audio_cfg = self.storage.load_audio_settings()
                if self.song_handle is not None:
                    self.song_handle.rebuild_for_samplerate(self.audio_out.sample_rate)
                    self._bind_song_to_ui()
                    if self.transport is not None:
                        self.transport.audio = self.audio_out
                        self.transport.clear_cache()
                if self.lang == "ru":
                    self.pos_lbl.setText("Устройство изменено — проверьте синхронизацию курсора")
                else:
                    self.pos_lbl.setText("Device changed — please re-check cursor sync")

    def _on_open_donate_dialog(self) -> None:
        import webbrowser

        donate_url = "https://donatepay.ru/don/1547978"
        msg = QMessageBox(self)
        msg.setWindowTitle("Support Guitar Practice Studio")
        msg.setIcon(QMessageBox.Information)
        msg.setTextFormat(Qt.RichText)
        msg.setTextInteractionFlags(Qt.TextBrowserInteraction)
        msg.setText(
            "<b>Спасибо, что пользуетесь Guitar Practice Studio!</b><br><br>"
            "Проект распространяется под GNU AGPL-3.0. Поддержать разработку можно через <b>DonatePay</b>:<br><br>"
            f"<a href='{donate_url}'>{donate_url}</a>"
        )
        btn_open = msg.addButton("Открыть DonatePay", QMessageBox.AcceptRole)
        btn_copy = msg.addButton("Скопировать URL", QMessageBox.ActionRole)
        msg.addButton("Закрыть", QMessageBox.RejectRole)
        msg.exec()

        clicked = msg.clickedButton()
        if clicked == btn_open:
            if not webbrowser.open(donate_url):
                QDesktopServices.openUrl(QUrl(donate_url))
        elif clicked == btn_copy:
            QApplication.clipboard().setText(donate_url)
            self.pos_lbl.setText(f"Скопировано: {donate_url}")

    def _on_open_tab(self) -> None:
        start_dir = self.storage.get_default_tabs_dir()
        path, _ = QFileDialog.getOpenFileName(
            self, self._safe_tr("open_tab", "Открыть таб…", "Open tab…"), start_dir, SUPPORTED_FILTER
        )
        if path:
            self.storage.set_default_tabs_dir(os.path.dirname(path))
            self._open_tab_path(path, keep_exercise=None)

    def _on_show_demos_menu(self) -> None:
        menu = QMenu(self)
        submenus: dict[str, QMenu] = {}
        for demo_id, category, title, bpm in DEMO_CATALOG:
            if category not in submenus:
                submenus[category] = menu.addMenu(icon("music", "#f5eee6", 15), category)
            act = submenus[category].addAction(f"{title} ({int(bpm)} BPM)")
            act.triggered.connect(lambda _=False, did=demo_id: self._load_builtin_demo(did))
        menu.exec(self.btn_demos.mapToGlobal(self.btn_demos.rect().bottomLeft()))

    def _load_builtin_demo(self, demo_id: str) -> None:
        if self.transport is not None:
            self._stop_playback()
            # C1: освобождаем буферы (синтезатор + MP3) до загрузки новой песни
            try:
                self.transport.release_buffers()
                self.transport.shutdown()
            except Exception:
                pass
        self.song_handle = create_builtin_demo_handle(demo_id, sample_rate=self.audio_out.sample_rate)
        self.current_tab_path = ""
        self._current_tab_sha256 = ""
        self.current_exercise = None
        self._pending_play = False
        self._step_mode_active = False
        self._pitch_hint_shown = False
        self.transport = Transport(
            self.song_handle,
            self.audio_out,
            self.synth,
            song_ref=f"demo_{demo_id}",
            storage_dir=self.storage.storage_dir,
            source_sha256="",
        )
        self.transport.set_sync_offset_ms(self.sync_offset_ms)
        song = self.song_handle.get_song()
        self._wire_transport_mp3()
        self._wire_transport_pitch()
        self.mixer_panel.set_tracks(song.tracks)
        self.active_track_idx = 0
        self.current_seg_idx = 0
        # B5.2.1: новая демо-песня — старая петля A-B больше не актуальна
        self._reset_loop_for_new_song(song)
        self._bind_song_to_ui()
        self._bg_status_text = self._safe_tr("ready_hint", "Готово", "Ready")
        self.transport.prepare_tracks_async(on_ready=lambda _err: None)
        QTimer.singleShot(250, self._poll_bg_status)

    def _reset_loop_for_new_song(self, song) -> None:
        """B5.2.1: новая песня — старая петля A-B больше не актуальна.

        Выключает петлю и ставит границы в безопасный диапазон новой песни.
        Пользовательскую настройку lead_in_bars НЕ трогаем — она сохраняется
        между песнями. Синхронизацию с Transport и виджетами петли выполняют
        _apply_transport_settings() и _sync_minimap_loop_visuals(), которые
        вызываются ниже из _bind_song_to_ui().
        """
        tracks = getattr(song, "tracks", None)
        total_measures = len(tracks[0].measures) if tracks else 0
        self.loop_active = False
        self.loop_m_start, self.loop_m_end = reset_loop_bounds(total_measures)

    # --- Привязка песни к UI ---

    def _bind_song_to_ui(self) -> None:
        if self.song_handle is None:
            return
        song = self.song_handle.get_song()
        self.song_bpm = self._get_measure_bpm(0)
        self.reference_bpm = self.song_bpm
        self.target_bpm = self.song_bpm
        self.title_lbl.setText(song.title or "Untitled")
        self.track_combo.blockSignals(True)
        self.track_combo.clear()
        for tr_obj in song.tracks:
            self.track_combo.addItem(f"{tr_obj.index + 1}. {tr_obj.name}")
        self.active_track_idx = min(self.active_track_idx, max(0, len(song.tracks) - 1))
        self.track_combo.setCurrentIndex(self.active_track_idx)
        self.track_combo.blockSignals(False)

        self.track_b_combo.blockSignals(True)
        self.track_b_combo.clear()
        self.track_b_combo.addItem("— Нет —" if self.lang == "ru" else "— None —", -1)
        for tr_obj in song.tracks:
            self.track_b_combo.addItem(f"{tr_obj.index + 1}. {tr_obj.name}", tr_obj.index)
        self._pick_default_track_b(song)
        self.track_b_combo.blockSignals(False)

        self._update_speed_label()
        self._refresh_track_view()
        self._apply_transport_settings()
        self._update_guitar_hud_idle()

    def _pick_default_track_b(self, song) -> None:
        if len(song.tracks) < 2:
            self.active_track_b_idx = None
            self.track_b_combo.setCurrentIndex(0)
            return
        role_a = (
            song.tracks[self.active_track_idx].instrument_role
            if 0 <= self.active_track_idx < len(song.tracks)
            else ""
        )
        chosen = None
        if role_a == "drums":
            for t in song.tracks:
                if t.index != self.active_track_idx and t.instrument_role != "drums":
                    chosen = t.index
                    break
        else:
            for t in song.tracks:
                if t.instrument_role == "drums":
                    chosen = t.index
                    break
            if chosen is None:
                for t in song.tracks:
                    if t.index != self.active_track_idx and t.instrument_role == "bass":
                        chosen = t.index
                        break
            if chosen is None:
                chosen = next((t.index for t in song.tracks if t.index != self.active_track_idx), None)
        if chosen is None:
            self.active_track_b_idx = None
            self.track_b_combo.setCurrentIndex(0)
        else:
            self.active_track_b_idx = chosen
            pos = self.track_b_combo.findData(chosen)
            self.track_b_combo.setCurrentIndex(pos if pos >= 0 else 0)

    def _on_track_b_changed(self, combo_idx: int) -> None:
        if self.song_handle is None:
            return
        val = self.track_b_combo.itemData(combo_idx)
        new_idx = int(val) if (val is not None and int(val) >= 0) else None
        if new_idx is not None and new_idx == self.active_track_idx:
            new_idx = None
            self.track_b_combo.blockSignals(True)
            self.track_b_combo.setCurrentIndex(0)
            self.track_b_combo.blockSignals(False)
        self.active_track_b_idx = new_idx
        self._refresh_track_b_view()

    # --- Обновление дорожек ---

    def _string_labels_for(self, track) -> list[str]:
        """Подписи струн дорожки: ударные — раскладка барабанов, остальные —
        реальный строй из track.tuning (пусто/меньше 4 струн → стандартный E-A-D-G-B-E)."""
        if getattr(track, "instrument_role", "") == "drums":
            return ["1 BD", "2 SD", "3 HH", "4 OH", "5 T1", "6 T2"]
        pc = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
        tuning: list[int] = []
        for v in (getattr(track, "tuning", ()) or ()):
            try:
                iv = int(v)
            except (TypeError, ValueError):
                continue
            if 12 <= iv <= 96:
                tuning.append(iv)
        if len(tuning) < 4:
            tuning = [64, 59, 55, 50, 45, 40]
        tuning = tuning[:7]
        return [f"{i + 1} {pc[midi % 12]}" for i, midi in enumerate(tuning)]

    def _refresh_track_view(self) -> None:
        if self.song_handle is None:
            return
        song = self.song_handle.get_song()
        if not song.tracks:
            return
        tr_obj = song.tracks[self.active_track_idx]
        self.segments, self.beat_offsets, self.sample_starts = track_to_view_segments(song, tr_obj)
        if self.segments:
            last_seg = self.segments[-1]
            self.total_beats = self.beat_offsets[-1] + last_seg.get("step_beats", last_seg["duration"])
        else:
            self.total_beats = 0.0
        # B5.3: секции песни (Intro/Verse/Chorus) — плашки над мини-картой, нормализованные по длительности
        self.minimap.set_song_data(
            self.segments,
            sections_to_minimap(song, tr_obj, self.segments, self.sample_starts),
            lang=self.lang,
        )
        # C3.4: сетка тактов для рисок и подписей «Т.N»/«B.N» на мини-карте
        measures = list(getattr(tr_obj, "measures", None) or [])
        try:
            self.minimap.set_measure_grid(
                [int(m.start_sample) for m in measures],
                [int(m.index) + 1 for m in measures],
                sample_rate=int(getattr(song, "sample_rate", 48000) or 48000),
            )
        except Exception:
            pass
        self.scrolltrack.set_string_labels(self._string_labels_for(tr_obj))
        if hasattr(self, "fretboard"):
            self.fretboard.set_tuning(tr_obj.tuning)
            # C3.2: отметка каподастра на грифе (0 = без каподастра)
            self.fretboard.set_capo(int(getattr(tr_obj, "capo", 0) or 0))
        self.scrolltrack.set_window([
            (self.beat_offsets[i], s["pos"], s["duration"], s.get("tech", {}))
            for i, s in enumerate(self.segments)
        ])
        self.scrolltrack.set_auto_zoom_enabled(True)
        self.zoom_pct = int(round(self.scrolltrack.zoom_factor * 100))
        self._render_at_segment(min(self.current_seg_idx, max(0, len(self.segments) - 1)))
        self._refresh_track_b_view()
        self._sync_minimap_loop_visuals()
        self._sync_sync_overlay_from_transport()
        self._update_tab_peak_envelope()
        self._rebuild_chord_timeline()

    def _apply_tab_edits(self, song) -> None:
        if not self.current_tab_path:
            return
        edits = self.tab_edit_store.load(self.current_tab_path)
        if not edits:
            return

        applied = 0
        skipped_sha = 0
        skipped_other = 0

        for e in edits:
            if e.source_sha256 and e.source_sha256 != self._current_tab_sha256:
                skipped_sha += 1
                continue
            try:
                if not (0 <= e.track < len(song.tracks)):
                    skipped_other += 1
                    continue
                tr = song.tracks[e.track]
                if not (0 <= e.measure < len(tr.measures)):
                    skipped_other += 1
                    continue
                m = tr.measures[e.measure]
                if not (0 <= e.beat < len(m.beats)):
                    skipped_other += 1
                    continue
                b = m.beats[e.beat]
                if not (0 <= e.note < len(b.notes)):
                    skipped_other += 1
                    continue
                n = b.notes[e.note]

                if int(n.string) != e.orig_string or int(n.fret) != e.orig_fret:
                    found = None
                    for b2 in m.beats:
                        for n2 in b2.notes:
                            if (
                                int(n2.start_sample) == e.start_sample
                                and int(n2.string) == e.orig_string
                                and int(n2.fret) == e.orig_fret
                            ):
                                found = n2
                                break
                        if found is not None:
                            break
                    if found is None:
                        skipped_other += 1
                        continue
                    n = found

                n.string = e.new_string
                n.fret = e.new_fret
                applied += 1
            except Exception:
                skipped_other += 1
                continue

        if applied or skipped_sha or skipped_other:
            if self.lang == "en":
                parts = []
                if applied:
                    parts.append(f"applied {applied}")
                if skipped_sha:
                    parts.append(f"version mismatch {skipped_sha}")
                if skipped_other:
                    parts.append(f"not found {skipped_other}")
                msg = "Tab edits: " + ", ".join(parts)
            else:
                parts = []
                if applied:
                    parts.append(f"применено {applied}")
                if skipped_sha:
                    parts.append(f"пропущено по версии {skipped_sha}")
                if skipped_other:
                    parts.append(f"не найдено {skipped_other}")
                msg = "Правки нот: " + ", ".join(parts)
            self._bg_status_text = msg
            print(msg)

    def _find_note_coords(self, song, track_idx: int, note_obj):
        if not (0 <= track_idx < len(song.tracks)):
            return None
        tr = song.tracks[track_idx]
        for mi, m in enumerate(tr.measures):
            for bi, b in enumerate(m.beats):
                for ni, n in enumerate(b.notes):
                    if n is note_obj:
                        return (track_idx, mi, bi, ni)
        return None

    def _on_edit_note_dialog(
        self, segments_list: list, seg_idx: int, string: int, fret: int, track_idx: int | None
    ) -> None:
        if self.song_handle is None or track_idx is None:
            return
        if not (0 <= seg_idx < len(segments_list)):
            return
        song = self.song_handle.get_song()
        seg = segments_list[seg_idx]
        note_refs = seg.get("note_refs", [])
        target_note = None
        for n in note_refs:
            if int(n.string) == int(string) and int(n.fret) == int(fret):
                target_note = n
                break
        if target_note is None:
            return
        coords = self._find_note_coords(song, track_idx, target_note)
        if coords is None:
            return
        ti, mi, bi, ni = coords

        orig_string = int(target_note.string)
        orig_fret = int(target_note.fret)
        start_sample = int(target_note.start_sample)

        new_string, ok1 = QInputDialog.getInt(self, "Струна", "Струна (1–6):", orig_string, 1, 6)
        if not ok1:
            return
        new_fret, ok2 = QInputDialog.getInt(self, "Лад", "Лад (0–24):", orig_fret, 0, 24)
        if not ok2:
            return

        target_note.string = new_string
        target_note.fret = new_fret

        edit = TabEdit(
            source_sha256=self._current_tab_sha256,
            track=ti,
            measure=mi,
            beat=bi,
            note=ni,
            orig_string=orig_string,
            orig_fret=orig_fret,
            new_string=new_string,
            new_fret=new_fret,
            start_sample=start_sample,
        )
        self.tab_edit_store.add(self.current_tab_path, edit)

        self._refresh_track_view()
        self._refresh_track_b_view()
        if self.transport is not None:
            self.transport.clear_cache()
            QTimer.singleShot(250, self._poll_bg_status)
        self.pos_lbl.setText(f"Нота изменена: струна {new_string}, лад {new_fret}")

    def _refresh_track_b_view(self) -> None:
        if self.song_handle is None:
            self.scrolltrack_b.setVisible(False)
            return
        song = self.song_handle.get_song()
        if self.active_track_b_idx is None or not (0 <= self.active_track_b_idx < len(song.tracks)):
            self.segments_b = []
            self.beat_offsets_b = []
            self.sample_starts_b = []
            self.scrolltrack_b.setVisible(False)
            if not self.guitar_mode:
                self.scrolltrack.setMinimumHeight(340)
            return

        tr_b = song.tracks[self.active_track_b_idx]
        self.segments_b, self.beat_offsets_b, self.sample_starts_b = track_to_view_segments(song, tr_b)
        self.current_seg_b_idx = 0

        self.scrolltrack_b.set_string_labels(self._string_labels_for(tr_b))

        self.scrolltrack_b.set_window([
            (self.beat_offsets_b[i], s["pos"], s["duration"], s.get("tech", {}))
            for i, s in enumerate(self.segments_b)
        ])
        if getattr(self.scrolltrack, "_auto_zoom_enabled", True):
            self.scrolltrack_b.set_auto_zoom_enabled(True)
            self.scrolltrack_b.set_auto_zoom_seconds(getattr(self.scrolltrack, "_auto_zoom_seconds", 5.0))
        else:
            self.scrolltrack_b.set_zoom(self.scrolltrack.zoom_factor)
        self.scrolltrack_b.set_position(self.scrolltrack.current_beat, self.scrolltrack.bpm, snap=True)
        self.scrolltrack_b.setVisible(not self.guitar_mode)
        if not self.guitar_mode:
            self.scrolltrack.setMinimumHeight(210)
            self.scrolltrack_b.setMinimumHeight(210)

    # --- Мини-карта / луп ---

    def _sync_minimap_loop_visuals(self) -> None:
        # Подсветка кнопок A/B
        for btn in (self.btn_loop_a, self.btn_loop_b):
            btn.setProperty("loopActive", bool(self.loop_active))
            btn.style().unpolish(btn)
            btn.style().polish(btn)

        if not self.segments:
            if hasattr(self.scrolltrack, "set_loop_zone"):
                self.scrolltrack.set_loop_zone(0.0, 0.0, False)
            if hasattr(self.scrolltrack_b, "set_loop_zone"):
                self.scrolltrack_b.set_loop_zone(0.0, 0.0, False)
            return

        if not self.loop_active:
            self.minimap.set_state(self.current_seg_idx, 0, None)
            self.loop_status_lbl.setText(self._safe_tr("loop_whole", "Вся композиция", "Whole song"))
            if hasattr(self.scrolltrack, "set_loop_zone"):
                self.scrolltrack.set_loop_zone(0.0, 0.0, False)
            if hasattr(self.scrolltrack_b, "set_loop_zone"):
                self.scrolltrack_b.set_loop_zone(0.0, 0.0, False)
            return

        s_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= self.loop_m_start), 0)
        e_idx = next(
            (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) > self.loop_m_end),
            len(self.segments),
        )
        self.minimap.set_state(self.current_seg_idx, s_idx, e_idx)

        # Подсветка зоны на дорожках (если метод поддержан виджетом)
        try:
            start_beat = self.beat_offsets[s_idx] if s_idx < len(self.beat_offsets) else 0.0
            end_beat = self.beat_offsets[e_idx] if e_idx < len(self.beat_offsets) else self.total_beats
            if hasattr(self.scrolltrack, "set_loop_zone"):
                self.scrolltrack.set_loop_zone(start_beat, end_beat, True)
            if hasattr(self.scrolltrack_b, "set_loop_zone"):
                self.scrolltrack_b.set_loop_zone(start_beat, end_beat, True)
        except Exception:
            pass

        bar_w = "Bars" if self.lang == "en" else "Такты"
        self.loop_status_lbl.setText(
            f"{bar_w} {self.loop_m_start + 1}–{self.loop_m_end + 1}{self._count_in_suffix()}"
        )

    def _on_minimap_loop_range(self, seg_a: int, seg_b: int) -> None:
        """B5.3: перетаскивание в теле мини-карты задаёт петлю A–B по тактам."""
        if not self.segments:
            return
        a = max(0, min(int(seg_a), len(self.segments) - 1))
        b = max(0, min(int(seg_b), len(self.segments) - 1))
        if b < a:
            a, b = b, a
        m_first = int(self.segments[a].get("measure_idx", 0))
        m_last = int(self.segments[b].get("measure_idx", 0))
        self.loop_m_start = m_first
        self.loop_m_end = max(m_first, m_last)
        self.loop_active = True
        self.reference_bpm = self._get_measure_bpm(self.loop_m_start)
        self._update_speed_label()
        self._sync_minimap_loop_visuals()
        self._apply_transport_settings()

    def _on_set_loop_a(self) -> None:
        if not self.segments:
            return
        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0)
        self.loop_m_start = cur_m
        if not self.loop_active or self.loop_m_end < cur_m:
            self.loop_m_end = min(self.segments[-1].get("measure_idx", 0), cur_m + 3)
        self.loop_active = True
        self.reference_bpm = self._get_measure_bpm(self.loop_m_start)
        self._update_speed_label()
        self._sync_minimap_loop_visuals()
        self._apply_transport_settings()

    def _on_set_loop_b(self) -> None:
        if not self.segments:
            return
        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0)
        if not self.loop_active:
            self.loop_m_start = max(0, cur_m - 3)
            self.loop_m_end = cur_m
        elif cur_m < self.loop_m_start:
            self.loop_m_end = self.loop_m_start
            self.loop_m_start = cur_m
        else:
            self.loop_m_end = cur_m
        self.loop_active = True
        self.reference_bpm = self._get_measure_bpm(self.loop_m_start)
        self._update_speed_label()
        self._sync_minimap_loop_visuals()
        self._apply_transport_settings()

    def _on_clear_loop(self) -> None:
        self.loop_active = False
        self.reference_bpm = self.song_bpm
        self._update_speed_label()
        self._sync_minimap_loop_visuals()
        self._apply_transport_settings()

    # --- Темп и WSOLA ---

    def _change_bpm(self, delta: int) -> None:
        self._set_bpm(self.target_bpm + delta)

    def _set_bpm(self, bpm_val: int) -> None:
        self.target_bpm = max(20, min(260, int(bpm_val)))
        self._update_speed_label()
        self._apply_transport_settings()
        self._maybe_show_pitch_hint()
        self._update_guitar_hud_idle()

    def _speed_text(self, eff_bpm: int, orig_bpm: int, song_bpm: int) -> str:
        pct = int(round((eff_bpm / float(max(20, orig_bpm))) * 100))
        base = f"{eff_bpm} / {song_bpm} BPM ({pct}%)"
        if pct != 100:
            eng = getattr(self.transport, "_last_stretch_engine", "none") if self.transport else "none"
            if eng == "wsola":
                base += " · WSOLA (тон сохранён)" if self.lang == "ru" else " · WSOLA (pitch preserved)"
            else:
                base += " · resample (тон изменён)" if self.lang == "ru" else " · resample (pitch changes)"
        return base

    def _update_speed_label(self) -> None:
        self.speed_lbl.setText(self._speed_text(self.target_bpm, self.reference_bpm, self.song_bpm))

    def _update_speed_tooltip(self) -> None:
        if self.lang == "ru":
            self.speed_lbl.setToolTip(
                "Замедление с сохранением тона (WSOLA) применяется только к петле ≤20 сек.\n"
                "Для всего трека используется быстрый resample — тон меняется.\n\n"
                "Как: [ A ] [ B ] выделить петлю → ½ или -5 → WSOLA."
            )
        else:
            self.speed_lbl.setToolTip(
                "Pitch-preserving slowdown (WSOLA) applies only to loops ≤20s.\n"
                "Full track uses fast resample — pitch changes.\n\n"
                "How: [ A ] [ B ] select loop → ½ or -5 → WSOLA."
            )

    def _loop_duration_sec(self) -> float:
        if not self.loop_active or not self.segments or self.song_handle is None:
            return 999.0
        try:
            song = self.song_handle.get_song()
            s_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= self.loop_m_start), 0)
            e_idx = next(
                (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) > self.loop_m_end),
                len(self.segments),
            )
            start_s = self.sample_starts[s_idx] if s_idx < len(self.sample_starts) else 0
            if e_idx < len(self.sample_starts):
                end_s = self.sample_starts[e_idx]
            else:
                end_s = song.total_samples()
            return max(0.0, (end_s - start_s) / float(song.sample_rate))
        except Exception:
            return 999.0

    def _maybe_show_pitch_hint(self) -> None:
        if self._pitch_hint_shown:
            return
        if abs(self.target_bpm - self.reference_bpm) < 1:
            return
        if self.loop_active and self._loop_duration_sec() <= 20.0:
            return
        self._pitch_hint_shown = True
        if self.lang == "ru":
            self.pos_lbl.setText(
                "Тон сохраняется только на петле ≤20 сек. Выделите петлю [A]...[B] для честного замедления."
            )
        else:
            self.pos_lbl.setText(
                "Pitch is preserved only on loop ≤20s. Select a loop [A]...[B] for pitch-preserving slowdown."
            )

    # --- Рендер и навигация ---

    def _render_at_segment(self, idx: int, preview_sound: bool = False) -> None:
        if not self.segments:
            return
        self.current_seg_idx = max(0, min(idx, len(self.segments) - 1))
        seg = self.segments[self.current_seg_idx]
        nxt = (
            []
            if self.guitar_mode
            else next(
                (
                    self.segments[j]["pos"]
                    for j in range(self.current_seg_idx + 1, len(self.segments))
                    if self.segments[j]["pos"]
                ),
                [],
            )
        )
        self._sync_minimap_loop_visuals()
        self.scrolltrack.show_paused(self.target_bpm, self.beat_offsets[self.current_seg_idx])
        if self.scrolltrack_b.isVisible():
            self.scrolltrack_b.show_paused(self.target_bpm, self.beat_offsets[self.current_seg_idx])
        self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))
        if preview_sound and self.transport and not self.transport.is_playing and self.sample_starts:
            s0 = self.sample_starts[self.current_seg_idx]
            dur = (
                (self.sample_starts[self.current_seg_idx + 1] - s0)
                if (self.current_seg_idx + 1) < len(self.sample_starts)
                else 20000
            )
            self.transport.preview_segment_notes(s0, dur)
        # v3.0.0: курсор и рамка видимого окна табов на мини-карте — синхронно с табами
        viewport = getattr(self, "_sync_minimap_tab_viewport", None)
        if callable(viewport):
            try:
                viewport()
            except Exception:
                pass
        self._update_guitar_hud_idle()
        # D3: карточка аккорда — для сегмента, куда перешли
        self._update_chord_view()

    def _jump_to_segment(self, idx: int) -> None:
        if not self.segments or self.transport is None:
            return
        idx = max(0, min(idx, len(self.segments) - 1))
        self._render_at_segment(idx, preview_sound=True)
        self.transport.seek_to_sample(self.sample_starts[idx])

    def _on_scrolltrack_seek(self, target_beat: float) -> None:
        if self.beat_offsets:
            idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - target_beat))
            self._jump_to_segment(idx)

    def _on_scrolltrack_b_seek(self, target_beat: float) -> None:
        if self.sample_starts_b:
            idx_b = min(range(len(self.sample_starts_b)), key=lambda i: abs(self.beat_offsets_b[i] - target_beat))
            if self.beat_offsets:
                idx_a = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - target_beat))
                self._jump_to_segment(idx_a)
            elif self.transport is not None:
                if self.transport.is_playing:
                    self._stop_playback()
                self.transport.seek_to_sample(self.sample_starts_b[idx_b])
                self.scrolltrack_b.show_paused(self.target_bpm, target_beat)
                self.scrolltrack.show_paused(self.target_bpm, target_beat)

    def _on_scrolltrack_note_clicked(self, beat: float, string: int, fret: int) -> None:
        idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - beat)) if self.beat_offsets else 0
        seg = self.segments[idx] if self.segments else {}
        tech = seg.get("tech", {}).get(f"{string}:{fret}", "")
        tech_txt = f" · {tech}" if tech else ""
        if self.lang == "en":
            self.pos_lbl.setText(f"Note: string {string}, fret {fret}{tech_txt}")
        else:
            self.pos_lbl.setText(f"Нота: струна {string}, лад {fret}{tech_txt}")

    def _on_scrolltrack_note_context_menu(self, beat: float, string: int, fret: int, global_pos) -> None:
        idx = min(range(len(self.beat_offsets)), key=lambda i: abs(self.beat_offsets[i] - beat)) if self.beat_offsets else 0
        seg = self.segments[idx] if self.segments else {}
        tech = seg.get("tech", {}).get(f"{string}:{fret}", "")
        tech_txt = f" · {tech}" if tech else ""

        menu = QMenu(self)
        a_edit = menu.addAction(icon("pencil", "#f5eee6", 15), "Изменить струну/лад…")
        a_edit.triggered.connect(lambda: self._on_edit_note_dialog(self.segments, idx, string, fret, self.active_track_idx))
        a_mark = menu.addAction(icon("flag", "#fbbf24", 15), "Пометить как сложное место")
        a_mark.triggered.connect(lambda: (self._jump_to_segment(idx), self._on_mark_hard_spot()))
        a_loop = menu.addAction(icon("repeat", "#f5eee6", 15), f"Залупить с такта {seg.get('measure_idx', 0) + 1}")
        a_loop.triggered.connect(lambda: (self._jump_to_segment(idx), self._on_set_loop_a()))
        menu.addSeparator()
        copy_txt = f"Струна {string}, лад {fret}{tech_txt}" if self.lang == "ru" else f"String {string}, fret {fret}{tech_txt}"
        a_copy = menu.addAction(icon("copy", "#f5eee6", 15), f"Скопировать: {copy_txt}")
        a_copy.triggered.connect(
            lambda: (QApplication.clipboard().setText(copy_txt), self.pos_lbl.setText(f"Скопировано: {copy_txt}"))
        )
        a_clear = menu.addAction(icon("x", "#f5eee6", 15), "Снять выделение")
        a_clear.triggered.connect(self.scrolltrack.clear_selection)
        menu.exec(global_pos)

    def _on_scrolltrack_b_note_context_menu(self, beat: float, string: int, fret: int, global_pos) -> None:
        idx = min(range(len(self.beat_offsets_b)), key=lambda i: abs(self.beat_offsets_b[i] - beat)) if self.beat_offsets_b else 0
        seg = self.segments_b[idx] if self.segments_b else {}
        menu = QMenu(self)
        a_edit = menu.addAction(icon("pencil", "#f5eee6", 15), "Изменить струну/лад…")
        a_edit.triggered.connect(
            lambda: self._on_edit_note_dialog(self.segments_b, idx, string, fret, self.active_track_b_idx)
        )
        a_loop = menu.addAction(icon("repeat", "#f5eee6", 15), f"Залупить с такта {seg.get('measure_idx', 0) + 1}")
        a_loop.triggered.connect(lambda: (self._on_scrolltrack_seek(beat), self._on_set_loop_a()))
        menu.addSeparator()
        copy_txt = f"Струна {string}, лад {fret}" if self.lang == "ru" else f"String {string}, fret {fret}"
        a_copy = menu.addAction(icon("copy", "#f5eee6", 15), f"Скопировать: {copy_txt}")
        a_copy.triggered.connect(
            lambda: (QApplication.clipboard().setText(copy_txt), self.pos_lbl.setText(f"Скопировано: {copy_txt}"))
        )
        a_clear = menu.addAction(icon("x", "#f5eee6", 15), "Снять выделение")
        a_clear.triggered.connect(self.scrolltrack_b.clear_selection)
        menu.exec(global_pos)

    def _step_measure(self, delta: int) -> None:
        if not self.segments:
            return
        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0)
        first_in_cur = next(
            (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) == cur_m),
            self.current_seg_idx,
        )
        if delta < 0:
            target_idx = (
                first_in_cur
                if self.current_seg_idx > first_in_cur
                else next(
                    (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) == max(0, cur_m - 1)),
                    0,
                )
            )
        else:
            target_idx = next(
                (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= cur_m + 1),
                len(self.segments) - 1,
            )
        self._jump_to_segment(target_idx)

    def _on_track_changed(self, idx: int) -> None:
        if idx >= 0:
            self.active_track_idx = idx
            if self.active_track_b_idx == idx:
                self.active_track_b_idx = None
                self.track_b_combo.blockSignals(True)
                self.track_b_combo.setCurrentIndex(0)
                self.track_b_combo.blockSignals(False)
            self._refresh_track_view()
            if self.transport is not None:
                self.transport.target_track_idx = idx
                self.transport.audio.set_track_gains(self.transport._compute_effective_gains())

    # --- Step-режим ---

    def _on_step_play(self) -> None:
        if self.transport is None or not self.segments:
            return
        if self.transport.is_playing:
            self._stop_playback()
            return
        if not self.transport.is_ready:
            # Правка P1a: тот же статус подготовки, что и у основной кнопки Play
            self._pending_play = True
            self._bg_preparing = True
            self._bg_status_text = self._safe_tr(
                "status_preparing_audio", "Подготовка звука…", "Preparing audio…"
            )
            self.pos_lbl.setText(self._bg_status_text)
            QTimer.singleShot(250, self._poll_bg_status)
            return

        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0)
        self.loop_active = True
        self.loop_m_start = cur_m
        self.loop_m_end = cur_m
        self.reference_bpm = self._get_measure_bpm(cur_m)
        self._update_speed_label()
        self._sync_minimap_loop_visuals()

        self._step_mode_active = False
        self._on_toggle_play()

        self._step_mode_active = True
        self._step_start_measure = cur_m
        self._step_loops_at_start = 0

        if self.lang == "ru":
            self.pos_lbl.setText(f"Шаг: такт {cur_m + 1}")
        else:
            self.pos_lbl.setText(f"Step: bar {cur_m + 1}")

    # --- Play/Stop ---

    # --- v3.0.1: запись входа (AudioIn) в WAV ---

    def _record_default_name(self) -> str:
        base = ""
        try:
            if self.current_tab_path:
                base = os.path.splitext(os.path.basename(self.current_tab_path))[0]
        except Exception:
            base = ""
        if not base:
            base = "gps"
        suffix = self._safe_tr("record_default_name_suffix", "_recording", "_recording")
        return f"{base}{suffix}.wav"

    def _record_button_text(self, recording: bool) -> str:
        """Текст кнопки записи: в компактном/узком транспорте — только иконка (место)."""
        if str(getattr(self, "_dock_mode", "full") or "full") in ("compact", "narrow"):
            return ""
        if recording:
            return self._safe_tr("record_button_stop", "Стоп", "Stop")
        return self._safe_tr("record_button_start", "Записать", "Record")

    def _set_record_button_visual(self, recording: bool) -> None:
        """Кнопка записи: «Записать» (красный кружок) ↔ «Стоп» (красный квадрат)."""
        btn = getattr(self, "btn_record", None)
        if btn is None:
            return
        if recording:
            btn.setText(self._record_button_text(True))
            btn.setIcon(icon("square", "#fb7185", 16))
            btn.setToolTip(self._safe_tr("record_button_stop", "Стоп", "Stop"))
        else:
            btn.setText(self._record_button_text(False))
            btn.setIcon(icon("circle", "#fb7185", 16))
            btn.setToolTip(self._safe_tr("record_button_start", "Записать", "Record"))
        btn.setIconSize(QSize(16, 16))
        btn.setStyle(btn.style())
        lbl = getattr(self, "record_lbl", None)
        if lbl is not None:
            if recording:
                lbl.setVisible(True)
            else:
                lbl.setText("")
                lbl.setVisible(False)
        self._record_sec_shown = -1
        try:
            self._sync_ui_timer()
        except Exception:
            pass

    def _update_record_ui(self, now: float) -> None:
        """Таймер записи «● MM:SS» — по мастер-тикеру 60 Гц (текст меняется раз в секунду)."""
        rec = getattr(self, "_recorder", None)
        lbl = getattr(self, "record_lbl", None)
        if rec is None or lbl is None or not rec.is_recording():
            return
        sec = int(rec.elapsed_seconds())
        if sec == getattr(self, "_record_sec_shown", -1):
            return
        self._record_sec_shown = sec
        mm, ss = divmod(max(0, sec), 60)
        tpl = self._safe_tr("record_timer_format", "{mm}:{ss}", "{mm}:{ss}")
        lbl.setText("● " + tpl.format(mm=f"{mm:02d}", ss=f"{ss:02d}"))

    def _on_record_toggle(self) -> None:
        """v3.0.1: «Записать» / «Стоп» — запись микрофона (AudioIn) в WAV (PCM16, 48 кГц)."""
        rec = getattr(self, "_recorder", None)
        if rec is None:
            return
        title = self._safe_tr("record_dialog_title", "Запись", "Record")
        no_input_txt = self._safe_tr(
            "record_error_no_input",
            "Микрофон не настроен. Откройте настройки → Вход (AudioIn / микрофон).",
            "Microphone is not configured. Open Settings → Input (AudioIn / microphone).",
        )
        write_err_txt = self._safe_tr(
            "record_error_write", "Не удалось записать файл", "Could not write the file"
        )
        if rec.is_recording():
            path = rec.stop()
            self._set_record_button_visual(False)
            ai = getattr(self, "audio_in", None)
            if (
                path
                and ai is not None
                and getattr(self, "_record_started_input", False)
                and not getattr(self, "feedback_enabled", False)
            ):
                try:
                    ai.stop()
                except Exception:
                    pass
            self._record_started_input = False
            if path:
                dur = rec.duration_seconds()
                tpl = self._safe_tr(
                    "record_saved", "Запись сохранена: {path} ({duration} с)",
                    "Recording saved: {path} ({duration} s)",
                )
                QMessageBox.information(self, title, tpl.format(path=path, duration=f"{dur:.1f}"))
            else:
                QMessageBox.warning(self, title, write_err_txt)
            return

        ai = getattr(self, "audio_in", None)
        if ai is None:
            QMessageBox.warning(self, title, no_input_txt)
            return
        was_running = bool(getattr(ai, "is_running", False))
        if not was_running:
            try:
                ai.start()
            except Exception:
                pass
        if not getattr(ai, "is_running", False):
            QMessageBox.warning(self, title, no_input_txt)
            return
        path, _sel = QFileDialog.getSaveFileName(
            self,
            title,
            self._record_default_name(),
            self._safe_tr("record_file_filter_wav", "WAV (*.wav)", "WAV (*.wav)"),
        )
        if not path:
            return
        if not str(path).lower().endswith(".wav"):
            path = str(path) + ".wav"
        if not rec.start(path):
            QMessageBox.warning(self, title, write_err_txt)
            return
        self._record_started_input = not was_running
        self._set_record_button_visual(True)

    # --- v3.0.1: MIDI-вход (CC 64 → play/pause, Note On 60 → stop) ---

    def _open_midi_from_settings(self) -> bool:
        """Открывает MIDI-порт по настройкам (тихо: ошибка — в консоль, не в модальное окно)."""
        try:
            self._midi_settings = self.storage.load_midi_settings()
        except Exception:
            self._midi_settings = getattr(self, "_midi_settings", {}) or {}
        mi = getattr(self, "_midi_input", None)
        if mi is None:
            return False
        try:
            mi.close_device()
        except Exception:
            pass
        cfg = self._midi_settings or {}
        if not cfg.get("enabled"):
            return False
        device = str(cfg.get("device") or "").strip()
        if not device:
            return False
        try:
            return bool(mi.open_device(device))
        except Exception:
            return False

    def _on_midi_message(self, msg_type: str, channel: int, data1: int, data2: int) -> None:
        """MIDI-сообщение → действие (маппинг из settings.json, по умолчанию CC64/Note 60)."""
        mapping = (getattr(self, "_midi_settings", None) or {}).get("mapping")
        action = match_action(msg_type, channel, data1, data2, mapping)
        if action == "play_pause":
            self._on_toggle_play()
        elif action == "stop":
            self._stop_playback()

    def _on_toggle_play(self) -> None:
        if self.transport is None:
            return
        # E2 (v3.0.0): Wait Mode, таймаут — Play продолжает воспроизведение
        if getattr(self.transport, "waiting", False) and getattr(self, "_wait_prompt", False):
            self._wait_prompt = False
            try:
                self.transport.resume_from_wait()
            except Exception:
                pass
            self._arm_next_wait_point()
            self._update_mix_summary()
            return
        if self.transport.is_playing:
            self._stop_playback()
        else:
            # Правка P1a: Play во время пересборки (смена SF2-банка, петли, темпа)
            # больше не «глотается» молча: показываем статус и стартуем сами,
            # когда транспорт станет готов (см. _poll_bg_status).
            can_play, gate_msg = self._play_gate()
            if not can_play:
                if gate_msg:
                    self.pos_lbl.setText(gate_msg)
                if not gate_msg:
                    return
                if gate_msg.startswith("Ошибка") or gate_msg.startswith("Error"):
                    return
                self._pending_play = True
                self._bg_preparing = True
                self._bg_status_text = gate_msg
                QTimer.singleShot(250, self._poll_bg_status)
                return
            self._apply_transport_settings()
            cur_b = self.beat_offsets[self.current_seg_idx] if self.beat_offsets else 0.0
            self.scrolltrack.set_position(cur_b, self.target_bpm, snap=True)
            if self.scrolltrack_b.isVisible():
                self.scrolltrack_b.set_position(cur_b, self.target_bpm, snap=True)
            self.transport.play()
            is_playing = self.transport.is_playing
            self._play_ui_active = is_playing
            self._set_play_button_visual(is_playing)
            if is_playing:
                self.perf.begin(time.perf_counter())
            self._sync_ui_timer()

    def _stop_playback(self) -> None:
        self._pending_play = False
        self._play_ui_active = False
        was_step = self._step_mode_active
        self._step_mode_active = False

        self.scrolltrack.stop()
        if self.scrolltrack_b.isVisible():
            self.scrolltrack_b.stop()
        if self.transport is not None:
            # Инвариант: остановка всегда закрывает аудиопоток (stop() идемпотентен),
            # даже если трек уже доиграл сам и is_playing успел стать False.
            self.transport.stop()

        if was_step and self.loop_active:
            self.loop_active = False
            self.reference_bpm = self.song_bpm
            self._update_speed_label()
            self._sync_minimap_loop_visuals()

        self._set_play_button_visual(False)
        self._update_guitar_hud_idle()
        self.perf.idle()
        self._sync_ui_timer()

    # --- Единый тикер 60 Гц и кадры анимаций (B5.2) ---

    def _can_tick_ui(self) -> bool:
        """Окно видимо и не свёрнуто — только тогда крутим 60 Гц."""
        return self.isVisible() and not self.isMinimized()

    def _sync_ui_timer(self) -> None:
        """Единственное место старта/останова мастер-тикера: пауза, нет анимаций, окно скрыто."""
        if not hasattr(self, "fretboard"):
            return
        playing = self.transport is not None and self.transport.is_playing
        rec = getattr(self, "_recorder", None)
        recording = bool(rec is not None and rec.is_recording())
        need = playing or self.fretboard.has_active_animation() or recording
        if need and self._can_tick_ui():
            if not self._ui_timer.isActive():
                self._ui_timer.start()
        elif self._ui_timer.isActive():
            self._ui_timer.stop()

    def _ensure_anim_ticker(self) -> None:
        """Вызывается по сигналу animationRequested из виджетов."""
        self._sync_ui_timer()

    def _advance_frame_and_perf(self, now: float) -> None:
        """Кадр анимации виджета + статистика времени paintEvent в замер."""
        self.fretboard.advance_frame(now)
        self.perf.tick(now, self.fretboard.take_paint_stats())

    def _on_window_restored(self) -> None:
        """Принудительный repaint после возврата окна из свёрнутого/скрытого состояния."""
        if not hasattr(self, "fretboard"):
            return
        self.fretboard.force_repaint()
        self.scrolltrack.repaint()
        if self.scrolltrack_b.isVisible():
            self.scrolltrack_b.repaint()
        self._sync_ui_timer()

    # --- Режим фокуса (B5.5): скрыть нижний док, не уничтожая виджеты ---

    def _handle_focus_hotkey(self, key: int, auto_repeat: bool) -> bool:
        """B5.5: F11 — вход/выход режима фокуса; Esc — выход только из активного фокуса."""
        ctrl = getattr(self, "focus_ctrl", None) or FocusController(self)
        return ctrl.handle_hotkey(key, auto_repeat)

    def _toggle_focus_mode(self) -> None:
        ctrl = getattr(self, "focus_ctrl", None) or FocusController(self)
        ctrl.toggle()

    def _exit_focus_mode(self) -> bool:
        """Возвращает True, если режим фокуса был активен и выключен."""
        ctrl = getattr(self, "focus_ctrl", None) or FocusController(self)
        return ctrl.exit()

    def _set_focus_mode(self, enabled: bool) -> None:
        """C2 (вариант A): транспорт остаётся, скрываются мини-карта и карточки.

        Виджеты и layout не пересоздаются (только setVisible), геометрия и состояние
        окна (normal/maximized) не меняются — поэтому режим одинаково корректен
        на 1366×768 и 1920×1080. При выходе видимость возвращается по текущему ui_mode.
        Логика — в FocusController.
        """
        ctrl = getattr(self, "focus_ctrl", None) or FocusController(self)
        ctrl.set_enabled(enabled)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            if self.isMinimized() or not self.isVisible():
                self._sync_ui_timer()
            else:
                self._on_window_restored()

    # --- v3.0.1: адаптивный нижний док (транспорт) ---

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._update_bottom_dock_mode()

    def _update_bottom_dock_mode(self) -> None:
        """Выбирает режим транспорта по ширине окна (логические px).

        ≥ DOCK_COMPACT_WIDTH — «full» (как раньше), < DOCK_COMPACT_WIDTH — «compact»,
        < DOCK_NARROW_WIDTH — «narrow». Только setVisible/отступы/минимумы,
        виджеты не пересоздаются.
        """
        if getattr(self, "bottom_dock", None) is None:
            return
        width = int(self.width())
        if width < self.DOCK_NARROW_WIDTH:
            mode = "narrow"
        elif width < self.DOCK_COMPACT_WIDTH:
            mode = "compact"
        else:
            mode = "full"
        self._apply_bottom_dock_mode(mode)

    def _apply_bottom_dock_mode(self, mode: str) -> None:
        """Применяет режим транспорта: отступы, зазоры, ширины, видимость кнопок."""
        if mode == getattr(self, "_dock_mode", None):
            return
        self._dock_mode = mode
        compact = mode in ("compact", "narrow")
        narrow = mode == "narrow"

        dock_lay = getattr(self, "_dock_layout", None)
        if dock_lay is not None:
            dock_lay.setContentsMargins(*((4, 4, 4, 4) if compact else (10, 6, 10, 6)))
            dock_lay.setSpacing(4 if compact else 10)
        for lay in getattr(self, "_dock_card_layouts", ()):
            lay.setContentsMargins(
                *((3, 3, 3, 3) if narrow else ((4, 4, 4, 4) if compact else (8, 6, 8, 6)))
            )
            lay.setSpacing(2 if compact else 4)
        for row in getattr(self, "_dock_row_layouts", ()):
            row.setSpacing(2 if narrow else (3 if compact else 5))

        # Второстепенные кнопки: в компактном — «в начало», «½», «Ориг.»
        for btn in getattr(self, "_dock_secondary", ()):
            btn.setVisible(not compact)
        # В узком — ещё «Чистый проход» (Loop A/B, «Весь трек», темп и Play остаются)
        for btn in getattr(self, "_dock_secondary_narrow", ()):
            btn.setVisible(not narrow)

        # Длинные подписи не должны раздувать минимальную ширину карточек
        pos = getattr(self, "pos_lbl", None)
        if pos is not None:
            pos.setSizePolicy(
                QSizePolicy.Ignored if compact else QSizePolicy.Preferred,
                QSizePolicy.Preferred,
            )
        speed = getattr(self, "speed_lbl", None)
        if speed is not None:
            speed.setMinimumWidth(96 if narrow else (120 if compact else 165))
        # v3.0.1: кнопка записи в компактном/узком режиме — только иконка (экономия ширины)
        try:
            rec = getattr(self, "_recorder", None)
            self._set_record_button_visual(bool(rec is not None and rec.is_recording()))
        except Exception:
            pass
        try:
            self.bottom_dock.updateGeometry()
        except Exception:
            pass

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._on_window_restored()
        # v3.0.1: экран приветствия — один раз за запуск, когда окно уже показано
        if not getattr(self, "_onboarding_checked", False):
            self._onboarding_checked = True
            QTimer.singleShot(0, self._maybe_show_onboarding)

    # --- v3.0.1: онбординг (экран приветствия при первом запуске) ---

    def _maybe_show_onboarding(self, force: bool = False) -> bool:
        """Показывает экран приветствия, если он ещё не пройден (или force=True).

        Диалог window-modal без вложенного event loop: open() + сигнал finished
        (_on_onboarding_finished сохраняет флаг onboarding_done). Закрытие по «Начать»
        с отмеченным чекбоксом «Больше не показывать» → onboarding_done = True;
        чекбокс снят → False (покажем при следующем запуске); Esc/крестик флаг не
        меняет. Возвращает True, если диалог был показан.
        """
        if getattr(self, "_onboarding_open", False):
            return False
        if not force:
            try:
                if self.storage.load_onboarding_done():
                    return False
            except Exception:
                pass
        try:
            dlg = OnboardingDialog(lang=self.lang, parent=self)
        except Exception:
            return False
        self._onboarding_open = True
        self._onboarding_dialog = dlg
        try:
            dlg.finished.connect(self._on_onboarding_finished)
            dlg.open()
        except Exception:
            self._onboarding_open = False
            self._onboarding_dialog = None
            return False
        return True

    def _on_onboarding_finished(self, result: int) -> None:
        """Закрытие экрана приветствия: «Начать» (Accepted) → сохранить onboarding_done."""
        dlg = getattr(self, "_onboarding_dialog", None)
        self._onboarding_dialog = None
        self._onboarding_open = False
        if dlg is not None and int(result) == int(QDialog.Accepted):
            try:
                self.storage.save_onboarding_done(bool(dlg.dont_ask_checked()))
            except Exception:
                pass
        if dlg is not None:
            try:
                dlg.deleteLater()
            except Exception:
                pass

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_ui_timer()

    def _on_ui_tick(self) -> None:
        now = time.perf_counter()
        # v3.0.1: таймер записи входа (● MM:SS) — по тому же мастер-тикеру 60 Гц
        self._update_record_ui(now)
        if self.transport is None or not self.transport.is_playing:
            # Холостой тик (идут только анимации): _stop_playback только если UI ещё в режиме Play
            if self._play_ui_active:
                self._stop_playback()
            self.fretboard.advance_frame(now)
            self._sync_ui_timer()
            return
        cur_m = self.segments[self.current_seg_idx].get("measure_idx", 0) if self.segments else 0
        local_orig_bpm = self._get_measure_bpm(cur_m)
        eff_bpm = int(round(local_orig_bpm * self.transport.current_speed_factor))
        pct = int(round((eff_bpm / float(max(20, local_orig_bpm))) * 100))
        spd_txt = self._speed_text(eff_bpm, local_orig_bpm, self.song_bpm)
        if self.speed_lbl.text() != spd_txt:
            self.speed_lbl.setText(spd_txt)

        if self.guitar_mode:
            hud_txt = f"{eff_bpm} / {self.song_bpm} BPM ({pct}%) · Pass {self.transport.session.loops_run + 1}"
            if self.hud_tempo_lbl.text() != hud_txt:
                self.hud_tempo_lbl.setText(hud_txt)

        if self.listen_play_mode and not self.transport.is_in_preroll:
            pass_num = self.transport.session.loops_run
            if pass_num != self._last_listen_play_pass:
                self._last_listen_play_pass = pass_num
                is_listen = (pass_num % 2) == 0
                self.transport.set_target_gain(1.0 if is_listen else 0.30)

        if self.transport.is_in_preroll:
            base_beat = self.beat_offsets[self.current_seg_idx] if self.beat_offsets else 0.0
            offset_beats = self.transport.preroll_beat_offset
            lead_beat = base_beat + offset_beats
            self.scrolltrack.set_position(lead_beat, eff_bpm, snap=False)
            if self.scrolltrack_b.isVisible():
                self.scrolltrack_b.set_position(lead_beat, eff_bpm, snap=False)
            hud_name = self._safe_tr("count_in_hud", "Отсчёт", "Count-in")
            if self.transport.count_in_visual_pulse:
                # B5.4: > 180 BPM — мягкий пульс ●/○ вместо мелькающих цифр
                pre_txt = f"{hud_name} {pulse_glyph(offset_beats, self.transport.count_in_pulse_beats)}"
            else:
                beats_left = max(1, int(abs(offset_beats)) + 1)
                pre_txt = f"{hud_name}: {beats_left}…"
            if self.pos_lbl.text() != pre_txt:
                self.pos_lbl.setText(pre_txt)
            self._advance_frame_and_perf(now)
            return

        pos = self.transport.visual_sample_pos
        idx, beat = sample_to_segment_and_beat(pos, self.sample_starts, self.beat_offsets, self.segments)
        changed = idx != self.current_seg_idx
        self.current_seg_idx = idx
        self.scrolltrack.set_position(beat, eff_bpm, snap=False)
        if self.scrolltrack_b.isVisible():
            self.scrolltrack_b.set_position(beat, eff_bpm, snap=False)
        # D3: аккорд меняется вместе с позицией (дёшево: сравнение name+frets)
        self._update_chord_view(pos)

        if self._step_mode_active and self.transport is not None:
            if self.transport.session.loops_run > self._step_loops_at_start:
                self._stop_playback()
                self._step_mode_active = False
                self.loop_active = False
                next_m = self._step_start_measure + 1
                next_idx = next(
                    (i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= next_m),
                    len(self.segments) - 1,
                )
                self._jump_to_segment(next_idx)
                if self.lang == "ru":
                    self.pos_lbl.setText(f"Готово. Следующий: такт {next_m + 1}")
                else:
                    self.pos_lbl.setText(f"Done. Next: bar {next_m + 1}")
                self._advance_frame_and_perf(now)
                return

        if changed and 0 <= idx < len(self.segments):
            if not self.guitar_mode:
                self._sync_minimap_loop_visuals()
            seg = self.segments[idx]
            nxt = (
                []
                if self.guitar_mode
                else next(
                    (
                        self.segments[j]["pos"]
                        for j in range(idx + 1, len(self.segments))
                        if self.segments[j]["pos"]
                    ),
                    [],
                )
            )
            self.fretboard.render(seg["pos"], preview=nxt, techs=seg.get("tech", {}))
            pos_txt = (
                f"Bar {seg.get('measure_idx', 0) + 1} · Loops: {self.transport.session.loops_run}"
                if self.lang == "en"
                else f"Такт {seg.get('measure_idx', 0) + 1} · Кругов: {self.transport.session.loops_run}"
            )
            if self.pos_lbl.text() != pos_txt:
                self.pos_lbl.setText(pos_txt)

        # v3.0.0 (Фаза 3): метка текущей позиции на дорожках пиков Tab/MP3
        if getattr(self, "sync_edit_mode", False):
            self._sync_minimap_playhead(now)

        self._advance_frame_and_perf(now)

    def _on_clean_pass(self) -> None:
        if self.transport is None:
            return
        self.transport.clean_passes_streak = getattr(self.transport, "clean_passes_streak", 0) + 1
        if self.transport.clean_passes_streak >= 2:
            self.transport.clean_passes_streak = 0
            self.transport.restarts_count = 0
            new_bpm = min(self.reference_bpm, self.target_bpm + 5)
            self._set_bpm(new_bpm)
            if self.current_exercise is not None:
                self.current_exercise.local_bpm = new_bpm
                self.current_exercise = self.ex_store.save_exercise(self.current_exercise)
                self._refresh_resume_button()
            self.pos_lbl.setText(f"+5 BPM -> {new_bpm} BPM!")
        else:
            self.pos_lbl.setText("1/2 clean pass" if self.lang == "en" else "Чистый проход 1/2")
        clean_txt = self._safe_tr("btn_clean", "Чисто", "Clean")
        self.btn_clean_pass.setText(f"{clean_txt} ({self.transport.clean_passes_streak}/2)")

    def _on_retry_pass(self) -> None:
        if self.transport is None or not self.segments:
            return
        self.transport.clean_passes_streak = 0
        self.transport.restarts_count = getattr(self.transport, "restarts_count", 0) + 1
        clean_txt = self._safe_tr("btn_clean", "Чисто", "Clean")
        self.btn_clean_pass.setText(f"{clean_txt} (0/2)")
        start_m = (
            self.loop_m_start
            if self.loop_active
            else self.segments[self.current_seg_idx].get("measure_idx", 0)
        )
        seg_idx = next((i for i, s in enumerate(self.segments) if s.get("measure_idx", 0) >= start_m), 0)
        self._jump_to_segment(seg_idx)

    def _on_mark_hard_spot(self) -> None:
        if self.segments:
            self.minimap.mark_error(self.current_seg_idx)

    # --- E2 (v3.0.0): Feedback Mode — обратная связь от реальной игры ---

    def _feedback_position_provider(self) -> int:
        """Текущая позиция Song в сэмплах (конец анализируемого окна)."""
        t = getattr(self, "transport", None)
        if t is None:
            return 0
        try:
            return int(t.audible_sample_pos)
        except Exception:
            return 0

    def _feedback_expected_provider(self, start_sample: int, end_sample: int):
        """Эталон для окна [start_sample, end_sample): ноты активной дорожки табулатуры."""
        handle = getattr(self, "song_handle", None)
        if handle is None:
            return []
        try:
            song = handle.get_song()
        except Exception:
            return []
        try:
            events = expected_from_song(
                song,
                int(getattr(self, "active_track_idx", 0) or 0),
                int(start_sample),
                int(end_sample),
                sample_rate=int(getattr(song, "sample_rate", 48000) or 48000),
            )
        except Exception:
            events = []
        self._feedback_expected = events
        self._feedback_window = (int(start_sample), int(end_sample))
        return events

    def _save_feedback_settings(self) -> None:
        try:
            self.storage.save_feedback_settings(
                self.feedback_mode,
                self.feedback_tolerance_ms,
                self.feedback_chunk_seconds,
                wait_mode=bool(getattr(self, "wait_mode", False)),
                wait_timeout_sec=float(getattr(self, "wait_timeout_sec", 5.0)),
            )
        except Exception:
            pass

    def _set_feedback_overlays(self, enabled: bool) -> None:
        for w in (
            getattr(self, "scrolltrack", None),
            getattr(self, "scrolltrack_b", None),
            getattr(self, "fretboard", None),
        ):
            if w is None:
                continue
            try:
                w.set_feedback_enabled(enabled)
                if not enabled:
                    w.clear_feedback_results()
            except Exception:
                pass
        scale = getattr(self, "feedback_scale", None)
        if scale is not None:
            try:
                scale.setVisible(enabled)
                if not enabled:
                    scale.clear()
            except Exception:
                pass

    def _on_feedback_toggled(self, checked: bool) -> None:
        """Вкл/выкл Feedback Mode: анализатор + оверлеи + шкала."""
        enabled = bool(checked)
        self.feedback_enabled = enabled
        fb = getattr(self, "feedback", None)
        if fb is not None:
            try:
                fb.set_chunk_seconds(self.feedback_chunk_seconds)
                fb.set_mode(self.feedback_mode)
                fb.set_tolerance_ms(self.feedback_tolerance_ms)
                fb.set_enabled(enabled)
            except Exception:
                pass
        self._set_feedback_overlays(enabled)
        timer = getattr(self, "_feedback_timer", None)
        if timer is not None:
            try:
                if enabled:
                    timer.start()
                else:
                    timer.stop()
            except Exception:
                pass
        if enabled and fb is not None and not getattr(fb, "available", True):
            try:
                self.pos_lbl.setText(
                    "Feedback: librosa недоступна (light-профиль)"
                    if self.lang == "ru"
                    else "Feedback: librosa not available (light profile)"
                )
            except Exception:
                pass
        self._save_feedback_settings()

    def _on_feedback_mode_selected(self, mode: str) -> None:
        self.feedback_mode = mode if mode in ("auto", "mono", "chord") else "auto"
        fb = getattr(self, "feedback", None)
        if fb is not None:
            try:
                fb.set_mode(self.feedback_mode)
            except Exception:
                pass
        self._save_feedback_settings()

    def _on_feedback_tolerance_selected(self, ms: int) -> None:
        try:
            self.feedback_tolerance_ms = max(10, min(300, int(ms)))
        except (TypeError, ValueError):
            self.feedback_tolerance_ms = 50
        fb = getattr(self, "feedback", None)
        if fb is not None:
            try:
                fb.set_tolerance_ms(self.feedback_tolerance_ms)
            except Exception:
                pass
        scale = getattr(self, "feedback_scale", None)
        if scale is not None:
            try:
                scale.set_tolerance(int(self.feedback_tolerance_ms))
            except Exception:
                pass
        self._save_feedback_settings()

    def _on_feedback_chunk_selected(self, sec: int) -> None:
        try:
            val = min((2.0, 4.0, 8.0), key=lambda c: abs(c - float(sec)))
        except (TypeError, ValueError):
            val = 2.0
        self.feedback_chunk_seconds = float(val)
        fb = getattr(self, "feedback", None)
        if fb is not None:
            try:
                fb.set_chunk_seconds(self.feedback_chunk_seconds)
            except Exception:
                pass
        self._save_feedback_settings()

    def _feedback_attach_beats(self, comps) -> None:
        """Привязка результатов сравнения к дорожке: sample → beat (видимое окно)."""
        try:
            win_start = int(self._feedback_window[0]) if self._feedback_window else 0
        except Exception:
            win_start = 0
        starts = getattr(self, "sample_starts", None) or []
        offsets = getattr(self, "beat_offsets", None) or []
        segs = getattr(self, "segments", None) or []
        for c in comps:
            try:
                sample_abs = win_start + int(getattr(c, "sample", 0) or 0)
                if starts and segs:
                    _idx, beat = sample_to_segment_and_beat(sample_abs, starts, offsets, segs)
                    c.beat = float(beat)
                else:
                    c.beat = 0.0
            except Exception:
                c.beat = 0.0

    def _on_feedback_tick(self) -> None:
        """Раз в 500 мс: результаты анализа → шкала, оверлей табов, кольца грифа."""
        if not getattr(self, "feedback_enabled", False):
            return
        fb = getattr(self, "feedback", None)
        if fb is None:
            return
        try:
            results = fb.poll()
        except Exception:
            return
        if not results:
            return
        last = results[-1]
        comps = list(getattr(last, "comparisons", None) or [])
        self._feedback_attach_beats(comps)
        st = getattr(self, "scrolltrack", None)
        if st is not None:
            try:
                st.set_feedback_results(comps)
            except Exception:
                pass
        fbw = getattr(self, "fretboard", None)
        if fbw is not None:
            try:
                fbw.set_feedback_results(comps)
            except Exception:
                pass
        scale = getattr(self, "feedback_scale", None)
        if scale is not None:
            devs = [
                float(c.deviation_ms)
                for c in comps
                if str(getattr(c, "status", "")) in ("early", "ok", "late")
            ]
            if devs:
                scale.set_deviation(sum(devs) / float(len(devs)))
            if comps:
                ok_n = sum(1 for c in comps if str(getattr(c, "status", "")) == "ok")
                scale.set_precision(ok_n / float(len(comps)))

    # --- E2 (v3.0.0): Wait Mode — пошаговый режим (музыка ждёт правильную ноту) ---

    def _wait_expected_at(self, sample):
        """Ожидаемая нота в точке ожидания (первое событие эталона от sample)."""
        handle = getattr(self, "song_handle", None)
        if handle is None or sample is None:
            return None
        try:
            song = handle.get_song()
            sr = int(getattr(song, "sample_rate", 48000) or 48000)
            s = int(sample)
            events = expected_from_song(
                song,
                int(getattr(self, "active_track_idx", 0) or 0),
                s,
                s + int(0.5 * sr),
                sample_rate=sr,
            )
            return events[0] if events else None
        except Exception:
            return None

    def _arm_next_wait_point(self) -> None:
        """Поставить следующую точку ожидания (ближайшая нота после текущей позиции)."""
        t = getattr(self, "transport", None)
        if t is None or not getattr(self, "wait_mode", False):
            return
        handle = getattr(self, "song_handle", None)
        if handle is None:
            return
        try:
            song = handle.get_song()
            sr = int(getattr(song, "sample_rate", 48000) or 48000)
            start = int(t.audible_sample_pos) + 1
            events = expected_from_song(
                song,
                int(getattr(self, "active_track_idx", 0) or 0),
                start,
                start + sr * 4,
                sample_rate=sr,
            )
            if not events:
                t.clear_wait_point()
                return
            t.set_wait_point(start + int(events[0].sample))
        except Exception:
            pass

    def _on_wait_correct(self) -> None:
        """Callback WaitGuard (из фонового потока): сыграна нужная нота — только флаг."""
        self._wait_correct = True

    def _on_wait_timeout(self) -> None:
        """Callback WaitGuard (из фонового потока): таймаут — только флаг."""
        self._wait_timed_out = True

    def _highlight_wait_note(self, expected, wait_sample) -> None:
        """Подсветить «следующую ноту» (жёлтая рамка на табах, жёлтое кольцо на грифе)."""
        if expected is None:
            return
        try:
            abs_sample = int(wait_sample) + int(getattr(expected, "sample", 0) or 0)
            self._wait_note_abs = abs_sample
            starts = getattr(self, "sample_starts", None) or []
            offsets = getattr(self, "beat_offsets", None) or []
            segs = getattr(self, "segments", None) or []
            beat = 0.0
            if starts and segs:
                _idx, beat = sample_to_segment_and_beat(abs_sample, starts, offsets, segs)
            st = int(getattr(expected, "string", 0) or 0)
            fr = int(getattr(expected, "fret", 0) or 0)
            if st:
                for w in (getattr(self, "scrolltrack", None), getattr(self, "scrolltrack_b", None)):
                    if w is not None:
                        try:
                            w.set_wait_note(beat, st, fr)
                        except Exception:
                            pass
                fbw = getattr(self, "fretboard", None)
                if fbw is not None:
                    try:
                        fbw.set_wait_note(st, fr)
                    except Exception:
                        pass
        except Exception:
            pass

    def _clear_wait_ui(self) -> None:
        self._wait_note_abs = None
        for w in (
            getattr(self, "scrolltrack", None),
            getattr(self, "scrolltrack_b", None),
            getattr(self, "fretboard", None),
        ):
            if w is None:
                continue
            try:
                w.clear_wait_note()
            except Exception:
                pass

    def _on_wait_tick(self) -> None:
        """Wait Mode: достигли точки → ждём ноту (WaitGuard); сыграл → продолжаем."""
        if not (getattr(self, "wait_mode", False) and getattr(self, "feedback_enabled", False)):
            return
        t = getattr(self, "transport", None)
        if t is None:
            return
        guard = getattr(self, "wait_guard", None)
        try:
            waiting = bool(t.waiting)
        except Exception:
            waiting = False
        if waiting:
            if not self._wait_active and not self._wait_prompt:
                exp = self._wait_expected_at(t.wait_sample)
                self._wait_correct = False
                self._wait_timed_out = False
                started = False
                if guard is not None and exp is not None:
                    try:
                        guard.set_timeout(self.wait_timeout_sec)
                        started = guard.start(exp)
                    except Exception:
                        started = False
                self._wait_active = True
                self._wait_prompt = not started
                self._highlight_wait_note(exp, t.wait_sample)
                self._update_mix_summary()
            if self._wait_correct:
                self._wait_correct = False
                if guard is not None:
                    try:
                        guard.stop()
                    except Exception:
                        pass
                try:
                    t.resume_from_wait()
                except Exception:
                    pass
                self._wait_active = False
                self._wait_prompt = False
                self._clear_wait_ui()
                self._arm_next_wait_point()
                self._update_mix_summary()
            elif self._wait_timed_out:
                self._wait_timed_out = False
                if guard is not None:
                    try:
                        guard.stop()
                    except Exception:
                        pass
                # Таймаут: подсказка «Нажмите Play, чтобы продолжить» (Play продолжит)
                self._wait_active = False
                self._wait_prompt = True
                self._update_mix_summary()
        else:
            if self._wait_active or self._wait_prompt:
                if guard is not None:
                    try:
                        guard.stop()
                    except Exception:
                        pass
                self._wait_active = False
                self._wait_prompt = False
                self._clear_wait_ui()
                self._update_mix_summary()
            # Играем, а точки ожидания ещё нет — ставим следующую ноту
            if getattr(t, "is_playing", False) and t.wait_sample is None:
                self._arm_next_wait_point()

    def _on_wait_mode_toggled(self, checked: bool) -> None:
        """Тумблер Wait Mode: работает только при включённом Feedback Mode."""
        enabled = bool(checked)
        if enabled and not getattr(self, "feedback_enabled", False):
            self.wait_mode = False
            try:
                self.warn_lbl.setText(
                    self._safe_tr(
                        "wait_need_feedback", "Сначала включите Feedback Mode", "Enable Feedback Mode first"
                    )
                )
                self.warn_banner.setVisible(True)
            except Exception:
                pass
            return
        self.wait_mode = enabled
        t = getattr(self, "transport", None)
        if t is not None:
            try:
                t.set_wait_mode(enabled)
                if not enabled:
                    t.clear_wait_point()
            except Exception:
                pass
        guard = getattr(self, "wait_guard", None)
        if not enabled:
            if guard is not None:
                try:
                    guard.stop()
                except Exception:
                    pass
            self._wait_active = False
            self._wait_prompt = False
            self._clear_wait_ui()
        timer = getattr(self, "_wait_timer", None)
        if timer is not None:
            try:
                if enabled:
                    timer.start()
                else:
                    timer.stop()
            except Exception:
                pass
        if enabled:
            self._arm_next_wait_point()
        self._save_feedback_settings()
        self._update_mix_summary()

    def _on_wait_timeout_selected(self, sec: int) -> None:
        try:
            val = min((3.0, 5.0, 10.0), key=lambda c: abs(c - float(sec)))
        except (TypeError, ValueError):
            val = 5.0
        self.wait_timeout_sec = float(val)
        guard = getattr(self, "wait_guard", None)
        if guard is not None:
            try:
                guard.set_timeout(self.wait_timeout_sec)
            except Exception:
                pass
        self._save_feedback_settings()

    def closeEvent(self, event) -> None:
        self._stop_scrub()
        self._stop_playback()
        # E1/E2 (v3.0.0): закрытие окна — гасим анализатор Feedback Mode и захват входа
        guard = getattr(self, "wait_guard", None)
        if guard is not None:
            try:
                guard.stop()
            except Exception:
                pass
        wait_timer = getattr(self, "_wait_timer", None)
        if wait_timer is not None:
            try:
                wait_timer.stop()
            except Exception:
                pass
        fb = getattr(self, "feedback", None)
        if fb is not None:
            try:
                fb.shutdown()
            except Exception:
                pass
        audio_in = getattr(self, "audio_in", None)
        if audio_in is not None:
            try:
                audio_in.shutdown()
            except Exception:
                pass
        # v3.0.1: закрытие окна — отменяем незавершённую запись (без «битого» WAV)
        rec = getattr(self, "_recorder", None)
        if rec is not None:
            try:
                rec.cancel()
            except Exception:
                pass
        # v3.0.1: закрытие окна — отпускаем MIDI-порт
        midi_in = getattr(self, "_midi_input", None)
        if midi_in is not None:
            try:
                midi_in.close_device()
            except Exception:
                pass
        self.perf.flush()
        if self.transport is not None:
            self.storage.save_practice_session(self.transport.session)
        super().closeEvent(event)