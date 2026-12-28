"""E2 (v3.0.0): Feedback Mode — анализ сыгранного и сравнение с эталоном табулатуры.

Решение пользователя: ВАРИАНТ B — librosa (проверенные алгоритмы). librosa
установлена в .venv и входит ТОЛЬКО в pro-профиль (.exe); в light-профиле её
нет — тогда `librosa_available() == False`, все функции возвращают пустые
результаты, приложение работает как раньше (никаких падений).

Замер производительности на 8-секундном чанке (48 кГц, синтетика E2..E4):
    pyin 48 кГц, frame_length=2048, hop_length=512  — 4.57 с  (слишком долго)
    pyin 48 кГц, hop_length=1024                    — 2.29 с  (слишком долго)
    ресемплинг 48 кГц → 16 кГц (librosa.resample)   — 0.05 с
    pyin 16 кГц, frame_length=1024, hop_length=512  — 1.53 с  ← ВЫБРАНО (< 2 с)
    onset_strength + onset_detect (48 кГц, hop 256) — 0.19 с
    chroma_cqt (48 кГц, hop 1024)                   — 0.35 с
    DTW по 3 с хрома                               — 0.76 с
Итого один 8-секундный чанк: ≈ 1.7–2.1 с в фоновом потоке (чанк приходит раз в
8 с) — реального времени хватает с запасом.

Что внутри:
• pitch_detect(buf, sr)  → list[NoteEvent]   (librosa.pyin, fmin=E2, fmax=E6)
• onset_detect(buf, sr)  → list[OnsetEvent]  (onset_strength + onset_detect)
• chroma_detect(buf, sr) → list[ChordEvent]  (chroma_cqt + шаблоны аккордов:
  maj / min / 7 / maj7 / m7 / dim / aug / sus2 / sus4)
• auto_mode_select(measure_notes) → "mono" | "chord" | "rhythm"
  (> 50% одиночных нот в такте → mono, иначе chord; "rhythm" — если высоты
  вообще не определены, только атаки)
• compare_with_expected(detected, expected, tolerance_ms, input_offset_ms)
  → list[ComparisonResult]: статусы early / ok / late / wrong_note / missed;
  компенсация задержки входа: t_comp = detected_time_ms − input_offset_ms
• dtw_align(detected, expected) → list[DtwMatch] (librosa.sequence.dtw — когда
  пользователь «съехал» по темпу и простое сравнение по времени не работает)
• analyze_chunk(...) и FeedbackAnalyzer — фоновый конвейер:
  AudioIn.read_pcm48() → 8-секундные чанки → анализ в потоке → очередь → UI.

Инварианты: никаких Qt-вызовов и никакой работы с аудио-колбэком; input_offset_ms
применяется ТОЛЬКО к входу (не смешивать с sync_offset_ms и mp3_offset_ms);
ошибки не бросаются наружу — возвращаются пустые списки/статусы.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Iterable, Optional

import numpy as np

try:  # librosa есть только в pro-профиле; в light — graceful degradation
    import librosa as _librosa
except Exception:  # pragma: no cover - light-профиль / окружение без librosa
    _librosa = None

ANALYSIS_SR = 16000          # частота для pyin (замер: 1.53 с на 8 с вместо 4.57 с)
PITCH_FRAME = 1024
PITCH_HOP = 512
PITCH_FMIN_NOTE = "E2"       # 82.41 Гц — нижняя струна гитары
PITCH_FMAX_NOTE = "E6"       # 1318.5 Гц — верх ладов
PITCH_MIN_DURATION_MS = 50.0
PITCH_MIN_VOICED_PROB = 0.30

ONSET_HOP = 256              # 5.33 мс при 48 кГц
CHROMA_HOP = 1024
CHORD_MIN_SCORE = 0.55
CHORD_MIN_DURATION_MS = 120.0

DEFAULT_TOLERANCE_MS = 60.0
MAX_DEVIATION_MS = 400.0
WRONG_NOTE_SEMITONES = 1     # допуск по высоте: ±1 полутон (легато/бенды)

CHUNK_SECONDS = 2.0          # E2: задержка обратной связи (замер: 2 с чанк → 0.66 с анализ)

STATUS_EARLY = "early"
STATUS_OK = "ok"
STATUS_LATE = "late"
STATUS_WRONG_NOTE = "wrong_note"
STATUS_MISSED = "missed"

MODE_AUTO = "auto"
MODE_MONO = "mono"
MODE_CHORD = "chord"
MODE_RHYTHM = "rhythm"

# Шаблоны аккордов: интервалы от тоники (в полутонах).
CHORD_QUALITIES = {
    "maj": (0, 4, 7),
    "min": (0, 3, 7),
    "7": (0, 4, 7, 10),
    "maj7": (0, 4, 7, 11),
    "m7": (0, 3, 7, 10),
    "dim": (0, 3, 6),
    "aug": (0, 4, 8),
    "sus2": (0, 2, 7),
    "sus4": (0, 5, 7),
}
NOTE_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def librosa_available() -> bool:
    """True, если librosa установлена (pro-профиль). В light-профиле — False."""
    return _librosa is not None


def warmup_sync() -> bool:
    """Прогрев librosa/numba: pyin + onset + chroma на 0.5 с синуса (JIT в фоне).

    Первый вызов pyin в процессе тратит ~10 с на JIT-компиляцию (numba внутри
    librosa); прогрев при старте приложения делает первый чанк быстрым (0.66 с).
    """
    if _librosa is None:
        return False
    try:
        sr = ANALYSIS_SR
        t = np.arange(int(0.5 * sr), dtype=np.float64) / float(sr)
        buf = (0.3 * np.sin(2.0 * np.pi * 110.0 * t)).astype(np.float32)
        _librosa.pyin(
            buf,
            fmin=_librosa.note_to_hz(PITCH_FMIN_NOTE),
            fmax=_librosa.note_to_hz(PITCH_FMAX_NOTE),
            sr=sr,
            frame_length=PITCH_FRAME,
            hop_length=PITCH_HOP,
        )
        env = _librosa.onset.onset_strength(y=buf, sr=sr, hop_length=ONSET_HOP)
        _librosa.onset.onset_detect(onset_envelope=env, sr=sr, hop_length=ONSET_HOP, units="frames")
        _librosa.feature.chroma_cqt(y=buf, sr=sr, hop_length=CHROMA_HOP)
        return True
    except Exception:
        return False


def warmup_async(on_done=None):
    """Запускает warmup_sync() в фоновом daemon-потоке (UI не блокируется).

    В light-профиле (librosa нет) тихо ничего не делает и возвращает None.
    """
    if _librosa is None:
        return None

    def _worker():
        ok = warmup_sync()
        if callable(on_done):
            try:
                on_done(ok)
            except Exception:
                pass

    thr = threading.Thread(target=_worker, daemon=True, name="FeedbackWarmup")
    thr.start()
    return thr


def _as_float32_mono(buf) -> np.ndarray:
    data = np.asarray(buf, dtype=np.float32)
    if data.ndim > 1:
        data = data.mean(axis=1).astype(np.float32)
    return data.reshape(-1)


def _hz_to_midi(freq: float) -> float:
    try:
        if not np.isfinite(freq) or freq <= 0:
            return 0.0
        return float(69.0 + 12.0 * np.log2(float(freq) / 440.0))
    except Exception:
        return 0.0


@dataclass
class NoteEvent:
    """Распознанная нота: время в мс от начала чанка, MIDI, длительность."""

    time_ms: float = 0.0
    midi: int = 0
    duration_ms: float = 0.0
    confidence: float = 0.0
    midis: tuple = ()          # для аккорда: все ноты события
    # E2: геометрия ноты из табулатуры (для оверлея на табах/грифе)
    string: int = 0            # струна 1..N, 0 = неизвестно
    fret: int = 0              # лад
    sample: int = 0            # позиция в сэмплах от начала окна


@dataclass
class OnsetEvent:
    """Атака (онсет): время в мс от начала чанка + сила 0..1."""

    time_ms: float = 0.0
    strength: float = 0.0


@dataclass
class ChordEvent:
    """Распознанный аккорд: время/длительность в мс, название и корень."""

    time_ms: float = 0.0
    duration_ms: float = 0.0
    name: str = ""
    root: int = 0              # 0..11 (C..B)
    quality: str = ""
    score: float = 0.0


@dataclass
class ComparisonResult:
    """Результат сравнения одного ожидаемого события с сыгранным."""

    expected_index: int = 0
    status: str = STATUS_MISSED
    deviation_ms: float = 0.0
    expected_midi: int = 0
    detected_midi: int = 0
    expected_time_ms: float = 0.0
    detected_time_ms: float = 0.0
    # E2: геометрия ожидаемой ноты (из expected_from_song) — для оверлея UI
    string: int = 0
    fret: int = 0
    sample: int = 0
    beat: float = 0.0          # заполняет UI (MainWindow) для привязки к дорожке

    @property
    def is_ok(self) -> bool:
        return self.status == STATUS_OK


@dataclass
class DtwMatch:
    """Сопоставление события эталона с сыгранным после DTW-выравнивания."""

    expected_index: int = 0
    detected_index: int = -1
    deviation_ms: float = 0.0


@dataclass
class ChunkResult:
    """Результат анализа одного чанка (отдаётся в UI через очередь)."""

    available: bool = True
    mode_used: str = MODE_AUTO
    notes: list = field(default_factory=list)
    onsets: list = field(default_factory=list)
    chords: list = field(default_factory=list)
    comparisons: list = field(default_factory=list)
    elapsed_ms: float = 0.0
    chunk_seconds: float = 0.0
    error: str = ""


# --- Детекция высоты (YIN через librosa.pyin) ---

def pitch_detect(buf, sr: int = 48000) -> list:
    """YIN (librosa.pyin): возвращает список NoteEvent (время/длительность в мс, MIDI).

    Оптимизация по замеру: вход ресемплируется к 16 кГц (0.05 с), pyin идёт с
    frame_length=1024, hop_length=512 (32 мс) — 1.53 с на 8-секундный чанк.
    Одинаковые соседние voiced-кадры склеиваются в одну ноту (>= 50 мс).
    """
    if _librosa is None:
        return []
    data = _as_float32_mono(buf)
    if data.size < 1024:
        return []
    try:
        sr_in = int(sr) if int(sr or 0) > 0 else 48000
        if sr_in != ANALYSIS_SR:
            data = _librosa.resample(data, orig_sr=sr_in, target_sr=ANALYSIS_SR)
        f0, voiced, vprob = _librosa.pyin(
            data,
            fmin=_librosa.note_to_hz(PITCH_FMIN_NOTE),
            fmax=_librosa.note_to_hz(PITCH_FMAX_NOTE),
            sr=ANALYSIS_SR,
            frame_length=PITCH_FRAME,
            hop_length=PITCH_HOP,
        )
    except Exception:
        return []
    hop_ms = 1000.0 * float(PITCH_HOP) / float(ANALYSIS_SR)
    events: list = []
    cur_midi = None
    cur_start = 0.0
    cur_conf = 0.0
    cur_n = 0
    n_frames = int(len(f0)) if f0 is not None else 0
    for i in range(n_frames):
        f = float(f0[i]) if f0[i] is not None else float("nan")
        v = bool(voiced[i]) if voiced is not None else False
        p = float(vprob[i]) if vprob is not None and np.isfinite(vprob[i]) else 0.0
        midi = int(round(_hz_to_midi(f))) if (v and p >= PITCH_MIN_VOICED_PROB and np.isfinite(f)) else None
        if midi is not None and midi < 24 or (midi is not None and midi > 108):
            midi = None
        if midi is not None and cur_midi is not None and abs(midi - cur_midi) <= 0:
            cur_conf += p
            cur_n += 1
            continue
        if cur_midi is not None:
            dur = i * hop_ms - cur_start
            if dur >= PITCH_MIN_DURATION_MS:
                events.append(
                    NoteEvent(
                        time_ms=round(cur_start, 1),
                        midi=int(cur_midi),
                        duration_ms=round(dur, 1),
                        confidence=round(cur_conf / max(1, cur_n), 3),
                    )
                )
        if midi is not None:
            cur_midi = int(midi)
            cur_start = i * hop_ms
            cur_conf = p
            cur_n = 1
        else:
            cur_midi = None
    if cur_midi is not None:
        dur = n_frames * hop_ms - cur_start
        if dur >= PITCH_MIN_DURATION_MS:
            events.append(
                NoteEvent(
                    time_ms=round(cur_start, 1),
                    midi=int(cur_midi),
                    duration_ms=round(dur, 1),
                    confidence=round(cur_conf / max(1, cur_n), 3),
                )
            )
    return events


# --- Атаки (онсеты) ---

def onset_detect(buf, sr: int = 48000) -> list:
    """Атаки: librosa.onset.onset_strength + onset_detect (48 кГц, hop 256 ≈ 5.3 мс).

    Возвращает list[OnsetEvent] с временем в мс от начала чанка и силой 0..1.
    """
    if _librosa is None:
        return []
    data = _as_float32_mono(buf)
    if data.size < 1024:
        return []
    sr_in = int(sr) if int(sr or 0) > 0 else 48000
    try:
        env = _librosa.onset.onset_strength(y=data, sr=sr_in, hop_length=ONSET_HOP)
        frames = _librosa.onset.onset_detect(
            onset_envelope=env, sr=sr_in, hop_length=ONSET_HOP, backtrack=False, units="frames"
        )
    except Exception:
        return []
    if env is None or len(env) == 0:
        return []
    env = np.asarray(env, dtype=np.float64)
    peak = float(env.max()) if env.size else 0.0
    hop_ms = 1000.0 * float(ONSET_HOP) / float(sr_in)
    out = []
    for f in frames:
        idx = int(f)
        if idx < 0 or idx >= env.size:
            continue
        strength = float(env[idx] / peak) if peak > 0 else 0.0
        out.append(OnsetEvent(time_ms=round(idx * hop_ms, 1), strength=round(min(1.0, strength), 3)))
    return out


# --- Аккорды (хрома + шаблоны) ---

def _chord_templates() -> np.ndarray:
    """Матрица (12*Q, 12): шаблоны аккордов (корень × качество) с нормировкой."""
    rows = []
    for root in range(12):
        for _quality, intervals in CHORD_QUALITIES.items():
            vec = np.zeros(12, dtype=np.float64)
            for iv in intervals:
                vec[(root + int(iv)) % 12] = 1.0
            norm = float(np.linalg.norm(vec))
            rows.append(vec / norm if norm > 0 else vec)
    return np.asarray(rows, dtype=np.float64)


_TEMPLATES = None


def chord_label(root: int, quality: str) -> str:
    """Название аккорда: «C», «Am», «G7», «Cmaj7», «Bdim», «Asus4» и т.п."""
    name = NOTE_NAMES[int(root) % 12]
    if quality == "maj":
        return name
    if quality == "min":
        return name + "m"
    return name + str(quality)


def chroma_detect(buf, sr: int = 48000) -> list:
    """Аккорды: librosa.feature.chroma_cqt + шаблоны (maj/min/7/maj7/m7/dim/aug/sus2/sus4).

    Хрома считается с hop 1024 (≈21 мс при 48 кГц), затем усредняется окном
    CHORD_MIN_DURATION_MS; одинаковые соседние аккорды склеиваются.
    """
    global _TEMPLATES
    if _librosa is None:
        return []
    data = _as_float32_mono(buf)
    if data.size < 4096:
        return []
    sr_in = int(sr) if int(sr or 0) > 0 else 48000
    try:
        chroma = _librosa.feature.chroma_cqt(y=data, sr=sr_in, hop_length=CHROMA_HOP)
    except Exception:
        return []
    if chroma is None or chroma.ndim != 2 or chroma.shape[1] == 0:
        return []
    if _TEMPLATES is None:
        _TEMPLATES = _chord_templates()
    hop_ms = 1000.0 * float(CHROMA_HOP) / float(sr_in)
    frames_per_step = max(1, int(round(CHORD_MIN_DURATION_MS / max(1.0, hop_ms))))
    n_frames = int(chroma.shape[1])
    qualities = list(CHORD_QUALITIES.keys())
    out: list = []
    for start in range(0, n_frames, frames_per_step):
        end = min(n_frames, start + frames_per_step)
        seg = np.asarray(chroma[:, start:end], dtype=np.float64).mean(axis=1)
        norm = float(np.linalg.norm(seg))
        if norm <= 1e-9:
            continue
        seg = seg / norm
        scores = _TEMPLATES @ seg
        best = int(np.argmax(scores))
        score = float(scores[best])
        if score < CHORD_MIN_SCORE:
            continue
        q_count = len(qualities)
        root = best // q_count
        quality = qualities[best % q_count]
        t_ms = start * hop_ms
        dur_ms = (end - start) * hop_ms
        name = chord_label(root, quality)
        if out and out[-1].name == name and abs((out[-1].time_ms + out[-1].duration_ms) - t_ms) <= hop_ms * 2:
            out[-1].duration_ms = round(out[-1].duration_ms + dur_ms, 1)
            out[-1].score = round(max(out[-1].score, score), 3)
        else:
            out.append(
                ChordEvent(
                    time_ms=round(t_ms, 1),
                    duration_ms=round(dur_ms, 1),
                    name=name,
                    root=root,
                    quality=quality,
                    score=round(score, 3),
                )
            )
    return out


# --- Авто-выбор режима анализа ---

def auto_mode_select(measure_notes: Iterable) -> str:
    """Режим анализа такта: "mono" | "chord" | "rhythm".

    Правило: если > 50% событий такта — одиночные ноты → "mono"; иначе, если
    есть события из 2+ нот → "chord"; если высоты вообще не заданы (только
    ритм/приглушённые ноты) → "rhythm". Элементы могут быть NoteEvent,
    объектами с атрибутом `midis` (кортеж) или просто кортежами/списками MIDI.
    """
    total = 0
    single = 0
    multi = 0
    for item in measure_notes or ():
        total += 1
        midis = getattr(item, "midis", None)
        if not midis:
            if isinstance(item, (tuple, list)):
                midis = tuple(item)
            else:
                midi = getattr(item, "midi", None)
                midis = (midi,) if midi else ()
        count = len([m for m in midis if m])
        if count >= 2:
            multi += 1
        elif count == 1:
            single += 1
    if total <= 0:
        return MODE_MONO
    if single / float(total) > 0.5:
        return MODE_MONO
    if multi > 0:
        return MODE_CHORD
    return MODE_RHYTHM


# --- Сравнение сыгранного с эталоном ---

def _expected_midis(item) -> tuple:
    midis = getattr(item, "midis", None)
    if midis:
        return tuple(int(m) for m in midis)
    if isinstance(item, (tuple, list)):
        return tuple(int(m) for m in item)
    root = getattr(item, "root", None)          # ChordEvent: корень 0..11 (pitch class)
    if root is not None and not getattr(item, "midi", 0):
        return (int(root),)
    midi = getattr(item, "midi", None)
    return (int(midi),) if midi else ()


def compare_with_expected(
    detected,
    expected,
    tolerance_ms: float = DEFAULT_TOLERANCE_MS,
    input_offset_ms: int = 0,
    max_deviation_ms: float = MAX_DEVIATION_MS,
) -> list:
    """Сравнение сыгранного с эталоном: early / ok / late / wrong_note / missed.

    detected — list[NoteEvent] (из pitch_detect) или list[OnsetEvent] (ритм);
    expected — list[NoteEvent] эталона (время в мс от того же начала).
    Задержка входа компенсируется ТОЛЬКО здесь:
        t_detected_comp = detected.time_ms − input_offset_ms
    deviation_ms = t_detected_comp − expected.time_ms  (< 0 — раньше, > 0 — позже).
    """
    try:
        tol = max(0.0, float(tolerance_ms))
    except (TypeError, ValueError):
        tol = DEFAULT_TOLERANCE_MS
    try:
        off = float(input_offset_ms or 0)
    except (TypeError, ValueError):
        off = 0.0
    exp_list = list(expected or ())
    det_list = list(detected or ())
    det_times = []
    for d in det_list:
        try:
            t = float(getattr(d, "time_ms", 0.0)) - off
        except (TypeError, ValueError):
            t = 0.0
        det_times.append(t)
    used = [False] * len(det_list)
    results: list = []
    for ei, exp in enumerate(exp_list):
        exp_time = float(getattr(exp, "time_ms", 0.0))
        exp_midis = _expected_midis(exp)
        exp_midi = exp_midis[0] if exp_midis else int(getattr(exp, "midi", 0) or 0)
        best_i = -1
        best_abs = float(max_deviation_ms)
        for di, t in enumerate(det_times):
            if used[di]:
                continue
            d_abs = abs(t - exp_time)
            if d_abs <= best_abs:
                best_abs = d_abs
                best_i = di
        exp_string = int(getattr(exp, "string", 0) or 0)
        exp_fret = int(getattr(exp, "fret", 0) or 0)
        exp_sample = int(getattr(exp, "sample", 0) or 0)
        if best_i < 0:
            results.append(
                ComparisonResult(
                    expected_index=ei,
                    status=STATUS_MISSED,
                    expected_midi=exp_midi,
                    expected_time_ms=exp_time,
                    string=exp_string,
                    fret=exp_fret,
                    sample=exp_sample,
                )
            )
            continue
        used[best_i] = True
        det = det_list[best_i]
        det_midis = getattr(det, "midis", None) or ()
        det_midi = int(det_midis[0]) if det_midis else int(getattr(det, "midi", 0) or 0)
        dev = det_times[best_i] - exp_time
        wrong = False
        if exp_midis and det_midi:
            if len(exp_midis) >= 2:
                # аккорд: ошибка, если сыгранная нота не совпала ни с одной нотой эталона
                wrong = min(abs(det_midi - int(m)) for m in exp_midis) > WRONG_NOTE_SEMITONES
            else:
                wrong = abs(int(exp_midis[0]) - det_midi) > WRONG_NOTE_SEMITONES
        if wrong:
            status = STATUS_WRONG_NOTE
        elif dev < -tol:
            status = STATUS_EARLY
        elif dev > tol:
            status = STATUS_LATE
        else:
            status = STATUS_OK
        results.append(
            ComparisonResult(
                expected_index=ei,
                status=status,
                deviation_ms=round(dev, 1),
                expected_midi=exp_midi,
                detected_midi=det_midi,
                expected_time_ms=exp_time,
                detected_time_ms=round(det_times[best_i], 1),
                string=exp_string,
                fret=exp_fret,
                sample=exp_sample,
            )
        )
    return results


# --- DTW-выравнивание (когда пользователь «съехал» по темпу) ---

def dtw_align(detected, expected) -> list:
    """DTW (librosa.sequence.dtw) по признакам [время_норм, midi_норм].

    Возвращает list[DtwMatch]: для каждого ожидаемого события — индекс
    сыгранного и отклонение в мс (сыгранное − эталон, без компенсации offset).
    Пустой список, если librosa недоступна или последовательности пусты.
    """
    if _librosa is None:
        return []
    exp = list(expected or ())
    det = list(detected or ())
    if not exp or not det:
        return []

    def _features(items) -> np.ndarray:
        times = np.asarray([float(getattr(x, "time_ms", 0.0)) for x in items], dtype=np.float64)
        midis = []
        for x in items:
            mid = _expected_midis(x)
            midis.append(float(mid[0]) if mid else float(getattr(x, "midi", 0) or 0))
        midis_arr = np.asarray(midis, dtype=np.float64)
        span = float(times.max()) if times.size else 0.0
        t_norm = times / span if span > 1.0 else times
        m_norm = midis_arr / 108.0
        return np.stack([t_norm, m_norm], axis=0)

    try:
        X = _features(det)
        Y = _features(exp)
        _D, wp = _librosa.sequence.dtw(X=X, Y=Y, metric="euclidean", backtrack=True)
    except Exception:
        return []
    matches: dict = {}
    for row in wp[::-1]:  # от начала к концу: первая пара для каждого expected
        di = int(row[0])
        ei = int(row[1])
        if ei not in matches:
            matches[ei] = di
    out: list = []
    for ei, exp_item in enumerate(exp):
        di = matches.get(ei, -1)
        if di < 0 or di >= len(det):
            out.append(DtwMatch(expected_index=ei, detected_index=-1))
            continue
        dev = float(getattr(det[di], "time_ms", 0.0)) - float(getattr(exp_item, "time_ms", 0.0))
        out.append(DtwMatch(expected_index=ei, detected_index=di, deviation_ms=round(dev, 1)))
    return out


# --- Эталон из табулатуры (Song → NoteEvent / ChordEvent) ---

def _note_midi(track, note) -> int:
    """MIDI ноты табулатуры: тот же расчёт, что в синтезаторе (строй + каподастр + лад)."""
    try:
        from core.synth_engine import note_to_midi

        return int(note_to_midi(track, note))
    except Exception:
        pass
    try:
        tuning = tuple(getattr(track, "tuning", ()) or ())
        idx = int(getattr(note, "string", 1) or 1) - 1
        base = int(tuning[idx]) if 0 <= idx < len(tuning) else 40
        capo = int(getattr(track, "capo", 0) or 0)
        return max(24, min(108, base + capo + int(getattr(note, "fret", 0) or 0)))
    except Exception:
        return 0


def _chord_event_from_midis(midis, time_ms: float = 0.0, duration_ms: float = 0.0) -> ChordEvent:
    """Аккорд по набору MIDI: ближайший шаблон (maj/min/7/maj7/m7/dim/aug/sus2/sus4).

    Одиночная нота аккордом не считается: возвращается имя ноты (quality="note").
    """
    notes = [int(m) for m in midis if m]
    if len(notes) < 2:
        if notes:
            root = int(notes[0]) % 12
            return ChordEvent(
                time_ms=time_ms,
                duration_ms=duration_ms,
                name=NOTE_NAMES[root],
                root=root,
                quality="note",
                score=1.0,
            )
        return ChordEvent(time_ms=time_ms, duration_ms=duration_ms)
    vec = np.zeros(12, dtype=np.float64)
    for m in midis:
        if m:
            vec[int(m) % 12] = 1.0
    norm = float(np.linalg.norm(vec))
    if norm <= 0:
        return ChordEvent(time_ms=time_ms, duration_ms=duration_ms)
    vec = vec / norm
    templates = _chord_templates()
    scores = templates @ vec
    best = int(np.argmax(scores))
    qualities = list(CHORD_QUALITIES.keys())
    root = best // len(qualities)
    quality = qualities[best % len(qualities)]
    return ChordEvent(
        time_ms=time_ms,
        duration_ms=duration_ms,
        name=chord_label(root, quality),
        root=root,
        quality=quality,
        score=round(float(scores[best]), 3),
    )


def expected_from_song(
    song,
    track_index: int = 0,
    start_sample: int = 0,
    end_sample: int | None = None,
    sample_rate: int = 48000,
    as_chords: bool = False,
) -> list:
    """Эталон для Feedback Mode из табулатуры: ноты дорожки в [start_sample, end_sample).

    Времена — относительно start_sample, в миллисекундах (sample_rate — частота,
    в которой заданы сэмплы Song; по умолчанию 48000). Ноты, начинающиеся в одном
    окне ±30 мс, объединяются в аккорд: NoteEvent.midi — первая нота,
    NoteEvent.midis — все ноты аккорда, string/fret/sample — от первой ноты.
    as_chords=True → list[ChordEvent] (времена/длительности аккордов, root/quality).
    Song не изменяется; при любой ошибке — пустой список.
    """
    try:
        tracks = list(getattr(song, "tracks", None) or [])
        if not tracks:
            return []
        ti = max(0, min(int(track_index or 0), len(tracks) - 1))
        track = tracks[ti]
        sr = int(sample_rate) if int(sample_rate or 0) > 0 else 48000
        s0 = max(0, int(start_sample or 0))
        s1 = None if end_sample is None else int(end_sample)
        notes = []
        for m in getattr(track, "measures", None) or []:
            for b in getattr(m, "beats", None) or []:
                for n in getattr(b, "notes", None) or []:
                    ns = int(getattr(n, "start_sample", 0) or 0)
                    if ns < s0:
                        continue
                    if s1 is not None and ns >= s1:
                        continue
                    notes.append(n)
        if not notes:
            return []
        notes.sort(key=lambda n: (int(getattr(n, "start_sample", 0) or 0), int(getattr(n, "string", 0) or 0)))
        window = int(round(0.030 * sr))  # ±30 мс — окно аккорда
        groups: list = []
        for n in notes:
            ns = int(getattr(n, "start_sample", 0) or 0)
            if groups and abs(ns - groups[-1][0]) <= window:
                groups[-1][1].append(n)
            else:
                groups.append([ns, [n]])
        out: list = []
        for ns, grp in groups:
            midis = tuple(_note_midi(track, n) for n in grp)
            first = grp[0]
            time_ms = round((ns - s0) * 1000.0 / float(sr), 1)
            dur_s = max(1, max(int(getattr(n, "duration_sample", 1) or 1) for n in grp))
            dur_ms = round(dur_s * 1000.0 / float(sr), 1)
            if as_chords:
                out.append(_chord_event_from_midis([m for m in midis if m], time_ms, dur_ms))
                continue
            out.append(
                NoteEvent(
                    time_ms=time_ms,
                    midi=int(midis[0]) if midis else 0,
                    duration_ms=dur_ms,
                    confidence=1.0,
                    midis=midis,
                    string=int(getattr(first, "string", 0) or 0),
                    fret=int(getattr(first, "fret", 0) or 0),
                    sample=int(ns - s0),
                )
            )
        return out
    except Exception:
        return []


# --- Один чанк: полный анализ ---

def analyze_chunk(
    buf,
    sr: int = 48000,
    mode: str = MODE_AUTO,
    expected=None,
    tolerance_ms: float = DEFAULT_TOLERANCE_MS,
    input_offset_ms: int = 0,
    measure_notes=None,
    want_onsets: bool = True,
    want_chords: bool = True,
) -> ChunkResult:
    """Полный анализ одного чанка: атаки, ноты (pyin), аккорды (хрома), сравнение.

    mode: "auto" | "mono" | "chord" | "rhythm". В "auto" режим выбирается по
    measure_notes (если переданы) или по expected (правило auto_mode_select).
    input_offset_ms применяется ТОЛЬКО к сравнению (compare_with_expected).
    """
    t0 = time.perf_counter()
    data = _as_float32_mono(buf)
    sr_in = int(sr) if int(sr or 0) > 0 else 48000
    seconds = float(data.shape[0]) / float(sr_in)
    if not librosa_available():
        return ChunkResult(
            available=False,
            mode_used=mode,
            chunk_seconds=round(seconds, 2),
            error="librosa недоступна (light-профиль)",
        )
    mode_used = mode if mode in (MODE_MONO, MODE_CHORD, MODE_RHYTHM) else MODE_AUTO
    if mode_used == MODE_AUTO:
        basis = measure_notes if measure_notes is not None else expected
        mode_used = auto_mode_select(basis or ())

    onsets = onset_detect(data, sr_in) if (want_onsets or mode_used == MODE_RHYTHM) else []
    notes = pitch_detect(data, sr_in) if mode_used in (MODE_MONO, MODE_CHORD) else []
    chords = chroma_detect(data, sr_in) if (want_chords and mode_used == MODE_CHORD) else []

    comparisons: list = []
    if expected:
        if mode_used == MODE_RHYTHM:
            detected_for_compare = onsets
        elif mode_used == MODE_CHORD and chords:
            detected_for_compare = [
                NoteEvent(time_ms=c.time_ms, midi=0, duration_ms=c.duration_ms, midis=(c.root,))
                for c in chords
            ]
        else:
            detected_for_compare = notes
        comparisons = compare_with_expected(
            detected_for_compare,
            expected,
            tolerance_ms=tolerance_ms,
            input_offset_ms=input_offset_ms,
        )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return ChunkResult(
        available=True,
        mode_used=mode_used,
        notes=notes,
        onsets=onsets,
        chords=chords,
        comparisons=comparisons,
        elapsed_ms=round(elapsed_ms, 1),
        chunk_seconds=round(seconds, 2),
    )


# --- Фоновый конвейер: AudioIn → 8-с чанки → анализ → очередь для UI ---

class FeedbackAnalyzer:
    """Фоновый анализатор E2.

    Пока enabled=True: читает свежие кадры 48 кГц из AudioIn.read_pcm48(),
    копит 8-секундный чанк, анализирует его в своём потоке (не в аудио-колбэке
    и не в UI-потоке) и кладёт ChunkResult в очередь. UI забирает результаты
    через poll() (не блокирует). Никаких Qt-вызовов внутри.
    """

    def __init__(
        self,
        audio_in=None,
        sample_rate: int = 48000,
        chunk_seconds: float = CHUNK_SECONDS,
        mode: str = MODE_AUTO,
        tolerance_ms: float = DEFAULT_TOLERANCE_MS,
        input_offset_ms: int = 0,
        max_results: int = 16,
        song_sample_rate: int = 48000,
    ) -> None:
        self._audio_in = audio_in
        self._sr = int(sample_rate) if int(sample_rate or 0) > 0 else 48000
        self._chunk_seconds = max(1.0, float(chunk_seconds))
        self._chunk_frames = int(round(self._chunk_seconds * self._sr))
        self._mode = mode if mode in (MODE_AUTO, MODE_MONO, MODE_CHORD, MODE_RHYTHM) else MODE_AUTO
        self._tolerance_ms = float(tolerance_ms)
        self._input_offset_ms = int(input_offset_ms or 0)
        self._expected: list = []
        self._measure_notes: list = []
        self._results: deque = deque(maxlen=max(1, int(max_results)))
        self._enabled = False
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._buf = np.zeros((self._chunk_frames,), dtype=np.float32)
        self._fill = 0
        self._last_tick = 0.0
        self._chunks_done = 0
        # E2: эталон «по окну» — провайдеры из UI (Song → expected_from_song)
        self._song_sr = int(song_sample_rate) if int(song_sample_rate or 0) > 0 else 48000
        self._expected_provider: Optional[Callable] = None
        self._position_provider: Optional[Callable] = None
        self._last_window: tuple = (0, 0)

    # --- настройки ---

    @property
    def enabled(self) -> bool:
        return bool(self._enabled)

    @property
    def chunks_done(self) -> int:
        return int(self._chunks_done)

    @property
    def available(self) -> bool:
        return librosa_available()

    def set_audio_in(self, audio_in) -> None:
        self._audio_in = audio_in

    def set_mode(self, mode: str) -> None:
        if mode in (MODE_AUTO, MODE_MONO, MODE_CHORD, MODE_RHYTHM):
            self._mode = mode

    def set_tolerance_ms(self, ms: float) -> None:
        try:
            self._tolerance_ms = max(0.0, float(ms))
        except (TypeError, ValueError):
            pass

    def set_input_offset_ms(self, ms: int) -> None:
        try:
            self._input_offset_ms = int(ms)
        except (TypeError, ValueError):
            pass

    def set_expected(self, events) -> None:
        self._expected = list(events or [])

    def set_measure_notes(self, notes) -> None:
        self._measure_notes = list(notes or [])

    def set_chunk_seconds(self, sec: float) -> None:
        """Длина чанка анализа (2 / 4 / 8 с). Меньше чанк — меньше задержка обратной связи."""
        try:
            val = max(1.0, min(30.0, float(sec)))
        except (TypeError, ValueError):
            return
        if abs(val - self._chunk_seconds) < 1e-6:
            return
        self._chunk_seconds = val
        self._chunk_frames = int(round(self._chunk_seconds * self._sr))
        self._buf = np.zeros((self._chunk_frames,), dtype=np.float32)
        self._fill = 0

    @property
    def chunk_seconds(self) -> float:
        return float(self._chunk_seconds)

    def set_song_sample_rate(self, sr: int) -> None:
        try:
            self._song_sr = int(sr) if int(sr or 0) > 0 else 48000
        except (TypeError, ValueError):
            pass

    def set_expected_provider(self, provider) -> None:
        """callable(start_sample, end_sample) -> list[NoteEvent] (эталон окна из Song)."""
        self._expected_provider = provider if callable(provider) else None

    def set_position_provider(self, provider) -> None:
        """callable() -> int (текущая позиция в сэмплах Song, конец чанка)."""
        self._position_provider = provider if callable(provider) else None

    def last_window(self) -> tuple:
        """Последнее окно (start_sample, end_sample), для которого строился эталон."""
        return tuple(self._last_window)

    # --- жизненный цикл ---

    def set_enabled(self, enabled: bool) -> bool:
        """Вкл/выкл анализ. При включении поднимает AudioIn (если он не запущен)."""
        enabled = bool(enabled)
        if enabled == self._enabled:
            return self._enabled
        self._enabled = enabled
        if enabled:
            self._reset_buffer()
            self._last_tick = time.perf_counter()
            ai = self._audio_in
            if ai is not None:
                try:
                    if not ai.is_running:
                        ai.start()
                except Exception:
                    pass
            self._stop.clear()
            self._thread = threading.Thread(target=self._worker_loop, daemon=True)
            self._thread.start()
        else:
            self._stop.set()
            thr = self._thread
            self._thread = None
            if thr is not None and thr.is_alive():
                try:
                    thr.join(timeout=0.5)
                except Exception:
                    pass
            ai = self._audio_in
            if ai is not None:
                try:
                    ai.stop()
                except Exception:
                    pass
        return self._enabled

    def stop(self) -> None:
        if self._enabled:
            self.set_enabled(False)
        else:
            self._stop.set()

    def shutdown(self) -> None:
        self.stop()

    # --- результаты ---

    def poll(self) -> list:
        """Забрать накопленные результаты (не блокирует; список очищается)."""
        out = list(self._results)
        self._results.clear()
        return out

    def latest(self) -> Optional[ChunkResult]:
        return self._results[-1] if self._results else None

    def analyze_now(self) -> Optional[ChunkResult]:
        """Принудительно проанализировать уже накопленный буфер (для отладки/тестов)."""
        if self._fill <= 0:
            return None
        data = self._buf[: self._fill].copy()
        self._reset_buffer()
        res = self._analyze(data)
        self._results.append(res)
        return res

    # --- внутреннее ---

    def _reset_buffer(self) -> None:
        self._fill = 0

    def _analyze(self, data: np.ndarray) -> ChunkResult:
        expected = self._expected
        # E2: эталон «по окну» — если UI дал провайдеры, берём ноты табулатуры
        # для [pos − chunk, pos] (pos — текущая позиция Song в сэмплах).
        if self._expected_provider is not None and self._position_provider is not None:
            try:
                end = int(self._position_provider() or 0)
                span = int(round(self._chunk_seconds * float(self._song_sr)))
                start = max(0, end - span)
                events = self._expected_provider(start, end)
                self._last_window = (start, end)
                if events:
                    expected = list(events)
            except Exception:
                expected = self._expected
        res = analyze_chunk(
            data,
            sr=self._sr,
            mode=self._mode,
            expected=expected,
            tolerance_ms=self._tolerance_ms,
            input_offset_ms=self._input_offset_ms,
            measure_notes=self._measure_notes if self._measure_notes else None,
        )
        self._chunks_done += 1
        return res

    def _fill_buffer(self, data: np.ndarray) -> Optional[ChunkResult]:
        if data is None or data.size == 0:
            return None
        pos = 0
        n = int(data.shape[0])
        while pos < n:
            space = self._chunk_frames - self._fill
            take = min(space, n - pos)
            self._buf[self._fill : self._fill + take] = data[pos : pos + take]
            self._fill += take
            pos += take
            if self._fill >= self._chunk_frames:
                chunk = self._buf.copy()
                self._reset_buffer()
                res = self._analyze(chunk)
                self._results.append(res)
                return res
        return None

    def _worker_loop(self) -> None:
        while not self._stop.is_set():
            try:
                time.sleep(0.1)
                if not self._enabled:
                    continue
                ai = self._audio_in
                if ai is None:
                    continue
                if not getattr(ai, "is_running", False):
                    continue
                now = time.perf_counter()
                dt = now - self._last_tick
                self._last_tick = now
                take = int(max(0.0, min(1.0, dt)) * self._sr)
                if take <= 0:
                    continue
                tail = ai.read_pcm48(take)
                if tail is None or tail.size == 0:
                    continue
                self._fill_buffer(np.asarray(tail, dtype=np.float32).reshape(-1))
            except Exception:
                continue
