"""Replay a trusted, explicitly selected Qiskit PassManager recipe."""

import argparse
from io import BytesIO
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

from qiskit import __version__, qpy
from qiskit.exceptions import QiskitError
from qiskit.quantum_info import Operator, Statevector
from qiskit.transpiler import PassManager

from ._bundle import write_bundle
from ._guidance import CheckBlocked, blocked, print_next_step, replay_guidance
from ._trace import trace_compilation, verify_supported
from ._witness import compare


def _prefix(circuit, terminal_prefix, *, gate_limit=1000, limit_code="input_gate_budget"):
    if circuit.layout is not None:
        raise CheckBlocked("wire_mapping", "The isolated pass returned a wire mapping.")
    projected = circuit.remove_final_measurements(inplace=False) if terminal_prefix else circuit
    verify_supported(projected, gate_limit=gate_limit, limit_code=limit_code)
    return projected


def _factory(source, name):
    if not isinstance(name, str) or not name.isidentifier():
        raise ValueError("Pass factory name must be a Python identifier")
    namespace = {"__name__": "_breadcrumbs_pipeline"}
    exec(compile(source, "pipeline.py", "exec"), namespace)
    function = namespace.get(name)
    if not callable(function):
        raise ValueError(f"The supplied pipeline does not define {name}()")

    def run(circuit, callback=None):
        manager = function()
        if not isinstance(manager, PassManager):
            raise TypeError(f"{name}() must return a Qiskit PassManager")
        return manager.run(circuit.copy(), callback=callback)

    return run


def _same_state(reference, candidate):
    return bool(Statevector(reference).equiv(Statevector(candidate)))


def _replay_text(factory, terminal_prefix, witness, output_gate_limit):
    return f'''"""Replay the recorded observable. Review pipeline.py before running."""
from math import isclose
from pathlib import Path

from qiskit import qpy
from qiskit_breadcrumbs.isolated import _factory, _prefix
from qiskit_breadcrumbs._witness import distribution, state

root = Path(__file__).resolve().parent
with (root / "input.qpy").open("rb") as stream:
    original, = qpy.load(stream)
run = _factory((root / "pipeline.py").read_bytes(), {factory!r})
reference = _prefix(original, {terminal_prefix!r})
candidate = _prefix(run(original), {terminal_prefix!r}, gate_limit={output_gate_limit}, limit_code="gate_budget")
if candidate.num_qubits != reference.num_qubits:
    raise ValueError("Unsupported change in circuit width.")
index = {witness["index"]!r}
labels = {witness["input_by_qubit"]!r}
bases = {witness["basis_by_qubit"]!r}
expected = distribution(state(reference, labels), bases)[index]
actual = distribution(state(candidate, labels), bases)[index]
print(f"Outcome {{index:0{{len(labels)}}b}}: expected={{expected:.9f}}, actual={{actual:.9f}}")
raise SystemExit(0 if isclose(expected, actual, rel_tol=0, abs_tol=1e-6) else 1)
'''


def run_isolated(circuit, pipeline_file, *, out, factory="build_pass_manager",
                 compare_terminal_prefix=False, output_gate_limit=4096, report_inconclusive=False):
    """Run a trusted pass recipe and report its effect on an initialized state.

    Terminal-prefix mode excludes final measurements from the comparison.
    Set report_inconclusive to retain an evidence bundle for unsupported checks.
    """
    if type(output_gate_limit) is not int or not 1 <= output_gate_limit <= 100_000:
        raise ValueError("Set the output gate limit between 1 and 100,000.")
    with Path(pipeline_file).open("rb") as stream:
        source = stream.read(256_001)
    if len(source) > 256_000:
        raise ValueError("The pipeline recipe must be at most 256 KB")
    if Path(out).exists() or Path(out).is_symlink():
        raise FileExistsError(f"Report directory already exists: {out}")
    scope = "Initialized input |0…0⟩, up to global phase"
    if compare_terminal_prefix:
        scope += " · Pre-measurement quantum state only"
    settings = {"factory": factory, "compare_terminal_prefix": compare_terminal_prefix,
                "output_gate_limit": output_gate_limit}
    try:
        settings["installed_z3_solver"] = version("z3-solver")
    except PackageNotFoundError:
        settings["installed_z3_solver"] = None

    try:
        summary, replay = _check(circuit, source, settings, scope)
    except (ValueError, QiskitError, ImportError, TypeError, SyntaxError) as error:
        if not report_inconclusive:
            raise
        summary = {"status": "unavailable", "first_observed_divergence": None, "checkpoints": [],
                   "boundary_witness": None, "final_witness": None, "guidance": blocked(error)}
        replay = None

    summary.update(qiskit_version=__version__, workflow="isolated", comparison=scope, compile_settings=settings)
    return write_bundle(out, circuit, summary, replay=replay, pipeline=source)


