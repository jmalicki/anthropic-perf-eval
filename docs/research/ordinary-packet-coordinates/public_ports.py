"""Pin both operands of the public R9 subtraction to observed source words."""

from argparse import ArgumentParser
from collections import Counter
import json
from pathlib import Path
from scripts.research.d5_d9_reload_frontier import Donor, bind_861


def ports(path, seed):
    d = Donor(path, 861, seed)
    outer, carry, subs = set(), set(), set()
    leaves, fields = Counter(), Counter()
    for group in bind_861(d):
        for x in group:
            i = x.item
            n, _ = d.node_and_state(9, i)
            word, addr, op, lane, _, _ = d.load_address[n]
            j = d.reference[7, i, "idx"]
            bits = 2 * (d.reference[8, i, "val"] & 1) + (d.reference[9, i, "val"] & 1)
            lhs, rhs = [d.operand(addr, k) for k in (0, 1)]
            if (op, lane, word, d.op(addr)[0], rhs, d.values[rhs], d.values[lhs]) != (
                "vload",
                3,
                7 + 4 * j + 3 + bits,
                "-",
                x.pointer,
                1022 - 4 * j,
                1029 + bits,
            ):
                raise ValueError("R9 port reconstruction failed")
            outer.add(lhs[:3])
            subs.add(addr[:3])
            for k in (1, 2):
                inner = d.operand(lhs, k)
                if d.op(inner)[0] != "vselect" or d.op(lhs)[0] != "vselect":
                    raise ValueError("carry selection changed")
                carry.add(inner[:3])
                for a in (1, 2):
                    leaves[d.op(d.operand(inner, a))[0]] += 1
            writer = d.load_address[rhs][4]
            source = d.operand(writer, 1)
            if source[:3] != x.packet or source[3] not in (3, 4, 5, 6):
                raise ValueError("unexpected D5 source")
            fields[f"{d.op(writer)[0]}-field-{source[3]}"] += 1
    return {
        "seed": seed,
        "carry_flow_issues": len(carry | outer),
        "outer_flow": len(outer),
        "carry_source_occurrences": dict(leaves),
        "subtractions": dict(Counter(x[1] for x in subs)),
        "d5_route": dict(fields),
    }


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("tape", type=Path)
    args = p.parse_args()
    for seed in (1, 123, 9241):
        print(json.dumps(ports(args.tape, seed), sort_keys=True))
