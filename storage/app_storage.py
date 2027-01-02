from __future__ import annotations

import json
import math
import os
import shutil
import sys
from dataclasses import asdict
from datetime import datetime, timezone

from core.models import PracticeSession


def _is_valid_sf2(path: str) -> bool:
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < 50_000:
            return False
        with open(path, "rb") as f:
            head = f.read(12)
        return len(head) >= 12 and head[0:4] == b"RIFF" and head[8:12] == b"sfbk"
    except OSError:
        return False


# v3.0.0 (шаг 2): три режима интерфейса — ключ ui_mode в settings.json
UI_MODE_ANALYSIS = "analysis"
UI_MODE_SYNC = "sync"
UI_MODE_TRAINING = "training"
UI_MODES = (UI_MODE_ANALYSIS, UI_MODE_SYNC, UI_MODE_TRAINING)
UI_MODE_DEFAULT = UI_MODE_ANALYSIS


class AppStorage:
    """Слой хранения (storage/): настройки аудио, слот user_bank.sf2 и лог сессий."""

    def __init__(self, storage_dir: str) -> None:
        if getattr(sys, "frozen", False):
            exe_dir = os.path.dirname(sys.executable)
            target = os.path.join(exe_dir, "storage")
            bundle = getattr(sys, "_MEIPASS", None)

            if bundle:
                bundle_storage = os.path.join(bundle, "storage")
                if os.path.isdir(bundle_storage) and not os.path.isdir(target):
                    try:
                        shutil.copytree(bundle_storage, target)
                    except (OSError, shutil.Error):
                        pass

            try:
                os.makedirs(target, exist_ok=True)
                probe = os.path.join(target, ".write_test")
                with open(probe, "w", encoding="utf-8") as f:
                    f.write("ok")
                os.remove(probe)
                storage_dir = target
            except OSError:
                appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
                storage_dir = os.path.join(appdata, "GuitarPracticeStudio", "storage")

        self.storage_dir = os.path.abspath(storage_dir)
        os.makedirs(self.storage_dir, exist_ok=True)
        self.settings_path = os.path.join(self.storage_dir, "settings.json")
        self.user_bank_path = os.path.join(self.storage_dir, "user_bank.sf2")
        self.sessions_dir = os.path.join(self.storage_dir, "sessions")
        os.makedirs(self.sessions_dir, exist_ok=True)

        self.user_bank_confirmed_in_session: bool = False

    def migrate_settings(self) -> tuple[bool, str]:
        """
        Миграция settings.json по правилам B5.0:
        Возвращает (ok, warn_key):
          ok=False, warn_key="warn.schema_newer"      - версия новее, файл не трогали
          ok=True,  warn_key="warn.sync_offset_reset" - offset сброшен в 0 (баннер)
          ok=True,  warn_key=""                       - тихая миграция / нечего делать
        """
        if not os.path.isfile(self.settings_path):
            return True, ""

        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            version = data.get("schema_version") or 0
            if version > 1:
                return False, "warn.schema_newer"

            changed = False
            warn_key = ""

            if "sync_offset_ms" in data:
                offset = data["sync_offset_ms"]
                if not isinstance(offset, (int, float)) or not (-300 <= offset <= 300):
                    data["sync_offset_ms"] = 0
                    changed = True
                    warn_key = "warn.sync_offset_reset"

            # v3.0.0 (шаг 2): «режим новичка» (ui_beginner_mode) → единый режим ui_mode.
            # Роль «режима новичка» берёт «Разбор» (analysis); старый ключ удаляется.
            if "ui_beginner_mode" in data:
                current = str(data.get("ui_mode", "") or "").strip().lower()
                if current not in UI_MODES:
                    data["ui_mode"] = UI_MODE_ANALYSIS
                data.pop("ui_beginner_mode", None)
                changed = True

            if version == 0:
                data["schema_version"] = 1
                changed = True

            if changed:
                with open(self.settings_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)

            return True, warn_key

        except Exception:
            return True, ""

    def load_audio_settings(self) -> dict:
        default_cfg = {
            "device_name": "",
            "hostapi": "Windows WASAPI",
            "sample_rate": 48000,
            "blocksize": 256,
        }
        if not os.path.isfile(self.settings_path):
            return default_cfg
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            audio = data.get("audio", {})
            default_cfg.update(audio)
        except Exception:
            pass
        return default_cfg

    def save_audio_settings(self, device_name: str, hostapi: str, sample_rate: int, blocksize: int) -> None:
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        data["audio"] = {
            "device_name": str(device_name),
            "hostapi": str(hostapi),
            "sample_rate": int(sample_rate),
            "blocksize": int(blocksize),
        }
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def load_sync_offset_ms(self) -> int:
        if not os.path.isfile(self.settings_path):
            return 0
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return max(-300, min(300, int(data.get("sync_offset_ms", 0))))
        except Exception:
            return 0

    def save_sync_offset_ms(self, ms: int) -> None:
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        data["sync_offset_ms"] = max(-300, min(300, int(ms)))
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    # --- v3.0.0 (Фаза 1): баланс «Синт ↔ Ориг» и мёртвые зоны mute ---

    def load_mp3_balance(self) -> int:
        """Положение слайдера «Синт ↔ Ориг» (0..100), по умолчанию 50.

        Ключ mp3_balance аддитивный: schema_version и остальные ключи не меняются.
        """
        if not os.path.isfile(self.settings_path):
            return 50
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return max(0, min(100, int(round(float(data.get("mp3_balance", 50))))))
        except (OSError, ValueError, TypeError):
            return 50

    def save_mp3_balance(self, value: int) -> None:
        """Сохраняет только ключ mp3_balance (0..100), не затирая остальные настройки."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        try:
            data["mp3_balance"] = max(0, min(100, int(round(float(value)))))
        except (TypeError, ValueError):
            data["mp3_balance"] = 50
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # --- v3.0.0 (шаг 2): режим интерфейса (аддитивный ключ ui_mode) ---

    def load_ui_mode(self) -> str:
        """Режим интерфейса: "analysis" | "sync" | "training" (по умолчанию "analysis").

        Неизвестное/битое значение (или отсутствие файла/ключа) → "analysis".
        """
        if not os.path.isfile(self.settings_path):
            return UI_MODE_DEFAULT
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            raw = str(data.get("ui_mode", UI_MODE_DEFAULT) or "").strip().lower()
        except (OSError, ValueError, TypeError, AttributeError):
            return UI_MODE_DEFAULT
        return raw if raw in UI_MODES else UI_MODE_DEFAULT

    def save_ui_mode(self, value: str) -> None:
        """Сохраняет только ключ ui_mode, не затирая остальные настройки и schema_version."""
        mode = str(value or "").strip().lower()
        if mode not in UI_MODES:
            mode = UI_MODE_DEFAULT
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        data["ui_mode"] = mode
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def load_ui_mode_tips_seen(self) -> list[str]:
        """Режимы, для которых уже показана подсказка первого переключения.

        v3.0.1: миграция старых форматов ключа ui_mode_tips_seen на чтении:
          • bool: true — считаем, что все три тултипа уже показаны, false — ни одного;
          • dict {"analysis": true, ...} — берём режимы со значением true;
          • list ["analysis", ...] — штатный формат (как есть).
        """
        if not os.path.isfile(self.settings_path):
            return []
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            raw = data.get("ui_mode_tips_seen", [])
        except (OSError, ValueError, TypeError, AttributeError):
            return []
        if isinstance(raw, bool):
            return list(UI_MODES) if raw else []
        if isinstance(raw, dict):
            return [m for m in UI_MODES if bool(raw.get(m))]
        if not isinstance(raw, (list, tuple)):
            return []
        seen: list[str] = []
        for item in raw:
            val = str(item or "").strip().lower()
            if val in UI_MODES and val not in seen:
                seen.append(val)
        return seen

    def save_ui_mode_tips_seen(self, modes) -> None:
        """Сохраняет только ключ ui_mode_tips_seen, не затирая остальные настройки."""
        clean: list[str] = []
        for item in modes or ():
            val = str(item or "").strip().lower()
            if val in UI_MODES and val not in clean:
                clean.append(val)
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        data["ui_mode_tips_seen"] = clean
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # --- v3.0.0 (Фаза 2): «режим новичка» (deprecated: удаляется на шаге 5) ---

    def load_beginner_mode(self) -> bool:
        """DEPRECATED (v3.0.0, шаг 2): True, если включён «режим новичка».

        Ключ ui_beginner_mode миграцией переводится в ui_mode = "analysis" и удаляется;
        метод оставлен до удаления «режима новичка» из UI (шаг 5).
        """
        if not os.path.isfile(self.settings_path):
            return False
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return bool(data.get("ui_beginner_mode", False))
        except (OSError, ValueError, TypeError):
            return False

    def save_beginner_mode(self, enabled: bool) -> None:
        """DEPRECATED (v3.0.0, шаг 2): сохраняет ключ ui_beginner_mode (удаляется на шаге 5)."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        data["ui_beginner_mode"] = bool(enabled)
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # --- v3.0.0 (Фаза 3): обучение режима синхронизации (аддитивный ключ) ---

    def load_sync_onboarding_done(self) -> bool:
        """True, если пошаговое обучение sync-режима уже пройдено/пропущено."""
        if not os.path.isfile(self.settings_path):
            return False
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return bool(data.get("sync_onboarding_done", False))
        except (OSError, ValueError, TypeError):
            return False

    def save_sync_onboarding_done(self, done: bool) -> None:
        """Сохраняет только ключ sync_onboarding_done, не затирая остальные настройки."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        data["sync_onboarding_done"] = bool(done)
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # --- v3.0.1: онбординг (экран приветствия при первом запуске, аддитивный ключ) ---

    def load_onboarding_done(self) -> bool:
        """True, если экран приветствия уже пройден.

        Ключ onboarding_done (bool, default False). Если его нет, но в файле есть
        старые/альтернативные имена (onboarding_shown / welcome_shown / first_run_done) —
        читаем их (миграция на чтении, schema_version не меняется).
        """
        if not os.path.isfile(self.settings_path):
            return False
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError, TypeError):
            return False
        if not isinstance(data, dict):
            return False
        if "onboarding_done" in data:
            return bool(data.get("onboarding_done"))
        for legacy in ("onboarding_shown", "welcome_shown", "first_run_done"):
            if legacy in data:
                return bool(data.get(legacy))
        return False

    def save_onboarding_done(self, done: bool) -> None:
        """Сохраняет только ключ onboarding_done, не затирая остальные настройки."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        data["onboarding_done"] = bool(done)
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # --- v3.0.1: feature flags (аддитивный ключ feature_flags, schema_version = 1) ---

    FEATURE_FLAG_DEFAULTS: dict = {
        "use_opengl_fretboard": True,   # гриф на QOpenGLWidget (выкл. → софтверный QPainter)
        "use_pyrubberband": True,       # замедление петель через Rubber Band (выкл. → audiotsm WSOLA)
        # зарезервирован под будущий C++-модуль нативного вывода; в UI не показывается
        "use_native_audio": True,
    }

    def load_feature_flags(self) -> dict:
        """Флаги функций: словарь name → bool, дополненный дефолтами.

        Мусор не ломает чтение: не-dict в ключе → все дефолты; не-bool значение
        конкретного флага → дефолт этого флага.
        """
        flags = dict(self.FEATURE_FLAG_DEFAULTS)
        if not os.path.isfile(self.settings_path):
            return flags
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError, TypeError):
            return flags
        if not isinstance(data, dict):
            return flags
        raw = data.get("feature_flags", {})
        if not isinstance(raw, dict):
            return flags
        for key, default in self.FEATURE_FLAG_DEFAULTS.items():
            if key in raw:
                val = raw.get(key)
                flags[key] = bool(val) if isinstance(val, bool) else bool(default)
        return flags

    def is_feature_enabled(self, name: str, default: bool = True) -> bool:
        """Значение одного флага (неизвестный ключ → default)."""
        flags = self.load_feature_flags()
        if name in flags:
            return bool(flags[name])
        return bool(default)

    def save_feature_flag(self, name: str, value: bool) -> None:
        """Пишет один флаг, не затирая остальные флаги и настройки."""
        self.save_feature_flags({name: bool(value)})

    def save_feature_flags(self, flags: dict) -> None:
        """Пишет несколько флагов (только известные ключи), не затирая остальное."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        current = data.get("feature_flags")
        current = dict(current) if isinstance(current, dict) else {}
        for key, val in (flags or {}).items():
            if key in self.FEATURE_FLAG_DEFAULTS:
                current[key] = bool(val)
        data["feature_flags"] = current
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # --- v3.0.1: MIDI-вход (аддитивный ключ midi_input, schema_version = 1) ---

    MIDI_MSG_TYPES = ("note_on", "note_off", "control_change")
    MIDI_DEFAULT_MAPPING: dict = {
        "play_pause": {"type": "control_change", "channel": None, "data": 64},
        "stop": {"type": "note_on", "channel": None, "data": 60},
    }

    def load_midi_settings(self) -> dict:
        """Настройки MIDI-входа: {"enabled": bool, "device": str, "mapping": {...}}.

        Мусор не ломает чтение: не-dict → дефолты; неизвестные/битые правила
        маппинга отбрасываются; пустой маппинг → дефолтный.
        """
        cfg: dict = {
            "enabled": False,
            "device": "",
            "mapping": {k: dict(v) for k, v in self.MIDI_DEFAULT_MAPPING.items()},
        }
        if not os.path.isfile(self.settings_path):
            return cfg
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError, TypeError):
            return cfg
        if not isinstance(data, dict):
            return cfg
        raw = data.get("midi_input")
        if not isinstance(raw, dict):
            return cfg
        raw_enabled = raw.get("enabled", False)
        cfg["enabled"] = raw_enabled if isinstance(raw_enabled, bool) else False
        raw_dev = raw.get("device", "")
        cfg["device"] = raw_dev.strip() if isinstance(raw_dev, str) else ""
        mapping = self._clean_midi_mapping(raw.get("mapping"))
        if mapping:
            cfg["mapping"] = mapping
        return cfg

    def _clean_midi_mapping(self, raw) -> dict:
        """Валидация маппинга: {action: {type, channel|None, data}}; мусор отбрасывается."""
        if not isinstance(raw, dict):
            return {}
        clean: dict = {}
        for action, rule in raw.items():
            name = str(action or "").strip()
            if not name or not isinstance(rule, dict):
                continue
            mtype = str(rule.get("type", "") or "").strip().lower()
            if mtype not in self.MIDI_MSG_TYPES:
                continue
            try:
                data_val = int(rule.get("data"))
            except (TypeError, ValueError):
                continue
            ch_raw = rule.get("channel")
            if ch_raw is None:
                ch = None
            else:
                try:
                    ch = int(ch_raw)
                except (TypeError, ValueError):
                    continue
                if not (0 <= ch <= 15):
                    continue
            clean[name] = {"type": mtype, "channel": ch, "data": data_val}
        return clean

    def save_midi_settings(self, cfg: dict) -> None:
        """Пишет только ключ midi_input, не затирая остальные настройки."""
        cfg = cfg if isinstance(cfg, dict) else {}
        mapping = self._clean_midi_mapping(cfg.get("mapping"))
        if not mapping:
            mapping = {k: dict(v) for k, v in self.MIDI_DEFAULT_MAPPING.items()}
        out = {
            "enabled": bool(cfg.get("enabled", False)),
            "device": str(cfg.get("device", "") or ""),
            "mapping": mapping,
        }
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        data["midi_input"] = out
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def load_count_in_settings(self) -> dict:
        """B5.4: настройки отсчёта (Count-in). Отсутствующие ключи → дефолты (1 такт, клики, 1-й круг)."""
        cfg = {
            "count_in_bars": 1,
            "count_in_mode": "clicks",
            "count_in_loop_mode": "first",
        }
        if not os.path.isfile(self.settings_path):
            return cfg
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return cfg

        bars = data.get("count_in_bars", cfg["count_in_bars"])
        if bars not in (0, 1, 2, 4):
            try:
                bars = min((0, 1, 2, 4), key=lambda c: abs(c - int(bars)))
            except (TypeError, ValueError):
                bars = cfg["count_in_bars"]
        mode = str(data.get("count_in_mode", cfg["count_in_mode"]) or "").strip().lower()
        loop_mode = str(
            data.get("count_in_loop_mode", cfg["count_in_loop_mode"]) or ""
        ).strip().lower()
        return {
            "count_in_bars": int(bars),
            "count_in_mode": mode if mode in ("clicks", "preroll") else "clicks",
            "count_in_loop_mode": loop_mode if loop_mode in ("first", "every", "off") else "first",
        }

    def save_count_in_settings(self, bars: int, mode: str, loop_mode: str) -> None:
        """B5.4: сохраняет только ключи отсчёта, не затирая остальные настройки и schema_version."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        try:
            bars_v = int(bars)
        except (TypeError, ValueError):
            bars_v = 1
        data["count_in_bars"] = min((0, 1, 2, 4), key=lambda c: abs(c - bars_v))
        data["count_in_mode"] = "preroll" if str(mode) == "preroll" else "clicks"
        data["count_in_loop_mode"] = (
            loop_mode if loop_mode in ("first", "every", "off") else "first"
        )
        with open(self.settings_path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def get_active_user_bank(self) -> str | None:
        if _is_valid_sf2(self.user_bank_path):
            return self.user_bank_path
        return None

    # --- E2 (v3.0.0): Feedback Mode (аддитивные ключи, schema_version не меняется) ---

    def load_feedback_settings(self) -> dict:
        """Настройки Feedback Mode: режим анализа, допуск (мс), задержка анализа (с),
        Wait Mode и таймаут ожидания (с)."""
        cfg = {
            "feedback_mode": "auto",
            "feedback_tolerance_ms": 50,
            "input_chunk_seconds": 2.0,
            "wait_mode": False,
            "wait_mode_timeout_sec": 5.0,
        }
        if not os.path.isfile(self.settings_path):
            return cfg
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return cfg
        mode = str(data.get("feedback_mode", cfg["feedback_mode"]) or "").strip().lower()
        cfg["feedback_mode"] = mode if mode in ("auto", "mono", "chord") else "auto"
        try:
            tol = int(round(float(data.get("feedback_tolerance_ms", cfg["feedback_tolerance_ms"]))))
            cfg["feedback_tolerance_ms"] = max(10, min(300, tol))
        except (TypeError, ValueError):
            cfg["feedback_tolerance_ms"] = 50
        try:
            chunk = float(data.get("input_chunk_seconds", cfg["input_chunk_seconds"]))
            cfg["input_chunk_seconds"] = min((2.0, 4.0, 8.0), key=lambda c: abs(c - chunk))
        except (TypeError, ValueError):
            cfg["input_chunk_seconds"] = 2.0
        cfg["wait_mode"] = bool(data.get("wait_mode", False))
        try:
            wt = float(data.get("wait_mode_timeout_sec", cfg["wait_mode_timeout_sec"]))
            cfg["wait_mode_timeout_sec"] = min((3.0, 5.0, 10.0), key=lambda c: abs(c - wt))
        except (TypeError, ValueError):
            cfg["wait_mode_timeout_sec"] = 5.0
        return cfg

    def save_feedback_settings(
        self,
        mode: str,
        tolerance_ms: int,
        chunk_seconds: float,
        wait_mode: bool | None = None,
        wait_timeout_sec: float | None = None,
    ) -> None:
        """Сохраняет только ключи Feedback Mode, не затирая остальные настройки."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        m = str(mode or "").strip().lower()
        data["feedback_mode"] = m if m in ("auto", "mono", "chord") else "auto"
        try:
            data["feedback_tolerance_ms"] = max(10, min(300, int(round(float(tolerance_ms)))))
        except (TypeError, ValueError):
            data["feedback_tolerance_ms"] = 50
        try:
            chunk = float(chunk_seconds)
            data["input_chunk_seconds"] = min((2.0, 4.0, 8.0), key=lambda c: abs(c - chunk))
        except (TypeError, ValueError):
            data["input_chunk_seconds"] = 2.0
        if wait_mode is not None:
            data["wait_mode"] = bool(wait_mode)
        if wait_timeout_sec is not None:
            try:
                wt = float(wait_timeout_sec)
                data["wait_mode_timeout_sec"] = min((3.0, 5.0, 10.0), key=lambda c: abs(c - wt))
            except (TypeError, ValueError):
                data["wait_mode_timeout_sec"] = 5.0
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # --- E1 (v3.0.0): вход AudioIn (аддитивные ключи, schema_version не меняется) ---

    def load_input_settings(self) -> dict:
        """Настройки входа AudioIn: устройство, Noise Gate (дБ), input_offset_ms.

        Ключи аддитивные (input_device, input_noise_gate_db, input_offset_ms) и
        НЕ смешиваются с sync_offset_ms (курсор) и mp3_offset_ms (привязка MP3).
        """
        cfg = {
            "input_device": "",
            "input_noise_gate_db": -45.0,
            "input_offset_ms": 0,
            "input_gain_db": 0.0,
        }
        if not os.path.isfile(self.settings_path):
            return cfg
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            return cfg
        try:
            cfg["input_device"] = str(data.get("input_device", cfg["input_device"]) or "")
        except Exception:
            cfg["input_device"] = ""
        try:
            gate = float(data.get("input_noise_gate_db", cfg["input_noise_gate_db"]))
            cfg["input_noise_gate_db"] = max(-70.0, min(-5.0, gate))
        except (TypeError, ValueError):
            cfg["input_noise_gate_db"] = -45.0
        try:
            cfg["input_offset_ms"] = int(round(float(data.get("input_offset_ms", 0) or 0)))
        except (TypeError, ValueError):
            cfg["input_offset_ms"] = 0
        try:
            gain = float(data.get("input_gain_db", cfg["input_gain_db"]) or 0.0)
            cfg["input_gain_db"] = round(max(-12.0, min(24.0, gain)), 1) if math.isfinite(gain) else 0.0
        except (TypeError, ValueError):
            cfg["input_gain_db"] = 0.0
        return cfg

    def save_input_settings(
        self,
        device_name: str,
        gate_db: float,
        offset_ms: int | None = None,
    ) -> None:
        """Сохраняет только ключи входа, не затирая остальные настройки и schema_version."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        data["input_device"] = str(device_name or "")
        try:
            data["input_noise_gate_db"] = round(max(-70.0, min(-5.0, float(gate_db))), 1)
        except (TypeError, ValueError):
            data["input_noise_gate_db"] = -45.0
        if offset_ms is not None:
            try:
                data["input_offset_ms"] = int(round(float(offset_ms)))
            except (TypeError, ValueError):
                data["input_offset_ms"] = 0
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # --- Правка B (v3.0.0): усиление входа (аддитивный ключ input_gain_db) ---

    def load_input_gain_db(self) -> float:
        """Усиление входа AudioIn (дБ), clamp −12…+24, по умолчанию 0.0.

        Ключ input_gain_db аддитивный: schema_version и остальные ключи не меняются.
        """
        if not os.path.isfile(self.settings_path):
            return 0.0
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            value = float(data.get("input_gain_db", 0.0))
        except (OSError, ValueError, TypeError, AttributeError):
            return 0.0
        if not math.isfinite(value):
            return 0.0
        return round(max(-12.0, min(24.0, value)), 1)

    def save_input_gain_db(self, db: float) -> None:
        """Сохраняет только ключ input_gain_db (−12…+24 дБ), не затирая остальные."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        try:
            value = float(db)
        except (TypeError, ValueError):
            value = 0.0
        if not math.isfinite(value):
            value = 0.0
        data["input_gain_db"] = round(max(-12.0, min(24.0, value)), 1)
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    # --- v3.0.0: горизонтальный зум табов (аддитивный ключ tab_zoom_bars) ---

    def load_tab_zoom_bars(self) -> float:
        """Сколько тактов помещается на всю ширину дорожки табов (0.25..3.0).

        Ключ tab_zoom_bars аддитивный: schema_version и остальные ключи не меняются.
        По умолчанию 3.0 — как было до появления зума.
        """
        if not os.path.isfile(self.settings_path):
            return 3.0
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            value = float(data.get("tab_zoom_bars", 3.0))
        except (OSError, ValueError, TypeError):
            return 3.0
        value = max(0.25, min(3.0, value))
        return round(value * 4.0) / 4.0

    def save_tab_zoom_bars(self, bars: float) -> None:
        """Сохраняет только ключ tab_zoom_bars, не затирая остальные настройки."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        try:
            value = max(0.25, min(3.0, float(bars)))
        except (TypeError, ValueError):
            value = 3.0
        data["tab_zoom_bars"] = round(value * 4.0) / 4.0
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def install_user_bank(self, source_sf2_path: str) -> str:
        src = os.path.abspath(source_sf2_path)
        dst = os.path.abspath(self.user_bank_path)
        if not os.path.isfile(src):
            raise FileNotFoundError(f"Файл SoundFont не найден: {source_sf2_path}")
        if not _is_valid_sf2(src):
            raise ValueError(
                "Выбранный файл не похож на корректный SoundFont (.sf2). "
                "Проверьте, что скачана полная банка (обычно 10–200 МБ), а не заглушка."
            )
        os.makedirs(self.storage_dir, exist_ok=True)
        if src.lower() != dst.lower():
            shutil.copyfile(src, dst)
        # Правка F: помним, откуда скопирован банк (для показа пути в диалоге)
        self.save_user_bank_source_path(src)
        return self.user_bank_path

    # --- Правка F (v3.0.0): источник пользовательского банка SF2 ---

    def load_user_bank_source_path(self) -> str:
        """Путь, откуда скопирован банк (ключ user_bank_source_path); "" если неизвестен."""
        if not os.path.isfile(self.settings_path):
            return ""
        try:
            with open(self.settings_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            return str(data.get("user_bank_source_path", "") or "")
        except (OSError, ValueError, TypeError, AttributeError):
            return ""

    def save_user_bank_source_path(self, path: str) -> None:
        """Сохраняет только ключ user_bank_source_path, не затирая остальные настройки."""
        data = {}
        if os.path.isfile(self.settings_path):
            try:
                with open(self.settings_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        if not isinstance(data, dict):
            data = {}
        data["user_bank_source_path"] = str(path or "")
        try:
            with open(self.settings_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except OSError:
            pass

    def remove_user_bank(self) -> bool:
        """Удаляет storage/user_bank.sf2 и сбрасывает user_bank_source_path.

        Возвращает True, если файл банка реально был удалён.
        """
        removed = False
        try:
            if os.path.isfile(self.user_bank_path):
                os.remove(self.user_bank_path)
                removed = True
        except OSError:
            removed = False
        self.save_user_bank_source_path("")
        self.user_bank_confirmed_in_session = False
        return removed

    def get_default_tabs_dir(self) -> str:
        cfg_file = os.path.join(self.storage_dir, "tabs_dir.json")
        if os.path.isfile(cfg_file):
            try:
                with open(cfg_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                saved = os.path.normpath(str(data.get("tabs_dir", "")).strip())
                if saved and os.path.isdir(saved):
                    return saved
            except (OSError, ValueError):
                pass
        default_dir = os.path.join(os.path.dirname(self.storage_dir), "tabs")
        os.makedirs(default_dir, exist_ok=True)
        return default_dir

    def set_default_tabs_dir(self, folder_path: str) -> None:
        if not folder_path:
            return
        norm = os.path.normpath(os.path.abspath(folder_path))
        if not os.path.isdir(norm):
            return
        os.makedirs(self.storage_dir, exist_ok=True)
        cfg_file = os.path.join(self.storage_dir, "tabs_dir.json")
        with open(cfg_file, "w", encoding="utf-8") as f:
            json.dump({"tabs_dir": norm}, f, ensure_ascii=False, indent=2)

    def save_practice_session(self, session: PracticeSession) -> str | None:
        if session.loops_run == 0 and not session.stumble_marks:
            return None
        # Микросекунды в имени файла: два сохранения в одну секунду не перезатрут друг друга
        stamp = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d_%H%M%S_%f")
        os.makedirs(self.sessions_dir, exist_ok=True)
        out_path = os.path.join(self.sessions_dir, f"session_{stamp}.json")
        suffix = 1
        while os.path.exists(out_path):
            out_path = os.path.join(self.sessions_dir, f"session_{stamp}_{suffix}.json")
            suffix += 1
        payload = {
            "started_at": session.started_at.isoformat(),
            "saved_at": datetime.now(timezone.utc).astimezone().isoformat(),
            "song_ref": session.song_ref,
            "loops_run": session.loops_run,
            "stumble_marks": [asdict(m) for m in session.stumble_marks],
        }
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return out_path

    def _tab_edits_path(self) -> str:
        return os.path.join(self.storage_dir, "tab_edits.json")

    def load_tab_edits(self, tab_path: str) -> list[dict]:
        if not tab_path:
            return []
        p = self._tab_edits_path()
        if not os.path.isfile(p):
            return []
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            key = os.path.abspath(tab_path)
            edits = data.get(key, [])
            return edits if isinstance(edits, list) else []
        except Exception:
            return []

    def save_tab_edits(self, tab_path: str, edits: list[dict]) -> None:
        if not tab_path:
            return
        p = self._tab_edits_path()
        data = {}
        if os.path.isfile(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
        key = os.path.abspath(tab_path)
        data[key] = edits
        try:
            with open(p, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception:
            pass