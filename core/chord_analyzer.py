"""D3 (v3.0.0): аккорды, тональность и аппликатура по нотам табулатуры.

Что внутри:
• CHORD_QUALITIES — шаблоны аккордов (интервалы от тоники в полутонах):
  maj / min / 7 / maj7 / m7 / m7b5 / dim / dim7 / aug / sus2 / sus4 /
  add9 / 9 / 11 / 13.
• identify_chord(midis, pitch_semitones=0) -> ChordInfo | None
  ближайший шаблон по хроме-профилю (косинус, как в core/feedback_mode.py).
• detect_key(midis, pitch_semitones=0) -> KeyInfo | None
  тональность по профилям Крумхансль–Кесслер (12 мажоров + 12 миноров).
• analyze_song(song, track_index=0, pitch_semitones=0)
  -> (list[ChordChange], KeyInfo | None): смена аккордов «на лету» — в списке
  только моменты смены (одинаковые соседние аккорды склеены).
• chord_at(changes, sample_pos, starts=None) -> ChordChange | None — поиск
  текущего аккорда за O(log N) (bisect_right по началам).
• shape_from_change(...) / generate_shape(...) -> ChordShape — аппликатура
  для карточки аккорда: лады по струнам, база (первый лад на рисунке),
  номера струн, звучащих как тоника.

Инварианты: Song НЕ мутируется; никаких Qt-вызовов; при любой ошибке —
пустой результат (None / []); имена нот — те же, что в Feedback Mode
(core/feedback_mode.py), импорт мягкий (ImportError → встроенная копия).
Тяжёлых зависимостей нет: только numpy.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence

import numpy as np

try:  # D3: имена нот — те же, что в Feedback Mode (E2), без дублирования таблицы
    from core.feedback_mode import NOTE_NAMES as _FB_NOTE_NAMES
except Exception:  # pragma: no cover - окружение без feedback_mode
    _FB_NOTE_NAMES = ()

NOTE_NAMES = tuple(_FB_NOTE_NAMES) if _FB_NOTE_NAMES else (
    "C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"
)

# Шаблоны аккордов: интервалы от тоники (полутоны, по модулю 12).
CHORD_QUALITIES: dict[str, tuple[int, ...]] = {
    "maj": (0, 4, 7),
    "min": (0, 3, 7),
    "7": (0, 4, 7, 10),
    "maj7": (0, 4, 7, 11),
    "m7": (0, 3, 7, 10),
    "m7b5": (0, 3, 6, 10),
    "dim": (0, 3, 6),
    "dim7": (0, 3, 6, 9),
    "aug": (0, 4, 8),
    "sus2": (0, 2, 7),
    "sus4": (0, 5, 7),
    "add9": (0, 4, 7, 2),
    "9": (0, 4, 7, 10, 2),
    "11": (0, 4, 7, 10, 2, 5),
    "13": (0, 4, 7, 10, 2, 5, 9),
}

QUALITY_ORDER = tuple(CHORD_QUALITIES.keys())

CHORD_GROUP_WINDOW_MS = 30.0          # окно объединения нот в один аккорд (как в E2)
KEY_MIN_NOTES = 3                     # меньше 3 нот — тональность не определяем
TUNING_STANDARD = (64, 59, 55, 50, 45, 40)   # 1-я (высокая) … 6-я струна, MIDI
MAX_SHAPE_FRET = 12

# Профили Крумхансль–Кесслер: индекс 0 — тоника, дальше полутон за полутоном.
_MAJOR_PROFILE = np.array(
    [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
    dtype=np.float64,
)
_MINOR_PROFILE = np.array(
    [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17],
    dtype=np.float64,
)


def _safe_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return int(default)


def chord_label(root: int, quality: str) -> str:
    """Название аккорда: «C», «Am», «G7», «Cmaj7», «Bm7b5», «Cadd9», «A13» и т.п."""
    name = NOTE_NAMES[_safe_int(root) % 12]
    if quality == "maj":
        return name
    if quality == "min":
        return name + "m"
    if quality in ("", "note"):
        return name
    return name + str(quality)


def key_label(tonic: int, mode: str) -> str:
    """Короткая подпись тональности: «C», «Am», «F#m»."""
    pc = _safe_int(tonic) % 12
    return NOTE_NAMES[pc] + ("m" if str(mode or "").lower().startswith("min") else "")


def key_full(tonic: int, mode: str) -> str:
    """Полная подпись тональности: «C major», «E minor»."""
    pc = _safe_int(tonic) % 12
    return NOTE_NAMES[pc] + (" minor" if str(mode or "").lower().startswith("min") else " major")


