"""Check native raw-load exchanges while retaining their physical scratch and memory inputs."""

import argparse
from pathlib import Path
from copy import deepcopy
import hashlib
from scripts.research import native_d3_tree_compact as c
from replay import run, wire
import problem
from upstream.tests import frozen_problem


def check(code, orig, swap):
    moved = deepcopy(code)
    early, late = swap[0], orig[0]
    oldlate = list(orig[2])
    oldearly = list(swap[2])
    x = moved[early]["load"].index(oldearly)
    y = moved[late]["load"].index(oldlate)
    moved[early]["load"][x], moved[late]["load"][y] = oldlate, oldearly
    reverse = {(early, "load", orig[2]): orig, (late, "load", swap[2]): swap}
    new = c.Calendar(moved, 2048)

    def deps(ca, resolve):
        births = {0: (None, 0)}
        result = {}
        for k, (ws, rs) in ca.effects.items():
            for i, w in enumerate(ws):
                births[w] = (resolve.get(k, k), i)
        for k, (_, rs) in ca.effects.items():
            result[resolve.get(k, k)] = tuple(tuple(births[n] for n in bits) for _, bits in rs)
        return result

    a, b = deps(c.Calendar(code, 2048), {}), deps(new, reverse)
    bad = [(k, a[k], b[k]) for k in a if a[k] != b[k]]
    return moved, bad


def audit(path):
    code = c.read_pinned(path, c.KERNEL_SHA)["instrs"]
    cal = c.Calendar(code)
    orig = (74, "load", ("vload", 537, 821))
    owner = (52, "alu", ("+", 537, 850, 824))
    (token,) = cal.effects[owner][0]
    edits, why = cal.rehome({token: 1301})
    if why:
        raise ValueError(why)
    for (t, e, j), v in edits.items():
        code[t][e][j] = v
    print("edits", edits)
    for sl in code[69]["load"]:
        k = (69, "load", tuple(sl))
        moved, bad = check(code, orig, k)
        if bad:
            raise ValueError(bad[:1])
        for header in (7, 8):
            slab = header + 2047
            words = (16, 2047, 256, 10, header, slab, slab + 256, slab + 512)
            mem = [c.constant(v) for v in words[:header]] + [
                c.constant(0) if slab <= i < slab + 256 else c.Word(origin=i) for i in range(header, slab + 512)
            ]
            vals = {}
            for arm, tape in [("old", code), ("new", moved)]:
                m = mem.copy()
                scratch = [c.constant(0)] * 1536
                for t, b in enumerate(tape[:75]):
                    eff = c.bundle_effect(b, scratch, m, tick=t)
                    for s in b.get("load", ()):
                        if s in (sl, list(orig[2])) and t in (69, 74):
                            key = tuple(s)
                            addr = scratch[s[2]].const
                            vals[arm, key] = (addr, tuple(eff.scratch_writes[s[1] + i] for i in range(8)))
                    c.commit(eff, scratch, m)
            print(
                header,
                sl,
                "tree-relative",
                vals["old", tuple(sl)][0] - header,
                "inputs unchanged",
                all(vals["old", w] == vals["new", w] for w in (orig[2], tuple(sl))),
            )
            if any(vals["old", w] != vals["new", w] for w in (orig[2], tuple(sl))):
                raise ValueError("source memory words changed")
        print(
            hashlib.sha256(wire(moved)).hexdigest(),
            [run(model, moved, seed) for model in (problem, frozen_problem) for seed in (1, 67, 123, 9241)],
            flush=True,
        )


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("kernel", type=Path)
    audit(cli.parse_args().kernel)
