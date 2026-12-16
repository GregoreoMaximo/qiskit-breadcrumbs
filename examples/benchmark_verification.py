"""Time passing compiler verification separately from a prepared-environment replay."""

import argparse
import json
from pathlib import Path
import platform
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

from qiskit import QuantumCircuit, __version__, transpile

from qiskit_breadcrumbs.verification import verified_transpile
from issue_17057 import build_circuit


SETTINGS = {"basis_gates": ["cx", "rz", "sx", "x"], "optimization_level": 0, "seed_transpiler": 17}
CAPTURE = """
import sys
from issue_17057 import build_circuit
from qiskit_breadcrumbs.verification import verified_transpile

verified_transpile(build_circuit(), verify=True, baseline_version="2.6.2", out=sys.argv[1],
                   basis_gates=["cx", "rz", "sx", "x"], optimization_level=0, seed_transpiler=17)
"""


def fixtures():
    yield "17057 two-qubit unitary", build_circuit()
    rotating = QuantumCircuit(1)
    for _ in range(12):
        rotating.rx(0.1, 0)
    yield "one-qubit, 12 rotations", rotating
    entangling = QuantumCircuit(3)
    for _ in range(6):
        entangling.h(0)
        entangling.cx(0, 1)
        entangling.rz(0.2, 1)
        entangling.cx(1, 2)
    yield "three-qubit, 24 gates", entangling


def time_batch(function, count):
    start = perf_counter()
    for _ in range(count):
        function()
    return (perf_counter() - start) / count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--affected-python", required=True)
    args = parser.parse_args()
    if __version__ != "2.6.2":
        parser.error("Run this benchmark with the fixed Qiskit 2.6.2 interpreter.")
    results = []
    with TemporaryDirectory(prefix="breadcrumbs-benchmark-") as temp:
        root = Path(temp)
        for label, circuit in fixtures():
            def plain():
                return transpile(circuit, **SETTINGS)

            def guarded():
                return verified_transpile(circuit, verify=True, out=root / "unexpected",
                                          baseline_version="2.6.2", **SETTINGS)

            plain()
            guarded()
            samples = {"plain": [], "guarded": []}
            for round_index in range(9):
                order = (plain, guarded) if round_index % 2 == 0 else (guarded, plain)
                for task in order:
                    samples[task.__name__].append(time_batch(task, 30))
            if (root / "unexpected").exists():
                raise RuntimeError("A passing check created a bundle.")
            plain_ms = median(samples["plain"]) * 1000
            guarded_ms = median(samples["guarded"]) * 1000
            results.append({"fixture": label, "plain_ms": plain_ms, "verified_ms": guarded_ms,
                            "added_ms": guarded_ms - plain_ms})

        capture = root / "capture"
        source = "import sys\nsys.path.insert(0, " + repr(str(Path(__file__).resolve().parent)) + ")\n" + CAPTURE
        failed = subprocess.run([args.affected_python, "-c", source, str(capture)],
                                capture_output=True, text=True, timeout=30)
        if failed.returncode != 1 or not (capture / "capture.json").is_file():
            raise RuntimeError(failed.stderr or "The affected build did not produce a mismatch capture.")
        replay_seconds = []
        for run in range(5):
            out = root / f"replay-{run}"
            start = perf_counter()
            replay = subprocess.run([sys.executable, "-m", "qiskit_breadcrumbs.cli", "replay", str(capture),
                                     "--baseline-python", sys.executable, "--candidate-python",
                                     args.affected_python, "--out", str(out)],
                                    capture_output=True, text=True, timeout=30)
            replay_seconds.append(perf_counter() - start)
            report = json.loads((out / "investigation.json").read_text())
            if replay.returncode != 1 or report["verification_replay"] != "confirmed":
                raise RuntimeError(replay.stderr or replay.stdout)
    print(json.dumps({"platform": platform.platform(), "python": platform.python_version(),
                      "qiskit_passing": __version__, "passing_batches": [9, 30],
                      "passing": results, "failed_replay_seconds": replay_seconds,
                      "failed_replay_median_seconds": median(replay_seconds)}, indent=2))


if __name__ == "__main__":
    main()
