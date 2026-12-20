"""Write portable evidence and a self-contained, script-free report."""

from hashlib import sha256
from html import escape
from importlib.metadata import version
from io import BytesIO
import json
import platform
from pathlib import Path
from textwrap import indent

from qiskit import qpy

from ._guidance import replay_guidance


def render_replay(source, hashes):
    """Guard a standalone replay so an invalid result exits 2."""
    guard = f"""from hashlib import sha256
from pathlib import Path
import sys

try:
    bundle = Path(__file__).resolve().parent
    for name, expected in {hashes!r}.items():
        if sha256((bundle / name).read_bytes()).hexdigest() != expected:
            raise ValueError(f"{{name}} differs from its recorded SHA-256.")
"""
    footer = """except Exception as error:
    print(f"Inconclusive. {error}", file=sys.stderr)
    raise SystemExit(2)
"""
    return guard + indent(source.rstrip() + "\n", "    ") + footer


def describe_measurement_view(view):
    """Explain the evidence for a discovered witness using its original thresholds."""
    tolerance = view["absolute_tolerance"]
    z_delta = view["max_computational_basis_probability_delta"]
    text = (f"For the same input, the largest probability change in the all-Z measurement "
            f"was {z_delta:.6g} (absolute tolerance {tolerance:g}).")
    if z_delta <= tolerance:
        text += " The all-Z view agreed within tolerance. The reported witness separates the outputs."
    marginal_delta = view.get("max_proper_marginal_probability_delta")
    if marginal_delta is not None and marginal_delta <= tolerance:
        text += (" For the witness measurement, every proper subset of its outcome bits agreed "
                 "within tolerance on each probability. The difference appears in the joint result.")
    return text


