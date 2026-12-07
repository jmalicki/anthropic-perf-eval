"""Price the actual row input in the native rank-fed R5 compiler forms."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from scripts.lane_role_attribution import classify, run

from joint import measure
from observers import require


def trace_roles(code, seed):
    machine, layout, values = run(code, seed)
    roles, _ = classify(machine, layout, values)
    slots = defaultdict(Counter)
    for node, (role, *_) in roles.items():
        pc, engine, slot, lane, op, _ = machine.g.info[node]
        require(code[pc][engine][slot][0] == op, "trace disagrees with the physical source")
        slots[pc, engine, slot][role] += 1
    for ref, counts in slots.items():
        require(sum(counts.values()) == (8 if ref[1] == "valu" else 1), "incomplete traced issue")
    return slots


def evaluate(directory, native):
    ssa = (directory / "ssa.json").read_bytes()
    code = json.loads((directory / "kernel.json").read_bytes())["instrs"]
    ssa_digest = sha256(ssa).hexdigest()
    tape_digest = sha256(json.dumps(code, separators=(",", ":"), sort_keys=True).encode()).hexdigest()
    require(
        (ssa_digest, tape_digest, len(code)) == (native["ssa_sha256"], native["tape_sha256"], native["cycles"]),
        "input differs from the replayed native compiler arm",
    )
    ranks = set()
    traces = {seed: trace_roles(code, seed) for seed in (123, 9241)}
    breakdown = {}

    def explain(k, parents, window):
        require((window["head"], window["tail"]) == (1, 1), "expected the interior window")
        feeds = set().union(*parents.values())
        chosen = {ref for ref in feeds if parents[ref] and ref[1] in ("alu", "valu")}
        counts = {}
        for seed, census in traces.items():
            by_role = Counter()
            for ref in chosen:
                by_role.update(census[ref])
            require(sum(by_role.values()) == window["work"], "physical lane accounting differs from the bound")
            counts[seed] = dict(sorted(by_role.items()))
        breakdown[k] = counts

    rows = measure(directory, keep_root_xors=True, rank_groups=ranks, explain_window=explain)
    return dict(
        ssa_sha256=ssa_digest,
        tape_sha256=tape_digest,
        cycles=len(code),
        rank_groups=sorted(ranks),
        interior_roles=breakdown,
        rows=rows,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("native_receipt", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--arm", nargs=2, action="append", required=True, metavar=("NAME", "PROGRAM"))
    args = p.parse_args()
    native = json.loads(args.native_receipt.read_bytes())["arms"]
    result = {name: evaluate(Path(directory), native[name]) for name, directory in args.arm}
    args.output.write_text(json.dumps(result, indent=2) + "\n")
