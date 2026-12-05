#!/usr/bin/env python3
"""Run a generated vector set through the FrameFinery CLI encoder."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass, replace
from pathlib import Path

import generate_test_vectors


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_VECTOR_DIR = REPO_ROOT / "verification" / "generated" / "test_vectors"
DEFAULT_ENCODED_DIR = REPO_ROOT / "verification" / "generated" / "encoded"
DEFAULT_RECON_DIR = REPO_ROOT / "verification" / "generated" / "recon"
DEFAULT_LOG_DIR = REPO_ROOT / "verification" / "generated" / "validation_logs"
REFERENCE_TOOLS = REPO_ROOT / "scripts" / "reference_tools.py"


@dataclass(frozen=True)
class ValidationResult:
    vector_name: str
    output: Path
    recon: Path
    reference_recon: Path | None
    log: Path
    status: str
    reason: str
    bytes_written: int | None
    sha256: str
    recon_sha256: str
    reference_sha256: str
    aom_case: dict | None = None


@dataclass(frozen=True)
class FileCase:
    vector: generate_test_vectors.TestVector
    path: Path
    cleanup_path: Path | None


@dataclass(frozen=True)
class PixelTransform:
    width: int
    height: int
    crop_origin: tuple[int, int] | None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("set", nargs="?", default="smoke", help="test vector set name")
    parser.add_argument("--codec", required=True, help="codec name accepted by ff encode")
    parser.add_argument("--ff", type=Path, default=REPO_ROOT / "ff")
    parser.add_argument("--set-dir", type=Path, default=generate_test_vectors.DEFAULT_SET_DIR)
    parser.add_argument("--vector-dir", type=Path, default=DEFAULT_VECTOR_DIR)
    parser.add_argument("--encoded-dir", type=Path, default=DEFAULT_ENCODED_DIR)
    parser.add_argument("--recon-dir", type=Path, default=DEFAULT_RECON_DIR)
    parser.add_argument("--log-dir", type=Path, default=DEFAULT_LOG_DIR)
    parser.add_argument("--limit", type=int, default=0, help="run only the first N vectors")
    parser.add_argument(
        "--offset", type=int, default=0, help="skip this many vectors before applying --limit"
    )
    parser.add_argument(
        "--reference-mode",
        choices=("auto", "required", "off"),
        default="required",
        help="decode and compare with reference tools when available",
    )
    parser.add_argument(
        "--setting",
        action="append",
        default=[],
        help="extra --set key[=value]; qp=<1..255> treats manifest lossless rows as lossy",
    )
    parser.add_argument(
        "--force-lossy",
        action="store_true",
        help="do not pass --set lossless even when the manifest row is lossless",
    )
    parser.add_argument(
        "--force-lossless",
        action="store_true",
        help="pass --set lossless and enable source comparison for every row without qp",
    )
    parser.add_argument(
        "--source-filters",
        action="store_true",
        help="run manifest patterns directly through --filter pattern=... without input files",
    )
    parser.add_argument(
        "--direct-source-files",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="feed source_file rows directly instead of materializing raw clips",
    )
    parser.add_argument(
        "--frames",
        type=parse_positive_int,
        default=0,
        help="override each vector's manifest frame count",
    )
    parser.add_argument(
        "--cleanup-recon",
        action="store_true",
        help="delete successful internal/reference reconstruction artifacts after validation",
    )
    parser.add_argument(
        "--cleanup-output",
        action="store_true",
        help="delete successful encoded bitstreams after validation metrics/checksums are collected",
    )
    parser.add_argument(
        "--cleanup-vectors",
        action="store_true",
        help="delete generated raw source vectors after each case; direct source_file inputs are never removed",
    )
    parser.add_argument("--stop-on-fail", action="store_true")
    args = parser.parse_args()
    args.qp_setting = qp_setting(args.setting)
    args.frames = args.frames or None
    if args.force_lossy and args.force_lossless:
        parser.error("--force-lossy and --force-lossless are mutually exclusive")
    if args.force_lossless and args.qp_setting is not None:
        parser.error("--force-lossless cannot be combined with qp=<1..255>")
    if args.qp_setting is not None and args.codec.lower() not in ("av2", "vvc"):
        parser.error("qp is currently supported for AV2 and VVC validation only")

    if not args.ff.exists():
        print(f"error: missing CLI binary: {args.ff}; run 'make build' first", file=sys.stderr)
        return 2
    args.ff = args.ff.resolve()

    vector_set = load_vector_set(args.set, args.set_dir)
    if args.source_filters:
        cases = [
            FileCase(override_vector_frames(vector, args.frames), Path(), None)
            for vector in vector_set.vectors
        ]
    else:
        cases = file_cases(vector_set, args)
    skipped_by_codec = [
        case.vector for case in cases if not vector_enabled_for_codec(case.vector, args.codec)
    ]
    cases = [
        case for case in cases if vector_enabled_for_codec(case.vector, args.codec)
    ]
    if args.offset < 0:
        parser.error("--offset must be non-negative")
    if args.limit < 0:
        parser.error("--limit must be non-negative")
    cases = cases[args.offset :]
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("error: validation selected no cases", file=sys.stderr)
        return 2
    if skipped_by_codec:
        print(
            f"Skipped {len(skipped_by_codec)} vector(s) not enabled for codec {args.codec}",
            flush=True,
        )

    args.aom_receipt = os.environ.get("FRAMEFINERY_AOM_RECEIPT") if args.set == "release-aomctc" else None
    if args.aom_receipt:
        from benchmark_encode_matrix import required_decoder_pins

        if args.reference_mode != "required" or not args.direct_source_files or args.source_filters:
            parser.error("structured AOM evidence requires direct source files and required decoding")
        decoder = required_decoder_pins((args.codec,))[args.codec]
        binary_sha = sha256_file(args.ff)

    results: list[ValidationResult] = []
    for index, case in enumerate(cases, start=1):
        vector = case.vector
        vector_path = case.path
        name = vector.filename if args.source_filters else vector.name
        print(f"[{index:03d}/{len(cases):03d}] {name}", flush=True)
        try:
            if args.source_filters:
                result = run_source_case(vector, args)
            else:
                if case.cleanup_path is not None:
                    materialize_vector(vector_set, vector, args.vector_dir)
                result = run_file_case(vector, vector_path, args)
        finally:
            cleanup_vector_artifact(args, case.cleanup_path)
        results.append(result)
        size = "n/a" if result.bytes_written is None else str(result.bytes_written)
        print(f"  {result.status}: {result.reason} ({size} byte(s))", flush=True)
        if result.status != "PASS" and args.stop_on_fail:
            break

    print()
    print(f"FrameFinery media validation set: {args.set} ({args.codec})")
    print("| # | vector | result | bytes | sha256 | recon_sha256 | reference_sha256 | reason | log |")
    print("|---:|---|---|---:|---|---|---|---|---|")
    for index, result in enumerate(results, start=1):
        print(
            f"| {index} | {result.vector_name} | {result.status} | "
            f"{result.bytes_written if result.bytes_written is not None else 'n/a'} | "
            f"{result.sha256} | {result.recon_sha256} | {result.reference_sha256} | "
            f"{markdown_escape(result.reason)} | {relpath(result.log)} |"
        )

    failed = [result for result in results if result.status != "PASS"]
    if failed:
        print(f"\nFAIL: {len(failed)} of {len(results)} validation case(s) failed", file=sys.stderr)
        return 1
    if args.aom_receipt:
        if decoder != required_decoder_pins((args.codec,))[args.codec] or sha256_file(args.ff) != binary_sha:
            raise ValueError("AOM executable or decoder changed during validation")
        if any(result.aom_case is None for result in results):
            raise ValueError("missing structured AOM evidence")
        with Path(args.aom_receipt).open("x") as handle:
            json.dump(dict(version="framefinery-aom-evidence/v1", codec=args.codec,
                           mode="lossy" if args.force_lossy else "lossless", ff_sha256=binary_sha,
                           decoder=decoder, cases=[result.aom_case for result in results]), handle, indent=2)
            handle.write("\n")
    print(f"\nOK: {len(results)} validation case(s) passed")
    return 0


def load_vector_set(set_name: str, set_dir: Path) -> generate_test_vectors.TestVectorSet:
    sets = generate_test_vectors.vector_sets(set_dir)
    if set_name not in sets:
        choices = ", ".join(sorted(sets)) or "<none>"
        raise ValueError(f"unknown test vector set '{set_name}'; choices: {choices}")
    return sets[set_name]


def vector_enabled_for_codec(vector: generate_test_vectors.TestVector, codec: str) -> bool:
    return vector.codecs is None or codec.lower() in vector.codecs


def override_vector_frames(
    vector: generate_test_vectors.TestVector, frames: int | None
) -> generate_test_vectors.TestVector:
    if frames is None or frames == vector.frames:
        return vector
    return generate_test_vectors.TestVector(
        name=vector.name,
        width=vector.width,
        height=vector.height,
        frames=frames,
        fmt=vector.fmt,
        pattern=vector.pattern,
        fps=vector.fps,
        source_path=vector.source_path,
        source=vector.source,
        crop_x=vector.crop_x,
        crop_y=vector.crop_y,
        lossless=vector.lossless,
        codecs=vector.codecs,
        filters=vector.filters,
    )


def file_cases(
    vector_set: generate_test_vectors.TestVectorSet,
    args: argparse.Namespace,
) -> list[FileCase]:
    cases = []
    for original in vector_set.vectors:
        vector = override_vector_frames(original, args.frames)
        if args.direct_source_files and vector.pattern == "source_file" and vector.source_path:
            cases.append(FileCase(vector, source_file_path(vector), None))
        else:
            path = args.vector_dir / vector.filename
            cases.append(FileCase(vector, path, path))
    return cases


def source_file_path(vector: generate_test_vectors.TestVector) -> Path:
    assert vector.source_path is not None
    return generate_test_vectors.resolve_manifest_path(vector.source_path, vector.name)


def materialize_vector(
    vector_set: generate_test_vectors.TestVectorSet,
    vector: generate_test_vectors.TestVector,
    vector_dir: Path,
) -> Path:
    path = vector_dir / vector.filename
    generate_test_vectors.write_vector_file(vector, vector_set.sources, path)
    return path


def run_file_case(
    vector: generate_test_vectors.TestVector, vector_path: Path, args: argparse.Namespace
) -> ValidationResult:
    output, recon, reference_recon, log = case_paths(vector_path.stem, args)
    command = [
        str(args.ff),
        "encode",
        str(vector_path),
        "--video",
        f"{vector.width}x{vector.height}:{vector.fmt}",
        "--frames",
        str(vector.frames),
    ]
    if vector.fps is not None:
        command.extend(["--fps", vector.fps])
    append_vector_filters(command, vector)
    command.extend(
        [
            "--encode",
            f"{args.codec}:{output}",
            "--recon",
            str(recon),
        ]
    )
    if effective_lossless(vector, args):
        command.extend(["--set", "lossless"])
    return run_command(
        vector_path.name,
        output,
        recon,
        reference_recon,
        log,
        command,
        args,
        vector,
        lossless_source=lossless_source(vector, vector_path, args),
    )


def run_source_case(vector: generate_test_vectors.TestVector, args: argparse.Namespace) -> ValidationResult:
    stem = Path(vector.filename).stem
    output, recon, reference_recon, log = case_paths(stem, args)
    command = [
        str(args.ff),
        "encode",
        "--filter",
        f"pattern={vector.pattern}",
        "--video",
        f"{vector.width}x{vector.height}:{vector.fmt}",
        "--frames",
        str(vector.frames),
    ]
    if vector.fps is not None:
        command.extend(["--fps", vector.fps])
    append_vector_filters(command, vector)
    command.extend(["--encode", f"{args.codec}:{output}", "--recon", str(recon)])
    if effective_lossless(vector, args):
        command.extend(["--set", "lossless"])
    return run_command(
        vector.filename,
        output,
        recon,
        reference_recon,
        log,
        command,
        args,
        vector,
        lossless_source=vector if effective_lossless(vector, args) else None,
    )


def effective_lossless(vector: generate_test_vectors.TestVector, args: argparse.Namespace) -> bool:
    return (
        (vector.lossless or args.force_lossless)
        and not args.force_lossy
        and args.qp_setting is None
    )


def append_vector_filters(command: list[str], vector: generate_test_vectors.TestVector) -> None:
    for filter_spec in vector.filters:
        command.extend(["--filter", filter_spec])


def lossless_source(
    vector: generate_test_vectors.TestVector, vector_path: Path, args: argparse.Namespace
) -> Path | generate_test_vectors.TestVector | None:
    if not effective_lossless(vector, args):
        return None
    if args.direct_source_files and vector.pattern == "source_file" and vector.source_path:
        return vector
    return vector_path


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


def parse_positive_int(value: str) -> int:
    try:
        parsed = int(value, 10)
    except ValueError as err:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got '{value}'") from err
    if parsed <= 0:
        raise argparse.ArgumentTypeError(f"expected a positive integer, got '{value}'")
    return parsed


def qp_setting(settings: list[str]) -> int | None:
    for spec in settings:
        name, _, value = spec.partition("=")
        if name != "qp":
            continue
        if not value:
            raise SystemExit("error: --setting qp expects qp=<1..255>")
        try:
            return parse_qp(value)
        except argparse.ArgumentTypeError as err:
            raise SystemExit(f"error: {err}") from err
    return None


def case_paths(stem: str, args: argparse.Namespace) -> tuple[Path, Path, Path, Path]:
    output_dir = args.encoded_dir / args.codec / args.set
    recon_dir = args.recon_dir / args.codec / args.set
    log_dir = args.log_dir / args.codec
    output_dir.mkdir(parents=True, exist_ok=True)
    recon_dir.mkdir(parents=True, exist_ok=True)
    log_dir.mkdir(parents=True, exist_ok=True)

    output = output_dir / f"{stem}.{codec_extension(args.codec)}"
    recon = recon_dir / f"{stem}_internal.yuv"
    reference_recon = recon_dir / f"{stem}_reference.yuv"
    log = log_dir / f"{args.set}_{stem}.log"
    return output, recon, reference_recon, log


def run_command(
    vector_name: str,
    output: Path,
    recon: Path,
    reference_recon: Path,
    log: Path,
    command: list[str],
    args: argparse.Namespace,
    vector: generate_test_vectors.TestVector,
    lossless_source: Path | generate_test_vectors.TestVector | None = None,
) -> ValidationResult:
    output.unlink(missing_ok=True)
    recon.unlink(missing_ok=True)
    reference_recon.unlink(missing_ok=True)

    for setting in args.setting:
        command.extend(["--set", setting])

    aom_source = Path(command[2]) if getattr(args, "aom_receipt", None) else None
    if aom_source is not None:
        before = aom_source.stat()
        source_sha = sha256_file(aom_source)

    process = subprocess.run(
        command,
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    log.write_text(f"$ {shlex.join(command)}\n\n{process.stdout}")
    for line in process.stdout.splitlines():
        if line.startswith("frame:"):
            print(f"  {line}", flush=True)

    if process.returncode != 0:
        return ValidationResult(
            vector_name=vector_name,
            output=output,
            recon=recon,
            reference_recon=None,
            log=log,
            status="FAIL",
            reason=extract_failure_reason(process.stdout),
            bytes_written=output.stat().st_size if output.exists() else None,
            sha256=sha256_file(output) if output.exists() else "n/a",
            recon_sha256=sha256_file(recon) if recon.exists() else "n/a",
            reference_sha256="n/a",
        )
    if not output.exists():
        return ValidationResult(
            vector_name=vector_name,
            output=output,
            recon=recon,
            reference_recon=None,
            log=log,
            status="FAIL",
            reason="encoder returned success but did not create output",
            bytes_written=None,
            sha256="n/a",
            recon_sha256=sha256_file(recon) if recon.exists() else "n/a",
            reference_sha256="n/a",
        )
    size = output.stat().st_size
    if size == 0:
        return ValidationResult(
            vector_name=vector_name,
            output=output,
            recon=recon,
            reference_recon=None,
            log=log,
            status="FAIL",
            reason="encoder returned success but output is empty",
            bytes_written=size,
            sha256=sha256_file(output),
            recon_sha256=sha256_file(recon) if recon.exists() else "n/a",
            reference_sha256="n/a",
        )
    if not recon.exists():
        return ValidationResult(
            vector_name=vector_name,
            output=output,
            recon=recon,
            reference_recon=None,
            log=log,
            status="FAIL",
            reason="encoder returned success but did not create internal reconstruction",
            bytes_written=size,
            sha256=sha256_file(output),
            recon_sha256="n/a",
            reference_sha256="n/a",
        )
    recon_sha = sha256_file(recon)
    try:
        visible, lossless_status = validate_visible_reconstruction(vector, recon, lossless_source)
    except ValueError as error:
        lossless_status = ("FAIL", f"cannot validate filter output: {error}")
    if lossless_status is not None and lossless_status[0] == "FAIL":
        return ValidationResult(
            vector_name=vector_name,
            output=output,
            recon=recon,
            reference_recon=None,
            log=log,
            status="FAIL",
            reason=lossless_status[1],
            bytes_written=size,
            sha256=sha256_file(output),
            recon_sha256=recon_sha,
            reference_sha256="n/a",
        )
    reference_status = validate_reference_decode(args, output, recon, reference_recon, log, visible)
    if reference_status is not None and reference_status[0] == "FAIL":
        return ValidationResult(
            vector_name=vector_name,
            output=output,
            recon=recon,
            reference_recon=reference_recon if reference_recon.exists() else None,
            log=log,
            status="FAIL",
            reason=reference_status[1],
            bytes_written=size,
            sha256=sha256_file(output),
            recon_sha256=recon_sha,
            reference_sha256=sha256_file(reference_recon) if reference_recon.exists() else "n/a",
        )
    reference_sha = sha256_file(reference_recon) if reference_recon.exists() else "n/a"
    reason = "encoded output and internal reconstruction were produced"
    if lossless_status is not None:
        reason = lossless_status[1]
    if reference_status is not None:
        reason = (
            f"{reason}; {reference_status[1]}"
            if lossless_status is not None
            else reference_status[1]
        )
    reference_recon_result = reference_recon if reference_recon.exists() else None
    aom_case = None
    if aom_source is not None:
        after = aom_source.stat()
        def identity(info):
            return info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns, info.st_mtime_ns

        if identity(before) != identity(after):
            raise ValueError(f"AOM source changed: {vector.name}")
        settings, _ = encoder_settings(process.stdout, vector.name)
        if reference_status is None or reference_status[0] != "PASS" or reference_recon_result is None:
            raise ValueError(f"missing full AOM stock decode: {vector.name}")
        aom_case = dict(name=vector.name, width=vector.width, height=vector.height,
                        format=vector.fmt, fps=vector.fps, frames=vector.frames,
                        source_sha256=source_sha, source_bytes=before.st_size,
                        effective_settings=settings,
                        encoded_bytes=size, encoded_sha256=sha256_file(output),
                        recon_sha256=recon_sha, recon_bytes=recon.stat().st_size,
                        reference_status=reference_status[0], reference_sha256=reference_sha,
                        reference_bytes=reference_recon_result.stat().st_size,
                        lossless_source_exact=lossless_status is not None and lossless_status[0] == "PASS")
    result = ValidationResult(
        vector_name=vector_name,
        output=output,
        recon=recon,
        reference_recon=reference_recon_result,
        log=log,
        status="PASS",
        reason=reason,
        bytes_written=size,
        sha256=sha256_file(output),
        recon_sha256=recon_sha,
        reference_sha256=reference_sha,
        aom_case=aom_case,
    )
    cleanup_success_artifacts(args, output, recon, reference_recon_result)
    return result


def encoder_settings(output: str, name: str) -> tuple[dict[str, str], str]:
    lines = [line.split(" settings=", 1)[1] for line in output.splitlines()
             if line.startswith("encoder: ") and " settings=" in line]
    if len(lines) != 1:
        raise ValueError(f"missing exact encoder settings: {name}")
    settings, _, preset = lines[0].partition(" preset=")
    pairs = [item.split("=", 1) for item in settings.split(",")]
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError(f"duplicate encoder settings: {name}")
    return values, preset


def pixel_transforms(vector: generate_test_vectors.TestVector) -> tuple[PixelTransform, ...]:
    width, height = vector.width, vector.height
    transforms = []
    for spec in vector.filters:
        if spec == "identity":
            continue
        name, _, params = spec.partition("=")
        required = {"crop": {"x", "y", "w", "h"}, "scale": {"w", "h"}}.get(name)
        values = {}
        for param in params.split(":"):
            key, _, value = param.partition("=")
            if required is None or key not in required or key in values or not re.fullmatch(r"\+?[0-9]+", value):
                raise ValueError(f"unsupported transform specification {spec!r}")
            values[key] = int(value)
        if set(values) != required or not values["w"] or not values["h"]:
            raise ValueError(f"incomplete transform or empty geometry in {spec!r}")
        out_width, out_height = values["w"], values["h"]
        origin = (values["x"], values["y"]) if name == "crop" else None
        if origin is not None and (origin[0] + out_width > width or origin[1] + out_height > height):
            raise ValueError(f"crop exceeds input geometry in {spec!r}")
        x, y = origin or (0, 0)
        for divisor_x, divisor_y, _ in validation_plane_layout(vector.fmt):
            if out_width % divisor_x or out_height % divisor_y or x % divisor_x or y % divisor_y:
                raise ValueError(f"unaligned output geometry in {spec!r}")
        transforms.append(PixelTransform(out_width, out_height, origin))
        width, height = out_width, out_height
    return tuple(transforms)


def validation_plane_layout(fmt: str) -> tuple[tuple[int, int, int], ...]:
    if fmt == "rgb24":
        return ((1, 1, 3),)
    if fmt == "gbrp8":
        return ((1, 1, 1),) * 3
    _, (chroma_width, chroma_height) = generate_test_vectors.planar_yuv_plane_sizes(2, 2, fmt)
    sample_bytes = generate_test_vectors.bytes_per_sample(generate_test_vectors.yuv_bit_depth(fmt))
    chroma = (2 // chroma_width, 2 // chroma_height, sample_bytes)
    return (1, 1, sample_bytes), chroma, chroma


def transform_validation_frame(
    frame: bytes, vector: generate_test_vectors.TestVector, transforms: tuple[PixelTransform, ...]
) -> bytes:
    width, height = vector.width, vector.height
    layout = validation_plane_layout(vector.fmt)
    for transform in transforms:
        output = bytearray()
        offset = 0
        for divisor_x, divisor_y, stride in layout:
            in_width, in_height = width // divisor_x, height // divisor_y
            out_width, out_height = transform.width // divisor_x, transform.height // divisor_y
            if transform.crop_origin is not None:
                x, y = transform.crop_origin[0] // divisor_x, transform.crop_origin[1] // divisor_y
                for row in range(y, y + out_height):
                    start = offset + (row * in_width + x) * stride
                    output.extend(frame[start:start + out_width * stride])
            else:
                columns = [x * in_width // out_width * stride for x in range(out_width)]
                for row in range(out_height):
                    start = offset + row * in_height // out_height * in_width * stride
                    for column in columns:
                        sample = start + column
                        output.extend(frame[sample:sample + stride])
            offset += in_width * in_height * stride
        frame = bytes(output)
        width, height = transform.width, transform.height
    return frame


def validation_source_frames(
    source: Path | generate_test_vectors.TestVector, vector: generate_test_vectors.TestVector
):
    if isinstance(source, Path):
        path = source
    elif source.pattern == "source_file":
        path = source_file_path(source)
    else:
        for index in range(vector.frames):
            yield source_filter_pattern_frame(vector, index)
        return

    is_y4m = path.suffix.lower() == ".y4m"
    frame_len = generate_test_vectors.raw_frame_len(vector)
    with path.open("rb") as stream:
        if is_y4m and not stream.readline().startswith(b"YUV4MPEG2 "):
            raise ValueError(f"source is not a Y4M stream: {path}")
        for index in range(vector.frames):
            if is_y4m and not stream.readline().startswith(b"FRAME"):
                raise ValueError(f"Y4M source has invalid frame marker at frame {index + 1}")
            frame = stream.read(frame_len)
            if len(frame) != frame_len:
                raise ValueError(f"source is too short at frame {index + 1}")
            yield frame


def validate_lossless_frames(
    source: Path | generate_test_vectors.TestVector,
    recon: Path,
    vector: generate_test_vectors.TestVector,
    transforms: tuple[PixelTransform, ...],
) -> tuple[str, str]:
    width, height = (transforms[-1].width, transforms[-1].height) if transforms else (vector.width, vector.height)
    source_description = "transformed source" if transforms else "source"
    output_frame_len = generate_test_vectors.raw_frame_len_for_format(width, height, vector.fmt)
    expected_bytes = output_frame_len * vector.frames
    recon_size = recon.stat().st_size
    if recon_size != expected_bytes:
        return (
            "FAIL",
            f"lossless reconstruction length differs from {source_description} ({recon_size} != {expected_bytes})",
        )
    with closing(validation_source_frames(source, vector)) as frames, recon.open("rb") as reconstructed:
        for index, frame in enumerate(frames, start=1):
            expected_frame = transform_validation_frame(frame, vector, transforms) if transforms else frame
            if reconstructed.read(output_frame_len) != expected_frame:
                return ("FAIL", f"lossless reconstruction differs from {source_description} at frame {index}")
    return ("PASS", f"lossless reconstruction matches {source_description}")


def validate_visible_reconstruction(
    vector: generate_test_vectors.TestVector,
    recon: Path,
    lossless_source: Path | generate_test_vectors.TestVector | None,
) -> tuple[generate_test_vectors.TestVector, tuple[str, str] | None]:
    transforms = pixel_transforms(vector)
    if not transforms:
        return vector, validate_lossless_source(lossless_source, recon)
    visible = replace(vector, width=transforms[-1].width, height=transforms[-1].height)
    status = (validate_lossless_frames(lossless_source, recon, vector, transforms)
              if lossless_source is not None else None)
    return visible, status


def validate_lossless_source(
    source: Path | generate_test_vectors.TestVector | None, recon: Path
) -> tuple[str, str] | None:
    if source is None:
        return None
    if isinstance(source, Path):
        return validate_lossless_file_prefix(source, recon, source.stat().st_size)
    if source.pattern == "source_file" and source.source_path is not None:
        if source.source_path.suffix.lower() == ".y4m":
            return validate_lossless_y4m_file_prefix(source, recon)
        source_path = source_file_path(source)
        expected_bytes = generate_test_vectors.raw_frame_len(source) * source.frames
        return validate_lossless_file_prefix(source_path, recon, expected_bytes)
    return validate_lossless_frames(source, recon, source, ())


def source_filter_pattern_frame(vector: generate_test_vectors.TestVector, index: int) -> bytes:
    """Render the original frame index using the public PatternSource semantics."""
    pattern = vector.pattern.strip()
    pattern = "color_blocks" if pattern == "blocks" else pattern
    if pattern != vector.pattern:
        vector = replace(vector, pattern=pattern)
    if vector.fmt in {"gbrp8", "rgb24"}:
        red, green, blue = generate_test_vectors.render_frame(vector, index)
        if vector.fmt == "gbrp8":
            return bytes(green + blue + red)
        return bytes(value for pixel in zip(red, green, blue) for value in pixel)
    return generate_test_vectors.render_planar_yuv_frame(vector, index, full_range=True)


def validate_lossless_y4m_file_prefix(
    vector: generate_test_vectors.TestVector,
    recon: Path,
) -> tuple[str, str]:
    source = source_file_path(vector)
    if not source.exists():
        return ("FAIL", f"Y4M source file does not exist: {source}")
    frame_len = generate_test_vectors.raw_frame_len(vector)
    expected_bytes = frame_len * vector.frames
    recon_size = recon.stat().st_size
    if recon_size != expected_bytes:
        return (
            "FAIL",
            f"lossless reconstruction length differs from Y4M source ({recon_size} != {expected_bytes})",
        )

    chunk_size = 16 * 1024 * 1024
    offset = 0
    with source.open("rb") as source_file, recon.open("rb") as recon_file:
        header = source_file.readline()
        if not header.startswith(b"YUV4MPEG2 "):
            return ("FAIL", f"source is not a Y4M stream: {source}")
        for frame_index in range(vector.frames):
            frame_header = source_file.readline()
            if not frame_header:
                return (
                    "FAIL",
                    f"Y4M source is too short: missing frame {frame_index + 1}",
                )
            if not frame_header.startswith(b"FRAME"):
                return (
                    "FAIL",
                    f"Y4M source has invalid frame marker at frame {frame_index + 1}",
                )
            remaining = frame_len
            while remaining:
                read_len = min(chunk_size, remaining)
                source_chunk = source_file.read(read_len)
                recon_chunk = recon_file.read(read_len)
                if len(source_chunk) != read_len:
                    return (
                        "FAIL",
                        f"Y4M source is too short near frame {frame_index + 1}",
                    )
                if source_chunk != recon_chunk:
                    return (
                        "FAIL",
                        f"lossless reconstruction differs from Y4M source near byte {offset}",
                    )
                remaining -= read_len
                offset += read_len
    return ("PASS", "lossless reconstruction matches Y4M source")


def validate_lossless_file_prefix(
    source: Path,
    recon: Path,
    expected_bytes: int,
) -> tuple[str, str]:
    source_size = source.stat().st_size
    if source_size < expected_bytes:
        return (
            "FAIL",
            f"source is too short for lossless comparison ({source_size} < {expected_bytes})",
        )
    recon_size = recon.stat().st_size
    if recon_size != expected_bytes:
        return (
            "FAIL",
            f"lossless reconstruction length differs from source ({recon_size} != {expected_bytes})",
        )
    chunk_size = 16 * 1024 * 1024
    remaining = expected_bytes
    offset = 0
    with source.open("rb") as source_file, recon.open("rb") as recon_file:
        while remaining:
            read_len = min(chunk_size, remaining)
            source_chunk = source_file.read(read_len)
            recon_chunk = recon_file.read(read_len)
            if source_chunk != recon_chunk:
                return (
                    "FAIL",
                    f"lossless reconstruction differs from source near byte {offset}",
                )
            remaining -= read_len
            offset += read_len
    return ("PASS", "lossless reconstruction matches source")


def cleanup_recon_artifacts(args: argparse.Namespace, *paths: Path | None) -> None:
    if not args.cleanup_recon:
        return
    for path in paths:
        if path is not None:
            path.unlink(missing_ok=True)


def cleanup_success_artifacts(
    args: argparse.Namespace,
    output: Path,
    recon: Path,
    reference_recon: Path | None,
) -> None:
    if args.cleanup_output:
        output.unlink(missing_ok=True)
    cleanup_recon_artifacts(args, recon, reference_recon)


def cleanup_vector_artifact(args: argparse.Namespace, path: Path | None) -> None:
    if args.cleanup_vectors and path is not None:
        if generate_test_vectors.is_persistent_generated_source_path(path):
            print(f"  preserved persistent source vector: {relpath(path)}", flush=True)
            return
        path.unlink(missing_ok=True)


def codec_extension(codec: str) -> str:
    return {"av2": "obu", "vvc": "vvc"}.get(codec, codec)


def validate_reference_decode(
    args: argparse.Namespace,
    bitstream: Path,
    internal_recon: Path,
    reference_recon: Path,
    log: Path,
    vector: generate_test_vectors.TestVector,
    *,
    expected_reconstruction: tuple[int, str] | None = None,
) -> tuple[str, str] | None:
    if args.reference_mode == "off":
        return None

    command = [
        sys.executable,
        str(REFERENCE_TOOLS),
        "decode",
        "--codec",
        args.codec,
        "--bitstream",
        str(bitstream),
        "--output",
        str(reference_recon),
        "--no-build",
    ]
    limits = {}
    if expected_reconstruction is not None and os.name == "posix":
        import resource

        def limit_output() -> None:
            size = expected_reconstruction[0]
            soft, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
            resource.setrlimit(resource.RLIMIT_FSIZE, (
                size if soft == resource.RLIM_INFINITY else min(size, soft), hard,
            ))

        limits["preexec_fn"] = limit_output
    process = subprocess.run(
        command,
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        **limits,
    )
    with log.open("a") as file:
        file.write("\n\n")
        file.write(f"$ {shlex.join(command)}\n\n{process.stdout}")

    if process.returncode != 0:
        reason = extract_failure_reason(process.stdout)
        if process.returncode == 2 and args.reference_mode == "auto":
            return ("SKIP", f"reference decode skipped: {reason}")
        return ("FAIL", f"reference decode failed: {reason}")

    if not reference_recon.exists():
        return ("FAIL", "reference decoder returned success but did not create reconstruction")
    if any(warning in process.stdout for warning in (
        "Level set to none, invalid or unknown value",
        "Profile set to none or unknown value",
    )):
        return ("FAIL", "reference decoder reported invalid or unspecified profile/level")
    if reference_recon.stat().st_size == 0:
        return ("FAIL", "reference decoder returned success but reconstruction is empty")
    if expected_reconstruction is not None and reference_recon.stat().st_size != expected_reconstruction[0]:
        return ("FAIL", "reference reconstruction size differs from the pinned internal reconstruction")

    normalized_status = normalize_reference_reconstruction(vector, reference_recon, log)
    if normalized_status is not None and normalized_status[0] == "FAIL":
        return normalized_status

    internal_sha = expected_reconstruction[1] if expected_reconstruction is not None else sha256_file(internal_recon)
    reference_sha = sha256_file(reference_recon)
    if internal_sha != reference_sha:
        return (
            "FAIL",
            "reference reconstruction checksum differs from internal reconstruction",
        )
    if normalized_status is not None:
        return (
            "PASS",
            "reference reconstruction matches internal reconstruction after planar GBR to packed rgb24 normalization",
        )
    return ("PASS", "reference reconstruction matches internal reconstruction")


def normalize_reference_reconstruction(
    vector: generate_test_vectors.TestVector, reference_recon: Path, log: Path
) -> tuple[str, str] | None:
    if vector.fmt != "rgb24":
        return None

    pixels = vector.width * vector.height
    frame_len = pixels * 3
    expected_size = frame_len * vector.frames
    actual_size = reference_recon.stat().st_size
    if actual_size != expected_size:
        return (
            "FAIL",
            f"reference rgb24 reconstruction length differs from expected packed RGB size ({actual_size} != {expected_size})",
        )

    tmp = reference_recon.with_name(f"{reference_recon.name}.tmp")
    with reference_recon.open("rb") as source, tmp.open("wb") as output:
        for _ in range(vector.frames):
            frame = source.read(frame_len)
            if len(frame) != frame_len:
                tmp.unlink(missing_ok=True)
                return ("FAIL", "reference rgb24 reconstruction ended mid-frame")
            g_plane = frame[:pixels]
            b_plane = frame[pixels : pixels * 2]
            r_plane = frame[pixels * 2 :]
            packed = bytearray(frame_len)
            packed[0::3] = r_plane
            packed[1::3] = g_plane
            packed[2::3] = b_plane
            output.write(packed)
    tmp.replace(reference_recon)
    with log.open("a") as file:
        file.write("\nNormalized reference reconstruction from planar GBR to packed rgb24.\n")
    return ("PASS", "reference reconstruction normalized from planar GBR to packed rgb24")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while chunk := file.read(1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def extract_failure_reason(output: str) -> str:
    markers = ("error:", "Error:", "panic", "FAIL:")
    for line in output.splitlines():
        stripped = line.strip()
        if any(marker in stripped for marker in markers):
            return stripped
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    return lines[-1] if lines else "encoder command failed"


def markdown_escape(value: str) -> str:
    return value.replace("|", "\\|")


def relpath(path: Path) -> Path:
    try:
        return path.resolve().relative_to(REPO_ROOT)
    except ValueError:
        return path


if __name__ == "__main__":
    raise SystemExit(main())
