from __future__ import annotations

import importlib
import os
from fractions import Fraction
from typing import Callable, Optional

import numpy as np

try:  # v3.0.0: numba JIT для горячего цикла ресемплинга; без numba — чистый numpy.
    from numba import njit as _njit
except Exception:  # pragma: no cover - numba необязательна (ImportError и др.)
    _njit = None

# --- v3.0.0 (приоритет 2): scipy.signal.resample_poly как опция ресемплинга -----
# Импорт ленивый и через importlib.import_module: scipy тяжёлый (старт и .exe),
# а при его отсутствии работает numba/numpy-путь (поведение идентично).
_SCIPY_RESAMPLE_POLY = None
_SCIPY_PROBED = False
# v3.0.0: scipy.signal.resample_poly в resample_linear — ОПЦИЯ (по умолчанию ВЫКЛ).
# Причина: phase accumulator даёт точную линейную интерполяцию (контракт
# core/mp3_resampler.py и core/pitch_shift.py: рампы сегментов совпадают
# по краям), а полифазный FIR сглаживает края сегментов и сдвигает значения.
# Включается переменной окружения GPS_SCIPY_LINEAR=1 или set_scipy_linear_enabled(True).
# В resample_to_rate (пересчёт частоты MP3/WAW) scipy работает по умолчанию.
SCIPY_LINEAR_ENABLED = str(os.environ.get("GPS_SCIPY_LINEAR", "")).strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

# --- v3.0.0: pyrubberband — ОСНОВНОЙ движок time-stretch, включён по умолчанию --
# Решение пользователя: качество замедления важнее размера, поэтому rubberband.exe
# кладётся в комплект (.spec -> корень сборки), а pyrubberband работает сразу.
# Отключить: GPS_RUBBERBAND=0 или set_rubberband_enabled(False) -> audiotsm WSOLA.
# Нет бинарника/пакета или он упал -> тихий fallback на audiotsm WSOLA (как раньше).
_RB_ENV = str(os.environ.get("GPS_RUBBERBAND", "1")).strip().lower()
RUBBERBAND_ENABLED = _RB_ENV not in ("0", "false", "no", "off")
_RUBBERBAND_STRETCH = None
_RUBBERBAND_PROBED = False

MAX_STRETCH_SECONDS = 30.0
MIN_SAMPLES_FOR_WSOLA = 4096
# Размер чанка при линейном ресемплинге: ограничивает временные массивы
# (262144 сэмпла ≈ 1 МБ на канал), чтобы пик памяти был ≈ src + out.
RESAMPLE_CHUNK = 1 << 18

if _njit is not None:

    @_njit(cache=True, nogil=True)
    def _resample_linear_core(data, out, out_start, out_end, pos, inc, last):
        channels = data.shape[1]
        for j in range(out_end - out_start):
            p = pos + inc * np.float64(j)
            i = int(p)
            if i < 0:
                i = 0
            elif i > last:
                i = last
            ni = i + 1
            if ni > last:
                ni = last
            frac = np.float32(p - i)
            one_minus = 1.0 - np.float64(frac)
            o = out_start + j
            for c in range(channels):
                out[o, c] = np.float32(data[i, c] * one_minus + data[ni, c] * frac)

else:  # pragma: no cover - fallback без numba
    _resample_linear_core = None


def _get_scipy_resample_poly():
    """Ленивая загрузка scipy.signal.resample_poly (None, если scipy недоступна)."""
    global _SCIPY_RESAMPLE_POLY, _SCIPY_PROBED
    if _SCIPY_PROBED:
        return _SCIPY_RESAMPLE_POLY
    _SCIPY_PROBED = True
    try:
        mod = importlib.import_module("scipy.signal")
        _SCIPY_RESAMPLE_POLY = getattr(mod, "resample_poly", None)
    except Exception:
        _SCIPY_RESAMPLE_POLY = None
    return _SCIPY_RESAMPLE_POLY


def _rubberband_bundled_dirs() -> list[str]:
    """Папки, где может лежать вложенный rubberband.exe (в т.ч. внутри .exe-сборки)."""
    import sys

    dirs: list[str] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        dirs.append(str(meipass))  # PyInstaller распаковывает бинарники сюда
    if getattr(sys, "frozen", False):
        dirs.append(os.path.dirname(os.path.abspath(sys.executable)))
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    dirs.append(os.path.join(root, "resources", "bin"))
    dirs.append(root)
    return dirs


