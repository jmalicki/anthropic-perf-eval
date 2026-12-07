"""Discover the candidate D5 packet and the scalar store for each original P00 lane."""

from pathlib import Path
import sys
import random

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "r7-setup-closure"))
import study_setup as setup


def audit(tape, abi, seed):
    g = setup.Scratch(tape)
    sites, _, _ = setup.r7_cover(g)
    highs = {
        ref
        for ref in sites
        if g.slots[ref][0] == "multiply_add" and g.slots[g.version(ref, g.slots[ref][-1])][0] == "vload"
    }
    assert len(highs) == 16
    rng = random.Random(seed)
    tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
    inp = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
    image = abi.build_mem_image(tree, inp)
    loaded = {}
    writers = {}
    captures = {}
    for ref in highs:
        vload = g.version(ref, g.slots[ref][-1])
        captures[vload] = ref
    seen = {}

    class Trace(abi.Machine):
        def step(self, instr, core):
            for k, op in enumerate(instr.get("load", ())):
                if op[0] != "vload":
                    continue
                ref = self.cycle, "load", k
                addr = core.scratch[op[2]]
                loaded[ref] = (addr, self.mem[addr : addr + 8])
                if ref in captures:
                    seen[captures[ref]] = [writers[addr + i] for i in range(8)]
            for k, (op, addr, payload) in enumerate(instr.get("store", ())):
                ref = self.cycle, "store", k
                base = core.scratch[addr]
                for i in range(8 if op == "vstore" else 1):
                    writers[base + i] = (ref, payload + i, base + i)
            super().step(instr, core)

    Trace(image, tape, abi.DebugInfo({})).run()
    out = {}
    for ref, entries in sorted(seen.items()):
        result = []
        for store, word, addr in entries:
            packet = g.source(word, store[0])
            sl = g.slots[packet]
            assert sl[0] == "vload" and sl[1] + 3 == word
            p00 = loaded[packet][1][3]
            p10 = loaded[packet][1][4]
            assert p10 == p00 - 8
            other = word + 1
            death = min((w[0] for w in g.writers[other] if w[0] > packet[0]), default=len(tape))
            result.append([packet, store, word, death, addr - image[4]])
        out[ref] = result
    return g, out
