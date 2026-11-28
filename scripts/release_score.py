#!/usr/bin/env python3
"""Calculate advisory, matched per-row release scores from reviewed evidence."""

import argparse
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from statistics import median
import sys

VERSION = "framefinery-release-score/v1"
TRUST_VERSION = "framefinery-release-score-trust/v1"
MARGIN = 0.02  # Provisional log2 score margin. Not a release threshold.
HEX = re.compile(r"[0-9a-f]{64}")
CHECKS = ("correctness", "full_reference", "required_features", "resource_guards",
          "matched_window", "resource_comparable")
QUALITY = ("luma", "chroma_u", "chroma_v", "temporal", "local_screen")


class InputError(ValueError):
    pass


def expect(condition, path, message):
    if not condition:
        raise InputError(f"{path}: {message}")


def object_fields(value, path, fields, optional=()):
    expect(type(value) is dict, path, "expected an object")
    missing = set(fields) - value.keys()
    unknown = value.keys() - set(fields) - set(optional)
    expect(not missing, path, f"missing fields: {', '.join(sorted(missing))}")
    expect(not unknown, path, f"unknown fields: {', '.join(sorted(unknown))}")


def string(value, path):
    expect(type(value) is str and bool(value.strip()), path, "expected a nonempty string")


def digest_field(value, path):
    expect(type(value) is str and HEX.fullmatch(value), path, "expected a lowercase SHA-256")


def number(value, path, *, integer=False):
    types = (int,) if integer else (int, float)
    expect(type(value) in types and 0 < value <= 2**53 - 1 and math.isfinite(value),
           path, "expected a positive finite integer" if integer else "expected a positive finite number")


def signed_number(value, path):
    expect(type(value) in (int, float) and abs(value) <= 2**53 - 1 and math.isfinite(value),
           path, "expected a finite number")


def enum(value, allowed, path):
    expect(value in allowed, path, "expected one of " + ", ".join(allowed))


def array(value, path, minimum=0):
    expect(type(value) is list and len(value) >= minimum, path, f"expected at least {minimum} entries")


def canonical_digest(value):
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    return sha256(encoded.encode("ascii")).hexdigest()


def load_json(path, data):
    def unique(fields):
        result = {}
        for key, value in fields:
            expect(key not in result, str(path), f"duplicate key {key}")
            result[key] = value
        return result

    def invalid_constant(value):
        raise InputError(f"{path}: invalid numeric constant {value}")

    return json.loads(data.decode("utf-8"), object_pairs_hook=unique,
                      parse_constant=invalid_constant)


def load_trust(path, expected_sha):
    digest_field(expected_sha, "--trust-sha256")
    data = path.read_bytes()
    expect(sha256(data).hexdigest() == expected_sha, str(path), "trusted registry digest mismatch")
    trust = load_json(path, data)
    object_fields(trust, "trust", ("version", "attestations", "exceptions"))
    expect(trust["version"] == TRUST_VERSION, "trust.version", f"expected {TRUST_VERSION}")
    result = []
    for name, target in (("attestations", "comparison_sha256"), ("exceptions", "comparison_sha256")):
        array(trust[name], "trust." + name)
        records = {}
        for i, entry in enumerate(trust[name]):
            loc = f"trust.{name}[{i}]"
            extra = ("decision", "scope") if name == "exceptions" else ()
            object_fields(entry, loc, (target, "receipt_sha256", "reviewer", *extra))
            digest_field(entry[target], loc + "." + target)
            digest_field(entry["receipt_sha256"], loc + ".receipt_sha256")
            string(entry["reviewer"], loc + ".reviewer")
            if extra:
                enum(entry["decision"], ("accept-exact-tradeoff", "hold-exact-tradeoff"), loc + ".decision")
                string(entry["scope"], loc + ".scope")
            expect(entry[target] not in records, loc, "duplicate comparison identity")
            records[entry[target]] = entry
        result.append(records)
    expect(result[1].keys() <= result[0].keys(), "trust.exceptions", "each exception must target an attested comparison")
    return tuple(result)


