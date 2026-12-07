"""Charge the row and predicate inputs of candidate two-bit successor lookups."""

import argparse
from collections import Counter
import hashlib
from itertools import product
import json
import sys
from pathlib import Path

from problem import SLOT_LIMITS, VLEN
from solver.count_bounds.affine_gather_sources import Affine, register
from solver.live_work import minimum_granted_groups, project_word_dependencies, reach


RESEARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RESEARCH / "ssa-gather-fields"))
sys.path.insert(0, str(RESEARCH / "packet-recoding-proof"))
from discover import Index
from grant_frontier import address_groups
from packed_forwarding import Layout, Physical, discover, lookup_ports, recorded_shape
from semantic_floor import strongest_windows


def mandatory_window(live, parents, weights):
    # A surviving true operand is available one bundle after its writer.
    ordered = sorted(live)
    head = {}
    tail = dict.fromkeys(live, 0)
    for ref in ordered:
        head[ref] = max((head[p] + 1 for p in parents[ref] if p in live), default=0)
    for ref in reversed(ordered):
        for pred in parents[ref] & live:
            tail[pred] = max(tail[pred], tail[ref] + 1)
    demand = Counter()
    for ref in ordered:
        demand[head[ref], tail[ref], "arithmetic"] += weights[ref]
    cap = SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"]
    window = strongest_windows(demand, {"arithmetic": cap, "flow": SLOT_LIMITS["flow"]})["arithmetic"]
    head_min, tail_min = window["head"], window["tail"]
    charged = sum(weights[ref] for ref in live if head[ref] >= head_min and tail[ref] >= tail_min)
    require(charged == window["work"], "retained-window demand differs")
    return {k: window[k] for k in ("head", "tail", "work", "capacity_per_tick", "lower_bound")}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def inputs_for(graph, index, visit, *, rank_groups=None):
    """Bind the two-bit relative gather recurrence to physical reaching definitions."""
    previous = address_groups(index, graph, 3) if visit == 5 else {}
    require(visit in (5, 9), "unsupported address layout")
    sites = {}
    for address, positions in index.gathers.items():
        loads = [index.ops[pos] for pos in positions]
        info = loads[0]["source_info"]
        if info["round"] != visit:
            continue
        group = info["group"]
        require(all(op["source_info"]["group"] == group for op in loads), "mixed gather groups")

        def child(op, n):
            return index.op(register(op["srcs"][n]))

        def operand(parent, n, opcode):
            operand_ssa = child(parent, n)
            require(operand_ssa["opcode"] == opcode, "unexpected SSA operand")
            ref = graph.refs[parent["id"]]
            actual = graph.slot(ref)
            base = graph.vector(operand_ssa["id"])
            require(actual[0] == parent["opcode"] and actual[2 + n] == base, "physical operand mismatch")
            writers = {graph.reaches(base + lane, ref[0]) for lane in range(VLEN)}
            require(all(writers) and all(graph.slot(w)[0] == opcode for w in writers), "wrong physical writer")
            return tuple((graph.reaches(base + lane, ref[0]), base + lane) for lane in range(VLEN))

        def bit(parent, n):
            op = child(parent, n)
            require(any(index.constant(register(src)) == 1 for src in op["srcs"]), "not a low-bit extraction")
            return operand(parent, n, "&")

        final = index.op(address)
        require(group not in sites, "duplicate group")
        if visit == 9:
            diff, bias = child(final, 0), child(final, 2)
            require(
                final["opcode"] == "multiply_add" and diff["opcode"] == "-" and bias["opcode"] == "vselect",
                "unexpected R9 recurrence",
            )
            # A vector subtraction may have been split into eight scalar issues.
            # Bind its parity input at each actual issue, before scratch is overwritten.
            high = child(diff, 1)
            require(
                high["opcode"] == "&" and any(index.constant(register(v)) == 1 for v in high["srcs"]),
                "unrecognized earlier R9 parity",
            )
            high_base = graph.vector(high["id"])
            upper = []
            for lane, (writer, dest) in enumerate(operand(final, 0, "-")):
                slot = graph.slot(writer)
                offset = 0 if writer[1] == "alu" else lane
                require(
                    slot[1] + offset == dest and slot[3] + offset == high_base + lane,
                    "misbound physical cursor subtraction",
                )
                w = graph.reaches(high_base + lane, writer[0])
                require(w is not None and graph.slot(w)[0] == "&", "missing physical parity")
                upper.append((w, high_base + lane))
            require({w for w, _ in operand(final, 2, "vselect")} == {graph.refs[bias["id"]]}, "bad R9 bias")
            sites[group] = (tuple(upper), bit(bias, 0))
            continue
        inner = child(final, 2)
        select = child(inner, 2)
        require(
            final["opcode"] == inner["opcode"] == "multiply_add" and select["opcode"] == "vselect",
            "unrecognized two-bit recurrence",
        )
        require({w for w, _ in operand(final, 2, "multiply_add")} == {graph.refs[inner["id"]]}, "bad inner FMA")
        require({w for w, _ in operand(inner, 2, "vselect")} == {graph.refs[select["id"]]}, "bad bias choice")
        row = operand(inner, 0, "multiply_add")
        if {w for w, _ in row} != previous[group]:
            require(rank_groups is not None, "row does not address the previous packet")
            (earlier,) = [
                addr
                for addr, loads in index.gathers.items()
                if index.ops[loads[0]]["source_info"]["round"] == 3
                and index.ops[loads[0]]["source_info"]["group"] == group
            ]
            require({graph.refs[index.op(earlier)["id"]]} == previous[group], "wrong physical R3 gather input")
            rank = register(inner["srcs"][0])
            require(register(index.op(earlier)["srcs"][0]) == rank, "R3 and R5 do not use the same rank")
            require({w for w, _ in row} == {graph.refs[index.op(rank)["id"]]}, "wrong reaching rank definition")
            roots, bits = index.leaves(earlier)
            require(not roots and len(bits) == 3, "expected three R3 path bits")
            values = [
                index.arm(rank, None, dict(zip(bits, assignment, strict=True)))
                for assignment in product(range(2), repeat=3)
            ]
            require(values == list(map(Affine, range(8))), "R5 input does not encode the canonical R3 rank")
            rank_groups.add(group)
        sites[group] = (bit(select, 0), bit(final, 0), row)
    return sites


