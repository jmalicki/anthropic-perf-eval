"""Attribute the full two-hop cursor composition on the source program's expression DAG."""

import json
from pathlib import Path

import z3
from cursors import candidate_ports, match, rewrite
from late_pointer import rewrite as early_rewrite, source
from semantic_floor import account


def check_identities():
    ptr, raw, mask, base = z3.BitVecs("parent payload odd_mask table_base", 32)
    b = raw & 1
    t = (raw ^ mask) & 1
    outcomes = []
    for parent_lane, arms in candidate_ports((7, 8), 8):
        for header, leaf_lane in arms.items():
            new = ptr + 7 - parent_lane
            solver = z3.Solver()
            solver.add(base == header, mask & 1 == 1)
            solver.add(z3.Or(new + parent_lane != ptr + 7, 2 * new + t + leaf_lane != 2 * ptr + 9 - base - b + 7))
            if solver.check() != z3.unsat:
                raise ValueError("demanded addresses differ")
            # The existing parent is a complete raw tree read for level 9.
            i = z3.BitVec("heap_parent", 32)
            solver = z3.Solver()
            solver.add(base == header, ptr == base + i - 7, z3.UGE(i, 511), z3.ULE(i, 1022))
            # Both reads fit through the original tree and disposable index region.
            for address in (new, 2 * new + t):
                solver.push()
                solver.add(z3.Or(z3.ULT(address, base), z3.UGE(address + 7, base + 2047 + 256)))
                if solver.check() != z3.unsat:
                    raise ValueError("vector read can leave the live storage")
                solver.pop()
            outcomes.append({"header": header, "parent_lane": parent_lane, "leaf_lane": leaf_lane})
    # The class 2P+t cannot have one terminal lane on these two layouts, even
    # after choosing separate, arbitrary parent payload lanes for the two.
    k7, k8, l = z3.BitVecs("k7 k8 l", 32)
    solver = z3.Solver()
    solver.add(l == 1 - 7 + 2 * k7, l == 1 - 8 + 2 * k8)
    if solver.check() != z3.unsat:
        raise ValueError("unexpected common terminal port")
    return outcomes


def run():
    initial, stores, access, packs = source()
    results = {}
    for a, b in ((0, 0), (14, 0), (8, 16), (16, 16)):
        terms, output, grants, _ = early_rewrite(initial, stores, packs[:a] + packs[16 : 16 + b], "four-fields")
        sites = match(terms, output)
        if len(sites) != 256:
            raise ValueError("not all 256 source terminal cursors matched")
        sample = {}
        controls = account(terms, output, access, 860, live_ins=grants)
        for abi in (7, 8):
            rewritten, roots, inputs = rewrite(terms, output, sites, abi, live_ins=grants)
            priced = account(rewritten, roots, access, 860, live_ins=inputs)
            sample[str(abi)] = {k: priced[k] for k in ("terms", "target_deficit", "lower_bound")}
        results[f"{a}-missing-{b}-dual"] = {
            "source_matched": len(sites),
            "free_pointer_fields": len(grants),
            "portable": {k: controls[k] for k in ("terms", "target_deficit", "lower_bound")},
            "rebased": sample,
        }
    return {"ports": check_identities(), "cases": results}


if __name__ == "__main__":
    print(json.dumps(run(), sort_keys=True, indent=2))
