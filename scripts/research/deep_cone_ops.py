"""Per-depth op listing of one group's warm D5-D9 cone, on any frozen straight-line tape.

Uses the warm cone of scripts/research/public_d5_d9_cone.py (each depth d: the issues the
round-d hash heads of the group's 8 items need that the earlier depths and the stops do not
already pay). Prints, per depth, (engine, opcode) counts and each slot with its tick.

    uv run python -m scripts.research.deep_cone_ops TAPE.json --cycles N [--group 0] [--seed 123]
"""
from collections import Counter
import argparse
import json

from scripts.research.public_d5_d9_cone import trace
from scripts.research.record_layout_trace import labeller
from upstream.tests import frozen_problem as fp
import random


def operand_values(instrs, seed, ticks):
    """Pre-bundle scratch snapshots at the given ticks, and the word labeller of that input."""
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inputs)
    snaps = {}

    class M(fp.Machine):
        def step(self, instr, core):
            if self.cycle in ticks:
                snaps[self.cycle] = list(core.scratch)
            super().step(instr, core)

    m = M(mem, instrs, fp.DebugInfo({}))
    m.enable_pause = m.enable_debug = False
    m.run()
    return snaps, labeller(tree, mem[4])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tape")
    ap.add_argument("--cycles", type=int, required=True, help="the tape's cycle count (checked)")
    ap.add_argument("--group", type=int, default=0)
    ap.add_argument("--seed", type=int, default=123)
    ap.add_argument("--slots", action="store_true", help="also print every slot")
    ap.add_argument("--values", action="store_true",
                    help="with --slots: lane-0 operand values of vector slots, labelled (T/E/A/@)")
    a = ap.parse_args()
    data = json.load(open(a.tape))
    instrs = data["instrs"] if isinstance(data, dict) else data
    cap = {}
    trace(instrs, a.cycles, a.seed, group_costs=True, capture=cap)
    prefixes = cap["deep_warm_prefix"][a.group]
    snaps, label = ({}, None)
    if a.values:
        snaps, label = operand_values(instrs, a.seed, {t for p in prefixes for t, _, _ in p})
    seen = set()
    for depth, tokens in zip(range(5, 10), prefixes):
        new = sorted(tokens - seen)
        seen |= tokens
        counts = Counter()
        lines = []
        for tick, engine, idx in new:
            slot = instrs[tick][engine][idx] if engine in instrs[tick] and idx < len(instrs[tick][engine]) else None
            op = slot[0] if slot else "?"
            counts[(engine, op)] += 1
            extra = ""
            if label and slot and engine in ("valu", "flow") and slot[0] != "vbroadcast":
                sc = snaps[tick]
                extra = "   lane0: " + " ".join(f"{label(sc[x])[1]}:{sc[x]}" for x in slot[2:])
            lines.append(f"      t{tick:4d} {engine:5s} {slot}{extra}")
        print(f"D{depth}: " + ", ".join(f"{e}:{o} x{n}" for (e, o), n in sorted(counts.items())))
        if a.slots:
            print("\n".join(lines))


if __name__ == "__main__":
    main()
