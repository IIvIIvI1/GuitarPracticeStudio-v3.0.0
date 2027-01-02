"""E1 (v3.0.0): AudioIn — захват входа (USB-интерфейс / микрофон) + VU + Noise Gate + Quick Ping Check.

Правила и инварианты:
• В аудио-колбэке входа (поток PortAudio) — только копирование в предвыделенную
  память, RMS/пик и (в режиме калибровки) детекция атаки. Никаких аллокаций
  больших массивов, никаких Qt-вызовов, никаких блокировок.
• input_offset_ms — ТОЛЬКО компенсация задержки входа (OffsetConfig). Не
  смешивать с sync_offset_ms (UI) и mp3_offset_ms (привязка файла).
• Quick Ping Check: приложение играет ровные клики (120 BPM, 10 кликов ≈ 5 с),
  пользователь играет ноты в такт; input_offset_ms = МЕДИАНА отклонений атак
  от кликов (защита от случайных выбросов).
• Ресемплинг входа к 48000 Гц — в рабочем потоке через
  core/time_stretch.resample_to_rate (НЕ в колбэке); готовый поток 48 кГц
  лежит в кольце (read_pcm48) — его будет использовать E2 (Feedback Mode).
• Модуль не зависит от Qt: UI (VU-метр, настройки) только читает свойства.
"""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Optional

import numpy as np

try:
    import sounddevice as sd
except Exception:  # pragma: no cover - окружение без sounddevice
    sd = None

from core.time_stretch import resample_to_rate

TARGET_SAMPLE_RATE = 48000
DEFAULT_BLOCKSIZE = 256
DEFAULT_GATE_DB = -45.0
GATE_HYSTERESIS_DB = 3.0
# Правка B (v3.0.0): усиление входа (gain), clamp −12…+24 дБ.
MIN_GAIN_DB = -12.0
MAX_GAIN_DB = 24.0
DEFAULT_GAIN_DB = 0.0
# Правка D (v3.0.0): канон clamp Noise Gate (используется и авто-калибровкой).
MIN_GATE_DB = -70.0
MAX_GATE_DB = -5.0
DB_FLOOR = -90.0
CLIP_DB = -1.0
# Правка C (v3.0.0): CLIP-индикатор залипает на 1.5 с (канон порога — CLIP_DB).
CLIP_HOLD_SEC = 1.5
PEAK_HOLD_SEC = 1.2

# Quick Ping Check (E1): клики 120 BPM, 10 кликов = 5 секунд (в пределах 5–8 с).
PING_PERIOD_SEC = 0.5
PING_CLICKS = 10
PING_MIN_CLICKS = 6
PING_MAX_CLICKS = 12
PING_TOLERANCE_MS = 250.0
ONSET_RISE_DB = 9.0
ONSET_ABS_DB = -40.0
ONSET_REFRACTORY_SEC = 0.12

# Кольцо готового потока 48 кГц (2 секунды моно) — для E2.
PCM48_SECONDS = 2.0


class InputState(Enum):
    IDLE = "idle"
    RUNNING = "running"
    ERROR = "error"
    NO_DEVICE = "no_device"


@dataclass
class InputDeviceInfo:
    index: int
    name: str
    channels: int
    default_samplerate: int


@dataclass
class PingResult:
    """Результат Quick Ping Check: input_offset_ms = медиана отклонений атак."""

    input_offset_ms: int = 0
    deviations_ms: tuple = ()
    clicks: int = 0
    found: int = 0
    spread_ms: float = 0.0
    ok: bool = False


def _db(value: float) -> float:
    if value <= 1e-6:
        return DB_FLOOR
    return max(DB_FLOOR, 20.0 * math.log10(float(value)))


def apply_gain(block: np.ndarray, gain_linear: float) -> np.ndarray:
    """Правка B: усиление блока входа (вызывается в рабочем потоке, НЕ в колбэке).

    0 дБ (gain_linear == 1.0) — быстрый путь: блок возвращается как есть,
    без умножения и без копирования. Иначе блок умножается на коэффициент и
    ограничивается ±1.0 (мягкий клип, чтобы не уйти в бесконечность).
    """
    try:
        g = float(gain_linear)
    except (TypeError, ValueError):
        return block
    if not math.isfinite(g) or g <= 0.0 or g == 1.0:
        return block
    return np.clip(block * g, -1.0, 1.0)