def validate_identity(identity, path):
    fields = ("id", "source_sha256", "codec", "mode", "width", "height", "format",
              "fps_num", "fps_den", "start_frame", "frames", "settings_sha256")
    object_fields(identity, path, fields)
    for key in ("id", "format"):
        string(identity[key], f"{path}.{key}")
    for key in ("source_sha256", "settings_sha256"):
        digest_field(identity[key], f"{path}.{key}")
    for key in ("width", "height", "fps_num", "fps_den", "frames"):
        number(identity[key], f"{path}.{key}", integer=True)
    start = identity["start_frame"]
    expect(type(start) is int and 0 <= start <= 2**53 - 1, path + ".start_frame",
           "expected a nonnegative frame index")
    enum(identity["codec"], ("av2", "vvc"), path + ".codec")
    enum(identity["mode"], ("lossless", "lossy"), path + ".mode")


def validate_quality(quality, path):
    object_fields(quality, path, ("method", "plan_sha256", "evidence_sha256", "predeclared", "checks"), ("rd_support",))
    enum(quality["method"], ("equivalent-measured-point", "measured-point-in-overlapping-rd-support"),
         path + ".method")
    for key in ("plan_sha256", "evidence_sha256"):
        digest_field(quality[key], f"{path}.{key}")
    expect(type(quality["predeclared"]) is bool, path + ".predeclared", "expected a Boolean")
    object_fields(quality["checks"], path + ".checks", QUALITY)
    failures = [] if quality["predeclared"] else ["lossy plan was not preregistered"]
    for name, check in quality["checks"].items():
        loc = f"{path}.checks.{name}"
        object_fields(check, loc, ("metric", "unit", "old", "new", "max_abs_delta", "risk"))
        string(check["metric"], loc + ".metric")
        string(check["unit"], loc + ".unit")
        expect(not re.search(r"\b(?:qp|qindex|quantizer)\b", check["metric"], re.I)
               and not re.search(r"\b(?:qp|qindex|quantizer)\b", check["unit"], re.I),
               loc, "QP or quantizer is not a measured quality metric")
        for key in ("old", "new", "max_abs_delta"):
            signed_number(check[key], f"{loc}.{key}")
        expect(check["max_abs_delta"] >= 0, loc + ".max_abs_delta", "expected a nonnegative limit")
        enum(check["risk"], ("pass", "fail", "pending"), loc + ".risk")
        if check["risk"] != "pass" or abs(check["new"] - check["old"]) > check["max_abs_delta"]:
            failures.append(f"lossy quality/risk unresolved for {name}")
    if quality["method"] == "equivalent-measured-point":
        expect("rd_support" not in quality, path + ".rd_support", "only valid for the RD method")
    else:
        support = quality.get("rd_support")
        loc = path + ".rd_support"
        object_fields(support, loc, ("axis", "old", "new"))
        enum(support["axis"], QUALITY, loc + ".axis")
        for key in ("old", "new"):
            span = support[key]
            array(span, f"{loc}.{key}", 2)
            expect(len(span) == 2, f"{loc}.{key}", "expected two support endpoints")
            for i, value in enumerate(span):
                signed_number(value, f"{loc}.{key}[{i}]")
            expect(span[0] < span[1], f"{loc}.{key}", "expected increasing measured support")
        low = max(support["old"][0], support["new"][0])
        high = min(support["old"][1], support["new"][1])
        axis = quality["checks"][support["axis"]]
        if not (low < high and all(low <= axis[key] <= high for key in ("old", "new"))):
            failures.append("both observed points must be inside nonempty overlapping measured RD support")
    return failures


def comparison_key(identity, candidate, role, comparison):
    return canonical_digest(dict(identity=identity, candidate_binary_sha256=candidate,
                                 role=role, comparison=comparison, version=VERSION))


