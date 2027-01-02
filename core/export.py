"""v3.0.1: экспорт аудио в WAV (48000 Гц, stereo, PCM16) — только soundfile.

Отдельный модуль без тяжёлых зависимостей: подготовка буфера (clamp в [-1, 1],
mono → stereo) + запись чанками с возможностью отмены. Пишем через временный
файл «.part» и атомарно переименовываем — при отмене/ошибке недописанный WAV
не остаётся на диске.

Аудио-колбэк сюда не заглядывает: экспорт идёт в отдельном потоке и читает
готовый numpy-буфер.
"""

from __future__ import annotations

import os
from typing import Callable, Optional

import numpy as np
import soundfile as sf

EXPORT_SAMPLE_RATE = 48000
EXPORT_CHANNELS = 2
EXPORT_SUBTYPE = "PCM_16"
# Чанк записи: 262144 кадра ≈ 5.5 с при 48 кГц — между чанками проверяем отмену
EXPORT_CHUNK_FRAMES = 262144


class ExportCancelled(Exception):
    """Внутренний сигнал отмены записи (наружу не выходит)."""


def prepare_export_samples(samples) -> np.ndarray:
    """Готовит буфер к записи: float32, (N, 2), значения в [-1, 1].

    • (N,) → mono → дублируется в стерео; > 2 каналов → берутся первые два;
    • значения за пределами [-1, 1] мягко ограничиваются (in-place, без копии);
    • результат C-непрерывный (быстрая запись в soundfile).
    """
    data = np.asarray(samples)
    if data.ndim == 1:
        data = data.reshape(-1, 1)
    if data.ndim != 2:
        raise ValueError("samples must have shape (N, C) or (N,)")
    if data.shape[1] == 1:
        data = np.repeat(data, 2, axis=1)
    elif data.shape[1] > 2:
        data = data[:, :2]
    out = np.ascontiguousarray(data, dtype=np.float32)
    np.clip(out, -1.0, 1.0, out=out)
    return out


def export_to_wav(
    path: str,
    samples,
    sample_rate: int = EXPORT_SAMPLE_RATE,
    subtype: str = EXPORT_SUBTYPE,
    is_cancelled: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[float], None]] = None,
) -> bool:
    """Пишет буфер в WAV. Возвращает True при успехе, False при отмене.

    Отмена проверяется между чанками (EXPORT_CHUNK_FRAMES): при True недописанный
    файл удаляется, целевой путь не создаётся. Исключения записи пробрасываются
    наверх (UI покажет ошибку).
    """
    data = prepare_export_samples(samples)
    total = int(data.shape[0])
    if total <= 0:
        raise ValueError("empty samples buffer")
    channels = int(data.shape[1])
    tmp_path = str(path) + ".part"
    try:
        with sf.SoundFile(
            tmp_path,
            mode="w",
            samplerate=int(sample_rate),
            channels=channels,
            subtype=str(subtype),
            format="WAV",
        ) as fh:
            pos = 0
            while pos < total:
                if callable(is_cancelled) and is_cancelled():
                    raise ExportCancelled()
                end = min(total, pos + EXPORT_CHUNK_FRAMES)
                fh.write(data[pos:end])
                pos = end
                if callable(on_progress):
                    try:
                        on_progress(pos / float(total))
                    except Exception:
                        pass
        os.replace(tmp_path, str(path))
        return True
    except ExportCancelled:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        return False
    except Exception:
        try:
            if os.path.isfile(tmp_path):
                os.remove(tmp_path)
        except OSError:
            pass
        raise
