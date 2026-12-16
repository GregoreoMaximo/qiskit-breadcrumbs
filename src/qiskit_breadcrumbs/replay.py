"""Recreate or reuse two Qiskit environments and investigate a failed test capture."""

import argparse
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import venv
from zipfile import BadZipFile, ZipFile

from qiskit import qpy
from qiskit.exceptions import QiskitError

from ._guidance import blocked, print_next_step
from .capture import DEPENDENCIES, QISKIT_VERSION, RELEASE, validate_settings, validate_tolerance
from .comparison import _probability, _read_bounded, _validate_witness
from .investigation import CONCLUSIONS, investigate


def _capture_files(path):
    if path.is_dir():
        return _read_bounded(path / "capture.json", 64_000), _read_bounded(path / "input.qpy", 1_000_000)
    with ZipFile(path) as archive:
        manifests = [item for item in archive.infolist()
                     if item.filename in ("capture.json", "ci-capture/capture.json")]
        if len(manifests) != 1:
            raise ValueError("The ZIP must contain one capture.json at its root or inside ci-capture.")
        manifest = manifests[0]
        circuit_name = manifest.filename.removesuffix("capture.json") + "input.qpy"
        circuits = [item for item in archive.infolist() if item.filename == circuit_name]
        if len(circuits) != 1:
            raise ValueError("The ZIP must contain the matching input.qpy.")
        entries = []
        for member, limit in ((manifest, 64_000), (circuits[0], 1_000_000)):
            if member.flag_bits & 1:
                raise ValueError("Use an unencrypted failure capture ZIP.")
            with archive.open(member) as stream:
                data = stream.read(limit + 1)
            if not data or len(data) > limit:
                raise ValueError(f"{member.filename} must be nonempty and at most {limit:,} bytes.")
            entries.append(data)
        return tuple(entries)


def _read_capture(path):
    manifest_bytes, payload = _capture_files(path)
    manifest = json.loads(manifest_bytes)
    if not isinstance(manifest, dict) or type(manifest.get("schema_version")) is not int or manifest["schema_version"] != 1:
        raise ValueError("Expected a Breadcrumbs failure capture with schema version 1.")
    if (not isinstance(manifest.get("capture_python"), str) or not RELEASE.fullmatch(manifest["capture_python"])
            or any(not isinstance(manifest.get(field), str) or not QISKIT_VERSION.fullmatch(manifest[field])
                   for field in ("baseline_qiskit", "candidate_qiskit"))):
        raise ValueError("The capture contains an invalid Python or Qiskit version.")
    pins = manifest.get("candidate_dependencies")
    if (not isinstance(pins, dict) or any(name not in DEPENDENCIES or not isinstance(value, str)
            or not re.fullmatch(r"[0-9][a-zA-Z0-9.]{0,63}", value) for name, value in pins.items())):
        raise ValueError("The capture contains unsupported dependency pins.")
    validate_settings(manifest.get("compile_settings"))
    validate_tolerance(manifest.get("operator_atol"))
    if sha256(payload).hexdigest() != manifest.get("input_sha256"):
        raise ValueError("The input circuit differs from its recorded SHA-256.")
    circuits = qpy.load(BytesIO(payload))
    if len(circuits) != 1:
        raise ValueError("Expected one circuit in the captured input.")
    _validate_verification(manifest, circuits[0].num_qubits)
    return manifest, circuits[0]


def _validate_verification(manifest, width):
    evidence = manifest.get("verification")
    if evidence is None:
        return
    if not isinstance(evidence, dict) or evidence.get("status") not in ("not_checked", "mismatch"):
        raise ValueError("Invalid verification evidence.")
    if evidence["status"] == "not_checked":
        return
    tolerance = evidence.get("absolute_tolerance")
    validate_tolerance(tolerance)
    if tolerance is None:
        raise ValueError("The captured verification is missing its tolerance.")
    if evidence.get("check") == "whole_operation":
        error = evidence.get("operator_error")
        if (manifest.get("operator_atol") != tolerance or type(error) not in (int, float)
                or not isfinite(error) or error <= tolerance):
            raise ValueError("Invalid whole-operation mismatch evidence.")
    elif evidence.get("check") == "observable":
        witness = evidence.get("witness")
        _validate_witness(witness)
        observed = witness.get("candidate_probability")
        if (manifest.get("operator_atol") is not None or len(witness["input_by_qubit"]) != width
                or not _probability(observed) or abs(observed - witness["reference_probability"]) <= tolerance):
            raise ValueError("Invalid observable mismatch evidence.")
    else:
        raise ValueError("Unknown captured verification check.")


