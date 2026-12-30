#!/usr/bin/env python3
"""Guard Pexels/Pixabay secret-name aliases in GitHub Actions workflows.

The repository stores the stock-media credentials as PEXELS_API and PIXABAY_API.
Workflows must keep exporting PEXELS_API_KEY / PIXABAY_API_KEY for downstream
code, while accepting either the canonical secret or the stored alias.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
SMOKE_SCRIPT = ROOT / ".github" / "scripts" / "coverr_api_smoke.py"
CLIPPER_CONFIG = ROOT / "whop-clipper" / "clipper" / "config.py"

PEXELS_ENV = "PEXELS_API_KEY"
PIXABAY_ENV = "PIXABAY_API_KEY"
PEXELS_EXPR = "${{ secrets.PEXELS_API_KEY || secrets.PEXELS_API }}"
PIXABAY_EXPR = "${{ secrets.PIXABAY_API_KEY || secrets.PIXABAY_API }}"

UNALIASED_PEXELS = re.compile(r"secrets\.PEXELS_API_KEY(?!\s*\|\|)")
UNALIASED_PIXABAY = re.compile(r"secrets\.PIXABAY_API_KEY(?!\s*\|\|)")

EXPECTED_WORKFLOWS = {
    "longform-youtube.yml": {PEXELS_ENV, PIXABAY_ENV},
    "repair-duplicate-longform-visuals.yml": {PEXELS_ENV, PIXABAY_ENV},
    "coverr-api-smoke.yml": {PEXELS_ENV, PIXABAY_ENV},
    "whop-clipper.yml": {PEXELS_ENV},
}


def _iter_env_maps(node):
    if isinstance(node, dict):
        env = node.get("env")
        if isinstance(env, dict):
            yield env
        for value in node.values():
            yield from _iter_env_maps(value)
    elif isinstance(node, list):
        for item in node:
            yield from _iter_env_maps(item)


class StockMediaSecretAliasTests(unittest.TestCase):
    def test_workflows_accept_stored_pexels_and_pixabay_secret_aliases(self):
        seen = {name: set() for name in EXPECTED_WORKFLOWS}
        leftovers = []

        for path in sorted(WORKFLOWS.glob("*.yml")):
            text = path.read_text(encoding="utf-8")
            if UNALIASED_PEXELS.search(text) or UNALIASED_PIXABAY.search(text):
                leftovers.append(path.name)

            document = yaml.safe_load(text)
            for env in _iter_env_maps(document):
                if PEXELS_ENV in env:
                    self.assertEqual(
                        env[PEXELS_ENV],
                        PEXELS_EXPR,
                        f"{path.name} must map {PEXELS_ENV} from the canonical secret or PEXELS_API",
                    )
                    if path.name in seen:
                        seen[path.name].add(PEXELS_ENV)
                if PIXABAY_ENV in env:
                    self.assertEqual(
                        env[PIXABAY_ENV],
                        PIXABAY_EXPR,
                        f"{path.name} must map {PIXABAY_ENV} from the canonical secret or PIXABAY_API",
                    )
                    if path.name in seen:
                        seen[path.name].add(PIXABAY_ENV)

        self.assertEqual(leftovers, [], "workflows still read Pexels/Pixabay secrets without the stored alias")
        self.assertEqual(seen, EXPECTED_WORKFLOWS)

    def test_presence_checks_treat_alias_env_names_as_configured(self):
        smoke = SMOKE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn('_stock_api_key("PEXELS_API_KEY", "PEXELS_API")', smoke)
        self.assertIn('_stock_api_key("PIXABAY_API_KEY", "PIXABAY_API")', smoke)
        self.assertIn('print(f"Pexels API key: {\'configured\' if pexels_key else \'unset\'}")', smoke)
        self.assertIn('print(f"Pixabay API key: {\'configured\' if pixabay_key else \'unset\'}")', smoke)
        self.assertNotIn("print(pexels_key)", smoke)
        self.assertNotIn("print(pixabay_key)", smoke)

        clipper = CLIPPER_CONFIG.read_text(encoding="utf-8")
        self.assertIn('secret("PEXELS_API_KEY") or secret("PEXELS_API")', clipper)


if __name__ == "__main__":
    unittest.main(verbosity=2)
