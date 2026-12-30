"""D3 (v3.0.0): тесты core/chord_analyzer.py + ui/widgets/chord_diagram_widget.py.

Покрытие:
• контракт (только numpy, 15 качеств аккордов, константы, нормировка шаблонов);
• identify_chord: maj/min/7/maj7/m7/m7b5/dim/dim7/aug/sus2/sus4/add9/9/11/13,
  одна нота, пустой вход, сдвиг pitch_semitones, тоника в басу;
• detect_key: C major / A minor / G major / транспонирование / хроматика → None;
• analyze_song: таймлайн смен аккордов, склейка одинаковых, chord_at, ударные,
  каподастр, Song не мутируется;
• аппликатура: shape_from_change по табулатуре, generate_shape (открытые формы),
  тоника, каподастр, короткий строй;
• виджет: размер, данные, локализация, 0 конструкторов Qt в paintEvent, рендер;
• проводка MainWindow: _rebuild_chord_timeline / _update_chord_view / ключи i18n.
"""

from __future__ import annotations

import inspect
import os
import statistics
import time
import unittest

from core.chord_analyzer import (
    CHORD_GROUP_WINDOW_MS,
    CHORD_QUALITIES,
    KEY_MIN_NOTES,
    MAX_SHAPE_FRET,
    NOTE_NAMES,
    QUALITY_ORDER,
    TUNING_STANDARD,
    ChordChange,
    ChordInfo,
    ChordShape,
    KeyInfo,
    _templates,
    analyze_song,
    analyze_song_chords,
    chord_at,
    chord_label,
    detect_key,
    detect_song_key,
    generate_shape,
    identify_chord,
    key_full,
    key_label,
    normalize_tuning,
    shape_from_change,
)
from core.models import Beat, Measure, Note, Song, Track

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from ui.main_window import MainWindow  # noqa: E402  (проводка D3 в окне)

SR = 48000
BAR = SR * 2  # один такт = 2 секунды (120 BPM, 4/4)

# Аппликатуры в стандартном строе (струна, лад) — 1-я струна самая высокая.
C_SHAPE = [(5, 3), (4, 2), (3, 0), (2, 1), (1, 0)]
AM_SHAPE = [(5, 0), (4, 2), (3, 2), (2, 1), (1, 0)]
F_SHAPE = [(6, 1), (5, 3), (4, 3), (3, 2), (2, 1), (1, 1)]
G_SHAPE = [(6, 3), (5, 2), (4, 0), (3, 0), (2, 0), (1, 3)]


def _make_song(bars, role="guitar", capo=0, tuning=TUNING_STANDARD):
    """Song из тактов: bars = список списков (струна, лад) — один аккорд на такт."""
    measures = []
    for i, notes in enumerate(bars):
        start = i * BAR
        beat = Beat(
            start_sample=start,
            duration_sample=BAR,
            notes=[
                Note(string=st, fret=fr, start_sample=start, duration_sample=BAR)
                for st, fr in notes
            ],
            is_rest=not notes,
        )
        measures.append(
            Measure(
                index=i,
                time_sig=(4, 4),
                start_sample=start,
                duration_sample=BAR,
                tempo_bpm=120.0,
                beats=[beat],
            )
        )
    track = Track(
        index=0,
        name="Gtr",
        instrument_role=role,
        program=27,
        channel_hint=0,
        measures=measures,
        tuning=tuple(tuning),
        capo=capo,
    )
    return Song(title="chords", sample_rate=SR, tracks=[track], is_expanded=True)


