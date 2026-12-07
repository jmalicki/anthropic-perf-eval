"""Rebuild each fixed retiming certificate and collect matched compiler receipts."""

import argparse
import json
from pathlib import Path

from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.research.retiming_windows import verify_mandatory_window_proof
from verification.memory_alias import load_kernel
from scripts.memory_contract_report import report


def check(directory, keep):
    case = directory / str(keep)
    compiler = json.loads((case / "receipt.json").read_bytes())
    code, layout = load_kernel(str(case / "kernel.json"))
    frame = report(case / "kernel.json", layouts="all")
    if not frame["ok"]:
        raise ValueError(frame["violations"])
    if keep == 32:
        prior = json.loads(Path("docs/research/parallel-mux-service/physical.json").read_bytes())["fixed"]
        if compiler["instruction_sha256"] != prior["instruction_sha256"] or compiler["cycles"] != prior["cycles"]:
            raise ValueError("ordinary control changed")
        proof = prior["window"]
        fixed = {k: prior[k] for k in ("branches", "deterministic_time", "deterministic_budget")}
        bound = json.loads(Path("docs/research/parallel-mux-service/pointer-inputs.json").read_bytes())
    else:
        solve = json.loads((case / "fixed.json").read_bytes())["cpsat"]
        graph = lift_tape(code, [layout, ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)])
        verified = verify_mandatory_window_proof(graph, solve["mandatory_window_floor"])
        retimed, _ = load_kernel(str(case / "retimed.json"))
        if (
            retimed != code
            or solve["status"] != "OPTIMAL"
            or not verified == solve["objective"] == solve["bound"] == len(code)
        ):
            raise ValueError("fixed proof or physical replay differs")
        proof = {k: v for k, v in solve["mandatory_window_floor"].items() if k != "operations"}
        fixed = {k: solve[k] for k in ("branches", "deterministic_time", "deterministic_time_budget")}
        bound = json.loads((case / "bound.json").read_bytes())
    if bound["kernel_sha256"] != compiler["instruction_sha256"]:
        raise ValueError("frontier bound to another program")
    (joint,) = [row for row in bound["rows"] if row["interface"] == "joint-bits-and-R3-row"]
    return dict(
        compiler=compiler,
        frame=frame["summary"],
        fixed=dict(window=proof, **fixed),
        relaxed={k: joint[k] for k in ("retained_lanes", "connected_window", "interior_frontiers", "store_capacity")},
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("directory", type=Path)
    p.add_argument("output", type=Path)
    args = p.parse_args()
    args.output.write_text(json.dumps([check(args.directory, k) for k in (32, 29, 25, 23, 0)], indent=2) + "\n")
