#!/usr/bin/env python3
"""Reviewer-side promotion receipt entry. Install and pin outside candidate control."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import stat
import sys

MODULES = (
    "review_release_campaign.py", "prerelease_validation.py", "qualified_campaign.py", "aom_release_evidence.py",
    "release_score.py", "benchmark_encode_matrix.py", "encode_tradeoff.py",
    "generate_test_vectors.py", "reference_tools.py", "run_validation_set.py",
    "validate_public_dashcam.py", "ci_validation.py",
)


REFERENCE_MANIFESTS = tuple(f"verification/reference_codecs/{name}.json"
                            for name in ("av2", "libaom", "rav1e", "vvc"))
VERIFIER_FILES = tuple("scripts/" + name for name in MODULES) + REFERENCE_MANIFESTS + (
    "verification/test_vector_sets/release-aomctc.csv",
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def protected(path):
    path = path.absolute()
    require(path.resolve(strict=True) == path, f"reviewer path may not be a symlink: {path}")
    for part in (path, *path.parents):
        info = part.stat()
        require(info.st_uid in {0, os.geteuid()} and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH),
                f"reviewer installation or authority is writable outside the protected account: {part}")
    return path


def file_sha(path):
    return sha256(path.read_bytes()).hexdigest()


def moment(value):
    result = datetime.fromisoformat(value)
    require(result.tzinfo is not None, "reviewer timestamps require a timezone")
    return result


def verify_policy(policy, base, score):
    score.object_fields(policy, "policy", ("version", "active_from", "policy_conditions_sha256", "aom_roster"),
                        ("transition",))
    score.number(policy["version"], "policy.version", integer=True)
    score.digest_field(policy["policy_conditions_sha256"], "policy.policy_conditions_sha256")
    activation = moment(policy["active_from"])
    if policy["version"] == 1:
        require("transition" not in policy, "initial policy cannot supersede another policy")
    else:
        transition = policy.get("transition")
        score.object_fields(transition, "policy.transition",
                            ("previous", "reason", "diff", "independent_approval", "approved_at"))
        score.string(transition["reason"], "policy.transition.reason")
        approved = moment(transition["approved_at"])
        require(approved <= activation, "policy change must be approved before activation")
        for key in ("previous", "diff", "independent_approval"):
            pin = transition[key]
            score.object_fields(pin, f"policy.transition.{key}", ("path", "sha256"))
            score.digest_field(pin["sha256"], f"policy.transition.{key}.sha256")
            require(file_sha(protected(base / pin["path"])) == pin["sha256"], f"policy {key} pin differs")
        old_path = protected(base / transition["previous"]["path"])
        previous = score.load_json(old_path, old_path.read_bytes())
        require(previous["version"] + 1 == policy["version"] and moment(previous["active_from"]) < activation,
                "policy transition does not follow its archived predecessor")
    return activation


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verifier-manifest", required=True, type=Path)
    parser.add_argument("--verifier-sha256", required=True)
    parser.add_argument("--authority", required=True, type=Path)
    parser.add_argument("--authority-sha256", required=True)
    parser.add_argument("--consume", action="store_true",
                        help="require the existing exact protected promotion receipt")
    args = parser.parse_args()
    try:
        scripts = protected(Path(__file__).resolve().parent)
        manifest = protected(args.verifier_manifest)
        data = manifest.read_bytes()
        require(sha256(data).hexdigest() == args.verifier_sha256, "protected verifier manifest digest differs")
        entries = dict(line.split(None, 1)[::-1] for line in data.decode().splitlines())
        require(set(entries) == set(VERIFIER_FILES) and len(data.splitlines()) == len(VERIFIER_FILES),
                "protected verifier dependency set differs")
        installation = scripts.parent
        for name, expected in entries.items():
            require(file_sha(protected(installation / name)) == expected, f"protected verifier changed: {name}")
        reference_dir = protected(installation / "verification/reference_codecs")
        require({str(file.relative_to(installation)) for file in reference_dir.glob("*.json")}
                == set(REFERENCE_MANIFESTS), "protected reference manifest set differs")
        # Isolated Python does not implicitly place a script's directory on sys.path.
        sys.path.insert(0, str(scripts))
        import prerelease_validation
        import qualified_campaign
        import release_score as score

        authority_path = protected(args.authority)
        authority = qualified_campaign.pinned_json(authority_path, args.authority_sha256)
        score.object_fields(authority, "authority", ("candidate_repo", "campaign", "policy",
                            "preapproval", "prerelease_args", "promotion_receipt"))
        base = authority_path.parent
        campaign, policy_pin = authority["campaign"], authority["policy"]
        for name, pin in (("campaign", campaign), ("policy", policy_pin)):
            score.object_fields(pin, f"authority.{name}", ("path", "sha256"))
            score.string(pin["path"], f"authority.{name}.path")
            score.digest_field(pin["sha256"], f"authority.{name}.sha256")
        policy_path = protected(base / policy_pin["path"])
        policy = qualified_campaign.pinned_json(policy_path, policy_pin["sha256"])
        roster_pin = policy["aom_roster"]
        score.object_fields(roster_pin, "policy.aom_roster", ("path", "sha256"))
        roster = qualified_campaign.pinned_json(protected(policy_path.parent / roster_pin["path"]), roster_pin["sha256"])
        seal = authority["preapproval"]
        score.object_fields(seal, "authority.preapproval", ("path", "sha256"))
        preapproval = qualified_campaign.pinned_json(protected(base / seal["path"]), seal["sha256"])
        score.object_fields(preapproval, "preapproval", ("campaign_started_at", "approved_at", "policy_sha256",
                            "candidate", "baseline_roles_sha256", "run_name"))
        score.string(preapproval["run_name"], "preapproval.run_name")
        score.digest_field(preapproval["baseline_roles_sha256"], "preapproval.baseline_roles_sha256")
        start = moment(preapproval["campaign_started_at"])
        require(preapproval["policy_sha256"] == policy_pin["sha256"]
                and moment(preapproval["approved_at"]) <= start,
                "the campaign must have been independently approved before acquisition")
        require(verify_policy(policy, policy_path.parent, score) <= start <= datetime.now(timezone.utc),
                "policy was not effective at independently recorded campaign start")
        candidate = Path(authority["candidate_repo"]).resolve(strict=True)
        score.array(authority["prerelease_args"], "authority.prerelease_args", 1)
        for arg in authority["prerelease_args"]:
            score.string(arg, "authority.prerelease_args entry")
            require(arg.split("=", 1)[0] not in {"--qualified-campaign", "--campaign-sha256", "--report-only"},
                    "reviewer prerelease arguments may not override authority")
        output = base / authority["promotion_receipt"]
        require(output.name not in {"", ".", ".."}, "expected a protected receipt filename")
        output = protected(output.parent) / output.name

        campaign_path = protected(base / campaign["path"])

        verified = None

        def verify_result(result):
            nonlocal verified
            require(verified is None, "duplicate verifier result")
            require(result["run_name"] == preapproval["run_name"],
                    "live run name differs from independently frozen acquisition")
            require(result["candidate"] == preapproval["candidate"]
                    and result["baseline_roles_sha256"] == preapproval["baseline_roles_sha256"],
                    "candidate or baseline roles differ from independently frozen acquisition")
            require(result["policy_sha256"] == policy_pin["sha256"]
                    and result["policy_conditions_sha256"] == policy["policy_conditions_sha256"],
                    "candidate coverage or tolerances differ from the active protected policy")
            result.update(verdict="qualified-for-promotion", authority_sha256=args.authority_sha256,
                          verifier_sha256=args.verifier_sha256, preapproval_sha256=seal["sha256"],
                          campaign_started_at=preapproval["campaign_started_at"])
            verified = result

        status = prerelease_validation.main(
            [*authority["prerelease_args"], "--qualified-campaign", str(campaign_path),
             "--campaign-sha256", campaign["sha256"]],
            reviewer={"candidate_repo": candidate, "publish": verify_result, "aom_roster": roster,
                      "aom_roster_sha256": roster_pin["sha256"],
                      "aom_manifest": installation / "verification/test_vector_sets/release-aomctc.csv"},
        )
        if status:
            return status
        require(verified is not None, "trusted verifier returned without complete campaign evidence")
        if args.consume:
            path = protected(output)
            receipt = score.load_json(path, path.read_bytes())
            require(score.canonical_digest(receipt) == score.canonical_digest(verified),
                    "protected promotion receipt differs from current verification")
            print(f"OK: authorized protected promotion receipt {path}")
        else:
            descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(verified, handle, indent=2)
                handle.write("\n")
            print(f"OK: protected promotion receipt {output}")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"protected campaign held: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
