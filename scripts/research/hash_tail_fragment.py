"""Reduced hash-boundary fragment: the last round's hash tail, its C5 restore and the store.

Interface (both forms): G groups of 8 lanes; group g's mixed word x (scratch live-in,
available from cycle `g * stagger`) -> the merged ten-op hash -> the true hash word
`myhash(x)` stored with one VSTORE per group at `mem[8g .. 8g + 8)`. Constants and store
addresses are scratch live-ins. Machine: full widths, but only VALU (6) and STORE (2) are
used; no op is shifted to scalar ALU.

Two lowerings of the restore of the deferred stage-5 constant C5:

* ``restore-after`` (native 895 at round 15): ``l = e ^ u; h = l ^ C5`` (three levels after e).
* ``fold-before`` (rule ``hash-tail-fold``, R28; the 861/864 form): ``f = e ^ C5; h = f ^ u``.

Same op count. For each lowering the script builds the DAG, finds the minimum makespan with
CP-SAT (exact: OPTIMAL is required, so the number is a lower bound for that DAG and the
schedule attains it), emits the schedule as a kernel with disjoint scratch, executes it on
the frozen simulator for sampled inputs and checks every stored word against
``frozen_problem.myhash``.

    uv run python -m scripts.research.hash_tail_fragment [--groups 1,2,4,8] [--stagger 0,1,2]

``run(groups, stagger)`` returns the per-lowering record, for wrapping as a ladder rung.
"""

from __future__ import annotations

import argparse
import json
import random

from ortools.sat.python import cp_model

from upstream.tests import frozen_problem as fp

MASK = (1 << 32) - 1
C0, C1, C2, C3, C4, C5 = [s[1] for s in fp.HASH_STAGES]
CAPS = {"valu": 6, "store": 2}
LOWERINGS = ("restore-after", "fold-before")

# Vector constants of the merged hash (as the emitter's --merge-hash-stages writes it).
CONSTS = {
    "m4097": 4097,
    "c0": C0,
    "sh19": 19,
    "c1": C1,
    "m33": 33,
    "c23": (C2 + C3) & MASK,
    "m16896": 16896,
    "c2s": (C2 << 9) & MASK,
    "m9": 9,
    "c4": C4,
    "sh16": 16,
    "c5": C5,
}


def ops_of(lowering: str, g: int) -> list[tuple[str, str, tuple[str, ...]]]:
    """(dest, opcode, srcs) of one group's fragment, in order; names are per group."""
    v = lambda n: f"{n}{g}"
    ops = [
        (v("a"), "multiply_add", (v("x"), "m4097", "c0")),
        (v("s"), ">>", (v("a"), "sh19")),
        (v("m"), "^", (v("a"), "c1")),
        (v("b"), "^", (v("m"), v("s"))),
        (v("l"), "multiply_add", (v("b"), "m33", "c23")),
        (v("t"), "multiply_add", (v("b"), "m16896", "c2s")),
        (v("j"), "^", (v("l"), v("t"))),
        (v("e"), "multiply_add", (v("j"), "m9", "c4")),
        (v("u"), ">>", (v("e"), "sh16")),
    ]
    if lowering == "restore-after":
        ops += [(v("z"), "^", (v("e"), v("u"))), (v("h"), "^", (v("z"), "c5"))]
    else:
        ops += [(v("f"), "^", (v("e"), "c5")), (v("h"), "^", (v("f"), v("u")))]
    ops.append((f"store{g}", "vstore", (f"addr{g}", v("h"))))
    return ops


