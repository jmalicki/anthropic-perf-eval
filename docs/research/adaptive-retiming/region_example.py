"""Two adapters for the same instance-driven solver. Neither adapter chooses an encoding."""

from __future__ import annotations

import argparse
import collections
import gzip
import itertools
import json
from pathlib import Path

from region_machine import ARITH, CAP, load, same, split_slot

from scripts.kernel_lift import scratch_edges
from verification.memory_alias import KOp

from solver.witnessed_region import analyse, witness


def unit(engine, atoms, ticks):
    return {"use": {engine: 1}, "atoms": atoms, "ticks": ticks}


def site(atoms, times, packed, scalar_engine, packed_engine, ticks):
    return {
        "source_form": "packed" if packed else "scalar",
        "source_times": dict(zip(atoms, times)),
        "forms": {
            "packed": [unit(packed_engine, atoms, ticks)],
            "scalar": [unit(scalar_engine, [a], ticks) for a in atoms],
        },
    }


def tiny():
    # A two-channel combinational circuit sampled over three clock ticks.
    sites = {
        "sample": {
            "source_form": "sample",
            "source_times": {"out": 2},
            "forms": {"sample": [unit("sampler", ["out"], [0, 1, 2])]},
        },
        "sum": site(["x", "y"], [0, 1], False, "single", "dual", [0, 1]),
        "filter": site(["u", "v"], [0, 0], True, "single", "dual", [0, 1]),
        "occupied": {
            "source_form": "fixed",
            "source_times": {"busy": 1},
            "forms": {"fixed": [unit("dual", ["busy"], [1])]},
        },
    }
    instance = {
        "capacities": {"single": 1, "dual": 1, "sampler": 1},
        "sites": sites,
        "edges": [["x", "out", 1], ["y", "out", 1]],
        "goal": {"atom": "out", "deadline": 1},
    }

    def execute(plan, bits):
        a, b, c, d = bits
        state = dict.fromkeys(("x", "y", "u", "v", "out", "busy"), 0)
        for t in range(3):
            values = {
                "x": a ^ b,
                "y": c ^ d,
                "u": a & c,
                "v": b & d,
                "busy": a | d,
                "out": state["x"] ^ state["y"],
            }
            commit = {k: values[k] for row in plan.values() for k, i in row["times"].items() if i == t}
            state.update(commit)
        return state

    def check(left, right):
        return all(
            execute(left, bits) == execute(right, bits) for bits in itertools.product((0, 1), repeat=4)
        )

    return instance, check


def machine_region(data, cycle, engine, slot_number, lookback):
    kernel, _, source, splits = data
    start = cycle - lookback
    if start < 0 or lookback < 1:
        raise ValueError("need at least one producer tick before the consumer")
    block = kernel["instrs"][start : cycle + 1]
    consumer = (cycle, engine, tuple(block[-1][engine][slot_number]))
    before = list(range(start, cycle))
    atoms, names, sites, recipes, semantic = [], [], {}, {}, {}
    shift_members = collections.defaultdict(list)
    for k, (sid, _, _) in splits.items():
        shift_members[sid].append(k)
    full_splits = {sid for sid, keys in shift_members.items() if all(start <= k[0] < cycle for k in keys)}
    memory = []

    def add_atom(name, t, e, slot, reads, writes):
        names.append(name)
        atoms.append(KOp(len(atoms), t, e, list(slot), list(reads), list(writes)))

    for offset, bundle in enumerate(block):
        t = start + offset
        for e, slots in bundle.items():
            for j, instr in enumerate(slots):
                k = t, e, tuple(instr)
                order = len(atoms)
                row = source[k]
                if k in splits and splits[k][0] in full_splits:
                    sid, vector, _ = splits[k]
                    s = f"ssa/{sid}"
                    lane = instr[1] - vector[1]
                    atom = f"{s}/{lane}"
                    add_atom(atom, t, e, instr, row["reads"], row["writes"])
                    semantic.setdefault(s, (vector, order))
                elif e == "valu" and instr[0] in ARITH and t < cycle:
                    s = f"native/{t}/{j}"
                    semantic[s] = (instr, order)
                    for lane in range(8):
                        op = split_slot(instr, lane)
                        add_atom(f"{s}/{lane}", t, "alu", op, op[2:], op[1:2])
                else:
                    s = f"{e}/{t}/{j}"
                    add_atom(s, t, e, instr, row["reads"], row["writes"])
                    ticks = list(range(start, cycle + 1)) if k == consumer else [t]
                    sites[s] = {
                        "source_form": "native",
                        "source_times": {s: t},
                        "forms": {"native": [unit(e, [s], ticks)]},
                    }
                    recipes[s, "native"] = [(e, instr, order)]
                    if e == "store" or (e == "load" and instr[0] != "const"):
                        memory.append((s, t, e))
                    if k == consumer:
                        target = s
    clock = {name: a.cycle for name, a in zip(names, atoms)}
    for s, (vector, order) in semantic.items():
        ids = [f"{s}/{n}" for n in range(8)]
        sites[s] = site(ids, [clock[a] for a in ids], s.startswith("native/"), "alu", "valu", before)
        recipes[s, "packed"] = [("valu", vector, order)]
        recipes[s, "scalar"] = [("alu", split_slot(vector, i), order) for i in range(8)]
    edges = [(names[a], names[b], lag) for (a, b), lag in scratch_edges(atoms)[0].items()]
    # Preserve all potentially conflicting memory pairs. Same-tick reads precede
    # writes. Same-tick stores commit in original slot order in the materializer.
    for i, (a, ta, ea) in enumerate(memory):
        for b, tb, eb in memory[i + 1 :]:
            if ea == eb == "load":
                continue
            if ta == tb and ea == "store" and eb == "load":
                edges.append((b, a, 0))
            else:
                edges.append((a, b, int(ea == "store" and eb == "load")))
    instance = {
        "capacities": CAP,
        "sites": sites,
        "edges": edges,
        "goal": {"atom": target, "deadline": cycle - 1},
    }

    instance["machine_block"] = {
        "start": start,
        "reference": block,
        "recipes": {s: {f: recipes[s, f] for f in v["forms"]} for s, v in sites.items()},
    }
    return instance


