"""Read-only reaching-def slice of first dispatch target in a public code image."""

import collections, json, sys

code = json.load(open(sys.argv[1]))["instrs"]
last = {}
nodes = []


def add(cyc, e, slot, lane, srcs):
    d = len(nodes)
    nodes.append((cyc, e, slot, lane, [(a, last.get(a)) for a in srcs]))
    return d


for cyc, b in enumerate(code[:773]):
    pending = {}
    for e, ss in b.items():
        for s in ss:
            op = s[0]
            a = s[1:]
            if e == "alu":
                pending[a[0]] = add(cyc, e, s, 0, a[1:])
            elif e == "valu":
                for lane in range(8):
                    src = [a[1]] if op == "vbroadcast" else [x + lane for x in a[1:]]
                    pending[a[0] + lane] = add(cyc, e, s, lane, src)
            elif e == "load":
                if op == "const":
                    pending[a[0]] = add(cyc, e, s, 0, [])
                elif op == "load":
                    pending[a[0]] = add(cyc, e, s, 0, [a[1]])
                elif op == "load_offset":
                    pending[a[0] + a[2]] = add(cyc, e, s, a[2], [a[1] + a[2]])
                elif op == "vload":
                    for lane in range(8):
                        pending[a[0] + lane] = add(cyc, e, s, lane, [a[1]])
            elif e == "flow":
                if op == "add_imm":
                    pending[a[0]] = add(cyc, e, s, 0, [a[1]])
                elif op == "select":
                    pending[a[0]] = add(cyc, e, s, 0, a[1:])
                elif op == "vselect":
                    for lane in range(8):
                        pending[a[0] + lane] = add(cyc, e, s, lane, [x + lane for x in a[1:]])
    last.update(pending)


def show(addr, depth):
    i = last.get(addr)
    seen = set()

    def rec(i, indent):
        if i is None:
            return
        if i in seen:
            return
        seen.add(i)
        cy, e, s, lane, srcs = nodes[i]
        print(" " * indent, cy, e, s, "lane", lane, "srcs", [a for a, _ in srcs])
        if indent < depth:
            for _, p in srcs:
                rec(p, indent + 1)

    rec(i, 0)


for addr in (800, 802, 801, 804, 799, 803, 805, 806, 1, 3, 2, 5, 0, 4, 6, 7):
    print("\nTARGET REG", addr)
    show(addr, 3)
