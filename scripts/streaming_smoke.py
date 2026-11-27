#!/usr/bin/env python3
"""Build and exercise the portable native, CLI and WASM streaming smoke checks."""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import shlex
import shutil
import sys
import time

import ci_validation
from benchmark_encode_matrix import sha256_file
import reference_tools


ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "examples" / "wasm-screen-capture"


def executable(value: str) -> str:
    path = shutil.which(value)
    if path is None:
        raise ValueError(f"required executable is unavailable: {value}")
    return str(Path(path).absolute())


def verify_prediction_artifacts(output: Path) -> None:
    evidence, = (output / "native-sessions").glob("prediction-preservation-*")
    for codec in ("av2", "vvc"):
        for bits in (8, 10):
            source = evidence / f"{codec}-{bits}-source.yuv"
            digest = sha256_file(source)
            width = 1024 if codec == "av2" else 128
            expected_bytes = width * 64 * 3 // 2 * (1 if bits == 8 else 2) * 6
            if source.stat().st_size != expected_bytes:
                raise ValueError(f"prediction source differs from six-frame fixture: {source}")
            for mode in ("predictive", "intra"):
                row = evidence / f"{codec}-{bits}-{mode}"
                if (row / "stream.bin").stat().st_size == 0:
                    raise ValueError(f"empty prediction stream: {row}")
                for name in ("internal.yuv", "reference.yuv"):
                    if sha256_file(row / name) != digest:
                        raise ValueError(f"prediction reconstruction differs from source: {row / name}")
    print(f"Prediction evidence: {evidence}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cargo", default=os.environ.get("CARGO", "cargo"))
    parser.add_argument("--node", default=os.environ.get("NODE", "node"))
    parser.add_argument("--chromium", help="also execute the demo in this Chromium binary")
    parser.add_argument("--chromedriver", help="matching driver for --chromium")
    parser.add_argument("--chromium-arg", action="append", default=[])
    parser.add_argument("--browser-temp-dir", type=Path, help="parent directory for the temporary Chromium profile")
    args = parser.parse_args()
    if bool(args.chromium) != bool(args.chromedriver):
        parser.error("--chromium and --chromedriver must be supplied together")
    output = args.output.expanduser().resolve() / f"run-{time.time_ns()}"
    output.mkdir(parents=True)
    try:
        cargo = shlex.split(args.cargo)
        if not cargo:
            raise ValueError("--cargo must specify an executable")
        cargo[0] = executable(cargo[0])
        node = executable(args.node)
        chromium = executable(args.chromium) if args.chromium else None
        driver = executable(args.chromedriver) if args.chromedriver else None
        manifests = reference_tools.load_manifests(reference_tools.DEFAULT_MANIFEST_DIR)
        avm, vtm = (
            executable(reference_tools.resolve_tool(manifests[codec], "decoder", no_build=True))
            for codec in ("av2", "vvc")
        )
    except (OSError, ValueError, SystemExit) as error:
        print(f"error: streaming smoke prerequisites: {error}", file=sys.stderr)
        return 2

    target = output / "native-target"
    wasm_target = output / "wasm-target"
    ff = target / "release" / ("ff.exe" if os.name == "nt" else "ff")
    wasm = wasm_target / "wasm32-unknown-unknown" / "release" / "framefinery_wasm_target.wasm"
    env = os.environ | {
        "CARGO_TARGET_DIR": str(target),
        "FRAMEFINERY_AV2_DECODER": avm,
        "FRAMEFINERY_VVC_DECODER": vtm,
        "FRAMEFINERY_VTM_DECODER": vtm,
        "FRAMEFINERY_TEST_ARTIFACT_DIR": str(output / "native-sessions"),
    }
    # The Rust and Python frontends recognize different per-codec variables.
    # Both receive the originally resolved executable, including global overrides.
    env.pop("FRAMEFINERY_DECODER", None)

    build = [
        ("native-build", [*cargo, "build", "--locked", "--release", "-j1", "-p", "framefinery",
                          "--features", "all-codecs product-filters"]),
        ("wasm-build", [*cargo, "build", "--locked", "--release", "-j1",
                        "--manifest-path", str(DEMO / "wasm-target" / "Cargo.toml"),
                        "--target", "wasm32-unknown-unknown", "--target-dir", str(wasm_target),
                        "--no-default-features", "--features", "av2 vvc"]),
    ]
    if ci_validation.run_commands(build, output / "build", env):
        return 1

    checks = [("native-reference-sessions", [
        *cargo, "test", "--locked", "--release", "-j1", "-p", "framefinery-codecs",
        "--features", "av2 vvc", "--test", "av2_reference_streaming", "--test",
        "vvc_reference_streaming", "--test", "prediction_preservation",
        "--", "--include-ignored", "--test-threads=1",
    ])]
    cli = [(name, command) for name, command in ci_validation.validation_commands(ff, output)
           if name.endswith("-gop3-ci-smoke")]
    if len(cli) != 4:
        raise RuntimeError("streaming smoke requires four CLI codec/mode groups")
    checks.extend(cli)
    checks.append(("wasm-native-parity", [
        node, str(DEMO / "test-wasm-session.mjs"), str(wasm), str(ff), avm, vtm,
        str(output / "wasm-prefixes"),
    ]))
    if chromium is not None:
        profile_args = []
        if args.browser_temp_dir is not None:
            profile_args = ["--browser-temp-dir", str(args.browser_temp_dir.expanduser().resolve())]
        checks.append(("chromium-demo", [
            sys.executable, str(ROOT / "scripts" / "browser_streaming_smoke.py"),
            str(chromium), str(driver), str(wasm), avm, str(output / "browser"),
            *profile_args, *(f"--chromium-arg={arg}" for arg in args.chromium_arg),
        ]))
    else:
        print("Chromium demo omitted; supplying --chromium and --chromedriver enables it.")
    status = ci_validation.run_commands(checks, output, env)
    session_log = (output / "native-reference-sessions.log").read_text()
    required_tests = [
        "av2_required_reference_decodes_complete_prefixes_before_flush",
        "vvc_required_reference_decodes_complete_prefixes_before_flush",
        "required_lossless_changed_texture_preserves_prediction_benefit",
        "prediction_evidence_rejects_omission_corruption_and_all_intra_substitution",
    ]
    for test in required_tests:
        if session_log.splitlines().count(f"test {test} ... ok") != 1:
            print(f"error: required native test did not pass exactly once: {test}", file=sys.stderr)
            status = 1
    try:
        verify_prediction_artifacts(output)
    except (OSError, ValueError) as error:
        print(f"error: incomplete required prediction evidence: {error}", file=sys.stderr)
        status = 1
    print(f"Streaming smoke {'FAIL' if status else 'PASS'}: {output / 'results.json'}")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
