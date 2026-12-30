# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hiddenimports = []
tmp_ret = collect_all('tinysoundfont')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('sounddevice')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]

# --- v3.0.0: ОДИН релизный профиль — pro ----------------------------------------
# Решение пользователя: размер 150–200 МБ не проблема, поэтому в релиз идёт один
# .exe со всем: numba + llvmlite, scipy, librosa, pyrubberband + вложенный
# rubberband.exe. Light-профиль (без numba/llvmlite/librosa) оставлен ТОЛЬКО как
# опция для разработки (GPS_BUILD_PROFILE=light) и НЕ выкладывается в релиз.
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


# --- v3.0.0: pyrubberband + вложенный rubberband.exe ------------------------------
# Решение пользователя: качество замедления важно -> rubberband.exe едет ВНУТРИ .exe.
# Ищем бинарник по очереди: resources/bin/rubberband.exe, tools/rubberband/rubberband.exe,
# корень проекта, затем PATH. Кладём в корень сборки (sys._MEIPASS): core/time_stretch.py
# сам добавляет эту папку в PATH, и pyrubberband находит CLI через subprocess.
# Бинарника нет — сборка не падает, stretch_wsola тихо уходит в audiotsm WSOLA.
#
# v3.0.0: вместо жёсткого списка DLL (libsndfile-1.dll, fftw3.dll, rubberband.dll,
# sndfile.dll — таких имён в resources/bin/ уже нет) забираем ВСЕ *.dll и *.exe из
# проектных папок с бинарником. Для rubberband.exe обязательна librubberband-3.dll —
# без неё CLI не запустится; наличие проверяем отдельно (см. ниже).
try:
    import glob as _glob
    import importlib.util
    import shutil as _shutil

    _rb_candidates = [
        os.path.join("resources", "bin", "rubberband.exe"),
        os.path.join("tools", "rubberband", "rubberband.exe"),
        "rubberband.exe",
    ]
    _rb_found = None
    for _cand in _rb_candidates:
        if os.path.isfile(_cand):
            _rb_found = _cand
            break
    if _rb_found is None:
        _rb_found = _shutil.which("rubberband")

    # Папки, из которых забираем *.dll + *.exe: только проектные (resources/bin,
    # tools/rubberband), плюс папка найденного CLI, если она внутри проекта.
    # Системные папки из PATH не сканируем — иначе в сборку попадёт лишний мусор.
    _scan_dirs = []
    for _rel in (os.path.join("resources", "bin"), os.path.join("tools", "rubberband")):
        if os.path.isdir(_rel):
            _abs_d = os.path.abspath(_rel)
            if _abs_d not in _scan_dirs:
                _scan_dirs.append(_abs_d)
    if _rb_found:
        _rb_dir = os.path.dirname(os.path.abspath(_rb_found))
        try:
            _proj_root = os.path.abspath(os.getcwd())
            if os.path.commonpath([_proj_root, _rb_dir]) == _proj_root and _rb_dir not in _scan_dirs:
                _scan_dirs.append(_rb_dir)
        except Exception:
            pass

    _rb_seen = set()
    _rb_bundled = []
    if _rb_found:
        _rb_src = os.path.abspath(_rb_found)
        _rb_seen.add(_rb_src.lower())
        binaries.append((_rb_src, "."))
        _rb_bundled.append(os.path.basename(_rb_src))

    for _dir in _scan_dirs:
        for _pattern in ("*.dll", "*.DLL", "*.exe", "*.EXE"):
            for _file in sorted(_glob.glob(os.path.join(_dir, _pattern))):
                _file_abs = os.path.abspath(_file)
                if _file_abs.lower() in _rb_seen:
                    continue
                _rb_seen.add(_file_abs.lower())
                binaries.append((_file_abs, "."))
                _rb_bundled.append(os.path.basename(_file_abs))

    if _rb_bundled:
        print("Вложено в корень сборки (rubberband/DLL):", ", ".join(sorted(_rb_bundled)))
    if _rb_found:
        if "librubberband-3.dll" in {n.lower() for n in _rb_bundled}:
            print("OK: librubberband-3.dll вложена в сборку — rubberband.exe запустится")
        else:
            print(
                "WARNING: librubberband-3.dll не найдена рядом с rubberband.exe — "
                "CLI не запустится, pyrubberband уйдёт в fallback (audiotsm WSOLA)"
            )
    else:
        print("WARNING: rubberband.exe не найден — pyrubberband уйдёт в fallback (audiotsm WSOLA)")

    if importlib.util.find_spec("pyrubberband") is not None:
        tmp_ret = collect_all('pyrubberband')
        datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
        hiddenimports += ['pyrubberband', 'pyrubberband.pyrb']
except Exception as _rb_exc:
    print("WARNING: pyrubberband не собран:", _rb_exc)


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