class ChordAnalyzerContractTests(unittest.TestCase):
    def test_numpy_only_no_heavy_deps(self):
        import core.chord_analyzer as mod

        src = inspect.getsource(mod)
        self.assertIn("import numpy", src)
        self.assertNotIn("import librosa", src)
        self.assertNotIn("import scipy", src)

    def test_required_qualities_present(self):
        for q in (
            "maj",
            "min",
            "7",
            "maj7",
            "m7",
            "m7b5",
            "dim",
            "dim7",
            "aug",
            "sus2",
            "sus4",
            "add9",
            "9",
            "11",
            "13",
        ):
            self.assertIn(q, CHORD_QUALITIES, f"нет шаблона {q}")
            self.assertTrue(CHORD_QUALITIES[q], f"пустой шаблон {q}")
            self.assertEqual(CHORD_QUALITIES[q][0], 0, "шаблон начинается с тоники")
        self.assertEqual(len(QUALITY_ORDER), len(CHORD_QUALITIES))

    def test_constants(self):
        self.assertAlmostEqual(CHORD_GROUP_WINDOW_MS, 30.0)
        self.assertEqual(KEY_MIN_NOTES, 3)
        self.assertEqual(MAX_SHAPE_FRET, 12)
        self.assertEqual(tuple(TUNING_STANDARD), (64, 59, 55, 50, 45, 40))
        self.assertEqual(len(NOTE_NAMES), 12)
        self.assertEqual(NOTE_NAMES[0], "C")

    def test_templates_normalized(self):
        matrix, labels = _templates()
        self.assertEqual(matrix.shape, (12 * len(QUALITY_ORDER), 12))
        self.assertEqual(len(labels), 12 * len(QUALITY_ORDER))
        for row in matrix:
            self.assertAlmostEqual(float((row * row).sum()), 1.0, places=6)

    def test_chord_label_formats(self):
        self.assertEqual(chord_label(0, "maj"), "C")
        self.assertEqual(chord_label(9, "min"), "Am")
        self.assertEqual(chord_label(7, "7"), "G7")
        self.assertEqual(chord_label(0, "maj7"), "Cmaj7")
        self.assertEqual(chord_label(11, "m7b5"), "Bm7b5")
        self.assertEqual(chord_label(0, "add9"), "Cadd9")
        self.assertEqual(chord_label(4, "13"), "E13")
        self.assertEqual(chord_label(2, "note"), "D")

    def test_key_labels(self):
        self.assertEqual(key_label(0, "major"), "C")
        self.assertEqual(key_label(9, "minor"), "Am")
        self.assertEqual(key_full(4, "minor"), "E minor")
        self.assertEqual(key_full(6, "major"), "F# major")


class IdentifyChordTests(unittest.TestCase):
    CASES = (
        ("C", "maj", [60, 64, 67]),
        ("Am", "min", [57, 60, 64]),
        ("G7", "7", [55, 59, 62, 65]),
        ("Cmaj7", "maj7", [60, 64, 67, 71]),
        ("Dm7", "m7", [62, 65, 69, 72]),
        ("Bm7b5", "m7b5", [59, 62, 65, 69]),
        ("Bdim", "dim", [59, 62, 65]),
        ("Bdim7", "dim7", [59, 62, 65, 68]),
        ("Caug", "aug", [60, 64, 68]),
        ("Asus2", "sus2", [57, 59, 64]),
        ("Asus4", "sus4", [57, 62, 64]),
        ("Cadd9", "add9", [60, 62, 64, 67]),
        ("G9", "9", [43, 47, 50, 53, 57]),
        ("C11", "11", [48, 52, 55, 58, 62, 65]),
        ("C13", "13", [48, 52, 55, 58, 62, 65, 69]),
    )

    def test_required_qualities(self):
        for name, quality, midis in self.CASES:
            info = identify_chord(midis)
            self.assertIsNotNone(info, f"{name}: аккорд не распознан")
            self.assertEqual(info.name, name, f"ждали {name}, получили {info.name}")
            self.assertEqual(info.quality, quality)
            self.assertGreaterEqual(info.score, 0.99, f"{name}: score {info.score}")
            self.assertIsInstance(info, ChordInfo)

    def test_single_note_quality_note(self):
        info = identify_chord([64])
        self.assertEqual(info.name, "E")
        self.assertEqual(info.quality, "note")
        self.assertEqual(info.root, 4)
        self.assertEqual(info.score, 1.0)

    def test_empty_and_garbage(self):
        self.assertIsNone(identify_chord([]))
        self.assertIsNone(identify_chord(None))
        self.assertIsNone(identify_chord([0, -5]))

    def test_transpose_shifts_chord_name(self):
        self.assertEqual(identify_chord([60, 64, 67], 2).name, "D")
        self.assertEqual(identify_chord([60, 64, 67], 2).quality, "maj")
        self.assertEqual(identify_chord([60, 64, 67], -2).name, "A#")
        self.assertEqual(identify_chord([57, 60, 64], 3).name, "Cm")
        self.assertEqual(identify_chord([60, 64, 67], 12).name, "C")

    def test_bass_root_preference(self):
        # C major с E в басу всё равно C (шаблон важнее баса)
        self.assertEqual(identify_chord([52, 60, 64, 67]).name, "C")
        # Am7 с C в басу — Am7 (шаблон полнее)
        self.assertEqual(identify_chord([48, 57, 60, 64, 67]).name, "Am7")

    def test_doubled_notes_keep_chord(self):
        # Баррэ C: C-E-G-C-E (удвоенные ноты не ломают распознавание)
        self.assertEqual(identify_chord([48, 52, 55, 60, 64]).name, "C")

    def test_score_in_unit_range(self):
        for _name, _q, midis in self.CASES:
            info = identify_chord(midis)
            self.assertGreaterEqual(info.score, 0.0)
            self.assertLessEqual(info.score, 1.0)


