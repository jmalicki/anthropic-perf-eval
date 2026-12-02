"""Classify every word a frozen tape loads and stores, to read off its tree record layout.

Each 32-bit word is labelled against the sampled input: ``T{d}.{k}`` (raw tree node, depth d,
position k), ``E{d}.{k}`` (that node ^ C5), ``A{d}.{k}`` (the absolute memory address of that
node in the tree), ``@{n}`` (an address n outside the tree: a pointer into a record table),
``c{n}`` (another small value), ``?`` (unclassified). Loads are grouped by the tree depths
of the words they return and by cycle window; for each group the script prints the word
pattern (one label class per lane), the load kind, and which instruction stored each word
(cycle, kind, and the label of the stored value). Observation on one input, not a proof.

    uv run python -m scripts.research.record_layout_trace TAPE.json [--seed 123] [--depths 5-10]
"""
from collections import Counter, defaultdict
import argparse
import json
import random

from upstream.tests import frozen_problem as fp

C5 = fp.HASH_STAGES[5][1]


def labeller(tree, base):
    raw, enc = {}, {}
    for j, v in enumerate(tree.values):
        d = (j + 1).bit_length() - 1
        raw.setdefault(v, (d, j - (2 ** d - 1)))
        enc.setdefault(v ^ C5, (d, j - (2 ** d - 1)))
    n = len(tree.values)

    def label(v):
        if v in raw:
            d, k = raw[v]
            return f"T{d}", f"T{d}.{k}"
        if v in enc:
            d, k = enc[v]
            return f"E{d}", f"E{d}.{k}"
        if base <= v < base + n:
            j = v - base
            d = (j + 1).bit_length() - 1
            return f"A{d}", f"A{d}.{j - (2 ** d - 1)}"
        if v < 1 << 16:
            return "@", f"@{v}"
        return "?", "?"
    return label


def run(tape, seed):
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inputs)
    base = mem[4]
    label = labeller(tree, base)
    writer = {}  # mem addr -> (cycle, kind, label)
    loads = []

    class M(fp.Machine):
        def load(self, core, *slot):
            if slot[0] == "vload":
                a = core.scratch[slot[2]]
                words = [(a + i, self.mem[a + i]) for i in range(8)]
            elif slot[0] == "load":
                a = core.scratch[slot[2]]
                words = [(a, self.mem[a])]
            elif slot[0] == "load_offset":
                a = core.scratch[slot[2] + slot[3]]
                words = [(a, self.mem[a])]
            else:
                words = []
            if words:
                loads.append((self.cycle, slot[0], words[0][0],
                              [(label(v), writer.get(addr)) for addr, v in words]))
            super().load(core, *slot)

        def store(self, core, *slot):
            a = core.scratch[slot[1]]
            n = 8 if slot[0] == "vstore" else 1
            for i in range(n):
                writer[a + i] = (self.cycle, slot[0], label(core.scratch[slot[2] + i])[1])
            super().store(core, *slot)

    m = M(mem, tape, fp.DebugInfo({}))
    m.enable_pause = m.enable_debug = False
    m.run()
    return m.cycle, base, loads


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tape")
    ap.add_argument("--seed", type=int, default=123)
    ap.add_argument("--depths", default="3-10")
    ap.add_argument("--examples", type=int, default=2)
    a = ap.parse_args()
    lo, hi = map(int, a.depths.split("-"))
    tape = json.load(open(a.tape))
    tape = tape["instrs"] if isinstance(tape, dict) else tape
    cycles, base, loads = run(tape, a.seed)
    print(f"cycles {cycles}, tree base {base}")
    groups = defaultdict(list)
    for cyc, kind, addr, words in loads:
        classes = [w[0][0] for w in words]
        depths = sorted({int(c[1:]) for c in classes if c[0] in "TEA" and c[1:].isdigit()})
        if not depths or not any(lo <= d <= hi for d in depths):
            continue
        region = "tree" if base <= addr < base + 2047 else ("pre-tree" if addr < base else "post-tree")
        stored = "stored" if any(w[1] for w in words) else "original"
        key = (kind, region, stored, tuple(classes))
        groups[key].append((cyc, addr, words))
    for key, items in sorted(groups.items(), key=lambda kv: (min(c for c, _, _ in kv[1]))):
        kind, region, stored, classes = key
        cyc = [c for c, _, _ in items]
        print(f"\n{len(items):4d} x {kind:5s} {region:9s} {stored:8s} cycles {min(cyc)}-{max(cyc)}  pattern {' '.join(classes)}")
        for c, addr, words in items[:a.examples]:
            parts = []
            for (cls, lab), wr in words:
                parts.append(lab + (f"<-{wr[1]}@{wr[0]}:{wr[2]}" if wr else ""))
            print(f"       c{c} addr {addr}: " + "  ".join(parts))


if __name__ == "__main__":
    main()
