"""E2 (v3.0.0): WaitGuard — быстрый детектор «сыграл ли пользователь нужную ноту».

Зачем: FeedbackAnalyzer работает чанками (2 с чанк + ~0.66 с анализ ≈ 2.7 с
задержки) — для Wait Mode это долго: музыка должна продолжиться сразу, как
только сыграна нужная нота. WaitGuard читает короткие окна из AudioIn
(100 мс каждые 50 мс), считает RMS и высоту тона через автокорреляцию (FFT,
только numpy, БЕЗ librosa — ~1 мс на окно), сравнивает с ожидаемой нотой
(±2 полутона; для аккорда — любая нота аккорда, сравнение по классу высоты с
учётом октавы) и вызывает on_correct(). Если пользователь молчит дольше
timeout_sec — on_timeout().

Никаких Qt-вызовов: только callbacks (UI сам решает, что делать; транспорт
продолжает MainWindow через Transport.resume_from_wait()).
"""

from __future__ import annotations

import math
import threading
import time
from typing import Callable, Optional

import numpy as np

try:
    from core.feedback_mode import CHORD_QUALITIES
except Exception:  # pragma: no cover
    CHORD_QUALITIES = {}

DEFAULT_TIMEOUT_SEC = 5.0
WINDOW_SEC = 0.10            # окно анализа 100 мс
POLL_SEC = 0.05              # опрос каждые 50 мс (20 Гц)
MIN_RMS = 0.02               # порог «есть звук» (тише — считаем молчанием)
MIN_PERIODICITY = 0.30       # минимальная нормированная автокорреляция (есть тон)
TOLERANCE_SEMITONES = 2      # допуск по высоте (±2 полутона)
FMIN_HZ = 70.0
FMAX_HZ = 1100.0


def _expected_midis(expected) -> list:
    """MIDI ожидаемой ноты/аккорда: NoteEvent(midi/midis), ChordEvent(root/quality), кортеж."""
    if expected is None:
        return []
    midis = getattr(expected, "midis", None)
    if midis:
        return [int(m) for m in midis if m]
    if isinstance(expected, (tuple, list)):
        return [int(m) for m in expected if m]
    root = getattr(expected, "root", None)
    quality = str(getattr(expected, "quality", "") or "")
    if root is not None:
        intervals = CHORD_QUALITIES.get(quality)
        if intervals:
            return [int(root) + int(iv) for iv in intervals]
        return [int(root)]
    midi = getattr(expected, "midi", None)
    return [int(midi)] if midi else []


def _estimate_midi(window: np.ndarray, sr: int) -> Optional[float]:
    """Грубая оценка высоты тона через автокорреляцию (FFT) → MIDI (float) или None."""
    x = np.asarray(window, dtype=np.float64).reshape(-1)
    n = int(x.shape[0])
    if n < 256:
        return None
    x = x - float(x.mean())
    if float(np.dot(x, x)) <= 1e-12:
        return None
    nfft = 1 << int(2 * n - 1).bit_length()
    spec = np.fft.rfft(x, nfft)
    ac = np.fft.irfft(spec * np.conj(spec))[:n]
    if ac[0] <= 0.0:
        return None
    ac = ac / float(ac[0])
    min_lag = max(1, int(sr / FMAX_HZ))
    max_lag = min(n - 1, int(sr / FMIN_HZ))
    if max_lag <= min_lag + 2:
        return None
    seg = ac[min_lag:max_lag]
    lag = int(np.argmax(seg)) + min_lag
    if float(ac[lag]) < MIN_PERIODICITY:
        return None
    f0 = float(sr) / float(lag)
    if f0 <= 0.0:
        return None
    return 69.0 + 12.0 * math.log2(f0 / 440.0)


def _pitch_class_distance(detected_midi: float, expected_midi: int) -> float:
    """Расстояние по классу высоты с учётом октавы (0..6 полутонов)."""
    diff = (float(detected_midi) - float(expected_midi)) % 12.0
    return min(diff, 12.0 - diff)


class WaitGuard:
    """Быстрый сторож Wait Mode: ждёт, пока пользователь сыграет нужную ноту."""

    def __init__(
        self,
        audio_in,
        on_correct: Optional[Callable[[], None]] = None,
        on_timeout: Optional[Callable[[], None]] = None,
        timeout_sec: float = DEFAULT_TIMEOUT_SEC,
        sample_rate: int = 48000,
        min_rms: float = MIN_RMS,
        tolerance_semitones: float = TOLERANCE_SEMITONES,
    ) -> None:
        self._audio_in = audio_in
        self._on_correct = on_correct
        self._on_timeout = on_timeout
        self._timeout_sec = max(0.5, float(timeout_sec))
        self._sr = int(sample_rate) if int(sample_rate or 0) > 0 else 48000
        self._min_rms = float(min_rms)
        self._tol = float(tolerance_semitones)
        self._win_frames = max(256, int(round(WINDOW_SEC * self._sr)))
        self._active = False
        self._stop_evt = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._expected_midis: list = []
        self._deadline = 0.0
        self._last_detected = 0.0

    # --- API ---

    def set_timeout(self, sec: float) -> None:
        try:
            self._timeout_sec = max(0.5, float(sec))
        except (TypeError, ValueError):
            pass

    def start(self, expected_note) -> bool:
        """Начать ожидание нужной ноты (NoteEvent / ChordEvent / кортеж MIDI)."""
        midis = _expected_midis(expected_note)
        if not midis or self._audio_in is None:
            return False
        self.stop()
        self._expected_midis = midis
        self._last_detected = 0.0
        self._deadline = time.perf_counter() + self._timeout_sec
        self._active = True
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._active = False
        self._stop_evt.set()
        thr = self._thread
        self._thread = None
        if thr is not None and thr.is_alive():
            try:
                thr.join(timeout=0.3)
            except Exception:
                pass

    def is_waiting(self) -> bool:
        return bool(self._active)

    def time_left(self) -> float:
        if not self._active:
            return 0.0
        return max(0.0, self._deadline - time.perf_counter())

    @property
    def last_detected_midi(self) -> float:
        return float(self._last_detected)

    # --- внутреннее ---

    def _matches(self, midi: float) -> bool:
        """Совпадение с ожидаемой нотой: ±tol полутонов или ±tol вокруг октавы (±12)."""
        for m in self._expected_midis:
            diff = abs(float(midi) - float(m))
            if diff <= self._tol:
                return True
            if abs(diff - 12.0) <= self._tol:
                return True
        return False

    def _finish(self, ok: bool) -> None:
        if not self._active:
            return
        self._active = False
        self._stop_evt.set()
        cb = self._on_correct if ok else self._on_timeout
        if callable(cb):
            try:
                cb()
            except Exception:
                pass

    def _loop(self) -> None:
        while not self._stop_evt.is_set() and self._active:
            time.sleep(POLL_SEC)
            if not self._active:
                break
            if time.perf_counter() >= self._deadline:
                self._finish(False)
                break
            try:
                if not getattr(self._audio_in, "is_running", False):
                    continue
                data = self._audio_in.read_pcm48(self._win_frames)
            except Exception:
                continue
            if data is None or int(np.asarray(data).shape[0]) < self._win_frames // 2:
                continue
            arr = np.asarray(data, dtype=np.float64).reshape(-1)
            rms = float(math.sqrt(float(np.dot(arr, arr)) / max(1, arr.shape[0])))
            if rms < self._min_rms:
                continue
            midi = _estimate_midi(arr, self._sr)
            if midi is None:
                continue
            self._last_detected = float(midi)
            if self._matches(midi):
                self._finish(True)
                break
