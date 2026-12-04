#!/usr/bin/env python3
"""Run portable codec coverage with required reference decoding, preserving failures."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time

import reference_tools

ROOT = Path(__file__).resolve().parents[1]
SETS = ("ci-smoke", "regression", "multictu-regression", "unusual-geometry-smoke", "pipeline-smoke")
SOURCE_FILTER_SETS = {"ci-smoke", "unusual-geometry-smoke", "pipeline-smoke"}
REFERENCE_SESSION_PASSES = {
    "av2_reference_streaming": (
        "av2_required_reference_decodes_complete_prefixes_before_flush",
        "av2_required_reference_preserves_newmv_chroma_8_bit",
        "av2_required_reference_preserves_newmv_chroma_10_bit",
        "av2_required_reference_decodes_padded_four_column_chroma",
        "av2_required_reference_decodes_lossy_coefficient_bank_transitions",
    ),
    "vvc_reference_streaming": ("vvc_required_reference_decodes_complete_prefixes_before_flush",),
    "vvc_reference_scc": ("vvc_required_reference_decodes_lossless_scc_444",),
    "prediction_preservation": (
        "required_lossless_changed_texture_preserves_prediction_benefit",
        "prediction_evidence_rejects_omission_corruption_and_all_intra_substitution",
    ),
}
CI_REFERENCE_TARGETS = tuple(REFERENCE_SESSION_PASSES)
STREAMING_REFERENCE_TARGETS = ("av2_reference_streaming", "vvc_reference_streaming", "prediction_preservation")


def required_reference_passes(targets: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(test for target in targets for test in REFERENCE_SESSION_PASSES[target])


def reference_session_command(cargo: list[str], targets: tuple[str, ...],
                              cargo_options: tuple[str, ...] = ()) -> list[str]:
    command = [*cargo, "test", "--locked", "--release", *cargo_options, "-p", "framefinery-codecs",
               "--features", "av2 vvc"]
    for target in targets:
        command += ["--test", target]
    return [*command, "--", "--include-ignored", "--test-threads=1"]


def validation_commands(ff: Path, output: Path):
    """Keep the existing validation runner as the single reconstruction oracle."""
    for codec in ("av2", "vvc"):
        for mode in ("lossless", "lossy"):
            for gop in (0, -1, 3):
                for vector_set in SETS:
                    name = f"{codec}-{mode}-gop{gop}-{vector_set}"
                    directory = output / name
                    command = [
                        sys.executable, str(ROOT / "scripts/run_validation_set.py"),
                        vector_set, "--ff", str(ff), "--codec", codec,
                        "--reference-mode", "required", "--setting", f"gop={gop}",
                        "--vector-dir", str(output / "vectors"),
                        "--encoded-dir", str(directory / "encoded"),
                        "--recon-dir", str(directory / "recon"),
                        "--log-dir", str(directory / "logs"),
                        "--cleanup-output", "--cleanup-recon",
                    ]
                    if mode == "lossless":
                        command.append("--force-lossless")
                    else:
                        command += ["--force-lossy", "--setting", "qp=24"]
                    if vector_set in SOURCE_FILTER_SETS:
                        command.append("--source-filters")
                    yield name, command


def run_commands(commands, output: Path, env: dict[str, str], *,
                 required_passes: dict[str, tuple[str, ...]] | None = None) -> int:
    """Run every group, record every failure, and fail the aggregate gate."""
    output.mkdir(parents=True, exist_ok=True)
    results = []
    required_passes = required_passes or {}
    group_runs = Counter()
    for name, command in commands:
        group_runs[name] += 1
        log_dir = output
        if group_runs[name] > 1:
            log_dir = output / "repeated" / str(group_runs[name])
            log_dir.mkdir(parents=True, exist_ok=True)
        log = log_dir / f"{name}.log"
        print(f"CI: {name}", flush=True)
        with log.open("w") as stream:
            stream.write(f"$ {shlex.join(command)}\n\n")
            stream.flush()
            result = subprocess.run(command, cwd=ROOT, env=env, stdout=stream, stderr=subprocess.STDOUT)
        row = {"name": name, "status": "PASS" if result.returncode == 0 else "FAIL",
               "returncode": result.returncode, "log": str(log)}
        if name in required_passes:
            lines = Counter(log.read_text(errors="replace").splitlines())
            unmatched = [test for test in required_passes[name] if lines[f"test {test} ... ok"] != 1]
            if unmatched:
                row["status"] = "FAIL"
                row["unmatched_required_passes"] = unmatched
                for test in unmatched:
                    print(f"error: required native test did not pass exactly once: {test}", file=sys.stderr)
        results.append(row)
        (output / "results.json").write_text(json.dumps(results, indent=2) + "\n")
        print(f"  {results[-1]['status']}: {log}", flush=True)
    for name in required_passes:
        count = group_runs[name]
        if count == 1:
            continue
        print(f"error: required command group ran {count} times: {name}", file=sys.stderr)
        if count == 0:
            results.append({"name": name, "status": "FAIL", "returncode": None, "log": None,
                            "required_group_executions": 0})
        else:
            for row in results:
                if row["name"] == name:
                    row.update(status="FAIL", required_group_executions=count)
    if results:
        (output / "results.json").write_text(json.dumps(results, indent=2) + "\n")
    return int(not results or any(row["status"] != "PASS" for row in results))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ff", type=Path, default=ROOT / "ff")
    parser.add_argument("--output", type=Path, default=ROOT / "verification/generated/ci")
    parser.add_argument("--cargo", default="cargo")
    args = parser.parse_args()
    # A rerun must not overwrite the first failure's diagnostics.
    output = args.output.resolve() / f"run-{time.time_ns()}"
    env = os.environ.copy()
    manifests = reference_tools.load_manifests(reference_tools.DEFAULT_MANIFEST_DIR)
    # No implicit download/build and no optional decoder: missing tools fail CI.
    for codec in ("av2", "vvc"):
        decoder = reference_tools.resolve_tool(manifests[codec], "decoder", no_build=True)
        env[f"FRAMEFINERY_{codec.upper()}_DECODER"] = decoder
    env["FRAMEFINERY_TEST_ARTIFACT_DIR"] = str(output / "sessions")
    commands = [("reference-sessions", reference_session_command(shlex.split(args.cargo), CI_REFERENCE_TARGETS))]
    commands.extend(validation_commands(args.ff.resolve(), output))
    status = run_commands(commands, output, env,
                          required_passes={"reference-sessions": required_reference_passes(CI_REFERENCE_TARGETS)})
    if status == 0:
        # Logs/checksums remain; these are disposable inputs and decoded prefixes
        # owned by this successful run, never the persistent six-vector sources.
        for directory in (output / "sessions", output / "vectors"):
            if directory.exists():
                shutil.rmtree(directory)
    print(f"CI {'FAIL' if status else 'PASS'}: {output / 'results.json'}", flush=True)
    return status


if __name__ == "__main__":
    raise SystemExit(main())
