"""Phase-aligned comparison of bounded, layout-free operations."""

import numpy as np
from qiskit.quantum_info import Operator


def operator_error(reference, candidate):
    """Largest element error after aligning the candidate's global phase."""
    expected = Operator(reference).data
    actual = Operator(candidate).data
    overlap = np.vdot(actual, expected)
    if overlap:
        actual = actual * (overlap / abs(overlap))
    return float(np.max(np.abs(expected - actual)))
