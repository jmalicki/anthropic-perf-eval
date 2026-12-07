"""Compare fixed and optional arithmetic encodings after moving child routing to STORE."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys

from solver.count_bounds.replay import simulate_samples


def digest(code):
    return sha256(json.dumps(code, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def collect(path, log, physical):
    original = json.loads(path.read_bytes())
    data = json.loads(log.read_bytes())
    solve = data["cpsat"]
    result = {
        k: solve[k]
        for k in (
            "status",
            "bound",
            "objective",
            "branches",
            "deterministic_time",
            "deterministic_time_budget",
            "encoding",
            "critical_path",
            "hit_wall_clock",
        )
    }
    result["source_sha256"] = digest(original["instrs"])
    if solve["objective"] is not None:
        code = json.loads(physical.read_bytes())["instrs"]
        if len(code) != solve["objective"]:
            raise ValueError("retimed program differs from the objective")
        result["retimed_sha256"] = digest(code)
        original["instrs"] = code
        result["replay"] = simulate_samples(original, seeds=(123, 9241))["samples"]
    return result


def compare(source, forced, output, collect_only):
    output.mkdir(exist_ok=True, parents=True)
    rows = []
    cases = [
        ("fixed", ("original", "forced"), []),
        ("arithmetic_choices", ("original", "forced"), ["--valu-shift", "--revectorize-alu"]),
        ("propagated", ("forced",), ["--cpsat-propagate-mandatory-windows", "--cpsat-window-escape"]),
    ]
    for label, arms, options in cases:
        for arm in arms:
            path = source if arm == "original" else forced
            stem = output / f"{arm}-{label}"
            physical = stem.with_suffix(".kernel.json")
            log = stem.with_suffix(".json")
            if not collect_only:
                cmd = [
                    sys.executable,
                    "-m",
                    "scripts.reschedule_kernel",
                    str(path),
                    "--both-headers",
                    "--workers",
                    "1",
                    "--hint",
                    "original",
                    "--cpsat-deterministic-time",
                    "2",
                    "--cpsat-mandatory-window-floor",
                    "--seeds",
                    "0",
                    "--save-kernel",
                    str(physical),
                    "--json",
                    str(log),
                    "-q",
                    *options,
                ]
                process = subprocess.run(cmd, check=False)
                if process.returncode and not (
                    process.returncode == 1
                    and log.exists()
                    and json.loads(log.read_bytes())["cpsat"]["status"] == "UNKNOWN"
                ):
                    process.check_returncode()
            rows.append(dict(arm=arm, mode=label, **collect(path, log, physical)))
    return rows


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ("source", "forced", "scratch", "output"):
        p.add_argument(arg, type=Path)
    p.add_argument(
        "--collect-only", action="store_true", help="Read existing solver outputs and repeat the physical replays"
    )
    args = p.parse_args()
    rows = compare(args.source, args.forced, args.scratch, args.collect_only)
    args.output.write_text(json.dumps(rows, indent=2) + "\n")
