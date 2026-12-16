import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from qiskit import QuantumCircuit, qpy

from qiskit_breadcrumbs.capture import capture_on_failure
from qiskit_breadcrumbs.cli import main


class CaptureReplayTests(unittest.TestCase):
    def test_only_failure_writes_the_pre_test_circuit(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            circuit = QuantumCircuit(1)
            circuit.h(0)
            options = {"out": root / "capture", "baseline_version": "2.6.2", "basis_gates": ["h"]}
            with capture_on_failure(circuit, **options):
                pass
            self.assertFalse(options["out"].exists())
            with self.assertRaisesRegex(AssertionError, "original failure"):
                with capture_on_failure(circuit, **options):
                    circuit.x(0)
                    raise AssertionError("original failure")
            payload = (options["out"] / "input.qpy").read_bytes()
            with (options["out"] / "input.qpy").open("rb") as stream:
                captured, = qpy.load(stream)
            self.assertEqual(captured.size(), 1)
            report = json.loads((options["out"] / "capture.json").read_text())
            self.assertEqual(report["input_sha256"], hashlib.sha256(payload).hexdigest())
            self.assertEqual(report["failure_type"], "AssertionError")
            self.assertNotIn("original failure", str(report))

    def test_capture_error_does_not_replace_original_assertion(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp) / "capture"
            options = {"out": folder, "baseline_version": "2.6.2", "basis_gates": ["x"]}
            with patch("qiskit_breadcrumbs.capture.qpy.dump", side_effect=ValueError("QPY unavailable")):
                with capture_on_failure(QuantumCircuit(1), **options):
                    pass
                with self.assertRaisesRegex(AssertionError, "original test failure"):
                    with capture_on_failure(QuantumCircuit(1), **options):
                        raise AssertionError("original test failure")
            self.assertFalse(folder.exists())

    def test_corrupted_capture_stops_before_environment_setup(self):
        with TemporaryDirectory() as temp:
            folder = Path(temp) / "capture"
            with self.assertRaises(AssertionError):
                with capture_on_failure(QuantumCircuit(1), out=folder, baseline_version="2.6.2",
                                        basis_gates=["x"]):
                    raise AssertionError()
            (folder / "input.qpy").write_bytes(b"invalid")
            with patch("qiskit_breadcrumbs.replay._prepare") as prepare:
                self.assertEqual(main(["replay", str(folder)]), 2)
            prepare.assert_not_called()

    @unittest.skipUnless(os.environ.get("BREADCRUMBS_FIXED_PYTHON"), "requires the Qiskit 2.6.2 worker")
    def test_captured_upgrade_failure_replays_with_existing_environments(self):
        from importlib.metadata import version
        import subprocess

        if version("qiskit") != "2.5.2":
            self.skipTest("the reference failure is captured under Qiskit 2.5.2")
        with TemporaryDirectory() as temp:
            root = Path(temp)
            example = Path(__file__).resolve().parents[1] / "examples" / "ci_failure.py"
            capture = root / "capture"
            failure = subprocess.run([sys.executable, str(example), "--out", str(capture)],
                                     capture_output=True, text=True, timeout=30)
            self.assertEqual(failure.returncode, 1, failure.stderr)
            self.assertIn("P(11) expected=", failure.stderr)
            artifact = root / "download.zip"
            with ZipFile(artifact, "w") as archive:
                for name in ("capture.json", "input.qpy"):
                    archive.write(capture / name, f"ci-capture/{name}")
            out = root / "report"
            self.assertEqual(main(["replay", str(artifact), "--out", str(out),
                                   "--baseline-python", os.environ["BREADCRUMBS_FIXED_PYTHON"],
                                   "--candidate-python", sys.executable]), 1)
            report = json.loads((out / "investigation.json").read_text())
            self.assertEqual("new_mismatch", report["outcome"])
            self.assertEqual("UnitarySynthesis", report["first_observed_divergence"]["pass"])
            self.assertTrue((out / report["replay_directory"] / "repro.py").exists())
            self.assertTrue((out / "replay-environments.json").exists())
