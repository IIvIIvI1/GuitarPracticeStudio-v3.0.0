"""C3.3: пиковые огибающие (транзиенты) табулатуры и MP3 — только numpy.

Модуль строит компактные огибающие атак двух видов:
  * MP3/WAV  — compute_peak_envelope(pcm): максимум |x| по hop-блокам (10 мс)
    с выделением локальных максимумов выше адаптивного порога;
  * табулатура — tab_onsets_from_segments(...): моменты атак нот из сегментов
    дорожки (аккорды получают повышенный вес).

По двум огибающим estimate_initial_mp3_offset(...) находит начальный сдвиг
mp3_offset_ms быстрой двухступенчатой кросс-корреляцией: грубо по сетке
COARSE_STEP_MS (20 мс) через FFT за один проход, затем уточнение с шагом
step_ms (1 мс) в окне ±(COARSE_STEP_MS + 1). Диапазон по умолчанию ±15 с
(C3.4): вступления MP3 часто сдвинуты на 1–10 секунд.
ЗНАК: положительный сдвиг = пропустить начало MP3
(MP3 «начинается раньше»), как в Transport: aligned[t] = raw[tab_to_mp3(t + offset)].

Ограничения и бюджет:
  * scipy и librosa запрещены (их нет в окружении) — только numpy;
  * огибающая 5-минутной песни при hop=480 занимает ~240 КБ (лимит 8 МБ);
  * расчёт MP3 идёт чанками (CHUNK_FRAMES) — без временной копии всего буфера,
    с проверкой is_cancelled() в каждом чанке.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

DEFAULT_SAMPLE_RATE = 48000
DEFAULT_HOP = 480        # 10 мс при 48 кГц
DEFAULT_WINDOW = 1024    # окно огибающей (≈21 мс)
MAX_OFFSET_MS = 15000     # C3.4: широкий поиск начального сдвига MP3 (±15 с)
MIN_OFFSET_MS = -MAX_OFFSET_MS
COARSE_STEP_MS = 20       # C3.4: грубая сетка поиска (20 мс -> 1 мс)
MIN_OVERLAP_RATIO = 0.25  # C3.4: минимальное перекрытие огибающих (доля короткой)
MIN_OVERLAP_BINS = 5      # C3.4: минимальное перекрытие в бинах сетки
MAX_ENVELOPE_BYTES = 8 * 1024 * 1024
CHUNK_FRAMES = 1048576   # ~21.8 с при 48 кГц: временный буфер только для хвоста ≤ 8 МБ

# Вес атаки для аккордов: 1 нота = 1.0, далее +0.25 за ноту, максимум 2.0
CHORD_STEP_WEIGHT = 0.25
MAX_ATTACK_WEIGHT = 2.0

# v3.0.0 (Фаза 3): быстрая проверка совпадения пиков для визуального сдвига MP3
MATCH_TOLERANCE_MS = 10.0   # допуск «пики совпали» (±10 мс)
MATCH_MAX_PEAKS = 1500      # больше пиков Tab не проверяем (бюджет кадра drag)


@dataclass(frozen=True, slots=True)
class PeakEnvelope:
    """Компактная огибающая пиков (транзиентов).

    * peaks     — позиции пиков в сэмплах (int32, по возрастанию);
    * strengths — сила пика 0..1 (float32);
    * hop       — шаг сетки в сэмплах (480 = 10 мс при 48 кГц);
    * sample_rate, duration_samples — параметры исходного буфера/песни.
    """

    peaks: np.ndarray
    strengths: np.ndarray
    hop: int = DEFAULT_HOP
    sample_rate: int = DEFAULT_SAMPLE_RATE
    duration_samples: int = 0

    @property
    def is_empty(self) -> bool:
        return int(self.peaks.size) == 0

    @property
    def num_bins(self) -> int:
        """Число hop-бинов, покрывающих длительность."""
        dur = int(self.duration_samples or 0)
        hop = max(1, int(self.hop or DEFAULT_HOP))
        if dur <= 0:
            return 0
        return int((dur + hop - 1) // hop)

    def bin_ms(self) -> float:
        """Длительность одного бина в миллисекундах."""
        hop = max(1, int(self.hop or DEFAULT_HOP))
        sr = max(1, int(self.sample_rate or DEFAULT_SAMPLE_RATE))
        return float(hop) * 1000.0 / float(sr)

    def duration_ms(self) -> float:
        dur = max(0, int(self.duration_samples or 0))
        sr = max(1, int(self.sample_rate or DEFAULT_SAMPLE_RATE))
        return float(dur) * 1000.0 / float(sr)

    def memory_bytes(self) -> int:
        """Память, занятая массивами огибающей (без накладных расходов Python)."""
        return int(self.peaks.nbytes) + int(self.strengths.nbytes)


def empty_envelope(
    hop: int = DEFAULT_HOP,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    duration_samples: int = 0,
) -> PeakEnvelope:
    """Пустая огибающая с корректными метаданными (отмена/тишина)."""
    return PeakEnvelope(
        peaks=np.zeros(0, dtype=np.int32),
        strengths=np.zeros(0, dtype=np.float32),
        hop=max(1, int(hop)),
        sample_rate=max(1, int(sample_rate)),
        duration_samples=max(0, int(duration_samples)),
    )


def _is_cancelled(is_cancelled: Optional[Callable[[], bool]]) -> bool:
    if is_cancelled is None:
        return False
    try:
        return bool(is_cancelled())
    except Exception:
        return True


def _block_peak_max(values: np.ndarray, num_bins: int, hop: int) -> np.ndarray:
    """Максимум |values| по hop-блокам (values — 1D или (N, C), float32).

    Блок сворачивается в одну строку (hop × каналы) и считается как
    max(max(x), -min(x)): без временной копии abs и по одной непрерывной оси.
    """
    total = num_bins * hop
    if values.shape[0] != total:
        if values.ndim == 1:
            padded = np.zeros(total, dtype=np.float32)
            padded[: values.shape[0]] = values
        else:
            padded = np.zeros((total, int(values.shape[1])), dtype=np.float32)
            padded[: values.shape[0], :] = values
        values = padded
    width = hop * int(values.shape[1]) if values.ndim == 2 else hop
    flat = values.reshape(num_bins, width)
    return np.maximum(flat.max(axis=1), -flat.min(axis=1))


def compute_peak_envelope(
    pcm,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    hop: int = DEFAULT_HOP,
    window: int = DEFAULT_WINDOW,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> PeakEnvelope:
    """Строит огибающую пиков из аудио-буфера (моно или мультиканальный).

    Алгоритм:
      1) максимум |x| по hop-блокам (чанками, без копии всего буфера);
      2) сглаживание «максимумом» по окну window (обычно 2–3 бина);
      3) порог = max(2·медиана, 0.25·95-й перцентиль) и локальные максимумы;
      4) силы нормируются к [0..1] делением на максимальный пик.
    """
    sr = max(1, int(sample_rate or DEFAULT_SAMPLE_RATE))
    hop = max(1, int(hop or DEFAULT_HOP))
    window = max(1, int(window or DEFAULT_WINDOW))
    if pcm is None:
        return empty_envelope(hop, sr, 0)
    try:
        arr = np.asarray(pcm)
    except Exception:
        return empty_envelope(hop, sr, 0)
    if arr.ndim not in (1, 2) or arr.shape[0] <= 0:
        return empty_envelope(hop, sr, 0)
    if arr.ndim == 2 and arr.shape[1] <= 0:
        return empty_envelope(hop, sr, 0)
    if not np.issubdtype(arr.dtype, np.number):
        return empty_envelope(hop, sr, 0)

    frames = int(arr.shape[0])
    num_bins = int((frames + hop - 1) // hop)
    if num_bins <= 0:
        return empty_envelope(hop, sr, frames)

    values = np.zeros(num_bins, dtype=np.float32)
    chunk_bins = max(1, int(CHUNK_FRAMES) // hop)
    for b0 in range(0, num_bins, chunk_bins):
        if _is_cancelled(is_cancelled):
            return empty_envelope(hop, sr, frames)
        b1 = min(num_bins, b0 + chunk_bins)
        f0 = b0 * hop
        f1 = min(frames, b1 * hop)
        part = arr[f0:f1]
        if part.dtype != np.float32:
            part = np.asarray(part, dtype=np.float32)
        values[b0:b1] = _block_peak_max(part, b1 - b0, hop)

    if _is_cancelled(is_cancelled):
        return empty_envelope(hop, sr, frames)

    peak_max = float(np.max(values)) if values.size else 0.0
    if peak_max <= 1e-6:
        return empty_envelope(hop, sr, frames)

    # Сглаживание максимумом по окну window (window_bins ≈ 2 при 1024/480)
    window_bins = max(1, int(round(float(window) / float(hop))))
    if window_bins > 1 and num_bins >= window_bins:
        pad_l = (window_bins - 1) // 2
        pad_r = window_bins - 1 - pad_l
        padded = np.pad(values, (pad_l, pad_r), mode="constant")
        smoothed = padded[:num_bins].copy()
        for k in range(1, window_bins):
            np.maximum(smoothed, padded[k : k + num_bins], out=smoothed)
        values = smoothed
        peak_max = float(np.max(values)) if values.size else 0.0
        if peak_max <= 1e-6:
            return empty_envelope(hop, sr, frames)

    median_v = float(np.median(values))
    p95_v = float(np.percentile(values, 95))
    threshold = max(2.0 * median_v, 0.25 * p95_v, 1e-3 * peak_max)

    if num_bins >= 3:
        left = np.empty(num_bins, dtype=np.float32)
        right = np.empty(num_bins, dtype=np.float32)
        left[0] = -1.0
        left[1:] = values[:-1]
        right[-1] = -1.0
        right[:-1] = values[1:]
        is_peak = (values >= threshold) & (values >= left) & (values > right)
    else:
        is_peak = values >= threshold

    idx = np.nonzero(is_peak)[0]
    if idx.size == 0:
        return empty_envelope(hop, sr, frames)
    peaks = (idx.astype(np.int64) * int(hop)).astype(np.int32)
    strengths = (values[idx] / peak_max).astype(np.float32)
    return PeakEnvelope(
        peaks=peaks,
        strengths=strengths,
        hop=hop,
        sample_rate=sr,
        duration_samples=frames,
    )


def tab_onsets_from_segments(
    segments,
    sample_starts,
    total_samples: int,
    hop: int = DEFAULT_HOP,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> PeakEnvelope:
    """Огибающая атак табулатуры по сегментам дорожки (ui.song_adapter).

    Атака = sample_starts[i] для сегмента с непустым pos; пустые такты
    пропускаются. Аккорды (несколько нот на одной атаке) получают больший вес:
    weight = min(2.0, 1.0 + 0.25 * (len(pos) - 1)); силы нормируются к [0..1]
    делением на максимальный вес.
    """
    hop = max(1, int(hop or DEFAULT_HOP))
    sr = max(1, int(sample_rate or DEFAULT_SAMPLE_RATE))
    total = max(0, int(total_samples or 0))
    if not segments or not sample_starts or total <= 0:
        return empty_envelope(hop, sr, total)

    attacks: dict[int, float] = {}
    n = min(len(segments), len(sample_starts))
    for i in range(n):
        if _is_cancelled(is_cancelled):
            return empty_envelope(hop, sr, total)
        seg = segments[i]
        if not isinstance(seg, dict):
            continue
        pos = seg.get("pos") or []
        if not pos:
            continue
        try:
            start = int(sample_starts[i])
        except (TypeError, ValueError):
            continue
        if start < 0:
            start = 0
        if start >= total:
            start = total - 1
        weight = min(
            MAX_ATTACK_WEIGHT,
            1.0 + CHORD_STEP_WEIGHT * float(max(0, len(pos) - 1)),
        )
        prev = attacks.get(start, 0.0)
        if weight > prev:
            attacks[start] = weight

    if not attacks:
        return empty_envelope(hop, sr, total)

    samples = sorted(attacks.keys())
    raw = np.array([attacks[s] for s in samples], dtype=np.float32)
    max_w = float(np.max(raw)) if raw.size else 0.0
    if max_w <= 0.0:
        return empty_envelope(hop, sr, total)
    strengths = (raw / max_w).astype(np.float32)
    peaks = np.array(samples, dtype=np.int32)
    return PeakEnvelope(
        peaks=peaks,
        strengths=strengths,
        hop=hop,
        sample_rate=sr,
        duration_samples=total,
    )


# --- v3.0.0 (Фазы A/C): плотная амплитудная огибающая и ВЧ-атаки ---
#
# v3.0.0 (баг-фикс «нет янтарных пиков»): compute_peak_envelope оставляет только
# локальные максимумы выше порога max(2·медиана, 0.25·p95). На плотном/громком
# миксе порог оказывается выше самого пика → огибающая ПУСТАЯ (0 пиков), и дорожка
# MP3 на мини-карте не рисуется вообще. Для показа нужна плотная огибающая
# (амплитуда по каждому hop-бину) — она не бывает пустой, если звук не тишина.

AMP_MIN_STRENGTH = 0.004   # порог отбрасывания «тишины» в плотной огибающей
HF_HIGH_STRINGS = (1, 2, 3)  # 1–3 струна = высокие ноты (опорные атаки)
HF_MIN_MIDI = 60             # MIDI >= 60 (C4 и выше) = высокие ноты


def _as_audio(pcm):
    """Проверка и приведение входа к массиву (как в compute_peak_envelope)."""
    if pcm is None:
        return None
    try:
        arr = np.asarray(pcm)
    except Exception:
        return None
    if arr.ndim not in (1, 2) or arr.shape[0] <= 0:
        return None
    if arr.ndim == 2 and arr.shape[1] <= 0:
        return None
    if not np.issubdtype(arr.dtype, np.number):
        return None
    return arr


def _hop_values_amp(arr, hop: int, is_cancelled):
    """Максимум |x| по hop-блокам, чанками (без копии всего буфера).

    Возвращает (values, frames); values = None при отмене.
    """
    frames = int(arr.shape[0])
    num_bins = int((frames + hop - 1) // hop)
    values = np.zeros(max(0, num_bins), dtype=np.float32)
    if num_bins <= 0:
        return values, frames
    chunk_bins = max(1, int(CHUNK_FRAMES) // hop)
    for b0 in range(0, num_bins, chunk_bins):
        if _is_cancelled(is_cancelled):
            return None, frames
        b1 = min(num_bins, b0 + chunk_bins)
        part = arr[b0 * hop : min(frames, b1 * hop)]
        if part.dtype != np.float32:
            part = np.asarray(part, dtype=np.float32)
        values[b0:b1] = _block_peak_max(part, b1 - b0, hop)
    return values, frames


def _hop_values_hf(arr, hop: int, is_cancelled):
    """Максимум |y| по hop-блокам для ВЧ-сигнала y[n] = x[n] - x[n-1].

    Простая разность усиливает атаки медиатора, высокие ноты и хэты/тарелки,
    давит бас и бочку. Чанками, с переносом последнего сэмпла предыдущего
    чанка (шва на границе нет).
    """
    frames = int(arr.shape[0])
    num_bins = int((frames + hop - 1) // hop)
    values = np.zeros(max(0, num_bins), dtype=np.float32)
    if num_bins <= 0:
        return values, frames
    channels = 1 if arr.ndim == 1 else int(arr.shape[1])
    chunk_bins = max(1, int(CHUNK_FRAMES) // hop)
    prev = np.zeros(channels, dtype=np.float32)
    for b0 in range(0, num_bins, chunk_bins):
        if _is_cancelled(is_cancelled):
            return None, frames
        b1 = min(num_bins, b0 + chunk_bins)
        f0 = b0 * hop
        f1 = min(frames, b1 * hop)
        part = arr[f0:f1]
        if part.dtype != np.float32:
            part = np.asarray(part, dtype=np.float32)
        if part.ndim == 1:
            part = part.reshape(-1, 1)
        diff = np.empty(part.shape, dtype=np.float32)
        if part.shape[0] > 0:
            diff[1:] = part[1:] - part[:-1]
            diff[0] = part[0] - prev
            prev = np.array(part[-1], dtype=np.float32, copy=True)
        values[b0:b1] = _block_peak_max(diff, b1 - b0, hop)
    return values, frames


def _dense_envelope(values, hop: int, sr: int, frames: int, window: int) -> PeakEnvelope:
    """Плотная огибающая: сглаживание максимумом + нормировка сил к [0..1]."""
    if values is None or int(values.size) == 0:
        return empty_envelope(hop, sr, frames)
    num_bins = int(values.size)
    peak_max = float(np.max(values))
    if peak_max <= 1e-6:
        return empty_envelope(hop, sr, frames)
    window_bins = max(1, int(round(float(window) / float(hop))))
    if window_bins > 1 and num_bins >= window_bins:
        pad_l = (window_bins - 1) // 2
        pad_r = window_bins - 1 - pad_l
        padded = np.pad(values, (pad_l, pad_r), mode="constant")
        smoothed = padded[:num_bins].copy()
        for k in range(1, window_bins):
            np.maximum(smoothed, padded[k : k + num_bins], out=smoothed)
        values = smoothed
        peak_max = float(np.max(values))
        if peak_max <= 1e-6:
            return empty_envelope(hop, sr, frames)
    strengths = np.clip(values / peak_max, 0.0, 1.0).astype(np.float32)
    idx = np.nonzero(strengths >= AMP_MIN_STRENGTH)[0]
    if idx.size == 0:
        return empty_envelope(hop, sr, frames)
    peaks = (idx.astype(np.int64) * int(hop)).astype(np.int32)
    return PeakEnvelope(
        peaks=peaks,
        strengths=strengths[idx],
        hop=hop,
        sample_rate=sr,
        duration_samples=frames,
    )


def compute_amp_envelope(
    pcm,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    hop: int = DEFAULT_HOP,
    window: int = DEFAULT_WINDOW,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> PeakEnvelope:
    """v3.0.0 (Фаза A): плотная амплитудная огибающая для показа на мини-карте.

    В отличие от compute_peak_envelope не отбрасывает бины по порогу: каждый
    hop-бин (10 мс) получает силу = нормированная амплитуда (0..1). Пустой
    результат — только для тишины/отмены, поэтому дорожка MP3 на мини-карте
    не бывает «пустой без объяснения».
    """
    sr = max(1, int(sample_rate or DEFAULT_SAMPLE_RATE))
    hop = max(1, int(hop or DEFAULT_HOP))
    window = max(1, int(window or DEFAULT_WINDOW))
    arr = _as_audio(pcm)
    if arr is None:
        return empty_envelope(hop, sr, 0)
    values, frames = _hop_values_amp(arr, hop, is_cancelled)
    return _dense_envelope(values, hop, sr, frames, window)


def compute_hf_envelope(
    pcm,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    hop: int = DEFAULT_HOP,
    window: int = DEFAULT_WINDOW,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> PeakEnvelope:
    """v3.0.0 (Фаза C): ВЧ-огибающая (опорные атаки) для мини-карты.

    ВЧ-сигнал = первая разность x[n] - x[n-1] (высокие ноты 1–3 струны, щипок
    медиатора, хэты/тарелки). Дальше — та же плотная амплитудная огибающая:
    яркие высокие столбики = атаки, по которым удобно ровнять MP3 с табами.
    """
    sr = max(1, int(sample_rate or DEFAULT_SAMPLE_RATE))
    hop = max(1, int(hop or DEFAULT_HOP))
    window = max(1, int(window or DEFAULT_WINDOW))
    arr = _as_audio(pcm)
    if arr is None:
        return empty_envelope(hop, sr, 0)
    values, frames = _hop_values_hf(arr, hop, is_cancelled)
    return _dense_envelope(values, hop, sr, frames, window)


def _pos_is_high(item) -> bool:
    """Высокая нота (струна 1–3 или MIDI/fret >= 60) — опорная ВЧ-атака."""
    if isinstance(item, dict):
        try:
            string = int(item.get("string", 0) or 0)
        except (TypeError, ValueError):
            string = 0
        try:
            fret = int(item.get("fret", 0) or 0)
        except (TypeError, ValueError):
            fret = 0
        return (string in HF_HIGH_STRINGS) or (fret >= HF_MIN_MIDI)
    try:
        string = int(item[0])
        fret = int(item[1])
    except (TypeError, ValueError, IndexError, KeyError):
        return False
    return (string in HF_HIGH_STRINGS) or (fret >= HF_MIN_MIDI)


def tab_hf_onsets_from_segments(
    segments,
    sample_starts,
    total_samples: int,
    hop: int = DEFAULT_HOP,
    sample_rate: int = DEFAULT_SAMPLE_RATE,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> PeakEnvelope:
    """v3.0.0 (Фаза C): атаки ВЫСОКИХ нот табулатуры (опорные пики).

    Берутся только сегменты, где есть нота на 1–3 струне или с MIDI/ладовым
    номером >= 60. Вес аккорда из высоких нот: min(2.0, 1.0 + 0.25·(n − 1)),
    силы нормируются к [0..1]. Низкие ноты в эту огибающую не попадают.
    """
    hop = max(1, int(hop or DEFAULT_HOP))
    sr = max(1, int(sample_rate or DEFAULT_SAMPLE_RATE))
    total = max(0, int(total_samples or 0))
    if not segments or not sample_starts or total <= 0:
        return empty_envelope(hop, sr, total)

    attacks: dict[int, float] = {}
    n = min(len(segments), len(sample_starts))
    for i in range(n):
        if _is_cancelled(is_cancelled):
            return empty_envelope(hop, sr, total)
        seg = segments[i]
        if not isinstance(seg, dict):
            continue
        pos = seg.get("pos") or []
        if not pos:
            continue
        high = 0
        for item in pos:
            if _pos_is_high(item):
                high += 1
        if high <= 0:
            continue
        try:
            start = int(sample_starts[i])
        except (TypeError, ValueError):
            continue
        if start < 0:
            start = 0
        if start >= total:
            start = total - 1
        weight = min(MAX_ATTACK_WEIGHT, 1.0 + CHORD_STEP_WEIGHT * float(high - 1))
        prev = attacks.get(start, 0.0)
        if weight > prev:
            attacks[start] = weight

    if not attacks:
        return empty_envelope(hop, sr, total)

    samples = sorted(attacks.keys())
    raw = np.array([attacks[s] for s in samples], dtype=np.float32)
    max_w = float(np.max(raw)) if raw.size else 0.0
    if max_w <= 0.0:
        return empty_envelope(hop, sr, total)
    return PeakEnvelope(
        peaks=np.array(samples, dtype=np.int32),
        strengths=(raw / max_w).astype(np.float32),
        hop=hop,
        sample_rate=sr,
        duration_samples=total,
    )


# --- Оценка начального сдвига mp3_offset_ms ---


def _next_pow2(n: int) -> int:
    """Минимальная степень двойки >= n (размер FFT, C3.4)."""
    size = 1
    need = max(1, int(n))
    while size < need:
        size <<= 1
    return size


def _min_overlap_bins(n_a: int, n_b: int) -> int:
    """C3.4: минимальное перекрытие (в бинах) для доверия корреляции.

    Слишком маленькое перекрытие (большой сдвиг на короткой песне) даёт
    случайные совпадения — такие лаги считаются нулевыми.
    """
    shorter = max(1, min(int(n_a), int(n_b)))
    return max(MIN_OVERLAP_BINS, int(round(MIN_OVERLAP_RATIO * float(shorter))))


def _best_lag_normalized(a: np.ndarray, b: np.ndarray, max_bins: int) -> tuple[int, float]:
    """C3.4: лучший лаг и нормированная корреляция за один проход FFT (numpy).

    Ищет lag в [-max_bins, +max_bins], максимизируя по перекрытию [lo, hi):
        corr(lag) = sum a[t]*b[t+lag] / sqrt(sum a[t]^2 * sum b[t+lag]^2).
    Числитель — irfft(conj(rfft(a)) * rfft(b)) (линейная кросс-корреляция),
    знаменатель — префиксные суммы квадратов (cumsum). При перекрытии меньше
    _min_overlap_bins(n_a, n_b) корреляция равна нулю. Только numpy.
    """
    n_a = int(a.size)
    n_b = int(b.size)
    if n_a == 0 or n_b == 0 or max_bins < 0:
        return 0, 0.0
    max_bins = int(max_bins)
    need = _min_overlap_bins(n_a, n_b)

    if min(n_a, n_b) < 4:
        # Совсем короткие огибающие — прямой перебор без FFT
        best_lag = 0
        best_corr = -1.0
        for lag in range(-max_bins, max_bins + 1):
            lo, hi = _overlap_bounds(n_a, n_b, lag)
            if hi - lo < need:
                continue
            corr = _corr_at_lag(a, b, lag)
            if corr > best_corr:
                best_corr = corr
                best_lag = lag
        return int(best_lag), float(max(0.0, best_corr))

    size = _next_pow2(n_a + n_b - 1)
    fa = np.fft.rfft(np.asarray(a, dtype=np.float64), size)
    fb = np.fft.rfft(np.asarray(b, dtype=np.float64), size)
    # cross[k] = sum_t a[t] * b[t + k] (без циклического наложения благодаря padding)
    cross = np.fft.irfft(np.conj(fa) * fb, size)

    lags = np.arange(-max_bins, max_bins + 1, dtype=np.int64)
    num = cross[lags % size]

    pa = np.empty(n_a + 1, dtype=np.float64)
    pa[0] = 0.0
    np.cumsum(np.square(np.asarray(a, dtype=np.float64)), out=pa[1:])
    pb = np.empty(n_b + 1, dtype=np.float64)
    pb[0] = 0.0
    np.cumsum(np.square(np.asarray(b, dtype=np.float64)), out=pb[1:])

    lo = np.maximum(0, -lags)
    hi = np.minimum(n_a, n_b - lags)
    overlap = hi - lo
    lo_c = np.clip(lo, 0, n_a)
    hi_c = np.clip(hi, 0, n_a)
    ea = pa[hi_c] - pa[lo_c]
    blo = np.clip(lo + lags, 0, n_b)
    bhi = np.clip(hi + lags, 0, n_b)
    eb = pb[bhi] - pb[blo]
    den = np.sqrt(np.maximum(0.0, ea * eb))
    valid = (overlap >= need) & (den > 1e-12)
    corr = np.zeros_like(num)
    np.divide(num, den, out=corr, where=valid)
    np.clip(corr, 0.0, 1.0, out=corr)

    idx = int(np.argmax(corr))
    return int(lags[idx]), float(corr[idx])


def _activity_ms(env: PeakEnvelope, step_ms: int) -> np.ndarray:
    """Плотный массив активности с шагом step_ms (для уточнения сдвига)."""
    step_ms = max(1, int(step_ms))
    if env is None or env.is_empty:
        return np.zeros(0, dtype=np.float32)
    sr = max(1, int(env.sample_rate or DEFAULT_SAMPLE_RATE))
    last_sample = max(int(env.duration_samples or 0), int(env.peaks[-1]) + 1)
    dur_ms = int(round(float(last_sample) * 1000.0 / float(sr)))
    n = int(dur_ms // step_ms) + 2
    dense = np.zeros(max(1, n), dtype=np.float32)
    peak_ms = env.peaks.astype(np.float64) * 1000.0 / float(sr)
    idx = np.rint(peak_ms / float(step_ms)).astype(np.int64)
    np.clip(idx, 0, dense.size - 1, out=idx)
    np.maximum.at(dense, idx, env.strengths.astype(np.float32, copy=False))
    return dense


def _overlap_bounds(n_a: int, n_b: int, lag: int) -> tuple[int, int]:
    """Границы [lo, hi) перекрытия a[t] и b[t + lag] (lag в бинах)."""
    lo = max(0, -int(lag))
    hi = min(int(n_a), int(n_b) - int(lag))
    return int(lo), int(hi)


def _corr_at_lag(a: np.ndarray, b: np.ndarray, lag: int) -> float:
    """Нормированная корреляция a[t] и b[t + lag] на перекрытии (0..1)."""
    if a.size == 0 or b.size == 0:
        return 0.0
    lo, hi = _overlap_bounds(a.size, b.size, lag)
    if hi - lo < 1:
        return 0.0
    sa = a[lo:hi]
    sb = b[lo + lag : hi + lag]
    den = float(np.sqrt(np.dot(sa, sa) * np.dot(sb, sb)))
    if den <= 1e-12:
        return 0.0
    return float(np.dot(sa, sb)) / den


def estimate_initial_mp3_offset(
    tab_env: Optional[PeakEnvelope],
    mp3_env: Optional[PeakEnvelope],
    max_offset_ms: int = MAX_OFFSET_MS,
    step_ms: int = 1,
    is_cancelled: Optional[Callable[[], bool]] = None,
) -> int:
    """Оценка начального mp3_offset_ms по кросс-корреляции огибающих.

    C3.4: диапазон по умолчанию ±15 с — вступления MP3 часто сдвинуты на
    1–10 секунд. Возвращает сдвиг в мс в пределах [-max_offset_ms, +max_offset_ms].
    Знак: положительный = пропустить начало MP3 (MP3 начинается раньше);
    совпадает с Transport: aligned[t] = raw[tab_to_mp3(t + offset)].
    Поиск двухступенчатый (бюджет < 150 мс на 5-минутной песне):
      1) грубо по сетке COARSE_STEP_MS (20 мс) — FFT-корреляция за один проход;
      2) точно с шагом step_ms (1 мс) в окне ±(COARSE_STEP_MS + 1) вокруг лага.
    Перекрытие короче MIN_OVERLAP_RATIO от короткой огибающей не учитывается.
    """
    try:
        max_ms = int(max_offset_ms)
    except (TypeError, ValueError):
        max_ms = MAX_OFFSET_MS
    if max_ms <= 0:
        return 0
    try:
        step = max(1, int(step_ms))
    except (TypeError, ValueError):
        step = 1
    if tab_env is None or mp3_env is None:
        return 0
    if tab_env.is_empty or mp3_env.is_empty:
        return 0
    if _is_cancelled(is_cancelled):
        return 0

    coarse_ms = max(COARSE_STEP_MS, step)
    max_bins = max(1, int(round(float(max_ms) / float(coarse_ms))))

    tab_coarse = _activity_ms(tab_env, coarse_ms)
    mp3_coarse = _activity_ms(mp3_env, coarse_ms)
    if tab_coarse.size == 0 or mp3_coarse.size == 0:
        return 0
    if _is_cancelled(is_cancelled):
        return 0

    best_lag, best_corr = _best_lag_normalized(tab_coarse, mp3_coarse, max_bins)
    if best_corr <= 0.0:
        return 0

    # Уточнение на сетке step_ms в окне ±(coarse_ms + 1) вокруг лучшего лага
    center_ms = int(round(float(best_lag) * float(coarse_ms)))
    half_window = int(coarse_ms) + 1
    lo_ms = max(-max_ms, center_ms - half_window)
    hi_ms = min(max_ms, center_ms + half_window)

    tab_ms_arr = _activity_ms(tab_env, step)
    mp3_ms_arr = _activity_ms(mp3_env, step)
    result = center_ms
    if tab_ms_arr.size and mp3_ms_arr.size:
        need = _min_overlap_bins(tab_ms_arr.size, mp3_ms_arr.size)
        best_ms = center_ms
        best_ms_corr = -1.0
        for cand_ms in range(lo_ms, hi_ms + 1, step):
            if _is_cancelled(is_cancelled):
                return 0
            lag_bins = int(round(float(cand_ms) / float(step)))
            lo_b, hi_b = _overlap_bounds(tab_ms_arr.size, mp3_ms_arr.size, lag_bins)
            if hi_b - lo_b < need:
                continue
            corr = _corr_at_lag(tab_ms_arr, mp3_ms_arr, lag_bins)
            if corr > best_ms_corr:
                best_ms_corr = corr
                best_ms = cand_ms
        if best_ms_corr >= 0.0:
            result = int(best_ms)
    return max(-max_ms, min(max_ms, result))


def match_fraction(
    tab_env: Optional[PeakEnvelope],
    mp3_env: Optional[PeakEnvelope],
    offset_ms: int,
    tolerance_ms: float = MATCH_TOLERANCE_MS,
    max_peaks: int = MATCH_MAX_PEAKS,
) -> float:
    """v3.0.0 (Фаза 3): доля пиков Tab, совпавших с пиками MP3 при сдвиге (0..1).

    Быстрая (O(N log M)) проверка «совпадают ли пики» для интерактивного
    перетаскивания ряда MP3: полные корреляции на каждый пиксель drag слишком
    дорогие. Знак сдвига — как в Transport/мини-карте: пик MP3 на сэмпле p
    звучит в момент табулатуры t = p - offset_samples, поэтому для пика Tab
    в T ищем ближайший пик MP3 около T + offset_samples (пустая карта
    синхронизации). Совпадение — если |Δ| <= tolerance_ms (по умолчанию 10 мс).
    """
    if tab_env is None or mp3_env is None or tab_env.is_empty or mp3_env.is_empty:
        return 0.0
    try:
        sr = max(1, int(getattr(mp3_env, "sample_rate", DEFAULT_SAMPLE_RATE) or DEFAULT_SAMPLE_RATE))
    except (TypeError, ValueError):
        sr = DEFAULT_SAMPLE_RATE
    try:
        tol_ms = abs(float(tolerance_ms))
    except (TypeError, ValueError):
        tol_ms = MATCH_TOLERANCE_MS
    tol_samples = max(1.0, tol_ms * float(sr) / 1000.0)
    try:
        off_samples = int(round(float(offset_ms) * float(sr) / 1000.0))
    except (TypeError, ValueError):
        off_samples = 0

    tab_peaks = np.asarray(tab_env.peaks, dtype=np.int64)
    mp3_peaks = np.asarray(mp3_env.peaks, dtype=np.int64)
    if tab_peaks.size == 0 or mp3_peaks.size == 0:
        return 0.0
    if max_peaks > 0 and tab_peaks.size > max_peaks:
        step = int(np.ceil(float(tab_peaks.size) / float(max_peaks)))
        tab_peaks = tab_peaks[:: max(1, step)]
    targets = tab_peaks + int(off_samples)
    idx = np.searchsorted(mp3_peaks, targets, side="left")
    hi = np.clip(idx, 0, mp3_peaks.size - 1)
    lo = np.clip(idx - 1, 0, mp3_peaks.size - 1)
    dist = np.minimum(np.abs(mp3_peaks[hi] - targets), np.abs(mp3_peaks[lo] - targets))
    matched = int(np.count_nonzero(dist <= tol_samples))
    return float(matched) / float(max(1, int(targets.size)))


def correlation_score(
    tab_env: Optional[PeakEnvelope],
    mp3_env: Optional[PeakEnvelope],
    offset_ms: int,
    step_ms: int = 1,
) -> float:
    """Нормированное совпадение огибающих (0..1) при заданном сдвиге offset_ms.

    Используется UI для предупреждения при слабой корреляции (< 0.30).
    """
    if tab_env is None or mp3_env is None or tab_env.is_empty or mp3_env.is_empty:
        return 0.0
    try:
        step = max(1, int(step_ms))
    except (TypeError, ValueError):
        step = 1
    try:
        offset = int(offset_ms)
    except (TypeError, ValueError):
        return 0.0
    tab_arr = _activity_ms(tab_env, step)
    mp3_arr = _activity_ms(mp3_env, step)
    if tab_arr.size == 0 or mp3_arr.size == 0:
        return 0.0
    lag_bins = int(round(float(offset) / float(step)))
    corr = _corr_at_lag(tab_arr, mp3_arr, lag_bins)
    return float(max(0.0, min(1.0, corr)))