# --- Шаблоны ---

_TEMPLATES = None


def _templates():
    """(матрица (12*Q, 12) нормированных шаблонов, список (root, quality))."""
    global _TEMPLATES
    if _TEMPLATES is None:
        rows = []
        labels = []
        for root in range(12):
            for quality in QUALITY_ORDER:
                vec = np.zeros(12, dtype=np.float64)
                for iv in CHORD_QUALITIES[quality]:
                    vec[(root + int(iv)) % 12] = 1.0
                norm = float(np.linalg.norm(vec))
                rows.append(vec / norm if norm > 0 else vec)
                labels.append((root, quality))
        _TEMPLATES = (np.asarray(rows, dtype=np.float64), labels)
    return _TEMPLATES


# --- Результаты ---

@dataclass(frozen=True)
class ChordInfo:
    """Распознанный аккорд (уже с учётом транспонирования pitch_semitones)."""

    name: str = ""
    root: int = 0                     # 0..11 (C..B) — после сдвига
    quality: str = ""                 # maj/min/7/… /"note" (одна нота)
    score: float = 0.0                # косинус с шаблоном 0..1
    bass_pc: int = 0                  # класс высоты самой низкой ноты
    midis: tuple = ()                 # звучащие MIDI (таб + сдвиг)


@dataclass(frozen=True)
class KeyInfo:
    """Тональность композиции (с учётом транспонирования)."""

    tonic: int = 0                    # 0..11 (C..B)
    mode: str = "major"               # "major" | "minor"
    label: str = ""                   # «C», «Am», «F#m»
    full: str = ""                    # «C major», «E minor»
    confidence: float = 0.0           # корреляция с профилем 0..1


@dataclass
class ChordChange:
    """Участок [start_sample, end_sample) с одним аккордом."""

    start_sample: int = 0
    end_sample: int = 0
    name: str = ""
    root: int = 0
    quality: str = ""
    score: float = 0.0
    strings: tuple = ()               # ((струна, лад), …) — как в табулатуре
    tonic_strings: tuple = ()         # номера струн (1..N), звучащих как тоника

    @property
    def duration_samples(self) -> int:
        return max(0, int(self.end_sample) - int(self.start_sample))

    def contains(self, sample_pos: int) -> bool:
        return int(self.start_sample) <= int(sample_pos) < int(self.end_sample)


@dataclass(frozen=True)
class ChordShape:
    """Аппликатура для карточки аккорда (по струнам 1..N, 1-я — самая высокая)."""

    frets: tuple = ()                 # 0 = открытая, -1 = не звучит, n = лад
    base_fret: int = 1                # первый лад на рисунке (1 = у порожка)
    tonic_strings: tuple = ()         # номера струн, звучащих как тоника
    has_shape: bool = False


# --- Распознавание аккорда по нотам ---

def identify_chord(midis: Iterable, pitch_semitones: int = 0) -> Optional[ChordInfo]:
    """Аккорд по набору MIDI: ближайший шаблон из CHORD_QUALITIES.

    Одна нота аккордом не считается: возвращается имя ноты (quality="note").
    pitch_semitones сдвигает ВСЕ ноты (транспонирование звука из Transport),
    поэтому название аккорда меняется вместе со строем. Пустой набор → None.
    """
    notes = []
    for m in midis or ():
        v = _safe_int(m, 0)
        if v > 0:
            notes.append(v)
    if not notes:
        return None
    shift = _safe_int(pitch_semitones, 0)
    sounding = tuple(n + shift for n in notes)
    bass_pc = min(sounding) % 12
    if len(sounding) == 1:
        return ChordInfo(
            name=NOTE_NAMES[bass_pc],
            root=bass_pc,
            quality="note",
            score=1.0,
            bass_pc=bass_pc,
            midis=sounding,
        )

    vec = np.zeros(12, dtype=np.float64)
    for n in sounding:
        vec[n % 12] = 1.0
    norm = float(np.linalg.norm(vec))
    if norm <= 0.0:
        return None
    vec /= norm

    templates, labels = _templates()
    scores = templates @ vec
    best_i = -1
    best_key = None
    for i in range(scores.shape[0]):
        root, quality = labels[i]
        key = (
            round(float(scores[i]), 4),
            1 if root == bass_pc else 0,               # бас — тоника
            -len(CHORD_QUALITIES[quality]),            # простая надстройка важнее «широкой»
        )
        if best_key is None or key > best_key:
            best_key = key
            best_i = i
    if best_i < 0:
        return None
    root, quality = labels[best_i]
    return ChordInfo(
        name=chord_label(root, quality),
        root=int(root),
        quality=quality,
        score=round(float(scores[best_i]), 3),
        bass_pc=bass_pc,
        midis=sounding,
    )