def materialise(instance, plan):
    payload = instance["machine_block"]
    issues = []
    for s, row in plan.items():
        form = row["form"]
        units = instance["sites"][s]["forms"][form]
        for u, (e, op, order) in zip(units, payload["recipes"][s][form], strict=True):
            t = row["times"][u["atoms"][0]]
            issues.append((t, order, e, op))
    bundles = [{} for _ in payload["reference"]]
    for t, _, e, op in sorted(issues):
        bundles[t - payload["start"]].setdefault(e, []).append(list(op))
    return bundles


def check_machine(instance, left, right):
    block = instance["machine_block"]["reference"]
    return same(block, materialise(instance, left)) and same(block, materialise(instance, right))


def write_kernel(kernel, instance, plan, output, *, boundary_pauses=False):
    payload = instance["machine_block"]
    start = payload["start"]
    end = start + len(payload["reference"])
    bundles = kernel["instrs"]
    if bundles[start:end] != payload["reference"]:
        raise ValueError("kernel does not contain the instance's reference block")
    result = kernel | {"instrs": bundles[:start] + materialise(instance, plan) + bundles[end:]}
    if boundary_pauses:
        result["instrs"] = [{"flow": [["pause"]]}, *result["instrs"], {"flow": [["pause"]]}]
    output.write_text(json.dumps(result))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="kind", required=True)
    small = sub.add_parser("tiny")
    machine = sub.add_parser("machine")
    machine.add_argument("kernel", type=Path)
    machine.add_argument("scheduler", type=Path)
    machine.add_argument("--cycle", type=int, required=True)
    machine.add_argument("--engine", required=True)
    machine.add_argument("--slot", type=int, required=True)
    machine.add_argument("--lookback", type=int, default=2)
    stored = sub.add_parser("stored-machine")
    stored.add_argument("path", type=Path)
    stored.add_argument("--wrapped-kernel", type=Path, help="gzip JSON with two boundary pauses")
    stored.add_argument("--out-kernel", type=Path)
    for item in (small, machine, stored):
        item.add_argument("--instance", type=Path)
        item.add_argument("--report", type=Path)
    machine.add_argument("--out-kernel", type=Path)
    machine.add_argument("--boundary-pauses", action="store_true",
                         help="match the two pause wrappers, solve in SSA time, restore the wrappers on output")
    for item in (machine, stored):
        item.add_argument("--count-bounds", action="store_true",
                          help="project physical forms to Stage 1, fold checked counts, then solve exact Stage 2")
    args = p.parse_args()
    if args.kind == "stored-machine" and bool(args.wrapped_kernel) != bool(args.out_kernel):
        p.error("stored-machine requires --wrapped-kernel and --out-kernel together")
    if args.kind == "tiny":
        instance, check = tiny()
    else:
        if args.kind == "machine":
            data = load(args.kernel, args.scheduler, boundary_pauses=args.boundary_pauses)
            instance = machine_region(data, args.cycle, args.engine, args.slot, args.lookback)
        else:
            if args.path.suffix == ".gz":
                with gzip.open(args.path, "rt") as f:
                    instance = json.load(f)
            else:
                instance = json.loads(args.path.read_text())

        def check(left, right):
            return check_machine(instance, left, right)

    if args.instance:
        args.instance.write_text(json.dumps(instance, indent=2))
    if getattr(args, "count_bounds", False):
        from solver.count_bounds.physical_region import solve

        report, plan = solve(instance)
        if plan is None or not check(witness(instance), plan):
            raise ValueError("exact physical schedule did not pass boundary transfer")
    else:
        report, plan = analyse(instance, boundary_check=check)
    if args.kind == "machine" and args.out_kernel:
        write_kernel(data[0], instance, plan, args.out_kernel, boundary_pauses=args.boundary_pauses)
    elif args.kind == "stored-machine" and args.out_kernel:
        with gzip.open(args.wrapped_kernel, "rt") as file:
            kernel = json.load(file)
        pause = {"flow": [["pause"]]}
        bundles = kernel["instrs"]
        if len(bundles) < 3 or bundles[0] != pause or bundles[-1] != pause:
            p.error("expected two boundary pauses in the wrapped kernel archive")
        write_kernel(kernel | {"instrs": bundles[1:-1]}, instance, plan, args.out_kernel)
    text = json.dumps(report, indent=2)
    if args.report:
        args.report.write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
