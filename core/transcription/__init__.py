"""Транскрипция (E4) — опциональный модуль (v3.0.0, приоритет 7).

Статус: НЕ НАЧАТО (E4 в AI_Roadmap.md ещё не стартовал). Здесь только
архитектурный шов: интерфейс, который потом закроет реальная ML-модель.

Правила подключения (rules.md v3.0.0 / AI_Roadmap.md):
• onnxruntime-gpu / torch CUDA ставятся ОТДЕЛЬНЫМ модулем и НЕ входят в
  базовый .exe (размер .exe ≤ 60 МБ, KPI-11);
• без установленной библиотеки (ImportError) поведение приложения не меняется;
• GPU используется ТОЛЬКО офлайн (транскрипция, пакетное растяжение) —
  в аудио-колбэк реального времени GPU не идёт никогда;
• результат транскрипции — ноты/табы, а НЕ правка объекта Song на лету
  (Song и табы пользователя не мутируются без явного подтверждения).

Публичный интерфейс (стабильные имена, чтобы UI мог подключиться заранее):

    from core.transcription import (
        TranscriptionBackend,       # базовый класс/интерфейс
        TranscriptionResult,        # dataclass результата
        available_backends,         # список доступных движков (сейчас [])
        transcribe,                 # transcribe(audio, sample_rate=48000, ...) -> TranscriptionResult
        is_available,               # установлен ли хоть один движок
    )
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

import numpy as np

# Имя/версия контракта: менять только вместе с UI-потребителем.
TRANSCRIPTION_API_VERSION = 1


@dataclass
class TranscriptionNote:
    """Одна распознанная нота (секунды от начала буфера, MIDI 0..127)."""

    start_sec: float
    end_sec: float
    midi: int
    velocity: float = 0.8
    string: int = 0  # 0 = неизвестно (заполняет раскладка по струнам)


@dataclass
class TranscriptionResult:
    """Результат транскрипции одного буфера."""

    notes: list[TranscriptionNote] = field(default_factory=list)
    backend: str = ""
    status: str = "not_implemented"  # ok | not_implemented | no_backend | cancelled | error
    error: str = ""
    audio_seconds: float = 0.0

    @property
    def is_ok(self) -> bool:
        return self.status == "ok"

    def note_count(self) -> int:
        return len(self.notes)


class TranscriptionBackend:
    """Интерфейс движка транскрипции (реализации появятся вместе с E4)."""

    name = "stub"

    def is_available(self) -> bool:
        return False

    def transcribe(
        self,
        audio: np.ndarray,
        sample_rate: int = 48000,
        on_progress: Optional[Callable[[float], None]] = None,
        is_cancelled: Optional[Callable[[], bool]] = None,
    ) -> TranscriptionResult:
        return TranscriptionResult(
            backend=self.name,
            status="not_implemented",
            error="E4: транскрипция ещё не реализована (архитектурный шов v3.0.0)",
        )


class OnnxGpuBackend(TranscriptionBackend):
    """Заготовка движка на onnxruntime-gpu (отдельный модуль, НЕ базовый .exe).

    TODO (E4): модель (например, BASIC-Pitch ONNX) + предобработка (CQT),
    ленивый importlib-импорт onnxruntime, выбор провайдеров
    CUDAExecutionProvider → CPUExecutionProvider, батчи по 2–4 с.
    """

    name = "onnxruntime-gpu"

    def is_available(self) -> bool:
        # Реального импорта пока нет: .exe не должен тянуть onnxruntime.
        return False


class TorchCudaBackend(TranscriptionBackend):
    """Заготовка движка на torch CUDA (отдельный модуль, НЕ базовый .exe)."""

    name = "torch-cuda"

    def is_available(self) -> bool:
        return False


_BACKENDS: tuple[TranscriptionBackend, ...] = ()


def available_backends() -> list[str]:
    """Имена реально доступных движков (сейчас пусто — E4 не начат)."""
    return [b.name for b in _BACKENDS if b.is_available()]


def is_available() -> bool:
    """Установлен ли хотя бы один движок транскрипции."""
    return bool(available_backends())


def transcribe(
    audio: np.ndarray,
    sample_rate: int = 48000,
    on_progress: Optional[Callable[[float], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> TranscriptionResult:
    """Единая точка входа для UI. Сейчас всегда возвращает status='not_implemented'.

    Модуль намеренно не бросает исключений: UI может вызывать transcribe()
    и просто показывать пользователю «транскрипция недоступна».
    """
    data = np.asarray(audio, dtype=np.float32) if audio is not None else np.zeros((0, 1), dtype=np.float32)
    seconds = float(int(data.shape[0]) if data.ndim else 0) / float(sample_rate or 48000)
    backend = next((b for b in _BACKENDS if b.is_available()), None)
    if backend is None:
        return TranscriptionResult(audio_seconds=seconds, backend="none", status="no_backend")
    if callable(is_cancelled) and is_cancelled():
        return TranscriptionResult(audio_seconds=seconds, backend=backend.name, status="cancelled")
    try:
        if callable(on_progress):
            on_progress(0.0)
        res = backend.transcribe(
            data, sample_rate=sample_rate, on_progress=on_progress, is_cancelled=is_cancelled
        )
        if callable(on_progress):
            on_progress(1.0)
        res.audio_seconds = res.audio_seconds or seconds
        return res
    except Exception as exc:  # pragma: no cover - движок Е4 ещё не подключён
        return TranscriptionResult(
            audio_seconds=seconds, backend=backend.name, status="error", error=repr(exc)
        )