def rubberband_cli_available() -> bool:
    """Есть ли бинарник rubberband: в PATH или вложенный рядом с программой.

    pyrubberband вызывает CLI через subprocess, поэтому без бинарника движок не
    запустится. Найденную вложенную папку добавляем в PATH, чтобы subprocess
    внутри pyrubberband нашёл его по имени.
    """
    try:
        import shutil

        bin_name = "rubberband"
        try:
            mod = importlib.import_module("pyrubberband.pyrb")
            bin_name = str(getattr(mod, "__RUBBERBAND_UTIL", bin_name) or bin_name)
        except Exception:
            pass
        if shutil.which(bin_name) is not None:
            return True
        names = [bin_name]
        if not bin_name.lower().endswith(".exe"):
            names.append(bin_name + ".exe")
        for folder in _rubberband_bundled_dirs():
            for name in names:
                cand = os.path.join(folder, name)
                if os.path.isfile(cand):
                    path_env = os.environ.get("PATH", "")
                    if folder not in path_env.split(os.pathsep):
                        os.environ["PATH"] = folder + os.pathsep + path_env
                    return True
        return False
    except Exception:
        return False


def _get_rubberband_stretch():
    """Ленивая загрузка pyrubberband (time_stretch в 0.4 / stretch в старых версиях).

    Возвращает None, если пакета нет ИЛИ нет бинарника rubberband: pyrubberband
    работает через subprocess, поэтому без CLI движок всё равно не запустится
    (сразу уходим в audiotsm, без лишних попыток).
    """
    global _RUBBERBAND_STRETCH, _RUBBERBAND_PROBED
    if _RUBBERBAND_PROBED:
        return _RUBBERBAND_STRETCH
    _RUBBERBAND_PROBED = True
    _RUBBERBAND_STRETCH = None
    try:
        mod = importlib.import_module("pyrubberband")
    except Exception:
        return None
    fn = None
    for name in ("time_stretch", "stretch"):
        cand = getattr(mod, name, None)
        if callable(cand):
            fn = cand
            break
    if fn is None or not rubberband_cli_available():
        return None
    _RUBBERBAND_STRETCH = fn
    return _RUBBERBAND_STRETCH


def rubberband_available() -> bool:
    """True, если pyrubberband установлена И есть бинарник rubberband (движок рабочий)."""
    return _get_rubberband_stretch() is not None


def set_rubberband_enabled(enabled: bool) -> None:
    """Включает/выключает pyrubberband как движок time-stretch (fallback — audiotsm)."""
    global RUBBERBAND_ENABLED
    RUBBERBAND_ENABLED = bool(enabled)


_RB_ENV_DISABLED = _RB_ENV in ("0", "false", "no", "off")


def apply_rubberband_feature_flag(enabled: bool) -> bool:
    """v3.0.1: применить флаг use_pyrubberband из settings.json.

    Приоритет: env GPS_RUBBERBAND=0 (false/no/off) — всегда audiotsm, флаг игнорируется;
    иначе флаг решает: True → pyrubberband (если пакет и бинарник найдены, иначе тихий
    fallback на audiotsm), False → audiotsm WSOLA.
    Возвращает итоговое значение RUBBERBAND_ENABLED.
    """
    if _RB_ENV_DISABLED:
        set_rubberband_enabled(False)
        return bool(RUBBERBAND_ENABLED)
    set_rubberband_enabled(bool(enabled))
    return bool(RUBBERBAND_ENABLED)


def set_scipy_linear_enabled(enabled: bool) -> None:
    """Включает/выключает scipy.signal.resample_poly в resample_linear (по умолчанию выкл.)."""
    global SCIPY_LINEAR_ENABLED
    SCIPY_LINEAR_ENABLED = bool(enabled)


def _resample_poly_exact(data: np.ndarray, target: int, resample_poly, up=None, down=None) -> np.ndarray:
    """resample_poly по рациональному отношению + подгонка длины ровно к target.

    scipy.signal.resample_poly даёт длину ceil(n * up / down); если она
    отличается от target на 1–2 сэмпла, хвост обрезается или дополняется нулями.
    """
    n = int(data.shape[0])
    if up is None or down is None:
        frac = Fraction(int(target), n)
        up, down = frac.numerator, frac.denominator
    out = resample_poly(data, int(up), int(down), axis=0)
    out = np.asarray(out, dtype=np.float32)
    if out.ndim == 1:
        out = out.reshape(-1, 1)
    if out.shape[0] > target:
        out = out[:target]
    elif out.shape[0] < target:
        pad = np.zeros((target - out.shape[0], out.shape[1]), dtype=np.float32)
        out = np.vstack([out, pad])
    return np.ascontiguousarray(out, dtype=np.float32)