def shallow_inputs(graph, records):
    """Specify each furnished word's old dynamic operands, allowing independent lane arrival."""
    mapping = {}
    for record in records:
        closure = graph.address_cover(record["address_def"], set(record["key_defs"]))
        keys = graph.key_versions(record["key_defs"], closure)
        for lane, (port, op) in enumerate(zip(record["consumer_ports"], record["source_vloads"], strict=True)):
            packet = graph.refs[op]
            key = {(writers[lane], base + lane) for base, writers in keys}
            for word in graph.effects[packet][0]:
                mapping[packet, word] = key
            root = graph.refs[port["root_xor"]]
            ins = graph.slot(root)
            require(root[1] == "alu" and ins[0] == "^", "expected scalar root mix")
            mapping[root, ins[1]] = {(graph.reaches(w, root[0]), w) for w in ins[2:]}
            sel = graph.refs[port["child_select"]]
            inst = graph.slot(sel)
            pos = port["selector_lane"]
            pred = inst[2] + pos
            require(inst[0] == "vselect" and (sel, inst[1] + pos) not in mapping, "ambiguous child result")
            mapping[sel, inst[1] + pos] = key | {(graph.reaches(pred, sel[0]), pred)}
    return mapping


class WordDependencies:
    def __init__(self, graph):
        self.order = sorted(graph.effects)
        self.outputs = {ref: writes for ref, (writes, _) in graph.effects.items()}
        self.inputs = {
            ref: [(p, w) for w in reads if (p := graph.reaches(w, ref[0])) is not None]
            for ref, (_, reads) in graph.effects.items()
        }

    def project(self, live, cut, mapping, *, check_paths=False):
        replacements = {ref: {} for ref in cut}
        for (ref, word), sources in mapping.items():
            if ref in replacements:
                replacements[ref][word] = {(p, w) for p, w in sources if p is not None}
        graph = project_word_dependencies(self.order, self.inputs, self.outputs, replacements, check_paths=check_paths)
        result = {ref: graph[ref] for ref in live}
        require(all(parents <= live for parents in result.values()), "boundary depends on uncharged work")
        return result


