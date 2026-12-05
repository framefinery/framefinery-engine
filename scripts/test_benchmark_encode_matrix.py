#!/usr/bin/env python3
"""Unit tests for encode-matrix reporting helpers."""

from __future__ import annotations

import contextlib
from dataclasses import replace
import errno
import hashlib
import io
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import benchmark_encode_matrix
import generate_test_vectors
import matrix_reconstruction
import run_validation_set
import qualified_campaign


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


def fail_receipt_after_partial_write(_receipt, output, **_kwargs):
    output.write('{"incomplete":')
    output.flush()
    raise OSError(errno.ENOSPC, "simulated full filesystem during receipt write")


class MatrixReceiptTests(unittest.TestCase):
    def test_failed_write_and_existing_receipt_never_publish_partial_content(self):
        with TemporaryDirectory() as storage:
            path = Path(storage) / "result.json"
            with patch.object(matrix_reconstruction.json, "dump", side_effect=fail_receipt_after_partial_write):
                with self.assertRaisesRegex(OSError, "simulated full filesystem"):
                    matrix_reconstruction.write_receipt(path, {"value": "new"})
            self.assertEqual(list(path.parent.iterdir()), [])
            original = b'{"value":"existing"}\n'
            path.write_bytes(original)
            with self.assertRaises(FileExistsError):
                matrix_reconstruction.write_receipt(path, {"value": "replacement"})
            self.assertEqual(path.read_bytes(), original)
            self.assertEqual(list(path.parent.iterdir()), [path])


