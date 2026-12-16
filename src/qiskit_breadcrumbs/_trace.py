"""Semantic breadcrumbs for small, layout-free, unitary Qiskit pipelines."""
from qiskit.converters import dag_to_circuit
from qiskit.quantum_info import Operator

if __package__:
    from ._guidance import CheckBlocked
else:
    from _guidance import CheckBlocked


def verify_supported(circuit, *, gate_limit=1000, limit_code="input_gate_budget"):
    if not 1 <= circuit.num_qubits <= 3:
        raise CheckBlocked("width", "The circuit must have 1–3 qubits.")
    if circuit.size() > gate_limit:
        raise CheckBlocked(limit_code, f"The circuit contains {circuit.size()} instructions. The limit is {gate_limit}.")
    if circuit.layout is not None:
        raise CheckBlocked("wire_mapping", "The circuit has a wire mapping.")
    if circuit.num_clbits:
        raise CheckBlocked("classical_control", "Classical bits remain in the circuit being compared.")
    if circuit.parameters:
        raise CheckBlocked("parameters", "The circuit has unbound parameters.")
    operation = Operator(circuit)
    if not operation.is_unitary():
        raise CheckBlocked("nonunitary", "The circuit is not unitary.")
    return operation


def equivalent(reference, candidate):
    return bool(Operator(reference).equiv(Operator(candidate)))


def trace_compilation(reference, compile_circuit, *, project=None, comparator=equivalent):
    """Replay a failing compile, keeping cheap pass records and first boundary."""
    checkpoints = []
    boundary = None
    previous_circuit = reference
    previous_status = True

    def after_pass(**event):
        nonlocal boundary, previous_status, previous_circuit
        properties = event["property_set"]
        if any(properties.get(k) is not None for k in
               ("layout", "final_layout", "virtual_permutation_layout")):
            raise CheckBlocked("wire_mapping", "This check does not compare mapped wire layouts.")
        circuit = dag_to_circuit(event["dag"])
        if project is not None:
            circuit = project(circuit)
        if circuit.num_qubits != reference.num_qubits:
            raise CheckBlocked("width", "The compiler changed the circuit width.")
        status = comparator(reference, circuit)
        row = {"index": event["count"], "pass": type(event["pass_"]).__name__,
               "gates": circuit.size(), "equivalent": status}
        checkpoints.append(row)
        if previous_status and not status and boundary is None:
            boundary = (row, previous_circuit, circuit)
        previous_status, previous_circuit = status, circuit

    final = compile_circuit(reference, callback=after_pass)
    return final, checkpoints, boundary
