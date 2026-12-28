"""E3 (v3.0.0, приоритет 4): SM-2 — интервальные повторения (SuperMemo 2).

Педагогический приём, НЕ геймификация: никаких очков/звёзд — только расписание
«когда повторить это упражнение/место, чтобы не забыть».

Алгоритм (классический SM-2):
  • оценка качества ответа q = 0..5 (q < 3 — «не получилось»);
  • ease (фактор лёгкости): EF' = EF + (0.1 − (5 − q)·(0.08 + (5 − q)·0.02)), минимум 1.3;
  • q < 3 → repetitions = 0, интервал 1 день;
  • q >= 3 → repetitions += 1; интервал: 1 день → 6 дней → round(prev · EF);
  • due_at = сейчас + interval_days (ISO UTC).
Хранение: storage/sm2_cards.json (schema_version = 1), атомарная запись через
.tmp + os.replace, при битом JSON — .bak и старт с пустой карты, файл новее
целевой версии — только чтение (read_only + warning).
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

SCHEMA_VERSION = 1
MIN_EASE = 1.3
DEFAULT_EASE = 2.5
FIRST_INTERVAL_DAYS = 1.0
SECOND_INTERVAL_DAYS = 6.0


def _now_utc(now=None) -> datetime:
    if now is not None:
        try:
            if now.tzinfo is None:
                return now.replace(tzinfo=timezone.utc)
            return now
        except Exception:
            pass
    return datetime.now(timezone.utc)


@dataclass
class SM2Card:
    """Карточка повторения одного упражнения/трудного места."""

    key: str = ""
    repetitions: int = 0
    interval_days: float = 0.0
    ease: float = DEFAULT_EASE
    due_at: str = ""            # ISO UTC; пусто = ещё не назначено
    last_quality: int = 0
    reviews: int = 0

    def to_dict(self) -> dict:
        return {
            "key": str(self.key),
            "repetitions": int(self.repetitions),
            "interval_days": float(self.interval_days),
            "ease": float(self.ease),
            "due_at": str(self.due_at),
            "last_quality": int(self.last_quality),
            "reviews": int(self.reviews),
        }

    @classmethod
    def from_dict(cls, data, key: str = "") -> "SM2Card":
        if not isinstance(data, dict):
            return cls(key=key)
        card = cls(
            key=str(data.get("key") or key),
            repetitions=int(data.get("repetitions", 0) or 0),
            interval_days=float(data.get("interval_days", 0.0) or 0.0),
            ease=float(data.get("ease", DEFAULT_EASE) or DEFAULT_EASE),
            due_at=str(data.get("due_at", "") or ""),
            last_quality=int(data.get("last_quality", 0) or 0),
            reviews=int(data.get("reviews", 0) or 0),
        )
        if card.ease < MIN_EASE:
            card.ease = MIN_EASE
        return card

    def due_datetime(self):
        if not self.due_at:
            return None
        try:
            dt = datetime.fromisoformat(self.due_at)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt
        except Exception:
            return None

    def is_due(self, now=None) -> bool:
        dt = self.due_datetime()
        if dt is None:
            return True
        return dt <= _now_utc(now)


def review(card: SM2Card, quality: int, now=None) -> SM2Card:
    """Один «проход» SM-2: возвращает НОВУЮ карточку (входную не мутирует)."""
    q = max(0, min(5, int(quality)))
    base = card if card is not None else SM2Card()
    ease = float(base.ease) + (0.1 - (5 - q) * (0.08 + (5 - q) * 0.02))
    ease = max(MIN_EASE, ease)
    if q < 3:
        reps = 0
        interval = FIRST_INTERVAL_DAYS
    else:
        reps = int(base.repetitions) + 1
        if reps == 1:
            interval = FIRST_INTERVAL_DAYS
        elif reps == 2:
            interval = SECOND_INTERVAL_DAYS
        else:
            interval = round(max(1.0, float(base.interval_days) or 1.0) * ease, 1)
    due = _now_utc(now) + timedelta(days=interval)
    return SM2Card(
        key=base.key,
        repetitions=reps,
        interval_days=interval,
        ease=round(ease, 3),
        due_at=due.replace(microsecond=0).isoformat(),
        last_quality=q,
        reviews=int(base.reviews) + 1,
    )


def quality_from_accuracy(accuracy: float) -> int:
    """Точность 0..1 (доля «точно») → оценка SM-2 0..5."""
    try:
        acc = max(0.0, min(1.0, float(accuracy)))
    except (TypeError, ValueError):
        acc = 0.0
    if acc >= 0.95:
        return 5
    if acc >= 0.80:
        return 4
    if acc >= 0.60:
        return 3
    if acc >= 0.40:
        return 2
    if acc >= 0.20:
        return 1
    return 0


class SM2Store:
    """Хранилище карточек SM-2: storage/sm2_cards.json, schema_version = 1."""

    def __init__(self, storage_dir: str) -> None:
        self.storage_dir = os.path.abspath(storage_dir)
        self.path = os.path.join(self.storage_dir, "sm2_cards.json")
        self.read_only: bool = False
        self.warning: str = ""

    def _parse(self) -> dict:
        self.read_only = False
        self.warning = ""
        if not os.path.isfile(self.path):
            return {}
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                raw = json.load(f)
        except Exception:
            try:
                shutil.copyfile(self.path, self.path + ".bak")
            except Exception:
                pass
            return {}
        if not isinstance(raw, dict):
            return {}
        cards = raw.get("cards", {})
        if not isinstance(cards, dict):
            cards = {}
        try:
            version = int(raw.get("schema_version", 0) or 0)
        except (TypeError, ValueError):
            version = 0
        if version > SCHEMA_VERSION:
            self.read_only = True
            self.warning = (
                "sm2_cards.json: schema_version {0} новее целевой {1} — файл только для чтения".format(
                    version, SCHEMA_VERSION
                )
            )
        return cards

    def _write(self, cards: dict) -> None:
        if self.read_only:
            return
        payload = {"schema_version": SCHEMA_VERSION, "cards": cards}
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except Exception:
            try:
                if os.path.isfile(tmp):
                    os.remove(tmp)
            except Exception:
                pass

    def load_all(self) -> dict:
        cards = self._parse()
        out: dict = {}
        for key, data in cards.items():
            out[str(key)] = SM2Card.from_dict(data, key=str(key))
        return out

    def get(self, key: str) -> SM2Card | None:
        if not key:
            return None
        cards = self._parse()
        data = cards.get(str(key))
        if data is None:
            return None
        return SM2Card.from_dict(data, key=str(key))

    def save(self, card: SM2Card) -> None:
        if card is None or not card.key:
            return
        cards = self._parse()
        cards[str(card.key)] = card.to_dict()
        self._write(cards)

    def delete(self, key: str) -> None:
        cards = self._parse()
        if str(key) in cards:
            del cards[str(key)]
            self._write(cards)

    def due_cards(self, now=None) -> list:
        """Карточки, у которых наступил срок повторения (сортировка по due_at)."""
        due = [c for c in self.load_all().values() if c.is_due(now)]
        due.sort(key=lambda c: c.due_at or "")
        return due

    def due_count(self, now=None) -> int:
        return len(self.due_cards(now))
