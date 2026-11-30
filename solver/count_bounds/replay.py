"""Replay of a materialised kernel: simulator on both header layouts and two seeds, then the
symbolic dataflow proof against the kernel's scheduler (SSA) JSON.

``replay(kernel_json, scheduler_json)`` raises ``ReplayFailure`` on any mismatch and returns the
simulator cycle count and the dataflow verdict. The simulator check is the same one the research
scripts use (``scripts/study_bank_pointer.simulator_check``): local 8-word and frozen 7-word
layouts, seeds 123 and 9241, final memory outside the index array compared with
``reference_kernel2``.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent


class ReplayFailure(AssertionError):
    pass


def replay(kernel_path, scheduler_path, dataflow=True) -> dict:
    sys.path.insert(0, str(ROOT))
    from scripts.study_bank_pointer import simulator_check
    k = json.loads(Path(kernel_path).read_text())
    instrs = [{e: [tuple(o) for o in ops] for e, ops in b.items()} for b in k["instrs"]]
    try:
        cycles = simulator_check(instrs)
    except ValueError as exc:
        raise ReplayFailure(f"simulator: {exc}") from exc
    out = dict(cycles=cycles)
    if dataflow:
        p = subprocess.run([sys.executable, "-m", "verification.kernel_dataflow", "--kernel", str(kernel_path),
                            "--scheduler", str(scheduler_path)], cwd=ROOT, capture_output=True, text=True)
        out["dataflow"] = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else p.stderr.strip()[-200:]
        if p.returncode != 0 or "PROVED" not in p.stdout:
            raise ReplayFailure(f"kernel_dataflow: {p.stdout[-300:]}{p.stderr[-300:]}")
    return out
