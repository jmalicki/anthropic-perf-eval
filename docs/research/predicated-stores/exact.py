"""Exact issue-date model with a deterministic budget shared across tested horizons."""

from collections import defaultdict
from ortools.sat.python import cp_model


def schedules(programs, caps, hints, bounds, budget):
    horizon = min(max(ticks) + 1 for ticks in hints.values())
    bound = min(max(f, max(a + b + 1 for a, b in zip(lo, tail, strict=True))) for lo, tail, f in bounds.values())
    consumed = 0.0
    attempts = []
    for H in range(bound, horizon + 1):
        if consumed >= budget:
            break
        m = cp_model.CpModel()
        choices = {}
        clocks = {}
        resource = defaultdict(list)
        for arm, p in programs.items():
            lower, tail, floor = bounds[arm]
            upper = [H - 1 - t for t in tail]
            if H < floor or any(l > u for l, u in zip(lower, upper, strict=True)):
                continue
            choices[arm] = on = m.new_bool_var(arm)
            spans = []
            for i, o in enumerate(p.ops):
                l, u = lower[i], upper[i]
                by = [m.new_bool_var(f"b{arm}_{i}_{t}") for t in range(l, u)] + [on]
                prior = 0
                for j, v in enumerate(by):
                    if j:
                        m.add(prior <= v)
                    resource[o.engine, l + j].append(v - prior)
                    prior = v
                spans.append(by)
                for k, lag in o.pred.items():
                    if lower[i] - lag >= upper[k]:
                        continue
                    for t in range(l, min(u, upper[k] + lag - 1) + 1):
                        left = by[t - l]
                        cutoff = t - lag
                        right = 0 if cutoff < lower[k] else spans[k][cutoff - lower[k]]
                        m.add(left <= right)
            clocks[arm] = (lower, spans)
        if not choices:
            continue
        m.add_exactly_one(choices.values())
        feasible_hints = [arm for arm in choices if max(hints[arm]) < H]
        if feasible_hints:
            warm = min(feasible_hints, key=lambda arm: max(hints[arm]))
            hinted = set()
            for arm, flag in choices.items():
                m.add_hint(flag, int(arm == warm))
                hinted.add(flag.index)
                lows, by = clocks[arm]
                for i, (start, indicators) in enumerate(zip(lows, by, strict=True)):
                    for t, bit in enumerate(indicators, start):
                        if bit.index not in hinted:
                            m.add_hint(bit, int(arm == warm and hints[arm][i] <= t))
                            hinted.add(bit.index)

        for (e, t), used in resource.items():
            m.add(sum(used) <= caps[e])
        solver = cp_model.CpSolver()
        solver.parameters.num_workers = 1
        solver.parameters.random_seed = 0
        solver.parameters.max_deterministic_time = budget - consumed
        status = solver.solve(m)
        if status == cp_model.MODEL_INVALID:
            raise ValueError("invalid time-indexed decision model")
        consumed += solver.response_proto.deterministic_time
        attempts.append([H, solver.status_name(status), solver.response_proto.deterministic_time])
        if status == cp_model.INFEASIBLE:
            bound = H + 1
            continue
        if status in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            selected = next(k for k, v in choices.items() if solver.value(v))
            lo, spans = clocks[selected]
            ticks = [l + next(j for j, v in enumerate(a) if solver.value(v)) for l, a in zip(lo, spans, strict=True)]
            return selected, ticks, dict(bound=H, status="OPTIMAL", deterministic=consumed, attempts=attempts)
        break
    if bound > horizon:
        raise ValueError("all horizons through the known feasible hint rejected")
    arm = min(programs, key=lambda a: max(hints[a]))
    return (
        arm,
        hints[arm],
        dict(
            bound=bound, status="OPTIMAL" if bound == horizon else "FEASIBLE", deterministic=consumed, attempts=attempts
        ),
    )
