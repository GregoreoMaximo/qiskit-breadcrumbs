# Breadcrumbs project guide and path to 1.0

Breadcrumbs is an Apache-2.0-licensed, open-source tool for investigating changes in **Qiskit compiler behavior**. It runs locally from a terminal, notebook, or CI job. Its main deliverable is a reproducible case another engineer can run, with the original circuit, compiler settings, evidence, and the first compiler pass where the difference appeared.

**v0.9.5** adds opt-in compiler verification to the v0.9.4 stabilization build. The project is heading into an independent user trial before 1.0. [GitHub source at v0.9.5](https://github.com/GregoreoMaximo/qiskit-breadcrumbs/tree/v0.9.5) · [v0.9.4 stabilization commit](https://github.com/GregoreoMaximo/qiskit-breadcrumbs/commit/68669765502eb2fed10664458596cc28e53dfde4)

## The problem it solves

Qiskit rewrites circuits into a form a target can run. Each rewrite happens in a compiler pass. Most rewrites preserve the behavior the engineer cares about. When one changes that behavior, the final output alone gives the engineer little to work with. They still need to recover the circuit and settings, run the relevant builds, isolate the pass or gate sequence, and help someone else see the same result.

Breadcrumbs records those details as part of the investigation. An engineer can begin with an existing `QuantumCircuit`, a saved QPY circuit, or a failed CI test. A maintainer can open the same report, run the supplied replay, and use it as the basis for a regression test.

## How an investigation works

1. **Capture the case.** Save the original circuit and the compiler settings used by the test. In CI, `capture_on_failure` writes a QPY circuit and manifest when the wrapped test fails, then preserves the original test exception.
2. **Compare the builds.** Run the saved input under the selected baseline and candidate Qiskit versions. A measurement check records its input, measurement basis, and outcome. The opt-in whole-operation check compares the phase-aligned matrices at the recorded absolute tolerance. This can expose a phase change that a single starting state misses.
3. **Trace the first difference.** Follow the compiler’s pass callbacks and record where the tested behavior first changes. That pass is where the investigator can start looking for the cause.
4. **Try a smaller example.** In the measurement workflow, Breadcrumbs can try deleting operations when one build agrees and the other differs. It keeps a deletion only when it preserves the measured evidence and the first diverging pass where available. Whole-operation mode keeps the original circuit for replay.
5. **Hand off the result.** Open the HTML report for the verdict and next step. Keep the JSON for automation and the generated replay with its inputs. A verified mismatch, agreement within the stated check, and an inconclusive run each have a different meaning.

## What has been demonstrated

| Case | What Breadcrumbs showed |
|---|---|
| Qiskit #16594 | `CommutativeCancellation` caused a recorded measurement probability to change from 0% to 50% in the historical demo. The upstream correction was released in Qiskit 2.5.1. [Issue #16594](https://github.com/Qiskit/qiskit/issues/16594) · [Upstream patch](https://github.com/Qiskit/qiskit/pull/16599) |
| Qiskit #17057 | The affected 2.5.2 build produced a probability of approximately **31.88%** for `11`, against the original circuit and fixed 2.6.2 build at **8.73%**. The first observed divergence was at `UnitarySynthesis`. The hosted test captured the failed test, created clean Qiskit environments, reproduced the difference, and uploaded its evidence. [Issue #17057](https://github.com/Qiskit/qiskit/issues/17057) · [Upstream patch](https://github.com/Qiskit/qiskit/pull/17163) · [Hosted replay and artifact](https://github.com/GregoreoMaximo/qiskit-breadcrumbs/actions/runs/49706399442) |
| Qiskit #16864 | The all-zero input hid a controlled-phase discrepancy. The whole-operation check traced it to `TwoQubitPeepholeOptimization` and measured an operator error of approximately **2.5 × 10⁻⁶** on 2.5.2 and 2.6.2 at a **10⁻⁹** tolerance. [Issue #16864](https://github.com/Qiskit/qiskit/issues/16864) · [Notebook quickstart](https://github.com/GregoreoMaximo/qiskit-breadcrumbs/blob/v0.9.4/examples/quickstart.ipynb) |

Earlier work also tested isolated passes against public Qiskit reports. Seven distinct issues reproduced across the two tested Qiskit releases, with eight saved mismatch cases in total. The eight cases reproduced in all 80 repeat runs on the tested host. That experiment measured repeatability of the saved cases. Some additional cases exposed limits in the default comparison or required circuit capabilities outside the tool’s scope.

v0.9.4 passed **22 local tests**, its hosted regression workflow, and the hosted #17057 capture-and-replay run. Fresh-user usability and active investigation time remain to be measured. [Release test notes](https://github.com/GregoreoMaximo/qiskit-breadcrumbs/blob/v0.9.4/TEST-RESULTS.txt) · [Hosted regression workflow](https://github.com/GregoreoMaximo/qiskit-breadcrumbs/actions/runs/49706364757)

## Try the published build

Install from the v0.9.5 checkout. These commands use a Unix-style shell.

```sh
git clone --branch v0.9.5 https://github.com/GregoreoMaximo/qiskit-breadcrumbs.git
cd qiskit-breadcrumbs
python3 -m venv .venv
. .venv/bin/activate
python -m pip install . "qiskit==2.5.2"
```

Download the `breadcrumbs-qiskit-17057` ZIP from the [hosted replay run](https://github.com/GregoreoMaximo/qiskit-breadcrumbs/actions/runs/49706399442). Replay can read the ZIP directly. If the example artifact is unavailable, generate the capture with `python examples/ci_failure.py --out ci-capture` and pass `ci-capture` instead. The example test deliberately fails on Qiskit 2.5.2.

```sh
qiskit-breadcrumbs replay breadcrumbs-qiskit-17057.zip --out ci-report
```

Open `ci-report/report.html`. The example uses Qiskit 2.6.2 as the known-good baseline and Qiskit 2.5.2 as the affected candidate, so the command should return **exit 1**. The report should identify `UnitarySynthesis`.

For a standalone replay generated by v0.9.4, exit **0** means agreement within the saved check, **1** means a difference was observed, and **2** means the replay could not complete. The report or error output explains what the result covers. For a new case in Python, start with the [notebook quickstart](https://github.com/GregoreoMaximo/qiskit-breadcrumbs/blob/v0.9.4/examples/quickstart.ipynb).

## Current support boundaries

- The main workflow accepts bound, layout-free unitary circuits with **one to three qubits**, up to **1,000 top-level input instructions** and **1 MB of QPY**. Device-specific remapping, larger circuits, and dynamic classical control are outside the verified workflow.
- A measurement agreement applies to the recorded preparation, basis, outcome, and settings. A whole-operation agreement applies to the supported circuit and recorded tolerance, with global phase factored out. A pass trace identifies the first observed divergence.
- A discovered measurement witness compares the compiled and input circuits for one preparation. The report can show that ordinary Z-basis probabilities or the probabilities for smaller subsets of the measured bits agreed, even when the full joint outcome changed. Whole-operation replay prints a witness when it finds one above the separate probability tolerance of 1e-6. When replay records a diverging checkpoint, it measures that same outcome before the pass, after the pass, and on the final output. The operator error determines the verdict.
- The host package requires **Python 3.10 or later** and **Qiskit 2.5.x**. Qiskit 2.6.2 was exercised as a separate worker. Automatic replay setup resolves wheels through a package index and records the environments it actually used. Supply both prepared Python interpreters for offline replay or when the baseline’s full dependency set must be pinned.
- Review a saved pass recipe before running it. Compiler settings, circuit files, reports, and issue drafts stay local unless the engineer chooses to share them.

[Repository README and command reference](https://github.com/GregoreoMaximo/qiskit-breadcrumbs/blob/v0.9.4/README.md)

## What changes for 1.0

Keep v0.9.5 as the trial build and pause feature development while someone outside the project tries it without a walkthrough. Ask them to install it on their own machine, replay the hosted example, and explain the verdict in their own words. If they have a suitable circuit, give them the notebook or CLI instructions and see whether they can produce a handoff on their own.

Useful feedback includes their OS, Python and Qiskit versions, the command they ran, where they paused or needed help, and whether a second person could run the replay. Record active investigation time and manual steps if they want to compare it with their usual workflow. The benchmark’s machine runtime is a separate measurement.

A 1.0 release should meet this bar:

- A new user can install from the published instructions and reach the expected result without help.
- A second engineer can reproduce the result from the saved bundle and understand the scope, verdict, and next step.
- Unsupported cases return an actionable reason. A replay that aborts can be distinguished from a reproduced discrepancy by its exit status.
- Local and hosted regression tests pass for the release tag, and the documented support claims match the environments exercised.

Use tester feedback to prioritize blockers in installation, capture, reporting, and replay. Layout-aware comparisons, dynamic circuits, wider circuits, and whole-operation reduction remain possible additions once independent use shows which gap costs engineers the most work.

## Opt-in compiler verification

The v0.9.5 patch adds a CI guard to the v0.9.4
workflow. It compiles once through Qiskit and checks the circuit that
call returned. Passing checks record their scope and tolerance in the
Python result. They leave the filesystem untouched and do no pass
tracing or report generation.

Use the [copyable CI example in the README](../README.md#opt-in-to-compiler-verification-in-ci).
A passing whole-operation check covers the recorded circuit up to
global phase at the selected tolerance. A passing observable check
covers only its stated preparation, basis, and outcome. An unsupported
check fails the verification-enabled test with a reason. Compiler
execution exceptions propagate separately from verification mismatches.

On a mismatch, the existing capture format stores the circuit, exact
compiler settings, environment versions, tolerance, and check evidence.
Run `qiskit-breadcrumbs replay ci-capture --out ci-report` to investigate.
The report says whether the candidate confirmed the captured mismatch.
A completed replay that fails to confirm it is labeled unreproduced.
The first observed pass is a starting point for investigation.

### Measured passing-run cost

The local benchmark used Python 3.12.3 and Qiskit 2.6.2 on a Ryzen 7
5800X Linux host. Plain transpile and opt-in whole-operation verification
used the same fixture and compiler settings. Each value is the median
per-call time from nine alternating batches of 30 compiles per mode.

| Passing fixture | Plain transpile | Verified transpile | Added time |
|---|---:|---:|---:|
| #17057 two-qubit unitary | 1.04 ms | 2.70 ms | 1.66 ms |
| One qubit, 12 rotations | 1.15 ms | 4.35 ms | 3.20 ms |
| Three qubits, 24 gates | 0.95 ms | 3.52 ms | 2.57 ms |

Separately, replay of the affected #17057 capture took a median of
**1.02 seconds** over five runs with the two Qiskit environments
already prepared. That timing includes compiler processes, tracing,
and report generation. The passing measurements exclude those steps.
Run [the benchmark](../examples/benchmark_verification.py) with the
fixed interpreter and `--affected-python` pointing to a Qiskit 2.5.2
interpreter to repeat it.
