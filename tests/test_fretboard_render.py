"""Ревизия отрисовки грифа (P2): объём струн, приглушённые лады, локальная подсветка.

Проверяется без экрана (offscreen):
  * в _paint_scene / _paint_string_halos нет конструкторов QPen/QBrush/QColor/
    QFont/QLinearGradient/QRadialGradient — только кэшированные объекты;
  * струны: кэш перьев, толщина растёт от 1-й к 6-й, неактивная струна темнее
    лада (лады приглушены, сетка — фон), но светлее прежнего графита;
  * активная струна светится ЛОКАЛЬНО: около звучащей ноты пиксели светлеют
    заметно сильнее, чем на дальнем конце той же струны (нет сплошной полосы);
  * дерево: вертикальный градиент (сверху светлее → снизу темнее) + виньетка;
  * рендер/грабер не падают, статистика кадров собирается.
"""

import inspect
import os
import sys
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtGui import QLinearGradient
from PySide6.QtWidgets import QApplication

from ui.widgets.fretboard_widget import FretboardWidget, _FretboardScene

_app = QApplication.instance() or QApplication([])


class FretboardRenderRevisionTests(unittest.TestCase):
    def _widget(self):
        w = FretboardWidget()
        w.resize(900, 130)
        return w

    def test_paint_scene_has_no_qt_constructors(self):
        banned = ("QPen(", "QBrush(", "QColor(", "QFont(", "QLinearGradient(", "QRadialGradient(")
        src = inspect.getsource(_FretboardScene._paint_scene)
        src_halo = inspect.getsource(_FretboardScene._paint_string_halos)
        for name in banned:
            self.assertNotIn(name, src, f"_paint_scene не должен создавать {name}")
            self.assertNotIn(name, src_halo, f"_paint_string_halos не должен создавать {name}")

    def test_string_pens_cached_and_proportional(self):
        w = self._widget()
        lws = w._string_lws
        self.assertEqual(len(lws), 6)
        for i in range(len(lws) - 1):
            self.assertLess(lws[i], lws[i + 1], "6-я струна толще 1-й (пропорционально)")
        self.assertEqual(len(w._string_base_pens), 6)
        self.assertEqual(len(w._string_top_pens), 6)
        self.assertEqual(len(w._string_wood_pens), 6)
        self.assertEqual(len(w._string_lit_pens), 6)
        for i, pen in enumerate(w._string_base_pens):
            self.assertAlmostEqual(pen.widthF(), lws[i], places=6)
        w.deleteLater()

    def test_frets_are_thinner_and_dimmer_than_strings(self):
        w = self._widget()
        fret = w._pen_fret_metal.color()
        self.assertLess(fret.lightness(), 190, "лады не белые (приглушены)")
        self.assertLess(
            w._c_string_metal.lightness(), fret.lightness(), "струны не ярче ладов"
        )
        self.assertLess(
            w._pen_fret_metal.widthF(), min(w._string_lws), "лады тоньше самой тонкой струны"
        )
        self.assertLess(w._pen_fret_shadow.widthF(), 2.2, "тень лада тонкая")
        w.deleteLater()

    def test_active_string_glow_is_local(self):
        w = self._widget()
        # Кадр без активных нот
        w.render([])
        w.grab()
        img_idle = w.grab().toImage()

        # Кадр с активной нотой на 2-й струне, 3-й лад
        w.render([(2, 3)])
        img_active = w.grab().toImage()

        mx = w._fret_x(3 - 0.5)
        my = w._string_y(2, mx)
        # Точка «около ноты»: на 10 px ниже струны — вне капсулы (r≈8), но внутри ореола (ry≈12)
        near_x = int(mx)
        near_y = int(my + 10.0)
        # Дальний конец той же струны — там ореола быть не должно
        far_x = int(w.width() - 40)
        far_y = int(w._string_y(2, far_x) + 10.0)

        near_gain = img_active.pixelColor(near_x, near_y).lightness() - img_idle.pixelColor(
            near_x, near_y
        ).lightness()
        far_gain = img_active.pixelColor(far_x, far_y).lightness() - img_idle.pixelColor(
            far_x, far_y
        ).lightness()
        self.assertGreater(near_gain, 0, "около ноты появляется ореол")
        self.assertGreater(
            near_gain,
            far_gain + 5,
            "подсветка локальная: у ноты светлее, чем на дальнем конце струны",
        )
        w.deleteLater()

    def test_wood_gradient_top_lighter_bottom_darker(self):
        w = self._widget()
        self.assertIsInstance(w._wood_grad, QLinearGradient)
        stops = w._wood_grad.stops()
        self.assertGreaterEqual(len(stops), 2)
        top_color = stops[0][1] if isinstance(stops[0], (tuple, list)) else stops[0].color()
        bot_color = stops[-1][1] if isinstance(stops[-1], (tuple, list)) else stops[-1].color()
        self.assertGreater(
            top_color.lightness(),
            bot_color.lightness(),
            "накладка: сверху светлее, снизу темнее",
        )
        self.assertIsInstance(w._wood_vignette_brush.gradient(), QLinearGradient)
        w.deleteLater()

    def test_render_with_afterglow_capo_and_stats(self):
        w = self._widget()
        w.set_capo(2)
        w.render([(2, 3)])
        w.render([(4, 5)])  # (2,3) уходит в afterglow
        self.assertEqual(w._afterglow, [(2, 3)])
        pix = w.grab()
        self.assertFalse(pix.isNull())
        n, total, mx = w.take_paint_stats()
        self.assertGreaterEqual(n, 1)
        self.assertGreater(total, 0.0)
        self.assertGreaterEqual(mx, 0.0)
        w.advance_frame(time.perf_counter() + 0.5)
        self.assertFalse(w.has_active_animation())
        w.deleteLater()


if __name__ == "__main__":
    unittest.main()