def render_html(summary, has_replay, has_pipeline):
    e = escape
    status = {"mismatch": "Behavior changed", "equivalent": "Equivalent under this check",
              "unavailable": "Inconclusive"}[summary["status"]]
    guidance = summary["guidance"]
    first = summary["first_observed_divergence"]
    checkpoint = (f'{first["pass"]} · callback {first["index"] + 1} of {len(summary["checkpoints"])}'
                  if first else "No divergent checkpoint captured")
    witness = summary["final_witness"]
    if witness:
        original = witness["reference_probability"]
        compiled = witness["candidate_probability"]
        evidence = (
            "<div class='scores'>"
            f"<div><small>Original</small><strong>{original:.2%}</strong></div>"
            f"<div><small>After compilation</small><strong>{compiled:.2%}</strong></div>"
            "</div>"
            f"<p>Probability of outcome <code>{e(witness['outcome_high_to_low'])}</code>. "
            f"Input by qubit: <code>{e(', '.join(witness['input_by_qubit']))}</code>. "
            f"Measurement basis by qubit: <code>{e(', '.join(witness['basis_by_qubit']))}</code>.</p>"
        )
        if witness.get("measurement_view"):
            evidence += f"<p>{e(describe_measurement_view(witness['measurement_view']))}</p>"
    else:
        evidence = "<p>No final measurement witness was recorded for this result.</p>"
    rows = "".join(
        f"<tr><td>{row['index'] + 1}</td><td>{e(row['pass'])}</td><td>{row['gates']}</td>"
        f"<td>{'Equivalent' if row['equivalent'] else 'Different'}</td></tr>"
        for row in summary["checkpoints"]
    )
    replay = ("<p>From this bundle directory, run <code>python repro.py</code>. Exit 1 means "
              "the recorded observable differs. Exit 0 means it matches. Exit 2 means the replay could not complete.</p>"
              if has_replay else "<p>This bundle has no failing-witness replay script.</p>")
    if has_pipeline:
        replay += ("<p>The isolated replay uses the bundled Python pipeline. Review and run it only "
                   "if you trust the source. Install the same Qiskit and pass dependencies first.</p>")
    links = '<a href="input.qpy">Input circuit</a> · <a href="trace.json">Machine-readable trace</a>'
    if has_replay:
        links += ' · <a href="repro.py">Replay script</a>'
    if has_pipeline:
        links += ' · <a href="pipeline.py">Pass factory</a>'
    settings = e(json.dumps({"compile_settings": summary["compile_settings"],
                             "environment": summary["environment"],
                             "input_sha256": summary["input_sha256"],
                             "schema_version": summary["schema_version"],
                             **({"operator_check": summary["operator_check"]} if "operator_check" in summary else {}),
                             **({"pipeline_sha256": summary["pipeline_sha256"]} if has_pipeline else {})},
                            indent=2))
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Qiskit Breadcrumbs | {e(status)}</title>
<style>
:root{{color-scheme:light;font:16px/1.55 system-ui,sans-serif;color:#221e31;background:#f5f3f9}}
body{{margin:0}} main{{max-width:52rem;margin:auto;padding:clamp(1rem,4vw,3rem)}}
header{{background:#24183d;color:#fff;padding:1.5rem clamp(1rem,4vw,2rem);border-radius:1rem}}
header p{{margin:.25rem 0}} h1{{font-size:clamp(2rem,5vw,3rem);line-height:1.12;margin:.4rem 0}}
h2{{font-size:1.3rem;margin:1.6rem 0 .5rem}} a{{color:#514078}}
.scores{{display:flex;gap:1rem;flex-wrap:wrap}} .scores div{{background:#fff;border:1px solid #ded7ec;
padding:.65rem 1rem;border-radius:.65rem;min-width:9rem}} strong{{display:block;font-size:1.75rem}}
table{{border-collapse:collapse;width:100%;background:#fff}} td,th{{text-align:left;padding:.5rem;
border-bottom:1px solid #ded7ec;overflow-wrap:anywhere}} pre{{overflow:auto;background:#fff;padding:1rem}}
code{{overflow-wrap:anywhere}}
</style></head><body><main>
<header><p>Qiskit Breadcrumbs · {e(summary['circuit_name'])}</p>
<h1>{e(status)}</h1><p>{e(summary['comparison'])}</p></header>
<section><h2>Next step</h2><p>{e(guidance["reason"])}</p><p>{e(guidance["next_step"])}</p></section>
<section><h2>First observed divergence</h2><p>{e(checkpoint)}</p>
<p>A checkpoint identifies where the difference became visible in this run.</p></section>
<section><h2>Measurement evidence</h2>{evidence}</section>
<section><h2>Pass timeline</h2><table><thead><tr><th scope="col">Callback</th><th scope="col">Pass</th>
<th scope="col">Operations</th><th scope="col">Comparison</th></tr></thead><tbody>{rows}</tbody></table></section>
<section><h2>Replay this result</h2>{replay}<p>{links}</p></section>
<section><h2>Settings and provenance</h2><pre>{settings}</pre></section>
</main></body></html>
"""


def write_bundle(path, circuit, summary, *, replay=None, pipeline=None):
    buffer = BytesIO()
    qpy.dump(circuit, buffer)
    payload = buffer.getvalue()
    if len(payload) > 1_000_000:
        raise ValueError("Replay bundle input exceeds the 1 MB QPY limit")
    summary = {**summary, "schema_version": 1, "circuit_name": circuit.name,
               "input_sha256": sha256(payload).hexdigest(),
               "environment": {"breadcrumbs": version("qiskit-breadcrumbs-pilot"),
                               "python": platform.python_version(), "qiskit": summary["qiskit_version"],
                               "numpy": version("numpy")}}
    summary.setdefault("guidance", replay_guidance(
        summary["status"], first=summary["first_observed_divergence"],
        replay="python repro.py" if replay else None, scope=summary["comparison"]))
    if pipeline is not None:
        summary["pipeline_sha256"] = sha256(pipeline).hexdigest()
    trace = json.dumps(summary, indent=2, allow_nan=False) + "\n"
    page = render_html(summary, replay is not None, pipeline is not None)
    path = Path(path)
    path.mkdir(exist_ok=False)
    (path / "input.qpy").write_bytes(payload)
    (path / "trace.json").write_text(trace, encoding="utf-8")
    (path / "report.html").write_text(page, encoding="utf-8")
    if pipeline is not None:
        (path / "pipeline.py").write_bytes(pipeline)
    if replay is not None:
        hashes = {"input.qpy": summary["input_sha256"]}
        if pipeline is not None:
            hashes["pipeline.py"] = summary["pipeline_sha256"]
        (path / "repro.py").write_text(render_replay(replay, hashes), encoding="utf-8")
    return summary
