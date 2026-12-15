from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from qiskit_breadcrumbs.comparison import _outcome, _read_bundle, main


class ComparisonTests(unittest.TestCase):
    def test_outcomes(self):
        for baseline, candidate, outcome in [
            ("mismatch", "match", "restored"),
            ("mismatch", "mismatch", "persists"),
            ("match", "match", "baseline_not_reproduced"),
            ("mismatch", "unavailable", "unavailable"),
            ("unavailable", "match", "unavailable"),
        ]:
            with self.subTest(baseline=baseline, candidate=candidate):
                self.assertEqual(_outcome({"status": baseline}, {"status": candidate}), outcome)

    def create_bundle(self, root):
        data = b"sample payload"
        (root / "input.qpy").write_bytes(data)
        trace = {
            "schema_version": 1,
            "workflow": "preset",
            "input_sha256": sha256(data).hexdigest(),
            "compile_settings": {"basis_gates": ["x"], "optimization_level": 1, "seed_transpiler": 7},
            "final_witness": {"context": "standalone", "input_by_qubit": ["0"], "basis_by_qubit": ["Z"],
                              "index": 1, "outcome_high_to_low": "1", "reference_probability": 0.1},
        }
        (root / "trace.json").write_text(json.dumps(trace))

    def test_changed_input_is_rejected(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            self.create_bundle(root)
            (root / "input.qpy").write_bytes(b"changed input")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                _read_bundle(root)

    def test_comparison_report_preserves_environment_failure(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            self.create_bundle(root)
            target = root / "comparison"
            with patch("qiskit_breadcrumbs.comparison._run", side_effect=[
                {"status": "mismatch", "qiskit_version": "2.5.2", "observed_probability": .4},
                {"status": "unavailable", "error": "Missing <Qiskit>"},
            ]):
                code = main([str(root), "--baseline-python", "baseline", "--candidate-python", "candidate",
                             "--out", str(target)])
            report = json.loads((target / "comparison.json").read_text())
            self.assertEqual(code, 2)
            self.assertEqual(report["outcome"], "unavailable")
            html = (target / "report.html").read_text()
            self.assertIn("Missing &lt;Qiskit&gt;", html)
            self.assertNotIn("Reference behavior restored", html)