def paired_metrics(pairs, path):
    array(pairs, path, 2)
    orders = set()
    stats = []
    for i, pair in enumerate(pairs):
        loc = f"{path}[{i}]"
        object_fields(pair, loc, ("ordinal", "samples"))
        expect(type(pair["ordinal"]) is int and pair["ordinal"] == i + 1, loc + ".ordinal",
               "expected contiguous chronological pair ordinals starting at 1")
        samples = pair["samples"]
        array(samples, loc + ".samples", 2)
        expect(len(samples) == 2, loc + ".samples", "expected exactly two ordered samples")
        for j, sample in enumerate(samples):
            at = f"{loc}.samples[{j}]"
            object_fields(sample, at, ("role", "encoded_bits", "user_seconds", "receipt_sha256"))
            enum(sample["role"], ("old", "new"), at + ".role")
            number(sample["encoded_bits"], at + ".encoded_bits", integer=True)
            number(sample["user_seconds"], at + ".user_seconds")
            digest_field(sample["receipt_sha256"], at + ".receipt_sha256")
        order = tuple(sample["role"] for sample in samples)
        expect(order[0] != order[1], loc + ".samples", "expected one old and one new sample")
        orders.add(order)
        by_role = {sample["role"]: sample for sample in samples}
        old, new = by_role["old"], by_role["new"]
        bits = math.log2(old["encoded_bits"]) - math.log2(new["encoded_bits"])
        cpu = math.log2(old["user_seconds"]) - math.log2(new["user_seconds"])
        stats.append(dict(ordinal=i + 1, bits_log2=bits, user_cpu_log2=cpu, score=(bits + cpu) / 2))
    receipts = [sample["receipt_sha256"] for pair in pairs for sample in pair["samples"]]
    expect(len(set(receipts)) == len(receipts), path, "sample receipts must be unique")
    return stats, len(orders) == 2


def interval(values):
    return dict(low=min(values), median=median(values), high=max(values))


def evaluate_comparison(identity, candidate, role, comparison, trust, path):
    expect(type(comparison) is dict, path, "expected an object")
    status = comparison.get("status")
    if status == "unavailable":
        object_fields(comparison, path, ("status", "reason"))
        string(comparison["reason"], path + ".reason")
        return dict(outcome="inconclusive", reasons=[comparison["reason"]],
                    next_review="obtain-matched-evidence")
    expect(status == "paired", path + ".status", "expected paired or unavailable")
    object_fields(comparison, path, ("status", "reference_binary_sha256", "evidence_sha256",
        "checks", "pairs"), ("quality",))
    for key in ("reference_binary_sha256", "evidence_sha256"):
        digest_field(comparison[key], f"{path}.{key}")
    checks = comparison["checks"]
    lossless = identity["mode"] == "lossless"
    object_fields(checks, path + ".checks", CHECKS + (("lossless_exact",) if lossless else ()))
    held = []
    for key, check in checks.items():
        enum(check, ("pass", "fail", "pending"), path + ".checks." + key)
        if check != "pass":
            held.append(f"{key}: {check}")
    stats, counterbalanced = paired_metrics(comparison["pairs"], path + ".pairs")
    if not counterbalanced:
        held.append("no reversed-order pair")
    key = comparison_key(identity, candidate, role, comparison)
    attestations, exceptions = trust
    attestation = attestations.get(key)
    if attestation is None:
        held.append("comparison has no exact trusted attestation")
    if lossless:
        expect("quality" not in comparison, path + ".quality", "lossless requires exactness, not quality scoring")
    elif "quality" not in comparison:
        held.append("lossy matched-quality evidence is missing")
    else:
        held.extend(validate_quality(comparison["quality"], path + ".quality"))
    ranges = {name: interval([item[name] for item in stats]) for name in ("bits_log2", "user_cpu_log2", "score")}
    bits, cpu = ranges["bits_log2"], ranges["user_cpu_log2"]
    tradeoff = ((bits["low"] < 0 < cpu["high"]) or (cpu["low"] < 0 < bits["high"]))
    flags = dict(
        higher_user_cpu_observed=cpu["low"] < 0,
        larger_bitstream_observed=bits["low"] < 0,
        opposing_components=tradeoff,
        user_cpu_direction_uncertain=cpu["low"] < 0 < cpu["high"],
        bits_direction_uncertain=bits["low"] < 0 < bits["high"],
    )
    result = dict(comparison_sha256=key, reference_binary_sha256=comparison["reference_binary_sha256"],
                  evidence_sha256=comparison["evidence_sha256"], checks=checks, ordered_pairs=comparison["pairs"],
                  review_flags=flags)
    if "quality" in comparison:
        result["quality"] = comparison["quality"]
    if attestation is not None:
        result["attestation"] = attestation
    if key in exceptions:
        result["exact_exception"] = exceptions[key] | {"applicable": not held}
        if held:
            result["exact_exception"]["nonapplicable_reason"] = "comparison qualification is held"
    if held:
        return result | dict(outcome="held", reasons=held, next_review="resolve-held-gates")
    bound = ranges["score"]
    if bound["low"] > MARGIN:
        outcome, reason = "review-favorable", "all observed paired scores exceed the provisional margin"
    elif bound["high"] < -MARGIN:
        outcome, reason = "review-unfavorable", "all observed paired scores fall below the negative provisional margin"
    elif -MARGIN <= bound["low"] and bound["high"] <= MARGIN:
        outcome, reason = "borderline", "the entire observed range lies within the provisional review band"
    else:
        outcome, reason = "inconclusive", "the observed range crosses a provisional review boundary"
    reasons = [reason]
    if any(flags.values()):
        next_review = "operator-review-required"
        if flags["higher_user_cpu_observed"]:
            reasons.append("at least one pair used more user CPU")
        if flags["larger_bitstream_observed"]:
            reasons.append("at least one pair produced more encoded bits")
        if flags["opposing_components"]:
            reasons.append("observed bit and CPU changes pull in opposite directions")
        if flags["user_cpu_direction_uncertain"] or flags["bits_direction_uncertain"]:
            reasons.append("at least one component changes sign across pairs")
    else:
        next_review = "review-paired-evidence"
    return result | dict(outcome=outcome, reasons=reasons, paired_log2=stats,
                         intervals=ranges, next_review=next_review)