# --- Тональность ---

def _pearson(a: np.ndarray, b: np.ndarray) -> float:
    a0 = a - a.mean()
    b0 = b - b.mean()
    denom = float(np.sqrt(float((a0 * a0).sum()) * float((b0 * b0).sum())))
    if denom <= 1e-12:
        return 0.0
    return float((a0 * b0).sum() / denom)


def _key_from_histogram(hist) -> Optional[KeyInfo]:
    if hist is None or float(hist.sum()) < float(KEY_MIN_NOTES):
        return None
    if float(hist.std()) <= 1e-9:
        return None  # все 12 классов высоты равны — тональности нет
    best_corr = None
    best_tonic = 0
    best_mode = "major"
    for tonic in range(12):
        for mode, profile in (("major", _MAJOR_PROFILE), ("minor", _MINOR_PROFILE)):
            corr = _pearson(hist, np.roll(profile, tonic))
            if best_corr is None or corr > best_corr:
                best_corr = corr
                best_tonic = tonic
                best_mode = mode
    if best_corr is None:
        return None
    return KeyInfo(
        tonic=int(best_tonic),
        mode=best_mode,
        label=key_label(best_tonic, best_mode),
        full=key_full(best_tonic, best_mode),
        confidence=round(max(0.0, min(1.0, float(best_corr))), 3),
    )


def detect_key(midis: Iterable, pitch_semitones: int = 0) -> Optional[KeyInfo]:
    """Тональность по списку MIDI (мажор/минор, 24 варианта). Меньше 3 нот → None."""
    hist = np.zeros(12, dtype=np.float64)
    shift = _safe_int(pitch_semitones, 0)
    for m in midis or ():
        v = _safe_int(m, 0)
        if v > 0:
            hist[(v + shift) % 12] += 1.0
    return _key_from_histogram(hist)


# --- Разбор табулатуры ---

def _track_at(song, track_index: int):
    """(track, sample_rate) выбранной дорожки; (None, 48000), если дорожек нет."""
    try:
        tracks = list(getattr(song, "tracks", None) or [])
        if not tracks:
            return None, 48000
        idx = max(0, min(_safe_int(track_index, 0), len(tracks) - 1))
        sr = _safe_int(getattr(song, "sample_rate", 48000), 48000)
        return tracks[idx], (sr if sr > 0 else 48000)
    except Exception:
        return None, 48000


def _track_notes(track) -> list:
    out = []
    for m in getattr(track, "measures", None) or []:
        for b in getattr(m, "beats", None) or []:
            for n in getattr(b, "notes", None) or []:
                out.append(n)
    return out


def _note_midi(track, note) -> int:
    """MIDI ноты табулатуры: тот же расчёт, что в синтезаторе (строй + каподастр + лад)."""
    try:
        from core.synth_engine import note_to_midi

        return _safe_int(note_to_midi(track, note), 0)
    except Exception:
        pass
    try:
        tuning = tuple(getattr(track, "tuning", ()) or ())
        idx = _safe_int(getattr(note, "string", 1), 1) - 1
        base = _safe_int(tuning[idx], 40) if 0 <= idx < len(tuning) else 40
        capo = _safe_int(getattr(track, "capo", 0), 0)
        return max(24, min(108, base + capo + _safe_int(getattr(note, "fret", 0), 0)))
    except Exception:
        return 0


def _song_total_samples(song) -> int:
    try:
        return max(0, _safe_int(song.total_samples(), 0))
    except Exception:
        return 0


def _group_notes(notes: list, window: int) -> list:
    """Группы нот с общим началом (±window сэмплов) — как аккорды в E2."""
    ordered = sorted(
        notes,
        key=lambda n: (
            _safe_int(getattr(n, "start_sample", 0), 0),
            _safe_int(getattr(n, "string", 0), 0),
        ),
    )
    groups: list = []
    for n in ordered:
        ns = _safe_int(getattr(n, "start_sample", 0), 0)
        if groups and abs(ns - groups[-1][0]) <= window:
            groups[-1][1].append(n)
        else:
            groups.append([ns, [n]])
    return groups


