"""AudioBackend (v3.0.0, приоритет 5): архитектурный шов для отдельного аудио-процесса.

Зачем: сейчас аудио-колбэк, микширование и фоновые задачи делят один
интерпретатор Python (GIL). Целевая архитектура — вынести колбэк и микширование
в ОТДЕЛЬНЫЙ процесс (multiprocessing + shared memory / кольцевой буфер) или в
Rust-модуль через pyo3, а UI-процесс общается с ним очередью команд и получает
обратно позицию.

Что сделано сейчас (шов, а не ломающая переделка):
• AudioBackend — интерфейс: команды (start/stop/seek), публикация звука,
  MP3-снимок, потоковая подача (append_audio), чтение позиции
  (in_preroll, audible_sample, loops_completed).
• InProcessAudioBackend — обёртка над текущим core/audio_out.py (поведение 1:1).
• ProcessAudioBackend — заготовка отдельного процесса: интерфейс объявлен,
  методы бросают NotImplementedError с описанием TODO.

Инварианты, которые НЕ меняются при любом переходе (rules.md v3.0.0):
• три offset'а (sync_offset_ms −300..+300, mp3_offset_ms без ограничений,
  input_offset_ms) считаются ТОЛЬКО в UI-процессе (OffsetConfig);
• generation_id (_synth_gen / _mp3_gen / _mp3_sync_gen / _mp3_peaks_gen)
  проверяются перед публикацией результата фоновой задачи;
• zero-alloc в аудио-колбэке (никаких np.zeros/empty/concat внутри);
• preroll: MP3 молчит, пока играет отсчёт/разгон.
"""

from __future__ import annotations

import numpy as np


class AudioBackend:
    """Интерфейс аудио-выхода (реализации: в процессе или отдельный процесс)."""

    # --- жизненный цикл ---
    def start(self) -> None:
        raise NotImplementedError

    def stop(self) -> None:
        raise NotImplementedError

    def shutdown(self) -> None:
        self.stop()

    # --- публикация звука ---
    def set_prepared_audio(self, *args, **kwargs) -> None:
        raise NotImplementedError

    def set_track_gains(self, gains: list[float]) -> None:
        raise NotImplementedError

    def set_mp3_mixer(self, mixer) -> None:
        raise NotImplementedError

    def set_mp3_state(self, state) -> None:
        raise NotImplementedError

    def seek_in_buffer(self, orig_sample: int) -> None:
        raise NotImplementedError

    def get_prepared_geometry(self) -> tuple[int, int, bool]:
        raise NotImplementedError

    # --- потоковая подача (Stage 2 streaming) ---
    def append_audio(self, chunk: np.ndarray, eof: bool = False) -> int:
        raise NotImplementedError

    def set_streaming_mode(self, enabled: bool, capacity_frames: int = 0) -> None:
        raise NotImplementedError

    def streaming_clear(self) -> None:
        raise NotImplementedError

    # --- позиция ---
    def get_smooth_playback_state(self) -> tuple[bool, int, int]:
        """(in_preroll, audible_sample, loops_completed)."""
        raise NotImplementedError


class InProcessAudioBackend(AudioBackend):
    """Текущая реализация: core/audio_out.py в том же процессе (поведение 1:1)."""

    def __init__(self, audio_out) -> None:
        self._audio = audio_out

    @property
    def audio_out(self):
        """Прямой доступ к исходному AudioOut (Transport работает с ним как раньше)."""
        return self._audio

    def start(self) -> None:
        self._audio.start()

    def stop(self) -> None:
        self._audio.stop()

    def set_prepared_audio(self, *args, **kwargs) -> None:
        self._audio.set_prepared_audio(*args, **kwargs)

    def set_track_gains(self, gains: list[float]) -> None:
        self._audio.set_track_gains(gains)

    def set_mp3_mixer(self, mixer) -> None:
        self._audio.set_mp3_mixer(mixer)

    def set_mp3_state(self, state) -> None:
        self._audio.set_mp3_state(state)

    def seek_in_buffer(self, orig_sample: int) -> None:
        self._audio.seek_in_buffer(orig_sample)

    def get_prepared_geometry(self) -> tuple[int, int, bool]:
        return self._audio.get_prepared_geometry()

    def append_audio(self, chunk: np.ndarray, eof: bool = False) -> int:
        return self._audio.append_audio(chunk, eof=eof)

    def set_streaming_mode(self, enabled: bool, capacity_frames: int = 0) -> None:
        if capacity_frames:
            self._audio.set_streaming_mode(enabled, capacity_frames)
        else:
            self._audio.set_streaming_mode(enabled)

    def streaming_clear(self) -> None:
        self._audio.streaming_clear()

    def get_smooth_playback_state(self) -> tuple[bool, int, int]:
        return self._audio.get_smooth_playback_state()


class ProcessAudioBackend(AudioBackend):
    """Заготовка отдельного аудио-процесса (shared memory) — пока НЕ включена.

    TODO (приоритет 5 из docs/ARCHITECTURE_LIMITS_AND_ALTERNATIVES.md, §2.4):
      1. процесс-воркер (multiprocessing.get_context("spawn")): OutputStream
         WASAPI и аудио-колбэк с zero-alloc микшированием;
      2. буферы (preroll/дорожки/MP3/кольцо) — в shared_memory
         (multiprocessing.shared_memory.SharedMemory), воркеру только
         дескрипторы (имя, форма, dtype, generation_id);
      3. команды из UI: mp.Queue — play, pause, seek, loop, mp3_state,
         streaming_append, shutdown;
      4. обратно в UI (не в колбэк): audible_sample, in_preroll, loops_completed,
         underrun_count — через shared-структуру с монотонным поколением;
      5. offset'ы и SyncMap остаются в UI-процессе: в воркер уходит только
         готовый аффинный снимок (buf, slope, intercept).
    """

    def __init__(self, *args, **kwargs) -> None:
        self._args = args
        self._kwargs = kwargs
        self._started = False

    def start(self) -> None:
        raise NotImplementedError(
            "ProcessAudioBackend: отдельный аудио-процесс ещё не реализован "
            "(см. TODO в docstring). Используйте InProcessAudioBackend."
        )

    def stop(self) -> None:
        self._started = False

    def set_prepared_audio(self, *args, **kwargs) -> None:
        raise NotImplementedError("ProcessAudioBackend: публикация буферов через shared_memory — TODO")

    def append_audio(self, chunk: np.ndarray, eof: bool = False) -> int:
        raise NotImplementedError("ProcessAudioBackend: потоковая запись в кольцо воркера — TODO")

    def set_streaming_mode(self, enabled: bool, capacity_frames: int = 0) -> None:
        raise NotImplementedError("ProcessAudioBackend: кольцо воркера — TODO")

    def streaming_clear(self) -> None:
        raise NotImplementedError("ProcessAudioBackend: сброс кольца воркера — TODO")

    def get_smooth_playback_state(self) -> tuple[bool, int, int]:
        raise NotImplementedError("ProcessAudioBackend: чтение позиции из shared-структуры — TODO")


def make_backend(audio_out, force_process: bool = False) -> AudioBackend:
    """Фабрика бэкенда: по умолчанию — текущий in-process путь (поведение 1:1)."""
    if force_process:
        return ProcessAudioBackend(audio_out)
    return InProcessAudioBackend(audio_out)
