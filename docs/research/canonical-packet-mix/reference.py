"""Bind the paid child readouts to executed word versions in the pinned frozen 861."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from scripts.research.d5_d9_reload_frontier import ENCODING, Donor, bind_861


def measure(tape, seed):
    donor = Donor(tape, 861, seed)
    lanes = [lane for group in bind_861(donor) for lane in group]
    observed = {(*lane.packet, field) for lane in lanes for field in (0, 1)}
    stores = {
        token: donor.operand(token, 1)
        for token in donor.operands
        if donor.op(token)[0] in {"store", "vstore"} and donor.operand(token, 1) in observed
    }
    feeding = {donor.load_address[lane.child][4] for lane in lanes}
    assert feeding <= stores.keys()
    assert len(lanes) == len(feeding) == 256
    assert len({lane.child[:3] for lane in lanes}) == 32
    payload_fields = Counter(src[-1] for src in stores.values())
    store_words = Counter(donor.op(token)[0] for token in stores)
    store_issues = Counter(donor.op(issue)[0] for issue in {token[:3] for token in stores})
    feeding_words = Counter(donor.op(token)[0] for token in feeding)
    feeding_issues = Counter(donor.op(issue)[0] for issue in {token[:3] for token in feeding})

    rounds = {}
    for rnd in (3, 4, 5, 6, 14, 15):
        counts = Counter()
        issues = defaultdict(set)
        for item in range(256):
            root = donor.heads[rnd, item]
            node = donor.reference[rnd, item, "node_val"]
            operands = donor.operands[root]
            sources = [src for _, src, word in operands if src and word in (node, node ^ ENCODING)]
            if len(sources) == 1:
                (source,) = sources
                opcode = donor.op(source)[0]
            else:
                # The final partial select chooses two already-mixed words.
                assert rnd == 15 and donor.op(root)[0] == "vselect"
                source = root
                chosen = operands[1 if operands[0][2] else 2][1]
                assert donor.op(chosen)[0] == "^"
                assert donor.values[root] == donor.reference[rnd, item, "val"] ^ node
                opcode = "vselect-mixed-children"
            counts[opcode] += 1
            issues[opcode].add(source[:3])
        rounds[rnd] = {
            opcode: {
                "demanded_lanes": lanes,
                "executed_issues": len(issues[opcode]),
                "example_pc": donor.slots[min(issues[opcode])][0],
            }
            for opcode, lanes in counts.items()
        }
    return {
        "rounds": rounds,
        "d5_direct_store_words": store_words,
        "d5_direct_store_issues": store_issues,
        "d6_feeding_store_words": feeding_words,
        "d6_feeding_store_issues": feeding_issues,
        "d5_fields": payload_fields,
        "d6_bank_loads": len({lane.child[:3] for lane in lanes}),
        "example_d5_child_store_pc": donor.slots[min(stores)[:3]][0],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tape", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    rows = {seed: measure(args.tape, seed) for seed in (123, 9241)}
    args.output.write_text(json.dumps(rows, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main()
