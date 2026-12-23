"""Capture and investigate a small preset Qiskit upgrade discrepancy."""

import argparse
from hashlib import sha256
from html import escape
from importlib.metadata import version
from io import BytesIO
import json
from math import isclose, isfinite
from pathlib import Path
from shutil import copyfile
import sys
from time import perf_counter

from qiskit import qpy
from qiskit.exceptions import QiskitError

from ._bundle import describe_measurement_view, render_replay, write_bundle
from ._guidance import blocked, print_next_step, replay_guidance
from ._trace import verify_supported
from ._witness import TOL
from .cli import REPRO
from .capture import RELEASE, _payload
from .comparison import _WORKER_FILES, _invoke, _outcome, _read_bounded, _run


CONCLUSIONS = {
    "restored": "The baseline reproduces the mismatch. The candidate restores the tested result.",
    "new_mismatch": "The baseline matches the reference. The candidate changes the tested result.",
    "persists": "Both builds disagree with the recorded reference.",
    "baseline_not_reproduced": "The baseline mismatch did not reproduce.",
    "equivalent": "Both builds matched the input operator up to global phase under the tested settings.",
    "unreproduced": "The candidate did not reproduce the captured verification mismatch.",
    "unavailable": "The investigation could not establish a comparable result for both builds.",
}


def _qpy(circuit):
    stream = BytesIO()
    qpy.dump(circuit, stream)
    data = stream.getvalue()
    if len(data) > 1_000_000:
        raise ValueError("QPY input must be at most 1 MB")
    return data


def _discover(python, settings, payload, timeout):
    return _invoke(python, {"compile_settings": settings, "track_boundary": True}, payload, timeout)


def _compare(python, settings, witness, payload, timeout, *, trace=False, measurement_atol=None):
    request = {"compile_settings": settings, "final_witness": witness, "track_boundary": trace}
    if measurement_atol is not None:
        request["measurement_atol"] = measurement_atol
    return _run(python, request, payload, timeout)


def _preserves(original, trial, atol=TOL):
    if original["status"] != trial["status"]:
        return False
    if not isclose(original["observed_probability"], trial["observed_probability"], abs_tol=atol, rel_tol=0):
        return False
    before = original.get("first_observed_divergence") or {}
    after = trial.get("first_observed_divergence") or {}
    return before.get("pass") == after.get("pass")