def interior_frontier(words, parents, roots, free, groups, weights, mapping, capacity):
    """Find a necessary group count using only ticks strictly inside the horizon."""
    raw = set.union(*groups.values())
    fixed = reach(roots, parents, free | raw)
    relaxed = words.project(fixed, free | raw, mapping)
    has_successor = set().union(*relaxed.values())
    # A conditional operation is required by a retained reader unless it is
    # itself a root. Every uncut direct operand is compulsory when it issues.
    # The fixed part also inherits any real paths contracted into free ports.
    inside = {ref for ref in fixed if relaxed[ref] and ref in has_successor}
    inside.update(ref for ref in parents.keys() - fixed - roots if parents[ref] - free - raw)
    interior = {ref: units if ref in inside else 0 for ref, units in weights.items()}
    sol = minimum_granted_groups(parents, roots, free, groups, interior, capacity, 2)
    grants = sol["witness"]
    witness = None
    if grants is not None:
        cut = free.union(*(groups[g] for g in grants))
        surviving = reach(roots, parents, cut)
        graph = words.project(surviving, cut, mapping)
        used = set().union(*graph.values())
        actual = {r for r in surviving if graph[r] and r in used}
        require(all(r in actual for r in surviving if interior[r]), "witness overcharges interior work")
        witness = sum(weights[r] for r in actual)
    return dict(
        status=sol["status"],
        minimum_groups=sol["minimum_groups"],
        capacity=capacity,
        witness=grants,
        witness_certificate_lanes=sol["witness_remaining_work"],
        witness_actual_interior_lanes=witness,
        deterministic=sol["deterministic"],
    )


def store_budget(graph, frontiers, horizon):
    # Relax all routing and timing details to necessary cohort cardinalities.
    r5_min, r9_min, joint_min = (frontiers[key]["minimum_groups"] for key in ("5", "9", "either"))
    retained = sum(ref[1] == "store" for ref in graph.effects)
    capacity = horizon * SLOT_LIMITS["store"]
    if None in (r5_min, r9_min, joint_min):
        return dict(
            retained=retained,
            capacity=capacity,
            available=capacity - retained,
            prices=[],
            reason="arithmetic already exceeds the interior capacity with free routing",
        )
    candidates = [(n5, n9) for n5 in range(r5_min, 33) for n9 in range(r9_min, 33) if n5 + n9 >= joint_min]
    prices = []
    for per5, per9 in ((8, 8), (12, 12), (24, 0), (32, 0), (8, 24), (24, 8)):
        cost, n5, n9 = min((per5 * n5 + per9 * n9, n5, n9) for n5, n9 in candidates)
        prices.append(
            dict(
                stores_per_R5=per5,
                stores_per_R9=per9,
                minimum_added=cost,
                remaining=capacity - retained - cost,
                cardinality_witness=[n5, n9],
            )
        )
    return dict(retained=retained, capacity=capacity, available=capacity - retained, prices=prices)


