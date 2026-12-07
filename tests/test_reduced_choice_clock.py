"""The source identity guard must survive Python's optimized mode."""

from pathlib import Path
import subprocess
import sys


def test_reduced_choice_clock_rejects_mutated_source_under_python_optimized():
    driver = Path(__file__).resolve().parents[1] / "docs/research/reduced-choice-clock/compare.py"
    program = """
import gzip, importlib.util, pathlib, sys
path = pathlib.Path(sys.argv[1])
spec = importlib.util.spec_from_file_location('reduced_choice_clock', path)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
raw = gzip.decompress((path.parent / 'source.pb.gz').read_bytes())
try:
    module.prepare(raw + b'changed')
except ValueError as exc:
    if 'digest mismatch' not in str(exc):
        raise
else:
    raise RuntimeError('mutated source accepted')
"""
    subprocess.run([sys.executable, "-O", "-c", program, str(driver)], check=True)
