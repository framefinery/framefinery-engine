from copy import deepcopy
import json
from pathlib import Path
import tempfile
import unittest

from summarize_encoder_instrumentation import TraceSpec, VVC_DIAGNOSTIC_SCOPES, vvc_diagnostic_report


class VvcDiagnosticReportTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.trace = Path(self.directory.name) / "test.jsonl"
        self.base = dict(kind="framefinery.vvc.stats.v1", frame_index=0, stages=[
            dict(name="ctu_quantize", count=1, ns=100),
            dict(name="scc_analyze", count=1, ns=20),
        ])
        self.attribution = dict(
            kind="framefinery.vvc.diagnostic_attribution.v1",
            clock_available=True,
            ctu_bits_sink_enabled=False,
            scopes=[dict(name=name, count=0, ns=None, included_in=parent)
                    for name, parent in VVC_DIAGNOSTIC_SCOPES.items()],
        )
        self.attribution["scopes"][2].update(count=1, ns=20)

    def report(self, *records):
        self.trace.write_text("".join(json.dumps(row) + "\n" for row in records))
        return vvc_diagnostic_report([TraceSpec("fixture", "local", self.trace)])

    def test_legacy_attribution_unavailable(self):
        result = self.report(self.base)
        self.assertIsNone(result["ordinary_encode_time_ns"])
        self.assertIsNone(result["frames"][0]["diagnostic_attribution"])

    def test_versioned_attribution_keeps_inclusive_scope(self):
        frame = self.base | {"diagnostic_attribution": self.attribution}
        result = self.report(frame)
        self.assertEqual(result["frames"][0]["diagnostic_attribution"], self.attribution)
        self.assertIsNone(result["ordinary_encode_time_ns"])

    def test_invalid_attribution_is_rejected(self):
        for key, value in (("ns", 0), ("count", True), ("included_in", None)):
            record = deepcopy(self.attribution)
            record["scopes"][2][key] = value
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "invalid VVC diagnostic"):
                self.report(self.base | {"diagnostic_attribution": record})
        record = deepcopy(self.attribution)
        record["scopes"][3].update(count=1, ns=10)
        with self.assertRaisesRegex(ValueError, "invalid VVC diagnostic"):
            self.report(self.base | {"diagnostic_attribution": record})
        record = deepcopy(self.attribution)
        record["clock_available"] = False
        with self.assertRaisesRegex(ValueError, "invalid VVC diagnostic"):
            self.report(self.base | {"diagnostic_attribution": record})
        with self.assertRaisesRegex(ValueError, "invalid VVC diagnostic"):
            self.report(self.base | {"diagnostic_attribution": None})


if __name__ == "__main__":
    unittest.main()
