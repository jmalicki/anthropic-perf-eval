"""Bound removable original work at the actual 861 round-14 packet/dispatch interface."""

import argparse
import collections
import json
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from scripts.research.trace_public_861_layer_mix import PIN, audit, varying_xors
from solver.finite_jump_domains import frozen_header, verify


def graph(code, layers):
    last = {}
    uses = collections.defaultdict(set)
    parents = collections.defaultdict(set)
    for t, pcs in enumerate(layers):
        writes = {}
        for e, slots in code[pcs[0]].items():
            for j, s in enumerate(slots):
                node = t, e, j
                destinations = None
                for variant in {tuple(code[pc][e][j]) for pc in pcs}:
                    w, r = slot_effects(e, variant)
                    if variant[0] == "jump_indirect":
                        r = [(variant[1], 1)]
                    words = {q for a, n in w for q in range(a, a + n)}
                    if destinations is None:
                        destinations = words
                    assert words == destinations
                    for a, n in r:
                        for q in range(a, a + n):
                            if q in last:
                                producer = last[q]
                                uses[producer].add(node)
                                parents[node].add(producer)
                writes.update(dict.fromkeys(destinations, node))
        last.update(writes)
    return uses, parents


def removal(seed, uses, parents, *, count_seed):
    remaining = {v: set(w) for v, w in uses.items()}
    deleted = set(seed)
    todo = list(seed)
    while todo:
        x = todo.pop()
        for src in parents[x]:
            remaining[src].discard(x)
            if (
                not remaining[src]
                and src not in deleted
                and src[1] not in ("load", "store")
            ):
                deleted.add(src)
                todo.append(src)
    if not count_seed:
        deleted -= set(seed)
    counts = collections.Counter(e for _, e, _ in deleted)
    return {
        "arithmetic_lanes": counts["alu"] + 8 * counts["valu"],
        "slots": dict(sorted(counts.items())),
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("kernel", type=Path)
    ap.add_argument(
        "--certificate",
        type=Path,
        default=Path("docs/studies/public-861-target-certificate.json"),
    )
    args = ap.parse_args()
    kernel = json.loads(args.kernel.read_text())
    code = kernel["instrs"]
    cert = verify(
        code, json.loads(args.certificate.read_text()), header=frozen_header(kernel)
    )
    assert cert["instruction_sha256"] == PIN
    events = cert["indirect"]
    layers = (
        [[i] for i in range(773)]
        + [
            sorted(c + offset for c in ev["targets"])
            for ev in events
            for offset in (0, 1)
        ]
        + [[i] for i in range(61848, len(code))]
    )
    assert len(layers) == 861
    dynamic = {pc: t for t, pcs in enumerate(layers) for pc in pcs}
    uses, parents = graph(code, layers)
    sites = {}
    audit(code, varying_xors(code), 123, sites)
    assert set(sites) == set(range(224))
    blocks = collections.defaultdict(set)
    for lane, (pc, e, j) in sites.items():
        blocks[lane // 8].add((dynamic[pc], e, j))
    all_packets = set.union(*blocks.values())
    print(
        json.dumps(
            {
                "magic_target_operand": removal(
                    [(ev["step"], "flow", 0) for ev in events],
                    uses,
                    parents,
                    count_seed=False,
                ),
                "all_packet_fields_supplied": removal(
                    all_packets, uses, parents, count_seed=True
                ),
                "arithmetic_by_packet_group": [
                    removal(blocks[g], uses, parents, count_seed=True)[
                        "arithmetic_lanes"
                    ]
                    for g in range(28)
                ],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
