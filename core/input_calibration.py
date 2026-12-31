"""Правка D (v3.0.0): авто-калибровка входа (gain + Noise Gate) по RMS-окнам.

Чистые вычисления: без sounddevice, без sleep, без Qt — тестируется на синтетике.
Окна RMS (дБ) собирает UI-таймер диалога «Аудио» (50 мс × N из AudioIn.level_db),
поэтому аудио-код (колбэк входа) не меняется.

Алгоритм:
  1. шумовой пол   = 10-й перцентиль всех RMS-значений;
  2. медиана игры  = 50-й перцентиль;
  3. gain_db = clamp(target_db − median_db, −12…+24), target_db = −15 дБFS;
  4. gate_db = clamp(шумовой пол + 8 дБ, −70…−5);
  5. отчёт: (gain_db, gate_db, median_db, noise_floor_db).

Если медиана ниже NO_SIGNAL_DB (≈ −87 дБ), сигнала фактически нет: gain не
меняем (0 дБ) и gate возвращаем по умолчанию, чтобы «тихая» калибровка не
задрала усиление на +24 дБ.
"""

from __future__ import annotations

import math

import numpy as np

from core.audio_in import (
    DB_FLOOR,
    DEFAULT_GATE_DB,
    MAX_GAIN_DB,
    MAX_GATE_DB,
    MIN_GAIN_DB,
    MIN_GATE_DB,
)

TARGET_MEDIAN_DB = -15.0
GATE_MARGIN_DB = 8.0
NOISE_PERCENTILE = 10.0
MEDIAN_PERCENTILE = 50.0
# Ниже этого уровня считается, что сигнала нет (AudioIn.level_db = DB_FLOOR = −90)
NO_SIGNAL_DB = DB_FLOOR + 3.0


def clamp_gain_db(db: float) -> float:
    """Правка D: clamp усиления входа −12…+24 дБ (канон core/audio_in.py)."""
    return max(MIN_GAIN_DB, min(MAX_GAIN_DB, float(db)))


def clamp_gate_db(db: float) -> float:
    """Правка D: clamp порога Noise Gate −70…−5 дБ (канон core/audio_in.py)."""
    return max(MIN_GATE_DB, min(MAX_GATE_DB, float(db)))


def calibrate_input(
    rms_db_list,
    target_db: float = TARGET_MEDIAN_DB,
) -> tuple[float, float, float, float]:
    """Правка D: подобрать gain и Noise Gate по окнам RMS (дБ).

    Возвращает (gain_db, gate_db, median_db, noise_floor_db):
      * gain_db — clamp(target_db − median_db, −12…+24);
      * gate_db — clamp(шумовой пол + 8 дБ, −70…−5);
      * median_db, noise_floor_db — для отчёта в UI.

    Пустой/битый список → (0.0, DEFAULT_GATE_DB, 0.0, 0.0).
    Тишина (медиана <= NO_SIGNAL_DB) → (0.0, DEFAULT_GATE_DB, median, noise).
    """
    if not rms_db_list:
        return 0.0, float(DEFAULT_GATE_DB), 0.0, 0.0

    clean: list[float] = []
    for value in rms_db_list:
        try:
            v = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(v):
            clean.append(v)
    if not clean:
        return 0.0, float(DEFAULT_GATE_DB), 0.0, 0.0

    arr = np.asarray(clean, dtype=np.float64)
    noise_floor_db = float(np.percentile(arr, NOISE_PERCENTILE))
    median_db = float(np.percentile(arr, MEDIAN_PERCENTILE))

    try:
        target = float(target_db)
    except (TypeError, ValueError):
        target = TARGET_MEDIAN_DB
    if not math.isfinite(target):
        target = TARGET_MEDIAN_DB

    if median_db <= NO_SIGNAL_DB:
        return 0.0, float(DEFAULT_GATE_DB), median_db, noise_floor_db

    gain_db = clamp_gain_db(target - median_db)
    gate_db = clamp_gate_db(noise_floor_db + GATE_MARGIN_DB)
    return gain_db, gate_db, median_db, noise_floor_db
