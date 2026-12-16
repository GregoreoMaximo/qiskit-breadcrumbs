"""Compare the same preset measurement witness in two local Python environments."""

import argparse
from hashlib import sha256
from html import escape
from importlib.metadata import version
import json
from math import isclose, isfinite
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from ._guidance import blocked, print_next_step, replay_guidance
from ._witness import BASES, INPUTS, TOL
from .capture import validate_tolerance


OUTCOMES = {
    "restored": ("Reference behavior restored", "The baseline reproduced the mismatch and the candidate matched the stored observable."),
    "persists": ("Mismatch persists", "The recorded observable still differs on the candidate build."),
    "baseline_not_reproduced": ("Baseline mismatch not reproduced", "The baseline matched the stored observable, so this run does not confirm a fix."),
    "unavailable": ("Could not compare", "At least one environment did not produce a valid comparable result."),
}


def _read_bounded(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError(f"{path.name} must be nonempty and at most {limit:,} bytes")
    return data


def _probability(value):
    return type(value) in (int, float) and 0 <= value <= 1 + 1e-12 and isfinite(value)


def _read_bundle(directory):
    trace = json.loads(_read_bounded(directory / "trace.json", 2_000_000))
    data = _read_bounded(directory / "input.qpy", 1_000_000)
    if not isinstance(trace, dict) or type(trace.get("schema_version")) is not int or trace["schema_version"] != 1:
        raise ValueError("Use a Breadcrumbs preset replay bundle with trace schema version 1")
    if trace.get("workflow") != "preset":
        raise ValueError("Two-build comparison supports preset replays. Use the isolated bundle's repro.py for custom passes.")
    if sha256(data).hexdigest() != trace.get("input_sha256"):
        raise ValueError("input.qpy does not match its recorded SHA-256")
    settings = trace.get("compile_settings")
    if not isinstance(settings, dict) or set(settings) != {"basis_gates", "optimization_level", "seed_transpiler"}:
        raise ValueError("Unsupported compiler settings")
    gates = settings["basis_gates"]
    if (not isinstance(gates, list) or not 1 <= len(gates) <= 128
            or not all(isinstance(gate, str) and re.fullmatch(r"[a-zA-Z0-9_]{1,64}", gate) for gate in gates)
            or type(settings["optimization_level"]) is not int or settings["optimization_level"] not in range(4)
            or type(settings["seed_transpiler"]) is not int or settings["seed_transpiler"] < 0):
        raise ValueError("Invalid preset compiler settings")
    witness = trace.get("final_witness")
    _validate_witness(witness)
    validate_tolerance(trace.get("measurement_atol", TOL))
    if trace.get("measurement_atol", TOL) is None:
        raise ValueError("The measurement tolerance must be a number.")
    return trace, data


def _validate_witness(witness):
    if not isinstance(witness, dict) or witness.get("context") != "standalone":
        raise ValueError("This bundle has no supported final measurement witness")
    labels, bases, index = (witness.get(key) for key in ("input_by_qubit", "basis_by_qubit", "index"))
    if (not isinstance(labels, list) or not 1 <= len(labels) <= 3 or any(label not in INPUTS for label in labels)
            or not isinstance(bases, list) or len(bases) != len(labels) or any(basis not in BASES for basis in bases)
            or type(index) is not int or not 0 <= index < 2 ** len(labels)
            or witness.get("outcome_high_to_low") != format(index, f"0{len(labels)}b")
            or not _probability(witness.get("reference_probability"))):
        raise ValueError("Invalid measurement witness")


_WORKER_FILES = ("_replay_worker.py", "_trace.py", "_witness.py", "_guidance.py", "_operator_check.py")


def _invoke(python, trace, data, timeout, *, pipeline=None):
    # Preserve the virtual environment's symlink path so Python can find its pyvenv.cfg.
    executable = Path(os.path.abspath(python))
    result = {"interpreter": str(executable), "status": "unavailable"}
    with TemporaryDirectory(prefix="breadcrumbs-replay-") as temporary:
        root = Path(temporary)
        for name in _WORKER_FILES:
            shutil.copyfile(Path(__file__).with_name(name), root / name)
        (root / "input.qpy").write_bytes(data)
        if pipeline is not None:
            (root / "pipeline.py").write_bytes(pipeline)
        (root / "request.json").write_text(json.dumps(trace), encoding="utf-8")
        try:
            with (root / "stderr.log").open("wb") as diagnostics:
                process = subprocess.run([str(executable), "-I", str(root / "_replay_worker.py"), str(root)],
                                         cwd=root, stdout=subprocess.DEVNULL, stderr=diagnostics, timeout=timeout)
            if process.returncode:
                with (root / "stderr.log").open("rb") as diagnostics:
                    detail = diagnostics.read(1000).decode(errors="replace").strip()
                raise ValueError(f"Replay process exited {process.returncode}" + (f": {detail}" if detail else ""))
            response = json.loads(_read_bounded(root / "result.json", 64_000))
            if isinstance(response.get("qiskit_version"), str):
                result["qiskit_version"] = response["qiskit_version"]
            if response.get("error"):
                return {**result, "error": response["error"], "error_code": response.get("error_code")}
            if not result.get("qiskit_version"):
                raise ValueError("Replay did not report its Qiskit version")
            if "operator_atol" in trace:
                error = response.get("operator_error")
                if type(error) not in (float, int) or not isfinite(error) or error < 0:
                    raise ValueError("Replay returned an invalid operator error")
                status = "match" if error <= trace["operator_atol"] else "mismatch"
                return {**result, **response, "status": status}
            if response.get("final_witness") is None:
                return {**result, **response, "status": "no_witness"}
            reference, observed = response.get("reference_probability"), response.get("observed_probability")
            if not _probability(reference) or not _probability(observed):
                raise ValueError("Replay returned an invalid probability")
            result = {**result, **response, "status": "measured"}
        except subprocess.TimeoutExpired:
            result["error"] = f"Replay timed out after {timeout:g} seconds"
        except (OSError, ValueError, TypeError, AttributeError) as error:
            result["error"] = str(error)[:1000]
    return result


def _run(python, trace, data, timeout):
    result = _invoke(python, trace, data, timeout)
    if result["status"] != "measured":
        return {**result, "status": "unavailable",
                "error": result.get("error", "The replay produced no measurement witness")}
    stored = trace["final_witness"]["reference_probability"]
    tolerance = trace.get("measurement_atol", TOL)
    if not isclose(result["reference_probability"], stored, abs_tol=tolerance, rel_tol=0):
        return {**result, "status": "unavailable",
                "error_code": "reference_changed",
                "error": "The input circuit's probability differs from the stored reference"}
    result["status"] = "match" if isclose(
        result["observed_probability"], stored, abs_tol=tolerance, rel_tol=0) else "mismatch"
    return result


def _outcome(baseline, candidate):
    if "unavailable" in (baseline["status"], candidate["status"]):
        return "unavailable"
    if baseline["status"] != "mismatch":
        return "baseline_not_reproduced"
    return "restored" if candidate["status"] == "match" else "persists"


def _render(report):
    heading, explanation = OUTCOMES[report["outcome"]]
    witness = report["witness"]
    guidance = report.get("guidance") or replay_guidance(
        report["outcome"], scope="Recorded measurement", errors=(report["baseline"], report["candidate"]))
    status_text = {"match": "Matches reference", "mismatch": "Differs from reference", "unavailable": "Could not compare"}

    def card(label, key):
        row = report[key]
        observed = row.get("observed_probability")
        metric = f"{observed:.2%}" if observed is not None else "Unavailable"
        value = f"<p>{escape(row['error'])}</p>" if row.get("error") else ""
        return (f"<article><h2>{label}</h2><p>Qiskit {escape(row.get('qiskit_version', 'unknown'))}</p>"
                f"<strong>{metric}</strong><p>{status_text[row['status']]}</p>{value}</article>")

    metadata = escape(json.dumps({"compile_settings": report["compile_settings"],
                                  "input_sha256": report["input_sha256"],
                                  "tolerance": report["tolerance"]}, indent=2))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Qiskit Breadcrumbs | {heading}</title>
<style>
:root{{font:16px/1.55 system-ui,sans-serif;color:#221e31;background:#f5f3f9}}
body{{margin:0}}main{{max-width:55rem;margin:auto;padding:clamp(1rem,4vw,3rem)}}
header{{background:#24183d;color:white;border-radius:1rem;padding:1.5rem 2rem}}
h1{{font-size:clamp(1.8rem,4vw,2.8rem);line-height:1.15;margin:.4rem 0}}
.builds{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,14rem),1fr));gap:1rem}}
article,pre{{background:white;border:1px solid #ded7ec;border-radius:.65rem;padding:1rem}}
article h2{{margin:0}}article p{{overflow-wrap:anywhere}}strong{{font-size:1.6rem}}
pre{{overflow:auto}}a{{color:#514078}}
</style></head>
<body><main><header><p>Qiskit Breadcrumbs · Two-build replay</p><h1>{heading}</h1>
<p>{explanation}</p></header>
<section><h2>Next step</h2><p>{escape(guidance["reason"])}</p><p>{escape(guidance["next_step"])}</p></section>
<section><h2>Recorded measurement</h2>
<p>Outcome <code>{escape(witness['outcome_high_to_low'])}</code> ·
Input by qubit <code>{escape(', '.join(witness['input_by_qubit']))}</code> ·
Basis by qubit <code>{escape(', '.join(witness['basis_by_qubit']))}</code></p>
<p>Stored reference probability <strong>{witness['reference_probability']:.2%}</strong></p>
<p>This check covers the recorded observable under the stated compiler settings.</p></section>
<div class="builds">{card("Baseline build", "baseline")}{card("Candidate build", "candidate")}</div>
<section><h2>Replay settings</h2><pre>{metadata}</pre>
<p><a href="comparison.json">Machine-readable comparison</a></p></section></main></body></html>
"""


def main(argv=None):
    parser = argparse.ArgumentParser(prog="qiskit-breadcrumbs compare", description=__doc__)
    parser.add_argument("bundle", type=Path, help="trusted preset replay bundle")
    parser.add_argument("--baseline-python", type=Path, required=True)
    parser.add_argument("--candidate-python", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True, help="new comparison report directory")
    parser.add_argument("--timeout", type=float, default=30, help="seconds per environment (default: 30)")
    args = parser.parse_args(argv)
    if not isfinite(args.timeout) or not 0 < args.timeout <= 600:
        parser.error("--timeout must be greater than 0 and at most 600 seconds")
    try:
        if args.out.exists() or args.out.is_symlink():
            raise FileExistsError(f"Report directory already exists: {args.out}")
        trace, data = _read_bundle(args.bundle)
        baseline = _run(args.baseline_python, trace, data, args.timeout)
        candidate = _run(args.candidate_python, trace, data, args.timeout)
        outcome = _outcome(baseline, candidate)
        report = {"schema_version": 1, "breadcrumbs_version": version("qiskit-breadcrumbs-pilot"),
                  "outcome": outcome, "tolerance": trace.get("measurement_atol", TOL), "input_sha256": trace["input_sha256"],
                  "witness": trace["final_witness"], "compile_settings": trace["compile_settings"],
                  "baseline": baseline, "candidate": candidate}
        report["guidance"] = replay_guidance(outcome, scope="Recorded measurement under the saved compiler settings.",
                                              errors=(baseline, candidate))
        html = _render(report)
        args.out.mkdir()
        (args.out / "comparison.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
        (args.out / "report.html").write_text(html, encoding="utf-8")
    except (OSError, ValueError) as error:
        print(f"Unable to compare safely: {error}", file=sys.stderr)
        print_next_step(blocked(error), file=sys.stderr)
        return 2
    print(f"{OUTCOMES[outcome][0]}. Report saved to {args.out / 'report.html'}")
    print_next_step(report["guidance"])
    return 0 if outcome == "restored" else 2 if outcome == "unavailable" else 1
