from pathlib import Path
import json
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from qiskit import QuantumCircuit, qpy

from qiskit_breadcrumbs.cli import main
from qiskit_breadcrumbs._guidance import replay_guidance


RECIPE = """from qiskit.circuit import Parameter
from qiskit.circuit.library import RXGate, RZGate, RZZGate
from qiskit.transpiler import PassManager, Target
from qiskit.transpiler.passes import (
    Collect1qRuns, ConsolidateBlocks, TwoQubitPeepholeOptimization, UnitarySynthesis
)

def strict_phase():
    target = Target(num_qubits=2)
    for gate in RXGate, RZGate, RZZGate:
        target.add_instruction(gate(Parameter(gate.__name__)))
    return PassManager([TwoQubitPeepholeOptimization(target=target, approximation_degree=1.0)])

def synthesis():
    return PassManager([Collect1qRuns(), ConsolidateBlocks(),
                        UnitarySynthesis(basis_gates=["h", "s"], method="sk")])
"""


class GuidanceTests(unittest.TestCase):
    def run_case(self, root, circuit, factory, *options):
        recipe = root / "pipeline.py"
        recipe.write_text(RECIPE)
        with (root / "input.qpy").open("wb") as stream:
            qpy.dump(circuit, stream)
        out = root / "report"
        code = main(["isolated", "--input", str(root / "input.qpy"), "--pipeline", str(recipe),
                     "--factory", factory, "--out", str(out), *options])
        report = json.loads((out / "trace.json").read_text())
        self.assertIn("Next step", (out / "report.html").read_text())
        return code, report

    def test_missing_baseline_is_inconclusive(self):
        guidance = replay_guidance("baseline_not_reproduced", scope="Saved observable.")
        self.assertEqual(guidance["verdict"], "inconclusive")
        self.assertIn("original Qiskit build", guidance["next_step"])

    def test_16864_phase_difference_has_guidance_even_when_initialized_state_matches(self):
        circuit = QuantumCircuit(2)
        circuit.cp(1e-5, 0, 1)
        with TemporaryDirectory() as folder:
            code, report = self.run_case(Path(folder), circuit, "strict_phase")
            self.assertEqual(code, 0)
            self.assertEqual(report["guidance"]["verdict"], "agreement_within_scope")
            self.assertFalse(report["operator_check"]["equivalent_up_to_global_phase"])
            self.assertIn("full operation differs", report["guidance"]["next_step"])

    def test_14362_output_budget_and_failing_replay(self):
        circuit = QuantumCircuit(1)
        circuit.rx(1, 0)
        circuit.measure_all()
        with TemporaryDirectory() as folder:
            code, report = self.run_case(Path(folder), circuit, "synthesis", "--terminal-prefix",
                                         "--output-gate-limit", "1000")
            self.assertEqual(code, 2)
            self.assertEqual(report["guidance"]["reason_code"], "gate_budget")
            self.assertIn("output gate budget", report["guidance"]["next_step"])
        with TemporaryDirectory() as folder:
            code, report = self.run_case(Path(folder), circuit, "synthesis", "--terminal-prefix")
            self.assertEqual(code, 1)
            self.assertEqual(report["guidance"]["verdict"], "difference_found")
            self.assertEqual(report["first_observed_divergence"]["pass"], "UnitarySynthesis")
            self.assertIn("allowed approximation", report["guidance"]["next_step"])
            replay = subprocess.run([sys.executable, str(Path(folder) / "report" / "repro.py")],
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(replay.returncode, 1, replay.stderr)

    def test_11200_saves_inconclusive_classical_control_report(self):
        circuit = QuantumCircuit(1, 1)
        circuit.h(0)
        with circuit.if_test((circuit.cregs[0], 1)):
            circuit.h(0)
        circuit.measure(0, 0)
        with TemporaryDirectory() as folder:
            code, report = self.run_case(Path(folder), circuit, "synthesis", "--terminal-prefix")
            self.assertEqual(code, 2)
            self.assertEqual(report["status"], "unavailable")
            self.assertEqual(report["guidance"]["verdict"], "inconclusive")
            self.assertEqual(report["guidance"]["reason_code"], "classical_control")
            self.assertIn("classical output distributions", report["guidance"]["next_step"])
