"""Turn the outcome and its scope into an actionable report."""

ACTIONS = {
    "classical_control": "Replay with a dynamic-circuit simulator and compare classical output distributions with the branch and measurement order preserved.",
    "gate_budget": "Increase the isolated output gate budget if this expansion is expected, or test the named synthesis pass with a smaller input and record its accuracy settings.",
    "input_gate_budget": "Reduce the input circuit to at most 1,000 top-level instructions and rerun the check.",
    "width": "Isolate a circuit with at most three qubits or use a checker that supports the wider circuit.",
    "wire_mapping": "Capture the initial and final qubit mappings and use a layout-aware comparison.",
    "parameters": "Bind the circuit parameters to the values from the failing run and retry.",
    "nonunitary": "Use a simulator and comparator that support the circuit's measurements, reset, or other non-unitary operations.",
    "unstable": "Pin the compiler configuration and compare multiple fresh runs before attributing the difference to a pass.",
    "timeout": "Rerun with a larger subprocess timeout or isolate the slow pass in a smaller reproduction.",
    "environment": "Verify the selected Python executable and install the recorded Qiskit version in that environment.",
    "reference_changed": "Regenerate the reference from the captured circuit and settings, then compare the two builds again.",
    "report_path": "Choose a new writable output directory and rerun.",
    "fallback": "Use the recorded error to verify the circuit, compiler settings and dependencies. Rerun with the smallest input that reproduces the error.",
}


class CheckBlocked(ValueError):
    """The check stopped at a known capability or resource boundary."""

    def __init__(self, code, reason):
        super().__init__(reason)
        self.code = code


def blocked(error, code=None):
    reason = str(error)
    message = reason.lower()
    if not code:
        code = getattr(error, "code", None)
    if not code:
        patterns = (
            ("timed out", "timeout"), ("reference differs", "reference_changed"),
            ("no such file or directory", "environment"), ("no module named", "environment"),
            ("not a python executable", "environment"), ("already exists", "report_path"),
            ("wire layout", "wire_mapping"), ("change in circuit width", "width"),
            ("did not replay consistently", "unstable"),
        )
        code = next((key for text, key in patterns if text in message), "fallback")
    return {"verdict": "inconclusive", "reason_code": code, "reason": reason,
            "next_step": ACTIONS.get(code, ACTIONS["fallback"])}


def replay_guidance(outcome, *, first=None, replay=None, scope, operator_differs=False, errors=()):
    if outcome == "unavailable":
        details = [blocked(row.get("error", "The comparison returned no result"), row.get("error_code"))
                   for row in errors if row.get("status") == "unavailable"]
        if not details:
            return blocked("The comparison returned no usable result.")
        return {**details[0], "reason": " ".join(dict.fromkeys(item["reason"] for item in details)),
                "next_step": " ".join(dict.fromkeys(item["next_step"] for item in details))}
    if outcome == "unreproduced":
        return {"verdict": "inconclusive", "reason_code": "unreproduced",
                "reason": "The candidate did not reproduce the captured mismatch.",
                "next_step": "Compare the captured and replayed environments and repeat the original check."}
    if outcome == "baseline_not_reproduced":
        return {"verdict": "inconclusive", "reason_code": "baseline_not_reproduced",
                "reason": "The baseline did not reproduce the saved difference.",
                "next_step": "Verify the original Qiskit build, input and compiler settings before drawing conclusions about the upgrade."}
    if outcome in {"mismatch", "restored", "new_mismatch", "persists"}:
        step = f"Run {replay} to verify the difference." if replay else (
            "Inspect the recorded comparison and use the captured circuit to confirm it in the relevant environment."
        )
        if first:
            step += f" Inspect the input and output of {first['pass']}."
        if outcome == "restored":
            step += " Add the saved check to the upgrade regression tests."
        return {"verdict": "difference_found", "reason": scope, "next_step": step}
    if operator_differs:
        step = ("The initialized-state check agreed, but the full operation differs at the recorded tolerance. "
                "If the pass must preserve arbitrary inputs, rerun with superposition inputs or inspect the operator difference.")
    else:
        step = "Keep this check as an upgrade baseline. If the original symptom remains, repeat with its input state, observable or compiler settings."
    return {"verdict": "agreement_within_scope", "reason": scope, "next_step": step}


def print_next_step(guidance, *, file=None):
    print(f"Next step. {guidance['next_step']}", file=file)
