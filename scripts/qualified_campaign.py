"""Check an independently pinned v1 prerelease campaign without running encoders."""

from hashlib import sha256
import math
from pathlib import Path
import subprocess

import release_score as score
from validate_public_dashcam import FIXTURES, FRAMES

VERSION = "framefinery-qualified-campaign/v1"
SCREEN = {
    "aomctc_b2_SceneComposition_1_420": (1920, 1080, 130, "yuv420p8", 15),
    "aomctc_b2_SceneComposition_1_422": (1920, 1080, 130, "yuv422p8", 15),
    "screen_wayland_activity_rgb": (2560, 1440, 500, "gbrp8", 30),
    "aomctc_b2_MissionControlClip1_420": (1920, 1080, 130, "yuv420p10le", 60),
    "aomctc_b2_MissionControlClip1_422": (1920, 1080, 130, "yuv422p10le", 60),
    "aomctc_b2_MissionControlClip1_444": (1920, 1080, 130, "yuv444p10le", 60),
}
CODECS = ("av2", "vvc")
MODES = ("lossless", "lossy")
ROLE_FIELDS = ("binary_sha256", "comparison_sha256", "review_receipt_sha256", "outcome",
               "decision", "max_bits_increase_pct", "max_user_cpu_increase_pct")


def source_identity(repo):
    command = ["git", "--no-replace-objects", "-c", "core.fsmonitor=false", "-C", str(repo), "rev-parse", "HEAD", "HEAD^{tree}"]
    try:
        commit, tree = subprocess.check_output(command, text=True).splitlines()
    except (subprocess.CalledProcessError, ValueError) as error:
        raise ValueError(f"cannot resolve candidate Git commit and tree: {repo}") from error
    return dict(commit=commit, tree=tree)


def pinned_json(path, digest):
    score.digest_field(digest, str(path))
    data = path.read_bytes()
    score.expect(sha256(data).hexdigest() == digest, str(path), "approved SHA-256 mismatch")
    return score.load_json(path, data)


def artifact(base, entry, label):
    score.object_fields(entry, label, ("path", "sha256"))
    score.string(entry["path"], label + ".path")
    return pinned_json(base / entry["path"], entry["sha256"])


def inventory():
    shapes = {("screen", slug, codec, mode): shape for slug, shape in SCREEN.items()
              for codec in CODECS for mode in MODES}
    shapes.update({("dashcam", name, codec, "lossless"): (w, h, FRAMES, "gbrp8", 10)
                   for name, w, h, _, _ in FIXTURES for codec in CODECS})
    return shapes


def check_matrix(matrix):
    rows = {}
    for item in matrix["results"]:
        key = ("screen", item["vector"], item["codec"], item["mode_key"])
        score.expect(key not in rows, "matrix", f"duplicate condition {key}")
        for field in ("bytes", "fps", "seconds", "bitrate_kbps", "source_fps", "duration_seconds"):
            score.number(item.get(field), f"matrix {key}.{field}", integer=field == "bytes")
        psnr = item.get("psnr_all_mean")
        exact_infinite = item["mode_key"] == "lossless" and psnr == math.inf
        if not exact_infinite:
            score.signed_number(psnr, f"matrix {key}.psnr_all_mean")
        rows[key] = item
    expected = {key for key in inventory() if key[0] == "screen"}
    score.expect(set(rows) == expected, "matrix", "required six-screen matrix coverage differs")
    return rows


def check_dashcam(dashcam, binary, decoders):
    score.expect(dashcam["ff"]["sha256"] == binary, "dashcam", "candidate binary identity differs")
    score.expect(set(dashcam["decoders"]) == set(CODECS), "dashcam", "missing required decoder")
    for codec in CODECS:
        score.expect(dashcam["decoders"][codec]["sha256"] == decoders[codec]["sha256"],
                     "dashcam", f"{codec} decoder differs from prerelease")
    rows = {}
    fixtures = {name: (w, h, digest) for name, w, h, _, digest in FIXTURES}
    for item in dashcam["rows"]:
        key = ("dashcam", item["name"], item["codec"], "lossless")
        score.expect(key not in rows, "dashcam", f"duplicate condition {key}")
        width, height, digest = fixtures[item["name"]]
        score.expect((item["width"], item["height"], item["frames"]) == (width, height, FRAMES),
                     "dashcam", f"unexpected geometry {key}")
        for field in ("source", "internal", "reference"):
            pin = item[field]
            score.expect((pin["bytes"], pin["sha256"]) == (width * height * 3 * FRAMES, digest),
                         "dashcam", f"{key} {field} does not match published fixture")
        score.expect(item["status"] == "PASS", "dashcam", f"reference failure for {key}")
        score.number(item["encoded"]["bytes"], f"dashcam {key}.encoded.bytes", integer=True)
        score.digest_field(item["encoded"]["sha256"], f"dashcam {key}.encoded.sha256")
        rows[key] = item
    expected = {key for key in inventory() if key[0] == "dashcam"}
    score.expect(set(rows) == expected, "dashcam", "both public fixtures need both required codecs")
    return rows


