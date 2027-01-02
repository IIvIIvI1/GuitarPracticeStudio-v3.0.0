"""v3.0.1: диалог «Экспортировать в WAV…» (петля A-B или вся песня).

Маленький QDialog в палитре проекта: выбор «Петля A-B» / «Вся песня», строка
инфо (скорость · транспонирование · длительность), выбор файла (QFileDialog с
фильтром WAV), кнопки «Экспортировать» / «Отмена». Кастомного paintEvent нет —
только стандартные виджеты и QSS.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
)

from ui.i18n import tr

EXPORT_QSS = """
QDialog {
    background-color: #12100e;
}
QLabel#ExpTitle {
    color: #f5eee6;
    font-size: 15px;
    font-weight: bold;
}
QLabel#ExpInfo {
    color: #9c9186;
    font-size: 12px;
}
QRadioButton {
    color: #f5eee6;
    font-size: 13px;
}
QLineEdit {
    background-color: #151210;
    color: #f5eee6;
    border: 1px solid #2a231e;
    border-radius: 6px;
    padding: 5px 8px;
}
QPushButton#ExpStart {
    background-color: #10b981;
    color: #041f14;
    font-weight: bold;
    border: none;
    border-radius: 8px;
    padding: 8px 18px;
}
QPushButton#ExpStart:disabled {
    background-color: #2a231e;
    color: #7a6f65;
}
"""


class ExportAudioDialog(QDialog):
    """Выбор «петля A-B / вся песня» + путь WAV. Результат — selected_mode()/selected_path()."""

    def __init__(
        self,
        loop_available: bool = False,
        info_provider=None,
        suggested_name: str = "gps_export.wav",
        lang: str = "ru",
        parent=None,
    ) -> None:
        super().__init__(parent)
        self._lang = "en" if str(lang or "").strip().lower().startswith("en") else "ru"
        self._info_provider = info_provider
        self._suggested = str(suggested_name or "gps_export.wav")
        self._loop_available = bool(loop_available)
        self.setWindowTitle(self._tr("export_dialog_title", "Экспорт в WAV", "Export to WAV"))
        self.setModal(True)
        self.setMinimumWidth(520)
        self.setStyleSheet(EXPORT_QSS)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 14)
        lay.setSpacing(10)

        title = QLabel(self._tr("export_dialog_title", "Экспорт в WAV", "Export to WAV"))
        title.setObjectName("ExpTitle")
        lay.addWidget(title)

        self.radio_loop = QRadioButton(
            self._tr("export_radio_loop", "Петля A-B", "Loop A-B")
        )
        self.radio_song = QRadioButton(
            self._tr("export_radio_song", "Вся песня", "Whole song")
        )
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)
        self._group.addButton(self.radio_loop)
        self._group.addButton(self.radio_song)
        self.radio_loop.setEnabled(self._loop_available)
        if self._loop_available:
            self.radio_loop.setChecked(True)
        else:
            self.radio_song.setChecked(True)
        lay.addWidget(self.radio_loop)
        lay.addWidget(self.radio_song)
        self.radio_loop.toggled.connect(self._refresh_info)
        self.radio_song.toggled.connect(self._refresh_info)

        self.info_lbl = QLabel("")
        self.info_lbl.setObjectName("ExpInfo")
        self.info_lbl.setWordWrap(True)
        lay.addWidget(self.info_lbl)

        row = QHBoxLayout()
        row.setSpacing(8)
        self.path_edit = QLineEdit("")
        self.path_edit.setReadOnly(True)
        self.path_edit.setPlaceholderText(
            self._tr("export_choose_file", "Выбрать файл…", "Choose file…")
        )
        row.addWidget(self.path_edit, 1)
        self.btn_choose = QPushButton(
            self._tr("export_choose_file", "Выбрать файл…", "Choose file…")
        )
        self.btn_choose.setFocusPolicy(Qt.NoFocus)
        self.btn_choose.clicked.connect(self._on_choose_file)
        row.addWidget(self.btn_choose)
        lay.addLayout(row)

        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        bottom.addStretch(1)
        btn_cancel = QPushButton(self._tr("export_cancel", "Отмена", "Cancel"))
        btn_cancel.setFocusPolicy(Qt.NoFocus)
        btn_cancel.clicked.connect(self.reject)
        self.btn_start = QPushButton(self._tr("export_start", "Экспортировать", "Export"))
        self.btn_start.setObjectName("ExpStart")
        self.btn_start.setFocusPolicy(Qt.NoFocus)
        self.btn_start.setEnabled(False)
        self.btn_start.clicked.connect(self.accept)
        bottom.addWidget(btn_cancel)
        bottom.addWidget(self.btn_start)
        lay.addLayout(bottom)

        self._refresh_info()

    def _tr(self, key: str, ru: str, en: str) -> str:
        tpl = tr(self._lang, key)
        if not tpl or tpl == key or tpl.startswith(key):
            tpl = en if self._lang == "en" else ru
        return tpl

    # --- API ---

    def selected_mode(self) -> str:
        return "loop" if self.radio_loop.isChecked() else "song"

    def selected_path(self) -> str:
        return str(self.path_edit.text() or "").strip()

    def set_path(self, path: str) -> None:
        self.path_edit.setText(str(path or ""))
        self.btn_start.setEnabled(bool(self.selected_path()))

    def loop_available(self) -> bool:
        return bool(self._loop_available)

    # --- внутреннее ---

    def _refresh_info(self, *_args) -> None:
        text = ""
        if callable(self._info_provider):
            try:
                text = str(self._info_provider(self.selected_mode()) or "")
            except Exception:
                text = ""
        self.info_lbl.setText(text)

    def _on_choose_file(self) -> None:
        flt = self._tr("export_file_filter_wav", "WAV (*.wav)", "WAV (*.wav)")
        path, _sel = QFileDialog.getSaveFileName(
            self,
            self._tr("export_dialog_title", "Экспорт в WAV", "Export to WAV"),
            self._suggested,
            flt,
        )
        if not path:
            return
        if not str(path).lower().endswith(".wav"):
            path = str(path) + ".wav"
        self.set_path(path)
