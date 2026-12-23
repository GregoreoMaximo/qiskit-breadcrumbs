import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from qiskit import QuantumCircuit, __version__, qpy

from qiskit_breadcrumbs.investigation import _preserves, _reduce, investigate


ROOT = Path(__file__).resolve().parents[1]


class InvestigationTests(unittest.TestCase):
    def test_reduction_requires_the_same_probability_and_pass(self):
        original = {"status": "mismatch", "observed_probability": .4,
                    "first_observed_divergence": {"pass": "UnitarySynthesis", "index": 3}}
        self.assertTrue(_preserves(original, {**original, "first_observed_divergence":
                                             {"pass": "UnitarySynthesis", "index": 1}}))
        self.assertFalse(_preserves(original, {**original, "observed_probability": .5}))
        self.assertFalse(_preserves(original, {**original, "first_observed_divergence":
                                              {"pass": "AnotherPass"}}))
        self.assertFalse(_preserves(original, {"status": "unavailable"}))

    def test_reduction_respects_trial_limit(self):
        circuit = QuantumCircuit(1)
        for _ in range(7):
            circuit.x(0)
        small, _, tried, retained = _reduce(circuit, lambda _: None, 2)
        self.assertEqual((small.size(), tried, retained), (7, 2, 0))
        small, _, tried, retained = _reduce(circuit, lambda _: True, 24)
        self.assertEqual(small.size(), 1)
        self.assertEqual(tried, retained)

    def test_unavailable_build_generates_handoff_without_fix_claim(self):
        circuit = QuantumCircuit(1)
        circuit.x(0)
        with TemporaryDirectory() as temp:
            out = Path(temp) / "investigation"
            result = investigate(circuit, baseline_python=sys.executable,
                                 candidate_python=Path(temp) / "missing-python",
                                 basis_gates=["x"], optimization_level=0, seed_transpiler=17, out=out)
            self.assertEqual(result["outcome"], "unavailable")
            self.assertEqual(result["resume"]["status"], "no_verified_build")
            self.assertIn("Python executable", result["resume"]["next_step"])
            self.assertTrue((out / "captured.qpy").is_file())
            self.assertTrue((out / "issue-draft.md").is_file())
            self.assertIsNone(result["replay_directory"])

    @unittest.skipUnless(__version__ == "2.5.2" and os.environ.get("BREADCRUMBS_FIXED_PYTHON"),
                         "requires baseline 2.5.2 and a separate fixed Python")
    def test_known_qiskit_upgrade_and_reduced_handoff(self):
        fixed = os.environ["BREADCRUMBS_FIXED_PYTHON"]
        with TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run([sys.executable, str(ROOT / "examples/issue_17057.py")], cwd=root, check=True)
            subprocess.run([sys.executable, str(ROOT / "examples/pad_17057.py"),
                            "issue-17057.qpy", "padded.qpy"], cwd=root, check=True)
            for label in ("issue-17057", "padded"):
                with self.subTest(label=label):
                    with (root / f"{label}.qpy").open("rb") as stream:
                        circuit, = qpy.load(stream)
                    out = root / label
                    result = investigate(circuit, baseline_python=sys.executable, candidate_python=fixed,
                                         basis_gates=["cx", "rz", "sx", "x"], optimization_level=0,
                                         seed_transpiler=17, out=out, budget=24)
                    self.assertEqual(result["outcome"], "restored")
                    self.assertEqual(result["resume"]["passing_build"], "candidate")
                    self.assertEqual(result["resume"]["check"], "observable")
                    self.assertEqual(result["resume"]["pin"], "qiskit==2.6.2")
                    self.assertEqual(result["resume"]["recheck_command"], "python original-replay/repro.py")
                    self.assertEqual(result["witness_discovery"]["role"], "baseline")
                    self.assertEqual(result["witness_discovery"]["qiskit_version"], "2.5.2")
                    self.assertIn("all-Z measurement", (out / "report.html").read_text())
                    self.assertIn("all-Z measurement", (out / "issue-draft.md").read_text())
                    self.assertEqual(result["first_observed_divergence"]["pass"], "UnitarySynthesis")
                    self.assertEqual(result["reduction"]["retained_operations"], 1, result["reduction"])
                    bundle = out / result["replay_directory"]
                    before = subprocess.run([sys.executable, str(bundle / "repro.py")], capture_output=True)
                    after = subprocess.run([fixed, str(bundle / "repro.py")], capture_output=True)
                    self.assertEqual(before.returncode, 1, before.stderr)
                    self.assertEqual(after.returncode, 0, after.stderr)
                    self.assertEqual(json.loads((out / "investigation.json").read_text())["outcome"], "restored")
