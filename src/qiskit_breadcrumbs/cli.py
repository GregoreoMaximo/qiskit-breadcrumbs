"""Replay small unitary compiler failures and write a local reproducer."""
import argparse
import json
import sys
from pathlib import Path

from qiskit import QuantumCircuit, __version__, qpy, transpile
from qiskit.exceptions import QiskitError
from qiskit.quantum_info import Operator

from ._trace import equivalent, trace_compilation
from ._witness import compare

DEMO_BASIS = ["rz", "sx", "x", "cx"]

REPRO = '''"""Check the original observable. Fails on an affected compiler."""
from math import isclose
from pathlib import Path
from qiskit import QuantumCircuit, qpy, transpile
from qiskit.quantum_info import Statevector

with Path(__file__).with_name("input.qpy").open("rb") as f:
    reference, = qpy.load(f)
candidate = transpile(reference, **{settings!r})
if candidate.layout is not None or candidate.num_qubits != reference.num_qubits:
    raise SystemExit("Unsupported output mapping or circuit width")
labels = {labels!r}
bases = {bases!r}
i = {index!r}
prep = QuantumCircuit(len(labels))
readout = QuantumCircuit(len(labels))
for q, label in enumerate(labels):
    if label in ("1", "-"):
        prep.x(q)
    if label not in ("0", "1"):
        prep.h(q)
    if label == "+i":
        prep.s(q)
    if label == "-i":
        prep.sdg(q)
for q, basis in enumerate(bases):
    if basis == "Y":
        readout.sdg(q)
    if basis != "Z":
        readout.h(q)

def probability(circuit):
    return float(Statevector.from_instruction(
        prep.compose(circuit).compose(readout)).probabilities()[i])

expected, actual = probability(reference), probability(candidate)
print(f"Outcome {{i:0{{len(labels)}}b}}: expected={{expected:.9f}}, actual={{actual:.9f}}")
if not isclose(expected, actual, rel_tol=0, abs_tol=1e-6):
    raise SystemExit(1)
'''


def _read_circuit(args):
    if args.demo:
        circuit = QuantumCircuit(2)
        circuit.sxdg(1)
        circuit.sx(0)
        circuit.sxdg(1)
        return circuit
    if args.input.stat().st_size > 1_000_000:
        raise ValueError("pilot accepts QPY files up to 1 MB")
    with args.input.open("rb") as f:
        circuits = qpy.load(f)
    if len(circuits) != 1:
        raise ValueError("expected exactly one circuit in QPY")
    return circuits[0]


def _verify_supported(circuit):
    if not 1 <= circuit.num_qubits <= 3 or circuit.size() > 1000:
        raise ValueError("expected 1–3 qubits and at most 1,000 top-level instructions")
    if circuit.num_clbits or circuit.parameters or circuit.layout is not None:
        raise ValueError("expected a bound unitary circuit with no classical bits or wire mapping")
    if not Operator(circuit).is_unitary():
        raise ValueError("only unitary circuits are supported")


def _check_output(reference, output):
    if output.layout is not None or output.num_qubits != reference.num_qubits:
        raise ValueError("wire mapping or circuit width changed; cannot compare safely")


def _write_bundle(path, reference, summary, settings, witness):
    # Require a new directory so no existing files can be overwritten.
    path.mkdir(exist_ok=False)
    with (path / "input.qpy").open("xb") as f:
        qpy.dump(reference, f)
    (path / "trace.json").write_text(json.dumps(summary, indent=2) + "\n")
    if witness is not None:
        (path / "repro.py").write_text(REPRO.format(
            settings=settings, labels=witness["input_by_qubit"],
            bases=witness["basis_by_qubit"], index=witness["index"],
        ))


def main(argv=None):
    parser = argparse.ArgumentParser(prog="qiskit-breadcrumbs", description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--demo", action="store_true", help="use the historical #16594 circuit")
    group.add_argument("--input", type=Path, help="one trusted local QPY circuit")
    parser.add_argument("--basis", help="comma-separated target gates; required with --input")
    parser.add_argument("--optimization", type=int, choices=range(4), default=3)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--out", type=Path, default=Path("breadcrumbs-report"),
                        help="new output directory, created only for a mismatch")
    args = parser.parse_args(argv)
    if not args.demo and not args.basis:
        parser.error("--input requires --basis")
    basis = DEMO_BASIS if args.basis is None else [
        part.strip() for part in args.basis.split(",") if part.strip()
    ]
    if not basis:
        parser.error("--basis must name at least one gate")
    if args.seed < 0:
        parser.error("--seed must be nonnegative")
    settings = {
        "basis_gates": basis,
        "optimization_level": args.optimization,
        "seed_transpiler": args.seed,
    }

    def compile_once(circuit, callback=None):
        return transpile(circuit, callback=callback, **settings)

    try:
        reference = _read_circuit(args)
        _verify_supported(reference)
        initial = compile_once(reference)
        _check_output(reference, initial)
        if equivalent(reference, initial):
            print("Equivalent final circuit. No troubleshooting replay or report.")
            return 0

        final, checkpoints, boundary = trace_compilation(reference, compile_once)
        _check_output(reference, final)
        if not equivalent(initial, final):
            raise ValueError("mismatch did not replay consistently; no pass attribution")
        summary = {
            "qiskit_version": __version__,
            "compile_settings": settings,
            "comparison": "unitary equivalence up to overall phase",
            "first_observed_divergence": boundary[0] if boundary else None,
            "checkpoints": checkpoints,
            "boundary_witness": compare(boundary[1], boundary[2])[1] if boundary else None,
            "final_witness": compare(reference, final)[1],
        }
        _write_bundle(args.out, reference, summary, settings, summary["final_witness"])
        if boundary:
            row = boundary[0]
            print(f"First observed divergence: {row['pass']} (execution {row['index'] + 1} of {len(checkpoints)}).")
        else:
            print("Final circuit differs, but no comparable pass boundary was found.")
        if summary["final_witness"] is None:
            print("No measurement witness found within this pilot's probe budget.")
        print(f"Report saved to {args.out}")
        return 1
    except (OSError, ValueError, QiskitError) as exc:
        print(f"Unable to compare safely: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
