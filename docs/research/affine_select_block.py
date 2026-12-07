"""Fixed-scratch callable SSA block: Horner work plus affine lookup.

Inputs and outputs are vector scratch ranges supplied by the caller. No memory
is read or written. The selected arm values also feed mandatory Horner streams.
"""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
import math
import random
from pathlib import Path

from ortools.sat.python import cp_model
from problem import DebugInfo, Machine, SLOT_LIMITS, VLEN

MASK = (1 << 32) - 1


def construct(depth):
    if depth < 3:
        raise ValueError("depth must leave three FLOW slots after setup")
    names = ["base", "raw_p", "raw_q", "one", "k0", "k1", "k2", "k3", "w0", "w1"]
    names += [f"factor{j}" for j in range(6)]
    addresses = {name: 8 * (i + 1) for i, name in enumerate(names)}
    ops = []

    def add(name, engine, opcode, inputs, arm="both"):
        addresses[name] = 8 * (len(addresses) + 1)
        ops.append(dict(name=name, engine=engine, opcode=opcode, inputs=inputs, arm=arm))

    for j in range(4):
        add(f"arm{j}", "valu", "+", ["base", f"k{j}"])
    add("p", "valu", "&", ["raw_p", "one"])
    add("q", "valu", "&", ["raw_q", "one"])
    for j in range(6):
        current = f"arm{j}" if j < 4 else "base"
        for k in range(depth):
            dest = f"h{j}_{k}"
            add(dest, "valu", "multiply_add", [current, f"factor{j}", "base"])
            current = dest
    add("inner0", "flow", "vselect", ["p", "arm1", "arm0"], "original")
    add("inner1", "flow", "vselect", ["p", "arm3", "arm2"], "original")
    add("original_y", "flow", "vselect", ["q", "inner1", "inner0"], "original")
    add("affine_tmp", "valu", "multiply_add", ["p", "w0", "arm0"], "affine")
    add("affine_y", "valu", "multiply_add", ["q", "w1", "affine_tmp"], "affine")
    # The two final definitions are mutually exclusive implementations of the
    # same externally observable physical result, not two different ABIs.
    addresses["affine_y"] = addresses["original_y"]
    if len(set(addresses.values())) != len(addresses) - 1:
        raise ValueError("unexpected physical scratch alias")
    if max(addresses.values()) + VLEN > 1536:
        raise ValueError("block exceeds physical scratch")
    return names, addresses, ops


def solve(ops, mode, budget):
    model = cp_model.CpModel()
    use_affine = model.NewBoolVar("use_affine")
    if mode == "original":
        model.Add(use_affine == 0)
    elif mode == "affine":
        model.Add(use_affine == 1)
    elif mode != "open":
        raise ValueError(mode)
    horizon = len(ops) + 1
    starts = {}
    active = {}
    intervals = defaultdict(list)
    end = model.NewIntVar(0, horizon, "makespan")
    for op in ops:
        name, arm = op["name"], op["arm"]
        start = model.NewIntVar(0, horizon - 1, name)
        starts[name] = start
        if arm == "both":
            active[name] = None
            interval = model.NewFixedSizeIntervalVar(start, 1, name + "_issue")
            model.Add(end >= start + 1)
        else:
            lit = use_affine if arm == "affine" else use_affine.Not()
            active[name] = lit
            interval = model.NewOptionalFixedSizeIntervalVar(start, 1, lit, name + "_issue")
            model.Add(end >= start + 1).OnlyEnforceIf(lit)
        intervals[op["engine"]].append(interval)
        for source in op["inputs"]:
            if source in starts:
                row = model.Add(start >= starts[source] + 1)
                if active[name] is not None:
                    row.OnlyEnforceIf(active[name])
    for engine, tasks in intervals.items():
        model.AddCumulative(tasks, [1] * len(tasks), SLOT_LIMITS[engine])
    model.Minimize(end)
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = budget
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise ValueError(f"no incumbent for {mode}: {solver.StatusName(status)}")
    selected = "affine" if solver.Value(use_affine) else "original"
    ticks = {op["name"]: solver.Value(starts[op["name"]]) for op in ops if op["arm"] in ("both", selected)}
    return ticks, dict(
        mode=mode,
        chosen=selected,
        status=solver.StatusName(status),
        objective=solver.ObjectiveValue(),
        bound=solver.BestObjectiveBound(),
        deterministic_time=solver.ResponseProto().deterministic_time,
        branches=solver.NumBranches(),
        budget=budget,
    )


