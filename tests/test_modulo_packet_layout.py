"""Exercise the packet geometry and actual operand reads in a child process."""

from pathlib import Path
import subprocess
import sys


def test_modulo_packet_layout_cases():
    cases = Path(__file__).with_name("modulo_packet_layout_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
