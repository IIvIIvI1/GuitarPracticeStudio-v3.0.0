"""v3.0.1 (светофор исполнения): 3-зонная шкала, жёлтый early/late, зелёное/жёлтое кольцо.

Проверяется без реального рендера (offscreen): константы цветов, зоны отклонения,
подпись у точки-маркера и отсутствие конструкторов Qt в paintEvent шкалы.
"""

import inspect
import os
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from ui.widgets.feedback_scale_widget import FeedbackScaleWidget
from ui.widgets.fretboard_widget import FretboardWidget
from ui.widgets.scroll_track_widget import ScrollTrackWidget

_app = QApplication.instance() or QApplication([])


class _Res:
    """Заглушка ComparisonResult: только поля, которые читают виджеты."""

    def __init__(self, status, string=1, fret=3, deviation_ms=0.0):
        self.status = status
        self.string = string
        self.fret = fret
        self.deviation_ms = deviation_ms


class FeedbackScaleZonesTests(unittest.TestCase):
    def setUp(self):
        self.w = FeedbackScaleWidget()
        self.w.resize(400, 56)
        self.w.set_tolerance(60)   # зелёная ≤ 30, жёлтая 30..60, красная > 60

    def test_three_zones_and_colors(self):
        cases = ((10.0, "ok", "#10b981"), (-25.0, "ok", "#10b981"),
                 (45.0, "warn", "#f59e0b"), (-45.0, "warn", "#f59e0b"),
                 (120.0, "err", "#fb7185"), (-120.0, "err", "#fb7185"))
        for dev, zone, color in cases:
            self.w.set_deviation(dev)
            self.assertEqual(self.w._zone_key(), zone, f"зона для {dev} мс")
            self.assertEqual(self.w._zone_color().name(), color, f"цвет зоны для {dev} мс")
        self.w.clear()
        self.assertEqual(self.w._zone_key(), "", "без данных зоны нет")

    def test_marker_label_format(self):
        self.w.set_deviation(-20)
        self.assertEqual(self.w._marker_label(), "−20 мс · раньше")
        self.w.set_deviation(15)
        self.assertEqual(self.w._marker_label(), "+15 мс · позже")
        self.w.set_deviation(0)
        self.assertEqual(self.w._marker_label(), "0 мс · точно")
        self.w.set_language("en")
        self.w.set_deviation(-20)
        self.assertEqual(self.w._marker_label(), "−20 ms · early")
        self.w.clear()
        self.assertEqual(self.w._marker_label(), "", "без данных подписи нет")

    def test_status_word_colored_by_zone(self):
        self.w.set_deviation(10)
        self.assertEqual(self.w._status_word()[1].name(), "#10b981")
        self.w.set_deviation(-45)   # в допуске → слово «Точно», но зона жёлтая
        self.assertEqual(self.w._status_word()[1].name(), "#f59e0b")
        self.w.set_deviation(-120)
        word, color = self.w._status_word()
        self.assertEqual(color.name(), "#fb7185")
        self.assertIn("Раньше", word)

    def test_marker_is_dot_and_paint_has_no_qt_constructors(self):
        src = inspect.getsource(FeedbackScaleWidget.paintEvent)
        for banned in ("QColor(", "QPen(", "QBrush(", "QFont(", "QLinearGradient(", "QRadialGradient("):
            self.assertNotIn(banned, src, f"paintEvent не должен создавать {banned}")
        self.assertIn("drawEllipse", src, "маркер — точка, а не черта")
        for zone_brush in ("_br_zone_ok", "_br_zone_warn", "_br_zone_err"):
            self.assertIn(zone_brush, src, f"в paintEvent есть зона {zone_brush}")
        self.assertIn("_marker_label()", src, "подпись у точки рисуется в paintEvent")

    def test_renders_without_errors_in_each_zone(self):
        pix = QPixmap(400, 56)
        for dev in (-120.0, -45.0, 0.0, 45.0, 120.0, None):
            self.w.set_deviation(dev)
            self.w.render(pix)

    def test_fixed_height_fits_three_rows(self):
        self.assertGreaterEqual(self.w.minimumHeight(), 50, "верхняя строка + полоса + подпись + зоны")


class ScrollTrackFeedbackColorsTests(unittest.TestCase):
    def test_early_and_late_are_yellow(self):
        w = ScrollTrackWidget()
        self.assertEqual(w._pen_fb_early.color().name(), "#f59e0b")
        self.assertEqual(w._pen_fb_late.color().name(), "#f59e0b")
        self.assertEqual(w._brush_fb_early.color().name(), "#f59e0b")
        self.assertEqual(w._brush_fb_late.color().name(), "#f59e0b")
        self.assertEqual(w._c_fb_warn.name(), "#f59e0b")

    def test_other_statuses_unchanged(self):
        w = ScrollTrackWidget()
        self.assertEqual(w._pen_fb_ok.color().name(), "#10b981")
        self.assertEqual(w._pen_fb_cross.color().name(), "#fb7185")
        self.assertEqual(w._pen_fb_missed.color().name(), "#7a6f65")


class FretboardFeedbackRingsTests(unittest.TestCase):
    def _widget(self):
        w = FretboardWidget()
        w.resize(900, 130)
        w.set_feedback_enabled(True)
        return w

    def test_ring_pens_cover_all_statuses(self):
        w = self._widget()
        self.assertEqual(w._pen_fb_ok.color().name(), "#10b981")
        self.assertEqual(w._pen_fb_warn.color().name(), "#f59e0b")
        self.assertEqual(w._pen_fb_wrong.color().name(), "#fb7185")
        self.assertEqual(w._pen_fb_missed.color().name(), "#7a6f65")
        self.assertEqual(w._fb_pens["ok"].color().name(), "#10b981")
        self.assertEqual(w._fb_pens["early"].color().name(), "#f59e0b")
        self.assertEqual(w._fb_pens["late"].color().name(), "#f59e0b")

    def test_results_accept_ok_and_early_late(self):
        w = self._widget()
        w.set_feedback_results([
            _Res("ok", 1, 3), _Res("early", 2, 5), _Res("late", 3, 7),
            _Res("wrong_note", 4, 2), _Res("missed", 5, 0), _Res("unknown", 6, 1),
        ])
        statuses = [st for _s, _f, st in w._fb_rings]
        self.assertEqual(statuses, ["ok", "early", "late", "wrong_note", "missed"],
                         "ok/early/late теперь тоже дают кольцо; неизвестный статус игнорируется")

    def test_ring_limit_is_still_24(self):
        w = self._widget()
        w.set_feedback_results([_Res("ok", 1 + (i % 6), 1 + i) for i in range(30)])
        self.assertEqual(len(w._fb_rings), 24, "лимит 24 кольца сохранён")


if __name__ == "__main__":
    unittest.main()

