"""v3.0.1: запись входа AudioIn (микрофон / USB-интерфейс) в WAV (PCM16, 48 кГц).

Как работает:
  • AudioIn.add_tap(fn) — приёмник готового потока 48 кГц (моно, float32, усиление
    входа уже применено). Вызывается из РАБОЧЕГО потока AudioIn (_drain_ring), не из
    аудио-колбэка — zero-alloc в колбэке не нарушается;
  • приёмник кладёт копию чанка в queue.Queue, отдельный поток-писатель пишет в
    SoundFile (PCM_16) во временный файл «path.part»;
  • stop() — закрывает файл и атомарно переименовывает .part → path (как в core/export.py);
    cancel() — закрывает и удаляет .part (недописанный WAV не остаётся);
  • запись не конфликтует с Feedback Mode и Wait Mode: те читают read_pcm48() (хвост
    кольца), а запись идёт отдельным приёмником и своим потоком.
"""

from __future__ import annotations

import os
import queue
import threading
import time

import numpy as np
import soundfile as sf
from PySide6.QtCore import QObject, Signal

RECORD_SAMPLE_RATE = 48000
RECORD_CHANNELS = 1
RECORD_SUBTYPE = "PCM_16"


class AudioRecorder(QObject):
    """Пишет поток AudioIn (48 кГц, моно) в WAV; сигналы для UI."""

    recording_started = Signal()
    recording_stopped = Signal(str)
    recording_error = Signal(str)

    def __init__(self, audio_in=None, parent=None) -> None:
        super().__init__(parent)
        self._audio_in = audio_in
        self._lock = threading.Lock()
        self._recording = False
        self._queue: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._sf = None
        self._path: str | None = None
        self._part: str | None = None
        self._frames = 0
        self._t0 = 0.0
        self._sample_rate = RECORD_SAMPLE_RATE
        self._channels = RECORD_CHANNELS
        self._error = ""

    # --- API ---

    def set_audio_in(self, audio_in) -> None:
        """Привязывает/меняет источник (AudioIn)."""
        self._audio_in = audio_in

    def is_recording(self) -> bool:
        return bool(self._recording)

    def get_path(self) -> str | None:
        return self._path

    def elapsed_seconds(self) -> float:
        """Сколько секунд идёт текущая запись (0.0, если не пишем)."""
        if not self._recording:
            return 0.0
        return max(0.0, time.perf_counter() - self._t0)

    def duration_seconds(self) -> float:
        """Длительность последней/текущей записи по числу записанных кадров."""
        return float(self._frames) / float(max(1, self._sample_rate))

    def frames_written(self) -> int:
        return int(self._frames)

    def last_error(self) -> str:
        return str(self._error or "")

    def start(self, path: str, sample_rate: int = RECORD_SAMPLE_RATE,
              channels: int = RECORD_CHANNELS) -> bool:
        """Начинает запись в path (пишет в path.part). False — если нельзя/ошибка."""
        with self._lock:
            if self._recording:
                self._error = "already_recording"
                return False
            ai = self._audio_in
            if ai is None or not hasattr(ai, "add_tap"):
                self._error = "no_input"
                return False
            if not bool(getattr(ai, "is_running", False)):
                self._error = "no_input"
                return False
            path = str(path or "").strip()
            if not path:
                self._error = "bad_path"
                return False
            part = path + ".part"
            try:
                fh = sf.SoundFile(
                    part,
                    mode="w",
                    samplerate=int(sample_rate),
                    channels=int(channels),
                    subtype=RECORD_SUBTYPE,
                    format="WAV",
                )
            except Exception:
                self._error = "write"
                return False
            self._sf = fh
            self._path = path
            self._part = part
            self._sample_rate = int(sample_rate)
            self._channels = int(channels)
            self._frames = 0
            self._error = ""
            self._queue = queue.Queue()
            self._recording = True
            self._t0 = time.perf_counter()
            self._thread = threading.Thread(
                target=self._writer_loop, daemon=True, name="AudioRecorder"
            )
            self._thread.start()
            try:
                ai.add_tap(self._on_chunk)
            except Exception:
                pass
        self.recording_started.emit()
        return True

    def stop(self) -> str | None:
        """Останавливает запись, атомарно публикует WAV. → путь или None (ошибка)."""
        path, _part = self._finish(commit=True)
        if path is None:
            self.recording_error.emit(self._error or "write")
            return None
        self.recording_stopped.emit(path)
        return path

    def cancel(self) -> None:
        """Останавливает запись и удаляет недописанный файл."""
        self._finish(commit=False)

    # --- внутреннее ---

    def _on_chunk(self, chunk) -> None:
        """Приёмник AudioIn (рабочий поток): копия чанка в очередь писателя."""
        if not self._recording:
            return
        try:
            arr = np.asarray(chunk, dtype=np.float32)
            if arr.ndim > 1:
                arr = arr.reshape(-1)
            if arr.size <= 0:
                return
            self._queue.put_nowait(arr.copy())
        except Exception:
            pass

    def _writer_loop(self) -> None:
        fh = self._sf
        q = self._queue
        written = 0
        try:
            while True:
                chunk = q.get()
                if chunk is None:
                    break
                data = np.asarray(chunk, dtype=np.float32)
                if data.size <= 0:
                    continue
                clipped = np.clip(data, -1.0, 1.0)
                if self._channels == 1:
                    fh.write(clipped)
                else:
                    fh.write(np.repeat(clipped.reshape(-1, 1), 2, axis=1))
                written += int(data.shape[0])
                self._frames = written
        except Exception:
            self._error = "write"
        finally:
            try:
                fh.close()
            except Exception:
                pass

    def _finish(self, commit: bool) -> tuple[str | None, str | None]:
        with self._lock:
            if not self._recording:
                return None, None
            self._recording = False
            ai = self._audio_in
            if ai is not None:
                try:
                    ai.remove_tap(self._on_chunk)
                except Exception:
                    pass
            try:
                self._queue.put_nowait(None)
            except Exception:
                pass
            thr = self._thread
            self._thread = None
            path = self._path
            part = self._part
            self._sf = None
        if thr is not None:
            try:
                thr.join(timeout=5.0)
            except Exception:
                pass
        if not commit:
            try:
                if part and os.path.isfile(part):
                    os.remove(part)
            except OSError:
                pass
            self._path = None
            self._part = None
            return None, None
        if self._error:
            try:
                if part and os.path.isfile(part):
                    os.remove(part)
            except OSError:
                pass
            self._path = None
            self._part = None
            return None, part
        try:
            if part and path and os.path.isfile(part):
                os.replace(part, path)
            else:
                self._error = "write"
                return None, part
        except OSError:
            self._error = "write"
            return None, part
        self._part = None
        return path, None
