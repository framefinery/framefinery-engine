"""Focused controls for the optional Chromium smoke launcher."""

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import browser_streaming_smoke as smoke


class BrowserLauncherTests(unittest.TestCase):
    def test_matching_browser_and_driver_builds(self):
        with patch.object(smoke.subprocess, "check_output", side_effect=[
            "Chromium 152.0.7977.82", "ChromeDriver 152.0.7977.83 (revision)",
        ]):
            self.assertIn("chromedriver", smoke.browser_versions(Path("chrome"), Path("driver")))

    def test_incompatible_browser_and_driver_fail_before_launch(self):
        with patch.object(smoke.subprocess, "check_output", side_effect=[
            "Chromium 152.0.7977.82", "ChromeDriver 151.0.7969.83 (revision)",
        ]):
            with self.assertRaisesRegex(ValueError, "builds differ"):
                smoke.browser_versions(Path("chrome"), Path("driver"))

    @unittest.skipUnless(os.name == "posix", "process groups are POSIX")
    def test_cleanup_signals_the_owned_group_after_driver_exits(self):
        process = Mock(pid=12345)
        with patch.object(smoke.os, "killpg") as kill_group:
            smoke.stop_driver(process)
        self.assertEqual([call.args for call in kill_group.call_args_list], [
            (12345, signal.SIGTERM), (12345, signal.SIGKILL),
        ])
        self.assertEqual(process.wait.call_count, 2)


# Deliberately unrelated channel values and two different spatial patterns.
RGBA_FRAMES = [
    [4, 31, 81, 255, 8, 30, 82, 255, 12, 35, 83, 255, 16, 32, 84, 255],
    [9, 51, 77, 255, 13, 50, 76, 255, 17, 55, 75, 255, 21, 52, 74, 255],
]
FRAME_0 = bytes([31, 30, 35, 32, 81, 82, 83, 84, 4, 8, 12, 16])
FRAME_1 = bytes([51, 50, 55, 52, 77, 76, 75, 74, 9, 13, 17, 21])
SWAPPED_FRAME_0 = bytes([81, 82, 83, 84, 31, 30, 35, 32, 4, 8, 12, 16])


class BrowserSmokePixelsTest(unittest.TestCase):
    def test_valid_and_same_size_wrong_pixels(self):
        with tempfile.TemporaryDirectory() as directory:
            observed = Path(directory) / "observed.gbr"
            smoke.validate_lossless_pixels(RGBA_FRAMES, FRAME_0 + FRAME_1, 2, observed)
            self.assertEqual(observed.read_bytes(), FRAME_0 + FRAME_1)
            for raw, index in [(SWAPPED_FRAME_0 + FRAME_1, 0), (FRAME_0 * 2, 1)]:
                with self.subTest(index=index):
                    self.assertEqual(len(raw), len(FRAME_0 + FRAME_1))
                    with self.assertRaisesRegex(RuntimeError, f"input at frame {index}"):
                        smoke.validate_lossless_pixels(RGBA_FRAMES, raw, 2, observed)

    def test_pixel_checks_in_optimized_python(self):
        code = """
import json
from pathlib import Path
import sys
from browser_streaming_smoke import validate_lossless_pixels

if __debug__:
    raise RuntimeError("optimized Python was not enabled")
validate_lossless_pixels(json.loads(sys.argv[1]), bytes.fromhex(sys.argv[2]), 2, Path(sys.argv[3]))
"""
        with tempfile.TemporaryDirectory() as directory:
            observed = Path(directory) / "observed.gbr"
            for raw, index in [(FRAME_0 + FRAME_1, None), (SWAPPED_FRAME_0 + FRAME_1, 0),
                               (FRAME_0 * 2, 1)]:
                with self.subTest(index=index):
                    result = subprocess.run(
                        [sys.executable, "-O", "-B", "-c", code, json.dumps(RGBA_FRAMES),
                         raw.hex(), str(observed)],
                        cwd=Path(__file__).resolve().parent,
                        env={key: value for key, value in os.environ.items() if key != "PYTHONOPTIMIZE"},
                        capture_output=True, text=True, timeout=15,
                    )
                    self.assertEqual(result.returncode, 0 if index is None else 1, result.stderr)
                    if index is not None:
                        self.assertIn(f"input at frame {index}", result.stderr)


if __name__ == "__main__":
    unittest.main()
