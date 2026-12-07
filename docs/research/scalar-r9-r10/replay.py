"""Shift the private R10 address family so lane-seven reads use scalar LOAD."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "shared-d7-staging"))
import sparse_splats as z
from scripts.research.affine_select_repack import affine_terms, issue, phased_slots
from scripts.research.constant_issue_repair import checked_layouts, checked_ops
from verification.kernel_dataflow import _WrittenMemory
from verification.memory_alias import AliasTerms
from verification.scratch_lane_demand import load_demand

s = z.s


def convert(code, dates, r9_too=False):
    base = s.base
    graph = base.graph
    r9 = {ref for _, _, ref in base.source_sites(base.tape).values()}
    r10 = {u for r in r9 for u in graph.uses[r] if graph.slots[u][0] == "multiply_add"}
    gathers = {u for r in r10 for u in graph.uses[r]}
    masks = load_demand(base.tape)
    assert len(r10) == 32 and len(gathers) == 256
    assert all(
        u[1] == "load" and graph.slots[u][0] == "vload" and masks[u[0], graph.write[u][0]] == 128 for u in gathers
    )
    selectors = {graph.source(graph.slots[r][4], r[0]) for r in r10}
    assert len(selectors) == 32 and all(graph.slots[r][0] == "vselect" for r in selectors)
    leaves = {graph.source(w, r[0]) for r in selectors for w in graph.slots[r][3:]}
    [root] = [r for r in leaves if graph.slots[r][0] == "vbroadcast"]
    [lower] = leaves - {root}
    assert graph.slots[lower][0] == "-" and graph.slots[lower][2] == graph.slots[root][1]
    assert graph.uses[lower] == selectors
    padding = graph.uses[root] - selectors - {lower}
    assert len(padding) == 3 and padding <= set(s.stages.values())
    assert all(graph.slots[r][2] == graph.write[root][-1] for r in padding)
    scalar = graph.source(graph.slots[root][2], root[0])
    assert graph.uses[scalar] == {root} and graph.slots[scalar][0] == "-"
    old_t, engine, _ = scalar
    tick = dates[old_t]
    old = graph.slots[scalar]
    minuend = 2 if r9_too else 16
    available = []

    for header in (7, 8):

        def capture(t, scratch, memory):
            if t == tick:
                assert scratch[old[2]].const == 9 and scratch[old[3]].const == header
                available.append({i for i, val in enumerate(scratch) if val.const == minuend})

        base.prove(code, header, observe=capture)
    replacement = min(set.intersection(*available))
    patched = [{e: list(slots) for e, slots in b.items()} for b in code]
    actual = patched[tick][engine]
    actual[actual.index(old)] = [old[0], old[1], replacement, old[3]]
    if r9_too:
        r9_loads = {u for r in r9 for u in graph.uses[r] if u[1] == "load"}
        assert len(r9_loads) == 256 and all(
            graph.slots[u][0] == "vload" and masks[u[0], graph.write[u][0]] == 128 for u in r9_loads
        )
        assert all(graph.uses[r] <= r9_loads | r10 for r in r9)
        # The source's four paid absolute-layout leaves encode old R9
        # addresses. Shifting them by 7 changes only the two proved users.
        scalar_leaves = {graph.slots[ref][1] for ref in s.literals}
        shifts = 0
        for bundle in patched:
            for i, op in enumerate(bundle.get("flow", ())):
                if op[0] == "add_imm" and op[1] in scalar_leaves and op[2] == graph.write[s.producers[0]][0]:
                    bundle["flow"][i] = [*op[:-1], op[-1] + 7]
                    shifts += 1
        assert shifts == len(scalar_leaves) == 4
        gathers |= r9_loads
    changed_sites = []
    for ref in sorted(gathers):
        t = dates[ref[0]]
        original = graph.slots[ref]
        new = ["load", original[1] + 7, original[2]]
        loads = patched[t]["load"]
        i = loads.index(original)
        loads[i] = new
        changed_sites.append((t, "load", i))
    return patched, {
        "gathers": changed_sites,
        "bias_slot": (tick, engine, actual.index([old[0], old[1], replacement, old[3]])),
        "bias_operands": [old[2], replacement],
        "padding_stores": sorted(padding),
    }


def verify(before, after, changed):
    meta = {"forest_height": 10, "batch_size": 256, "rounds": 16}
    groups = []
    for tape in (before, after):
        ops = checked_ops(meta | {"instrs": tape})
        groups.append(dict(phased_slots(ops, [op.cycle for op in ops])))
    sites = defaultdict(list)
    for t, engine, i in changed:
        sites[t].append((before[t][engine][i], after[t][engine][i]))

    reports = []
    for layout in checked_layouts(meta):
        header = layout.forest_p
        address_sets = {}

        def remember(t, scratch, memory):
            for old, _ in sites.get(t, ()):
                addresses = {base + 7 for base in scratch[old[2]].values}
                assert all(memory[a].origin == a and memory[a].mask == 0 for a in addresses)
                address_sets[t, old[1]] = addresses

        s.base.prove(before, header, observe=remember)

        def trace_scalar(t, scratch, memory):
            for old, new in sites.get(t, ()):
                addresses = scratch[new[2]].values
                assert addresses == address_sets[t, old[1]]
                assert all(memory[a].origin == a and memory[a].mask == 0 for a in addresses)

        frame = s.base.prove(after, header, observe=trace_scalar)
        terms = AliasTerms()
        same_affine = affine_terms(terms)
        memories = [_WrittenMemory(terms, layout.header()) for _ in range(2)]
        sc = [[terms.const(0)] * 1536 for _ in range(2)]
        for t in range(len(before)):
            for old, new in sites.get(t, ()):
                address = terms.binop("+", sc[0][old[2]], terms.const(7))
                assert same_affine(address) == same_affine(sc[1][new[2]])
            for i, rows in enumerate(groups):
                issue(terms, memories[i], sc[i], rows.get(t, ()))
            # Equal address expressions reading unchanged original Tree
            # produce the same term even if the term store prints different
            # affine forms. Normalize this value after both issues.
            for old, new in sites.get(t, ()):
                sc[1][new[1]] = sc[0][old[1] + 7]
        old, new = memories
        indices = header + 2047
        values = indices + 256
        written = old.written | new.written
        observed = {a for a in written if not indices <= a < values}
        assert all(old.load(terms.const(a)) == new.load(terms.const(a)) for a in observed)
        reports.append(
            {
                "header": header,
                "symbolic_observed_words": len(observed),
                "checked_scalar_raw_reads": len(address_sets),
                "static_frame": frame,
            }
        )
    return reports


def main():
    p = argparse.ArgumentParser(description=__doc__)
    source = p.add_mutually_exclusive_group()
    source.add_argument("--retimed", type=Path)
    source.add_argument("--source", type=Path, help="physical tape preserving the first 779 R9/R10 clocks")
    p.add_argument("--out", type=Path)
    p.add_argument("--r9-too", action="store_true")
    args = p.parse_args()
    stock, dates = z.compose(s.executable, 3, 57)
    if args.retimed:
        stock = json.loads(args.retimed.read_text())["replay"]
    if args.source:
        stock = json.loads(args.source.read_text())["instrs"]
    patched, report = convert(stock, dates, args.r9_too)
    report["verified"] = verify(stock, patched, report["gathers"])
    report["replays"] = s.samples(patched, dates, False)
    report["counts"] = Counter(e for b in patched for e, ops in b.items() for _ in ops)
    if args.out:
        with args.out.open("x") as stream:
            json.dump({"code": patched, "report": report}, stream, separators=(",", ":"))
    print(json.dumps({**report, "gathers": len(report["gathers"])}))


if __name__ == "__main__":
    main()
