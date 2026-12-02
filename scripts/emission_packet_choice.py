"""Choose the depth-5/6 packet prefix before scheduling a full-size access plan.

The 3-word packet probe supplies a prior for issued slots. Successful schedules
update it. Scratch and elapsed cycles are measured for each proposed count.
"""

import multiprocessing
import os
from fractions import Fraction

from scripts.emission_structure import CAP, ISSUE_CAPACITY, VLEN

CAPACITY = {**ISSUE_CAPACITY, "store": CAP["store"]}
# Frozen-machine fragment: 12 input vectors + 13 constants, 96 scalar XORs,
# and 12 output vectors. Each query replaces 16 loads with 8, and adds one
# address FMA, 24 scalar moves and a flow select. The compute estimate charges
# the new address work in full, before credit for eliminated gather arithmetic.
SETUP = {"load": 25, "compute": 96, "flow": 0, "store": 12}
PER_GROUP = {"load": -8, "compute": VLEN + 24, "flow": 1, "store": 0}


def seed_packet_options(plan):
    """The explicit plan field takes precedence over a recorded build option."""
    if not isinstance(plan, dict):
        return {}
    recorded = plan.get("build_options", {})
    keys = (
        "packet_groups",
        "packet_levels",
        "packet_layout",
        "packet_third_level_groups",
        "packet_records",
        "shallow_packet_groups",
        "raw_root_groups",
    )
    return {k: plan[k] if k in plan else recorded[k] for k in keys if k in plan or k in recorded}


def _base_demand(observations):
    zero = observations[0]
    if "demand" in zero:
        return zero["demand"]
    # The zero-prefix control exceeded scratch. Estimate its nominal demand
    # from a measured positive prefix for ranking; its measured score stays absent.
    positive = next(r for r in observations if r.get("demand"))
    return {k: max(0, positive["demand"][k] - SETUP[k] - positive["packet_groups"] * PER_GROUP[k]) for k in CAPACITY}


def propose(groups, observations):
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    count = model.NewIntVar(0, groups, "packet_groups")
    active = model.NewBoolVar("pack_tree")
    model.Add(count >= active)
    model.Add(count <= groups * active)
    for row in observations:
        model.Add(count != row["packet_groups"])

    baseline = _base_demand(observations)
    measured = sorted(
        (r for r in observations if r.get("demand") and r["packet_groups"] > 0), key=lambda r: r["packet_groups"]
    )
    cycles = model.NewIntVar(0, sum(baseline.values()) * (groups + 1), "issue_cycles")
    for engine, capacity in CAPACITY.items():
        slope = Fraction(PER_GROUP[engine])
        setup = SETUP[engine]
        if measured:
            low, high = measured[0], measured[-1]
            # The widest successful pair separates the one-time setup from
            # the per-group cost. With one sample only the intercept is fitted.
            if low is not high:
                slope = Fraction(
                    high["demand"][engine] - low["demand"][engine], high["packet_groups"] - low["packet_groups"]
                )
            setup = low["demand"][engine] - baseline[engine] - slope * low["packet_groups"]
        scale = slope.denominator
        model.Add(
            scale * capacity * cycles
            >= scale * baseline[engine] + int(scale * setup) * active + slope.numerator * count
        )
    model.Minimize((groups + 1) * cycles + count)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.Solve(model)
    if status == cp_model.INFEASIBLE:
        return None
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"packet count solver: {solver.StatusName(status)}")
    return solver.Value(count), solver.Value(cycles)


