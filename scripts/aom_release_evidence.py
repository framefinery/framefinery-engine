"""Validate the protected full AOM release roster and child receipts."""

import csv
from pathlib import Path

from qualified_campaign import pinned_json

from benchmark_encode_matrix import sha256_file
import generate_test_vectors as vectors
import release_score as score

SET = "release-aomctc"
MANIFEST = f"verification/test_vector_sets/{SET}.csv"
VERSION = "framefinery-aom-evidence/v1"
CODECS = ("av2", "vvc")
MODES = ("lossless", "lossy")


def canonical_rows(path):
    with path.open(newline="") as handle:
        rows = list(csv.DictReader(line for line in handle if not line.startswith("#")))
    score.expect(len(rows) == 15 and len({row["name"] for row in rows}) == 15,
                 "AOM manifest", "expected fifteen distinct assets")
    return rows


def verify(args, receipt, roster, manifest, run_logs, decoders):
    actual = args.set_dir / f"{SET}.csv"
    score.expect(actual.is_file() and sha256_file(actual) == sha256_file(manifest),
                 "AOM manifest", "missing or differs from the protected canonical manifest")
    shadow = args.set_dir / vectors.LOCAL_SET_DIR / actual.name
    score.expect(not shadow.exists(), "AOM manifest", "local override is not permitted")
    score.expect(roster.get("pins", {}).get("ORIGINAL.csv") == sha256_file(manifest),
                 "AOM roster", "protected source roster does not bind the canonical manifest")
    settings = dict(av2_gop=-1, av2_qp=args.av2_lossy_qp, codecs=list(CODECS), mode=list(MODES),
                    reference_mode="required", vvc_fast_search=args.vvc_fast_search, vvc_gop=-1,
                    vvc_qp=args.vvc_lossy_qp)
    score.expect(roster["settings"] == settings, "AOM roster", "effective settings differ")
    rows = canonical_rows(manifest)
    names = [row["name"] for row in rows]
    cases = roster["cases"]
    score.expect([case["name"] for case in cases] == names, "AOM roster", "asset order or coverage differs")
    expected = {}
    binary_sha = sha256_file(args.ff)
    for row, case in zip(rows, cases, strict=True):
        name = row["name"]
        identity = {"name": name, "width": int(row["width"]), "height": int(row["height"]),
                    "format": row["format"], "frames": int(row["frames"]), "fps": row["fps"]}
        score.expect(case["path"] == row["path"] and all(case[key] == value for key, value in identity.items()),
                     f"AOM roster {name}", "source declaration changed")
        digest = case["source_sha256"]
        score.digest_field(digest, f"AOM roster {name}.source_sha256")
        score.number(case["source_bytes"], f"AOM roster {name}.source_bytes", integer=True)
        rel = row["path"].removeprefix("${AOMCTC_ROOT}/")
        source = Path(args.aomctc_root) / rel
        score.expect(source.is_file() and source.stat().st_size == case["source_bytes"]
                     and sha256_file(source) == digest, f"AOM source {name}", "source missing or changed")
        expected[name] = identity | {"source_sha256": digest, "source_bytes": case["source_bytes"]}
    seals = receipt.get("aom_receipts")
    steps = [f"{SET}-{codec}-{mode}" for codec in CODECS for mode in MODES]
    score.object_fields(seals, "AOM structured receipt bindings", steps)
    for codec in CODECS:
        for mode in MODES:
            step = f"{SET}-{codec}-{mode}"
            path = run_logs / f"{step}.json"
            child = pinned_json(path, seals[step])
            score.expect(child["version"] == VERSION and child["codec"] == codec and child["mode"] == mode
                         and child["ff_sha256"] == binary_sha and child["decoder"] == decoders[codec],
                         step, "binary, mode, version or required decoder differs")
            actual_cases = child["cases"]
            score.expect([case["name"] for case in actual_cases] == names, step, "missing, duplicate or reordered assets")
            for case in actual_cases:
                name = case["name"]
                identity = expected[name]
                score.expect(all(case[key] == value for key, value in identity.items()), step, f"{name} source differs")
                wanted = {"gop": "-1", "lossless": str(mode == "lossless").lower(),
                          "qp": "default" if mode == "lossless" else str(settings[f"{codec}_qp"])}
                if codec == "vvc":
                    wanted.update({"fast-search": settings["vvc_fast_search"], "profile": "auto"})
                score.expect(case["effective_settings"] == wanted, step, f"{name} encoder settings differ")
                raw = identity["frames"] * vectors.raw_frame_len_for_format(identity["width"], identity["height"], identity["format"])
                score.expect(case["reference_status"] == "PASS" and case["reference_sha256"] == case["recon_sha256"]
                             and case["recon_bytes"] == case["reference_bytes"] == raw
                             and case["lossless_source_exact"] is (mode == "lossless"),
                             step, f"{name} full required reference or lossless source proof differs")
                score.number(case["encoded_bytes"], step, integer=True)
                for key in ("encoded_sha256", "reference_sha256"):
                    score.digest_field(case[key], f"{step}.{name}.{key}")
    return len(names) * len(steps)
