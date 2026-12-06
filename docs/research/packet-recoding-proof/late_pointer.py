"""Reprice two late-digit readouts against the same canonical full-program DAG."""

import gzip
import json
from collections import Counter
from hashlib import sha256
from itertools import product
from pathlib import Path

from anchor_relaxation import scaled_bit
from semantic_floor import LaneTerms, account, lift

HERE = Path(__file__).resolve().parent


def source():
    raw = (
        HERE.parent / "interleaved-pooled-retiming" / "dual16-887.json.gz"
    ).read_bytes()
    ref = json.loads((HERE / "compiler.json").read_bytes())["dual16-887.json.gz"]
    if sha256(raw).hexdigest() != ref["source_file_sha256"]:
        raise ValueError("unknown dual16 source")
    packs = []
    terms, stores, accesses = lift(json.loads(gzip.decompress(raw)), vector_fmas=packs)
    low = {
        a[0] for op, a in terms.nodes if op == "load" and scaled_bit(terms, a[0], -4)
    }
    high = {n for n in low if scaled_bit(terms, terms.nodes[n][1][2], -8)}
    groups = [tuple(p) for p in packs if set(p) & low]
    if (
        len(groups) != 32
        or sorted(n for p in groups for n in p) != sorted(low)
        or len(high) != 128
    ):
        raise ValueError("ambiguous pointer vector membership")
    if any(len(p) != 8 or len(set(p) & high) not in (0, 8) for p in groups):
        raise ValueError("unsupported mixed vector")
    return terms, stores, accesses, sorted(groups, key=lambda p: p[0] not in high)


def rewrite(src, stores, groups, mode):
    """Rebuild the term DAG, returning the mapped store roots, free field terms and old-to-new IDs."""
    if mode not in ("four-fields", "pair", "pair-free-high", "free-final"):
        raise ValueError("unknown late-pointer route")
    active = {n for group in groups for n in group}
    indexed = sorted(
        (node, op, args, data) for (op, args, data), node in src.index.items()
    )
    sites = {
        a[0]: data[0]
        for _, op, a, data in indexed
        if op == "load" and a[0] in active and data[1] == 0
    }
    uses = {n: Counter() for n in active}
    for _, op, a, _ in indexed:
        for operand in a:
            if operand in uses:
                uses[operand][op] += 1
    if any(v != {"load": 8, "+": 1} for v in uses.values()):
        raise ValueError("unexpected downstream address use")
    live = set()
    pending = [n for pair in stores for n in pair]
    while pending:
        n = pending.pop()
        if n not in live:
            live.add(n)
            pending.extend(src.nodes[n][1])

    out = LaneTerms()
    ids, new_loads, grants = {}, {}, set()

    def grant(key):
        n = out.term("given", (), key)
        grants.add(n)
        return n

    def bit(args):
        return ids[next(v for v in args[:2] if v not in src.constants)]

    for n, op, args, data in indexed:
        vs = tuple(ids[a] for a in args)
        if n in active:
            mid = args[2]
            high_op, high_args = src.nodes[mid]
            if mode == "free-final":
                ids[n] = grant(n)
            elif mode == "four-fields":
                if high_op == "select":
                    pred, yes, no = (ids[v] for v in high_args)
                else:
                    pred, yes, no = bit(high_args), grant((n, "P10")), ids[high_args[2]]
                under_high = out.select(pred, yes, no)
                shifted = out.select(pred, grant((n, "P11")), grant((n, "P01")))
                ids[n] = out.select(bit(args), shifted, under_high)
            else:
                base = (
                    grant(mid)
                    if mode == "pair-free-high" and high_op != "select"
                    else ids[mid]
                )
                lanes = [out.term("load", (base,), (sites[n], j)) for j in range(8)]
                new_loads[n] = bit(args), lanes
                # The even row's padding supplies base - 4 at zero producer cost;
                # the odd row uses base. The R9 consumer receives its old pointer.
                ids[n] = out.select(bit(args), lanes[0], base)
        elif op == "load" and args[0] in new_loads:
            pred, lanes = new_loads[args[0]]
            lane = data[1]
            if n in live and lane not in (5, 6, 7):
                raise ValueError("unsupported old packet padding observer")
            ids[n] = (
                out.select(pred, lanes[lane - 4], lanes[lane])
                if lane in (5, 6, 7)
                else out.literal(0)
            )
        elif op == "constant":
            ids[n] = out.literal(src.constants[n])
        elif op == "load":
            ids[n] = out.term(op, vs, data)
        elif op == "select":
            ids[n] = out.select(*vs)
        else:
            ids[n] = out.arithmetic(op, vs)
    return out, [(ids[a], ids[b]) for a, b in stores], grants, ids


def price(src, stores, accesses, groups, count, mode):
    out, mapped_stores, grants, _ = rewrite(src, stores, groups[:count], mode)
    r = account(out, mapped_stores, accesses, 860, live_ins=grants)
    return {
        "window": r["strongest_windows"]["arithmetic"]["work"],
        "terms": r["terms"],
        "deficit": r["target_deficit"],
        "floor": r["lower_bound"],
    }


def transactions(midpoints, *, flexible=False):
    """Enumerate separate or D6-shared four-pointer bank routes within each cohort."""
    best = None
    for hs, hj, ds, dj in product(range(17), repeat=4):
        if hs + hj > 16 or ds + dj > 16:
            continue
        load = 1715 + hj - ds
        flow = 860 + 3 * hs + hj + 2 * ds
        store = 541 + 24 * hs + 40 * hj + 16 * ds + 32 * dj
        raw_saved = 16 * (hs + hj) + 8 * (ds + dj)
        if raw_saved < 209:
            continue
        arithmetic_setup = min(midpoints, raw_saved - 209) if flexible else midpoints
        flow += midpoints - arithmetic_setup
        saved = raw_saved - arithmetic_setup
        if load <= 1720 and store <= 1720 and saved >= 209:
            key = (flow, store, load, -saved, (hs, hj, ds, dj), arithmetic_setup)
            if best is None or key < best:
                best = key
    flow, store, load, negative_saved, arms, arithmetic_setup = best
    return {
        "flow": flow,
        "store": store,
        "load": load,
        "net_fma_lane_savings": -negative_saved,
        "arithmetic_setup": arithmetic_setup,
        "missing_high_separate_joint_then_dual_separate_joint": arms,
    }


def old_layout_capacity():
    # Five-field producer offsets from native_d5_five_fields.layout (PR 695).
    parent = [
        235 + 5 * (b >> 2) + (30 if b & 2 else 20) * (2 - (b & 1))
        for b in range(7, -1, -1)
    ]
    starts = [
        parent[r // 4] + (50 if h & 2 else -120) * (2 - (h & 1))
        for r in range(32)
        for h in [3 - r % 4]
    ]
    words = {s + lane for s in starts for lane in range(8)}
    return {
        "addressable_from_old_d5_reads": len(words),
        "required_distinct_seven_fields": 7 * len(starts),
    }


def run():
    data = source()
    measurements = {
        k: {
            mode: price(*data, k, mode)
            for mode in ("pair", "pair-free-high", "four-fields", "free-final")
        }
        for k in (0, 9, 13, 14, 16, 27, 32)
    }
    return {
        "canonical": measurements,
        "old_layout_capacity": old_layout_capacity(),
        "bank_fma_count_screen": {
            "free": transactions(0),
            "64-ALU": transactions(64),
            "64-flexible": transactions(64, flexible=True),
        },
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2, sort_keys=True))
