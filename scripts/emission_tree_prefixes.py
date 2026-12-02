"""Select deep, raw-root and per-visit shallow packet prefixes before scheduling.

Single-axis measurements calibrate setup and marginal costs. CP-SAT then minimizes
predicted cycles and issue demand across the joint integer domain. The estimates
rank proposals; only measured, scratch-feasible kernels can replace the seed.
"""

import itertools
import multiprocessing

from scripts.emission_packet_choice import CAPACITY, measure
from solver.emission_plan import round_depth


AXES = ("deep", "root", "shallow")


def _options(point):
    deep, root, *shallow = point
    return {"packet_groups": deep, "raw_root_groups": root, "shallow_packet_groups": shallow if any(shallow) else []}


def _features(point, groups, pairs):
    # Nonlinear per-axis terms charge setup once and allow different marginal
    # costs at low, medium and high coverage. Intersections model shared work
    # on lanes covered by both prefixes (the overlap of two prefixes is min).
    f = []
    for x in point:
        f.extend([int(x > 0), int(x == groups), x / groups])
        f.extend(max(0, x / groups - knot) for knot in (0.25, 0.5, 0.75))
    for i, j in pairs:
        a, b = point[i], point[j]
        f.extend([int(min(a, b) > 0), min(a, b) / groups])
    return f


def _fit(seed, groups, history, pairs):
    import numpy as np

    base = next(r for r in history if tuple(r["point"]) == seed)
    valid = [
        r for r in history if "simulator_cycles" in r and (r.get("origin") == "seed" or not r.get("route_lane_refused"))
    ]

    def scores(r):
        return [r["simulator_cycles"], *(r["demand"][k] / capacity for k, capacity in CAPACITY.items())]

    intercept = np.array(scores(base))
    f0 = np.array(_features(seed, groups, pairs))
    x = np.array([_features(r["point"], groups, pairs) for r in valid]) - f0
    y = np.array([scores(r) for r in valid]) - intercept
    # Ridge regression keeps unmeasured effects at zero until there is evidence.
    # All features are dimensionless and all target columns are in cycle units.
    coeff = x.T @ np.linalg.solve(x @ x.T + 0.02 * np.eye(len(valid)), y)
    return intercept - f0 @ coeff, coeff


