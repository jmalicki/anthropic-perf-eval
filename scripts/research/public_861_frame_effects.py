"""Frame screen across a certified finite family of straight-line case epochs."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path

from scripts.research.public_861_endpoint_bound import (
    CERTIFICATE,
    certified_layers,
    scratch_access,
)

from scripts.research.frame_provenance import (
    N,
    TREE_START,
    Events,
    bundle_effect,
    commit,
    entry_state,
    merge,
    read_tape,
    runs,
    span,
    summarize,
)


def get_products(capture):
    kernel = json.loads(capture.read_bytes())
    code = kernel["instrs"]
    assert code == read_tape(capture, "861")
    layers = certified_layers(kernel, json.loads(CERTIFICATE.read_bytes()))
    return code, layers


def join_effects(options, scratch, memory):
    may_reads = set.union(*(event.reads for event in options))
    may_stores = set.union(*(event.stores for event in options))
    must_store = set.intersection(*(event.definite for event in options))
    memory_writes = {w: merge(event.memory_writes.get(w, memory[w]) for event in options) for w in may_stores}
    scratch_writes = {
        w: merge(event.scratch_writes.get(w, scratch[w]) for event in options)
        for w in set.union(*(set(event.scratch_writes) for event in options))
    }
    return Events(may_reads, may_stores, must_store, scratch_writes, memory_writes)


def analyze(code, layers, known_index=()):
    """Join at case ends, preserving each certified arm's internal read-from order."""
    scratch, memory = entry_state(known_index)
    result = []
    epoch = 0
    while epoch < len(layers):
        pcs = layers[epoch]
        if len(pcs) == 1:
            pc = pcs[0]
            assert code[pc]
            result.append(eff := bundle_effect(code[pc], scratch, memory, tick=(epoch, pc), allow_flow=True))
            commit(eff, scratch, memory)
            epoch += 1
            continue
        next_pcs = layers[epoch + 1]
        assert set(next_pcs) == {p + 1 for p in pcs}
        before_s, before_m = scratch, memory
        options_a, options_b, after = [], [], []
        for p in pcs:
            a = bundle_effect(code[p], before_s, before_m, tick=(epoch, p), allow_flow=True)
            branch_s, branch_m = before_s.copy(), before_m.copy()
            commit(a, branch_s, branch_m)
            b = bundle_effect(code[p + 1], branch_s, branch_m, tick=(epoch + 1, p + 1), allow_flow=True)
            options_a.append(a)
            options_b.append(b)
            after.append(
                Events(
                    a.reads | b.reads,
                    a.stores | b.stores,
                    a.definite | b.definite,
                    a.scratch_writes | b.scratch_writes,
                    a.memory_writes | b.memory_writes,
                )
            )
        result.append(join_effects(options_a, before_s, before_m))
        end = join_effects(after, before_s, before_m)
        # The second step effects carry the exact abstract join after both
        # steps. Its access sets still describe the second counted bundle.
        step_b = join_effects(options_b, before_s, before_m)
        result.append(Events(step_b.reads, step_b.stores, step_b.definite, end.scratch_writes, end.memory_writes))
        commit(end, scratch, memory)
        epoch += 2
    return result, scratch, memory


def calendar(code, layers):
    reads, writes, must_writes, occupied = [], [], [], []
    for pcs in layers:
        engine_use = defaultdict(int)
        effect = []
        for pc in pcs:
            for engine, slots in code[pc].items():
                engine_use[engine] = max(engine_use[engine], len(slots))
            steps = [scratch_access(engine, tuple(slot)) for engine, slots in code[pc].items() for slot in slots]
            effect.append((set.union(*(set(r) for r, w in steps)), set.union(*(set(w) for r, w in steps))))
        reads.append(set.union(*(r for r, w in effect)))
        writes.append(set.union(*(w for r, w in effect)))
        must_writes.append(set.intersection(*(w for r, w in effect)))
        occupied.append(dict(engine_use))
    live = [set() for _ in range(len(layers) + 1)]
    for k in reversed(range(len(layers))):
        live[k] = reads[k] | (live[k + 1] - must_writes[k])
    return reads, writes, live, occupied


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("capture", type=Path)
    args = parser.parse_args()
    code, layers = get_products(args.capture)
    events, s, m = analyze(code, layers)
    first, last, d, _, _, _ = summarize(events, s, m)
    r, w, _, used = calendar(code, layers)
    frozen = set(range(N)) - set.union(*r, *w)
    vacancies = {
        e: [(k, n - len(code[pcs[0]].get(e, ()))) for k, pcs in enumerate(layers) if n > len(code[pcs[0]].get(e, ()))]
        for e, n in (("load", 2), ("alu", 12), ("valu", 6), ("flow", 1))
    }
    print("resident", len(frozen), runs(frozen))
    print("load/compute vacancies", vacancies)
    print("protected first/last", Counter(first[a] for a in d), Counter(last[a] for a in d))
    print(
        "first free STORE in common late suffix",
        [(i, 2 - used[i].get("store", 0)) for i in range(805, len(layers)) if used[i].get("store", 0) < 2],
    )
    seen = set()
    s, m = entry_state()
    for i, e in enumerate(events):
        commit(e, s, m)
        seen |= e.definite
        if i + 1 not in (30, 85, 772, 773, 804, 805, 821, 824, 830, 835, 842, 849, 854, 857, 861):
            continue
        prot = seen & d - span(0, TREE_START)
        had = {v.origin for v in s if v.origin in prot}
        now = {v.origin for v in m if v.origin in prot}
        print(
            "epoch",
            i + 1,
            "dirty",
            len(prot),
            "raw/xor scratch",
            len(had),
            "memory",
            len(now),
            "union",
            len(had | now),
            "missing",
            len(prot - had - now),
        )


if __name__ == "__main__":
    main()