def _reduce(circuit, probe, budget):
    """Try contiguous deletions, then individual operations, within a fixed budget."""
    current = circuit.copy()
    tried = accepted = 0
    outcome = None
    width = max(1, len(current.data) // 2)
    while len(current.data) > 1 and width and tried < budget:
        kept_change = False
        for start in range(len(current.data) - width + 1):
            stop = start + width
            if stop - start == len(current.data):
                continue
            trial = current.copy()
            del trial.data[start:stop]
            tried += 1
            record = probe(trial)
            if record is not None:
                current, outcome = trial, record
                accepted += 1
                width = min(width, len(current.data) - 1)
                kept_change = True
                break
            if tried == budget:
                break
        if not kept_change:
            width = (width + 1) // 2 if width > 1 else 0
    return current, outcome, tried, accepted


def _save_replay(out, circuit, settings, witness, baseline, candidate, failing_key, atol=TOL):
    failed = {"baseline": baseline, "candidate": candidate}[failing_key]
    replay = REPRO.format(settings=settings, labels=witness["input_by_qubit"],
                         bases=witness["basis_by_qubit"], index=witness["index"], atol=atol,
                         stored_reference=witness["reference_probability"])
    recorded_witness = {**witness, "candidate_probability": failed["observed_probability"]}
    write_bundle(out, circuit, {
        "qiskit_version": failed["qiskit_version"], "status": "mismatch", "workflow": "preset",
        "compile_settings": settings, "comparison": "Recorded measurement on the selected input",
        "first_observed_divergence": failed.get("first_observed_divergence"),
        "checkpoints": failed.get("checkpoints", []), "boundary_witness": None,
        "final_witness": recorded_witness, "measurement_atol": atol,
    }, replay=replay)


_OPERATOR_REPLAY = """import json

sys.path.insert(0, str(bundle))
from _replay_worker import run

request = json.loads((bundle / "request.json").read_text())
result = run(bundle)
error, tolerance = result["operator_error"], request["operator_atol"]
print(f"Qiskit {result['qiskit_version']}: operator error={error:.12g}, tolerance={tolerance:.12g}")
probe = result.get("measurement_probe")
if probe is not None:
    labels = ", ".join(probe["input_by_qubit"])
    bases = ", ".join(probe["basis_by_qubit"])
    print(f"Prepare [{labels}], measure [{bases}] in qubit order, read {probe['outcome_high_to_low']}.")
    print(f"Outcome probability: reference={probe['reference_probability']:.9g}, "
          f"compiled={probe['candidate_probability']:.9g}")
    z_delta = probe["measurement_view"]["max_computational_basis_probability_delta"]
    print(f"Same-input Z-basis max probability delta={z_delta:.9g}")
    boundary = result.get("checkpoint_probabilities")
    if boundary is not None:
        row = result["first_observed_divergence"]
        print(f"{row['pass']} (callback {row['index'] + 1}): "
              f"before={boundary['before']:.9g}, after={boundary['after']:.9g}, "
              f"final={probe['candidate_probability']:.9g}")
raise SystemExit(int(error > tolerance))
"""


def _confirm(verification, candidate):
    if verification is None:
        return None
    if candidate["status"] == "unavailable":
        return "unreproduced" if candidate.get("error_code") == "reference_changed" else "inconclusive"
    if candidate["status"] != "mismatch":
        return "unreproduced"
    if verification["check"] == "whole_operation":
        expected = {"operator_error": verification["operator_error"]}
    else:
        witness = verification["witness"]
        expected = {"reference_probability": witness["reference_probability"],
                    "observed_probability": witness["candidate_probability"]}
    tolerance = verification["absolute_tolerance"]
    return "confirmed" if all(isclose(candidate[key], value, rel_tol=0, abs_tol=tolerance)
                              for key, value in expected.items()) else "unreproduced"


def _operator_investigation(out, settings, payload, pipeline, tolerance, baseline_python,
                            candidate_python, timeout, verification):
    fingerprint = sha256(payload).hexdigest()
    request = {"compile_settings": settings, "operator_atol": tolerance, "input_sha256": fingerprint}
    if pipeline is not None:
        request["pipeline_sha256"] = sha256(pipeline).hexdigest()
    search_request = {**request, "find_measurement_probe": True}
    baseline = _invoke(baseline_python, search_request, payload, timeout, pipeline=pipeline)
    candidate = _invoke(candidate_python, search_request, payload, timeout, pipeline=pipeline)
    outcome = _outcome(baseline, candidate)
    if baseline["status"] == "match":
        if candidate["status"] == "match":
            outcome = "equivalent"
        elif candidate["status"] == "mismatch":
            outcome = "new_mismatch"
    confirmation = _confirm(verification, candidate)
    if confirmation == "unreproduced":
        outcome = confirmation
    failing_key = ("candidate" if confirmation == "confirmed" or baseline["status"] != "mismatch"
                   else "baseline")
    mismatch = {"baseline": baseline, "candidate": candidate}[failing_key]
    first = (mismatch.get("first_observed_divergence") if mismatch["status"] == "mismatch"
             and confirmation not in ("unreproduced", "inconclusive") else None)
    replay_dir = None
    measurement_view = None
    if confirmation == "confirmed" or (confirmation is None and
            any(row["status"] == "mismatch" for row in (baseline, candidate))):
        witness = mismatch.get("measurement_probe")
        search = mismatch.get("measurement_search")
        if search is not None:
            measurement_view = {"build": failing_key, **search, "witness": witness}
            if "checkpoint_probabilities" in mismatch:
                measurement_view["checkpoint_probabilities"] = mismatch["checkpoint_probabilities"]
        if witness is not None:
            request["measurement_probe"] = witness
        replay_dir = "operator-replay"
        folder = out / replay_dir
        folder.mkdir()
        (folder / "input.qpy").write_bytes(payload)
        (folder / "request.json").write_text(json.dumps(request, indent=2) + "\n")
        if pipeline is not None:
            (folder / "pipeline.py").write_bytes(pipeline)
        for name in _WORKER_FILES:
            copyfile(Path(__file__).with_name(name), folder / name)
        hashes = {"input.qpy": fingerprint,
                  "request.json": sha256((folder / "request.json").read_bytes()).hexdigest()}
        if pipeline is not None:
            hashes["pipeline.py"] = request["pipeline_sha256"]
        (folder / "repro.py").write_text(render_replay(_OPERATOR_REPLAY, hashes), encoding="utf-8")
        (folder / "report.html").write_text(
            "<!doctype html><meta charset=utf-8><title>Operator replay</title>"
            "<h1>Operator replay</h1><p>Run <code>python repro.py</code> with either prepared Qiskit build.</p>"
            '<p><a href="../report.html">Investigation report</a> · <a href="repro.py">Replay script</a></p>'
        )
    scope = (f"Whole operation up to global phase. Maximum absolute matrix-entry error "
             f"with absolute tolerance {tolerance:g} and no relative tolerance.")
    return {"outcome": outcome, "baseline": baseline, "candidate": candidate, "witness": None,
            "measurement_view": measurement_view,
            **({"verification_replay": confirmation} if confirmation else {}),
            "first_observed_divergence": first, "replay_directory": replay_dir,
            "operator_check": {"absolute_tolerance": tolerance, "relative_tolerance": 0,
                               "metric": "max_absolute_phase_aligned_entry_error"},
            "guidance": replay_guidance(outcome, first=first,
                                         replay=f"python {replay_dir}/repro.py" if replay_dir else None,
                                         scope=scope, errors=(baseline, candidate))}


def _measurement_text(view, divergence):
    if view is None:
        return []
    build = view["build"]
    tolerance = view["absolute_tolerance"]
    witness = view["witness"]
    if witness is None:
        return [
            f"None of the {view['probes']} product measurement probes separated the reference and the "
            f"{build} output above {tolerance:g}. The whole-operation mismatch still applies."
        ]
    labels = ", ".join(witness["input_by_qubit"])
    bases = ", ".join(witness["basis_by_qubit"])
    lines = [
        f"Prepare [{labels}] and measure in [{bases}], both listed from qubit 0 upward. "
        f"Read outcome {witness['outcome_high_to_low']} with the highest qubit on the left.",
        f"That outcome has probability {witness['reference_probability']:.9%} in the input circuit "
        f"and {witness['candidate_probability']:.9%} in the {build} output.",
        describe_measurement_view(witness["measurement_view"]),
        f"This measurement illustrates one difference above {tolerance:g}. "
        "The whole-operation check determines the replay verdict."
    ]
    boundary = view.get("checkpoint_probabilities")
    if boundary is not None:
        lines.insert(2, f"At {divergence['pass']} (callback {divergence['index'] + 1}), the same outcome was "
                        f"{boundary['before']:.9%} before the pass and {boundary['after']:.9%} after it. "
                        "These snapshots show what the measurement revealed at the first whole-operation divergence.")
    return lines


def _resume_handoff(report):
    outcome = report["outcome"]
    roles = {"new_mismatch": ("baseline", "candidate"), "restored": ("candidate", "baseline")}
    if outcome not in roles or not report["replay_directory"]:
        next_step = report["guidance"]["next_step"]
        if outcome == "persists":
            next_step = "Replay the original capture with another known-good Qiskit environment."
        return {"status": "no_verified_build", "next_step": next_step}

    passing, failing = roles[outcome]
    passing_version = report[passing]["qiskit_version"]
    failing_version = report[failing]["qiskit_version"]
    pin = (f"qiskit=={passing_version}"
           if passing_version != failing_version and RELEASE.fullmatch(passing_version) else None)
    operator = report.get("operator_check")
    if operator:
        check = "whole_operation"
        tolerance = operator["absolute_tolerance"]
        scope = "Whole operation up to global phase"
    else:
        check = "observable"
        tolerance = report["measurement_atol"]
        witness = report["witness"]
        scope = (f"Probability of outcome {witness['outcome_high_to_low']} "
                 f"for input [{', '.join(witness['input_by_qubit'])}] "
                 f"in basis [{', '.join(witness['basis_by_qubit'])}]")
    original = "operator-replay" if operator else "original-replay"
    return {
        "status": "verified_build", "passing_build": passing, "qiskit_version": passing_version,
        "pin": pin, "check": check, "absolute_tolerance": tolerance, "scope": scope,
        "recheck_command": f"python {original}/repro.py",
        "environment": ("Use the tested Python environment. If you recreate it, match its dependencies."
                        if pin else "Use the exact Python environment that passed. A Qiskit version pin alone cannot identify it."),
        "limits": ("This check covers the original captured circuit and saved compiler settings. "
                   "Hardware execution, backend calibration and noise are outside its scope."),
    }


def _resume_text(resume):
    if resume["status"] == "no_verified_build":
        return ["This replay did not establish a build to resume with.", resume["next_step"]]
    version = resume["qiskit_version"]
    pin = f" Package pin `{resume['pin']}`." if resume["pin"] else ""
    return [
        f"Qiskit {version} ({resume['passing_build']}) passed on the original input.{pin}",
        f"{resume['scope']}. Absolute tolerance {resume['absolute_tolerance']:g}. {resume['limits']}",
        f"{resume['environment']} From the report directory run `{resume['recheck_command']}`. "
        "Exit 0 confirms agreement within the recorded check. Review the scope before rerunning your workload.",
    ]


def _write_handoff(out, report):
    guidance = report["guidance"]
    witness = report["witness"]
    conclusion = CONCLUSIONS[report["outcome"]]
    reduction = report["reduction"]
    headline = (f'{reduction["original_operations"]} → {reduction["retained_operations"]} operations. '
                f'{reduction["attempts"]} deletion trials, {reduction["accepted"]} kept.')
    replay_dir = report["replay_directory"]
    evidence = []
    discovery = report.get("witness_discovery")
    view_note = ""
    if discovery:
        view_note = (f"When finding this witness on the {discovery['role']} "
                     f"(Qiskit {discovery['qiskit_version']}), Breadcrumbs compared the compiled output with the input. "
                     + describe_measurement_view(discovery["measurement_view"]))
        evidence.append(view_note)
    operator_check = report.get("operator_check")
    if operator_check:
        evidence.append(f"Whole-operation absolute tolerance is {operator_check['absolute_tolerance']:g}.")
    if witness is not None:
        evidence.append(f"Recorded outcome `{witness['outcome_high_to_low']}` has an input-circuit probability of "
                        f"{witness['reference_probability']:.9f}. "
                        f"Input by qubit: `{', '.join(witness['input_by_qubit'])}`. "
                        f"Basis by qubit: `{', '.join(witness['basis_by_qubit'])}`.")
    status_labels = {"match": "Agrees with reference", "no_witness": "Agrees under this check",
                     "mismatch": "Differs from reference", "unavailable": "Inconclusive"}
    for label, key in [("Baseline", "baseline"), ("Candidate", "candidate")]:
        row = report[key]
        measurement = f", observed {row['observed_probability']:.9f}" if "observed_probability" in row else ""
        if "operator_error" in row:
            measurement = f", operator error {row['operator_error']:.6g}"
        note = f" ({row['error']})" if row.get("error") else ""
        evidence.append(f"{label}: Qiskit {row.get('qiskit_version', 'unknown')}, {status_labels[row['status']]}{measurement}{note}.")
    confirmation = report.get("verification_replay")
    if confirmation:
        evidence.append(f"Captured verification mismatch replay: {confirmation}.")
    divergence = report["first_observed_divergence"]
    if divergence:
        evidence.append(f"First observed divergence: {divergence['pass']} at callback {divergence['index'] + 1}.")
    evidence.append(f"Capture fingerprint (SHA-256): `{report['input_sha256']}`.")
    detail = (
        f"From the bundle directory, run `python {replay_dir}/repro.py` with each prepared Qiskit environment. "
        "Exit 1 means a difference. Exit 0 means agreement within tolerance. Exit 2 means the replay could not complete."
        if replay_dir else "The captured circuit and JSON evidence are available for the next run."
    )
    measurement_text = _measurement_text(report.get("measurement_view"), divergence)
    measurement_md = "\n\n## Measurement probe\n\n" + "\n\n".join(measurement_text) if measurement_text else ""
    measurement_html = ("<h2>Measurement probe</h2>" +
                        "".join(f"<p>{escape(line)}</p>" for line in measurement_text)
                        if measurement_text else "")
    resume_text = _resume_text(report["resume"])
    resume_md = "\n\n## Resume work\n\n" + "\n\n".join(resume_text)
    resume_html = "<h2>Resume work</h2>" + "".join(
        f"<p>{escape(line).replace('`', '')}</p>" for line in resume_text
    )
    settings = json.dumps(report["compile_settings"], indent=2)
    draft = (f"# Qiskit upgrade investigation\n\n{conclusion}\n\n"
             + resume_md.lstrip("\n") + "\n\n## Evidence\n\n"
             + "\n".join(f"- {line}" for line in evidence)
             + measurement_md
             + f"\n\n## Next step\n\n{guidance['next_step']}\n\n## Reduction\n\n{headline} {reduction['note']}\n\n"
               f"## Replay\n\n{detail}\n\nCompiler settings:\n\n```json\n{settings}\n```\n")
    (out / "issue-draft.md").write_text(draft, encoding="utf-8")
    links = '<a href="captured.qpy">Captured input</a> · <a href="investigation.json">JSON evidence</a> · <a href="issue-draft.md">Issue draft</a>'
    if replay_dir:
        links += f' · <a href="{replay_dir}/report.html">Replay bundle</a>'
        if replay_dir == "reduced-replay":
            links += ' · <a href="original-replay/report.html">Original replay</a>'
    cards = []
    for label, key in [("Baseline", "baseline"), ("Candidate", "candidate")]:
        row = report[key]
        observed = row.get("observed_probability")
        status = escape(status_labels[row["status"]])
        metric = status
        if observed is not None:
            metric = f"{observed:.2%} outcome probability"
        if "operator_error" in row:
            metric = f"{row['operator_error']:.6g} operator error"
        explanation = f"<p>{status}</p>" if metric != status else ""
        cards.append(f'<section class="card"><h2>{label}</h2><p>Qiskit {escape(row.get("qiskit_version", "unknown"))}</p>'
                     f'<strong>{metric}</strong>{explanation}</section>')
    measurement = (f'<p>Outcome <code>{escape(witness["outcome_high_to_low"])}</code> · '
                   f'Reference <strong>{witness["reference_probability"]:.2%}</strong></p>'
                   f'<p>Input by qubit <code>{escape(", ".join(witness["input_by_qubit"]))}</code> · '
                   f'Basis by qubit <code>{escape(", ".join(witness["basis_by_qubit"]))}</code></p>'
                   if witness else "")
    if view_note:
        measurement += f"<p>{escape(view_note)}</p>"
    confirmation_note = (f'<p>Captured verification mismatch replay: {escape(confirmation)}.</p>'
                         if confirmation else "")
    first = (f'<p>First observed divergence: <code>{escape(divergence["pass"])}</code>, '
             f'callback {divergence["index"] + 1}.</p>' if divergence else "")
    html = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Qiskit Breadcrumbs | Upgrade investigation</title>
<style>
body{{margin:0;background:#f5f3f9;color:#221e31;font:16px/1.55 system-ui,sans-serif}}
main{{max-width:52rem;margin:auto;padding:clamp(1rem,4vw,3rem)}}
header{{background:#24183d;color:#fff;border-radius:1rem;padding:1.3rem 1.8rem}}
h1{{line-height:1.18}} a{{color:#514078}} .cards{{display:grid;gap:1rem;
grid-template-columns:repeat(auto-fit,minmax(min(100%,14rem),1fr))}}
.card{{padding:1rem;background:#fff;border:1px solid #ded7ec;border-radius:.65rem}}.card h2{{margin:0}}
</style></head><body><main><header><p>Qiskit Breadcrumbs · Upgrade investigation</p>
<h1>{escape(conclusion)}</h1></header>{resume_html}{confirmation_note}{measurement}<div class="cards">{''.join(cards)}</div>{measurement_html}
{first}<h2>Next step</h2><p>{escape(guidance["reason"])}</p><p>{escape(guidance["next_step"])}</p>
<h2>Circuit reduction</h2><p><strong>{escape(headline)}</strong></p><p>{escape(reduction["note"])}</p>
<h2>Run or share the evidence</h2><p>{escape(detail).replace('`', '')}</p><p>{links}</p>
</main></body></html>"""
    (out / "report.html").write_text(html, encoding="utf-8")


def investigate(circuit, *, baseline_python, candidate_python, basis_gates, optimization_level,
                seed_transpiler, out, budget=24, timeout=30, operator_atol=None,
                pipeline_file=None, factory="build_pass_manager", verification=None):
    """Capture a trusted small circuit and automate a two-build preset investigation."""
    started = perf_counter()
    verify_supported(circuit)
    if (type(budget) is not int or not 0 <= budget <= 100 or not isfinite(timeout)
            or not 0 < timeout <= 600):
        raise ValueError("Use a reduction budget from 0 to 100 and a positive timeout at most 600 seconds")
    if operator_atol is not None and (type(operator_atol) not in (int, float)
                                      or not isfinite(operator_atol) or not 0 < operator_atol <= 1):
        raise ValueError("Set the operator tolerance above zero and at most one")
    pipeline = None
    if pipeline_file is not None:
        if operator_atol is None or basis_gates is not None or not isinstance(factory, str) or not factory.isidentifier():
            raise ValueError("A trusted pass recipe requires whole-operation mode, no basis override and a valid factory name")
        pipeline = _read_bounded(Path(pipeline_file), 256_000)
        settings = {"factory": factory}
    else:
        if (not isinstance(basis_gates, (list, tuple)) or not basis_gates
                or not all(isinstance(gate, str) and gate for gate in basis_gates)
                or type(optimization_level) is not int or optimization_level not in range(4)
                or type(seed_transpiler) is not int or seed_transpiler < 0):
            raise ValueError("Supply a gate basis, optimization level 0–3 and nonnegative seed")
        settings = {"basis_gates": list(basis_gates), "optimization_level": optimization_level,
                    "seed_transpiler": seed_transpiler}
    payload = _payload(circuit, compatible=True) if verification else _qpy(circuit)
    out = Path(out)
    out.mkdir()
    (out / "captured.qpy").write_bytes(payload)
    if operator_atol is not None:
        report = _operator_investigation(out, settings, payload, pipeline, operator_atol,
                                         baseline_python, candidate_python, timeout, verification)
        report.update(schema_version=1, breadcrumbs_version=version("qiskit-breadcrumbs-pilot"),
                      input_sha256=sha256(payload).hexdigest(), compile_settings=settings,
                      elapsed_seconds=round(perf_counter() - started, 3),
                      reduction={"original_operations": circuit.size(), "retained_operations": circuit.size(),
                                 "budget": 0, "attempts": 0, "accepted": 0, "unavailable_comparisons": 0,
                                 "note": "Whole-operation mode preserves the captured circuit for replay."})
        return _save_handoff(out, report)
    measurement_atol = verification["absolute_tolerance"] if verification else None
    tolerance = measurement_atol if measurement_atol is not None else TOL
    witness = verification["witness"] if verification else None
    witness_discovery = None
    if witness is None:
        baseline = _discover(baseline_python, settings, payload, timeout)
        witness = baseline.get("final_witness")
        if witness is None:
            candidate = _discover(candidate_python, settings, payload, timeout)
            witness = candidate.get("final_witness")
        if witness and witness.get("measurement_view"):
            role = "baseline" if baseline.get("final_witness") else "candidate"
            source = baseline if role == "baseline" else candidate
            # The saved comparison below replays one outcome on both builds.
            # Keep discovery measurements with the build that produced them.
            witness = dict(witness)
            witness_discovery = {"role": role, "qiskit_version": source["qiskit_version"],
                                 "measurement_view": witness.pop("measurement_view")}
    if witness is not None:
        baseline = _compare(baseline_python, settings, witness, payload, timeout, trace=True, measurement_atol=measurement_atol)
        candidate = _compare(candidate_python, settings, witness, payload, timeout, trace=True, measurement_atol=measurement_atol)
        outcome = _outcome(baseline, candidate)
        if baseline["status"] == "match" and candidate["status"] == "mismatch":
            outcome = "new_mismatch"
    else:
        outcome = ("equivalent" if baseline["status"] == candidate["status"] == "no_witness"
                   else "unavailable")
    confirmation = _confirm(verification, candidate)
    if confirmation == "unreproduced":
        outcome = confirmation
    failing_key = "candidate" if confirmation == "confirmed" or outcome == "new_mismatch" else "baseline"
    failure = {"baseline": baseline, "candidate": candidate}[failing_key]
    replay_dir = None
    retained, attempts, accepted, errors = circuit, 0, 0, 0
    if (witness is not None and failure["status"] == "mismatch"
            and confirmation not in ("unreproduced", "inconclusive")):
        replay_dir = "original-replay"
        _save_replay(out / replay_dir, circuit, settings, witness, baseline, candidate, failing_key, tolerance)
    if outcome in ("restored", "new_mismatch"):
        def probe(trial):
            nonlocal errors
            trial_payload = _payload(trial, compatible=True) if verification else _qpy(trial)
            trial_base = _compare(baseline_python, settings, witness, trial_payload, timeout, trace=True, measurement_atol=measurement_atol)
            if trial_base["status"] == "unavailable" and trial_base.get("error_code") != "reference_changed":
                errors += 1
            if not _preserves(baseline, trial_base, tolerance):
                return None
            trial_candidate = _compare(candidate_python, settings, witness, trial_payload, timeout, trace=True, measurement_atol=measurement_atol)
            if trial_candidate["status"] == "unavailable" and trial_candidate.get("error_code") != "reference_changed":
                errors += 1
            return (trial_base, trial_candidate) if _preserves(candidate, trial_candidate, tolerance) else None

        retained, last, attempts, accepted = _reduce(circuit, probe, budget)
        if last is not None:
            replay_dir = "reduced-replay"
            _save_replay(out / replay_dir, retained, settings, witness, *last, failing_key, tolerance)
        note = ("Smallest circuit found in this deletion search. Tests preserved the reference, "
                "both measured results and the first observed pass where recorded. A pass name alone "
                "does not establish the same root cause.")
        if not accepted:
            note = "No reduction passed the checks within this search. The original replay is retained."
    else:
        note = "Reduction requires one build to disagree and the other to match the recorded measurement."
    report = {"schema_version": 1, "breadcrumbs_version": version("qiskit-breadcrumbs-pilot"),
              "outcome": outcome, "compile_settings": settings, "input_sha256": sha256(payload).hexdigest(),
              "witness": witness, "baseline": baseline, "candidate": candidate, "replay_directory": replay_dir,
              "measurement_atol": tolerance,
              **({"witness_discovery": witness_discovery} if witness_discovery else {}),
              "first_observed_divergence": (failure.get("first_observed_divergence")
                                            if confirmation not in ("unreproduced", "inconclusive") else None),
              **({"verification_replay": confirmation} if confirmation else {}),
              "reduction": {"original_operations": circuit.size(), "retained_operations": retained.size(),
                            "budget": budget, "attempts": attempts, "accepted": accepted,
                            "unavailable_comparisons": errors, "note": note},
              "elapsed_seconds": round(perf_counter() - started, 3)}
    scope = ("Recorded measurement under the saved compiler settings." if witness is not None
             else "Full operation up to global phase at the compiler check's default numerical tolerance.")
    if measurement_atol is not None:
        scope += f" Absolute tolerance {tolerance:g}."
    report["guidance"] = replay_guidance(outcome, first=report["first_observed_divergence"],
                                         replay=f"python {replay_dir}/repro.py" if replay_dir else None,
                                         scope=scope, errors=(baseline, candidate))
    return _save_handoff(out, report)


def _save_handoff(out, report):
    report["resume"] = _resume_handoff(report)
    (out / "investigation.json").write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    _write_handoff(out, report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(prog="qiskit-breadcrumbs investigate", description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="trusted local QPY circuit")
    compiler = parser.add_mutually_exclusive_group(required=True)
    compiler.add_argument("--basis", help="comma-separated basis gates")
    compiler.add_argument("--pipeline", type=Path, help="trusted local Python pass recipe for whole-operation mode")
    parser.add_argument("--factory", default="build_pass_manager", help="pass factory in the trusted recipe")
    parser.add_argument("--operator-atol", type=float, help="compare full operations at this absolute tolerance")
    parser.add_argument("--optimization", type=int, default=3)
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--baseline-python", required=True, type=Path)
    parser.add_argument("--candidate-python", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--budget", default=24, type=int, help="maximum deletion trials")
    parser.add_argument("--timeout", default=30, type=float, help="seconds per compiler process")
    args = parser.parse_args(argv)
    try:
        circuits = qpy.load(BytesIO(_read_bounded(args.input, 1_000_000)))
        if len(circuits) != 1:
            raise ValueError("Expected one QPY circuit")
        report = investigate(circuits[0], baseline_python=args.baseline_python,
                             candidate_python=args.candidate_python, basis_gates=args.basis.split(",") if args.basis else None,
                             optimization_level=args.optimization, seed_transpiler=args.seed,
                             out=args.out, budget=args.budget, timeout=args.timeout, operator_atol=args.operator_atol,
                             pipeline_file=args.pipeline, factory=args.factory)
    except (OSError, ValueError, QiskitError) as error:
        print(f"Unable to investigate safely: {error}", file=sys.stderr)
        print_next_step(blocked(error), file=sys.stderr)
        return 2
    print(CONCLUSIONS[report["outcome"]])
    print_next_step(report["guidance"])
    print(f"Open {args.out / 'report.html'}. Handoff draft: {args.out / 'issue-draft.md'}")
    return (0 if report["outcome"] in ("restored", "equivalent")
            else 2 if report["outcome"] == "unavailable" else 1)
