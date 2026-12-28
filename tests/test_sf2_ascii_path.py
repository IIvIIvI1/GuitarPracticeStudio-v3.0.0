import os
import shutil
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from core import synth_engine
from core.synth_engine import _is_ascii_path, resolve_sf2_load_path


class Sf2AsciiPathTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gps_sf2_")
        self.cyr_dir = os.path.join(self.tmp, "Тест Кириллица")
        os.makedirs(self.cyr_dir, exist_ok=True)
        self.cyr_sf2 = os.path.join(self.cyr_dir, "user_bank.sf2")
        with open(self.cyr_sf2, "wb") as f:
            f.write(b"RIFF" + b"\x00" * 4 + b"sfbk" + b"\x01" * 4096)
        self._cache_backup = dict(synth_engine._SF2_LOAD_PATH_CACHE)

    def tearDown(self):
        synth_engine._SF2_LOAD_PATH_CACHE.clear()
        synth_engine._SF2_LOAD_PATH_CACHE.update(self._cache_backup)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_ascii_path_untouched(self):
        self.assertEqual(resolve_sf2_load_path(r"C:\Music\bank.sf2"), r"C:\Music\bank.sf2")

    def test_empty_values_untouched(self):
        self.assertIsNone(resolve_sf2_load_path(None))
        self.assertEqual(resolve_sf2_load_path(""), "")

    def test_is_ascii_path(self):
        self.assertTrue(_is_ascii_path(r"E:\GuitarPracticeStudio v2.0\storage\user_bank.sf2"))
        self.assertFalse(_is_ascii_path(self.cyr_sf2))

    def test_cyrillic_path_gives_ascii_and_existing_file(self):
        resolved = resolve_sf2_load_path(self.cyr_sf2)
        self.assertIsNotNone(resolved)
        self.assertTrue(_is_ascii_path(resolved))
        self.assertTrue(os.path.isfile(resolved))
        self.assertEqual(os.path.getsize(resolved), os.path.getsize(self.cyr_sf2))

    def test_cyrillic_missing_file_returns_original(self):
        missing = os.path.join(self.cyr_dir, "нет_такого.sf2")
        self.assertEqual(resolve_sf2_load_path(missing), missing)

    def test_short_path_disabled_falls_back_to_ascii_copy(self):
        orig_short = synth_engine._short_path
        synth_engine._short_path = lambda p: p  # имитируем отключённые 8.3-имена
        try:
            resolved = resolve_sf2_load_path(self.cyr_sf2)
        finally:
            synth_engine._short_path = orig_short
        self.assertTrue(_is_ascii_path(resolved))
        self.assertTrue(os.path.isfile(resolved))
        self.assertNotEqual(os.path.abspath(resolved), os.path.abspath(self.cyr_sf2))
        with open(resolved, "rb") as f:
            self.assertEqual(f.read(12), b"RIFF\x00\x00\x00\x00sfbk")

    def test_resolved_path_is_cached(self):
        first = resolve_sf2_load_path(self.cyr_sf2)
        second = resolve_sf2_load_path(self.cyr_sf2)
        self.assertEqual(first, second)

    def test_tinysoundfont_loads_from_cyrillic_folder_after_resolve(self):
        small_bank = os.path.join(ROOT, "dist", "storage", "user_bank.sf2")
        if not os.path.isfile(small_bank):
            self.skipTest("нет dist/storage/user_bank.sf2")
        import tinysoundfont

        target = os.path.join(self.cyr_dir, "small_bank.sf2")
        shutil.copy2(small_bank, target)
        with self.assertRaises(RuntimeError):
            tinysoundfont.Synth(samplerate=48000).sfload(target)  # кириллица — путь не читается
        resolved = resolve_sf2_load_path(target)
        self.assertTrue(_is_ascii_path(resolved))
        self.assertEqual(tinysoundfont.Synth(samplerate=48000).sfload(resolved), 0)


if __name__ == "__main__":
    unittest.main()
