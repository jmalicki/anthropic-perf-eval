"""Calibrate, propose and measure full-size carried pointer coverage."""

import argparse
import hashlib
import json
from pathlib import Path

from solver.emission_plan import expand_plan

SEED = Path("docs/studies/stage1-packet-935-plan.json")
MODES = ("window", "scalar", "window-flow", "window-7", "window-8")
ENGINES = ("alu", "valu", "load", "store", "flow")


def write(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n")


def build(out, mode, start=None, count=0, save=None):
    import scheduler_rs
    from generate_ssa_kernel import check_executed_cycles, scored_cycle_counts, save_kernel_to_json, validate_kernel
    from kernel_build_args import args_to_build_kwargs

    seed = json.loads(SEED.read_text())
    rounds, batch, height = seed["rounds"], seed["groups"] * 8, seed["forest_height"]
    layout = {"window-7": 7, "window-8": 8}.get(mode)
    build_mode = "window" if layout else "off" if mode == "signed" else mode
    options = seed["build_options"] | {"deep_pointer_mode": build_mode}
    if mode != "signed":
        options.update(pure_cse_classes=None, pure_cse_signature=None)
    if mode in MODES:
        options["deep_pointer_prefix"] = [count if r == start else 0 for r in range(rounds)]
    row = {"mode": mode, "start": start, "count": count}
    ssa = out / "latest.ssa.json"
    try:
        kwargs = args_to_build_kwargs(
            emission_plan=expand_plan(seed, rounds, batch // 8, height),
            output_json=str(ssa),
            **options,
        )
        instructions, stats = scheduler_rs.build_tick_tock_kernel_ssa(
            **(kwargs | {"verbose": False}),
            _deep_pointer_research_header=layout,
        )
    except scheduler_rs.ScratchBudgetExceeded as error:
        row["refused"] = str(error)
        return row
    if stats["budget_exceeded"]:
        return row | {"refused": "scratch budget exceeded"}
    accounted = scored_cycle_counts(
        instructions,
        stats,
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        values_only=options.get("values_only", True),
    )
    cycles = accounted["cycles"]
    if mode != "window-7" and not validate_kernel(instructions, height, batch, rounds, 123):
        raise ValueError(f"local validation failed for {row}")
    if mode == "window-7":
        from upstream.tests.frozen_problem import (
            DebugInfo,
            Input,
            Machine,
            N_CORES,
            Tree,
            build_mem_image,
            reference_kernel2,
        )
        import random

        random.seed(123)
        tree = Tree.generate(height)
        memory = build_mem_image(tree, Input.generate(tree, batch, rounds))
        machine = Machine(memory, instructions, DebugInfo(scratch_map={}), n_cores=N_CORES)
        machine.enable_pause = False
        machine.enable_debug = False
        machine.run()
        result = list(reference_kernel2(memory))[-1]
        values = memory[6]
        if machine.mem[values : values + batch] != result[values : values + batch]:
            raise ValueError(f"upstream validation failed for {row}")
        check_executed_cycles(machine.cycle, instructions, "the upstream simulator")
    digest = hashlib.sha256(json.dumps(instructions, sort_keys=True).encode()).hexdigest()
    row |= {
        "available": stats["deep_pointer_available"],
        "selected": stats["deep_pointer_selected"],
        "cycles": cycles,
        "scheduled_cycles": accounted["scheduled_cycles"],
        "cycle_format": accounted["cycle_format"],
        "peak": stats["peak_live"],
        "slots": {e: sum(len(bundle.get(e, ())) for bundle in instructions) for e in ENGINES},
        "vloads": sum(op[0] == "vload" for bundle in instructions for op in bundle.get("load", ())),
        "digest": digest,
    }
    if save:
        kernel = out / f"{save}.kernel.json"
        save_kernel_to_json(instructions, kernel, height, batch, rounds, 123)
        if layout:
            write(kernel, json.loads(kernel.read_text()) | {"required_tree_base": layout})
        ssa.replace(out / f"{save}.ssa.json")
        overrides = {
            name: options.get(name)
            for name in ("pure_cse_classes", "pure_cse_signature", "deep_pointer_mode", "deep_pointer_prefix")
        }
        write(
            out / f"{save}.plan.json",
            seed | overrides | {"build_options": options} | ({"required_tree_base": layout} if layout else {}),
        )
    return row


def calibrate(out):
    rows = [build(out, "signed", save="935-control"), build(out, "off", save="all-cse-control")]
    for mode in MODES:
        catalog = build(out, mode)
        for start, cap in enumerate(catalog["available"]):
            if cap:
                counts = {1, cap}
                if mode == "window-flow":
                    counts.add(max(1, cap // 2))
                for count in sorted(counts):
                    row = build(out, mode, start, count)
                    rows.append(row)
                    print(row, flush=True)
                    write(out / "calibration.json", rows)


def propose(out):
    from ortools.sat.python import cp_model

    calibration = json.loads((out / "calibration.json").read_text())
    proposals = []
    for mode in MODES:
        matched = [r for r in calibration if r["mode"] == mode and "cycles" in r]
        points = []
        for start in sorted({r["start"] for r in matched}):
            measurements = sorted((r for r in matched if r["start"] == start), key=lambda r: r["count"])
            cap = measurements[-1]["count"]
            for quota in sorted({cap, *(q for q in (2, 4, 8, 16, 24, 28) if q < cap)}):
                lo = max((r for r in measurements if r["count"] <= quota), key=lambda r: r["count"])
                hi = min((r for r in measurements if r["count"] >= quota), key=lambda r: r["count"])
                slots = {
                    e: lo["slots"][e]
                    + round(
                        (hi["slots"][e] - lo["slots"][e]) * (quota - lo["count"]) / max(1, hi["count"] - lo["count"])
                    )
                    for e in ENGINES
                }
                demands = (
                    (slots["alu"] + 8 * slots["valu"], 60),
                    (slots["load"], 2),
                    (slots["store"], 2),
                    (slots["flow"], 1),
                )
                estimate = max((need + capacity - 1) // capacity for need, capacity in demands)
                points.append((start, quota, estimate))
        for goal in ("partial", "all"):
            model = cp_model.CpModel()
            choices = [model.NewBoolVar(f"start={start} quota={count}") for start, count, _ in points]
            if not choices:
                continue
            model.AddExactlyOne(choices)
            if goal == "partial":
                full_counts = {start: max(c for r, c, _ in points if r == start) for start, _, _ in points}
                model.Add(sum(flag for flag, (r, c, _) in zip(choices, points) if c < full_counts[r]) == 1)
            model.Minimize(sum(flag * (100 * estimate - count) for flag, (_, count, estimate) in zip(choices, points)))
            solver = cp_model.CpSolver()
            solver.parameters.num_workers = 1
            for _ in range(4):
                if solver.Solve(model) != cp_model.OPTIMAL:
                    break
                idx = next(i for i, flag in enumerate(choices) if solver.BooleanValue(flag))
                start, count, estimate = points[idx]
                proposal = {"mode": mode, "start": start, "count": count, "estimate": estimate}
                if proposal not in proposals:
                    proposals.append(proposal)
                model.Add(choices[idx] == 0)
    write(out / "proposals.json", proposals)


def measure(out):
    rows = json.loads((out / "calibration.json").read_text())
    for point in json.loads((out / "proposals.json").read_text()):
        mode, start, count = (point[key] for key in ("mode", "start", "count"))
        if any(r["mode"] == mode and r["start"] == start and r["count"] == count for r in rows):
            continue
        row = point | build(out, mode, start, count)
        rows.append(row)
        print(row, flush=True)
        write(out / "trials.json", rows)
    for mode in MODES:
        active = [r for r in rows if r["mode"] == mode and "cycles" in r]
        if not active:
            continue
        best = min(active, key=lambda r: (r["cycles"], r["peak"]))
        replay = build(out, mode, best["start"], best["count"], save=f"best-{mode}")
        if replay["digest"] != best["digest"]:
            raise ValueError(f"{mode} winner replay differs")
    write(out / "trials.json", rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("calibrate", "propose", "measure"))
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    args.out.mkdir(exist_ok=True, parents=True)
    {"calibrate": calibrate, "propose": propose, "measure": measure}[args.phase](args.out)
