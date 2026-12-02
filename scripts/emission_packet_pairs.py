"""CP-SAT search over two shallow-round transfers and a positive packet prefix.

The solver adds the single-transfer issue-demand deltas, each including its own
tail liveness. Two transfers can interact through shared setup or final index use.
Their sum ranks proposals; the combined emitted schedule supplies the score.
"""

import multiprocessing

from scripts.emission_packet_choice import CAPACITY, measure, neighboring_counts
from solver.emission_plan import plan_document


def propose(terms, demands, excluded):
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    changes = [model.NewBoolVar(f"transfer_{i}") for i in range(len(terms))]
    model.Add(sum(changes) == 2)
    for rnd in sorted({r for r, _ in terms}):
        model.Add(sum(x for x, (r, _) in zip(changes, terms) if r == rnd) <= 1)
    # Index zero is reserved. Measurements can omit scratch-infeasible counts.
    prefix = model.NewIntVar(1, len(demands) - 1, "prefix_index")
    for i, j, k in excluded:
        equal = model.NewBoolVar(f"same_{i}_{j}_{k}")
        model.Add(prefix != k).OnlyEnforceIf(equal.Not())
        model.Add(changes[i] + changes[j] + equal <= 2)
    # All capacities are positive, so the largest engine demand bounds the duration.
    horizon = max(max(d[k] for d in demands) + 2 * max(abs(d[k]) for _, d in terms) for k in CAPACITY)
    cycles = model.NewIntVar(1, horizon, "projected_cycles")
    for engine, capacity in CAPACITY.items():
        costs = [d[engine] for d in demands]
        base = model.NewIntVar(min(costs), max(costs), engine)
        model.AddElement(prefix, costs, base)
        model.Add(cycles * capacity >= base + sum(x * d[engine] for x, (_, d) in zip(changes, terms)))
    model.Minimize(cycles)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    status = solver.Solve(model)
    if status == cp_model.INFEASIBLE:
        return None
    if status != cp_model.OPTIMAL:
        raise RuntimeError(f"paired tree/packet solver: {solver.StatusName(status)}")
    return [i for i, x in enumerate(changes) if solver.BooleanValue(x)], solver.Value(prefix), solver.Value(cycles)


def search(rows, options, table, fixed, per_scale):
    """Use a positive-prefix trajectory for up to two passes. Return the measured winner including zero."""
    groups = len(rows[0])
    current = rows
    observations = fixed["proposals"]
    trials = []
    recalibrations = []
    best_rows, best_score, best_count = rows, fixed["best_cycles"], fixed["packet_groups"]
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        for phase in range(2):
            usable = sorted((r["packet_groups"], r) for r in observations if r["packet_groups"] and r.get("demand"))
            if not usable:
                break
            # A positive trajectory can initially be slower than the zero-prefix
            # control. Keep both so a second coupled move can still be tested.
            positive_score, positive_count = min((r["simulator_cycles"], count) for count, r in usable)
            positive_rows = current
            if positive_score < best_score:
                best_rows, best_score, best_count = positive_rows, positive_score, positive_count
            demands = [dict.fromkeys(CAPACITY, 0)] + [r["demand"] for _, r in usable]
            for step in (groups // 4, groups // 8, groups // 16, 1):
                candidates = neighboring_counts(current, table, step)
                rounds = [
                    next(r for r, (a, b) in enumerate(zip(current, cand)) if a is not b) for cand, _ in candidates
                ]
                if len(set(rounds)) < 2:
                    continue
                terms = [(r, delta) for r, (_, delta) in zip(rounds, candidates)]
                excluded = []
                for _ in range(per_scale):
                    proposal = pool.apply(propose, (terms, demands, excluded))
                    if proposal is None:
                        break
                    (i, j), prefix, estimate = proposal
                    count = usable[prefix - 1][0]
                    excluded.append((i, j, prefix))
                    candidate = current.copy()
                    for index in (i, j):
                        candidate[rounds[index]] = candidates[index][0][rounds[index]]
                    score = measure(candidate, options, count)
                    trials.append(
                        {
                            "pass": phase + 1,
                            "step": step,
                            "packet_groups": count,
                            "model_issue_cycles": estimate,
                            "plan": plan_document(candidate, table.context.forest_height),
                            **score,
                        }
                    )
                    cycles = score.get("simulator_cycles")
                    if cycles is not None and cycles < positive_score:
                        positive_rows, positive_score, positive_count = candidate, cycles, count
                        print(f"paired packet trajectory: {count} groups, {cycles} simulator cycles", flush=True)
                    if cycles is not None and cycles < best_score:
                        best_rows, best_score, best_count = candidate, cycles, count
            if phase == 1 or current == positive_rows:
                break
            current = positive_rows
            observations = [{"packet_groups": n, **measure(current, options, n)} for n in range(1, groups + 1)]
            recalibrations.append(
                {"plan": plan_document(current, table.context.forest_height), "prefixes": observations}
            )
    return (
        best_rows,
        options | {"packet_groups": best_count},
        {
            "best_cycles": best_score,
            "packet_groups": best_count,
            "proposals": trials,
            "recalibrations": recalibrations,
        },
    )
