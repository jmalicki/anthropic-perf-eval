"""Bind every D3/D5/D7/D14 packet demand mask to its native tape slot."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path

from discover import destination, register
from recoverable_windows import load_study
from route_replay import N, V, check, effects
from verification.scratch_lane_demand import load_demand

ROUNDS = (3, 5, 7, 14)


def audit(archive):
    kernel, report = load_study(archive)
    tape = kernel["instrs"]
    raw = (archive / "native.ssa.json").read_bytes()
    check(sha256(raw).hexdigest() == report["ssa_sha256"], "unexpected SSA")
    ssa = json.loads(raw)
    demand = load_demand(tape)
    touched = [effects(bundle) for bundle in tape]
    rows = defaultdict(list)
    seen = set()

    def addr(reg):
        number, width = reg
        return ssa["vreg_to_addr"][f"VReg {{ id: {number}, width: {width.capitalize()} }}"]

    for op in ssa["ssa_ops"]:
        info = op["source_info"]
        round_ = info["round"]
        if op["opcode"] != "vload" or info["phase"] != "tree_access" or round_ not in ROUNDS:
            continue
        tick = op["cycle"]
        base = addr(destination(op))
        source = addr(register(op["srcs"][0]))
        key = tick, base
        check(0 <= base <= N - V and key not in seen, "invalid or duplicate packet binding")
        check(tape[tick]["load"].count(["vload", base, source]) == 1, "SSA packet does not match its physical slot")
        seen.add(key)

        surviving = set(range(base, base + V))
        direct = set()
        for writes, reads in touched[tick + 1 :]:
            direct.update(surviving & reads)
            surviving.difference_update(writes)
            if not surviving:
                break
        direct_mask = sum(1 << (word - base) for word in direct)
        mask = demand[key]
        check(mask & ~direct_mask == 0, "demanded word lacks a reaching physical read")
        rows[round_].append([op["id"], tick, base, mask, direct_mask])

    check(set(rows) == set(ROUNDS) and all(len(sites) == 256 for sites in rows.values()), "missing packet loads")
    return {
        "ssa_sha256": report["ssa_sha256"],
        "tape_sha256": report["tape_sha256"],
        "columns": ["ssa_op", "bundle", "destination", "demand_mask", "physical_read_mask"],
        "rounds": {
            round_: {
                "demand_masks": dict(sorted(Counter(row[3] for row in rows[round_]).items())),
                "physical_read_masks": dict(sorted(Counter(row[4] for row in rows[round_]).items())),
                "sites": sorted(rows[round_]),
            }
            for round_ in ROUNDS
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    print(json.dumps(audit(parser.parse_args().archive), separators=(",", ":")))


if __name__ == "__main__":
    main()