def analyze_song_chords(
    song,
    track_index: int = 0,
    pitch_semitones: int = 0,
    group_window_ms: float = CHORD_GROUP_WINDOW_MS,
) -> list:
    """Смена аккордов по нотам дорожки: list[ChordChange] (только смены).

    Одинаковые соседние аккорды склеиваются в один участок. Ударные дорожки не
    анализируются (у них нет высот). Song не изменяется; ошибка → [].
    """
    try:
        track, sr = _track_at(song, track_index)
        if track is None:
            return []
        if str(getattr(track, "instrument_role", "") or "") == "drums":
            return []
        notes = _track_notes(track)
        if not notes:
            return []
        window = max(1, int(round(float(group_window_ms) * float(sr) / 1000.0)))
        groups = _group_notes(notes, window)
        total = _song_total_samples(song)
        shift = _safe_int(pitch_semitones, 0)
        events: list = []
        for ns, grp in groups:
            midis = [_note_midi(track, n) for n in grp]
            info = identify_chord(midis, shift)
            if info is None or not info.name:
                continue
            strings = tuple(
                (_safe_int(getattr(n, "string", 0), 0), _safe_int(getattr(n, "fret", 0), 0))
                for n in grp
            )
            tonic = set()
            for n, m in zip(grp, midis):
                string_no = _safe_int(getattr(n, "string", 0), 0)
                if m > 0 and 1 <= string_no <= 8 and ((m + shift) % 12) == info.root:
                    tonic.add(string_no)
            events.append(
                ChordChange(
                    start_sample=int(ns),
                    end_sample=int(ns),
                    name=info.name,
                    root=info.root,
                    quality=info.quality,
                    score=info.score,
                    strings=strings,
                    tonic_strings=tuple(sorted(tonic)),
                )
            )
        if not events:
            return []
        merged: list = []
        for ev in events:
            if merged and merged[-1].name == ev.name:
                continue  # тот же аккорд — тянем предыдущий участок до следующей смены
            merged.append(ev)
        for i, ev in enumerate(merged):
            if (i + 1) < len(merged):
                ev.end_sample = max(int(ev.start_sample) + 1, int(merged[i + 1].start_sample))
            else:
                ev.end_sample = max(int(total), int(ev.start_sample) + 1)
        return merged
    except Exception:
        return []


def detect_song_key(song, track_index: int = 0, pitch_semitones: int = 0) -> Optional[KeyInfo]:
    """Тональность композиции по всем нотам дорожки (длинные ноты весомее).

    pitch_semitones — текущее транспонирование (тональность едет вместе со строем).
    """
    try:
        track, _sr = _track_at(song, track_index)
        if track is None:
            return None
        if str(getattr(track, "instrument_role", "") or "") == "drums":
            return None
        notes = _track_notes(track)
        if not notes:
            return None
        hist = np.zeros(12, dtype=np.float64)
        shift = _safe_int(pitch_semitones, 0)
        for n in notes:
            m = _note_midi(track, n)
            if m <= 0:
                continue
            dur = _safe_int(getattr(n, "duration_sample", 1), 1)
            weight = 1.0 + min(8.0, max(0.0, float(dur) / 24000.0))  # 0.5 с ≈ 1x, 4 с ≈ 8x
            hist[(m + shift) % 12] += weight
        return _key_from_histogram(hist)
    except Exception:
        return None


def analyze_song(song, track_index: int = 0, pitch_semitones: int = 0):
    """(list[ChordChange], KeyInfo | None) — всё для карточки аккорда за один вызов."""
    changes = analyze_song_chords(song, track_index, pitch_semitones)
    key = detect_song_key(song, track_index, pitch_semitones)
    return changes, key


def chord_at(
    changes: Sequence[ChordChange],
    sample_pos: int,
    starts: Optional[Sequence[int]] = None,
) -> Optional[ChordChange]:
    """Аккорд на позиции sample_pos (bisect_right по началам участков)."""
    if not changes:
        return None
    pos = _safe_int(sample_pos, 0)
    if starts is None or len(starts) != len(changes):
        starts = [int(c.start_sample) for c in changes]
    idx = bisect_right(starts, pos) - 1
    if idx < 0:
        return None
    change = changes[idx]
    if pos < int(change.end_sample):
        return change
    return None


# --- Аппликатура ---