def _stretch_rubberband(buf: np.ndarray, speed: float, sample_rate: int, target_len: int, stretch_fn) -> np.ndarray:
    """pyrubberband.stretch (Rubber Band, фазовый вокодер) канал за каналом.

    Выход — ровно (target_len, channels) float32; при любой ошибке вызывающий
    код падает обратно на audiotsm WSOLA.
    """
    data = np.asarray(buf, dtype=np.float32)
    if data.ndim == 1:
        data = data.reshape(-1, 1)
    channels = int(data.shape[1])
    parts = []
    for c in range(channels):
        ch = np.ascontiguousarray(data[:, c], dtype=np.float32)
        res = np.asarray(stretch_fn(ch, float(sample_rate), rate=float(speed)), dtype=np.float32)
        if res.ndim > 1:
            res = res.reshape(-1)
        parts.append(res)
    max_len = max((int(p.shape[0]) for p in parts), default=0)
    out = np.zeros((max_len, channels), dtype=np.float32)
    for c, p in enumerate(parts):
        out[: p.shape[0], c] = p
    if out.shape[0] > target_len:
        out = out[:target_len]
    elif out.shape[0] < target_len:
        pad = np.zeros((target_len - out.shape[0], channels), dtype=np.float32)
        out = np.vstack([out, pad])
    return np.ascontiguousarray(out, dtype=np.float32)


