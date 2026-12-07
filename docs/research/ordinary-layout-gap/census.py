"""Count actual emitted slots by their checked native SSA owner and replay each tape."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re

from problem import SLOT_LIMITS, VLEN
from scripts.research.ssa_slot_cut import IssuedGraph
from solver.count_bounds.replay import replay


def digest(value):
    return sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def summarize(count):
    fixed_issue_floor = max((n + SLOT_LIMITS[e] - 1) // SLOT_LIMITS[e] for e, n in count.items())
    arithmetic = count["alu"] + VLEN * count["valu"]
    return dict(count, arithmetic=arithmetic, fixed_issue_floor=fixed_issue_floor)


def measure(directory):
    kernel_path = directory / "kernel.json"
    ssa_path = directory / "ssa.json"
    kernel = json.loads(kernel_path.read_text())
    source = json.loads(ssa_path.read_text())
    graph = IssuedGraph(kernel, source)
    phases, rounds, roles = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    issues = Counter()
    branch_fmas = Counter()
    for key, slot in graph.slots.items():
        engine = key[1]
        owner = graph.model.ssa.get(graph.owner[key], {})
        info = owner.get("source_info") or {}
        phase = info.get("phase") or "unattributed"
        stage = str(info.get("round")) if info.get("round") is not None else "setup-or-final"
        phases[phase][engine] += 1
        rounds[stage][engine] += 1
        roles[phase][f"{engine}/{slot[0]}"] += 1
        if phase == "branch" and slot[0] == "multiply_add":
            branch_fmas[stage] += 1
        issues[engine] += 1
    witness = replay(kernel_path, ssa_path)
    assert len(witness["samples"]) == 4
    assert witness["dataflow"].strip().startswith("PROVED")
    log_path = directory / "build.log"
    times = re.findall(r"^deterministic_time:\s+([0-9.e+-]+)", log_path.read_text(), re.M) if log_path.exists() else []
    return {
        "shape": {name: kernel[name] for name in ("forest_height", "batch_size", "rounds", "values_only")},
        "cycles": source["total_cycles"],
        "native_bound": source.get("lb_cycles"),
        "native_bound_scope": source.get("lb_scope"),
        "native_deterministic_work": float(times[-1]) if times else None,
        "instruction_digest": digest(kernel["instrs"]),
        "ordered_ssa_digest": digest(source["ssa_ops"]),
        "issued": summarize(issues),
        "by_phase": {name: summarize(count) for name, count in phases.items()},
        "by_round": {name: summarize(count) for name, count in rounds.items()},
        "branch_roles": roles["branch"],
        "branch_fmas_by_round": dict(branch_fmas),
        "replay": witness,
        "portfolio": source["run_options"].get("auto_packet_band"),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directories", type=Path, nargs="+")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    receipt = {directory.name: measure(directory) for directory in args.directories}
    args.output.write_text(json.dumps(receipt, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
