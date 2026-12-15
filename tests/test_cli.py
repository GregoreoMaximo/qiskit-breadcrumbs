import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from qiskit import QuantumCircuit, __version__, qpy


def run(*args):
    return subprocess.run([sys.executable, *map(str, args)], capture_output=True, text=True)


class TestCLI(unittest.TestCase):
    def cli(self, *args):
        return run("-m", "qiskit_breadcrumbs.cli", *args)

    def test_gate_drop_end_to_end(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "report"
            result = self.cli("--demo", "--out", path)
            if __version__ == "2.5.0":
                self.assertEqual(result.returncode, 1, result)
                trace = json.loads((path / "trace.json").read_text())
                self.assertEqual(trace["first_observed_divergence"]["pass"],
                                 "CommutativeCancellation")
                self.assertEqual(len(trace["checkpoints"]), 37)
                self.assertIn("Behavior changed", (path / "report.html").read_text())
                repro = run(path / "repro.py")
                self.assertEqual(repro.returncode, 1, repro)
                self.assertIn("expected=0.000000000, actual=0.500000000", repro.stdout)
                self.assertEqual(self.cli("--demo", "--out", path).returncode, 2)
            else:
                self.assertEqual(result.returncode, 0, result)
                self.assertFalse(path.exists())

    def test_user_input_no_replay_and_unsupported(self):
        with tempfile.TemporaryDirectory() as root:
            root = Path(root)
            benign = QuantumCircuit(1)
            benign.h(0)
            benign.h(0)
            unsupported = QuantumCircuit(1, 1)
            unsupported.measure(0, 0)
            for name, circuit in (("benign", benign), ("unsupported", unsupported)):
                source = root / f"{name}.qpy"
                with source.open("wb") as f:
                    qpy.dump(circuit, f)
                report = root / name
                result = self.cli("--input", source, "--basis", "rz,sx,x,cx", "--out", report)
                expected = 0 if name == "benign" else 2
                self.assertEqual(result.returncode, expected, result)
                self.assertFalse(report.exists())
                if name == "benign":
                    result = self.cli("--input", source, "--basis", "rz,sx,x,cx", "--out", report, "--report-all")
                    self.assertEqual(result.returncode, 0, result)
                    self.assertIn("Equivalent under this check", (report / "report.html").read_text())


if __name__ == "__main__":
    unittest.main()
