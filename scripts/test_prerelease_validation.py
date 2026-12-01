"""Verify fail-closed report regeneration through the prerelease entry point."""

import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import prerelease_validation as prerelease


CSV = "name,width,height,frames,format,pattern,fps,codecs\nblack,16,16,1,yuv420p8,black,30,av2|vvc\n"


class PrereleaseTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.ff = self.root / "ff"
        self.ff.write_text("test encoder identity")
        self.csv = self.root / "sample.csv"
        self.csv.write_text(CSV)
        for name in (*prerelease.GEOMETRY_SWEEP_SETS,
                     *(name for name, _ in prerelease.REGRESSION_SETS), "release-aomctc"):
            (self.root / f"{name}.csv").write_text(CSV)
        self.out = self.root / "out"
        self.run_dir = self.out / "run"
        self.matrix_path = self.run_dir / "encode_matrix" / "run-six-vectors-full.json"
        self.receipt = self.run_dir / "pre-release-validation.json"
        self.log = self.run_dir / "logs" / "validation.log"
        self.args = [
            "prerelease_validation.py", "--ff", str(self.ff), "--aomctc-root", str(self.root),
            "--out-dir", str(self.out), "--set-dir", str(self.root), "--six-vector-set", "sample",
            "--run-name", "run",
        ]
        self.matrix = {
            "run_name": "run-six-vectors-full", "set": "sample", "ff": str(self.ff),
            "av2_gop": -1, "vvc_gop": -1, "av2_lossy_qp": 24, "vvc_lossy_qp": 19,
            "vvc_fast_search": "lossless-speed", "cleanup_output": True, "cleanup_vectors": True,
            "write_recon": True, "cleanup_recon": True, "reference_mode": "required",
            "decoders": {}, "skipped": 0, "results": [],
        }
        vector = prerelease.benchmark_encode_matrix.load_vector_set("sample", self.root).vectors[0]
        for codec in prerelease.CODECS:
            for mode in prerelease.MODES:
                self.matrix["results"].append({
                    "codec": codec, "mode_key": mode, "mode": mode, "vector": vector.name,
                    "filename": vector.filename, "format": vector.fmt, "width": 16, "height": 16,
                    "frames": 1, "bytes": 12, "seconds": 1.0, "fps": 1.0, "log": "test",
                    "bitstream_sha256": "a" * 64, "recon_sha256": "b" * 64,
                    "reference_status": "PASS", "reference_sha256": "b" * 64,
                })

    def run_main(self, *extra, child_exit=0):
        matrix = [
            sys.executable, "-c",
            f"from pathlib import Path; Path({str(self.matrix_path)!r}).write_text({json.dumps(self.matrix)!r})",
        ]
        validation = [
            sys.executable, "-c", f"print('OK: diagnostic line'); raise SystemExit({child_exit})",
        ]
        def validation_with_paths(args):
            return [("validation", validation + [str(args.set_dir), str(args.six_vector_baseline_json)])]

        with (
            patch.object(sys, "argv", self.args + list(extra)),
            patch.dict(os.environ),
            patch.object(prerelease.benchmark_encode_matrix, "required_decoder_pins", return_value={}),
            patch.object(prerelease, "validation_commands", side_effect=validation_with_paths),
            patch.object(prerelease, "six_vector_command", return_value=matrix),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            return prerelease.main()

    def test_live_reports_all_missing_sets_before_starting_jobs(self):
        missing = (*prerelease.GEOMETRY_SWEEP_SETS, "custom-matrix")
        for name in prerelease.GEOMETRY_SWEEP_SETS:
            (self.root / f"{name}.csv").unlink()
        args = self.args[1:]
        args[args.index("--six-vector-set") + 1] = "custom-matrix"
        error = io.StringIO()
        with (
            patch.dict(os.environ),
            patch.object(prerelease, "run_logged") as run,
            contextlib.redirect_stderr(error),
        ):
            self.assertEqual(prerelease.main(args), 2)
            run.assert_not_called()
        self.assertIn(", ".join(sorted(missing)), error.getvalue())
        self.assertIn(str(self.root / "local"), error.getvalue())
        self.assertFalse(self.run_dir.exists())

    def test_live_resolves_required_manifests_from_local_overlay(self):
        name = prerelease.GEOMETRY_SWEEP_SETS[0]
        local = self.root / "local"
        local.mkdir()
        path = local / f"{name}.csv"
        (self.root / path.name).rename(path)
        self.assertEqual(self.run_main(), 0)
        identity = json.loads(self.receipt.read_text())["identity"]
        self.assertIn(str(path), identity["files"])
        self.assertEqual(self.run_main("--report-only"), 0)

    def test_manufactured_markdown_and_ok_line_cannot_regenerate(self):
        self.log.parent.mkdir(parents=True)
        self.log.write_text("OK: 250 validation case(s) passed\n")
        self.matrix_path.parent.mkdir()
        self.matrix_path.with_suffix(".md").write_text("# fabricated matrix\n")
        self.assertEqual(self.run_main("--report-only"), 1)
        self.assertFalse(self.receipt.exists())

    def test_normal_route_and_regeneration_use_exact_live_artifacts(self):
        self.assertEqual(self.run_main(), 0)
        self.matrix_path.with_name("zzz-other-run.md").write_text("manufactured report")
        self.assertEqual(self.run_main("--report-only"), 0)
        report = (self.run_dir / "pre-release-validation.md").read_text()
        self.assertIn("# Encode Matrix: run-six-vectors-full", report)
        self.assertNotIn("manufactured", report)
        self.assertEqual(self.run_main(), 1, "existing run cannot overwrite live evidence")
        self.log.write_text("OK: unrelated log")
        self.assertEqual(self.run_main("--report-only"), 1)

    def test_changed_manifest_or_matrix_payload_fails_regeneration(self):
        self.assertEqual(self.run_main(), 0)
        self.csv.write_text(CSV.replace("16,16", "24,16"))
        self.assertEqual(self.run_main("--report-only"), 1)
        self.csv.write_text(CSV)
        self.matrix_path.write_text(json.dumps(self.matrix | {"run_name": "different-run"}))
        self.assertEqual(self.run_main("--report-only"), 1)

    def test_child_failure_cannot_be_covered_by_ok_log(self):
        self.assertEqual(self.run_main(child_exit=7), 7)
        self.assertFalse(self.receipt.exists())
        self.assertEqual(self.run_main("--report-only", child_exit=7), 1)

    def test_successful_matrix_process_with_empty_coverage_cannot_seal(self):
        self.matrix["results"] = []
        self.assertEqual(self.run_main(), 1)
        self.assertFalse(self.receipt.exists())

    def test_cli_root_and_relative_arguments_bind_metadata_and_child_commands(self):
        fixture = self.root / "clip.y4m"
        fixture.write_bytes(b"YUV4MPEG2 W16 H16 F30:1 Ip A1:1 C420\n")
        baseline = self.root / "baseline.json"
        baseline.write_text("{}")
        self.csv.write_text(
            "name,width,height,frames,format,pattern,fps,codecs,path\n"
            "black,,,1,,source_file,,av2|vvc,${AOMCTC_ROOT}/clip.y4m\n"
        )
        with patch.dict(os.environ, {"AOMCTC_ROOT": str(self.root / "incorrect")}):
            self.args = [
                "prerelease_validation.py", "--ff", "ff", "--aomctc-root", ".",
                "--out-dir", "out", "--set-dir", ".", "--six-vector-set", "sample",
                "--six-vector-baseline-json", "baseline.json", "--run-name", "run",
            ]
            former = Path.cwd()
            os.chdir(self.root)
            try:
                self.assertEqual(self.run_main(), 0)
                self.assertEqual(self.run_main("--report-only"), 0)
            finally:
                os.chdir(former)
        receipt = json.loads(self.receipt.read_text())
        self.assertEqual(receipt["steps"][0]["command"][-2:], [str(self.root), str(baseline)])
        self.assertEqual(receipt["identity"]["aomctc_root"], str(self.root))

    def test_receipt_refuses_missing_or_mismatched_required_matrix_reference(self):
        for digest in ("", "c" * 64):
            with self.subTest(digest=digest):
                self.matrix["results"][0]["reference_sha256"] = digest
                self.assertEqual(self.run_main(), 1)
                self.assertFalse(self.receipt.exists())
                self.args[self.args.index("--run-name") + 1] = "second"
                self.run_dir = self.out / "second"
                self.receipt = self.run_dir / "pre-release-validation.json"
                self.matrix_path = self.run_dir / "encode_matrix" / "second-six-vectors-full.json"
                self.matrix["run_name"] = "second-six-vectors-full"

    def test_fast_search_off_is_an_explicit_vvc_setting(self):
        args = argparse.Namespace(
            ff=self.ff, set_dir=self.root, vector_dir=self.root, encoded_dir=self.root,
            validation_log_dir=self.root, reference_mode="required", vvc_fast_search="off",
            av2_lossy_qp=24, vvc_lossy_qp=19, six_vector_set="sample",
            six_vector_baseline_json=None,
        )
        self.assertIn("fast-search=off", prerelease.validation_command(args, "sample", "vvc", "lossless"))
        self.assertNotIn("fast-search=off", prerelease.validation_command(args, "sample", "av2", "lossless"))
        command = prerelease.six_vector_command(args, self.out, "matrix")
        self.assertIn("--write-recon", command)
        self.assertEqual(command[command.index("--reference-mode") + 1], "required")
        with self.assertRaises(SystemExit) as raised:
            self.run_main("--vvc-fast-search", "invalid")
        self.assertEqual(raised.exception.code, 2)

    def test_required_validation_rejects_empty_offset_or_codec_filter(self):
        command = [
            sys.executable, "-B", str(prerelease.REPO_ROOT / "scripts" / "run_validation_set.py"),
            "sample", "--codec", "av2", "--ff", str(self.ff), "--set-dir", str(self.root),
            "--source-filters", "--reference-mode", "required",
        ]
        for cause in ("offset", "codec filter"):
            with self.subTest(cause=cause):
                options = ["--offset", "1"] if cause == "offset" else []
                if cause == "codec filter":
                    self.csv.write_text(CSV.replace("av2|vvc", "vvc"))
                result = subprocess.run(command + options, capture_output=True, text=True, check=False)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("validation selected no cases", result.stderr)


if __name__ == "__main__":
    unittest.main()