def validate_review(entry, evaluated, raw, group, label):
    score.object_fields(entry, label, ROLE_FIELDS)
    for field in ROLE_FIELDS[:3]:
        score.digest_field(entry[field], label + "." + field)
    score.enum(entry["decision"], ("within-tolerances", "exact-exception"), label + ".decision")
    for field in ROLE_FIELDS[-2:]:
        score.signed_number(entry[field], label + "." + field)
        score.expect(entry[field] >= 0, label + "." + field, "expected a nonnegative percentage")
    score.expect(evaluated["outcome"] in {"borderline", "review-favorable", "review-unfavorable"},
                 label, "unresolved scoring evidence: " + "; ".join(evaluated["reasons"]))
    expected = (entry["binary_sha256"], entry["comparison_sha256"], entry["review_receipt_sha256"],
                entry["outcome"])
    actual = (raw["reference_binary_sha256"], evaluated["comparison_sha256"],
              evaluated["attestation"]["receipt_sha256"], evaluated["outcome"])
    score.expect(expected == actual, label, "reviewed anchor, comparison, receipt or outcome differs")
    intervals = evaluated["intervals"]
    passes = all(intervals[name]["low"] >= -math.log2(1 + entry[field] / 100) - 1e-12
                 for name, field in zip(("bits_log2", "user_cpu_log2"), ROLE_FIELDS[-2:]))
    if not passes or entry["decision"] == "exact-exception":
        exception = evaluated.get("exact_exception", {})
        score.expect(group != "neighbor" and entry["decision"] == "exact-exception"
                     and exception.get("decision") == "accept-exact-tradeoff"
                     and exception.get("applicable") and exception.get("comparison_sha256") == entry["comparison_sha256"],
                     label, "component tolerance breached or exact exception unavailable")
    score.expect(evaluated.get("exact_exception", {}).get("decision") != "hold-exact-tradeoff",
                 label, "exact operator hold")


