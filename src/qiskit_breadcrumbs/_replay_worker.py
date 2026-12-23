"""Run by the selected interpreter. Requires Qiskit only, not Breadcrumbs."""

import json
from pathlib import Path
import sys


def run(directory):
    # Import the versions and the measurement helper inside the selected process.
    import qiskit
    from qiskit import qpy, transpile
    from _trace import trace_compilation, verify_supported
    from _witness import compare, distribution, state

    trace = json.loads((directory / "request.json").read_text(encoding="utf-8"))
    with (directory / "input.qpy").open("rb") as stream:
        reference, = qpy.load(stream)
    verify_supported(reference)

    if "operator_atol" in trace:
        return check_operator(directory, trace, reference, qiskit.__version__)

    def compile_once(circuit, callback=None):
        return transpile(circuit, callback=callback, **trace["compile_settings"])

    trace_options = {}
    if "measurement_atol" in trace:
        from math import isclose

        witness = trace["final_witness"]
        labels, bases, index = (witness[key] for key in ("input_by_qubit", "basis_by_qubit", "index"))
        reference_probability = float(distribution(state(reference, labels), bases)[index])

        def matches_selected_outcome(_, current):
            observed_probability = float(distribution(state(current, labels), bases)[index])
            return isclose(reference_probability, observed_probability, rel_tol=0, abs_tol=trace["measurement_atol"])

        trace_options["comparator"] = matches_selected_outcome
    if trace.get("track_boundary"):
        candidate, checkpoints, boundary = trace_compilation(reference, compile_once, **trace_options)
        observed_pass = boundary[0] if boundary else None
    else:
        candidate, checkpoints, observed_pass = compile_once(reference), [], None
    if candidate.layout is not None or candidate.num_qubits != reference.num_qubits:
        raise ValueError("Replay produced an unsupported wire mapping or circuit width")

    witness = trace.get("final_witness")
    if witness is None:
        equivalent, witness, _ = compare(reference, candidate)
        if not equivalent["standalone"] and witness is None:
            raise ValueError("The compiler output differs, but no measurement exposed it within the probe budget")
    result = {"qiskit_version": qiskit.__version__, "final_witness": witness,
              "first_observed_divergence": observed_pass, "checkpoints": checkpoints}
    if witness is None:
        return result
    labels, bases, index = (witness[key] for key in ("input_by_qubit", "basis_by_qubit", "index"))
    if reference.num_qubits != len(labels):
        raise ValueError("Witness width does not match the input circuit")
    return {**result, "reference_probability": float(distribution(state(reference, labels), bases)[index]),
            "observed_probability": float(distribution(state(candidate, labels), bases)[index])}


def check_operator(directory, request, reference, version):
    from functools import partial
    from hashlib import sha256

    from qiskit import transpile
    from qiskit.transpiler import PassManager

    from _operator_check import operator_error
    from _trace import trace_compilation, verify_supported

    settings = request["compile_settings"]
    tolerance = request["operator_atol"]
    if "pipeline_sha256" in request:
        source = (directory / "pipeline.py").read_bytes()
        if sha256(source).hexdigest() != request["pipeline_sha256"]:
            raise ValueError("The trusted pass recipe differs from its recorded SHA-256")
        namespace = {"__name__": "_breadcrumbs_pipeline"}
        exec(compile(source, "pipeline.py", "exec"), namespace)
        factory = namespace.get(settings["factory"])
        if not callable(factory):
            raise ValueError("The trusted recipe does not define the selected pass factory")

        def compile_once(circuit, callback=None):
            manager = factory()
            if not isinstance(manager, PassManager):
                raise TypeError("The pass factory must return a Qiskit PassManager")
            return manager.run(circuit.copy(), callback=callback)
    else:
        compile_once = partial(transpile, **settings)

    def project(circuit):
        verify_supported(circuit, gate_limit=4096, limit_code="gate_budget")
        return circuit

    def within_tolerance(original, current):
        return operator_error(original, current) <= tolerance

    final, checkpoints, boundary = trace_compilation(reference, compile_once, project=project,
                                                    comparator=within_tolerance)
    project(final)
    if final.num_qubits != reference.num_qubits:
        raise ValueError("The compiler changed the circuit width")
    error = operator_error(reference, final)
    result = {"qiskit_version": version, "operator_error": error,
              "first_observed_divergence": boundary[0] if boundary else None, "checkpoints": checkpoints}
    witness = request.get("measurement_probe")
    if witness is not None:
        witness = measure_probe(reference, final, witness)
    elif error > tolerance and request.get("find_measurement_probe"):
        from _witness import TOL, find_witness

        witness, probes = find_witness(reference, final)
        result["measurement_search"] = {"absolute_tolerance": TOL, "probes": probes}
    if witness is not None:
        result["measurement_probe"] = witness
        if boundary is not None:
            from _witness import distribution, state

            _, before, after = boundary
            labels, bases, index = (witness[key] for key in ("input_by_qubit", "basis_by_qubit", "index"))
            result["checkpoint_probabilities"] = {
                "before": float(distribution(state(before, labels), bases)[index]),
                "after": float(distribution(state(after, labels), bases)[index]),
            }
    return result


def measure_probe(reference, compiled, witness):
    from _witness import distribution, measurement_view, state

    labels, bases, index = (witness[key] for key in ("input_by_qubit", "basis_by_qubit", "index"))
    expected, actual = state(reference, labels), state(compiled, labels)
    pa, pb = distribution(expected, bases), distribution(actual, bases)
    return {**witness, "reference_probability": float(pa[index]), "candidate_probability": float(pb[index]),
            "measurement_view": measurement_view(expected, actual, bases, pa, pb)}


if __name__ == "__main__":
    directory = Path(sys.argv[1])
    # -I excludes user paths. Add only the directory containing the bundled helper.
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    try:
        result = run(directory)
    except Exception as error:
        try:
            from importlib.metadata import version
            installed = version("qiskit")
        except Exception:
            installed = None
        result = {"qiskit_version": installed, "error": f"{type(error).__name__}: {error}",
                  "error_code": getattr(error, "code", None)}
    (directory / "result.json").write_text(json.dumps(result, allow_nan=False), encoding="utf-8")
