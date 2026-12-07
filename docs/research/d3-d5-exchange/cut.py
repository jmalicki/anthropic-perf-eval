"""Run the first D3-through-D5 dependency cut on the two unchanged native memory images."""

from collections import defaultdict
import json
import random
from unittest.mock import patch
from migrate import base, backed, d3, d5, g, rewrite, s, symbolic, z
from scripts.research.frame_provenance import bundle_effect, commit, constant, Word


def addressed(code):
    profiles = []
    for h in (7, 8):
        rows = {}

        def observe(t, sc, mem):
            for e, k in (("store", 1), ("load", 2)):
                for j, op in enumerate(code[t].get(e, ())):
                    if op[0] != "const":
                        p = sc[op[k]].values
                        assert p
                        rows[t, e, j] = set(p)

        symbolic(code, h, observe)
        profiles.append((h, rows))
    return profiles


def real_cut(moved):
    original, d = backed()
    if moved:
        code, dates, _ = rewrite(original, d, scalar=False)
    else:
        code, dates = original, d
    targets = {}
    for r in sorted(d5):
        op = g.slots[r]
        t = dates[r[0]]
        targets[t, "load", code[t]["load"].index(op)] = r
    assert len(targets) == 256
    profiles = addressed(code)
    graph = base.src.Scratch(code)
    with patch.multiple(base, tape=code, graph=graph, pred=set()):
        data, final, footprint = base.merge_profiles(profiles)
        roots = {(r, i) for r in targets for i in range(5)}
        while True:
            cover = base.live_cover(data, roots, set())
            keep = {r for r, _ in cover}
            restore = {edge for r in keep for addr in footprint.get(r, set()) for edge in final[addr]}
            if not restore - roots:
                break
            roots.update(restore)
    for h, p in profiles:
        assert all(
            max(p[r]) + (8 if graph.slots[r][0].startswith("v") else 1) <= h + 2047 + 512 for r in keep if r in p
        )
    # Replace parked D7 pointer literals by their same-issue legal dual-ABI recipe. They are
    # output data on this cut. The D7 staging writes and reads are absent by the check above.
    legal, legal_dates = z.compose(s.executable, 3, 57)
    assert legal_dates == d
    translations = {}
    for t, (old, new) in enumerate(zip(original, legal)):
        for e in old:
            assert len(old[e]) == len(new[e])
            for a, b in zip(old[e], new[e]):
                if a != b:
                    assert a[0] == b[0] in ("const", "add_imm") and a[:-1] == b[:-1]
                    translations[tuple(a)] = b
    sliced = []
    cut_dates = {}
    for t, b in enumerate(code):
        new = {}
        cut_dates[t] = len(sliced)
        for e, ops in b.items():
            out = []
            for i, op in enumerate(ops):
                ref = t, e, i
                if ref not in keep:
                    continue
                out.append(translations.get(tuple(op), op))
            if out:
                new[e] = out
        if new:
            sliced.append(new)
    original_to_cut = {}
    for tr in d3 | d5:
        op = g.slots[tr]
        at = dates[tr[0]]
        if op not in code[at].get("load", []):
            continue
        r = at, "load", code[at]["load"].index(op)
        if r in keep:
            original_to_cut[tr] = cut_dates[at]
    return sliced, original_to_cut, legal, legal_dates


def verify_cut(sliced, newdates, legal, olddates, shift):
    rows = []
    for h in (7, 8):
        expected = {}
        outputs = defaultdict(list)
        for r in newdates:
            outputs[olddates[r[0]]].append(r)

        def snapshot(t, sc, mem):
            for r in outputs[t]:
                count = 5 if r in d5 else 3
                expected[r] = {a: tuple(mem[a + i] for i in range(count)) for a in sc[g.slots[r][2]].values}

        symbolic(legal, h, snapshot)
        outputs = defaultdict(list)
        for r, t in newdates.items():
            outputs[t].append(r)
        count = 0
        slab = h + 2047
        hdr = [16, 2047, 256, 10, h, slab, slab + 256, slab + 512][:h]
        initial = [constant(v) for v in hdr] + [Word(origin=i) for i in range(h, slab + 512)]
        mem = initial.copy()
        mem[slab : slab + 256] = [constant(0)] * 256
        sc = [constant(0)] * 1536
        for t, b in enumerate(sliced):
            for r in outputs[t]:
                possible = sc[g.slots[r][2]].values
                assert possible == {a + shift for a in expected[r]}
                for a, words in expected[r].items():
                    assert all(
                        (v.const is not None or v.origin is not None) and v == mem[a + shift + i]
                        for i, v in enumerate(words)
                    ), (h, t, r, a)
                    count += 1
            commit(bundle_effect(b, sc, mem, tick=t), sc, mem)
        assert mem[:slab] == initial[:slab]
        rows.append(dict(header=h, cases=count, d3=len(d3 & newdates.keys()), d5=len(d5 & newdates.keys())))
    return rows


def report(moved, out):
    code, dates, legal, old = real_cut(moved)
    checked = verify_cut(code, dates, legal, old, 2032 if moved else 0)
    for abi in (s.problem, s.frozen_problem):
        for seed in (1, 67, 123, 9241):
            rng = random.Random(seed)
            tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
            inp = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
            im = abi.build_mem_image(tree, inp)
            m = abi.Machine(im, code, abi.DebugInfo({}))
            m.run()
            assert m.mem[: im[5]] == im[: im[5]] and m.mem[im[6] + 256 :] == im[im[6] + 256 :]
    if out:
        with out.open("x") as f:
            json.dump(code, f, separators=(",", ":"))
    return dict(sha256=base.src.digest(code), cycles=len(code), issues=base.src.count(code), checked=checked)


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-moved", type=Path)
    args = parser.parse_args()
    print(json.dumps(dict(original=report(False, None), moved=report(True, args.write_moved)), indent=2))
