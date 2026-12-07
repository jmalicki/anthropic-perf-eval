"""Certify the live bank interval and the source-pointer identity for arbitrary input words."""

from scripts.research.frame_provenance import constant, Word, bundle_effect, commit
from verification.scratch_lane_demand import load_demand


def contracts(tape, metadata, graph, groups, header):
    slab = header + 2047
    hdr = [16, 2047, 256, 10, header, slab, slab + 256, slab + 512][:header]
    mem = [constant(v) for v in hdr] + [Word(origin=i) for i in range(header, slab + 512)]
    mem[slab : slab + 256] = [constant(0)] * 256
    scratch = [constant(0)] * 1536
    demand = load_demand(tape)
    refs = {h: line for h, line in groups.items() if h[0] in {i["high"] for i in metadata["groups"]}}
    source_packets = {p for line in refs.values() for p, *_ in line}
    triples = 0
    rows = set()
    writers = {}
    bank = set(range(header + 47, header + 55))
    active = set()
    source_reloads = {graph.version(h, graph.slots[h][-1]): h for h in refs}
    routed = 0
    restored = 0
    touched_padding = 0
    start = min(min(g["writes"]) for g in metadata["groups"])
    last = max(g["reload"] for g in metadata["groups"])
    for t, b in enumerate(tape):
        effects = bundle_effect(b, scratch, mem, tick=t)
        for j, op in enumerate(b.get("load", ())):
            if op[0] == "const":
                continue
            addr = scratch[op[2]].values
            assert addr is not None
            ref = (t, "load", j)
            if ref in source_packets:
                for a in addr:
                    left, right = mem[a + 3].const, mem[a + 4].const
                    assert left is not None and right is not None and (left - right) == 8
                    row, rem = divmod(left - slab - 8, 16)
                    assert rem == 0 and 0 <= row < 32
                    rows.add(row)
                    triples += 1
            if ref in source_reloads:
                h = source_reloads[ref]
                (a,) = addr
                for lane, (pack, store, word, _, _) in enumerate(refs[h]):
                    assert writers[a + lane] == {store} and graph.source(word, store[0]) == pack
                    assert graph.slots[store][0] == "store" and graph.slots[store][2] == word
                    routed += 1
            if t > start and active:
                if op[0] == "vload":
                    mask = demand.get((t, op[1]), 0)
                    if ref in source_packets:
                        mask |= 16
                    for a in addr:
                        for i in range(8):
                            if a + i in active:
                                assert not mask & (1 << i), (t, op, mask, a + i)
                                touched_padding += 1
                elif op[0] == "load":
                    assert not (addr & active)
                else:
                    raise ValueError(op)
        if t >= start:
            if t == start:
                active = bank.copy()
            if t <= last:
                assert not (effects.stores & active)
            else:
                restored += len(active & effects.definite)
                active -= effects.definite
        for j, op in enumerate(b.get("store", ())):
            addr = scratch[op[1]].values
            width = 8 if op[0] == "vstore" else 1
            possible = {a + i for a in addr for i in range(width)}
            for w in possible:
                version = {(t, "store", j)}
                if not all(a <= w < a + width for a in addr):
                    version.update(writers.get(w, {None}))
                writers[w] = version
        for j, op in enumerate(b.get("valu", ())):
            if (t, "valu", j) in refs:
                for i in range(8):
                    assert scratch[op[2] + i].values <= {0, 1}
                    assert scratch[op[3] + i].const == (1 << 32) - 8
        commit(effects, scratch, mem)
    assert not active and restored == 8
    assert routed == len(source_packets) == 8 * len(refs)
    return dict(
        header=header,
        groups=len(refs),
        source_packets=routed,
        finite_record_cases=triples,
        distinct_rows=len(rows),
        unobserved_padding_aliases=touched_padding,
        definitely_overwritten=restored,
    )
