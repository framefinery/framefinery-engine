"""Regression coverage for failure propagation through the CI gate."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import ci_validation


class CiValidationTests(unittest.TestCase):
    def test_failure_survives_a_later_success_and_all_groups_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            with patch("ci_validation.subprocess.run", side_effect=[
                subprocess.CompletedProcess(["first"], 7),
                subprocess.CompletedProcess(["second"], 0),
            ]) as run:
                status = ci_validation.run_commands([("first", ["first"]), ("second", ["second"])], output, {})
            self.assertEqual(status, 1)
            self.assertEqual(run.call_count, 2)
            self.assertEqual([row["status"] for row in json.loads((output / "results.json").read_text())], ["FAIL", "PASS"])

    def test_coverage_requires_references_for_each_codec_mode_and_gop(self):
        commands = list(ci_validation.validation_commands(Path("/ff"), Path("/results")))
        self.assertEqual(len(commands), 2 * 2 * 3 * len(ci_validation.SETS))
        for _, command in commands:
            self.assertEqual(command[command.index("--reference-mode") + 1], "required")
            self.assertNotIn("--limit", command)
            self.assertNotIn("--frames", command)

    def test_empty_campaign_is_not_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(ci_validation.run_commands([], Path(tmp), {}), 1)


    def test_zero_reference_tests_cannot_pass_before_a_passing_group(self):
        required = ci_validation.required_reference_passes(ci_validation.CI_REFERENCE_TARGETS)
        command = [sys.executable, "-c", "print('running 0 tests')"]
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp)
            status = ci_validation.run_commands(
                [("reference-sessions", command), ("later", command)], output, os.environ.copy(),
                required_passes={"reference-sessions": required},
            )
            self.assertEqual(status, 1)
            reference, later = json.loads((output / "results.json").read_text())
            self.assertEqual(reference["returncode"], 0)
            self.assertEqual(reference["status"], "FAIL")
            self.assertEqual(reference["unmatched_required_passes"], list(required))
            self.assertEqual(later["status"], "PASS")

    def test_required_reference_group_itself_must_run_once(self):
        group = "reference-sessions"
        required = {"reference-sessions": ("required_reference_test",)}
        reference = [sys.executable, "-c", (
            "print('test required_reference_test ... ok')\n"
            "print('test an_additional_test ... ok')"
        )]
        neighbor = [sys.executable, "-c", "print('unrelated output')"]
        for count in (0, 1, 2):
            with self.subTest(group_runs=count), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp)
                commands = [("before", neighbor), *((group, reference) for _ in range(count)),
                            ("after", neighbor)]
                status = ci_validation.run_commands(iter(commands), output, os.environ.copy(),
                                                    required_passes=required)
                self.assertEqual(status, int(count != 1))
                rows = json.loads((output / "results.json").read_text())
                self.assertEqual([row["name"] for row in rows if row["name"] != group],
                                 ["before", "after"])
                self.assertTrue(all(row["status"] == "PASS" for row in rows if row["name"] != group))
                reference_rows = [row for row in rows if row["name"] == group]
                self.assertEqual(len(reference_rows), max(1, count))
                if count == 0:
                    self.assertEqual(reference_rows[0], {"name": group, "status": "FAIL",
                                                        "returncode": None, "log": None,
                                                        "required_group_executions": 0})
                    continue
                logs = [Path(row["log"]) for row in reference_rows]
                self.assertEqual(len(set(logs)), count)
                for row, log in zip(reference_rows, logs, strict=True):
                    self.assertEqual(row["returncode"], 0)
                    self.assertIn("test an_additional_test ... ok", log.read_text())
                    self.assertEqual(row["status"], "PASS" if count == 1 else "FAIL")
                    if count == 2:
                        self.assertEqual(row["required_group_executions"], 2)

    def test_ci_and_streaming_preserve_distinct_reference_targets(self):
        full = ("av2_reference_streaming", "vvc_reference_streaming",
                "vvc_reference_scc", "prediction_preservation")
        quick = ("av2_reference_streaming", "vvc_reference_streaming", "prediction_preservation")
        self.assertEqual(ci_validation.CI_REFERENCE_TARGETS, full)
        self.assertEqual(ci_validation.STREAMING_REFERENCE_TARGETS, quick)
        for targets, count in ((full, 9), (quick, 8)):
            command = ci_validation.reference_session_command(["cargo"], targets)
            actual = tuple(command[index + 1] for index, value in enumerate(command) if value == "--test")
            self.assertEqual(actual, targets)
            self.assertIn("av2_required_reference_decodes_padded_four_column_chroma",
                          ci_validation.required_reference_passes(targets))
            self.assertEqual(len(set(ci_validation.required_reference_passes(targets))), count)
        self.assertEqual(set(ci_validation.required_reference_passes(full))
                         - set(ci_validation.required_reference_passes(quick)),
                         {"vvc_required_reference_decodes_lossless_scc_444"})

    def test_each_reference_test_must_pass_exactly_once(self):
        required = ci_validation.required_reference_passes(ci_validation.STREAMING_REFERENCE_TARGETS)
        expected = required[-1]
        passed = [f"test {test} ... ok" for test in required[:-1]]
        for extra, status in (
            ([f"test {expected} ... ok", "test an_additional_test ... ok"], 0),
            ([], 1),
            ([f"test {expected} ... ignored"], 1),
            ([f"test {expected} ... skipped"], 1),
            ([f"test {expected} ... ok"] * 2, 1),
        ):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp)
                test_log = "\n".join(passed + extra)
                command = [sys.executable, "-c", f"print({test_log!r})"]
                actual = ci_validation.run_commands(
                    [("native-reference-sessions", command)], output, os.environ.copy(),
                    required_passes={"native-reference-sessions": required},
                )
                self.assertEqual(actual, status)
                result, = json.loads((output / "results.json").read_text())
                self.assertEqual(result.get("unmatched_required_passes", []), [expected] if status else [])


if __name__ == "__main__":
    unittest.main()
