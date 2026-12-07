"""Check fixed-program retimings of both address forms and their two-member portfolio."""

import argparse
from hashlib import sha256
import json
from pathlib import Path

from scripts.kernel_lift import asap, check_schedule, condense, heights
from scripts.research.core_guided_retiming import ExtendedHeader, lift_tape
from scripts.research.retiming_windows import verify_mandatory_window_proof
from solver.count_bounds.replay import simulate_samples
from verification.memory_alias import load_kernel


def reports(directory, witness=None):
    kernel_path = directory / "kernel.json"
    source, layout = load_kernel(kernel_path)
    other = ExtendedHeader(layout.forest_height, layout.batch_size, layout.rounds)
    graph = lift_tape(source, [layout, other])
    if check_schedule(graph, [op.cycle for op in graph.ops]):
        raise ValueError("original calendar violates the lifted graph")

    # Both measured solves return the original assignment. Check every returned
    # instruction and issue tick below, and replay that shared assignment once.
    samples = simulate_samples(json.loads(kernel_path.read_bytes()), seeds=(123, 9241))["samples"]
    if len(samples) != 4 or any(s["cycles"] != len(source) for s in samples):
        raise ValueError("original schedule fails matched physical replay")
    digest = sha256(kernel_path.read_bytes()).hexdigest()
    rows = {}
    for budget in (1, 2):
        solved = json.loads((directory / f"retimed-{budget}.json").read_bytes())["cpsat"]
        result, _ = load_kernel(directory / f"retimed-{budget}.kernel.json")
        window = solved["mandatory_window_floor"]
        bound = verify_mandatory_window_proof(graph, window)
        if (
            solved["deterministic_time_budget"] != budget
            or solved["hit_wall_clock"]
            or solved["bound"] != bound
            or solved["objective"] != len(result)
            or source != result
        ):
            raise ValueError("solver receipt does not match the certified fixed-calendar comparison")
        rows[budget] = {
            "source_sha256": digest,
            "bound": bound,
            "cycles": len(result),
            "unchanged_instructions_and_ticks": True,
            "budget": budget,
            "deterministic_time": solved["deterministic_time"],
            "branches": solved["branches"],
            "status": solved["status"],
            "window": {k: v for k, v in window.items() if k != "operations"},
            "replay": samples,
        }
    strongest = max(r["bound"] for r in rows.values())
    if witness is not None:
        if witness["source_sha256"] != digest:
            raise ValueError("saturation witness belongs to a different compiled program")
        proof = witness["witness"]
        groups = condense(graph)
        heads, tails = asap(graph, groups), heights(graph, groups)
        ((window,),) = proof["propagation"]
        first, last = window["first_tick"], window["last_tick"]
        window["members"] = [
            i
            for i, op in enumerate(graph.ops)
            if op.engine == window["engine"] and first <= heads[i] <= proof["target"] - tails[i] <= last
        ]
        strongest = verify_mandatory_window_proof(graph, proof)
        rows["propagation"] = {
            "bound": strongest,
            "target": proof["target"],
            "engine": proof["engine"],
            "interval": [proof["first_tick"], proof["last_tick"]],
            "required": proof["required_issues"],
            "slots": proof["available_slots"],
            "saturated_issues": len(window["members"]),
            "cutoffs": window["cutoffs"],
        }
    rows["certified_bound"] = strongest
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("signed", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    dirs = {"original": args.original, "signed": args.signed}
    witness = json.loads(Path(__file__).with_name("window.json").read_bytes())
    rows = {arm: reports(directory, witness if arm == "original" else None) for arm, directory in dirs.items()}
    forced = {arm: members[2] for arm, members in rows.items()}
    portfolio = {arm: members[1] for arm, members in rows.items()}
    best = min(portfolio, key=lambda arm: portfolio[arm]["cycles"])
    result = {
        "forced": forced,
        "propagated_windows": {arm: r["propagation"] for arm, r in rows.items() if "propagation" in r},
        "both": {
            "members": portfolio,
            "chosen": best,
            "cycles": portfolio[best]["cycles"],
            "solver_bound": min(row["bound"] for row in portfolio.values()),
            "certified_bound": min(r["certified_bound"] for r in rows.values()),
        },
    }
    args.out.write_text(json.dumps(result, indent=2) + "\n")
