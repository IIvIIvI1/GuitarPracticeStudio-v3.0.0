"""E3 (v3.0.0, приоритет 4): адаптивность и путь ученика.

Hotspots — «трудные места»: взвешенная эвристика по табулатуре (плотность нот,
растяжка ладов, скачки через струны) + РЕАЛЬНЫЕ ошибки E2 (частота статусов
early / late / wrong_note / missed по тактам).
Чанкинг — разбиение трудных мест на куски 2–4 такта (маленький кусок быстрее
выучить; по умолчанию 2 такта, соседние/пересекающиеся куски склеиваются).
Speed Ladder — «80%+ чистых проходов → быстрее/сложнее» (+5% BPM, не выше
потолка = BPM песни; при точности < 50% — шаг назад на 5%).
SM-2 (интервальные повторения) — core/sm2.py.

Никакого Qt и никаких мутаций Song: только чтение Measure / Beat / Note.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Iterable, Optional

# --- веса эвристики Hotspots (сумма = 1.0) -------------------------------------
W_ERRORS = 0.45
W_DENSITY = 0.25
W_STRETCH = 0.15
W_JUMP = 0.15

DENSITY_REF_NPS = 8.0      # 8 нот/сек → 1.0
STRETCH_REF = 5            # растяжка 5 ладов → 1.0
JUMP_REF = 4               # скачок через 4 струны → 1.0

HOTSPOT_MIN_SCORE = 0.25
HOTSPOT_TOP_N = 8
CHORD_WINDOW_SEC = 0.030   # ноты в окне ±30 мс — один аккорд
CHUNK_MEASURES_DEFAULT = 2
CHUNK_MEASURES_MAX = 4

# --- Speed Ladder ---------------------------------------------------------------
SPEED_LADDER_MIN_ACCURACY = 0.80
SPEED_LADDER_STEP_RATIO = 0.05
SPEED_LADDER_DOWN_ACCURACY = 0.50
SPEED_LADDER_MIN_RATIO = 0.30


@dataclass
class ErrorStats:
    """Счётчики статусов E2 по одному такту."""

    ok: int = 0
    early: int = 0
    late: int = 0
    wrong_note: int = 0
    missed: int = 0

    @property
    def total(self) -> int:
        return int(self.ok + self.early + self.late + self.wrong_note + self.missed)

    @property
    def errors(self) -> int:
        return int(self.early + self.late + self.wrong_note + self.missed)

    @property
    def error_rate(self) -> float:
        t = self.total
        return float(self.errors) / float(t) if t > 0 else 0.0

    @property
    def accuracy(self) -> float:
        t = self.total
        return float(self.ok) / float(t) if t > 0 else 0.0

    def add(self, status: str) -> None:
        s = str(status or "").strip().lower()
        if s == "ok":
            self.ok += 1
        elif s == "early":
            self.early += 1
        elif s == "late":
            self.late += 1
        elif s == "wrong_note":
            self.wrong_note += 1
        elif s == "missed":
            self.missed += 1

    def to_dict(self) -> dict:
        return {
            "ok": int(self.ok),
            "early": int(self.early),
            "late": int(self.late),
            "wrong_note": int(self.wrong_note),
            "missed": int(self.missed),
        }

    @classmethod
    def from_dict(cls, data) -> "ErrorStats":
        if not isinstance(data, dict):
            return cls()
        return cls(
            ok=int(data.get("ok", 0) or 0),
            early=int(data.get("early", 0) or 0),
            late=int(data.get("late", 0) or 0),
            wrong_note=int(data.get("wrong_note", 0) or 0),
            missed=int(data.get("missed", 0) or 0),
        )


@dataclass
class Hotspot:
    """Трудное место: такт + оценка 0..1 и вклад каждого фактора."""

    measure_index: int = 0
    start_sample: int = 0
    end_sample: int = 0
    score: float = 0.0
    density: float = 0.0        # нот в секунду
    stretch: int = 0            # растяжка ладов в аккорде
    jump: int = 0               # скачок по струнам между соседними нотами
    error_rate: float = 0.0     # доля ошибок E2 в такте (0..1)
    reason: str = ""            # "errors" | "density" | "stretch" | "jump" | "mix"


@dataclass
class Chunk:
    """Кусок для чанкинга: диапазон тактов [start_measure, end_measure]."""

    start_measure: int = 0
    end_measure: int = 0
    score: float = 0.0
    reason: str = ""


def _clamp01(x: float) -> float:
    return 0.0 if x < 0.0 else (1.0 if x > 1.0 else float(x))


def _track_of(song, track_index: int = 0):
    tracks = list(getattr(song, "tracks", None) or [])
    if not tracks:
        return None
    ti = max(0, min(int(track_index or 0), len(tracks) - 1))
    return tracks[ti]


def _measure_notes(measure) -> list:
    notes = []
    for b in getattr(measure, "beats", None) or []:
        for n in getattr(b, "notes", None) or []:
            notes.append(n)
    return notes


def _group_by_time(notes: list, sr: int) -> list:
    """Группы нот, начинающихся в одном окне ±CHORD_WINDOW_SEC (аккорды)."""
    if not notes:
        return []
    window = int(round(CHORD_WINDOW_SEC * max(1, int(sr))))
    ordered = sorted(
        notes,
        key=lambda n: (int(getattr(n, "start_sample", 0) or 0), int(getattr(n, "string", 0) or 0)),
    )
    groups: list = []
    for n in ordered:
        ns = int(getattr(n, "start_sample", 0) or 0)
        if groups and abs(ns - groups[-1][0]) <= window:
            groups[-1][1].append(n)
        else:
            groups.append([ns, [n]])
    return groups


def measure_features(song, track_index: int = 0) -> list:
    """Признаки каждого такта дорожки: плотность, растяжка ладов, скачки по струнам.

    Возвращает список dict: measure_index, start_sample, end_sample, notes,
    duration_sec, density (нот/с), stretch (ладов), jump (струн).
    """
    track = _track_of(song, track_index)
    if track is None:
        return []
    sr = int(getattr(song, "sample_rate", 48000) or 48000)
    out: list = []
    for idx, measure in enumerate(getattr(track, "measures", None) or []):
        notes = _measure_notes(measure)
        dur = max(1, int(getattr(measure, "duration_sample", 0) or 0))
        dur_sec = float(dur) / float(sr)
        density = float(len(notes)) / dur_sec if dur_sec > 0 else 0.0
        groups = _group_by_time(notes, sr)
        stretch = 0
        for _st, grp in groups:
            frets = [int(getattr(n, "fret", 0) or 0) for n in grp]
            if len(frets) >= 2:
                stretch = max(stretch, max(frets) - min(frets))
        jump = 0
        prev_strings: list = []
        for _st, grp in groups:
            strings = [int(getattr(n, "string", 0) or 0) for n in grp if int(getattr(n, "string", 0) or 0) > 0]
            if prev_strings and strings:
                jump = max(jump, max(abs(a - b) for a in prev_strings for b in strings))
            if strings:
                prev_strings = strings
        start_s = int(getattr(measure, "start_sample", 0) or 0)
        mi = getattr(measure, "index", idx)
        try:
            mi = int(mi)
        except (TypeError, ValueError):
            mi = idx
        out.append(
            {
                "measure_index": mi,
                "start_sample": start_s,
                "end_sample": start_s + dur,
                "notes": len(notes),
                "duration_sec": round(dur_sec, 3),
                "density": round(density, 3),
                "stretch": int(stretch),
                "jump": int(jump),
            }
        )
    return out


def error_stats(items: Iterable) -> dict:
    """Собрать ErrorStats по тактам из пар (measure_index, status)."""
    out: dict = {}
    for item in items or ():
        try:
            mi, status = item
        except (TypeError, ValueError):
            continue
        try:
            key = int(mi)
        except (TypeError, ValueError):
            continue
        st = out.get(key)
        if st is None:
            st = ErrorStats()
            out[key] = st
        st.add(status)
    return out


def error_stats_from_comparisons(comparisons, measure_of: Optional[Callable] = None) -> dict:
    """ErrorStats по тактам из ComparisonResult E2.

    measure_of(result) -> measure_index | None (обычно sample → beat → measure_idx
    через ui/song_adapter.sample_to_segment_and_beat и segments[i]["measure_idx"]).
    """
    out: dict = {}
    if measure_of is None:
        return out
    for c in comparisons or ():
        try:
            mi = measure_of(c)
        except Exception:
            mi = None
        if mi is None:
            continue
        try:
            key = int(mi)
        except (TypeError, ValueError):
            continue
        st = out.get(key)
        if st is None:
            st = ErrorStats()
            out[key] = st
        st.add(str(getattr(c, "status", "") or ""))
    return out


def merge_error_stats(acc: dict, new: dict) -> dict:
    """Накопление статистики ошибок между чанками (по тактам)."""
    out = {int(k): ErrorStats.from_dict(v.to_dict()) for k, v in (acc or {}).items()}
    for k, v in (new or {}).items():
        st = out.get(int(k))
        if st is None:
            out[int(k)] = ErrorStats.from_dict(v.to_dict())
        else:
            st.ok += v.ok
            st.early += v.early
            st.late += v.late
            st.wrong_note += v.wrong_note
            st.missed += v.missed
    return out


def analyze_hotspots(
    song,
    track_index: int = 0,
    errors: Optional[dict] = None,
    top_n: int = HOTSPOT_TOP_N,
    min_score: float = HOTSPOT_MIN_SCORE,
) -> list:
    """Трудные места песни: эвристика табулатуры + реальные ошибки E2.

    score = 0.45·error_rate + 0.25·density/8 + 0.15·stretch/5 + 0.15·jump/4.
    Возвращает list[Hotspot] по убыванию score (не больше top_n, score >= min_score).
    """
    feats = measure_features(song, track_index)
    if not feats:
        return []
    err = errors or {}
    spots: list = []
    for f in feats:
        mi = int(f["measure_index"])
        st = err.get(mi)
        err_rate = float(st.error_rate) if st is not None else 0.0
        d_n = _clamp01(float(f["density"]) / DENSITY_REF_NPS)
        s_n = _clamp01(float(f["stretch"]) / float(STRETCH_REF))
        j_n = _clamp01(float(f["jump"]) / float(JUMP_REF))
        parts = (
            ("errors", W_ERRORS * err_rate),
            ("density", W_DENSITY * d_n),
            ("stretch", W_STRETCH * s_n),
            ("jump", W_JUMP * j_n),
        )
        score = sum(v for _k, v in parts)
        if score < min_score:
            continue
        dom = max(parts, key=lambda kv: kv[1])[0]
        nonzero = [k for k, v in parts if v > 0.03]
        reason = dom if len(nonzero) <= 1 else "mix"
        spots.append(
            Hotspot(
                measure_index=mi,
                start_sample=int(f["start_sample"]),
                end_sample=int(f["end_sample"]),
                score=round(score, 3),
                density=float(f["density"]),
                stretch=int(f["stretch"]),
                jump=int(f["jump"]),
                error_rate=round(err_rate, 3),
                reason=reason,
            )
        )
    spots.sort(key=lambda h: (-h.score, h.measure_index))
    return spots[: max(0, int(top_n))]


def chunk_hotspots(
    hotspots,
    max_measures: int = CHUNK_MEASURES_DEFAULT,
    total_measures: Optional[int] = None,
) -> list:
    """Чанкинг: превратить трудные места в куски по 2–4 такта (склеивая соседние)."""
    span = max(1, min(CHUNK_MEASURES_MAX, int(max_measures or CHUNK_MEASURES_DEFAULT)))
    chunks: list = []
    for hs in sorted(list(hotspots or ()), key=lambda h: int(getattr(h, "measure_index", 0))):
        s = int(getattr(hs, "measure_index", 0))
        e = s + span - 1
        if total_measures is not None and int(total_measures) > 0:
            e = min(e, int(total_measures) - 1)
        score = float(getattr(hs, "score", 0.0) or 0.0)
        reason = str(getattr(hs, "reason", "") or "")
        if chunks and s <= chunks[-1].end_measure + 1:
            chunks[-1].end_measure = max(chunks[-1].end_measure, e)
            chunks[-1].score = max(chunks[-1].score, score)
            if not chunks[-1].reason:
                chunks[-1].reason = reason
        else:
            chunks.append(Chunk(start_measure=s, end_measure=e, score=score, reason=reason))
    return chunks


# --- Speed Ladder ---------------------------------------------------------------

def accuracy_from_comparisons(comparisons) -> float:
    """Доля «точно» (ok / всего событий) в сравнении E2; 0.0, если событий нет."""
    total = 0
    ok = 0
    for c in comparisons or ():
        status = str(getattr(c, "status", "") or "").strip().lower()
        if status not in ("ok", "early", "late", "wrong_note", "missed"):
            continue
        total += 1
        if status == "ok":
            ok += 1
    return float(ok) / float(total) if total > 0 else 0.0


def ladder_next_bpm(
    current_bpm: int,
    accuracy: float,
    ceiling_bpm: Optional[int] = None,
    min_accuracy: float = SPEED_LADDER_MIN_ACCURACY,
    step_ratio: float = SPEED_LADDER_STEP_RATIO,
    down_accuracy: float = SPEED_LADDER_DOWN_ACCURACY,
    min_ratio: float = SPEED_LADDER_MIN_RATIO,
) -> int:
    """Speed Ladder: 80%+ точности → +5% BPM (не выше потолка), < 50% → −5%.

    ceiling_bpm — потолок (обычно BPM песни; по умолчанию current_bpm). Ниже
    min_ratio · ceiling не опускаемся. Точность 50–80% — BPM не меняется.
    """
    try:
        bpm = max(30, int(round(float(current_bpm))))
    except (TypeError, ValueError):
        bpm = 120
    ceiling = int(ceiling_bpm) if ceiling_bpm else bpm
    ceiling = max(ceiling, 30)
    try:
        acc = float(accuracy)
    except (TypeError, ValueError):
        acc = 0.0
    floor_bpm = max(30, int(round(ceiling * float(min_ratio))))
    if acc >= float(min_accuracy):
        nxt = int(round(bpm * (1.0 + float(step_ratio))))
        return max(bpm, min(ceiling, nxt))
    if acc < float(down_accuracy):
        nxt = int(round(bpm * (1.0 - float(step_ratio))))
        return max(floor_bpm, min(bpm, nxt))
    return bpm


def ladder_label(accuracy: float, min_accuracy: float = SPEED_LADDER_MIN_ACCURACY) -> str:
    """Короткая подпись для статус-бара: 'up' | 'hold' | 'down'."""
    try:
        acc = float(accuracy)
    except (TypeError, ValueError):
        acc = 0.0
    if acc >= float(min_accuracy):
        return "up"
    if acc < SPEED_LADDER_DOWN_ACCURACY:
        return "down"
    return "hold"
