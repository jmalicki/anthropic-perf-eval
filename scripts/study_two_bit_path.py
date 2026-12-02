"""Measure Stage 1 CP-SAT choices for two-bit path updates on a fixed seed."""

import argparse
import json
import math
import multiprocessing
from pathlib import Path

from scripts.emission_memory_choices import AFFINE_RULE, TERMINALS, TWO_BIT_PREFIX as PREFIX, TWO_BIT_RULE as RULE
from solver.emission_plan import expand_plan

ENGINES = ("alu", "valu", "load", "store", "flow")


def configure(seed, prefix):
    rules = seed.get("transform", seed["build_options"].get("transform")) or []
    after_affine = max((i + 1 for i, rule in enumerate(rules) if rule == AFFINE_RULE), default=0)
    index = next(
        (i for i, rule in enumerate(rules) if i >= after_affine and (rule == "pack-xor" or rule in TERMINALS)),
        len(rules),
    )
    transforms = [*rules[:index], RULE, *rules[index:]]
    options = seed["build_options"] | {"transform": transforms, PREFIX: prefix}
    result = seed | {"transform": transforms, PREFIX: prefix, "build_options": options}
    if any(prefix) and (seed.get("address_forms") or options.get("address_forms")):
        options["address_forms"] = None
        result["address_forms"] = None
    return result


def measure(seed, out, save=None):
    import scheduler_rs
    from generate_ssa_kernel import scored_cycle_counts, save_kernel_to_json, validate_kernel
    from kernel_build_args import build_kernel_with_args

    rounds, groups, height = (seed[key] for key in ("rounds", "groups", "forest_height"))
    rows = expand_plan(seed, rounds, groups, height)
    options = seed["build_options"]
    scheduler_dump = str(out / f"{save}.ssa.json") if save else None
    prefix = options.get(PREFIX, [0] * rounds)
    try:
        instrs, stats = build_kernel_with_args(
            **options,
            output_json=scheduler_dump,
            emission_plan=rows,
            verbose=False,
        )
    except scheduler_rs.ScratchBudgetExceeded as error:
        return {PREFIX: prefix, "refused": str(error)}, None
    if stats["budget_exceeded"]:
        return {PREFIX: prefix, "refused": "scratch budget exceeded"}, None
    if not validate_kernel(instrs, height, groups * 8, rounds, 123, values_only=options.get("values_only", True)):
        raise ValueError(f"two-bit path validation failed at prefix {prefix}")
    candidates = {int(r): int(n) for r, n in stats["two_bit_path_candidates"]}
    selected = dict(stats["transform_sites"]).get(RULE)
    if selected is not None and selected != sum(min(prefix[r], n) for r, n in candidates.items()):
        raise ValueError("two-bit path compiler hits differ from requested eligible prefixes")
    row = {
        PREFIX: prefix,
        **scored_cycle_counts(
            instrs,
            stats,
            forest_height=height,
            batch_size=groups * 8,
            rounds=rounds,
            values_only=options.get("values_only", True),
        ),
        "peak": stats["peak_live"],
        "candidates": candidates,
        "selected": selected or 0,
        "slots": {key: sum(len(bundle.get(key, ())) for bundle in instrs) for key in ENGINES},
    }
    if save:
        save_kernel_to_json(
            instrs,
            out / f"{save}.kernel.json",
            height,
            groups * 8,
            rounds,
            123,
            values_only=options.get("values_only", True),
        )
    return row, instrs


