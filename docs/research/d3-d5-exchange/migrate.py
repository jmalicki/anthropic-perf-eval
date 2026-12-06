"""Relocate D3/D5 producers and gathers by one common typed displacement."""

from collections import Counter, defaultdict
from copy import deepcopy
from pathlib import Path
import random
import json
from inspect_scope import base, d3, d5, stores3, stores5, g, s, data, final, footprint
import sparse_splats as z
from scripts.research.frame_provenance import Word, constant, bundle_effect, commit

SHIFT = 2047 - 15
PARK = 8192
STORE = stores3 | stores5
profile = dict(s.profiles)
offsets = {r: next(iter(profile[7][r])) - 7 - 15 for r in STORE}
assert len(set(offsets.values())) == 29 and all(x in range(0, 512, 8) for x in offsets.values())


def backed():
    saved = s.anchor
    try:
        s.anchor = PARK
        return z.compose(s.executable, 3, 57)
    finally:
        s.anchor = saved


def symbolic(code, h, observe):
    slab = h + 2047
    hdr = [16, 2047, 256, 10, h, slab, slab + 256, slab + 512][:h]
    initial = [constant(x) for x in hdr] + [Word(origin=i) for i in range(h, PARK + 520)]
    mem = initial.copy()
    mem[slab : slab + 256] = [constant(0)] * 256
    sc = [constant(0)] * 1536
    for t, b in enumerate(code):
        observe(t, sc, mem)
        commit(bundle_effect(b, sc, mem, tick=t), sc, mem)
    assert mem[:slab] == initial[:slab] and mem[slab + 512 : PARK] == initial[slab + 512 : PARK]
    return mem


def rewrite(code, dates, scalar=True):
    changed = deepcopy(code)
    cand = {r: set(range(1536)) for r in STORE}
    idx = defaultdict(list)
    for r in STORE:
        idx[dates[r[0]]].append(r)
    values = {}
    for h in profile:

        def observe(t, sc, mem):
            if t in idx:
                values[h, t] = [v.const for v in sc]
                available = defaultdict(set)
                for w, v in enumerate(sc):
                    if v.const is not None:
                        available[v.const].add(w)
                for r in idx[t]:
                    cand[r] &= available[h + 2047 + offsets[r]]

        symbolic(code, h, observe)
    # The two splat source words have exactly the D3 pointer selects as their full fanout.
    roots = {g.source(g.slots[r][2], r[0]) for r in d3}
    selects = {g.source(g.slots[r][-1], r[0]) for r in roots}
    arms = {g.source(w, r[0]) for r in selects for w in g.slots[r][-2:]}
    leaves = {g.source(g.slots[r][-1], r[0]) for r in arms}
    assert len(roots) == len(selects) == 64 and len(arms) == len(leaves) == 2
    assert all(g.uses[r] <= selects for r in arms) and all(g.uses[r] <= arms for r in leaves)
    for r in leaves:
        op = g.slots[r]
        assert op[0] == "add_imm" and op[-1] in (235, 240)
        target = changed[dates[r[0]]]["flow"]
        target[target.index(op)] = [*op[:-1], op[-1] + SHIFT]
    future = base.src.Scratch(code)
    amended = {
        (dates[r[0]], r[1], changed[dates[r[0]]][r[1]].index([*g.slots[r][:-1], g.slots[r][-1] + SHIFT]))
        for r in leaves
    }
    unsafe = set(amended)
    for ref in future.slots:
        if any(q in unsafe for q in future.read[ref]):
            unsafe.add(ref)
    before = defaultdict(list)
    adds = 0
    flows = 0
    missing = [r for r in STORE if not cand[r]]
    first_date = min(dates[r[0]] for r in missing)
    last_date = max(dates[r[0]] for r in missing)
    forbidden = {w for ws in cand.values() for w in ws}
    if scalar:
        shift_reg = next(
            w
            for w in range(1536)
            if w not in forbidden
            and not any(first_date <= q[0] <= last_date for q in future.writers[w])
            and not any(u[0] >= first_date for u in future.edges[w, future.source(w, first_date)])
        )
        forbidden.add(shift_reg)
        pairs = {
            (a, b): w
            for w, (a, b) in enumerate(zip(values[7, first_date], values[8, first_date]))
            if a is not None and b is not None and future.source(w, first_date) not in unsafe
        }
        proof = next(
            (
                (w, pairs[diff])
                for (a, b), w in pairs.items()
                if (diff := ((a - SHIFT) & 0xFFFFFFFF, (b - SHIFT) & 0xFFFFFFFF)) in pairs
            ),
            None,
        )
        if proof is None:
            before[first_date].append(dict(flow=[["add_imm", shift_reg, pairs[0, 0], SHIFT]]))
            flows += 1
        else:
            before[first_date].append(dict(alu=[["-", shift_reg, *proof]]))
            adds += 1
    for t, refs in sorted(idx.items()):
        used = forbidden.copy()
        for r in sorted(refs):
            slot = g.slots[r]
            at = changed[t]["store"]
            i = at.index(slot)
            if cand[r]:
                address = min(cand[r])
            else:
                address = next(
                    w
                    for w in range(1536)
                    if w not in used and not any(u[0] >= t for u in future.edges[w, future.source(w, t)])
                )
                if scalar:
                    before[t].append(dict(alu=[["+", address, slot[1], shift_reg]]))
                    adds += 1
                else:
                    before[t].append(dict(flow=[["add_imm", address, slot[1], SHIFT]]))
                    flows += 1
            used.add(address)
            at[i] = [slot[0], address, slot[2]]
    original_live, _ = base.frame_cover(data, final, footprint, set())
    moved_live, _ = base.frame_cover(data, final, footprint | {r: set() for r in STORE}, set())
    retired = {r for r, _ in original_live} - {r for r, _ in moved_live}
    assert len(retired) == 29 and all(g.slots[r][0] == "vstore" for r in retired)
    for r in retired:
        changed[dates[r[0]]]["store"].remove(g.slots[r])
    result = []
    newdates = {}
    for t, b in enumerate(changed):
        result.extend(before[t])
        newdates[t] = len(result)
        result.append(b)
    return (
        result,
        {t: newdates[d] for t, d in dates.items()},
        dict(
            typed_shift=SHIFT,
            existing_store_operands=sum(bool(x) for x in cand.values()),
            added_flow=flows,
            added_alu=adds,
            removed_restore_vstores=len(retired),
            missing_offsets=sorted(offsets[r] for r in STORE if not cand[r]),
        ),
    )


