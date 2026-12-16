"""Save a portable compiler case when an existing test raises an exception."""

from contextlib import contextmanager
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
import platform
import re
import sys
from tempfile import TemporaryDirectory

from qiskit import qpy
from qiskit.exceptions import QiskitError


DEPENDENCIES = ("dill", "numpy", "rustworkx", "scipy", "stevedore", "symengine", "typing-extensions")
RELEASE = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+")
QISKIT_VERSION = re.compile(
    r"[0-9]+\.[0-9]+\.[0-9]+(?:(?:a|b|rc)[0-9]+)?(?:\.post[0-9]+)?"
    r"(?:\.dev[0-9]+)?(?:\+[a-zA-Z0-9]+(?:[._-][a-zA-Z0-9]+)*)?"
)


def validate_settings(settings):
    if not isinstance(settings, dict) or set(settings) != {"basis_gates", "optimization_level", "seed_transpiler"}:
        raise ValueError("The capture has invalid compiler settings.")
    basis, level, seed = (settings[key] for key in ("basis_gates", "optimization_level", "seed_transpiler"))
    if (not isinstance(basis, list) or not 1 <= len(basis) <= 128
            or any(not isinstance(gate, str) or not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", gate) for gate in basis)
            or type(level) is not int or level not in range(4)
            or type(seed) is not int or seed < 0):
        raise ValueError("Specify basis gates, optimization level 0–3, and a nonnegative integer seed.")


def validate_tolerance(tolerance):
    if tolerance is not None and (
        type(tolerance) not in (float, int) or not isfinite(tolerance) or not 0 < tolerance <= 1
    ):
        raise ValueError("Set the whole-operation tolerance above zero and at most one.")


def _candidate_dependencies():
    pins = {}
    for name in DEPENDENCIES:
        try:
            pins[name] = version(name)
        except PackageNotFoundError:
            continue
    return pins


def _save_capture(out, manifest, payload):
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() or out.is_symlink():
        raise FileExistsError(f"Capture directory already exists: {out}")
    with TemporaryDirectory(prefix=".breadcrumbs-", dir=out.parent) as staging:
        bundle = Path(staging) / "capture"
        bundle.mkdir()
        (bundle / "input.qpy").write_bytes(payload)
        (bundle / "capture.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        bundle.rename(out)


def _capture_settings(baseline_version, settings, operator_atol, *, allow_development=False):
    candidate_version = version("qiskit")
    pattern = QISKIT_VERSION if allow_development else RELEASE
    if any(not isinstance(value, str) or not pattern.fullmatch(value)
           for value in (baseline_version, candidate_version)):
        raise ValueError("Specify a valid Qiskit version for each build.")
    validate_settings(settings)
    validate_tolerance(operator_atol)


def _payload(circuit, *, compatible=False):
    buffer = BytesIO()
    options = {"version": qpy.QPY_COMPATIBILITY_VERSION} if compatible else {}
    qpy.dump(circuit, buffer, **options)
    payload = buffer.getvalue()
    if len(payload) > 1_000_000:
        raise ValueError("Replay input must be at most 1 MB as QPY.")
    return payload


def _record_failure(out, payload, baseline_version, settings, operator_atol, failure, *, verification=None):
    """Write the same capture format for failed tests and compiler verification."""
    candidate_version = version("qiskit")
    manifest = {"schema_version": 1,
                "baseline_qiskit": baseline_version, "candidate_qiskit": candidate_version,
                "capture_python": platform.python_version(), "candidate_dependencies": _candidate_dependencies(),
                "compile_settings": {**settings, "basis_gates": list(settings["basis_gates"])},
                "operator_atol": operator_atol}
    manifest.update(failure_type=type(failure).__name__, input_sha256=sha256(payload).hexdigest())
    if verification is not None:
        manifest["verification"] = verification
    _save_capture(Path(out), manifest, payload)


@contextmanager
def capture_on_failure(circuit, *, out, baseline_version, basis_gates, optimization_level=3,
                       seed_transpiler=17, operator_atol=None):
    """Capture the pre-test circuit and compiler settings if the test fails.

    Pass the settings yielded by the context manager to Qiskit's transpile.
    The original test exception is raised again after capture.
    """
    if not isinstance(basis_gates, (list, tuple)):
        raise ValueError("Pass basis gates as a list or tuple of gate names.")
    settings = {"basis_gates": list(basis_gates), "optimization_level": optimization_level,
                "seed_transpiler": seed_transpiler}
    _capture_settings(baseline_version, settings, operator_atol)
    capture_error = None
    try:
        payload = _payload(circuit)
    except (QiskitError, ValueError, TypeError) as error:
        capture_error = error

    captured_settings = {**settings, "basis_gates": list(settings["basis_gates"])}
    try:
        yield settings
    except Exception as failure:
        if capture_error is not None:
            print(f"Breadcrumbs could not capture the test input. {capture_error}", file=sys.stderr)
            raise
        try:
            _record_failure(out, payload, baseline_version, captured_settings, operator_atol, failure)
        except OSError as error:
            print(f"Breadcrumbs could not save the capture. {error}", file=sys.stderr)
        else:
            print(f"Breadcrumbs saved the failed test input to {out}", file=sys.stderr)
        raise
