"""Check both report versions through the command-line entry."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class HotspotReportTest(unittest.TestCase):
    def test_nested_unknown_and_legacy_unchanged(self):
        script = Path(__file__).with_name("summarize_hotspots.py")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            matrix = root / "matrix.json"
            matrix.write_text('{"results": []}\n')
            stats = root / "stats"
            stats.mkdir()
            av2 = {"kind": "framefinery.av2.stats.v1"}
            file = stats / "av2_lossless_nested.jsonl"
            file.write_text("\n".join(map(json.dumps, [
                av2 | {"stages": [{"name": "parent", "ns": 70}, {"name": "unmapped_child", "ns": 65}],
                       "counters": [{"name": "timer_nanos", "value": 60}, {"name": "count", "value": 800}]},
                av2 | {"stages": [{"name": "unsupported", "ns": 0}, {"name": "unmapped_child"}]},
                av2,
            ])))
            command = [sys.executable, str(script), str(root), "--encode-matrix-json", str(matrix)]
            subprocess.run(command, check=True, capture_output=True)
            legacy_file = root / "hotspots_profile.json"
            legacy = legacy_file.read_bytes()
            self.assertEqual(json.loads(legacy)["total_ns"], 195)
            subprocess.run([*command, "--report-version", "2"], check=True, capture_output=True)
            self.assertEqual(legacy_file.read_bytes(), legacy)
            profile = json.loads((root / "hotspots_profile_v2.json").read_bytes())
            self.assertEqual(profile["kind"], "framefinery.hotspots.profile.v2")
            self.assertIsNone(profile["elapsed_ns"])
            self.assertIsNone(profile["exclusive_ns"])
            self.assertIsNone(profile["elapsed_share"])
            self.assertFalse(profile["disjoint_intervals_verified"])
            self.assertNotIn("total_ns", profile)
            self.assertEqual(profile["record_counts"][0]["without_positive_timing"], 2)
            counter, stage = profile["groups"]
            self.assertEqual(counter["source"], "counter")
            self.assertEqual([row["name"] for row in counter["buckets"]], ["timer_nanos"])
            self.assertEqual(stage["source"], "stage")
            self.assertEqual(stage["buckets"], [
                {"name": "parent", "recorded_ns": 70, "positive_observations": 1, "unknown_observations": 0},
                {"name": "unmapped_child", "recorded_ns": 65, "positive_observations": 1, "unknown_observations": 1},
                {"name": "unsupported", "recorded_ns": None, "positive_observations": 0, "unknown_observations": 1},
            ])
            handoff = subprocess.run(
                [*command, "--report-version", "2", "--profile-json", str(legacy_file)],
                capture_output=True, text=True,
            )
            self.assertNotEqual(handoff.returncode, 0)
            self.assertIn("distinct, unused output paths", handoff.stderr)
            self.assertEqual(legacy_file.read_bytes(), legacy)
