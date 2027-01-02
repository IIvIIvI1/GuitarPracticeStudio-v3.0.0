"""v3.0.1: тесты HiDPI-политики (дробный масштаб Windows 125 % / 150 % / 175 %).

Реальный дисплей не нужен: проверяется, что main.py выставляет
HighDpiScaleFactorRoundingPolicy.PassThrough ДО создания QApplication,
что SVG-иконки рисуются с 2× запасом и что виджеты не масштабируют DPR вручную
(Qt сам умножает логические пиксели на devicePixelRatio).
"""

import inspect
import os
import subprocess
import sys
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication

from ui import icons

_app = QApplication.instance() or QApplication([])


class HiDpiPolicyTests(unittest.TestCase):
    def test_main_sets_passthrough_before_qapplication(self):
        with open(os.path.join(ROOT, "main.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("setHighDpiScaleFactorRoundingPolicy", src)
        self.assertIn("HighDpiScaleFactorRoundingPolicy.PassThrough", src)
        self.assertLess(
            src.index("apply_hidpi_policy()"),
            src.index("QApplication(sys.argv)"),
            "политика округления задаётся ДО создания QApplication",
        )

    def test_apply_hidpi_policy_gives_passthrough_in_fresh_process(self):
        code = (
            "import sys; sys.path.insert(0, r'" + ROOT + "');"
            "import main;"
            "main.apply_hidpi_policy();"
            "from PySide6.QtGui import QGuiApplication;"
            "print(QGuiApplication.highDpiScaleFactorRoundingPolicy().name)"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, cwd=ROOT
        )
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
        self.assertEqual(lines[-1:], ["PassThrough"], proc.stderr[-400:])

    def test_icons_render_from_2x_source(self):
        src = inspect.getsource(icons.icon.__wrapped__)
        self.assertIn("size * 2", src, "SVG рисуется с 2× запасом, а не 1:1")
        self.assertIn("setDevicePixelRatio(2.0)", src, "pixmap помечен как 2× (логический size)")
        ico = icons.icon("play", "#f5eee6", 16)
        self.assertTrue(ico.availableSizes(), "иконка собрана из pixmap")

    def test_widgets_do_not_scale_dpr_manually(self):
        for rel in ("ui/widgets/minimap_widget.py", "ui/widgets/fretboard_widget.py"):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
                src = fh.read()
            self.assertNotIn(
                "devicePixelRatio",
                src,
                f"{rel}: Qt сам умножает логические пиксели на DPR — ручное масштабирование даст 2×",
            )


if __name__ == "__main__":
    unittest.main()
