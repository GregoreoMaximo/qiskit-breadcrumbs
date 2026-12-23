import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import traceback
import unittest
from unittest.mock import patch

from qiskit import QuantumCircuit, __version__, transpile
from qiskit.exceptions import QiskitError

from qiskit_breadcrumbs.cli import main
from qiskit_breadcrumbs.verification import (
    Observable, VerificationMismatch, VerificationNotChecked, verified_transpile,
)


ROOT = Path(__file__).resolve().parents[1]
SETTINGS = {"basis_gates": ["cx", "rz", "sx", "x"], "optimization_level": 0, "seed_transpiler": 17}


class VerificationTests(unittest.TestCase):
    def test_off_mode_only_transpiles(self):
        circuit = QuantumCircuit(1)
        with (patch("qiskit_breadcrumbs.verification.transpile", return_value=circuit) as compile_once,
              patch("qiskit_breadcrumbs.verification.verify_supported") as check,
              patch("qiskit_breadcrumbs.verification._capture") as capture):
            result = verified_transpile(circuit, optimization_level=2)
        compile_once.assert_called_once_with(circuit, optimization_level=2)
        check.assert_not_called()
        capture.assert_not_called()
        self.assertIs(result.circuit, circuit)
        self.assertIsNone(result.verification)

    def test_harmless_rewrite_passes_and_creates_no_bundle(self):
        circuit = QuantumCircuit(1)
        circuit.h(0)
        with (TemporaryDirectory() as tmp,
              patch("qiskit_breadcrumbs.verification.transpile", wraps=transpile) as compile_once,
              patch("qiskit_breadcrumbs.verification._payload") as serialize,
              patch("qiskit_breadcrumbs._trace.trace_compilation") as trace):
            path = Path(tmp) / "capture"
            result = verified_transpile(circuit, verify=True, out=path, baseline_version="2.6.2", **SETTINGS)
            self.assertEqual(result.verification["status"], "passed")
            self.assertEqual(result.verification["check"], "whole_operation")
            self.assertNotEqual(result.circuit.count_ops(), circuit.count_ops())
            self.assertFalse(path.exists())
        compile_once.assert_called_once_with(circuit, **SETTINGS)
        serialize.assert_not_called()
        trace.assert_not_called()

    def test_scope_is_not_checked_for_classical_input_and_mapped_output(self):
        classical = QuantumCircuit(1, 1)
        classical.measure(0, 0)
        classical.x(0)
        circuit = QuantumCircuit(2)
        circuit.cx(0, 1)
        mapped = transpile(circuit, initial_layout=[1, 0], basis_gates=["cx"], optimization_level=0)
        with TemporaryDirectory() as tmp:
            options = dict(verify=True, out=Path(tmp) / "capture", baseline_version="2.6.2", **SETTINGS)
            with self.assertRaises(VerificationNotChecked) as failure:
                verified_transpile(classical, **options)
            self.assertEqual(failure.exception.verification["reason_code"], "classical_control")
            with patch("qiskit_breadcrumbs.verification.transpile", return_value=mapped):
                with self.assertRaises(VerificationNotChecked) as failure:
                    verified_transpile(circuit, **options)
            self.assertEqual(failure.exception.verification["reason_code"], "wire_mapping")
            self.assertEqual(failure.exception.verification["status"], "not_checked")

    def test_compiler_exception_survives_failed_capture(self):
        original = QiskitError("compiler failed")

        def failing_compile(*args, **kwargs):
            raise original

        with (TemporaryDirectory() as tmp,
              patch("qiskit_breadcrumbs.verification.transpile", side_effect=failing_compile),
              patch("qiskit_breadcrumbs.verification._record_failure", side_effect=OSError("disk full")) as save):
            try:
                verified_transpile(QuantumCircuit(1), verify=True, out=Path(tmp) / "capture",
                                   baseline_version="2.6.2", **SETTINGS)
            except QiskitError as error:
                self.assertIs(error, original)
                self.assertEqual(traceback.extract_tb(error.__traceback__)[-1].name, "failing_compile")
            else:
                self.fail("Expected the original Qiskit exception")
        self.assertEqual(save.call_args.kwargs["verification"]["reason_code"], "compile_error")

    def test_observable_pass_covers_only_the_selected_measurement(self):
        original = QuantumCircuit(1)
        original.z(0)
        compiled = QuantumCircuit(1)
        with (TemporaryDirectory() as tmp,
              patch("qiskit_breadcrumbs.verification.transpile", return_value=compiled)):
            result = verified_transpile(original, verify=True, out=Path(tmp) / "capture",
                                        baseline_version="2.6.2", atol=1e-8,
                                        observable=Observable(("0",), ("Z",), "0"), **SETTINGS)
        self.assertEqual(result.verification["status"], "passed")
        self.assertEqual(result.verification["check"], "observable")
        self.assertEqual(result.verification["absolute_tolerance"], 1e-8)

    def test_unreproduced_mismatch_is_not_reported_as_a_fix(self):
        original = QuantumCircuit(1)
        original.x(0)
        with TemporaryDirectory() as tmp:
            folder = Path(tmp)
            capture = folder / "capture"
            with patch("qiskit_breadcrumbs.verification.transpile", return_value=QuantumCircuit(1)):
                with self.assertRaises(VerificationMismatch):
                    verified_transpile(original, verify=True, out=capture,
                                       baseline_version=__version__, **SETTINGS)
            code = main(["replay", str(capture), "--out", str(folder / "report"),
                         "--baseline-python", sys.executable, "--candidate-python", sys.executable])
            report = json.loads((folder / "report" / "investigation.json").read_text())
        self.assertEqual(code, 2)
        self.assertEqual(report["outcome"], "unreproduced")
        self.assertEqual(report["verification_replay"], "unreproduced")
        self.assertIsNone(report["first_observed_divergence"])
        self.assertEqual(report["resume"]["status"], "no_verified_build")

    @unittest.skipUnless(os.environ.get("BREADCRUMBS_FIXED_PYTHON"), "requires the Qiskit 2.6.2 worker")
    def test_17057_guard_and_replay_on_real_builds(self):
        fixed = os.environ["BREADCRUMBS_FIXED_PYTHON"]
        snippet = '''
import sys
from pathlib import Path
from issue_17057 import build_circuit
from qiskit_breadcrumbs.verification import Observable, verified_transpile

options = {"observable": Observable(("0", "0"), ("Z", "Z"), "11")} if sys.argv[2] == "observable" else {}
result = verified_transpile(build_circuit(), verify=True, out=Path(sys.argv[1]), baseline_version="2.6.2",
                            basis_gates=["cx", "rz", "sx", "x"], optimization_level=0,
                            seed_transpiler=17, atol=1e-9, **options)
print(result.verification["status"])
'''
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT / "examples"), str(ROOT / "src")])}
        for check in ("whole_operation", "observable"):
            with self.subTest(check=check), TemporaryDirectory() as tmp:
                root = Path(tmp)
                capture = root / "capture"
                args = ["-c", snippet, str(capture), check]
                old = subprocess.run([sys.executable, *args], env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(old.returncode, 1, old.stderr)
                self.assertIn("VerificationMismatch", old.stderr)
                new = subprocess.run([fixed, "-c", snippet, str(root / "passing"), check],
                                     env=env, capture_output=True, text=True, timeout=15)
                self.assertEqual(new.returncode, 0, new.stderr)
                self.assertEqual(new.stdout.strip(), "passed")
                self.assertFalse((root / "passing").exists())
                manifest = json.loads((capture / "capture.json").read_text())
                self.assertEqual(manifest["verification"]["check"], check)
                self.assertEqual(manifest["verification"]["absolute_tolerance"], 1e-9)
                out = root / "report"
                code = main(["replay", str(capture), "--out", str(out),
                             "--baseline-python", fixed, "--candidate-python", sys.executable])
                report = json.loads((out / "investigation.json").read_text())
                self.assertEqual(code, 1)
                self.assertEqual(report["verification_replay"], "confirmed")
                self.assertEqual(report["first_observed_divergence"]["pass"], "UnitarySynthesis")
                if check == "observable":
                    self.assertEqual(report["witness"]["outcome_high_to_low"], "11")
                    self.assertEqual(report["measurement_atol"], 1e-9)
                else:
                    view = report["measurement_view"]
                    self.assertEqual(view["build"], "candidate")
                    self.assertGreater(abs(view["witness"]["reference_probability"]
                                           - view["witness"]["candidate_probability"]), 1e-6)
                resume = report["resume"]
                self.assertEqual(resume["status"], "verified_build")
                self.assertEqual(resume["pin"], "qiskit==2.6.2")
                self.assertEqual(resume["passing_build"], "baseline")
                self.assertEqual(resume["check"], check)
                self.assertEqual(resume["absolute_tolerance"], 1e-9)
                original_replay = ("original-replay" if check == "observable" else "operator-replay")
                self.assertEqual(resume["recheck_command"], f"python {original_replay}/repro.py")
                for filename in ("report.html", "issue-draft.md"):
                    handoff = (out / filename).read_text()
                    self.assertIn("qiskit==2.6.2", handoff)
                    self.assertIn("backend calibration", handoff)
                recheck = subprocess.run([fixed, "-I", str(out / original_replay / "repro.py")],
                                         capture_output=True, text=True, timeout=15)
                self.assertEqual(recheck.returncode, 0, recheck.stderr)
                standalone = subprocess.run([sys.executable, "-I", str(out / report["replay_directory"] / "repro.py")],
                                            capture_output=True, text=True, timeout=15)
                self.assertEqual(standalone.returncode, 1, standalone.stderr)
