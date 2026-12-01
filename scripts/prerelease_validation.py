#!/usr/bin/env python3
"""Run the full local pre-release validation checkpoint."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
import re
import shlex
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import aom_release_evidence
import benchmark_encode_matrix
import qualified_campaign
from benchmark_encode_matrix import sha256_file


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_DIR = REPO_ROOT / "verification" / "generated" / "pre_release_validation"
DEFAULT_SET_DIR = REPO_ROOT / "verification" / "test_vector_sets"
DEFAULT_VECTOR_DIR = REPO_ROOT / "verification" / "generated" / "test_vectors"
DEFAULT_ENCODED_DIR = REPO_ROOT / "verification" / "generated" / "encoded"
DEFAULT_LOG_DIR = REPO_ROOT / "verification" / "generated" / "validation_logs"
GEOMETRY_SWEEP_SETS = (
    "screenshot-sweep-444",
    "screenshot-sweep-444-10bit",
    "screenshot-sweep-420-10bit-canary",
)
CODECS = ("av2", "vvc")
MODES = ("lossless", "lossy")
REGRESSION_SETS = (
    ("unusual-geometry-smoke", True),
    ("regression", False),
    ("multictu-regression", False),
)


@dataclass(frozen=True)
class RunRecord:
    name: str
    command: list[str]
    log: Path
    status: str
    seconds: float


def argument_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ff", type=Path, default=REPO_ROOT / "ff")
    parser.add_argument("--aomctc-root", default=os.environ.get("AOMCTC_ROOT", ""))
    parser.add_argument("--set-dir", type=Path, default=DEFAULT_SET_DIR)
    parser.add_argument("--vector-dir", type=Path, default=DEFAULT_VECTOR_DIR)
    parser.add_argument("--encoded-dir", type=Path, default=DEFAULT_ENCODED_DIR)
    parser.add_argument("--validation-log-dir", type=Path, default=DEFAULT_LOG_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--run-name", default=time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()))
    parser.add_argument("--reference-mode", choices=("auto", "required", "off"), default="required")
    parser.add_argument("--av2-lossy-qp", type=int, default=24)
    parser.add_argument("--vvc-lossy-qp", type=int, default=19)
    parser.add_argument("--vvc-fast-search", choices=benchmark_encode_matrix.VVC_FAST_SEARCH_LEVELS,
                        default="lossless-speed")
    parser.add_argument("--six-vector-set", default="release-six-vectors-full")
    parser.add_argument("--six-vector-baseline-json", type=Path)
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="regenerate Markdown from a completed live run receipt and its verified artifacts",
    )
    parser.add_argument("--qualified-campaign", type=Path,
                        help="check a completed live receipt against an independently pinned campaign")
    parser.add_argument("--campaign-sha256", help="SHA-256 received independently from the reviewer")
    return parser


def main(argv=None, *, reviewer=None) -> int:
    parser = argument_parser()
    args = parser.parse_args(argv)
    if bool(args.qualified_campaign) != bool(args.campaign_sha256):
        parser.error("--qualified-campaign and --campaign-sha256 are required together")
    if args.qualified_campaign and (args.report_only or args.reference_mode != "required"):
        parser.error("qualified validation requires required references and a completed live receipt")
    if reviewer is not None and not args.qualified_campaign:
        parser.error("reviewer entry requires an independently pinned campaign")
    args.evidence_root = reviewer["candidate_repo"] if reviewer is not None else REPO_ROOT
    for name in ("ff", "set_dir", "vector_dir", "encoded_dir", "validation_log_dir", "out_dir",
                 "six_vector_baseline_json", "qualified_campaign"):
        path = getattr(args, name)
        if path is not None:
            setattr(args, name, path.expanduser().resolve())

    if not args.ff.exists():
        print(f"error: missing CLI binary: {args.ff}; run make build first", file=sys.stderr)
        return 2
    if not args.aomctc_root:
        print(
            "error: AOMCTC_ROOT is required; pass AOMCTC_ROOT=/path/to/aomctc",
            file=sys.stderr,
        )
        return 2
    aomctc_root = Path(args.aomctc_root).expanduser().resolve()
    if not aomctc_root.exists():
        print(f"error: AOMCTC_ROOT does not exist: {aomctc_root}", file=sys.stderr)
        return 2

    args.aomctc_root = str(aomctc_root)
    # Manifest metadata may be resolved in the coordinator as well as in children.
    os.environ["AOMCTC_ROOT"] = args.aomctc_root

    run_dir = (args.out_dir / args.run_name).resolve()
    run_log_dir = run_dir / "logs"
    matrix_out_dir = run_dir / "encode_matrix"
    expected_commands = validation_commands(args)
    matrix_name = f"{args.run_name}-six-vectors-full"
    matrix_path = matrix_out_dir / f"{matrix_name}.json"
    expected_commands.append(("six-vector-matrix", six_vector_command(args, matrix_out_dir, matrix_name)))
    receipt = run_dir / "pre-release-validation.json"

    if args.qualified_campaign:
        try:
            candidate = qualified_campaign.source_identity(args.evidence_root)
            candidate["binary_sha256"] = sha256_file(args.ff)
            contract = qualified_campaign.pinned_json(args.qualified_campaign, args.campaign_sha256)
            receipt_sha = contract["prerelease_receipt_sha256"]
            records, matrix = existing_records(args, expected_commands, run_log_dir, matrix_path, receipt,
                                               approved_receipt_sha=receipt_sha)
            result = qualified_campaign.evaluate(args.qualified_campaign, args.campaign_sha256, contract,
                candidate, receipt_sha, matrix, evidence_identity(args)["decoders"])
            if reviewer is not None:
                live = qualified_campaign.pinned_json(receipt, receipt_sha)
                result["aom_cases"] = aom_release_evidence.verify(
                    args, live, reviewer["aom_roster"], reviewer["aom_manifest"], run_log_dir,
                    live["identity"]["decoders"])
                result["aom_roster_sha256"] = reviewer["aom_roster_sha256"]
            if receipt_sha != sha256_file(receipt) or candidate != (
                qualified_campaign.source_identity(args.evidence_root) | {"binary_sha256": sha256_file(args.ff)}
            ):
                raise ValueError("candidate or live receipt changed during campaign evaluation")
            if reviewer is not None:
                reviewer["publish"](result | {"run_name": args.run_name})
            else:
                report = write_report(args, run_dir, records, matrix_path, matrix,
                                      verdict="Qualified campaign checks passed (candidate preview only)")
                print(f"OK: qualified campaign preview; wrote {relpath(report)}")
        except (OSError, TypeError, ValueError, KeyError, SystemExit) as error:
            print(f"error: qualified campaign held: {error}", file=sys.stderr)
            return 1
        return 0

    if args.report_only:
        try:
            records, matrix = existing_records(args, expected_commands, run_log_dir, matrix_path, receipt)
            report = write_report(args, run_dir, records, matrix_path, matrix)
        except (OSError, TypeError, ValueError, KeyError, SystemExit) as error:
            print(f"error: cannot regenerate pre-release report: {error}", file=sys.stderr)
            return 1
        print("\nOK: pre-release validation report regenerated")
        print(f"wrote {relpath(report)}")
        return 0

    try:
        manifests = benchmark_encode_matrix.generate_test_vectors
        missing = required_set_names(args) - manifests.vector_sets(args.set_dir).keys()
    except (OSError, ValueError) as error:
        print(f"error: cannot load pre-release test vector sets: {error}", file=sys.stderr)
        return 2
    if missing:
        print(
            f"error: missing required pre-release test vector sets: {', '.join(sorted(missing))}. "
            f"Supply their original CSV manifests in {args.set_dir} or "
            f"{args.set_dir / manifests.LOCAL_SET_DIR}.",
            file=sys.stderr,
        )
        return 2

    try:
        run_dir.mkdir(parents=True)
        run_log_dir.mkdir()
        matrix_out_dir.mkdir()
    except FileExistsError:
        print(f"error: pre-release run directory already exists: {run_dir}", file=sys.stderr)
        return 1
    env = os.environ.copy()
    env.pop("FRAMEFINERY_AOM_RECEIPT", None)

    records: list[RunRecord] = []
    try:
        identity = evidence_identity(args)
        if identity["decoders"]:
            env.pop(benchmark_encode_matrix.reference_tools.GLOBAL_DECODER_ENV, None)
            env.update(benchmark_encode_matrix.reference_environment(identity["decoders"]))
        aom_receipts = {}
        for command_name, command in expected_commands:
            child_env = env
            if args.reference_mode == "required" and command_name.startswith("release-aomctc-"):
                child = run_log_dir / f"{command_name}.json"
                child_env = env | {"FRAMEFINERY_AOM_RECEIPT": str(child)}
            records.append(run_logged(command_name, command, run_log_dir, child_env))
            if child_env is not env and child.is_file():
                aom_receipts[command_name] = sha256_file(child)
        matrix = load_matrix(args, matrix_path, identity["decoders"])
        if identity != evidence_identity(args):
            raise ValueError("run inputs changed during pre-release validation")
        report = write_report(args, run_dir, records, matrix_path, matrix)
        receipt.write_text(json.dumps({
            "run_name": args.run_name,
            "identity": identity,
            "steps": [dict(name=record.name, command=record.command, status=record.status,
                           seconds=record.seconds, log_sha256=sha256_file(record.log))
                      for record in records],
            "matrix_sha256": sha256_file(matrix_path),
            "aom_receipts": aom_receipts,
        }, allow_nan=False, indent=2) + "\n")
    except subprocess.CalledProcessError as err:
        records.append(
            RunRecord(
                name=err.cmd_name,  # type: ignore[attr-defined]
                command=err.cmd if isinstance(err.cmd, list) else [str(err.cmd)],
                log=err.log_path,  # type: ignore[attr-defined]
                status="FAIL",
                seconds=err.seconds,  # type: ignore[attr-defined]
            )
        )
        write_report(args, run_dir, records, matrix_path, None)
        print(f"\nFAIL: {err.cmd_name}; see {relpath(err.log_path)}", file=sys.stderr)  # type: ignore[attr-defined]
        return err.returncode or 1

    except (OSError, TypeError, ValueError, KeyError, SystemExit) as error:
        print(f"error: incomplete pre-release validation evidence: {error}", file=sys.stderr)
        return 1

    print(f"\nOK: full pre-release validation completed")
    print(f"wrote {relpath(report)}")
    return 0


def validation_commands(args: argparse.Namespace) -> list[tuple[str, list[str]]]:
    commands: list[tuple[str, list[str]]] = []
    for set_name in GEOMETRY_SWEEP_SETS:
        for codec in CODECS:
            for mode in MODES:
                commands.append(
                    (
                        f"geometry-{set_name}-{codec}-{mode}",
                        validation_command(args, set_name, codec, mode),
                    )
                )
    for set_name, source_filters in REGRESSION_SETS:
        for codec in CODECS:
            for mode in MODES:
                commands.append(
                    (
                        f"{set_name}-{codec}-{mode}",
                        validation_command(args, set_name, codec, mode, source_filters=source_filters),
                    )
                )
    for codec in CODECS:
        for mode in MODES:
            commands.append(
                (
                    f"release-aomctc-{codec}-{mode}",
                    validation_command(
                        args,
                        "release-aomctc",
                        codec,
                        mode,
                        direct_source_files=True,
                    ),
                )
            )
    return commands


def validation_command(
    args: argparse.Namespace,
    set_name: str,
    codec: str,
    mode: str,
    *,
    source_filters: bool = False,
    direct_source_files: bool = False,
) -> list[str]:
    command = [
        sys.executable,
        "scripts/run_validation_set.py",
        "--ff",
        str(args.ff.resolve()),
        "--codec",
        codec,
        set_name,
        "--set-dir",
        str(args.set_dir),
        "--vector-dir",
        str(args.vector_dir),
        "--encoded-dir",
        str(args.encoded_dir),
        "--log-dir",
        str(args.validation_log_dir),
        "--reference-mode",
        args.reference_mode,
        "--setting",
        "gop=-1",
        "--cleanup-recon",
        "--cleanup-output",
        "--cleanup-vectors",
        "--stop-on-fail",
    ]
    if source_filters:
        command.append("--source-filters")
    if direct_source_files:
        command.append("--direct-source-files")
    if codec == "vvc":
        command.extend(["--setting", f"fast-search={args.vvc_fast_search}"])
    if mode == "lossy":
        command.append("--force-lossy")
        qp = args.av2_lossy_qp if codec == "av2" else args.vvc_lossy_qp
        command.extend(["--setting", f"qp={qp}"])
    else:
        command.append("--force-lossless")
    return command


def six_vector_command(args: argparse.Namespace, out_dir: Path, matrix_name: str) -> list[str]:
    command = [
        sys.executable,
        "scripts/benchmark_encode_matrix.py",
        args.six_vector_set,
        "--ff",
        str(args.ff.resolve()),
        "--set-dir",
        str(args.set_dir),
        "--vector-dir",
        str(args.vector_dir),
        "--out-dir",
        str(out_dir),
        "--run-name",
        matrix_name,
        "--av2-lossy-qp",
        str(args.av2_lossy_qp),
        "--vvc-lossy-qp",
        str(args.vvc_lossy_qp),
        "--vvc-fast-search",
        args.vvc_fast_search,
        "--av2-gop",
        "-1",
        "--vvc-gop",
        "-1",
        "--direct-source-files",
        "--write-recon",
        "--reference-mode", args.reference_mode,
        "--cleanup-recon",
        "--cleanup-output",
        "--cleanup-vectors",
    ]
    if args.six_vector_baseline_json is not None:
        command.extend(["--baseline-json", str(args.six_vector_baseline_json)])
    return command


def run_logged(name: str, command: list[str], log_dir: Path, env: dict[str, str]) -> RunRecord:
    log_path = log_dir / f"{safe_name(name)}.log"
    print(f"\n== {name} ==")
    print(shlex.join(command), flush=True)
    start = time.perf_counter()
    with log_path.open("w") as log:
        log.write(f"$ {shlex.join(command)}\n\n")
        process = subprocess.Popen(
            command,
            cwd=REPO_ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        assert process.stdout is not None
        with process.stdout:
            for line in process.stdout:
                print(line, end="")
                log.write(line)
        returncode = process.wait()
    seconds = time.perf_counter() - start
    if returncode != 0:
        err = subprocess.CalledProcessError(returncode, command)
        err.cmd_name = name  # type: ignore[attr-defined]
        err.log_path = log_path  # type: ignore[attr-defined]
        err.seconds = seconds  # type: ignore[attr-defined]
        raise err
    return RunRecord(name=name, command=command, log=log_path, status="PASS", seconds=seconds)


def write_report(
    args: argparse.Namespace,
    run_dir: Path,
    records: list[RunRecord],
    matrix_path: Path,
    matrix: dict | None,
    *,
    verdict: str = "Provisional evidence only",
) -> Path:
    report = run_dir / "pre-release-validation.md"
    lines = [
        f"# Pre-release Validation: {args.run_name}",
        "",
        f"- Verdict: **{verdict}**",
        f"- Reference mode: `{args.reference_mode}`",
        f"- AOM CTC root: `{args.aomctc_root}`",
        f"- Predictive GOP: `av2=-1`, `vvc=-1`",
        f"- AV2 lossy QP: `{args.av2_lossy_qp}`",
        f"- VVC lossy QP: `{args.vvc_lossy_qp}`",
        f"- VVC fast search: `{args.vvc_fast_search}`",
        "",
        "## Run Summary",
        "",
        "| Step | Status | Seconds | Log |",
        "|---|---|---:|---|",
    ]
    for record in records:
        lines.append(
            f"| {record.name} | {record.status} | {record.seconds:.1f} | {relpath(record.log)} |"
        )

    lines.extend(["", "## Validation Tables", ""])
    for record in records:
        if record.name == "six-vector-matrix":
            continue
        lines.extend(validation_table_section(record))

    lines.extend(["", "## Six-vector Encode Matrix", ""])
    if matrix is not None:
        lines.append(f"Source data: `{relpath(matrix_path)}`")
        lines.append("")
        lines.extend(benchmark_encode_matrix.markdown_report(matrix, matrix["skipped"]).splitlines())
    else:
        lines.append("No verified six-vector matrix report was produced.")

    report.write_text("\n".join(lines) + "\n")
    return report


def required_set_names(args: argparse.Namespace) -> set[str]:
    return {*GEOMETRY_SWEEP_SETS, *(name for name, _ in REGRESSION_SETS),
            "release-aomctc", args.six_vector_set}


def evidence_identity(args: argparse.Namespace) -> dict:
    set_names = required_set_names(args)
    manifests = benchmark_encode_matrix.generate_test_vectors
    evidence_root = getattr(args, "evidence_root", REPO_ROOT)
    files = [args.ff, *(evidence_root / "scripts" / name for name in
                        ("prerelease_validation.py", "run_validation_set.py", "reference_tools.py",
                         "benchmark_encode_matrix.py", "generate_test_vectors.py"))]
    for directory in (args.set_dir, args.set_dir / manifests.LOCAL_SET_DIR):
        files.extend(path for path in sorted(directory.glob("*.csv")) if path.stem in set_names)
    if args.six_vector_baseline_json is not None:
        files.append(args.six_vector_baseline_json)
    decoders = benchmark_encode_matrix.required_decoder_pins(CODECS) if args.reference_mode == "required" else {}
    return {"aomctc_root": args.aomctc_root, "decoders": decoders,
            "files": {str(path.resolve()): sha256_file(path) for path in files}}


def load_matrix(args: argparse.Namespace, matrix_path: Path, decoders: dict, approved_sha=None) -> dict:
    data = matrix_path.read_bytes()
    if approved_sha is not None and sha256(data).hexdigest() != approved_sha:
        raise ValueError("six-vector matrix JSON differs from the live run receipt")
    report = json.loads(data)
    expected = {"run_name": matrix_path.stem, "set": args.six_vector_set,
                "ff": str(args.ff.resolve()), "av2_gop": -1, "vvc_gop": -1,
                "av2_lossy_qp": args.av2_lossy_qp, "vvc_lossy_qp": args.vvc_lossy_qp,
                "vvc_fast_search": args.vvc_fast_search, "cleanup_output": True,
                "cleanup_vectors": True, "write_recon": True, "cleanup_recon": True,
                "reference_mode": args.reference_mode, "decoders": decoders}
    if not isinstance(report, dict) or any(report.get(key) != value for key, value in expected.items()):
        raise ValueError("six-vector matrix identity or settings differ from the requested run")

    vectors = benchmark_encode_matrix.load_vector_set(args.six_vector_set, args.set_dir).vectors
    expected_rows = []
    for codec in CODECS:
        for mode in MODES:
            rows = [
                (codec, mode, vector.name, vector.filename, vector.fmt, vector.width, vector.height, vector.frames)
                for vector in vectors
                if benchmark_encode_matrix.vector_enabled_for_codec(vector, codec)
                and benchmark_encode_matrix.mode_supported(vector, codec, mode)
            ]
            if not rows:
                raise ValueError(f"six-vector matrix selected no {codec} {mode} cases")
            expected_rows.extend(rows)
    keys = ("codec", "mode_key", "vector", "filename", "format", "width", "height", "frames")
    results = report["results"]
    if ([tuple(row[key] for key in keys) for row in results] != expected_rows
            or any(type(row["bytes"]) is not int or row["bytes"] <= 0 for row in results)):
        raise ValueError("six-vector matrix lacks exact nonempty coverage")
    for row in results:
        for field in ("bitstream_sha256", "recon_sha256"):
            if re.fullmatch(r"[0-9a-f]{64}", row.get(field, "")) is None:
                raise ValueError(f"six-vector matrix row lacks {field}: {row['vector']}")
        if args.reference_mode == "required" and (
            row.get("reference_status") != "PASS" or row.get("reference_sha256") != row["recon_sha256"]
        ):
            raise ValueError(f"six-vector matrix row lacks matching required reference: {row['vector']}")
    return report


def existing_records(
    args: argparse.Namespace,
    expected_commands: list[tuple[str, list[str]]],
    run_log_dir: Path,
    matrix_path: Path,
    receipt: Path,
    *,
    approved_receipt_sha=None,
) -> tuple[list[RunRecord], dict]:
    if approved_receipt_sha is None:
        previous = json.loads(receipt.read_bytes())
    else:
        previous = qualified_campaign.pinned_json(receipt, approved_receipt_sha)
    if previous["run_name"] != args.run_name or previous["identity"] != evidence_identity(args):
        raise ValueError("live run receipt identity differs from the requested run")
    records = []
    for (name, command), step in zip(expected_commands, previous["steps"], strict=True):
        log = run_log_dir / f"{safe_name(name)}.log"
        if (step["name"] != name or step["command"] != command or step["status"] != "PASS"
                or step["log_sha256"] != sha256_file(log)):
            raise ValueError(f"{name}: live run receipt or log differs")
        records.append(RunRecord(name, command, log, "PASS", step["seconds"]))
    return records, load_matrix(args, matrix_path, previous["identity"]["decoders"],
                                approved_sha=previous["matrix_sha256"])


def validation_table_section(record: RunRecord) -> list[str]:
    if not record.log.exists():
        return [f"### {record.name}", "", f"Missing validation log `{relpath(record.log)}`.", ""]
    text = record.log.read_text()
    marker = "FrameFinery media validation set:"
    index = text.find(marker)
    if index < 0:
        return [f"### {record.name}", "", f"No validation table found in `{relpath(record.log)}`.", ""]
    table = text[index:].strip().splitlines()
    return [f"### {record.name}", "", *table, ""]


def safe_name(value: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in value)


def relpath(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(REPO_ROOT))
    except ValueError:
        return str(path)


if __name__ == "__main__":
    raise SystemExit(main())