def evaluate(payload, trust):
    object_fields(payload, "$", ("version", "rows"))
    expect(payload["version"] == VERSION, "$.version", f"expected {VERSION}")
    array(payload["rows"], "$.rows", 1)
    result, seen = [], set()
    for i, row in enumerate(payload["rows"]):
        path = f"$.rows[{i}]"
        object_fields(row, path, ("identity", "candidate_binary_sha256", "comparisons"))
        identity = row["identity"]
        validate_identity(identity, path + ".identity")
        expect(identity["id"] not in seen, path + ".identity.id", "duplicate release row")
        seen.add(identity["id"])
        digest_field(row["candidate_binary_sha256"], path + ".candidate_binary_sha256")
        object_fields(row["comparisons"], path + ".comparisons", ("parent", "fixed"))
        comparisons = {
            role: evaluate_comparison(identity, row["candidate_binary_sha256"], role, comparison,
                                      trust, f"{path}.comparisons.{role}")
            for role, comparison in row["comparisons"].items()
        }
        result.append(dict(identity=identity, candidate_binary_sha256=row["candidate_binary_sha256"],
                           comparisons=comparisons))
    return dict(version=VERSION, advisory_only=True, provisional_log2_review_margin=MARGIN,
                interval_kind="observed paired extrema, not a confidence interval", rows=result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--trust", required=True, type=Path, help="independently reviewed attestation registry")
    parser.add_argument("--trust-sha256", required=True, help="externally pinned registry SHA-256")
    parser.add_argument("--output", type=Path, help="new output file, or stdout if omitted")
    args = parser.parse_args()
    try:
        trust = load_trust(args.trust, args.trust_sha256)
        data = args.input.read_bytes()
        result = evaluate(load_json(args.input, data), trust)
        receipt = json.dumps(result | {"input_sha256": sha256(data).hexdigest(),
                                      "trust_sha256": args.trust_sha256}, indent=2, allow_nan=False) + "\n"
        if args.output is None:
            sys.stdout.write(receipt)
        else:
            with args.output.open("x", encoding="utf-8") as output:
                output.write(receipt)
    except (ValueError, OSError, RecursionError) as error:
        parser.exit(2, f"release score: {error}\n")


if __name__ == "__main__":
    main()
