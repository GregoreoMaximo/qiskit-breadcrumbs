"""Fixed witness search for unitary Qiskit circuits of one to three qubits."""
from itertools import combinations, product
import numpy as np
from qiskit import QuantumCircuit
from qiskit.quantum_info import Operator, Statevector

INPUTS = ("0", "1", "+", "-", "+i", "-i")
BASES = ("Z", "X", "Y")
TOL = 1e-6


def _preparation(labels):
    prep = QuantumCircuit(len(labels))
    for i, label in enumerate(labels):
        if label in ("1", "-"):
            prep.x(i)
        if label not in ("0", "1"):
            prep.h(i)
        if label == "+i":
            prep.s(i)
        elif label == "-i":
            prep.sdg(i)
    return prep


def state(circuit, labels):
    return Statevector.from_instruction(_preparation(labels).compose(circuit))


def _basis_rotation(bases):
    rot = QuantumCircuit(len(bases))
    for i, b in enumerate(bases):
        if b == "Y":
            rot.sdg(i)
        if b != "Z":
            rot.h(i)
    return rot


def distribution(s, bases):
    return s.evolve(_basis_rotation(bases)).probabilities()


def measurement_view(reference_state, candidate_state, bases, reference_probs, candidate_probs):
    """Describe what the same input reveals under different output measurements."""
    width = len(bases)
    z_bases = ("Z",) * width
    if bases == z_bases:
        z_delta = np.max(np.abs(reference_probs - candidate_probs))
    else:
        z_delta = np.max(np.abs(distribution(reference_state, z_bases)
                               - distribution(candidate_state, z_bases)))
    view = {"max_computational_basis_probability_delta": float(z_delta),
            "absolute_tolerance": TOL}
    if width > 1:
        # Qiskit orders probabilities with qubit 0 on the last array axis.
        difference = (reference_probs - candidate_probs).reshape((2,) * width)
        view["max_proper_marginal_probability_delta"] = max(
            float(np.max(np.abs(difference.sum(axis=axes))))
            for count in range(1, width)
            for axes in combinations(range(width), count)
        )
    return view


def in_context(circuit, context):
    if context == "standalone":
        return circuit
    qc = QuantumCircuit(circuit.num_qubits + 1)
    qc.append(circuit.to_gate().control(), list(range(qc.num_qubits)))
    return qc


def find_witness(reference, candidate, *, context="standalone", initialized_only=False):
    """Find the first separating product measurement after a known difference."""
    n = reference.num_qubits
    # Shortest product preparations first, with fixed lexicographic ties.
    labels_list = ([("0",) * n] if initialized_only else
                   sorted(product(INPUTS, repeat=n),
                          key=lambda labels: sum(x != "0" for x in labels)))
    if not initialized_only:
        # Build each small operator once instead of simulating all its gates for every input.
        reference, candidate = Operator(reference), Operator(candidate)
    rotations = [(bases, Operator(_basis_rotation(bases)))
                 for bases in product(BASES, repeat=n)]
    probes = 0
    for labels in labels_list:
        if initialized_only:
            sa, sb = state(reference, labels), state(candidate, labels)
        else:
            initial = Statevector.from_instruction(_preparation(labels))
            sa, sb = initial.evolve(reference), initial.evolve(candidate)
        for bases, rotation in rotations:
            probes += 1
            pa, pb = sa.evolve(rotation).probabilities(), sb.evolve(rotation).probabilities()
            idx = int(np.argmax(np.abs(pa - pb)))
            if abs(pa[idx] - pb[idx]) > TOL:
                return {
                    "context": context, "input_by_qubit": labels,
                    "basis_by_qubit": bases, "outcome_high_to_low": format(idx, f"0{n}b"),
                    "index": idx, "reference_probability": float(pa[idx]),
                    "candidate_probability": float(pb[idx]), "probes": probes,
                    "measurement_view": measurement_view(sa, sb, bases, pa, pb),
                }, probes
    return None, probes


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
        witness, count = find_witness(a, b, context=ctx, initialized_only=initialized_only)
        probes += count
        if witness is not None:
            return established, {**witness, "probes": probes}, probes
    return established, None, probes
