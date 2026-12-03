"""Lift the warm deep cone of G groups out of a frozen tape and solve it as a fragment rung.

For a tape (ours or a public one) and a depth window (D5-D7 or D7-D9), the warm cone of
scripts/research/public_d5_d9_cone.py gives, per group, the issues the round heads of that
window need beyond the earlier depths and the stops (R4 hash egress, setup, records already
in memory). This script:

1. takes the union of those issues for groups [0, G) (the fragment), in original tick order;
2. builds its live-in state from the full run: each scratch or memory word a fragment op
   reads from outside the fragment gets the value it had when read (refused if two reads of
   one word need different outside values, or an outside value arrives after a fragment write);
3. schedules the fragment with CP-SAT (1 worker, <= 10 s) over exact scratch RAW/WAR/WAW
   edges per word and conservative memory edges (program order between a store and any other
   memory op), under the machine's slot limits;
4. executes the compacted fragment on the frozen simulator from that state and requires
   every fragment op to write exactly the values it wrote in the full run (on each seed).

The fragment interface is the tape's own: records already in memory, R4 egress words and
pointers in scratch. A rung compares the executed cycles of different tapes' fragments
for the same window and group count (same output function: the round-d mixed words of the
same items), with each side's CP-SAT bound for its own fixed op graph.

    uv run python -m scripts.research.deep_cone_rung TAPE.json --cycles N --window 5-7 --groups 4
"""

from __future__ import annotations

from collections import Counter, defaultdict
import argparse
import json
import random

from ortools.sat.python import cp_model

from scripts.inspect_schedule import slot_effects
from scripts.research.public_d5_d9_cone import trace
from upstream.tests import frozen_problem as fp

CAP = dict(fp.SLOT_LIMITS)


def words(ranges):
    return [a + i for a, n in ranges for i in range(n)]


def full_run(instrs, seed, ticks):
    """Run the whole tape once. Returns the outside reads of fragment slots as (token, kind,
    word, pre-bundle value, reaching writer token), each fragment slot's written values, and
    the initial memory image."""
    random.seed(seed)
    tree = fp.Tree.generate(10)
    inputs = fp.Input.generate(tree, 256, 16)
    mem = fp.build_mem_image(tree, inputs)
    written = {}
    swriter, mwriter = {}, {}
    reads = []
    touched = defaultdict(set)  # fragment memory op -> memory words it reads or writes

    class M(fp.Machine):
        def step(self, instr, core):
            t = self.cycle
            pend_s, pend_m = {}, {}
            for engine, slots in instr.items():
                for i, slot in enumerate(slots):
                    tok = (t, engine, i)
                    w, r = slot_effects(engine, slot)
                    if tok in ticks:
                        for a in words(r):
                            reads.append((tok, "s", a, core.scratch[a], swriter.get(a)))
                        if engine == "load" and slot[0] in ("vload", "load", "load_offset"):
                            off = slot[3] if slot[0] == "load_offset" else 0
                            base = core.scratch[slot[2] + off]
                            for k in range(8 if slot[0] == "vload" else 1):
                                reads.append((tok, "m", base + k, self.mem[base + k], mwriter.get(base + k)))
                                touched[tok].add(base + k)
                    for a in words(w):
                        pend_s[a] = tok
                    if engine == "store":
                        base = core.scratch[slot[1]]
                        for k in range(8 if slot[0] == "vstore" else 1):
                            pend_m[base + k] = tok
                            if tok in ticks:
                                touched[tok].add(base + k)
            super().step(instr, core)
            swriter.update(pend_s)
            mwriter.update(pend_m)
            for engine, slots in instr.items():
                for i, slot in enumerate(slots):
                    tok = (t, engine, i)
                    if tok in ticks:
                        w, _ = slot_effects(engine, slot)
                        written[tok] = [core.scratch[a] for a in words(w)]

    m = M(mem, instrs, fp.DebugInfo({}))
    m.enable_pause = m.enable_debug = False
    m.run()
    full_run.touched = touched
    return reads, written, mem