def resample_fast(buf: np.ndarray, speed: float) -> np.ndarray:
    """Быстрый fallback: меняет скорость, но меняет и тон."""
    if buf.size == 0:
        return buf.astype(np.float32, copy=False)
    n = buf.shape[0]
    if abs(speed - 1.0) < 1e-3 or n == 0:
        return buf.astype(np.float32, copy=False)
    target_len = max(1, int(round(n / max(0.10, float(speed)))))
    idx = np.minimum(n - 1, (np.arange(target_len, dtype=np.int64) * n) // target_len)
    return buf[idx].astype(np.float32, copy=False)


def stretch_wsola(
    buf: np.ndarray,
    speed: float,
    sample_rate: int,
    max_seconds: Optional[float] = None,
    min_samples: int = MIN_SAMPLES_FOR_WSOLA,
    use_rubberband: Optional[bool] = None,
) -> tuple[np.ndarray, str, str]:
    """
    Pitch-preserving time-stretch: audiotsm WSOLA (или pyrubberband, если включена).
    Возвращает (буфер, движок, ошибка).
    движок = 'wsola' | 'rubberband' | 'resample' | 'none'.
    Выход: точно (round(N / speed), channels) float32.

    C3: max_seconds / min_samples — необязательные границы (по умолчанию
    MAX_STRETCH_SECONDS и MIN_SAMPLES_FOR_WSOLA) для вызова из core/pitch_shift.py,
    где после ресемпла вход может быть длиннее 30 секунд. Старые вызовы
    stretch_wsola(buf, speed, sr) работают как раньше.

    v3.0.0 (приоритет 3): use_rubberband=None → берётся модульный флаг
    RUBBERBAND_ENABLED (env GPS_RUBBERBAND=1 / set_rubberband_enabled(True)).
    Если pyrubberband недоступна или упала — тихий fallback на audiotsm WSOLA.
    """
    if buf.shape[0] == 0 or abs(speed - 1.0) < 1e-3:
        return buf.astype(np.float32, copy=False), "none", ""

    n = buf.shape[0]
    target_len = max(1, int(round(n / max(0.10, float(speed)))))
    limit_sec = MAX_STRETCH_SECONDS if max_seconds is None else float(max_seconds)
    min_len = max(0, int(min_samples))
    if n < min_len or n > int(limit_sec * float(sample_rate)):
        return resample_fast(buf, speed), "resample", "len_out_of_range"

    # v3.0.0: опциональный Rubber Band (фазовый вокодер) — только если включён
    want_rb = RUBBERBAND_ENABLED if use_rubberband is None else bool(use_rubberband)
    if want_rb:
        rb_stretch = _get_rubberband_stretch()
        if rb_stretch is not None:
            try:
                out_rb = _stretch_rubberband(buf, speed, sample_rate, target_len, rb_stretch)
                return out_rb, "rubberband", ""
            except Exception:
                pass  # fallback на audiotsm WSOLA ниже

    try:
        from audiotsm import wsola
        from audiotsm.io.array import ArrayReader, ArrayWriter

        audio_cn = np.ascontiguousarray(buf.T, dtype=np.float32)
        channels = audio_cn.shape[0]

        reader = ArrayReader(audio_cn)
        writer = ArrayWriter(channels=channels)
        tsm = wsola(channels=channels, speed=float(speed))
        tsm.run(reader, writer)

        out_cn = np.asarray(writer.data, dtype=np.float32)
        out = out_cn.T

        if out.shape[0] > target_len:
            out = out[:target_len]
        elif out.shape[0] < target_len:
            pad = np.zeros((target_len - out.shape[0], out.shape[1]), dtype=np.float32)
            out = np.vstack([out, pad])

        return out.astype(np.float32, copy=False), "wsola", ""
    except Exception as exc:
        return resample_fast(buf, speed), "resample", repr(exc)


def _resample_chunks_numpy(
    data: np.ndarray,
    out: np.ndarray,
    target: int,
    channels: int,
    inc: float,
    last: int,
    is_cancelled: Optional[Callable[[], bool]],
    on_progress: Optional[Callable[[float], None]],
) -> bool:
    """Чанковый проход ресемплинга на чистом numpy (fallback без numba).

    Возвращает True, если расчёт дошёл до конца, и False при отмене.
    """
    pos = 0.0
    o0 = 0
    while o0 < target:
        if callable(is_cancelled) and is_cancelled():
            return False
        o1 = min(target, o0 + RESAMPLE_CHUNK)
        count = o1 - o0
        positions = pos + inc * np.arange(count, dtype=np.float64)
        idx = positions.astype(np.int64)
        np.clip(idx, 0, last, out=idx)
        frac = (positions - idx).astype(np.float32)
        idx_next = np.minimum(idx + 1, last)
        one_minus = 1.0 - frac
        for c in range(channels):
            out[o0:o1, c] = data[idx, c] * one_minus + data[idx_next, c] * frac
        pos += inc * count
        o0 = o1
        if callable(on_progress):
            on_progress(o0 / float(target))
    return True


def _resample_chunks_numba(
    data: np.ndarray,
    out: np.ndarray,
    target: int,
    channels: int,
    inc: float,
    last: int,
    is_cancelled: Optional[Callable[[], bool]],
    on_progress: Optional[Callable[[float], None]],
) -> bool:
    """Чанковый проход ресемплинга через numba-ядро (отмена/прогресс — в Python)."""
    pos = 0.0
    o0 = 0
    while o0 < target:
        if callable(is_cancelled) and is_cancelled():
            return False
        o1 = min(target, o0 + RESAMPLE_CHUNK)
        _resample_linear_core(data, out, o0, o1, pos, inc, last)
        pos += inc * float(o1 - o0)
        o0 = o1
        if callable(on_progress):
            on_progress(o0 / float(target))
    return True


def resample_linear(
    buf: np.ndarray,
    target_len: int,
    is_cancelled: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[float], None]] = None,
) -> np.ndarray:
    """Линейный ресемплинг (phase accumulator) — float32, чанками.

    Меняет длину буфера, сохраняя число каналов и тон. Шаг фазы
    (n - 1) / (target_len - 1) исключает дрейф длины на дробных
    коэффициентах (44.1 -> 48 кГц, 22.05 -> 48 кГц и т.п.).
    Временные массивы ограничены одним чанком (RESAMPLE_CHUNK сэмплов),
    поэтому пик памяти ≈ src + out (без float64-копий всего буфера).

    v3.0.0: горячий цикл считает numba-ядро (@njit(cache=True)), Python-обёртка
    режет работу на чанки и между чанками проверяет is_cancelled / зовёт
    on_progress (numba Python-callables не принимает). Если numba недоступна
    (ImportError) или ядро не скомпилировалось — работает тот же алгоритм на
    чистом numpy (результат идентичен).

    При отмене (is_cancelled() -> True) возвращает пустой массив (0, channels).
    """
    if buf is None:
        return np.zeros((0, 0), dtype=np.float32)
    data = np.asarray(buf, dtype=np.float32)
    if data.size == 0:
        return data
    if data.ndim == 1:
        data = data.reshape(-1, 1)
    n = int(data.shape[0])
    channels = int(data.shape[1])
    target = int(target_len)
    if n <= 0 or channels <= 0 or target <= 0:
        return np.zeros((0, max(0, channels)), dtype=np.float32)
    if target == n:
        return data.astype(np.float32, copy=False)
    if target == 1:
        return np.ascontiguousarray(data[:1], dtype=np.float32)

    # v3.0.0 (приоритет 2): полифазный FIR scipy — ОПЦИЯ (SCIPY_LINEAR_ENABLED,
    # по умолчанию выкл.: тесты mp3_resampler/pitch_shift требуют точную линейную
    # интерполяцию кромок сегментов). Включённая опция работает, только если
    # отношение target/n — «простое» рациональное (знаменатель <= 1000).
    resample_poly = _get_scipy_resample_poly() if SCIPY_LINEAR_ENABLED else None
    if resample_poly is not None:
        frac = Fraction(target, n)
        if frac.denominator <= 1000 and frac.numerator <= 4096:
            if callable(is_cancelled) and is_cancelled():
                return np.zeros((0, channels), dtype=np.float32)
            if callable(on_progress):
                on_progress(0.0)
            try:
                out_s = _resample_poly_exact(data, target, resample_poly, frac.numerator, frac.denominator)
            except Exception:
                out_s = None
            if out_s is not None:
                if callable(is_cancelled) and is_cancelled():
                    return np.zeros((0, channels), dtype=np.float32)
                if callable(on_progress):
                    on_progress(1.0)
                return out_s

    out = np.empty((target, channels), dtype=np.float32)
    inc = (n - 1) / float(target - 1)
    last = n - 1
    if _resample_linear_core is not None:
        try:
            done = _resample_chunks_numba(
                data, out, target, channels, inc, last, is_cancelled, on_progress
            )
        except Exception:
            done = _resample_chunks_numpy(
                data, out, target, channels, inc, last, is_cancelled, on_progress
            )
    else:
        done = _resample_chunks_numpy(
            data, out, target, channels, inc, last, is_cancelled, on_progress
        )
    if not done:
        return np.zeros((0, channels), dtype=np.float32)
    return out


