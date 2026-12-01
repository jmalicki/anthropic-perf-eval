"""NW-A fragment: one group's packet consumer (round r-1 root XOR, round r child select + XOR).

Four programs on one interface, each executed and checked, each retimed exactly by CP-SAT on its
own fixed-placement op graph (scripts/research/reduced_exact.py):

- ``native-today``: the slice of the graded 895 tape (pack-XOR: both arms XORed, one vselect);
- ``880-form`` / ``864-form``: the slice of the public tape (overlapping parity loads, two
  vselects on shifted views, one XOR per lane);
- ``native-rewrite``: the same overlap form written from scratch on our child-first record layout
  (``[child0, child1, root]``), with our own scratch placement. No compiler emits it yet.

Interface (per lane i of the group): live-ins P[i] (record address), S[i] (round r-1 state),
T[i] (round r state, i.e. the round r-1 hash output), B[i] (branch bit as the select condition);
outputs X[i] = S[i] ^ root(P[i]) and Y[i] = T[i] ^ child(P[i], B[i]), the round r hash input. The
record layout and the placement of live-ins and outputs belong to each lowering. All live-ins are
ready at entry: the fragment measures the consumer's own issue cost and latency, not its overlap
with the hash.

Checks. Tape slices: every operation of the extracted fragment, run alone from the live-in values
and memory of the full run, writes exactly what it wrote in the full run (seed 123), so the
endpoint values are the hash inputs that public_hash_trace matched; the CP-SAT retimed fragment
then writes the same values as the original order on the real live-ins and on ``cases``
perturbations of every non-pointer live-in. Synthetic rewrite: the retimed program equals the
semantic formulas on ``cases`` random tables, pointers, states and bits.
"""

from __future__ import annotations

from collections import defaultdict
import json
from pathlib import Path
import random

from scripts.inspect_schedule import slot_effects
from scripts.research.child_select_consumer import Trace, instance
from upstream.tests import frozen_problem as fp