def conflicts(instrs, tokens, outside_reads):
    """Outside writers the fragment cannot take as live-in values: a second outside value of a
    word, or an outside value arriving after a fragment op wrote the word. Returns their tokens."""
    first_write = {}
    for tok in sorted(tokens):
        w, _ = slot_effects(tok[1], instrs[tok[0]][tok[1]][tok[2]])
        for a in words(w):
            first_write.setdefault(a, tok)
    seen, bad = {}, set()
    for tok, kind, a, v, writer in sorted(outside_reads):
        if writer in tokens:
            continue
        key = (kind, a)
        if key in seen and seen[key][0] != v and writer is not None:
            bad.add(writer)
        seen.setdefault(key, (v, writer))
        if kind == "s" and a in first_write and first_write[a] < tok and writer is not None:
            bad.add(writer)
        if (
            kind == "m"
            and writer is not None
            and any(
                st < tok and st[1] == "store" and a in getattr(full_run, "touched", {}).get(st, ()) for st in tokens
            )
        ):
            bad.add(writer)  # an outside store lands after a fragment store to the same word
    return bad


def close_fragment(instrs, tokens, seeds):
    """Add, as foreign issues, the outside writers whose values cannot be live-ins (e.g. a
    neighbouring group's VLOAD into an overlapped scratch window), until none remain."""
    tokens = set(tokens)
    foreign = set()
    for _ in range(50):
        bad = set()
        for seed in seeds:
            reads, _, _ = full_run(instrs, seed, tokens)
            bad |= conflicts(instrs, tokens, reads)
        if not bad:
            return tokens, foreign
        tokens |= bad
        foreign |= bad
    raise ValueError("fragment did not close")


def build_fragment(instrs, tokens, seed):
    outside_reads, written, _ = full_run(instrs, seed, tokens)
    if conflicts(instrs, tokens, outside_reads):
        raise ValueError("fragment not closed")
    scratch, memory = {}, {}
    for tok, kind, a, v, writer in sorted(outside_reads):
        if writer in tokens:
            continue
        (scratch if kind == "s" else memory).setdefault(a, v)
    return scratch, memory, written


def schedule(instrs, ops, limit=10.0, touched=None, deterministic_time=None, *, solver_work=None):
    n = len(ops)
    edges = {}
    last_w, readers = {}, defaultdict(list)
    by_tick = defaultdict(list)
    for k, tok in enumerate(ops):
        by_tick[tok[0]].append(k)
    mem_ops = []
    for t in sorted(by_tick):
        for k in by_tick[t]:
            w, r = slot_effects(ops[k][1], instrs[ops[k][0]][ops[k][1]][ops[k][2]])
            for a in words(r):
                if a in last_w:
                    edges[(last_w[a], k)] = max(edges.get((last_w[a], k), 0), 1)
                readers[a].append(k)
        for k in by_tick[t]:
            w, r = slot_effects(ops[k][1], instrs[ops[k][0]][ops[k][1]][ops[k][2]])
            for a in words(w):
                for q in readers.pop(a, []):
                    if q != k:
                        edges[(q, k)] = max(edges.get((q, k), 0), 0)
                if a in last_w:
                    edges[(last_w[a], k)] = max(edges.get((last_w[a], k), 0), 1)
                last_w[a] = k
        for k in by_tick[t]:
            eng = ops[k][1]
            if eng == "store" or (eng == "load" and instrs[ops[k][0]][eng][ops[k][2]][0] != "const"):
                for q in mem_ops:
                    if touched is not None and not (touched[ops[q]] & touched[ops[k]]):
                        continue  # disjoint on every sampled input
                    if eng == "store" or ops[q][1] == "store":
                        lat = 1 if ops[q][1] == "store" and eng == "load" else 0
                        if ops[q][0] < ops[k][0] or lat == 0:
                            edges[(q, k)] = max(edges.get((q, k), 0), lat)
                mem_ops.append(k)
    horizon = n + 2
    m = cp_model.CpModel()
    c = [m.NewIntVar(0, horizon, f"c{k}") for k in range(n)]
    for (s, d), lat in edges.items():
        m.Add(c[d] >= c[s] + lat)
    for eng, cap in CAP.items():
        idx = [k for k in range(n) if ops[k][1] == eng]
        if idx:
            m.AddCumulative([m.NewFixedSizeIntervalVar(c[k], 1, f"i{k}") for k in idx], [1] * len(idx), cap)
    span = m.NewIntVar(0, horizon + 1, "span")
    for k in range(n):
        m.Add(span >= c[k] + 1)
    t0 = min(t for t, _, _ in ops)
    for k in range(n):
        m.AddHint(c[k], ops[k][0] - t0)
    m.Minimize(span)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    if deterministic_time is None:
        solver.parameters.max_time_in_seconds = limit
    else:
        solver.parameters.max_deterministic_time = deterministic_time
    status = solver.Solve(m)
    if solver_work is not None:
        solver_work["deterministic_time"] = solver.response_proto.deterministic_time
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(solver.StatusName(status))
    return [solver.Value(x) for x in c], solver.Value(span), int(solver.BestObjectiveBound()), solver.StatusName(status)