def measure(rows, options, count):
    import scheduler_rs
    from generate_ssa_kernel import scored_cycle_counts, validate_kernel
    from kernel_build_args import build_kernel_with_args

    trial = {"values_only": True} | options | {"packet_groups": count}
    try:
        instrs, stats = build_kernel_with_args(
            emission_plan=rows, verbose=False, output_json=os.devnull, use_git_sha=False, **trial
        )
    except scheduler_rs.ScratchBudgetExceeded as exc:
        return {"scratch_exceeded": True, "detail": str(exc)}
    if stats["budget_exceeded"]:
        return {"scratch_exceeded": True, "peak_live": stats.get("peak_live")}
    if not validate_kernel(instrs, 10, 256, 16, 123, values_only=trial["values_only"]):
        raise ValueError(f"packet_groups={count} failed simulator validation (values_only={trial['values_only']})")
    accounted = scored_cycle_counts(instrs, stats, values_only=trial["values_only"])
    slots = {e: sum(len(bundle.get(e, ())) for bundle in instrs) for e in ("load", "flow", "store", "alu", "valu")}
    return {
        "cycles": accounted["cycles"],
        "simulator_cycles": accounted["cycles"],
        "score_kind": accounted.get("score_kind"),
        "samples": accounted.get("samples"),
        "static_nonempty_bundles": accounted.get("static_nonempty_bundles"),
        "scheduled_cycles": accounted["scheduled_cycles"],
        "cycle_format": accounted["cycle_format"],
        "peak_live": stats.get("peak_live"),
        "transform_sites": stats.get("transform_sites", []),
        **{
            key: stats[key]
            for key in (
                "early_branch_bit_sites",
                "route_lane_sites",
                "route_lane_requested",
                "route_lane_selected",
                "route_lane_selected_source",
                "route_lane_requested_sites",
                "route_lane_selected_sites",
                "route_lane_selected_sources",
                "route_lane_refused_reason",
                "pure_cse_candidates",
                "pure_cse_selected",
                "pure_cse_signature",
            )
            if key in stats
        },
        "demand": {
            "load": slots["load"],
            "store": slots["store"],
            "flow": slots["flow"],
            "compute": slots["alu"] + VLEN * slots["valu"],
        },
    }


def search(rows, options, budget):
    """Budget counts positive-prefix builds. The zero-prefix control is always measured."""
    if budget < 0:
        raise ValueError("packet budget must be nonnegative")
    options = {"values_only": True} | options
    groups = len(rows[0])
    baseline = {"packet_groups": 0, **measure(rows, options, 0)}
    history = [baseline]
    seed_count = options.get("packet_groups", 0)
    seed = baseline
    if seed_count:
        seed = {"packet_groups": seed_count, **measure(rows, options, seed_count)}
        history.append(seed)
    if "simulator_cycles" not in seed:
        raise ValueError(f"packet seed with {seed_count} groups exceeded scratch")
    winner = seed
    if baseline.get("simulator_cycles", float("inf")) < winner["simulator_cycles"]:
        winner = baseline
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        for _ in range(min(budget, groups) - int(bool(seed_count))):
            count, estimate = pool.apply(propose, (groups, history))
            row = {"packet_groups": count, "model_issue_cycles": estimate, **measure(rows, options, count)}
            history.append(row)
            score = row.get("simulator_cycles")
            print(f"packet groups {count}: {score if score is not None else 'over scratch budget'}", flush=True)
            if score is not None and score < winner["simulator_cycles"]:
                winner = row
    return options | {"packet_groups": winner["packet_groups"]}, {
        "values_only": options["values_only"],
        "seed_cycles": seed["simulator_cycles"],
        "control_cycles": baseline.get("simulator_cycles"),
        "best_cycles": winner["simulator_cycles"],
        "packet_groups": winner["packet_groups"],
        "proposals": history,
    }


def neighboring_counts(rows, table, step):
    """One transfer of encoding counts in any choice round; retain other rows' placement."""
    from solver.emission_plan import allowed_encodings
    from scripts.emission_structure import issue_demand

    def demand(candidate):
        counts = table.predict(candidate)
        return issue_demand(counts) | {"store": counts["store"]}

    base = demand(rows)
    trials = []
    for r in table.context.choice_rounds():
        row = rows[r]
        for old in sorted(set(row)):
            indices = [i for i, encoding in enumerate(row) if encoding == old]
            if len(indices) < step:
                continue
            for new in allowed_encodings(table.context.depth(r)):
                if new == old:
                    continue
                trial = rows.copy()
                trial[r] = row.copy()
                for i in indices[-step:]:
                    trial[r][i] = new
                predicted = demand(trial)
                trials.append((trial, {k: predicted[k] - base[k] for k in CAPACITY}))
    return trials


