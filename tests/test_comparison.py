from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from qiskit import QuantumCircuit

from qiskit_breadcrumbs._bundle import describe_measurement_view
from qiskit_breadcrumbs._witness import compare
from qiskit_breadcrumbs.comparison import _outcome, _read_bundle, main


class ComparisonTests(unittest.TestCase):
    def test_relative_phase_is_invisible_in_computational_basis(self):
        reference = QuantumCircuit(1)
        reference.h(0)
        candidate = reference.copy()
        candidate.z(0)
        _, witness, _ = compare(reference, candidate)
        self.assertEqual(witness["basis_by_qubit"], ("X",))
        view = witness["measurement_view"]
        self.assertEqual(view["max_computational_basis_probability_delta"], 0)
        self.assertNotIn("max_proper_marginal_probability_delta", view)
        self.assertIn("all-Z view agreed", describe_measurement_view(view))

    def test_three_qubit_relative_phase_requires_joint_outcome_in_witness_basis(self):
        reference = QuantumCircuit(3)
        reference.h(0)
        reference.cx(0, 1)
        reference.cx(0, 2)
        candidate = reference.copy()
        candidate.z(0)
        _, witness, _ = compare(reference, candidate)
        self.assertEqual(witness["basis_by_qubit"], ("X", "X", "X"))
        view = witness["measurement_view"]
        self.assertAlmostEqual(view["max_computational_basis_probability_delta"], 0)
        self.assertAlmostEqual(view["max_proper_marginal_probability_delta"], 0)
        self.assertAlmostEqual(abs(witness["reference_probability"] - witness["candidate_probability"]), .25)
        self.assertIn("joint result", describe_measurement_view(view))

    def test_visible_population_change_does_not_claim_hidden_coherence(self):
        reference = QuantumCircuit(2)
        candidate = reference.copy()
        candidate.x(0)
        _, witness, _ = compare(reference, candidate)
        view = witness["measurement_view"]
        self.assertEqual(view["max_computational_basis_probability_delta"], 1)
        self.assertEqual(view["max_proper_marginal_probability_delta"], 1)
        description = describe_measurement_view(view)
        self.assertNotIn("all-Z view agreed", description)
        self.assertNotIn("joint result", description)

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