def evaluate(path, digest, contract, candidate, receipt_sha, matrix, decoders):
    score.object_fields(contract, "campaign", ("version", "policy_sha256", "candidate",
        "prerelease_receipt_sha256", "matrix_settings", "metric_version", "score_input", "trust", "dashcam", "conditions"))
    score.expect(contract["version"] == VERSION, "campaign.version", f"expected {VERSION}")
    score.digest_field(contract["policy_sha256"], "campaign.policy_sha256")
    score.expect(contract["metric_version"] == score.VERSION, "campaign.metric_version", "unexpected score version")
    score.expect(contract["candidate"] == candidate, "campaign.candidate", "commit, tree or binary differs")
    score.expect(contract["prerelease_receipt_sha256"] == receipt_sha,
                 "campaign.prerelease_receipt_sha256", "live receipt differs")
    fields = ("set", "reference_mode", "av2_gop", "vvc_gop", "av2_lossy_qp", "vvc_lossy_qp", "vvc_fast_search")
    score.object_fields(contract["matrix_settings"], "campaign.matrix_settings", fields)
    score.expect(contract["matrix_settings"] == {key: matrix.get(key) for key in fields},
                 "campaign.matrix_settings", "effective matrix settings differ")
    score.expect(matrix["set"] == "release-six-vectors-full" and matrix["reference_mode"] == "required",
                 "matrix", "qualified mode requires the full set and required external decoding")
    score.expect(set(decoders) == set(CODECS), "matrix", "required decoder identities are missing")

    screens = check_matrix(matrix)
    dashcam = check_dashcam(artifact(path.parent, contract["dashcam"], "campaign.dashcam"),
                            candidate["binary_sha256"], decoders)
    payload = artifact(path.parent, contract["score_input"], "campaign.score_input")
    score.object_fields(contract["trust"], "campaign.trust", ("path", "sha256"))
    trust = score.load_trust(path.parent / contract["trust"]["path"], contract["trust"]["sha256"])
    evaluated = score.evaluate(payload, trust)
    conditions = contract["conditions"]
    score.array(conditions, "campaign.conditions", len(inventory()) + 1)
    by_id = {row["identity"]["id"]: row for row in payload["rows"]}
    by_result = {row["identity"]["id"]: row for row in evaluated["rows"]}
    used, required = set(), set()
    rules, baseline_roles = [], []
    for index, condition in enumerate(conditions):
        label = f"campaign.conditions[{index}]"
        score.object_fields(condition, label, ("group", "asset", "identity", "bitstream_sha256", "roles"))
        group, identity = condition["group"], condition["identity"]
        score.enum(group, ("screen", "dashcam", "neighbor"), label + ".group")
        score.string(condition["asset"], label + ".asset")
        score.validate_identity(identity, label + ".identity")
        row_id = identity["id"]
        score.expect(row_id not in used and row_id in by_id, label, "missing or duplicate measured condition")
        used.add(row_id)
        raw, result = by_id[row_id], by_result[row_id]
        score.expect(raw["identity"] == identity and raw["candidate_binary_sha256"] == candidate["binary_sha256"],
                     label, "measured source, settings or candidate differs")
        score.digest_field(condition["bitstream_sha256"], label + ".bitstream_sha256")
        key = (group, condition["asset"], identity["codec"], identity["mode"])
        if group != "neighbor":
            score.expect(key not in required and key in inventory(), label, f"unexpected or duplicate condition {key}")
            required.add(key)
            shape = tuple(identity[field] for field in ("width", "height", "frames", "format", "fps_num"))
            score.expect(shape == inventory()[key] and identity["fps_den"] == 1 and identity["start_frame"] == 0,
                         label, f"required source interval or format differs for {key}")
            measured = (screens if group == "screen" else dashcam)[key]
            if group == "screen":
                score.expect(tuple(measured[name] for name in ("width", "height", "frames", "format", "source_fps"))
                             == shape, label, "matrix row shape differs")
                bitrate = measured["bytes"] * 8 / measured["duration_seconds"] / 1000
                score.expect(math.isclose(bitrate, measured["bitrate_kbps"], rel_tol=1e-9)
                             and math.isclose(measured["frames"] / measured["seconds"], measured["fps"], rel_tol=1e-9)
                             and math.isclose(measured["frames"] / measured["source_fps"],
                                              measured["duration_seconds"], rel_tol=1e-9),
                             label, "matrix benchmark fields are inconsistent")
                bits, reference = measured["bytes"] * 8, measured["reference_sha256"]
                encoded = measured["bitstream_sha256"]
            else:
                bits, reference = measured["encoded"]["bytes"] * 8, measured["reference"]["sha256"]
                encoded = measured["encoded"]["sha256"]
            score.expect(condition["bitstream_sha256"] == encoded, label, "conforming bitstream identity differs")
            if identity["mode"] == "lossless":
                score.expect(reference == identity["source_sha256"], label, "lossless source does not match reconstruction")
            for comparison in raw["comparisons"].values():
                score.expect(comparison["status"] == "paired"
                             and all(sample["encoded_bits"] == bits for pair in comparison["pairs"]
                                     for sample in pair["samples"] if sample["role"] == "new"),
                             label, "candidate measured bit count differs from conformance artifact")
        score.object_fields(condition["roles"], label + ".roles", ("parent", "fixed"))
        for role, review in condition["roles"].items():
            validate_review(review, result["comparisons"][role], raw["comparisons"][role], group, f"{label}.{role}")
        rules.append({
            "group": group, "asset": condition["asset"], "identity": identity,
            "fixed_binary_sha256": condition["roles"]["fixed"]["binary_sha256"],
            "quality_plans": {role: comparison.get("quality", {}).get("plan_sha256")
                              for role, comparison in raw["comparisons"].items()},
            "tolerances": {role: {field: review[field] for field in ROLE_FIELDS[-2:]}
                           for role, review in condition["roles"].items()},
        })
        baseline_roles.append((row_id, {role: review["binary_sha256"]
                                        for role, review in condition["roles"].items()}))
    score.expect(required == set(inventory()) and used == set(by_id), "campaign", "required or declared coverage differs")
    policy_conditions = score.canonical_digest({
        "conditions": sorted(rules, key=lambda item: item["identity"]["id"]),
        "matrix_settings": contract["matrix_settings"], "metric_version": contract["metric_version"],
    })
    return dict(campaign_sha256=digest, policy_sha256=contract["policy_sha256"], candidate=candidate,
                policy_conditions_sha256=policy_conditions, prerelease_receipt_sha256=receipt_sha,
                conditions=len(used), baseline_roles_sha256=score.canonical_digest(sorted(baseline_roles)))
