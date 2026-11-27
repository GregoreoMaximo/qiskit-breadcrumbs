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
- `repro.py` when the search finds a measurement probability difference greater than `1e-6` for the final mismatch. Keep this file next to `input.qpy` to run it.

Exit status `0` means the final circuits compare as equivalent up to global phase under Qiskit's numerical tolerances. Status `1` means a mismatch report was written. Status `2` means unsupported input or an execution error. The trace reports the first observed divergence. A clean result applies to the stated compiler settings and comparison, which excludes phase differences that only affect controlled use.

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
