"""Price a replacement that actually supplies the existing R7 data port."""

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from observers import Physical, classify, require
from ports import port_inputs

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "parallel-mux-service"))
from pointer_inputs import (
    Index,
    Layout,
    SLOT_LIMITS,
    VLEN,
    WordDependencies,
    address_groups,
    discover,
    inputs_for,
    interior_frontier,
    lookup_ports,
    mandatory_window,
    reach,
    recorded_shape,
    shallow_inputs,
)


def measure(directory, *, keep_root_xors=False, free_r3_cursor=False, rank_groups=None, explain_window=None):
    source = json.loads((directory / "ssa.json").read_bytes())
    code = json.loads((directory / "kernel.json").read_bytes())["instrs"]
    graph = Physical(source, code)
    index = Index(source)
    reads, stores = classify(graph)
    owners, payloads = port_inputs(graph, reads, stores)
    r7 = {graph.ssa[i]["source_info"]["group"]: ref for i, ref in graph.refs.items() if reads.get(ref) == 7}
    require(len(r7) == 32, "expected all 32 R7 bank readers in the source")
    physical = WordDependencies(graph)
    memory = WordDependencies(graph)
    for (read, lane), ss in owners.items():
        for origin in ss:
            memory.outputs[origin] = memory.outputs[origin] | {"memory"}
            version = (origin, "memory")
            if version not in memory.inputs[read]:
                memory.inputs[read].append(version)
    parents = {ref: {p for p, _ in vs} for ref, vs in physical.inputs.items()}
    weights = {r: VLEN if r[1] == "valu" else int(r[1] == "alu") for r in parents}
    layouts = [
        discover(source, Layout.from_params(*recorded_shape(source), upstream=up))["records"] for up in (False, True)
    ]
    require(
        layouts[0] == layouts[1] and len(layouts[0]) == 64 and all(r["known_abi_calendar_checked"] for r in layouts[0]),
        "unmatched lookup ports",
    )
    mapping = shallow_inputs(graph, layouts[0])
    _, mix, ports, dynamic = lookup_ports(graph, layouts[0])
    free = ports if keep_root_xors else mix | ports
    needed = set(dynamic)
    groups = {}
    for visit in (5, 9):
        sites = inputs_for(graph, index, visit, rank_groups=rank_groups)
        for g, rs in address_groups(index, graph, visit).items():
            (ref,) = rs
            groups[visit, g] = rs
            axes = sites[g][:2] if free_r3_cursor and visit == 5 else sites[g]
            for lane in range(VLEN):
                fields = {axis[lane] for axis in axes}
                needed.update(p for p, _ in fields)
                mapping[ref, graph.slot(ref)[1] + lane] = fields
    rg = set.union(*groups.values())
    require(
        len(mix) == 64 * VLEN and all(ref[1] == "alu" and graph.slot(ref)[0] == "^" for ref in mix),
        "unexpected root XOR census",
    )
    output = []
    for k in (0, 3, 7, 9, 32):
        selected = {r7[g] for g in range(32 - k, 32)}
        retired = set().union(*(ss for (r, lane), ss in owners.items() if r in selected))
        require(len(retired) == 32 * k, "expected 32 private STOREs per R7 result")
        roots = needed | {r for r in parents if r[1] == "store" and r not in retired}
        cut = free | selected
        inputs = dict(mapping)
        for port, versions in payloads.items():
            if port[0] in selected:
                roots.update(p for p, _ in versions)
                inputs[port] = versions
        live = reach(roots, parents, cut | rg)
        # The verification graph establishes that each newly charged data or
        # predicate version used to reach its reload through the real store.
        # The timing relaxation then drops memory edges of all surviving banks.
        memory.project(live, cut | rg, inputs, check_paths=True)
        timed = physical.project(live, cut | rg, inputs)
        window = mandatory_window(live, timed, weights)
        if explain_window is not None and k in (0, 32):
            explain_window(k, timed, window)
        front = {}
        for visit in (5, 9, None):
            choices = {g: refs for g, refs in groups.items() if visit is None or g[0] == visit}
            all_other = cut.union(*(refs for g, refs in groups.items() if g not in choices))
            front[str(visit or "either")] = interior_frontier(
                physical,
                parents,
                roots,
                all_other,
                choices,
                weights,
                inputs,
                (860 - 2) * (SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]),
            )
        inventory = Counter(r[1] for r in live)
        remaining_store = 860 * SLOT_LIMITS["store"] - inventory["store"]
        n5 = front["5"]["minimum_groups"]
        output.append(
            dict(
                replaced_R7=k,
                retired_stores=len(retired),
                retained_engines=dict(sorted(inventory.items())),
                retained_lanes=sum(weights[r] for r in live),
                window=window,
                frontiers=front,
                available_STORE=remaining_store,
                available_STORE_after_24_per_R5=remaining_store - 24 * n5 if n5 is not None else None,
                available_STORE_after_32_per_R5=remaining_store - 32 * n5 if n5 is not None else None,
            )
        )
    return output


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("program", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument(
        "--keep-root-xors",
        action="store_true",
        help="Supply the lookup words while paying the existing hash-input XORs",
    )
    p.add_argument(
        "--free-r3-cursor", action="store_true", help="Grant the earlier row at R5 while charging both branch bits"
    )
    args = p.parse_args()
    result = measure(args.program, keep_root_xors=args.keep_root_xors, free_r3_cursor=args.free_r3_cursor)
    args.output.write_text(json.dumps(result, indent=2) + "\n")