def update_clip(level_db: float, now: float, clip_until: float) -> float:
    """Правка C: чистая логика CLIP-латча (без потоков, легко тестируется).

    Пока уровень >= CLIP_DB (−1.0 дБ), окно удержания продлевается до
    now + CLIP_HOLD_SEC (1.5 с). Уже открытое окно никогда не укорачивается.
    Возвращает новое время окончания удержания (time.monotonic-шкала).
    """
    try:
        lvl = float(level_db)
        cur = float(clip_until)
        t = float(now)
    except (TypeError, ValueError):
        return 0.0
    if not (math.isfinite(lvl) and math.isfinite(cur) and math.isfinite(t)):
        return 0.0
    if lvl >= CLIP_DB:
        return max(cur, t + CLIP_HOLD_SEC)
    return cur


def _make_click(n: int, freq: float = 1000.0, sr: int = TARGET_SAMPLE_RATE) -> np.ndarray:
    t = np.arange(n, dtype=np.float32) / float(sr)
    env = np.linspace(1.0, 0.0, n, dtype=np.float32) ** 2
    return (0.5 * np.sin(2.0 * np.pi * freq * t) * env).astype(np.float32)


def list_input_devices() -> list[InputDeviceInfo]:
    """Список устройств ввода (WASAPI — первыми), как в list_audio_outputs."""
    if sd is None:
        return []
    try:
        devices = sd.query_devices()
        hostapis = sd.query_hostapis()
    except Exception:
        return []
    wasapi: list[InputDeviceInfo] = []
    others: list[InputDeviceInfo] = []
    for idx, dev in enumerate(devices):
        ch = int(dev.get("max_input_channels", 0) or 0)
        if ch < 1:
            continue
        api_idx = dev.get("hostapi")
        api_name = hostapis[api_idx]["name"] if api_idx is not None else ""
        if "WDM-KS" in api_name:
            continue
        info = InputDeviceInfo(
            index=idx,
            name=str(dev.get("name", "")),
            channels=ch,
            default_samplerate=int(dev.get("default_samplerate", TARGET_SAMPLE_RATE) or TARGET_SAMPLE_RATE),
        )
        if "WASAPI" in api_name:
            wasapi.append(info)
        else:
            others.append(info)
    return wasapi + others


def resolve_input_device(device_name: str = "") -> tuple[int, int]:
    """Возвращает (index, sample_rate) устройства ввода. Бросает RuntimeError, если нет."""
    if sd is None:
        raise RuntimeError("sounddevice недоступен")
    devices = list_input_devices()
    if not devices:
        raise RuntimeError("Не найдено ни одного устройства ввода звука.")
    wanted = str(device_name or "").strip().lower()
    if wanted:
        for dev in devices:
            if wanted in dev.name.lower():
                return dev.index, dev.default_samplerate
    return devices[0].index, devices[0].default_samplerate


class NoiseGate:
    """Порог в дБ с гистерезисом: открытие на threshold, закрытие на threshold − hysteresis."""

    def __init__(self, threshold_db: float = DEFAULT_GATE_DB, hysteresis_db: float = GATE_HYSTERESIS_DB) -> None:
        self.threshold_db = float(threshold_db)
        self.hysteresis_db = float(hysteresis_db)
        self._open = False

    @property
    def is_open(self) -> bool:
        return self._open

    def set_threshold_db(self, db: float) -> None:
        self.threshold_db = float(db)

    def reset(self) -> None:
        self._open = False

    def update(self, level_db: float) -> bool:
        if self._open:
            if level_db < self.threshold_db - self.hysteresis_db:
                self._open = False
        else:
            if level_db >= self.threshold_db:
                self._open = True
        return self._open


