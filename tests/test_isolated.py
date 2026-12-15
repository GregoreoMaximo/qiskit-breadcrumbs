import hashlib
from importlib.util import find_spec
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from qiskit import QuantumCircuit, __version__, qpy

from qiskit_breadcrumbs.isolated import run_isolated


EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class IsolatedTests(unittest.TestCase):
    @unittest.skipUnless(__version__ == "2.5.2" and find_spec("z3"), "Hoare fixtures use Qiskit 2.5.2 and z3")
    def test_public_hoare_cases_and_replay(self):
        with TemporaryDirectory() as temp:
            root = Path(temp) / "reports"
            report = subprocess.run([sys.executable, str(EXAMPLES / "hoare_cases.py"), "--out", str(root)],
                                    capture_output=True, text=True, timeout=60)
            self.assertEqual(report.returncode, 0, report.stderr)
            for label, gap in [("17056-evolution", .087332193), ("17056-rotation", .022331755),
                               ("16977-dropped-z", 1.0), ("16977-control", 0.0)]:
                with self.subTest(label=label):
                    folder = root / label
                    trace = json.loads((folder / "trace.json").read_text())
                    html = (folder / "report.html").read_text()
                    self.assertEqual(trace["schema_version"], 1)
                    for key, filename in [("input_sha256", "input.qpy"), ("pipeline_sha256", "pipeline.py")]:
                        self.assertEqual(trace[key], hashlib.sha256((folder / filename).read_bytes()).hexdigest())
                    witness = trace["final_witness"]
                    if gap:
                        self.assertEqual(trace["status"], "mismatch")
                        self.assertEqual(trace["first_observed_divergence"]["pass"], "HoareOptimizer")
                        self.assertIn("Behavior changed", html)
                        self.assertAlmostEqual(abs(witness["candidate_probability"] -
                                                   witness["reference_probability"]), gap)
                        if label.startswith("16977"):
                            with (folder / "input.qpy").open("rb") as stream:
                                original, = qpy.load(stream)
                            self.assertEqual(original.count_ops()["measure"], 1)
                            self.assertIn("Pre-measurement quantum state only", html)
                        replay = subprocess.run([sys.executable, str(folder / "repro.py")], cwd=temp,
                                                capture_output=True, text=True, timeout=30)
                        self.assertEqual(replay.returncode, 1, replay.stderr)
                        self.assertIn("expected=", replay.stdout)
                    else:
                        self.assertEqual(trace["status"], "equivalent")
                        self.assertIsNone(witness)
                        self.assertFalse((folder / "repro.py").exists())

    def test_measurement_inside_quantum_work_is_rejected(self):
        circuit = QuantumCircuit(1, 1)
        circuit.measure(0, 0)
        circuit.x(0)
        with TemporaryDirectory() as temp:
            target = Path(temp) / "report"
            with self.assertRaises(ValueError):
                run_isolated(circuit, EXAMPLES / "hoare_pipeline.py", out=target, compare_terminal_prefix=True)
            self.assertFalse(target.exists())
