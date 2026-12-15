"""Trusted pass recipe for the two-qubit phase discrepancy in Qiskit #16864."""

from qiskit.circuit import Parameter
from qiskit.circuit.library import RXGate, RZGate, RZZGate
from qiskit.transpiler import PassManager, Target
from qiskit.transpiler.passes import TwoQubitPeepholeOptimization


def build_pass_manager():
    target = Target(num_qubits=2)
    for gate in (RXGate, RZGate, RZZGate):
        target.add_instruction(gate(Parameter(gate.__name__)))
    return PassManager([TwoQubitPeepholeOptimization(target=target, approximation_degree=1.0)])