class QuickPingCheck:
    """Чистая логика Quick Ping Check (без sounddevice и Qt).

    Клики испускаются в моменты click_times (секунды, perf_counter-шкала,
    уже с учётом задержки вывода). Атаки входа приходят как onset_times.
    Отклонение = onset − ближайший свободный клик; input_offset_ms = медиана.
    """

    def __init__(self, period_sec: float = PING_PERIOD_SEC, clicks: int = PING_CLICKS) -> None:
        self.period_sec = float(period_sec)
        self.clicks = int(clicks)

    def result(self, click_times, onset_times, output_latency_sec: float = 0.0) -> PingResult:
        clicks = [float(t) for t in (click_times or ())]
        onsets = sorted(float(t) for t in (onset_times or ()))
        tol_sec = PING_TOLERANCE_MS / 1000.0
        used = [False] * len(onsets)
        devs: list[float] = []
        for ct in clicks:
            best_i = -1
            best_abs = tol_sec
            for i, ot in enumerate(onsets):
                if used[i]:
                    continue
                d = abs((ot - ct - output_latency_sec))
                if d <= best_abs:
                    best_abs = d
                    best_i = i
            if best_i >= 0:
                used[best_i] = True
                devs.append((onsets[best_i] - ct - output_latency_sec) * 1000.0)
        if not devs:
            return PingResult(clicks=len(clicks), found=0, ok=False)
        arr = np.asarray(devs, dtype=np.float64)
        median = float(np.median(arr))
        spread = float(np.percentile(arr, 75) - np.percentile(arr, 25))
        return PingResult(
            input_offset_ms=int(round(median)),
            deviations_ms=tuple(round(float(v), 1) for v in arr),
            clicks=len(clicks),
            found=len(devs),
            spread_ms=round(spread, 1),
            ok=len(devs) >= min(PING_MIN_CLICKS, max(1, len(clicks))),
        )


