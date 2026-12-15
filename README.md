# Qiskit Breadcrumbs

A local CLI for investigating transpiler regressions in small Qiskit circuits. It compares the input and transpiled circuit, then records the first pass where it observes a behavioral difference. When a measurement exposes the final mismatch, the CLI generates a runnable regression check.

A quantum compiler rewrites circuits into gates a target device can run. If a rewrite changes the computation, a small reproducer helps maintainers investigate the compiler pass and keep a test for later builds. A two-qubit test can catch a mistake in a pass that also runs on much larger circuits.

## Historical demo

On Qiskit 2.5.0, the demo reports:

```text
First observed divergence: CommutativeCancellation (execution 10 of 37).
Report saved to historical-bug
Outcome 00: expected=0.000000000, actual=0.500000000
```

The first two lines come from the CLI. The last line comes from the generated check. The probability of measuring `00` changes from 0% to 50%.

The demo uses the three-gate circuit originally reported by [@cleitonaugusto in Qiskit issue #16594](https://github.com/Qiskit/qiskit/issues/16594). Qiskit fixed the bug in [2.5.1](https://qiskit.qotlabs.org/docs/api/qiskit/release-notes/2.5).

## Try it

Use Python 3.10 or later and Qiskit 2.5.x. From a local copy of this repository, run the following in a shell:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install . 'qiskit==2.5.0'
qiskit-breadcrumbs --demo --out historical-bug
python historical-bug/repro.py
```

Both the demo and the generated check deliberately exit with status 1 on Qiskit 2.5.0. Upgrade to a fixed compiler and run the **same** generated check again. It should print matching probabilities and exit with status 0.

```sh
python -m pip install 'qiskit==2.5.1'
python historical-bug/repro.py
```

The CLI runs locally after installation and has no telemetry. It needs no quantum processor or cloud account.

## Use your own circuit

Save one trusted circuit with Qiskit's `qpy.dump`. This release supports bound unitary circuits with 1–3 qubits and at most 1,000 top-level instructions, with no classical bits or wire remapping. The QPY file must be at most 1 MB. Use the basis, optimization level, and seed from the failing run.

```sh
qiskit-breadcrumbs --input circuit.qpy --basis rz,sx,x,cx --optimization 3 --seed 17 --out local-report
```

On a mismatch, the CLI creates a new report directory containing:

- `trace.json` with the compiler settings, pass checkpoints, and any measurement evidence found.
- `input.qpy` with the original circuit.
- `report.html` with the result, pass timeline, measurement evidence, and replay instructions. Open it directly in a browser.
- `repro.py` when the search finds a measurement probability difference greater than `1e-6` for the final mismatch. Keep this file next to `input.qpy` to run it.

Exit status `0` means the final circuits compare as equivalent up to global phase under Qiskit's numerical tolerances. Status `1` means a mismatch report was written. Status `2` means unsupported input or an execution error. The trace reports the first observed divergence. A clean result applies to the stated compiler settings and comparison, which excludes phase differences that only affect controlled use.

Use `--report-all` to save a report for an equivalent result as well. The default behavior and exit statuses are unchanged. JSON traces add `schema_version`, `status`, `workflow`, environment versions, and the SHA-256 of the QPY input while retaining the existing trace fields.

## Trace an isolated pass

Install Breadcrumbs and run the two HoareOptimizer examples in a fresh environment:

```sh
python -m pip install '.[hoare]' 'qiskit==2.5.2'
python examples/hoare_cases.py --out hoare-reports
python hoare-reports/16977-dropped-z/repro.py
```

Open any `report.html` in `hoare-reports`. The three mismatch reports each have a replay script that exits 1 on the tested build. The cache-disabled control produces an equivalent report and needs no failing-witness script.

| Public report | Isolated result on Qiskit 2.5.2 |
|---|---|
| [#17056](https://github.com/Qiskit/qiskit/issues/17056) | Pauli evolution and product rotation fixtures each lose an observable contribution. The probability of measuring 1 falls from 8.73% and 2.23%, respectively, to zero. |
| [#16977](https://github.com/Qiskit/qiskit/issues/16977) | The ideal two-qubit readout changes from `11` to `10`. With the pass cache disabled, the initialized state agrees with the reference. |

For your own case, write a trusted, self-contained Python module with a zero-argument factory that returns a fresh Qiskit `PassManager`. Use ordinary imports for dependencies and record their versions when sharing the bundle. Breadcrumbs runs the recipe and copies it into the report so the same factory can run during replay.

```python
from qiskit_breadcrumbs.isolated import run_isolated

summary = run_isolated(circuit, "my_passes.py", out="local-report")
print(summary["status"])
```

The default factory name is `build_pass_manager`. Use `factory="another_factory"` to select a different function. Isolated comparisons apply to the all-zero input state up to global phase. The optional `compare_terminal_prefix=True` setting feeds the original circuit to the pass and removes terminal measurements only from the comparison snapshots. It does not check classical output behavior. Mid-circuit measurements and remapped wires remain unsupported. Review `pipeline.py` before replaying someone else's bundle and install Breadcrumbs together with the required pass dependencies.

## Compare an affected build and a candidate

v0.5.0 can replay a preset bundle with a final measurement witness in two local Python environments. Both runs use the same QPY input, compiler settings, preparation, measurement basis, and outcome. Breadcrumbs checks that each environment reproduces the stored reference probability before judging its compiled output.

For [Qiskit #17057](https://github.com/Qiskit/qiskit/issues/17057), use a Python 3.10+ shell from this checkout:

```sh
python -m venv .venv-old
.venv-old/bin/python -m pip install . 'qiskit==2.5.2'
.venv-old/bin/python examples/issue_17057.py
.venv-old/bin/qiskit-breadcrumbs --input issue-17057.qpy --basis cx,rz,sx,x --optimization 0 --seed 17 --out synthesis-bug

python -m venv .venv-fixed
.venv-fixed/bin/python -m pip install 'qiskit==2.6.2'
.venv-old/bin/qiskit-breadcrumbs compare synthesis-bug --baseline-python .venv-old/bin/python --candidate-python .venv-fixed/bin/python --out synthesis-comparison
```

The first Breadcrumbs command deliberately exits 1. Continue with the fixed environment and open `synthesis-comparison/report.html` directly in a browser. The report includes the actual Qiskit versions and the probability from each build. `comparison.json` contains the same result for automation. The two replay interpreters need Qiskit and its ordinary dependencies. Only the environment calling the Breadcrumbs CLI needs Breadcrumbs itself. Provide the full path to each virtual environment's Python executable.

| Exit | Meaning |
|---|---|
| 0 | The baseline reproduced the mismatch and the candidate matched the stored observable. |
| 1 | The mismatch persists on the candidate, or the baseline no longer reproduced the mismatch. See the report for the exact outcome. |
| 2 | A replay environment could not produce a comparable result, or the bundle or arguments were invalid. Environment errors are recorded in the comparison report. |

Use a trusted preset replay bundle with trace schema version 1, available in v0.2.0 and later. Breadcrumbs validates the recorded input hash and uses the stored witness directly. It does not execute the bundle's Python scripts for this comparison. Isolated-pass bundles retain their own `repro.py` workflow. A matching witness is evidence about that recorded measurement under the tested settings.

## Investigate an upgrade in one command

v0.9.0 takes a trusted QPY circuit, its compiler settings, and two prepared Python environments. It captures the input, searches for a measurement witness, compares the two builds, tries bounded circuit reductions, and writes a local handoff. With the two environments from the preceding example:

```sh
.venv-old/bin/qiskit-breadcrumbs investigate --input issue-17057.qpy --basis cx,rz,sx,x \
  --optimization 0 --seed 17 --baseline-python .venv-old/bin/python \
  --candidate-python .venv-fixed/bin/python --out upgrade-investigation
```

Open `upgrade-investigation/report.html` for the verdict. `investigation.json` records the observed probabilities, exact compiler settings, Qiskit versions, input fingerprint, and reduction counts. `issue-draft.md` is a draft you can review and share. When a mismatch is reproduced, the report links to the selected replay bundle. The original mismatch bundle remains available if a reduced case is found. Breadcrumbs writes these files locally.

From a notebook, call `qiskit_breadcrumbs.investigation.investigate(circuit, ...)` with your existing circuit object and the same settings. Supply `baseline_python`, `candidate_python`, `basis_gates`, `optimization_level`, `seed_transpiler`, and `out`. This captures the circuit without a separate QPY export. With the CLI, you supply a trusted QPY file.

The reducer tries deleting blocks and individual operations whenever exactly one build matches the recorded measurement. It keeps only changes that preserve the reference probability, both compiled probabilities, and the first observed pass name when recorded. It reports the smallest circuit found by this search and keeps the original when a deletion cannot preserve the evidence. `--budget` limits deletion attempts, and `--timeout` limits each Python replay. A shared pass name is a starting point for checking the cause.

The public #17057 reproducer is already a single instruction. To exercise reduction, `examples/pad_17057.py issue-17057.qpy padded.qpy` with one of the Qiskit Python environments creates a labeled, deliberately padded variant and checks operator equivalence before writing it. Run the same investigation with `--input padded.qpy` and a different output directory to test removal of the redundant operations. The public fixture and the padded exercise serve different purposes.

This workflow accepts the same small preset circuits as the CLI. Isolated-pass cases still use the separate Python workflow. It checks the recorded simulated observable and does not establish whole-program equivalence from a passing measurement. Exit status 0 records restoration or agreement on both builds, 1 records a remaining or new discrepancy, and 2 means the run could not be compared or the invocation was invalid.

## Reproduce a two-qubit synthesis bug

In [Qiskit issue #17057](https://github.com/Qiskit/qiskit/issues/17057), @love-os-architect reported that compiling a particular two-qubit gate changed the circuit's behavior. On Qiskit 2.5.2, Breadcrumbs finds the first divergence at `UnitarySynthesis`. With both qubits initialized to zero and measured in the Z basis, the probability of `11` changes from **8.73% to 31.88%**. The generated check may report the complementary outcome `00`, which shows the same gap.

From the repository root with the CLI's virtual environment active, generate the input using [the example script](examples/issue_17057.py) and run it through the regular `--input` path:

```sh
python -m pip install . 'qiskit==2.5.2'
python examples/issue_17057.py
qiskit-breadcrumbs --input issue-17057.qpy --basis cx,rz,sx,x --optimization 0 --seed 17 --out synthesis-bug
python synthesis-bug/repro.py
```

The last two commands exit with status 1 on 2.5.2. Use a separate environment to run the same generated check against Qiskit 2.6.2, which includes [the upstream fix](https://github.com/Qiskit/qiskit/pull/17163). The check prints matching probabilities and exits with status 0.

```sh
python -m venv .venv-fixed
.venv-fixed/bin/python -m pip install 'qiskit==2.6.2'
.venv-fixed/bin/python synthesis-bug/repro.py
```

GitHub Actions runs both upstream cases on Python 3.10 and 3.12.

## Feedback

If you try Breadcrumbs on a transpiler regression, open an issue with whatever you can share. Which Qiskit version did you use? Did the pass trace help? Was the generated test something you could keep?

## License

[Apache License 2.0](LICENSE)

### Next steps in reports

Version 0.9.1 includes a verdict, the scope or blocker, and a next step in
the JSON and HTML reports. The CLI also prints the next step. A difference
points to the replay and first observed pass when available. An agreement
covers the scope recorded in that report. An inconclusive run includes
the reason it stopped.

Use the isolated CLI with a trusted local QPY circuit and Python recipe.

```sh
qiskit-breadcrumbs isolated --input circuit.qpy --pipeline pipeline.py --out isolated-report
```

The recipe provides a fresh PassManager through `build_pass_manager`
or the function named by `--factory`. Use `--terminal-prefix` to omit
final measurements for a pre-measurement comparison. The initialized-state
verdict is accompanied by a full-operation diagnostic at absolute tolerance
1e-9 and zero relative tolerance. Passes intended for initialized qubits
can legitimately change the full operation, so their two results are
recorded independently.

The isolated check keeps a 1,000-instruction limit on inputs. Its output
budget defaults to 4,096 instructions and can be set with
`--output-gate-limit`. Classical control and other unsupported circuit
features produce an inconclusive report with the captured input and recipe.
Python callers that want the same behavior can set
`report_inconclusive=True` on `run_isolated`.

The isolated CLI returns 0 for agreement in the stated scope, 1 for a
reported behavioral difference, and 2 for an inconclusive check or input
error. Read the additional operator diagnostic when the caller requires
equivalence on arbitrary initial states.

### Notebook quickstart and whole-operation checks

Open [the notebook quickstart](examples/quickstart.ipynb) to pass a Qiskit
circuit directly from Python, inspect the first report, and reproduce
the controlled-phase discrepancy in Qiskit #16864. The example uses
Qiskit 2.5.2 in the Breadcrumbs environment and Qiskit 2.6.2 as a worker.

Pass `operator_atol=1e-9` to `investigate()` or `--operator-atol 1e-9`
to the CLI. The check aligns global phase and compares the largest
absolute difference between corresponding matrix entries. The report
records the tolerance and error on each build. In this mode, both
cases are compared as full operations. The replay keeps the captured
circuit and requires only Qiskit and its dependencies.

```sh
qiskit-breadcrumbs investigate --input circuit.qpy --basis rz,sx,x,cx \
  --baseline-python .venv-baseline/bin/python --candidate-python .venv-candidate/bin/python \
  --operator-atol 1e-9 --out operator-report
```

To investigate a specific pass, use `--pipeline examples/phase_16864.py`
in place of `--basis`. The file runs in each selected local Python
environment and must be a trusted recipe. The default factory is
`build_pass_manager`. Its name can be changed with `--factory`. Other
compiler options go in the recipe when using this mode.

The investigation exits 0 when the candidate agrees and the comparison
completes, 1 when the candidate differs, or 2 when either comparison
cannot complete. A saved operator replay exits 1 when its measured
operator error exceeds the recorded threshold.