def replay(names, addresses, ops, ticks, depth):
    tape = [defaultdict(list) for _ in range(max(ticks.values()) + 1)]
    for op in ops:
        if op["name"] not in ticks:
            continue
        slot = (op["opcode"], addresses[op["name"]], *(addresses[v] for v in op["inputs"]))
        tape[ticks[op["name"]]][op["engine"]].append(slot)
    if any(len(slots) > SLOT_LIMITS[engine] for bundle in tape for engine, slots in bundle.items()):
        raise ValueError("capacity exceeded")
    valu_occupancy = [len(bundle.get("valu", ())) for bundle in tape]
    for seed in range(16):
        rng = random.Random(seed)
        inputs = {name: [rng.getrandbits(32) for _ in range(VLEN)] for name in names}
        # Exercise all four predicate combinations in every vector.
        for lane in range(VLEN):
            inputs["raw_p"][lane] = (inputs["raw_p"][lane] & ~1) | (lane & 1)
            inputs["raw_q"][lane] = (inputs["raw_q"][lane] & ~1) | ((lane >> 1) & 1)
        for name, value in (("one", 1), ("k0", 0), ("k1", 4), ("k2", 8), ("k3", 12), ("w0", 4), ("w1", 8)):
            inputs[name] = [value] * VLEN
        machine = Machine([], [dict(bundle) for bundle in tape], DebugInfo({}), n_cores=1)
        scratch = machine.cores[0].scratch
        for name, values in inputs.items():
            scratch[addresses[name] : addresses[name] + VLEN] = values
        machine.run()
        if machine.mem:
            raise ValueError("block changed memory")
        for name, values in inputs.items():
            if scratch[addresses[name] : addresses[name] + VLEN] != values:
                raise ValueError(f"live-in clobbered: {name}")
        for lane in range(VLEN):
            base = inputs["base"][lane]
            arms = [(base + 4 * j) & MASK for j in range(4)]
            p, q = inputs["raw_p"][lane] & 1, inputs["raw_q"][lane] & 1
            if scratch[addresses["original_y"] + lane] != arms[2 * q + p]:
                raise ValueError("lookup differs")
            for j in range(6):
                value = arms[j] if j < 4 else base
                for _ in range(depth):
                    value = (value * inputs[f"factor{j}"][lane] + base) & MASK
                if scratch[addresses[f"h{j}_{depth - 1}"] + lane] != value:
                    raise ValueError("Horner output differs")
    return dict(
        cycles=len(tape),
        samples=16,
        live_ins=len(names),
        outputs=7,
        lookup_output_scratch=addresses["original_y"],
        valu_occupancy=valu_occupancy,
        tape_sha256=sha256(json.dumps(tape, sort_keys=True).encode()).hexdigest(),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--depth", type=int, default=4)
    parser.add_argument("--budget", type=float, default=2.0)
    args = parser.parse_args()
    if not math.isfinite(args.budget) or args.budget <= 0:
        raise ValueError("budget must be finite and positive")
    names, addresses, ops = construct(args.depth)
    rows = []
    for mode in ("original", "affine", "open"):
        ticks, result = solve(ops, mode, args.budget)
        result["replay"] = replay(names, addresses, ops, ticks, args.depth)
        rows.append(result)
    result = dict(
        depth=args.depth,
        source_sha256=sha256(
            json.dumps(dict(inputs=names, addresses=addresses, ops=ops), sort_keys=True).encode()
        ).hexdigest(),
        mandatory_valu=6 * args.depth + 6,
        affine_valu=6 * args.depth + 8,
        source_counts=dict(Counter(op["engine"] for op in ops if op["arm"] != "affine")),
        results=rows,
    )
    with args.out.open("x") as f:
        json.dump(result, f, indent=2)
    print(json.dumps(result))


if __name__ == "__main__":
    main()
