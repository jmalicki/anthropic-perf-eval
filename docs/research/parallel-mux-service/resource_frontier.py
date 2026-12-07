"""Jointly price source-retention and paid R7 routes on the banked 887 tape."""

import argparse
from collections import Counter, defaultdict
from functools import reduce
from graphlib import TopologicalSorter
from hashlib import sha256
import json
from operator import and_, or_
from pathlib import Path
import sys

from solver.live_work import WorkChoice, minimum_resource_choices, reach

from pointer_inputs import (
    Index,
    Layout,
    Physical,
    SLOT_LIMITS,
    VLEN,
    WordDependencies,
    address_groups,
    discover,
    inputs_for,
    lookup_ports,
    recorded_shape,
    require,
    shallow_inputs,
)

R7_PRICE = {
    "register-copy": {"alu": 32, "flow": 3, "arith": 32, "interior_arith": 32},
    "register-select": {"flow": 17},
    "hybrid": {"store": 16, "load": 1, "flow": 17},
}


def components(records):
    """Keep shallow sites together if they own a common physical output."""
    sets = []
    for ports in records:
        overlap = [i for i, existing in enumerate(sets) if existing & ports]
        merged = ports.union(*(sets[i] for i in overlap))
        sets = [s for i, s in enumerate(sets) if i not in overlap]
        sets.append(merged)
    return sets


def inputs(directory, classify, port_inputs, *, paid_shallow_xor=False):
    ssa = (directory / "ssa.json").read_bytes()
    source = json.loads(ssa)
    raw = (directory / "kernel.json").read_bytes()
    tape = json.loads(raw)["instrs"]
    graph = Physical(source, tape)
    index = Index(source)
    physical = WordDependencies(graph)
    memory = WordDependencies(graph)
    parents = {r: {p for p, _ in deps} for r, deps in physical.inputs.items()}
    all_source = set(parents)
    weights = {r: {r[1]: 1} for r in parents}
    for r in weights:
        if r[1] in ("alu", "valu"):
            weights[r]["arith"] = VLEN if r[1] == "valu" else 1

    layout = [
        discover(source, Layout.from_params(*recorded_shape(source), upstream=up))["records"] for up in (False, True)
    ]
    require(layout[0] == layout[1] and len(layout[0]) == 64, "the shallow sites differ between ABIs")
    records = layout[0]
    require(all(r["known_abi_calendar_checked"] for r in records), "unverified shallow lookup")
    shallow = shallow_inputs(graph, records)
    _, mix, ports, _ = lookup_ports(graph, records)
    shallow_refs = mix | ports
    shallow_sites = components(
        [
            {graph.refs[i] for i in r["source_vloads"]}
            | {graph.refs[port[key]] for port in r["consumer_ports"] for key in ("root_xor", "child_select")}
            for r in records
        ]
    )
    require(set.union(*shallow_sites) == shallow_refs, "incomplete shallow output coverage")
    demanded = defaultdict(set)
    for versions in physical.inputs.values():
        for writer, word in versions:
            demanded[writer].add(word)
    require(all((r, w) in shallow for r in shallow_refs for w in demanded[r]), "missing shallow word input proof")

    addr = {}
    mapping = dict(shallow)
    for visit in (5, 9):
        before = inputs_for(graph, index, visit)
        sites = address_groups(index, graph, visit)
        require(before.keys() == sites.keys() and len(sites) == 32, "missing address groups")
        for group, rs in sites.items():
            (ref,) = rs
            addr[(visit, group)] = ref
            base = graph.slot(ref)[1]
            for lane in range(VLEN):
                mapping[ref, base + lane] = {axis[lane] for axis in before[group]}

    reads, stores = classify(graph)
    owners, payloads = port_inputs(graph, reads, stores)
    r7 = {graph.ssa[i]["source_info"]["group"]: ref for i, ref in graph.refs.items() if reads.get(ref) == 7}
    require(len(r7) == 32, "missing one of the 32 R7 result ports")
    bank_stores = defaultdict(set)
    for (read, _), writers in owners.items():
        for writer in writers:
            version = (writer, "memory")
            memory.outputs[writer] = memory.outputs[writer] | {"memory"}
            if version not in memory.inputs[read]:
                memory.inputs[read].append(version)
        parents[read].update(writers)
        if reads[read] == 7:
            bank_stores[read].update(writers)
    require(all(len(bank_stores[ref]) == 32 for ref in r7.values()), "expected 32 private stores per R7 bank")
    all_r7_stores = set.union(*(bank_stores[ref] for ref in r7.values()))
    require(len(all_r7_stores) == 1024, "shared R7 store owners")
    r7_refs = set(r7.values())
    r7_inputs = {port: versions for port, versions in payloads.items() if port[0] in r7_refs}
    require(len(r7_inputs) == 32 * VLEN and all(len(v) == 6 for v in r7_inputs.values()), "incomplete R7 donors")
    mapping.update(r7_inputs)
    cut = shallow_refs | set(addr.values()) | r7_refs
    memory.project(all_source - cut, cut, mapping, check_paths=True)

    # Each candidate result has a logical port reached by the other choices.
    # The original issue keeps its cost and all original dependencies.
    roots = {r for r in all_source if r[1] == "store"} - all_r7_stores
    replacements = defaultdict(set)
    for (result, _), versions in mapping.items():
        for donor, _ in versions:
            if donor is not None:
                replacements[result].add(donor)
    for ref in sorted(cut):
        original = "source_issue", ref
        parents[original] = parents[ref]
        parents[ref] = {original}
        if paid_shallow_xor and ref in mix:
            weights[original] = {}
        else:
            weights[original] = weights[ref]
            weights[ref] = {}

    options = {}
    for i, site in enumerate(shallow_sites):
        ordered = sorted(site)
        options[f"shallow.{i:02}"] = (
            {r: parents[r] for r in ordered},
            {r: replacements[r] for r in ordered},
        )
    for (visit, group), ref in addr.items():
        options[f"r{visit}.{group:02}"] = ({ref: parents[ref]}, {ref: replacements[ref]})
    for group, ref in sorted(r7.items()):
        gate = "r7_store_owners", group
        parents[gate] = bank_stores[ref]
        weights[gate] = {}
        roots.add(gate)
        options[f"r7.{group:02}"] = (
            {ref: parents[ref], gate: parents[gate]},
            {ref: replacements[ref], gate: ()},
        )

    source_live = reach(roots, parents, set())
    original_work = Counter()
    for r in source_live:
        original_work.update(weights[r])
    count_interior(parents, roots, weights, options)
    data = {
        "ssa_file_sha256": sha256(ssa).hexdigest(),
        "kernel_file_sha256": sha256(raw).hexdigest(),
        "ordered_tape_sha256": sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        "raw_source_issues": dict(sorted(Counter(r[1] for r in all_source).items())),
        "reachable_source_work": dict(sorted(original_work.items())),
        "shallow_sites": len(records),
        "shallow_xor_pricing": "retain original XORs" if paid_shallow_xor else "granted readout",
        "shallow_root_xors": len(mix),
        "shallow_choice_groups": len(shallow_sites),
        "r7_retirable_stores": len(all_r7_stores),
        "unavoidable_source_work": unavoidable_source_work(parents, roots, weights, options),
    }
    return (parents, roots, weights, options), data