def propose(available, seen, control, penalties, only_round=None):
    """Choose integer per-round quotas using throughput and observed scheduling cost."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    counts = [model.NewIntVar(0, cap, f"round_{r}") for r, cap in available.items()]
    total = sum(counts)
    model.Add(total >= 1)
    if only_round is not None:
        for r, count in zip(available, counts):
            if r != only_round:
                model.Add(count == 0)
    model.AddForbiddenAssignments(counts, seen)
    floor = model.NewIntVar(0, 2 * control["cycles"], "capacity_floor")
    slots = control["slots"]
    model.Add(60 * floor >= slots["alu"] + 8 * slots["valu"] - 8 * total + 8)
    model.Add(floor >= slots["flow"] + 2 * total)
    model.Add(2 * floor >= slots["load"] + 1)
    model.Add(2 * floor >= slots["store"])
    penalty = sum(count * penalties[r] for r, count in zip(available, counts))
    model.Minimize((sum(available.values()) + 1) * (floor + penalty) - total)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.Solve(model)
    if status == cp_model.INFEASIBLE:
        return None
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"two-bit path CP-SAT: {solver.StatusName(status)}")
    return tuple(solver.Value(count) for count in counts), solver.Value(floor)


def search(seed, out, budget):
    control, original = measure(seed, out, "control")
    if original is None:
        raise ValueError("control does not fit scratch")
    zero = [0] * seed["rounds"]
    discovery, unchanged = measure(configure(seed, zero), out)
    if original != unchanged:
        raise ValueError("candidate discovery changed the machine program")
    available = discovery["candidates"]
    rows = [control | {"source": "control"}, discovery | {"source": "discovery"}]

    def prefix(values):
        result = zero.copy()
        for r, n in zip(available, values):
            result[r] = n
        return result

    best_plan, best = seed, control

    def evaluate(point, source, predicted=None):
        nonlocal best_plan, best
        plan = configure(seed, prefix(point))
        row, _ = measure(plan, out)
        rows.append(row | {"source": source, "predicted_floor": predicted})
        if row.get("cycles", float("inf")) < best["cycles"]:
            best_plan, best = plan, row
        return row

    seen = [tuple(0 for _ in available)]
    penalties = {}
    for i, (r, cap) in enumerate(available.items()):
        samples = [1, cap // 2] if cap >= 8 else [1]
        penalties[r] = 0
        for quota in samples:
            point = tuple(quota if j == i else 0 for j in range(len(available)))
            row = evaluate(point, "calibration")
            delta = row.get("cycles", 2 * control["cycles"]) - control["cycles"]
            penalties[r] = max(penalties[r], math.ceil(delta / quota))
            seen.append(point)
    if available and budget:
        # Give each eligible round one isolated CP-SAT proposal. A broad
        # cheap-looking axis cannot crowd out a narrow but different round.
        isolated = [r for r, cap in sorted(available.items(), key=lambda item: item[1]) if cap > 1]
        candidate_scopes = (isolated + [None] * budget)[:budget]
        with multiprocessing.get_context("spawn").Pool(1) as pool:
            for only_round in candidate_scopes:
                proposal = pool.apply(propose, (available, seen, control, penalties, only_round))
                if proposal is None:
                    continue
                point, predicted = proposal
                seen.append(point)
                evaluate(point, "CP-SAT", predicted)
    replay, _ = measure(best_plan, out, "winner")
    if replay != best:
        raise RuntimeError("winner replay changed its measured outcome")
    (out / "winner.plan.json").write_text(json.dumps(best_plan, indent=2) + "\n")
    (out / "trials.json").write_text(json.dumps(rows, indent=2) + "\n")
    print(f"Two-bit path Stage 1: {control['cycles']} to {best['cycles']} cycles")
    return best_plan, {"seed_cycles": control["cycles"], "best_cycles": best["cycles"], "proposals": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("seed", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--budget", type=int, default=6)
    args = parser.parse_args()
    if args.budget < 0:
        parser.error("--budget must be nonnegative")
    seed = json.loads(args.seed.read_text())
    if RULE in (seed.get("transform", seed["build_options"].get("transform")) or []):
        parser.error("the seed must precede the two-bit path transform")
    args.out.mkdir(parents=True, exist_ok=True)
    search(seed, args.out, args.budget)
