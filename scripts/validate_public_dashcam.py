#!/usr/bin/env python3
"""Validate the two documented KITTI dashcam fixtures with both required decoders."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import sys
import time

import ci_validation
import generate_test_vectors
import reference_tools
import run_validation_set


ROOT = Path(__file__).resolve().parents[1]
SET = "public-dashcam"
FRAMES = 33
CODECS = ("av2", "vvc")
FIXTURES = (
    ("kitti_city_0005", 1242, 375, "2011_09_26_drive_0005.rgb",
     "19a78e737c2cae3c5e1a147ad174b8302aba0e44688be7468a721376d483b2ef"),
    ("kitti_road_0016", 1226, 370, "2011_09_30_drive_0016.rgb",
     "ad740894d98f1facfac615c02dbe2ce3bb082a808ca72783ff6e3423f9824086"),
)


def pin(path: Path) -> dict:
    return {"path": str(path), "bytes": path.stat().st_size,
            "sha256": run_validation_set.sha256_file(path)}


def source_pins(public_root: Path) -> list[dict]:
    vectors = run_validation_set.load_vector_set(SET, generate_test_vectors.DEFAULT_SET_DIR).vectors
    pins = []
    for vector, (name, width, height, filename, digest) in zip(vectors, FIXTURES, strict=True):
        source = run_validation_set.source_file_path(vector).resolve()
        if ((vector.name, vector.width, vector.height, vector.frames, vector.fmt, vector.fps)
                != (name, width, height, FRAMES, "gbrp8", "10")
                or vector.pattern != "source_file" or not vector.lossless or vector.filters
                or vector.codecs is None or set(vector.codecs) != set(CODECS)
                or source != (public_root / "dashcam" / filename).resolve()):
            raise ValueError(f"unexpected public dashcam manifest row: {vector.name}")
        source_pin = pin(source)
        if source_pin["bytes"] != width * height * 3 * FRAMES or source_pin["sha256"] != digest:
            raise ValueError(f"unexpected raw fixture size or checksum: {source}")
        pins.append({"name": name, "width": width, "height": height, "frames": FRAMES,
                     "source": source_pin})
    return pins


def command(codec: str, ff: Path, output: Path) -> list[str]:
    return [
        sys.executable, str(ROOT / "scripts" / "run_validation_set.py"),
        SET, "--ff", str(ff), "--codec", codec, "--frames", str(FRAMES),
        "--direct-source-files", "--force-lossless", "--reference-mode", "required",
        "--setting", "gop=-1", "--vector-dir", str(output / "vectors"),
        "--encoded-dir", str(output / "encoded"), "--recon-dir", str(output / "recon"),
        "--log-dir", str(output / "cases"),
    ]


def validate_artifacts(output: Path, sources: list[dict]) -> list[dict]:
    rows = []
    for codec in CODECS:
        for fixture in sources:
            source = fixture["source"]
            if pin(Path(source["path"])) != source:
                raise ValueError(f"public dashcam source changed: {source['path']}")
            stem = Path(source["path"]).stem
            directory = output / "recon" / codec / SET
            internal = pin(directory / f"{stem}_internal.yuv")
            reference = pin(directory / f"{stem}_reference.yuv")
            encoded = pin(output / "encoded" / codec / SET /
                          f"{stem}.{run_validation_set.codec_extension(codec)}")
            for recon in (internal, reference):
                if (recon["bytes"], recon["sha256"]) != (source["bytes"], source["sha256"]):
                    raise ValueError(f"{codec} {fixture['name']}: reconstruction differs from source")
            if encoded["bytes"] == 0:
                raise ValueError(f"{codec} {fixture['name']}: empty bitstream")
            rows.append(fixture | {"codec": codec, "status": "PASS", "internal": internal,
                                   "reference": reference, "encoded": encoded})
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ff", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    ff = args.ff.expanduser().resolve()
    root = os.environ.get("FFE_PUBLIC_VIDEO_ROOT")
    if not root:
        parser.error("FFE_PUBLIC_VIDEO_ROOT is required")
    public_root = Path(root).expanduser().resolve()
    os.environ["FFE_PUBLIC_VIDEO_ROOT"] = str(public_root)
    output = args.output.expanduser().resolve() / f"run-{time.time_ns()}"
    output.mkdir(parents=True)
    try:
        manifest_path = generate_test_vectors.DEFAULT_SET_DIR / f"{SET}.csv"
        manifest = pin(manifest_path)
        sources = source_pins(public_root)
        manifests = reference_tools.load_manifests(reference_tools.DEFAULT_MANIFEST_DIR)
        decoders = {}
        for codec in CODECS:
            selected = reference_tools.resolve_tool(manifests[codec], "decoder", no_build=True)
            executable = shutil.which(selected)
            if executable is None:
                raise ValueError(f"required {codec} decoder is unavailable: {selected}")
            decoders[codec] = pin(Path(executable).resolve())
        ff_pin = pin(ff)
        env = os.environ.copy()
        env.pop("FRAMEFINERY_DECODER", None)
        env["FRAMEFINERY_AV2_DECODER"] = decoders["av2"]["path"]
        env["FRAMEFINERY_VTM_DECODER"] = decoders["vvc"]["path"]
        commands = [(codec, command(codec, ff, output)) for codec in CODECS]
        if ci_validation.run_commands(commands, output, env):
            return 1
        rows = validate_artifacts(output, sources)
        for original in (manifest, ff_pin, *decoders.values()):
            if original != pin(Path(original["path"])):
                raise ValueError(f"validation executable changed: {original['path']}")
        (output / "dashcam-results.json").write_text(json.dumps(
            {"ff": ff_pin, "manifest": manifest, "decoders": decoders, "commands": dict(commands), "rows": rows},
            indent=2,
        ) + "\n")
    except (OSError, ValueError, SystemExit) as error:
        print(f"error: public dashcam validation failed: {error}", file=sys.stderr)
        return 1
    print(f"PASS: source and both reconstructions match for all four public dashcam rows: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
