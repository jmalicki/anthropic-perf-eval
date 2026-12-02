"""Small-instance search: is an index-order anchor chain over groups with different address
setups (g0: base+s0; g1: const with load/flow/alu; g2: shared const; g3+: own const load/flow)
ever optimum-raising?  Z3 Optimize on tiny random instances."""

import random
import sys
from z3 import Optimize, Int, Bool, If, And, Or, Not, Sum, Implies, sat

ENG = ["load", "flow", "alu", "valu", "store"]


def build(rng):
    caps = {"load": rng.choice([1, 2]), "flow": 1, "alu": rng.choice([1, 2]), "valu": rng.choice([1, 2]), "store": 1}
    G = rng.choice([3, 4, 5])
    ops = []  # (name, [ (engine, deps) alternatives ])

    def add(name, alts):
        ops.append((name, alts))
        return name

    base = add("base", [("load", [])])
    k1 = add("k1", [("load", []), ("flow", [])])
    k2 = add("k2", [("load", []), ("flow", [])])
    c16 = add("c16", [("load", []), ("flow", [])])
    add("c16_reader", [("alu", [c16, k1])])  # shared const read outside the groups
    n_extra = rng.randint(0, 3)
    for i in range(n_extra):  # unrelated contention
        add(f"x{i}", [(rng.choice(["load", "flow", "valu", "alu"]), [])])
    tmpl = [rng.choice(["valu", "valu", "alu", "load"]) for _ in range(rng.randint(1, 3))]
    anchors = []
    for g in range(G):
        if g == 0:
            addr = add(f"addr{g}", [("alu", [base])])
        elif g == 1:
            c = add(f"c{g}", [("load", []), ("flow", []), ("alu", [k1, k2])])
            addr = add(f"addr{g}", [("alu", [base, c])])
        elif g == 2:
            addr = add(f"addr{g}", [("alu", [base, c16])])
        else:
            c = add(f"c{g}", [("load", []), ("flow", [])])
            addr = add(f"addr{g}", [("alu", [base, c])])
        prev = add(f"vl{g}", [("load", [addr])])
        anchors.append(prev)
        for j, e in enumerate(tmpl):
            prev = add(f"t{g}_{j}", [(e, [prev])])
        add(f"st{g}", [("store", [prev])])
    return caps, ops, anchors, G


def solve(caps, ops, anchors, chain, H=24):
    o = Optimize()
    c, ch = {}, {}
    for name, alts in ops:
        c[name] = Int(f"c_{name}")
        o.add(c[name] >= 0, c[name] < H)
        ch[name] = Int(f"e_{name}")
        o.add(ch[name] >= 0, ch[name] < len(alts))
        for k, (_, deps) in enumerate(alts):
            for d in deps:
                o.add(Implies(ch[name] == k, c[name] >= c[d] + 1))
    for t in range(H):
        for e in ENG:
            u = [If(And(c[n] == t, ch[n] == k), 1, 0) for n, alts in ops for k, (ee, _) in enumerate(alts) if ee == e]
            if u:
                o.add(Sum(u) <= caps[e])
    M = Int("M")
    for n in c:
        o.add(M >= c[n] + 1)
    if chain:
        for a, b in zip(anchors, anchors[1:]):
            o.add(c[a] <= c[b])
    o.minimize(M)
    assert o.check() == sat
    return o.model()[M].as_long()


def main(n, seed0):
    worse = 0
    for s in range(seed0, seed0 + n):
        rng = random.Random(s)
        caps, ops, anchors, G = build(rng)
        free = solve(caps, ops, anchors, False)
        chained = solve(caps, ops, anchors, True)
        if chained > free:
            worse += 1
            print(f"seed {s}: G={G} caps={caps} free={free} chained={chained}  COUNTEREXAMPLE")
    print(f"{n} instances, {worse} where the index-order chain raised the optimum")


if __name__ == "__main__":
    main(int(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else 0)