class KeyDetectionTests(unittest.TestCase):
    C_MAJOR = [60, 62, 64, 65, 67, 69, 71, 72]
    A_MINOR = [57, 59, 60, 62, 64, 65, 67, 69]
    G_MAJOR = [n + 7 for n in C_MAJOR]

    def test_c_major(self):
        key = detect_key(self.C_MAJOR)
        self.assertIsInstance(key, KeyInfo)
        self.assertEqual((key.tonic, key.mode), (0, "major"))
        self.assertEqual(key.label, "C")
        self.assertEqual(key.full, "C major")
        self.assertGreater(key.confidence, 0.7)

    def test_a_minor(self):
        key = detect_key(self.A_MINOR)
        self.assertEqual((key.tonic, key.mode), (9, "minor"))
        self.assertEqual(key.label, "Am")
        self.assertEqual(key.full, "A minor")

    def test_g_major(self):
        key = detect_key(self.G_MAJOR)
        self.assertEqual((key.tonic, key.mode), (7, "major"))
        self.assertEqual(key.label, "G")

    def test_transpose_shifts_key(self):
        self.assertEqual(detect_key(self.C_MAJOR, 2).label, "D")
        self.assertEqual(detect_key(self.C_MAJOR, -3).label, "A")
        self.assertEqual(detect_key(self.A_MINOR, 2).label, "Bm")
        self.assertEqual(detect_key(self.C_MAJOR, 12).label, "C")

    def test_chromatic_is_undefined(self):
        self.assertIsNone(detect_key(list(range(60, 72))), "хроматика — не тональность")

    def test_too_few_notes(self):
        self.assertIsNone(detect_key([]))
        self.assertIsNone(detect_key([60, 64]))
        self.assertIsNotNone(detect_key([60, 64, 67]))

    def test_confidence_bounds(self):
        key = detect_key(self.C_MAJOR)
        self.assertGreaterEqual(key.confidence, 0.0)
        self.assertLessEqual(key.confidence, 1.0)