def _joint_propose(tree_deltas, packet_demand, excluded):
    """Jointly choose tree and packet costs. Dropping a count on one tree leaves it legal elsewhere."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    tree = model.NewIntVar(0, len(tree_deltas) - 1, "tree_count_transfer")
    # Zero-prefix control was measured by the fixed-access search.
    count = model.NewIntVar(1, len(packet_demand) - 1, "positive_packet_prefix")
    if excluded:
        model.AddForbiddenAssignments([tree, count], excluded)
    bounds = {}
    for engine, capacity in CAPACITY.items():
        a = [d[engine] for d in tree_deltas]
        b = [d[engine] for d in packet_demand]
        transfer = model.NewIntVar(min(a), max(a), f"transfer_{engine}")
        use = model.NewIntVar(min(b), max(b), f"prefix_{engine}")
        model.AddElement(tree, a, transfer)
        model.AddElement(count, b, use)
        bounds[engine] = (max(a) + max(b), transfer + use)
    horizon = max(max(0, upper) for upper, _ in bounds.values()) + 1
    cycles = model.NewIntVar(0, horizon, "projected_issue_cycles")
    for engine, (_, expression) in bounds.items():
        model.Add(cycles * CAPACITY[engine] >= expression)
    model.Minimize((cycles * len(tree_deltas) + tree) * len(packet_demand) + count)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.Solve(model)
    if status == cp_model.INFEASIBLE:
        return None
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"joint packet solver: {solver.StatusName(status)}")
    return solver.Value(tree), solver.Value(count), solver.Value(cycles)


def joint_search(rows, options, table, fixed_search, budget):
    """Retune shallow tree choices and packet coverage together after the matched-prefix study.

    Each CP-SAT proposal selects one transfer of group counts at any shallow
    round and a packet prefix in the same solve. For measured prefixes the
    resource vector is exactly the issued demand on the original tree mix.
    Unmeasured prefixes use the nearest measured positive prefix plus the
    fragment's marginal cost, or the prior when none fits. Each new mix is
    scored directly against the best complete schedule.
    """
    from solver.emission_plan import plan_document

    observations = fixed_search["proposals"]
    valid = [r for r in observations if r.get("demand") and r["packet_groups"]]
    base_demand = _base_demand(observations)
    packet_demand = [base_demand]
    for count in range(1, len(rows[0]) + 1):
        if valid:
            near = min(valid, key=lambda r: abs(r["packet_groups"] - count))
            predicted = {k: near["demand"][k] + (count - near["packet_groups"]) * PER_GROUP[k] for k in CAPACITY}
        else:
            predicted = {k: base_demand[k] + SETUP[k] + count * PER_GROUP[k] for k in CAPACITY}
        packet_demand.append(predicted)
    best, best_rows = fixed_search["best_cycles"], rows
    best_count = fixed_search["packet_groups"]
    # Search around the best *positive* packet point, keeping the global incumbent
    # separately. Activation can cost cycles until shallow tree choices move with it.
    anchor_rows = rows
    anchor_score = min((r["simulator_cycles"] for r in valid), default=float("inf"))
    corrections = dict.fromkeys(CAPACITY, 0)
    tested = set()
    trace = []
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        for iteration in range(budget):
            step = max(1, len(rows[0]) // (4 << (iteration % 4)))
            trials = neighboring_counts(anchor_rows, table, step)
            keys = [tuple(map(tuple, candidate)) for candidate, _ in trials]
            excluded = [
                (i, count)
                for i, key in enumerate(keys)
                for count in range(1, len(packet_demand))
                if (key, count) in tested
            ]
            if not trials:
                continue
            anchored = [{k: v + corrections[k] for k, v in demand.items()} for demand in packet_demand]
            proposal = pool.apply(_joint_propose, ([d for _, d in trials], anchored, excluded))
            if proposal is None:
                continue
            index, count, estimate = proposal
            candidate = trials[index][0]
            tested.add((keys[index], count))
            result = measure(candidate, options, count)
            trace.append(
                {
                    "packet_groups": count,
                    "model_issue_cycles": estimate,
                    "plan": plan_document(candidate, table.context.forest_height),
                    **result,
                }
            )
            score = result.get("simulator_cycles")
            print(
                f"joint packet/tree proposal {iteration + 1}, groups {count}: {score or 'over scratch budget'}",
                flush=True,
            )
            if score is not None and score < anchor_score:
                anchor_rows, anchor_score = candidate, score
                corrections = {k: result["demand"][k] - packet_demand[count][k] for k in CAPACITY}
            if score is not None and score < best:
                best_rows, best_count, best = candidate, count, score
    return (
        best_rows,
        options | {"packet_groups": best_count},
        {"best_cycles": best, "packet_groups": best_count, "proposals": trace},
    )
