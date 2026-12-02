"""Where does a kernel get the C5-adjusted node word it XORs into the lazy hash state?

Runs a decoded kernel on the frozen simulator with per-word write provenance (scratch and
main memory), finds every executed XOR whose operands are (lazy state, node ^ C5) for a
lane and round of the reference walk, and walks the adjusted-node operand back through its
producers. Prints, per round, the histogram of producer chains (opcode/engine/"mem-init")
so the cost of producing node ^ C5 can be read off. Observation on one seed only.
"""

from collections import Counter, defaultdict
import argparse
import json
from pathlib import Path
import random

from upstream.tests import frozen_problem as fp

MASK = (1 << 32) - 1
C5 = fp.HASH_STAGES[5][1]


def walk(tree, inputs):
    """Expected (lazy, node^C5) and (true, node) XOR operand pairs per (round, lane)."""
    idx, val = list(inputs.indices), list(inputs.values)
    want = {}
    for r in range(inputs.rounds):
        for lane in range(len(idx)):
            node = tree.values[idx[lane]]
            want[(val[lane] ^ C5, node ^ C5)] = ("lazy^adj", r, lane)
            want[(val[lane], node)] = ("true^raw", r, lane)
            h = fp.myhash(val[lane] ^ node)
            idx[lane] = 2 * idx[lane] + 1 + (h & 1)
            if idx[lane] >= len(tree.values):
                idx[lane] = 0
            val[lane] = h
    return want


def run(kernel, seed, depth):
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inputs)
    want = walk(tree, inputs)
    events = []  # (desc, inputs:list[event id or None], value)
    sprov = {}  # scratch addr -> event id
    mprov = {}  # mem addr -> event id
    hits = []
    c5xors = []

    class M(fp.Machine):
        def step(self, instr, core):
            self._pend_s, self._pend_m = {}, {}
            super().step(instr, core)
            sprov.update(self._pend_s)
            mprov.update(self._pend_m)

        def _ev(self, desc, ins, value):
            events.append((desc, ins, value))
            return len(events) - 1

        def alu(self, core, op, dest, a1, a2, engine="alu"):
            x, y = core.scratch[a1], core.scratch[a2]
            super().alu(core, op, dest, a1, a2)
            e = self._ev((engine, op), [sprov.get(a1), sprov.get(a2)], self.scratch_write[dest])
            self._pend_s[dest] = e
            if op == "^" and C5 in (x, y):
                other = sprov.get(a2) if x == C5 else sprov.get(a1)
                c5xors.append((engine, other))
            if op == "^":
                for pair in ((x, y), (y, x)):
                    if pair in want:
                        kind, r, lane = want[pair]
                        node_ev = sprov.get(a2) if pair == (x, y) else sprov.get(a1)
                        hits.append((kind, r, lane, node_ev, engine))

        def valu(self, core, *slot):
            if slot[0] in ("vbroadcast", "multiply_add"):
                srcs = slot[2:]
                super().valu(core, *slot)
                for i in range(fp.VLEN):
                    ins = [sprov.get(s) if slot[0] == "vbroadcast" else sprov.get(s + i) for s in srcs]
                    self._pend_s[slot[1] + i] = self._ev(("valu", slot[0]), ins, self.scratch_write[slot[1] + i])
            else:
                op, dest, a1, a2 = slot
                for i in range(fp.VLEN):
                    self.alu(core, op, dest + i, a1 + i, a2 + i, engine="valu")

        def load(self, core, *slot):
            super().load(core, *slot)
            if slot[0] == "const":
                self._pend_s[slot[1]] = self._ev(("load", "const"), [], slot[2])
            elif slot[0] == "load":
                a = core.scratch[slot[2]]
                self._pend_s[slot[1]] = self._ev(("load", "load"), [mprov.get(a, ("mem", a))], self.mem[a])
            elif slot[0] == "vload":
                a = core.scratch[slot[2]]
                for i in range(fp.VLEN):
                    self._pend_s[slot[1] + i] = self._ev(
                        ("load", "vload"), [mprov.get(a + i, ("mem", a + i))], self.mem[a + i]
                    )
            else:
                o = slot[3]
                a = core.scratch[slot[2] + o]
                self._pend_s[slot[1] + o] = self._ev(("load", "load_offset"), [mprov.get(a, ("mem", a))], self.mem[a])

        def store(self, core, *slot):
            super().store(core, *slot)
            a = core.scratch[slot[1]]
            n = fp.VLEN if slot[0] == "vstore" else 1
            for i in range(n):
                self._pend_m[a + i] = self._ev(("store", slot[0]), [sprov.get(slot[2] + i)], core.scratch[slot[2] + i])

        def flow(self, core, *slot):
            super().flow(core, *slot)
            if slot[0] == "select":
                self._pend_s[slot[1]] = self._ev(
                    ("flow", "select"), [sprov.get(s) for s in slot[2:5]], self.scratch_write[slot[1]]
                )
            elif slot[0] == "vselect":
                for i in range(fp.VLEN):
                    self._pend_s[slot[1] + i] = self._ev(
                        ("flow", "vselect"), [sprov.get(s + i) for s in slot[2:5]], self.scratch_write[slot[1] + i]
                    )
            elif slot[0] == "add_imm":
                self._pend_s[slot[1]] = self._ev(("flow", "add_imm"), [sprov.get(slot[2])], self.scratch_write[slot[1]])

    m = M(mem, kernel, fp.DebugInfo({}))
    m.enable_pause = m.enable_debug = False
    m.run()

    def shape(ev, d):
        if ev is None:
            return "init"
        if isinstance(ev, tuple):
            return "mem0"
        desc, ins, value = events[ev]
        name = f"{desc[0]}:{desc[1]}"
        if value == C5:
            return name + "=C5"
        if d == 0 or not ins:
            return name
        return name + "(" + ",".join(shape(i, d - 1) for i in ins) + ")"

    table = defaultdict(Counter)
    for kind, r, lane, node_ev, engine in hits:
        table[(kind, r)][f"{engine} xor <- " + shape(node_ev, depth)] += 1
    levels = Counter()
    base = mem[4]
    for engine, o in c5xors:
        if o is not None and not isinstance(o, tuple):
            desc, ins, _ = events[o]
            if desc[0] == "load" and ins and isinstance(ins[0], tuple):
                levels[(ins[0][1] - base + 1).bit_length() - 1] += 1
    c5 = Counter(f"{engine} xor C5 with " + shape(o, 1) for engine, o in c5xors)
    return m.cycle, table, c5, levels


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("kernel", type=Path)
    ap.add_argument("--seed", type=int, default=123)
    ap.add_argument("--depth", type=int, default=3)
    ap.add_argument("--rounds", default="", help="comma list of rounds to print (default all)")
    a = ap.parse_args()
    data = json.loads(a.kernel.read_text())
    cycles, table, c5, levels = run(data["instrs"] if isinstance(data, dict) else data, a.seed, a.depth)
    keep = {int(x) for x in a.rounds.split(",") if x}
    print(f"cycles {cycles}")
    print(f"XOR lanes with a C5 operand: {sum(c5.values())}")
    print("   raw tree words XORed with C5, by tree level:", dict(sorted(levels.items())))
    for k, n in c5.most_common(12):
        print(f"   {n:5d}  {k}")
    for (kind, r), c in sorted(table.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        if keep and r not in keep:
            continue
        print(f"round {r} {kind}: {sum(c.values())} lanes")
        for s, n in c.most_common(6):
            print(f"   {n:4d}  {s}")