class SongTimelineTests(unittest.TestCase):
    def setUp(self):
        self.song = _make_song([C_SHAPE, AM_SHAPE, F_SHAPE, G_SHAPE])

    def test_chords_c_am_f_g(self):
        changes = analyze_song_chords(self.song)
        self.assertEqual([c.name for c in changes], ["C", "Am", "F", "G"])
        self.assertEqual([c.start_sample for c in changes], [0, BAR, 2 * BAR, 3 * BAR])
        self.assertEqual([c.end_sample for c in changes], [BAR, 2 * BAR, 3 * BAR, 4 * BAR])
        self.assertEqual(changes[0].quality, "maj")
        self.assertEqual(changes[1].quality, "min")
        for c in changes:
            self.assertEqual(c.duration_samples, BAR)
            self.assertTrue(c.strings, "форма из табулатуры сохранена")

    def test_song_key_is_c_major(self):
        key = detect_song_key(self.song)
        self.assertIsNotNone(key)
        self.assertEqual((key.tonic, key.mode), (0, "major"))
        self.assertEqual(key.label, "C")

    def test_analyze_song_returns_both(self):
        changes, key = analyze_song(self.song)
        self.assertEqual(len(changes), 4)
        self.assertEqual(key.label, "C")

    def test_pitch_semitones_shift_names_and_key(self):
        changes, key = analyze_song(self.song, 0, 2)
        self.assertEqual([c.name for c in changes], ["D", "Bm", "G", "A"])
        self.assertEqual(changes[0].root, 2)
        self.assertEqual(key.label, "D")
        self.assertEqual(key.mode, "major")
        changes_m, key_m = analyze_song(self.song, 0, -2)
        self.assertEqual([c.name for c in changes_m], ["A#", "Gm", "D#", "F"])
        self.assertEqual(key_m.label, "A#")

    def test_repeated_chord_merged(self):
        song = _make_song([C_SHAPE, C_SHAPE, AM_SHAPE])
        changes = analyze_song_chords(song)
        self.assertEqual([c.name for c in changes], ["C", "Am"])
        self.assertEqual(changes[0].start_sample, 0)
        self.assertEqual(changes[0].end_sample, 2 * BAR, "два такта C — один участок")
        self.assertEqual(changes[1].start_sample, 2 * BAR)
        self.assertEqual(changes[1].end_sample, 3 * BAR)

    def test_chord_at_lookup(self):
        changes = analyze_song_chords(self.song)
        starts = [c.start_sample for c in changes]
        self.assertEqual(chord_at(changes, 0, starts).name, "C")
        self.assertEqual(chord_at(changes, BAR - 1, starts).name, "C")
        self.assertEqual(chord_at(changes, BAR, starts).name, "Am")
        self.assertEqual(chord_at(changes, 2 * BAR + 500, starts).name, "F")
        self.assertEqual(chord_at(changes, 4 * BAR - 1, starts).name, "G")
        self.assertIsNone(chord_at(changes, 4 * BAR, starts), "после конца песни аккорда нет")
        self.assertIsNone(chord_at([], 0), "пустой таймлайн")
        self.assertEqual(chord_at(changes, 3 * BAR + 10).name, "G", "starts считается сам")

    def test_single_notes_are_note_quality(self):
        song = _make_song([[(6, 0)], [(6, 0)], [(5, 2)]])
        changes = analyze_song_chords(song)
        self.assertEqual([c.name for c in changes], ["E", "B"])
        self.assertEqual(changes[0].quality, "note")

    def test_capo_shifts_chord_name(self):
        song = _make_song([C_SHAPE, AM_SHAPE, F_SHAPE, G_SHAPE], capo=2)
        changes = analyze_song_chords(song)
        self.assertEqual([c.name for c in changes], ["D", "Bm", "G", "A"])
        self.assertEqual(detect_song_key(song).label, "D")

    def test_drums_track_skipped(self):
        song = _make_song([C_SHAPE, AM_SHAPE], role="drums")
        self.assertEqual(analyze_song_chords(song), [])
        self.assertIsNone(detect_song_key(song))
        self.assertEqual(analyze_song(song), ([], None))

    def test_empty_song(self):
        self.assertEqual(analyze_song_chords(Song(is_expanded=True)), [])
        self.assertIsNone(detect_song_key(Song(is_expanded=True)))
        self.assertEqual(analyze_song_chords(None), [])
        self.assertIsNone(detect_song_key(None))

    def test_song_not_mutated(self):
        before = [
            (n.string, n.fret, n.start_sample, n.duration_sample)
            for b in self.song.tracks[0].measures[0].beats
            for n in b.notes
        ]
        analyze_song(self.song, 0, 3)
        after = [
            (n.string, n.fret, n.start_sample, n.duration_sample)
            for b in self.song.tracks[0].measures[0].beats
            for n in b.notes
        ]
        self.assertEqual(before, after)
        self.assertEqual(self.song.tracks[0].capo, 0)

    def test_timeline_fast_for_many_bars(self):
        song = _make_song(([C_SHAPE, AM_SHAPE, F_SHAPE, G_SHAPE]) * 30)
        t0 = time.perf_counter()
        changes = analyze_song_chords(song)
        ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(len(changes), 120)
        self.assertLess(ms, 500.0, f"120 смен аккордов за {ms:.1f} мс (бюджет < 500)")


