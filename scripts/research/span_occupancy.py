"""Time-window occupancy of a memory span (default: Indices + Values, the 512 disposable words).

A word is occupied from the tick a version is written (or tick 0 for the input image) to the
last tick that version is read; a version never read occupies nothing after its write tick
except under --keep-dead. Final Values stores are reported separately (they are the output).
Prints occupied words per window of W cycles and the words that are free for the whole of
each round-sized window, so leases (record tables, banks, routes, staged constants) can be
reasoned about jointly. Observation on sampled inputs.

    uv run python -m scripts.research.span_occupancy TAPE.json [--lo 2054 --hi 2566] [--window 50]
"""
import argparse
import json
import random
from collections import defaultdict

from upstream.tests import frozen_problem as fp


def intervals(instrs, seed, lo, hi):
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inputs)
    version_start = {a: 0 for a in range(lo, hi)}
    last_read = {}
    spans = defaultdict(list)  # word -> [(start, end, kind)]
    kind = {a: "input" for a in range(lo, hi)}

    class M(fp.Machine):
        def step(self, instr, core):
            t = self.cycle
            for eng, slots in instr.items():
                for slot in slots:
                    if eng == "load" and slot[0] in ("vload", "load", "load_offset"):
                        off = slot[3] if slot[0] == "load_offset" else 0
                        base = core.scratch[slot[2] + off]
                        for k in range(8 if slot[0] == "vload" else 1):
                            if lo <= base + k < hi:
                                last_read[base + k] = t
            writes = []
            for eng, slots in instr.items():
                if eng == "store":
                    for slot in slots:
                        base = core.scratch[slot[1]]
                        for k in range(8 if slot[0] == "vstore" else 1):
                            if lo <= base + k < hi:
                                writes.append(base + k)
            for a in writes:
                if a in last_read and last_read[a] >= version_start[a]:
                    spans[a].append((version_start[a], last_read[a] + 1, kind[a]))
                version_start[a] = t
                kind[a] = "stored"
                last_read.pop(a, None)
            super().step(instr, core)

    m = M(mem, instrs, fp.DebugInfo({}))
    m.enable_pause = m.enable_debug = False
    m.run()
    for a in range(lo, hi):
        if a in last_read and last_read[a] >= version_start[a]:
            spans[a].append((version_start[a], last_read[a] + 1, kind[a]))
    return m.cycle, spans


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tape")
    ap.add_argument("--lo", type=int, default=2054)
    ap.add_argument("--hi", type=int, default=2566)
    ap.add_argument("--window", type=int, default=50)
    ap.add_argument("--seeds", type=int, nargs="+", default=[123, 9241])
    a = ap.parse_args()
    data = json.load(open(a.tape))
    instrs = data["instrs"] if isinstance(data, dict) else data
    busy = defaultdict(set)  # window -> occupied words (union over seeds)
    cycles = 0
    for seed in a.seeds:
        cycles, spans = intervals(instrs, seed, a.lo, a.hi)
        for w, ivs in spans.items():
            for s, e, _ in ivs:
                for win in range(s // a.window, (e - 1) // a.window + 1):
                    busy[win].add(w)
    n = a.hi - a.lo
    print(f"cycles {cycles}; span [{a.lo}, {a.hi}) = {n} words; occupied = some version written or input "
          f"still to be read in the window (union over seeds {a.seeds})")
    print("| Cycles | Occupied | Free | Occupied Indices | Occupied Values |")
    print("|---|---:|---:|---:|---:|")
    for win in range(cycles // a.window + 1):
        occ = busy[win]
        idx = sum(1 for w in occ if w < 2310)
        print(f"| {win * a.window}-{min(cycles, (win + 1) * a.window) - 1} | {len(occ)} | {n - len(occ)} | {idx} | {len(occ) - idx} |")


if __name__ == "__main__":
    main()
