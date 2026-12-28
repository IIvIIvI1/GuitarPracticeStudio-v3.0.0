"""v3.0.0: контроллеры MainWindow (разбиение монолита ui/main_window.py, 2.4).

MainWindow остаётся оркестратором: держит контроллеры полями и делегирует им
работу. Имена и поведение методов MainWindow сохранены — внешний код и
существующие тесты продолжают вызывать их напрямую.
"""

from ui.controllers.count_in_controller import CountInController
from ui.controllers.focus_controller import FocusController
from ui.controllers.menu_controller import MenuController
from ui.controllers.sync_controller import SyncController

__all__ = [
    "CountInController",
    "FocusController",
    "MenuController",
    "SyncController",
]
