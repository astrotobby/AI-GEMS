import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from build_facebook_reel_request import validate_reel, _strip_json_fence, _word_count


def valid_payload():
    segments = [
        "First, define exactly what the agent is allowed to do, which systems it may touch, and which decisions must always remain with a human operator in production.",
        "Next, give the agent only the minimum permissions it needs, because broad access turns a small mistake into a serious account or data incident.",
        "Then, validate every external input because a web page, email, or uploaded document can contain hidden instructions designed to manipulate the agent.",
        "After that, make important actions idempotent and require confirmation before payments, publishing, account changes, or destructive operations can take place.",
        "Finally, log every tool call, test the failure paths, and make retries safe so the system can recover without repeating an action or losing its audit trail.",
    ]
    return {
        "title": "Five safeguards for reliable AI agents",
        "hook": "An AI agent needs boundaries before it gets tools.",
        "caption": "Give agents clear boundaries",
        "narration": " ".join(segments),
        "scenes": [
            {"query": f"distinct moving stock shot {i} of business team", "beat": f"Show action {i} related to the narration segment", "narration": part, "caption": f"Step {i} with care"}
            for i, part in enumerate(segments, 1)
        ],
    }


class FacebookReelRequestTests(unittest.TestCase):
    def test_accepts_valid_partitioned_request(self):
        result = validate_reel(valid_payload(), "AI agent security", "ai-agent-safety", "astrotobby")
        self.assertEqual(result["id"], "ai-agent-safety")
        self.assertEqual(result["target"], "facebook_page")
        self.assertEqual(result["voice_channel"], "astrotobby")
        self.assertEqual(len(result["scenes"]), 5)
        self.assertTrue(120 <= _word_count(result["narration"]) <= 180)

    def test_rejects_short_narration(self):
        payload = valid_payload()
        payload["narration"] = "Too short."
        with self.assertRaisesRegex(ValueError, "120–180"):
            validate_reel(payload, "AI agent security", "test", "astrotobby")

    def test_rejects_duplicate_visual_queries(self):
        payload = valid_payload()
        payload["scenes"][1]["query"] = payload["scenes"][0]["query"]
        with self.assertRaisesRegex(ValueError, "duplicated"):
            validate_reel(payload, "AI agent security", "test", "astrotobby")

    def test_rejects_scene_allocation_not_covering_narration(self):
        payload = valid_payload()
        payload["scenes"][0]["narration"] = "A short replacement sentence."
        with self.assertRaisesRegex(ValueError, "cover the full narration"):
            validate_reel(payload, "AI agent security", "test", "astrotobby")

    def test_rejects_brand_names(self):
        payload = valid_payload()
        payload["caption"] = "Follow Astro Tobby for more"
        with self.assertRaisesRegex(ValueError, "prohibited"):
            validate_reel(payload, "AI agent security", "test", "astrotobby")

    def test_strips_json_fence(self):
        fence = chr(96) * 3
        self.assertEqual(_strip_json_fence(fence + 'json\n{"ok":true}\n' + fence), '{"ok":true}')

    def test_word_count_handles_apostrophes_and_hyphens(self):
        self.assertEqual(_word_count("don't re-use an agent"), 4)


if __name__ == "__main__":
    unittest.main()