def normalize_tuning(tuning) -> tuple:
    """Строй дорожки или стандартный гитарный (6 струн, MIDI от 1-й к 6-й)."""
    vals: list = []
    for v in tuning or ():
        try:
            iv = int(v)
        except (TypeError, ValueError):
            continue
        if 12 <= iv <= 96:
            vals.append(iv)
    vals = vals[:7]
    if len(vals) < 4:
        return tuple(TUNING_STANDARD)
    return tuple(vals)


def _shape_base_fret(frets: Sequence[int]) -> int:
    positive = [int(f) for f in frets if int(f) > 0]
    if not positive:
        return 1
    if max(positive) <= 4:
        return 1
    return min(positive)


def _tonic_of(frets: Sequence[int], tuning: Sequence[int], shift: int, root_pc: int) -> tuple:
    out = []
    for i, f in enumerate(frets):
        if int(f) >= 0 and ((int(tuning[i]) + int(shift) + int(f)) % 12) == int(root_pc) % 12:
            out.append(i + 1)
    return tuple(out)


def generate_shape(
    root: int,
    quality: str,
    tuning=None,
    shift: int = 0,
    max_fret: int = MAX_SHAPE_FRET,
) -> ChordShape:
    """Аппликатура аккорда на грифе, если в табулатуре формы нет.

    Перебор окон по 5 ладов от порожка (окно 0 = открытые струны + лады 1..4).
    Выбор: покрытие всех тонов аккорда → открытая позиция → тоника в басу →
    минимальная растяжка → минимальный лад. shift = каподастр + транспонирование.
    """
    tun = normalize_tuning(tuning)
    intervals = CHORD_QUALITIES.get(str(quality), ())
    root_pc = _safe_int(root) % 12
    if not intervals:
        return ChordShape()
    tones = {(root_pc + int(iv)) % 12 for iv in intervals}
    n = len(tun)
    top = max(1, _safe_int(max_fret, MAX_SHAPE_FRET))
    best_frets = None
    best_key = None
    for w in range(0, top + 1):
        frets = [-1] * n
        covered = set()
        for i in range(n):
            base_pc = (int(tun[i]) + _safe_int(shift, 0)) % 12
            chosen = -1
            for f in range(w, w + 5):
                if f < 0 or f > 24 or (f == 0 and w > 0):
                    continue
                pc = (base_pc + f) % 12
                if pc in tones:
                    chosen = f
                    break
            if chosen >= 0:
                frets[i] = chosen
                covered.add((base_pc + chosen) % 12)
        if not covered:
            continue
        coverage = len(covered) / float(len(tones))
        positive = [f for f in frets if f > 0]
        stretch = (max(positive) - min(positive)) if len(positive) >= 2 else 0
        bass_pc = None
        for i in range(n - 1, -1, -1):
            if frets[i] >= 0:
                bass_pc = (int(tun[i]) + _safe_int(shift, 0) + frets[i]) % 12
                break
        key = (
            round(coverage, 4),
            1 if w == 0 else 0,
            1 if bass_pc == root_pc else 0,
            -stretch,
            -w,
        )
        if best_key is None or key > best_key:
            best_key = key
            best_frets = frets
    if best_frets is None:
        return ChordShape()
    return ChordShape(
        frets=tuple(best_frets),
        base_fret=_shape_base_fret(best_frets),
        tonic_strings=_tonic_of(best_frets, tun, _safe_int(shift, 0), root_pc),
        has_shape=any(int(f) >= 0 for f in best_frets),
    )


def shape_from_change(
    change: Optional[ChordChange],
    tuning=None,
    capo: int = 0,
    pitch_semitones: int = 0,
) -> ChordShape:
    """Аппликатура текущего аккорда: из табулатуры, иначе — генерация по имени.

    frets — по струнам 1..N (1-я — самая высокая), как в core.models.Track.tuning.
    """
    tun = normalize_tuning(tuning)
    n = len(tun)
    shift = _safe_int(capo, 0) + _safe_int(pitch_semitones, 0)
    if change is None:
        return ChordShape()
    frets = [-1] * n
    for s, f in change.strings or ():
        string_no = _safe_int(s, 0)
        if 1 <= string_no <= n:
            frets[string_no - 1] = max(0, _safe_int(f, 0))
    if any(f >= 0 for f in frets):
        root_pc = _safe_int(change.root, 0) % 12
        return ChordShape(
            frets=tuple(frets),
            base_fret=_shape_base_fret(frets),
            tonic_strings=_tonic_of(frets, tun, shift, root_pc),
            has_shape=True,
        )
    if change.quality and change.quality != "note":
        return generate_shape(change.root, change.quality, tun, shift)
    return ChordShape()
