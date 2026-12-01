"""Superset test for a CP-SAT feature that only adds alternatives (WORKER_RULES, 2026-12-01).

    uv run python -m scripts.research.superset_check --control CONTROL.ssa.json \
        --out DIR -- <generator args of the FEATURE build>

Builds the feature with CP-SAT and runs the window probe's all-fixed check with the CONTROL's
schedule (cycles, shifts, SelectChoice and ConstChoice encodings) as the reference
(`WindowProbeSpec::reference_schedule`). The two builds must have the same op list. If the
control's solution is a solution of the feature's model, the feature model contains it and its
optimum can be no worse; the report says whether the check found it ("base_check_status") and
at which makespan. If not, the feature removed or changed options: the error names the first
mismatch the loader or the model found.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--control", required=True, type=Path, help="scheduler JSON of the control build")
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--deterministic-time", type=float, default=5.0)
    p.add_argument("generator_args", nargs=argparse.REMAINDER)
    a = p.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    spec = {"window_sizes": [1], "sweep": False, "rolling": False, "deterministic_time": a.deterministic_time,
            "output": str(a.out / "probe.json"), "reference_schedule": str(a.control.resolve()),
            "generator_args": a.generator_args}
    (a.out / "spec.json").write_text(json.dumps(spec, indent=1))
    args = [x for x in a.generator_args if x != "--"]
    cmd = [sys.executable, str(ROOT / "generate_ssa_kernel.py"), *args,
           "--output-json", str(a.out / "feature.ssa.json"), "--save-kernel", str(a.out / "feature.kernel.json")]
    env = dict(os.environ, CPSAT_WINDOW_PROBE=str(a.out / "spec.json"))
    log = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    (a.out / "log.txt").write_text(log.stdout + "\n--- stderr ---\n" + log.stderr)
    report = json.loads((a.out / "probe.json").read_text()) if (a.out / "probe.json").exists() else {}
    print(json.dumps({"returncode": log.returncode, "base_check_status": report.get("base_check_status"),
                      "control_makespan": report.get("base_makespan"),
                      "error": next((l for l in (log.stderr + log.stdout).splitlines() if "window probe" in l), None)},
                     indent=1))


if __name__ == "__main__":
    main()