def count_interior(parents, roots, weights, options):
    """Mark original arithmetic with a real predecessor and a real STORE successor."""
    arms = {
        node: (original[node], replacement[node]) for original, replacement in options.values() for node in original
    }
    union = parents | {node: set().union(*choices) for node, choices in arms.items()}
    # Every chain from a real arithmetic issue to a root must pass a real
    # STORE. The only virtual roots are original-bank store-retention gates.
    require(
        all(weights[root].get("store") or all(weights[p].get("store") for p in union[root]) for root in roots),
        "a root admits arithmetic without a trailing real STORE",
    )
    reaches_issue = {}
    for node in TopologicalSorter(union).static_order():
        earlier = all(any(reaches_issue[p] for p in deps) for deps in arms.get(node, (parents[node],)))
        if earlier and "arith" in weights[node]:
            weights[node]["interior_arith"] = weights[node]["arith"]
        reaches_issue[node] = bool(weights[node]) or earlier
    # The priced register-copy arm takes its data from these real suppliers
    # and passes the copies to the arm's three real VSELECT consumers.
    require(
        all(
            reaches_issue[p]
            for group, (_, replacement) in options.items()
            if group.startswith("r7.")
            for deps in replacement.values()
            for p in deps
        ),
        "an R7 copy could issue without an earlier real supplier",
    )


def unavoidable_source_work(parents, roots, weights, options):
    """Intersect each port's necessarily live ancestors across all its arms."""
    arms = {
        node: (original[node], replacement[node]) for original, replacement in options.values() for node in original
    }
    union = parents | {node: set().union(*choices) for node, choices in arms.items()}
    order = tuple(TopologicalSorter(union).static_order())
    ancestry = {}
    for i, node in enumerate(order):
        unavoidable = reduce(
            and_, (reduce(or_, (ancestry[p] for p in deps), 0) for deps in arms.get(node, (parents[node],)))
        )
        ancestry[node] = unavoidable | (1 << i)
    live = reduce(or_, (ancestry[node] for node in roots), 0)
    work = Counter()
    valu_issues = []
    for i, node in enumerate(order):
        if live & (1 << i):
            work.update(weights[node])
            if weights[node].get("valu"):
                valu_issues.append(node[1] if node[0] == "source_issue" else node)
    return {
        "counts": dict(sorted(work.items())),
        "valu_issue_sha256": sha256(json.dumps(sorted(valu_issues), separators=(",", ":")).encode()).hexdigest(),
    }


