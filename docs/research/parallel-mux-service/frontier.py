"""Price alternative address cohorts after granting the discovered shallow results."""

import argparse
import json
from itertools import combinations
from pathlib import Path
import sys

GATHERS = Path(__file__).resolve().parents[1] / "ssa-gather-fields"
sys.path.insert(0, str(GATHERS))
from discover import Index
from grant_frontier import address_groups
from packed_forwarding import Layout, Physical, discover, lookup_ports, recorded_shape
from problem import SLOT_LIMITS, VLEN
from solver.live_work import minimum_granted_groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--target", type=int, default=860)
    args = parser.parse_args()
    source = json.loads((args.program / "ssa.json").read_bytes())
    code = json.loads((args.program / "kernel.json").read_bytes())["instrs"]
    graph = Physical(source, code)
    discoveries = [
        discover(source, Layout.from_params(*recorded_shape(source), upstream=up))["records"] for up in (False, True)
    ]
    if (
        not discoveries[0]
        or discoveries[0] != discoveries[1]
        or not all(r["known_abi_calendar_checked"] for r in discoveries[0])
    ):
        raise ValueError("missing equivalent lookup bindings on both headers")
    _, mix, ports, inputs = lookup_ports(graph, discoveries[0])
    parents = {
        ref: {writer for w in reads if (writer := graph.reaches(w, ref[0])) is not None}
        for ref, (_, reads) in graph.effects.items()
    }
    weights = {ref: VLEN if ref[1] == "valu" else int(ref[1] == "alu") for ref in parents}
    roots = inputs | {ref for ref in parents if ref[1] == "store"}
    index = Index(source)
    by_round = {r: address_groups(index, graph, r) for r in (5, 9)}
    rows = []
    for size in (1, 2):
        for rounds in combinations(by_round, size):
            groups = {(r, g): refs for r in rounds for g, refs in by_round[r].items()}
            for price in (0, VLEN, 2 * VLEN):
                result = minimum_granted_groups(
                    parents,
                    roots,
                    ports | mix,
                    groups,
                    weights,
                    args.target * (SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]),
                    2,
                    replacement_costs={g: price for g in groups},
                )
                rows.append(
                    {
                        "rounds": rounds,
                        "replacement_lanes_per_group": price,
                        **{
                            k: result[k]
                            for k in (
                                "status",
                                "minimum_groups",
                                "witness",
                                "witness_remaining_work",
                                "witness_total_work",
                                "no_grants_work",
                                "all_granted_work",
                                "deterministic",
                            )
                        },
                    }
                )
    args.output.write_text(
        json.dumps(
            {"eligible_lookups": len(discoveries[0]), "target": args.target, "deterministic_budget": 2, "rows": rows},
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
