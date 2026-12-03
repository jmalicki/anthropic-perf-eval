"""Run the packet-bias solver with its own native runtime."""

from pathlib import Path
import subprocess
import sys


def test_joint_packet_bias_in_child():
    cases = Path(__file__).with_name("joint_packet_bias_cases.py")
    subprocess.run([sys.executable, "-m", "pytest", "-q", str(cases)], check=True)
