"""Правка E (v3.0.0): тест вывода — короткий тон 1 кГц и расчёт задержки.

AudioOut и его аудио-колбэк не трогаются (zero-alloc сохраняется): тон играет
отдельный короткий sd.OutputStream, который открывается и закрывается внутри
play_test_tone(). Функция блокирующая (спит duration_sec), поэтому UI вызывает
её из фонового потока, а не из GUI-потока.
"""

from __future__ import annotations

import time

import numpy as np

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - окружение без sounddevice
    sd = None

TONE_SAMPLE_RATE = 48000
TONE_CHANNELS = 2
TONE_FREQ_HZ = 1000.0
TONE_LEVEL_DB = -12.0
TONE_DURATION_SEC = 1.0
TONE_FADE_SEC = 0.005
TONE_BLOCKSIZE = 1024


def tone_buffer(
    sample_rate: int = TONE_SAMPLE_RATE,
    duration_sec: float = TONE_DURATION_SEC,
    freq_hz: float = TONE_FREQ_HZ,
    level_db: float = TONE_LEVEL_DB,
) -> np.ndarray:
    """Синус freq_hz на уровне level_db dBFS: стерео float32, короткие фейды.

    Длина = duration_sec × sample_rate кадров; пик ≈ 10**(level_db/20)
    (при −12 дБ это ≈ 0.251). Фейды 5 мс убирают щелчок в начале и в конце.
    """
    sr = max(1, int(sample_rate))
    frames = max(1, int(round(float(duration_sec) * sr)))
    t = np.arange(frames, dtype=np.float32) / float(sr)
    amp = float(10.0 ** (float(level_db) / 20.0))
    mono = (amp * np.sin(2.0 * np.pi * float(freq_hz) * t)).astype(np.float32)
    fade = min(int(TONE_FADE_SEC * sr), frames // 2)
    if fade > 0:
        ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
        mono[:fade] *= ramp
        mono[-fade:] *= ramp[::-1]
    return np.repeat(mono[:, None], TONE_CHANNELS, axis=1).astype(np.float32)


def latency_ms_from_samples(samples: int, sample_rate: int) -> float:
    """Задержка в сэмплах → миллисекунды (0.0, если данных нет)."""
    try:
        n = int(samples)
        sr = int(sample_rate)
    except (TypeError, ValueError):
        return 0.0
    if n <= 0 or sr <= 0:
        return 0.0
    return n * 1000.0 / float(sr)


def play_test_tone(
    device_index: int | None = None,
    sample_rate: int = TONE_SAMPLE_RATE,
    duration_sec: float = TONE_DURATION_SEC,
    freq_hz: float = TONE_FREQ_HZ,
    level_db: float = TONE_LEVEL_DB,
) -> bool:
    """Играет тон через отдельный короткий OutputStream (блокирующая функция).

    device_index — индекс выбранного устройства вывода (None → системное по
    умолчанию, как у sounddevice). Возвращает True при успехе.
    """
    if sd is None:
        return False
    buf = tone_buffer(sample_rate, duration_sec, freq_hz, level_db)
    cursor = {"pos": 0}

    def _callback(outdata, frames, time_info, status) -> None:
        try:
            n = int(frames)
            pos = cursor["pos"]
            take = min(n, max(0, int(buf.shape[0]) - pos))
            if take > 0:
                np.copyto(outdata[:take], buf[pos : pos + take])
            if take < n:
                outdata[take:] = 0.0
            cursor["pos"] = pos + n
        except Exception:
            try:
                outdata.fill(0.0)
            except Exception:
                pass

    stream = None
    try:
        stream = sd.OutputStream(
            device=device_index,
            samplerate=int(sample_rate),
            channels=TONE_CHANNELS,
            dtype="float32",
            blocksize=TONE_BLOCKSIZE,
            callback=_callback,
        )
        stream.start()
        time.sleep(max(0.0, float(duration_sec)) + 0.1)
        return True
    except Exception:
        return False
    finally:
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
