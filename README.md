# 🎸 Guitar Practice Studio (GPS STUDIO) v3.0.0

**Language:** [English](#-english) | [Русский](#-русский)

> **v3.0.0** — A studio trainer that **LISTENS** to your playing: a fast, native 60 FPS desktop guitar practice trainer built with Python (PySide6 + WASAPI + TinySoundFont). Focused on deliberate daily practice without game gimmicks, 3D clutter, or bloated DAW menus — and now it listens.

<!-- Replace the line below with a real screenshot once available:
![Guitar Practice Studio UI](docs/preview.png)
-->

---

## 🇬🇧 English

### ✨ Core Capabilities
* **All Major Tab Formats:** Opens `.gp3`, `.gp4`, `.gp5`, `.gpx` (BCFZ/BCFS), `.gp`, and `.gtp` files with full repeat and alternate-ending unfolding.
* **Live SoundFont Audio (SF2):** Low-latency WASAPI playback at 48 kHz using a single `TinySoundFont` engine with dedicated percussion channel mapping.
* **60 FPS Scrolling Tabs & GPU Fretboard:** `QOpenGLWidget` rendering for the fretboard (automatic fallback to `QPainter` when OpenGL is unavailable), 3 bars per screen with note capsules, playhead glow, note afterglow (170 ms), string color coding, and section bookmarks on the minimap.
* **Pitch-Preserving Slowdown (WSOLA):** Slow down tricky riffs without altering guitar pitch, plus fast resampling for full-track previews. Optional `scipy.signal.resample_poly` (default in `resample_to_rate`, opt-in in `resample_linear` via `GPS_SCIPY_LINEAR=1`) and optional `pyrubberband` engine (`GPS_RUBBERBAND=1`, requires the `rubberband` CLI in PATH) — both with silent fallback.
* **Full-Song Streaming (Stage 2):** Whole-song slowdown is rendered in 8-second chunks into a ring buffer (memory ≈ 50 MB instead of ~115 MB for a 5-minute song), while loops stay on the cached WSOLA path (≤ 30 s).
* **MP3 / WAV Backing Track Sync:** Attach an original recording to a tab, decode it in the background (48 kHz stereo, up to 15 min), balance «Synth ↔ Original», and auto-fit the intro offset within **±15 s** (two-stage FFT peak correlation). The main sync mode is a **single 44-px peak lane** with a mirrored wave — Tab up, MP3 down — and bright HF reference peaks over a dim background: drag the MP3 row or use the wheel (±10 ms, Shift ±50 ms), the shift applies **live** (the recording is never stretched or re-rendered), the **`±N ms` badge** near the transport changes colour (neutral → green < 30 → amber 30–80 → red > 80), and the value is written to `tab_mp3.json` on mouse release or via «Save»; «Reset» returns 0 at once. The sync-point editor (two 28-px lanes, 1x/2x/4x zoom, bar grid `T.1 / T.5…`, per-point tooltips `Bar N (mm:ss.d) ↔ MP3 mm:ss.d`, instant junction audition) lives under “Advanced → Points editor”.
* **Mute Zones on the Synth ↔ Original Slider:** the outer **8 %** of the balance slider mute the opposite source — the far-left zone plays the synth only (MP3 muted), the far-right one plays the MP3 only (synth muted). The active label highlights and the slider changes its style; the audio callback only reads a `bool` (zero allocation).
* **Beginner Mode:** hides everything secondary (extra cards, advanced submenus, sync tools, zoom pill) and leaves only Open, Play, Loop, Slowdown, MP3 and Volume — the state is stored in `settings.json`.
* **Unified 2.5D Studio Design System:** a warm low-fatigue dark palette (`#12100e` / `#1a1613`), rounded cards (5–10 px radii), soft borders and depth shadows, glow highlights on the playhead and fretboard, Lucide SVG icons (24×24, stroke 2) — a coherent studio look with zero gamification.
* **Loop Slowdown & Transpose:** Slow down and transpose A–B loops for both synth and MP3 (WSOLA), transpose audio by **−6..+6 semitones** (tabs and `Song` stay untouched), LRU loop stretch cache (loops ≤ 30 s).
* **Capo Support:** Capo fret is parsed from GPIF and legacy files, notes sound transposed, and the fretboard shows the capo bar with a `Capo N` badge.
* **Smart A–B Loop & Count-In Trainer:** Loop any bar range with customizable count-in (metronome clicks or musical pre-roll from the previous bar) and first-pass-only or every-pass ramp options.
* **AudioIn (E1):** Guitar input capture from a USB audio interface or a microphone via `sounddevice` (auto-resampled to 48 kHz), live VU meter, Noise Gate (dB) and **Quick Ping Check** — 5–8 s of steady notes against the built-in clicks, `input_offset_ms` = median of the measured deviations (stored separately from cursor sync and MP3 offset).
* **Feedback Mode (E2):** Your playing is analysed with `librosa` — YIN pitch (16 kHz, optimized), onset detection, chroma chords and DTW alignment — and compared to the tablature: an **Early / On Time / Late** deviation scale, note-level error overlay on the tabs (`early` / `late` / `wrong_note` / `missed` / `ok`), and a status ring on the fretboard. Diagnostics only — no scores, stars or levels.
* **Wait Mode (E2):** Step-by-step practice — the music stops at the next note and waits until you play it correctly (fast built-in pitch detector without librosa, configurable timeout 3 / 5 / 10 s), then continues; the next note is highlighted on the tabs and the fretboard.
* **Distraction-Free Focus Mode (`F11` / `Esc`):** Hides control cards so you can focus purely on the fretboard and tabs.
* **Non-Destructive Tab Edits & Bilingual UI:** Edit frets/strings safely without corrupting original files (`storage/tab_edits_v2.json` with `schema_version = 2`, v0/v1 migration, atomic write and `.bak` on broken JSON), and switch between **EN** and **RU** on the fly.
* **Clean Architecture:** `main_window.py` is split into controllers (`ui/controllers/`: menu, focus, count-in, sync), plus `core/audio_backend.py` (audio backend seam) and `core/transcription/` (E4 module interface).

### 🗺️ Development Roadmap
* **Done — Core & Audio Engine (Stage A):** 6-format parser, SF2 synth engine, WSOLA time-stretch, thread-safe transport, and automated `unittest` suite.
* **Done — Studio Dark UI, 60 FPS Polish & Smart Loop Ramp (Stage B):** Warm low-fatigue dark palette, SVG icons, 3 bars per screen with note capsules, playhead glow, fretboard afterglow, song section markers, count-in/pre-roll trainer, Focus Mode (`F11`/`Esc`), and adaptive minimap.
* **Done — Backing Track Sync & Transpose (Stage C):** MP3/WAV binding with background decoding and volume balance, monotonic sync-point editor with 1x/2x/4x zoom, ±15 s auto-fit by attack peaks, visual sync lanes with bar grid, loop slowdown/transpose for MP3, capo support, and compact mixer cards.
* **Done in v3.0.0 — Listening Trainer & Free Stack (Stages E1–E2 + platform work):** AudioIn (VU + Noise Gate + Quick Ping Check), Feedback Mode (librosa YIN/onset/chroma/DTW, Early / On Time / Late scale, tab error overlay and fretboard ring), Wait Mode with timeout, `numba`/`scipy`/`pyrubberband` support with fallbacks, GPU fretboard, controller split, Stage 2 streaming, `schema_version = 2` for tab edits, **pro** (~141 MB) / **light** (~58 MB) build profiles, mute zones on the balance slider, Beginner Mode and the visual MP3 offset with a live `±N ms` badge.
* **Next — Dedicated Drum Kit & SF2 Folder Scanner (Stages D1–D2):** Separate drum SF2 bank slot and automatic SF2 folder scanning.
* **Planned — Chords, Key & Chord Diagram (Stage D3):** Live chord recognition, key detection (respecting transpose) and a compact chord fingering widget.
* **Planned — Exercise Generator & Transcription (Stages E3–E4):** Spaced-repetition exercise generator (`.gsp`, Speed Ladder, chunking, hotspots based on real E2 errors) and an optional riff transcription module (never bundled into the base `.exe`). The E3 core modules (SM-2 scheduler, practice planner, hotspot analysis) already live in `core/`.

### 🚀 Quick Start
1. **Windows Executable (Recommended):** download the latest release archive from the [Releases](../../releases) section, extract it, and run the build you need:
   * **`GuitarPracticeStudio.exe` — pro profile (~141 MB, recommended):** includes `numba` (JIT resampling) and `librosa` — Feedback Mode works out of the box.
   * **`GuitarPracticeStudio-light.exe` — light profile (~58 MB):** no `numba`/`librosa`; everything else works, but Feedback Mode is unavailable (the app says so instead of crashing).
2. **From Source (Python 3.11 / 3.12):**
   ```bash
   git clone https://github.com/IIvIIvI1/GuitarPracticeStudio-v3.0.0.git
   cd GuitarPracticeStudio
   pip install -r requirements.txt
   python main.py
   ```
   *(Place your `.sf2` SoundFont bank into `storage/user_bank.sf2` or select one in settings. For Feedback Mode from source, also install `pip install -r requirements-pro.txt` — that adds `librosa`.)*

### ☕ Support & Community
* **YouTube Channel:** [https://www.youtube.com/@IIvIIvIIGUITAR](https://youtube.com)
* **Support the Project:** [donatepay.ru/don/1547978](DonationPay)

### ⚖️ License
Licensed under **GNU AGPL-3.0**. See [LICENSE](LICENSE) for details.

---

## 🇷🇺 Русский

> **v3.0.0** — Студийный тренажёр, который **СЛУШАЕТ** вашу игру: быстрый нативный десктопный тренажёр (60 FPS) для ежедневного разбора гитарных партий по табулатурам с живым звуком (SF2). Никаких 3D-игр, очков и перегруженных меню DAW — только удобный студийный инструмент для занятий, и теперь он слушает.

### ✨ Основные возможности
* **Поддержка 6 форматов табулатур:** открывает `.gp3`, `.gp4`, `.gp5`, `.gpx` (BCFZ/BCFS), `.gp` и `.gtp` с корректным разворотом реприз и вольт.
* **Живой звук через SoundFont (SF2):** вывод звука через WASAPI (48 кГц) на базе `TinySoundFont` с поддержкой ударных партий.
* **Плавная дорожка табов (60 FPS) и гриф на GPU:** гриф рисуется через `QOpenGLWidget` (автоматический fallback на `QPainter`, если OpenGL недоступен), 3 такта на экран с капсулами нот, свечение курсора, затухание отзвучавших нот (170 мс), цветовая кодировка струн и закладки секций на мини-карте.
* **Замедление без искажения высоты тона (WSOLA):** отрабатывайте сложные пассажи в медленном темпе без «плывущего» строя, плюс быстрый ресемплинг для предпросмотра. Опционально `scipy.signal.resample_poly` (по умолчанию в `resample_to_rate`, opt-in в `resample_linear` через `GPS_SCIPY_LINEAR=1`) и опциональный движок `pyrubberband` (`GPS_RUBBERBAND=1`, нужен бинарник `rubberband` в PATH) — оба с тихим fallback.
* **Потоковое замедление всей песни (Stage 2):** полный трек замедляется чанками по 8 секунд в кольцевой буфер (память ≈ 50 МБ вместо ~115 МБ для 5-минутной песни), петли остаются на кэше WSOLA (≤ 30 с).
* **Синхронизация с MP3/WAV (минусовка):** привязка оригинальной записи к табулатуре, фоновое декодирование (48 кГц, стерео, до 15 минут), баланс «Синтезатор ↔ Оригинал» и **авто-подгон** вступления в диапазоне **±15 с** (двухступенчатая FFT-корреляция пиков атак). Основной режим синхронизации — **одна дорожка пиков 44 px** с зеркальной волной (Tab вверх, MP3 вниз) и яркими ВЧ-опорными пиками поверх приглушённого фона: тащите ряд MP3 или крутите колесо (±10 мс, Shift ±50 мс) — сдвиг применяется **живьём** (запись не растягивается и не пересчитывается), **badge «±N мс»** у транспорта меняет цвет (нейтральный → зелёный < 30 → янтарный 30–80 → красноватый > 80), а значение пишется в `tab_mp3.json` на отпускании мыши или по «Сохранить»; «Сброс» сразу возвращает 0. Редактор опорных точек (две дорожки по 28 px, зум 1x/2x/4x, сетка тактов `Т.1 / Т.5…`, подсказка `Такт N (мм:сс.д) ↔ MP3 мм:сс.д`, мгновенная проверка стыка на слух) — в «Дополнительно → Редактор точек».
* **Mute-зоны слайдера «Синт ↔ Ориг»:** крайние **8 %** слайдера баланса глушат противоположный источник — у левого края звучит только синтезатор (MP3 заглушен), у правого — только MP3 (синтезатор заглушен). Активная подпись подсвечивается, слайдер меняет оформление; аудио-колбэк читает только `bool` (без аллокаций).
* **Режим новичка:** скрывает всё лишнее (дополнительные карточки, продвинутые подменю, инструменты синхронизации, пилюлю зума) и оставляет только «Открыть», «Играть», «Петля», «Замедлить», «MP3» и «Громкость»; состояние хранится в `settings.json`.
* **Единая дизайн-система 2.5D:** тёплая тёмная палитра (`#12100e` / `#1a1613`), скруглённые карточки (радиусы 5–10 px), мягкие рамки и тени, блики на курсоре и грифе, иконки Lucide SVG (24×24, stroke 2) — цельный студийный вид без геймификации.
* **Замедление и транспонирование петли:** петля A–B замедляется и транспонируется и для синтезатора, и для MP3 (WSOLA), смена строя **−6..+6 полутонов** только для звука (табы и `Song` не меняются), LRU-кэш растянутых петель (петли ≤ 30 с).
* **Поддержка каподастра:** лад каподастра читается из GPIF и legacy-файлов, ноты звучат транспонированно, на грифе — планка каподастра и подпись `Капо N`.
* **Умная петля A–B и разгон (Count-in / Pre-roll):** зацикливание любого участка с отсчётом метронома или музыкальным подводом по предыдущему такту (только на первом круге или на каждом повторе).
* **AudioIn (E1):** захват гитарного входа с USB-интерфейса или микрофона через `sounddevice` (авторесемплинг к 48 кГц), VU-метр в реальном времени, Noise Gate (дБ) и **Quick Ping Check** — 5–8 с ровных нот под встроенные клики, `input_offset_ms` = медиана отклонений (хранится отдельно от сдвига курсора и сдвига MP3).
* **Feedback Mode (E2):** ваша игра анализируется через `librosa` — высота тона YIN (16 кГц, оптимизировано), онсеты, хрома-аккорды и DTW-выравнивание — и сравнивается с табулатурой: шкала **«Раньше / Точно / Позже»**, оверлей ошибок на табах (`early` / `late` / `wrong_note` / `missed` / `ok`) и кольцо статуса на грифе. Это диагностика — без очков, звёзд и уровней.
* **Wait Mode (E2):** пошаговый режим — музыка останавливается на следующей ноте и ждёт, пока вы сыграете её правильно (быстрый встроенный детектор высоты без librosa, таймаут 3 / 5 / 10 с), затем продолжает; следующая нота подсвечена на табах и грифе.
* **Режим фокуса (`F11` / `Esc`):** скрывает нижние панели управления, оставляя на экране только табулатуру и гриф.
* **Безопасные правки табов и двуязычный интерфейс:** редактирование аппликатур без перезаписи исходного файла (`storage/tab_edits_v2.json` с `schema_version = 2`, миграцией v0/v1, атомарной записью и `.bak` при битом JSON) и мгновенное переключение **RU / EN**.
* **Чистая архитектура:** `main_window.py` разбит на контроллеры (`ui/controllers/`: меню, фокус, отсчёт, синхронизация), плюс `core/audio_backend.py` (шов под отдельный аудио-процесс) и `core/transcription/` (интерфейс модуля E4).

### 🗺️ План развития (Roadmap)
* **Готово — Ядро и звуковой движок (Этап A):** парсер 6 форматов GP, синтезатор SF2, замедление WSOLA, потокобезопасный транспорт и автотесты (`unittest`).
* **Готово — Студийный интерфейс, полировка 60 FPS и умный разгон петли (Этап B):** тёплая тёмная палитра, SVG-иконки, 3 такта на экран с капсулами нот, свечение курсора, послесвечение нот на грифе, закладки секций, отсчёт Count-in / Pre-roll, Режим фокуса (`F11`/`Esc`) и адаптивная мини-карта.
* **Готово — Синхронизация с MP3/WAV и транспонирование (Этап C):** привязка минусовки с фоновым декодированием и балансом громкости, редактор опорных точек с зумом 1x/2x/4x, авто-подгон ±15 с по пикам атак, наглядные дорожки пиков с сеткой тактов, замедление/транспонирование MP3 на петле, каподастр и компактные карточки микшера.
* **Готово в v3.0.0 — Тренажёр, который слушает, и свободный стек (Этапы E1–E2 + платформа):** AudioIn (VU + Noise Gate + Quick Ping Check), Feedback Mode (librosa YIN/онсеты/хрома/DTW, шкала «Раньше / Точно / Позже», оверлей ошибок на табах и кольцо на грифе), Wait Mode с таймаутом, поддержка `numba`/`scipy`/`pyrubberband` с fallback, гриф на GPU, контроллеры, Stage 2 streaming, `schema_version = 2` у правок табов, профили сборки **pro** (~141 МБ) / **light** (~58 МБ), mute-зоны слайдера баланса, «режим новичка» и визуальный сдвиг MP3 с живым badge «±N мс».
* **Далее — Отдельный банк ударных и сканер папки SF2 (Этапы D1–D2):** второй слот для ударного SF2-банка и автоматический поиск банков в папке.
* **В планах — Аккорды, тональность и карточка аппликатуры (Этап D3):** распознавание аккордов на лету, определение тональности (с учётом транспонирования) и компактный виджет аппликатуры.
* **В планах — Генератор упражнений и транскрипция (Этапы E3–E4):** генератор упражнений с интервальными повторениями (`.gsp`, Speed Ladder, чанкинг, трудные места по реальным ошибкам E2) и опциональный модуль транскрипции риффов (никогда не входит в базовый `.exe`). Ядро E3 (планировщик SM-2, планировщик занятий, анализ трудных мест) уже лежит в `core/`.

### 🚀 Быстрый запуск
1. **Готовая сборка для Windows (без установки Python):** скачайте архив из раздела [Releases](../../releases), распакуйте и запустите нужный профиль:
   * **`GuitarPracticeStudio.exe` — профиль pro (~141 МБ, рекомендуется):** внутри `numba` (JIT-ресемплинг) и `librosa` — Feedback Mode работает сразу.
   * **`GuitarPracticeStudio-light.exe` — профиль light (~58 МБ):** без `numba`/`librosa`; всё остальное работает, но Feedback Mode недоступен (программа честно сообщит об этом, а не упадёт).
2. **Запуск из исходного кода (Python 3.11 / 3.12):**
   ```bash
   git clone https://github.com/IIvIIvI1/GuitarPracticeStudio-v3.0.0.git
   cd GuitarPracticeStudio
   pip install -r requirements.txt
   python main.py
   ```
   *(Положите звуковой банк `.sf2` в `storage/user_bank.sf2` или выберите его в настройках программы. Для Feedback Mode из исходников доустановите `pip install -r requirements-pro.txt` — это добавит `librosa`.)*

### ☕ Поддержать проект
* **YouTube-канал:** [https://www.youtube.com/@IIvIIvIIGUITAR](https://youtube.com)
* **Поддержать разработку:** [donatepay.ru/don/1547978](DonationPay)

### ⚖️ Лицензия
Проект распространяется под лицензией **GNU AGPL-3.0**. Подробности в файле [LICENSE](LICENSE).

---

*Screenshots — planned (after D2).* · *Скриншоты — в планах (после D2).*