class ChordShapeTests(unittest.TestCase):
    def _c_change(self, root=0, name="C", quality="maj"):
        return ChordChange(
            start_sample=0,
            end_sample=BAR,
            name=name,
            root=root,
            quality=quality,
            strings=tuple(C_SHAPE),
        )

    def test_shape_from_tab_change(self):
        shape = shape_from_change(self._c_change(), tuning=TUNING_STANDARD)
        self.assertIsInstance(shape, ChordShape)
        # струна 1..6 → (0, 1, 0, 2, 3, -1)
        self.assertEqual(shape.frets, (0, 1, 0, 2, 3, -1))
        self.assertEqual(shape.base_fret, 1)
        self.assertTrue(shape.has_shape)
        self.assertEqual(shape.tonic_strings, (2, 5), "тоника C — 2-я и 5-я струны")

    def test_generate_standard_open_shapes(self):
        self.assertEqual(generate_shape(0, "maj").frets, (0, 1, 0, 2, 3, 0), "C")
        self.assertEqual(generate_shape(9, "min").frets, (0, 1, 2, 2, 0, 0), "Am")
        self.assertEqual(generate_shape(7, "maj").frets, (3, 0, 0, 0, 2, 3), "G")
        self.assertEqual(generate_shape(4, "min").frets, (0, 0, 0, 2, 2, 0), "Em")
        self.assertEqual(generate_shape(2, "maj").frets, (2, 3, 2, 0, 0, 2), "D")

    def test_generated_shapes_cover_chord_tones(self):
        for root, quality in ((0, "maj"), (9, "min"), (5, "maj"), (6, "min"), (11, "m7b5")):
            shape = generate_shape(root, quality)
            self.assertTrue(shape.has_shape, f"{root}/{quality}: нет формы")
            tones = {(root + iv) % 12 for iv in CHORD_QUALITIES[quality]}
            got = set()
            for i, fret in enumerate(shape.frets):
                if fret >= 0:
                    got.add((TUNING_STANDARD[i] + fret) % 12)
            self.assertEqual(got, tones, f"{root}/{quality}: не все тоны аккорда")
            self.assertTrue(shape.tonic_strings, "тоника отмечена хотя бы на одной струне")

    def test_high_position_uses_base_fret(self):
        shape = generate_shape(6, "min", max_fret=14)
        positive = [f for f in shape.frets if f > 0]
        self.assertTrue(positive)
        self.assertGreaterEqual(shape.base_fret, 1)
        self.assertLessEqual(max(positive) - shape.base_fret, 4)

    def test_shape_without_strings_is_generated(self):
        change = ChordChange(name="Am", root=9, quality="min")
        shape = shape_from_change(change, tuning=TUNING_STANDARD)
        self.assertEqual(shape.frets, (0, 1, 2, 2, 0, 0))
        self.assertTrue(shape.has_shape)

    def test_shape_for_note_or_none(self):
        self.assertFalse(shape_from_change(None).has_shape)
        note = ChordChange(name="E", root=4, quality="note")
        self.assertFalse(shape_from_change(note).has_shape, "одна нота — формы нет")
        single = ChordChange(name="E", root=4, quality="note", strings=((6, 0),))
        shape = shape_from_change(single, tuning=TUNING_STANDARD)
        self.assertEqual(shape.frets, (-1, -1, -1, -1, -1, 0))
        self.assertEqual(shape.tonic_strings, (6,), "открытая 6-я струна E — тоника")

    def test_transpose_keeps_frets_and_moves_tonic(self):
        # Как в MainWindow: analyze_song(pitch=2) уже дал root=2 (D), форма та же
        change = self._c_change(root=2, name="D", quality="maj")
        shape = shape_from_change(change, tuning=TUNING_STANDARD, pitch_semitones=2)
        self.assertEqual(shape.frets, (0, 1, 0, 2, 3, -1), "лады табулатуры не меняются")
        self.assertEqual(shape.tonic_strings, (2, 5), "тоника D на 2-й и 5-й струнах")

    def test_capo_matches_analyzer_root(self):
        # analyze_song(capo=2) вернул root=2 (D), форма — та же табулатура
        change = self._c_change(root=2, name="D", quality="maj")
        shape = shape_from_change(change, tuning=TUNING_STANDARD, capo=2)
        self.assertEqual(shape.frets, (0, 1, 0, 2, 3, -1))
        self.assertEqual(shape.tonic_strings, (2, 5))

    def test_normalize_tuning_fallback(self):
        self.assertEqual(normalize_tuning(()), tuple(TUNING_STANDARD))
        self.assertEqual(normalize_tuning((64, 59)), tuple(TUNING_STANDARD))
        self.assertEqual(normalize_tuning((43, 38, 33, 28)), (43, 38, 33, 28), "бас 4 струны")
        self.assertEqual(len(normalize_tuning(tuple(range(30, 40)))), 7, "не больше 7 струн")


