"""Exercise failure propagation through the public Make geometry target."""

import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class GeometryGateTests(unittest.TestCase):
    def sweep(self, fail):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            invocations = directory / "invocations"
            child = directory / "validation_stub.py"
            child.write_text(
                "from pathlib import Path\n"
                "import sys\n"
                "name = next(item for item in sys.argv[3:] if item in ('first-set', 'second-set'))\n"
                "with Path(sys.argv[1]).open('a') as log:\n"
                "    log.write(name + '\\n')\n"
                "raise SystemExit(7 if name == sys.argv[2] else 0)\n"
            )
            env = os.environ.copy()
            for name in ("MAKEFLAGS", "MFLAGS", "MAKEOVERRIDES"):
                env.pop(name, None)
            make = subprocess.run(
                ["make", "-o", "build", "validate-geometry-sweep",
                 "GEOMETRY_SWEEP_CODECS=av2", "GEOMETRY_SWEEP_MODES=lossless",
                 "GEOMETRY_SWEEP_SETS=first-set second-set",
                 "PYTHON=" + shlex.join([sys.executable, str(child), str(invocations), fail])],
                cwd=ROOT, env=env, capture_output=True, text=True, check=False, timeout=20,
            )
            return make, invocations.read_text().splitlines()

    def test_first_failure_stops_sweep_and_propagates(self):
        make, calls = self.sweep("first-set")
        self.assertNotEqual(make.returncode, 0, make.stdout + make.stderr)
        self.assertEqual(calls, ["first-set"])

    def test_success_runs_all_geometry_sets(self):
        make, calls = self.sweep("")
        self.assertEqual(make.returncode, 0, make.stdout + make.stderr)
        self.assertEqual(calls, ["first-set", "second-set"])


if __name__ == "__main__":
    unittest.main()
