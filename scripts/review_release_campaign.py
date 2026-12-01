#!/usr/bin/env python3
"""Reviewer-side promotion receipt entry. Install and pin outside candidate control."""

import argparse
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import pwd
import stat
import subprocess
import sys

MODULES = (
    "review_release_campaign.py", "prerelease_validation.py", "qualified_campaign.py", "aom_release_evidence.py",
    "release_score.py", "benchmark_encode_matrix.py", "encode_tradeoff.py",
    "generate_test_vectors.py", "reference_tools.py", "run_validation_set.py",
    "validate_public_dashcam.py", "ci_validation.py", "screenshot_release_evidence.py",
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


def create_receipt(path, result):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(result, handle, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


def moment(value):
    result = datetime.fromisoformat(value)
    require(result.tzinfo is not None, "reviewer timestamps require a timezone")
    return result


def verify_policy(policy, base, score):
    score.object_fields(policy, "policy", ("version", "active_from", "policy_conditions_sha256", "aom_roster"),
                        ("transition", "screenshot_roster"))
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


def active_registry(config_file, installation, verifier_sha, policy_sha, at, campaign, score):
    config_path = protected(config_file)
    config_data = config_path.read_bytes()
    config = score.load_json(config_path, config_data)
    index_path = protected(config_path.parent / "POLICIES.json")
    policies = campaign.pinned_json(index_path, config["policy_index_sha256"])["policies"]
    activations = [moment(entry["active_from"]) for entry in policies]
    require(activations == sorted(set(activations)), "protected policy index is not chronological")
    effective = [entry for entry in policies if moment(entry["active_from"]) <= at]
    require(effective and effective[-1]["sha256"] == policy_sha,
            "acquisition policy differs from the applicable active registry entry")
    require(config_path.parent / config["installation"] == installation
            and config["verifier_manifest_sha256"] == verifier_sha,
            "acquisition verifier is not the active protected installation")

    return sha256(config_data).hexdigest(), config["policy_index_sha256"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verifier-manifest", required=True, type=Path)
    parser.add_argument("--verifier-sha256", required=True)
    parser.add_argument("--authority", required=True, type=Path)
    parser.add_argument("--authority-sha256", required=True)
    operation = parser.add_mutually_exclusive_group()
    operation.add_argument("--acquire", action="store_true", help="launch an exact prospective worker acquisition")
    operation.add_argument("--consume", action="store_true",
                        help="require the existing exact protected promotion receipt")
    parser.add_argument("--active-config", type=Path, help="protected active registry for acquisition")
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
        import screenshot_release_evidence as screenshots

        authority_path = protected(args.authority)
        authority = qualified_campaign.pinned_json(authority_path, args.authority_sha256)
        acquisition_fields = ("candidate_repo", "policy", "preapproval", "prerelease_args")
        if args.acquire:
            require(args.active_config is not None, "protected acquisition requires the active registry")
            score.object_fields(authority, "acquisition authority", (*acquisition_fields, "acquisition"))
        else:
            score.object_fields(authority, "verdict authority",
                                (*acquisition_fields, "campaign", "promotion_receipt"), ("acquisition",))
        base = authority_path.parent
        policy_pin = authority["policy"]
        for name, pin in (("policy", policy_pin), ("campaign", authority.get("campaign"))):
            if pin is None and name == "campaign" and args.acquire:
                continue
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
        if args.acquire:
            active_registry(args.active_config, installation, args.verifier_sha256, policy_pin["sha256"],
                            datetime.now(timezone.utc), qualified_campaign, score)

        candidate = Path(authority["candidate_repo"]).resolve(strict=True)
        score.array(authority["prerelease_args"], "authority.prerelease_args", 1)
        for arg in authority["prerelease_args"]:
            score.string(arg, "authority.prerelease_args entry")
            require(arg.split("=", 1)[0] not in {"--qualified-campaign", "--campaign-sha256", "--report-only"},
                    "reviewer prerelease arguments may not override authority")
        screenshot_pin = policy.get("screenshot_roster")
        if screenshot_pin is None:
            require(args.consume, "new protected acquisitions and verdicts require an authentic screenshot roster")
            require("acquisition" not in authority, "legacy authority cannot declare an acquisition")
            acquisition = None
        else:
            score.object_fields(screenshot_pin, "policy.screenshot_roster", ("path", "sha256"))
            screenshot_path = protected(policy_path.parent / screenshot_pin["path"])
            screenshot_roster = qualified_campaign.pinned_json(screenshot_path, screenshot_pin["sha256"])
            acquisition = authority.get("acquisition")
            score.object_fields(acquisition, "authority.acquisition", ("worker", "receipt"))
            acquisition_path = protected(base)
            receipt_name = Path(acquisition["receipt"])
            require(receipt_name.name == str(receipt_name) and receipt_name.name not in {"", ".", ".."},
                    "expected a protected acquisition receipt filename")
            acquisition_path /= receipt_name
            frozen_args = authority["prerelease_args"]
            path_args = ("ff", "set_dir", "out_dir", "aomctc_root", "vector_dir",
                         "encoded_dir", "validation_log_dir")
            options = ["--" + name.replace("_", "-") for name in (*path_args, "run_name")]
            require(all(sum(token.split("=", 1)[0] == option for token in frozen_args) == 1
                        for option in options), "protected acquisition requires each approved path and run name explicitly once")
            launch = prerelease_validation.argument_parser().parse_args(frozen_args)
            require(launch.run_name == preapproval["run_name"],
                    "live run name differs from independently frozen acquisition")
            require(launch.reference_mode == "required"
                    and all(Path(getattr(launch, name)).is_absolute() for name in path_args),
                    "protected acquisition needs complete absolute paths and the approved required-reference run")
            require(launch.set_dir.resolve(strict=True) == launch.set_dir,
                    "protected acquisition set directory is not canonical")
            require(Path(launch.run_name).name == launch.run_name and launch.run_name not in {"", ".", ".."},
                    "protected acquisition run name must be one directory name")
            live_path = launch.out_dir / launch.run_name / "pre-release-validation.json"
            os.environ["AOMCTC_ROOT"] = str(Path(launch.aomctc_root).resolve(strict=True))

            def verify_screenshots():
                require(file_sha(screenshot_path) == screenshot_pin["sha256"], "protected screenshot roster changed")
                return screenshots.verify(screenshot_roster, launch.set_dir, prerelease_validation.GEOMETRY_SWEEP_SETS,
                                          candidate, protected)

            snapshot = verify_screenshots()
            scope = {key: authority[key] for key in (*acquisition_fields, "acquisition")}
            binding = {"acquisition_scope_sha256": score.canonical_digest(scope),
                       "verifier_sha256": args.verifier_sha256,
                       "preapproval_sha256": seal["sha256"],
                       "roster_sha256": screenshot_pin["sha256"], "run_name": launch.run_name,
                       "effective_sets": snapshot}
            start_path = acquisition_path.with_name(acquisition_path.name + ".started")
            if args.acquire:
                worker = pwd.getpwnam(acquisition["worker"])
                require(worker.pw_uid not in {0, os.geteuid()}, "acquisition needs a distinct unprivileged worker")
                protected(candidate)
                protected(candidate / "scripts")
                require(not os.path.lexists(candidate / "scripts/__pycache__"),
                        "protected acquisition requires a checkout without cached Python scripts")
                protected(candidate / "verification/reference_codecs")
                for path in (candidate/"scripts").glob("*.py"):
                    protected(path)
                for path in (candidate/"verification/reference_codecs").glob("*.json"):
                    protected(path)
                protected(launch.ff)
                run_dir = launch.out_dir / launch.run_name
                require(not run_dir.exists() and not run_dir.is_symlink(), "acquisition run already exists")
                status = subprocess.check_output(["git", "--no-replace-objects", "-c", "core.fsmonitor=false",
                                                   "status", "--porcelain"], cwd=candidate, text=True)
                require(not status, "acquisition candidate checkout must be clean")
                decoders = prerelease_validation.benchmark_encode_matrix.required_decoder_pins(
                    prerelease_validation.CODECS)
                decoder_env = prerelease_validation.benchmark_encode_matrix.reference_environment(decoders)
                require(qualified_campaign.source_identity(candidate) | {"binary_sha256": file_sha(launch.ff)}
                        == preapproval["candidate"], "worker source or binary differs from preapproval")
                launch_time = datetime.now(timezone.utc)
                active_sha, index_sha = active_registry(args.active_config, installation, args.verifier_sha256,
                                                       policy_pin["sha256"], launch_time, qualified_campaign, score)
                create_receipt(start_path, binding | {"started_at": launch_time.isoformat(),
                    "active_registry_sha256": active_sha, "policy_index_sha256": index_sha})
                worker_command = [str(protected(Path("/usr/bin/sudo"))), "-n", "-u", worker.pw_name, "--",
                                  str(protected(Path("/usr/bin/env"))), "-i",
                                  "PATH=/usr/bin:/bin", f"HOME={worker.pw_dir}", "LC_ALL=C.UTF-8",
                                  *(f"{key}={value}" for key,value in sorted(decoder_env.items())),
                                  "/usr/bin/python3", "-E", "-s", "-B",
                                  str(candidate / "scripts/prerelease_validation.py"), *authority["prerelease_args"]]
                result = subprocess.run(worker_command, cwd=candidate, check=False)
                if result.returncode:
                    return result.returncode if result.returncode > 0 else 128 - result.returncode
                require(verify_screenshots() == snapshot, "screenshot inputs changed during acquisition")
                require(qualified_campaign.source_identity(candidate) | {"binary_sha256": file_sha(launch.ff)}
                        == preapproval["candidate"], "worker source or binary changed during acquisition")
                live = score.load_json(live_path, live_path.read_bytes())
                require(live["run_name"] == launch.run_name
                        and live["identity"]["decoders"] == decoders,
                        "live acquisition output lacks the approved run name or required references")
                live_files = live["identity"]["files"]
                expected_steps = {f"geometry-{name}-{codec}-{mode}" for name in snapshot
                                  for codec in prerelease_validation.CODECS
                                  for mode in prerelease_validation.MODES}
                reports = [step for step in live["steps"] if step["name"] in expected_steps]
                require({step["name"] for step in reports} == expected_steps and len(reports) == len(expected_steps),
                        "live acquisition lacks complete screenshot group evidence")
                for entry in snapshot.values():
                    csv = entry["manifest"]
                    require(live_files[str(launch.set_dir / csv["path"])] == csv["sha256"],
                            "live acquisition did not bind the reviewed screenshot manifest")
                for report in reports:
                    log = run_dir / "logs" / (prerelease_validation.safe_name(report["name"]) + ".log")
                    require(report["status"] == "PASS" and file_sha(log) == report["log_sha256"],
                            "live acquisition screenshot result is incomplete")
                live_digest = file_sha(live_path)
                create_receipt(acquisition_path, binding | {"start_sha256": file_sha(start_path),
                               "live_receipt_sha256": live_digest,
                               "completed_at": datetime.now(timezone.utc).isoformat()})
                print(f"OK: protected acquisition receipt {acquisition_path}")
                return 0

            started = protected(start_path)
            acquired = protected(acquisition_path)
            start_record = score.load_json(started, started.read_bytes())
            record = score.load_json(acquired, acquired.read_bytes())
            for field in ("active_registry_sha256","policy_index_sha256"):
                score.digest_field(start_record[field], "protected acquisition start." + field)
            require(start_record == binding | {field:start_record[field] for field in (
                    "started_at", "active_registry_sha256", "policy_index_sha256")}
                    and moment(start_record["started_at"]) >= start,
                    "protected acquisition start differs from approved screenshot inputs")
            require(record == binding | {"start_sha256": file_sha(started),
                    "live_receipt_sha256": file_sha(live_path), "completed_at": record["completed_at"]}
                    and moment(record["completed_at"]) >= moment(start_record["started_at"]),
                    "protected acquisition completion differs from live screenshot inputs")
            complete_sha = file_sha(acquired)

        output = base / authority["promotion_receipt"]
        require(output.name not in {"", ".", ".."}, "expected a protected receipt filename")
        output = protected(output.parent) / output.name

        campaign = authority["campaign"]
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
            if acquisition is not None:
                require(verify_screenshots()==snapshot and file_sha(acquired)==complete_sha
                        and file_sha(live_path)==record["live_receipt_sha256"],
                        "screenshot inputs changed during protected verdict verification")
                result.update(screenshot_roster_sha256=screenshot_pin["sha256"],
                              acquisition_sha256=complete_sha)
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
            create_receipt(output, verified)
            print(f"OK: protected promotion receipt {output}")
        return 0
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.exit(1, f"protected campaign held: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