def execute(instrs, ops, cycles, scratch, memory, mem_size):
    bundles = [defaultdict(list) for _ in range(max(cycles) + 1)]
    pos = {}
    for k in sorted(range(len(ops)), key=lambda k: (cycles[k], ops[k])):
        eng = ops[k][1]
        pos[k] = (cycles[k], eng, len(bundles[cycles[k]][eng]))
        bundles[cycles[k]][eng].append(instrs[ops[k][0]][eng][ops[k][2]])
    bundles = [dict(b) for b in bundles]
    mem = [0] * mem_size
    for a, v in memory.items():
        mem[a] = v
    got = {}

    class M(fp.Machine):
        def step(self, instr, core):
            t = self.cycle
            super().step(instr, core)
            for k, (ct, eng, i) in pos.items():
                if ct == t:
                    w, _ = slot_effects(eng, instr[eng][i])
                    got[k] = [core.scratch[a] for a in words(w)]

    m = M(mem, bundles, fp.DebugInfo({}))
    m.enable_pause = m.enable_debug = False
    for a, v in scratch.items():
        m.cores[0].scratch[a] = v
    m.run()
    return m.cycle, got, bundles


def run(tape_path, cycles_expected, window, groups, seeds=(123, 9241), limit=10.0, deterministic_time=None):
    data = json.load(open(tape_path))
    instrs = data["instrs"] if isinstance(data, dict) else data
    lo, hi = window
    tokens = None
    for seed in seeds:
        cap = {}
        trace(instrs, cycles_expected, seed, group_costs=True, capture=cap, all_select_arms=True)
        pref = cap["deep_warm_prefix"]
        toks = set()
        for g in range(groups):
            upto = pref[g][hi - 5]
            before = pref[g][lo - 6] if lo > 5 else set()
            toks |= upto - before
        # The reaching writers of data-dependent banks differ between inputs: take the union.
        tokens = toks if tokens is None else tokens | toks
    own = len(tokens)
    tokens, foreign = close_fragment(instrs, tokens, seeds)
    ops = sorted(tokens)
    touched = defaultdict(set)
    for seed in seeds:
        full_run(instrs, seed, tokens)
        for tok, ws in full_run.touched.items():
            touched[tok] |= ws
    solver_work = {}
    cyc, span, bound, status = schedule(instrs, ops, limit, touched, deterministic_time, solver_work=solver_work)
    checked = 0
    for seed in seeds:
        scratch, memory, written = build_fragment(instrs, tokens, seed)
        executed, got, _ = execute(instrs, ops, cyc, scratch, memory, 2566)
        for k, tok in enumerate(ops):
            if got[k] != written[tok]:
                raise AssertionError(f"seed {seed}: op {tok} {instrs[tok[0]][tok[1]][tok[2]]} differs")
        checked += 1
    counts = Counter(t[1] for t in ops if t not in foreign)
    fcounts = Counter(t[1] for t in foreign)
    arith = counts["alu"] + 8 * counts["valu"]
    return {
        **solver_work,
        "window": f"D{lo}-D{hi}",
        "groups": groups,
        "issues": dict(counts),
        "arith_lanes": arith,
        "foreign_issues": dict(fcounts),
        "original_span": ops[-1][0] - ops[0][0] + 1,
        "cpsat": status,
        "cycles": executed,
        "bound": bound,
        "checked": f"{len(ops)} ops, every write equal to the full run, seeds {list(seeds)}; "
        "memory edges only between ops whose words overlap on a sampled seed",
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tape")
    ap.add_argument("--cycles", type=int, required=True)
    ap.add_argument("--window", default="5-7")
    ap.add_argument("--groups", type=int, default=1)
    ap.add_argument("--limit", type=float, default=10.0)
    ap.add_argument("--deterministic-time", type=float, help="use this deterministic solver budget instead of --limit")
    a = ap.parse_args()
    lo, hi = map(int, a.window.split("-"))
    print(json.dumps(run(a.tape, a.cycles, (lo, hi), a.groups, limit=a.limit, deterministic_time=a.deterministic_time)))


if __name__ == "__main__":
    main()
