"""v3.0.1: экран приветствия при первом запуске (онбординг — один экран).

Показывается один раз (флаг onboarding_done в settings.json): что за программа,
три режима («Разбор» / «Синхронизация» / «Тренировка») с одной строкой описания,
подсказка про Ctrl+1/2/3, кнопка «Начать» и чекбокс «Больше не показывать».
Закрывается по «Начать», по Esc и крестиком в заголовке. Модальный (window-modal),
но без вложенного event loop — MainWindow вызывает open() и слушает finished.

Правило 8: кастомного paintEvent нет — только стандартные виджеты и QSS палитры,
поэтому Qt-конструкторов в кадре не создаётся.
"""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
)

from ui.i18n import tr
from ui.icons import icon

ONBOARDING_QSS = """
QDialog {
    background-color: #12100e;
}
QLabel#OnbTitle {
    color: #f5eee6;
    font-size: 19px;
    font-weight: bold;
}
QLabel#OnbIntro {
    color: #b9b0a5;
    font-size: 13px;
}
QFrame#OnbCard {
    background-color: #1a1613;
    border: 1px solid #2a231e;
    border-radius: 10px;
}
QLabel#OnbModeName {
    color: #f5eee6;
    font-size: 13px;
    font-weight: bold;
}
QLabel#OnbModeDesc {
    color: #9c9186;
    font-size: 12px;
}
QLabel#OnbHint {
    color: #9c9186;
    font-size: 12px;
}
QPushButton#OnbStart {
    background-color: #10b981;
    color: #041f14;
    font-size: 14px;
    font-weight: bold;
    border: none;
    border-radius: 8px;
    padding: 10px 24px;
}
QPushButton#OnbStart:hover {
    background-color: #15cf90;
}
QCheckBox {
    color: #9c9186;
    font-size: 12px;
}
"""

# (иконка, ключ названия, ru-название, en-название, ключ описания, ru-описание, en-описание)
_MODE_ROWS = (
    (
        "book-open", "mode_analysis", "Разбор", "Analysis",
        "onboarding_mode_analysis_desc",
        "Разбор: чистый экран для табов и грифа",
        "Analysis: a clean screen for tabs and fretboard",
    ),
    (
        "music", "mode_sync", "Синхронизация", "Sync",
        "onboarding_mode_sync_desc",
        "Синхронизация MP3: привязка минусовки к табу",
        "MP3 sync: bind the backing track to the tab",
    ),
    (
        "mic", "mode_training", "Тренировка", "Training",
        "onboarding_mode_training_desc",
        "Тренировка: анализ игры, шкала, Wait Mode",
        "Training: playing analysis, feedback scale, Wait Mode",
    ),
)


class OnboardingDialog(QDialog):
    """Одноэкранное приветствие: что за программа, три режима, кнопка «Начать»."""

    def __init__(self, lang: str = "ru", parent=None) -> None:
        super().__init__(parent)
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self.setWindowTitle(self._tr("onboarding_window_title", "Приветствие", "Welcome"))
        self.setModal(True)
        self.setFixedSize(560, 420)
        self.setStyleSheet(ONBOARDING_QSS)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)

        title = QLabel(
            self._tr(
                "onboarding_title",
                "Добро пожаловать в Guitar Practice Studio",
                "Welcome to Guitar Practice Studio",
            )
        )
        title.setObjectName("OnbTitle")
        lay.addWidget(title)

        intro = QLabel(
            self._tr(
                "onboarding_intro",
                "Тренажёр для гитары: табы и гриф на одном экране, минусовка "
                "синхронизируется с табом, а в тренировке программа слушает вашу игру "
                "и показывает, где вы спешите или отстаёте.",
                "A guitar practice studio: tabs and fretboard on one screen, the backing "
                "track is synced to the tab, and training mode listens to your playing "
                "and shows where you rush or lag.",
            )
        )
        intro.setObjectName("OnbIntro")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        for ico_name, name_key, name_ru, name_en, desc_key, desc_ru, desc_en in _MODE_ROWS:
            card = QFrame()
            card.setObjectName("OnbCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 8, 12, 8)
            row.setSpacing(10)

            ico_lbl = QLabel()
            ico_lbl.setFixedSize(24, 24)
            ico_lbl.setPixmap(icon(ico_name, "#10b981", 20).pixmap(QSize(20, 20)))
            row.addWidget(ico_lbl, 0, Qt.AlignTop)

            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(1)
            name_lbl = QLabel(self._tr(name_key, name_ru, name_en))
            name_lbl.setObjectName("OnbModeName")
            desc_lbl = QLabel(self._tr(desc_key, desc_ru, desc_en))
            desc_lbl.setObjectName("OnbModeDesc")
            desc_lbl.setWordWrap(True)
            col.addWidget(name_lbl)
            col.addWidget(desc_lbl)
            row.addLayout(col, 1)
            lay.addWidget(card)

        hint = QLabel(
            self._tr(
                "onboarding_hint",
                "Режимы переключаются кнопками в шапке или Ctrl+1/2/3",
                "Switch modes with the header buttons or Ctrl+1/2/3",
            )
        )
        hint.setObjectName("OnbHint")
        lay.addWidget(hint)
        lay.addStretch(1)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self._dont_ask = QCheckBox(
            self._tr("onboarding_dont_ask", "Больше не показывать", "Don't show again")
        )
        self._dont_ask.setChecked(True)
        bottom.addWidget(self._dont_ask)
        bottom.addStretch(1)
        self._btn_start = QPushButton(
            self._tr("onboarding_start_btn", "Начать", "Get started")
        )
        self._btn_start.setObjectName("OnbStart")
        self._btn_start.setFocusPolicy(Qt.NoFocus)
        self._btn_start.clicked.connect(self.accept)
        bottom.addWidget(self._btn_start)
        lay.addLayout(bottom)

    def _tr(self, key: str, ru: str, en: str) -> str:
        tpl = tr(self._lang, key)
        if not tpl or tpl == key or tpl.startswith(key):
            tpl = en if self._lang == "en" else ru
        return tpl

    # --- API для MainWindow и тестов ---

    def dont_ask_checked(self) -> bool:
        """Отмечен ли чекбокс «Больше не показывать» (по умолчанию — да)."""
        return bool(self._dont_ask.isChecked())

    def set_dont_ask(self, checked: bool) -> None:
        self._dont_ask.setChecked(bool(checked))
