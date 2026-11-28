"""Portable validation for advisory release scoring, with no encoder dependency."""

import json
from pathlib import Path
import tempfile
import unittest

import release_score as score


class ReleaseScoreTest(unittest.TestCase):
    def setUp(self):
        self.identity = dict(id="known-row", source_sha256="a"*64, codec="av2", mode="lossless",
                             width=1920, height=1080, format="yuv420p8", fps_num=30, fps_den=1,
                             start_frame=0, frames=130, settings_sha256="b"*64)
        self.candidate = "c"*64
        self.comparison = dict(status="paired", reference_binary_sha256="d"*64,
                               evidence_sha256="e"*64, checks={name:"pass" for name in
                                                               (*score.CHECKS, "lossless_exact")},
                               pairs=[
            {"ordinal":1, "samples":[self.sample("old",160,10,1),self.sample("new",80,20,2)]},
            {"ordinal":2, "samples":[self.sample("new",80,20,3),self.sample("old",160,10,4)]},
        ])

    def sample(self, role, bits, cpu, n):
        return dict(role=role, encoded_bits=bits, user_seconds=cpu, receipt_sha256=f"{n:064x}")

    def trust(self, role="parent"):
        key = score.comparison_key(self.identity,self.candidate,role,self.comparison)
        return key, ({key:{"comparison_sha256":key, "reviewer":"reviewer", "receipt_sha256":"f"*64}},{})

    def evaluate(self, trust=None, role="parent"):
        if trust is None:
            _,trust = self.trust(role)
        return score.evaluate_comparison(self.identity,self.candidate,role,self.comparison,trust,"comparison")

    def lossy(self):
        self.identity["mode"]="lossy"
        del self.comparison["checks"]["lossless_exact"]

    def add_quality(self):
        self.comparison["quality"]=dict(method="equivalent-measured-point",predeclared=True,
             plan_sha256="a"*64,evidence_sha256="b"*64,
             checks={name:dict(metric="reviewed quality",unit="dB",old=40,new=40.05,max_abs_delta=0.1,risk="pass")
                     for name in score.QUALITY})

    def test_equal_log_weights_and_order(self):
        result=self.evaluate()
        self.assertEqual(result["outcome"],"borderline")
        self.assertAlmostEqual(result["intervals"]["bits_log2"]["median"],1)
        self.assertAlmostEqual(result["intervals"]["user_cpu_log2"]["median"],-1)
        self.assertAlmostEqual(result["intervals"]["score"]["median"],0)
        self.assertTrue(result["review_flags"]["opposing_components"])
        self.assertEqual(result["ordered_pairs"],self.comparison["pairs"])

    def test_direction_has_separate_role_attestation(self):
        _,trust=self.trust()
        self.assertEqual(self.evaluate(trust,role="fixed")["outcome"],"held")
        self.assertEqual(self.evaluate(role="fixed")["outcome"],"borderline")

    def test_modified_sample_invalidates_trust(self):
        _,trust=self.trust()
        self.comparison["pairs"][0]["samples"][1]["encoded_bits"]=1
        self.assertEqual(self.evaluate(trust)["outcome"],"held")

    def test_correctness_and_full_ref_cannot_be_overridden(self):
        for gate in ("correctness","full_reference","required_features","resource_guards","lossless_exact"):
            with self.subTest(gate=gate):
                self.comparison["checks"][gate]="fail"
                key,trust=self.trust()
                trust[1][key]={"decision":"accept-exact-tradeoff"}
                result=self.evaluate(trust)
                self.assertEqual(result["outcome"],"held")
                self.assertNotIn("intervals",result)
                self.assertEqual(result["next_review"], "resolve-held-gates")
                self.assertEqual(result["exact_exception"]["decision"], "accept-exact-tradeoff")
                self.assertFalse(result["exact_exception"]["applicable"])
                self.assertIn("nonapplicable_reason", result["exact_exception"])
                self.comparison["checks"][gate]="pass"

    def test_exact_exception_is_advisory(self):
        key,trust=self.trust()
        exception = {"decision":"accept-exact-tradeoff"}
        trust[1][key]=exception
        result=self.evaluate(trust)
        self.assertEqual(result["outcome"],"borderline")
        self.assertEqual(result["exact_exception"], exception | {"applicable": True})
        self.assertEqual(result["next_review"], "operator-review-required")

    def test_favorable_combined_requires_operator_review_of_cpu_regression(self):
        self.comparison["pairs"][0]["samples"][1]["encoded_bits"] = 40
        self.comparison["pairs"][1]["samples"][0]["encoded_bits"] = 40
        result = self.evaluate()
        self.assertEqual(result["outcome"], "review-favorable")
        self.assertEqual(result["next_review"], "operator-review-required")
        self.assertTrue(result["review_flags"]["higher_user_cpu_observed"])
        self.assertTrue(result["review_flags"]["opposing_components"])
        self.assertFalse(result["review_flags"]["larger_bitstream_observed"])

    def test_larger_bitstream_and_cross_pair_component_uncertainty(self):
        self.comparison["pairs"][0]["samples"][1]["encoded_bits"] = 200
        self.comparison["pairs"][0]["samples"][1]["user_seconds"] = 8
        result = self.evaluate()
        self.assertEqual(result["next_review"], "operator-review-required")
        self.assertTrue(result["review_flags"]["larger_bitstream_observed"])
        self.assertTrue(result["review_flags"]["bits_direction_uncertain"])
        self.assertTrue(result["review_flags"]["user_cpu_direction_uncertain"])

    def test_unavailable_explains_evidence_gap(self):
        self.comparison = dict(status="unavailable", reason="historical fixed evidence only")
        result = self.evaluate()
        self.assertEqual(result["next_review"], "obtain-matched-evidence")
        self.assertNotIn("intervals", result)

    def test_counterbalance_and_duplicate_receipt(self):
        self.comparison["pairs"][1]["samples"].reverse()
        self.assertIn("no reversed-order pair",self.evaluate()["reasons"])
        self.comparison["pairs"][1]["samples"][0]["receipt_sha256"]="1".zfill(64)
        with self.assertRaisesRegex(score.InputError,"sample receipts must be unique"):
            self.evaluate()

    def test_invalid_and_unknown_sample_fields(self):
        sample=self.comparison["pairs"][0]["samples"][0]
        for value in (True,-1,0):
            sample["user_seconds"]=value
            with self.assertRaisesRegex(score.InputError,"positive finite"):
                self.evaluate()
        sample["user_seconds"]=1
        sample["wall_seconds"]=1
        with self.assertRaisesRegex(score.InputError,"unknown fields"):
            self.evaluate()

    def test_lossy_incomplete_and_quality_is_noncompensatory(self):
        self.lossy()
        self.assertEqual(self.evaluate()["outcome"],"held")
        self.add_quality()
        result=self.evaluate()
        self.assertEqual(result["outcome"],"borderline")
        self.assertAlmostEqual(result["intervals"]["score"]["median"],0)
        self.comparison["quality"]["checks"]["chroma_v"]["new"]=39
        self.assertEqual(self.evaluate()["outcome"],"held")

    def test_lossy_qp_qualification_and_disjoint_rd_support(self):
        self.lossy()
        self.add_quality()
        quality=self.comparison["quality"]
        quality["checks"]["luma"]["metric"]="QP"
        with self.assertRaisesRegex(score.InputError,"not a measured quality metric"):
            self.evaluate()
        quality["checks"]["luma"]["metric"]="luma PSNR"
        quality["method"]="measured-point-in-overlapping-rd-support"
        quality["rd_support"]=dict(axis="luma",old=[38,40],new=[41,45])
        self.assertEqual(self.evaluate()["outcome"],"held")
        quality["rd_support"]=dict(axis="luma",old=[38,42],new=[39,45])
        self.assertEqual(self.evaluate()["outcome"],"borderline")

    def test_inconclusive_vs_unfavorable(self):
        self.comparison["pairs"][1]["samples"][0]["user_seconds"]=25
        self.assertEqual(self.evaluate()["outcome"],"inconclusive")
        self.comparison["pairs"][0]["samples"][1]["user_seconds"]=25
        self.assertEqual(self.evaluate()["outcome"],"review-unfavorable")

    def test_registry_digest_and_duplicate_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            registry=Path(tmp)/"trust.json"
            registry.write_text(json.dumps(dict(version=score.TRUST_VERSION,attestations=[],exceptions=[])))
            with self.assertRaisesRegex(score.InputError,"registry digest mismatch"):
                score.load_trust(registry,"0"*64)
            with self.assertRaisesRegex(score.InputError,"duplicate key"):
                score.load_json(registry,b'{"version": 1, "version": 2}')


if __name__ == "__main__":
    unittest.main()
