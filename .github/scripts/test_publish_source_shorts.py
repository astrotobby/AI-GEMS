import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().with_name("publish_source_shorts.py")
spec = importlib.util.spec_from_file_location("publish_source_shorts", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class SourceShortsTests(unittest.TestCase):
    def test_repository_root_resolves_from_nested_script(self):
        self.assertEqual(module.ROOT, SCRIPT.parents[2])

    def test_parse_youtube_iso8601_duration(self):
        self.assertEqual(module.parse_duration("PT1H2M3S"), 3723)
        self.assertEqual(module.parse_duration("PT12M"), 720)
        self.assertEqual(module.parse_duration("PT45S"), 45)
        self.assertEqual(module.parse_duration("P1D"), 0)

    def test_marker_is_stable_and_slot_specific(self):
        a = module.marker("astrotobby", "2026-12-24", "first", "video123")
        self.assertEqual(a, module.marker("astrotobby", "2026-12-24", "first", "video123"))
        self.assertNotEqual(a, module.marker("astrotobby", "2026-12-24", "second", "video123"))
        self.assertNotEqual(a, module.marker("digital_nomad", "2026-12-24", "first", "video123"))

    def test_clip_selection_avoids_used_source_ranges(self):
        words = []
        for i in range(1200):
            start = i * 0.5
            words.append({"start": start, "end": start + 0.3, "text": "because"})
        first = module.select_clip(words, 600)
        second = module.select_clip(words, 600, [(first[1], first[2])])
        self.assertTrue(second[2] <= first[1] or second[1] >= first[2])
        self.assertGreaterEqual(second[2] - second[1], module.CLIP_MIN_SECONDS)
        self.assertLessEqual(second[2] - second[1], module.CLIP_MAX_SECONDS)

    def test_source_clips_are_distinct(self):
        words = []
        for i in range(1200):
            start = i * 0.5
            words.append({"start": start, "end": start + 0.3, "text": "why"})
        a = module.select_clip(words, 600)
        b = module.select_clip(words, 600, [(a[1], a[2])])
        self.assertNotEqual((a[1], a[2]), (b[1], b[2]))


if __name__ == "__main__":
    unittest.main()
