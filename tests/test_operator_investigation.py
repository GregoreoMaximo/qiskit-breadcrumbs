import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from qiskit import QuantumCircuit, qpy

from qiskit_breadcrumbs._operator_check import operator_error
from qiskit_breadcrumbs.investigation import investigate


ROOT = Path(__file__).resolve().parents[1]


class OperatorInvestigationTests(unittest.TestCase):
    def test_global_phase_is_ignored(self):
        source = QuantumCircuit(1)
        source.h(0)
        equivalent = source.copy()
        equivalent.global_phase = 1.18
        self.assertLess(operator_error(source, equivalent), 1e-12)

    def test_preset_operator_agreement(self):
        source = QuantumCircuit(2)
        source.h(0)
        source.cx(0, 1)
        with TemporaryDirectory() as temp:
            report = investigate(source, baseline_python=sys.executable,
                                 candidate_python=sys.executable, basis_gates=["h", "cx"],
                                 optimization_level=0, seed_transpiler=17, operator_atol=1e-9,
                                 out=Path(temp) / "report")
        self.assertEqual(report["outcome"], "equivalent")
        self.assertEqual(report["resume"]["status"], "no_verified_build")
        self.assertLessEqual(report["candidate"]["operator_error"], 1e-9)
        self.assertIsNone(report["measurement_view"])
        self.assertNotIn("measurement_search", report["candidate"])

    def test_operator_difference_can_be_below_the_measurement_threshold(self):
        source = QuantumCircuit(2)
        source.cp(1e-8, 0, 1)
        with TemporaryDirectory() as temp:
            out = Path(temp) / "report"
            report = investigate(source, baseline_python=sys.executable,
                                 candidate_python=sys.executable, basis_gates=None,
                                 optimization_level=0, seed_transpiler=17, operator_atol=1e-10,
                                 pipeline_file=ROOT / "examples/phase_16864.py", out=out)
            self.assertEqual(report["outcome"], "persists")
            self.assertEqual(report["resume"]["status"], "no_verified_build")
            self.assertGreater(report["baseline"]["operator_error"], 1e-10)
            self.assertIsNone(report["measurement_view"]["witness"])
            self.assertNotIn("checkpoint_probabilities", report["measurement_view"])
            self.assertIn("whole-operation mismatch still applies", (out / "report.html").read_text())

    def test_16864_cli_and_saved_replay_without_breadcrumbs(self):
        source = QuantumCircuit(2)
        source.cp(1e-5, 0, 1)
        candidate = os.environ.get("BREADCRUMBS_FIXED_PYTHON", sys.executable)
        with TemporaryDirectory() as temp:
            path = Path(temp)
            with (path / "input.qpy").open("wb") as stream:
                qpy.dump(source, stream)
            out = path / "report"
            command = [sys.executable, "-m", "qiskit_breadcrumbs.cli", "investigate",
                       "--input", str(path / "input.qpy"), "--pipeline", str(ROOT / "examples/phase_16864.py"),
                       "--baseline-python", sys.executable, "--candidate-python", candidate, "--out", str(out)]
            run = subprocess.run(command + ["--operator-atol", "1e-9"], capture_output=True, text=True, timeout=30)
            self.assertEqual(run.returncode, 1, run.stderr)
            report = json.loads((out / "investigation.json").read_text())
            self.assertEqual(report["outcome"], "persists")
            self.assertEqual(report["first_observed_divergence"]["pass"], "TwoQubitPeepholeOptimization")
            self.assertGreater(report["baseline"]["operator_error"], 1e-9)
            self.assertEqual(report["operator_check"]["absolute_tolerance"], 1e-9)
            view = report["measurement_view"]
            self.assertEqual(view["build"], "baseline")
            self.assertEqual(view["absolute_tolerance"], 1e-6)
            witness = view["witness"]
            self.assertGreater(abs(witness["reference_probability"] - witness["candidate_probability"]), 1e-6)
            self.assertIn("Y", witness["basis_by_qubit"])
            self.assertAlmostEqual(witness["measurement_view"]["max_computational_basis_probability_delta"], 0)
            checkpoint = view["checkpoint_probabilities"]
            self.assertAlmostEqual(checkpoint["before"], witness["reference_probability"], places=12)
            self.assertAlmostEqual(checkpoint["after"], witness["candidate_probability"], places=12)
            self.assertGreater(abs(checkpoint["before"] - checkpoint["after"]), view["absolute_tolerance"])
            self.assertEqual([row["pass"] for row in report["baseline"]["checkpoints"]],
                             ["TwoQubitPeepholeOptimization"])
            report_html = (out / "report.html").read_text()
            self.assertIn("all-Z view agreed", report_html)
            self.assertIn("50.000000000% before the pass and 49.999750000% after it", report_html)
            self.assertIn("whole-operation check determines", (out / "issue-draft.md").read_text())
            replay_path = out / report["replay_directory"] / "repro.py"
            for executable in {sys.executable, candidate}:
                replay = subprocess.run([executable, "-I", str(replay_path)], cwd=path,
                                        capture_output=True, text=True, timeout=15)
                self.assertEqual(replay.returncode, 1, replay.stderr)
                self.assertIn("tolerance=1e-09", replay.stdout)
                self.assertIn("Outcome probability: reference=", replay.stdout)
                self.assertIn("before=0.5, after=0.4999975, final=0.4999975", replay.stdout)
            broken = subprocess.run([sys.executable, "-I", "-S", str(replay_path)], cwd=path,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(broken.returncode, 2, broken.stderr)
            self.assertIn("Inconclusive", broken.stderr)
            (replay_path.parent / "input.qpy").write_bytes(b"corrupt")
            broken = subprocess.run([sys.executable, "-I", str(replay_path)], cwd=path,
                                    capture_output=True, text=True, timeout=15)
            self.assertEqual(broken.returncode, 2, broken.stderr)
            self.assertIn("input.qpy differs from its recorded SHA-256", broken.stderr)
            loose = subprocess.run(command[:-1] + [str(path / "loose"), "--operator-atol", "1e-5"],
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(loose.returncode, 0, loose.stderr)