class ChordWidgetTests(unittest.TestCase):
    I18N_KEYS = ("chord_none", "chord_key", "chord_tip")
    BANNED = (
        "QPen(",
        "QBrush(",
        "QColor(",
        "QFont(",
        "QRect(",
        "QRectF(",
        "QPoint(",
        "QLinearGradient(",
    )

    def _app(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        return QApplication.instance() or QApplication([])

    def _widget(self):
        self._app()
        from ui.widgets.chord_diagram_widget import ChordDiagramWidget

        return ChordDiagramWidget()

    def _c_change(self):
        return ChordChange(name="C", root=0, quality="maj", strings=tuple(C_SHAPE))

    def test_fixed_size(self):
        w = self._widget()
        self.assertEqual((w.width(), w.height()), (176, 130))
        w.deleteLater()

    def test_default_is_empty(self):
        w = self._widget()
        self.assertEqual(w.chord_name(), "")
        self.assertEqual(w.key_name(), "")
        self.assertFalse(w.has_shape())
        self.assertEqual(w.frets(), ())
        w.deleteLater()

    def test_set_chord_and_key(self):
        w = self._widget()
        shape = shape_from_change(self._c_change(), tuning=TUNING_STANDARD)
        w.set_chord("C", shape)
        self.assertEqual(w.chord_name(), "C")
        self.assertEqual(w.frets(), (0, 1, 0, 2, 3, -1))
        self.assertEqual(w.tonic_strings(), (2, 5))
        self.assertEqual(w.base_fret(), 1)
        self.assertTrue(w.has_shape())
        w.set_key("Am")
        self.assertEqual(w.key_name(), "Am")
        self.assertIn("Am", w.toolTip())
        w.clear()
        self.assertEqual(w.chord_name(), "")
        self.assertFalse(w.has_shape())
        w.deleteLater()

    def test_open_and_muted_marks(self):
        w = self._widget()
        w.set_chord("C", shape_from_change(self._c_change(), tuning=TUNING_STANDARD))
        texts = [m[1] for m in w._marks]
        self.assertIn(w.MARK_MUTED, texts, "6-я струна не звучит — крестик")
        self.assertIn(w.MARK_OPEN, texts, "открытые струны — кружок")
        self.assertEqual(len(w._dots), 3, "прижатые струны: лады 1, 2, 3")
        self.assertEqual(len(w._rings), 2, "тоника C на 2-й и 5-й струнах")
        w.deleteLater()

    def test_high_position_shows_base_fret(self):
        w = self._widget()
        w.set_chord("X", ChordShape(frets=(5, 6, 7, -1, -1, -1), base_fret=5, tonic_strings=(1,)))
        self.assertEqual(w.base_fret(), 5)
        self.assertEqual(w._base_text, "5fr")
        self.assertEqual(len(w._dots), 3)
        self.assertEqual(len(w._marks), 3, "три незвучащие струны")
        w.deleteLater()

    def test_language_tooltip(self):
        w = self._widget()
        w.set_language("ru")
        tip_ru = w.toolTip()
        self.assertIn("Тональность", tip_ru)
        self.assertNotIn("chord_", tip_ru)
        w.set_language("en")
        tip_en = w.toolTip()
        self.assertIn("Key", tip_en)
        self.assertNotIn("chord_", tip_en)
        self.assertNotEqual(tip_ru, tip_en)
        w.deleteLater()

    def test_i18n_keys_ru_en(self):
        from ui.i18n import STRINGS

        for key in self.I18N_KEYS:
            for lang in ("ru", "en"):
                value = STRINGS.get(lang, {}).get(key, "")
                self.assertTrue(value, f"нет ключа {key} в {lang}")
                self.assertNotEqual(value, key)
        self.assertNotEqual(STRINGS["ru"]["chord_none"], STRINGS["en"]["chord_none"])

    def test_paint_event_has_no_qt_constructors(self):
        self._app()
        from ui.widgets.chord_diagram_widget import ChordDiagramWidget

        src = inspect.getsource(ChordDiagramWidget.paintEvent)
        for banned in self.BANNED:
            self.assertNotIn(banned, src, f"paintEvent не должен создавать {banned}")

    def test_strings_horizontal_frets_vertical(self):
        w = self._widget()
        w.set_chord("C", shape_from_change(self._c_change(), tuning=TUNING_STANDARD))
        self.assertEqual(len(w._line_items), 6, "шесть струн")
        for x1, y1, x2, y2 in w._line_items:
            self.assertEqual(y1, y2, "струна — горизонтальная линия")
            self.assertLess(x1, x2)
        self.assertEqual(len(w._fret_lines), w.MAX_FRETS_SHOWN + 1, "5 ладов + порожек")
        for x1, y1, x2, y2 in w._fret_lines:
            self.assertEqual(x1, x2, "лад — вертикальная линия")
            self.assertLess(y1, y2)
        # 1-я (высокая) струна сверху, 6-я снизу — как на основном грифе
        self.assertLess(w._line_items[0][1], w._line_items[-1][1])
        # метки ○/× — слева от порожка, точки — внутри грифа
        for rect, _text, _tonic in w._marks:
            self.assertLess(rect.right(), w._box_x0)
        for rect, _tonic in w._dots:
            self.assertGreater(rect.left(), w._box_x0)
            self.assertLess(rect.right(), w._box_x1)
        w.deleteLater()

    def test_strings_brighter_and_thicker_than_frets(self):
        w = self._widget()
        self.assertGreater(
            w._pen_string.color().lightness(),
            w._pen_fret.color().lightness(),
            "струны должны быть светлее ладов",
        )
        self.assertGreater(w._pen_string.widthF(), w._pen_fret.widthF(), "струны толще ладов")
        self.assertGreaterEqual(w._pen_string.widthF(), 1.5)
        w.deleteLater()

    def test_render_smoke_and_budget(self):
        self._app()
        from PySide6.QtGui import QPixmap

        w = self._widget()
        w.set_chord("Am", generate_shape(9, "min"))
        w.set_key("C")
        pix = QPixmap(w.size())
        w.render(pix)  # прогрев и проверка отсутствия исключений
        samples = []
        for _ in range(20):
            t0 = time.perf_counter()
            w.render(pix)
            samples.append((time.perf_counter() - t0) * 1000.0)
        median_ms = statistics.median(samples)
        self.assertLess(median_ms, 4.0, f"медиана кадра {median_ms:.3f} мс (бюджет < 4 мс)")
        w.deleteLater()


class _FakeTransport:
    """Минимальный транспорт: только курсор (D3 не читает ничего другого)."""

    def __init__(self, pos: int = 0) -> None:
        self.visual_sample_pos = int(pos)


class _FakeHandle:
    def __init__(self, song) -> None:
        self._song = song

    def get_song(self):
        return self._song


class _ChordHost:
    """Носитель методов MainWindow D3 без звука, SF2 и окна."""

    _rebuild_chord_timeline = MainWindow._rebuild_chord_timeline
    _chord_sample_pos = MainWindow._chord_sample_pos
    _update_chord_view = MainWindow._update_chord_view

    def __init__(self, song, widget=None) -> None:
        self.song_handle = _FakeHandle(song) if song is not None else None
        self.chord_diagram = widget
        self.active_track_idx = 0
        self.pitch_semitones = 0
        self.transport = _FakeTransport(0)
        self.sample_starts = [0]
        self.current_seg_idx = 0


class MainWindowChordWiringTests(unittest.TestCase):
    def _app(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        return QApplication.instance() or QApplication([])

    def _widget(self):
        self._app()
        from ui.widgets.chord_diagram_widget import ChordDiagramWidget

        return ChordDiagramWidget()

    def test_timeline_and_widget_follow_position(self):
        w = self._widget()
        host = _ChordHost(_make_song([C_SHAPE, AM_SHAPE, F_SHAPE, G_SHAPE]), w)
        host._rebuild_chord_timeline()
        self.assertEqual([c.name for c in host._chord_changes], ["C", "Am", "F", "G"])
        self.assertEqual(w.chord_name(), "C")
        self.assertEqual(w.key_name(), "C")
        host.transport.visual_sample_pos = BAR + 100
        host._update_chord_view()
        self.assertEqual(w.chord_name(), "Am")
        host._update_chord_view(2 * BAR + 10)
        self.assertEqual(w.chord_name(), "F")
        self.assertEqual(w.frets(), (1, 1, 2, 3, 3, 1), "форма F из табулатуры (струны 1..6)")
        w.deleteLater()

    def test_transpose_rebuilds_names_and_key(self):
        w = self._widget()
        host = _ChordHost(_make_song([C_SHAPE, AM_SHAPE, F_SHAPE, G_SHAPE]), w)
        host._rebuild_chord_timeline()
        self.assertEqual(w.chord_name(), "C")
        host.pitch_semitones = 2
        host._rebuild_chord_timeline()
        self.assertEqual([c.name for c in host._chord_changes], ["D", "Bm", "G", "A"])
        self.assertEqual(w.chord_name(), "D")
        self.assertEqual(w.key_name(), "D")
        w.deleteLater()

    def test_no_song_clears_card(self):
        w = self._widget()
        w.set_key("C")
        w.set_chord("C", shape_from_change(ChordChange(name="C", root=0, quality="maj", strings=tuple(C_SHAPE))))
        host = _ChordHost(None, w)
        host._rebuild_chord_timeline()
        self.assertEqual(w.chord_name(), "")
        self.assertEqual(w.key_name(), "")
        self.assertEqual(host._chord_changes, [])
        w.deleteLater()

    def test_sample_pos_prefers_transport_then_segment(self):
        host = _ChordHost(_make_song([C_SHAPE, AM_SHAPE, F_SHAPE, G_SHAPE]), None)
        host.sample_starts = [0, 2 * BAR, 3 * BAR]
        host.current_seg_idx = 1
        self.assertEqual(host._chord_sample_pos(), 2 * BAR, "без игры — начало сегмента")
        host.transport.visual_sample_pos = 12345
        self.assertEqual(host._chord_sample_pos(), 12345, "во время игры — курсор")
        host.transport.visual_sample_pos = 0
        host.current_seg_idx = 99
        self.assertEqual(host._chord_sample_pos(), 3 * BAR, "индекс сегмента ограничен")

    def test_main_window_wiring(self):
        self.assertIn(
            "self.chord_diagram = ChordDiagramWidget()",
            inspect.getsource(MainWindow._build_ui),
            "карточка аккорда должна создаваться в _build_ui",
        )
        self.assertIn(
            "_rebuild_chord_timeline",
            inspect.getsource(MainWindow._refresh_track_view),
            "пересчёт аккордов при смене дорожки/песни",
        )
        self.assertIn(
            "_rebuild_chord_timeline",
            inspect.getsource(MainWindow._on_pitch_changed),
            "пересчёт аккордов при транспонировании",
        )
        self.assertIn(
            "_update_chord_view(pos)",
            inspect.getsource(MainWindow._on_ui_tick),
            "обновление аккорда на 60 Гц-тике",
        )
        self.assertIn(
            "_update_chord_view",
            inspect.getsource(MainWindow._render_at_segment),
            "обновление аккорда при переходе",
        )
        self.assertIn(
            "chord_diagram.set_language(self.lang)",
            inspect.getsource(MainWindow._apply_language),
            "смена языка карточки",
        )


if __name__ == "__main__":
    unittest.main()
