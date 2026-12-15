"""Load doctor once and capture CLI output without importing a test module."""

import contextlib
import importlib.util
import io
import sys
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("doctor", Path(__file__).resolve().parents[1] / "scripts/doctor.py")
doctor = importlib.util.module_from_spec(SPEC)
previous = sys.dont_write_bytecode
try:
    sys.dont_write_bytecode = True
    SPEC.loader.exec_module(doctor)
finally:
    sys.dont_write_bytecode = previous


def invoke(*args):
    output = io.StringIO()
    with contextlib.redirect_stdout(output):
        status = doctor.main(list(args))
    return status, output.getvalue()
