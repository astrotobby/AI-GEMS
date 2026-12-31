import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from unittest import mock
import json

from build_facebook_reel_request import validate_reel, _strip_json_fence, _word_count, generate_request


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
        "hook": "Give every AI agent clear boundaries",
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

    def test_rejects_hook_that_will_overflow_mobile_overlay(self):
        payload = valid_payload()
        payload["hook"] = "Deploying AI agents without guardrails is a massive security risk for small teams"
        with self.assertRaisesRegex(ValueError, "7 words or fewer"):
            validate_reel(payload, "AI agent security", "test", "astrotobby")

    def test_rejects_unfilmable_specific_software_interface_beats(self):
        payload = valid_payload()
        payload["scenes"][0]["beat"] = "A researcher clicks a virtual machine simulation window."
        with self.assertRaisesRegex(ValueError, "specific digital interface"):
            validate_reel(payload, "AI agent security", "test", "astrotobby")

    def test_rejects_overly_long_stock_search_queries(self):
        payload = valid_payload()
        payload["scenes"][0]["query"] = "person researcher clicking through a virtual machine simulation window in a modern laboratory"
        with self.assertRaisesRegex(ValueError, "12 words or fewer"):
            validate_reel(payload, "AI agent security", "test", "astrotobby")

    def test_rejects_duplicate_visual_queries(self):
        payload = valid_payload()
        payload["scenes"][1]["query"] = payload["scenes"][0]["query"]
        with self.assertRaisesRegex(ValueError, "duplicated"):
            validate_reel(payload, "AI agent security", "test", "astrotobby")

    def test_rejects_scene_allocation_not_covering_narration(self):
        payload = valid_payload()
        payload["scenes"][0]["narration"] = "A short replacement sentence."
        with self.assertRaisesRegex(ValueError, "exact ordered partition"):
            validate_reel(payload, "AI agent security", "test", "astrotobby")

    def test_rejects_brand_names(self):
        payload = valid_payload()
        payload["caption"] = "Follow Astro Tobby for more"
        with self.assertRaisesRegex(ValueError, "prohibited"):
            validate_reel(payload, "AI agent security", "test", "astrotobby")

    def test_strips_json_fence(self):
        fence = chr(96) * 3
        self.assertEqual(_strip_json_fence(fence + 'json\n{"ok":true}\n' + fence), '{"ok":true}')


    def test_generate_request_retries_short_narration_with_validation_feedback(self):
        valid = valid_payload()
        words = valid["narration"].split()
        short_words = words[:114]
        short = dict(valid)
        short["scenes"] = [dict(scene) for scene in valid["scenes"]]
        offset = 0
        for index, scene in enumerate(short["scenes"]):
            remaining_scenes = len(short["scenes"]) - index
            take = (len(short_words) - offset + remaining_scenes - 1) // remaining_scenes
            scene["narration"] = " ".join(short_words[offset:offset + take])
            offset += take
        short["narration"] = " ".join(short_words)

        class FakeResponse:
            status_code = 200
            text = ""

            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return {"candidates": [{"content": {"parts": [{"text": json.dumps(self.payload)}]}}]}

        with mock.patch("build_facebook_reel_request.requests.post",
                        side_effect=[FakeResponse(short), FakeResponse(valid)]) as post, \
             mock.patch("build_facebook_reel_request.time.sleep"):
            result = generate_request("AI agent security", "retry-test", "astrotobby", "test-api-key")

        self.assertEqual(result["id"], "retry-test")
        self.assertEqual(post.call_count, 2)
        retry_prompt = post.call_args_list[1].kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertIn("MANDATORY CORRECTION", retry_prompt)
        self.assertIn("150–160", retry_prompt)

    def test_word_count_handles_apostrophes_and_hyphens(self):
        self.assertEqual(_word_count("don't re-use an agent"), 4)


if __name__ == "__main__":
    unittest.main()
