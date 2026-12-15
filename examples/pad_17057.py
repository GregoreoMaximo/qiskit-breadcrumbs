"""Wrap the real #17057 fixture in redundant operations to exercise reduction."""

import argparse
from pathlib import Path

from qiskit import QuantumCircuit, qpy
from qiskit.quantum_info import Operator


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with args.source.open("rb") as stream:
        original, = qpy.load(stream)
    padded = QuantumCircuit(2, name="Qiskit #17057 with redundant X pairs")
    for qubit in (0, 1, 0):
        padded.x(qubit)
        padded.x(qubit)
    padded.compose(original, inplace=True)
    for qubit in (1, 0, 1):
        padded.x(qubit)
        padded.x(qubit)
    assert Operator(original).equiv(Operator(padded))
    with args.output.open("xb") as stream:
        qpy.dump(padded, stream)


if __name__ == "__main__":
    main()