def resample_to_rate(
    buf: np.ndarray,
    orig_sr: int,
    target_sr: int,
    is_cancelled: Optional[Callable[[], bool]] = None,
    on_progress: Optional[Callable[[float], None]] = None,
) -> np.ndarray:
    """Приводит буфер к целевой частоте дискретизации.

    v3.0.0 (приоритет 2): если scipy доступна — полифазный FIR
    scipy.signal.resample_poly(up/down через Fraction.limit_denominator(1000));
    отмена и прогресс проверяются до/после вызова (on_progress(0.0) → (1.0)).
    Без scipy (ImportError) — прежний путь: resample_linear (numba/numpy).

    При совпадении частот возвращает исходный массив без копирования.
    """
    sr_in = int(orig_sr)
    sr_out = int(target_sr)
    if sr_in <= 0 or sr_out <= 0:
        raise ValueError("sample rate должен быть больше нуля")
    data = np.asarray(buf, dtype=np.float32)
    if data.size == 0 or sr_in == sr_out:
        return data
    n = int(data.shape[0])
    target = max(1, int(round(n * float(sr_out) / float(sr_in))))

    resample_poly = _get_scipy_resample_poly()
    if resample_poly is not None:
        data2 = data.reshape(-1, 1) if data.ndim == 1 else data
        channels = int(data2.shape[1])
        if callable(is_cancelled) and is_cancelled():
            return np.zeros((0, channels), dtype=np.float32)
        if callable(on_progress):
            on_progress(0.0)
        frac = Fraction(sr_out, sr_in).limit_denominator(1000)
        try:
            out = _resample_poly_exact(data2, target, resample_poly, frac.numerator, frac.denominator)
        except Exception:
            out = None
        if out is not None:
            if callable(is_cancelled) and is_cancelled():
                return np.zeros((0, channels), dtype=np.float32)
            if callable(on_progress):
                on_progress(1.0)
            return out

    return resample_linear(data, target, is_cancelled=is_cancelled, on_progress=on_progress)