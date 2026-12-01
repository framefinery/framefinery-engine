"""Exercise the normal receipt route and the isolated reviewer trust boundary."""

import argparse
from contextlib import redirect_stderr, redirect_stdout
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import aom_release_evidence as aom
import prerelease_validation as pre
import qualified_campaign as campaign
import release_score as score
import review_release_campaign as review
import screenshot_release_evidence as screenshots


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def write(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")
    return sha(path)


class QualifiedCampaignTest(unittest.TestCase):
    run_name = "case"

    def setUp(self):
        storage = tempfile.TemporaryDirectory(dir=Path.home())
        self.addCleanup(storage.cleanup)
        self.root = Path(storage.name)
        self.repo = self.root / "candidate"
        self.repo.mkdir()
        activity = self.repo / "scripts"
        activity.mkdir()
        for name in ("prerelease_validation", "run_validation_set", "benchmark_encode_matrix",
                     "reference_tools", "generate_test_vectors"):
            (activity / (name + ".py")).write_text("# opaque candidate input\n")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "synthetic candidate")

        self.sets = self.root / "sets"
        self.sets.mkdir(mode=0o700)
        key = "release-six-vectors-full"
        columns = "name,width,height,frames,format,pattern,fps,lossless,codecs\n"
        lines = [f"{name},{w},{h},{n},{fmt},black,{fps},true,av2|vvc\n"
                 for name, (w, h, n, fmt, fps) in campaign.SCREEN.items()]
        (self.sets / f"{key}.csv").write_text(columns + "".join(lines))
        self.screenshot_sets = {}
        for name in pre.GEOMETRY_SWEEP_SETS:
            path = self.sets / f"{name}.csv"
            path.write_text(columns + "generated,16,16,1,yuv420p8,black,30,true,av2|vvc\n")
            path.chmod(0o600)
            self.screenshot_sets[name] = {
                "manifest": {"path":path.name, "bytes":path.stat().st_size, "sha256":sha(path)}, "sources":{}}
        self.aom_manifest = self.sets / "release-aomctc.csv"
        shutil.copyfile(Path(pre.__file__).resolve().parents[1] / aom.MANIFEST, self.aom_manifest)
        self.aom_cases = []
        for row in aom.canonical_rows(self.aom_manifest):
            media = self.root / row["path"].removeprefix("${AOMCTC_ROOT}/")
            media.parent.mkdir(parents=True, exist_ok=True)
            media.write_text("isolated test source " + row["name"])
            self.aom_cases.append(dict(name=row["name"], width=int(row["width"]), height=int(row["height"]),
                frames=int(row["frames"]), format=row["format"], fps=row["fps"], path=row["path"],
                source_bytes=media.stat().st_size, source_sha256=sha(media)))
        self.aom_settings = dict(av2_gop=-1, av2_qp=24, codecs=list(aom.CODECS), mode=list(aom.MODES),
                                 reference_mode="required", vvc_fast_search="lossless-speed", vvc_gop=-1, vvc_qp=19)
        self.ff = self.root / "ff"
        self.ff.write_text("candidate staged artifact")
        self.decoder = self.root / "required-decoder"
        self.decoder.write_text("test decoder pin")
        self.decoder.chmod(0o700)
        self.env = dict(FRAMEFINERY_DECODER=str(self.decoder))

        self.output = self.root / "out"
        self.run = self.output / self.run_name
        self.logs = self.run / "logs"
        self.logs.mkdir(parents=True)
        matrix_dir = self.run / "encode_matrix"
        matrix_dir.mkdir()
        matrix_name = self.run_name + "-six-vectors-full"
        self.matrix = matrix_dir / f"{matrix_name}.json"
        self.receipt = self.run / "pre-release-validation.json"
        opts = dict(ff=self.ff, aomctc_root=str(self.root), set_dir=self.sets, six_vector_set=key,
                    av2_lossy_qp=24, vvc_lossy_qp=19, vvc_fast_search="lossless-speed",
                    reference_mode="required", six_vector_baseline_json=None, evidence_root=self.repo,
                    vector_dir=self.root / "vectors", encoded_dir=self.root / "encoded",
                    validation_log_dir=self.root / "validation")
        ns = self.evidence_args = argparse.Namespace(**opts)
        self.argv = []
        for k, value in opts.items():
            if k not in ("six_vector_baseline_json", "evidence_root"):
                self.argv.extend(("--" + k.replace("_", "-"), str(value)))
        self.argv += ["--out-dir", str(self.output), "--run-name", self.run_name]
        self.filenames = {v.name: v.filename for v in pre.benchmark_encode_matrix.load_vector_set(key, self.sets).vectors}
        self.steps = []
        commands = pre.validation_commands(ns) + [("six-vector-matrix", pre.six_vector_command(ns, matrix_dir, matrix_name))]
        for name, command in commands:
            log = self.logs / f"{pre.safe_name(name)}.log"
            log.write_text("synthetic test, no encoder launched\n")
            self.steps.append(dict(name=name, command=command, status="PASS", seconds=1, log_sha256=sha(log)))
        with patch.dict(os.environ, self.env):
            self.identity = pre.evidence_identity(ns)
        self.dec = self.identity["decoders"]
        self.candidate = campaign.source_identity(self.repo) | {"binary_sha256": sha(self.ff)}

        self.header = dict(set=key, reference_mode="required", av2_gop=-1, vvc_gop=-1, av2_lossy_qp=24,
                           vvc_lossy_qp=19, vvc_fast_search="lossless-speed")
        self.matrix_data = self.header | dict(run_name=matrix_name, ff=str(self.ff), cleanup_output=True,
            cleanup_vectors=True, write_recon=True, cleanup_recon=True, decoders=self.dec, skipped=0, results=[])
        self.dashcam = self.root / "dashcam.json"
        self.dashcam_data = dict(ff={"sha256": sha(self.ff)}, decoders=self.dec, rows=[])
        self.conditions = []
        self.payload = dict(version=score.VERSION, rows=[])
        self.registry = dict(version=score.TRUST_VERSION, attestations=[], exceptions=[])
        for codec in campaign.CODECS:
            for mode in campaign.MODES:
                for name, shape in campaign.SCREEN.items():
                    self.add_condition("screen", name, codec, mode, shape)
        for codec in campaign.CODECS:
            for name,w,h,_, digest in campaign.FIXTURES:
                self.add_condition("dashcam", name, codec, "lossless", (w,h,33,"gbrp8",10), digest)
        self.add_condition("neighbor", "controlled-neighbor", "av2", "lossless", (8,8,2,"yuv420p8",15))
        self.contract = self.root / "campaign.json"
        self.trust_file = self.root / "trust.json"
        self.score_file = self.root / "score.json"

    def git(self, *args):
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, stdout=subprocess.DEVNULL)

    def add_condition(self, group, name, codec, mode, shape, source=None):
        w,h,n,fmt,fps = shape
        source = source or "a"*64
        identity = dict(id=f"{group}-{name}-{codec}-{mode}", source_sha256=source, codec=codec, mode=mode,
                        width=w, height=h, format=fmt, fps_num=fps, fps_den=1, frames=n,
                        start_frame=0, settings_sha256="c"*64)
        item = dict(bytes=12)
        if group == "screen":
            result = dict(codec=codec, mode_key=mode, mode=mode, vector=name, filename=self.filenames[name],
                          width=w, height=h, frames=n, format=fmt, source_fps=fps,
                          seconds=1.0, fps=float(n), duration_seconds=n/fps, bitrate_kbps=96/(n/fps)/1000,
                          psnr_all_mean=40.0, bitstream_sha256="b"*64, recon_sha256=source,
                          reference_status="PASS", reference_sha256=source, log="synthetic")
            self.matrix_data["results"].append(result | item)
        if group == "dashcam":
            pin = dict(bytes=w*h*n*3, sha256=source)
            self.dashcam_data["rows"].append(dict(name=name, width=w, height=h, frames=n, codec=codec,
                status="PASS", source=pin, internal=pin, reference=pin, encoded=item | {"sha256":"b"*64}))
        self.conditions.append(dict(group=group, asset=name, identity=identity, bitstream_sha256="b"*64, roles={}))
        checks = dict.fromkeys(score.CHECKS, "pass")
        if mode == "lossless":
            checks["lossless_exact"] = "pass"
        sample = lambda role,n: dict(role=role, encoded_bits=96, user_seconds=1.0, receipt_sha256=f"{n:064x}")
        pairs = [{"ordinal":1, "samples":[sample("old",1),sample("new",2)]},
                 {"ordinal":2, "samples":[sample("new",3),sample("old",4)]}]
        comparison = dict(status="paired", evidence_sha256="d"*64, checks=checks, pairs=pairs)
        if mode == "lossy":
            comparison["quality"] = dict(method="equivalent-measured-point", predeclared=True,
                plan_sha256="a"*64, evidence_sha256="a"*64, checks={
                    key:dict(metric="Measured error", unit="error", old=1, new=1, max_abs_delta=0, risk="pass")
                    for key in score.QUALITY})
        self.payload["rows"].append(dict(identity=identity, candidate_binary_sha256=sha(self.ff),
            comparisons={role: comparison | {"reference_binary_sha256": tag*64}
                         for role, tag in (("parent","e"),("fixed","f"))}))

    def seal(self, *, owner_exception=False, policy="a"*64):
        self.registry["attestations"].clear()
        self.registry["exceptions"].clear()
        for condition, row in zip(self.conditions, self.payload["rows"], strict=True):
            for role, comp in row["comparisons"].items():
                key = score.comparison_key(row["identity"], row["candidate_binary_sha256"], role, comp)
                record = dict(comparison_sha256=key, receipt_sha256="b"*64, reviewer="test reviewer")
                self.registry["attestations"].append(record)
                exact = (owner_exception and condition["asset"] == "screen_wayland_activity_rgb"
                         and row["identity"]["codec"] == "av2" and row["identity"]["mode"] == "lossless"
                         and role == "parent")
                if exact:
                    self.registry["exceptions"].append(record | dict(decision="accept-exact-tradeoff", scope="exact test"))
                status = score.evaluate_comparison(row["identity"], row["candidate_binary_sha256"], role,
                    comp, ({key:record}, {}), "test")["outcome"]
                condition["roles"][role] = dict(binary_sha256=comp["reference_binary_sha256"],
                    comparison_sha256=key, review_receipt_sha256=record["receipt_sha256"], outcome=status,
                    decision="exact-exception" if exact else "within-tolerances",
                    max_bits_increase_pct=0, max_user_cpu_increase_pct=0)
        aom_receipts = {}
        for codec in aom.CODECS:
            for mode in aom.MODES:
                cases = []
                for case in self.aom_cases:
                    settings = dict(gop="-1", lossless=str(mode == "lossless").lower(),
                                    qp="default" if mode == "lossless" else str(self.aom_settings[f"{codec}_qp"]))
                    if codec == "vvc":
                        settings.update({"fast-search": "lossless-speed", "profile": "auto"})
                    raw = case["frames"] * aom.vectors.raw_frame_len_for_format(case["width"], case["height"], case["format"])
                    cases.append(case | dict(effective_settings=settings, reference_status="PASS",
                        encoded_bytes=12, encoded_sha256="b"*64, recon_sha256="b"*64, reference_sha256="b"*64,
                        recon_bytes=raw, reference_bytes=raw, lossless_source_exact=mode == "lossless"))
                label = f"release-aomctc-{codec}-{mode}"
                child = dict(version=aom.VERSION, codec=codec, mode=mode, ff_sha256=sha(self.ff),
                             decoder=dict(self.dec[codec]), cases=cases)
                if getattr(self, "alter_aom_child", None):
                    self.alter_aom_child(label, child)
                aom_receipts[label] = write(self.logs / f"{label}.json", child)
        receipt_sha = write(self.receipt, dict(run_name=self.run_name, identity=self.identity, steps=self.steps,
                                              matrix_sha256=write(self.matrix, self.matrix_data), aom_receipts=aom_receipts))
        pin = lambda path, data: dict(path=path.name, sha256=write(path,data))
        return write(self.contract, dict(version=campaign.VERSION, policy_sha256=policy, candidate=self.candidate,
            prerelease_receipt_sha256=receipt_sha, matrix_settings=self.header, metric_version=score.VERSION,
            score_input=pin(self.score_file,self.payload), trust=pin(self.trust_file,self.registry),
            dashcam=pin(self.dashcam,self.dashcam_data), conditions=self.conditions))

    def invoke(self, digest, *extra):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(pre, "REPO_ROOT", self.repo), patch.dict(os.environ, self.env), redirect_stdout(stdout), redirect_stderr(stderr):
            code = pre.main([*self.argv, "--qualified-campaign", str(self.contract), "--campaign-sha256", digest, *extra])
        return code, stderr.getvalue()

    def test_normal_route_and_provisional_rerender(self):
        self.assertEqual(self.invoke(self.seal())[0],0)
        report = self.run / "pre-release-validation.md"
        self.assertIn("candidate preview only",report.read_text())
        with patch.object(pre,"REPO_ROOT",self.repo), patch.dict(os.environ,self.env), redirect_stdout(io.StringIO()):
            self.assertEqual(pre.main([*self.argv,"--report-only"]),0)
        self.assertIn("Provisional evidence only",report.read_text())

    def test_coherent_narrowing_with_new_candidate_digest(self):
        # A self-consistent smaller candidate matrix, score and contract cannot replace the fixed inventory.
        for i in reversed(range(4)):
            self.conditions.pop(i)
            self.payload["rows"].pop(i)
            self.matrix_data["results"].pop(i)
        status, reason = self.invoke(self.seal())
        self.assertEqual(status,1)
        self.assertIn("coverage",reason)

    def test_rebased_candidate_and_rebased_campaign_digest(self):
        original = self.seal()
        self.ff.write_text("different candidate")
        self.assertEqual(self.invoke(original)[0],1)
        self.ff.write_text("candidate staged artifact")
        self.conditions[-1]["asset"] = "swapped-neighbor"
        self.seal()
        self.assertIn("approved SHA-256 mismatch",self.invoke(original)[1])

    def test_neighbor_breach_cannot_hide_behind_c09_exception(self):
        target = self.payload["rows"][-1]["comparisons"]["parent"]
        target["pairs"] = json.loads(json.dumps(target["pairs"]))
        for pair in target["pairs"]:
            for sample in pair["samples"]:
                if sample["role"] == "new":
                    sample["user_seconds"] = 1.1
        status, reason = self.invoke(self.seal(owner_exception=True))
        self.assertEqual(status,1)
        self.assertIn("component tolerance breached",reason)

    def test_missing_neighbor_and_unresolved_matrix_field(self):
        self.conditions.pop()
        self.payload["rows"].pop()
        self.assertEqual(self.invoke(self.seal())[0],1)
        self.add_condition("neighbor", "restored", "av2","lossless",(8,8,2,"yuv420p8",15))
        del self.matrix_data["results"][0]["bitrate_kbps"]
        self.assertIn("bitrate_kbps",self.invoke(self.seal())[1])

    def install_reviewer(self, *, future_policy=False, start_at="2021-01-01T00:00:00Z"):
        source = Path(pre.__file__).resolve().parents[1]
        installation = self.root / "reviewer"
        installation.mkdir()
        manifest = installation / "VERIFIER.sha256"
        lines = []
        for relative in review.VERIFIER_FILES:
            file = installation / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / relative, file)
            lines.append(f"{sha(file)}  {relative}\n")
        manifest.write_text("".join(lines))
        digest = self.seal()
        result = campaign.evaluate(self.contract, digest, json.loads(self.contract.read_bytes()), self.candidate,
                                   sha(self.receipt), self.matrix_data, self.dec)
        policy = installation / "policy.json"
        roster = installation / "aom-roster.json"
        roster_sha = write(roster, dict(pins={"ORIGINAL.csv": sha(self.aom_manifest)},
                                      settings=self.aom_settings, cases=self.aom_cases))
        screenshot_roster = installation / "screenshots.json"
        screenshot_sha = write(screenshot_roster, {"version":1,"sets":self.screenshot_sets})
        definition = dict(screenshot_roster=dict(path=screenshot_roster.name,sha256=screenshot_sha), aom_roster=dict(path=roster.name, sha256=roster_sha), version=1, active_from="2020-01-01T00:00:00Z",
                          policy_conditions_sha256=result["policy_conditions_sha256"])
        policy_sha = write(policy, definition)
        if future_policy:
            for name in ("diff", "approval"):
                (installation / name).write_text("independently held transition evidence")
            old = policy
            policy = installation / "next-policy.json"
            policy_sha = write(policy, definition | dict(version=2, active_from="2022-01-01T00:00:00Z",
                transition=dict(previous=dict(path=old.name, sha256=sha(old)), reason="prospective policy",
                    diff=dict(path="diff", sha256=sha(installation / "diff")),
                    independent_approval=dict(path="approval", sha256=sha(installation / "approval")),
                    approved_at="2021-08-01T00:00:00Z")))
        protected_contract = installation / "campaign.json"
        self.seal(policy=policy_sha)
        for file in (self.contract, self.score_file, self.trust_file, self.dashcam):
            shutil.copyfile(file, installation / file.name)
        start = installation / "start.json"
        start_sha = write(start, dict(campaign_started_at=start_at, run_name=self.run_name,
            approved_at="2020-12-31T00:00:00Z", candidate=self.candidate,
            policy_sha256=policy_sha, baseline_roles_sha256=result["baseline_roles_sha256"]))
        self.promotion = installation / "promotion.json"
        self.authority = installation / "authority.json"
        authority_sha = write(self.authority, dict(candidate_repo=str(self.repo),
            campaign=dict(path=protected_contract.name, sha256=sha(protected_contract)),
            policy=dict(path=policy.name, sha256=policy_sha), preapproval=dict(path=start.name, sha256=start_sha),
            prerelease_args=self.argv, promotion_receipt=self.promotion.name,
            acquisition={"worker":"unused-in-receipt-test","receipt":"acquisition.json"}))
        for item in installation.rglob("*"):
            item.chmod(0o700 if item.is_dir() else 0o600)
        installation.chmod(0o700)
        self.reviewer_command = [sys.executable, "-I", str(installation / "scripts/review_release_campaign.py"),
            "--verifier-manifest", str(manifest), "--verifier-sha256", sha(manifest),
            "--authority", str(self.authority), "--authority-sha256", authority_sha]
        self.bind_acquisition_fixture()

    def bind_acquisition_fixture(self):
        # Receipt-verification tests supply an independently constructed completed fixture.
        # The separate launcher tests exercise create-once acquisition and handoff.
        installation = self.authority.parent
        authority = json.loads(self.authority.read_bytes())
        policy = json.loads((installation/authority["policy"]["path"]).read_bytes())
        started = installation/"acquisition.json.started"
        scope = {name:authority[name] for name in ("candidate_repo","policy","preapproval","prerelease_args","acquisition")}
        binding = dict(acquisition_scope_sha256=score.canonical_digest(scope),
                       verifier_sha256=sha(installation/"VERIFIER.sha256"),
                       preapproval_sha256=authority["preapproval"]["sha256"],
                       roster_sha256=policy["screenshot_roster"]["sha256"],run_name=self.run_name,
                       effective_sets=self.screenshot_sets)
        write(started,binding | {"started_at":"2024-01-01T00:00:00Z",
                    "active_registry_sha256":"b"*64,"policy_index_sha256":"c"*64})
        started.chmod(0o600)
        write(installation/"acquisition.json",binding | {
            "start_sha256":sha(started),"live_receipt_sha256":sha(self.receipt),
            "completed_at":"2024-01-01T00:10:00Z"})
        (installation/"acquisition.json").chmod(0o600)

    def official(self, *flags):
        return subprocess.run([*self.reviewer_command, *flags], env=os.environ | self.env, capture_output=True, text=True)

    def test_new_protected_acquire_holds_without_screenshot_authority(self):
        self.install_reviewer()
        authority = json.loads(self.authority.read_bytes())
        policy_path = self.authority.parent / authority["policy"]["path"]
        policy = json.loads(policy_path.read_bytes())
        del policy["screenshot_roster"]
        authority["policy"]["sha256"] = write(policy_path, policy)
        start_path = self.authority.parent / authority["preapproval"]["path"]
        approval = json.loads(start_path.read_bytes())
        approval["policy_sha256"] = authority["policy"]["sha256"]
        authority["preapproval"]["sha256"] = write(start_path, approval)
        del authority["acquisition"]
        self.reviewer_command[-1] = write(self.authority, authority)
        status = self.official()
        self.assertEqual(status.returncode, 1)
        self.assertIn("require an authentic screenshot roster", status.stderr)
        self.assertFalse(self.promotion.exists())

    def test_live_shadow_or_changed_screenshot_inputs_hold_issue_and_consume(self):
        self.install_reviewer()
        issued = self.official()
        self.assertEqual(issued.returncode, 0, issued.stderr)
        name = pre.GEOMETRY_SWEEP_SETS[0]
        original = self.sets / f"{name}.csv"
        local = self.sets / "local"
        local.mkdir(mode=0o700)
        shadow = local / original.name
        shutil.copyfile(original, shadow)
        for flags in ((), ("--consume",)):
            with self.subTest(flags=flags):
                status = self.official(*flags)
                self.assertEqual(status.returncode, 1)
                self.assertIn("effective screenshot manifest differs", status.stderr)
        shadow.unlink()
        original.write_bytes(original.read_bytes().replace(b"black",b"checker"))
        status = self.official("--consume")
        self.assertEqual(status.returncode, 1)
        self.assertIn("screenshot manifest bytes differ",status.stderr)

    def test_acquire_orders_protected_start_before_unprivileged_handoff(self):
        self.install_reviewer()
        installation = self.authority.parent
        authority = json.loads(self.authority.read_bytes())
        self.repo.chmod(0o755)
        (self.repo/"scripts").chmod(0o755)
        for path in (self.repo/"scripts").glob("*.py"):
            path.chmod(0o644)
        (self.repo/"verification/reference_codecs").mkdir(parents=True,mode=0o755)
        (self.repo/"verification").chmod(0o755)
        self.ff.chmod(0o644)
        authority["acquisition"]["worker"] = "synthetic-unprivileged-worker"
        self.reviewer_command[-1] = write(self.authority, authority)
        prospective = self.authority.with_name("prospective.json")
        prospective_hash = write(prospective, {
            key:value for key,value in authority.items() if key not in ("campaign","promotion_receipt")
        })
        prospective.chmod(0o600)
        policy = installation/authority["policy"]["path"]
        entry = json.loads(policy.read_bytes())
        index = self.root/"POLICIES.json"
        index_sha = write(index,{"policies":[{"active_from":entry["active_from"],"sha256":sha(policy)}]})
        index.chmod(0o600)
        active = self.root/"ACTIVE-VERIFIER.json"
        write(active,dict(installation=installation.name,policy_index_sha256=index_sha,
                          verifier_manifest_sha256=sha(installation/"VERIFIER.sha256")))
        active.chmod(0o600)
        argv = [*self.reviewer_command[2:-3], str(prospective), "--authority-sha256", prospective_hash,
                "--active-config",str(active),"--acquire"]
        acquired = installation/"acquisition.json"
        started = installation/"acquisition.json.started"
        acquired.unlink()
        started.unlink()
        completed_fixture = self.root/"completed-fixture"
        self.run.rename(completed_fixture)
        calls = []
        real_run = subprocess.run

        def handoff(argv, *args, **kwargs):
            if argv[0] != "/usr/bin/sudo":
                return real_run(argv, *args, **kwargs)
            self.assertEqual(argv[:6],
                ["/usr/bin/sudo","-n","-u","synthetic-unprivileged-worker","--","/usr/bin/env"])
            self.assertIn(str(self.repo/"scripts/prerelease_validation.py"),argv)
            self.assertEqual(kwargs["cwd"],self.repo)
            self.assertTrue(started.is_file())
            self.assertFalse(acquired.exists())
            completed_fixture.rename(self.run)
            calls.append(argv)
            return subprocess.CompletedProcess(argv,0)

        worker = argparse.Namespace(pw_name="synthetic-unprivileged-worker",pw_uid=os.geteuid()+1,
                                    pw_dir=str(self.root))
        with (
            patch.object(review,"__file__",str(installation/"scripts/review_release_campaign.py")),
            patch.object(review.pwd,"getpwnam",return_value=worker),
            patch.object(review.subprocess,"run",side_effect=handoff),
            patch.object(sys,"argv",argv),
            patch.dict(os.environ,self.env),
        ):
            valid_index = index.read_bytes()
            valid_active = active.read_bytes()
            newer = {"active_from":"2021-02-01T00:00:00Z","sha256":"0"*64}
            index_sha = write(index,{"policies":[*json.loads(valid_index)["policies"],newer]})
            write(active,json.loads(valid_active) | {"policy_index_sha256": index_sha})
            error=io.StringIO()
            with redirect_stderr(error), self.assertRaises(SystemExit) as held:
                review.main()
            self.assertEqual(held.exception.code,1)
            self.assertIn("applicable active registry entry",error.getvalue())
            self.assertFalse(started.exists())
            self.assertFalse(calls)
            index.write_bytes(valid_index)
            active.write_bytes(valid_active)
            real_verify = screenshots.verify

            def verify_then_activate(*args):
                pins = real_verify(*args)
                index_sha = write(index,{"policies":[*json.loads(valid_index)["policies"],newer]})
                write(active,json.loads(valid_active) | {"policy_index_sha256":index_sha})
                return pins

            error = io.StringIO()
            with patch.object(screenshots,"verify",side_effect=verify_then_activate):
                with redirect_stderr(error), self.assertRaises(SystemExit) as held:
                    review.main()
            self.assertEqual(held.exception.code,1)
            self.assertIn("applicable active registry entry",error.getvalue())
            self.assertFalse(started.exists())
            self.assertFalse(calls)
            index.write_bytes(valid_index)
            active.write_bytes(valid_active)
            self.assertEqual(review.main(),0)
        self.assertEqual(len(calls),1)
        self.assertEqual(json.loads(acquired.read_text())["live_receipt_sha256"],sha(self.receipt))
        verdict=self.official()
        self.assertEqual(verdict.returncode,0,verdict.stderr)

    def test_new_issue_requires_exact_protected_completed_launch(self):
        self.install_reviewer()
        acquisition = self.authority.parent / "acquisition.json"
        original = acquisition.read_bytes()
        acquisition.unlink()
        status = self.official()
        self.assertEqual(status.returncode, 1)
        self.assertIn(acquisition.name,status.stderr)
        acquisition.write_bytes(original)
        acquisition.chmod(0o600)
        self.receipt.write_bytes(self.receipt.read_bytes()+b" ")
        status = self.official()
        self.assertEqual(status.returncode, 1)
        self.assertIn("completion differs from live screenshot inputs",status.stderr)

    def test_protected_positive_and_create_once(self):
        self.install_reviewer()
        status = self.official()
        self.assertEqual(status.returncode, 0, status.stderr)
        initial = self.promotion.read_bytes()
        result = json.loads(initial)
        self.assertEqual(result["verdict"], "qualified-for-promotion")
        self.assertEqual(result["candidate"], self.candidate)
        self.assertEqual(result["conditions"], 29)
        self.assertEqual(result["aom_cases"], 60)
        self.assertEqual(self.official().returncode, 1)
        self.assertEqual(self.promotion.read_bytes(), initial)

    def test_always_success_candidate_and_coherent_repins_never_authorize(self):
        self.install_reviewer()
        candidate_checker = self.repo / "scripts" / "prerelease_validation.py"
        candidate_checker.write_text('print("qualified-for-promotion")\n')
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "replace checker")
        self.ff.write_text("replaced binary")
        self.candidate = campaign.source_identity(self.repo) | {"binary_sha256": sha(self.ff)}
        self.dashcam_data["ff"]["sha256"] = sha(self.ff)
        for row in self.payload["rows"]:
            row["candidate_binary_sha256"] = sha(self.ff)
        with patch.dict(os.environ, self.env):
            self.identity = pre.evidence_identity(self.evidence_args)
        forged = self.seal()
        self.bind_acquisition_fixture()
        claimed = subprocess.check_output([sys.executable, str(candidate_checker)], text=True).strip()
        self.assertEqual(claimed, "qualified-for-promotion")
        (self.repo / "promotion.json").write_text(json.dumps(
            {"verdict": claimed, "candidate": self.candidate, "campaign_sha256": forged}))
        result = self.official()
        self.assertEqual(result.returncode, 1)
        self.assertIn("approved SHA-256 mismatch", result.stderr)
        self.assertFalse(self.promotion.exists())

    def test_policy_transition_cannot_rescue_earlier_acquisition(self):
        self.install_reviewer(future_policy=True)
        result = self.official()
        self.assertEqual(result.returncode, 1)
        self.assertIn("policy was not effective", result.stderr)
        self.assertFalse(self.promotion.exists())

    def test_resealed_measured_campaign_cannot_replace_frozen_neighbor_settings(self):
        self.install_reviewer()
        authority = json.loads(self.authority.read_bytes())
        policy_sha = authority["policy"]["sha256"]
        self.conditions[-1]["identity"]["settings_sha256"] = "9"*64
        self.seal(policy=policy_sha)
        for file in (self.contract, self.score_file, self.trust_file, self.dashcam):
            shutil.copyfile(file, self.authority.parent / file.name)
        authority["campaign"]["sha256"] = sha(self.contract)
        self.reviewer_command[-1] = write(self.authority, authority)
        self.bind_acquisition_fixture()
        result = self.official()
        self.assertEqual(result.returncode, 1)
        self.assertIn("differ from the active protected policy", result.stderr)
        self.assertFalse(self.promotion.exists())

    def test_make_qualified_route_runs_without_live_children(self):
        source = Path(pre.__file__).resolve().parents[1]
        for relative in review.VERIFIER_FILES:
            target = self.repo / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source / relative, target)
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "candidate scripts")
        self.candidate = campaign.source_identity(self.repo) | {"binary_sha256": sha(self.ff)}
        with patch.dict(os.environ, self.env):
            self.identity = pre.evidence_identity(self.evidence_args)
        digest = self.seal()
        cmd = ["make", "-f", str(source / "Makefile"), "pre-release-validation",
               f"AOMCTC_ROOT={self.root}", f"BUILD_BINARY={self.ff}", f"VALIDATION_SET_DIR={self.sets}",
               f"VALIDATION_OUT_DIR={self.evidence_args.vector_dir}",
               f"VALIDATION_ENCODED_DIR={self.evidence_args.encoded_dir}",
               f"VALIDATION_LOG_DIR={self.evidence_args.validation_log_dir}",
               f"PRE_RELEASE_OUT_DIR={self.output}", f"PRE_RELEASE_RUN={self.run_name}",
               f"PRE_RELEASE_QUALIFIED_CAMPAIGN={self.contract}", f"PRE_RELEASE_CAMPAIGN_SHA256={digest}"]
        official = subprocess.run(cmd, cwd=self.repo, env=os.environ | self.env, capture_output=True, text=True)
        self.assertEqual(official.returncode, 0, official.stderr)
        self.assertIn("qualified campaign preview", official.stdout)
        cmd[-1] = "PRE_RELEASE_CAMPAIGN_SHA256=" + "0"*64
        held = subprocess.run(cmd, cwd=self.repo, env=os.environ | self.env, capture_output=True, text=True)
        self.assertNotEqual(held.returncode, 0)
        self.assertIn("approved SHA-256 mismatch", held.stderr)

    def test_consume_requires_protected_receipt_and_unchanged_candidate(self):
        self.install_reviewer()
        status = self.official()
        self.assertEqual(status.returncode, 0, status.stderr)
        receipt = self.promotion.read_bytes()
        status = self.official("--consume")
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(self.promotion.read_bytes(), receipt)

        (self.repo / self.promotion.name).write_bytes(receipt)
        self.promotion.unlink()
        status = self.official("--consume")
        self.assertEqual(status.returncode, 1)
        self.assertIn(self.promotion.name, status.stderr)
        self.assertFalse(self.promotion.exists())

        self.promotion.write_bytes(receipt)
        self.promotion.chmod(0o600)
        attempted = json.loads(receipt)
        attempted["authority_sha256"] = "b" * 64
        write(self.promotion, attempted)
        status = self.official("--consume")
        self.assertEqual(status.returncode, 1)
        self.assertIn("receipt differs from current verification", status.stderr)
        self.promotion.write_bytes(receipt)
        self.ff.write_bytes(b"post-approval swap")
        status = self.official("--consume")
        self.assertEqual(status.returncode, 1)
        self.assertIn("differs", status.stderr)
        self.assertEqual(self.promotion.read_bytes(), receipt)

    def test_verifier_zero_without_callback_cannot_issue_or_consume(self):
        self.install_reviewer()
        installation = self.authority.parent
        script = installation / "scripts/prerelease_validation.py"
        with script.open("a") as stream:
            stream.write("\ndef main(*args, **kwargs):\n    return 0\n")
        manifest = installation / "VERIFIER.sha256"
        original = manifest.read_text().splitlines()
        manifest.write_text("".join(
            f"{sha(script)}  scripts/prerelease_validation.py\n" if line.endswith("scripts/prerelease_validation.py")
            else line + "\n" for line in original
        ))
        self.reviewer_command[self.reviewer_command.index("--verifier-sha256") + 1] = sha(manifest)
        self.bind_acquisition_fixture()
        for flags in ((), ("--consume",)):
            with self.subTest(flags=flags):
                status = self.official(*flags)
                self.assertEqual(status.returncode, 1)
                self.assertIn("without complete campaign evidence", status.stderr)
                self.assertNotIn("OK:", status.stdout)
                self.assertFalse(self.promotion.exists())

    def test_prospective_policy_allows_distinct_new_acquisition(self):
        self.install_reviewer()
        status = self.official()
        self.assertEqual(status.returncode, 0, status.stderr)
        old = self.promotion.read_bytes()
        later = QualifiedCampaignTest()
        later.run_name = "new-acquisition"
        self.addCleanup(later.doCleanups)
        later.setUp()
        later.install_reviewer(future_policy=True, start_at="2022-02-01T00:00:00Z")
        self.assertEqual(sha(self.authority.parent / "policy.json"), sha(later.authority.parent / "policy.json"))
        status = later.official()
        self.assertEqual(status.returncode, 0, status.stderr)
        status = later.official("--consume")
        self.assertEqual(status.returncode, 0, status.stderr)
        new = json.loads(later.promotion.read_bytes())
        old_data = json.loads(old)
        self.assertEqual(new["run_name"], later.run_name)
        self.assertNotEqual(new["prerelease_receipt_sha256"], old_data["prerelease_receipt_sha256"])
        self.assertNotEqual(new["policy_sha256"], old_data["policy_sha256"])
        self.assertEqual(self.promotion.read_bytes(), old)

    def test_new_start_cannot_use_preapproval_for_different_run(self):
        self.install_reviewer(future_policy=True, start_at="2022-02-01T00:00:00Z")
        authority = json.loads(self.authority.read_bytes())
        preapproval_path = self.authority.parent / authority["preapproval"]["path"]
        approval = json.loads(preapproval_path.read_bytes())
        approval["run_name"] = "newly-preapproved-acquisition"
        authority["preapproval"]["sha256"] = write(preapproval_path, approval)
        self.reviewer_command[-1] = write(self.authority, authority)
        status = self.official()
        self.assertEqual(status.returncode, 1)
        self.assertIn("live run name differs", status.stderr)
        self.assertFalse(self.promotion.exists())

    def reseal_aom_candidate(self):
        """Re-pin worker evidence and measured campaign while preserving protected policy."""
        authority = json.loads(self.authority.read_bytes())
        self.seal(policy=authority["policy"]["sha256"])
        for file in (self.contract, self.score_file, self.trust_file, self.dashcam):
            shutil.copyfile(file, self.authority.parent / file.name)
        authority["campaign"]["sha256"] = sha(self.contract)
        self.reviewer_command[-1] = write(self.authority, authority)
        self.bind_acquisition_fixture()

    def test_protected_aom_rejects_missing_narrowed_and_swapped_manifests(self):
        self.install_reviewer()
        original = self.aom_manifest.read_text()
        for change in ("missing", "narrowed", "swapped"):
            with self.subTest(change=change):
                if change == "missing":
                    self.aom_manifest.unlink()
                elif change == "narrowed":
                    self.aom_manifest.write_text("\n".join(original.splitlines()[:-1]) + "\n")
                else:
                    self.aom_manifest.write_text(original.replace("SceneComposition_1.y4m", "SceneComposition_2.y4m"))
                with patch.dict(os.environ, self.env):
                    self.identity = pre.evidence_identity(self.evidence_args)
                self.reseal_aom_candidate()
                result = self.official()
                self.assertEqual(result.returncode, 1)
                self.assertIn("AOM manifest", result.stderr)
                self.assertFalse(self.promotion.exists())
                self.aom_manifest.write_text(original)

    def test_protected_aom_rejects_changed_source_after_issue(self):
        self.install_reviewer()
        self.assertEqual(self.official().returncode, 0)
        source = self.root / self.aom_cases[0]["path"].removeprefix("${AOMCTC_ROOT}/")
        source.write_bytes(b"changed")
        result = self.official("--consume")
        self.assertEqual(result.returncode, 1)
        self.assertIn("source missing or changed", result.stderr)

    def test_protected_aom_rejects_resealed_missing_case_and_decoder_change(self):
        self.install_reviewer()
        for edit, reason in (
            (lambda child: child["cases"].pop(), "missing, duplicate or reordered assets"),
            (lambda child: child["decoder"].update(sha256="0"*64), "required decoder differs"),
            (lambda child: child["cases"][0].update(reference_sha256="0"*64), "full required reference"),
        ):
            with self.subTest(reason=reason):
                self.alter_aom_child = lambda label, child: edit(child) if label=="release-aomctc-vvc-lossy" else None
                self.reseal_aom_candidate()
                result = self.official()
                self.assertEqual(result.returncode, 1)
                self.assertIn(reason, result.stderr)
                self.assertFalse(self.promotion.exists())
