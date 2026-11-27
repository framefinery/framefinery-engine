"""Focused controls for the optional Chromium smoke launcher."""

import os
from pathlib import Path
import signal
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


if __name__ == "__main__":
    unittest.main()
