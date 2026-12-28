"""Stage 2 streaming (v3.0.0, приоритет 6): растяжение песни чанками по 8 секунд.

Зачем: раньше замедление всей песни считалось целиком в памяти (5-минутный
стерео-буфер 48 кГц float32 ≈ 115 МБ). Здесь трек режется на чанки по
STREAM_CHUNK_SECONDS (8 с), КАЖДЫЙ чанк микшируется и растягивается отдельно,
поэтому пик памяти ≈ один чанк + кольцо AudioOut (≈ 3–8 МБ вместо ≈ 115 МБ).

Публичный контракт:

    iter_stretched_chunks(
        buffers,                      # dict[int, np.ndarray] или список дорожек, или np.ndarray
        speed=1.0,                    # < 1.0 = медленнее (длиннее), > 1.0 = быстрее
        pitch_semitones=0,            # -6..+6 (0 = без транспонирования)
        sample_rate=48000,
        chunk_seconds=STREAM_CHUNK_SECONDS,
        on_progress=None,             # callable(0..1) после каждого чанка
        is_cancelled=None,            # callable() -> bool, проверяется между чанками
        gains=None,                   # список громкостей дорожек (как AudioOut._track_gains)
        start_frame=0,                # с какого кадра источника начинать (resume/seek)
        end_frame=None,               # по какой кадр источника (None = до конца)
    ) -> Iterator[np.ndarray]         # чанки float32 (frames, channels)

Лимит петли MAX_STRETCH_SECONDS = 30.0 (core/time_stretch.py) не меняется:
чанк 8 с заведомо меньше лимита, поэтому WSOLA внутри чанка работает штатно.
"""

from __future__ import annotations

from typing import Callable, Iterator, Optional

import numpy as np

from core.pitch_shift import clamp_semitones, pitch_shift_and_stretch

# Длина одного чанка потоковой обработки (секунды).
STREAM_CHUNK_SECONDS = 8.0
# Минимальный размер чанка в кадрах, чтобы WSOLA не вырождался на крошечных кусках.
MIN_CHUNK_FRAMES = 4096


def _as_track_list(buffers) -> list[np.ndarray]:
    """Приводит вход к списку 2D-дорожек float32 (без копирования данных)."""
    if buffers is None:
        return []
    items = []
    if isinstance(buffers, np.ndarray):
        items = [buffers]
    elif isinstance(buffers, dict):
        items = [buffers[k] for k in sorted(buffers.keys())]
    else:
        items = list(buffers)
    tracks: list[np.ndarray] = []
    for buf in items:
        if buf is None:
            continue
        a = np.asarray(buf, dtype=np.float32)
        if a.size == 0:
            continue
        if a.ndim == 1:
            a = a.reshape(-1, 1)
        tracks.append(a)
    return tracks


def _mix_chunk(tracks: list[np.ndarray], start: int, end: int, gains=None) -> np.ndarray:
    """Микширует ОДИН чанк [start:end) всех дорожек (память ≈ чанк, не вся песня)."""
    channels = max(int(t.shape[1]) for t in tracks)
    out = np.zeros((max(0, end - start), channels), dtype=np.float32)
    active = 0
    for i, t in enumerate(tracks):
        g = 1.0
        if gains is not None and i < len(gains):
            try:
                g = float(gains[i])
            except (TypeError, ValueError):
                g = 1.0
        if g <= 1e-4:
            continue
        part = t[start:end]
        if part.shape[1] == channels:
            out += part * g
        else:
            out[:, : part.shape[1]] += part * g
        active += 1
    if active > 1:
        out *= 1.0 / float(np.sqrt(float(active)))
    return out


def _stretch_chunk(chunk: np.ndarray, speed: float, semitones: int, sample_rate: int) -> np.ndarray:
    """Один чанк: транспонирование + замедление (resample → WSOLA, один проход)."""
    out, _status = pitch_shift_and_stretch(
        chunk, semitones, speed=float(speed), sample_rate=int(sample_rate)
    )
    return np.ascontiguousarray(out, dtype=np.float32)


def iter_stretched_chunks(
    buffers,
    speed: float = 1.0,
    pitch_semitones: int = 0,
    sample_rate: int = 48000,
    chunk_seconds: float = STREAM_CHUNK_SECONDS,
    on_progress: Optional[Callable[[float], None]] = None,
    is_cancelled: Optional[Callable[[], bool]] = None,
    gains=None,
    start_frame: int = 0,
    end_frame: Optional[int] = None,
) -> Iterator[np.ndarray]:
    """Ленивый генератор растянутых чанков (см. docstring модуля)."""
    tracks = _as_track_list(buffers)
    if not tracks:
        return
    total_src = min(int(t.shape[0]) for t in tracks)
    s0 = max(0, min(int(start_frame or 0), total_src))
    s1 = total_src if end_frame is None else max(s0, min(int(end_frame), total_src))
    n = s1 - s0
    if n <= 0:
        return
    sr = int(sample_rate) if int(sample_rate or 0) > 0 else 48000
    try:
        spd = float(speed)
    except (TypeError, ValueError):
        spd = 1.0
    spd = max(0.10, min(2.5, spd))
    semis = clamp_semitones(pitch_semitones)

    chunk_frames = max(MIN_CHUNK_FRAMES, int(round(float(chunk_seconds or STREAM_CHUNK_SECONDS) * float(sr))))
    total = n // chunk_frames + (1 if n % chunk_frames else 0)
    total = max(1, total)

    for idx, start in enumerate(range(s0, s1, chunk_frames)):
        if callable(is_cancelled) and is_cancelled():
            return
        end = min(s1, start + chunk_frames)
        mix = _mix_chunk(tracks, start, end, gains=gains)
        out = _stretch_chunk(mix, spd, semis, sr)
        if callable(on_progress):
            on_progress((idx + 1) / float(total))
        if out.shape[0] > 0:
            yield out

