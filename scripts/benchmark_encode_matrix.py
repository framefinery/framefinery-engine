#!/usr/bin/env python3
"""Benchmark FrameFinery encode speed over codec/mode/vector matrices."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from array import array
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from typing import Any

import encode_tradeoff
import generate_test_vectors
import matrix_reconstruction
import reference_tools
import run_validation_set


REPO_ROOT = Path(__file__).resolve().parents[1]
VVC_FAST_SEARCH_LEVELS = ("off", "conservative", "moderate", "aggressive", "lossless-speed")

DEFAULT_SET = "local-aomctc-b2-scc-1080p-lossless-50f"
SIX_STREAM_SET = "release-six-vectors-full"
DEFAULT_VECTOR_DIR = REPO_ROOT / "verification" / "generated" / "test_vectors"
DEFAULT_OUT_DIR = REPO_ROOT / "verification" / "generated" / "encode_matrix"
PSNR_ALL_RE = re.compile(r"\bpsnr_all=(inf|[-+]?[0-9]*\.?[0-9]+)")
CLI_SOURCE_FILTER_PATTERNS = frozenset(
    ("black", "checker", "gradient", "color_blocks", "bitdepth_canary")
)
TRADEOFF_FPS_LOG2_WEIGHT = encode_tradeoff.TRADEOFF_FPS_LOG2_WEIGHT
TRADEOFF_BYTES_LOG2_WEIGHT = encode_tradeoff.TRADEOFF_BYTES_LOG2_WEIGHT
TRADEOFF_PSNR_DB_WEIGHT = encode_tradeoff.TRADEOFF_PSNR_DB_WEIGHT
TRADEOFF_ACCEPT_STATUS = encode_tradeoff.TRADEOFF_ACCEPT_STATUS
TRADEOFF_WATCH_STATUS = encode_tradeoff.TRADEOFF_WATCH_STATUS
TRADEOFF_REGRESS_STATUS = encode_tradeoff.TRADEOFF_REGRESS_STATUS


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("set", nargs="?", default=DEFAULT_SET, help="test vector set name")
    parser.add_argument("--ff", type=Path, default=REPO_ROOT / "ff")
    parser.add_argument("--set-dir", type=Path, default=generate_test_vectors.DEFAULT_SET_DIR)
    parser.add_argument("--vector-dir", type=Path, default=DEFAULT_VECTOR_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--run-name", default="", help="label for output files/directories")
    parser.add_argument("--codec", action="append", choices=("av2", "vvc"), default=[])
    parser.add_argument("--mode", action="append", choices=("lossless", "lossy"), default=[])
    parser.add_argument("--limit", type=int, default=0, help="run only the first N enabled rows")
    parser.add_argument(
        "--frames",
        type=parse_positive_int,
        default=0,
        help="override each vector's frame count, e.g. --frames 1 for I-frame checks",
    )
    parser.add_argument("--av2-lossy-qp", type=parse_qp, default=24)
    parser.add_argument("--vvc-lossy-qp", type=parse_qp, default=24)
    parser.add_argument(
        "--vvc-fast-search",
        choices=VVC_FAST_SEARCH_LEVELS,
        default="lossless-speed",
        help="optional VVC mode-search pruning level passed as --set fast-search=<level>",
    )
    parser.add_argument("--av2-gop", type=parse_gop, default=-1)
    parser.add_argument("--vvc-gop", type=parse_gop, default=-1)
    parser.add_argument(
        "--direct-source-files",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="feed source_file rows directly instead of materializing raw clips",
    )
    parser.add_argument(
        "--cleanup-recon",
        action="store_true",
        help="delete each reconstruction artifact after checksums are collected; only used with --write-recon",
    )
    parser.add_argument(
        "--cleanup-output",
        action="store_true",
        help="delete each encoded bitstream after size and checksum are collected",
    )
    parser.add_argument(
        "--cleanup-vectors",
        action="store_true",
        help="delete generated raw source vectors before exit; direct source_file inputs are never removed",
    )
    parser.add_argument(
        "--write-recon",
        action="store_true",
        help="write reconstruction artifacts and include recon_sha256 in the JSON report",
    )
    parser.add_argument(
        "--pooled-psnr",
        action="store_true",
        help="measure exact sequence SSE and PSNR after timing; requires --write-recon and filter-free file input",
    )
    parser.add_argument("--reference-mode", choices=("off", "auto", "required"),
                        help="validate each encoded stream against an external decoder")
    parser.add_argument("--six-stream-gate", action="store_true",
                        help="require the canonical full six-stream AV2/VVC QP24 functional matrix")
    parser.add_argument(
        "--baseline-json",
        type=Path,
        help="optional previous JSON report to include byte/fps deltas",
    )
    parser.add_argument(
        "--fail-on-regress",
        action="store_true",
        help="exit with status 1 when any scored codec/mode aggregate is classified as regress",
    )
    parser.add_argument(
        "--av2-stats-dir",
        type=Path,
        help="optional directory for per-case FRAMEFINERY_AV2_STATS JSONL files",
    )
    parser.add_argument(
        "--vvc-stats-dir",
        type=Path,
        help="optional directory for per-case FRAMEFINERY_VVC_STATS JSONL files",
    )
    parser.add_argument(
        "--rerender-json",
        type=Path,
        help="load an existing JSON report and re-emit JSON/Markdown without encoding",
    )
    args = parser.parse_args()
    args.bounded_reconstruction = all((
        args.six_stream_gate, args.cleanup_recon, args.cleanup_output, args.cleanup_vectors,
    ))

    if args.six_stream_gate:
        if (args.set != SIX_STREAM_SET or args.codec or args.mode or args.frames or args.limit
                or args.rerender_json or not args.direct_source_files or args.fail_on_regress
                or args.baseline_json
                or args.av2_stats_dir or args.vvc_stats_dir
                or (args.av2_gop, args.vvc_gop) != (-1, -1)
                or (args.av2_lossy_qp, args.vvc_lossy_qp) != (24, 24)
                or args.vvc_fast_search != "lossless-speed"
                or args.reference_mode not in (None, "required")):
            parser.error("--six-stream-gate requires the complete release-six-vectors-full set, "
                         "GOP -1, QP24, lossless-speed and required stock without selection or diagnostic overrides")
        args.reference_mode = "required"
        args.write_recon = args.pooled_psnr = True
    else:
        args.reference_mode = args.reference_mode or "off"

    if args.rerender_json is not None:
        if args.pooled_psnr:
            parser.error("--pooled-psnr needs source and reconstruction, not --rerender-json")
        return rerender_report(args)

    if args.pooled_psnr and not args.write_recon:
        parser.error("--pooled-psnr requires --write-recon")

    if args.reference_mode != "off" and not args.write_recon:
        parser.error("reference validation requires --write-recon")

    if not args.ff.exists():
        print(f"error: missing CLI binary: {args.ff}; run 'make build' first", file=sys.stderr)
        return 2
    args.ff = args.ff.resolve()
    args.frames = args.frames or None
    codecs = args.codec or ["av2", "vvc"]
    modes = args.mode or ["lossless", "lossy"]
    decoder_pins = required_decoder_pins(codecs) if args.reference_mode == "required" else {}
    if decoder_pins:
        os.environ.update(reference_environment(decoder_pins))
        os.environ.pop(reference_tools.GLOBAL_DECODER_ENV, None)
    run_name = args.run_name or time.strftime("%Y%m%d-%H%M%S")
    run_dir = (args.out_dir / run_name).resolve()
    log_dir = run_dir / "logs"
    gate_pins = {}
    if args.six_stream_gate:
        canonical = generate_test_vectors.DEFAULT_SET_DIR / f"{SIX_STREAM_SET}.csv"
        if not canonical.is_file():
            parser.error("--six-stream-gate requires the canonical six-original manifest")
        gate_pins = {str(path): sha256_file(path) for path in (canonical, args.ff)}
    vector_set = load_vector_set(args.set, args.set_dir)
    baseline = load_baseline(args.baseline_json)
    results: list[dict[str, Any]] = []
    skipped = 0
    cases = matrix_cases(vector_set.vectors, codecs, modes)
    canonical_cases = cases
    if args.six_stream_gate:
        from qualified_campaign import SCREEN

        shapes = {vector.name: (vector.width, vector.height, vector.frames, vector.fmt,
                                source_fps_value(vector.fps)) for vector in vector_set.vectors}
        if (vector_set.manifest.resolve() != canonical.resolve() or shapes != SCREEN
                or len(vector_set.vectors) != len(SCREEN) or len(cases) != 24
                or any(vector.source_path is None or vector.filters
                       or vector.pattern not in ("source_file", "source_y4m_convert")
                       for vector in vector_set.vectors)):
            parser.error("--six-stream-gate requires the canonical six-original manifest and all 24 conditions")
        if sha256_file(canonical) != gate_pins[str(canonical)]:
            raise SystemExit("six-stream manifest changed during preflight")
        if any((args.out_dir / f"{run_name}{suffix}").exists() for suffix in (".json", ".md")):
            parser.error("--six-stream-gate requires a fresh output name")
        if args.bounded_reconstruction:
            cases = [case for vector in vector_set.vectors for case in matrix_cases([vector], codecs, modes)]
    run_dir.mkdir(parents=True, exist_ok=not args.six_stream_gate)
    log_dir.mkdir(parents=True, exist_ok=True)

    if args.limit:
        cases = cases[: args.limit]
    if args.pooled_psnr:
        if not cases:
            parser.error("--pooled-psnr selected no rows")
        for _, _, vector in cases:
            if should_use_source_filter(vector) or vector.filters:
                parser.error(f"--pooled-psnr requires unfiltered file input: {vector.name}")
    total_cases = len(cases)

    generated_source_cache: dict[tuple[Any, ...], Path] = {}
    try:
        for codec, mode, vector in cases:
            case_index = len(results) + 1
            print(
                f"[{case_index:03d}/{total_cases:03d}] {codec} {mode} {vector.name}",
                flush=True,
            )
            result = run_case(
                vector_set,
                vector,
                codec,
                mode,
                run_dir,
                log_dir,
                args,
                generated_source_cache,
            )
            apply_baseline_delta(result, baseline)
            results.append(result)
            if args.bounded_reconstruction and (
                case_index == total_cases or cases[case_index][2] != vector
            ):
                cleanup_cached_vector_artifacts(args, generated_source_cache)
                generated_source_cache.clear()
            delta = delta_label(result)
            print(
                "  bytes={bytes} bitrate_kbps={bitrate} fps={fps:.2f} psnr={psnr}{delta}".format(
                    bytes=result["bytes"],
                    bitrate=format_optional_one_decimal(result.get("bitrate_kbps")),
                    fps=result["fps"],
                    psnr=format_optional_float(result.get("psnr_all_mean")),
                    delta=delta,
                ),
                flush=True,
            )
    finally:
        if not args.bounded_reconstruction:
            cleanup_cached_vector_artifacts(args, generated_source_cache)
    skipped = count_skipped(vector_set, codecs, modes, args.limit)
    execution_order = None
    if args.bounded_reconstruction:
        execution_order = [(row["codec"], row["mode_key"], row["vector"]) for row in results]
        by_key = dict(zip(execution_order, results))
        results = [by_key[(codec, mode, vector.name)] for codec, mode, vector in canonical_cases]
    apply_av2_parity_gaps(results)
    if decoder_pins and decoder_pins != required_decoder_pins(codecs):
        raise SystemExit("required matrix decoder changed during the run")

    report = {
        "set": args.set,
        "run_name": run_name,
        "timing_scope": ("framefinery.matrix.cli-wall-no-psnr/v1" if args.six_stream_gate
                         else "framefinery.matrix.cli-wall/v1"),
        "ff": str(args.ff),
        "av2_gop": args.av2_gop,
        "vvc_gop": args.vvc_gop,
        "av2_lossy_qp": args.av2_lossy_qp,
        "vvc_lossy_qp": args.vvc_lossy_qp,
        "vvc_fast_search": args.vvc_fast_search,
        "cleanup_recon": args.cleanup_recon,
        "cleanup_output": args.cleanup_output,
        "cleanup_vectors": args.cleanup_vectors,
        "write_recon": args.write_recon,
        "reference_mode": args.reference_mode,
        "decoders": decoder_pins,
        "fail_on_regress": args.fail_on_regress,
        "skipped": skipped,
        "results": results,
    }
    if args.six_stream_gate:
        validate_matrix_rows(results, canonical_cases, required_reference=True)
        source_pins: dict[str, str] = {}
        for row in results:
            source_sha = row["pooled_psnr"]["source_samples_sha256"]
            if source_pins.setdefault(row["vector"], source_sha) != source_sha:
                raise SystemExit(f"six-stream source samples differ across conditions: {row['vector']}")
        if any(sha256_file(Path(path)) != pin for path, pin in gate_pins.items()):
            raise SystemExit("six-stream manifest or encoder changed during the run")
        report["six_stream_gate"] = {"inputs_sha256": gate_pins}
        if execution_order is not None:
            report["six_stream_gate"]["execution_order"] = execution_order
    write_report_files(report, args.out_dir, skipped)
    if skipped:
        print(f"skipped {skipped} unsupported codec/vector/mode combination(s)")
    return tradeoff_gate_status(results, args.fail_on_regress)


def rerender_report(args: argparse.Namespace) -> int:
    report = json.loads(args.rerender_json.read_text())
    if "six_stream_gate" in report:
        raise SystemExit("strict six-stream receipts require live validation")
    report["run_name"] = args.run_name or report.get("run_name") or args.rerender_json.stem
    report.setdefault("set", DEFAULT_SET)
    report.setdefault("av2_gop", args.av2_gop)
    report.setdefault("vvc_gop", args.vvc_gop)
    report.setdefault("av2_lossy_qp", args.av2_lossy_qp)
    report.setdefault("vvc_lossy_qp", args.vvc_lossy_qp)
    report.setdefault("vvc_fast_search", args.vvc_fast_search)
    report.setdefault("cleanup_recon", False)
    report.setdefault("cleanup_output", False)
    report.setdefault("cleanup_vectors", False)
    report.setdefault("write_recon", True)
    report["fail_on_regress"] = args.fail_on_regress
    results = report.get("results", [])
    baseline = load_baseline(args.baseline_json)
    for row in results:
        clear_derived_metrics(row)
        apply_baseline_delta(row, baseline)
    apply_av2_parity_gaps(results)
    skipped = int(report.get("skipped", 0))
    write_report_files(report, args.out_dir, skipped)
    if skipped:
        print(f"skipped {skipped} unsupported codec/vector/mode combination(s)")
    return tradeoff_gate_status(results, args.fail_on_regress)


def clear_derived_metrics(row: dict[str, Any]) -> None:
    for key in list(row):
        if key.startswith(("baseline_", "delta_", "tradeoff_", "av2_")):
            del row[key]


def write_report_files(report: dict[str, Any], out_dir: Path, skipped: int) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / f"{report['run_name']}.json"
    md_path = out_dir / f"{report['run_name']}.md"
    json_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    md_path.write_text(markdown_report(report, skipped) + "\n")
    print()
    print(f"wrote {relpath(json_path)}")
    print(f"wrote {relpath(md_path)}")


def load_vector_set(set_name: str, set_dir: Path) -> generate_test_vectors.TestVectorSet:
    sets = generate_test_vectors.vector_sets(set_dir)
    if set_name not in sets:
        choices = ", ".join(sorted(sets)) or "<none>"
        raise SystemExit(f"unknown test vector set '{set_name}'; choices: {choices}")
    return sets[set_name]


def matrix_cases(vectors, codecs, modes):
    return [(codec, mode, vector) for codec in codecs for mode in modes for vector in vectors
            if vector_enabled_for_codec(vector, codec) and mode_supported(vector, codec, mode)]


def validate_matrix_rows(results, cases, *, required_reference):
    keys = ("codec", "mode_key", "vector", "filename", "format", "width", "height", "frames")
    expected = [(codec, mode, vector.name, vector.filename, vector.fmt, vector.width, vector.height, vector.frames)
                for codec, mode, vector in cases]
    if ([tuple(row[key] for key in keys) for row in results] != expected
            or any(type(row["bytes"]) is not int or row["bytes"] <= 0 for row in results)):
        raise ValueError("six-vector matrix lacks exact nonempty coverage")
    for row in results:
        for field in ("bitstream_sha256", "recon_sha256"):
            if re.fullmatch(r"[0-9a-f]{64}", row.get(field, "")) is None:
                raise ValueError(f"six-vector matrix row lacks {field}: {row['vector']}")
        if required_reference and (row.get("reference_status") != "PASS"
                                   or row.get("reference_sha256") != row["recon_sha256"]):
            raise ValueError(f"six-vector matrix row lacks matching required reference: {row['vector']}")


def vector_enabled_for_codec(vector: generate_test_vectors.TestVector, codec: str) -> bool:
    return vector.codecs is None or codec.lower() in vector.codecs


def mode_supported(vector: generate_test_vectors.TestVector, codec: str, mode: str) -> bool:
    if codec == "vvc" and mode == "lossy" and vector.fmt == "yuv422p10le":
        return True
    return True


def count_skipped(
    vector_set: generate_test_vectors.TestVectorSet,
    codecs: list[str],
    modes: list[str],
    limit: int,
) -> int:
    if limit:
        return 0
    skipped = 0
    for codec in codecs:
        for mode in modes:
            for vector in vector_set.vectors:
                if not vector_enabled_for_codec(vector, codec):
                    skipped += 1
                elif not mode_supported(vector, codec, mode):
                    skipped += 1
    return skipped


def run_case(
    vector_set: generate_test_vectors.TestVectorSet,
    vector: generate_test_vectors.TestVector,
    codec: str,
    mode: str,
    run_dir: Path,
    log_dir: Path,
    args: argparse.Namespace,
    generated_source_cache: dict[tuple[Any, ...], Path],
) -> dict[str, Any]:
    strict_six_stream = getattr(args, "six_stream_gate", False)
    bounded_reconstruction = getattr(args, "bounded_reconstruction", False)
    if args.frames is not None and args.frames != vector.frames:
        vector = replace(vector, frames=args.frames)
    use_source_filter = should_use_source_filter(vector)
    scratch_vector_dir = run_dir / "vectors" if bounded_reconstruction else None
    if bounded_reconstruction:
        raw_bytes = generate_test_vectors.raw_frame_len(vector) * vector.frames
        cached_vector = generated_source_cache.get(source_cache_key(vector))
        creates_vector = vector.pattern != "source_file" and (
            cached_vector is None or not cached_vector.exists()
        )
        try:
            matrix_reconstruction.require_free(run_dir, raw_bytes * (2 if creates_vector else 1))
        except ValueError as error:
            raise SystemExit(f"six-stream storage admission failed for {vector.name}: {error}") from error
    source_path: Path | None = None
    if not use_source_filter:
        source_path = source_path_for_vector(
            vector_set,
            vector,
            args,
            generated_source_cache,
            scratch_vector_dir=scratch_vector_dir,
        )
    source_before = source_path.stat() if strict_six_stream else None
    if (source_before is not None and source_path.suffix.lower() != ".y4m"
            and source_before.st_size != generate_test_vectors.raw_frame_len(vector) * vector.frames):
        raise SystemExit(f"six-stream raw source size differs from the requested interval: {vector.filename}")
    case_dir = run_dir / codec / mode
    case_dir.mkdir(parents=True, exist_ok=True)
    stem = Path(vector.filename).stem
    output = case_dir / f"{stem}.{codec_extension(codec)}"
    recon = case_dir / f"{stem}_recon.{raw_extension(vector)}"
    log = log_dir / f"{codec}_{mode}_{stem}.log"
    reference_recon = case_dir / f"{stem}_reference.{raw_extension(vector)}"
    if args.reference_mode != "off":
        reference_recon.unlink(missing_ok=True)
    av2_stats_path = codec_stats_path_for_case(codec, mode, stem, args, "av2")
    vvc_stats_path = codec_stats_path_for_case(codec, mode, stem, args, "vvc")
    output.unlink(missing_ok=True)
    recon.unlink(missing_ok=True)
    if av2_stats_path is not None:
        av2_stats_path.unlink(missing_ok=True)
    if vvc_stats_path is not None:
        vvc_stats_path.unlink(missing_ok=True)

    storage_log = case_dir / f"{stem}.storage.jsonl"
    storage_phases = []
    owned = {"bitstream": output, "internal": recon, "stock": reference_recon}
    if scratch_vector_dir is not None and source_path.is_relative_to(scratch_vector_dir):
        owned["derived_input"] = source_path

    def observe_storage(phase: str) -> None:
        if bounded_reconstruction:
            storage_phases.append(matrix_reconstruction.observe_storage(storage_log, phase, owned))

    def observe_archive(path: Path) -> None:
        owned["internal_archive"] = path
        observe_storage("archive-verified-before-internal-retirement")

    command = [str(args.ff), "encode"]
    if use_source_filter:
        command.extend(["--filter", f"pattern={vector.pattern}"])
    else:
        assert source_path is not None
        command.append(str(source_path))
    command.extend(
        [
            "--video",
            f"{vector.width}x{vector.height}:{vector.fmt}",
            "--frames",
            str(vector.frames),
        ]
    )
    if vector.fps is not None:
        command.extend(["--fps", vector.fps])
    append_vector_filters(command, vector)
    command.extend(["--encode", f"{codec}:{output}"])
    if not strict_six_stream:
        command.append("--psnr")
    if args.write_recon:
        command.extend(["--recon", str(recon)])
    settings: list[str] = []
    if mode == "lossless":
        settings.append("lossless")
    if codec == "av2":
        settings.append(f"gop={args.av2_gop}")
    if codec == "vvc":
        settings.append(f"gop={args.vvc_gop}")
    if codec == "vvc":
        settings.append(f"fast-search={args.vvc_fast_search}")
    for setting in settings:
        command.extend(["--set", setting])
    if codec == "av2" and mode == "lossy":
        command.extend(["--set", f"qp={args.av2_lossy_qp}"])
    if codec == "vvc" and mode == "lossy":
        command.extend(["--set", f"qp={args.vvc_lossy_qp}"])

    env = None
    if av2_stats_path is not None:
        env = os.environ.copy()
        env["FRAMEFINERY_AV2_STATS"] = str(av2_stats_path)
    if vvc_stats_path is not None:
        env = env or os.environ.copy()
        env["FRAMEFINERY_VVC_STATS"] = str(vvc_stats_path)

    observe_storage("before-encode")
    start = time.perf_counter()
    process = subprocess.run(
        command,
        cwd=REPO_ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    elapsed = time.perf_counter() - start
    log.write_text(f"$ {shlex.join(command)}\n\n{process.stdout}")
    observe_storage("after-encode")
    if process.returncode != 0:
        print(process.stdout, file=sys.stderr, end="")
        raise SystemExit(
            f"encode failed for {codec} {mode} {vector.filename}; see {relpath(log)}"
        )
    if source_before is not None:
        actual, preset = run_validation_set.encoder_settings(process.stdout, vector.name)
        expected = {"lossless": str(mode == "lossless").lower(), "gop": "-1",
                    "qp": "default" if mode == "lossless" else "24"}
        if codec == "vvc":
            expected.update({"fast-search": "lossless-speed", "profile": "auto"})
        if actual != expected or preset != "default":
            raise SystemExit(f"six-stream effective settings differ for {codec} {mode} {vector.name}; "
                             f"see {relpath(log)}")
    require_non_empty(output, "bitstream", vector.filename, log)
    reference_status = None
    pooled_psnr = None
    archive = None
    if args.write_recon:
        require_non_empty(recon, "reconstruction", vector.filename, log)
    if args.reference_mode != "off":
        original = None
        if mode == "lossless":
            original = vector if use_source_filter or (
                args.direct_source_files and vector.pattern == "source_file"
            ) else source_path
        try:
            visible, source_status = run_validation_set.validate_visible_reconstruction(vector, recon, original)
            expected_bytes = generate_test_vectors.raw_frame_len(visible) * visible.frames
            if recon.stat().st_size != expected_bytes:
                raise ValueError("reconstruction size differs from the visible output interval")
            if mode == "lossless" and (source_status is None or source_status[0] != "PASS"):
                raise ValueError(f"lossless source validation failed: {source_status}")
        except ValueError as error:
            raise SystemExit(f"matrix validation failed for {vector.filename}: {error}; see {relpath(log)}") from error
        reference_expectation = {}
        if bounded_reconstruction:
            pooled_psnr = checked_pooled_psnr(vector, source_path, recon, log)
            digest = pooled_psnr["reconstruction_sha256"]
            reference_expectation["expected_reconstruction"] = (expected_bytes, digest)
            if matrix_reconstruction.available_bytes(case_dir) < expected_bytes + matrix_reconstruction.RESERVE_BYTES:
                zstd = shutil.which("zstd")
                if zstd is None:
                    raise SystemExit("bounded six-stream reconstruction requires zstd on PATH")
                try:
                    archive = matrix_reconstruction.archive_for_reference(
                        recon, expected_bytes, digest, zstd, before_retire=observe_archive,
                    )
                    matrix_reconstruction.require_free(case_dir, expected_bytes)
                except (OSError, ValueError) as error:
                    raise SystemExit(f"matrix reconstruction archival failed: {error}; see {relpath(log)}") from error
        observe_storage("before-stock-decode")
        reference_status = run_validation_set.validate_reference_decode(
            argparse.Namespace(codec=codec, reference_mode=args.reference_mode),
            output, recon, reference_recon, log, visible, **reference_expectation,
        )
        observe_storage("after-stock-decode")
        if reference_status is None or reference_status[0] == "FAIL" or (
            args.reference_mode == "required" and reference_status[0] != "PASS"
        ):
            raise SystemExit(f"matrix reference validation failed: {reference_status}; see {relpath(log)}")
    psnr_all_mean = None if strict_six_stream else mean_psnr_all(process.stdout)
    if not strict_six_stream and psnr_all_mean is None:
        raise SystemExit(
            f"encoder did not emit PSNR for {codec} {mode} {vector.filename}; see {relpath(log)}"
        )

    fps = vector.frames / elapsed if elapsed > 0.0 else math.inf
    bitstream_size = output.stat().st_size
    bitstream_sha256 = sha256_file(output)
    if archive is not None:
        recon_sha256 = pooled_psnr["reconstruction_sha256"]
    else:
        recon_sha256 = sha256_file(recon) if args.write_recon else "n/a"
    source_fps = source_fps_value(vector.fps)
    duration_seconds = vector.frames / source_fps if source_fps is not None else None
    bitrate_kbps = (
        (bitstream_size * 8.0 / duration_seconds) / 1000.0
        if duration_seconds is not None and duration_seconds > 0.0
        else None
    )
    result = {
        "codec": codec,
        "mode": mode_label(codec, mode, args),
        "mode_key": mode,
        "vector": vector.name,
        "filename": vector.filename,
        "format": vector.fmt,
        "width": vector.width,
        "height": vector.height,
        "frames": vector.frames,
        "bytes": bitstream_size,
        "bitrate_kbps": bitrate_kbps,
        "source_fps": source_fps,
        "duration_seconds": duration_seconds,
        "seconds": elapsed,
        "fps": fps,
        "psnr_all_mean": psnr_all_mean,
        "bitstream_sha256": bitstream_sha256,
        "recon_sha256": recon_sha256,
        "reference_status": reference_status[0] if reference_status else None,
        "reference_sha256": (pooled_psnr["reconstruction_sha256"] if bounded_reconstruction else
                             sha256_file(reference_recon) if reference_recon.exists() else None),
        "log": str(relpath(log)),
    }
    if args.pooled_psnr:
        result["pooled_psnr"] = pooled_psnr or checked_pooled_psnr(vector, source_path, recon, log)
        if result["pooled_psnr"]["reconstruction_sha256"] != recon_sha256:
            raise SystemExit(f"reconstruction changed during pooled PSNR: {vector.filename}")
    if source_before is not None:
        source_after = source_path.stat()
        identity = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
        if any(getattr(source_after, key) != getattr(source_before, key) for key in identity):
            raise SystemExit(f"six-stream source changed: {vector.name}")
        if mode == "lossless" and result["pooled_psnr"]["source_samples_sha256"] != recon_sha256:
            raise SystemExit(f"six-stream lossless source and reconstruction differ: {vector.name}")
        result.update(source_path=str(source_path.resolve()), effective_settings=actual, preset=preset)
    if av2_stats_path is not None:
        require_non_empty(av2_stats_path, "AV2 stats", vector.filename, log)
        result["av2_stats"] = str(relpath(av2_stats_path))
    if vvc_stats_path is not None:
        require_non_empty(vvc_stats_path, "VVC stats", vector.filename, log)
        result["vvc_stats"] = str(relpath(vvc_stats_path))
    if bounded_reconstruction:
        allocation = [row["owned_allocated_bytes"] for row in storage_phases]
        result.update(
            reconstruction_bytes=expected_bytes,
            reference_bytes=reference_recon.stat().st_size,
            storage=dict(observations=str(relpath(storage_log)),
                         max_sampled_owned_allocated_bytes=None if None in allocation else max(allocation),
                         max_sampled_owned_logical_bytes=max(row["owned_logical_bytes"] for row in storage_phases),
                         min_sampled_filesystem_free_bytes=min(row["filesystem_free_bytes"] for row in storage_phases)),
        )
        matrix_reconstruction.write_receipt(case_dir / f"{stem}.accepted.json", result)
    cleanup_success_artifacts(args, output, recon)
    if args.reference_mode != "off" and args.cleanup_recon:
        reference_recon.unlink(missing_ok=True)
    if archive is not None:
        archive.unlink()
        matrix_reconstruction.sync_directory(archive.parent)
    return result


def checked_pooled_psnr(vector, source_path, recon, log):
    try:
        return measure_pooled_psnr(vector, source_path, recon)
    except (OSError, ValueError) as error:
        raise SystemExit(f"pooled PSNR failed for {vector.filename}: {error}; see {relpath(log)}") from error


def codec_stats_path_for_case(
    codec: str,
    mode: str,
    stem: str,
    args: argparse.Namespace,
    stats_codec: str,
) -> Path | None:
    if codec != stats_codec:
        return None
    stats_dir = getattr(args, f"{stats_codec}_stats_dir")
    if stats_dir is None:
        return None
    stats_dir = stats_dir.resolve()
    stats_dir.mkdir(parents=True, exist_ok=True)
    return stats_dir / f"{stats_codec}_{mode}_{stem}.jsonl"


def source_path_for_vector(
    vector_set: generate_test_vectors.TestVectorSet,
    vector: generate_test_vectors.TestVector,
    args: argparse.Namespace,
    generated_source_cache: dict[tuple[Any, ...], Path],
    *,
    scratch_vector_dir: Path | None = None,
) -> Path:
    if args.direct_source_files and vector.pattern == "source_file" and vector.source_path:
        return source_file_path(vector)
    cache_key = source_cache_key(vector)
    if cache_key in generated_source_cache and generated_source_cache[cache_key].exists():
        return generated_source_cache[cache_key]
    path = (scratch_vector_dir or args.vector_dir) / vector.filename
    generated_source_cache[cache_key] = path
    try:
        generate_test_vectors.write_vector_file(vector, vector_set.sources, path)
    except BaseException:
        cleanup_vector_artifact(args, path)
        generated_source_cache.pop(cache_key, None)
        raise
    return path


def source_cache_key(vector: generate_test_vectors.TestVector) -> tuple[Any, ...]:
    return (
        vector.filename,
        vector.width,
        vector.height,
        vector.frames,
        vector.fmt,
        vector.fps,
        vector.pattern,
        vector.source_path,
        tuple(vector.filters),
    )


def should_use_source_filter(vector: generate_test_vectors.TestVector) -> bool:
    return vector.source_path is None and vector.pattern in CLI_SOURCE_FILTER_PATTERNS


def append_vector_filters(command: list[str], vector: generate_test_vectors.TestVector) -> None:
    for filter_spec in vector.filters:
        command.extend(["--filter", filter_spec])


def source_file_path(vector: generate_test_vectors.TestVector) -> Path:
    assert vector.source_path is not None
    return generate_test_vectors.resolve_manifest_path(vector.source_path, vector.name)


def cleanup_recon_artifact(args: argparse.Namespace, recon: Path) -> None:
    if args.write_recon and args.cleanup_recon:
        recon.unlink(missing_ok=True)


def cleanup_success_artifacts(args: argparse.Namespace, output: Path, recon: Path) -> None:
    if args.cleanup_output:
        output.unlink(missing_ok=True)
    cleanup_recon_artifact(args, recon)


def cleanup_vector_artifact(args: argparse.Namespace, path: Path | None) -> None:
    if args.cleanup_vectors and path is not None:
        if generate_test_vectors.is_persistent_generated_source_path(path):
            print(f"  preserved persistent source vector: {relpath(path)}", flush=True)
            return
        path.unlink(missing_ok=True)


def cleanup_cached_vector_artifacts(
    args: argparse.Namespace,
    generated_source_cache: dict[tuple[Any, ...], Path],
) -> None:
    for path in generated_source_cache.values():
        cleanup_vector_artifact(args, path)


def measure_pooled_psnr(vector: generate_test_vectors.TestVector, source_path: Path,
                        recon_path: Path) -> dict[str, Any]:
    """Compare aligned decoded sample buffers without rounding per-frame measurements."""
    pixels = vector.width * vector.height
    packed = vector.fmt == "rgb24"
    if vector.fmt in ("gbrp8", "rgb24"):
        labels = ("r", "g", "b") if packed else ("g", "b", "r")
        sizes = (pixels, pixels, pixels)
        depth = 8
    else:
        labels = ("y", "u", "v")
        depth = generate_test_vectors.yuv_bit_depth(vector.fmt)
        _, (cw, ch) = generate_test_vectors.planar_yuv_plane_sizes(vector.width, vector.height, vector.fmt)
        sizes = (pixels, cw * ch, cw * ch)
    width_bytes = generate_test_vectors.bytes_per_sample(depth)
    frame_bytes = sum(sizes) * width_bytes
    if min(sizes) <= 0 or vector.frames <= 0 or frame_bytes != generate_test_vectors.raw_frame_len(vector):
        raise ValueError("invalid geometry or empty interval")
    if recon_path.stat().st_size != frame_bytes * vector.frames:
        raise ValueError("reconstruction length differs from the requested interval")

    peak = (1 << depth) - 1
    totals = [0, 0, 0]
    source_hash, recon_hash = hashlib.sha256(), hashlib.sha256()
    y4m = source_path.suffix.lower() == ".y4m"
    with source_path.open("rb") as source, recon_path.open("rb") as recon:
        if y4m:
            header = source.readline(65537)
            if not header.endswith(b"\n"):
                raise ValueError("invalid or oversized Y4M header")
            metadata = generate_test_vectors.parse_y4m_metadata(header.decode("ascii").strip(), vector.name)
            generate_test_vectors.validate_y4m_header(vector, metadata)
        for ordinal in range(1, vector.frames + 1):
            if y4m:
                header = source.readline(65537)
                if not header.endswith(b"\n") or not (header == b"FRAME\n" or header.startswith(b"FRAME ")):
                    raise ValueError(f"missing or invalid Y4M frame marker at frame {ordinal}")
            first, second = source.read(frame_bytes), recon.read(frame_bytes)
            if len(first) != frame_bytes or len(second) != frame_bytes:
                raise ValueError(f"truncated source or reconstruction at frame {ordinal}")
            source_hash.update(first)
            recon_hash.update(second)
            start = 0
            for index, size in enumerate(sizes):
                end = start + size * width_bytes
                if packed:
                    src, rec = first[index::3], second[index::3]
                else:
                    src, rec = first[start:end], second[start:end]
                totals[index] += exact_sample_sse(src, rec, width_bytes, peak)
                start = end
        if recon.read(1):
            raise ValueError("reconstruction contains extra samples")

    def metric(sse, count):
        return {"sse": sse, "samples": count,
                "psnr_db": 10 * math.log10(peak * peak * count / sse) if sse else "inf"}

    counts = tuple(size * vector.frames for size in sizes)
    return {
        "version": "framefinery-pooled-sequence-psnr/v1",
        "frames": vector.frames,
        "bit_depth": depth,
        "source_samples_sha256": source_hash.hexdigest(),
        "reconstruction_sha256": recon_hash.hexdigest(),
        "planes": {label: metric(sse, count) for label, sse, count in zip(labels, totals, counts, strict=True)},
        "all": metric(sum(totals), sum(counts)),
    }


def exact_sample_sse(source: bytes, recon: bytes, width_bytes: int, peak: int) -> int:
    if width_bytes == 1:
        if source == recon:
            return 0
        return sum((first - second) ** 2 for first, second in zip(source, recon, strict=True))
    first, second = array("H"), array("H")
    for samples, data in ((first, source), (second, recon)):
        samples.frombytes(data)
        if sys.byteorder == "big":
            samples.byteswap()
        if max(samples) > peak:
            raise ValueError("sample exceeds the declared bit depth")
    if first == second:
        return 0
    return sum((src - rec) ** 2 for src, rec in zip(first, second, strict=True))


def mean_psnr_all(output: str) -> float | None:
    values = []
    for match in PSNR_ALL_RE.finditer(output):
        value = match.group(1)
        if value == "inf":
            values.append(math.inf)
        else:
            values.append(float(value))
    if not values:
        return None
    if any(math.isinf(value) for value in values):
        finite_values = [value for value in values if math.isfinite(value)]
        if finite_values:
            return sum(finite_values) / len(finite_values)
        return math.inf
    return sum(values) / len(values)


def load_baseline(path: Path | None) -> dict[tuple[str, str, str], dict[str, Any]]:
    if path is None:
        return {}
    report = json.loads(path.read_text())
    return {
        (row["codec"], row["mode_key"], row["filename"]): row
        for row in report.get("results", [])
    }


def apply_baseline_delta(
    result: dict[str, Any],
    baseline: dict[tuple[str, str, str], dict[str, Any]],
) -> None:
    previous = baseline.get((result["codec"], result["mode_key"], result["filename"]))
    if previous is None:
        return
    result["baseline_bytes"] = previous["bytes"]
    result["baseline_fps"] = previous["fps"]
    result["delta_bytes"] = result["bytes"] - previous["bytes"]
    result["delta_fps"] = result["fps"] - previous["fps"]
    previous_psnr = previous.get("psnr_all_mean")
    current_psnr = result.get("psnr_all_mean")
    projection = project_metric_tradeoff(
        baseline_bytes=previous["bytes"],
        current_bytes=result["bytes"],
        baseline_psnr=previous_psnr,
        current_psnr=current_psnr,
        baseline_fps=previous["fps"],
        current_fps=result["fps"],
    )
    if projection is None:
        return
    result.update(projection)


def project_metric_tradeoff(
    *,
    baseline_bytes: int | float | None,
    current_bytes: int | float | None,
    baseline_psnr: float | None,
    current_psnr: float | None,
    baseline_fps: float | None,
    current_fps: float | None,
) -> dict[str, Any] | None:
    return encode_tradeoff.project_metric_tradeoff(
        baseline_bytes=baseline_bytes,
        current_bytes=current_bytes,
        baseline_psnr=baseline_psnr,
        current_psnr=current_psnr,
        baseline_fps=baseline_fps,
        current_fps=current_fps,
    )


def projected_tradeoff_score(result: dict[str, Any]) -> float | None:
    """Return the weighted scalar score for already-computed metric deltas."""
    return encode_tradeoff.projected_tradeoff_score(result)


def classify_tradeoff_result(result: dict[str, Any]) -> str:
    return encode_tradeoff.classify_tradeoff_result(result)


def apply_av2_parity_gaps(results: list[dict[str, Any]]) -> None:
    av2_rows = {
        (row["mode_key"], row["filename"]): row
        for row in results
        if row["codec"] == "av2"
    }
    for row in results:
        if row["codec"] != "vvc":
            continue
        av2 = av2_rows.get((row["mode_key"], row["filename"]))
        if av2 is None:
            continue
        if av2["bytes"] > 0:
            byte_ratio = row["bytes"] / av2["bytes"]
            row["av2_byte_ratio"] = byte_ratio
            row["av2_byte_delta_pct"] = (byte_ratio - 1.0) * 100.0
        if av2["fps"] > 0.0:
            row["av2_fps_ratio"] = row["fps"] / av2["fps"]
        av2_psnr = av2.get("psnr_all_mean")
        row_psnr = row.get("psnr_all_mean")
        if av2_psnr is not None and row_psnr is not None:
            if math.isfinite(av2_psnr) and math.isfinite(row_psnr):
                row["av2_psnr_delta"] = row_psnr - av2_psnr


def markdown_report(report: dict[str, Any], skipped: int) -> str:
    lines = [
        f"# Encode Matrix: {report['run_name']}",
        "",
        f"- Set: `{report['set']}`",
        f"- AV2 GOP: `{report.get('av2_gop', legacy_gop(report.get('av2_predictive', True)))}`",
        f"- VVC GOP: `{report.get('vvc_gop', legacy_gop(report.get('vvc_predictive', True)))}`",
        f"- AV2 lossy QP: `{report['av2_lossy_qp']}`",
        f"- VVC lossy QP: `{report['vvc_lossy_qp']}`",
        f"- VVC fast search: `{report.get('vvc_fast_search', 'off')}`",
        f"- Write recon: `{report.get('write_recon', True)}`",
        f"- Cleanup recon: `{report.get('cleanup_recon', False)}`",
        f"- Cleanup output: `{report.get('cleanup_output', False)}`",
        f"- Cleanup vectors: `{report.get('cleanup_vectors', False)}`",
        f"- Skipped combinations: `{skipped}`",
        "",
    ]
    if report.get("timing_scope") == "framefinery.matrix.cli-wall/v1":
        lines.extend([
            "- Timing: CLI wall seconds and derived FPS, including process setup, CLI I/O and CLI PSNR.",
            "  Vector preparation and post-run reference decode, pooled PSNR and reporting occur outside this interval.",
            "",
        ])
    if report.get("timing_scope") == "framefinery.matrix.cli-wall-no-psnr/v1":
        lines.extend([
            "- Timing: CLI wall seconds and derived FPS with reconstruction output and no CLI PSNR.",
            "  Vector preparation precedes that command. Stock decoding, pooled PSNR and reporting follow it.",
            "",
        ])
    lines.extend(tradeoff_scale_rows(report["results"]))
    lines.extend(av2_vvc_aggregate_rows(report["results"]))
    lines.extend(
        [
            "",
            "| Codec | Mode | Vector | Format | Frames | Bytes | Bitrate kb/s | FPS | PSNR mean | Delta bytes | Delta FPS | Delta PSNR | Tradeoff | AV2 FPS | AV2 bytes | AV2 PSNR | Log |",
            "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---|---:|---:|---:|---|",
        ]
    )
    for row in report["results"]:
        lines.append(
            "| {codec} | {mode} | {vector} | {format} | {frames} | {bytes} | {bitrate} | {fps:.2f} | "
            "{psnr} | {delta_bytes} | {delta_fps} | {delta_psnr} | {tradeoff} | "
            "{av2_fps} | {av2_bytes} | {av2_psnr} | {log} |".format(
                codec=row["codec"],
                mode=row["mode"],
                vector=row["vector"],
                format=row["format"],
                frames=row["frames"],
                bytes=row["bytes"],
                bitrate=format_optional_one_decimal(row.get("bitrate_kbps")),
                fps=row["fps"],
                psnr=format_optional_float(row.get("psnr_all_mean")),
                delta_bytes=format_optional_int(row.get("delta_bytes")),
                delta_fps=format_optional_delta_float(row.get("delta_fps")),
                delta_psnr=format_optional_delta_float(row.get("delta_psnr_all_mean")),
                tradeoff=format_tradeoff(row),
                av2_fps=format_optional_ratio(row.get("av2_fps_ratio")),
                av2_bytes=format_optional_percent(row.get("av2_byte_delta_pct")),
                av2_psnr=format_optional_delta_float(row.get("av2_psnr_delta")),
                log=row["log"],
            )
        )
    lines.extend(total_rows(report["results"]))
    return "\n".join(lines)


def av2_vvc_aggregate_rows(results: list[dict[str, Any]]) -> list[str]:
    lines = [
        "",
        "## AV2/VVC Aggregate",
        "",
        "| Mode | AV2 bytes | VVC bytes | VVC bytes vs AV2 | AV2 FPS | VVC FPS | VVC FPS / AV2 | AV2 PSNR | VVC PSNR | VVC PSNR - AV2 |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    rows = 0
    for mode_key in ("lossless", "lossy"):
        av2 = aggregate_codec_mode(results, "av2", mode_key)
        vvc = aggregate_codec_mode(results, "vvc", mode_key)
        if av2 is None or vvc is None:
            continue
        rows += 1
        psnr_delta = None
        if finite_number(av2["psnr"]) and finite_number(vvc["psnr"]):
            psnr_delta = vvc["psnr"] - av2["psnr"]
        lines.append(
            "| {mode} | {av2_bytes} | {vvc_bytes} | {byte_delta} | "
            "{av2_fps:.2f} | {vvc_fps:.2f} | {fps_ratio} | "
            "{av2_psnr} | {vvc_psnr} | {psnr_delta} |".format(
                mode=mode_key,
                av2_bytes=int(av2["bytes"]),
                vvc_bytes=int(vvc["bytes"]),
                byte_delta=format_optional_percent(
                    (vvc["bytes"] / av2["bytes"] - 1.0) * 100.0
                    if av2["bytes"] > 0.0
                    else None
                ),
                av2_fps=av2["fps"],
                vvc_fps=vvc["fps"],
                fps_ratio=format_optional_ratio(
                    vvc["fps"] / av2["fps"] if av2["fps"] > 0.0 else None
                ),
                av2_psnr=format_optional_float(av2["psnr"]),
                vvc_psnr=format_optional_float(vvc["psnr"]),
                psnr_delta=format_optional_delta_float(psnr_delta),
            )
        )
    return lines if rows else []


def aggregate_codec_mode(
    results: list[dict[str, Any]], codec: str, mode_key: str
) -> dict[str, float] | None:
    rows = [
        row
        for row in results
        if row["codec"] == codec and row["mode_key"] == mode_key
    ]
    if not rows:
        return None
    frames = sum(row["frames"] for row in rows)
    seconds = sum(row["seconds"] for row in rows)
    return {
        "bytes": float(sum(row["bytes"] for row in rows)),
        "fps": frames / seconds if seconds > 0.0 else math.inf,
        "psnr": aggregate_psnr(row.get("psnr_all_mean") for row in rows),
    }


def aggregate_psnr(values: Any) -> float | None:
    values = [value for value in values if value is not None]
    if not values:
        return None
    finite = [value for value in values if math.isfinite(value)]
    if finite:
        return sum(finite) / len(finite)
    if all(math.isinf(value) for value in values):
        return math.inf
    return None


def total_rows(results: list[dict[str, Any]]) -> list[str]:
    totals: dict[tuple[str, str], dict[str, float]] = {}
    for row in results:
        key = (row["codec"], row["mode"])
        total = totals.setdefault(
            key,
            {"frames": 0.0, "bytes": 0.0, "seconds": 0.0, "duration_seconds": 0.0},
        )
        total["frames"] += row["frames"]
        total["bytes"] += row["bytes"]
        total["seconds"] += row["seconds"]
        if row.get("duration_seconds") is not None:
            total["duration_seconds"] += row["duration_seconds"]
    if not totals:
        return []
    lines = [
        "",
        "## Totals",
        "",
        "| Codec | Mode | Frames | Bytes | Bitrate kb/s | FPS |",
        "|---|---|---:|---:|---:|---:|",
    ]
    for (codec, mode), total in sorted(totals.items()):
        fps = total["frames"] / total["seconds"] if total["seconds"] > 0.0 else math.inf
        bitrate = (
            (total["bytes"] * 8.0 / total["duration_seconds"]) / 1000.0
            if total["duration_seconds"] > 0.0
            else None
        )
        lines.append(
            f"| {codec} | {mode} | {int(total['frames'])} | {int(total['bytes'])} | "
            f"{format_optional_one_decimal(bitrate)} | {fps:.2f} |"
        )
    return lines


def tradeoff_scale_rows(results: list[dict[str, Any]]) -> list[str]:
    scored = [row for row in results if "tradeoff_score" in row]
    if not scored:
        return []
    lines = [
        "## Tradeoff Scale",
        "",
        "Higher is better. Score = "
        f"{TRADEOFF_FPS_LOG2_WEIGHT:g}*log2(FPS ratio) + "
        f"{TRADEOFF_BYTES_LOG2_WEIGHT:g}*log2(baseline bytes / current bytes) + "
        f"{TRADEOFF_PSNR_DB_WEIGHT:g}*PSNR dB delta.",
        "Status is `accept` for clear aggregate wins, `watch` for useful wins with local bitrate/PSNR concerns or timing noise, and `regress` for changes that need more work.",
        "",
        "| Codec | Mode | Rows | Average score | Status | Accept | Watch | Regress | Hard regressions |",
        "|---|---|---:|---:|---|---:|---:|---:|---:|",
    ]
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in scored:
        key = (row["codec"], row["mode"])
        groups.setdefault(key, []).append(row)
    for (codec, mode), rows_for_group in sorted(groups.items()):
        summary = encode_tradeoff.aggregate_tradeoff_summary(rows_for_group)
        if summary is None:
            continue
        lines.append(
            f"| {codec} | {mode} | {summary['rows']} | "
            f"{summary['average_score']:+.1f} | {summary['tradeoff_status']} | "
            f"{summary['accept']} | {summary['watch']} | {summary['regress']} | "
            f"{summary['hard_regressions']} |"
        )
    return lines


def tradeoff_regression_summaries(
    results: list[dict[str, Any]],
) -> list[tuple[str, str, dict[str, Any]]]:
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for row in results:
        if "tradeoff_score" not in row:
            continue
        key = (row["codec"], row["mode"])
        groups.setdefault(key, []).append(row)

    regressions = []
    for (codec, mode), rows_for_group in sorted(groups.items()):
        summary = encode_tradeoff.aggregate_tradeoff_summary(rows_for_group)
        if summary is None:
            continue
        if summary["tradeoff_status"] == TRADEOFF_REGRESS_STATUS:
            regressions.append((codec, mode, summary))
    return regressions


def tradeoff_gate_status(results: list[dict[str, Any]], fail_on_regress: bool) -> int:
    if not fail_on_regress:
        return 0
    regressions = tradeoff_regression_summaries(results)
    if not regressions:
        return 0
    print("tradeoff gate failed:", file=sys.stderr)
    for codec, mode, summary in regressions:
        print(
            "  {codec} {mode}: average_score={score:+.1f} "
            "rows={rows} regress={regress} hard_regressions={hard}".format(
                codec=codec,
                mode=mode,
                score=summary["average_score"],
                rows=summary["rows"],
                regress=summary["regress"],
                hard=summary["hard_regressions"],
            ),
            file=sys.stderr,
        )
    return 1


def mode_label(codec: str, mode: str, args: argparse.Namespace) -> str:
    if codec == "av2":
        gop = f"+gop={args.av2_gop}"
        if mode == "lossy":
            return f"qp={args.av2_lossy_qp}{gop}"
        return f"lossless{gop}"
    if codec == "vvc" and args.vvc_fast_search != "off":
        gop = f"+gop={args.vvc_gop}"
        if mode == "lossy":
            return f"qp={args.vvc_lossy_qp}{gop}+fast={args.vvc_fast_search}"
        return f"lossless{gop}+fast={args.vvc_fast_search}"
    if codec == "vvc" and mode == "lossy":
        return f"qp={args.vvc_lossy_qp}+gop={args.vvc_gop}"
    return mode


def legacy_gop(predictive: bool) -> int:
    return -1 if predictive else 0


def codec_extension(codec: str) -> str:
    return {"av2": "obu", "vvc": "vvc"}.get(codec, codec)


def raw_extension(vector: generate_test_vectors.TestVector) -> str:
    return "rgb" if vector.fmt in {"gbrp8", "rgb24"} else "yuv"


def source_fps_value(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        return float(Fraction(value))
    except ValueError:
        return None


def require_non_empty(path: Path, label: str, vector_name: str, log: Path) -> None:
    if not path.exists() or path.stat().st_size == 0:
        raise SystemExit(f"{label} missing or empty for {vector_name}; see {relpath(log)}")


def required_decoder_pins(codecs: list[str] | tuple[str, ...]) -> dict:
    manifests = reference_tools.load_manifests(reference_tools.DEFAULT_MANIFEST_DIR)
    pins = {}
    for codec in codecs:
        selected = reference_tools.resolve_tool(manifests[codec], "decoder", no_build=True)
        executable = shutil.which(selected)
        if executable is None:
            raise ValueError(f"required {codec} decoder is unavailable: {selected}")
        path = Path(executable).absolute()
        pins[codec] = {"path": str(path), "sha256": sha256_file(path)}
    return pins


def reference_environment(pins: dict) -> dict[str, str]:
    names = {"av2": "FRAMEFINERY_AV2_DECODER", "vvc": "FRAMEFINERY_VTM_DECODER"}
    return {names[codec]: pin["path"] for codec, pin in pins.items()}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def parse_qp(value: str) -> int:
    try:
        qp = int(value, 10)
    except ValueError as err:
        raise argparse.ArgumentTypeError(
            f"QP expects an integer from 1 through 255, got '{value}'"
        ) from err
    if not (1 <= qp <= 255):
        raise argparse.ArgumentTypeError(
            f"QP expects an integer from 1 through 255, got '{value}'"
        )
    return qp


def parse_gop(value: str) -> int:
    try:
        gop = int(value, 10)
    except ValueError as err:
        raise argparse.ArgumentTypeError(
            f"GOP expects an integer from -1 through 65535, got '{value}'"
        ) from err
    if not (-1 <= gop <= 65535):
        raise argparse.ArgumentTypeError(
            f"GOP expects an integer from -1 through 65535, got '{value}'"
        )
    return gop


def parse_positive_int(value: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got '{value}'") from err
    if parsed <= 0:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got '{value}'")
    return parsed


def delta_label(result: dict[str, Any]) -> str:
    parts = []
    if "delta_bytes" in result:
        parts.append(f"bytes_delta={result['delta_bytes']:+d}")
    if "delta_fps" in result:
        parts.append(f"fps_delta={result['delta_fps']:+.2f}")
    if "tradeoff_score" in result:
        parts.append(
            "score={score:+.1f}:{status}".format(
                score=result["tradeoff_score"],
                status=result.get("tradeoff_status", "n/a"),
            )
        )
    return " " + " ".join(parts) if parts else ""


def format_optional_float(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float) and math.isinf(value):
        return "inf"
    return f"{value:.3f}"


def format_optional_one_decimal(value: Any) -> str:
    if value is None:
        return "n/a"
    if isinstance(value, float) and math.isinf(value):
        return "inf"
    return f"{value:.1f}"


def format_optional_delta_float(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{value:+.2f}"


def format_optional_int(value: Any) -> str:
    if value is None:
        return "n/a"
    return f"{value:+d}"


def format_optional_ratio(value: Any) -> str:
    if not finite_number(value):
        return "n/a"
    return f"{value:.2f}x"


def format_optional_percent(value: Any) -> str:
    if not finite_number(value):
        return "n/a"
    return f"{value:+.1f}%"


def format_tradeoff(row: dict[str, Any]) -> str:
    score = row.get("tradeoff_score")
    if not finite_number(score):
        return "n/a"
    return "{score:+.1f} {status}".format(
        score=score,
        status=row.get("tradeoff_status", "n/a"),
    )


def finite_positive(value: Any) -> bool:
    return finite_number(value) and value > 0.0


def finite_number(value: Any) -> bool:
    return isinstance(value, (float, int)) and math.isfinite(value)


def relpath(path: Path) -> Path:
    try:
        return path.resolve().relative_to(REPO_ROOT)
    except ValueError:
        return path


if __name__ == "__main__":
    raise SystemExit(main())
