"""Exact scheduling of a selected, straight-line physical instruction region."""

from __future__ import annotations
import argparse
from collections import defaultdict
import hashlib
import json
import math
import random
from pathlib import Path

from upstream.tests import frozen_problem as problem
from scripts.inspect_schedule import slot_effects
from scripts.public_kernel_archive import canonical, verify_program

BASE = {k: problem.SLOT_LIMITS[k] for k in ("alu", "valu", "load", "store", "flow")}
HALF = {k: max(1, v // 2) for k, v in BASE.items()}


def backward_slots(tape, spec):
    """Trace requested output lanes to the last strictly earlier physical writer."""
    start = spec["start_pc"]
    endpoints = spec["endpoints"]
    stop = max(e["slot"][0] for e in endpoints)
    if not spec.get("memory_immutable"):
        raise ValueError("memory_immutable boundary assumption required")
    allowed = {"alu", "valu", "load", "flow"}
    index = []
    for pc in range(start, stop + 1):
        if any(s[0] not in ("select", "vselect", "add_imm") for s in tape[pc].get("flow", [])):
            raise ValueError("control transfer in extraction window")
        for eng, slots in tape[pc].items():
            if eng not in allowed:
                continue
            for j, slot in enumerate(slots):
                writes, _ = slot_effects(eng, slot)
                index.append(((pc, eng, j), words(writes)))
    pending = [(tuple(e["slot"]), set(e["lanes"])) for e in endpoints]
    selected, seen = set(), set()
    while pending:
        ref, lanes = pending.pop()
        pc, eng, j = ref
        if pc < start or eng not in allowed:
            raise ValueError("invalid endpoint or producer")
        slot = tape[pc][eng][j]
        writes, reads = slot_effects(eng, slot)
        output = words(writes)
        requested = {writes[0][0] + lane for lane in lanes} if writes else set()
        if not requested or not requested <= output:
            raise ValueError("invalid output lanes")
        new = requested - {w for r, w in seen if r == ref}
        if not new:
            continue
        selected.add(ref)
        seen.update((ref, w) for w in new)
        if eng in ("valu", "flow") and len(output) == problem.VLEN:
            if slot[0] in {"vbroadcast", "//", "cdiv", "%", "<<"}:
                # Every lane executes, including unused lanes with a zero
                # divisor or an oversized left shift.
                needed = words(reads)
            else:
                offsets = {w - writes[0][0] for w in new}
                needed = {base + offset for base, width in reads for offset in offsets if offset < width}
        else:
            needed = words(reads)
        for word in needed:
            if word in spec.get("live_in_words", []):
                continue
            writers = [(r, ws) for r, ws in index if r[0] < pc and word in ws]
            if not writers:
                continue  # live-in at the start boundary
            latest = max(r[0] for r, _ in writers)
            matches = [r for r, _ in writers if r[0] == latest]
            if len(matches) != 1:
                raise ValueError("ambiguous same-bundle writer")
            producer = matches[0]
            pw, _ = slot_effects(producer[1], tape[producer[0]][producer[1]][producer[2]])
            pending.append((producer, {word - pw[0][0]}))
    live = set(spec.get("live_in_words", []))
    if any(ws & live for ref, ws in index if ref in selected):
        raise ValueError("selected operation overwrites an explicit live-in")
    return [list(r) for r in sorted(selected)]


def words(ranges):
    return {i for start, size in ranges for i in range(start, start + size)}


def extract(tape, spec):
    """Select slots by [bundle, engine, index]; preserve all physical hazards."""
    refs = backward_slots(tape, spec) if "endpoints" in spec else spec["slots"]
    if len({tuple(r) for r in refs}) != len(refs):
        raise ValueError("duplicate slot reference")
    ops = []
    for pc, eng, idx in sorted(refs, key=lambda x: (x[0], x[1], x[2])):
        slot = tape[pc][eng][idx]
        if eng not in ("alu", "valu", "load", "flow") or (
            eng == "flow" and slot[0] not in ("select", "vselect", "add_imm")
        ):
            raise ValueError("only straight-line scratch operations and read-only loads supported")
        if eng == "load" and slot[0] not in ("const", "load", "load_offset", "vload"):
            raise ValueError("unsupported load")
        w, r = slot_effects(eng, slot)
        ops.append(dict(pc=pc, engine=eng, slot=slot, reads=words(r), writes=words(w)))
    edges = set()
    for i, a in enumerate(ops):
        for j in range(i + 1, len(ops)):
            b = ops[j]
            same = a["pc"] == b["pc"]
            if a["writes"] & b["writes"]:
                if same:
                    raise ValueError("same-bundle scratch write collision")
                edges.add((i, j, 1))
            if a["writes"] & b["reads"]:
                edges.add((j, i, 0) if same else (i, j, 1))
            if a["reads"] & b["writes"]:
                edges.add((i, j, 0))
    return ops, sorted(edges)


def compact_issue_times(times):
    """Delete empty bundles while preserving order and simultaneous issue."""
    clocks = {tick: i for i, tick in enumerate(sorted(set(times)))}
    return [clocks[tick] for tick in times]


def solve(ops, edges, caps, seconds, *, issue_window=None, bounds=None, fixed_times=None):
    n = len(ops)
    if not n:
        raise ValueError("empty region")
    from ortools.sat.python import (
        cp_model,
    )  # lazy: OR-Tools must not load at import (tests/test_no_toplevel_ortools.py)

    model = cp_model.CpModel()
    edges = tuple(edges)
    if issue_window is None:
        start = 0
        bounds = tuple(bounds) if bounds is not None else None
        fixed_times = tuple(fixed_times) if fixed_times is not None else None
        latest_anchor = max(0, max(fixed_times or (), default=0), max((first for first, _ in bounds or ()), default=0))
        # After the last anchor, gaps can be capped at the largest positive lag
        # without violating dependencies or upper bounds.
        max_gap = max(1, max((lag for _, _, lag in edges), default=1))
        stop = latest_anchor + n * max_gap
    else:
        start, stop = issue_window.start, issue_window.stop
    times = [model.NewIntVar(start, stop - 1, f"t{i}") for i in range(n)]
    end = model.NewIntVar(start + 1, stop, "end")
    if bounds is not None:
        for t, (first, last) in zip(times, bounds, strict=True):
            model.Add(t >= first)
            model.Add(t <= last)
    if fixed_times is not None:
        for t, original in zip(times, fixed_times, strict=True):
            model.Add(t == original)
    for i, j, d in edges:
        model.Add(times[j] >= times[i] + d)
    intervals = defaultdict(list)
    for i, op in enumerate(ops):
        intervals[op["engine"]].append(model.new_fixed_size_interval_var(times[i], 1, f"i{i}"))
    if issue_window is None:
        for eng, slots in intervals.items():
            model.AddCumulative(slots, [1] * len(slots), caps[eng])
    else:
        issue_window.add_capacity(model, intervals, caps)
    for t in times:
        model.Add(end >= t + 1)
    model.Minimize(end)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_search_workers = 1
    solver.parameters.random_seed = 0
    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        if issue_window is not None:
            return {"status": solver.StatusName(status)}
        raise RuntimeError(f"no feasible solution: {solver.StatusName(status)}")
    schedule = [solver.Value(t) for t in times]
    if issue_window is None and bounds is None and fixed_times is None and all(lag <= 1 for _, _, lag in edges):
        schedule = compact_issue_times(schedule)
    return {
        "status": solver.StatusName(status),
        "lower_bound": math.ceil(solver.BestObjectiveBound() - 1e-9) - start,
        "upper_bound": max(schedule) + 1 - start,
        "times": schedule,
    }


def bundles(ops, times):
    out = [{} for _ in range(max(times) + 1)]
    for op, t in zip(ops, times):
        out[t].setdefault(op["engine"], []).append(op["slot"])
    return out


def run(code, mem, scratch, caps):
    if any(len(slots) > caps[engine] for bundle in code for engine, slots in bundle.items()):
        raise ValueError("bundle exceeds the requested issue capacities")
    machine = problem.Machine(mem, code, problem.DebugInfo({}))
    machine.cores[0].scratch[:] = scratch
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    return machine.cores[0].scratch, machine.mem, machine.cycle


def check(ops, spec, result, caps, seeds):
    orig_times = [o["pc"] - min(x["pc"] for x in ops) for o in ops]
    original, scheduled = bundles(ops, orig_times), bundles(ops, result["times"])
    for seed in range(seeds):
        rng = random.Random(seed)
        mem = [rng.getrandbits(32) for _ in range(512)]
        scratch = [rng.getrandbits(32) for _ in range(problem.SCRATCH_SIZE)]
        for i, address in enumerate(spec["pointer_words"]):
            scratch[address] = 8 * i if seed % 2 == 0 else (i // 2) * 3
        for address in spec.get("boolean_words", []):
            scratch[address] = rng.randrange(2)
        a, am, _ = run(original, mem, scratch, BASE)
        b, bm, cycles = run(scheduled, mem, scratch, caps)
        assert cycles == result["upper_bound"] and am == bm
        assert all(a[x] == b[x] for x in spec["observables"])
        if spec.get("oracle") == "880-even-packet":
            for i in range(4):
                pointer = scratch[spec["pointer_words"][i]]
                assert a[894 + 2 * i] == scratch[750 + 2 * i] ^ mem[pointer + 2]
                assert a[914 + 2 * i] == mem[pointer + scratch[16 + 2 * i]]
        if spec.get("oracle") == "880-full-packet":
            for lane in range(8):
                pointer = scratch[spec["pointer_words"][lane]]
                assert a[894 + lane] == scratch[750 + lane] ^ mem[pointer + 2]
                out = (914 if lane % 2 == 0 else 929) + 2 * (lane // 2)
                assert a[out] == mem[pointer + scratch[16 + lane]]
    return seeds


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--kernel", type=Path, required=True)
    p.add_argument("--spec", type=Path, required=True)
    p.add_argument("--seconds", type=float, default=30)
    p.add_argument("--seeds", type=int, default=128)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    if args.seeds < 1 or args.seconds <= 0:
        p.error("seeds and seconds must be positive")
    data = json.loads(args.kernel.read_text())
    tape = data["instrs"]
    spec = json.loads(args.spec.read_text())
    if spec.get("program_sha256"):
        verify_program(data, {"program_sha256": spec["program_sha256"]})
    ops, edges = extract(tape, spec)
    result = {
        "program_sha256": hashlib.sha256(canonical(tape)).hexdigest(),
        "operations": len(ops),
        "edges": len(edges),
        "original_span": max(o["pc"] for o in ops) - min(o["pc"] for o in ops) + 1,
        "profiles": {},
    }
    for name, caps in [("baseline", BASE), ("half", HALF)]:
        s = solve(ops, edges, caps, args.seconds)
        s["capacities"] = caps
        s["replay_seeds"] = check(ops, spec, s, caps, args.seeds)
        result["profiles"][name] = s
    args.out.write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