# reduced_exact imports OR-Tools at module level: import it lazily (OR-Tools must not load in a
# process that also loads scheduler_rs, e.g. the main pytest process).
FULL = {k: fp.SLOT_LIMITS[k] for k in ("alu", "valu", "load", "store", "flow")}
HALF = {k: max(1, v // 2) for k, v in FULL.items()}


def _reduced_exact():
    from scripts.research import reduced_exact

    return reduced_exact


# ============================================================================
# Running bundles while recording what every slot wrote
# ============================================================================


class Recorder(fp.Machine):
    """Frozen machine that records, per executed slot (bundle index, engine, slot index), the
    words it wrote and the scratch values it read (before the bundle commits)."""

    def __init__(self, mem, program, scratch=None, want=None):
        super().__init__(mem, program, fp.DebugInfo({}))
        self.enable_pause = self.enable_debug = False
        if scratch is not None:
            self.cores[0].scratch[:] = scratch
        self.want = want  # set of bundle indices to record, or None for all
        self.writes: dict[tuple, dict[int, int]] = {}
        self.reads: dict[tuple, dict[int, int]] = {}
        self.mem_at: dict[int, list[int]] = {}

    def step(self, instr, core):
        pc = core.pc - 1
        if self.want is not None and pc not in self.want:
            return super().step(instr, core)
        self.mem_at.setdefault(pc, list(self.mem))
        engine_fns = {"alu": self.alu, "valu": self.valu, "load": self.load, "store": self.store, "flow": self.flow}
        self.scratch_write, self.mem_write = {}, {}
        for name, slots in instr.items():
            if name == "debug":
                continue
            for si, slot in enumerate(slots):
                before = dict(self.scratch_write)
                _, reads = slot_effects(name, slot)
                self.reads[(pc, name, si)] = {w: core.scratch[w] for a, n in reads for w in range(a, a + n)}
                engine_fns[name](core, *slot)
                self.writes[(pc, name, si)] = {w: v for w, v in self.scratch_write.items() if w not in before}
        for addr, val in self.scratch_write.items():
            core.scratch[addr] = val
        for addr, val in self.mem_write.items():
            self.mem[addr] = val
        del self.scratch_write, self.mem_write


def run_bundles(bundles, mem, scratch):
    m = Recorder(mem, bundles, scratch)
    m.run()
    return m


# ============================================================================
# Tape slices
# ============================================================================


def tape_fragment(path: Path, rnd: int, group: int, seed: int = 123):
    """Extract the consumer slice of (round, group) from a straight-line tape as a fragment."""
    trace = Trace(path, seed)
    refs = [[cyc, eng, si] for eng, cyc, si in trace.slice_instances(rnd, group)]
    program = trace.program
    if any(eng == "store" for _, eng, _ in refs):
        raise ValueError("slice routes through memory; the fragment harness supports scratch-only slices")
    ops, edges = _reduced_exact().extract(program, {"slots": refs})
    start = min(o["pc"] for o in ops)
    # full run with per-slot recording over the slice's bundles
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inputs)
    full = Recorder(mem, program, want={o["pc"] for o in ops})
    full.run()
    keys = [(o["pc"], o["engine"], program[o["pc"]][o["engine"]].index(o["slot"])) for o in ops]
    # live-ins: words an op reads whose last writer before it is not a slice op
    writer: dict[int, int] = {}
    live: dict[int, int] = {}
    by_pc = defaultdict(list)
    for i, o in enumerate(ops):
        by_pc[o["pc"]].append(i)
    for pc in sorted(by_pc):
        for i in by_pc[pc]:
            for w, v in full.reads[keys[i]].items():
                if w not in writer:
                    if w in live and live[w] != v:
                        raise ValueError(f"live-in word {w} changes value inside the slice")
                    live[w] = v
        for i in by_pc[pc]:
            for w in ops[i]["writes"]:
                writer[w] = i
    pointers = {w for o in ops if o["engine"] == "load" for w in o["reads"]}
    # words of each op that matter: read by a later slice op while still the latest write, or
    # written by an op no slice op reads (an output). Dead vector lanes are not compared.
    needed = [set() for _ in ops]
    latest: dict[int, int] = {}
    read_any = [False] * len(ops)
    for pc in sorted(by_pc):
        for i in by_pc[pc]:
            for w in ops[i]["reads"]:
                if w in latest:
                    needed[latest[w]].add(w)
                    read_any[latest[w]] = True
        for i in by_pc[pc]:
            for w in ops[i]["writes"]:
                latest[w] = i
    for i, o in enumerate(ops):
        if not read_any[i]:
            needed[i] = set(o["writes"])
    # which ops read the round r-1 hash output (T) or the branch bit (B): for --late release times
    g = trace.m.g
    nodes = defaultdict(list)
    for n in range(len(g.kind)):
        key = instance(g, n)
        if key is not None:
            nodes[(key[1], key[0], key[2])].append(n)
    reads_late = []
    for k in keys:
        kinds = set()
        for n in nodes[k]:
            for q, _ in g.preds[n]:
                role = trace.roles.get(q)
                if role and role[0] in ("hash", "hash C5 repair") and role[1] == rnd - 1:
                    kinds.add("T")
                elif role and role[0] == "parity":
                    kinds.add("B")
        reads_late.append(kinds)
    return {
        "reads_late": reads_late,
        "name": path.name.split(".")[0],
        "ops": ops,
        "edges": edges,
        "keys": keys,
        "start": start,
        "live": live,
        "pointers": pointers,
        "mem": full.mem_at[start],
        "needed": needed,
        "expected": [{w: v for w, v in full.writes[k].items() if w in needed[i]} for i, k in enumerate(keys)],
        "outputs": sorted({w for o in ops for w in o["writes"]}),
    }


def bundles_at(ops, times):
    out = [dict() for _ in range(max(times) + 1)]
    index = [dict() for _ in range(max(times) + 1)]
    for i, (op, t) in enumerate(zip(ops, times)):
        index[t][(op["engine"], len(out[t].setdefault(op["engine"], [])))] = i
        out[t][op["engine"]].append(op["slot"])
    return out, index


def per_op_writes(machine, index, needed=None):
    got = {}
    for (pc, eng, si), w in machine.writes.items():
        i = index[pc][(eng, si)]
        got[i] = w if needed is None else {a: v for a, v in w.items() if a in needed[i]}
    return got


def check_tape(frag, times, cases):
    ops = frag["ops"]
    scratch = [0] * fp.SCRATCH_SIZE
    for w, v in frag["live"].items():
        scratch[w] = v
    orig_times = [o["pc"] - frag["start"] for o in ops]
    code, idx = bundles_at(ops, orig_times)
    need = frag["needed"]
    base = per_op_writes(run_bundles(code, frag["mem"], scratch), idx, need)
    for i, want in enumerate(frag["expected"]):
        if base[i] != want:
            raise AssertionError(f"{frag['name']}: op {ops[i]['slot']} differs from the full run")
    new, nidx = bundles_at(ops, times)
    rng = random.Random(0)
    for case in range(cases + 1):
        s = list(scratch)
        if case:
            for w in frag["live"]:
                if w not in frag["pointers"]:
                    s[w] = rng.getrandbits(32)
        ref = per_op_writes(run_bundles(code, frag["mem"], s), idx, need)
        got = per_op_writes(run_bundles(new, frag["mem"], s), nidx, need)
        if ref != got:
            raise AssertionError(f"{frag['name']}: retimed fragment differs on case {case}")
    return (
        f"each of {len(ops)} ops replayed alone writes what the full run wrote (seed 123); "
        f"retimed = original order on the real live-ins and {cases} perturbations"
    )


# ============================================================================
# Synthetic overlap form on our child-first layout
# ============================================================================


def rewrite_program():
    """Overlap consumer for 8 lanes on child-first records [child0, child1, root].

    Scratch map: P 0..7, S 8..15, T 16..23, B 24..31 (lane i), parity windows at 40 (even lanes)
    and 56 (odd lanes), X at 72..79, selected children at 88 and 104, Y at 120..127.
    Stream p holds lanes p, p+2, p+4, p+6; its k-th load writes window_p + 2k, so words 0 and 1 of
    every load survive and the root (word 2) is read before the next load overwrites it.
    The select condition for stream p, element 2k, must be lane 2k+p's bit: B is laid out by lane,
    so the shifted view B + p supplies it (as in the 880).
    """
    ops = []
    win = {0: 40, 1: 56}
    sel = {0: 88, 1: 104}
    for p in (0, 1):
        for k in range(4):
            lane = 2 * k + p
            ops.append(("load", ["vload", win[p] + 2 * k, lane]))
            ops.append(("alu", ["^", 72 + lane, 8 + lane, win[p] + 2 * k + 2]))
    for p in (0, 1):
        # element j of the view at window+1 is word 1 of load j//2 (j even), so a = child1, b = child0
        ops.append(("flow", ["vselect", sel[p], 24 + p, win[p] + 1, win[p]]))
        for k in range(4):
            lane = 2 * k + p
            ops.append(("alu", ["^", 120 + lane, 16 + lane, sel[p] + 2 * k]))
    return ops


def rewrite_fragment():
    raw = rewrite_program()
    # extract() wants a tape: one op per bundle in program order
    tape = [{eng: [slot]} for eng, slot in raw]
    ops, edges = _reduced_exact().extract(tape, {"slots": [[i, eng, 0] for i, (eng, _) in enumerate(raw)]})
    late = []
    for o in ops:
        words = o["reads"]
        late.append(({"T"} if words & set(range(16, 24)) else set()) | ({"B"} if o["engine"] == "flow" else set()))
    return {"name": "native-rewrite", "ops": ops, "edges": edges, "reads_late": late}


def check_rewrite(frag, times, cases):
    code, _ = bundles_at(frag["ops"], times)
    rng = random.Random(1)
    for case in range(cases):
        mem = [rng.getrandbits(32) for _ in range(256)]
        scratch = [rng.getrandbits(32) for _ in range(fp.SCRATCH_SIZE)]
        aliased = case % 3 == 0
        for i in range(8):
            scratch[i] = rng.randrange(0, 200) if not aliased else 3 * (i // 3)
            scratch[24 + i] = rng.randrange(2) if case % 2 else rng.getrandbits(32)
        m = run_bundles(code, mem, scratch)
        out = m.cores[0].scratch
        for i in range(8):
            p = scratch[i]
            assert out[72 + i] == scratch[8 + i] ^ mem[p + 2], (case, i, "root")
            child = mem[p + 1] if scratch[24 + i] != 0 else mem[p]
            assert out[120 + i] == scratch[16 + i] ^ child, (case, i, "child")
    return (
        f"semantic oracle X = S ^ mem[P+2], Y = T ^ (B ? mem[P+1] : mem[P]) on {cases} random "
        f"tables, pointers (disjoint and aliased), states and conditions"
    )


# ============================================================================
# Measure
# ============================================================================


def measure(frag, caps, seconds=10, late=None):
    """CP-SAT optimum of the fragment's op graph. With ``late = L`` the round r-1 hash output (T)
    is released at cycle L and the branch bit (B, one AND later) at L + 1."""
    bounds = None
    if late is not None:
        bounds = [(late + 1 if "B" in k else late if "T" in k else 0, 10**4) for k in frag["reads_late"]]
    solved = _reduced_exact().solve(frag["ops"], frag["edges"], caps, seconds, bounds=bounds)
    code, _ = bundles_at(frag["ops"], solved["times"])
    return solved, code


def issue_counts(code):
    counts = defaultdict(int)
    for bundle in code:
        for eng, slots in bundle.items():
            counts[eng] += len(slots)
    return {e: counts[e] for e in ("alu", "valu", "load", "store", "flow")}


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--native", type=Path, required=True, help="graded 895 kernel JSON")
    parser.add_argument("--public", type=Path, nargs="+", required=True, help="880 / 864 kernel JSONs")
    parser.add_argument("--round", type=int, default=4)
    parser.add_argument("--group", type=int, default=0)
    parser.add_argument("--cases", type=int, default=64)
    parser.add_argument(
        "--late",
        type=int,
        default=None,
        help="also measure with the hash output released at this cycle (bit one later)",
    )
    args = parser.parse_args()
    rows = []
    frags = [tape_fragment(args.native, args.round, args.group)]
    frags += [tape_fragment(p, args.round, args.group) for p in args.public]
    frags.append(rewrite_fragment())
    for frag in frags:
        for profile, caps, late in (("full", FULL, None), ("half", HALF, None)) + (
            (("full-late", FULL, args.late), ("half-late", HALF, args.late)) if args.late is not None else ()
        ):
            solved, code = measure(frag, caps, late=late)
            checked = (
                check_rewrite(frag, solved["times"], args.cases)
                if frag["name"] == "native-rewrite"
                else check_tape(frag, solved["times"], args.cases)
            )
            rows.append(
                {
                    "program": frag["name"],
                    "profile": profile,
                    "status": solved["status"],
                    "cycles": solved["upper_bound"],
                    "lower_bound": solved["lower_bound"],
                    "issues": issue_counts(code),
                    "checked": checked,
                }
            )
    print(json.dumps(rows, indent=1))


if __name__ == "__main__":
    main()
