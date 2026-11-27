"""Semantic breadcrumbs for small, layout-free, unitary Qiskit pipelines."""
from qiskit.converters import dag_to_circuit
from qiskit.quantum_info import Operator


def equivalent(reference, candidate):
    return bool(Operator(reference).equiv(Operator(candidate)))


def trace_compilation(reference, compile_circuit):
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
            raise ValueError("This prototype does not compare mapped wire layouts")
        circuit = dag_to_circuit(event["dag"])
        if circuit.num_qubits != reference.num_qubits:
            raise ValueError("Unsupported change in circuit width")
        status = equivalent(reference, circuit)
        row = {"index": event["count"], "pass": type(event["pass_"]).__name__,
               "gates": circuit.size(), "equivalent": status}
        checkpoints.append(row)
        if previous_status and not status and boundary is None:
            boundary = (row, previous_circuit, circuit)
        previous_status, previous_circuit = status, circuit

    final = compile_circuit(reference, callback=after_pass)
    return final, checkpoints, boundary