def _prepare(folder, qiskit_version, pins):
    venv.EnvBuilder(with_pip=False).create(folder)
    python = folder / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    requirements = [f"qiskit=={qiskit_version}"] + [f"{name}=={value}" for name, value in sorted(pins.items())]
    print(f"Preparing Qiskit {qiskit_version} in a temporary environment.", flush=True)
    subprocess.run([sys.executable, "-m", "pip", "--python", str(python), "install",
                    "--only-binary=:all:", "--ignore-installed", "--disable-pip-version-check",
                    "--quiet", *requirements], check=True, timeout=180)
    return python


def _describe(python, expected):
    snippet = '''
import importlib.metadata as metadata
import json
import platform

packages = {metadata.distribution("qiskit").metadata["Name"]: metadata.version("qiskit")}
for name in %r:
    try:
        packages[name] = metadata.version(name)
    except metadata.PackageNotFoundError:
        pass
print(json.dumps({"python": platform.python_version(), "packages": packages}))
''' % (DEPENDENCIES,)
    run = subprocess.run([str(python.absolute()), "-I", "-c", snippet],
                         capture_output=True, text=True, timeout=15)
    if run.returncode:
        detail = run.stderr.strip().splitlines()
        raise ValueError(f"Could not inspect the Qiskit environment at {python}. " +
                         (detail[-1][:300] if detail else f"Exit status {run.returncode}."))
    result = json.loads(run.stdout)
    if result["packages"].get("qiskit") != expected:
        raise ValueError(f"The selected Python must have Qiskit {expected}.")
    return result


def _run_replay(manifest, circuit, baseline, candidate, out):
    environments = {"baseline": _describe(baseline, manifest["baseline_qiskit"]),
                    "candidate": _describe(candidate, manifest["candidate_qiskit"])}
    settings = manifest["compile_settings"]
    verification = manifest.get("verification") or {}
    mismatch = verification if verification.get("status") == "mismatch" else None
    if verification.get("reason_code") == "compile_error":
        print("The original capture recorded a compiler execution error. This replay performs a behavioral check.")
    result = investigate(circuit, baseline_python=baseline, candidate_python=candidate,
                         basis_gates=settings["basis_gates"], optimization_level=settings["optimization_level"],
                         seed_transpiler=settings["seed_transpiler"], operator_atol=manifest.get("operator_atol"),
                         out=out, verification=mismatch)
    evidence = {"capture": manifest, "replay_environments": environments}
    (out / "replay-environments.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(prog="qiskit-breadcrumbs replay", description=__doc__)
    parser.add_argument("capture", type=Path, help="trusted capture directory or downloaded CI artifact ZIP")
    parser.add_argument("--out", type=Path, default=Path("breadcrumbs-replay-report"), help="new report directory")
    parser.add_argument("--baseline-python", type=Path)
    parser.add_argument("--candidate-python", type=Path)
    args = parser.parse_args(argv)
    if (args.baseline_python is None) != (args.candidate_python is None):
        parser.error("Provide both Python paths or let replay prepare both environments.")
    try:
        if args.out.exists() or args.out.is_symlink():
            raise FileExistsError(f"Report directory already exists: {args.out}")
        manifest, circuit = _read_capture(args.capture)
        if args.baseline_python:
            result = _run_replay(manifest, circuit, args.baseline_python, args.candidate_python, args.out)
        else:
            if not all(RELEASE.fullmatch(manifest[field]) for field in ("baseline_qiskit", "candidate_qiskit")):
                raise ValueError("For a development build, supply the two original Python environments with "
                                 "--baseline-python and --candidate-python.")
            with TemporaryDirectory(prefix="breadcrumbs-envs-") as temp:
                baseline = _prepare(Path(temp) / "baseline", manifest["baseline_qiskit"], {})
                candidate = _prepare(Path(temp) / "candidate", manifest["candidate_qiskit"],
                                     manifest["candidate_dependencies"])
                result = _run_replay(manifest, circuit, baseline, candidate, args.out)
    except (OSError, ValueError, QiskitError, BadZipFile, subprocess.SubprocessError) as error:
        print(f"Inconclusive. {error}", file=sys.stderr)
        code = "environment" if isinstance(error, subprocess.SubprocessError) else None
        guidance = blocked(error, code)
        print_next_step(guidance, file=sys.stderr)
        if code == "environment":
            print("For an offline replay, provide both prepared Qiskit Python paths.", file=sys.stderr)
        return 2
    print(CONCLUSIONS[result["outcome"]])
    print_next_step(result["guidance"])
    print(f"Open {args.out / 'report.html'}")
    return 0 if result["outcome"] in ("equivalent", "restored") else 2 if result["outcome"] in ("unavailable", "unreproduced") else 1