def solve(graph, horizon, budget, r7_modes, r5, r9, *, pooled, interior=False):
    parents, roots, weights, options = graph
    per_tick = dict(SLOT_LIMITS) | {"arith": SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]}
    if pooled:
        del per_tick["alu"], per_tick["valu"]
    else:
        del per_tick["arith"]
    caps = {e: entries * horizon for e, entries in per_tick.items()}
    if interior:
        caps["interior_arith"] = (horizon - 2) * (SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"])

    def retain_engines(work):
        return {e: price for e, price in work.items() if e in caps}

    groups = {}
    for group, (original, replacement) in options.items():
        family = group.split(".")[0]
        original_arm = WorkChoice(original, {})
        depths = {"r5": {"pointer": r5}, "r9": {"pointer": r9}, "shallow": {"lookup_and_readout": {}}}
        prices = {a: R7_PRICE[a] for a in r7_modes} if family == "r7" else depths[family]
        groups[group] = {"source": original_arm} | {
            a: WorkChoice(replacement, retain_engines(price)) for a, price in prices.items()
        }

    result = minimum_resource_choices(
        parents, roots, {r: retain_engines(weight) for r, weight in weights.items()}, groups, caps, budget
    )
    if (witness := result["witness"]) is not None:
        result["witness"]["cohorts"] = dict(
            sorted(Counter(f"{g.split('.')[0]}/{arm}" for g, arm in witness["changes"].items()).items())
        )
    return {
        "horizon": horizon,
        "pooled_arithmetic": pooled,
        "interior_arithmetic": interior,
        "capacity": caps,
        "budget": budget,
        "r5_pointer_price": r5,
        "r9_pointer_price": r9,
        "shallow_lookup_and_readout_price": {},
        "r7_price": {m: R7_PRICE[m] for m in r7_modes},
        **result,
    }


def main(observers, port_inputs):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("program", type=Path)
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--horizon", type=int, default=860)
    parser.add_argument("--budget", type=float, default=2)
    parser.add_argument("--pooled", action="store_true", help="relax ALU and VALU to their combined lane capacity")
    parser.add_argument(
        "--interior", action="store_true", help="also constrain arithmetic between first and last ticks"
    )
    parser.add_argument("--matrix", action="store_true", help="reproduce the full study matrix")
    parser.add_argument("--arm", action="append", choices=[row[0] for row in study_arms()], help="select a matrix arm")
    parser.add_argument("--r7", nargs="*", choices=R7_PRICE, default=list(R7_PRICE))
    parser.add_argument("--pay-shallow-xor", action="store_true", help="retain the source XOR in every shallow arm")
    parser.add_argument("--r5-store", type=int, default=24)
    parser.add_argument("--r5-load", type=int, default=1)
    parser.add_argument("--r9-store", type=int, default=0)
    parser.add_argument("--r9-load", type=int, default=0)
    args = parser.parse_args()
    if args.arm and not args.matrix:
        parser.error("--arm requires --matrix")
    graph, source = inputs(args.program, observers, port_inputs, paid_shallow_xor=args.pay_shallow_xor)
    if args.matrix:
        rows = {}
        for label, modes, store, load, r9store, r9load, pooled in study_arms():
            if args.arm and label not in args.arm:
                continue
            for interior in (True,) if args.interior else (False, True):
                row = solve(
                    graph,
                    args.horizon,
                    args.budget,
                    modes,
                    {"store": store, "load": load},
                    {"store": r9store, "load": r9load},
                    pooled=pooled,
                    interior=interior,
                )
                rows[f"{label}/{'interior' if interior else 'whole'}"] = row
                args.receipt.write_text(json.dumps({"source": source, "rows": rows}, indent=2) + "\n")
                print(label, interior, row["status"], row["minimum_changes"], row["deterministic"], flush=True)
        return
    result = solve(
        graph,
        args.horizon,
        args.budget,
        args.r7,
        {"store": args.r5_store, "load": args.r5_load},
        {"store": args.r9_store, "load": args.r9_load},
        pooled=args.pooled,
        interior=args.interior,
    )
    args.receipt.write_text(json.dumps({"source": source, "result": result}, indent=2) + "\n")


def study_arms():
    modes = list(R7_PRICE)
    return (
        ("r7-source-free-pointers-pooled", [], 0, 0, 0, 0, True),
        ("r7-source-r5-price24-pooled", [], 24, 1, 0, 0, True),
        ("r7-copy-r5-price24-pooled", ["register-copy"], 24, 1, 0, 0, True),
        ("r7-select-r5-price24-pooled", ["register-select"], 24, 1, 0, 0, True),
        ("r7-hybrid-r5-price24-pooled", ["hybrid"], 24, 1, 0, 0, True),
        ("r7-open-r5-price24-pooled", modes, 24, 1, 0, 0, True),
        ("r7-open-r5-price32-pooled", modes, 32, 1, 0, 0, True),
        ("r7-open-r5-price24-r9-price8-pooled", modes, 24, 1, 8, 1, True),
        ("r7-open-r5-price32-r9-price8-pooled", modes, 32, 1, 8, 1, True),
        ("r7-source-r5-price24-fixed", [], 24, 1, 0, 0, False),
        ("r7-open-r5-price24-fixed", modes, 24, 1, 0, 0, False),
        ("r7-open-r5-price32-fixed", modes, 32, 1, 0, 0, False),
    )


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "store-routing-887"))
    from observers import classify
    from ports import port_inputs

    main(classify, port_inputs)
