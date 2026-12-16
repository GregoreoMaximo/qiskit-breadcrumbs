"""Write the two-qubit input from Qiskit issue #17057 as a QPY fixture."""

from pathlib import Path

from qiskit import QuantumCircuit, qpy
from qiskit.circuit.library import UnitaryGate
from qiskit.quantum_info import Operator


def build_circuit():
    core = QuantumCircuit(2)
    core.rxx(-1.2, 0, 1)
    core.ryy(-0.6, 0, 1)
    core.rzz(-2e-7, 0, 1)

    circuit = QuantumCircuit(2)
    circuit.append(UnitaryGate(Operator(core).data), [0, 1])
    return circuit


def main():
    with Path("issue-17057.qpy").open("xb") as output:
        qpy.dump(build_circuit(), output)


if __name__ == "__main__":
    main()
