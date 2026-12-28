"""Правки нот табулатуры (TabEditStore v2, storage/tab_edits_v2.json).

v3.0.0: добавлен schema_version = 2 (техдолг из аудита: у файла не было версии
схемы, а он живой и его будут расширять E2/E3 — правки по фидбеку и упражнения).

Формат файла (schema_version = 2):

    {
      "schema_version": 2,
      "edits": {
        "/abs/path/song.gp5": [ { "source_sha256": "...", "track": 0, ... } ]
      }
    }

Миграция: файл без поля "schema_version" (плоский словарь {путь: [...]}) —
это v0/v1; читается как раньше и переписывается в новом формате при
следующем save(). Если schema_version новее целевой (файл из будущей версии) —
store переходит в read_only: читаем только известные поля, файл НЕ
перезаписываем, в warning — предупреждение для баннера (как в TabMp3Store).
Битый JSON → делаем .bak рядом и стартуем с пустой карты (данные не теряем).

Публичный API не менялся: load(tab_path), save(tab_path, edits), add(...),
clear(...).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import asdict, dataclass

# v3.0.0: версия схемы storage/tab_edits_v2.json.
SCHEMA_VERSION = 2


@dataclass
class TabEdit:
    """Правка одной ноты в табулатуре, привязанная к версии файла."""
    source_sha256: str
    track: int
    measure: int
    beat: int
    note: int
    orig_string: int
    orig_fret: int
    new_string: int
    new_fret: int
    start_sample: int = 0


def compute_file_sha256(path: str) -> str:
    if not path or not os.path.isfile(path):
        return ""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class TabEditStore:
    """Хранилище правок нот с привязкой к SHA-256 исходного файла."""

    def __init__(self, storage_dir: str) -> None:
        self.storage_dir = os.path.abspath(storage_dir)
        self.path = os.path.join(self.storage_dir, "tab_edits_v2.json")
        # v3.0.0: schema_version = 2 + защита от файла из будущей версии
        self.schema_version: int = SCHEMA_VERSION
        self.read_only: bool = False
        self.warning: str = ""

    # --- чтение/запись файла ---

    def _parse(self) -> dict:
        """Возвращает карту {путь: [правки]}. Поддерживает v0/v1 и v2."""
        self.read_only = False
        self.warning = ""
        if not os.path.isfile(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            self._backup_broken()
            return {}
        if not isinstance(raw, dict):
            return {}
        if "schema_version" not in raw:
            # v0/v1: плоский словарь {путь: [правки]} — читаем как есть
            return raw
        try:
            version = int(raw.get("schema_version", 0))
        except (TypeError, ValueError):
            version = 0
        edits = raw.get("edits", {})
        if not isinstance(edits, dict):
            edits = {}
        if version > SCHEMA_VERSION:
            # Файл новее: читаем известные поля, но НЕ перезаписываем.
            self.read_only = True
            self.warning = (
                "tab_edits_v2.json: schema_version {0} новее целевой {1} — "
                "файл только для чтения".format(version, SCHEMA_VERSION)
            )
        return edits

    def _backup_broken(self) -> None:
        try:
            if os.path.isfile(self.path):
                shutil.copyfile(self.path, self.path + ".bak")
        except Exception:
            pass

    def _write(self, edits: dict) -> None:
        if self.read_only:
            return
        payload = {"schema_version": SCHEMA_VERSION, "edits": edits}
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except Exception:
                pass

    def _key(self, tab_path: str) -> str:
        return os.path.abspath(tab_path)

    # --- публичный API (не менялся) ---

    def load(self, tab_path: str) -> list[TabEdit]:
        if not tab_path:
            return []
        data = self._parse()
        raw = data.get(self._key(tab_path), [])
        result: list[TabEdit] = []
        for item in raw or []:
            try:
                result.append(TabEdit(
                    source_sha256=str(item.get("source_sha256", "")),
                    track=int(item.get("track", 0)),
                    measure=int(item.get("measure", 0)),
                    beat=int(item.get("beat", 0)),
                    note=int(item.get("note", 0)),
                    orig_string=int(item.get("orig_string", 0)),
                    orig_fret=int(item.get("orig_fret", 0)),
                    new_string=int(item.get("new_string", 0)),
                    new_fret=int(item.get("new_fret", 0)),
                    start_sample=int(item.get("start_sample", 0)),
                ))
            except Exception:
                continue
        return result

    def save(self, tab_path: str, edits: list[TabEdit]) -> None:
        if not tab_path:
            return
        data = self._parse()
        data[self._key(tab_path)] = [asdict(e) for e in edits]
        self._write(data)

    def add(self, tab_path: str, edit: TabEdit) -> None:
        edits = self.load(tab_path)
        edits.append(edit)
        self.save(tab_path, edits)

    def clear(self, tab_path: str) -> None:
        data = self._parse()
        data.pop(self._key(tab_path), None)
        self._write(data)