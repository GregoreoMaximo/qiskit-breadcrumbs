"""Run the real #17057 regression check and save the input if it fails."""

import argparse
from math import isclose
from pathlib import Path

from qiskit import transpile
from qiskit.quantum_info import Statevector

from qiskit_breadcrumbs.capture import capture_on_failure
from issue_17057 import build_circuit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("ci-capture"))
    args = parser.parse_args()
    circuit = build_circuit()
    with capture_on_failure(circuit, out=args.out, baseline_version="2.6.2",
                            basis_gates=["cx", "rz", "sx", "x"],
                            optimization_level=0, seed_transpiler=17) as compile_settings:
        compiled = transpile(circuit, **compile_settings)
        expected = Statevector(circuit).probabilities()[3]
        actual = Statevector(compiled).probabilities()[3]
        if not isclose(expected, actual, abs_tol=1e-6, rel_tol=0):
            raise AssertionError(f"P(11) expected={expected:.9f}, observed={actual:.9f}")
        print(f"P(11) agrees at {actual:.9f}")


if __name__ == "__main__":
    main()
