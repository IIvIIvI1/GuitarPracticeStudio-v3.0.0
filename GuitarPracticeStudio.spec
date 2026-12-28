# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hiddenimports = []
tmp_ret = collect_all('tinysoundfont')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('sounddevice')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]

# --- v3.0.0: два профиля сборки (один spec + переменная окружения) ---------------
# GPS_BUILD_PROFILE=pro   (по умолчанию) — с numba JIT и librosa (E2), основной релиз;
# GPS_BUILD_PROFILE=light              — без numba и librosa (numpy-путь), лёгкий.
# Имя файла: pro -> GuitarPracticeStudio.exe, light -> GuitarPracticeStudio-light.exe.
import os

_BUILD_PROFILE = (os.environ.get("GPS_BUILD_PROFILE") or "pro").strip().lower()
_IS_LIGHT = _BUILD_PROFILE in ("light", "lite", "slim")
EXE_NAME = "GuitarPracticeStudio-light" if _IS_LIGHT else "GuitarPracticeStudio"

_COMMON_EXCLUDES = [
    "scipy.tests",
    "scipy.testing",
    "numba.tests",
    "numba.testing",
    "numba.cuda",
    "llvmlite.tests",
    "matplotlib",
    "pandas",
    "IPython",
    "pytest",
    "torch",
    "onnxruntime",
    "tkinter",
]
# light-профиль дополнительно выкидывает numba + llvmlite (+44 МБ) и librosa
# (E2 идёт по варианту B — librosa, она нужна только pro-профилю):
# core/time_stretch.py при ImportError сам идёт numpy-путём (результат идентичен).
_LIGHT_EXCLUDES = ["numba", "llvmlite", "librosa", "sklearn", "joblib", "soxr", "pooch"]
EXCLUDES = _COMMON_EXCLUDES + (_LIGHT_EXCLUDES if _IS_LIGHT else [])

# pro-профиль: E2 (Feedback Mode) использует librosa -> собираем её целиком
# (данные/бинарники/подмодули). Если librosa не установлена — сборка не падает,
# просто E2-функции уйдут в fallback.
if not _IS_LIGHT:
    try:
        import importlib.util

        if importlib.util.find_spec("librosa") is not None:
            tmp_ret = collect_all('librosa')
            datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
            hiddenimports += ['librosa']
    except Exception:
        pass


# --- Обход бага PyInstaller 6.x + Python 3.10 ------------------------------------
# Сканер байткода modulegraph вызывает dis.get_instructions() и падает с
# IndexError: tuple index out of range на файле scipy/stats/_stats_py.py
# (scipy.stats попадает в граф через librosa -> sklearn). Патчим сканер так,
# чтобы сбойный code-object просто пропускался (на работу .exe это не влияет).
try:
    import dis as _dis
    from PyInstaller.lib.modulegraph import util as _mg_util

    def _safe_iterate_instructions(code_object):
        try:
            yield from (
                i for i in _dis.get_instructions(code_object) if i.opname != "EXTENDED_ARG"
            )
        except Exception:
            pass
        yield None
        for constant in getattr(code_object, "co_consts", ()):
            if hasattr(constant, "co_code"):
                yield from _safe_iterate_instructions(constant)

    _mg_util.iterate_instructions = _safe_iterate_instructions
except Exception:
    pass


a = Analysis(
    ['main.py'],
    pathex=[],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # v3.0.0: профили сборки — EXCLUDES собирается выше по GPS_BUILD_PROFILE.
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=EXE_NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