@unittest.skipUnless(shutil.which("zstd"), "zstd is unavailable")
class MatrixReconstructionArchiveTests(unittest.TestCase):
    def test_pin_is_restorable_and_incompressible_guard_keeps_raw(self):
        with TemporaryDirectory() as storage:
            raw = Path(storage) / "internal.yuv"
            contents = b"01234" * (1 << 15)
            expected = hashlib.sha256(contents).hexdigest()
            raw.write_bytes(contents)
            with patch.object(matrix_reconstruction.shutil, "disk_usage",
                              return_value=SimpleNamespace(free=matrix_reconstruction.RESERVE_BYTES + 10)):
                with self.assertRaisesRegex(ValueError, "exceeded the bound"):
                    matrix_reconstruction.archive_for_reference(raw, len(contents), expected, shutil.which("zstd"))
            self.assertEqual(raw.read_bytes(), contents)
            self.assertEqual(list(Path(storage).iterdir()), [raw])
            archive = matrix_reconstruction.archive_for_reference(raw, len(contents), expected, shutil.which("zstd"))
            self.assertFalse(raw.exists())
            info = json.loads(archive.with_suffix(".zst.json").read_text())
            self.assertEqual(info["raw_sha256"], expected)
            self.assertEqual(info["archive_sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())
            self.assertEqual(subprocess.check_output([shutil.which("zstd"), "-qdc", archive]), contents)

    def test_archive_receipt_failure_preserves_raw_and_verified_archive(self):
        with TemporaryDirectory() as storage:
            raw = Path(storage) / "internal.yuv"
            contents = b"exact reconstructed pixels" * 4096
            raw.write_bytes(contents)
            with patch.object(matrix_reconstruction.json, "dump", side_effect=fail_receipt_after_partial_write):
                with self.assertRaisesRegex(OSError, "simulated full filesystem"):
                    matrix_reconstruction.archive_for_reference(
                        raw, len(contents), hashlib.sha256(contents).hexdigest(), shutil.which("zstd"),
                    )
            archive = raw.with_suffix(".yuv.zst")
            self.assertEqual(raw.read_bytes(), contents)
            self.assertEqual(subprocess.check_output([shutil.which("zstd"), "-qdc", archive]), contents)
            self.assertEqual(set(raw.parent.iterdir()), {raw, archive})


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


class MatrixReferenceSourceTests(unittest.TestCase):
    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.root = Path(storage.name)
        self.raw = bytes((0, 1, 2, 3, 4, 5, 6, 7, 10, 11, 20, 21))
        self.source = self.root / "source.raw"
        self.source.write_bytes(self.raw)
        self.vector = generate_test_vectors.TestVector(
            name="visible", width=4, height=2, frames=1, fmt="yuv420p8",
            pattern="source_file", fps="30", source_path=self.source, source=None,
            crop_x=None, crop_y=None, lossless=True, codecs=None, filters=("crop=x=2:y=0:w=2:h=2",),
        )
        self.args = SimpleNamespace(
            frames=None, ff=Path("/fixture/ff"), reference_mode="required", direct_source_files=True,
            av2_gop=-1, vvc_gop=-1, vvc_fast_search="lossless-speed", write_recon=True,
            av2_stats_dir=None, vvc_stats_dir=None, cleanup_output=False, cleanup_recon=False,
            pooled_psnr=False, av2_lossy_qp=24, vvc_lossy_qp=24,
        )
        self.stock = []

    def case(self, vector, recon_bytes, expected_shape, mode="lossless"):
        def encode(command, **kwargs):
            Path(command[command.index("--recon") + 1]).write_bytes(recon_bytes)
            Path(command[command.index("--encode") + 1].split(":", 1)[1]).write_bytes(recon_bytes)
            return SimpleNamespace(returncode=0, stdout="frame: psnr_all=inf")

        def decode(args, output, recon, reference, log, visible):
            self.assertEqual((visible.width, visible.height), expected_shape)
            reference.write_bytes(output.read_bytes())
            self.assertEqual(recon.read_bytes(), reference.read_bytes())
            self.stock.append(args.codec)
            return "PASS", "test stock matches"

        with (patch.object(benchmark_encode_matrix.subprocess, "run", side_effect=encode),
              patch.object(run_validation_set, "validate_reference_decode", side_effect=decode)):
            return benchmark_encode_matrix.run_case(
                SimpleNamespace(sources={}), vector, "vvc", mode, self.root, self.root, self.args, {},
            )

    def test_required_matrix_identity_passes_and_wrong_crop_fails(self):
        identity = replace(self.vector, filters=("identity",))
        self.assertEqual(self.case(identity, self.raw, (4, 2))["reference_status"], "PASS")
        wrong = bytes((0, 1, 4, 5, 10, 20))
        with self.assertRaisesRegex(SystemExit, "transformed source at frame 1"):
            self.case(self.vector, wrong, (2, 2))
        self.assertEqual(self.stock, ["vvc"])

    def test_required_matrix_uses_visible_geometry_and_actual_source_kind(self):
        expected = bytes((2, 3, 6, 7, 11, 21))
        self.assertEqual(self.case(self.vector, expected, (2, 2))["reference_status"], "PASS")
        self.case(self.vector, expected, (2, 2), mode="lossy")
        y4m = self.root / "source.y4m"
        y4m.write_bytes(b"YUV4MPEG2 W4 H2 F30:1 Ip C420\nFRAME\n" + self.raw)
        self.case(replace(self.vector, source_path=y4m), expected, (2, 2))
        self.args.direct_source_files = False
        with patch.object(benchmark_encode_matrix, "source_path_for_vector", return_value=self.source):
            self.case(replace(self.vector, pattern="source_y4m_convert", source_path=y4m), expected, (2, 2))
        generated = replace(self.vector, pattern="gradient", source_path=None)
        frame = run_validation_set.source_filter_pattern_frame(generated, 0)
        self.case(generated, bytes(frame[i] for i in (2, 3, 6, 7, 9, 11)), (2, 2))


class SixStreamGateTests(unittest.TestCase):
    def setUp(self):
        storage = TemporaryDirectory()
        self.addCleanup(storage.cleanup)
        self.root = Path(storage.name)
        self.out = self.root / "result"
        self.manifest = self.root / f"{benchmark_encode_matrix.SIX_STREAM_SET}.csv"
        self.shapes = {f"fixture_{i}": (2, 2, 1, "yuv420p8", 30) for i in range(6)}
        self.lines = ["name,width,height,frames,format,pattern,fps,lossless,codecs,path"]
        for i, name in enumerate(self.shapes):
            source = self.root / f"{name}.yuv"
            source.write_bytes(bytes((i,)) * 6)
            self.lines.append(f"{name},2,2,1,yuv420p8,source_file,30,true,av2|vvc,{source}")
        self.manifest.write_text("\n".join(self.lines) + "\n")
        codec = self.executable("codec", '''
import os, sys
from pathlib import Path
args = sys.argv[1:]
assert args[0] == "encode" and "--psnr" not in args
codec, encoded = args[args.index("--encode")+1].split(":", 1)
raw = Path(args[1]).read_bytes()
lossless = "lossless" in args
if not lossless:
    raw = bytes((raw[0]+1,)) + raw[1:]
Path(encoded).write_bytes(raw)
Path(args[args.index("--recon")+1]).write_bytes(raw)
qp = "default" if lossless else "19" if codec == "vvc" and os.getenv("FIXTURE_WRONG_QP") else "24"
settings = f"lossless={str(lossless).lower()},gop=-1,qp={qp}"
if codec == "vvc":
    settings += ",fast-search=lossless-speed,profile=auto"
print(f"encoder: codec={codec} settings={settings} preset=default")
''')
        decoder = self.executable("decoder", '''
import os, sys
from pathlib import Path
if os.getenv("FIXTURE_BAD_STOCK"):
    raise SystemExit(1)
args = sys.argv[1:]
source = args[args.index("-b")+1] if "-b" in args else args[-1]
Path(args[args.index("-o")+1]).write_bytes(Path(source).read_bytes())
''')
        self.args = [benchmark_encode_matrix.SIX_STREAM_SET, "--six-stream-gate", "--ff", str(codec),
                     "--out-dir", str(self.out), "--set-dir", str(self.root), "--run-name", "test",
                     "--cleanup-recon", "--cleanup-output"]
        self.enterContext(patch.object(qualified_campaign, "SCREEN", self.shapes))
        self.enterContext(patch.object(benchmark_encode_matrix.generate_test_vectors, "DEFAULT_SET_DIR", self.root))
        self.enterContext(patch.dict(os.environ, {"FRAMEFINERY_AV2_DECODER": str(decoder),
                                                 "FRAMEFINERY_VTM_DECODER": str(decoder)}))

    def executable(self, name, source):
        path = self.root / name
        path.write_text(f"#!{sys.executable}\n{source.lstrip()}")
        path.chmod(0o700)
        return path

    def command(self, *extra):
        with (patch.object(sys, "argv", ["benchmark_encode_matrix.py", *self.args, *extra]),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            return benchmark_encode_matrix.main()

    def test_strict_command_runs_all_24_conditions_with_required_reference(self):
        self.assertEqual(self.command(), 0)
        receipt = json.loads((self.out / "test.json").read_text())
        self.assertEqual(receipt["reference_mode"], "required")
        self.assertEqual(receipt["timing_scope"], "framefinery.matrix.cli-wall-no-psnr/v1")
        self.assertIn("reconstruction output and no CLI PSNR", (self.out / "test.md").read_text())
        self.assertEqual(len(receipt["results"]), 24)
        self.assertEqual(set(receipt["decoders"]), {"av2", "vvc"})
        self.assertIn(str(self.manifest), receipt["six_stream_gate"]["inputs_sha256"])
        for row in receipt["results"]:
            lossless = row["mode_key"] == "lossless"
            self.assertEqual(row["effective_settings"]["qp"], "default" if lossless else "24")
            self.assertEqual(row["reference_sha256"], row["recon_sha256"])
            self.assertEqual(row["pooled_psnr"]["all"]["sse"], 0 if lossless else 1)
            self.assertEqual(row["pooled_psnr"]["all"]["samples"], 6)
        with self.assertRaisesRegex(SystemExit, "strict six-stream receipts require live validation"):
            benchmark_encode_matrix.rerender_report(SimpleNamespace(rerender_json=self.out / "test.json"))

    def test_rejects_missing_or_shadowed_originals_before_execution(self):
        self.manifest.write_text("\n".join(self.lines[:-1]) + "\n")
        with self.assertRaises(SystemExit):
            self.command()
        self.manifest.write_text("\n".join(self.lines) + "\n")
        local = self.root / "local"
        local.mkdir()
        shutil.copyfile(self.manifest, local / self.manifest.name)
        with self.assertRaises(SystemExit):
            self.command()
        self.assertFalse(self.out.exists())

    def test_rejects_wrong_requested_or_effective_mode_and_missing_stock(self):
        for flags in (("--codec", "av2"), ("--vvc-lossy-qp", "19"), ("--frames", "1"),
                      ("--rerender-json", "previous.json"), ("--reference-mode", "off")):
            with self.subTest(flags=flags), self.assertRaises(SystemExit):
                self.command(*flags)
        self.assertFalse(self.out.exists())
        with patch.dict(os.environ, {"FIXTURE_WRONG_QP": "1"}):
            with self.assertRaisesRegex(SystemExit, "effective settings differ for vvc lossy"):
                self.command()
        self.assertFalse((self.out / "test.json").exists())
        with patch.dict(os.environ, {"FIXTURE_BAD_STOCK": "1"}):
            with self.assertRaisesRegex(SystemExit, "matrix reference validation failed"):
                self.command("--run-name", "stock-failure")
        self.assertFalse((self.out / "stock-failure.json").exists())

    @unittest.skipUnless(shutil.which("make"), "GNU Make is unavailable")
    def test_composite_runs_prerelease_then_strict_and_stops_on_failure(self):
        calls = self.root / "calls"
        wrapper = self.executable("call_recorder", '''
import os, sys
from pathlib import Path
target = Path(os.environ["FIXTURE_CALLS"])
with target.open("a") as f:
    f.write(" ".join(sys.argv[1:]) + "\\n")
if os.getenv("FIXTURE_FAIL_PRERELEASE") and "prerelease_validation.py" in sys.argv[1]:
    raise SystemExit(9)
''')
        args = ["make", "-o", "build", "-j8", "pre-release-checkpoint",
                f"AOMCTC_ROOT={self.root}", f"PYTHON={wrapper}"]
        env = os.environ | {"FIXTURE_CALLS": str(calls)}
        root = benchmark_encode_matrix.REPO_ROOT
        subprocess.run(args, cwd=root, env=env, check=True, capture_output=True)
        prerelease, strict = calls.read_text().splitlines()
        self.assertIn("scripts/prerelease_validation.py", prerelease)
        self.assertIn("--vvc-lossy-qp 19", prerelease)
        self.assertIn("scripts/benchmark_encode_matrix.py release-six-vectors-full --six-stream-gate", strict)
        calls.unlink()
        failure = subprocess.run(args, cwd=root, env=env | {"FIXTURE_FAIL_PRERELEASE": "1"}, capture_output=True)
        self.assertNotEqual(failure.returncode, 0)
        self.assertEqual(len(calls.read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
