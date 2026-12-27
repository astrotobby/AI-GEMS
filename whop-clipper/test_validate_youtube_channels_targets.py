"""Regression tests for the dual-channel YouTube credential preflight."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "whop-clipper"))

import validate_youtube_channels as validator  # noqa: E402


TARGETS = [
    {"platform": "youtube", "channel": "Astro Tobby"},
    {
        "platform": "youtube",
        "channel": "DIJITOL NOMAD",
        "channel_id": "UCE_cklDludc6nkU1_4K6JzA",
    },
]


class SelectChannelTargetsTests(unittest.TestCase):
    def test_scheduler_internal_digital_nomad_key_maps_to_dijitol_nomad(self):
        selected = validator.select_channel_targets(TARGETS, "digital_nomad")
        self.assertEqual([row["channel"] for row in selected], ["DIJITOL NOMAD"])
        self.assertEqual(
            selected[0]["channel_id"], "UCE_cklDludc6nkU1_4K6JzA"
        )

    def test_dijitol_display_name_maps_to_same_target(self):
        for value in ("DIJITOL NOMAD", "dijitol_nomad", "dijitolnomad"):
            with self.subTest(value=value):
                selected = validator.select_channel_targets(TARGETS, value)
                self.assertEqual([row["channel"] for row in selected], ["DIJITOL NOMAD"])

    def test_scheduler_astro_tobby_key_maps_to_astro_tobby(self):
        selected = validator.select_channel_targets(TARGETS, "astrotobby")
        self.assertEqual([row["channel"] for row in selected], ["Astro Tobby"])

    def test_unknown_channel_does_not_select_a_different_channel(self):
        self.assertEqual(validator.select_channel_targets(TARGETS, "unknown_channel"), [])

    def test_channel_matching_is_exact_after_alias_normalization(self):
        selected = validator.select_channel_targets(TARGETS, "digital_nomad")
        self.assertNotIn("Astro Tobby", [row["channel"] for row in selected])


if __name__ == "__main__":
    unittest.main()
