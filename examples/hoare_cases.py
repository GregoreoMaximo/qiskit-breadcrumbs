"""Write reports for public Qiskit issues #17056 and #16977."""

import argparse
from pathlib import Path

from qiskit import QuantumCircuit
from qiskit.circuit.library import PauliEvolutionGate, PauliProductRotationGate
from qiskit.quantum_info import Pauli

from qiskit_breadcrumbs.isolated import run_isolated


def pauli_case(gate):
    circuit = QuantumCircuit(1)
    circuit.append(gate(Pauli("X"), 0.3), [0])
    circuit.append(gate(Pauli("Z"), -0.3), [0])
    return circuit


def dropped_z_case():
    circuit = QuantumCircuit(2, 1)
    circuit.x(1)
    circuit.cx(1, 0)
    circuit.cx(1, 0)
    circuit.h(0)
    circuit.cx(1, 0)
    circuit.z(0)
    circuit.h(0)
    circuit.measure(0, 0)
    return circuit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True, help="new directory for the four reports")
    args = parser.parse_args()
    pipeline = Path(__file__).with_name("hoare_pipeline.py")
    args.out.mkdir()
    fixtures = [
        ("17056-evolution", pauli_case(PauliEvolutionGate), "build_pass_manager", False),
        ("17056-rotation", pauli_case(PauliProductRotationGate), "build_pass_manager", False),
        ("16977-dropped-z", dropped_z_case(), "small_cache", True),
        ("16977-control", dropped_z_case(), "cache_disabled", True),
    ]
    for label, circuit, factory, prefix in fixtures:
        circuit.name = {
            "17056-evolution": "Qiskit #17056 · Pauli evolution",
            "17056-rotation": "Qiskit #17056 · Pauli product rotation",
            "16977-dropped-z": "Qiskit #16977 · Dropped Z gate",
            "16977-control": "Qiskit #16977 · Cache-disabled control",
        }[label]
        out = args.out / label
        summary = run_isolated(circuit, pipeline, out=out, factory=factory, compare_terminal_prefix=prefix)
        print(f"{label}: {summary['status']} · {out / 'report.html'}")


if __name__ == "__main__":
    main()
