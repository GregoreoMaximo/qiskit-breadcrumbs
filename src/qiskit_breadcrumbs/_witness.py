"""Fixed witness search for unitary Qiskit circuits of one to three qubits."""
from itertools import product
import numpy as np
from qiskit import QuantumCircuit
from qiskit.quantum_info import Operator, Statevector

INPUTS = ("0", "1", "+", "-", "+i", "-i")
BASES = ("Z", "X", "Y")
TOL = 1e-6


def state(circuit, labels):
    prep = QuantumCircuit(circuit.num_qubits)
    for i, label in enumerate(labels):
        if label in ("1", "-"):
            prep.x(i)
        if label not in ("0", "1"):
            prep.h(i)
        if label == "+i":
            prep.s(i)
        elif label == "-i":
            prep.sdg(i)
    return Statevector.from_instruction(prep.compose(circuit))


def distribution(s, bases):
    rot = QuantumCircuit(len(bases))
    for i, b in enumerate(bases):
        if b == "Y":
            rot.sdg(i)
        if b != "Z":
            rot.h(i)
    return s.evolve(rot).probabilities()


def in_context(circuit, context):
    if context == "standalone":
        return circuit
    qc = QuantumCircuit(circuit.num_qubits + 1)
    qc.append(circuit.to_gate().control(), list(range(qc.num_qubits)))
    return qc


def compare(reference, candidate, allow_control=False, *, initialized_only=False):
    """Return baseline results, a first witness (or None), and probes run."""
    assert reference.num_qubits == candidate.num_qubits
    assert 1 <= reference.num_qubits <= 3
    if initialized_only and allow_control:
        raise ValueError("Initialized-state comparison does not support controlled probes")
    established, probes = {}, 0
    for ctx in (("standalone", "controlled") if allow_control else ("standalone",)):
        a, b = in_context(reference, ctx), in_context(candidate, ctx)
        established[ctx] = bool(Statevector(a).equiv(Statevector(b)) if initialized_only
                                else Operator(a).equiv(Operator(b)))
        if established[ctx]:
            continue
        n = a.num_qubits
        # Shortest product preparations first, lexicographic ties fixed.
        labels_list = ([("0",) * n] if initialized_only else
                       sorted(product(INPUTS, repeat=n),
                              key=lambda labels: sum(x != "0" for x in labels)))
        for labels in labels_list:
            sa, sb = state(a, labels), state(b, labels)
            for bases in product(BASES, repeat=n):
                probes += 1
                pa, pb = distribution(sa, bases), distribution(sb, bases)
                idx = int(np.argmax(np.abs(pa - pb)))
                if abs(pa[idx] - pb[idx]) > TOL:
                    return established, {
                        "context": ctx, "input_by_qubit": labels,
                        "basis_by_qubit": bases, "outcome_high_to_low": format(idx, f"0{n}b"),
                        "index": idx, "reference_probability": float(pa[idx]),
                        "candidate_probability": float(pb[idx]), "probes": probes,
                    }, probes
    return established, None, probes
