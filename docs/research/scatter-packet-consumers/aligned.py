"""Reconstruct and compare two physical scatter-bank layouts on the aligned producer."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
from compact import schedule
from frame import prove
from full import build
from replay import frozen_problem, problem, run, wire


def summarize(name, stage, tape, cert):
    return {
        "arm": name,
        "stage": stage,
        "cycles": len(tape),
        "sha": sha256(wire(tape)).hexdigest(),
        "issues": {e: sum(len(b.get(e, ())) for b in tape) for e in problem.SLOT_LIMITS},
        "frames": [prove(tape, n) for n in (7, 8)],
        "machines": [run(m, tape, s) for m in (problem, frozen_problem) for s in (1, 67, 123, 9241)],
        "cert": cert,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    for name, uniform in [("aligned-private", False), ("aligned-uniform", True)]:
        raw, cert = build(args.archive, aligned=True, uniform_sink=uniform)
        arms = [("raw", raw), ("compacted", schedule(raw))]
        if uniform:
            arms.append(("sink-projected", schedule(raw, dead_sink_offset=167)))
        for stage, tape in arms:
            print(json.dumps(summarize(name, stage, tape, cert)), flush=True)


if __name__ == "__main__":
    main()