def schedule(lowering: str, groups: int, stagger: int, time_limit: float = 10.0):
    ops = [op for g in range(groups) for op in ops_of(lowering, g)]
    producer = {dest: i for i, (dest, _, _) in enumerate(ops)}
    release = {f"x{g}": g * stagger for g in range(groups)}
    horizon = groups * stagger + 13 * groups + 4
    m = cp_model.CpModel()
    start = [m.NewIntVar(0, horizon, f"t{i}") for i in range(len(ops))]
    for i, (_, _, srcs) in enumerate(ops):
        for s in srcs:
            if s in producer:
                m.Add(start[i] >= start[producer[s]] + 1)
            elif s in release:
                m.Add(start[i] >= release[s])
    for engine, cap in CAPS.items():
        idx = [i for i, op in enumerate(ops) if (op[1] == "vstore") == (engine == "store")]
        intervals = [m.NewFixedSizeIntervalVar(start[i], 1, f"iv{i}") for i in idx]
        m.AddCumulative(intervals, [1] * len(intervals), cap)
    makespan = m.NewIntVar(0, horizon + 1, "makespan")
    for s in start:
        m.Add(makespan >= s + 1)
    m.Minimize(makespan)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = time_limit
    solver.parameters.num_workers = 1
    status = solver.Solve(m)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"{lowering} G={groups} stagger={stagger}: CP-SAT {solver.StatusName(status)}")
    # Lower bound: CP-SAT's, or the chain of the last-released group, or VALU capacity: the
    # VALU ops need ceil(n/6) cycles and the last store issues at least one cycle after the
    # last VALU op (it reads that op's result), hence + 1.
    n_valu = sum(op[1] != "vstore" for op in ops)
    memo = {}
    chain = 1 + max(_depth(ops, i, memo) for i in range(len(ops)))
    static = max(max(release.values()) + chain, -(-n_valu // CAPS["valu"]) + 1)
    bound = max(int(solver.BestObjectiveBound()), static)
    return ops, [solver.Value(s) for s in start], solver.Value(makespan), bound, status == cp_model.OPTIMAL


def _depth(ops, i, memo):
    """Levels from the group's x to op i (x at level 0); `memo` belongs to one DAG."""
    if i not in memo:
        producer = {dest: k for k, (dest, _, _) in enumerate(ops)}
        memo[i] = max((1 + _depth(ops, producer[s], memo) for s in ops[i][2] if s in producer), default=0)
    return memo[i]


def kernel(ops, cycles, groups):
    """Bundles with disjoint scratch; returns (bundles, scratch address of each name)."""
    addr, nxt = {}, 0
    for name in list(CONSTS) + [f"x{g}" for g in range(groups)]:
        addr[name], nxt = nxt, nxt + 8
    for g in range(groups):
        addr[f"addr{g}"], nxt = nxt, nxt + 1
    for dest, opcode, _ in ops:
        if opcode != "vstore":
            addr[dest], nxt = nxt, nxt + 8
    assert nxt <= fp.SCRATCH_SIZE
    bundles = [{} for _ in range(max(cycles) + 1)]
    for (dest, opcode, srcs), c in zip(ops, cycles):
        if opcode == "vstore":
            bundles[c].setdefault("store", []).append(("vstore", addr[srcs[0]], addr[srcs[1]]))
        else:
            bundles[c].setdefault("valu", []).append((opcode, addr[dest], *(addr[s] for s in srcs)))
    return bundles, addr


def execute(bundles, addr, groups, cases: int, seed: int = 0) -> int:
    rng = random.Random(seed)
    for case in range(cases):
        xs = [[rng.getrandbits(32) for _ in range(8)] for _ in range(groups)]
        machine = fp.Machine([0] * (8 * groups), bundles, fp.DebugInfo({}))
        machine.enable_pause = machine.enable_debug = False
        sc = machine.cores[0].scratch
        for name, value in CONSTS.items():
            sc[addr[name] : addr[name] + 8] = [value] * 8
        for g in range(groups):
            sc[addr[f"x{g}"] : addr[f"x{g}"] + 8] = xs[g]
            sc[addr[f"addr{g}"]] = 8 * g
        machine.run()
        want = [fp.myhash(x) for row in xs for x in row]
        if machine.mem[: 8 * groups] != want:
            raise AssertionError(f"case {case}: stored words differ from myhash")
    return machine.cycle


def run(groups: int, stagger: int, cases: int = 64) -> dict:
    rec = {"groups": groups, "stagger": stagger, "machine": "VALU 6, STORE 2 (no scalar shift)"}
    for lowering in LOWERINGS:
        ops, cycles, makespan, bound, optimal = schedule(lowering, groups, stagger)
        bundles, addr = kernel(ops, cycles, groups)
        executed = execute(bundles, addr, groups, cases)
        assert executed == makespan
        rec[lowering] = {
            "executed_cycles": executed,
            "lower_bound": bound,
            "cpsat_optimal": optimal,
            "proved_optimal": optimal or bound == makespan,
            "valu": sum(op[1] != "vstore" for op in ops),
            "store": groups,
            "checked": f"{cases} random inputs, every stored word == myhash(x)",
        }
    rec["saved"] = rec["restore-after"]["executed_cycles"] - rec["fold-before"]["executed_cycles"]
    return rec


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--groups", default="1,2,4,8")
    ap.add_argument("--stagger", default="0,1,2")
    ap.add_argument("--cases", type=int, default=64)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    rows = [run(g, s, a.cases) for g in map(int, a.groups.split(",")) for s in map(int, a.stagger.split(","))]
    if a.json:
        print(json.dumps(rows, indent=2))
        return
    print("| Groups | Stagger | VALU ops | restore-after (bound) | fold-before (bound) | Saved |")
    print("|---:|---:|---:|---:|---:|---:|")
    for r in rows:
        ra, fb = r["restore-after"], r["fold-before"]
        print(
            f"| {r['groups']} | {r['stagger']} | {fb['valu']} | {ra['executed_cycles']} ({ra['lower_bound']}) "
            f"| {fb['executed_cycles']} ({fb['lower_bound']}) | {r['saved']} |"
        )
    print(
        "\nCycles: executed on the frozen simulator, CP-SAT schedule of each DAG "
        f"({a.cases} random inputs per row, every stored word checked against myhash). "
        "Bound: max(CP-SAT objective bound, last release + chain, ceil(VALU/6) + 1); equal (or CP-SAT OPTIMAL) "
        "= optimal for that DAG."
    )


if __name__ == "__main__":
    main()