def _check(circuit, source, settings, scope):
    factory = settings["factory"]
    compare_terminal_prefix = settings["compare_terminal_prefix"]
    output_gate_limit = settings["output_gate_limit"]
    if circuit.size() > 1000:
        raise CheckBlocked("input_gate_budget", f"The input has {circuit.size()} instructions. The limit is 1,000.")
    reference = _prefix(circuit, compare_terminal_prefix)
    run = _factory(source, factory)

    def project(snapshot):
        result = _prefix(snapshot, compare_terminal_prefix, gate_limit=output_gate_limit, limit_code="gate_budget")
        if result.num_qubits != reference.num_qubits:
            raise CheckBlocked("width", "The isolated pass changed the circuit width.")
        return result

    initial = project(run(circuit))

    def compile_full_input(_, callback):
        return run(circuit, callback=callback)

    final, checkpoints, boundary = trace_compilation(
        reference, compile_full_input, project=project, comparator=_same_state)
    candidate = project(final)
    if not _same_state(initial, candidate):
        raise CheckBlocked("unstable", "The isolated result did not replay consistently.")
    equivalent = _same_state(reference, candidate)
    status = "equivalent" if equivalent else "mismatch"
    _, witness, _ = compare(reference, candidate, initialized_only=True)
    _, boundary_witness, _ = (compare(boundary[1], boundary[2], initialized_only=True)
                               if boundary else (None, None, 0))
    first = boundary[0] if boundary else None
    strict_atol = 1e-9
    operator_differs = not Operator(reference).equiv(Operator(candidate), atol=strict_atol, rtol=0)
    guidance = replay_guidance(status, first=first, replay="python repro.py" if witness else None,
                              scope=scope, operator_differs=operator_differs)
    if first and first["pass"] == "UnitarySynthesis":
        guidance["next_step"] += " Check the requested synthesis basis and compare the measured error with the allowed approximation."
    summary = {
        "status": status,
        "first_observed_divergence": first,
        "checkpoints": checkpoints,
        "boundary_witness": boundary_witness,
        "final_witness": witness,
        "operator_check": {"absolute_tolerance": strict_atol, "relative_tolerance": 0,
                           "equivalent_up_to_global_phase": not operator_differs},
        "guidance": guidance,
    }
    replay = _replay_text(factory, compare_terminal_prefix, witness, output_gate_limit) if witness else None
    return summary, replay


def main(argv=None):
    from .comparison import _read_bounded

    parser = argparse.ArgumentParser(prog="qiskit-breadcrumbs isolated", description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="one trusted local QPY circuit")
    parser.add_argument("--pipeline", required=True, type=Path, help="trusted Python pass factory")
    parser.add_argument("--factory", default="build_pass_manager")
    parser.add_argument("--terminal-prefix", action="store_true")
    parser.add_argument("--output-gate-limit", type=int, default=4096)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        circuits = qpy.load(BytesIO(_read_bounded(args.input, 1_000_000)))
        if len(circuits) != 1:
            raise ValueError("Expected one QPY circuit.")
        report = run_isolated(circuits[0], args.pipeline, out=args.out, factory=args.factory,
                              compare_terminal_prefix=args.terminal_prefix,
                              output_gate_limit=args.output_gate_limit, report_inconclusive=True)
    except (OSError, ValueError, QiskitError) as error:
        print(f"Inconclusive. {error}", file=sys.stderr)
        print_next_step(blocked(error), file=sys.stderr)
        return 2
    guidance = report["guidance"]
    print(f"{guidance['verdict'].replace('_', ' ').capitalize()}. {guidance['reason']}")
    print_next_step(guidance)
    print(f"Report saved to {args.out / 'report.html'}")
    return {"equivalent": 0, "mismatch": 1, "unavailable": 2}[report["status"]]
