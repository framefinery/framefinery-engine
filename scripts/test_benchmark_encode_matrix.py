#!/usr/bin/env python3
"""Unit tests for encode-matrix reporting helpers."""

from __future__ import annotations

import contextlib
import io
import math
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

import benchmark_encode_matrix


class BenchmarkEncodeMatrixTests(unittest.TestCase):
    def test_tradeoff_gate_fails_scored_regressions(self) -> None:
        rows = [
            {
                "codec": "vvc",
                "mode": "lossy",
                "tradeoff_score": -1.0,
                "tradeoff_status": "regress",
                "baseline_byte_ratio": 1.25,
                "baseline_fps_ratio": 1.20,
                "delta_psnr_all_mean": 0.0,
            }
        ]

        self.assertEqual(benchmark_encode_matrix.tradeoff_gate_status(rows, False), 0)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(benchmark_encode_matrix.tradeoff_gate_status(rows, True), 1)
        self.assertIn("tradeoff gate failed", stderr.getvalue())

    def test_markdown_report_includes_vvc_lossy_qp(self) -> None:
        report = {
            "run_name": "probe",
            "set": "smoke",
            "av2_gop": -1,
            "vvc_gop": -1,
            "av2_lossy_qp": 24,
            "vvc_lossy_qp": 19,
            "vvc_fast_search": "lossless-speed",
            "results": [],
        }
        markdown = benchmark_encode_matrix.markdown_report(report, skipped=0)
        self.assertIn("- AV2 lossy QP: `24`", markdown)
        self.assertIn("- VVC lossy QP: `19`", markdown)
        self.assertNotIn("- Timing:", markdown)

        report["timing_scope"] = "framefinery.matrix.cli-wall/v1"
        markdown = benchmark_encode_matrix.markdown_report(report, skipped=0)
        self.assertIn("CLI wall seconds and derived FPS", markdown)
        self.assertIn("outside this interval", markdown)


class PooledPsnrTests(unittest.TestCase):
    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.source = Path(storage.name) / "source.yuv"
        self.recon = Path(storage.name) / "recon.yuv"
        self.vector = SimpleNamespace(
            name="example", width=2, height=2, frames=2, fmt="yuv420p8", fps="30",
        )

    def measure(self, source, recon):
        self.source.write_bytes(source)
        self.recon.write_bytes(recon)
        return benchmark_encode_matrix.measure_pooled_psnr(self.vector, self.source, self.recon)

    def test_exact_frame_does_not_make_lossy_sequence_infinite(self):
        output = self.measure(bytes(12), bytes(6) + bytes((3, 0, 0, 0, 2, 0)))
        self.assertEqual(output["planes"]["y"]["samples"], 8)
        self.assertEqual(output["planes"]["u"]["sse"], 4)
        self.assertEqual(output["planes"]["v"], dict(sse=0, samples=2, psnr_db="inf"))
        self.assertEqual(output["all"]["sse"], 13)
        self.assertEqual(output["all"]["samples"], 12)
        self.assertAlmostEqual(output["all"]["psnr_db"], 10 * math.log10(255 ** 2 * 12 / 13))

    def test_high_depth_y4m_selected_prefix_and_invalid_sample(self):
        self.vector.fmt = "yuv420p10le"
        self.source = self.source.with_suffix(".y4m")
        frame = bytes(12)
        changed = (1023).to_bytes(2, "little") + bytes(10)
        source = b"YUV4MPEG2 W2 H2 F30:1 Ip C420p10\nFRAME extension\n" + frame + b"FRAME\n" + frame
        extra_frame = b"FRAME\n" + changed
        output = self.measure(source + extra_frame, frame + changed)
        self.assertAlmostEqual(output["all"]["psnr_db"], 10 * math.log10(12))
        self.assertEqual(output["all"]["sse"], 1023 ** 2)
        invalid = (1024).to_bytes(2, "little") + bytes(10)
        with self.assertRaisesRegex(ValueError, "sample exceeds"):
            self.measure(source, frame + invalid)
        with self.assertRaisesRegex(ValueError, "invalid Y4M frame marker"):
            self.measure(source.replace(b"FRAME extension", b"FRAMEX"), frame * 2)

    def test_packed_rgb_and_planar_gbr_have_same_channel_metrics(self):
        self.vector.width = self.vector.height = 1
        self.vector.fmt = "rgb24"
        packed = self.measure(bytes(6), bytes((1, 2, 3, 1, 2, 3)))
        self.vector.fmt = "gbrp8"
        planar = self.measure(bytes(6), bytes((2, 3, 1, 2, 3, 1)))
        self.assertEqual(packed["planes"], planar["planes"])
        self.assertEqual(packed["planes"]["r"]["sse"], 2)
        self.assertEqual(packed["all"], planar["all"])

    def test_short_and_extra_inputs_are_not_reported_as_quality(self):
        with self.assertRaisesRegex(ValueError, "truncated source"):
            self.measure(bytes(11), bytes(12))
        for size in (11, 13):
            with self.subTest(size=size), self.assertRaisesRegex(ValueError, "reconstruction length"):
                self.measure(bytes(12), bytes(size))
        output = self.measure(bytes(12), bytes(12))
        self.assertEqual(output["all"], dict(sse=0, samples=12, psnr_db="inf"))


if __name__ == "__main__":
    unittest.main()
