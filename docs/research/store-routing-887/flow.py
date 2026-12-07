"""Join actual early-select compiler replays to their R5/R9 frontier receipts."""

import argparse
from hashlib import sha256
import json
from pathlib import Path


def row(program, frontier):
    proof = json.loads(frontier.read_bytes())
    data = json.loads((program / "receipt.json").read_bytes())
    kernel = (program / "kernel.json").read_bytes()
    code = json.loads(kernel)["instrs"]
    if (
        sha256(kernel).hexdigest() != data["kernel_sha256"]
        or sha256((program / "ssa.json").read_bytes()).hexdigest() != data["ssa_sha256"]
    ):
        raise ValueError("compiler receipt does not identify these artifacts")
    if sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest() != proof["kernel_sha256"]:
        raise ValueError("work frontier is for another program")
    (scope,) = [s for s in proof["rows"] if s["interface"] == "joint-bits-and-R3-row"]
    return dict(
        compiler=data,
        cycles=len(code),
        instruction_sha256=proof["kernel_sha256"],
        retained=scope["retained_engine_issues"],
        retained_lanes=scope["retained_lanes"],
        window=scope["connected_window"],
        minimum_groups={k: v["minimum_groups"] for k, v in scope["interior_frontiers"].items()},
        available_STORE=scope["store_capacity"]["available"],
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--pair", nargs=2, action="append", required=True, metavar=("PROGRAM", "FRONTIER"))
    p.add_argument("output", type=Path)
    args = p.parse_args()
    args.output.write_text(json.dumps([row(Path(d), Path(f)) for d, f in args.pair], indent=2) + "\n")
