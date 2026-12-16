"""Opt-in verification of the result from a single Qiskit transpile call."""

from dataclasses import dataclass
from math import isclose, isfinite
from pathlib import Path
from shlex import quote
import sys

from qiskit import QuantumCircuit, transpile
from qiskit.exceptions import QiskitError

from ._guidance import CheckBlocked
from ._operator_check import operator_error
from ._trace import verify_supported
from ._witness import BASES, INPUTS, distribution, state
from .capture import _capture_settings, _payload, _record_failure, validate_tolerance


@dataclass(frozen=True)
class TranspileResult:
    circuit: QuantumCircuit
    verification: dict | None


@dataclass(frozen=True)
class Observable:
    """A product input and measurement with a selected bit string in Qiskit order."""

    input_by_qubit: tuple[str, ...]
    basis_by_qubit: tuple[str, ...]
    outcome: str

    def witness(self, width):
        if (len(self.input_by_qubit) != width or any(label not in INPUTS for label in self.input_by_qubit)
                or len(self.basis_by_qubit) != width or any(basis not in BASES for basis in self.basis_by_qubit)
                or not isinstance(self.outcome, str) or len(self.outcome) != width
                or any(bit not in "01" for bit in self.outcome)):
            raise ValueError("The observable must define an input, basis and binary outcome for every qubit.")
        return {"context": "standalone", "input_by_qubit": list(self.input_by_qubit),
                "basis_by_qubit": list(self.basis_by_qubit), "outcome_high_to_low": self.outcome,
                "index": int(self.outcome, 2)}


class VerificationMismatch(AssertionError):
    def __init__(self, evidence):
        super().__init__(evidence["reason"])
        self.verification = evidence
        self.artifact = None


class VerificationNotChecked(RuntimeError):
    def __init__(self, evidence):
        super().__init__(evidence["reason"])
        self.verification = evidence


def _not_checked(reason, check, atol, code):
    return {"status": "not_checked", "reason": str(reason), "reason_code": code,
            "check": check, "absolute_tolerance": atol}


def _capture(out, original, baseline_version, settings, failure, evidence):
    atol = evidence["absolute_tolerance"] if evidence["check"] == "whole_operation" else None
    try:
        _record_failure(out, _payload(original, compatible=True), baseline_version, settings, atol, failure,
                        verification=evidence)
    except Exception as capture_error:
        print(f"Breadcrumbs could not save the diagnostic bundle. {capture_error}", file=sys.stderr)
        return None
    print(f"Breadcrumbs diagnostic bundle: {out}", file=sys.stderr)
    print(f"Replay with qiskit-breadcrumbs replay {quote(str(out))}", file=sys.stderr)
    return Path(out)


def verified_transpile(circuit, *, verify=False, out=None, baseline_version=None, observable=None,
                       atol=1e-9, **compile_settings):
    """Transpile once. Enabled checks raise for a mismatch or unsupported scope.

    Disabled calls forward compiler options directly to Qiskit. Enabled calls
    require an explicit replayable basis, optimization level and seed.
    """
    if not verify:
        return TranspileResult(transpile(circuit, **compile_settings), None)
    check = "whole_operation" if observable is None else "observable"
    try:
        if out is None or atol is None:
            raise ValueError("Specify a capture directory and an absolute tolerance.")
        validate_tolerance(atol)
        settings = dict(compile_settings)
        if isinstance(settings.get("basis_gates"), (list, tuple)):
            settings["basis_gates"] = list(settings["basis_gates"])
        _capture_settings(baseline_version, settings, atol, allow_development=True)
        reference = verify_supported(circuit)
        witness = observable.witness(circuit.num_qubits) if observable is not None else None
        original = circuit.copy()
    except (QiskitError, ValueError, TypeError, AttributeError) as error:
        raise VerificationNotChecked(_not_checked(error, check, atol, getattr(error, "code", "input"))) from error

    try:
        compiled = transpile(circuit, **compile_settings)
    except Exception as error:
        reason = f"Qiskit transpile raised {type(error).__name__}."
        evidence = _not_checked(reason, check, atol, "compile_error")
        _capture(out, original, baseline_version, settings, error, evidence)
        raise

    try:
        if compiled.num_qubits != original.num_qubits:
            raise CheckBlocked("width", "The compiler changed the circuit width.")
        candidate = verify_supported(compiled, gate_limit=4096, limit_code="gate_budget")
        if witness is None:
            error = operator_error(reference, candidate)
            evidence = {"operator_error": error}
        else:
            expected = float(distribution(state(original, witness["input_by_qubit"]),
                                          witness["basis_by_qubit"])[witness["index"]])
            observed = float(distribution(state(compiled, witness["input_by_qubit"]),
                                          witness["basis_by_qubit"])[witness["index"]])
            error = abs(expected - observed)
            evidence = {"witness": {**witness, "reference_probability": expected,
                                     "candidate_probability": observed}}
        if not isfinite(error):
            raise ValueError("The verification returned a nonfinite error.")
    except (QiskitError, ValueError, TypeError) as failure:
        evidence = _not_checked(failure, check, atol, getattr(failure, "code", "comparison"))
        raise VerificationNotChecked(evidence) from failure

    scope = ("Whole operation up to global phase" if witness is None
             else f"Selected outcome {witness['outcome_high_to_low']}")
    matched = isclose(error, 0, abs_tol=atol, rel_tol=0)
    evidence.update(check=check, absolute_tolerance=atol, status="passed" if matched else "mismatch",
                    reason=f"{scope}. Error {error:.9g} with absolute tolerance {atol:g}.")
    if matched:
        return TranspileResult(compiled, evidence)
    failure = VerificationMismatch(evidence)
    failure.artifact = _capture(out, original, baseline_version, settings, failure, evidence)
    raise failure