def propose(seed, groups, history, enabled, strategy="rank", memory=None):
    """Price unmeasured legal prefixes jointly, with a deterministic diversity probe."""
    from ortools.sat.python import cp_model

    route_candidates = memory.route_candidates(history) if memory else []
    if strategy == "route_site" and not route_candidates:
        return None
    pairs = tuple(itertools.combinations(range(memory.early_start if memory else len(seed)), 2))
    feature_count = memory.early_end if memory else len(seed)
    feature_history = [{**row, "point": row["point"][:feature_count]} for row in history]
    intercept, coeff = _fit(seed[:feature_count], groups, feature_history, pairs)

    def prediction(point):
        return float(max(intercept + coeff.T @ _features(point[:feature_count], groups, pairs)))

    max_route_site = max((p[-1] for p in route_candidates), default=0)
    model = cp_model.CpModel()

    def variable(model, i):
        high = max_route_site if i >= feature_count else groups
        return model.NewIntVar(0, high, f"prefix_{i}")

    counts = [variable(model, i) for i in range(len(seed))]
    if memory is not None:
        memory.constrain(model, counts, route_candidates)
    for i in range(len(seed)):
        if i not in enabled:
            model.Add(counts[i] == seed[i])
    forbidden = [r["point"] for r in history if not r.get("skip_nogood")]
    if forbidden:
        model.AddForbiddenAssignments(counts, forbidden)
    if strategy == "calibration":
        calibrations = memory.calibrations(seed)
        if not calibrations:
            return None
        rank = model.NewIntVar(0, len(calibrations) - 1, "calibration_order")
        model.AddAllowedAssignments([*counts, rank], [(*p, i) for i, p in enumerate(calibrations)])
        model.Minimize(rank)
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        status = solver.Solve(model)
        if status == cp_model.INFEASIBLE:
            return None
        if status != cp_model.OPTIMAL:
            raise RuntimeError(f"calibration solver: {solver.StatusName(status)}")
        point = tuple(solver.Value(x) for x in counts)
        return point, prediction(point), solver.StatusName(status)

    active = []
    for i, count in enumerate(counts[:feature_count]):
        b = model.NewBoolVar(f"active_{i}")
        model.Add(count >= b)
        model.Add(count <= groups * b)
        active.append(b)
    # Scale normalized coverage by 4*groups, so the three hinges land exactly
    # at quartiles, including for group counts that are not multiples of four.
    scale = 4 * groups
    terms = []
    for i, count in enumerate(counts[:feature_count]):
        full = model.NewBoolVar(f"full_{i}")
        model.Add(count == groups).OnlyEnforceIf(full)
        model.Add(count < groups).OnlyEnforceIf(full.Not())
        terms.extend([scale * active[i], scale * full, 4 * count])
        for knot in (1, 2, 3):
            hinge = model.NewIntVar(0, scale, f"hinge_{i}_{knot}")
            model.AddMaxEquality(hinge, [0, 4 * count - knot * groups])
            terms.append(hinge)
    for i, j in pairs:
        both = model.NewBoolVar(f"both_{i}_{j}")
        model.AddMinEquality(both, [active[i], active[j]])
        overlap = model.NewIntVar(0, groups, f"overlap_{i}_{j}")
        model.AddMinEquality(overlap, [counts[i], counts[j]])
        terms.extend([scale * both, 4 * overlap])
    costs = []
    bound = 0
    for k, base in enumerate(intercept):
        weights = [round(w * 1000) for w in coeff[:, k]]
        offset = scale * round(base * 1000)
        costs.append(offset + sum(w * v for w, v in zip(weights, terms)))
        bound = max(bound, abs(offset) + scale * sum(map(abs, weights)))
    score = model.NewIntVar(-bound, bound, "predicted_scaled_millicycles")
    for cost in costs:
        model.Add(score >= cost)
    if strategy == "route_site":
        model.Add(counts[-1] > 0)
        model.Minimize(score)
    elif strategy == "mixed":
        # Require at least one strictly partial early prefix. The solver can
        # still select other rounds and change memory rules jointly.
        memory.constrain_mixed(model, counts)
        model.Minimize(score)
    elif strategy in ("corners", "pairs"):
        # Boundary combinations can remove an entire setup or change an engine
        # bottleneck. Give them their own budget even when each single-axis
        # measurement was expensive. Then cover interior level pairs.
        levels = (
            (0, groups) if strategy == "corners" else sorted({0, groups // 4, groups // 2, 3 * groups // 4, groups})
        )
        axis_levels = {
            i: (0, groups) if memory is not None and memory.is_binary(i) else levels
            for i in enabled
            if i < feature_count
        }
        for i, choices in axis_levels.items():
            model.AddAllowedAssignments([counts[i]], [(v,) for v in choices])
        novelty = []
        novelty_pairs = pairs if memory else itertools.combinations(enabled, 2)
        for i, j in novelty_pairs:
            if i not in axis_levels or j not in axis_levels:
                continue
            observed = {(r["point"][i], r["point"][j]) for r in history}
            fresh = model.NewBoolVar(f"new_pair_{i}_{j}")
            model.AddAllowedAssignments(
                [counts[i], counts[j], fresh],
                [(a, b, int((a, b) not in observed)) for a in axis_levels[i] for b in axis_levels[j]],
            )
            novelty.append(fresh)
        # Lexicographic: cover the most unmeasured level pairs, then take
        # the fastest fitted point among those tied on experimental coverage.
        model.Minimize(score - (2 * bound + 1) * sum(novelty))
    elif strategy == "local":
        # Check nearby prefix boundaries on the actual measured winner. A
        # global smooth fit may undervalue a narrow scheduling improvement.
        incumbent = min(
            (
                r
                for r in history
                if "simulator_cycles" in r
                and (r.get("origin") == "seed" or not r.get("route_lane_refused"))
                and all(r["point"][i] == v for i, v in enumerate(seed) if i not in enabled)
            ),
            key=lambda r: r["simulator_cycles"],
        )
        differences = []
        for i in enabled:
            if i >= feature_count:
                continue
            diff = model.NewIntVar(0, groups, f"incumbent_distance_{i}")
            model.AddAbsEquality(diff, counts[i] - incumbent["point"][i])
            differences.append(diff)
        model.Add(sum(differences) <= max(2, groups // 8))
        model.Minimize(score)
    else:
        model.Minimize(score)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.cp_model_presolve = False
    solver.parameters.linearization_level = 0
    if memory is None:
        solver.parameters.max_time_in_seconds = 4
    solver.parameters.max_deterministic_time = 1
    status = solver.Solve(model)
    if status == cp_model.INFEASIBLE:
        return None
    if status == cp_model.UNKNOWN:
        if strategy not in ("rank", "mixed", "route_site"):
            return None  # Retry on the unrestricted ranking model.
        # A timeout on the ranking model leaves the domain open. Ask CP-SAT
        # for a legal unmeasured point with a much smaller satisfaction model.
        fallback = cp_model.CpModel()
        candidates = [variable(fallback, i) if i in enabled else fallback.NewConstant(v) for i, v in enumerate(seed)]
        if memory is not None:
            memory.constrain(fallback, candidates, route_candidates)
        if strategy == "route_site":
            fallback.Add(candidates[-1] > 0)
        if strategy == "mixed":
            memory.constrain_mixed(fallback, candidates)
        if forbidden:
            fallback.AddForbiddenAssignments(candidates, forbidden)
        solver.parameters.stop_after_first_solution = True
        fallback_status = solver.Solve(fallback)
        if fallback_status == cp_model.INFEASIBLE or (memory is not None and fallback_status == cp_model.UNKNOWN):
            return None
        if fallback_status not in (cp_model.FEASIBLE, cp_model.OPTIMAL):
            raise RuntimeError(f"prefix feasibility solver: {solver.StatusName(fallback_status)}")
        point = tuple(solver.Value(x) for x in candidates)
        return point, prediction(point), "UNKNOWN/feasible"

    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise RuntimeError(f"prefix solver: {solver.StatusName(status)}")
    point = tuple(solver.Value(x) for x in counts)
    return point, prediction(point), solver.StatusName(status)


def search(rows, options, budget, axes=AXES, forest_height=10):
    """Budget counts proposals beyond the seed and matched no-new-lowering control."""
    if budget < 0 or not axes or set(axes) - set(AXES):
        raise ValueError("prefix search needs a nonnegative budget and axes chosen from deep, root, shallow")
    groups = len(rows[0])
    visits = sum(round_depth(r, forest_height) == 4 for r in range(len(rows)))
    shallow = options.get("shallow_packet_groups") or [0] * visits
    if len(shallow) != visits:
        raise ValueError(f"expected {visits} shallow packet counts for the complete visits")
    seed = (options.get("packet_groups", 0), options.get("raw_root_groups", 0), *shallow)
    if any(type(n) is not int or not 0 <= n <= groups for n in seed):
        raise ValueError("seed prefixes must be integer group counts within the batch")
    control = (seed[0], 0, *([0] * visits))
    enabled = [i for i, axis in enumerate(("deep", "root", *(["shallow"] * visits))) if axis in axes]
    history = []
    seen = set()

    def evaluate(point, origin, prediction=None, status=None):
        trial = options | _options(point)
        score = measure(rows, trial, point[0])
        history.append(
            {
                "point": list(point),
                "origin": origin,
                **_options(point),
                **score,
                "predicted_cycles": prediction,
                "solver_status": status,
            }
        )
        seen.add(point)
        print(f"prefix {point} ({origin}): {score.get('simulator_cycles', 'over scratch budget')}", flush=True)
        return history[-1]

    initial = evaluate(seed, "seed")
    if "simulator_cycles" not in initial:
        raise ValueError("prefix seed exceeds the scratch budget")
    matched = initial if control == seed else evaluate(control, "control")
    # Scan single axes at complementary scales to identify activation and
    # saturation. Reserve at least half the proposal budget for joint solves.
    calibration = []
    for value in (groups // 2, groups, 1, 0):
        for i in enabled:
            point = tuple(value if j == i else v for j, v in enumerate(seed))
            if point not in seen and point not in calibration:
                calibration.append(point)
    samples = calibration[: budget // 2]
    for point in samples:
        evaluate(point, "calibration")
    exhausted = False
    remaining = budget - len(samples)
    # At benchmark size this admits the complete binary-factorial design before
    # moving to interior levels. Keep most of the budget for interior search as
    # the number of enabled axes grows.
    corners = min(2 ** len(enabled), remaining // 3) if len(enabled) >= 2 else 0
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        n = 0
        while n < remaining:
            if corners:
                strategy = "corners"
            else:
                strategy = ("pairs", "local", "rank")[n % 3] if len(enabled) >= 2 else "rank"
            result = pool.apply(propose, (seed, groups, history, enabled, strategy))
            if strategy == "corners":
                if result is None:
                    corners = 0
                    continue
                corners -= 1
            elif result is None and strategy != "rank":
                strategy = "rank"
                result = pool.apply(propose, (seed, groups, history, enabled, strategy))
            if result is None:
                exhausted = True
                break
            point, prediction, status = result
            evaluate(point, f"cp_sat_{strategy}", prediction, status)
            n += 1
    # A control can differ from a partially fixed seed in a disabled axis.
    # It is a diagnostic in that case, never a result of the restricted search.
    feasible = [
        r
        for r in history
        if "simulator_cycles" in r and all(r["point"][i] == v for i, v in enumerate(seed) if i not in enabled)
    ]
    winner = min(feasible, key=lambda r: r["simulator_cycles"])
    return options | _options(winner["point"]), {
        "seed_cycles": initial["simulator_cycles"],
        "control_cycles": matched.get("simulator_cycles"),
        "best_cycles": winner["simulator_cycles"],
        "axes": list(axes),
        "exhausted": exhausted,
        "proposals": history,
    }