class AudioIn:
    """Захват входа (sounddevice InputStream) + VU + Noise Gate + Quick Ping Check."""

    def __init__(self, gate_db: float = DEFAULT_GATE_DB, blocksize: int = DEFAULT_BLOCKSIZE) -> None:
        self._blocksize = max(128, int(blocksize))
        self._gate = NoiseGate(gate_db)
        # Правка B: усиление входа (дБ и линейный коэффициент для быстрого пути)
        self._gain_db = float(DEFAULT_GAIN_DB)
        self._gain_linear = 1.0
        self._state = InputState.IDLE
        self._error = ""
        self._device_index = -1
        self._device_sr = TARGET_SAMPLE_RATE
        self._device_name = ""
        self._stream = None
        self._worker: Optional[threading.Thread] = None
        self._worker_stop = threading.Event()

        # Предвыделенные буферы (колбэк входа не аллоцирует крупных массивов)
        self._scratch = np.zeros((max(self._blocksize, 1024),), dtype=np.float32)
        self._ring = np.zeros((TARGET_SAMPLE_RATE * 2,), dtype=np.float32)
        self._ring_w = 0
        self._ring_r = 0
        self._ring_frames = 0
        self._pcm48 = np.zeros((int(TARGET_SAMPLE_RATE * PCM48_SECONDS),), dtype=np.float32)
        self._pcm48_w = 0
        self._pcm48_frames = 0

        self._blocks_seen = 0
        self._level_db = DB_FLOOR
        self._peak_db = DB_FLOOR
        self._peak_hold_until = 0.0
        self._gate_open = False
        self._clip = False
        # Правка C: до какого момента (time.monotonic) держать CLIP-индикатор
        self._clip_until_ts = 0.0

        # Quick Ping Check
        self._ping_active = False
        self._ping_result: Optional[PingResult] = None
        self._ping_clicks_total = PING_CLICKS
        self._ping_t0 = 0.0
        self._ping_duration = 0.0
        self._ping_onsets: list[float] = []
        self._ping_click_times: list[float] = []
        self._ping_click_buf: Optional[np.ndarray] = None
        self._ping_click_frames: list[int] = []
        self._ping_click_cursor = 0
        self._ping_click_stream = None
        self._ping_device_index: Optional[int] = None
        self._ping_out_latency = 0.0
        self._ping_prev_above = False
        self._ping_last_onset = -1e9

        # v3.0.1: приёмники готового потока 48 кГц (запись входа / AudioRecorder).
        # Вызываются из РАБОЧЕГО потока (_drain_ring), не из аудио-колбэка.
        self._taps: list = []
        self._taps_lock = threading.Lock()

    # --- v3.0.1: точки интеграции для записи входа ---

    def add_tap(self, fn) -> None:
        """Добавляет приёмник потока 48 кГц (моно, float32) — зовётся в рабочем потоке."""
        if not callable(fn):
            return
        with self._taps_lock:
            if fn not in self._taps:
                self._taps.append(fn)

    def remove_tap(self, fn) -> None:
        """Убирает приёмник, добавленный add_tap (идемпотентно)."""
        with self._taps_lock:
            try:
                self._taps.remove(fn)
            except ValueError:
                pass

    # --- свойства ---

    @property
    def state(self) -> InputState:
        return self._state

    @property
    def is_running(self) -> bool:
        return self._state is InputState.RUNNING

    @property
    def error(self) -> str:
        return self._error

    @property
    def device_name(self) -> str:
        return self._device_name

    @property
    def device_sample_rate(self) -> int:
        return self._device_sr

    @property
    def blocks_seen(self) -> int:
        return self._blocks_seen

    @property
    def level_db(self) -> float:
        return float(self._level_db)

    @property
    def peak_db(self) -> float:
        return float(self._peak_db)

    @property
    def gate_open(self) -> bool:
        return bool(self._gate_open)

    @property
    def clip(self) -> bool:
        """Правка C: CLIP-латч — True, пока не истекло окно удержания (1.5 с)."""
        return bool(self._clip_until_ts > time.monotonic())

    def reset_clip(self) -> None:
        """Правка C: сбросить CLIP-латч (кнопка «Сброс CLIP» в диалоге «Аудио»)."""
        self._clip_until_ts = 0.0
        self._clip = False

    @property
    def gate_db(self) -> float:
        return float(self._gate.threshold_db)

    def set_gate_db(self, db: float) -> None:
        try:
            self._gate.set_threshold_db(max(MIN_GATE_DB, min(MAX_GATE_DB, float(db))))
        except (TypeError, ValueError):
            pass

    @property
    def gain_db(self) -> float:
        """Правка B: текущее усиление входа в дБ (−12…+24)."""
        return float(self._gain_db)

    @property
    def gain_linear(self) -> float:
        """Правка B: линейный коэффициент усиления (0 дБ → 1.0)."""
        return float(self._gain_linear)

    def set_gain_db(self, db: float) -> None:
        """Правка B: усиление входа, clamp −12…+24 дБ; 0 дБ → быстрый путь (×1.0)."""
        try:
            value = float(db)
        except (TypeError, ValueError):
            return
        if not math.isfinite(value):
            return
        value = max(MIN_GAIN_DB, min(MAX_GAIN_DB, value))
        self._gain_db = value
        self._gain_linear = 1.0 if value == 0.0 else 10.0 ** (value / 20.0)

    def reset_peak(self) -> None:
        self._peak_db = DB_FLOOR
        self._peak_hold_until = 0.0

    @property
    def ping_active(self) -> bool:
        return bool(self._ping_active)

    @property
    def ping_result(self) -> Optional[PingResult]:
        return self._ping_result

    @property
    def ping_progress(self) -> float:
        if not self._ping_clicks_total:
            return 0.0
        if self._ping_result is not None and not self._ping_active:
            return 1.0
        return min(1.0, len(self._ping_onsets) / float(self._ping_clicks_total))

    # --- жизненный цикл ---

    def start(self, device_name: str = "", gate_db: Optional[float] = None) -> bool:
        if sd is None:
            self._state = InputState.NO_DEVICE
            self._error = "sounddevice недоступен"
            return False
        if gate_db is not None:
            self.set_gate_db(gate_db)
        self.stop()
        try:
            idx, sr = resolve_input_device(device_name)
        except Exception as exc:
            self._state = InputState.NO_DEVICE
            self._error = repr(exc)
            return False
        try:
            self._scratch = np.zeros((max(self._blocksize, 1024),), dtype=np.float32)
            self._stream = sd.InputStream(
                device=idx,
                samplerate=int(sr),
                channels=1,
                dtype="float32",
                blocksize=self._blocksize,
                callback=self._input_callback,
            )
            self._device_index = idx
            self._device_sr = int(sr)
            self._device_name = next((d.name for d in list_input_devices() if d.index == idx), "")
            self._blocks_seen = 0
            self._level_db = DB_FLOOR
            self._gate.reset()
            self._gate_open = False
            self._clip = False
            self._clip_until_ts = 0.0
            self._worker_stop.clear()
            self._stream.start()
            self._worker = threading.Thread(target=self._worker_loop, daemon=True)
            self._worker.start()
            self._state = InputState.RUNNING
            self._error = ""
            return True
        except Exception as exc:
            self._error = repr(exc)
            self._state = InputState.ERROR
            self._close_stream()
            return False

    def stop(self) -> None:
        self.cancel_ping_check()
        self._worker_stop.set()
        worker = self._worker
        self._worker = None
        if worker is not None and worker.is_alive():
            try:
                worker.join(timeout=0.3)
            except Exception:
                pass
        self._close_stream()
        self._gate.reset()
        self._gate_open = False
        if self._state is InputState.RUNNING:
            self._state = InputState.IDLE

    def shutdown(self) -> None:
        self.stop()

    def _close_stream(self) -> None:
        st = self._stream
        self._stream = None
        if st is None:
            return
        try:
            st.stop()
        except Exception:
            pass
        try:
            st.close()
        except Exception:
            pass

    # --- аудио-колбэк входа (поток PortAudio) ---

    def _input_callback(self, indata, frames, time_info, status) -> None:
        try:
            n = int(frames)
            if n <= 0:
                return
            scratch = self._scratch
            if n > scratch.shape[0]:
                n = int(scratch.shape[0])
            np.copyto(scratch[:n], indata[:n, 0], casting="unsafe")
            buf = scratch[:n]

            # RMS и пик без крупных аллокаций
            acc = float(np.dot(buf, buf))
            rms = math.sqrt(acc / float(n)) if acc > 0.0 else 0.0
            # Правка B: сам сигнал в колбэке НЕ умножается (zero-alloc). Усиление
            # учитывается сдвигом дБ: RMS и пик масштабируются линейно, поэтому
            # сдвиг на gain_db точен, а аллокаций не добавляется.
            gain_db = self._gain_db
            db = max(DB_FLOOR, _db(rms) + gain_db)
            mx = float(buf.max())
            mn = float(buf.min())
            peak = mx if mx > -mn else -mn
            if peak > 1e-6:
                pdb = min(0.0, 20.0 * math.log10(peak) + gain_db)
                if pdb > self._peak_db:
                    self._peak_db = pdb
                    self._peak_hold_until = time.perf_counter() + PEAK_HOLD_SEC
            self._blocks_seen += 1

            # кольцо для рабочего потока (48 кГц получается там же)
            ring = self._ring
            cap = int(ring.shape[0])
            w = self._ring_w
            first = min(n, cap - w)
            np.copyto(ring[w : w + first], buf[:first])
            rest = n - first
            if rest > 0:
                np.copyto(ring[0:rest], buf[first:n])
            self._ring_w = (w + n) % cap
            self._ring_frames = min(cap, self._ring_frames + n)

            # детекция атаки только в режиме калибровки
            if self._ping_active:
                self._ping_detect(db, buf, n)
        except Exception:
            pass

    # --- рабочий поток: 48 кГц кольцо, VU-сглаживание, gate, таймаут ping ---

    def _worker_loop(self) -> None:
        while not self._worker_stop.is_set():
            try:
                self._drain_ring()
                if self._ping_active and (time.perf_counter() - self._ping_t0) > self._ping_duration:
                    self._finish_ping()
            except Exception:
                pass
            time.sleep(0.02)

    def _drain_ring(self) -> None:
        n = int(self._ring_frames)
        if n <= 0:
            return
        cap = int(self._ring.shape[0])
        n = min(n, cap)
        r = self._ring_r
        first = min(n, cap - r)
        chunk = self._ring[r : r + first].copy()
        rest = n - first
        if rest > 0:
            chunk = np.concatenate([chunk, self._ring[0:rest]])
        self._ring_r = (r + n) % cap
        self._ring_frames = max(0, self._ring_frames - n)

        sr = int(self._device_sr)
        if sr > 0 and sr != TARGET_SAMPLE_RATE and chunk.shape[0] > 0:
            try:
                chunk = resample_to_rate(chunk, sr, TARGET_SAMPLE_RATE)
            except Exception:
                pass
        data = np.asarray(chunk, dtype=np.float32).reshape(-1)
        # Правка B: усиление входа в рабочем потоке (НЕ в колбэке) — ДО RMS/пика
        # (VU, gate, clip) и ДО записи в кольцо 48 кГц (Feedback видит усиленный
        # сигнал). При 0 дБ (gain_linear == 1.0) умножения нет — быстрый путь.
        if data.shape[0] > 0 and self._gain_linear != 1.0:
            data = apply_gain(data, self._gain_linear)
        if data.shape[0] > 0:
            cap48 = int(self._pcm48.shape[0])
            w = self._pcm48_w
            take = min(data.shape[0], cap48)
            first48 = min(take, cap48 - w)
            np.copyto(self._pcm48[w : w + first48], data[:first48])
            rest48 = take - first48
            if rest48 > 0:
                np.copyto(self._pcm48[0:rest48], data[first48:take])
            self._pcm48_w = (w + take) % cap48
            self._pcm48_frames = min(cap48, self._pcm48_frames + take)

            # v3.0.1: приёмники записи (AudioRecorder) — рабочий поток, не аудио-колбэк
            if self._taps:
                for _tap in tuple(self._taps):
                    try:
                        _tap(data)
                    except Exception:
                        pass

            acc = float(np.dot(data, data))
            rms = math.sqrt(acc / float(data.shape[0])) if acc > 0.0 else 0.0
            db = _db(rms)
            # сглаживание VU: быстрая атака / медленный спад
            prev = self._level_db
            self._level_db = db if db > prev else (prev * 0.75 + db * 0.25)
            self._gate_open = self._gate.update(self._level_db)
            # Правка C: CLIP-латч — уровень >= CLIP_DB продлевает окно на 1.5 с
            now_c = time.monotonic()
            self._clip_until_ts = update_clip(self._level_db, now_c, self._clip_until_ts)
            self._clip = bool(self._clip_until_ts > now_c)

        if self._peak_hold_until and time.perf_counter() > self._peak_hold_until:
            self._peak_db = max(DB_FLOOR, self._peak_db - 12.0)
            self._peak_hold_until = time.perf_counter() + 0.25

    def read_pcm48(self, max_frames: int = 0) -> np.ndarray:
        """Последние кадры готового потока 48 кГц (моно, float32) — задел под E2."""
        n = int(self._pcm48_frames)
        if max_frames and max_frames > 0:
            n = min(n, int(max_frames))
        if n <= 0:
            return np.zeros((0,), dtype=np.float32)
        cap = int(self._pcm48.shape[0])
        start = (self._pcm48_w - n) % cap
        first = min(n, cap - start)
        out = self._pcm48[start : start + first].copy()
        rest = n - first
        if rest > 0:
            out = np.concatenate([out, self._pcm48[0:rest]])
        return out

    # --- Quick Ping Check ---

    def start_ping_check(self, clicks: int = PING_CLICKS, device_index: int | None = None) -> bool:
        """Клики 120 BPM + детекция атак входа; результат — в ping_result.

        Правка E: device_index — индекс ВЫБРАННОГО устройства вывода (None →
        системное по умолчанию). Раньше клики всегда уходили на default-выход,
        и задержка измерялась не для того устройства, которое слушает музыку.
        """
        if sd is None or not self.is_running or self._ping_active:
            return False
        try:
            self._ping_device_index = device_index
            total_clicks = max(PING_MIN_CLICKS, min(PING_MAX_CLICKS, int(clicks)))
            self._ping_clicks_total = total_clicks
            self._ping_onsets = []
            self._ping_click_times = []
            self._ping_result = None
            self._ping_prev_above = False
            self._ping_last_onset = -1e9
            self._ping_t0 = time.perf_counter()
            self._ping_duration = PING_PERIOD_SEC * total_clicks + 1.0

            total_frames = int(round((PING_PERIOD_SEC * total_clicks + 0.2) * TARGET_SAMPLE_RATE))
            buf = np.zeros((total_frames,), dtype=np.float32)
            click = _make_click(int(0.004 * TARGET_SAMPLE_RATE))
            frames: list[int] = []
            for i in range(total_clicks):
                cf = int(round((i + 0.5) * PING_PERIOD_SEC * TARGET_SAMPLE_RATE))
                if cf + click.shape[0] <= total_frames:
                    buf[cf : cf + click.shape[0]] = click
                frames.append(cf)
            self._ping_click_buf = buf
            self._ping_click_frames = frames
            self._ping_click_cursor = 0

            self._ping_click_stream = sd.OutputStream(
                device=device_index,
                samplerate=TARGET_SAMPLE_RATE,
                channels=1,
                dtype="float32",
                blocksize=self._blocksize,
                callback=self._ping_click_callback,
            )
            self._ping_out_latency = float(getattr(self._ping_click_stream, "latency", 0.0) or 0.0)
            self._ping_click_stream.start()
            self._ping_active = True
            return True
        except Exception as exc:
            self._error = repr(exc)
            self._ping_active = False
            self._close_ping_clicks()
            return False

    def cancel_ping_check(self) -> None:
        self._ping_active = False
        self._close_ping_clicks()

    def _close_ping_clicks(self) -> None:
        st = self._ping_click_stream
        self._ping_click_stream = None
        self._ping_click_buf = None
        if st is None:
            return
        try:
            st.stop()
        except Exception:
            pass
        try:
            st.close()
        except Exception:
            pass

    def _ping_click_callback(self, outdata, frames, time_info, status) -> None:
        try:
            n = int(frames)
            outdata.fill(0.0)
            buf = self._ping_click_buf
            if buf is None:
                return
            c = self._ping_click_cursor
            end = c + n
            t_cb = time.perf_counter()
            sr = float(TARGET_SAMPLE_RATE)
            lat = float(self._ping_out_latency)
            for cf in self._ping_click_frames:
                if c <= cf < end:
                    # момент, когда клик реально слышен (с учётом задержки вывода)
                    self._ping_click_times.append(t_cb + (cf - c) / sr + lat)
            take = min(n, max(0, int(buf.shape[0]) - c))
            if take > 0:
                np.copyto(outdata[:take, 0], buf[c : c + take])
            self._ping_click_cursor = end
        except Exception:
            pass

    def _ping_detect(self, db: float, buf: np.ndarray, n: int) -> None:
        """Детекция атаки в колбэке входа (только в режиме калибровки)."""
        now = time.perf_counter()
        thr = max(ONSET_ABS_DB, self._gate.threshold_db + ONSET_RISE_DB)
        above = db >= thr
        was = self._ping_prev_above
        self._ping_prev_above = above
        if not above or was:
            return
        if (now - self._ping_last_onset) < ONSET_REFRACTORY_SEC:
            return
        self._ping_last_onset = now
        # Правка B: db/thr — в «усиленной» шкале, а buf — сырой сигнал, поэтому
        # порог амплитуды переводим обратно в сырую шкалу (минус gain_db).
        amp = 10.0 ** ((thr - self._gain_db) / 20.0)
        idx = 0
        try:
            absbuf = np.abs(buf[:n])
            if float(absbuf.max()) >= amp:
                idx = int(np.argmax(absbuf >= amp))
        except Exception:
            idx = 0
        self._ping_onsets.append(now + idx / float(max(1, self._device_sr)))
        if len(self._ping_onsets) >= self._ping_clicks_total:
            self._finish_ping()

    def _finish_ping(self) -> None:
        if not self._ping_active:
            return
        self._ping_active = False
        try:
            self._ping_result = QuickPingCheck(PING_PERIOD_SEC, self._ping_clicks_total).result(
                list(self._ping_click_times), list(self._ping_onsets), output_latency_sec=0.0
            )
        except Exception:
            self._ping_result = PingResult(ok=False)
        self._close_ping_clicks()