def measure(program, *, inventory=False):
    source = json.loads((program / "ssa.json").read_bytes())
    tape = json.loads((program / "kernel.json").read_bytes())["instrs"]
    physical = Physical(source, tape)
    words = WordDependencies(physical)
    index = Index(source)
    records = [
        discover(source, Layout.from_params(*recorded_shape(source), upstream=up))["records"] for up in (False, True)
    ]
    require(
        records[0] and records[0] == records[1] and all(r["known_abi_calendar_checked"] for r in records[0]),
        "missing checked common shallow ports",
    )
    _, mixes, ports, roots = lookup_ports(physical, records[0])
    parents = {
        ref: {w for word in reads if (w := physical.reaches(word, ref[0])) is not None}
        for ref, (_, reads) in physical.effects.items()
    }
    weights = {ref: VLEN if ref[1] == "valu" else int(ref[1] == "alu") for ref in parents}
    roots |= {ref for ref in parents if ref[1] == "store"}
    free = ports | mixes
    families = {r: address_groups(index, physical, r) for r in (5, 9)}
    bindings = {r: inputs_for(physical, index, r) for r in families}
    for visit, candidates in families.items():
        require(candidates.keys() == bindings[visit].keys() and len(candidates) == 32, "incomplete coverage")
        for group, axes in bindings[visit].items():
            require(
                {w for axis in axes for w, _ in axis} <= reach(candidates[group], parents, free),
                "original fails to depend on proposed inputs",
            )
    available = 860 * (SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"])
    shallow = shallow_inputs(physical, records[0])
    rows = []
    for name, interfaces in (
        ("supplied", {5: ()}),
        ("upper-bit", {5: (0,)}),
        ("lower-bit", {5: (1,)}),
        ("both-bits", {5: (0, 1)}),
        ("bits-and-row", {5: (0, 1, 2)}),
        ("R9-both-bits", {9: (0, 1)}),
        ("joint-both-bits", {5: (0, 1), 9: (0, 1)}),
        ("joint-bits-and-R3-row", {5: (0, 1, 2), 9: (0, 1)}),
    ):
        groups = {(r, g): refs for r in interfaces for g, refs in families[r].items()}
        sites = {
            (r, g): [fields[a] for a in axes] for r, axes in interfaces.items() for g, fields in bindings[r].items()
        }
        raw = set.union(*groups.values())
        needed = {p for inputs in sites.values() for axis in inputs for p, _ in axis}
        mapping = dict(shallow)
        for g, inputs in sites.items():
            (ref,) = groups[g]
            base = physical.slot(ref)[1]
            for lane in range(VLEN):
                mapping[ref, base + lane] = {axis[lane] for axis in inputs}
        live = reach(roots | needed, parents, free | raw)
        extra = live - reach(roots, parents, free | raw)
        row = dict(
            interface=name,
            retained_lanes=sum(weights[x] for x in live),
            mandatory_window=mandatory_window(live, parents, weights),
            connected_window=mandatory_window(
                live, words.project(live, raw | free, mapping, check_paths=True), weights
            ),
            additional_ops=dict(sorted(Counter(f"{r[1]}.{physical.slot(r)[0]}" for r in extra).items())),
            thresholds=[],
        )
        if inventory:
            row["retained_engine_issues"] = dict(sorted(Counter(ref[1] for ref in live).items()))
        for price in (0, VLEN, 2 * VLEN):
            sol = minimum_granted_groups(
                parents,
                roots | needed,
                free,
                groups,
                weights,
                available,
                2,
                replacement_costs=dict.fromkeys(groups, price),
            )
            row["thresholds"].append(
                {k: sol[k] for k in ("minimum_groups", "status", "witness_total_work", "witness", "deterministic")}
                | {"price": price}
            )
        if name == "joint-bits-and-R3-row":
            cap = available - 2 * (SLOT_LIMITS["alu"] + VLEN * SLOT_LIMITS["valu"])
            row["interior_frontiers"] = {}
            for keep in (5, 9, None):
                selected = {g: refs for g, refs in groups.items() if keep is None or g[0] == keep}
                granted = free.union(*(refs for g, refs in groups.items() if g not in selected))
                row["interior_frontiers"][str(keep or "either")] = interior_frontier(
                    words, parents, roots | needed, granted, selected, weights, mapping, cap
                )
            row["store_capacity"] = store_budget(physical, row["interior_frontiers"], 860)
        rows.append(row)
    return dict(
        kernel_sha256=hashlib.sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(),
        shallow_sites=len(records[0]),
        groups_per_round={r: len(gs) for r, gs in families.items()},
        capacity=available,
        rows=rows,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("program", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument(
        "--inventory", action="store_true", help="Include surviving issues by engine for each free interface"
    )
    args = p.parse_args()
    args.output.write_text(json.dumps(measure(args.program, inventory=args.inventory), indent=2) + "\n")
