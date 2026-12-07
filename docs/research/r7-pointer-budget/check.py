"""Bound the work left if the round-seven lookup addresses are supplied for free."""

import json
import runpy
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
STUDIES = HERE.parent
sys.path.insert(0, str(STUDIES / "packet-recoding-proof"))

from semantic_floor import account, lift, live_jobs

from scripts.research.scratch_order_cut import decode

census = SimpleNamespace(**runpy.run_path(str(STUDIES / "loaded-pointer-cohorts" / "trace.py")))


def roots_for(program, seeds):
    result = None
    later = None
    for seed in seeds:
        trace, _, roles, logical, _, frame = census.run(program, seed)
        if trace.path != program or frame["protected_words_changed"] or frame["extra_words_changed"]:
            raise ValueError("unexpected path or memory frame")
        _, _, uses, by_event, _ = census.cohort(trace, roles, logical)
        roots = {}
        for slot, nodes in by_event.items():
            if trace.access[slot].opcode != "vload":
                continue
            consumers = [
                c
                for n in nodes
                for c, edge in uses[n]
                if edge == census.attribution.DATA and roles.get(c, ())[:2] == ("node xor", 7)
            ]
            if consumers:
                (consumer,) = consumers
                item = census.item_for(trace, consumer, 7)
                if item in roots:
                    raise ValueError("repeated R7 gather")
                roots[item] = slot
        if set(roots) != set(range(256)) or result is not None and roots != result:
            raise ValueError("R7 cohort changes across traces")
        result = roots
        next_product = {
            (census.event(trace.g, n), census.lane(trace.g, n))
            for n in trace.arith
            if roles[n][:3] == ("index/address", 14, "multiply_add")
        }
        if later is not None and next_product != later:
            raise ValueError("round-fourteen address cohort changed across traces")
        later = next_product
    return result, later


def measure(label, name):
    file = STUDIES / "interleaved-pooled-retiming" / name
    program = census.read(file, getattr(census, label.upper()))
    roots, later = roots_for(program, (123, 9241))
    packs = []
    terms, stores, accesses = lift(program, vector_fmas=packs)
    decoded = decode(program, split_binary=False)
    slots = {}
    next_slot = Counter()
    for op in decoded:
        key = op.cycle, op.engine
        slots[key + (next_slot[key],)] = op.index
        next_slot[key] += 1
    # Each load term carries its physical issue index and read lane, regardless
    # of how many copies of the memory value are used subsequently.
    addresses = {data[0]: args[0] for (kind, args, data) in terms.index if kind == "load" and data[1] == 0}
    words = [addresses[slots[roots[i]]] for i in range(256)]
    if len(set(words)) != 256 or any(terms.nodes[a][0] != "multiply_add" for a in words):
        raise ValueError("unexpected final pointer producers")
    fma_slots = [
        (t, "valu", i)
        for t, bundle in enumerate(program)
        for i, slot in enumerate(bundle.get("valu", ()))
        if slot[0] == "multiply_add"
    ]
    fma_at = dict(zip(fma_slots, packs, strict=True))
    groups = []
    for slot in sorted({e for e, _ in later}):
        if {l for e, l in later if e == slot} != set(range(8)):
            raise ValueError("expected whole round-fourteen result vectors")
        group = set(fma_at[slot])
        if len(group) != 8 or any(terms.nodes[t][0] != "multiply_add" for t in group):
            raise ValueError("unexpected round-fourteen index/address operator")
        groups.append(group)
    r14 = set().union(*groups)
    r7 = set(words)
    if len(r14) != 8 * len(groups) or r7 & r14:
        raise ValueError("grant cohorts overlap")
    out = {}
    for arm, grant in (
        ("original", set()),
        ("r7_addresses_free", r7),
        ("r14_address_fmas_free", r14),
        ("both_free", r7 | r14),
    ):
        report = account(terms, stores, accesses, 860, live_ins=set(grant))
        out[arm] = {
            "arithmetic_in_window": sum(
                1 for _, h, t, k in live_jobs(terms, stores, set(grant)) if k == "arithmetic" and h >= 3 and t >= 1
            ),
            "lower_bound": report["lower_bound"],
            "terms": report["terms"],
            "target_deficit": report["target_deficit"],
            "strongest_windows": report["strongest_windows"],
        }

    def arithmetic(grant):
        return {n for n, h, t, k in live_jobs(terms, stores, grant) if k == "arithmetic" and h >= 3 and t >= 1}

    # Treat a whole source vector as one grant. The arithmetic window only
    # counts jobs proved compulsory after removing the granted expressions.
    first = [set(pack) for pack in packs if r7.intersection(pack)]
    if len(first) != 32 or any(len(g) != 8 or not g <= r7 for g in first) or set.union(*first) != r7:
        raise ValueError("R7 grant must partition exactly into source vectors")
    all_granted = r7 | r14
    base = arithmetic(all_granted)
    increments = []
    for family_name, family in (("r7", first), ("r14", groups)):
        for group in family:
            increments.append((family_name, group, arithmetic(all_granted - group) - base))
    union = set.union(base, *(jobs for _, _, jobs in increments))
    if sum(len(jobs) for _, _, jobs in increments) != len(union - base) or union != arithmetic(set()):
        raise ValueError("disjoint per-group coverage failed")

    # With more free inputs, each surviving expression's earliest date and
    # distance to a store can only shrink. Every retained group's private
    # increment therefore remains mandatory for any smaller grant set.
    cap = 60 * (860 - 3 - 1)
    prices = {
        label: dict(Counter(len(jobs) for name, _, jobs in increments if name == label)) for label in ("r7", "r14")
    }
    frontier = []
    by_value = sorted((v for v in increments if v[0] == "r7"), key=lambda v: -len(v[2]))
    secondary = sorted((v for v in increments if v[0] == "r14"), key=lambda v: -len(v[2]))
    for n_first in range(len(first) + 1):
        selected = by_value[:n_first]
        gap = len(union) - cap - sum(len(jobs) for _, _, jobs in selected)
        for n_later in range(len(secondary) + 1):
            if gap <= 0:
                selection = selected + secondary[:n_later]
                grant = set().union(*(g for _, g, _ in selection))
                remaining = len(arithmetic(grant))
                frontier.append(
                    {
                        "r7_groups": n_first,
                        "minimum_r14_groups_for_window": n_later,
                        "compulsory_terms_after_witness_grants": remaining,
                        "passes_window": remaining <= cap,
                    }
                )
                break
            if n_later < len(secondary):
                gap -= len(secondary[n_later][2])
    group_grants = {
        "group_credits": prices,
        "window_capacity": cap,
        "frontier": frontier,
    }
    return {
        "group_grants": group_grants,
        "ordered_instruction_sha256": getattr(census, label.upper()),
        "cycles": len(program),
        "distinct_free_addresses": len(words),
        "arms": out,
    }


if __name__ == "__main__":
    print(
        json.dumps(
            {
                label: measure(label, name)
                for label, name in (
                    ("ordinary", "ordinary-883.json.gz"),
                    ("dual16", "dual16-887.json.gz"),
                )
            },
            indent=2,
            sort_keys=True,
        )
    )
