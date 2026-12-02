"""Choose global R16/R17/R18 emission modes for a fixed tree-access plan.

CP-SAT selects single-axis calibration points and then ranks unseen combinations
by the sum of the measured single-axis effects. Real builds decide the winner.
"""

from math import prod
import multiprocessing
import os


MODES = {
    "reassociate_gather_xor": (False, True),
    "index_early_terms": ("none", "final", "first-gather"),
    "select_xor_pushdown": ("none", "first-pass", "all"),
}


def seed_rewrites(plan):
    """Explicit rewrite choices recorded on a seed. Legacy access lists carry no options."""
    if not isinstance(plan, dict):
        return {}
    recorded = plan.get("build_options", {})
    if not isinstance(recorded, dict):
        raise ValueError("seed build_options must be an object")
    selected = {name: recorded[name] for name in MODES if name in recorded}
    for name, value in selected.items():
        allowed = MODES[name]
        if type(value) is not type(allowed[0]) or value not in allowed:
            raise ValueError(f"unsupported seed rewrite {name}={value!r}")
    return selected


def _propose(seed, seen, effects, calibration):
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    total = prod(map(len, MODES.values()))
    rank = 0
    delta = 0
    changed = []
    variables = []
    for axis, (name, modes) in enumerate(MODES.items()):
        flags = [model.NewBoolVar(f"{name}_{mode}") for mode in modes]
        variables.append(flags)
        model.AddExactlyOne(flags)
        rank = rank * len(modes) + sum(i * flag for i, flag in enumerate(flags))
        for mode, flag in zip(modes, flags):
            if mode != seed[axis]:
                changed.append(flag)
                if not calibration:
                    effect = effects.get((name, mode))
                    if effect is None:  # No measured effect for an over-budget single-axis build.
                        model.Add(flag == 0)
                    else:
                        delta += effect * flag
    for point in seen:
        model.AddBoolOr(
            [flags[modes.index(mode)].Not() for flags, modes, mode in zip(variables, MODES.values(), point)]
        )
    if calibration:
        model.Add(sum(changed) == 1)
    else:
        model.Add(sum(changed) >= 2)
    # Every point has a unique rank below total, so the tie-break cannot
    # displace a point with a better predicted cycle count.
    model.Minimize(total * delta + rank)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.Solve(model)
    if status == cp_model.INFEASIBLE:
        return None
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"rewrite choice solver: {solver.StatusName(status)}")
    point = tuple(
        next(mode for mode, flag in zip(modes, flags) if solver.Value(flag))
        for modes, flags in zip(MODES.values(), variables)
    )
    return point, None if calibration else solver.Value(delta)


def _measure(rows, options):
    from generate_ssa_kernel import scored_cycle_counts
    from kernel_build_args import build_kernel_with_args
    import scheduler_rs

    try:
        instrs, stats = build_kernel_with_args(
            emission_plan=rows, verbose=False, output_json=os.devnull, use_git_sha=False, **options
        )
        return (
            None
            if stats["budget_exceeded"]
            else scored_cycle_counts(instrs, stats, values_only=options.get("values_only", True))
        )
    except scheduler_rs.ScratchBudgetExceeded:
        return None


def search(rows, options, *, budget=8):
    """Return (winning full build options, trace); budget counts builds including the seed.

    The caller supplies the three starting modes and all scheduling options.
    Ties retain the earliest measured winner. A mode whose calibration fails
    the scratch budget is excluded from the additive model.
    """
    if type(budget) is not int or budget < 1:
        raise ValueError("rewrite budget must include at least one build for the seed")
    options = {"values_only": True} | options
    seed = tuple(options[name] for name in MODES)
    if any(mode not in choices for mode, choices in zip(seed, MODES.values())):
        raise ValueError(f"unsupported seed rewrite modes {seed}")
    best_options = dict(options)
    seed_score = _measure(rows, best_options)
    if seed_score is None:
        raise ValueError("rewrite seed exceeds the scratch budget")
    best_score = seed_score
    best = seed_score["cycles"]
    trace = {
        "seed_cycles": best,
        "best_cycles": best,
        "seed_score": seed_score,
        "best_score": seed_score,
        "best_origin": "seed",
        "builds": 1,
        "proposals": [],
    }
    if budget == 1:
        return best_options, trace

    seen = [seed]
    effects = {}
    calibration_count = sum(len(modes) - 1 for modes in MODES.values())
    # The native scheduler and pip OR-Tools must not load in the same process.
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        while len(seen) < budget:
            calibration = len(seen) <= calibration_count
            proposal = pool.apply(_propose, (seed, seen, effects, calibration))
            if proposal is None:
                break
            point, delta = proposal
            modes = dict(zip(MODES, point))
            build_options = options | modes
            measured_score = _measure(rows, build_options)
            cycles = measured_score["cycles"] if measured_score is not None else None
            seen.append(point)
            origin = "cp_sat_calibration" if calibration else "cp_sat_combination"
            if calibration and cycles is not None:
                changed = next(name for name, mode in modes.items() if mode != options[name])
                effects[changed, modes[changed]] = cycles - trace["seed_cycles"]
            trace["proposals"].append(
                {
                    "origin": origin,
                    "modes": modes,
                    "predicted_delta": delta,
                    "simulator_cycles": cycles,
                    "score": measured_score,
                }
            )
            if cycles is not None and cycles < best:
                best, best_options, best_score = cycles, build_options, measured_score
                trace["best_origin"] = origin
    trace.update(builds=len(seen), best_cycles=best, best_score=best_score)
    return best_options, trace
