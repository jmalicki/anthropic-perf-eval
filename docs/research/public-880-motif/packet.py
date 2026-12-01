"""Fold a single-predicate six-word packet into its producer addresses."""

import argparse
import hashlib
import json
from collections import defaultdict
from pathlib import Path

from optimize import decode, memory_addresses, overlaps


def transform(kernel):
    instrs = kernel["instrs"]
    source_digest = hashlib.sha256(
        json.dumps(instrs, separators=(",", ":")).encode()
    ).hexdigest()
    if (
        source_digest
        != "40df13783044d0d9f41c58cf749978663383cef8e956a02171d736581c64cfb4"
    ):
        raise ValueError(
            "This research adapter requires the pinned 880 instruction stream"
        )
    ops = decode(instrs)
    addrs = memory_addresses(instrs)
    prev = {}
    version = {}
    consumers = defaultdict(list)
    bytime = defaultdict(list)
    for o in ops:
        bytime[o.cycle].append(o)
    for bundle in bytime.values():
        for o in bundle:
            for w in o.reads:
                version[o.index, w] = prev.get(w)
                if w in prev:
                    consumers[prev[w], w].append(o)
        for o in bundle:
            for w in o.writes:
                prev[w] = o.index
    fixed = {}
    cohorts = []
    for o in ops:
        if o.index not in addrs:
            continue
        xs, width = addrs[o.index]
        if not xs or len(xs) != 1:
            continue
        x = next(iter(xs))
        if o.engine == "store":
            for w in range(x, x + width):
                fixed[w] = o
        elif o.slot[0] == "vload":
            defs = [fixed.get(w) for w in range(x, x + 8)]
            if all(d and d.slot[0] == "store" for d in defs):
                ps = [ops[version[d.index, d.slot[2]]] for d in defs]
                if all(p.slot[0] == "vload" for p in ps):
                    cohorts.append((o, x, defs, ps))
    pairs = []
    for j, (a, x, ds, ps) in enumerate(cohorts):
        if not all(d.slot[2] == p.slot[1] for d, p in zip(ds, ps)):
            continue
        for b, y, es, qs in cohorts[j + 1 :]:
            if [p.index for p in ps] != [q.index for q in qs] or not all(
                e.slot[2] == q.slot[1] + 1 for e, q in zip(es, qs)
            ):
                continue
            pairs.append((a, b, x, y, ds, es, ps))
    # Choose the pair feeding the last consumer; the candidate producer set is
    # discovered entirely from address and scratch word provenance.
    a, b, x, y, ds, es, ps = max(pairs, key=lambda v: max(v[0].cycle, v[1].cycle))
    selected = []
    gated = []
    guards = []
    constants = defaultdict(list)
    for lane, p in enumerate(ps):
        uses = [consumers[p.index, p.slot[1] + i] for i in range(8)]

        def live_reads(w, reads):
            result = []
            for q in reads:
                if q.slot[0] == "vselect":
                    affected = [
                        j for j in range(8) if any(base + j == w for base in q.slot[2:])
                    ]
                    if all(not consumers[q.index, q.slot[1] + j] for j in affected):
                        continue
                result.append(q)
            return result

        uses = [live_reads(p.slot[1] + i, us) for i, us in enumerate(uses)]
        assert (
            uses[0] == [ds[lane]]
            and uses[1] == [es[lane]]
            and not uses[6]
            and not uses[7]
        )
        assert len(uses[2]) == len(uses[5]) == 1 and uses[2] == uses[5]
        c = uses[2][0]
        assert c.slot[0] == "select" and c.slot[3:] == [p.slot[1] + 5, p.slot[1] + 2]
        selected.append(c)
        guards.append(c.slot[2])
        for delta, target in [(3, x + lane), (4, y + lane)]:
            assert len(uses[delta]) == 1
            st = uses[delta][0]
            assert (
                st.engine == "store"
                and st.slot[2] == p.slot[1] + delta
                and addrs[st.index] == (frozenset((0, target)), 1)
            )
            pr = ops[version[st.index, st.slot[1]]]
            if pr.slot[0] == "vselect":
                j = st.slot[1] - pr.slot[1]
                assert pr.slot[2] + j == c.slot[2]
                constants[pr.cycle].extend(
                    [(pr.slot[3] + j, target), (pr.slot[4] + j, 0)]
                )
            else:
                assert pr.slot[0] == "*" and c.slot[2] in pr.slot[2:]
                other = pr.slot[2] if c.slot[2] == pr.slot[3] else pr.slot[3]
                constants[pr.cycle].append((other, target))
            assert version[c.index, c.slot[2]] == version[pr.index, c.slot[2]]
            gated.append(st)
    assert guards == list(range(guards[0], guards[0] + 8))
    assert [p.slot[2] for p in ps] == list(range(ps[0].slot[2], ps[0].slot[2] + 8))
    mask = ops[version[selected[0].index, guards[0]]]
    assert mask.slot[0] == "&" and mask.slot[1] == guards[0]
    constants[mask.cycle].extend((mask.slot[3] + j, 1) for j in range(8))
    first = min(p.cycle for p in ps)
    assert mask.cycle < first

    def writer_before(w, t):
        return next(
            (o.index for o in reversed(ops) if o.cycle < t and w in o.writes), None
        )

    for lane, p in enumerate(ps):
        assert (
            writer_before(guards[lane], first)
            == version[selected[lane].index, guards[lane]]
        )
        assert writer_before(p.slot[2], first) == version[p.index, p.slot[2]]
        addr = addrs[p.index][0]
        assert addr and min(addr) >= 7 and max(addr) + 3 + 7 < 2054
        # No input table or new extra word may be modified between the original
        # and the shifted read by store movement in the witnessed baseline.
        targets = frozenset(v + i for v in addr for i in range(11))
        assert all(
            not overlaps(addrs[s.index], (targets, 1))
            for s in ops
            if s.engine == "store" and first <= s.cycle <= p.cycle
        )
    for bank, consumer, defs in ((x, a, ds), (y, b, es)):
        for lane, d in enumerate(defs):
            target = (frozenset([bank + lane]), 1)
            intervening = [
                o
                for o in ops
                if o.engine == "load"
                and o.index in addrs
                and d.cycle < o.cycle <= consumer.cycle
                and overlaps(addrs[o.index], target)
            ]
            assert intervening == [consumer]
            intermediate_stores = [
                o
                for o in ops
                if o.engine == "store"
                and d.cycle < o.cycle < consumer.cycle
                and overlaps(addrs[o.index], target)
            ]
            assert len(intermediate_stores) == 1 and intermediate_stores[0] in gated
    dummy = (frozenset([0]), 1)
    assert all(
        not overlaps(addrs[o.index], dummy)
        for o in ops
        if o.engine == "load"
        and o.index in addrs
        and o.cycle > min(q.cycle for q in gated)
    )
    touched = {w for o in ops for w in [*o.reads, *o.writes]}
    private = max(touched) + 1
    assert private + 16 <= 1536
    constant = private
    pointer = private + 8
    setup = []

    def observe(t, terms, regs):
        for w, v in constants[t]:
            assert terms.const_value(regs[w]) == v, (t, w, v)
        if setup or t > first or len(instrs[t].get("valu", [])) >= 6:
            return
        vals = [terms.const_value(r) for r in regs]
        # Use any two uniform known vectors whose sum is three.
        one = next((i for i in range(1529) if vals[i : i + 8] == [1] * 8), None)
        two = next((i for i in range(1529) if vals[i : i + 8] == [2] * 8), None)
        if one is not None and two is not None:
            setup.append((t, ["+", constant, one, two]))

    memory_addresses(instrs, observe)
    assert len(setup) == 1
    orig = [
        {e: [list(slot) for slot in ss] for e, ss in bundle.items()}
        for bundle in instrs
    ]

    def replace(o, slot):
        ss = orig[o.cycle][o.engine]
        if slot is None:
            ss.remove(o.slot)
        else:
            ss[ss.index(o.slot)] = slot

    all_gated = {s.index for s in gated}
    dead = set()
    for st in gated:
        pr = ops[version[st.index, st.slot[1]]]
        if all(
            all(q.index in all_gated for q in consumers[pr.index, w]) for w in pr.writes
        ):
            dead.add(pr.index)
    for i in sorted(all_gated | dead):
        replace(ops[i], None)
    for i, (p, c) in enumerate(zip(ps, selected)):
        replace(p, ["vload", p.slot[1], pointer + i])
        replace(c, ["select", c.slot[1], c.slot[2], p.slot[1] + 2, p.slot[1] + 2])
    t, slot = setup[0]
    orig[t].setdefault("valu", []).append(slot)
    # An explicit charged witness for the new address computation. The joint
    # scheduler may overlap it with original operations in the opened suffix.
    orig.insert(
        first, {"valu": [["multiply_add", pointer, guards[0], constant, ps[0].slot[2]]]}
    )
    print(
        "pair",
        x,
        y,
        "reads",
        a.cycle,
        b.cycle,
        "source",
        first,
        "setup",
        setup,
        "dropped",
        len(gated),
        len(dead),
        "mask",
        mask.cycle,
        flush=True,
    )
    return {**kernel, "instrs": orig}


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("source", type=Path)
    a.add_argument("out", type=Path)
    args = a.parse_args()
    args.out.write_text(json.dumps(transform(json.loads(args.source.read_text()))))
