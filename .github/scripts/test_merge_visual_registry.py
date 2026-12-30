"""Offline tests for safe cross-run visual registry reconciliation."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from merge_visual_registry import _load, materialize_json, merge_files, merge_items


class MergeVisualRegistryTests(unittest.TestCase):
    def test_union_preserves_distinct_ids_from_both_renders(self):
        result = merge_items(
            [{"id": "asset-a", "visual_hashes": ["aaaa"], "used_at": 1}],
            [{"id": "asset-b", "visual_hashes": ["bbbb"], "used_at": 2}],
        )
        self.assertEqual({item["id"] for item in result}, {"asset-a", "asset-b"})

    def test_same_asset_unions_hashes_and_keeps_newest_metadata(self):
        result = merge_items(
            [{"id": "asset-a", "title": "older", "visual_hashes": ["aaaa"], "used_at": 1}],
            [{"id": "asset-a", "title": "newer", "visual_hashes": ["bbbb"], "used_at": 2}],
        )
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["title"], "newer")
        self.assertEqual(set(result[0]["visual_hashes"]), {"aaaa", "bbbb"})

    def test_duplicate_hashless_ledger_record_does_not_erase_fingerprints(self):
        result = merge_items(
            [{"id": "asset-a", "visual_hashes": ["aaaa", "bbbb"], "used_at": 2}],
            [{"id": "asset-a", "visual_hashes": [], "used_at": 3}],
        )
        self.assertEqual(set(result[0]["visual_hashes"]), {"aaaa", "bbbb"})

    def test_merge_is_deterministic_and_sorted_newest_first(self):
        first = [{"id": "b", "used_at": 1}, {"id": "a", "used_at": 4}]
        second = [{"id": "c", "used_at": 2}]
        self.assertEqual(
            [item["id"] for item in merge_items(first, second)],
            ["a", "c", "b"],
        )
        self.assertEqual(merge_items(first, second), merge_items(second, first))

    def test_bad_registry_is_rejected_without_overwriting_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            bad = root / "bad.json"
            output = root / "out.json"
            bad.write_text(json.dumps({"items": [{"id": ""}]}), encoding="utf-8")
            output.write_text('{"items":[{"id":"keep-me"}]}', encoding="utf-8")
            with self.assertRaises(ValueError):
                merge_files([bad], output)
            self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["items"][0]["id"], "keep-me")

    def test_same_timestamp_conflicts_resolve_deterministically(self):
        left = [{"id": "asset-a", "provider": "A", "visual_hashes": ["aaaa"], "used_at": 1}]
        right = [{"id": "asset-a", "provider": "B", "visual_hashes": ["bbbb"], "used_at": 1}]
        self.assertEqual(merge_items(left, right), merge_items(right, left))

    def test_file_merge_unions_every_input(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            left, right, output = root / "left.json", root / "right.json", root / "out.json"
            left.write_text(json.dumps({"items": [{"id": "left", "visual_hashes": ["11"]}]}), encoding="utf-8")
            right.write_text(json.dumps({"items": [{"id": "right", "visual_hashes": ["22"]}]}), encoding="utf-8")
            count = merge_files([left, right], output)
            data = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(count, 2)
            self.assertEqual({item["id"] for item in data["items"]}, {"left", "right"})

    def test_gzip_round_trip_preserves_every_id_and_hash(self):
        items = [
            {"id": "asset-a", "provider": "Pixabay", "visual_hashes": ["aaaa", "bbbb"], "used_at": 2},
            {"id": "asset-b", "provider": "Coverr", "visual_hashes": ["cccc"], "used_at": 1},
        ]
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source = root / "source.json"
            compressed = root / "visual_registry.json.gz"
            restored = root / "footage_history.json"
            source.write_text(json.dumps({"items": items}), encoding="utf-8")
            merge_files([source], compressed)
            loaded = _load(compressed)
            self.assertEqual({item["id"] for item in loaded}, {"asset-a", "asset-b"})
            self.assertEqual(
                {hash_value for item in loaded for hash_value in item["visual_hashes"]},
                {"aaaa", "bbbb", "cccc"},
            )
            materialize_json(restored, compressed)
            runtime = json.loads(restored.read_text(encoding="utf-8"))
            self.assertEqual({item["id"] for item in runtime["items"]}, {"asset-a", "asset-b"})
            self.assertLess(compressed.stat().st_size, source.stat().st_size)

    def test_gzip_merge_keeps_every_past_entry_visible_to_dedupe(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            previous = root / "previous.json.gz"
            incoming = root / "incoming.json"
            output = root / "merged.json.gz"
            merge_files(
                [self._write_json(root / "previous.json", [
                    {"id": "old-asset", "visual_hashes": ["1111"], "used_at": 1},
                ])],
                previous,
            )
            incoming.write_text(
                json.dumps({"items": [{"id": "new-asset", "visual_hashes": ["2222"], "used_at": 2}]}),
                encoding="utf-8",
            )
            merge_files([previous, incoming], output)
            loaded = _load(output)
            self.assertEqual({item["id"] for item in loaded}, {"old-asset", "new-asset"})
            self.assertEqual(
                {hash_value for item in loaded for hash_value in item["visual_hashes"]},
                {"1111", "2222"},
            )

    def _write_json(self, path: Path, items: list[dict]) -> Path:
        path.write_text(json.dumps({"items": items}), encoding="utf-8")
        return path

    def test_committed_canonical_registry_round_trips_every_entry(self):
        registry = Path(__file__).resolve().parents[2] / "whop-clipper/state/longform/visual_registry.json.gz"
        self.assertTrue(registry.is_file(), "canonical gzip registry is missing")
        loaded = _load(registry)
        self.assertGreater(len(loaded), 0)
        ids = [item["id"] for item in loaded]
        self.assertEqual(len(ids), len(set(ids)))
        hashes = [hash_value for item in loaded for hash_value in (item.get("visual_hashes") or [])]
        self.assertGreater(len(hashes), 0)
        with tempfile.TemporaryDirectory() as folder:
            restored = Path(folder) / "footage_history.json"
            materialize_json(restored, registry)
            runtime = json.loads(restored.read_text(encoding="utf-8"))
            self.assertEqual({item["id"] for item in runtime["items"]}, set(ids))
            self.assertEqual(
                {hash_value for item in runtime["items"] for hash_value in (item.get("visual_hashes") or [])},
                set(hashes),
            )
        self.assertLess(registry.stat().st_size, 8 * 1024 * 1024)


if __name__ == "__main__":
    unittest.main()
