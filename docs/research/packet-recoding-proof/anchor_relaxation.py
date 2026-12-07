"""Grant already-correct pointer values at entry, then repeat liveness and window proofs."""

from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

from semantic_floor import account, lift, live_jobs

HERE = Path(__file__).resolve().parent


def scaled_bit(terms, node, scale):
    op, inputs = terms.nodes[node]
    if op != "multiply_add":
        return False
    c1, c2 = inputs[:2]
    for constant, bit in ((c1, c2), (c2, c1)):
        kind, operands = terms.nodes[bit]
        if (
            terms.constants.get(constant) == scale % (2**32)
            and kind == "&"
            and any(terms.constants.get(a) == 1 for a in operands)
        ):
            return True
    return False


def run():
    name = "dual16-887.json.gz"
    data = (HERE.parent / "interleaved-pooled-retiming" / name).read_bytes()
    recorded = json.loads((HERE / "compiler.json").read_bytes())[name]
    if sha256(data).hexdigest() != recorded["source_file_sha256"]:
        raise ValueError("wrong two-anchor program")
    packs = []
    terms, stores, accesses = lift(json.loads(gzip.decompress(data)), vector_fmas=packs)
    addresses = {args[0] for op, args in terms.nodes if op == "load"}
    low = {n for n in addresses if scaled_bit(terms, n, -4)}
    high = set()
    selected = set()
    for n in low:
        parent = terms.nodes[n][1][2]
        if scaled_bit(terms, parent, -8) and terms.nodes[terms.nodes[parent][1][2]][0] == "load":
            high.add(parent)
        elif terms.nodes[parent][0] == "select":
            selected.add(parent)
        else:
            raise ValueError("unexpected low-digit input in source")
    if (len(low), len(high), len(selected)) != (256, 128, 128):
        raise ValueError("unexpected address counts")
    out = {}
    for label, granted in (("baseline", set()), ("all_missing_high_anchors", high), ("all_final_addresses", low)):
        r = account(terms, stores, accesses, 860, live_ins=granted)
        out[label] = {
            "free_input_words": len(granted),
            "terms": r["terms"],
            "lower_bound": r["lower_bound"],
            "windows": r["strongest_windows"],
            "target_deficit": r["target_deficit"],
        }
    if out["baseline"]["windows"] != recorded["strongest_windows"]:
        raise ValueError("ordinary measurement changed")
    groups = [set(pack) for pack in packs if low.intersection(pack)]
    if len(groups) != 32 or any(len(g) != 8 or not g <= low for g in groups) or set().union(*groups) != low:
        raise ValueError("pointer issues do not partition the 256 final addresses into native vectors")

    def mandatory(granted):
        return {
            node
            for node, head, tail, kind in live_jobs(terms, stores, granted)
            if kind == "arithmetic" and head >= 3 and tail >= 1
        }

    base = mandatory(low)
    original = mandatory(set())
    increments = [mandatory(low - g) - base for g in groups]
    # Each retained group alone forces these term IDs in the shared window.
    # Verifying disjointness and complete coverage allows exact accounting at
    # the two endpoints and a lower bound for every intermediate subset.
    union = set().union(*increments)
    if sum(map(len, increments)) != len(union) or base | union != original:
        raise ValueError("groups do not provide an additive, fully covering lower bound")
    by_size = sorted(zip(groups, increments), key=lambda pair: len(pair[1]), reverse=True)
    capacity = 60 * (860 - 3 - 1)
    needed = len(original) - capacity
    removed = 0
    for k, (group, delta) in enumerate(by_size, 1):
        removed += len(delta)
        if removed >= needed:
            break
    chosen = set().union(*(group for group, _ in by_size[:k]))
    actual = mandatory(chosen)
    out["vector_groups"] = {
        "window": [3, 859],
        "mandatory_with_all_granted": len(base),
        "private_terms_per_retained_group": dict(Counter(map(len, increments))),
        "fewest_free_groups_to_pass_this_window": k,
        "remaining_after_most_profitable_grants": len(actual),
        "window_capacity": capacity,
        "best_possible_with_one_fewer": len(original) - removed + len(by_size[k - 1][1]),
    }
    if len(actual) > capacity:
        raise ValueError("lower bound on group count lacks matching window witness")
    return out


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, sort_keys=True))