def check(orig, changed, old_dates, new_dates):
    report = []
    for h in profile:
        accesses = {r: None for r in d3 | d5}
        addresses = {}
        by = defaultdict(list)
        for r in accesses:
            by[old_dates[r[0]]].append(r)

        def observe(t, sc, mem):
            for r in by.get(t, ()):
                ptr = g.slots[r][2]
                possible = sc[ptr].values
                demand = range(5 if r in d5 else 3)
                assert possible and len(possible) == (32 if r in d5 else 8)
                addresses[r] = {a: tuple(mem[a + i] for i in demand) for a in possible}

        symbolic(orig, h, observe)
        by = defaultdict(list)
        for r in accesses:
            by[new_dates[r[0]]].append(r)
        checked = Counter()

        def verify(t, sc, mem):
            for r in by.get(t, ()):
                domain = sc[g.slots[r][2]].values
                assert domain == {a + SHIFT for a in addresses[r]}
                for a, items in addresses[r].items():
                    for i, v in enumerate(items):
                        actual = mem[a + SHIFT + i]
                        assert (v.origin is not None or v.const is not None) and v == actual, (h, r, a, i, v, actual)
                    checked["d5" if r in d5 else "d3"] += 1

        symbolic(changed, h, verify)
        report.append(dict(header=h, verified=dict(checked)))
    return report


def replay(code, abi, seed):
    rnd = random.Random(seed)
    tree = abi.Tree(10, [rnd.randrange(1 << 30) for _ in range(2047)])
    inp = abi.Input([0] * 256, [rnd.randrange(1 << 30) for _ in range(256)], 16)
    im = abi.build_mem_image(tree, inp)
    expected = list(im)
    for _ in abi.reference_kernel2(expected):
        pass
    padded = im + [0] * max(0, PARK + 520 - len(im))
    m = abi.Machine(padded, code, abi.DebugInfo({}))
    m.enable_debug = m.enable_pause = False
    m.run()
    assert m.mem[: im[5]] == im[: im[5]] and m.mem[im[6] : im[6] + 256] == expected[im[6] : im[6] + 256]
    assert m.mem[im[6] + 256 : PARK] == padded[im[6] + 256 : PARK]
    return m.cycle


if __name__ == "__main__":
    import argparse

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument(
        "--flow", action="store_true", help="Use 14 immediate FLOW addresses instead of 15 scalar ALU slots."
    )
    cli.add_argument("--write-tape", type=Path, help="Write the diagnostic requiring the isolated D7 test bank.")
    args = cli.parse_args()
    orig, dates = backed()
    transformed, new_dates, metrics = rewrite(orig, dates, scalar=not args.flow)

    def cost(code):
        return {e: sum(len(b.get(e, ())) for b in code) for e in ("alu", "valu", "load", "flow", "store")}

    assert all(len(v) <= s.problem.SLOT_LIMITS[e] for bundle in transformed for e, v in bundle.items())
    if args.write_tape:
        with args.write_tape.open("x") as out:
            json.dump(transformed, out, separators=(",", ":"))
    print(
        json.dumps(
            dict(
                source_cycles=len(orig),
                source_sha256=base.src.digest(orig),
                changed_sha256=base.src.digest(transformed),
                metrics=metrics,
                old=cost(orig),
                new=cost(transformed),
                static=check(orig, transformed, dates, new_dates),
                replays={
                    abi.__name__: {seed: replay(transformed, abi, seed) for seed in (1, 67, 123, 9241)}
                    for abi in (s.problem, s.frozen_problem)
                },
            ),
            sort_keys=True,
            indent=2,
        )
    )
